"""One-touch (barrier hit) probabilities.

Closed form for geometric Brownian motion with log-drift mu and vol sigma:
  down barrier H < S:  P(min S <= H) = N((b - mu T)/(s)) + exp(2 mu b / sigma^2) N((b + mu T)/s)
  up barrier   H > S:  P(max S >= H) = N((-b + mu T)/s) + exp(2 mu b / sigma^2) N((-b - mu T)/s)
with b = ln(H/S), s = sigma sqrt(T). Under the risk-neutral measure with zero
rates mu = -sigma^2/2, so exp(2 mu b / sigma^2) = S/H.

The smile makes the vol choice ambiguous. `touch_bounds` reports three
practitioner estimates and uses the barrier-strike vol as the mid.
"""
from __future__ import annotations

import math

from .bs import digital_call, digital_put, norm_cdf


def one_touch_prob(S: float, H: float, T: float, sigma: float, mu: float | None = None) -> float:
    if T <= 0 or sigma <= 0:
        return 1.0 if (H <= S and S <= H) else (1.0 if H == S else 0.0)
    if mu is None:
        mu = -0.5 * sigma * sigma
    b = math.log(H / S)
    s = sigma * math.sqrt(T)
    refl = math.exp(2.0 * mu * b / (sigma * sigma))
    if H < S:
        p = norm_cdf((b - mu * T) / s) + refl * norm_cdf((b + mu * T) / s)
    elif H > S:
        p = norm_cdf((-b + mu * T) / s) + refl * norm_cdf((-b - mu * T) / s)
    else:
        return 1.0
    return min(1.0, max(0.0, p))


def touch_delta(S: float, H: float, T: float, sigma: float, bump: float = 1e-4) -> float:
    h = S * bump
    return (one_touch_prob(S + h, H, T, sigma) - one_touch_prob(S - h, H, T, sigma)) / (2 * h)


def touch_bounds(S: float, F: float, H: float, T: float, iv_atm: float, iv_barrier: float,
                 skew_barrier: float) -> dict:
    """Three estimates of a one-touch price under a smile.

    - atm:        closed form with ATM vol
    - barrier:    closed form with the vol quoted at the barrier strike (mid estimate)
    - reflection: 2 x smile digital at the barrier (exact for driftless symmetric
                  dynamics; a sanity check that uses the full smile at H)
    """
    atm = one_touch_prob(S, H, T, iv_atm)
    bar = one_touch_prob(S, H, T, iv_barrier)
    if H < S:
        refl = min(1.0, 2.0 * digital_put(F, H, T, iv_barrier, skew_barrier))
    else:
        refl = min(1.0, 2.0 * digital_call(F, H, T, iv_barrier, skew_barrier))
    vals = [atm, bar, refl]
    return {"atm": atm, "barrier": bar, "reflection": refl,
            "mid": bar, "lo": min(vals), "hi": max(vals)}
