import threading
from datetime import datetime
from bot.config import ASSET_NAMES

######################
### SHARED STATE     ##
######################
# One state dict per asset, keyed by asset name.

def _blank_state(asset: str) -> dict:
    return {
        "asset":            asset,
        "status":           "Starting...",
        "current_market":   None,
        "end_time":         0,       # Unix timestamp of market end — used by JS for accurate timer
        "seconds_left":     0,
        "up_price":         0,
        "down_price":       0,
        "candle_body":      0,
        "candle_open":      0,
        "candle_close":     0,
        "candle_high":      0,
        "candle_low":       0,
        "candle_vol_score": 0.5,
        "candle_wick_ratio":0.5,
        "candle_range_pct": 0.0,
        "vol_adj_exit":     0.88,
        "vol_adj_early":    0.93,
        "exit_phase":       "waiting",
        "in_position":      False,
        "entry_cost":       0,
        "entry_yes_price":  0,
        "entry_no_price":   0,
        "yes_shares":       0,
        "no_shares":        0,
        "pnl_current":      0,
        "pnl_locked":       0,
        # ── Partial exit tracking (one side sold, winner pending resolution) ──
        "partial_exit":          False,   # True when loser sold but winner still open
        "partial_sold_side":     "",      # "UP" or "DOWN"
        "partial_sold_price":    0.0,
        "partial_sold_shares":   0.0,
        "partial_pnl_locked":    0.0,     # realised P&L from the sold side only
        "partial_winner_token":  "",
        "partial_winner_shares": 0.0,
        "partial_winner_cost":   0.0,
        "rounds":           [],
        "total_pnl":        0.0,
        "available_balance":0.0,
        "exit_threshold":   0.88,
        "ml_exit_thresh":   0.88,
        "ml_early_thresh":  0.93,
        "ml_body_min":      0.08,
        "ml_adapt_count":   0,
        "ml_rounds":        0,
        "ml_adapted":       False,
        "ml_rounds_to_adapt": 0,
        "ml_mean_reward":   0.0,
        "ml_ctx_performance":{},
        # ── Conviction scoring engine ──
        "conviction_score": 0.0,
        "conviction_signals": {},
        "conviction_weights": {},
        "momentum_direction": "none",
        "momentum_strength":  0.0,
        "confident_lock_active": False,
        "last_updated":     "",
        "public_url":       "",
    }

# Global per-asset state and locks
states      = {a: _blank_state(a) for a in ASSET_NAMES}
state_locks = {a: threading.Lock() for a in ASSET_NAMES}

def update_state(asset: str, **kwargs):
    with state_locks[asset]:
        states[asset].update(kwargs)
        states[asset]["last_updated"] = datetime.now().strftime("%H:%M:%S")


###########################
### PERSISTENT TRADE LOG  ##
###########################

