"""
Real-time Polymarket price streaming via the CLOB WebSocket API.

WebSocket endpoint (public, no auth required for market channel):
  wss://ws-subscriptions-clob.polymarket.com/ws/market

Subscribe message (sent once on connect or when new tokens added):
  {"assets_ids": ["<token_id_1>", "<token_id_2>"], "type": "market"}

Incoming message types (from Polymarket official docs):
  book         – initial orderbook snapshot on subscribe; also on trade
                 Fields: asset_id, bids[{price,size}], asks[{price,size}]
                 → mid = (best_bid + best_ask) / 2

  price_change – order placed or cancelled
                 Fields: price_changes[{asset_id, best_bid, best_ask, ...}]
                 → mid from best_bid/best_ask per asset_id

  last_trade_price – a maker/taker match occurred
                 Fields: asset_id, price
                 → use directly as trade price

The PriceStream class owns one WS connection per asset.  A background
REST-poll thread runs in parallel at 0.5s to warm the cache on startup
and to fill gaps if the WS briefly disconnects.

All prices land in a module-level cache so get_token_price() in data.py
returns a cached value in <1 ms instead of making a REST call.
"""

import json
import time
import threading
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from bot.config import CLOB_API

# ── WebSocket endpoint ────────────────────────────────────────────────────────
WS_URL           = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
WS_RECONNECT_SEC = 3
WS_MAX_RETRIES   = 9999    # effectively infinite — always reconnect

# ── REST fallback settings ────────────────────────────────────────────────────
REST_TIMEOUT          = (2, 5)   # (connect, read) seconds
REST_PARALLEL_WORKERS = 4

# ── Shared price cache ────────────────────────────────────────────────────────
# {token_id: {"price": float, "ts": float, "source": "ws"|"rest"}}
_price_cache: dict = {}
_cache_lock         = threading.Lock()


def _cache_set(token_id: str, price: float, source: str = "rest") -> None:
    with _cache_lock:
        _price_cache[token_id] = {
            "price":  price,
            "ts":     time.monotonic(),
            "source": source,
        }


def _cache_get(token_id: str) -> tuple:
    """Returns (price | None, age_seconds). age=inf if not cached."""
    with _cache_lock:
        entry = _price_cache.get(token_id)
    if entry is None:
        return None, float("inf")
    return entry["price"], time.monotonic() - entry["ts"]


# ── Single REST fetch ─────────────────────────────────────────────────────────
def _rest_fetch(token_id: str) -> float:
    resp = requests.get(
        f"{CLOB_API}/midpoint",
        params={"token_id": token_id},
        timeout=REST_TIMEOUT,
    )
    resp.raise_for_status()
    mid = resp.json().get("mid")
    if mid is None:
        raise ValueError(f"No 'mid' for token {token_id[:10]}")
    return float(mid)


# ── Parallel REST fetch ───────────────────────────────────────────────────────
def get_prices_parallel(token_ids: list) -> dict:
    """Fetch prices for multiple tokens simultaneously. Updates cache."""
    results = {}
    n = max(1, min(REST_PARALLEL_WORKERS, len(token_ids)))
    with ThreadPoolExecutor(max_workers=n) as pool:
        futures = {pool.submit(_rest_fetch, tid): tid for tid in token_ids}
        for fut in as_completed(futures):
            tid = futures[fut]
            try:
                price = fut.result()
                results[tid] = price
                _cache_set(tid, price, source="rest")
            except Exception:
                pass
    return results


# ── PriceStream — one per asset, owns one WS connection ──────────────────────
class PriceStream:
    """
    Maintains a live WebSocket subscription for one asset's YES/NO tokens.

    Usage:
        stream = PriceStream("BTC")
        stream.subscribe(yes_token_id, no_token_id)
        ...
        yes_price = stream.get(yes_token_id)   # <1 ms — reads from cache
        no_price  = stream.get(no_token_id)
        ...
        stream.unsubscribe_all()               # when moving to next market
    """

    def __init__(self, asset: str, poll_interval: float = 0.5):
        self._asset         = asset
        self._poll_interval = poll_interval
        self._tokens: set   = set()
        self._lock          = threading.Lock()
        self._ws_thread     = None
        self._poll_thread   = None
        self._ws_running    = False
        self._poll_running  = False
        self._ws_ok         = False
        self._has_websocket = False

        try:
            import websocket  # noqa: F401
            self._has_websocket = True
        except ImportError:
            pass

    # ── Public ────────────────────────────────────────────────────────────────

    def subscribe(self, *token_ids: str) -> None:
        """Subscribe to live prices for the given token IDs."""
        with self._lock:
            for tid in token_ids:
                self._tokens.add(tid)
        self._ensure_running()

    def unsubscribe_all(self) -> None:
        """Stop streaming — call when moving to the next market."""
        self._ws_running   = False
        self._poll_running = False
        with self._lock:
            self._tokens.clear()

    def get(self, token_id: str, max_age: float = 3.0):
        """
        Return latest cached price (sub-millisecond).
        Returns None only if the cache has never been populated for this token.
        If stale, returns the old value and triggers a background refresh.
        """
        price, age = _cache_get(token_id)
        if price is None:
            return None
        if age > max_age:
            threading.Thread(
                target=self._bg_refresh, args=(token_id,),
                daemon=True
            ).start()
        return price

    def get_or_fetch(self, token_id: str) -> float:
        """Return cached price if fresh; otherwise block on REST."""
        price, age = _cache_get(token_id)
        if price is not None and age <= 2.0:
            return price
        price = _rest_fetch(token_id)
        _cache_set(token_id, price, source="rest")
        return price

    def is_ws_live(self) -> bool:
        return self._ws_ok

    # ── Internal ──────────────────────────────────────────────────────────────

    def _bg_refresh(self, token_id: str) -> None:
        try:
            _cache_set(token_id, _rest_fetch(token_id), source="rest")
        except Exception:
            pass

    def _ensure_running(self) -> None:
        if self._has_websocket and (
            self._ws_thread is None or not self._ws_thread.is_alive()
        ):
            self._ws_running = True
            self._ws_thread  = threading.Thread(
                target=self._ws_loop,
                daemon=True,
                name=f"ws-poly-{self._asset}",
            )
            self._ws_thread.start()

        if self._poll_thread is None or not self._poll_thread.is_alive():
            self._poll_running = True
            self._poll_thread  = threading.Thread(
                target=self._poll_loop,
                daemon=True,
                name=f"poll-poly-{self._asset}",
            )
            self._poll_thread.start()

    # ── WebSocket loop ────────────────────────────────────────────────────────

    def _ws_loop(self) -> None:
        """Connect → subscribe → receive prices → reconnect on error."""
        import websocket

        retries = 0
        while self._ws_running and retries < WS_MAX_RETRIES:
            try:
                ws = websocket.WebSocket()
                ws.connect(WS_URL, timeout=10)
                self._ws_ok = True
                retries = 0
                print(f"  [{self._asset}] Polymarket WS connected")

                # Subscribe to current tokens
                with self._lock:
                    tokens = list(self._tokens)
                if tokens:
                    ws.send(json.dumps({
                        "assets_ids": tokens,   # ← exact field name per Polymarket docs
                        "type":       "market",
                    }))

                last_ping  = time.monotonic()
                subscribed = set(tokens)

                while self._ws_running:
                    # Subscribe to any newly added tokens
                    with self._lock:
                        current = set(self._tokens)
                    new = current - subscribed
                    if new:
                        ws.send(json.dumps({
                            "assets_ids": list(new),
                            "type":       "market",
                        }))
                        subscribed |= new

                    # Ping keepalive every 20s
                    if time.monotonic() - last_ping > 20:
                        try:
                            ws.ping()
                            last_ping = time.monotonic()
                        except Exception:
                            break

                    # Receive with 1s timeout
                    try:
                        ws.settimeout(1.0)
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    except Exception:
                        break

                    if not raw:
                        continue
                    try:
                        self._handle_message(json.loads(raw))
                    except Exception:
                        pass

                ws.close()

            except Exception as exc:
                if self._ws_running:
                    wait = min(WS_RECONNECT_SEC * (2 ** min(retries, 5)), 60)
                    print(f"  [{self._asset}] WS error: {str(exc)[:60]} — retry {wait:.0f}s")
                    time.sleep(wait)
                    retries += 1

            self._ws_ok = False

        self._ws_ok = False

    def _handle_message(self, msg: dict) -> None:
        """
        Parse Polymarket market-channel messages and update the price cache.

        book event (initial snapshot on subscribe, and after each trade):
          {"event_type":"book", "asset_id":"<id>",
           "bids":[{"price":"0.48","size":"30"},...],
           "asks":[{"price":"0.52","size":"25"},...]}

        price_change event (order placed or cancelled):
          {"event_type":"price_change", "market":"0x...",
           "price_changes":[{"asset_id":"<id>","best_bid":"0.50","best_ask":"0.52",...}]}

        last_trade_price event (trade matched):
          {"event_type":"last_trade_price", "asset_id":"<id>", "price":"0.56", ...}
        """
        event_type = msg.get("event_type", "")

        # book: initial snapshot — derive mid from best bid/ask
        if event_type == "book":
            asset_id = msg.get("asset_id")
            bids     = msg.get("bids", [])
            asks     = msg.get("asks", [])
            if asset_id and bids and asks:
                try:
                    best_bid = float(bids[0]["price"])
                    best_ask = float(asks[0]["price"])
                    if best_bid > 0 and best_ask > 0 and best_ask >= best_bid:
                        _cache_set(asset_id, (best_bid + best_ask) / 2.0, source="ws")
                except Exception:
                    pass
            return

        # price_change: per-asset best bid/ask in price_changes array
        if event_type == "price_change":
            for change in msg.get("price_changes", []):
                asset_id = change.get("asset_id")
                best_bid = change.get("best_bid")
                best_ask = change.get("best_ask")
                if asset_id and best_bid is not None and best_ask is not None:
                    try:
                        bid_f = float(best_bid)
                        ask_f = float(best_ask)
                        if bid_f > 0 and ask_f > 0 and ask_f >= bid_f:
                            _cache_set(asset_id, (bid_f + ask_f) / 2.0, source="ws")
                    except Exception:
                        pass
            return

        # last_trade_price: most recent matched trade
        if event_type == "last_trade_price":
            asset_id = msg.get("asset_id")
            price    = msg.get("price")
            if asset_id and price is not None:
                try:
                    _cache_set(asset_id, float(price), source="ws")
                except Exception:
                    pass
            return

        # Handle wrapped arrays (defensive)
        if isinstance(msg, list):
            for item in msg:
                if isinstance(item, dict):
                    self._handle_message(item)

    # ── REST poll loop ────────────────────────────────────────────────────────

    def _poll_loop(self) -> None:
        """
        Always-running REST fallback.
        Polls fast when WS is down or cache is cold; slows to every 2.5s
        when WS is live and cache is fresh.
        """
        while self._poll_running:
            with self._lock:
                tokens = list(self._tokens)

            if tokens:
                ws_live      = self._ws_ok
                stale_cutoff = 5.0 if ws_live else self._poll_interval * 1.5
                stale        = [t for t in tokens if _cache_get(t)[1] > stale_cutoff]
                if stale:
                    try:
                        get_prices_parallel(stale)
                    except Exception:
                        pass

            time.sleep(self._poll_interval * 5 if self._ws_ok else self._poll_interval)


# ── Module-level registry: one PriceStream per asset ─────────────────────────
_streams: dict  = {}
_streams_lock   = threading.Lock()


def get_stream(asset: str) -> "PriceStream":
    """Return (creating if needed) the PriceStream for this asset."""
    with _streams_lock:
        if asset not in _streams:
            _streams[asset] = PriceStream(asset, poll_interval=0.5)
        return _streams[asset]
