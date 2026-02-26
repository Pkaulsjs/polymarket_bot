import os
import json
import math
import time
import threading
from datetime import datetime
from bot.config import (
    ASSET_NAMES, ASSETS, BUY_AMOUNT
)
from bot.state import update_state

### ML ENGINE       ##
#####################
class MLEngine:
    """
    Per-asset Thompson Sampling contextual bandit.
    Identical logic for all assets; each uses its own ml_file.
    """
    EXIT_ACTIONS  = [0.83, 0.86, 0.89, 0.92, 0.95]
    EARLY_ACTIONS = [0.90, 0.93, 0.96, 0.98]
    ALPHA0 = 1.5
    BETA0  = 1.5

    def __init__(self, asset: str):
        self.asset        = asset
        self.ml_file      = ASSETS[asset]["ml_file"]
        self.rounds       = []
        self.exit_thresh  = 0.88
        self.early_thresh = 0.93
        self.body_min     = 0.08
        self.adapted      = False
        self.adapt_count  = 0
        self.ts_exit      = {}
        self.ts_early     = {}
        self.exit_type_stats   = {}
        self.body_filter_stats = {}
        self._load()

    @staticmethod
    def body_bucket(ratio: float) -> str:
        if ratio < 0.05:  return "tiny"
        if ratio < 0.10:  return "small"
        if ratio < 0.20:  return "medium"
        if ratio < 0.30:  return "large"
        return "huge"

    @staticmethod
    def phase_bucket(seconds_left: float) -> str:
        if seconds_left > 10 * 60: return "early"
        if seconds_left >  5 * 60: return "mid"
        if seconds_left >  2 * 60: return "late"
        return "final"

    @staticmethod
    def hour_bucket() -> str:
        """UTC hour → trading session bucket. Polymarket is global but volume
        clusters around US open (13-17 UTC) and Asian overlap (0-4 UTC)."""
        h = datetime.utcnow().hour
        if   0 <= h <  5: return "asia"
        elif 9 <= h < 13: return "euopen"
        elif 13 <= h < 18: return "usopen"
        else:              return "offpeak"

    def context(self, body: float, secs: float) -> str:
        return f"{self.body_bucket(body)}_{self.phase_bucket(secs)}_{self.hour_bucket()}"

    def _ts_get(self, table: dict, ctx: str, action: float) -> list:
        key = f"{ctx}|{action}"
        if key not in table:
            table[key] = [self.ALPHA0, self.BETA0]
        return table[key]

    def _ts_select(self, table: dict, ctx: str, actions: list) -> float:
        import random
        best_sample = -1.0
        best_action = actions[len(actions) // 2]
        for a in actions:
            ab = self._ts_get(table, ctx, a)
            alpha, beta = ab[0], ab[1]
            g1 = sum(-math.log(max(random.random(), 1e-10)) for _ in range(int(alpha * 2))) / (alpha * 2)
            g2 = sum(-math.log(max(random.random(), 1e-10)) for _ in range(int(beta  * 2))) / (beta  * 2)
            sample = g1 / max(g1 + g2, 1e-10)
            if sample > best_sample:
                best_sample = sample
                best_action = a
        return best_action

    def _ts_update(self, table: dict, ctx: str, action: float, reward: float):
        ab = self._ts_get(table, ctx, action)
        p  = max(0.0, min(1.0, (reward + 1.5) / 3.0))
        strength = abs(reward) * 2.0 + 0.5
        ab[0] += p * strength
        ab[1] += (1.0 - p) * strength

    def _load(self):
        if not os.path.exists(self.ml_file):
            return
        try:
            with open(self.ml_file) as f:
                data = json.load(f)
            self.rounds            = data.get("rounds",            [])
            self.exit_thresh       = data.get("exit_thresh",       0.88)
            self.early_thresh      = data.get("early_thresh",      0.93)
            self.body_min          = data.get("body_min",          0.08)
            self.adapted           = data.get("adapted",           False)
            self.adapt_count       = data.get("adapt_count",       0)
            self.ts_exit           = data.get("ts_exit",           {})
            self.ts_early          = data.get("ts_early",          {})
            self.exit_type_stats   = data.get("exit_type_stats",   {})
            self.body_filter_stats = data.get("body_filter_stats", {})
            print(f"  [{self.asset}] ML loaded: {len(self.rounds)} rounds  "
                  f"exit:{self.exit_thresh*100:.1f}c  body:{self.body_min*100:.1f}%")
        except Exception as e:
            print(f"  [{self.asset}] ML load failed: {e} — fresh start")

    def _save(self):
        try:
            with open(self.ml_file, "w") as f:
                json.dump({
                    "rounds":            self.rounds,
                    "exit_thresh":       self.exit_thresh,
                    "early_thresh":      self.early_thresh,
                    "body_min":          self.body_min,
                    "adapted":           self.adapted,
                    "adapt_count":       self.adapt_count,
                    "ts_exit":           self.ts_exit,
                    "ts_early":          self.ts_early,
                    "exit_type_stats":   self.exit_type_stats,
                    "body_filter_stats": self.body_filter_stats,
                    "last_updated":      datetime.now().isoformat(),
                }, f, indent=2)
        except Exception as e:
            print(f"  [{self.asset}] ML save failed: {e}")

    def _compute_reward(self, r: dict) -> float:
        """
        Pure P&L-driven reward. Normalised to [-1.5, +1.5].
        Target = 20% ROI per round ($2 on $10) = 1.0 reward.
        Going to expiry without exit gets a mild penalty because
        the loser recovered nothing — any exit above 55c dominant
        beats expiry. Reversal bails get partial credit for limiting loss.
        """
        outcome   = r.get("outcome", "")
        pnl       = float(r.get("pnl") or 0)
        secs_left = float(r.get("seconds_at_exit") or 0)
        cost      = float(r.get("entry_total_cost") or BUY_AMOUNT * 2)

        # ROI-normalised score: $2 profit on $10 cost = +1.0
        roi       = pnl / max(cost, 0.01)
        pnl_score = max(-1.5, min(1.5, roi / 0.20))

        # Small bonus for early exits (market was clear, less exposure time)
        if secs_left > 6 * 60:   time_bonus =  0.3
        elif secs_left > 3 * 60: time_bonus =  0.1
        elif secs_left > 0:      time_bonus =  0.0
        else:                    time_bonus = -0.2   # held to expiry

        reward = pnl_score + time_bonus
        return round(max(-1.5, min(1.5, reward)), 4)

    def choose_thresholds(self, body: float, seconds_left: float) -> tuple[float, float]:
        ctx = self.context(body, seconds_left)

        chosen_exit  = self._ts_select(self.ts_exit,  ctx, self.EXIT_ACTIONS)
        chosen_early = self._ts_select(self.ts_early, ctx, self.EARLY_ACTIONS)

        new_exit  = self.exit_thresh  + 0.40 * (chosen_exit  - self.exit_thresh)
        new_early = self.early_thresh + 0.40 * (chosen_early - self.early_thresh)

        new_exit  = round(max(0.75,       min(0.96,       new_exit)),  4)
        new_early = round(max(0.93, min(0.93, new_early)), 4)

        self.exit_thresh  = new_exit
        self.early_thresh = new_early
        return new_exit, new_early

    def record_round(self, r: dict):
        enriched = dict(r)
        if "exit_thresh_used"  not in enriched: enriched["exit_thresh_used"]  = self.exit_thresh
        if "early_thresh_used" not in enriched: enriched["early_thresh_used"] = self.early_thresh
        if "body_min_used"     not in enriched: enriched["body_min_used"]     = self.body_min
        if "timestamp"         not in enriched: enriched["timestamp"]         = datetime.now().isoformat()

        reward = self._compute_reward(enriched)
        enriched["reward"] = reward
        self.rounds.append(enriched)

        body = float((r.get("body_pct") or "0%").replace("%","")) / 100
        secs = float(r.get("seconds_at_exit", 5 * 60) or 5 * 60)
        ctx  = self.context(body, secs)
        bb   = self.body_bucket(body)

        self._ts_update(self.ts_exit,  ctx, float(enriched["exit_thresh_used"]),  reward)
        self._ts_update(self.ts_early, ctx, float(enriched["early_thresh_used"]), reward)

        etype = r.get("exit_type", "unknown")
        if etype not in self.exit_type_stats:
            self.exit_type_stats[etype] = [0, 0]
        self.exit_type_stats[etype][1] += 1
        if r.get("outcome") == "win":
            self.exit_type_stats[etype][0] += 1

        if bb not in self.body_filter_stats:
            self.body_filter_stats[bb] = [0.0, 0]
        self.body_filter_stats[bb][0] += reward
        self.body_filter_stats[bb][1] += 1

        self._adapt_body_filter()
        self.adapted      = True
        self.adapt_count += 1
        self._save()

        s = self.summary()
        update_state(self.asset,
            ml_exit_thresh      = self.exit_thresh,
            ml_early_thresh     = self.early_thresh,
            ml_body_min         = self.body_min,
            ml_adapt_count      = self.adapt_count,
            ml_rounds           = s["traded_rounds"],
            ml_adapted          = True,
            ml_rounds_to_adapt  = 0,
            ml_mean_reward      = s["mean_reward"],
            ml_ctx_performance  = s["ctx_performance"],
        )

        traded = [x for x in self.rounds if x.get("outcome") != "skip"]
        print(f"  [{self.asset}] ML #{len(traded):3d}  reward:{reward:+.4f}  "
              f"exit:{self.exit_thresh*100:.2f}c  ctx:{ctx}  adaptations:{self.adapt_count}")

    def _adapt_body_filter(self):
        small_stats = self.body_filter_stats.get("small", [0.0, 0])
        if small_stats[1] >= 5:
            small_mean = small_stats[0] / small_stats[1]
            if small_mean < -0.3:
                new_min = min(self.body_min + 0.003, 0.15)
                if new_min != self.body_min:
                    self.body_min = round(new_min, 4)
            elif small_mean > 0.3 and self.body_min > 0.05:
                new_min = max(self.body_min - 0.002, 0.03)
                if new_min != self.body_min:
                    self.body_min = round(new_min, 4)

    def summary(self) -> dict:
        traded  = [r for r in self.rounds if r.get("outcome") not in ("skip",)]
        wins    = [r for r in traded if r.get("outcome") == "win"]
        rewards = [r["reward"] for r in traded if r.get("reward") is not None]
        ctx_perf = {}
        for r in traded:
            body = float((r.get("body_pct") or "0%").replace("%","")) / 100
            ctx  = self.body_bucket(body)
            rw   = r.get("reward", 0) or 0
            ctx_perf.setdefault(ctx, []).append(rw)
        return {
            "traded_rounds":   len(traded),
            "wins":            len(wins),
            "win_rate":        len(wins) / len(traded) if traded else 0.0,
            "mean_reward":     round(sum(rewards) / len(rewards), 4) if rewards else 0.0,
            "exit_thresh":     self.exit_thresh,
            "early_thresh":    self.early_thresh,
            "body_min":        self.body_min,
            "adapted":         self.adapted,
            "adapt_count":     self.adapt_count,
            "rounds_to_adapt": 0,
            "ctx_performance": {k: round(sum(v)/len(v), 3) for k, v in ctx_perf.items()},
        }


###################################
### MOMENTUM CONFIRMATION FILTER ##
###################################
