"""Year-to-date extremes from a Deribit perpetual daily history (proxy for the venues' settlement indices)."""
from __future__ import annotations

import datetime as dt
import json

UTC = dt.timezone.utc


def load_history(folder: str, asset: str) -> dict | None:
    try:
        return json.load(open(f"{folder}/history_perp_daily.json"))[asset]
    except (FileNotFoundError, KeyError):
        return None


def extremes_since(h: dict | None, since: dt.datetime | None = None) -> dict | None:
    if not h:
        return None
    lo = hi = None
    for t, l, hgh in zip(h["ticks"], h["low"], h["high"]):
        # daily candle at t covers [t, t+1d); include the candle containing `since`
        if since and dt.datetime.fromtimestamp(t / 1000, UTC) + dt.timedelta(days=1) <= since:
            continue
        lo = l if lo is None else min(lo, l)
        hi = hgh if hi is None else max(hi, hgh)
    return {"low": lo, "high": hi, "since": since.isoformat() if since else None}


def load_extremes(folder: str, asset: str, since: dt.datetime | None = None) -> dict | None:
    h = load_history(folder, asset)
    if h is None:
        return None
    lo = hi = None
    for t, l, hgh in zip(h["ticks"], h["low"], h["high"]):
        if since and dt.datetime.fromtimestamp(t / 1000, UTC) < since:
            continue
        lo = l if lo is None else min(lo, l)
        hi = hgh if hi is None else max(hi, hgh)
    return {"low": lo, "high": hi}


def breach_note(kind: str, barrier: float, ext: dict | None, tol: float = 0.02) -> str | None:
    """Flag barriers the perp proxy has already crossed or come within `tol` of.

    The proxy is not the settlement source (CF Benchmarks RTI for Kalshi, Binance
    1m candles for Polymarket); a crossing here means CHECK, not resolved.
    """
    if not ext:
        return None
    if kind == "touch_down" and ext["low"] is not None:
        if ext["low"] <= barrier:
            return f"PROXY BREACH: perp YTD low {ext['low']:,.0f} <= barrier {barrier:,.0f}; verify on settlement source"
        if ext["low"] <= barrier * (1 + tol):
            return f"near-miss: perp YTD low {ext['low']:,.0f} within {tol:.0%} of barrier {barrier:,.0f}"
    if kind == "touch_up" and ext["high"] is not None:
        if ext["high"] >= barrier:
            return f"PROXY BREACH: perp YTD high {ext['high']:,.0f} >= barrier {barrier:,.0f}; verify on settlement source"
        if ext["high"] >= barrier * (1 - tol):
            return f"near-miss: perp YTD high {ext['high']:,.0f} within {tol:.0%} of barrier {barrier:,.0f}"
    return None
