import os
import json
import time
import math
from bot.config import PRICE_SCAN_INTERVAL

class MomentumFilter:
    """
    Tracks a rolling window of dominant-side prices to determine whether the
    leading side is genuinely accelerating or just noise.

    Signals returned:
      direction  – "up", "down", or "none"
      strength   – float [0..1]; fraction of ticks showing the dominant move
      accel      – True when the last two deltas both point in the same direction
                   and the second is larger (accelerating)
      signal     – True when strength >= 0.60
    """

    def __init__(self):
        self._prices: list[float] = []
        self._times:  list[float] = []   # wall-clock times of each push

    def push(self, yes_price: float, no_price: float):
        dominant = max(yes_price, no_price)
        now = time.time()
        self._prices.append(dominant)
        self._times.append(now)
        if len(self._prices) > 6:
            self._prices.pop(0)
            self._times.pop(0)

    def analyse(self, yes_price: float, no_price: float) -> dict:
        """Return momentum dict; call after push()."""
        direction = "up" if yes_price >= no_price else "down"

        # Discard stale ticks (older than 6 * PRICE_SCAN_INTERVAL * 3)
        # This prevents stale data from a slow API call or scan pause contaminating signal.
        _stale_cutoff = time.time() - 6 * PRICE_SCAN_INTERVAL * 3
        while self._times and self._times[0] < _stale_cutoff:
            self._prices.pop(0)
            self._times.pop(0)

        if len(self._prices) < 2:
            return {"direction": direction, "strength": 0.0, "accel": False, "signal": False}

        deltas  = [self._prices[i+1] - self._prices[i] for i in range(len(self._prices) - 1)]

        # Fraction of ticks moving in the dominant direction (price rising)
        pos_ticks = sum(1 for d in deltas if d > 0)
        neg_ticks = sum(1 for d in deltas if d < 0)
        n = len(deltas)

        if direction == "up":
            strength = pos_ticks / n
        else:
            strength = neg_ticks / n

        # Acceleration: last delta larger than second-to-last in same direction
        accel = False
        if len(deltas) >= 2:
            d_last = deltas[-1]
            d_prev = deltas[-2]
            if direction == "up"  and d_last > 0 and d_prev > 0 and d_last > d_prev:
                accel = True
            elif direction == "down" and d_last < 0 and d_prev < 0 and abs(d_last) > abs(d_prev):
                accel = True

        signal = strength >= 0.60

        return {
            "direction": direction,
            "strength":  round(strength, 3),
            "accel":     accel,
            "signal":    signal,
        }

    def reset(self):
        self._prices.clear()
        self._times.clear()


#######################################
### RL-WEIGHTED CONVICTION ENGINE     ##
#######################################
class ConvictionEngine:
    """
    Computes a composite conviction score [0..1] from five signals:
      price     – how far the dominant side is above 0.5
      body      – candle body ratio (directional commitment)
      vol       – volatility score (low vol → cleaner markets)
      time      – time-phase urgency multiplier
      momentum  – from MomentumFilter

    Signal weights are stored per-context and updated via a TD-style RL rule
    after each round: signals that contributed to positive-reward exits get
    higher weights; signals that led to losses get down-weighted.

    The engine also exposes:
      score()                – current conviction [0..1]
      should_exit()          – score >= 0.62
      should_confident_lock()– score >= 0.82 (pre-threshold exit)
      record_outcome()       – update weights from round result
    """

    SIGNAL_NAMES = ["price", "body", "vol", "time", "momentum"]
    WEIGHT_FILE_SUFFIX = "_conv_weights.json"

    def __init__(self, asset: str):
        self.asset        = asset
        self.weight_file  = f"conv_weights_{asset.lower()}.json"
        # ctx → list of weights (one per signal), kept normalised
        self._ctx_weights: dict[str, list[float]] = {}
        self._last_ctx    = "unknown"
        self._last_score  = 0.0
        self._last_signals: dict[str, float] = {}
        self._load()

    # ── persistence ───────────────────────────────────────────────────────

    def _load(self):
        if not os.path.exists(self.weight_file):
            return
        try:
            with open(self.weight_file) as f:
                self._ctx_weights = json.load(f)
            print(f"  [{self.asset}] ConvictionEngine loaded weights for "
                  f"{len(self._ctx_weights)} contexts")
        except Exception as e:
            print(f"  [{self.asset}] ConvictionEngine weight load failed: {e}")

    def _save(self):
        try:
            with open(self.weight_file, "w") as f:
                json.dump(self._ctx_weights, f, indent=2)
        except Exception as e:
            print(f"  [{self.asset}] ConvictionEngine weight save failed: {e}")

    # ── context key ───────────────────────────────────────────────────────

    @staticmethod
    def _ctx(body: float, seconds_left: float, vol_score: float) -> str:
        if body < 0.10:   b = "small"
        elif body < 0.25: b = "med"
        else:             b = "large"

        if seconds_left > 10 * 60: t = "early"
        elif seconds_left > 3 * 60: t = "mid"
        else:                       t = "late"

        if vol_score < 0.25:   v = "calm"
        elif vol_score > 0.60: v = "volatile"
        else:                             v = "normal"

        return f"{b}_{t}_{v}"

    def _get_weights(self, ctx: str) -> list[float]:
        if ctx not in self._ctx_weights:
            self._ctx_weights[ctx] = list([0.35, 0.25, 0.15, 0.10, 0.15])
        return self._ctx_weights[ctx]

    @staticmethod
    def _normalise(weights: list[float]) -> list[float]:
        total = sum(weights)
        if total <= 0:
            return list([0.35, 0.25, 0.15, 0.10, 0.15])
        normed = [w / total for w in weights]
        # Clip to bounds and re-normalise once
        clipped = [max(0.04, min(0.55, w)) for w in normed]
        total2 = sum(clipped)
        return [w / total2 for w in clipped]

    # ── signal computation ────────────────────────────────────────────────

    @staticmethod
    def _price_signal(dominant: float) -> float:
        """How far above 0.5 is the dominant price? Mapped to [0..1]."""
        return max(0.0, min(1.0, (dominant - 0.50) / 0.50))

    @staticmethod
    def _body_signal(body_ratio: float) -> float:
        """Candle body ratio → [0..1]."""
        return max(0.0, min(1.0, body_ratio / 0.40))

    @staticmethod
    def _vol_signal(vol_score: float) -> float:
        """
        Lower volatility → cleaner, more reliable price moves.
        Maps vol_score so that calm = high signal, volatile = lower signal.
        """
        return max(0.0, min(1.0, 1.0 - vol_score * 0.6))

    @staticmethod
    def _time_signal(seconds_left: float) -> float:
        """
        Time pressure: urgency ramps up as expiry approaches.
        Early in market = low time signal; last 3 min = high.
        """
        total = 15 * 60
        elapsed_frac = max(0.0, min(1.0, 1.0 - seconds_left / total))
        return elapsed_frac ** 1.5   # convex — ramps fast near end

    @staticmethod
    def _momentum_signal(momentum: dict) -> float:
        """Momentum strength, boosted if accelerating."""
        strength = momentum.get("strength", 0.0)
        if momentum.get("accel"):
            strength = min(1.0, strength + 0.08)
        return strength

    # ── main scoring interface ────────────────────────────────────────────

    def score(self,
              yes_price: float,
              no_price: float,
              candle: dict,
              seconds_left: float,
              momentum: dict) -> tuple[float, dict, str]:
        """
        Returns (conviction_score, signal_dict, context_key).
        Also caches last values for record_outcome().
        """
        dominant    = max(yes_price, no_price)
        body        = candle.get("body_ratio", 0.0)
        vol_score   = candle.get("vol_score",  0.5)

        ctx     = self._ctx(body, seconds_left, vol_score)
        weights = self._normalise(self._get_weights(ctx))

        signals = {
            "price":    self._price_signal(dominant),
            "body":     self._body_signal(body),
            "vol":      self._vol_signal(vol_score),
            "time":     self._time_signal(seconds_left),
            "momentum": self._momentum_signal(momentum),
        }

        conviction = sum(
            weights[i] * signals[name]
            for i, name in enumerate(self.SIGNAL_NAMES)
        )
        conviction = round(max(0.0, min(1.0, conviction)), 4)

        self._last_ctx     = ctx
        self._last_score   = conviction
        self._last_signals = signals
        self._ctx_weights[ctx] = weights   # store normalised copy

        return conviction, signals, ctx

    def should_exit(self, conviction: float) -> bool:
        return conviction >= 0.62

    def should_confident_lock(self, conviction: float, pnl_now: float) -> bool:
        """True only if score is very high AND current round P&L is already positive."""
        return conviction >= 0.82 and pnl_now > 0

    # ── RL weight update (TD-style) ───────────────────────────────────────

    def record_outcome(self, reward: float, signals_used: dict, ctx: str):
        """
        Update per-context signal weights using a multiplicative TD rule.
        Signals that were high during a positive-reward exit get reinforced.
        Signals that were high during a negative-reward exit get shrunk.
        """
        if ctx not in self._ctx_weights:
            return

        weights = list(self._ctx_weights[ctx])   # work on a copy

        for i, name in enumerate(self.SIGNAL_NAMES):
            sig_val = signals_used.get(name, 0.0)
            # Gradient: signal contribution aligned with reward direction
            gradient = reward * sig_val              # in [-1.5..1.5] × [0..1]
            weights[i] = weights[i] + 0.08 * gradient
            weights[i] = max(0.04, weights[i])  # hard floor

        self._ctx_weights[ctx] = self._normalise(weights)
        self._save()

        print(f"  [{self.asset}] ConvEng weights updated  ctx:{ctx}  "
              f"reward:{reward:+.3f}  "
              + "  ".join(f"{n}:{self._ctx_weights[ctx][i]:.3f}"
                          for i, n in enumerate(self.SIGNAL_NAMES)))


#####################
