"""
Arena Sniper — Simplified Proportional Entry Strategy
======================================================

STRATEGY OVERVIEW
-----------------
1. ENTRY:
   - Enter every NEW 15-minute market that has >= MIN_MINUTES_REMAINING left.
   - Skip if entry skew is too large (|yes - no| > MAX_ENTRY_SKEW).
   - Allocate budget PROPORTIONALLY: if YES=60c and NO=40c, YES gets 60% of
     total budget and NO gets 40%. This gives more capital to the expensive
     (higher-probability) side.

2. WHILE IN POSITION:
   a) LOSER STOP-LOSS: As soon as the losing side drops to LOSER_STOP_PRICE
      (default 30c), sell it immediately. No time constraint.
      E.g. started at 50c/50c → YES rose to 70c, NO fell to 30c → sell NO now.

   b) WINNER PROFIT TARGET: After selling the loser, hold the winner and sell
      it once total P&L >= WINNER_PROFIT_PCT of total entry cost (default 7%).
      E.g. $30 total entry → sell winner when P&L >= $2.10.

   c) WINNER CEILING: If winner reaches WINNER_CEILING_EXIT (92c), sell it
      immediately to capture near-maximum value before resolution.

   d) MARKET CEILING: If either price hits MARKET_CEILING (99.5c), the market
      has resolved — sell the loser immediately.

   e) EXPIRY: If the market expires without hitting any of the above, settle
      at binary resolution (winner → $1, loser → $0).

3. RISK MANAGEMENT:
   - Skip round after CONSEC_LOSS_PAUSE consecutive losses.
   - Per-asset daily loss floor: ASSET_LOSS_FLOOR.
   - Global daily loss limit: DAILY_LOSS_LIMIT.
   - Max simultaneous correlated positions: MAX_CORRELATED_POS.
   - Minimum wallet balance gate: MIN_BALANCE_TO_ENTER.
   - One-sided rescue mode if only one leg fills at entry.
"""

import time
import threading
import requests
from datetime import datetime, timezone
from bot.config import (
    ASSET_NAMES, ASSETS, BUY_AMOUNT, DRY_RUN, FUNDER_ADDRESS, PRIVATE_KEY,
    MARKET_CEILING, POLL_INTERVAL, PRICE_SCAN_INTERVAL,
    MAX_ENTRY_DOMINANT, MIN_MINUTES_REMAINING,
    SNIPER_THRESHOLD, SNIPER_BUY_AMOUNT, SNIPER_MIN_BALANCE, SNIPER_MAX_PER_MARKET,
    PROP_ENTRY_MIN, PROP_ENTRY_MAX,
    LOSER_STOP_PRICE, LOSER_STOP_MIN_DROP, WINNER_MIN_PRICE_FOR_LOSER_STOP,
    WINNER_PROFIT_PCT, WINNER_CEILING_EXIT, WINNER_STOP_LOSS_PRICE,
    FOK_RETRY_BUDGET_SECS,
    ONESIDED_PROFIT_TARGET, ONESIDED_STOP_LOSS,
    CONSEC_LOSS_PAUSE, DAILY_LOSS_LIMIT, ASSET_LOSS_FLOOR,
    MAX_CORRELATED_POS, MIN_BALANCE_TO_ENTER,
)
from bot.state import states, state_locks, update_state
from bot.trade_history import trade_histories, TradeHistory
from bot.risk import risk_mgr
from bot.data import (
    get_current_market, parse_market_tokens, get_market_end_time,
    get_both_prices, get_binary_resolution_price,
    get_positions, get_position_size, get_usdc_balance,
)
from bot.price_stream import get_stream
from bot.orders import _dry_buy, _dry_sell, place_buy, place_sell
import os


def run_asset(asset: str, client):
    """Main trading loop for one asset. Runs in its own thread."""
    print(f"\n[{asset}] Bot thread started")

    # ── Session-level protection state ────────────────────────────────────
    session_skip_next = False

    # Restore skip flag if we restarted mid-losing-streak
    _restored_cl = risk_mgr.get_consec_losses(asset)
    if _restored_cl >= CONSEC_LOSS_PAUSE:
        session_skip_next = True
        print(f"  [{asset}] Restored {_restored_cl} consecutive losses — "
              f"first round will be skipped (consec-loss pause)")

    # Background balance refresher
    if asset == ASSET_NAMES[0]:
        def _balance_loop():
            while True:
                try:
                    if risk_mgr.balance_is_stale() and not DRY_RUN:
                        _bal = get_usdc_balance(client)
                        if _bal > 0:
                            risk_mgr.update_balance(_bal)
                            for _a in ASSET_NAMES:
                                update_state(_a, available_balance=_bal)
                except Exception as _be:
                    print(f"  [BALANCE] Refresh error: {_be}")
                time.sleep(30)
        threading.Thread(target=_balance_loop, daemon=True,
                         name="balance-refresher").start()

    # ── Initialize persistent trade history ───────────────────────────────
    th = TradeHistory(asset)
    trade_histories[asset] = th
    hist_rounds = th.all_rounds()
    if hist_rounds:
        hist_total = sum(r.get("pnl") or 0.0 for r in hist_rounds
                         if r.get("outcome") not in ("pending", "unknown", None))
        with state_locks[asset]:
            states[asset]["rounds"]    = list(hist_rounds)
            states[asset]["total_pnl"] = round(hist_total, 4)
        print(f"  [{asset}] Restored {len(hist_rounds)} historical trades  total_pnl: ${hist_total:.2f}")

    current_market_slug  = None
    in_position          = False
    yes_token = no_token = None
    sniper_trades_this_market = 0   # reset each new market slug

    while True:
        try:
            now = datetime.now(timezone.utc).timestamp()
            update_state(asset, status="Scanning for active market...")

            market = get_current_market(asset)
            if not market:
                update_state(asset, status="No active market. Waiting...", end_time=0)
                print(f"  [{asset}] No active market. Waiting 30s...")
                time.sleep(30)
                continue

            slug         = market.get("slug", "unknown")
            end_time     = get_market_end_time(market)
            seconds_left = end_time - now
            minutes_left = seconds_left / 60

            print(f"\n[{asset}] {slug} — {minutes_left:.1f}m left")

            # ── NEW MARKET ─────────────────────────────────────────────────
            if slug != current_market_slug:
                in_position               = False
                current_market_slug       = slug
                sniper_trades_this_market = 0
                update_state(asset, pnl_locked=0, pnl_current=0)

                # Cleanup any stale partial state from previous round
                with state_locks[asset]:
                    if states[asset].get("partial_exit", False):
                        print(f"  [{asset}] Clearing stale partial-exit state from previous market")
                        states[asset]["partial_exit"]          = False
                        states[asset]["partial_pnl_locked"]    = 0.0
                        states[asset]["partial_winner_token"]  = ""
                        states[asset]["partial_winner_shares"] = 0.0
                        states[asset]["partial_winner_cost"]   = 0.0
                    for r in states[asset]["rounds"]:
                        if r.get("outcome") == "pending":
                            r["outcome"] = "unknown"
                            r["pnl"]     = r.get("pnl_locked", 0)
                    states[asset]["in_position"] = False
                    states[asset]["yes_shares"]  = 0
                    states[asset]["no_shares"]   = 0

                yes_token, no_token = parse_market_tokens(market)
                if not yes_token or not no_token:
                    print(f"  [{asset}] Token parse error for {slug}")
                    update_state(asset, status="Token parse error -- skipping")
                    time.sleep(30)
                    continue

                # Start real-time price stream
                stream = get_stream(asset)
                stream.subscribe(yes_token, no_token)
                time.sleep(0.5)

                # Display current prices (even when not entering)
                try:
                    _idle_yes, _idle_no = get_both_prices(yes_token, no_token)
                    update_state(asset, up_price=_idle_yes, down_price=_idle_no)
                except Exception:
                    pass

                # ── Time gate: skip markets that are already too far along ──
                if minutes_left < MIN_MINUTES_REMAINING:
                    print(f"  [{asset}] Market already {minutes_left:.1f}m in — skipping "
                          f"(need >= {MIN_MINUTES_REMAINING}m remaining)")
                    update_state(asset, status=f"In progress — skipping ({minutes_left:.1f}m left)")
                    time.sleep(20)
                    continue

                # ── Consecutive-loss pause ─────────────────────────────────
                if session_skip_next:
                    session_skip_next = False
                    print(f"  [{asset}] Skipping round (consec-loss pause after "
                          f"{CONSEC_LOSS_PAUSE} consecutive losses)")
                    update_state(asset, status="Skipping round (consec-loss pause)")
                    in_position = False
                    current_market_slug = None
                    time.sleep(POLL_INTERVAL)
                    continue

                # ── Portfolio risk gate ────────────────────────────────────
                _risk_ok, _risk_reason = risk_mgr.can_enter(asset)
                if not _risk_ok:
                    print(f"  [{asset}] RISK GATE: {_risk_reason}")
                    update_state(asset, status=f"Risk gate: {_risk_reason}")
                    in_position = False
                    current_market_slug = None
                    time.sleep(POLL_INTERVAL * 4)
                    continue

                # ── Balance gate ───────────────────────────────────────────
                _bal_ok, _bal_now = risk_mgr.balance_ok()
                if not _bal_ok:
                    print(f"  [{asset}] BALANCE GATE: ${_bal_now:.2f} < "
                          f"${MIN_BALANCE_TO_ENTER:.2f} minimum — skipping")
                    update_state(asset, status=f"Insufficient balance ${_bal_now:.2f}")
                    in_position = False
                    current_market_slug = None
                    time.sleep(POLL_INTERVAL)
                    continue

                # ── Fetch entry prices ─────────────────────────────────────
                try:
                    yes_price, no_price = get_both_prices(yes_token, no_token)
                except Exception as e:
                    print(f"  [{asset}] Price fetch error: {e}")
                    yes_price, no_price = 0.5, 0.5

                print(f"  [{asset}] ENTRY UP:{yes_price*100:.1f}c  DN:{no_price*100:.1f}c")

                # ── Entry dominant price filter ────────────────────────────
                # Skip if either side is already >= 75c at entry.
                # At 75c/25c the market is already heavily one-sided and the
                # proportional entry would put almost all budget on one side.
                # The SNIPER mode handles the 95c+ case separately.
                _dominant_at_entry = max(yes_price, no_price)
                if _dominant_at_entry >= MAX_ENTRY_DOMINANT:
                    print(f"  [{asset}] ENTRY SKIP: dominant {_dominant_at_entry*100:.1f}c "
                          f">= {MAX_ENTRY_DOMINANT*100:.0f}c — use sniper mode instead")
                    update_state(asset, status=f"Entry skip: {_dominant_at_entry*100:.1f}c "
                                               f">= {MAX_ENTRY_DOMINANT*100:.0f}c")
                    in_position = False
                    current_market_slug = None
                    time.sleep(POLL_INTERVAL)
                    continue

                # ── Proportional entry sizing ──────────────────────────────
                # ── Proportional entry sizing ──────────────────────────────
                # Allocate more budget to the more expensive (higher-probability) side.
                #
                # We use SQUARED price ratios so that small price differences
                # produce a meaningfully larger budget difference:
                #   50c/50c  → 50% / 50%  (equal, as expected)
                #   60c/40c  → 69% / 31%  (vs 60/40 with linear)
                #   70c/30c  → 84% / 16%  (vs 70/30 with linear)
                #   80c/20c  → 94% /  6%  (vs 80/20 with linear)
                #
                # This means if YES is clearly more expensive/likely, we put
                # significantly more money into YES shares, not just slightly more.
                _total_budget  = BUY_AMOUNT * 2
                _yes_sq        = yes_price ** 2
                _no_sq         = no_price  ** 2
                _sq_sum        = (_yes_sq + _no_sq) if (_yes_sq + _no_sq) > 0 else 1.0
                _yes_budget    = _total_budget * (_yes_sq / _sq_sum)
                _no_budget     = _total_budget * (_no_sq  / _sq_sum)
                # Clamp to min/max so neither side gets a trivially small allocation
                _yes_budget    = max(PROP_ENTRY_MIN, min(PROP_ENTRY_MAX, _yes_budget))
                _no_budget     = max(PROP_ENTRY_MIN, min(PROP_ENTRY_MAX, _no_budget))
                print(f"  [{asset}] Proportional entry (squared): "
                      f"UP ${_yes_budget:.2f} ({yes_price*100:.0f}c)  "
                      f"DN ${_no_budget:.2f} ({no_price*100:.0f}c)  "
                      f"total ${_yes_budget+_no_budget:.2f}")

                # ── Place entry orders ─────────────────────────────────────
                vol_entry = 0.5  # neutral vol since we removed the vol engine
                if DRY_RUN:
                    _fok_deadline = time.time() + FOK_RETRY_BUDGET_SECS
                    _sim_yes = None
                    _sim_no  = None
                    while True:
                        if _sim_yes is None or not _sim_yes["success"]:
                            _sim_yes = _dry_buy(yes_price, _yes_budget, vol_entry, "UP")
                            print(f"  [{asset}] [DRY] {_sim_yes['reason']}")
                        if _sim_no is None or not _sim_no["success"]:
                            _sim_no  = _dry_buy(no_price,  _no_budget,  vol_entry, "DN")
                            print(f"  [{asset}] [DRY] {_sim_no['reason']}")
                        if _sim_yes["success"] and _sim_no["success"]:
                            break
                        if time.time() >= _fok_deadline:
                            print(f"  [{asset}] [DRY] FOK retry budget exhausted — "
                                  f"UP:{_sim_yes['success']} DN:{_sim_no['success']}")
                            break
                        time.sleep(1)

                    _yes_filled = _sim_yes["success"]
                    _no_filled  = _sim_no["success"]

                    if not _yes_filled and not _no_filled:
                        print(f"  [{asset}] [DRY] Both legs rejected — skipping")
                        update_state(asset, status="Entry failed: both legs rejected")
                        in_position = False
                        current_market_slug = None
                        time.sleep(POLL_INTERVAL)
                        continue

                    yes_shares     = _sim_yes["shares"]      if _yes_filled else 0.0
                    no_shares      = _sim_no["shares"]       if _no_filled  else 0.0
                    yes_entry_cost = _sim_yes["actual_cost"] if _yes_filled else 0.0
                    no_entry_cost  = _sim_no["actual_cost"]  if _no_filled  else 0.0
                    _onesided_rescue = not (_yes_filled and _no_filled)

                    if _onesided_rescue:
                        _onesided_leg    = "UP" if _yes_filled else "DN"
                        _onesided_shares = yes_shares if _yes_filled else no_shares
                        _onesided_token  = yes_token  if _yes_filled else no_token
                        _onesided_cost   = yes_entry_cost if _yes_filled else no_entry_cost
                        _onesided_px     = (_sim_yes["effective_price"] if _yes_filled
                                            else _sim_no["effective_price"])
                        print(f"  [{asset}] [DRY] ONE-SIDED RESCUE: {_onesided_leg} "
                              f"{_onesided_shares:.4f}sh @ {_onesided_px*100:.1f}c  "
                              f"target +{ONESIDED_PROFIT_TARGET*100:.0f}%  "
                              f"stop -{ONESIDED_STOP_LOSS*100:.0f}%")
                    else:
                        _onesided_rescue = False
                else:
                    buy_errors = []
                    def buy_yes():
                        try: place_buy(client, yes_token, _yes_budget)
                        except Exception as e: buy_errors.append(f"UP: {e}")
                    def buy_no():
                        try: place_buy(client, no_token, _no_budget)
                        except Exception as e: buy_errors.append(f"DN: {e}")
                    t_by = threading.Thread(target=buy_yes)
                    t_bn = threading.Thread(target=buy_no)
                    t_by.start(); t_bn.start()
                    t_by.join();  t_bn.join()
                    if buy_errors:
                        print(f"  [{asset}] Buy errors: {buy_errors}")
                    positions  = get_positions(FUNDER_ADDRESS)
                    yes_shares = get_position_size(positions, yes_token) or 0.0
                    no_shares  = get_position_size(positions, no_token)  or 0.0
                    yes_entry_cost = yes_price * yes_shares
                    no_entry_cost  = no_price  * no_shares
                    _onesided_rescue = False

                total_entry_cost = yes_entry_cost + no_entry_cost

                if yes_shares <= 0 and no_shares <= 0:
                    print(f"  [{asset}] No shares acquired — skipping round")
                    update_state(asset, status="Entry failed: no shares acquired")
                    in_position = False
                    current_market_slug = None
                    time.sleep(POLL_INTERVAL)
                    continue

                # Use all-in cost per share as entry price (includes fees)
                _eff_yes_px = ((_sim_yes["actual_cost"] / yes_shares)
                               if DRY_RUN and _sim_yes["success"] and yes_shares > 0
                               else yes_price)
                _eff_no_px  = ((_sim_no["actual_cost"]  / no_shares)
                               if DRY_RUN and _sim_no["success"] and no_shares > 0
                               else no_price)

                in_position = True
                risk_mgr.acquire_slot(asset)

                print(f"  [{asset}] Entry cost: UP ${yes_entry_cost:.4f} "
                      f"({yes_shares:.4f}sh @ {yes_price*100:.1f}c) "
                      f"+ DN ${no_entry_cost:.4f} "
                      f"({no_shares:.4f}sh @ {no_price*100:.1f}c) "
                      f"= ${total_entry_cost:.4f}")

                _status_msg = ("In position -- scanning..."
                               if not _onesided_rescue else
                               f"ONE-SIDED RESCUE ({_onesided_leg}): "
                               f"target +{ONESIDED_PROFIT_TARGET*100:.0f}%  "
                               f"stop -{ONESIDED_STOP_LOSS*100:.0f}%")
                update_state(asset,
                    in_position=True,
                    entry_cost=total_entry_cost,
                    entry_yes_price=_eff_yes_px, entry_no_price=_eff_no_px,
                    yes_shares=yes_shares, no_shares=no_shares,
                    pnl_current=0, pnl_locked=0,
                    exit_phase="monitoring",
                    status=_status_msg,
                )

            # ── IN POSITION: SCAN LOOP ────────────────────────────────────
            if in_position and yes_token and no_token:
                with state_locks[asset]:
                    yes_shares   = states[asset]["yes_shares"]
                    no_shares    = states[asset]["no_shares"]
                    total_cost   = states[asset]["entry_cost"]
                    _entry_yes_p = states[asset]["entry_yes_price"]
                    _entry_no_p  = states[asset]["entry_no_price"]

                def sell_loser(loser_price_threshold: float, label: str):
                    """Sell the losing side. Returns result dict or None."""
                    # Identify losing side
                    with state_locks[asset]:
                        _yes = states[asset]["yes_shares"]
                        _no  = states[asset]["no_shares"]
                        _eyp = states[asset]["entry_yes_price"]
                        _enp = states[asset]["entry_no_price"]

                    try:
                        cur_yes, cur_no = get_both_prices(yes_token, no_token)
                    except Exception:
                        return None

                    # The loser is whichever is lower
                    if cur_yes <= cur_no:
                        loser_token  = yes_token
                        loser_price  = cur_yes
                        loser_shares = _yes
                        loser_cost   = (_eyp * _yes) if _eyp > 0 else BUY_AMOUNT
                        winner_token = no_token
                        winner_price = cur_no
                        winner_shares= _no
                        winner_cost  = (_enp * _no) if _enp > 0 else BUY_AMOUNT
                        sold_side    = "UP"
                    else:
                        loser_token  = no_token
                        loser_price  = cur_no
                        loser_shares = _no
                        loser_cost   = (_enp * _no) if _enp > 0 else BUY_AMOUNT
                        winner_token = yes_token
                        winner_price = cur_yes
                        winner_shares= _yes
                        winner_cost  = (_eyp * _yes) if _eyp > 0 else BUY_AMOUNT
                        sold_side    = "DOWN"

                    if loser_shares <= 0:
                        return None

                    # Execute sell
                    if DRY_RUN:
                        _sim = _dry_sell(loser_price, loser_shares, 0.5, label)
                        print(f"  [{asset}] [DRY] {_sim['reason']}")
                        if not _sim["success"]:
                            return None
                        proceeds_loser = _sim["proceeds"]
                    else:
                        place_sell(client, loser_token, loser_shares)
                        proceeds_loser = loser_shares * loser_price

                    pnl_locked  = proceeds_loser - loser_cost
                    pnl_pending = winner_shares * winner_price - winner_cost

                    print(f"  [{asset}] [{label}] Sold {sold_side} loser "
                          f"{loser_shares:.4f}sh @ {loser_price*100:.1f}c  "
                          f"proceeds:${proceeds_loser:.4f}  "
                          f"pnl_locked:{pnl_locked:+.4f}  "
                          f"winner_pending:{pnl_pending:+.4f}")

                    _secs = end_time - datetime.now(timezone.utc).timestamp()
                    round_rec = {
                        "slug":              slug,
                        "entry_up_price":    _entry_yes_p,
                        "entry_dn_price":    _entry_no_p,
                        "entry_up_shares":   round(yes_shares, 4),
                        "entry_dn_shares":   round(no_shares, 4),
                        "entry_total_cost":  round(total_cost, 4),
                        "exit_type":         label,
                        "sold_side":         sold_side,
                        "loser_price":       loser_price,
                        "winner_price":      winner_price,
                        "loser_shares":      loser_shares,
                        "winner_shares":     winner_shares,
                        "winner_token":      winner_token,
                        "winner_cost":       winner_cost,
                        "pnl_locked":        round(pnl_locked, 4),
                        "pnl_pending":       None,
                        "pnl":               None,
                        "outcome":           "pending",
                        "seconds_at_exit":   max(0, _secs),
                        "timestamp":         datetime.now().isoformat(),
                    }
                    with state_locks[asset]:
                        states[asset]["rounds"].append(round_rec)
                        states[asset]["partial_exit"]          = True
                        states[asset]["partial_sold_side"]     = sold_side
                        states[asset]["partial_sold_price"]    = loser_price
                        states[asset]["partial_sold_shares"]   = loser_shares
                        states[asset]["partial_pnl_locked"]    = pnl_locked
                        states[asset]["partial_winner_token"]  = winner_token
                        states[asset]["partial_winner_shares"] = winner_shares
                        states[asset]["partial_winner_cost"]   = winner_cost

                    update_state(asset,
                        yes_shares=winner_shares if sold_side == "DOWN" else 0,
                        no_shares=winner_shares  if sold_side == "UP"   else 0,
                        pnl_locked=round(pnl_locked, 4),
                        exit_phase="loser-sold",
                        status=(f"{label}: sold {sold_side} @ {loser_price*100:.1f}c  "
                                f"locked:${pnl_locked:+.2f} | winner pending"),
                    )
                    return {
                        "sold_side": sold_side,
                        "winner_token": winner_token,
                        "winner_shares": winner_shares,
                        "winner_cost": winner_cost,
                        "loser_price": loser_price,
                        "winner_price": winner_price,
                        "pnl_locked": pnl_locked,
                    }

                def settle_round(winner_final_price: float):
                    """Settle P&L after expiry or winner sale."""
                    with state_locks[asset]:
                        if not states[asset].get("partial_exit", False):
                            return
                        locked   = states[asset].get("partial_pnl_locked", 0.0)
                        w_shares = states[asset].get("partial_winner_shares", 0.0)
                        w_cost   = states[asset].get("partial_winner_cost", 0.0)
                        rounds   = states[asset]["rounds"]
                        states[asset]["partial_exit"] = False

                    # Snap to binary (0 or 1)
                    _raw = max(0.0, min(1.0, winner_final_price))
                    res_price = 1.0 if _raw > 0.5 else (0.0 if _raw < 0.5 else _raw)

                    pnl_pending = w_shares * res_price - w_cost
                    pnl_total   = locked + pnl_pending

                    _settled_rec = None
                    for rec in reversed(rounds):
                        if rec.get("outcome") == "pending":
                            rec["pnl_pending"] = round(pnl_pending, 4)
                            rec["pnl"]         = round(pnl_total,   2)
                            rec["outcome"]     = "win" if pnl_total >= 0 else "loss"
                            rec["winner_resolution_price"] = winner_final_price
                            _settled_rec = rec
                            break

                    with state_locks[asset]:
                        states[asset]["total_pnl"] = round(
                            states[asset]["total_pnl"] + pnl_total, 4)

                    if _settled_rec:
                        th.save_round(_settled_rec)
                        nonlocal session_skip_next
                        _outcome = _settled_rec.get("outcome", "loss")
                        risk_mgr.record_round_result(asset, pnl_total, _outcome)
                        _cl = risk_mgr.get_consec_losses(asset)
                        if _outcome != "win" and _cl >= CONSEC_LOSS_PAUSE:
                            session_skip_next = True
                            print(f"  [{asset}] {_cl} consecutive losses — "
                                  f"skipping next round")

                    print(f"\n  [{asset}] SETTLED: locked:{locked:+.4f}  "
                          f"pending(@ {winner_final_price*100:.1f}c):{pnl_pending:+.4f}  "
                          f"total:{pnl_total:+.4f}")
                    update_state(asset,
                        pnl_locked=round(pnl_total, 4),
                        exit_phase="settled",
                        status=(f"Settled: locked:{locked:+.2f} + "
                                f"resolved:{pnl_pending:+.2f} = total:{pnl_total:+.2f}"),
                    )

                # ─── SCAN LOOP ──────────────────────────────────────────────
                while in_position:
                    scan_now     = datetime.now(timezone.utc).timestamp()
                    seconds_left = end_time - scan_now

                    with state_locks[asset]:
                        yes_shares       = states[asset]["yes_shares"]
                        no_shares        = states[asset]["no_shares"]
                        _entry_yes_p     = states[asset]["entry_yes_price"]
                        _entry_no_p      = states[asset]["entry_no_price"]
                        _already_partial = states[asset].get("partial_exit", False)

                    # ── Expiry ────────────────────────────────────────────
                    if seconds_left <= 0:
                        print(f"\n  [{asset}] Candle expired — fetching binary resolution")

                        with state_locks[asset]:
                            partial         = states[asset].get("partial_exit", False)
                            winner_token_id = states[asset].get("partial_winner_token", "")

                        if partial:
                            winner_final = get_binary_resolution_price(
                                winner_token_id, fallback=1.0, max_wait=30.0)
                            settle_round(winner_final)
                        else:
                            # Neither side sold — settle both at binary resolution
                            try:
                                final_yes, final_no = get_both_prices(yes_token, no_token)
                            except Exception:
                                final_yes, final_no = yes_price, no_price

                            _yes_cost_f = _entry_yes_p * yes_shares if _entry_yes_p > 0 else BUY_AMOUNT
                            _no_cost_f  = _entry_no_p  * no_shares  if _entry_no_p  > 0 else BUY_AMOUNT

                            if final_yes >= final_no:
                                win_shares = yes_shares; win_cost = _yes_cost_f
                                los_cost   = _no_cost_f
                                win_side   = "UP";  los_side = "DOWN"
                            else:
                                win_shares = no_shares;  win_cost = _no_cost_f
                                los_cost   = _yes_cost_f
                                win_side   = "DOWN"; los_side = "UP"

                            pnl_winner = win_shares * 1.0 - win_cost
                            pnl_loser  = 0.0 - los_cost
                            final_pnl  = pnl_winner + pnl_loser

                            print(f"  [{asset}] Expiry: {win_side} wins  "
                                  f"pnl:{final_pnl:+.4f}")

                            round_rec = {
                                "slug":              slug,
                                "entry_up_price":    _entry_yes_p,
                                "entry_dn_price":    _entry_no_p,
                                "entry_up_shares":   round(yes_shares, 4),
                                "entry_dn_shares":   round(no_shares, 4),
                                "entry_total_cost":  round(total_cost, 4),
                                "exit_type":         "Expiry",
                                "sold_side":         "--",
                                "winner_side":       win_side,
                                "pnl_locked":        0.0,
                                "pnl_pending":       round(final_pnl, 4),
                                "pnl":               round(final_pnl, 2),
                                "outcome":           "win" if final_pnl >= 0 else "loss",
                                "seconds_at_exit":   0,
                                "timestamp":         datetime.now().isoformat(),
                            }
                            with state_locks[asset]:
                                states[asset]["total_pnl"] = round(
                                    states[asset]["total_pnl"] + final_pnl, 4)
                                states[asset]["rounds"].append(round_rec)
                            th.save_round(round_rec)
                            _outcome_e = round_rec.get("outcome", "loss")
                            risk_mgr.record_round_result(asset, final_pnl, _outcome_e)
                            _cl_e = risk_mgr.get_consec_losses(asset)
                            if _outcome_e != "win" and _cl_e >= CONSEC_LOSS_PAUSE:
                                session_skip_next = True
                            update_state(asset, pnl_locked=round(final_pnl, 4))

                        with state_locks[asset]:
                            _final_total    = states[asset].get("total_pnl", 0.0)
                            _last_rounds    = states[asset]["rounds"]
                            _last_pnl       = (_last_rounds[-1].get("pnl") or 0) if _last_rounds else 0
                        risk_mgr.release_slot(asset)
                        update_state(asset,
                            in_position=False, pnl_current=0, yes_shares=0, no_shares=0,
                            partial_exit=False, exit_phase="settled", end_time=0,
                            pnl_locked=round(_last_pnl, 4),
                            status=f"Settled — round:{_last_pnl:+.2f}  total:${_final_total:.2f}",
                        )
                        in_position = False
                        break

                    # ── ONE-SIDED RESCUE MODE ─────────────────────────────
                    if _onesided_rescue:
                        try:
                            _or_px = (get_both_prices(yes_token, no_token)[0]
                                      if _onesided_leg == "UP"
                                      else get_both_prices(yes_token, no_token)[1])
                        except Exception:
                            time.sleep(PRICE_SCAN_INTERVAL)
                            continue
                        _or_value  = _onesided_shares * _or_px
                        _or_pnl    = _or_value - _onesided_cost
                        _or_roi    = _or_pnl / max(_onesided_cost, 0.001)
                        _or_secs   = end_time - datetime.now(timezone.utc).timestamp()
                        update_state(asset,
                            pnl_current=round(_or_pnl, 4),
                            seconds_left=max(0, int(_or_secs)),
                            status=(f"RESCUE-{_onesided_leg}: {_or_px*100:.1f}c "
                                    f"P&L:{_or_pnl:+.3f} ({_or_roi*100:+.1f}%)  "
                                    f"{_or_secs:.0f}s left"),
                        )

                        _or_profit_hit = _or_roi >= ONESIDED_PROFIT_TARGET
                        _or_stop_hit   = _or_roi <= -ONESIDED_STOP_LOSS
                        _or_expired    = _or_secs <= 0

                        if _or_profit_hit or _or_stop_hit or _or_expired:
                            _or_reason = ("profit" if _or_profit_hit
                                          else "stop"   if _or_stop_hit
                                          else "expiry")
                            print(f"\n  [{asset}] [RESCUE] Closing {_onesided_leg}: {_or_reason}")
                            _or_proc = 0.0
                            for _att in range(15):
                                if DRY_RUN:
                                    _rs = _dry_sell(_or_px, _onesided_shares, 0.5, "Rescue")
                                    print(f"  [{asset}] [DRY] {_rs['reason']}")
                                    if _rs["success"]:
                                        _or_proc = _rs["proceeds"]; break
                                else:
                                    try:
                                        place_sell(client, _onesided_token, _onesided_shares)
                                        _or_proc = _onesided_shares * _or_px; break
                                    except Exception as _re:
                                        print(f"  [{asset}] [RESCUE] Sell err: {_re}")
                                if end_time - datetime.now(timezone.utc).timestamp() <= 1:
                                    _or_proc = _onesided_shares * _or_px; break
                                time.sleep(1)
                            else:
                                _or_proc = _onesided_shares * _or_px

                            _or_final = _or_proc - _onesided_cost
                            round_rec = {
                                "slug":             slug,
                                "entry_total_cost": round(_onesided_cost, 4),
                                "exit_type":        f"Rescue-{_or_reason}",
                                "sold_side":        _onesided_leg,
                                "pnl_locked":       round(_or_final, 4),
                                "pnl_pending":      0.0,
                                "pnl":              round(_or_final, 2),
                                "outcome":          "win" if _or_final >= 0 else "loss",
                                "timestamp":        datetime.now().isoformat(),
                            }
                            with state_locks[asset]:
                                states[asset]["rounds"].append(round_rec)
                                states[asset]["total_pnl"] = round(
                                    states[asset]["total_pnl"] + _or_final, 4)
                            th.save_round(round_rec)
                            risk_mgr.record_round_result(asset, _or_final,
                                                          "win" if _or_final >= 0 else "loss")
                            _or_cl = risk_mgr.get_consec_losses(asset)
                            if _or_final < 0 and _or_cl >= CONSEC_LOSS_PAUSE:
                                session_skip_next = True
                            update_state(asset,
                                pnl_locked=round(_or_final, 4),
                                exit_phase="settled",
                                status=f"Rescue-{_or_reason}: {_onesided_leg} P&L:{_or_final:+.2f}",
                            )
                            risk_mgr.release_slot(asset)
                            in_position = False
                            break

                        time.sleep(PRICE_SCAN_INTERVAL)
                        continue

                    # ── Normal price fetch ────────────────────────────────
                    try:
                        yes_price, no_price = get_both_prices(yes_token, no_token)
                    except Exception as e:
                        print(f"  [{asset}] Price error: {e}")
                        time.sleep(PRICE_SCAN_INTERVAL)
                        continue

                    dominant  = max(yes_price, no_price)
                    direction = "UP" if yes_price >= no_price else "DN"

                    # Current P&L estimate
                    with state_locks[asset]:
                        _partial_now   = states[asset].get("partial_exit", False)
                        _locked_so_far = states[asset].get("partial_pnl_locked", 0.0)
                        _w_shares_now  = states[asset].get("partial_winner_shares", 0.0)
                        _w_cost_now    = states[asset].get("partial_winner_cost", 0.0)
                        _w_token_now   = states[asset].get("partial_winner_token", "")
                    if _partial_now:
                        _w_price = yes_price if _w_token_now == yes_token else no_price
                        pnl_now  = _locked_so_far + (_w_shares_now * _w_price - _w_cost_now)
                    else:
                        pnl_now = (yes_shares * yes_price + no_shares * no_price) - total_cost

                    update_state(asset,
                        up_price=yes_price, down_price=no_price,
                        seconds_left=int(seconds_left),
                        end_time=end_time,
                        pnl_current=round(pnl_now, 4),
                    )
                    mins_left = seconds_left / 60

                    # Console status
                    print(f"  [{asset}] UP:{yes_price*100:.1f}c DN:{no_price*100:.1f}c "
                          f"P&L:{pnl_now:+.3f} {mins_left:.1f}m left    ", end="\r")

                    # ══════════════════════════════════════════════════════
                    # STRATEGY: LOSER STOP → WINNER PROFIT
                    # ══════════════════════════════════════════════════════

                    # STATE 1: MARKET CEILING — exit loser immediately
                    if dominant >= MARKET_CEILING and not _already_partial:
                        print()
                        update_state(asset,
                            status=f"CEILING: {direction} @ {dominant*100:.2f}c",
                            exit_phase="ceiling")
                        result = sell_loser(MARKET_CEILING, "Ceiling")
                        if result:
                            in_position = False; break

                    # STATE 2: LOSER STOP-LOSS
                    # Sell the losing side when it drops to LOSER_STOP_PRICE,
                    # BUT only if the winner is already >= WINNER_MIN_PRICE_FOR_LOSER_STOP.
                    # This prevents the scenario where: loser sold at 26c, winner at 73c,
                    # then winner reverses to $0 → catastrophic -$23 loss.
                    # By requiring winner >= 80c before firing, we ensure the market has
                    # moved so strongly in one direction that a full reversal is very unlikely,
                    # and our winner stop-loss below protects against partial reversals.
                    elif not _already_partial:
                        _loser_is_yes  = yes_price < no_price
                        _loser_px      = yes_price if _loser_is_yes else no_price
                        _winner_px     = no_price if _loser_is_yes else yes_price
                        _entry_loser_p = _entry_yes_p if _loser_is_yes else _entry_no_p
                        _drop_from_ent = max(0.0, (_entry_loser_p if _entry_loser_p > 0 else 0.5) - _loser_px)

                        if (_loser_px <= LOSER_STOP_PRICE
                                and _drop_from_ent >= LOSER_STOP_MIN_DROP
                                and _winner_px >= WINNER_MIN_PRICE_FOR_LOSER_STOP):
                            print()
                            update_state(asset,
                                status=(f"LOSER-STOP: {'YES' if _loser_is_yes else 'NO'} @ "
                                        f"{_loser_px*100:.1f}c  winner:{_winner_px*100:.1f}c  "
                                        f"drop:{_drop_from_ent*100:.1f}c"),
                                exit_phase="loser-stop")
                            result = sell_loser(LOSER_STOP_PRICE, "LoserStop")
                            if result:
                                in_position = False; break

                    # STATE 3: WINNER MONITORING (after loser sold)
                    # Check winner profit target, ceiling exit, and WINNER STOP-LOSS.
                    elif _already_partial:
                        with state_locks[asset]:
                            _w_tok  = states[asset].get("partial_winner_token", "")
                            _w_sh   = states[asset].get("partial_winner_shares", 0.0)
                            _w_cost = states[asset].get("partial_winner_cost", 0.0)
                            _locked = states[asset].get("partial_pnl_locked", 0.0)
                        _w_px    = yes_price if _w_tok == yes_token else no_price
                        _pnl_now = _locked + (_w_sh * _w_px - _w_cost)

                        # WINNER STOP-LOSS: if winner reverses back below WINNER_STOP_LOSS_PRICE,
                        # sell it immediately. This is the key protection against the -$23 scenario:
                        # loser sold at 20c, winner at 80c, then winner collapses to $0.
                        # At 55c we still recover most of the winner's cost basis.
                        if _w_px <= WINNER_STOP_LOSS_PRICE and _w_sh > 0:
                            print(f"\n  [{asset}] WINNER-STOP: winner reversed to "
                                  f"{_w_px*100:.1f}c <= {WINNER_STOP_LOSS_PRICE*100:.0f}c — selling now")
                            update_state(asset,
                                status=f"WINNER-STOP: reversal to {_w_px*100:.1f}c — cutting loss",
                                exit_phase="winner-stop")
                            _ws_ok = False
                            _ws_proc = 0.0
                            if DRY_RUN:
                                _ws_sim = _dry_sell(_w_px, _w_sh, 0.5, "WinnerStop")
                                print(f"  [{asset}] [DRY] {_ws_sim['reason']}")
                                if _ws_sim["success"]:
                                    _ws_proc = _ws_sim["proceeds"]
                                    _ws_ok   = True
                            else:
                                try:
                                    place_sell(client, _w_tok, _w_sh)
                                    _ws_proc = _w_sh * _w_px
                                    _ws_ok   = True
                                except Exception as _wse:
                                    print(f"  [{asset}] WinnerStop sell error: {_wse}")
                            if _ws_ok:
                                _ws_pnl = _locked + (_ws_proc - _w_cost)
                                print(f"  [{asset}] WinnerStop: P&L:{_ws_pnl:+.4f}")
                                with state_locks[asset]:
                                    for _rec in reversed(states[asset]["rounds"]):
                                        if _rec.get("outcome") == "pending":
                                            _rec["pnl_pending"] = round(_ws_proc - _w_cost, 4)
                                            _rec["pnl"]         = round(_ws_pnl, 2)
                                            _rec["outcome"]     = "win" if _ws_pnl >= 0 else "loss"
                                            _rec["exit_type"]   = _rec.get("exit_type", "?") + "+WinnerStop"
                                            _rec["winner_resolution_price"] = _w_px
                                            break
                                    states[asset]["total_pnl"] = round(
                                        states[asset]["total_pnl"] + _ws_pnl, 4)
                                    states[asset]["partial_exit"] = False
                                _outcome_ws = "win" if _ws_pnl >= 0 else "loss"
                                risk_mgr.record_round_result(asset, _ws_pnl, _outcome_ws)
                                _cl_ws = risk_mgr.get_consec_losses(asset)
                                if _outcome_ws == "loss" and _cl_ws >= CONSEC_LOSS_PAUSE:
                                    session_skip_next = True
                                update_state(asset,
                                    pnl_locked=round(_ws_pnl, 4),
                                    exit_phase="settled",
                                    status=f"WinnerStop settled @ {_w_px*100:.1f}c  P&L:{_ws_pnl:+.2f}",
                                )
                                with state_locks[asset]:
                                    for _ws_rec in reversed(states[asset]["rounds"]):
                                        if "+WinnerStop" in str(_ws_rec.get("exit_type", "")):
                                            th.save_round(_ws_rec)
                                            break
                                risk_mgr.release_slot(asset)
                                in_position = False
                                break

                        # WINNER PROFIT TARGET: sell when total P&L >= 7% of entry
                        _profit_target = total_cost * WINNER_PROFIT_PCT
                        _winner_ceiling_hit = _w_px >= WINNER_CEILING_EXIT

                        if (_pnl_now >= _profit_target and _pnl_now > 0 and _w_sh > 0) \
                                or _winner_ceiling_hit:
                            _reason = "WinnerProfit" if not _winner_ceiling_hit else "WinnerCeiling"
                            print(f"\n  [{asset}] {_reason}: P&L {_pnl_now:+.4f} "
                                  f"(target ${_profit_target:.2f})  "
                                  f"winner @ {_w_px*100:.1f}c")
                            update_state(asset,
                                status=f"{_reason}: selling winner @ {_w_px*100:.1f}c  P&L:{_pnl_now:+.3f}",
                                exit_phase="winner-profit")
                            _wp_sell_ok  = False
                            _wp_proceeds = 0.0
                            if DRY_RUN:
                                _wp_sim = _dry_sell(_w_px, _w_sh, 0.5, _reason)
                                print(f"  [{asset}] [DRY] {_wp_sim['reason']}")
                                if _wp_sim["success"]:
                                    _wp_proceeds = _wp_sim["proceeds"]
                                    _wp_sell_ok  = True
                            else:
                                try:
                                    place_sell(client, _w_tok, _w_sh)
                                    _wp_proceeds = _w_sh * _w_px
                                    _wp_sell_ok  = True
                                except Exception as _wpe:
                                    print(f"  [{asset}] {_reason} sell error: {_wpe}")

                            if _wp_sell_ok:
                                _wp_pnl = _locked + (_wp_proceeds - _w_cost)
                                print(f"  [{asset}] {_reason}: P&L:{_wp_pnl:+.4f}")
                                with state_locks[asset]:
                                    for _rec in reversed(states[asset]["rounds"]):
                                        if _rec.get("outcome") == "pending":
                                            _rec["pnl_pending"] = round(_wp_proceeds - _w_cost, 4)
                                            _rec["pnl"]         = round(_wp_pnl, 2)
                                            _rec["outcome"]     = "win" if _wp_pnl >= 0 else "loss"
                                            _rec["exit_type"]   = _rec.get("exit_type", "?") + f"+{_reason}"
                                            _rec["winner_resolution_price"] = _w_px
                                            break
                                    states[asset]["total_pnl"] = round(
                                        states[asset]["total_pnl"] + _wp_pnl, 4)
                                    states[asset]["partial_exit"] = False
                                _outcome_wp = "win" if _wp_pnl >= 0 else "loss"
                                risk_mgr.record_round_result(asset, _wp_pnl, _outcome_wp)
                                _cl_wp = risk_mgr.get_consec_losses(asset)
                                if _outcome_wp == "loss" and _cl_wp >= CONSEC_LOSS_PAUSE:
                                    session_skip_next = True
                                update_state(asset,
                                    pnl_locked=round(_wp_pnl, 4),
                                    exit_phase="settled",
                                    status=f"{_reason} settled @ {_w_px*100:.1f}c  P&L:{_wp_pnl:+.2f}",
                                )
                                with state_locks[asset]:
                                    for _wp_rec in reversed(states[asset]["rounds"]):
                                        if _wp_rec.get("winner_resolution_price") == _w_px:
                                            th.save_round(_wp_rec)
                                            break
                                risk_mgr.release_slot(asset)
                                in_position = False
                                break

                        update_state(asset,
                            status=f"Winner @ {_w_px*100:.1f}c — {mins_left:.1f}m left  "
                                   f"P&L:{_pnl_now:+.3f}  target:${_profit_target:.2f}",
                        )

                    time.sleep(PRICE_SCAN_INTERVAL)

                # ── POST-EXIT SETTLEMENT ──────────────────────────────────
                with state_locks[asset]:
                    _needs_settlement = states[asset].get("partial_exit", False)

                if _needs_settlement:
                    print(f"\n  [{asset}] Loser sold — waiting for winner resolution at expiry...")
                    update_state(asset,
                        in_position=True,
                        exit_phase="loser-sold",
                        status="Loser sold — waiting for winner to resolve at expiry",
                    )

                    _hard_deadline = end_time + 5 * 60

                    while True:
                        _now_s    = datetime.now(timezone.utc).timestamp()
                        _secs_rem = end_time - _now_s

                        if _now_s > _hard_deadline:
                            print(f"\n  [{asset}] Hard deadline — force-settling")
                            break
                        if _secs_rem <= 0:
                            break

                        try:
                            _wp_yes, _wp_no = get_both_prices(yes_token, no_token)
                            with state_locks[asset]:
                                _w_tok  = states[asset].get("partial_winner_token", "")
                                _w_sh   = states[asset].get("partial_winner_shares", 0.0)
                                _w_cost = states[asset].get("partial_winner_cost", 0.0)
                                _locked = states[asset].get("partial_pnl_locked", 0.0)
                            _w_px    = _wp_yes if _w_tok == yes_token else _wp_no
                            _pnl_now = _locked + (_w_sh * _w_px - _w_cost)

                            # WINNER STOP-LOSS: sell immediately if winner reverses
                            if _w_px <= WINNER_STOP_LOSS_PRICE and _w_sh > 0:
                                print(f"\n  [{asset}] WINNER-STOP (settlement): "
                                      f"winner reversed to {_w_px*100:.1f}c — selling")
                                update_state(asset,
                                    status=f"WINNER-STOP: reversal to {_w_px*100:.1f}c — cutting loss",
                                    exit_phase="winner-stop")
                                _ws2_ok = False; _ws2_proc = 0.0
                                if DRY_RUN:
                                    _ws2_sim = _dry_sell(_w_px, _w_sh, 0.5, "WinnerStop")
                                    print(f"  [{asset}] [DRY] {_ws2_sim['reason']}")
                                    if _ws2_sim["success"]:
                                        _ws2_proc = _ws2_sim["proceeds"]; _ws2_ok = True
                                else:
                                    try:
                                        place_sell(client, _w_tok, _w_sh)
                                        _ws2_proc = _w_sh * _w_px; _ws2_ok = True
                                    except Exception as _e:
                                        print(f"  [{asset}] WinnerStop sell error: {_e}")
                                if _ws2_ok:
                                    _ws2_pnl = _locked + (_ws2_proc - _w_cost)
                                    with state_locks[asset]:
                                        for _rec in reversed(states[asset]["rounds"]):
                                            if _rec.get("outcome") == "pending":
                                                _rec["pnl_pending"] = round(_ws2_proc - _w_cost, 4)
                                                _rec["pnl"]         = round(_ws2_pnl, 2)
                                                _rec["outcome"]     = "win" if _ws2_pnl >= 0 else "loss"
                                                _rec["exit_type"]   = _rec.get("exit_type","?") + "+WinnerStop"
                                                _rec["winner_resolution_price"] = _w_px
                                                break
                                        states[asset]["total_pnl"] = round(
                                            states[asset]["total_pnl"] + _ws2_pnl, 4)
                                        states[asset]["partial_exit"] = False
                                    _outcome_ws2 = "win" if _ws2_pnl >= 0 else "loss"
                                    risk_mgr.record_round_result(asset, _ws2_pnl, _outcome_ws2)
                                    _cl_ws2 = risk_mgr.get_consec_losses(asset)
                                    if _outcome_ws2 == "loss" and _cl_ws2 >= CONSEC_LOSS_PAUSE:
                                        session_skip_next = True
                                    update_state(asset,
                                        pnl_locked=round(_ws2_pnl, 4),
                                        exit_phase="settled",
                                        status=f"WinnerStop settled @ {_w_px*100:.1f}c  P&L:{_ws2_pnl:+.2f}",
                                    )
                                    th.save_round(_rec)
                                    break

                            # Winner profit target during post-exit wait
                            _profit_target = total_cost * WINNER_PROFIT_PCT
                            _winner_ceil_hit = _w_px >= WINNER_CEILING_EXIT

                            if (_pnl_now >= _profit_target and _pnl_now > 0 and _w_sh > 0) \
                                    or _winner_ceil_hit:
                                _reason = "WinnerProfit" if not _winner_ceil_hit else "WinnerCeiling"
                                print(f"\n  [{asset}] {_reason}: P&L {_pnl_now:+.4f}")
                                update_state(asset,
                                    status=f"{_reason}: selling @ {_w_px*100:.1f}c  P&L:{_pnl_now:+.3f}",
                                    exit_phase="winner-profit")
                                _wp2_ok  = False
                                _wp2_proc = 0.0
                                if DRY_RUN:
                                    _wp2_sim = _dry_sell(_w_px, _w_sh, 0.5, _reason)
                                    print(f"  [{asset}] [DRY] {_wp2_sim['reason']}")
                                    if _wp2_sim["success"]:
                                        _wp2_proc = _wp2_sim["proceeds"]
                                        _wp2_ok   = True
                                else:
                                    try:
                                        place_sell(client, _w_tok, _w_sh)
                                        _wp2_proc = _w_sh * _w_px
                                        _wp2_ok   = True
                                    except Exception as _e:
                                        print(f"  [{asset}] {_reason} sell error: {_e}")
                                if _wp2_ok:
                                    _wp2_pnl = _locked + (_wp2_proc - _w_cost)
                                    with state_locks[asset]:
                                        for _rec in reversed(states[asset]["rounds"]):
                                            if _rec.get("outcome") == "pending":
                                                _rec["pnl_pending"] = round(_wp2_proc - _w_cost, 4)
                                                _rec["pnl"]         = round(_wp2_pnl, 2)
                                                _rec["outcome"]     = "win" if _wp2_pnl >= 0 else "loss"
                                                _rec["exit_type"]   = _rec.get("exit_type","?") + f"+{_reason}"
                                                _rec["winner_resolution_price"] = _w_px
                                                break
                                        states[asset]["total_pnl"] = round(
                                            states[asset]["total_pnl"] + _wp2_pnl, 4)
                                        states[asset]["partial_exit"] = False
                                    _outcome2 = "win" if _wp2_pnl >= 0 else "loss"
                                    risk_mgr.record_round_result(asset, _wp2_pnl, _outcome2)
                                    _cl2 = risk_mgr.get_consec_losses(asset)
                                    if _outcome2 == "loss" and _cl2 >= CONSEC_LOSS_PAUSE:
                                        session_skip_next = True
                                    update_state(asset,
                                        pnl_locked=round(_wp2_pnl, 4),
                                        exit_phase="settled",
                                        status=f"{_reason} settled @ {_w_px*100:.1f}c  P&L:{_wp2_pnl:+.2f}",
                                    )
                                    th.save_round(_rec)
                                    break  # done, skip expiry settlement

                            update_state(asset,
                                up_price=_wp_yes, down_price=_wp_no,
                                pnl_current=round(_pnl_now, 4),
                                seconds_left=max(0, int(_secs_rem)),
                                end_time=end_time,
                                status=f"Winner @ {_w_px*100:.1f}c — {max(0,_secs_rem)/60:.1f}m left  "
                                       f"P&L:{_pnl_now:+.3f}  target:${_profit_target:.2f}",
                            )
                        except Exception as e:
                            print(f"  [{asset}] Settlement poll error: {e}")
                        time.sleep(PRICE_SCAN_INTERVAL)

                    # Fetch binary resolution and settle
                    print(f"\n  [{asset}] Expiry reached — fetching binary resolution...")
                    with state_locks[asset]:
                        _w_tok_final = states[asset].get("partial_winner_token", "")
                        _still_partial = states[asset].get("partial_exit", False)

                    if _still_partial:
                        _winner_final = get_binary_resolution_price(
                            _w_tok_final, fallback=1.0, max_wait=45.0)
                        print(f"  [{asset}] Winner token resolved to: {_winner_final:.2f}")
                        settle_round(_winner_final)

                    with state_locks[asset]:
                        _final_total    = states[asset].get("total_pnl", 0.0)
                        _rounds         = states[asset]["rounds"]
                        _last_round_pnl = _rounds[-1].get("pnl") or 0 if _rounds else 0
                    risk_mgr.release_slot(asset)
                    update_state(asset,
                        in_position=False, pnl_current=0,
                        yes_shares=0, no_shares=0,
                        partial_exit=False,
                        partial_sold_side="", partial_sold_price=0.0,
                        partial_winner_token="", partial_winner_shares=0.0,
                        partial_winner_cost=0.0,
                        exit_phase="settled", end_time=0,
                        pnl_locked=round(_last_round_pnl, 4),
                        status=f"Settled — round:{_last_round_pnl:+.2f}  total:${_final_total:.2f}",
                    )
                    in_position = False

            elif not in_position:
                if yes_token and no_token:
                    try:
                        _idle_yes, _idle_no = get_both_prices(yes_token, no_token)
                        update_state(asset,
                            up_price=_idle_yes, down_price=_idle_no,
                            seconds_left=max(0, int(end_time - datetime.now(timezone.utc).timestamp())),
                            end_time=end_time,
                        )

                        # ── SNIPER MODE ────────────────────────────────────────
                        # If either token hits 95c+, buy it and hold to expiry.
                        # This runs even when not in a normal two-sided position.
                        _sniper_px    = None
                        _sniper_token = None
                        _sniper_label = None
                        if _idle_yes >= SNIPER_THRESHOLD:
                            _sniper_px, _sniper_token, _sniper_label = _idle_yes, yes_token, "UP"
                        elif _idle_no >= SNIPER_THRESHOLD:
                            _sniper_px, _sniper_token, _sniper_label = _idle_no, no_token, "DN"

                        if (_sniper_px is not None
                                and sniper_trades_this_market < SNIPER_MAX_PER_MARKET):

                            # Risk gates for sniper
                            _s_risk_ok, _s_risk_reason = risk_mgr.can_enter(asset)
                            _s_bal_ok, _s_bal_now = risk_mgr.balance_ok()
                            _s_bal_sufficient = _s_bal_now >= SNIPER_MIN_BALANCE

                            if not _s_risk_ok:
                                print(f"  [{asset}] SNIPER blocked by risk gate: {_s_risk_reason}")
                            elif not _s_bal_sufficient:
                                print(f"  [{asset}] SNIPER blocked: balance ${_s_bal_now:.2f} "
                                      f"< ${SNIPER_MIN_BALANCE:.2f} minimum")
                            else:
                                _s_secs_left = end_time - datetime.now(timezone.utc).timestamp()
                                print(f"\n  [{asset}] *** SNIPER: {_sniper_label} @ "
                                      f"{_sniper_px*100:.1f}c  buying ${SNIPER_BUY_AMOUNT:.0f}  "
                                      f"{_s_secs_left/60:.1f}m left ***")

                                sniper_trades_this_market += 1
                                _s_shares = 0.0
                                _s_cost   = 0.0

                                if DRY_RUN:
                                    _s_sim = _dry_buy(_sniper_px, SNIPER_BUY_AMOUNT, 0.5, f"Sniper-{_sniper_label}")
                                    print(f"  [{asset}] [DRY] {_s_sim['reason']}")
                                    if _s_sim["success"]:
                                        _s_shares = _s_sim["shares"]
                                        _s_cost   = _s_sim["actual_cost"]
                                else:
                                    try:
                                        place_buy(client, _sniper_token, SNIPER_BUY_AMOUNT)
                                        _s_shares = SNIPER_BUY_AMOUNT / _sniper_px
                                        _s_cost   = SNIPER_BUY_AMOUNT
                                    except Exception as _se:
                                        print(f"  [{asset}] SNIPER buy error: {_se}")

                                if _s_shares > 0:
                                    risk_mgr.acquire_slot(asset)
                                    update_state(asset,
                                        status=f"SNIPER: holding {_sniper_label} "
                                               f"{_s_shares:.4f}sh @ {_sniper_px*100:.1f}c — "
                                               f"hold to expiry",
                                        exit_phase="sniper",
                                    )

                                    # ── Hold to expiry, monitoring for ceiling or reversal ──
                                    _s_entered = True
                                    while _s_entered:
                                        _s_now      = datetime.now(timezone.utc).timestamp()
                                        _s_secs_rem = end_time - _s_now

                                        if _s_secs_rem <= 0:
                                            # Expiry — resolve at binary price
                                            print(f"\n  [{asset}] SNIPER: expiry reached")
                                            _s_final = get_binary_resolution_price(
                                                _sniper_token, fallback=1.0, max_wait=30.0)
                                            _s_pnl = _s_shares * _s_final - _s_cost
                                            print(f"  [{asset}] SNIPER resolved @ "
                                                  f"{_s_final*100:.0f}c  P&L:{_s_pnl:+.4f}")
                                            _s_outcome = "win" if _s_pnl >= 0 else "loss"
                                            _s_rec = {
                                                "slug":             slug,
                                                "exit_type":        "Sniper-Expiry",
                                                "sold_side":        _sniper_label,
                                                "entry_total_cost": round(_s_cost, 4),
                                                "sniper_entry_px":  _sniper_px,
                                                "sniper_shares":    round(_s_shares, 4),
                                                "winner_resolution_price": _s_final,
                                                "pnl_locked":       0.0,
                                                "pnl_pending":      round(_s_pnl, 4),
                                                "pnl":              round(_s_pnl, 2),
                                                "outcome":          _s_outcome,
                                                "timestamp":        datetime.now().isoformat(),
                                            }
                                            with state_locks[asset]:
                                                states[asset]["rounds"].append(_s_rec)
                                                states[asset]["total_pnl"] = round(
                                                    states[asset]["total_pnl"] + _s_pnl, 4)
                                            th.save_round(_s_rec)
                                            risk_mgr.record_round_result(asset, _s_pnl, _s_outcome)
                                            risk_mgr.release_slot(asset)
                                            _cl_s = risk_mgr.get_consec_losses(asset)
                                            if _s_outcome == "loss" and _cl_s >= CONSEC_LOSS_PAUSE:
                                                session_skip_next = True
                                            update_state(asset,
                                                pnl_locked=round(_s_pnl, 4),
                                                exit_phase="settled",
                                                status=f"Sniper settled @ {_s_final*100:.0f}c  "
                                                       f"P&L:{_s_pnl:+.2f}",
                                            )
                                            _s_entered = False
                                            break

                                        # Live price check — sell early if reversal
                                        try:
                                            _s_cur_yes, _s_cur_no = get_both_prices(yes_token, no_token)
                                            _s_cur_px = _s_cur_yes if _sniper_label == "UP" else _s_cur_no
                                        except Exception:
                                            time.sleep(PRICE_SCAN_INTERVAL)
                                            continue

                                        _s_cur_val = _s_shares * _s_cur_px
                                        _s_cur_pnl = _s_cur_val - _s_cost

                                        # Sniper reversal stop: if token falls back below
                                        # SNIPER_THRESHOLD - 0.10 (i.e. below 85c), sell now.
                                        # At 85c we still capture most of the value.
                                        _s_reversal_floor = SNIPER_THRESHOLD - 0.10
                                        if _s_cur_px < _s_reversal_floor:
                                            print(f"\n  [{asset}] SNIPER REVERSAL: "
                                                  f"{_s_cur_px*100:.1f}c < "
                                                  f"{_s_reversal_floor*100:.0f}c — selling")
                                            _s_sell_ok = False
                                            _s_proc    = 0.0
                                            if DRY_RUN:
                                                _s_sell_sim = _dry_sell(_s_cur_px, _s_shares,
                                                                         0.5, "SniperReversal")
                                                print(f"  [{asset}] [DRY] {_s_sell_sim['reason']}")
                                                if _s_sell_sim["success"]:
                                                    _s_proc = _s_sell_sim["proceeds"]
                                                    _s_sell_ok = True
                                            else:
                                                try:
                                                    place_sell(client, _sniper_token, _s_shares)
                                                    _s_proc = _s_shares * _s_cur_px
                                                    _s_sell_ok = True
                                                except Exception as _sre:
                                                    print(f"  [{asset}] SNIPER sell error: {_sre}")
                                            if _s_sell_ok:
                                                _s_rev_pnl = _s_proc - _s_cost
                                                _s_outcome = "win" if _s_rev_pnl >= 0 else "loss"
                                                _s_rec = {
                                                    "slug":             slug,
                                                    "exit_type":        "Sniper-Reversal",
                                                    "sold_side":        _sniper_label,
                                                    "entry_total_cost": round(_s_cost, 4),
                                                    "sniper_entry_px":  _sniper_px,
                                                    "sniper_shares":    round(_s_shares, 4),
                                                    "winner_resolution_price": _s_cur_px,
                                                    "pnl_locked":       round(_s_rev_pnl, 4),
                                                    "pnl_pending":      0.0,
                                                    "pnl":              round(_s_rev_pnl, 2),
                                                    "outcome":          _s_outcome,
                                                    "timestamp":        datetime.now().isoformat(),
                                                }
                                                with state_locks[asset]:
                                                    states[asset]["rounds"].append(_s_rec)
                                                    states[asset]["total_pnl"] = round(
                                                        states[asset]["total_pnl"] + _s_rev_pnl, 4)
                                                th.save_round(_s_rec)
                                                risk_mgr.record_round_result(asset, _s_rev_pnl, _s_outcome)
                                                risk_mgr.release_slot(asset)
                                                _cl_sr = risk_mgr.get_consec_losses(asset)
                                                if _s_outcome == "loss" and _cl_sr >= CONSEC_LOSS_PAUSE:
                                                    session_skip_next = True
                                                update_state(asset,
                                                    pnl_locked=round(_s_rev_pnl, 4),
                                                    exit_phase="settled",
                                                    status=f"Sniper-Reversal @ {_s_cur_px*100:.1f}c  "
                                                           f"P&L:{_s_rev_pnl:+.2f}",
                                                )
                                                _s_entered = False
                                                break

                                        update_state(asset,
                                            up_price=_s_cur_yes, down_price=_s_cur_no,
                                            seconds_left=max(0, int(_s_secs_rem)),
                                            pnl_current=round(_s_cur_pnl, 4),
                                            status=f"SNIPER {_sniper_label} @ "
                                                   f"{_s_cur_px*100:.1f}c  "
                                                   f"P&L:{_s_cur_pnl:+.3f}  "
                                                   f"{_s_secs_rem/60:.1f}m left",
                                        )
                                        print(f"  [{asset}] [SNIPER] {_sniper_label} "
                                              f"{_s_cur_px*100:.1f}c  "
                                              f"P&L:{_s_cur_pnl:+.3f}  "
                                              f"{_s_secs_rem/60:.1f}m left   ", end="\r")
                                        time.sleep(PRICE_SCAN_INTERVAL)

                    except Exception:
                        pass
                time.sleep(1)

        except requests.HTTPError as e:
            msg = f"API {e.response.status_code}: {e.response.text[:80]}"
            print(f"\n  [{asset}] {msg}")
            update_state(asset, status=msg)
            time.sleep(30)
        except Exception as e:
            import traceback
            print(f"\n  [{asset}] Error: {e}")
            traceback.print_exc()
            update_state(asset, status=f"Error: {e}")
            time.sleep(30)
