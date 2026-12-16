"""Exchange fee models. Verify constants against the live fee pages before sizing.

Kalshi: fee = ceil_to_cent(0.07 * multiplier * n * p * (1 - p)). The series
endpoint exposes `fee_multiplier` (0 for KXBTCY/KXETHY on 2026-12-16, 1 for the
MINY/MAXY touch series). Maker fees apply only on series Kalshi lists; pass
maker_fraction=0.25 to model the published 25%-of-taker maker schedule.

Polymarket (docs.polymarket.com/polymarket-learn/trading/fees, read 2026-12-16):
fee = C * feeRate * p * (1 - p); makers never pay. Taker feeRate by category:
BTC 5-minute and 15-minute up/down 0.05; all other crypto 0.01; sports,
finance, tech, politics-elections 0.05; other politics, economics, culture,
weather, mentions 0.01; geopolitics 0. The CLOB `fee-rate` endpoint's
base_fee (1000 bps on the 2026 price-hit event) is a different parameter and
is not the effective rate.
"""
from __future__ import annotations

import math

KALSHI_BASE_RATE = 0.07
POLY_CRYPTO_RATE = 0.01            # crypto markets other than BTC 5/15-minute up-down
POLY_CRYPTO_SHORT_TERM_RATE = 0.05  # BTC 5-minute and 15-minute up/down


def kalshi_fee(p: float, n: float, multiplier: float = 1.0, maker_fraction: float = 0.0) -> float:
    """Total fee in dollars for n contracts at price p (0..1). Taker by default."""
    if multiplier == 0 or n <= 0:
        return 0.0
    raw = KALSHI_BASE_RATE * multiplier * n * p * (1.0 - p)
    if maker_fraction:
        raw *= maker_fraction
    return math.ceil(raw * 100.0 - 1e-9) / 100.0


def kalshi_fee_per_contract(p: float, multiplier: float = 1.0, maker_fraction: float = 0.0) -> float:
    """Marginal fee per contract (no cent rounding), for edge math."""
    if multiplier == 0:
        return 0.0
    return KALSHI_BASE_RATE * multiplier * p * (1.0 - p) * (maker_fraction or 1.0)


def polymarket_taker_fee_per_share(p: float, rate: float = POLY_CRYPTO_RATE) -> float:
    return rate * p * (1.0 - p)


def polymarket_maker_fee_per_share(p: float) -> float:
    return 0.0
