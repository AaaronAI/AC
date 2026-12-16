"""Turn a model price into a two-sided maker quote.

half_spread = max(tick, fee + hedge_cost + z * model_uncertainty + min_edge)
model_uncertainty = half the model range (vol-choice or replication band) plus
|vega| x half the Deribit IV bid/ask at the relevant strike.
Inventory skew shifts both quotes against the side you are long.
"""
from __future__ import annotations

from dataclasses import dataclass

from .pricer import Priced


@dataclass
class Quote:
    ticker: str
    fair: float
    bid: float
    ask: float
    half_spread: float
    uncertainty: float
    skew: float


def make_quote(p: Priced, tick: float = 0.001, min_edge: float = 0.005, z: float = 1.0,
               hedge_cost: float = 0.0, iv_bid_ask: float | None = None,
               inventory: float = 0.0, inventory_limit: float = 1.0, max_skew: float = 0.02) -> Quote:
    unc = 0.5 * (p.fair_hi - p.fair_lo)
    if iv_bid_ask:
        unc += abs(p.vega) * (iv_bid_ask * 100.0) / 2.0   # vega is per vol point
    half = max(tick, p.fee_taker + hedge_cost + z * unc + min_edge)
    skew = -max(-1.0, min(1.0, inventory / inventory_limit)) * max_skew
    mid = p.fair + skew
    bid = max(0.0, round((mid - half) / tick) * tick)
    ask = min(1.0, round((mid + half) / tick) * tick)
    return Quote(ticker=p.inst.ticker, fair=p.fair, bid=bid, ask=ask, half_spread=half, uncertainty=unc, skew=skew)
