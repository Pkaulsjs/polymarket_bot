import os
import json
import time
import threading
from datetime import datetime, timezone
from bot.config import (
    ASSET_NAMES, DAILY_LOSS_LIMIT, ASSET_LOSS_FLOOR,
    MAX_CORRELATED_POS, BALANCE_REFRESH_SECS, MIN_BALANCE_TO_ENTER, DRY_RUN
)
from bot.state import states, state_locks

###########################
### RISK MANAGER          ##
###########################

class RiskManager:
    """
    Single shared instance coordinating portfolio-level risk across all
    asset threads.  All public methods are thread-safe.

    Guards
    ──────
    1. Daily loss limit  — once all-asset cumulative P&L for the current UTC
       day falls to DAILY_LOSS_LIMIT, every thread stops entering new rounds
       until UTC midnight.  Open positions are held to expiry normally.

    2. Per-asset floor   — each asset has its own floor (ASSET_LOSS_FLOOR).
       Breaching it suspends that asset's entries; others continue.

    3. Correlation cap   — at most MAX_CORRELATED_POS assets may hold an
       open position simultaneously.  Threads acquire a slot on entry and
       release it on settlement.  Caps joint directional exposure on correlated
       crypto macro moves (BTC/ETH/SOL/XRP all dump together).

    4. Persistent consecutive losses — counters survive restarts via
       risk_state.json.  A losing streak can't be reset by restarting.

    5. Balance gate (live only) — balance is cached and refreshed in a
       background thread every BALANCE_REFRESH_SECS seconds so the trading
       hot-loop never blocks on a network call.
    """

    def __init__(self):
        self._lock           = threading.Lock()
        self._daily_pnl      = 0.0
        self._day_str        = self._today()
        self._halted         = False
        self._halt_reason    = ""
        self._asset_halted   = {a: False for a in ASSET_NAMES}
        self._positions_open = 0        # count of assets currently in-position
        self._consec_losses  = {a: 0 for a in ASSET_NAMES}
        self._balance        = 0.0
        self._balance_ts     = 0.0      # time.time() of last balance refresh
        self._file           = "risk_state.json"
        self._load()

    @staticmethod
    def _today() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _check_day_rollover(self):
        """Call under self._lock. Resets daily counters at UTC midnight."""
        today = self._today()
        if today != self._day_str:
            print(f"\n  [RISK] Day rollover {self._day_str}→{today} — "
                  f"resetting daily P&L and halts")
            self._day_str     = today
            self._daily_pnl   = 0.0
            self._halted      = False
            self._halt_reason = ""
            for a in ASSET_NAMES:
                self._asset_halted[a] = False
            self._save()

    # ── persistence ──────────────────────────────────────────────────────────
    def _load(self):
        if not os.path.exists(self._file):
            return
        try:
            with open(self._file) as f:
                d = json.load(f)
            if d.get("day") == self._today():   # only restore if same UTC day
                self._daily_pnl    = d.get("daily_pnl",   0.0)
                self._halted       = d.get("halted",       False)
                self._halt_reason  = d.get("halt_reason",  "")
                for a in ASSET_NAMES:
                    self._asset_halted[a]  = d.get("asset_halted",  {}).get(a, False)
                    self._consec_losses[a] = d.get("consec_losses", {}).get(a, 0)
                if self._halted:
                    print(f"  [RISK] Restored: HALTED — {self._halt_reason}")
                else:
                    cl = {a: v for a, v in self._consec_losses.items() if v}
                    msg = f"daily=${self._daily_pnl:.2f}"
                    if cl: msg += f"  consec={cl}"
                    print(f"  [RISK] Restored: {msg}")
        except Exception as e:
            print(f"  [RISK] State load failed: {e}")

    def _save(self):
        """Persist risk state to disk. Must be called under self._lock."""
        try:
            with open(self._file, "w") as f:
                json.dump({
                    "day":          self._day_str,
                    "daily_pnl":    round(self._daily_pnl, 4),
                    "halted":       self._halted,
                    "halt_reason":  self._halt_reason,
                    "asset_halted": dict(self._asset_halted),
                    "consec_losses":dict(self._consec_losses),
                }, f, indent=2)
        except Exception as e:
            print(f"  [RISK] State save failed: {e}")

    # ── round settlement notification ─────────────────────────────────────────
    def record_round_result(self, asset: str, pnl: float, outcome: str):
        """
        Call after every round settles (win/loss/bail/expiry).
        Updates daily P&L, consecutive-loss counter, and checks halt rules.
        """
        # Read asset P&L before acquiring self._lock to avoid nested
        # lock ordering (self._lock → state_locks[asset]) which risks deadlock
        # if trading threads hold state_locks and call risk_mgr methods.
        with state_locks[asset]:
            asset_pnl = states[asset].get("total_pnl", 0.0)

        with self._lock:
            self._check_day_rollover()
            self._daily_pnl = round(self._daily_pnl + pnl, 4)

            # Persistent consecutive-loss counter
            if outcome == "win":
                self._consec_losses[asset] = 0
            elif outcome == "loss":
                self._consec_losses[asset] += 1

            # ── Daily halt check ─────────────────────────────────────────
            if not self._halted and self._daily_pnl <= DAILY_LOSS_LIMIT:
                self._halted      = True
                self._halt_reason = (
                    f"Daily loss limit reached: portfolio P&L "
                    f"${self._daily_pnl:.2f} ≤ ${DAILY_LOSS_LIMIT:.2f}")
                print(f"\n  [RISK] *** DAILY HALT *** {self._halt_reason}")
                print(f"  [RISK]     All entries suspended until UTC midnight.")

            # ── Per-asset floor check ────────────────────────────────────
            if not self._asset_halted[asset]:
                if asset_pnl <= ASSET_LOSS_FLOOR:
                    self._asset_halted[asset] = True
                    print(f"  [RISK] [{asset}] Asset floor breached — "
                          f"P&L ${asset_pnl:.2f} ≤ ${ASSET_LOSS_FLOOR:.2f}. "
                          f"{asset} entries suspended.")

            self._save()

    # ── entry permission ──────────────────────────────────────────────────────
    def can_enter(self, asset: str) -> tuple[bool, str]:
        """
        Returns (allowed, reason).  Call before committing to a buy.
        Checks: day rollover → daily halt → asset floor → correlation cap.
        """
        # Read asset P&L before acquiring self._lock to avoid nested lock ordering.
        with state_locks[asset]:
            apnl = states[asset].get("total_pnl", 0.0)

        with self._lock:
            self._check_day_rollover()
            if self._halted:
                return False, f"Daily halt — {self._halt_reason}"
            if self._asset_halted[asset]:
                return False, (f"{asset} asset floor — P&L ${apnl:.2f} "
                               f"≤ ${ASSET_LOSS_FLOOR:.2f}")
            if self._positions_open >= MAX_CORRELATED_POS:
                return False, (f"Correlation cap — {self._positions_open}/"
                               f"{MAX_CORRELATED_POS} assets in-position")
            return True, "ok"

    # ── position slot management ──────────────────────────────────────────────
    def acquire_slot(self, asset: str):
        """Call when a position is opened (after can_enter returns True)."""
        with self._lock:
            self._positions_open += 1

    def release_slot(self, asset: str):
        """Call when a round ends for any reason."""
        with self._lock:
            self._positions_open = max(0, self._positions_open - 1)

    # ── balance cache ─────────────────────────────────────────────────────────
    def update_balance(self, balance: float):
        with self._lock:
            self._balance    = balance
            self._balance_ts = time.time()

    def balance_ok(self) -> tuple[bool, float]:
        """Returns (sufficient, balance).  Always True in DRY_RUN."""
        with self._lock:
            if DRY_RUN:
                return True, self._balance
            return self._balance >= MIN_BALANCE_TO_ENTER, self._balance

    def balance_is_stale(self) -> bool:
        with self._lock:
            return (time.time() - self._balance_ts) > BALANCE_REFRESH_SECS

    # ── consec-loss accessor ──────────────────────────────────────────────────
    def get_consec_losses(self, asset: str) -> int:
        with self._lock:
            return self._consec_losses[asset]

    # ── dashboard snapshot ────────────────────────────────────────────────────
    def snapshot(self) -> dict:
        with self._lock:
            used_pct = 0.0
            if DAILY_LOSS_LIMIT < 0:
                used_pct = max(0.0, min(1.0,
                               self._daily_pnl / DAILY_LOSS_LIMIT))
            return {
                "daily_pnl":      round(self._daily_pnl, 2),
                "daily_limit":    DAILY_LOSS_LIMIT,
                "daily_used_pct": round(used_pct, 3),
                "halted":         self._halted,
                "halt_reason":    self._halt_reason,
                "asset_halted":   dict(self._asset_halted),
                "asset_floor":    ASSET_LOSS_FLOOR,
                "consec_losses":  dict(self._consec_losses),
                "positions_open": self._positions_open,
                "max_corr_pos":   MAX_CORRELATED_POS,
                "balance":        round(self._balance, 2),
                "min_balance":    MIN_BALANCE_TO_ENTER,
            }


# Shared singleton — all asset threads reference this
risk_mgr = RiskManager()

# Module-level lock for serialising /api/state reads.
# threading.Lock() created inline per-request gives a fresh lock every call
# and never serialises anything — this shared instance fixes that.
_api_state_lock = threading.Lock()


#####################
