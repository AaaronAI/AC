"""Price year-end instruments off the Deribit surface and attach greeks + edge."""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field

from .bs import digital_call, range_prob
from .density import ImpliedCDF
from .fees import kalshi_fee_per_contract, polymarket_taker_fee_per_share
from .markets import Instrument
from .surface import Surface, year_frac
from .touch import touch_bounds, touch_delta


@dataclass
class Priced:
    inst: Instrument
    T: float
    F: float
    fair: float                 # model mid
    fair_lo: float              # model range (vol-choice / replication)
    fair_hi: float
    lognormal: float            # flat ATM-vol benchmark, to show the skew effect
    delta: float                # dP/dS per $1 of spot, per contract ($1 payoff)
    gamma: float                # d2P/dS2
    vega: float                 # dP per +1 vol point (0.01)
    iv_used: float
    edge_buy: float | None      # fair - ask (positive = buying YES at ask is +EV before fees)
    edge_sell: float | None     # bid - fair
    fee_taker: float            # per contract at mid
    replication: dict | None = None
    notes: list[str] = field(default_factory=list)
    mc: float | None = None

    @property
    def market_mid(self):
        return self.inst.mid


class _BumpedSurface:
    """View of a surface with spot moved (sticky strike) and/or vol shifted in parallel."""

    def __init__(self, surf: Surface, spot: float | None = None, vol_bump: float = 0.0):
        self._s, self.vol_bump = surf, vol_bump
        self.spot = spot if spot is not None else surf.spot
        self._ratio = self.spot / surf.spot

    def forward(self, T):
        return self._s.forward(T) * self._ratio

    def iv(self, K, T):
        return self._s.iv(K, T) + self.vol_bump

    def dsigma_dK(self, K, T):
        return self._s.dsigma_dK(K, T)


_CDF_CACHE: dict = {}


def _cdf(surf, T: float) -> ImpliedCDF:
    key = (id(surf), round(surf.spot, 6), getattr(surf, "vol_bump", 0.0), round(T, 10))
    c = _CDF_CACHE.get(key)
    if c is None:
        c = ImpliedCDF(surf, T, surf.forward(T))
        if len(_CDF_CACHE) > 256:
            _CDF_CACHE.clear()
        _CDF_CACHE[key] = c
    return c


def _breached(kind: str, S: float, H: float) -> bool:
    return (kind == "touch_down" and S <= H) or (kind == "touch_up" and S >= H)


def _price_on(surf, inst: Instrument, T: float) -> float:
    """Price an instrument on a (possibly bumped) surface."""
    F = surf.forward(T)
    if inst.kind == "range":
        return _cdf(surf, T).prob_range(inst.lo, inst.hi)
    H = inst.barrier
    if _breached(inst.kind, surf.spot, H):
        return 1.0
    return touch_bounds(surf.spot, F, H, T, surf.iv(F, T), surf.iv(H, T), surf.dsigma_dK(H, T))["mid"]


def price_on_bumped(surf: Surface, inst: Instrument, T: float, S: float | None = None, vol_bump: float = 0.0) -> float:
    return _price_on(_BumpedSurface(surf, spot=S, vol_bump=vol_bump), inst, T)


def _price_range(surf: Surface, inst: Instrument, T: float, F: float) -> tuple[float, float]:
    p = _price_on(surf, inst, T)
    atm = surf.iv(F, T)
    p_ln = range_prob(F, T, inst.lo, inst.hi, lambda K: atm, lambda K: 0.0)
    return p, p_ln


def _price_with_spot(surf: Surface, inst: Instrument, T: float, S: float) -> float:
    return _price_on(_BumpedSurface(surf, spot=S), inst, T)


def _price_with_vol_bump(surf: Surface, inst: Instrument, T: float, F: float, bump: float) -> float:
    return _price_on(_BumpedSurface(surf, vol_bump=bump), inst, T)


def price_instrument(surf: Surface, inst: Instrument, calls_for_bounds=None,
                     poly_fee_rate: float = 0.01, mc=None, history: dict | None = None,
                     model_err_floor: float = 0.002) -> Priced:
    """Price one instrument.

    Range: fair from the smile-implied CDF; model error = |fair - Deribit
    central-difference estimate| (floored), replication bounds attached.
    Touch: fair from the local-vol Monte Carlo when `mc` is given (closed-form
    barrier-vol estimate otherwise); lo/hi span the closed-form estimates and MC.
    """
    T = year_frac(surf.as_of, inst.settle)
    F = surf.forward(T)
    S = surf.spot
    notes = []
    repl = None
    mc_val = None
    if inst.kind == "range":
        fair, ln = _price_range(surf, inst, T, F)
        err = model_err_floor
        if calls_for_bounds is not None:
            from .replication import range_bounds
            repl = range_bounds(calls_for_bounds, inst.lo, inst.hi)
            if repl and repl["lo_mid"] is not None and repl["hi_mid"] is not None:
                repl_mid = 0.5 * (repl["lo_mid"] + repl["hi_mid"])
                repl["mid"] = repl_mid
                err = max(err, abs(fair - repl_mid))
        if mc is not None:
            mc_val, se = mc.range_prob(inst.lo, inst.hi)
            err = max(err, abs(fair - mc_val) - 2 * se, 0.0)
        lo, hi = max(0.0, fair - err), min(1.0, fair + err)
        iv_used = surf.iv(inst.lo if inst.lo else inst.hi, T)
    else:
        H = inst.barrier
        if _breached(inst.kind, S, H):
            fair = lo = hi = ln = 1.0
            notes.append("barrier already breached at current spot")
        else:
            tb = touch_bounds(S, F, H, T, surf.iv(F, T), surf.iv(H, T), surf.dsigma_dK(H, T))
            fair, lo, hi, ln = tb["mid"], tb["lo"], tb["hi"], tb["atm"]
            if mc is not None:
                mc_val, se = mc.touch_prob(H, inst.kind)
                fair = mc_val
                lo, hi = min(lo, mc_val - 2 * se), max(hi, mc_val + 2 * se)
        iv_used = surf.iv(H, T)
        bn = None
        if history is not None:
            from .history import breach_note, extremes_since
            ext = extremes_since(history, inst.window_start)
            bn = breach_note(inst.kind, H, ext)
        if bn:
            notes.append(bn)
        if inst.venue == "polymarket":
            notes.append("Binance 1m wick vs index: wicks touch more often than a composite index; mid is slightly low")
    # greeks by central differences
    h = S * 1e-3
    up, dn = _price_with_spot(surf, inst, T, S + h), _price_with_spot(surf, inst, T, S - h)
    mid0 = _price_with_spot(surf, inst, T, S)
    delta = (up - dn) / (2 * h)
    gamma = (up - 2 * mid0 + dn) / (h * h)
    vb = 0.01
    vega = (_price_with_vol_bump(surf, inst, T, F, vb) - _price_with_vol_bump(surf, inst, T, F, -vb)) / 2.0
    # fees at mid
    pm = inst.mid if inst.mid is not None else fair
    if inst.venue == "kalshi":
        fee = kalshi_fee_per_contract(pm, inst.fee_multiplier)
    else:
        fee = polymarket_taker_fee_per_share(pm, poly_fee_rate) if inst.fee_multiplier else 0.0
    edge_buy = None if inst.ask is None else fair - inst.ask
    edge_sell = None if inst.bid is None else inst.bid - fair
    pr = Priced(inst=inst, T=T, F=F, fair=fair, fair_lo=lo, fair_hi=hi, lognormal=ln,
                delta=delta, gamma=gamma, vega=vega, iv_used=iv_used,
                edge_buy=edge_buy, edge_sell=edge_sell, fee_taker=fee, replication=repl, notes=notes)
    pr.mc = mc_val
    return pr


def price_all(surf: Surface, insts: list[Instrument], calls_for_bounds=None, poly_fee_rate: float = 0.01,
              mc=None, history: dict | None = None) -> list[Priced]:
    return [price_instrument(surf, i, calls_for_bounds, poly_fee_rate, mc=mc, history=history) for i in insts]
