import time
import requests
from datetime import datetime, timezone, timedelta
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import MarketOrderArgs, OrderType
from py_clob_client.order_builder.constants import BUY, SELL
import json
import threading
import math
import os


#####################
### CONFIGURATION ###
#####################
FUNDER_ADDRESS = "your-wallet-address"
PRIVATE_KEY    = "your-private-key"
SIGNATURE_TYPE = 1  # Email/Magic

# ── Core trading parameters ─────────────────────────────────────────────────
# Total budget per market = BUY_AMOUNT * 2 (split proportionally between sides)
BUY_AMOUNT            = 15.0    # $ per side baseline (total = $30 per market)
MARKET_CEILING        = 0.995   # 99.5c — market already resolved, exit immediately
POLL_INTERVAL         = 5       # Seconds between polls when NOT in position
PRICE_SCAN_INTERVAL   = 1       # Seconds between price checks WHILE in position
DASHBOARD_PORT        = 1012    # Port for the web dashboard

# ── Entry filter ─────────────────────────────────────────────────────────────
# Enter as long as neither side is above MAX_ENTRY_DOMINANT.
# E.g. 74c/26c -> allowed. 76c/24c -> skipped.
MAX_ENTRY_DOMINANT    = 0.75    # skip if either side is >= 75c at entry

# How many minutes into a new 15-min market before we're allowed to enter.
MIN_MINUTES_REMAINING = 10.0   # skip market if < 10 minutes left

# ── Sniper mode ───────────────────────────────────────────────────────────────
# If any token hits SNIPER_THRESHOLD (95c+), buy ONLY that token and hold to
# expiry at $1.00. Separate opportunistic strategy alongside the main loop.
# At 95c: buying shares that resolve at $1.00 gives ~5.26% return in minutes.
#
# Risk management:
#   - Only fires if balance >= SNIPER_MIN_BALANCE
#   - Max spend per sniper trade = SNIPER_BUY_AMOUNT
#   - Won't fire if asset already in a normal two-sided position
#   - Max SNIPER_MAX_PER_MARKET trades per market per asset (no chasing)
#   - Subject to same daily loss limit and consecutive loss pause as normal trades
SNIPER_THRESHOLD      = 0.95   # buy token if price >= 95c
SNIPER_BUY_AMOUNT     = 10.0   # $ to spend per sniper trade
SNIPER_MIN_BALANCE    = 15.0   # minimum wallet balance to allow a sniper trade
SNIPER_MAX_PER_MARKET = 1      # max sniper trades per market per asset

# ── Proportional entry sizing ────────────────────────────────────────────────
# If YES=60c and NO=40c, YES gets 60% of total budget and NO gets 40%.
# Total always = BUY_AMOUNT * 2.
PROP_ENTRY_MIN    = 3.0    # minimum $ allocated to either side
PROP_ENTRY_MAX    = 27.0   # maximum $ allocated to either side

# ── Loser exit ───────────────────────────────────────────────────────────────
# Sell the losing side ONLY when the winner is convincingly high enough that
# a partial reversal still leaves us profitable.
#
# LESSON LEARNED: Selling the loser at 26.5c while holding the winner at 73.5c
# is dangerous — if the winner then reverses to $0, you lose everything.
# We now require the winner to be >= WINNER_MIN_PRICE_FOR_LOSER_STOP before
# the loser stop fires. At 80c the winner needs to drop 80c to zero — that
# is a full market reversal which is rare, and our winner stop-loss (below)
# cuts the loss if it happens.
LOSER_STOP_PRICE               = 0.20   # sell loser if price drops to 20c or below
LOSER_STOP_MIN_DROP            = 0.15   # only fire if loser has dropped at least 15c from entry
WINNER_MIN_PRICE_FOR_LOSER_STOP = 0.80  # only fire loser stop if winner is already >= 80c
                                         # This ensures the market has strongly moved one way
                                         # before we commit to selling the losing leg.

# ── Winner stop-loss (after loser is sold) ────────────────────────────────────
# After selling the loser, the winner is held naked. If the market reverses
# and the winner falls back, sell it immediately to cap the loss.
# This is the PRIMARY protection against the -$23 style loss above.
WINNER_STOP_LOSS_PRICE = 0.55   # sell winner immediately if it falls back below 55c
                                 # after the loser was sold. At 55c we still recover
                                 # most of our winner cost basis (bought around 50c).

# ── Winner profit target ──────────────────────────────────────────────────────
# After selling the loser, hold the winner and sell it when total P&L reaches
# this % of total entry cost.
# Example: $30 total entry -> sell winner when P&L >= $2.10 (7%)
WINNER_PROFIT_PCT     = 0.07   # 7% profit target (sell winner when overall ROI >= 7%)

# ── Ceiling exit ──────────────────────────────────────────────────────────────
# If the winning side reaches this level after the loser is sold, exit immediately
# to lock in maximum proceeds.
WINNER_CEILING_EXIT   = 0.92   # sell winner early if it reaches 92c post-loser-sale

# ── Risk management ──────────────────────────────────────────────────────────
CONSEC_LOSS_PAUSE     = 3        # skip one round after this many consecutive losses
DAILY_LOSS_LIMIT      = -3000.0  # halt all assets once daily P&L hits this
ASSET_LOSS_FLOOR      = -20.0    # per-asset stop
MAX_CORRELATED_POS    = 4        # max simultaneous open positions across all assets
BALANCE_REFRESH_SECS  = 120
MIN_BALANCE_TO_ENTER  = BUY_AMOUNT * 2 + 2.0   # $32 by default

# ── FOK retry budget ──────────────────────────────────────────────────────────
FOK_RETRY_BUDGET_SECS = 30    # max time to retry failed FOK legs at entry

# ── One-sided rescue mode ─────────────────────────────────────────────────────
# If only one leg filled after FOK retries, hold it with these limits.
ONESIDED_PROFIT_TARGET = 0.05  # +5% gain on the single leg
ONESIDED_STOP_LOSS     = 0.50  # sell if value drops below 50% of cost

# ── Dry run settings ─────────────────────────────────────────────────────────
DRY_RUN = True  # Set to False to place real orders

###################################
### DRY-RUN REALISM CONFIG       ##
###################################
DRY_FEE_RATE_SCALAR         = 0.0625
DRY_SPREAD_BASE             = 0.006
DRY_SPREAD_VOL_MULT         = 2.0
DRY_FOK_FAIL_BASE           = 0.04
DRY_FOK_FAIL_EXTREME        = 0.18
DRY_FOK_FAIL_EXTREME_THRESH = 0.92
DRY_PARTIAL_FILL_PROB       = 0.08
DRY_PARTIAL_FILL_MIN        = 0.85
DRY_IMPACT_PER_USD          = 0.0004
DRY_TIMING_SLIP_BASE        = 0.003
DRY_TIMING_SLIP_VOL_MULT    = 2.5


############
### APIs ###
############
DATA_API    = "https://data-api.polymarket.com"
CLOB_API    = "https://clob.polymarket.com"
GAMMA_API   = "https://gamma-api.polymarket.com"
BINANCE_API = "https://api.binance.com"


#####################
### ASSET CONFIGS  ##
#####################
ASSETS = {
    "BTC": {
        "slug_prefix":   "btc-updown-15m",
        "binance_symbol":"BTCUSDT",
        "vol_norm":       0.006,
        "color":          "#f7931a",
        "ml_file":        "ml_history_btc.json",
    },
    "ETH": {
        "slug_prefix":   "eth-updown-15m",
        "binance_symbol":"ETHUSDT",
        "vol_norm":       0.007,
        "color":          "#627eea",
        "ml_file":        "ml_history_eth.json",
    },
    "SOL": {
        "slug_prefix":   "sol-updown-15m",
        "binance_symbol":"SOLUSDT",
        "vol_norm":       0.010,
        "color":          "#9945ff",
        "ml_file":        "ml_history_sol.json",
    },
    "XRP": {
        "slug_prefix":   "xrp-updown-15m",
        "binance_symbol":"XRPUSDT",
        "vol_norm":       0.009,
        "color":          "#00aae4",
        "ml_file":        "ml_history_xrp.json",
    },
}
ASSET_NAMES = list(ASSETS.keys())
