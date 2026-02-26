import time
import random as _random
import requests
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import MarketOrderArgs, OrderType
from py_clob_client.order_builder.constants import BUY, SELL
from bot.config import (
    DRY_RUN, CLOB_API, FUNDER_ADDRESS, PRIVATE_KEY, SIGNATURE_TYPE,
    DRY_FEE_RATE_SCALAR, DRY_SPREAD_BASE, DRY_SPREAD_VOL_MULT,
    DRY_FOK_FAIL_BASE, DRY_FOK_FAIL_EXTREME, DRY_FOK_FAIL_EXTREME_THRESH,
    DRY_PARTIAL_FILL_PROB, DRY_PARTIAL_FILL_MIN,
    DRY_IMPACT_PER_USD, DRY_TIMING_SLIP_BASE, DRY_TIMING_SLIP_VOL_MULT,
    BUY_AMOUNT
)

###########################
### DRY-RUN SIMULATOR    ##
###########################

class DryRunSimulator:
    """
    Simulates real-world Polymarket order execution for DRY_RUN mode.

    Models four failure/cost modes on every buy and sell:
      1. FOK rejection  — order entirely fails (thin order book)
      2. Partial fill   — fewer shares received than requested
      3. Spread/slippage — market orders fill worse than mid-price
      4. Taker fee      — Polymarket's parabolic fee formula

    Results are probabilistic but bounded to realistic ranges, giving a
    much more accurate estimate of live profitability than a simple
    price * shares calculation.
    """

    def __init__(self):
        self._rng = _random.Random()   # fresh seed each run = varied but realistic

    # ── Internal helpers ─────────────────────────────────────────────────

    @staticmethod
    def _taker_fee(price: float, shares: float) -> float:
        """fee = price*(1-price)*scalar per share, then * shares."""
        return price * (1.0 - price) * DRY_FEE_RATE_SCALAR * shares

    def _spread(self, price: float, vol_score: float) -> float:
        """Half-spread as an absolute price delta."""
        mult = DRY_SPREAD_VOL_MULT if vol_score >= 0.60 else 1.0
        return DRY_SPREAD_BASE * mult

    def _impact(self, amount_usd: float) -> float:
        """
        Price impact from a market order of given USD size.
        Scales linearly with order size — larger orders walk the book further.
        Applied on top of spread, directionally against the trader.
        """
        return DRY_IMPACT_PER_USD * amount_usd

    def _timing_slip(self, price: float, vol_score: float) -> float:
        """
        Adverse price movement between price read and order execution (1-3s REST latency).
        Drawn as a random sample bounded to [0, 2x base] so it's never catastrophic.
        Applied directionally against the trader (buys get worse, sells get worse).
        """
        mult  = DRY_TIMING_SLIP_VOL_MULT if vol_score >= 0.60 else 1.0
        base  = DRY_TIMING_SLIP_BASE * mult
        # Random draw in [0, 2*base] — uniform is conservative vs log-normal
        return self._rng.uniform(0.0, base * 2.0)

    def _fok_fails(self, price: float) -> bool:
        rate = (DRY_FOK_FAIL_EXTREME if price > DRY_FOK_FAIL_EXTREME_THRESH
                else DRY_FOK_FAIL_BASE)
        return self._rng.random() < rate

    def _partial_factor(self) -> float:
        """Returns 1.0 (full fill) or a random fraction in [MIN, 1.0)."""
        if self._rng.random() < DRY_PARTIAL_FILL_PROB:
            return self._rng.uniform(DRY_PARTIAL_FILL_MIN, 1.0)
        return 1.0

    # ── Public API ───────────────────────────────────────────────────────

    def simulate_buy(self, price: float, amount_usd: float,
                     vol_score: float = 0.5, label: str = "") -> dict:
        """
        Simulate buying `amount_usd` USD of shares at quoted price `price`.

        Returns:
          success         — False if FOK was rejected
          shares          — shares actually received (0 if failed)
          effective_price — actual price paid per share (mid + slippage)
          actual_cost     — total USD spent (shares * eff_price + fee)
          fee             — taker fee charged
          slippage_cost   — extra cost vs buying at mid
          fill_pct        — fraction of requested shares received
          reason          — log string
        """
        tag = f"[{label}] " if label else ""

        if self._fok_fails(price):
            reason = (f"{tag}BUY FOK REJECTED @ {price*100:.1f}c "
                      f"(fail_rate={'18' if price>DRY_FOK_FAIL_EXTREME_THRESH else '4'}%)")
            return {"success": False, "shares": 0.0, "effective_price": price,
                    "actual_cost": 0.0, "fee": 0.0, "slippage_cost": 0.0,
                    "fill_pct": 0.0, "reason": reason}

        # Buys pay above mid: spread + price impact + timing slippage
        slip    = self._spread(price, vol_score)
        impact  = self._impact(amount_usd)
        timing  = self._timing_slip(price, vol_score)
        total_adverse = slip + impact + timing
        eff_px  = min(price + total_adverse, 0.999)

        # Shares at effective price, then potentially partial
        pf     = self._partial_factor()
        shares = (amount_usd / eff_px) * pf

        fee          = self._taker_fee(eff_px, shares)
        actual_cost  = shares * eff_px + fee
        slippage_cost = shares * total_adverse   # total friction vs mid

        partial_note = f" partial({pf*100:.0f}%)" if pf < 1.0 else ""
        reason = (f"{tag}BUY {shares:.4f}sh @ {eff_px*100:.2f}c "
                  f"spread:{slip*100:.2f}% impact:{impact*100:.2f}% "
                  f"timing:{timing*100:.2f}% fee:${fee:.4f}{partial_note}")
        return {"success": True, "shares": shares, "effective_price": eff_px,
                "actual_cost": actual_cost, "fee": fee,
                "slippage_cost": slippage_cost, "fill_pct": pf, "reason": reason}

    def simulate_sell(self, price: float, shares: float,
                      vol_score: float = 0.5, label: str = "") -> dict:
        """
        Simulate selling `shares` at quoted price `price`.

        Returns:
          success         — False if FOK was rejected (position stays open)
          proceeds        — USD received after fee (0 if failed)
          effective_price — actual price received per share (mid - slippage)
          fee             — taker fee charged
          slippage_cost   — revenue lost vs selling at mid
          reason          — log string
        """
        tag = f"[{label}] " if label else ""

        if self._fok_fails(price):
            reason = (f"{tag}SELL FOK REJECTED @ {price*100:.1f}c "
                      f"(fail_rate={'18' if price>DRY_FOK_FAIL_EXTREME_THRESH else '4'}%)")
            return {"success": False, "proceeds": 0.0, "effective_price": price,
                    "fee": 0.0, "slippage_cost": 0.0, "reason": reason}

        # Sells receive below mid: spread + price impact + timing slippage
        slip    = self._spread(price, vol_score)
        impact  = self._impact(shares * price)   # impact based on notional value
        timing  = self._timing_slip(price, vol_score)
        total_adverse = slip + impact + timing
        eff_px  = max(price - total_adverse, 0.001)

        fee           = self._taker_fee(eff_px, shares)
        proceeds      = max(shares * eff_px - fee, 0.0)
        slippage_cost = shares * total_adverse

        reason = (f"{tag}SELL {shares:.4f}sh @ {eff_px*100:.2f}c "
                  f"spread:{slip*100:.2f}% impact:{impact*100:.2f}% "
                  f"timing:{timing*100:.2f}% fee:${fee:.4f}  proceeds:${proceeds:.4f}")
        return {"success": True, "proceeds": proceeds,
                "effective_price": eff_px, "fee": fee,
                "slippage_cost": slippage_cost, "reason": reason}


# Shared simulator instance — RNG protected by lock for thread safety
_dry_sim      = DryRunSimulator()
_dry_sim_lock = __import__("threading").Lock()

def _dry_buy(price, amount_usd, vol_score=0.5, label=""):
    with _dry_sim_lock:
        return _dry_sim.simulate_buy(price, amount_usd, vol_score, label)

def _dry_sell(price, shares, vol_score=0.5, label=""):
    with _dry_sim_lock:
        return _dry_sim.simulate_sell(price, shares, vol_score, label)


def get_clob_client() -> ClobClient:
    client = ClobClient(CLOB_API, key=PRIVATE_KEY, chain_id=137,
                        signature_type=SIGNATURE_TYPE, funder=FUNDER_ADDRESS)
    creds = client.derive_api_key()
    client.set_api_creds(creds)
    return client


def place_buy(client, token_id: str, amount: float):
    order = MarketOrderArgs(token_id=token_id, amount=amount, side=BUY, order_type=OrderType.FOK)
    client.post_order(client.create_market_order(order), OrderType.FOK)


def place_sell(client, token_id: str, shares: float):
    order = MarketOrderArgs(token_id=token_id, amount=shares, side=SELL, order_type=OrderType.FOK)
    client.post_order(client.create_market_order(order), OrderType.FOK)


#####################
