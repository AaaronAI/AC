"""Black-Scholes building blocks with smile-aware digitals.

All functions take the forward F (not spot), time to expiry T in years, and
vol sigma in decimal. Discounting is omitted: Kalshi/Polymarket collateral is
USD-settled at $1 per contract and the horizon is weeks.
"""
from __future__ import annotations

import math

SQRT2 = math.sqrt(2.0)


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / SQRT2))


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def d1d2(F: float, K: float, T: float, sigma: float) -> tuple[float, float]:
    if T <= 0 or sigma <= 0:
        # Degenerate: step function.
        s = 1e9 if F > K else (-1e9 if F < K else 0.0)
        return s, s
    v = sigma * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * v * v) / v
    return d1, d1 - v


def call_price(F: float, K: float, T: float, sigma: float) -> float:
    """Undiscounted Black call (forward measure)."""
    if T <= 0 or sigma <= 0:
        return max(F - K, 0.0)
    d1, d2 = d1d2(F, K, T, sigma)
    return F * norm_cdf(d1) - K * norm_cdf(d2)


def put_price(F: float, K: float, T: float, sigma: float) -> float:
    return call_price(F, K, T, sigma) - (F - K)


def vega(F: float, K: float, T: float, sigma: float) -> float:
    """dCall/dsigma (per 1.00 of vol, undiscounted)."""
    if T <= 0 or sigma <= 0:
        return 0.0
    d1, _ = d1d2(F, K, T, sigma)
    return F * norm_pdf(d1) * math.sqrt(T)


def digital_call(F: float, K: float, T: float, sigma: float, dsigma_dK: float = 0.0) -> float:
    """Risk-neutral P(S_T > K) read off the smile.

    Digital call = -dC/dK along the smile = N(d2) - vega * dsigma/dK.
    With put skew (dsigma/dK < 0) the correction is positive: the smile puts
    more mass above K than the flat-vol lognormal implies. Clamped to [0, 1].
    """
    if T <= 0 or sigma <= 0:
        return 1.0 if F > K else 0.0
    _, d2 = d1d2(F, K, T, sigma)
    p = norm_cdf(d2) - vega(F, K, T, sigma) * dsigma_dK
    return min(1.0, max(0.0, p))


def digital_put(F: float, K: float, T: float, sigma: float, dsigma_dK: float = 0.0) -> float:
    return 1.0 - digital_call(F, K, T, sigma, dsigma_dK)


def range_prob(F: float, T: float, lo: float | None, hi: float | None, iv, skew) -> float:
    """P(lo <= S_T < hi). `iv(K)` and `skew(K)` are callables on strike.

    lo=None means -inf, hi=None means +inf.
    """
    p_above_lo = 1.0 if lo is None else digital_call(F, lo, T, iv(lo), skew(lo))
    p_above_hi = 0.0 if hi is None else digital_call(F, hi, T, iv(hi), skew(hi))
    return max(0.0, p_above_lo - p_above_hi)
