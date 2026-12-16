"""Arbitrage-free implied CDF on a strike grid.

Digitals read off an interpolated smile can locally increase in K (negative
density) where the quotes are noisy. ImpliedCDF evaluates D(K) = P(S_T > K)
on a log-strike grid and projects it onto the non-increasing functions
(running minimum from low strikes up), so bucket probabilities are
non-negative and tile to one.
"""
from __future__ import annotations

import math

import numpy as np

from .bs import digital_call


class ImpliedCDF:
    def __init__(self, surf, T: float, F: float, n: int = 1200, k_lo: float = -1.6, k_hi: float = 1.6):
        self.T, self.F = T, F
        self.lnK = np.linspace(math.log(F) + k_lo, math.log(F) + k_hi, n)
        K = np.exp(self.lnK)
        raw = np.array([digital_call(F, k, T, surf.iv(k, T), surf.dsigma_dK(k, T)) for k in K])
        self.raw = raw
        self.D = np.minimum.accumulate(np.clip(raw, 0.0, 1.0))
        self.repair = float(np.max(np.abs(self.D - raw)))   # size of the largest correction

    def prob_above(self, K: float) -> float:
        x = math.log(K)
        if x <= self.lnK[0]:
            return 1.0
        if x >= self.lnK[-1]:
            return 0.0
        return float(np.interp(x, self.lnK, self.D))

    def prob_range(self, lo: float | None, hi: float | None) -> float:
        a = 1.0 if lo is None else self.prob_above(lo)
        b = 0.0 if hi is None else self.prob_above(hi)
        return max(0.0, a - b)

    def density(self, K: float, rel: float = 1e-3) -> float:
        h = K * rel
        return (self.prob_above(K - h) - self.prob_above(K + h)) / (2 * h)
