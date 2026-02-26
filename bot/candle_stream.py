"""
Real-time Binance 15m kline (candlestick) streaming.

Binance WebSocket stream:
  wss://stream.binance.com:9443/ws/<symbol>@kline_15m

Binance pushes kline updates every 250ms for the currently forming candle.
The k.x field is True when the candle is closed (final bar).

Candle cache:
  {symbol: {"open": float, "high": float, "low": float, "close": float,
            "is_closed": bool, "ts": float}}

The bot's get_candle_body() in data.py checks this cache first so it
always has sub-second candle data without making Binance REST calls.
For the vol lookback (which needs historical closed candles), data.py
still uses the REST API — this module only provides the live forming candle.
"""

import json
import time
import threading
from bot.config import ASSETS, ASSET_NAMES

# ── WebSocket endpoint template ───────────────────────────────────────────────
BINANCE_WS_BASE = "wss://stream.binance.com:9443/ws"

# ── Candle cache ──────────────────────────────────────────────────────────────
# {symbol_lower: {"open","high","low","close","is_closed","ts"}}
_candle_cache: dict = {}
_candle_lock         = threading.Lock()


def _candle_set(symbol: str, open_p: float, high_p: float,
                low_p: float, close_p: float, is_closed: bool) -> None:
    with _candle_lock:
        _candle_cache[symbol.upper()] = {
            "open":      open_p,
            "high":      high_p,
            "low":       low_p,
            "close":     close_p,
            "is_closed": is_closed,
            "ts":        time.monotonic(),
        }


def get_live_candle(symbol: str):
    """
    Return the live forming (or last closed) candle for `symbol`.
    Returns None if the cache hasn't been populated yet.
    Returns dict with keys: open, high, low, close, is_closed, age_seconds.
    """
    with _candle_lock:
        entry = _candle_cache.get(symbol.upper())
    if entry is None:
        return None
    return {**entry, "age_seconds": time.monotonic() - entry["ts"]}


# ── CandleStream — one per Binance symbol ────────────────────────────────────
class CandleStream:
    """
    Connects to the Binance kline WebSocket for one symbol and caches
    the live 15m candle in real time.

    Usage:
        cs = CandleStream("BTCUSDT")
        cs.start()
        ...
        candle = cs.get_candle()   # always fresh, <1ms
    """

    def __init__(self, symbol: str):
        self._symbol       = symbol.upper()
        self._symbol_lower = symbol.lower()
        self._thread       = None
        self._running      = False
        self._ws_ok        = False
        self._has_ws       = False

        try:
            import websocket  # noqa: F401
            self._has_ws = True
        except ImportError:
            pass

    def start(self) -> None:
        if not self._has_ws:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._running = True
        self._thread  = threading.Thread(
            target=self._ws_loop,
            daemon=True,
            name=f"kline-{self._symbol}",
        )
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def get_candle(self):
        return get_live_candle(self._symbol)

    def is_live(self) -> bool:
        return self._ws_ok

    def _ws_loop(self) -> None:
        """
        Connect to Binance kline stream and update the candle cache.

        Stream URL: wss://stream.binance.com:9443/ws/btcusdt@kline_15m
        Message shape:
          {"e":"kline","k":{"o":"...","h":"...","l":"...","c":"...","x":bool,...}}
        """
        import websocket

        url     = f"{BINANCE_WS_BASE}/{self._symbol_lower}@kline_15m"
        retries = 0

        while self._running:
            try:
                ws = websocket.WebSocket()
                ws.connect(url, timeout=10)
                self._ws_ok = True
                retries = 0
                print(f"  [CANDLE] {self._symbol} kline WS connected")

                last_ping = time.monotonic()

                while self._running:
                    # Ping every 30s (Binance disconnects after 10min without pong)
                    if time.monotonic() - last_ping > 30:
                        try:
                            ws.ping()
                            last_ping = time.monotonic()
                        except Exception:
                            break

                    try:
                        ws.settimeout(2.0)
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    except Exception:
                        break

                    if not raw:
                        continue

                    try:
                        msg = json.loads(raw)
                        if msg.get("e") == "kline":
                            k = msg["k"]
                            _candle_set(
                                symbol    = self._symbol,
                                open_p    = float(k["o"]),
                                high_p    = float(k["h"]),
                                low_p     = float(k["l"]),
                                close_p   = float(k["c"]),
                                is_closed = bool(k.get("x", False)),
                            )
                    except Exception:
                        pass

                ws.close()

            except Exception as exc:
                if self._running:
                    wait = min(3 * (2 ** min(retries, 5)), 60)
                    print(f"  [CANDLE] {self._symbol} WS error: {str(exc)[:50]} — retry {wait:.0f}s")
                    time.sleep(wait)
                    retries += 1

            self._ws_ok = False

        self._ws_ok = False


# ── Module-level registry: one CandleStream per Binance symbol ────────────────
_candle_streams: dict  = {}
_candle_streams_lock   = threading.Lock()


def get_candle_stream(symbol: str) -> CandleStream:
    """Return (creating and starting if needed) the CandleStream for symbol."""
    sym = symbol.upper()
    with _candle_streams_lock:
        if sym not in _candle_streams:
            cs = CandleStream(sym)
            cs.start()
            _candle_streams[sym] = cs
        return _candle_streams[sym]


def start_all_candle_streams() -> None:
    """
    Start CandleStream threads for every asset in ASSETS config.
    Call once at bot startup (from main.py) so candle data is warm by the
    time the first market is detected.
    """
    for asset in ASSET_NAMES:
        symbol = ASSETS[asset]["binance_symbol"]
        stream = get_candle_stream(symbol)
        print(f"  [CANDLE] Started live stream for {symbol}")
