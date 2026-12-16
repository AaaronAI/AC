"""Dupire local volatility from the interpolated surface, and a Monte Carlo
barrier pricer on it with Brownian-bridge continuous-monitoring correction.

In total variance w(k, T), k = ln(K / F_T) (Gatheral):
    sigma_loc^2 = (dw/dT) / (1 - (k/w) w_k + 1/4 (-1/4 - 1/w + k^2/w^2) w_k^2 + 1/2 w_kk)
Derivatives are finite differences on Surface.iv. The local vol is tabulated
on a (k, t) grid once; paths then interpolate it, so pricing many barriers and
buckets from one simulation is cheap.
"""
from __future__ import annotations

import math

import numpy as np


class LocalVolMC:
    def __init__(self, surf, T: float, n_paths: int = 40000, steps_per_day: int = 24,
                 k_lo: float = -1.6, k_hi: float = 1.0, n_k: int = 261, seed: int = 7,
                 sig_min: float = 0.10, sig_max: float = 4.0):
        self.surf, self.T = surf, T
        self.S0 = surf.spot
        n_steps = max(8, int(round(T * 365 * steps_per_day)))
        self.dt = T / n_steps
        self.n_steps = n_steps
        self.kgrid = np.linspace(k_lo, k_hi, n_k)
        tgrid = (np.arange(n_steps) + 0.5) * self.dt
        self.lv = np.empty((n_steps, n_k))
        for i, t in enumerate(tgrid):
            self.lv[i] = self._local_vol_row(t, sig_min, sig_max)
        self._simulate(n_paths, seed)

    # --- Dupire ------------------------------------------------------------
    def _w(self, k: float, t: float) -> float:
        F = self.surf.forward(t)
        s = self.surf.iv(F * math.exp(k), t)
        return s * s * t

    def _local_vol_row(self, t: float, sig_min: float, sig_max: float) -> np.ndarray:
        dk, dtt = 0.01, max(1e-4, 0.05 * t)
        out = np.empty_like(self.kgrid)
        for j, k in enumerate(self.kgrid):
            w = self._w(k, t)
            wk = (self._w(k + dk, t) - self._w(k - dk, t)) / (2 * dk)
            wkk = (self._w(k + dk, t) - 2 * w + self._w(k - dk, t)) / (dk * dk)
            tp, tm = t + dtt, max(1e-6, t - dtt)
            wt = (self._w(k, tp) - self._w(k, tm)) / (tp - tm)
            denom = 1 - (k / w) * wk + 0.25 * (-0.25 - 1 / w + k * k / (w * w)) * wk * wk + 0.5 * wkk
            if denom < 0.05:
                denom = 0.05
            v = wt / denom
            out[j] = min(sig_max, max(sig_min, math.sqrt(max(v, 1e-8))))
        return out

    def local_vol(self, S: float, t: float) -> float:
        i = min(self.n_steps - 1, max(0, int(t / self.dt)))
        k = math.log(S / self.surf.forward(t))
        return float(np.interp(k, self.kgrid, self.lv[i]))

    # --- simulation ----------------------------------------------------------
    def _simulate(self, n_paths: int, seed: int):
        rng = np.random.default_rng(seed)
        # antithetic pairs
        half = n_paths // 2
        x = np.zeros(n_paths)                 # log(S/S0)
        self.x_steps = np.empty((self.n_steps + 1, n_paths), dtype=np.float32)
        self.sig_steps = np.empty((self.n_steps, n_paths), dtype=np.float32)
        self.x_steps[0] = 0.0
        sdt = math.sqrt(self.dt)
        for i in range(self.n_steps):
            t = (i + 0.5) * self.dt
            kf = x - math.log(self.surf.forward(t) / self.S0)      # forward moneyness of each path
            sig = np.interp(kf, self.kgrid, self.lv[i])
            z = rng.standard_normal(half)
            z = np.concatenate([z, -z]) if 2 * half == n_paths else np.concatenate([z, -z, rng.standard_normal(1)])
            x = x + (-0.5 * sig * sig) * self.dt + sig * sdt * z
            self.x_steps[i + 1] = x
            self.sig_steps[i] = sig
        self.xT = x
        self.n_paths = n_paths

    # --- pricing -----------------------------------------------------------
    def range_prob(self, lo: float | None, hi: float | None) -> tuple[float, float]:
        ST = self.S0 * np.exp(self.xT)
        m = np.ones_like(ST, dtype=bool)
        if lo is not None:
            m &= ST >= lo
        if hi is not None:
            m &= ST < hi
        p = float(m.mean())
        return p, math.sqrt(p * (1 - p) / self.n_paths)

    def touch_prob(self, H: float, kind: str) -> tuple[float, float]:
        """Continuous-monitoring touch probability with Brownian-bridge correction; returns (p, stderr)."""
        b = math.log(H / self.S0)
        surv = np.ones(self.n_paths)
        for i in range(self.n_steps):
            x0, x1 = self.x_steps[i].astype(float), self.x_steps[i + 1].astype(float)
            sig = self.sig_steps[i].astype(float)
            if kind == "touch_down":
                hit = (x0 <= b) | (x1 <= b)
                d0, d1 = x0 - b, x1 - b
            else:
                hit = (x0 >= b) | (x1 >= b)
                d0, d1 = b - x0, b - x1
            with np.errstate(over="ignore", invalid="ignore"):
                p_bridge = np.exp(-2.0 * d0 * d1 / (sig * sig * self.dt))
            p_cross = np.where(hit, 1.0, np.clip(p_bridge, 0.0, 1.0))
            surv *= (1.0 - p_cross)
        p = float(1.0 - surv.mean())
        se = float(surv.std(ddof=1) / math.sqrt(self.n_paths))
        return p, se
