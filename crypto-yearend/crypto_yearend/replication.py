"""Model-free bounds and executable hedges for European digitals from Deribit vanillas.

By convexity of the call in strike, with d the spacing to the adjacent strike,
    sub(K)   = (C(K) - C(K+d)) / d   <=  D(K) = P(S_T > K)  <=  super(K) = (C(K-d) - C(K)) / d.
Deribit quotes in coin; USD price = coin price x underlying.

Executable numbers (what you can lock against a Kalshi position):
  sell_sub   : proceeds from SELLING the sub-replicator  = (bid(K) - ask(K+d)) / d
               -> long a Kalshi digital at price a is riskless profit if a < sell_sub
  buy_super  : cost of BUYING the super-replicator       = (ask(K-d) - bid(K)) / d
               -> short a Kalshi digital at price b is riskless profit if b > buy_super
For a bucket [lo, hi) = D(lo) - D(hi):
  cover a LONG bucket:  sell sub(lo), buy super(hi)   -> proceeds = sell_sub(lo) - buy_super(hi)
  cover a SHORT bucket: buy super(lo), sell sub(hi)   -> cost     = buy_super(lo) - sell_sub(hi)
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class CallQuote:
    K: float
    mark: float      # USD
    bid: float | None
    ask: float | None


def load_calls(options_json: dict, expiry_code: str) -> list[CallQuote]:
    out = []
    for r in options_json["result"]:
        name = r["instrument_name"]
        _, exp, k, cp = name.split("-")
        if exp != expiry_code or cp != "C":
            continue
        und = r.get("underlying_price")
        if und is None or r.get("mark_price") is None:
            continue
        out.append(CallQuote(
            K=float(k), mark=float(r["mark_price"]) * und,
            bid=(float(r["bid_price"]) * und) if r.get("bid_price") is not None else None,
            ask=(float(r["ask_price"]) * und) if r.get("ask_price") is not None else None,
        ))
    out.sort(key=lambda q: q.K)
    return out


def _neighbors(calls: list[CallQuote], K: float):
    Ks = np.array([q.K for q in calls])
    i = int(np.argmin(np.abs(Ks - K)))
    if abs(Ks[i] - K) > 1e-6:
        return None
    left = calls[i - 1] if i > 0 else None
    right = calls[i + 1] if i + 1 < len(calls) else None
    return calls[i], left, right


def digital_bounds(calls: list[CallQuote], K: float) -> dict | None:
    """Mid bounds and executable thresholds for P(S_T > K); None if K is not a strike."""
    nb = _neighbors(calls, K)
    if nb is None:
        return None
    c, left, right = nb
    out = {"K": K, "lo_mid": None, "hi_mid": None, "sell_sub": None, "buy_super": None, "d_left": None, "d_right": None}
    if right is not None:
        d = right.K - c.K
        out["d_right"] = d
        out["lo_mid"] = (c.mark - right.mark) / d
        if c.bid is not None and right.ask is not None:
            out["sell_sub"] = (c.bid - right.ask) / d
    if left is not None:
        d = c.K - left.K
        out["d_left"] = d
        out["hi_mid"] = (left.mark - c.mark) / d
        if left.ask is not None and c.bid is not None:
            out["buy_super"] = (left.ask - c.bid) / d
    return out


_INF_LO = {"lo_mid": 1.0, "hi_mid": 1.0, "sell_sub": 1.0, "buy_super": 1.0}
_INF_HI = {"lo_mid": 0.0, "hi_mid": 0.0, "sell_sub": 0.0, "buy_super": 0.0}


def range_bounds(calls: list[CallQuote], lo: float | None, hi: float | None) -> dict | None:
    """Bounds on P(lo <= S_T < hi) and executable cover prices for a Kalshi bucket."""
    dl = digital_bounds(calls, lo) if lo is not None else _INF_LO
    dh = digital_bounds(calls, hi) if hi is not None else _INF_HI
    if dl is None or dh is None:
        return None
    sub = lambda a, b: None if (a is None or b is None) else a - b
    return {
        "lo_mid": sub(dl["lo_mid"], dh["hi_mid"]),
        "hi_mid": sub(dl["hi_mid"], dh["lo_mid"]),
        "cover_long": sub(dl["sell_sub"], dh["buy_super"]),    # buy Kalshi below this = locked profit
        "cover_short": sub(dl["buy_super"], dh["sell_sub"]),   # sell Kalshi above this = locked profit
    }
