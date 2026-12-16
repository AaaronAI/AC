"""CLI.

  python -m crypto_yearend.cli report --snapshot snapshots/2026-12-16 --asset BTC
  python -m crypto_yearend.cli report --live --asset ETH
  python -m crypto_yearend.cli hedge --snapshot snapshots/2026-12-16 --asset BTC --positions positions.json
  python -m crypto_yearend.cli quotes --snapshot snapshots/2026-12-16 --asset BTC
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os

from .fetch import snapshot
from .hedge import build_hedge, static_replication_legs
from .history import load_history
from .localvol import LocalVolMC
from .markets import load_snapshot_instruments
from .pricer import price_all
from .quote import make_quote
from .replication import load_calls
from .surface import Surface

UTC = dt.timezone.utc
EXPIRIES = ["18DEC26", "25DEC26", "1JAN27", "29JAN27"]


def _load(folder: str, asset: str):
    meta = json.load(open(f"{folder}/meta.json"))
    as_of = dt.datetime.strptime(meta["as_of_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    surf = Surface.from_snapshot(folder, asset, as_of, EXPIRIES)
    insts = load_snapshot_instruments(folder, asset)
    calls = load_calls(json.load(open(f"{folder}/deribit_{asset}_options.json")), "1JAN27")
    return as_of, surf, insts, calls


def _mc(a, surf, insts):
    if getattr(a, "no_mc", False) or not insts:
        return None
    T = max((i.settle - surf.as_of).total_seconds() / 31536000 for i in insts)
    return LocalVolMC(surf, T, n_paths=a.mc_paths)


def _priced(a, surf, insts, calls):
    hist = load_history(a.snapshot, a.asset)
    return price_all(surf, insts, calls, poly_fee_rate=a.poly_fee_rate, mc=_mc(a, surf, insts), history=hist)


def _fmt(x, w=7, d=4):
    return f"{x:{w}.{d}f}" if isinstance(x, (int, float)) and x is not None else " " * (w - 1) + "-"


def cmd_report(a):
    as_of, surf, insts, calls = _load(a.snapshot, a.asset)
    priced = _priced(a, surf, insts, calls)
    T = priced[0].T if priced else 0
    print(f"{a.asset}  as_of={as_of:%Y-%m-%d %H:%M}Z  spot={surf.spot:,.2f}  fwd@settle={surf.forward(T):,.2f}  "
          f"T={T*365:.2f}d  ATM iv={surf.iv(surf.forward(T), T)*100:.1f}%  "
          f"iv(0.9F)={surf.iv(0.9*surf.forward(T), T)*100:.1f}%  iv(1.1F)={surf.iv(1.1*surf.forward(T), T)*100:.1f}%")
    print()
    hdr = (f"{'venue':5s} {'instrument':44s} {'bid':>6s} {'ask':>6s} {'mid':>6s} | {'fair':>6s} {'lo':>6s} {'hi':>6s} "
           f"{'flatLN':>6s} {'mc':>6s} | {'repl_lo':>7s} {'repl_hi':>7s} {'cvrLong':>7s} {'cvrShrt':>7s} | {'edgeBuy':>7s} {'edgeSel':>7s} {'fee':>5s} | "
           f"{'delta/1%':>8s} {'vega/pt':>7s} {'iv':>5s}")
    print(hdr); print("-" * len(hdr))
    for p in sorted(priced, key=lambda p: (p.inst.venue, p.inst.kind, p.inst.lo or p.inst.hi or p.inst.barrier or 0)):
        i = p.inst
        if a.min_mid and (i.mid or 0) < a.min_mid and p.fair < a.min_mid:
            continue
        r = p.replication or {}
        print(f"{i.venue[:5]:5s} {(i.ticker if i.venue=='kalshi' else i.label)[:44]:44s} {_fmt(i.bid,6,3)} {_fmt(i.ask,6,3)} {_fmt(i.mid,6,3)} | "
              f"{p.fair:6.3f} {p.fair_lo:6.3f} {p.fair_hi:6.3f} {p.lognormal:6.3f} {_fmt(p.mc,6,3)} | {_fmt(r.get('lo_mid'),7,3)} {_fmt(r.get('hi_mid'),7,3)} {_fmt(r.get('cover_long'),7,3)} {_fmt(r.get('cover_short'),7,3)} | "
              f"{_fmt(p.edge_buy,7,3)} {_fmt(p.edge_sell,7,3)} {p.fee_taker:5.3f} | {p.delta*0.01*surf.spot:8.4f} {p.vega:7.4f} {p.iv_used*100:5.1f}")
    # bucket sum check for Kalshi ranges
    ks = [p for p in priced if p.inst.venue == "kalshi" and p.inst.kind == "range"]
    if ks:
        print(f"\nKalshi range buckets: market mids sum={sum(p.inst.mid or 0 for p in ks):.3f}  model sum={sum(p.fair for p in ks):.3f}")
    for p in priced:
        for n in p.notes:
            if "Binance" not in n:
                print(f"note [{p.inst.ticker}]: {n}")
    if any("Binance" in n for p in priced for n in p.notes):
        print("note: Polymarket touch markets settle on Binance 1m candle wicks; wicks touch more often than a composite index, so model mids are slightly low for them")
    if a.json_out:
        json.dump([{**{k: v for k, v in vars(p).items() if k not in ('inst',)}, "ticker": p.inst.ticker, "venue": p.inst.venue,
                    "label": p.inst.label, "bid": p.inst.bid, "ask": p.inst.ask} for p in priced], open(a.json_out, "w"), indent=1, default=str)


def cmd_hedge(a):
    as_of, surf, insts, calls = _load(a.snapshot, a.asset)
    positions = json.load(open(a.positions))
    priced = _priced(a, surf, insts, calls)
    rep = build_hedge(surf, priced, positions)
    print(f"{a.asset} spot={surf.spot:,.2f}")
    for p in priced:
        q = positions.get(p.inst.ticker)
        if q:
            print(f"  {p.inst.ticker:34s} qty={q:+9.0f} fair={p.fair:.3f} mid={_fmt(p.inst.mid,6,3)} delta={q*p.delta:+.4f} coins  vega={q*p.vega:+.2f}$/pt")
    print(f"\nportfolio delta = {rep.delta_coins:+.4f} {a.asset}  ->  perp hedge {rep.hedge_coins:+.4f} {a.asset} (${rep.hedge_notional_usd:+,.0f})")
    print(f"gamma = {rep.gamma_usd:+.3e} $/$^2   vega = {rep.vega_usd_per_pt:+.2f} $ per vol point   worst-case settlement = ${rep.max_loss_usd:,.0f}")
    print("\nstress (P&L incl. perp hedge), rows = vol bump, cols = spot move:")
    moves = sorted({r['spot_move'] for r in rep.stress}); vols = sorted({r['vol_bump'] for r in rep.stress})
    print("        " + "".join(f"{m:+8.0%}" for m in moves))
    for dv in vols:
        row = [r for r in rep.stress if r['vol_bump'] == dv]
        print(f"vol{dv:+4.0%} " + "".join(f"{r['pnl']:+8.0f}" for r in sorted(row, key=lambda r: r['spot_move'])))
    print("\nstatic replication legs on Deribit 1JAN27 (per Kalshi contract):")
    for p in priced:
        q = positions.get(p.inst.ticker)
        if q and p.inst.kind == "range":
            legs = static_replication_legs(p, calls, side="sell" if q > 0 else "buy")
            if legs:
                for l in legs["legs"]:
                    print(f"  {p.inst.ticker:34s} {l['action']:4s} {abs(l['qty_per_contract'])*abs(q):8.3f} x C{int(l['strike'])}  @ ${_fmt(l['px_usd'],8,2)}")


def cmd_quotes(a):
    as_of, surf, insts, calls = _load(a.snapshot, a.asset)
    priced = _priced(a, surf, insts, calls)
    inv = json.load(open(a.positions)) if a.positions else {}
    print(f"{'ticker':34s} {'fair':>6s} {'bid':>6s} {'ask':>6s} {'half':>6s} {'unc':>6s} {'mkt_bid':>7s} {'mkt_ask':>7s}")
    for p in priced:
        if p.inst.venue != "kalshi" or (p.fair < a.min_mid and (p.inst.mid or 0) < a.min_mid):
            continue
        K = p.inst.lo or p.inst.hi or p.inst.barrier
        bi, ai = surf.bid_ask_iv(K, p.T)
        ba = (ai - bi) if (bi is not None and ai is not None) else None
        q = make_quote(p, tick=0.001 if p.inst.kind == "range" else 0.01, min_edge=a.min_edge, iv_bid_ask=ba,
                       inventory=inv.get(p.inst.ticker, 0.0), inventory_limit=a.inventory_limit)
        print(f"{q.ticker:34s} {q.fair:6.3f} {q.bid:6.3f} {q.ask:6.3f} {q.half_spread:6.3f} {q.uncertainty:6.3f} {_fmt(p.inst.bid,7,3)} {_fmt(p.inst.ask,7,3)}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("report", cmd_report), ("hedge", cmd_hedge), ("quotes", cmd_quotes)):
        s = sub.add_parser(name)
        s.add_argument("--asset", default="BTC", choices=["BTC", "ETH"])
        s.add_argument("--snapshot", default=None)
        s.add_argument("--live", action="store_true")
        s.add_argument("--positions", default=None)
        s.add_argument("--min-mid", type=float, default=0.0)
        s.add_argument("--min-edge", type=float, default=0.005)
        s.add_argument("--inventory-limit", type=float, default=5000.0)
        s.add_argument("--poly-fee-rate", type=float, default=0.01, help="Polymarket taker fee rate; docs: 0.01 for crypto markets other than 5/15-minute up-down")
        s.add_argument("--json-out", default=None)
        s.add_argument("--no-mc", action="store_true", help="skip the local-vol Monte Carlo (touch fair falls back to closed form)")
        s.add_argument("--mc-paths", type=int, default=40000)
        s.set_defaults(fn=fn)
    a = ap.parse_args(argv)
    if a.live:
        folder = a.snapshot or f"snapshots/{dt.datetime.now(UTC):%Y-%m-%dT%H%M}Z"
        print("snapshot:", snapshot(folder))
        a.snapshot = folder
    if not a.snapshot:
        ap.error("--snapshot or --live required")
    a.fn(a)


if __name__ == "__main__":
    main()
