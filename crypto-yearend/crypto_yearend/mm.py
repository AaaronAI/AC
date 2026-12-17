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
8. LADDER: each side is a ladder of levels. Level k sits at
   half + |delta_1pct| * move_pct_k from the (skewed) mid, so a sweep that is
   triggered by a spot move of move_pct_k pays at least the markout that move
   causes. Sizes grow with depth. Resting size on the adding side is capped so
   inventory + resting never exceeds hard_limit (resting orders are exposure).
   The reducing side's deep levels are enlarged up to 2x when inventory is
   past the soft limit, so sweeps that flatten you are welcomed.
9. SPOT TRIGGER: between cycles the Deribit index is polled every
   fast_poll_s; a move beyond spot_trigger_pct from the last cycle's reference
   runs a full cycle immediately. Resting orders are polled every fill_poll_s
   and any decrease in remaining size (a fill) also runs a cycle at once, so
   skew follows fills instead of the clock.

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

from .kalshi_exec import KalshiClient, OwnLedger, RestingOrder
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
    # ladder: level k at mid +/- (half + |delta per 1% spot| * move_pct_k), size_k contracts
    ladder: list = field(default_factory=lambda: [{"move_pct": 0.0, "size": 100},
                                                  {"move_pct": 1.5, "size": 200},
                                                  {"move_pct": 3.0, "size": 400}])
    reduce_boost_max: float = 1.0   # extra multiple on reducing-side sizes at/after the soft limit (1.0 = up to 2x)
    # inner NO bids: extra rungs pegged to the market mid rather than our fair, to hedge a YES long.
    # Each is {"above_mid": dollars, "size": n}: a NO bid at 1 - (market mid + above_mid), rounded up to a tick,
    # never crossing the book and never selling YES more than inner_no_max_give below our fair.
    inner_no: list = field(default_factory=list)
    inner_no_max_give: float = 0.02


@dataclass
class Config:
    asset: str = "BTC"
    series: str = "KXBTCY"
    expiries: list = field(default_factory=lambda: ["18DEC26", "25DEC26", "1JAN27", "29JAN27"])
    cycle_s: float = 15.0
    fast_poll_s: float = 1.0       # Deribit index poll between cycles
    fill_poll_s: float = 3.0       # resting-order poll between cycles (live only)
    spot_trigger_pct: float = 0.5  # % move from the cycle reference that forces an immediate cycle
    soft_stale_s: float = 60.0
    hard_stale_s: float = 180.0
    kill_file: str = "KILL"
    log_path: str = "mm_log.jsonl"
    ledger_path: str = ""          # own orders + own-fill inventory (default own_<prefix>.json)
    client_prefix: str = ""        # client_order_id prefix; only orders carrying it are ever touched (default: CYB- / CYE- by asset)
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
    bid: float | None            # top-of-ladder bid
    ask: float | None            # top-of-ladder ask
    bid_size: int
    ask_size: int
    half: float
    skew: float
    reasons: list = field(default_factory=list)
    bids: list = field(default_factory=list)   # [(price, size)] from best to deepest
    asks: list = field(default_factory=list)


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def build_quote(p: Priced, rule: MarketRule, inventory: float, best_bid: float | None, best_ask: float | None,
                stale: bool = False, fair_prev: float | None = None, spot: float | None = None) -> Quote:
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

    # --- ladder ------------------------------------------------------------
    d1 = abs(p.delta) * 0.01 * spot if spot else 0.0           # dollars of price per 1% spot move
    levels = rule.ladder or [{"move_pct": 0.0, "size": rule.size}]
    inv_abs = abs(inventory)
    # adding-side scale: 1 at/below soft limit, down to min_size/size at hard limit
    if inv_abs <= rule.soft_limit:
        add_scale = 1.0
    else:
        f = clamp((rule.hard_limit - inv_abs) / max(1.0, rule.hard_limit - rule.soft_limit), 0.0, 1.0)
        add_scale = f + (1 - f) * (rule.min_size / max(1, rule.size))
        reasons.append(("long" if inventory > 0 else "short") + (" past hard limit: adding side at min_size" if inv_abs > rule.hard_limit else " past soft limit: adding side shrinking"))
    red_scale = 1.0 + rule.reduce_boost_max * clamp(inv_abs / rule.soft_limit, 0.0, 1.0) if rule.soft_limit > 0 else 1.0
    room = max(0.0, rule.hard_limit - inv_abs)                 # adding-side resting cap: inventory + resting <= hard

    t = rule.tick
    bids, asks = [], []
    used_add = 0.0
    for lv in levels:
        off = half + d1 * float(lv.get("move_pct", 0.0))
        sz = int(lv.get("size", rule.size))
        b = math.floor((mid - off) / t + 1e-9) * t
        a = math.ceil((mid + off) / t - 1e-9) * t
        if inventory > 0:      # buying adds, selling reduces
            bs, as_ = sz * add_scale, sz * red_scale
        elif inventory < 0:
            bs, as_ = sz * red_scale, sz * add_scale
        else:
            bs = as_ = sz
        # cap the adding side so inventory + resting never exceeds the hard limit
        if inventory > 0:
            bs = min(bs, max(rule.min_size, room - used_add)); used_add += bs
        elif inventory < 0:
            as_ = min(as_, max(rule.min_size, room - used_add)); used_add += as_
        bids.append([b, max(rule.min_size, int(round(bs)))])
        asks.append([a, max(rule.min_size, int(round(as_)))])

    # inner NO bids near the market mid (YES asks in this code's terms)
    if rule.inner_no and not stale and best_bid is not None and best_ask is not None and inventory > -rule.soft_limit:
        m = 0.5 * (best_bid + best_ask)
        floor = math.ceil(round((fair - rule.inner_no_max_give) / t, 6) - 1e-9) * t
        inner = []
        for lv in rule.inner_no:
            a = math.ceil(round((m + float(lv.get("above_mid", 0.0))) / t, 6) - 1e-9) * t
            a = max(a, best_bid + t, floor)
            if a < asks[0][0] - 1e-9:
                inner.append([round(a, 3), int(lv.get("size", rule.size))])
        if inner:
            asks = sorted(inner + asks, key=lambda x: x[0])
            reasons.append(f"inner NO bids near mid {[(round(1 - a, 3), n) for a, n in inner]}")

    # never cross the book: clip the whole ladder, keep levels strictly ordered
    if best_ask is not None and bids and bids[0][0] >= best_ask - 1e-12:
        shift = bids[0][0] - (best_ask - t); bids = [[round(b - shift, 3), n] for b, n in bids]
        reasons.append("bid ladder clipped below best ask")
    if best_bid is not None and asks and asks[0][0] <= best_bid + 1e-12:
        shift = (best_bid + t) - asks[0][0]; asks = [[round(a + shift, 3), n] for a, n in asks]
        reasons.append("ask ladder clipped above best bid")
    bids = [[round(clamp(b, t, 1 - 2 * t), 3), n] for b, n in bids]
    asks = [[round(clamp(a, 2 * t, 1 - t), 3), n] for a, n in asks]
    if asks[0][0] <= bids[0][0]:
        asks = [[round(a + (bids[0][0] + t - asks[0][0]), 3), n] for a, n in asks]
        reasons.append("ask forced one tick above bid")
    # de-duplicate levels that collapsed onto the same tick
    def dedupe(ls, sign):
        """Keep levels strictly ordered: a level that is not deeper than the previous one is pushed one tick further out."""
        out = []
        for px, n in ls:
            if out and sign * (out[-1][0] - px) <= 1e-9:
                px = round(out[-1][0] - sign * t, 3)
            out.append([px, n])
        return [(px, n) for px, n in out]
    bids = dedupe(bids, +1)   # bids descend
    asks = dedupe(asks, -1)   # asks ascend
    return Quote(p.inst.ticker, fair, bids[0][0], asks[0][0], bids[0][1], asks[0][1], half, skew, reasons, bids, asks)


def diff_orders(q: Quote, resting: list[RestingOrder], rule: MarketRule) -> tuple[list[tuple[RestingOrder, str]], list[tuple[str, float, int]]]:
    """Match resting orders to ladder levels; cancel the unmatched, place the missing.

    A resting order keeps a level if its price is within requote_ticks of the
    level and its remaining size is at least half the level's size.
    """
    cancels, places = [], []
    tol = rule.requote_ticks * rule.tick + 1e-9

    def reconcile(orders, levels, side):
        free = list(orders)
        for px_t, sz_t in levels:
            best = None
            for o in free:
                px = o.yes_bid if side == "yes" else o.yes_ask
                if abs(px - px_t) <= tol and o.remaining >= 0.5 * sz_t and (best is None or abs(px - px_t) < abs((best.yes_bid if side == "yes" else best.yes_ask) - px_t)):
                    best = o
            if best is not None:
                free.remove(best)
            else:
                price = px_t if side == "yes" else round(1.0 - px_t, 3)
                places.append((side, price, sz_t))
        for o in free:
            px = o.yes_bid if side == "yes" else o.yes_ask
            cancels.append((o, f"{side} target moved: resting {px:.3f} x {o.remaining:.0f}, ladder {[(p, n) for p, n in levels]}"))

    reconcile([o for o in resting if o.yes_bid is not None], q.bids, "yes")
    reconcile([o for o in resting if o.yes_ask is not None], q.asks, "no")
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
        self.spot_ref: float | None = None
        self._remaining: dict[str, float] = {}
        self._cancelled: set = set()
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

        self.spot_ref = self.surf.spot
        insts = [i for i in insts if i.ticker in self.rules]
        priced = price_all(self.surf, insts, self.calls)
        try:
            positions = self.client.own_positions([i.ticker for i in insts])
            resting_all = self.client.resting_orders()
        except Exception as e:
            n = self.client.cancel_all(reason=f"reconcile failed: {e}")
            self.log("pull", reason=str(e), cancelled=n)
            return "pulled"

        for p in priced:
            rule = self.rules[p.inst.ticker]
            inv = positions.get(p.inst.ticker, 0.0)
            q = build_quote(p, rule, inv, p.inst.bid, p.inst.ask, stale=stale, fair_prev=self.fair_prev.get(p.inst.ticker), spot=self.surf.spot)
            self.fair_prev[p.inst.ticker] = q.fair
            resting = [o for o in resting_all if o.ticker == p.inst.ticker]
            cancels, places = diff_orders(q, resting, rule)
            # One rejected order (post-only cross, a bad price) skips that order only, never the cycle.
            for o, why in cancels:
                try:
                    self._cancelled.add(o.order_id)
                    self.client.cancel(o.order_id, why)
                    self.log("cancel", ticker=o.ticker, order=o.order_id, reason=why)
                except Exception as e:
                    self.log("reject", op="cancel", ticker=o.ticker, order=o.order_id, error=repr(e))
            for side, price, count in places:
                try:
                    o = self.client.place(p.inst.ticker, side, price, count)
                    self.log("place", ticker=p.inst.ticker, side=side, price=price, count=count, order=o.order_id)
                except Exception as e:
                    self.log("reject", op="place", ticker=p.inst.ticker, side=side, price=price, count=count, error=repr(e))
            self.log("quote", ticker=q.ticker, fair=round(q.fair, 4), bid=q.bid, ask=q.ask, bid_size=q.bid_size,
                     ask_size=q.ask_size, half=round(q.half, 4), skew=round(q.skew, 4), inv=inv,
                     mkt_bid=p.inst.bid, mkt_ask=p.inst.ask, bids=q.bids, asks=q.asks, reasons=q.reasons)
        # Kalshi's order list lags a cancel briefly: an order we just cancelled can still read as resting,
        # then vanish on the next read and look like a fill. Never count our own cancels as fills.
        self._remaining = {o.order_id: o.remaining for o in self.client.resting_orders() if o.order_id not in self._cancelled}
        # anything resting on a ticker we no longer quote
        for o in resting_all:
            if o.ticker not in self.rules:
                self._cancelled.add(o.order_id)
                self.client.cancel(o.order_id, "ticker not in config")
                self.log("cancel", ticker=o.ticker, order=o.order_id, reason="ticker not in config")
        return "ok"

    # --- between cycles: spot trigger and fill detection ------------------------
    def spot_now(self) -> float | None:
        from .fetch import _get, DERIBIT
        try:
            return float(_get(f"{DERIBIT}/get_index_price?index_name={self.cfg.asset.lower()}_usd", retries=1)["result"]["index_price"])
        except Exception:
            return None

    def fills_since_cycle(self) -> list[str]:
        try:
            now = {o.order_id: o.remaining for o in self.client.resting_orders()}
        except Exception:
            return []
        filled = [oid for oid, rem in self._remaining.items()
                  if oid not in self._cancelled and now.get(oid, 0.0) < rem - 1e-9]
        if len(self._cancelled) > 5000:
            self._cancelled = set(list(self._cancelled)[-1000:])
        return filled

    def wait_for_trigger(self, budget_s: float) -> str:
        """Sleep up to budget_s, returning early on a spot move or a fill."""
        t_end = time.time() + budget_s
        next_fill = time.time() + self.cfg.fill_poll_s
        while time.time() < t_end:
            time.sleep(min(self.cfg.fast_poll_s, max(0.0, t_end - time.time())))
            s = self.spot_now()
            if s and self.spot_ref:
                mv = abs(math.log(s / self.spot_ref)) * 100
                if mv >= self.cfg.spot_trigger_pct:
                    self.log("trigger", kind_="spot", move_pct=round(mv, 3), spot=s, ref=self.spot_ref)
                    return "spot"
            if not self.client.dry_run and time.time() >= next_fill:
                next_fill = time.time() + self.cfg.fill_poll_s
                f = self.fills_since_cycle()
                if f:
                    self.log("trigger", kind_="fill", orders=f)
                    return "fill"
        return "clock"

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
            if cycles is None or n < cycles:
                self.wait_for_trigger(max(0.0, self.cfg.cycle_s - (time.time() - t0)))


# Unique per process: the account is shared, and each maker only touches orders with its own prefix.
PREFIX_BY_ASSET = {"BTC": "CYB-", "ETH": "CYE-"}


def default_config(asset: str = "BTC") -> Config:
    core = {"BTC": ["KXBTCY-27JAN0100-B37500", "KXBTCY-27JAN0100-B42500", "KXBTCY-27JAN0100-B47500",
                    "KXBTCY-27JAN0100-B52500", "KXBTCY-27JAN0100-B57500"],
            "ETH": ["KXETHY-27JAN0100-B1125", "KXETHY-27JAN0100-B1375", "KXETHY-27JAN0100-B1625"]}[asset]
    return Config(asset=asset, series="KXBTCY" if asset == "BTC" else "KXETHY",
                  client_prefix=PREFIX_BY_ASSET[asset], markets=[MarketRule(ticker=t) for t in core])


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
    prefix = cfg.client_prefix or PREFIX_BY_ASSET.get(cfg.asset)
    if not prefix:
        raise SystemExit(f"no client_prefix for asset {cfg.asset}: set one in the config")
    client = KalshiClient(dry_run=not a.live, client_prefix=prefix, tickers=[m.ticker for m in cfg.markets])
    if a.live:
        client.ledger = OwnLedger(cfg.ledger_path or f"own_{prefix.rstrip('-').lower()}.json")
    mm = MarketMaker(cfg, client)
    mm.log("start", live=a.live, markets=[m.ticker for m in cfg.markets], cycle_s=cfg.cycle_s, client_prefix=prefix)
    mm.run(a.cycles)


if __name__ == "__main__":
    main()
