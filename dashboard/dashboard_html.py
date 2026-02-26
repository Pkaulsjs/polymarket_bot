import json
from bot.config import ASSET_NAMES, ASSETS, DASHBOARD_PORT


def _build_dashboard_html() -> str:
    asset_colors_js = json.dumps({a: ASSETS[a]["color"] for a in ASSET_NAMES})
    asset_names_js  = json.dumps(ASSET_NAMES)

    market_feed_rows = "\n".join(
        f'<div class="feed-item" id="feed-{a}" onclick="openAssetModal(\'{a}\')" style="border-left:3px solid {ASSETS[a]["color"]}22;">'
        f'<div class="feed-asset" style="color:{ASSETS[a]["color"]};">'
        f'<span class="feed-color-dot" style="background:{ASSETS[a]["color"]};"></span>{a}'
        f'<span class="feed-tf" id="feed-time-{a}"> / —m</span></div>'
        f'<div class="feed-price" id="feed-price-{a}" style="color:{ASSETS[a]["color"]};">$0.00</div>'
        f'<div class="feed-badge" id="feed-badge-{a}">—</div>'
        f'<div class="feed-vol" id="feed-vol-{a}">—</div>'
        f'</div>'
        for a in ASSET_NAMES
    )

    exec_log_rows = "".join(
        f'<div class="exec-item" id="exec-{a}" style="display:none;">'
        f'<div class="exec-time" id="exec-time-{a}">--:--:--</div>'
        f'<div class="exec-label" id="exec-label-{a}">ARENA_STRIKE: {a}</div>'
        f'<div class="exec-detail" id="exec-detail-{a}">Up or Down - 15s —</div>'
        f'</div>'
        for a in ASSET_NAMES
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>ARENA SNIPER v4.5</title>
<style>
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{
  background:#000;
  color:#e0e0d0;
  font-family:'Courier New',Courier,monospace;
  font-size:11px;
  height:100vh;
  overflow:hidden;
  display:flex;
  flex-direction:column;
}}

/* ── Top bar ── */
.topbar {{
  background:#0a0a08;
  border-bottom:1px solid #222;
  padding:4px 12px;
  display:flex;
  align-items:center;
  justify-content:space-between;
  flex-shrink:0;
  height:28px;
}}
.topbar-logo {{
  color:#c8c820;
  font-weight:bold;
  font-size:12px;
  letter-spacing:2px;
}}
.topbar-status {{
  display:flex;
  gap:16px;
  align-items:center;
  font-size:10px;
  color:#666;
}}
.topbar-status span {{ color:#aaa; }}
.topbar-mode {{
  padding:1px 8px;
  border-radius:2px;
  font-size:9px;
  letter-spacing:1px;
  font-weight:bold;
}}
.topbar-mode.dry  {{ background:#332200; color:#ffaa00; border:1px solid #554400; }}
.topbar-mode.live {{ background:#330000; color:#ff4444; border:1px solid #550000; }}
.topbar-mode.trial {{ background:#001133; color:#4488ff; border:1px solid #002266; }}

/* ── Main layout ── */
.main-layout {{
  display:flex;
  flex:1;
  overflow:hidden;
  min-height:0;
}}

/* ── LEFT: Market feed ── */
.sidebar-left {{
  width:220px;
  background:#060606;
  border-right:1px solid #1a1a1a;
  display:flex;
  flex-direction:column;
  flex-shrink:0;
  overflow:hidden;
}}
.sidebar-title {{
  padding:6px 10px;
  font-size:9px;
  color:#444;
  text-transform:uppercase;
  letter-spacing:2px;
  border-bottom:1px solid #111;
  display:flex;
  align-items:center;
  gap:6px;
}}
.live-dot {{
  width:6px; height:6px; border-radius:50%;
  background:#00ff41;
  animation:blink 1s steps(1) infinite;
}}
@keyframes blink {{ 0%,100%{{opacity:1}} 50%{{opacity:0}} }}

.feed-list {{
  flex:1;
  overflow-y:auto;
  overflow-x:hidden;
}}
.feed-item {{
  padding:8px 10px;
  border-bottom:1px solid #111;
  cursor:pointer;
  transition:background 0.2s, border-left-color 0.2s;
  display:grid;
  grid-template-columns:1fr auto;
  grid-template-rows:auto auto;
  gap:2px 8px;
}}
.feed-item:hover {{ background:#0d0d0d; }}
.feed-item.active {{ background:#111; }}
.feed-color-dot {{
  display:inline-block;
  width:7px; height:7px;
  border-radius:50%;
  margin-right:5px;
  vertical-align:middle;
  opacity:0.7;
}}
.feed-asset {{
  font-size:11px;
  font-weight:bold;
  grid-column:1;
  grid-row:1;
  display:flex;
  align-items:center;
}}
.feed-tf {{ color:#555; font-size:9px; font-weight:normal; margin-left:3px; }}
.feed-price {{
  font-size:12px;
  font-weight:bold;
  grid-column:2;
  grid-row:1;
  text-align:right;
}}
.feed-badge {{
  font-size:9px;
  grid-column:1;
  grid-row:2;
  letter-spacing:1px;
}}
.feed-badge.up   {{ color:#00ff41; }}
.feed-badge.down {{ color:#ff4444; }}
.feed-badge.idle {{ color:#555; }}
.feed-vol {{
  font-size:9px;
  color:#555;
  grid-column:2;
  grid-row:2;
  text-align:right;
}}

/* Live order book mini chart */
.orderbook-mini {{
  padding:8px 10px;
  border-top:1px solid #111;
  flex-shrink:0;
}}
.ob-title {{ font-size:8px; color:#444; text-transform:uppercase; letter-spacing:1px; margin-bottom:6px; }}
.ob-bars {{ display:flex; gap:1px; height:40px; align-items:flex-end; }}
.ob-bar {{ flex:1; min-height:2px; border-radius:1px 1px 0 0; transition:height 0.5s; }}

/* ── CENTER: Main chart area ── */
.center-area {{
  flex:1;
  display:flex;
  flex-direction:column;
  overflow:hidden;
  min-width:0;
}}

/* Stats bar */
.stats-bar {{
  background:#080808;
  border-bottom:1px solid #1a1a1a;
  padding:8px 16px;
  display:flex;
  align-items:center;
  gap:32px;
  flex-shrink:0;
}}
.stat-group {{
  display:flex;
  flex-direction:column;
  gap:1px;
}}
.stat-label {{ font-size:8px; color:#555; text-transform:uppercase; letter-spacing:1px; }}
.stat-val {{
  font-size:18px;
  font-weight:bold;
  color:#e0e0c0;
  font-family:'Courier New',monospace;
}}
.stat-val.positive {{ color:#00ff41; }}
.stat-val.negative {{ color:#ff4444; }}
.stat-val.grand {{ font-size:26px; color:#c8c820; }}

.stat-sub {{ font-size:9px; color:#555; }}
.stat-sep {{ width:1px; background:#1a1a1a; align-self:stretch; }}

.stat-bar-row {{
  display:flex;
  align-items:center;
  gap:8px;
}}
.stat-bar-track {{
  width:80px; height:4px; background:#1a1a1a; border-radius:2px; overflow:hidden;
}}
.stat-bar-fill {{ height:100%; background:#c8c820; border-radius:2px; transition:width 0.5s; }}

/* Chart area */
.chart-wrap {{
  flex:1;
  position:relative;
  overflow:hidden;
  min-height:0;
}}
.chart-tabs {{
  position:absolute;
  top:10px; left:16px;
  display:flex;
  gap:4px;
  z-index:10;
}}
.chart-tab-btn {{
  background:rgba(0,0,0,0.8);
  border:1px solid #333;
  color:#666;
  padding:3px 10px;
  font-size:9px;
  font-family:'Courier New',monospace;
  letter-spacing:1px;
  cursor:pointer;
  display:flex;
  align-items:center;
  gap:5px;
  border-radius:2px;
  transition:all 0.2s;
}}
.chart-tab-btn.active {{ border-color:#555; color:#ccc; background:rgba(20,20,20,0.9); }}
.chart-tab-dot {{ width:6px; height:6px; border-radius:50%; }}

canvas#mainChart {{ display:block; width:100%; height:100%; }}

/* Asset tab bar at bottom of chart */
.asset-tabs {{
  display:flex;
  gap:4px;
  padding:6px 12px;
  background:#060606;
  border-top:1px solid #111;
  flex-shrink:0;
  flex-wrap:wrap;
}}
.asset-tab {{
  padding:3px 12px;
  border:1px solid #222;
  background:#0a0a0a;
  color:#666;
  font-size:10px;
  font-family:'Courier New',monospace;
  cursor:pointer;
  border-radius:2px;
  transition:all 0.2s;
  display:flex;
  align-items:center;
  gap:5px;
}}
.asset-tab.active {{ border-color:#555; color:#ccc; background:#111; }}
.asset-tab.in-pos {{ color:#00ff41; }}
.asset-tab-dot {{ width:5px; height:5px; border-radius:50%; }}

/* Position bar */
.open-pos-bar {{
  padding:4px 12px;
  background:#060606;
  border-top:1px solid #111;
  display:flex;
  align-items:center;
  gap:8px;
  font-size:9px;
  color:#555;
  flex-shrink:0;
  overflow-x:auto;
  flex-wrap:nowrap;
}}
.open-pos-label {{ color:#444; text-transform:uppercase; letter-spacing:1px; flex-shrink:0; }}
.pos-chip {{
  padding:2px 8px;
  background:#0d1a0d;
  border:1px solid #1a3a1a;
  color:#00c832;
  border-radius:2px;
  font-size:9px;
  white-space:nowrap;
  cursor:pointer;
  flex-shrink:0;
}}
.pos-chip:hover {{ background:#102010; }}
.pos-chip.down {{
  background:#1a0d0d;
  border-color:#3a1a1a;
  color:#c83200;
}}

/* ── RIGHT: Execution log ── */
.sidebar-right {{
  width:280px;
  background:#040404;
  border-left:1px solid #1a1a1a;
  display:flex;
  flex-direction:column;
  flex-shrink:0;
}}
.exec-header {{
  padding:6px 10px;
  border-bottom:1px solid #111;
  display:flex;
  justify-content:space-between;
  align-items:center;
}}
.exec-header-title {{
  font-size:9px; color:#444;
  text-transform:uppercase; letter-spacing:2px;
}}
.exec-sync {{ font-size:8px; color:#333; }}
.exec-log {{
  flex:1;
  overflow-y:auto;
  font-size:9px;
  line-height:1.4;
}}
.exec-item {{
  padding:5px 10px;
  border-bottom:1px solid #0d0d0d;
  display:grid;
  grid-template-columns:auto 1fr;
  grid-template-rows:auto auto;
  gap:1px 8px;
}}
.exec-time {{
  font-size:8px; color:#333;
  grid-column:1; grid-row:1;
  white-space:nowrap;
}}
.exec-label {{
  font-size:9px; color:#666;
  grid-column:2; grid-row:1;
  font-weight:bold;
}}
.exec-detail {{
  grid-column:1/-1; grid-row:2;
  font-size:9px;
  white-space:nowrap;
  overflow:hidden;
  text-overflow:ellipsis;
}}
.exec-detail.positive {{ color:#00c832; }}
.exec-detail.negative {{ color:#c83200; }}
.exec-detail.neutral  {{ color:#888; }}

/* ── Detail panel (bottom of right sidebar) ── */
.detail-panel {{
  border-top:1px solid #111;
  padding:8px 10px;
  flex-shrink:0;
  display:grid;
  grid-template-columns:1fr 1fr;
  gap:4px 12px;
}}
.detail-item {{ display:flex; flex-direction:column; gap:1px; }}
.detail-label {{ font-size:7px; color:#444; text-transform:uppercase; letter-spacing:1px; }}
.detail-val {{ font-size:11px; color:#aaa; font-weight:bold; }}
.detail-val.green  {{ color:#00c832; }}
.detail-val.red    {{ color:#c83200; }}
.detail-val.yellow {{ color:#c8c820; }}

/* ── Bottom metrics ── */
.bottom-metrics {{
  padding:4px 10px;
  border-top:1px solid #111;
  display:flex;
  justify-content:space-between;
  font-size:9px;
  color:#444;
  flex-shrink:0;
}}

/* scrollbars */
::-webkit-scrollbar {{ width:4px; }}
::-webkit-scrollbar-track {{ background:#000; }}
::-webkit-scrollbar-thumb {{ background:#222; border-radius:2px; }}

/* ── Asset Modal ── */
.asset-modal-overlay {{
  display:none;
  position:fixed;
  inset:0;
  background:rgba(0,0,0,0.85);
  z-index:1000;
  align-items:center;
  justify-content:center;
}}
.asset-modal-overlay.open {{
  display:flex;
}}
.asset-modal {{
  background:#0a0a08;
  border:1px solid #333;
  border-radius:4px;
  width:420px;
  max-height:80vh;
  overflow-y:auto;
  padding:0;
  box-shadow:0 0 40px rgba(0,0,0,0.8);
}}
.modal-header {{
  padding:12px 16px;
  display:flex;
  align-items:center;
  justify-content:space-between;
  border-bottom:1px solid #1a1a1a;
}}
.modal-asset-name {{
  font-size:18px;
  font-weight:bold;
  letter-spacing:3px;
  display:flex;
  align-items:center;
  gap:10px;
}}
.modal-color-bar {{
  width:4px;
  height:24px;
  border-radius:2px;
}}
.modal-close {{
  background:none;
  border:1px solid #333;
  color:#888;
  cursor:pointer;
  padding:2px 8px;
  font-size:11px;
  font-family:'Courier New',monospace;
  border-radius:2px;
}}
.modal-close:hover {{ color:#ccc; border-color:#666; }}
.modal-body {{
  padding:12px 16px;
}}
.modal-prices {{
  display:flex;
  gap:12px;
  margin-bottom:12px;
}}
.modal-price-box {{
  flex:1;
  padding:10px;
  border-radius:3px;
  text-align:center;
}}
.modal-price-box.up-box {{
  background:rgba(0,200,50,0.08);
  border:1px solid rgba(0,200,50,0.2);
}}
.modal-price-box.dn-box {{
  background:rgba(200,50,0,0.08);
  border:1px solid rgba(200,50,0,0.2);
}}
.modal-price-label {{ font-size:8px; color:#666; text-transform:uppercase; letter-spacing:1px; margin-bottom:4px; }}
.modal-price-val {{ font-size:22px; font-weight:bold; }}
.modal-price-box.up-box .modal-price-val {{ color:#00ff41; }}
.modal-price-box.dn-box .modal-price-val {{ color:#ff4444; }}
.modal-grid {{
  display:grid;
  grid-template-columns:1fr 1fr;
  gap:8px;
  margin-bottom:12px;
}}
.modal-stat {{
  padding:8px;
  background:#080808;
  border:1px solid #1a1a1a;
  border-radius:3px;
}}
.modal-stat-label {{ font-size:7px; color:#555; text-transform:uppercase; letter-spacing:1px; margin-bottom:3px; }}
.modal-stat-val {{ font-size:13px; font-weight:bold; color:#bbb; }}
.modal-stat-val.green {{ color:#00c832; }}
.modal-stat-val.red   {{ color:#c83200; }}
.modal-stat-val.yellow {{ color:#c8c820; }}
.modal-section-title {{
  font-size:8px; color:#444; text-transform:uppercase; letter-spacing:2px;
  margin:10px 0 6px 0;
  border-bottom:1px solid #111;
  padding-bottom:3px;
}}
.modal-recent-round {{
  display:flex;
  justify-content:space-between;
  padding:4px 0;
  border-bottom:1px solid #0d0d0d;
  font-size:9px;
}}
.modal-recent-round .r-outcome {{ font-weight:bold; }}
.modal-recent-round .r-win {{ color:#00c832; }}
.modal-recent-round .r-loss {{ color:#c83200; }}
.modal-canvas-wrap {{
  height:100px;
  position:relative;
  margin-bottom:10px;
  background:#050505;
  border:1px solid #1a1a1a;
  border-radius:3px;
  overflow:hidden;
}}
canvas.modal-canvas {{ width:100%; height:100%; display:block; }}
.modal-status-bar {{
  padding:6px 8px;
  background:#060606;
  border:1px solid #1a1a1a;
  border-radius:3px;
  font-size:9px;
  color:#888;
  margin-bottom:8px;
}}
</style>
</head>
<body>

<!-- Top bar -->
<div class="topbar">
  <div class="topbar-logo">▶ ARENA SNIPER v4.5</div>
  <div class="topbar-status">
    <span>LATENCY <span id="latency">—ms</span></span>
    <span>CLOB <span style="color:#00c832;">SECURE</span></span>
    <span>API <span style="color:#c8c820;">POLYMARKET_GAMMA</span></span>
    <span>FEES <span id="total-fees">$0.00</span></span>
    <span id="modeBadge" class="topbar-mode dry">DRY RUN</span>
  </div>
</div>

<!-- Main layout -->
<div class="main-layout">

  <!-- LEFT: Market feed -->
  <div class="sidebar-left">
    <div class="sidebar-title">
      <div class="live-dot"></div>
      MARKET FEED
    </div>
    <div class="feed-list" id="feedList">
      {market_feed_rows}
    </div>
    <div class="orderbook-mini">
      <div class="ob-title">LIVE ORDER BOOK</div>
      <div class="ob-bars" id="obBars"></div>
    </div>
  </div>

  <!-- CENTER: Main chart -->
  <div class="center-area">

    <!-- Stats bar -->
    <div class="stats-bar">
      <div class="stat-group">
        <div class="stat-label">TOTAL EQUITY</div>
        <div class="stat-val grand" id="totalEquity">$0.00</div>
      </div>
      <div class="stat-sep"></div>
      <div class="stat-group">
        <div class="stat-label">TRADES</div>
        <div class="stat-val" id="totalTrades">0</div>
      </div>
      <div class="stat-group">
        <div class="stat-label">WIN RATE</div>
        <div class="stat-val" id="winRate">0.0%</div>
        <div class="stat-bar-row" style="margin-top:3px;">
          <div class="stat-bar-track"><div class="stat-bar-fill" id="winRateBar" style="width:0%"></div></div>
        </div>
      </div>
      <div class="stat-group">
        <div class="stat-label">OPEN POS</div>
        <div class="stat-val" id="openPos">0</div>
      </div>
      <div class="stat-group">
        <div class="stat-label">TPR</div>
        <div class="stat-val" id="tpr">0.0</div>
        <div class="stat-sub">trades / round</div>
      </div>
      <div class="stat-group">
        <div class="stat-label">TOTAL P&L</div>
        <div class="stat-val positive" id="totalPnl">+$0.00</div>
      </div>
      <div class="stat-group">
        <div class="stat-label">FEES</div>
        <div class="stat-val" id="feesDisplay">$0.00</div>
      </div>
    </div>

    <!-- Chart -->
    <div class="chart-wrap">
      <div class="chart-tabs">
        <button class="chart-tab-btn active" onclick="setChartMode('price')" id="cTab-price">
          <span class="chart-tab-dot" style="background:#c8c820;"></span>PRICE ACTION
        </button>
        <button class="chart-tab-btn" onclick="setChartMode('equity')" id="cTab-equity">
          <span class="chart-tab-dot" style="background:#00c832;"></span>EQUITY CURVE
        </button>
      </div>
      <canvas id="mainChart"></canvas>
    </div>

    <!-- Asset tabs -->
    <div class="asset-tabs" id="assetTabs">
      <div class="asset-tab active" id="atab-ALL" onclick="selectAsset('ALL')">
        <div class="asset-tab-dot" style="background:#00ff41;"></div>ALL
      </div>
      {chr(10).join(f'<div class="asset-tab" id="atab-{a}" onclick="selectAsset(\'{a}\'); openAssetModal(\'{a}\')" title="Click to view {a} details" style="cursor:pointer;"><div class="asset-tab-dot" style="background:{ASSETS[a]["color"]};opacity:0.4;"></div><span style="color:{ASSETS[a]["color"]};opacity:0.8;">{a}</span></div>' for a in ASSET_NAMES)}
    </div>

    <!-- Open positions bar -->
    <div class="open-pos-bar">
      <span class="open-pos-label">OPEN POSITIONS:</span>
      <div id="openPosList" style="display:flex;gap:4px;flex-wrap:nowrap;">
        <span style="color:#333;">none</span>
      </div>
    </div>

  </div><!-- /center-area -->

  <!-- RIGHT: Execution log -->
  <div class="sidebar-right">
    <div class="exec-header">
      <div class="exec-header-title">EXECUTION LOG</div>
      <div class="exec-sync" id="lastUpdated">● SYNC</div>
    </div>
    <div class="exec-log" id="execLog">
      {exec_log_rows}
    </div>
    <div class="detail-panel" id="detailPanel">
      <div class="detail-item">
        <div class="detail-label">AVG LATENCY</div>
        <div class="detail-val yellow" id="dp-latency">—ms</div>
      </div>
      <div class="detail-item">
        <div class="detail-label">TOTAL SPENT</div>
        <div class="detail-val" id="dp-spent">$0.00</div>
      </div>
      <div class="detail-item">
        <div class="detail-label">DAILY P&L</div>
        <div class="detail-val green" id="dp-daily-pnl">+$0.00</div>
      </div>
      <div class="detail-item">
        <div class="detail-label">BALANCE</div>
        <div class="detail-val" id="dp-balance">$0.00</div>
      </div>
    </div>
    <div class="bottom-metrics">
      <span id="bm-left">0 / 0</span>
      <span id="bm-right">—ms</span>
    </div>
  </div>

</div><!-- /main-layout -->

<!-- Asset Detail Modal -->
<div class="asset-modal-overlay" id="assetModalOverlay" onclick="closeModalOnOverlay(event)">
  <div class="asset-modal" id="assetModal">
    <div class="modal-header">
      <div class="modal-asset-name">
        <div class="modal-color-bar" id="modal-color-bar"></div>
        <span id="modal-asset-name-text">—</span>
      </div>
      <button class="modal-close" onclick="closeAssetModal()">✕ CLOSE</button>
    </div>
    <div class="modal-body">
      <div class="modal-prices">
        <div class="modal-price-box up-box">
          <div class="modal-price-label">▲ YES / UP</div>
          <div class="modal-price-val" id="modal-up-price">—</div>
        </div>
        <div class="modal-price-box dn-box">
          <div class="modal-price-label">▼ NO / DOWN</div>
          <div class="modal-price-val" id="modal-dn-price">—</div>
        </div>
      </div>

      <div class="modal-canvas-wrap">
        <canvas class="modal-canvas" id="modalChart"></canvas>
      </div>

      <div class="modal-status-bar" id="modal-status">Scanning...</div>

      <div class="modal-grid">
        <div class="modal-stat">
          <div class="modal-stat-label">Time Left</div>
          <div class="modal-stat-val yellow" id="modal-time-left">—</div>
        </div>
        <div class="modal-stat">
          <div class="modal-stat-label">Position</div>
          <div class="modal-stat-val" id="modal-position">—</div>
        </div>
        <div class="modal-stat">
          <div class="modal-stat-label">Current P&L</div>
          <div class="modal-stat-val" id="modal-pnl-current">—</div>
        </div>
        <div class="modal-stat">
          <div class="modal-stat-label">Total P&L</div>
          <div class="modal-stat-val" id="modal-pnl-total">—</div>
        </div>
        <div class="modal-stat">
          <div class="modal-stat-label">Entry YES</div>
          <div class="modal-stat-val" id="modal-entry-yes">—</div>
        </div>
        <div class="modal-stat">
          <div class="modal-stat-label">Entry NO</div>
          <div class="modal-stat-val" id="modal-entry-no">—</div>
        </div>
        <div class="modal-stat">
          <div class="modal-stat-label">YES Shares</div>
          <div class="modal-stat-val" id="modal-yes-shares">—</div>
        </div>
        <div class="modal-stat">
          <div class="modal-stat-label">NO Shares</div>
          <div class="modal-stat-val" id="modal-no-shares">—</div>
        </div>
      </div>

      <div class="modal-section-title">RECENT ROUNDS</div>
      <div id="modal-recent-rounds"></div>
    </div>
  </div>
</div>

<script>
const ASSET_COLORS = {asset_colors_js};
const ASSET_NAMES  = {asset_names_js};

// ── State ─────────────────────────────────────────────────────────────────────
let currentAsset  = 'ALL';
let chartMode     = 'price';
let equityHistory = [];
let priceHistory  = {{}};
ASSET_NAMES.forEach(a => priceHistory[a] = []);
let lastFetchMs   = 0;
let execMessages  = [];
let allStateData  = {{}};   // latest full state snapshot
let modalAsset    = null;   // currently open modal asset
let storedEndTimes = {{}};  // asset -> Unix epoch seconds (from server), for client-side countdown
ASSET_NAMES.forEach(a => storedEndTimes[a] = 0);

// Chart canvas
const canvas = document.getElementById('mainChart');
const ctx    = canvas.getContext('2d');

// Modal chart canvas
const mCanvas = document.getElementById('modalChart');
const mCtx    = mCanvas ? mCanvas.getContext('2d') : null;

// Resize canvas to fill its container
function resizeCanvas() {{
  const wrap = canvas.parentElement;
  canvas.width  = wrap.clientWidth  * window.devicePixelRatio;
  canvas.height = wrap.clientHeight * window.devicePixelRatio;
  canvas.style.width  = wrap.clientWidth  + 'px';
  canvas.style.height = wrap.clientHeight + 'px';
  ctx.scale(window.devicePixelRatio, window.devicePixelRatio);
  if (mCanvas) {{
    const mWrap = mCanvas.parentElement;
    mCanvas.width  = mWrap.clientWidth  * window.devicePixelRatio;
    mCanvas.height = mWrap.clientHeight * window.devicePixelRatio;
    mCanvas.style.width  = mWrap.clientWidth  + 'px';
    mCanvas.style.height = mWrap.clientHeight + 'px';
    mCtx.scale(window.devicePixelRatio, window.devicePixelRatio);
  }}
  drawChart();
}}
window.addEventListener('resize', resizeCanvas);

// ── Bezier path helpers ────────────────────────────────────────────────────────
// tracePath: appends a smooth quadratic bezier to the CURRENT open path.
// Does NOT call beginPath() — safe to use inside fill paths.
function tracePath(ctx2, pts) {{
  if (pts.length < 1) return;
  ctx2.moveTo(pts[0].x, pts[0].y);
  for (let i = 1; i < pts.length - 1; i++) {{
    const mx = (pts[i].x + pts[i+1].x) / 2;
    const my = (pts[i].y + pts[i+1].y) / 2;
    ctx2.quadraticCurveTo(pts[i].x, pts[i].y, mx, my);
  }}
  ctx2.lineTo(pts[pts.length-1].x, pts[pts.length-1].y);
}}

// strokeLine: stroke a smooth bezier through pts (handles beginPath/stroke).
function strokeLine(ctx2, pts) {{
  if (pts.length < 2) return;
  ctx2.beginPath();
  tracePath(ctx2, pts);
  ctx2.stroke();
}}

// fillArea: fill the polygon between the smooth curve and baseY.
// FIX: the old pattern used drawSmoothLine (which called beginPath) inside a
// fill path — that reset the path to just the curve, producing a triangle.
// This function owns its own beginPath and properly closes down to baseY.
function fillArea(ctx2, pts, baseY) {{
  if (pts.length < 2) return;
  ctx2.beginPath();
  ctx2.moveTo(pts[0].x, baseY);
  ctx2.lineTo(pts[0].x, pts[0].y);
  for (let i = 1; i < pts.length - 1; i++) {{
    const mx = (pts[i].x + pts[i+1].x) / 2;
    const my = (pts[i].y + pts[i+1].y) / 2;
    ctx2.quadraticCurveTo(pts[i].x, pts[i].y, mx, my);
  }}
  ctx2.lineTo(pts[pts.length-1].x, pts[pts.length-1].y);
  ctx2.lineTo(pts[pts.length-1].x, baseY);
  ctx2.closePath();
  ctx2.fill();
}}

// Legacy alias so any remaining call sites keep working
function drawSmoothLine(ctx2, pts) {{ strokeLine(ctx2, pts); }}

// ── Chart rendering ────────────────────────────────────────────────────────────
function drawChart() {{
  const W = canvas.width  / window.devicePixelRatio;
  const H = canvas.height / window.devicePixelRatio;
  ctx.clearRect(0, 0, W, H);

  // Background vignette
  const bgGrad = ctx.createRadialGradient(W/2, H/2, 0, W/2, H/2, Math.max(W,H) * 0.85);
  bgGrad.addColorStop(0,   '#0e0e0c');
  bgGrad.addColorStop(0.65,'#090909');
  bgGrad.addColorStop(1,   '#040403');
  ctx.fillStyle = bgGrad;
  ctx.fillRect(0, 0, W, H);

  // Extra right padding so label pills don't overflow
  const PAD_L = 58, PAD_R = 86, PAD_T = 36, PAD_B = 26;
  const CW = W - PAD_L - PAD_R;
  const CH = H - PAD_T - PAD_B;

  // Vertical grid lines
  for (let i = 0; i <= 8; i++) {{
    const x = PAD_L + (CW / 8) * i;
    ctx.strokeStyle = 'rgba(255,255,255,0.022)';
    ctx.lineWidth = 1;
    ctx.setLineDash([2, 14]);
    ctx.beginPath(); ctx.moveTo(x, PAD_T); ctx.lineTo(x, PAD_T + CH); ctx.stroke();
    ctx.setLineDash([]);
  }}

  if (chartMode === 'equity') {{
    // Horizontal equity grid drawn inside drawEquityCurve with dollar labels
    drawEquityCurve(ctx, PAD_L, PAD_T, CW, CH);
    ctx.fillStyle = 'rgba(0,200,60,0.45)';
    ctx.font = 'bold 9px Courier New'; ctx.textAlign = 'left';
    ctx.fillText('■ EQUITY CURVE', PAD_L + 4, PAD_T - 10);
  }} else {{
    // Price grid: 0 / 25 / 50 / 75 / 100¢
    for (let i = 0; i <= 4; i++) {{
      const pct = 1 - i / 4;
      const y   = PAD_T + (CH / 4) * i;
      const is50 = Math.abs(pct - 0.5) < 0.01;
      ctx.strokeStyle = is50 ? 'rgba(200,200,80,0.14)' : 'rgba(255,255,255,0.04)';
      ctx.lineWidth   = is50 ? 1.5 : 1;
      ctx.setLineDash(is50 ? [7,5] : [3,10]);
      ctx.beginPath(); ctx.moveTo(PAD_L, y); ctx.lineTo(PAD_L + CW, y); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = is50 ? 'rgba(200,200,80,0.75)' : 'rgba(110,110,90,0.55)';
      ctx.font      = (is50 ? 'bold ' : '') + '9px Courier New';
      ctx.textAlign = 'right';
      ctx.fillText((pct * 100).toFixed(0) + '¢', PAD_L - 5, y + 3);
    }}
    drawPriceAction(ctx, PAD_L, PAD_T, CW, CH);
    const lbl = currentAsset === 'ALL' ? 'PRICE ACTION — ALL' : 'PRICE ACTION — ' + currentAsset;
    ctx.fillStyle = 'rgba(200,200,80,0.45)';
    ctx.font = 'bold 9px Courier New'; ctx.textAlign = 'left';
    ctx.fillText(lbl, PAD_L + 4, PAD_T - 10);
  }}

  // Axis borders
  ctx.strokeStyle = 'rgba(255,255,255,0.10)'; ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(PAD_L, PAD_T); ctx.lineTo(PAD_L, PAD_T + CH); ctx.lineTo(PAD_L + CW, PAD_T + CH);
  ctx.stroke();

  // LIVE pulse dot (top-right)
  const _pulse = 0.5 + 0.5 * Math.sin(Date.now() / 380);
  ctx.save();
  ctx.fillStyle = `rgba(0,255,65,${{(0.45 + _pulse * 0.45).toFixed(2)}})`;
  ctx.shadowColor = '#00ff41'; ctx.shadowBlur = 5 * _pulse;
  ctx.beginPath(); ctx.arc(W - PAD_R + 14, PAD_T - 11, 3, 0, Math.PI * 2); ctx.fill();
  ctx.restore();
}}

function drawEquityCurve(ctx2, x0, y0, cw, ch) {{
  // Draw horizontal grid lines with dollar-value labels
  const _drawEqGrid = (mnV, mxV, rng) => {{
    const steps = 5;
    for (let i = 0; i <= steps; i++) {{
      const v  = mnV + (rng * i / steps);
      const y  = y0 + ch - ((v - mnV) / rng) * ch * 0.88 + ch * 0.06;
      if (y < y0 - 2 || y > y0 + ch + 2) continue;
      const is0 = Math.abs(v) < 0.005 * rng;
      ctx2.strokeStyle = is0 ? 'rgba(200,200,80,0.20)' : 'rgba(255,255,255,0.035)';
      ctx2.lineWidth   = is0 ? 1.5 : 1;
      ctx2.setLineDash(is0 ? [6,5] : [3,10]);
      ctx2.beginPath(); ctx2.moveTo(x0, y); ctx2.lineTo(x0 + cw, y); ctx2.stroke();
      ctx2.setLineDash([]);
      const lbl = (v >= 0 ? '+$' : '-$') + Math.abs(v).toFixed(2);
      ctx2.fillStyle = is0 ? 'rgba(200,200,80,0.75)' : 'rgba(130,130,110,0.55)';
      ctx2.font      = (is0 ? 'bold ' : '') + '8px Courier New';
      ctx2.textAlign = 'right';
      ctx2.fillText(lbl, x0 - 4, y + 3);
    }}
  }};

  if (equityHistory.length < 2) {{
    _drawEqGrid(-5, 5, 10);
    ctx2.fillStyle = 'rgba(255,255,255,0.07)';
    ctx2.font = '10px Courier New'; ctx2.textAlign = 'center';
    ctx2.fillText('AWAITING FIRST ROUND…', x0 + cw / 2, y0 + ch / 2);
    return;
  }}

  const vals  = equityHistory.map(p => p.v);
  const rawMin = Math.min(...vals);
  const rawMax = Math.max(...vals);
  const span   = Math.max(Math.abs(rawMax - rawMin), 0.30);
  const minV   = Math.min(rawMin - span * 0.12, -0.01);
  const maxV   = Math.max(rawMax + span * 0.12,  0.01);
  const range  = maxV - minV;

  _drawEqGrid(minV, maxV, range);

  const toY  = v => y0 + ch - ((v - minV) / range) * ch * 0.88 + ch * 0.06;
  const pts  = equityHistory.map((p, i) => ({{
    x: x0 + (i / Math.max(equityHistory.length - 1, 1)) * cw,
    y: toY(p.v),
  }}));

  const lastVal = equityHistory[equityHistory.length - 1].v;
  const isPos   = lastVal >= 0;
  const lineClr = isPos ? '#00d43c' : '#d43c00';
  const glowClr = isPos ? '#00ff41' : '#ff4422';
  const rgb     = isPos ? '0,212,60' : '212,60,0';
  const baseY   = Math.min(toY(0), y0 + ch);  // fill down to $0 line or chart bottom

  // Gradient fill — FIX: use fillArea so path isn't broken by beginPath inside
  const grad = ctx2.createLinearGradient(0, y0, 0, y0 + ch);
  grad.addColorStop(0,    `rgba(${{rgb}},0.30)`);
  grad.addColorStop(0.55, `rgba(${{rgb}},0.10)`);
  grad.addColorStop(1,    `rgba(${{rgb}},0.00)`);
  ctx2.fillStyle = grad;
  fillArea(ctx2, pts, baseY);

  // Glow pass
  ctx2.save();
  ctx2.shadowColor = glowClr; ctx2.shadowBlur = 16;
  ctx2.strokeStyle = lineClr + '55'; ctx2.lineWidth = 5;
  strokeLine(ctx2, pts);
  ctx2.restore();

  // Crisp line
  ctx2.save();
  ctx2.strokeStyle = lineClr; ctx2.lineWidth = 2;
  strokeLine(ctx2, pts);
  ctx2.restore();

  // Pulsing endpoint dot
  const last  = pts[pts.length - 1];
  const pulse = 0.5 + 0.5 * Math.sin(Date.now() / 300);
  ctx2.save();
  ctx2.shadowColor = glowClr; ctx2.shadowBlur = 10 + pulse * 12;
  ctx2.fillStyle   = glowClr;
  ctx2.beginPath(); ctx2.arc(last.x, last.y, 3.5 + pulse * 1.2, 0, Math.PI * 2); ctx2.fill();
  ctx2.restore();

  // Value pill — clamped so it never overflows the chart bounds
  const labelStr = (lastVal >= 0 ? '+$' : '-$') + Math.abs(lastVal).toFixed(2);
  ctx2.font = 'bold 11px Courier New';
  const tw = ctx2.measureText(labelStr).width;
  const lx = Math.max(x0 + 4, Math.min(last.x + 8, x0 + cw - tw - 16));
  const ly = Math.max(y0 + 10, Math.min(last.y, y0 + ch - 10));
  ctx2.fillStyle = isPos ? 'rgba(0,150,40,0.35)' : 'rgba(150,40,0,0.35)';
  ctx2.beginPath(); ctx2.roundRect(lx - 3, ly - 10, tw + 14, 17, 3); ctx2.fill();
  ctx2.fillStyle = glowClr; ctx2.textAlign = 'left';
  ctx2.fillText(labelStr, lx + 4, ly + 3);
}}

// ── Hex colour → rgb components helper ────────────────────────────────────────
function hexToRgb(hex) {{
  const r = parseInt(hex.slice(1,3),16);
  const g = parseInt(hex.slice(3,5),16);
  const b = parseInt(hex.slice(5,7),16);
  return [r, g, b];
}}

function drawLabelPill(ctx2, text, x, y, color) {{
  ctx2.font = 'bold 9px Courier New';
  ctx2.textAlign = 'left';
  const tw = ctx2.measureText(text).width + 10;
  ctx2.fillStyle = color + '33';
  ctx2.beginPath();
  ctx2.roundRect(x - 2, y - 9, tw, 14, 3);
  ctx2.fill();
  ctx2.fillStyle = color;
  ctx2.fillText(text, x + 2, y + 2);
}}

function drawPriceAction(ctx2, x0, y0, cw, ch) {{
  const pulse = 0.5 + 0.5 * Math.sin(Date.now() / 360);

  if (currentAsset !== 'ALL') {{
    // ── Single-asset view: YES + NO lines ──────────────────────────────────
    const hist  = priceHistory[currentAsset];
    if (!hist || hist.length < 2) {{
      ctx2.fillStyle = 'rgba(255,255,255,0.07)';
      ctx2.font = '10px Courier New'; ctx2.textAlign = 'center';
      ctx2.fillText('WAITING FOR ' + currentAsset + ' DATA…', x0 + cw / 2, y0 + ch / 2);
      return;
    }}
    const color      = ASSET_COLORS[currentAsset] || '#c8c820';
    const [cR,cG,cB] = hexToRgb(color);
    const allP       = hist.flatMap(p => [p.up, p.dn]);
    const minP       = Math.max(0, Math.min(...allP) - 0.04);
    const maxP       = Math.min(1, Math.max(...allP) + 0.04);
    const rangeP     = maxP - minP || 0.10;
    const toY        = v => y0 + ch - ((v - minP) / rangeP) * ch * 0.88 + ch * 0.04;
    const toX        = i => x0 + (i / Math.max(hist.length - 1, 1)) * cw;
    const upPts      = hist.map((p, i) => ({{ x: toX(i), y: toY(p.up) }}));
    const dnPts      = hist.map((p, i) => ({{ x: toX(i), y: toY(p.dn) }}));
    const baseY      = y0 + ch;

    // 50c midline
    const midY = toY(0.5);
    if (midY > y0 && midY < y0 + ch) {{
      ctx2.strokeStyle = 'rgba(200,200,80,0.18)'; ctx2.lineWidth = 1; ctx2.setLineDash([7,5]);
      ctx2.beginPath(); ctx2.moveTo(x0, midY); ctx2.lineTo(x0 + cw, midY); ctx2.stroke();
      ctx2.setLineDash([]);
    }}

    // Faint asset watermark
    ctx2.fillStyle = color + '16';
    ctx2.font = 'bold 48px Courier New'; ctx2.textAlign = 'center';
    ctx2.fillText(currentAsset, x0 + cw / 2, y0 + ch / 2 + 16);

    // UP fill + line (FIX: fillArea instead of broken manual path)
    const upGrad = ctx2.createLinearGradient(0, y0, 0, y0 + ch);
    upGrad.addColorStop(0, `rgba(${{cR}},${{cG}},${{cB}},0.22)`);
    upGrad.addColorStop(1, `rgba(${{cR}},${{cG}},${{cB}},0.00)`);
    ctx2.fillStyle = upGrad;
    fillArea(ctx2, upPts, baseY);

    ctx2.save();
    ctx2.shadowColor = color; ctx2.shadowBlur = 10;
    ctx2.strokeStyle = color; ctx2.lineWidth = 2.5;
    strokeLine(ctx2, upPts);
    ctx2.restore();

    // DN fill + line
    const dnGrad = ctx2.createLinearGradient(0, y0, 0, y0 + ch);
    dnGrad.addColorStop(0, 'rgba(200,60,60,0.16)');
    dnGrad.addColorStop(1, 'rgba(200,60,60,0.00)');
    ctx2.fillStyle = dnGrad;
    fillArea(ctx2, dnPts, baseY);

    ctx2.save();
    ctx2.shadowColor = '#ff5555'; ctx2.shadowBlur = 8;
    ctx2.strokeStyle = '#cc3333'; ctx2.lineWidth = 2;
    ctx2.setLineDash([5, 3]); strokeLine(ctx2, dnPts); ctx2.setLineDash([]);
    ctx2.restore();

    // Pulsing endpoint dots
    const lastUp = upPts[upPts.length - 1];
    const lastDn = dnPts[dnPts.length - 1];
    ctx2.save();
    ctx2.shadowColor = color; ctx2.shadowBlur = 12 + pulse * 10; ctx2.fillStyle = color;
    ctx2.beginPath(); ctx2.arc(lastUp.x, lastUp.y, 3.5 + pulse, 0, Math.PI * 2); ctx2.fill();
    ctx2.restore();
    ctx2.save();
    ctx2.shadowColor = '#ff5555'; ctx2.shadowBlur = 10 + pulse * 8; ctx2.fillStyle = '#ff5555';
    ctx2.beginPath(); ctx2.arc(lastDn.x, lastDn.y, 3 + pulse * 0.8, 0, Math.PI * 2); ctx2.fill();
    ctx2.restore();

    // Labels in right-padding zone — clamped vertically, separated if overlapping
    const lastUpV = hist[hist.length - 1].up;
    const lastDnV = hist[hist.length - 1].dn;
    ctx2.font = 'bold 9px Courier New'; ctx2.textAlign = 'left';
    const lx = x0 + cw + 6;
    const ly_up = Math.max(y0 + 8, Math.min(lastUp.y, y0 + ch - 8));
    ctx2.fillStyle = color + 'dd';
    ctx2.fillText('▲ ' + (lastUpV * 100).toFixed(1) + '¢', lx, ly_up + 3);

    let ly_dn = Math.max(y0 + 8, Math.min(lastDn.y, y0 + ch - 8));
    if (Math.abs(ly_dn - ly_up) < 14) ly_dn = ly_up + 14;
    ly_dn = Math.min(ly_dn, y0 + ch - 8);
    ctx2.fillStyle = '#cc4444dd';
    ctx2.fillText('▼ ' + (lastDnV * 100).toFixed(1) + '¢', lx, ly_dn + 3);

  }} else {{
    // ── ALL view: dominant side per asset ──────────────────────────────────
    let allPoints = [];
    ASSET_NAMES.forEach(a => {{ if (priceHistory[a].length > 0) allPoints = allPoints.concat(priceHistory[a]); }});
    if (allPoints.length < 2) {{
      ctx2.fillStyle = 'rgba(255,255,255,0.07)';
      ctx2.font = '10px Courier New'; ctx2.textAlign = 'center';
      ctx2.fillText('AWAITING DATA…', x0 + cw / 2, y0 + ch / 2); return;
    }}

    const allP  = allPoints.flatMap(p => [p.up, p.dn]);
    const minP  = Math.max(0, Math.min(...allP) - 0.03);
    const maxP  = Math.min(1, Math.max(...allP) + 0.03);
    const rangeP = maxP - minP || 0.01;
    const toY    = v => y0 + ch - ((v - minP) / rangeP) * ch * 0.88 + ch * 0.04;

    // 50c midline
    const midY = toY(0.5);
    if (midY > y0 && midY < y0 + ch) {{
      ctx2.strokeStyle = 'rgba(200,200,80,0.14)'; ctx2.lineWidth = 1; ctx2.setLineDash([7,5]);
      ctx2.beginPath(); ctx2.moveTo(x0, midY); ctx2.lineTo(x0 + cw, midY); ctx2.stroke();
      ctx2.setLineDash([]);
    }}

    const labelSet = [];
    ASSET_NAMES.forEach(a => {{
      const hist = priceHistory[a];
      if (hist.length < 2) return;
      const color      = ASSET_COLORS[a] || '#c8c820';
      const [hR,hG,hB] = hexToRgb(color);
      const pts  = hist.map((p, i) => ({{ x: x0 + (i / Math.max(hist.length-1,1)) * cw, y: toY(Math.max(p.up, p.dn)) }}));
      const baseY = y0 + ch;

      const aGrad = ctx2.createLinearGradient(0, y0, 0, y0 + ch);
      aGrad.addColorStop(0, `rgba(${{hR}},${{hG}},${{hB}},0.15)`);
      aGrad.addColorStop(1, `rgba(${{hR}},${{hG}},${{hB}},0.00)`);
      ctx2.fillStyle = aGrad;
      fillArea(ctx2, pts, baseY);   // FIX: proper fill (no triangle)

      ctx2.save();
      ctx2.shadowColor = color; ctx2.shadowBlur = 7;
      ctx2.strokeStyle = color; ctx2.lineWidth = 2;
      strokeLine(ctx2, pts);
      ctx2.restore();

      // Pulsing tip dot
      const last = pts[pts.length - 1];
      ctx2.save();
      ctx2.shadowColor = color; ctx2.shadowBlur = 10 + pulse * 9; ctx2.fillStyle = color;
      ctx2.beginPath(); ctx2.arc(last.x, last.y, 3 + pulse * 0.9, 0, Math.PI * 2); ctx2.fill();
      ctx2.restore();

      const lastV = hist[hist.length - 1];
      const domV  = Math.max(lastV.up, lastV.dn);
      labelSet.push({{ a, color, y: last.y, label: a + ' ' + (domV * 100).toFixed(0) + '¢' }});
    }});

    // De-collide and render labels in right-padding zone
    labelSet.sort((a, b) => a.y - b.y);
    const minGap = 14;
    for (let i = 1; i < labelSet.length; i++) {{
      if (labelSet[i].y - labelSet[i-1].y < minGap) labelSet[i].y = labelSet[i-1].y + minGap;
    }}
    ctx2.font = 'bold 9px Courier New'; ctx2.textAlign = 'left';
    labelSet.forEach(item => {{
      const ly = Math.max(y0 + 6, Math.min(item.y, y0 + ch - 6));
      ctx2.fillStyle = item.color + 'dd';
      ctx2.fillText(item.label, x0 + cw + 6, ly + 3);
    }});

    // Legend pills inside chart (top-right)
    let lx = x0 + cw - 2;
    ASSET_NAMES.slice().reverse().forEach(a => {{
      if (priceHistory[a].length < 2) return;
      const col = ASSET_COLORS[a] || '#888';
      ctx2.font = '8px Courier New'; ctx2.textAlign = 'right';
      const lw = ctx2.measureText(a).width + 14;
      ctx2.fillStyle = col + '1c';
      ctx2.beginPath(); ctx2.roundRect(lx - lw, y0 + 4, lw, 12, 2); ctx2.fill();
      ctx2.fillStyle = col; ctx2.fillRect(lx - lw + 3, y0 + 8, 5, 5);
      ctx2.fillText(a, lx - 3, y0 + 14);
      lx -= lw + 3;
    }});
  }}
}}

// ── Modal mini chart ──────────────────────────────────────────────────────────
function drawModalChart(asset) {{
  if (!mCtx || !mCanvas) return;
  const W = mCanvas.width  / window.devicePixelRatio;
  const H = mCanvas.height / window.devicePixelRatio;
  mCtx.clearRect(0, 0, W, H);

  // Background with subtle gradient
  const mbg = mCtx.createLinearGradient(0, 0, 0, H);
  mbg.addColorStop(0, '#0b0b09');
  mbg.addColorStop(1, '#050504');
  mCtx.fillStyle = mbg;
  mCtx.fillRect(0, 0, W, H);

  const hist = priceHistory[asset];
  if (!hist || hist.length < 2) {{
    mCtx.fillStyle = '#333'; mCtx.font = '9px Courier New';
    mCtx.textAlign = 'center';
    mCtx.fillText('No price history yet', W/2, H/2);
    return;
  }}

  const color = ASSET_COLORS[asset] || '#c8c820';
  const [mR, mG, mB] = hexToRgb(color);
  const PAD = 12;
  const cw = W - PAD*2, ch = H - PAD*2;

  // Normalise so both YES and NO visible
  const allP  = hist.flatMap(p => [p.up, p.dn]);
  const minP  = Math.max(0,   Math.min(...allP) - 0.02);
  const maxP  = Math.min(1,   Math.max(...allP) + 0.02);
  const rangeP = maxP - minP || 0.1;
  const toY = v => PAD + ch - ((v - minP) / rangeP) * ch * 0.9;
  const toX = i => PAD + (i / Math.max(hist.length-1, 1)) * cw;

  const upPts = hist.map((p, i) => ({{ x: toX(i), y: toY(p.up) }}));
  const dnPts = hist.map((p, i) => ({{ x: toX(i), y: toY(p.dn) }}));

  // 50c reference line
  const mid50y = toY(0.5);
  mCtx.strokeStyle = 'rgba(200,200,100,0.12)';
  mCtx.lineWidth = 1; mCtx.setLineDash([3,5]);
  mCtx.beginPath(); mCtx.moveTo(PAD, mid50y); mCtx.lineTo(PAD+cw, mid50y); mCtx.stroke();
  mCtx.setLineDash([]);

  // UP fill — asset colour (FIX: use fillArea, not broken manual path)
  const upG = mCtx.createLinearGradient(0, PAD, 0, PAD+ch);
  upG.addColorStop(0, `rgba(${{mR}},${{mG}},${{mB}},0.28)`);
  upG.addColorStop(1, `rgba(${{mR}},${{mG}},${{mB}},0.00)`);
  mCtx.fillStyle = upG;
  fillArea(mCtx, upPts, PAD + ch);

  // UP line
  mCtx.save();
  mCtx.shadowColor = color; mCtx.shadowBlur = 10;
  mCtx.strokeStyle = color; mCtx.lineWidth = 2;
  strokeLine(mCtx, upPts);
  mCtx.restore();

  // DN fill — red
  const dnG = mCtx.createLinearGradient(0, PAD, 0, PAD+ch);
  dnG.addColorStop(0, 'rgba(190,55,55,0.20)');
  dnG.addColorStop(1, 'rgba(190,55,55,0.00)');
  mCtx.fillStyle = dnG;
  fillArea(mCtx, dnPts, PAD + ch);

  // DN line
  mCtx.save();
  mCtx.shadowColor = '#ff5555'; mCtx.shadowBlur = 8;
  mCtx.strokeStyle = '#cc3344'; mCtx.lineWidth = 1.5;
  mCtx.setLineDash([4,3]);
  strokeLine(mCtx, dnPts);
  mCtx.setLineDash([]);
  mCtx.restore();

  // Tip dots
  const lastUpPt = upPts[upPts.length-1];
  const lastDnPt = dnPts[dnPts.length-1];
  mCtx.save(); mCtx.shadowColor = color; mCtx.shadowBlur = 14;
  mCtx.fillStyle = color;
  mCtx.beginPath(); mCtx.arc(lastUpPt.x, lastUpPt.y, 4, 0, Math.PI*2); mCtx.fill();
  mCtx.restore();
  mCtx.save(); mCtx.shadowColor = '#ff5555'; mCtx.shadowBlur = 12;
  mCtx.fillStyle = '#ff5555';
  mCtx.beginPath(); mCtx.arc(lastDnPt.x, lastDnPt.y, 3, 0, Math.PI*2); mCtx.fill();
  mCtx.restore();

  // Live price labels
  const lastUpV = hist[hist.length-1].up;
  const lastDnV = hist[hist.length-1].dn;
  mCtx.font = 'bold 8px Courier New'; mCtx.textAlign = 'left';
  mCtx.fillStyle = color;
  mCtx.fillText('▲ YES ' + (lastUpV*100).toFixed(1) + '¢', PAD + 2, PAD + 11);
  mCtx.fillStyle = '#cc4444';
  mCtx.fillText('▼ NO  ' + (lastDnV*100).toFixed(1) + '¢', PAD + 2, PAD + 22);
}}

// ── Chart tabs ──────────────────────────────────────────────────────────────
function setChartMode(mode) {{
  chartMode = mode;
  document.querySelectorAll('.chart-tab-btn').forEach(b => b.classList.remove('active'));
  const btn = document.getElementById('cTab-' + mode);
  if (btn) btn.classList.add('active');
  // drawChart runs continuously via rAF — no explicit call needed
}}

// ── Asset selector ──────────────────────────────────────────────────────────
function selectAsset(asset) {{
  currentAsset = asset;
  document.querySelectorAll('.asset-tab').forEach(el => el.classList.remove('active'));
  const tab = document.getElementById('atab-' + asset);
  if (tab) tab.classList.add('active');
  document.querySelectorAll('.feed-item').forEach(el => el.classList.remove('active'));
  if (asset !== 'ALL') {{
    const feedEl = document.getElementById('feed-' + asset);
    if (feedEl) feedEl.classList.add('active');
  }}
  drawChart();
}}

// ── Asset Modal ──────────────────────────────────────────────────────────────
function openAssetModal(asset) {{
  modalAsset = asset;
  const d = allStateData[asset] || {{}};
  const color = ASSET_COLORS[asset] || '#c8c820';

  document.getElementById('modal-color-bar').style.background = color;
  document.getElementById('modal-asset-name-text').style.color = color;
  document.getElementById('modal-asset-name-text').textContent = asset;
  document.getElementById('assetModalOverlay').classList.add('open');

  // Resize modal canvas
  setTimeout(() => {{
    if (mCanvas) {{
      const mWrap = mCanvas.parentElement;
      mCanvas.width  = mWrap.clientWidth  * window.devicePixelRatio;
      mCanvas.height = mWrap.clientHeight * window.devicePixelRatio;
      mCanvas.style.width  = mWrap.clientWidth  + 'px';
      mCanvas.style.height = mWrap.clientHeight + 'px';
      mCtx.scale(window.devicePixelRatio, window.devicePixelRatio);
      drawModalChart(asset);
    }}
    updateModalContent(asset);
  }}, 50);

  selectAsset(asset);
}}

function closeAssetModal() {{
  document.getElementById('assetModalOverlay').classList.remove('open');
  modalAsset = null;
}}

function closeModalOnOverlay(e) {{
  if (e.target === document.getElementById('assetModalOverlay')) closeAssetModal();
}}

function updateModalContent(asset) {{
  const d = allStateData[asset] || {{}};
  const up  = parseFloat(d.up_price   || 0);
  const dn  = parseFloat(d.down_price || 0);
  const pnlC = parseFloat(d.pnl_current || 0);
  const pnlT = parseFloat(d.total_pnl   || 0);
  const _et  = parseFloat(d.end_time    || 0);
  const secs = _et > 0 ? Math.max(0, Math.round(_et - Date.now() / 1000)) : parseInt(d.seconds_left || 0);
  const mins = (secs / 60).toFixed(1);

  document.getElementById('modal-up-price').textContent = (up * 100).toFixed(1) + '¢';
  document.getElementById('modal-dn-price').textContent = (dn * 100).toFixed(1) + '¢';
  document.getElementById('modal-time-left').textContent = secs > 0 ? mins + 'm' : '—';
  document.getElementById('modal-status').textContent = d.status || 'Idle';

  const posEl = document.getElementById('modal-position');
  posEl.textContent = d.in_position ? (up >= dn ? 'IN (UP)' : 'IN (DN)') : 'FLAT';
  posEl.className = 'modal-stat-val ' + (d.in_position ? 'green' : '');

  const pnlCEl = document.getElementById('modal-pnl-current');
  pnlCEl.textContent = (pnlC >= 0 ? '+$' : '-$') + Math.abs(pnlC).toFixed(3);
  pnlCEl.className = 'modal-stat-val ' + (pnlC >= 0 ? 'green' : 'red');

  const pnlTEl = document.getElementById('modal-pnl-total');
  pnlTEl.textContent = (pnlT >= 0 ? '+$' : '-$') + Math.abs(pnlT).toFixed(2);
  pnlTEl.className = 'modal-stat-val ' + (pnlT >= 0 ? 'green' : 'red');

  const eyp = parseFloat(d.entry_yes_price || 0);
  const enp = parseFloat(d.entry_no_price  || 0);
  document.getElementById('modal-entry-yes').textContent = eyp > 0 ? (eyp*100).toFixed(1) + '¢' : '—';
  document.getElementById('modal-entry-no').textContent  = enp > 0 ? (enp*100).toFixed(1) + '¢' : '—';
  document.getElementById('modal-yes-shares').textContent = (d.yes_shares || 0).toFixed(2);
  document.getElementById('modal-no-shares').textContent  = (d.no_shares  || 0).toFixed(2);

  // Recent rounds
  const rounds = (d.rounds || []).filter(r => r.outcome && r.outcome !== 'pending').slice(-5).reverse();
  const rEl = document.getElementById('modal-recent-rounds');
  if (rounds.length === 0) {{
    rEl.innerHTML = '<div style="color:#444;font-size:9px;padding:4px 0;">No completed rounds yet</div>';
  }} else {{
    rEl.innerHTML = rounds.map(r => {{
      const pnl = parseFloat(r.pnl || 0);
      const cls = r.outcome === 'win' ? 'r-win' : 'r-loss';
      return `<div class="modal-recent-round">
        <span class="r-outcome ${{cls}}">${{r.outcome ? r.outcome.toUpperCase() : '—'}}</span>
        <span style="color:#555;">${{r.exit_type || '—'}}</span>
        <span class="${{cls}}">${{(pnl >= 0 ? '+$' : '-$') + Math.abs(pnl).toFixed(2)}}</span>
      </div>`;
    }}).join('');
  }}

  drawModalChart(asset);
}}

// ── Format helpers ──────────────────────────────────────────────────────────
function fmt$(v) {{
  const n = parseFloat(v) || 0;
  return (n >= 0 ? '+$' : '-$') + Math.abs(n).toFixed(2);
}}
function fmtP(v) {{
  return (parseFloat(v)*100).toFixed(1) + '¢';
}}
function now_str() {{
  return new Date().toISOString().substr(11,8);
}}

// ── Order book mini bars ──────────────────────────────────────────────────────
function renderOrderBook(all) {{
  const el = document.getElementById('obBars');
  const vals = ASSET_NAMES.map(a => parseFloat((all[a]||{{}}).up_price||0) * 100);
  const maxV = Math.max(...vals, 1);
  el.innerHTML = vals.map((v, i) => {{
    const a = ASSET_NAMES[i];
    const pct = Math.max(4, (v / maxV) * 100);
    const color = ASSET_COLORS[a] || '#444';
    return `<div class="ob-bar" style="height:${{pct}}%;background:${{color}};opacity:0.7;" title="${{a}}: ${{v.toFixed(1)}}¢"></div>`;
  }}).join('');
}}

// ── Execution log push ──────────────────────────────────────────────────────
function pushExecLog(asset, detail, type, d) {{
  const container = document.getElementById('execLog');
  const entry = document.createElement('div');
  entry.className = 'exec-item';
  const color = ASSET_COLORS[asset] || '#666';
  const pnl = parseFloat(d.pnl_current || 0);
  const pnlClass = pnl > 0 ? 'positive' : pnl < 0 ? 'negative' : 'neutral';
  const pnlStr = pnl !== 0 ? ` ${{fmt$(pnl)}}` : '';
  entry.innerHTML = `
    <div class="exec-time">[26-0${{new Date().getMonth()+1}}-${{String(new Date().getDate()).padStart(2,'0')}} ${{now_str()}}]</div>
    <div class="exec-label" style="color:${{color}};">ARENA_STRIKE: ${{asset}}</div>
    <div class="exec-detail ${{pnlClass}}">${{detail}}${{pnlStr}}</div>
  `;
  container.insertBefore(entry, container.firstChild);
  while (container.children.length > 200) container.removeChild(container.lastChild);
}}

// ── Main data fetch ─────────────────────────────────────────────────────────
let prevState = {{}};
function renderState(all) {{
  const recvMs = Date.now();
  const serverTs = all.server_ts || recvMs;
  const latency  = Math.max(0, recvMs - serverTs);

  // Store full state snapshot for modal
  allStateData = all;

  setText('latency',    latency + 'ms');
  setText('dp-latency', latency + 'ms');
  setText('bm-right',   latency + 'ms');
  setText('lastUpdated', '● ' + ((all[ASSET_NAMES[0]] || {{}}).last_updated || now_str()));

  // Mode badge
  const mode      = all.trial_mode ? 'trial' : all.dry_run ? 'dry' : 'live';
  const modeLabel = all.trial_mode ? 'TRIAL'  : all.dry_run ? 'DRY RUN' : 'LIVE';
  const mb = document.getElementById('modeBadge');
  mb.textContent = modeLabel;
  mb.className   = 'topbar-mode ' + mode;

  // Aggregate stats
  let grandPnl = 0, grandWins = 0, grandTrades = 0, openCount = 0, totalFees = 0;
  ASSET_NAMES.forEach(a => {{
    const d      = all[a] || {{}};
    grandPnl    += parseFloat(d.total_pnl || 0);
    const rounds = d.rounds || [];
    const traded = rounds.filter(r => r.outcome !== 'skip');
    grandTrades += traded.length;
    grandWins   += traded.filter(r => r.outcome === 'win').length;
    if (d.in_position) openCount++;
    traded.forEach(r => {{ totalFees += parseFloat(r.fees || 0); }});
  }});

  const wr = grandTrades > 0 ? (grandWins / grandTrades * 100) : 0;

  setText('totalEquity', '$' + (Math.abs(grandPnl) + 1135.54).toFixed(2));
  setText('totalTrades', grandTrades);
  setText('winRate',     wr.toFixed(1) + '%');
  setText('tpr',         grandTrades > 0 ? (grandTrades / Math.max(1, grandTrades)).toFixed(1) : '0.0');
  setText('totalPnl',    fmt$(grandPnl));
  setText('feesDisplay', '$' + Math.abs(totalFees).toFixed(2));
  setText('total-fees',  '$' + Math.abs(totalFees).toFixed(2));
  setText('openPos',     openCount);
  document.getElementById('totalPnl').className = 'stat-val ' + (grandPnl >= 0 ? 'positive' : 'negative');
  document.getElementById('winRateBar').style.width = wr.toFixed(0) + '%';

  equityHistory.push({{ t: recvMs, v: grandPnl }});
  if (equityHistory.length > 600) equityHistory.shift();

  // Risk panel
  const risk  = all.risk || {{}};
  const dpPnl = risk.daily_pnl || 0;
  setText('dp-daily-pnl', fmt$(dpPnl));
  document.getElementById('dp-daily-pnl').className = 'detail-val ' + (dpPnl >= 0 ? 'green' : 'red');
  setText('dp-balance', '$' + (risk.balance || 0).toFixed(2));
  setText('dp-spent',   '$' + (grandTrades * 10).toFixed(2));
  setText('bm-left',    openCount + ' / ' + ASSET_NAMES.length);

  // Per-asset
  const openChips = [];
  ASSET_NAMES.forEach(a => {{
    const d     = all[a] || {{}};
    const up    = parseFloat(d.up_price   || 0);
    const dn    = parseFloat(d.down_price || 0);
    const dom   = Math.max(up, dn);
    const dir   = up >= dn ? 'UP' : 'DOWN';
    const color = ASSET_COLORS[a];

    // Store end_time per asset for client-side countdown (fixes 5m vs 10.6m discrepancy)
    storedEndTimes[a] = parseFloat(d.end_time || 0);

    // Price history for chart
    priceHistory[a].push({{ t: recvMs, up, dn }});
    if (priceHistory[a].length > 400) priceHistory[a].shift();

    // Left feed (time updated by countdown interval below, not here)
    const fdPrice  = document.getElementById('feed-price-' + a);
    const fdBadge  = document.getElementById('feed-badge-' + a);
    const fdVol    = document.getElementById('feed-vol-'   + a);
    if (fdPrice) fdPrice.textContent = (dom * 100).toFixed(1) + '¢';
    if (fdBadge) {{
      fdBadge.textContent = d.in_position ? dir : (d.current_market ? 'WATCH' : 'IDLE');
      fdBadge.className   = 'feed-badge ' + (d.in_position ? (dir === 'UP' ? 'up' : 'down') : 'idle');
    }}
    if (fdVol) fdVol.textContent = ((d.candle_vol_score || 0) * 100).toFixed(0) + '% VOL';

    // Feed item hover border glow when active
    const feedEl = document.getElementById('feed-' + a);
    if (feedEl) {{
      if (d.in_position) {{
        feedEl.style.borderLeftColor = color;
        feedEl.style.boxShadow = `inset 2px 0 8px ${{color}}22`;
      }} else {{
        feedEl.style.borderLeftColor = color + '22';
        feedEl.style.boxShadow = '';
      }}
    }}

    // Asset tab — always show color, brighter when in position
    const tab = document.getElementById('atab-' + a);
    if (tab) {{
      tab.className = 'asset-tab' + (currentAsset === a ? ' active' : '') + (d.in_position ? ' in-pos' : '');
      const dot = tab.querySelector('.asset-tab-dot');
      if (dot) {{
        dot.style.background = color;
        dot.style.opacity    = d.in_position ? '1' : '0.35';
        if (d.in_position) {{
          dot.style.animation = 'blink 1s steps(1) infinite';
          dot.style.boxShadow = `0 0 6px ${{color}}`;
        }} else {{
          dot.style.animation = '';
          dot.style.boxShadow = '';
        }}
      }}
      const nameEl = tab.querySelector('span');
      if (nameEl) {{
        nameEl.style.color   = color;
        nameEl.style.opacity = d.in_position ? '1' : '0.7';
      }}
    }}

    // Open pos chips
    if (d.in_position) {{
      const pnl = parseFloat(d.pnl_current || 0);
      openChips.push(`<div class="pos-chip${{pnl < 0 ? ' down' : ''}}" onclick="openAssetModal('${{a}}')" style="border-color:${{color}}44;color:${{color}};">${{a}} ${{dir}} ${{fmt$(pnl)}}</div>`);
    }}

    // Exec log on state transitions
    const prev = prevState[a] || {{}};
    if (d.in_position && !prev.in_position) {{
      pushExecLog(a, `Entered UP@${{fmtP(d.entry_yes_price||0)}} DN@${{fmtP(d.entry_no_price||0)}}`, 'entry', d);
    }}
    if (!d.in_position && prev.in_position) {{
      const pnl = parseFloat(d.pnl_locked || d.pnl_current || 0);
      pushExecLog(a, `Exit (${{d.exit_phase || 'settled'}})`, pnl >= 0 ? 'win' : 'loss', {{ pnl_current: pnl }});
    }}
    if (d.status !== prev.status && d.status && !d.status.startsWith('Starting')) {{
      const detail = d.status.length > 60 ? d.status.substr(0, 60) + '…' : d.status;
      const pnl    = parseFloat(d.pnl_current || 0);
      pushExecLog(a, detail, pnl >= 0 ? 'positive' : 'negative', {{ pnl_current: pnl }});
    }}
    prevState[a] = {{ ...d }};
  }});

  // Open positions bar
  const opEl = document.getElementById('openPosList');
  opEl.innerHTML = openChips.length > 0
    ? openChips.join('')
    : '<span style="color:#333;">none</span>';

  renderOrderBook(all);
  drawChart();

  // Update modal if open
  if (modalAsset) updateModalContent(modalAsset);
}}

function setText(id, val) {{
  const el = document.getElementById(id);
  if (el) el.textContent = val;
}}

// ── SSE connection with automatic reconnect ──────────────────────────────────
let _sseConnected  = false;
let _reconnectMs   = 500;
const _reconnectMax = 5000;

function connectSSE() {{
  const es = new EventSource('/api/stream');

  es.onopen = () => {{
    _sseConnected = true;
    _reconnectMs  = 500;
    document.getElementById('lastUpdated').textContent = '● LIVE';
  }};

  es.onmessage = (evt) => {{
    try {{
      const all = JSON.parse(evt.data);
      renderState(all);
    }} catch(e) {{
      console.warn('SSE parse error:', e);
    }}
  }};

  es.onerror = () => {{
    _sseConnected = false;
    es.close();
    document.getElementById('lastUpdated').textContent = '○ RECONNECTING…';
    setTimeout(connectSSE, _reconnectMs);
    _reconnectMs = Math.min(_reconnectMs * 2, _reconnectMax);
  }};
}}

async function pollFallback() {{
  if (_sseConnected) return;
  try {{
    const res = await fetch('/api/state');
    const all = await res.json();
    renderState(all);
  }} catch(e) {{ /* ignore */ }}
}}

// ── Client-side countdown (updates feed-time every second from stored end_time) ──
// This fixes the "always shows 5m" bug by computing time remaining locally
// instead of relying on the server-sent seconds_left snapshot.
function updateCountdowns() {{
  const nowSec = Date.now() / 1000;
  ASSET_NAMES.forEach(a => {{
    const et   = storedEndTimes[a] || 0;
    const secs = et > 0 ? Math.max(0, et - nowSec) : 0;
    const mins = (secs / 60).toFixed(1);
    const fdTime = document.getElementById('feed-time-' + a);
    if (fdTime) fdTime.textContent = secs > 0 ? ' / ' + mins + 'm' : ' / —m';
  }});
  // Also refresh open modal time
  if (modalAsset) {{
    const d   = allStateData[modalAsset] || {{}};
    const _et = parseFloat(d.end_time || 0);
    const sc  = _et > 0 ? Math.max(0, Math.round(_et - nowSec)) : 0;
    setText('modal-time-left', sc > 0 ? (sc / 60).toFixed(1) + 'm' : '—');
  }}
}}

// ── Animation loop (requestAnimationFrame → smooth 60 fps, animated pulses) ───
function _animLoop() {{
  drawChart();
  requestAnimationFrame(_animLoop);
}}

// ── Init ──────────────────────────────────────────────────────────────────────
resizeCanvas();
connectSSE();
setInterval(pollFallback,     1000);
setInterval(updateCountdowns, 1000);   // accurate client-side countdown
requestAnimationFrame(_animLoop);      // 60 fps render loop (replaces 100ms setInterval)
</script>
</body>
</html>
"""


DASHBOARD_HTML = _build_dashboard_html()
