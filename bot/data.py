import time
import json
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from bot.config import (
    ASSET_NAMES, ASSETS, DATA_API, CLOB_API, GAMMA_API, BINANCE_API,
    FUNDER_ADDRESS
)

#####################
### CANDLE DATA     ##
#####################
def _derive_candle_fields(open_p, high_p, low_p, close_p, vol_klines, vol_norm):
    """Shared helper: compute body_ratio, vol_score etc from raw OHLC + vol candles."""
    full_range = high_p - low_p
    body_size  = abs(close_p - open_p)
    body_ratio = body_size / full_range if full_range > 0 else 0.0

    ranges_pct = []
    for ck in vol_klines:
        ch, cl, cc = float(ck[2]), float(ck[3]), float(ck[4])
        if cc > 0:
            ranges_pct.append((ch - cl) / cc)

    mean_range_pct = sum(ranges_pct) / len(ranges_pct) if ranges_pct else vol_norm
    vol_score      = max(0.0, min(1.0, mean_range_pct / (vol_norm * 2)))
    wick_ratio     = 1.0 - body_ratio

    return {
        "open":           open_p,
        "high":           high_p,
        "low":            low_p,
        "close":          close_p,
        "body_ratio":     body_ratio,
        "direction":      "up" if close_p >= open_p else "down",
        "vol_score":      round(vol_score, 4),
        "wick_ratio":     round(wick_ratio, 4),
        "mean_range_pct": round(mean_range_pct * 100, 4),
    }


def get_candle_body(asset: str, market_end_time: float = 0.0) -> dict:
    """
    Fetch the relevant 15m candle for the given asset.

    Candle selection logic:
    - When `market_end_time` is provided (in-position or pre-entry):
        The Polymarket round ends at `market_end_time`. The 15m candle for
        this round opened at `market_end_time - 15*60`.

        FAST PATH: if CandleStream has a fresh live candle for this symbol
        (age < 2s) we use it immediately without any REST call. The vol
        lookback is still fetched via REST (needed once per market, cached
        by the caller).

        SLOW PATH: REST fetch against Binance /klines with startTime.

    - When `market_end_time` is 0 (idle):
        Show the currently forming candle (live bar, not last closed bar)
        so the dashboard reflects what price is doing right now.

        FAST PATH: CandleStream provides this live bar in real time.
        SLOW PATH: REST fetch klines[-1].

    Vol score is always computed from 4 completed
    candles preceding the target candle (REST, called once per market).
    """
    cfg      = ASSETS[asset]
    symbol   = cfg["binance_symbol"]
    vol_norm = cfg["vol_norm"]

    # ── Try live candle stream first ─────────────────────────────────────────
    try:
        from bot.candle_stream import get_live_candle
        live = get_live_candle(symbol)
        if live is not None and live.get("age_seconds", 999) < 2.0:
            open_p  = live["open"]
            high_p  = live["high"]
            low_p   = live["low"]
            close_p = live["close"]

            # Vol lookback still needs REST (historical closed candles).
            # Fetch once; subsequent calls within the same 15m window will
            # get a cache hit from the OS TCP stack / keep-alive connection.
            candle_open_ms = int((market_end_time - 15 * 60) * 1000) if market_end_time > 0 else None
            try:
                if candle_open_ms:
                    lb_resp = requests.get(
                        f"{BINANCE_API}/api/v3/klines",
                        params={
                            "symbol":   symbol,
                            "interval": "15m",
                            "endTime":  candle_open_ms - 1,
                            "limit":    4,
                        },
                        timeout=(3, 8),
                    )
                    lb_resp.raise_for_status()
                    vol_klines = lb_resp.json()
                else:
                    # idle: use last N-1 completed klines for vol
                    lb_resp = requests.get(
                        f"{BINANCE_API}/api/v3/klines",
                        params={"symbol": symbol, "interval": "15m",
                                "limit": 5},
                        timeout=(3, 8),
                    )
                    lb_resp.raise_for_status()
                    vol_klines = lb_resp.json()[:-1]   # exclude the live bar
            except Exception:
                vol_klines = []

            return _derive_candle_fields(open_p, high_p, low_p, close_p,
                                         vol_klines, vol_norm)
    except Exception:
        pass   # fall through to REST path

    # ── REST path (fallback / first call before stream warms up) ─────────────
    if market_end_time > 0:
        candle_open_ms = int((market_end_time - 15 * 60) * 1000)
        resp = requests.get(
            f"{BINANCE_API}/api/v3/klines",
            params={
                "symbol":    symbol,
                "interval":  "15m",
                "startTime": candle_open_ms,
                "limit":     5,
            },
            timeout=(5, 10),
        )
        resp.raise_for_status()
        klines = resp.json()

        if not klines:
            print(f"  [{asset}] No klines yet for {symbol} — using neutral candle")
            return {
                "open": 0, "high": 0, "low": 0, "close": 0,
                "body_ratio": 0.0, "direction": "up",
                "vol_score": 0.5, "wick_ratio": 0.5, "mean_range_pct": 0.0,
            }

        k = klines[0]
        lb_resp = requests.get(
            f"{BINANCE_API}/api/v3/klines",
            params={
                "symbol":   symbol,
                "interval": "15m",
                "endTime":  candle_open_ms - 1,
                "limit":    4,
            },
            timeout=(5, 10),
        )
        lb_resp.raise_for_status()
        vol_klines = lb_resp.json()

    else:
        limit  = 6
        resp   = requests.get(
            f"{BINANCE_API}/api/v3/klines",
            params={"symbol": symbol, "interval": "15m", "limit": limit},
            timeout=(5, 10),
        )
        resp.raise_for_status()
        klines     = resp.json()
        k          = klines[-1]
        vol_klines = klines[:-1][-4:]

    return _derive_candle_fields(
        float(k[1]), float(k[2]), float(k[3]), float(k[4]),
        vol_klines, vol_norm,
    )


def compute_vol_adjusted_thresholds(candle: dict, base_exit: float, base_early: float) -> tuple[float, float]:
    vs = candle.get("vol_score", 0.5)
    wr = candle.get("wick_ratio", 0.5)

    if vs > 0.60:
        factor = (vs - 0.60) / (1.0 - 0.60)
        wick_premium = wr * 0.025 * 0.5
        shift = 0.025 * factor + wick_premium
        adj_exit  = min(0.96,       base_exit  + shift)
        adj_early = min(0.93, base_early + shift)
    elif vs < 0.25:
        factor = (0.25 - vs) / 0.25
        shift  = 0.025 * factor
        adj_exit  = max(0.75,       base_exit  - shift)
        adj_early = max(0.93, base_early - shift)
    else:
        adj_exit, adj_early = base_exit, base_early

    return round(adj_exit, 4), round(adj_early, 4)


#####################
### MARKET FINDER   ##
#####################
def get_current_market(asset: str) -> dict | None:
    """Find the active 15m Polymarket market for the given asset."""
    cfg    = ASSETS[asset]
    prefix = cfg["slug_prefix"]

    now = datetime.now(timezone.utc)
    minutes_floored   = (now.minute // 15) * 15
    current_interval  = now.replace(minute=minutes_floored, second=0, microsecond=0)
    # Only check current and next interval. The -15 offset is always expired
    # and wastes an API call on every scan.
    candidates = [current_interval + timedelta(minutes=o) for o in [0, 15]]

    for candidate in candidates:
        ts   = int(candidate.timestamp())
        slug = f"{prefix}-{ts}"
        try:
            response = requests.get(f"{GAMMA_API}/markets", params={"slug": slug}, timeout=(5, 10))
            response.raise_for_status()
            markets = response.json()
            if markets:
                m = markets[0]
                end_ts = m.get("endDate") or m.get("end_date_iso")
                if end_ts:
                    if isinstance(end_ts, str):
                        end_ts = datetime.fromisoformat(end_ts.replace("Z", "+00:00")).timestamp()
                    if end_ts > datetime.now(timezone.utc).timestamp():
                        return m
        except Exception as e:
            print(f"  [{asset}] Slug {slug} error: {e}")
            continue

    return None


def parse_market_tokens(market: dict) -> tuple:
    tokens = market.get("tokens") or market.get("clobTokenIds") or []
    if isinstance(tokens, str):
        tokens = json.loads(tokens)

    yes_token, no_token = None, None
    for t in tokens:
        if isinstance(t, dict):
            outcome = t.get("outcome", "").upper()
            if outcome in ("UP", "YES"):
                yes_token = t.get("token_id") or t.get("tokenId")
            elif outcome in ("DOWN", "NO"):
                no_token = t.get("token_id") or t.get("tokenId")
        elif isinstance(t, str):
            if yes_token is None: yes_token = t
            else: no_token = t

    return yes_token, no_token


def get_market_end_time(market: dict) -> float:
    end_ts = market.get("endDate") or market.get("end_date_iso")
    if isinstance(end_ts, str):
        return datetime.fromisoformat(end_ts.replace("Z", "+00:00")).timestamp()
    return float(end_ts)


#####################
### PRICES          ##
#####################
def get_token_price(token_id: str) -> float:
    """
    Fetch the latest mid price for a single token.
    Checks the real-time price cache first (populated by PriceStream WS/polling).
    Falls back to a direct REST call if the cache is empty or stale.
    """
    # Try the real-time cache first (populated by price_stream module)
    try:
        from bot.price_stream import _cache_get
        price, age = _cache_get(token_id)
        if price is not None and age <= 2.0:
            return price
    except Exception:
        pass

    # REST fallback
    response = requests.get(
        f"{CLOB_API}/midpoint",
        params={"token_id": token_id},
        timeout=(2, 5),   # tighter timeout than original
    )
    response.raise_for_status()
    mid = response.json().get("mid")
    if mid is None:
        raise ValueError(f"No 'mid' field in price response for token {token_id[:8]}…")
    return float(mid)


def get_both_prices(yes_token: str, no_token: str) -> tuple[float, float]:
    """
    Fetch YES and NO prices simultaneously.
    Uses the real-time cache when available; falls back to parallel REST fetch.
    Significantly faster than two sequential get_token_price() calls.
    """
    from bot.price_stream import _cache_get, get_prices_parallel

    yes_price, yes_age = _cache_get(yes_token)
    no_price,  no_age  = _cache_get(no_token)

    # If both are fresh from the stream, return immediately
    if (yes_price is not None and yes_age <= 2.0 and
            no_price is not None and no_age  <= 2.0):
        return yes_price, no_price

    # Fetch whichever are stale/missing in parallel
    to_fetch = []
    if yes_price is None or yes_age > 2.0:
        to_fetch.append(yes_token)
    if no_price  is None or no_age  > 2.0:
        to_fetch.append(no_token)

    if to_fetch:
        fetched = get_prices_parallel(to_fetch)
        if yes_token in fetched:
            yes_price = fetched[yes_token]
        if no_token  in fetched:
            no_price  = fetched[no_token]

    if yes_price is None or no_price is None:
        raise ValueError("Could not fetch prices for one or both tokens")

    return yes_price, no_price


def get_binary_resolution_price(token_id: str,
                                 fallback: float,
                                 max_wait: float = 30.0,
                                 poll_interval: float = 3.0) -> float:
    """
    Fetch the post-expiry binary resolution price for a Polymarket token.

    Polymarket binary markets settle to exactly $0.00 (loser) or $1.00 (winner)
    on-chain. The CLOB /midpoint endpoint lags behind — right at expiry it
    still reflects the last traded price (~0.92 for the winner).

    Strategy:
      1. Poll the midpoint repeatedly for up to `max_wait` seconds.
      2. As soon as a clearly binary price is seen (< 0.10 or > 0.90), snap it
         to 0.0 or 1.0 respectively and return.
      3. If no clean reading arrives within max_wait, snap the best reading we
         have (if any) using the 0.5 threshold, or use the `fallback` value.

    Args:
        token_id:      The Polymarket CLOB token ID to query.
        fallback:      Value to return if all fetches fail (caller provides
                       the expected binary value: 1.0 for winners, 0.0 for losers).
        max_wait:      Total seconds to keep trying (default 30s).
        poll_interval: Seconds between attempts (default 3s).
    """
    deadline  = time.time() + max_wait
    best_raw  = None          # best raw price seen so far

    while time.time() < deadline:
        try:
            raw = get_token_price(token_id)
            best_raw = raw

            # Clear binary signal — snap and return immediately
            if raw > 0.90:
                print(f"    [resolution] {token_id[:8]}… → {raw:.3f} → snapped to 1.00")
                return 1.0
            if raw < 0.10:
                print(f"    [resolution] {token_id[:8]}… → {raw:.3f} → snapped to 0.00")
                return 0.0

            # Price is in the ambiguous middle — keep polling
            print(f"    [resolution] {token_id[:8]}… raw={raw:.3f} — not binary yet, retrying…")
        except Exception as e:
            print(f"    [resolution] fetch error: {e}")

        remaining = deadline - time.time()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval, remaining))

    # Timeout: snap whatever raw price we have, or use fallback
    if best_raw is not None:
        snapped = 1.0 if best_raw > 0.5 else 0.0
        print(f"    [resolution] timeout — raw={best_raw:.3f} snapped to {snapped:.2f}")
        return snapped

    print(f"    [resolution] all fetches failed — using fallback={fallback:.2f}")
    return fallback


def get_positions(wallet_address: str) -> list:
    response = requests.get(f"{DATA_API}/positions",
                            params={"user": wallet_address, "sizeThreshold": 0},
                            timeout=(5, 10))
    response.raise_for_status()
    return response.json()


def get_position_size(positions: list, token_id: str) -> float:
    for p in positions:
        if p.get("asset") == token_id or p.get("tokenId") == token_id:
            return float(p.get("size", 0))
    return 0.0


def get_usdc_balance(client=None) -> float:
    if client is not None:
        try:
            return float(client.get_balance())
        except Exception as e:
            print(f"  CLOB balance fetch failed: {e}")

    try:
        response = requests.get(f"{DATA_API}/value", params={"user": FUNDER_ADDRESS}, timeout=(5, 10))
        response.raise_for_status()
        data = response.json()
        for field in ("portfolioValue", "value", "balance", "total"):
            if field in data:
                return float(data[field])
        if isinstance(data, (int, float)):
            return float(data)
    except Exception as e:
        print(f"  Balance fetch failed: {e}")
    return 0.0


###########
### CLOB ###
###########

