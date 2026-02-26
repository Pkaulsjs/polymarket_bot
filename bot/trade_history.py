import os
import json
import threading
from datetime import datetime
from bot.config import ASSET_NAMES, BUY_AMOUNT
from bot.state import state_locks

class TradeHistory:
    """
    Persists completed trade rounds to a per-asset JSON file so that history
    survives bot restarts.  Each round is stored exactly once — after it is
    fully settled (outcome != 'pending').

    Enrichment fields added on save (if not already present):
      roi_pct        – round P&L as % of entry cost
      hold_secs      – seconds the position was held (15m - seconds_at_exit)
      market_dir     – candle direction at entry: "bullish" / "bearish" / "neutral"
      skew_at_entry  – |yes_price - no_price| at entry (market opinion strength)
      session_id     – ISO date string for grouping by session/day
    """

    def __init__(self, asset: str):
        self.asset    = asset
        self.filepath = f"trade_history_{asset.lower()}.json"
        self._lock    = threading.Lock()
        self._saved_slugs: set[str] = set()  # slugs+timestamp already on disk
        self.history: list[dict]   = []
        self._load()

    def _load(self):
        if not os.path.exists(self.filepath):
            return
        try:
            with open(self.filepath, "r") as f:
                data = json.load(f)
            if not isinstance(data, list):
                print(f"  [{self.asset}] TradeHistory: unexpected format in {self.filepath} — ignoring")
                return
            self.history = data
            # Build set of already-saved trade identifiers (slug + timestamp)
            for r in self.history:
                self._saved_slugs.add(self._key(r))
            print(f"  [{self.asset}] TradeHistory: loaded {len(self.history)} past trades from {self.filepath}")
        except Exception as e:
            print(f"  [{self.asset}] TradeHistory load failed: {e}")
            self.history = []

    @staticmethod
    def _key(r: dict) -> str:
        return f"{r.get('slug','')}__{r.get('timestamp','')}"

    @staticmethod
    def _enrich(r: dict) -> dict:
        """Add derived/calculated fields to a completed round record."""
        enriched = dict(r)

        # ROI %: round P&L / total entry cost
        pnl  = enriched.get("pnl") or 0.0
        cost = enriched.get("entry_total_cost") or (BUY_AMOUNT * 2)
        enriched.setdefault("roi_pct", round(pnl / cost * 100, 2) if cost else 0.0)

        # Hold duration: 15 min window minus seconds_at_exit
        secs_at_exit = enriched.get("seconds_at_exit") or 0
        enriched.setdefault("hold_secs", max(0, int(15 * 60 - secs_at_exit)))

        # Market direction at entry derived from candle body
        body = enriched.get("candle_body_ratio") or 0.0
        up_p = enriched.get("entry_up_price") or 0.5
        dn_p = enriched.get("entry_dn_price") or 0.5
        if body >= 0.12:
            enriched.setdefault("market_dir", "bullish" if up_p >= dn_p else "bearish")
        else:
            enriched.setdefault("market_dir", "neutral")

        # Market skew at entry (how biased the market was)
        enriched.setdefault("skew_at_entry", round(abs(up_p - dn_p), 4))

        # Session date (UTC) for grouping
        ts = enriched.get("timestamp", "")
        try:
            day = ts[:10]  # "YYYY-MM-DD"
        except Exception:
            day = datetime.utcnow().strftime("%Y-%m-%d")
        enriched.setdefault("session_id", day)

        return enriched

    def save_round(self, r: dict):
        """Persist a completed (non-pending) round.  Idempotent."""
        if r.get("outcome") in ("pending", None):
            return  # not ready yet
        key = self._key(r)
        with self._lock:
            if key in self._saved_slugs:
                return  # already saved
            enriched = self._enrich(r)
            self.history.append(enriched)
            self._saved_slugs.add(key)
            try:
                with open(self.filepath, "w") as f:
                    json.dump(self.history, f, indent=2)
            except Exception as e:
                print(f"  [{self.asset}] TradeHistory save failed: {e}")

    def all_rounds(self) -> list[dict]:
        """Return all persisted rounds (thread-safe snapshot)."""
        with self._lock:
            return list(self.history)


# One TradeHistory instance per asset — created at module level so the
# dashboard server can access them without needing a reference to the
# per-asset thread.
# Pre-populated with None so the HTTP handler can check `is not None`
# without risking a dict-size-change race during thread startup.
trade_histories: dict[str, TradeHistory | None] = {a: None for a in ASSET_NAMES}


