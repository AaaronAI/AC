"""Portfolio greeks, perp hedge sizing, and stress table.

Positions: {ticker: signed contracts} where +N = long N YES contracts ($1 payoff).
Short YES == long NO. Each contract pays $1, so P&L per $1 spot move = delta * N.
"""
from __future__ import annotations

from dataclasses import dataclass

from .pricer import Priced, price_on_bumped
from .surface import Surface


@dataclass
class HedgeReport:
    delta_usd_per_usd: float   # portfolio dP&L / dS  (dollars per $1 spot move)
    delta_coins: float         # equivalent spot exposure in coins (= delta_usd_per_usd)
    hedge_coins: float         # perp position to flatten (negative = short)
    hedge_notional_usd: float
    gamma_usd: float           # d2 P&L / dS2
    vega_usd_per_pt: float     # P&L per +1 vol point
    max_loss_usd: float        # worst case over the payoff: sum of adverse resolutions
    stress: list[dict]


def portfolio_greeks(priced: list[Priced], positions: dict[str, float]) -> tuple[float, float, float]:
    d = g = v = 0.0
    for p in priced:
        q = positions.get(p.inst.ticker, 0.0)
        if not q:
            continue
        d += q * p.delta
        g += q * p.gamma
        v += q * p.vega
    return d, g, v


def worst_case(priced: list[Priced], positions: dict[str, float]) -> float:
    """Lower bound on P&L at settlement: every contract resolves against you, measured from mid."""
    loss = 0.0
    for p in priced:
        q = positions.get(p.inst.ticker, 0.0)
        if not q:
            continue
        px = p.inst.mid if p.inst.mid is not None else p.fair
        loss += -abs(q) * (px if q > 0 else (1 - px))
    return loss


def stress_table(surf: Surface, priced: list[Priced], positions: dict[str, float],
                 spot_moves=(-0.20, -0.10, -0.05, 0.0, 0.05, 0.10, 0.20), vol_bumps=(-0.10, 0.0, 0.10),
                 hedge_coins: float = 0.0) -> list[dict]:
    """Instant P&L for joint spot/vol shocks (sticky strike), including the perp hedge.

    Base prices are the model prices at the current spot so a zero shock is zero P&L.
    """
    rows = []
    S0 = surf.spot
    base = {p.inst.ticker: price_on_bumped(surf, p.inst, p.T) for p in priced if positions.get(p.inst.ticker)}
    for dv in vol_bumps:
        for ds in spot_moves:
            S = S0 * (1 + ds)
            pnl = 0.0
            for p in priced:
                q = positions.get(p.inst.ticker, 0.0)
                if not q:
                    continue
                px = price_on_bumped(surf, p.inst, p.T, S=S, vol_bump=dv)
                pnl += q * (px - base[p.inst.ticker])
            pnl += hedge_coins * (S - S0)
            rows.append({"spot_move": ds, "vol_bump": dv, "spot": S, "pnl": pnl})
    return rows


def build_hedge(surf: Surface, priced: list[Priced], positions: dict[str, float]) -> HedgeReport:
    d, g, v = portfolio_greeks(priced, positions)
    hedge = -d
    return HedgeReport(
        delta_usd_per_usd=d, delta_coins=d, hedge_coins=hedge, hedge_notional_usd=hedge * surf.spot,
        gamma_usd=g, vega_usd_per_pt=v, max_loss_usd=worst_case(priced, positions),
        stress=stress_table(surf, priced, positions, hedge_coins=hedge),
    )


def static_replication_legs(priced: Priced, calls, side: str = "sell") -> dict | None:
    """Deribit call-spread legs that lay off a Kalshi range position.

    For a LONG Kalshi bucket [lo, hi) you are long D(lo) and short D(hi). To lay
    it off you sell the super-replicator of D(lo) and buy the sub-replicator of
    D(hi) (or the reverse for a short bucket). Returns per-contract leg sizes in
    option contracts per $1-payoff Kalshi contract.
    """
    from .replication import _neighbors
    inst = priced.inst
    if inst.kind != "range":
        return None
    legs = []
    for K, sign in ((inst.lo, +1), (inst.hi, -1)):
        if K is None:
            continue
        nb = _neighbors(calls, K)
        if nb is None:
            return None
        c, left, right = nb
        # long D(K) laid off by selling (C(K-d) - C(K))/d ; short D(K) by buying (C(K) - C(K+d))/d
        if sign > 0 and left is not None:
            d = c.K - left.K
            legs.append({"strike": left.K, "qty_per_contract": -1.0 / d, "action": "sell", "px_usd": left.bid})
            legs.append({"strike": c.K, "qty_per_contract": +1.0 / d, "action": "buy", "px_usd": c.ask})
        elif sign < 0 and right is not None:
            d = right.K - c.K
            legs.append({"strike": c.K, "qty_per_contract": +1.0 / d, "action": "buy", "px_usd": c.ask})
            legs.append({"strike": right.K, "qty_per_contract": -1.0 / d, "action": "sell", "px_usd": right.bid})
        else:
            return None
    if side == "buy":
        for l in legs:
            l["qty_per_contract"] *= -1
            l["action"] = "buy" if l["action"] == "sell" else "sell"
    return {"ticker": inst.ticker, "legs": legs}
