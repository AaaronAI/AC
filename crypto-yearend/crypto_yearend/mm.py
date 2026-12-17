"""Always-quote market maker for the Kalshi year-end buckets.

The quoting rules, in the order they are applied each cycle:

1. CORE MARKETS ARE ALWAYS TWO-SIDED while data is healthy. Nothing below
   withdraws a side on a core ticker. Inventory skews and resizes; it never
   pulls. The only things that cancel quotes are stale data past the hard
   limit, a failed reconcile, the kill switch, or a crossed/invalid quote
   that cannot be repaired.
2. FAIR from the pricer (smile-implied CDF). Half spread =
   clamp(fee + model_uncertainty + min_edge, min_half, max_half). The clamp is
   what keeps quotes on screen when the model is unsure: an unsure model
   widens to max_half, it does not go dark.
3. INVENTORY SKEW: shift the mid by -skew_max * clamp(inv / soft_limit, -1, 1).
   Past the soft limit the adding side's size shrinks linearly to min_size at
   the hard limit, and never below min_size. Past the hard limit the adding
   side still quotes min_size at fair +/- max_half.
4. NEVER CROSS: bid <= best_ask - tick, ask >= best_bid + tick. Orders are
   post-only so a race cannot turn a quote into a taker fill.
5. REQUOTE THRESHOLD: replace a resting order only if its price differs from
   the target by >= requote_ticks, or its size is wrong. Otherwise leave it
   and keep queue position / incentive-program time.
6. DATA HEALTH: surface or market data older than soft_stale_s -> widen to
   max_half; older than hard_stale_s -> cancel everything and log why.
7. Every cancel carries a reason and is logged.

Run: python -m crypto_yearend.mm --config mm_config.json [--live]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import time
from dataclasses import dataclass, field, asdict

from .kalshi_exec import KalshiClient, RestingOrder
from .markets import parse_kalshi
from .pricer import price_all, Priced
from .replication import load_calls
from .surface import Surface

UTC = dt.timezone.utc


@dataclass
class MarketRule:
    ticker: str
    core: bool = True            # always two-sided
    size: int = 100              # contracts per side at zero inventory
    min_size: int = 20           # never quote less than this on a core market
    soft_limit: float = 5000     # contracts: skew saturates and adding-side size starts shrinking
    hard_limit: float = 15000    # contracts: adding side at min_size, max width
    skew_max: float = 0.02       # dollars of mid shift at the soft limit
    min_half: float = 0.004      # dollars
    max_half: float = 0.030      # dollars: the cap that keeps an unsure model on screen
    min_edge: float = 0.003
    requote_ticks: int = 3       # replace only if target moved this many ticks
    tick: float = 0.001
    half_step: float = 0.0025    # width is quantized to this grid so mark jitter does not move quotes
    fair_ema: float = 0.5        # weight on the new fair each cycle (1.0 = no smoothing)


@dataclass
class Config:
    asset: str = "BTC"
    series: str = "KXBTCY"
    expiries: list = field(default_factory=lambda: ["18DEC26", "25DEC26", "1JAN27", "29JAN27"])
    cycle_s: float = 15.0
    soft_stale_s: float = 60.0
    hard_stale_s: float = 180.0
    kill_file: str = "KILL"
    log_path: str = "mm_log.jsonl"
    markets: list = field(default_factory=list)   # list[MarketRule]

    @classmethod
    def load(cls, path: str) -> "Config":
        d = json.load(open(path))
        d["markets"] = [MarketRule(**m) for m in d.get("markets", [])]
        return cls(**d)


@dataclass
class Quote:
    ticker: str
    fair: float
    bid: float | None
    ask: float | None
    bid_size: int
    ask_size: int
    half: float
    skew: float
    reasons: list = field(default_factory=list)


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def build_quote(p: Priced, rule: MarketRule, inventory: float, best_bid: float | None, best_ask: float | None,
                stale: bool = False, fair_prev: float | None = None) -> Quote:
    """Pure function: pricer output + rule + inventory + top of book -> target quote.

    `fair_prev` is the previous cycle's smoothed fair; the new fair is an EMA so a
    one-tick wobble in Deribit marks does not cancel and replace the whole book.
    """
    reasons = []
    fair = p.fair if fair_prev is None else (rule.fair_ema * p.fair + (1 - rule.fair_ema) * fair_prev)
    unc = 0.5 * (p.fair_hi - p.fair_lo)
    half = p.fee_taker + unc + rule.min_edge
    if stale:
        half = rule.max_half
        reasons.append("stale data: max width")
    half = clamp(half, rule.min_half, rule.max_half)
    if rule.half_step > 0:
        half = clamp(math.ceil(half / rule.half_step - 1e-9) * rule.half_step, rule.min_half, rule.max_half)
    if abs(half - rule.max_half) < 1e-12 and not stale:
        reasons.append("width capped at max_half")

    x = clamp(inventory / rule.soft_limit, -1.0, 1.0) if rule.soft_limit > 0 else 0.0
    skew = -x * rule.skew_max
    mid = fair + skew

    # sizes: the side that adds to inventory shrinks past the soft limit
    def adding_size(inv_abs):
        if inv_abs <= rule.soft_limit:
            return rule.size
        f = clamp((rule.hard_limit - inv_abs) / max(1.0, rule.hard_limit - rule.soft_limit), 0.0, 1.0)
        return max(rule.min_size, int(round(rule.min_size + f * (rule.size - rule.min_size))))
    bid_size, ask_size = rule.size, rule.size
    if inventory > 0:
        bid_size = adding_size(inventory)       # buying adds to a long
        if inventory > rule.hard_limit:
            reasons.append("long past hard limit: bid at min_size")
    elif inventory < 0:
        ask_size = adding_size(-inventory)      # selling (buying NO) adds to a short
        if -inventory > rule.hard_limit:
            reasons.append("short past hard limit: ask at min_size")

    t = rule.tick
    bid = math.floor((mid - half) / t + 1e-9) * t
    ask = math.ceil((mid + half) / t - 1e-9) * t
    # never cross the book
    if best_ask is not None and bid >= best_ask - 1e-12:
        bid = best_ask - t
        reasons.append("bid clipped below best ask")
    if best_bid is not None and ask <= best_bid + 1e-12:
        ask = best_bid + t
        reasons.append("ask clipped above best bid")
    bid = round(clamp(bid, t, 1 - 2 * t), 3)
    ask = round(clamp(ask, 2 * t, 1 - t), 3)
    if ask <= bid:
        ask = round(bid + t, 3)
        reasons.append("ask forced one tick above bid")
    return Quote(p.inst.ticker, fair, bid, ask, bid_size, ask_size, half, skew, reasons)


def diff_orders(q: Quote, resting: list[RestingOrder], rule: MarketRule) -> tuple[list[tuple[RestingOrder, str]], list[tuple[str, float, int]]]:
    """Decide cancels (order, reason) and places (side, price, count) for one market."""
    cancels, places = [], []
    bids = [o for o in resting if o.yes_bid is not None]
    asks = [o for o in resting if o.yes_ask is not None]
    tol = rule.requote_ticks * rule.tick - 1e-9

    def reconcile(orders, target_px, target_sz, side):
        keep = None
        for o in orders:
            px = o.yes_bid if side == "yes" else o.yes_ask
            if keep is None and target_px is not None and abs(px - target_px) < tol and o.remaining >= 0.5 * target_sz:
                keep = o
            else:
                why = ("target moved" if target_px is not None else "no target") if o is not keep else ""
                if o is not keep:
                    cancels.append((o, f"{side} {why}: resting {px:.3f} x {o.remaining:.0f}, target {target_px} x {target_sz}"))
        if keep is None and target_px is not None:
            price = target_px if side == "yes" else round(1.0 - target_px, 3)
            places.append((side, price, target_sz))

    reconcile(bids, q.bid, q.bid_size, "yes")
    reconcile(asks, q.ask, q.ask_size, "no")
    return cancels, places


class MarketMaker:
    def __init__(self, cfg: Config, client: KalshiClient):
        self.cfg, self.client = cfg, client
        self.rules = {m.ticker: m for m in cfg.markets}
        self.last_surface_ts: float = 0.0
        self.last_markets_ts: float = 0.0
        self.surf: Surface | None = None
        self.calls = None
        self.fair_prev: dict[str, float] = {}
        self._log = open(cfg.log_path, "a")

    def log(self, kind: str, **kw):
        rec = {"ts": dt.datetime.now(UTC).isoformat(timespec="seconds"), "kind": kind, **kw}
        self._log.write(json.dumps(rec, default=str) + "\n"); self._log.flush()
        print(json.dumps(rec, default=str))

    # --- data ----------------------------------------------------------------
    def refresh_surface(self):
        from .fetch import _get, DERIBIT
        c = self.cfg.asset
        opts = _get(f"{DERIBIT}/get_book_summary_by_currency?currency={c}&kind=option")
        futs = _get(f"{DERIBIT}/get_book_summary_by_currency?currency={c}&kind=future")
        idx = _get(f"{DERIBIT}/get_index_price?index_name={c.lower()}_usd")
        now = dt.datetime.now(UTC)
        self.surf = Surface.from_deribit(opts, futs, idx, now, self.cfg.expiries)
        self.calls = load_calls(opts, "1JAN27")
        self.last_surface_ts = time.time()

    def refresh_markets(self) -> list:
        ms = self.client.markets(self.cfg.series)
        self.last_markets_ts = time.time()
        return parse_kalshi({"markets": ms}, self.cfg.asset, 0.0, "range")

    # --- one cycle -------------------------------------------------------------
    def cycle(self):
        if os.path.exists(self.cfg.kill_file):
            n = self.client.cancel_all(reason="kill file present")
            self.log("kill", cancelled=n)
            return "killed"
        errors = []
        try:
            self.refresh_surface()
        except Exception as e:
            errors.append(f"surface: {e}")
        try:
            insts = self.refresh_markets()
        except Exception as e:
            errors.append(f"markets: {e}")
            insts = []
        now = time.time()
        age = max(now - self.last_surface_ts, now - self.last_markets_ts)
        if age > self.cfg.hard_stale_s or self.surf is None or not insts:
            n = self.client.cancel_all(reason=f"data stale {age:.0f}s / errors {errors}")
            self.log("pull", age=age, errors=errors, cancelled=n)
            return "pulled"
        stale = age > self.cfg.soft_stale_s
        if errors:
            self.log("warn", errors=errors, age=age)

        insts = [i for i in insts if i.ticker in self.rules]
        priced = price_all(self.surf, insts, self.calls)
        try:
            positions = self.client.positions([i.ticker for i in insts])
            resting_all = self.client.resting_orders()
        except Exception as e:
            n = self.client.cancel_all(reason=f"reconcile failed: {e}")
            self.log("pull", reason=str(e), cancelled=n)
            return "pulled"

        for p in priced:
            rule = self.rules[p.inst.ticker]
            inv = positions.get(p.inst.ticker, 0.0)
            q = build_quote(p, rule, inv, p.inst.bid, p.inst.ask, stale=stale, fair_prev=self.fair_prev.get(p.inst.ticker))
            self.fair_prev[p.inst.ticker] = q.fair
            resting = [o for o in resting_all if o.ticker == p.inst.ticker]
            cancels, places = diff_orders(q, resting, rule)
            for o, why in cancels:
                self.client.cancel(o.order_id, why)
                self.log("cancel", ticker=o.ticker, order=o.order_id, reason=why)
            for side, price, count in places:
                o = self.client.place(p.inst.ticker, side, price, count)
                self.log("place", ticker=p.inst.ticker, side=side, price=price, count=count, order=o.order_id)
            self.log("quote", ticker=q.ticker, fair=round(q.fair, 4), bid=q.bid, ask=q.ask, bid_size=q.bid_size,
                     ask_size=q.ask_size, half=round(q.half, 4), skew=round(q.skew, 4), inv=inv,
                     mkt_bid=p.inst.bid, mkt_ask=p.inst.ask, reasons=q.reasons)
        # anything resting on a ticker we no longer quote
        for o in resting_all:
            if o.ticker not in self.rules:
                self.client.cancel(o.order_id, "ticker not in config")
                self.log("cancel", ticker=o.ticker, order=o.order_id, reason="ticker not in config")
        return "ok"

    def run(self, cycles: int | None = None):
        n = 0
        while cycles is None or n < cycles:
            t0 = time.time()
            try:
                status = self.cycle()
            except Exception as e:
                self.log("error", error=repr(e))
                status = "error"
            if status == "killed":
                break
            n += 1
            time.sleep(max(0.0, self.cfg.cycle_s - (time.time() - t0)))


def default_config(asset: str = "BTC") -> Config:
    core = {"BTC": ["KXBTCY-27JAN0100-B37500", "KXBTCY-27JAN0100-B42500", "KXBTCY-27JAN0100-B47500",
                    "KXBTCY-27JAN0100-B52500", "KXBTCY-27JAN0100-B57500"],
            "ETH": ["KXETHY-27JAN0100-B1125", "KXETHY-27JAN0100-B1375", "KXETHY-27JAN0100-B1625"]}[asset]
    return Config(asset=asset, series="KXBTCY" if asset == "BTC" else "KXETHY",
                  markets=[MarketRule(ticker=t) for t in core])


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--asset", default="BTC")
    ap.add_argument("--live", action="store_true", help="send real orders (default dry-run)")
    ap.add_argument("--cycles", type=int, default=None)
    ap.add_argument("--write-default-config", default=None, help="write a default config to this path and exit")
    a = ap.parse_args(argv)
    if a.write_default_config:
        cfg = default_config(a.asset)
        d = asdict(cfg)
        json.dump(d, open(a.write_default_config, "w"), indent=1)
        print("wrote", a.write_default_config)
        return
    cfg = Config.load(a.config) if a.config else default_config(a.asset)
    client = KalshiClient(dry_run=not a.live)
    mm = MarketMaker(cfg, client)
    mm.log("start", live=a.live, markets=[m.ticker for m in cfg.markets], cycle_s=cfg.cycle_s)
    mm.run(a.cycles)


if __name__ == "__main__":
    main()
