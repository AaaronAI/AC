"""Implied vol surface from Deribit book summaries.

Smile per expiry: natural cubic spline in log-moneyness k = ln(K/F) through
mark IVs; beyond the quoted strikes the boundary slope decays exponentially
(continuous first derivative, so no jump in the implied CDF at the edge). Between expiries: linear
interpolation of total variance w = sigma^2 T at fixed k (the standard
calendar interpolation; it preserves no-calendar-arbitrage when w is
increasing in T, which is checked).
"""
from __future__ import annotations

import datetime as dt
import json
import math
from dataclasses import dataclass, field

import numpy as np
from scipy.interpolate import CubicSpline

DERIBIT_EXPIRY_HOUR_UTC = 8
UTC = dt.timezone.utc


def parse_deribit_expiry(code: str) -> dt.datetime:
    """'1JAN27' -> 2027-01-01 08:00 UTC."""
    d = dt.datetime.strptime(code, "%d%b%y")
    return d.replace(hour=DERIBIT_EXPIRY_HOUR_UTC, tzinfo=UTC)


def year_frac(a: dt.datetime, b: dt.datetime) -> float:
    return (b - a).total_seconds() / (365.0 * 86400.0)


@dataclass
class Smile:
    expiry: dt.datetime
    T: float                   # years from as_of
    F: float                   # forward for this expiry
    strikes: np.ndarray        # ascending
    ivs: np.ndarray            # decimal, same order
    bid_ivs: np.ndarray | None = None
    ask_ivs: np.ndarray | None = None
    _spline: CubicSpline = field(init=False, repr=False)
    _k: np.ndarray = field(init=False, repr=False)

    def __post_init__(self):
        order = np.argsort(self.strikes)
        self.strikes = np.asarray(self.strikes, float)[order]
        self.ivs = np.asarray(self.ivs, float)[order]
        if self.bid_ivs is not None:
            self.bid_ivs = np.asarray(self.bid_ivs, float)[order]
        if self.ask_ivs is not None:
            self.ask_ivs = np.asarray(self.ask_ivs, float)[order]
        self._k = np.log(self.strikes / self.F)
        # Natural spline: second derivative zero at ends, flat-ish tails.
        self._spline = CubicSpline(self._k, self.ivs, bc_type="natural")

    # Beyond the quoted strikes the smile is extrapolated with the boundary
    # slope decaying exponentially in log-moneyness (scale WING_DECAY), so the
    # slope is continuous at the edge and the digital has no jump there.
    WING_DECAY = 0.10

    def _wing(self, k: float) -> tuple[float, float]:
        """(iv, d iv/dk) for k outside the quoted range."""
        L = self.WING_DECAY
        if k < self._k[0]:
            s0 = float(self._spline(self._k[0], 1)); u = self._k[0] - k
            return float(self.ivs[0]) - s0 * L * (1 - math.exp(-u / L)), s0 * math.exp(-u / L)
        sn = float(self._spline(self._k[-1], 1)); u = k - self._k[-1]
        return float(self.ivs[-1]) + sn * L * (1 - math.exp(-u / L)), sn * math.exp(-u / L)

    def iv(self, K: float) -> float:
        k = math.log(K / self.F)
        if k < self._k[0] or k > self._k[-1]:
            return max(0.01, self._wing(k)[0])
        return float(self._spline(k))

    def dsigma_dK(self, K: float) -> float:
        """Smile slope in strike (per $1 of strike)."""
        k = math.log(K / self.F)
        if k < self._k[0] or k > self._k[-1]:
            return self._wing(k)[1] / K
        return float(self._spline(k, 1)) / K

    def total_var(self, K: float) -> float:
        s = self.iv(K)
        return s * s * self.T


@dataclass
class Surface:
    as_of: dt.datetime
    spot: float
    smiles: list[Smile]         # sorted by T
    perp_mark: float | None = None

    def __post_init__(self):
        self.smiles.sort(key=lambda s: s.T)
        # Calendar check at ATM: total variance must be non-decreasing.
        w = [s.total_var(s.F) for s in self.smiles]
        for a, b in zip(w, w[1:]):
            if b < a - 1e-9:
                raise ValueError(f"calendar arbitrage in ATM total variance: {w}")

    # -- forward -----------------------------------------------------------
    def forward(self, T: float) -> float:
        """Log-linear interpolation of forward between expiries (flat outside)."""
        if T <= self.smiles[0].T:
            return self.smiles[0].F
        if T >= self.smiles[-1].T:
            return self.smiles[-1].F
        for a, b in zip(self.smiles, self.smiles[1:]):
            if a.T <= T <= b.T:
                wgt = (T - a.T) / (b.T - a.T)
                return math.exp((1 - wgt) * math.log(a.F) + wgt * math.log(b.F))
        return self.smiles[-1].F

    def _bracket(self, T: float) -> tuple[Smile, Smile | None, float]:
        if T <= self.smiles[0].T:
            return self.smiles[0], None, 0.0
        if T >= self.smiles[-1].T:
            return self.smiles[-1], None, 0.0
        for a, b in zip(self.smiles, self.smiles[1:]):
            if a.T <= T <= b.T:
                return a, b, (T - a.T) / (b.T - a.T)
        return self.smiles[-1], None, 0.0

    # -- vol ---------------------------------------------------------------
    def iv(self, K: float, T: float) -> float:
        """IV at strike K, horizon T, via total-variance interpolation at fixed moneyness."""
        a, b, wgt = self._bracket(T)
        F_T = self.forward(T)
        k = math.log(K / F_T)
        Ka = a.F * math.exp(k)
        if b is None:
            return a.iv(Ka)
        Kb = b.F * math.exp(k)
        w = (1 - wgt) * a.total_var(Ka) + wgt * b.total_var(Kb)
        return math.sqrt(max(w, 1e-12) / T)

    def dsigma_dK(self, K: float, T: float, bump: float = 1e-3) -> float:
        """Numerical smile slope at horizon T (central difference in strike)."""
        h = K * bump
        return (self.iv(K + h, T) - self.iv(K - h, T)) / (2 * h)

    def bid_ask_iv(self, K: float, T: float) -> tuple[float | None, float | None]:
        """Nearest-strike bid/ask IV on the nearest expiry, for model-uncertainty sizing."""
        a, b, wgt = self._bracket(T)
        s = a if (b is None or wgt < 0.5) else b
        if s.bid_ivs is None:
            return None, None
        i = int(np.argmin(np.abs(s.strikes - K)))
        bi, ai = s.bid_ivs[i], s.ask_ivs[i]
        return (None if np.isnan(bi) else float(bi)), (None if np.isnan(ai) else float(ai))

    # -- construction ------------------------------------------------------
    @classmethod
    def from_deribit(cls, options_json: dict, futures_json: dict, index_json: dict,
                     as_of: dt.datetime, expiries: list[str] | None = None,
                     min_oi: float = 0.0, min_otm_ticks: float = 3.0, require_bid: bool = True) -> "Surface":
        """Build from Deribit book summaries.

        Deep-wing marks are unreliable: options a few ticks above zero carry
        mark IVs that are artefacts of the price floor and produce negative
        implied density. A strike is kept only if its OTM option has a live bid
        (require_bid) and a mark of at least `min_otm_ticks` ticks.
        """
        spot = float(index_json["result"]["index_price"])
        fut = {r["instrument_name"].split("-")[1]: float(r["mark_price"]) for r in futures_json["result"]}
        perp = fut.get("PERPETUAL")
        by_exp: dict[str, dict[float, dict]] = {}
        for r in options_json["result"]:
            name = r["instrument_name"]
            _, exp, k, cp = name.split("-")
            if expiries and exp not in expiries:
                continue
            if r.get("mark_iv") is None:
                continue
            if (r.get("open_interest") or 0) < min_oi:
                continue
            K = float(k)
            slot = by_exp.setdefault(exp, {}).setdefault(K, {})
            # Deribit publishes one mark_iv per strike (same for C and P); use OTM side for bid/ask.
            slot["mark_iv"] = float(r["mark_iv"]) / 100.0
            slot.setdefault("underlying", r.get("underlying_price"))
            und = r.get("underlying_price") or spot
            is_otm = (cp == "C" and K >= und) or (cp == "P" and K < und)
            if is_otm:
                slot["bid_iv"] = (float(r["bid_iv"]) / 100.0) if r.get("bid_iv") else float("nan")
                slot["ask_iv"] = (float(r["ask_iv"]) / 100.0) if r.get("ask_iv") else float("nan")
                tick = 0.0001 if und > 5000 else 0.0005   # BTC vs ETH option tick, in coin
                ok = (float(r.get("mark_price") or 0) >= min_otm_ticks * tick)
                if require_bid and r.get("bid_price") is None:
                    ok = False
                slot["keep"] = ok
        smiles = []
        for exp, strikes in by_exp.items():
            expiry = parse_deribit_expiry(exp)
            T = year_frac(as_of, expiry)
            if T <= 0:
                continue
            F = fut.get(exp) or next((v["underlying"] for v in strikes.values() if v.get("underlying")), spot)
            Ks = sorted(K for K, v in strikes.items() if v.get("keep", True))
            if len(Ks) < 4:
                continue
            smiles.append(Smile(
                expiry=expiry, T=T, F=float(F),
                strikes=np.array(Ks),
                ivs=np.array([strikes[K]["mark_iv"] for K in Ks]),
                bid_ivs=np.array([strikes[K].get("bid_iv", float("nan")) for K in Ks]),
                ask_ivs=np.array([strikes[K].get("ask_iv", float("nan")) for K in Ks]),
            ))
        if not smiles:
            raise ValueError("no usable expiries")
        return cls(as_of=as_of, spot=spot, smiles=smiles, perp_mark=perp)

    @classmethod
    def from_snapshot(cls, folder: str, asset: str, as_of: dt.datetime,
                      expiries: list[str] | None = None) -> "Surface":
        def load(name):
            with open(f"{folder}/deribit_{asset}_{name}.json") as f:
                return json.load(f)
        return cls.from_deribit(load("options"), load("futures"), load("index"), as_of, expiries)
