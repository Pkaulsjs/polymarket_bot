import time
import threading
from bot.config import (
    ASSET_NAMES, ASSETS, BUY_AMOUNT,
    DRY_RUN, FUNDER_ADDRESS, PRIVATE_KEY, DASHBOARD_PORT, MIN_BALANCE_TO_ENTER
)
from bot.state import update_state
from bot.trade_history import trade_histories, TradeHistory
from bot.risk import risk_mgr
from bot.data import get_usdc_balance
from bot.orders import get_clob_client
from bot.strategy import run_asset
from dashboard.server import start_dashboard

############
### MAIN   ##
############
def main():
    trial_mode = DRY_RUN and (
        FUNDER_ADDRESS == "your-wallet-address"
        or not FUNDER_ADDRESS.startswith("0x")
        or PRIVATE_KEY == "your-private-key"
        or len(PRIVATE_KEY) < 10
    )

    if not DRY_RUN:
        if FUNDER_ADDRESS == "your-wallet-address" or not FUNDER_ADDRESS.startswith("0x"):
            print("\n  ERROR: FUNDER_ADDRESS is not set.")
            return
        if PRIVATE_KEY == "your-private-key" or len(PRIVATE_KEY) < 10:
            print("\n  ERROR: PRIVATE_KEY is not set.")
            return

    print("\n" + "=" * 65)
    print("  Polymarket Multi-Asset Delta-Neutral Bot")
    print(f"  Assets: {', '.join(ASSET_NAMES)}")
    print(f"  Entry: ${BUY_AMOUNT} UP + ${BUY_AMOUNT} DOWN per asset")
    print(f"  Exit threshold: {0.88*100:.0f}¢  |  Early: {0.93*100:.0f}¢")
    if trial_mode:
        print("  Mode: TRIAL (DRY RUN — no wallet required)")
    else:
        print(f"  Mode: {'DRY RUN' if DRY_RUN else 'LIVE'}")
    print("=" * 65)

    # Dashboard
    threading.Thread(target=start_dashboard, daemon=True).start()

    client = None
    if not DRY_RUN:
        client = get_clob_client()

    # Balance check
    print("\n[FUNDS] Checking wallet balance...")
    if trial_mode:
        print("  Trial mode — no wallet configured.")
        for a in ASSET_NAMES:
            update_state(a, available_balance=0.0)
    else:
        balance = get_usdc_balance(client)
        if balance > 0:
            print(f"  Portfolio value: ${balance:.2f}")
            if balance < BUY_AMOUNT * 2 * len(ASSET_NAMES):
                print(f"  ⚠ Warning: balance may be insufficient for all assets simultaneously")
            if balance < MIN_BALANCE_TO_ENTER:
                print(f"  ⚠ Warning: balance ${balance:.2f} below MIN_BALANCE_TO_ENTER "
                      f"${MIN_BALANCE_TO_ENTER:.2f} — entries will be blocked")
        else:
            print(f"  Could not fetch balance — check FUNDER_ADDRESS")
        risk_mgr.update_balance(balance)   # seed the risk manager cache
        for a in ASSET_NAMES:
            update_state(a, available_balance=balance)

    # Start real-time data streams before launching trading threads
    print("\n[STREAMS] Starting real-time data feeds...")
    print("[STREAMS] Candle streams started (Binance 15m WS)")
    time.sleep(1)   # give WS connections a moment to connect and warm up

    # Launch one trading thread per asset
    print(f"\n[BOT] Launching {len(ASSET_NAMES)} asset threads...")
    threads = []
    for asset in ASSET_NAMES:
        t = threading.Thread(target=run_asset, args=(asset, client), daemon=True, name=f"bot-{asset}")
        t.start()
        threads.append(t)
        print(f"  Started thread for {asset}")
        time.sleep(1)   # stagger starts slightly to avoid API burst

    print(f"\n[BOT] All threads running. Dashboard → http://localhost:{DASHBOARD_PORT}")
    print("[BOT] Press Ctrl+C to stop.\n")

    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\nStopped by user.")