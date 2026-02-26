import time
from datetime import datetime, timezone
from bot.config import (
    DRY_RUN, ASSET_NAMES, BUY_AMOUNT,
    FUNDER_ADDRESS
)
from bot.state import states, state_locks, update_state
from bot.orders import _dry_sell, place_sell
from bot.data import get_token_price, get_both_prices

### EXIT LOGIC      ##
#####################
def try_exit(client, asset, yes_token, no_token, threshold, exit_label,
             yes_shares, no_shares,
             yes_entry_price: float = 0.0,
             no_entry_price:  float = 0.0,
             vol_score: float = 0.5) -> dict | None:
    """
    Sell only the LOSING side (the one below threshold).
    The winning side is left open to resolve at expiry.

    P&L accounting (corrected — no $1 assumption on the winner):
      pnl_locked   = proceeds from selling the loser NOW minus its cost basis
      pnl_pending  = current mark-to-market value of winner minus its cost basis
                     (uses the CURRENT winner price, not an assumed $1.00)
      pnl_total    = pnl_locked + pnl_pending

    The pending side will improve if the winner keeps running to $1, or it
    may slip — but we never overstate it by assuming full resolution.
    """
    # ── Share count guard — never sell what we don't own ────────────────
    # In live mode we re-fetch from chain below, but in dry-run we rely on
    # the values passed in. If BOTH are zero the position is already closed.
    if yes_shares <= 0 and no_shares <= 0:
        print(f"  [{asset}] [{exit_label}] SKIP: no shares to sell (yes:{yes_shares:.4f} no:{no_shares:.4f})")
        return None

    yes_price, no_price = get_both_prices(yes_token, no_token)
    update_state(asset, up_price=yes_price, down_price=no_price)
    print(f"  [{asset}] UP:{yes_price*100:.1f}c  DN:{no_price*100:.1f}c  need:{threshold*100:.1f}c")

    if yes_price >= threshold:
        sold_side      = "DOWN"
        loser_token    = no_token;    winner_token    = yes_token
        loser_price    = no_price;    winner_price    = yes_price
        loser_shares   = no_shares;   winner_shares   = yes_shares
        loser_cost     = (no_entry_price  * no_shares)  if no_entry_price  > 0 else BUY_AMOUNT
        winner_cost    = (yes_entry_price * yes_shares) if yes_entry_price > 0 else BUY_AMOUNT
    elif no_price >= threshold:
        sold_side      = "UP"
        loser_token    = yes_token;   winner_token    = no_token
        loser_price    = yes_price;   winner_price    = no_price
        loser_shares   = yes_shares;  winner_shares   = no_shares
        loser_cost     = (yes_entry_price * yes_shares) if yes_entry_price > 0 else BUY_AMOUNT
        winner_cost    = (no_entry_price  * no_shares)  if no_entry_price  > 0 else BUY_AMOUNT
    else:
        return None

    if not DRY_RUN:
        positions     = get_positions(FUNDER_ADDRESS)
        fetched_loser  = get_position_size(positions, loser_token)
        fetched_winner = get_position_size(positions, winner_token)
        if fetched_loser > 0:
            loser_shares  = fetched_loser
        if fetched_winner > 0:
            winner_shares = fetched_winner
        # If the loser position is already zero on chain, skip — already sold
        if loser_shares <= 0:
            print(f"  [{asset}] [{exit_label}] SKIP: loser position already zero on chain")
            return None

    if DRY_RUN:
        # Simulate the sell through the realism engine
        _sim = _dry_sell(loser_price, loser_shares, vol_score, exit_label)
        print(f"  [{asset}] [DRY] {_sim['reason']}")
        if not _sim["success"]:
            # FOK rejected — cannot exit right now, return None so caller retries
            print(f"  [{asset}] [{exit_label}] Sell FOK rejected — will retry next tick")
            return None
        proceeds_loser = _sim["proceeds"]
        _dry_sell_fee  = _sim["fee"]
        _dry_sell_slip = _sim["slippage_cost"]
    else:
        if loser_shares > 0:
            place_sell(client, loser_token, loser_shares)
        proceeds_loser = loser_shares * loser_price
        _dry_sell_fee  = 0.0
        _dry_sell_slip = 0.0

    print(f"  [{asset}] [{exit_label}] Sell {sold_side}: {loser_shares:.4f}sh @ {loser_price*100:.1f}c  "
          f"proceeds:${proceeds_loser:.4f}  cost_basis:${loser_cost:.4f}"
          + (f"  fee:${_dry_sell_fee:.4f}  slip:${_dry_sell_slip:.4f}" if DRY_RUN else ""))

    pnl_locked  = proceeds_loser - loser_cost
    pnl_pending = winner_shares * winner_price - winner_cost
    pnl_total   = pnl_locked + pnl_pending

    print(f"  [{asset}] P&L  locked:{pnl_locked:+.4f}  "
          f"pending(@ {winner_price*100:.1f}c):{pnl_pending:+.4f}  total:{pnl_total:+.4f}")

    return {
        "sold_side":       sold_side,
        "loser_token":     loser_token,
        "winner_token":    winner_token,
        "loser_price":     loser_price,
        "winner_price":    winner_price,
        "loser_shares":    loser_shares,
        "winner_shares":   winner_shares,
        "loser_cost":      loser_cost,
        "winner_cost":     winner_cost,
        "proceeds_loser":  proceeds_loser,
        "pnl_locked":      pnl_locked,
        "pnl_pending":     pnl_pending,
        "pnl_total":       pnl_total,
        "pnl_partial":     pnl_total,
        "both_sides":      False,
    }


def try_exit_best_side(client, asset, yes_token, no_token, exit_label,
                       yes_shares, no_shares,
                       yes_entry_price: float = 0.0,
                       no_entry_price:  float = 0.0) -> dict | None:
    """
    Sell only the side that is currently most profitable relative to its cost,
    and leave the other open to resolve (or be sold separately).

    "Most profitable" = highest (current_price - entry_price) per share,
    i.e. we sell whichever leg has gained the most from our entry.

    This is intentionally NOT a simultaneous both-side sell. One leg is sold
    now to lock its profit; the other remains open and its P&L is settled
    after the 15-minute window closes.

    Only called when BOTH sides are above BOTH_SIDE_SELL_MIN_SIDE_PRICE,
    meaning the market is genuinely bidirectional and both legs have value.
    """
    yes_price, no_price = get_both_prices(yes_token, no_token)
    update_state(asset, up_price=yes_price, down_price=no_price)

    # ── Share count guard ────────────────────────────────────────────────
    if yes_shares <= 0 and no_shares <= 0:
        print(f"  [{asset}] [BestSide] SKIP: no shares to sell")
        return None

    yes_cost = (yes_entry_price * yes_shares) if yes_entry_price > 0 else BUY_AMOUNT
    no_cost  = (no_entry_price  * no_shares)  if no_entry_price  > 0 else BUY_AMOUNT

    # Per-share gain vs entry: sell whichever side gained most
    yes_gain_per_share = yes_price - (yes_entry_price if yes_entry_price > 0 else yes_price)
    no_gain_per_share  = no_price  - (no_entry_price  if no_entry_price  > 0 else no_price)

    # Absolute $ gain per side (what we'd realise by selling now)
    yes_realised_gain = yes_shares * yes_price - yes_cost
    no_realised_gain  = no_shares  * no_price  - no_cost

    if yes_realised_gain >= no_realised_gain:
        # Sell UP — it's more profitable right now
        sell_side     = "UP"
        sell_token    = yes_token;  keep_token    = no_token
        sell_price    = yes_price;  keep_price    = no_price
        sell_shares   = yes_shares; keep_shares   = no_shares
        sell_cost     = yes_cost;   keep_cost     = no_cost
    else:
        # Sell DOWN — it's more profitable right now
        sell_side     = "DOWN"
        sell_token    = no_token;   keep_token    = yes_token
        sell_price    = no_price;   keep_price    = yes_price
        sell_shares   = no_shares;  keep_shares   = yes_shares
        sell_cost     = no_cost;    keep_cost     = yes_cost

    print(f"  [{asset}] [{exit_label}] BEST-SIDE SELL → {sell_side}")
    print(f"    Keep: {keep_shares:.4f}sh {('DOWN' if sell_side=='UP' else 'UP')} "
          f"@ {keep_price*100:.1f}c  (cost ${keep_cost:.4f}) — pending resolution")

    if DRY_RUN:
        _sim = _dry_sell(sell_price, sell_shares, 0.5, exit_label)
        print(f"  [{asset}] [DRY] {_sim['reason']}")
        if not _sim["success"]:
            print(f"  [{asset}] [{exit_label}] BestSide FOK rejected — will retry next tick")
            return None
        proceeds = _sim["proceeds"]
        print(f"  [{asset}] [DRY] BestSide proceeds after fee+slip: ${proceeds:.4f}")
    else:
        if sell_shares > 0:
            place_sell(client, sell_token, sell_shares)
        proceeds = sell_shares * sell_price

    pnl_sell  = proceeds - sell_cost
    print(f"    Sell: {sell_shares:.4f}sh @ {sell_price*100:.1f}c → proceeds:${proceeds:.4f}  "
          f"(cost ${sell_cost:.4f}  gain ${pnl_sell:+.4f})")

    return {
        "sold_side":      sell_side,
        "sell_token":     sell_token,
        "keep_token":     keep_token,
        "sell_price":     sell_price,
        "keep_price":     keep_price,
        "sell_shares":    sell_shares,
        "keep_shares":    keep_shares,
        "sell_cost":      sell_cost,
        "keep_cost":      keep_cost,
        "proceeds":       proceeds,
        "pnl_sell":       pnl_sell,       # realised now
        "both_sides":     False,          # only one side sold
    }


#####################
### ASSET BOT LOOP  ##
#####################

