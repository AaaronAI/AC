"""Parse Kalshi and Polymarket market payloads into a common instrument spec."""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field

UTC = dt.timezone.utc


@dataclass
class Instrument:
    venue: str                 # 'kalshi' | 'polymarket'
    ticker: str
    asset: str                 # 'BTC' | 'ETH'
    kind: str                  # 'range' | 'touch_down' | 'touch_up'
    lo: float | None = None    # range floor (inclusive) or None
    hi: float | None = None    # range cap (exclusive) or None
    barrier: float | None = None
    settle: dt.datetime | None = None
    bid: float | None = None
    ask: float | None = None
    bid_size: float = 0.0
    ask_size: float = 0.0
    last: float | None = None
    volume: float = 0.0
    oi: float = 0.0
    fee_multiplier: float = 1.0
    label: str = ""
    window_start: dt.datetime | None = None   # for touch markets: when barrier monitoring began
    extra: dict = field(default_factory=dict)

    @property
    def mid(self) -> float | None:
        if self.bid is None or self.ask is None:
            return self.last
        return 0.5 * (self.bid + self.ask)


_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
_DATE_RES = [
    re.compile(r"(?:starting|between|from)\s+(?P<m>" + _MONTHS + r")\.?\s+(?P<d>\d{1,2}),?\s+(?P<y>\d{4})", re.I),
    re.compile(r"starting\s+(?P<mm>\d{1,2})/(?P<dd>\d{1,2})/(?P<yy>\d{4})", re.I),
]


def parse_window_start(text: str | None) -> dt.datetime | None:
    """Pull the monitoring start date out of a rules/description string."""
    if not text:
        return None
    for rx in _DATE_RES:
        m = rx.search(text)
        if not m:
            continue
        g = m.groupdict()
        try:
            if g.get("mm"):
                return dt.datetime(int(g["yy"]), int(g["mm"]), int(g["dd"]), tzinfo=UTC)
            mon = g["m"][:3].title()
            return dt.datetime.strptime(f"{mon} {g['d']} {g['y']}", "%b %d %Y").replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _f(x):
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def parse_kalshi(payload: dict, asset: str, fee_multiplier: float, kind_hint: str | None = None) -> list[Instrument]:
    out = []
    for m in payload.get("markets", []):
        st = m.get("strike_type")
        floor, cap = _f(m.get("floor_strike")), _f(m.get("cap_strike"))
        series = m["ticker"].split("-")[0]
        kind = kind_hint
        lo = hi = barrier = None
        if kind is None:
            if series.endswith("MAXY") or series in ("KXBTC2026200", "KXBTC2026250"):
                kind = "touch_up"
            elif series.endswith("MINY"):
                kind = "touch_down"
            else:
                kind = "range"
        if kind == "range":
            if st == "between":
                lo, hi = floor, (cap + 0.01 if cap is not None else None)   # cap is x,999.99 -> next bucket floor
            elif st == "greater":
                lo = (floor + 0.01) if floor is not None else None
            elif st == "less":
                hi = cap
        elif kind == "touch_up":
            barrier = (floor + 0.01) if floor is not None else None
        elif kind == "touch_down":
            barrier = cap
        close = m.get("close_time")
        ws = parse_window_start(m.get("rules_primary")) if kind != "range" else None
        if ws is None and kind != "range" and m.get("open_time"):
            ws = dt.datetime.fromisoformat(m["open_time"].replace("Z", "+00:00"))
        out.append(Instrument(
            venue="kalshi", ticker=m["ticker"], asset=asset, kind=kind, lo=lo, hi=hi, barrier=barrier,
            settle=dt.datetime.fromisoformat(close.replace("Z", "+00:00")) if close else None, window_start=ws,
            bid=_f(m.get("yes_bid_dollars")), ask=_f(m.get("yes_ask_dollars")),
            bid_size=_f(m.get("yes_bid_size_fp")) or 0.0, ask_size=_f(m.get("yes_ask_size_fp")) or 0.0,
            last=_f(m.get("last_price_dollars")), volume=_f(m.get("volume_fp")) or 0.0,
            oi=_f(m.get("open_interest_fp")) or 0.0, fee_multiplier=fee_multiplier,
            label=m.get("yes_sub_title") or m.get("subtitle") or "",
            extra={"rules": m.get("rules_primary"), "v24": _f(m.get("volume_24h_fp"))},
        ))
    return out


_POLY_RE = re.compile(r"Will (Bitcoin|Ethereum) (reach|dip to) \$([\d,]+)")


def parse_polymarket(event_payload: list | dict, asset: str) -> list[Instrument]:
    ev = event_payload[0] if isinstance(event_payload, list) else event_payload
    out = []
    for m in ev.get("markets", []):
        if m.get("closed"):
            continue
        mt = _POLY_RE.search(m.get("question", ""))
        if not mt:
            continue
        barrier = float(mt.group(3).replace(",", ""))
        kind = "touch_up" if mt.group(2) == "reach" else "touch_down"
        toks = json.loads(m.get("clobTokenIds") or "[]")
        end = m.get("endDate") or ev.get("endDate")
        ws = parse_window_start(m.get("description"))
        if ws is None and m.get("startDate"):
            ws = dt.datetime.fromisoformat(m["startDate"].replace("Z", "+00:00"))
        out.append(Instrument(
            venue="polymarket", ticker=m.get("slug") or m.get("question"), asset=asset, kind=kind, barrier=barrier,
            settle=dt.datetime.fromisoformat(end.replace("Z", "+00:00")) if end else None, window_start=ws,
            bid=_f(m.get("bestBid")), ask=_f(m.get("bestAsk")), last=_f((json.loads(m.get("outcomePrices") or "[null]") or [None])[0]),
            volume=_f(m.get("volumeNum")) or 0.0, oi=_f(m.get("liquidityNum")) or 0.0,
            fee_multiplier=1.0 if m.get("feesEnabled") else 0.0,
            label=m.get("question", ""),
            extra={"token_yes": toks[0] if toks else None, "rewards_min_size": m.get("rewardsMinSize"),
                   "rewards_max_spread": m.get("rewardsMaxSpread"), "tick": m.get("orderPriceMinTickSize")},
        ))
    return out


def load_snapshot_instruments(folder: str, asset: str) -> list[Instrument]:
    """Load every year-end instrument for an asset from a snapshot folder."""
    specs = {
        "BTC": [("kalshi_KXBTCY.json", 0.0, "range"), ("kalshi_KXBTCMINY.json", 1.0, "touch_down"),
                ("kalshi_KXBTCMAXY.json", 1.0, "touch_up"), ("kalshi_KXBTC2026200.json", 1.0, "touch_up"),
                ("kalshi_KXBTC2026250.json", 1.0, "touch_up"),
                ("poly_what-price-will-bitcoin-hit-before-2027.json", None, None)],
        "ETH": [("kalshi_KXETHY.json", 0.0, "range"), ("kalshi_KXETHMINY.json", 1.0, "touch_down"),
                ("poly_what-price-will-ethereum-hit-before-2027.json", None, None)],
    }[asset]
    out: list[Instrument] = []
    for fname, mult, kind in specs:
        try:
            with open(f"{folder}/{fname}") as f:
                payload = json.load(f)
        except FileNotFoundError:
            continue
        if fname.startswith("kalshi_"):
            out.extend(parse_kalshi(payload, asset, mult, kind))
        else:
            out.extend(parse_polymarket(payload, asset))
    return out
