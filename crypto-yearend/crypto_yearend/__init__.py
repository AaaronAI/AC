"""Pricing and hedging for BTC/ETH year-end prediction markets.

Instruments covered
- Kalshi KXBTCY / KXETHY: European range digitals on the CF Benchmarks RTI
  60-second average at 05:00 UTC Jan 1 2027.
- Kalshi KXBTCMAXY / KXBTCMINY / KXETHMINY and Polymarket "What price will X hit
  in 2026": one-touch barriers monitored continuously until 05:00 UTC Jan 1 2027.

Fair value comes from the Deribit option surface (risk-neutral density), not a
spot forecast. For the European digitals that is also the replication cost, so
model-free executable bounds from Deribit bid/ask are reported alongside.
"""
from .bs import digital_call, digital_put, range_prob, norm_cdf  # noqa: F401
from .surface import Surface, Smile  # noqa: F401
from .touch import one_touch_prob  # noqa: F401
