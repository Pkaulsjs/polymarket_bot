import json
import time
import threading
import requests
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
from datetime import datetime, timezone
from bot.config import ASSET_NAMES, DRY_RUN, FUNDER_ADDRESS, PRIVATE_KEY, DASHBOARD_PORT
from bot.state import states, state_locks
from bot.trade_history import trade_histories
from bot.risk import risk_mgr
from dashboard.dashboard_html import DASHBOARD_HTML

# ── Shared state snapshot cache ───────────────────────────────────────────────
# Built in a background thread every ~250ms so HTTP handlers never block the
# trading hot-loop waiting on locks. Handlers just read the pre-built cache.
_snapshot_lock   = threading.Lock()
_snapshot_cache  = b"{}"
_snapshot_ts     = 0.0        # wall-clock time of last build

def _build_snapshot() -> bytes:
    """Compile the full /api/state payload from live state dicts."""
    data = {}
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    today_pnl = 0.0

    for a in ASSET_NAMES:
        with state_locks[a]:
            data[a] = dict(states[a])

        # Merge persisted history with live session rounds
        if trade_histories[a] is not None:
            hist          = trade_histories[a].all_rounds()
            session_rounds = data[a].get("rounds", [])
            hist_keys     = {trade_histories[a]._key(r) for r in hist}
            merged        = list(hist)
            for r in session_rounds:
                if trade_histories[a]._key(r) not in hist_keys:
                    merged.append(r)
            merged.sort(key=lambda r: r.get("timestamp", ""), reverse=True)
            data[a]["rounds"] = merged
            # Recalculate total_pnl from all settled rounds
            total = sum(
                r.get("pnl") or 0.0
                for r in merged
                if r.get("outcome") not in ("pending", "unknown", None)
            )
            data[a]["total_pnl"] = round(total, 4)

            # Accumulate today's P&L for risk panel
            for r in hist:
                ts = r.get("timestamp", "")
                if ts[:10] == today_str and r.get("outcome") not in ("pending", "unknown", None):
                    today_pnl += r.get("pnl") or 0.0

    data["dry_run"]    = DRY_RUN
    data["trial_mode"] = DRY_RUN and (
        FUNDER_ADDRESS == "your-wallet-address"
        or not FUNDER_ADDRESS.startswith("0x")
        or PRIVATE_KEY  == "your-private-key"
        or len(PRIVATE_KEY) < 10
    )
    data["public_url"] = next(
        (states[a].get("public_url", "") for a in ASSET_NAMES if states[a].get("public_url")),
        ""
    )
    data["server_ts"] = round(time.time() * 1000)   # ms epoch for client-side latency calc

    # Risk panel
    snap = risk_mgr.snapshot()
    snap["daily_pnl"] = round(today_pnl, 2)
    if snap.get("daily_limit", 0) < 0:
        snap["daily_used_pct"] = round(
            max(0.0, min(1.0, today_pnl / snap["daily_limit"])), 3)
    data["risk"] = snap

    return json.dumps(data).encode()


def _snapshot_loop():
    """Background thread: rebuild snapshot every 250 ms."""
    global _snapshot_cache, _snapshot_ts
    while True:
        try:
            payload = _build_snapshot()
            with _snapshot_lock:
                _snapshot_cache = payload
                _snapshot_ts    = time.time()
        except Exception as e:
            print(f"  [DASHBOARD] Snapshot build error: {e}")
        time.sleep(0.25)   # 4 Hz rebuild — well within 750 ms client poll


# ── SSE subscriber registry ───────────────────────────────────────────────────
# Each SSE connection registers a queue; the broadcaster pushes to all of them.
_sse_lock        = threading.Lock()
_sse_subscribers: list = []   # list of threading.Queue instances

def _sse_broadcaster():
    """Background thread: push latest snapshot to all SSE clients ~4×/sec."""
    last_sent = b""
    while True:
        time.sleep(0.25)
        try:
            with _snapshot_lock:
                payload = _snapshot_cache
            if payload == last_sent:
                # Nothing changed — send a keepalive comment so the browser
                # connection stays open and latency resets cleanly.
                frame = b": keepalive\n\n"
            else:
                last_sent = payload
                frame = b"data: " + payload + b"\n\n"

            dead = []
            with _sse_lock:
                subs = list(_sse_subscribers)
            for q in subs:
                try:
                    q.put_nowait(frame)
                except Exception:
                    dead.append(q)
            if dead:
                with _sse_lock:
                    for q in dead:
                        if q in _sse_subscribers:
                            _sse_subscribers.remove(q)
        except Exception as e:
            print(f"  [DASHBOARD] Broadcaster error: {e}")


# ── Threaded HTTP server ──────────────────────────────────────────────────────
class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """One thread per connection — prevents slow SSE clients blocking polls."""
    daemon_threads = True
    allow_reuse_address = True


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass   # suppress access logs

    # ── /api/state — instant JSON snapshot from cache ─────────────────────
    def _handle_api_state(self):
        with _snapshot_lock:
            body = _snapshot_cache
        self.send_response(200)
        self.send_header("Content-Type",  "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # ── /api/stream — SSE push stream ─────────────────────────────────────
    def _handle_sse(self):
        import queue as _queue
        q = _queue.Queue(maxsize=32)
        with _sse_lock:
            _sse_subscribers.append(q)

        self.send_response(200)
        self.send_header("Content-Type",      "text/event-stream")
        self.send_header("Cache-Control",     "no-cache")
        self.send_header("X-Accel-Buffering", "no")          # disable nginx buffering
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        # Send initial snapshot immediately so the browser doesn't wait 250 ms
        try:
            with _snapshot_lock:
                initial = _snapshot_cache
            self.wfile.write(b"data: " + initial + b"\n\n")
            self.wfile.flush()
        except Exception:
            pass

        try:
            while True:
                try:
                    frame = q.get(timeout=30)   # 30 s timeout = reconnect safety net
                    self.wfile.write(frame)
                    self.wfile.flush()
                except _queue.Empty:
                    # Send keepalive to prevent browser auto-disconnect
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with _sse_lock:
                if q in _sse_subscribers:
                    _sse_subscribers.remove(q)

    # ── Router ────────────────────────────────────────────────────────────
    def do_GET(self):
        if self.path == "/api/state":
            self._handle_api_state()
        elif self.path == "/api/stream":
            self._handle_sse()
        else:
            body = DASHBOARD_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type",   "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


# ── Ngrok ─────────────────────────────────────────────────────────────────────
def get_ngrok_url() -> str | None:
    for _ in range(8):
        try:
            resp    = requests.get("http://localhost:4040/api/tunnels", timeout=2)
            tunnels = resp.json().get("tunnels", [])
            for t in tunnels:
                url = t.get("public_url", "")
                if url.startswith("https://"):
                    return url
        except Exception:
            pass
        time.sleep(1)
    return None


def start_dashboard():
    """Start snapshot builder, SSE broadcaster, and HTTP server."""
    # Background threads
    threading.Thread(target=_snapshot_loop,   daemon=True, name="snap-builder").start()
    threading.Thread(target=_sse_broadcaster, daemon=True, name="sse-broadcast").start()

    server = ThreadedHTTPServer(("0.0.0.0", DASHBOARD_PORT), DashboardHandler)
    print(f"  Dashboard → http://localhost:{DASHBOARD_PORT}  (SSE real-time stream)")

    def check_ngrok():
        from bot.state import update_state
        url = get_ngrok_url()
        if url:
            print(f"\n  [NGROK] Public URL: {url}")
            for a in ASSET_NAMES:
                update_state(a, public_url=url)
        else:
            print(f"  [NGROK] Not detected. Run: ngrok http {DASHBOARD_PORT}")

    threading.Thread(target=check_ngrok, daemon=True).start()
    server.serve_forever()
