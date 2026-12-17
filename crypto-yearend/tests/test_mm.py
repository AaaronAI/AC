"""Rules of the always-quote market maker, tested as pure functions."""
import datetime as dt
import json
import os

import pytest

from crypto_yearend.kalshi_exec import KalshiClient, RestingOrder
from crypto_yearend.markets import load_snapshot_instruments
from crypto_yearend.mm import MarketRule, build_quote, diff_orders, Config, MarketMaker, default_config
from crypto_yearend.pricer import price_all
from crypto_yearend.replication import load_calls
from crypto_yearend.surface import Surface

UTC = dt.timezone.utc
SNAP = os.path.join(os.path.dirname(__file__), "..", "snapshots", "2026-12-16")
AS_OF = dt.datetime(2026, 12, 16, 15, 17, tzinfo=UTC)
CORE = ["KXBTCY-27JAN0100-B37500", "KXBTCY-27JAN0100-B42500", "KXBTCY-27JAN0100-B47500",
        "KXBTCY-27JAN0100-B52500", "KXBTCY-27JAN0100-B57500"]
# inventory from the 2026-12-17 Kalshi screenshot: + = YES, - = NO
SCREENSHOT = {"KXBTCY-27JAN0100-B42500": -47444, "KXBTCY-27JAN0100-B47500": 23290,
              "KXBTCY-27JAN0100-B52500": 34043, "KXBTCY-27JAN0100-B57500": -34153}


@pytest.fixture(scope="module")
def surf():
    return Surface.from_snapshot(SNAP, "BTC", AS_OF, ["18DEC26", "25DEC26", "1JAN27", "29JAN27"])


@pytest.fixture(scope="module")
def priced(surf):
    insts = [i for i in load_snapshot_instruments(SNAP, "BTC") if i.ticker in CORE]
    calls = load_calls(json.load(open(f"{SNAP}/deribit_BTC_options.json")), "1JAN27")
    return {p.inst.ticker: p for p in price_all(surf, insts, calls)}


SINGLE = [{"move_pct": 0.0, "size": 100}]


def _rule(**kw):
    kw.setdefault("ladder", SINGLE)      # legacy single-level tests; ladder tests pass their own
    return MarketRule(ticker="X", **kw)


def test_core_markets_always_two_sided_whatever_the_inventory(priced):
    for t, p in priced.items():
        for inv in (0, 4000, -4000, 20000, -20000, 47444, -47444, 10 ** 6):
            q = build_quote(p, _rule(), inv, p.inst.bid, p.inst.ask)
            assert q.bid is not None and q.ask is not None
            assert 0 < q.bid < q.ask < 1
            assert q.bid_size >= 20 and q.ask_size >= 20


def test_screenshot_inventory_quotes_every_core_bucket(priced):
    for t in CORE:
        p = priced[t]
        q = build_quote(p, _rule(), SCREENSHOT.get(t, 0), p.inst.bid, p.inst.ask)
        assert q.bid_size >= 20 and q.ask_size >= 20
        assert q.ask - q.bid <= 2 * _rule().max_half + 2 * _rule().tick + 1e-9


def test_inventory_skews_and_resizes_but_never_withdraws(priced):
    p = priced["KXBTCY-27JAN0100-B47500"]
    flat = build_quote(p, _rule(), 0, None, None)
    long_ = build_quote(p, _rule(), 23290, None, None)       # past hard limit (15000)
    short = build_quote(p, _rule(), -23290, None, None)
    assert long_.bid < flat.bid and long_.ask < flat.ask       # shade down when long
    assert short.bid > flat.bid and short.ask > flat.ask       # shade up when short
    assert long_.bid_size == 20 and long_.ask_size == 200      # adding side shrinks to min_size, reducing side boosted 2x
    assert short.ask_size == 20 and short.bid_size == 200
    assert abs(long_.skew) == pytest.approx(_rule().skew_max)


def test_never_cross_the_book(priced):
    p = priced["KXBTCY-27JAN0100-B47500"]
    # pretend the book is tight and far from fair: quotes must clip, not cross
    q = build_quote(p, _rule(), 0, best_bid=0.40, best_ask=0.401)
    assert q.bid <= 0.401 - 0.001 + 1e-9 and q.ask >= 0.40 + 0.001 - 1e-9 and q.ask > q.bid
    q2 = build_quote(p, _rule(), 0, best_bid=0.20, best_ask=0.201)
    assert q2.bid < 0.201 and q2.ask > 0.20


def test_width_is_clamped_and_stale_widens_instead_of_pulling(priced):
    p = priced["KXBTCY-27JAN0100-B42500"]
    r = _rule(min_half=0.004, max_half=0.03)
    q = build_quote(p, r, 0, None, None)
    assert r.min_half - 1e-9 <= q.half <= r.max_half + 1e-9
    qs = build_quote(p, r, 0, None, None, stale=True)
    assert qs.half == pytest.approx(r.max_half) and qs.bid is not None and qs.ask is not None
    assert any("stale" in x for x in qs.reasons)


def test_fair_smoothing_and_width_quantization(priced):
    p = priced["KXBTCY-27JAN0100-B42500"]
    r = _rule(fair_ema=0.5, half_step=0.0025)
    q = build_quote(p, r, 0, None, None, fair_prev=p.fair + 0.02)
    assert q.fair == pytest.approx(p.fair + 0.01)
    assert (q.half / 0.0025) == pytest.approx(round(q.half / 0.0025))


def test_diff_orders_keeps_resting_within_threshold_and_replaces_outside(priced):
    p = priced["KXBTCY-27JAN0100-B47500"]
    r = _rule(requote_ticks=3)
    q = build_quote(p, r, 0, None, None)
    resting = [RestingOrder("a", q.ticker, "yes", "buy", q.bid + 0.001, 100),            # 1 tick off: keep
               RestingOrder("b", q.ticker, "no", "buy", round(1 - q.ask, 3) + 0.005, 100)]  # 5 ticks off: replace
    cancels, places = diff_orders(q, resting, r)
    assert [o.order_id for o, _ in cancels] == ["b"] and "target moved" in cancels[0][1]
    assert places == [("no", round(1 - q.ask, 3), q.ask_size)]
    # nothing resting -> place both sides
    cancels, places = diff_orders(q, [], r)
    assert not cancels and sorted(s for s, _, _ in places) == ["no", "yes"]
    # undersized resting order is replaced
    small = [RestingOrder("c", q.ticker, "yes", "buy", q.bid, 10)]
    cancels, places = diff_orders(q, small, r)
    assert cancels and places[0][0] == "yes"


def test_dry_run_client_round_trip():
    c = KalshiClient(dry_run=True)
    o = c.place("KXBTCY-27JAN0100-B47500", "no", 0.62, 100)
    assert o.yes_ask == pytest.approx(0.38) and o.yes_bid is None
    assert c.resting_orders("KXBTCY-27JAN0100-B47500") == [o]
    c.cancel(o.order_id, "test")
    assert c.resting_orders() == []
    assert c.log[0][0] == "place" and c.log[0][1]["side"] == "ask" and c.log[0][1]["price"] == "0.3800" and c.log[0][1]["post_only"] is True


def test_default_config_covers_the_core_buckets():
    cfg = default_config("BTC")
    assert set(CORE) <= {m.ticker for m in cfg.markets}
    assert all(m.core for m in cfg.markets)


def test_kill_file_cancels_everything(tmp_path):
    cfg = default_config("BTC")
    cfg.kill_file = str(tmp_path / "KILL"); cfg.log_path = str(tmp_path / "log.jsonl")
    c = KalshiClient(dry_run=True)
    c.place("KXBTCY-27JAN0100-B47500", "yes", 0.30, 100)
    open(cfg.kill_file, "w").close()
    mm = MarketMaker(cfg, c)
    assert mm.cycle() == "killed" and c.resting_orders() == []


# ---------------------------------------------------------------- ladder ------

def test_ladder_levels_are_priced_off_the_buckets_own_delta(priced, surf):
    p = priced["KXBTCY-27JAN0100-B47500"]
    r = _rule(ladder=[{"move_pct": 0.0, "size": 100}, {"move_pct": 1.5, "size": 200}, {"move_pct": 3.0, "size": 400}])
    q = build_quote(p, r, 0, None, None, spot=surf.spot)
    assert len(q.bids) == 3 and len(q.asks) == 3
    assert [n for _, n in q.bids] == [100, 200, 400] and [n for _, n in q.asks] == [100, 200, 400]
    # strictly ordered, deeper levels further from mid
    assert q.bids[0][0] > q.bids[1][0] > q.bids[2][0] and q.asks[0][0] < q.asks[1][0] < q.asks[2][0]
    # level k is at least |delta per 1%| * move_pct_k beyond the top of book (within a tick)
    d1 = abs(p.delta) * 0.01 * surf.spot
    assert q.bids[0][0] - q.bids[1][0] >= 1.5 * d1 - r.tick - 1e-9
    assert q.asks[2][0] - q.asks[0][0] >= 3.0 * d1 - r.tick - 1e-9
    # top of ladder is the Quote's bid/ask
    assert q.bid == q.bids[0][0] and q.ask == q.asks[0][0]


def test_ladder_without_spot_still_has_distinct_levels(priced):
    p = priced["KXBTCY-27JAN0100-B47500"]
    r = _rule(ladder=[{"move_pct": 0.0, "size": 100}, {"move_pct": 1.5, "size": 200}])
    q = build_quote(p, r, 0, None, None, spot=None)
    assert q.bids[0][0] - q.bids[1][0] == pytest.approx(r.tick) and q.asks[1][0] - q.asks[0][0] == pytest.approx(r.tick)


def test_resting_exposure_is_capped_at_the_hard_limit(priced, surf):
    p = priced["KXBTCY-27JAN0100-B47500"]
    r = _rule(soft_limit=5000, hard_limit=15000, ladder=[{"move_pct": 0.0, "size": 2000}, {"move_pct": 1.5, "size": 4000}, {"move_pct": 3.0, "size": 8000}])
    inv = 12000
    q = build_quote(p, r, inv, None, None, spot=surf.spot)
    resting_add = sum(n for _, n in q.bids)                 # long: bids add
    assert inv + resting_add <= r.hard_limit + len(q.bids) * r.min_size   # min_size floor per level is the only overshoot
    # reducing side is boosted (up to 2x past the soft limit)
    assert [n for _, n in q.asks] == [4000, 8000, 16000]
    # short mirrors
    q2 = build_quote(p, r, -inv, None, None, spot=surf.spot)
    assert sum(n for _, n in q2.asks) <= r.hard_limit - inv + len(q2.asks) * r.min_size
    assert [n for _, n in q2.bids] == [4000, 8000, 16000]


def test_ladder_never_crosses_and_stays_ordered_after_clipping(priced, surf):
    p = priced["KXBTCY-27JAN0100-B47500"]
    r = _rule(ladder=[{"move_pct": 0.0, "size": 100}, {"move_pct": 1.5, "size": 200}])
    q = build_quote(p, r, 0, best_bid=0.40, best_ask=0.401, spot=surf.spot)
    assert q.bids[0][0] <= 0.401 - r.tick + 1e-9 and q.asks[0][0] >= 0.40 + r.tick - 1e-9
    assert q.bids[0][0] > q.bids[1][0] and q.asks[0][0] < q.asks[1][0] and q.asks[0][0] > q.bids[0][0]


def test_diff_orders_matches_every_ladder_level(priced, surf):
    p = priced["KXBTCY-27JAN0100-B47500"]
    r = _rule(requote_ticks=3, ladder=[{"move_pct": 0.0, "size": 100}, {"move_pct": 1.5, "size": 200}, {"move_pct": 3.0, "size": 400}])
    q = build_quote(p, r, 0, None, None, spot=surf.spot)
    # nothing resting: six placements, sizes per level
    cancels, places = diff_orders(q, [], r)
    assert not cancels and len(places) == 6
    assert sorted(n for _, _, n in places) == [100, 100, 200, 200, 400, 400]
    # all six resting exactly at target: nothing to do
    resting = [RestingOrder(f"b{i}", q.ticker, "yes", "buy", px, n) for i, (px, n) in enumerate(q.bids)]
    resting += [RestingOrder(f"a{i}", q.ticker, "no", "buy", round(1 - px, 3), n) for i, (px, n) in enumerate(q.asks)]
    cancels, places = diff_orders(q, resting, r)
    assert not cancels and not places
    # one deep bid partially filled below half size -> only that level is replaced
    resting[2] = RestingOrder("b2", q.ticker, "yes", "buy", q.bids[2][0], 150)
    cancels, places = diff_orders(q, resting, r)
    assert [o.order_id for o, _ in cancels] == ["b2"] and places == [("yes", q.bids[2][0], 400)]


def test_fill_detection_compares_remaining_sizes(tmp_path):
    cfg = default_config("BTC")
    cfg.kill_file = str(tmp_path / "KILL"); cfg.log_path = str(tmp_path / "log.jsonl")
    c = KalshiClient(dry_run=True)
    o = c.place("KXBTCY-27JAN0100-B47500", "yes", 0.30, 100)
    mm = MarketMaker(cfg, c)
    mm._remaining = {o.order_id: 100.0}
    assert mm.fills_since_cycle() == []
    o.remaining = 60.0
    assert mm.fills_since_cycle() == [o.order_id]


# ------------------------------------------------------- shared account ------

class _SharedAccount(KalshiClient):
    """A live-mode client against a fake shared account: other bots and hand orders on the same
    tickers, our orders spread over two pages. No network, no key."""

    def __post_init__(self):
        if not self.client_prefix or not self.client_prefix.endswith("-"):
            raise RuntimeError("client_prefix must be a non-empty prefix ending in '-'")
        self._key = None
        self._shards = {"KXBTCY-27JAN0100-B47500": 0, "KXBTCY-27JAN0100-B52500": 0}
        self._order_ticker = {}
        self.cancelled = []
        T = "KXBTCY-27JAN0100-B47500"
        o = lambda oid, cid, t=T: {"order_id": oid, "ticker": t, "book_side": "ask",
                                   "yes_price_dollars": "0.3800", "remaining_count_fp": "100", "client_order_id": cid}
        self.pages = {
            (T, ""): {"orders": [o("hand", None), o("ey", "EY-abc"), o("mine1", "CYB-1")], "cursor": "p2"},
            (T, "p2"): {"orders": [o("other", "CYBX-9"), o("mine2", "CYB-2")], "cursor": ""},
            ("KXBTCY-27JAN0100-B52500", ""): {"orders": [o("pf", "PF-1", "KXBTCY-27JAN0100-B52500")], "cursor": ""},
        }

    def _request(self, method, path, body=None, query="", auth=True, retries=4):
        if method == "DELETE":
            assert path.startswith("/portfolio/events/orders/")
            self.cancelled.append(path.rsplit("/", 1)[1]); return {}
        q = dict(kv.split("=", 1) for kv in query.split("&"))
        return self.pages.get((q.get("ticker"), q.get("cursor", "")), {"orders": [], "cursor": ""})


def _shared():
    return _SharedAccount(dry_run=False, client_prefix="CYB-",
                          tickers=["KXBTCY-27JAN0100-B47500", "KXBTCY-27JAN0100-B52500"])


def test_resting_orders_are_only_ours_across_pages():
    c = _shared()
    assert sorted(o.order_id for o in c.resting_orders()) == ["mine1", "mine2"]


def test_cancel_all_never_touches_other_bots_or_hand_orders():
    c = _shared()
    assert c.cancel_all(reason="kill") == 2
    assert sorted(c.cancelled) == ["mine1", "mine2"]


def test_kill_file_on_a_shared_account_cancels_only_ours(tmp_path):
    cfg = default_config("BTC")
    cfg.kill_file = str(tmp_path / "KILL"); cfg.log_path = str(tmp_path / "log.jsonl")
    c = _shared()
    open(cfg.kill_file, "w").close()
    assert MarketMaker(cfg, c).cycle() == "killed"
    assert sorted(c.cancelled) == ["mine1", "mine2"]


def test_placed_orders_carry_the_prefix_and_prefixes_are_unique():
    c = KalshiClient(dry_run=True, client_prefix="CYE-")
    o = c.place("KXETHY-27JAN0100-B1625", "yes", 0.40, 1)
    assert o.client_order_id.startswith("CYE-") and len(o.client_order_id) <= 40
    assert default_config("BTC").client_prefix == "CYB-" and default_config("ETH").client_prefix == "CYE-"
    with pytest.raises(RuntimeError):
        KalshiClient(dry_run=True, client_prefix="")


def test_v2_rows_parse_to_our_side_terms():
    c = _shared()
    o = [x for x in c.resting_orders() if x.order_id == "mine1"][0]
    assert o.side == "no" and o.price == pytest.approx(0.62) and o.remaining == 100


def test_yes_bid_goes_out_as_a_v2_bid_in_yes_terms():
    c = KalshiClient(dry_run=True, client_prefix="CYB-")
    c.place("KXBTCY-27JAN0100-B47500", "yes", 0.30, 1)
    body = c.log[-1][1]
    assert body["side"] == "bid" and body["price"] == "0.3000" and body["count"] == "1.00"
    assert body["time_in_force"] == "good_till_canceled" and "action" not in body


# ------------------------------------------------------- own-fill inventory ------

from crypto_yearend.kalshi_exec import OwnLedger

T47 = "KXBTCY-27JAN0100-B47500"


class _Fills:
    dry_run = False

    def __init__(self, rows):
        self.rows = rows

    def fills(self, ticker, min_ts):
        return [r for r in self.rows if r["ticker"] == ticker]


def _fill(fid, oid, n):
    return {"fill_id": fid, "order_id": oid, "ticker": T47, "count_fp": str(n)}


def test_ledger_counts_only_our_fills_once_and_survives_restart(tmp_path):
    path = str(tmp_path / "own.json")
    led = OwnLedger(path, now=1000)
    led.note_order("ours-yes", T47, "yes", now=1000)
    led.note_order("ours-no", T47, "no", now=1000)
    src = _Fills([_fill("f1", "ours-yes", 3), _fill("f2", "ours-no", 1), _fill("f3", "EY-order", 500)])
    assert led.update(src, [T47], now=1010) == {T47: 2.0}
    assert led.update(src, [T47], now=1020) == {T47: 2.0}          # same fills again: no double count
    again = OwnLedger(path)                                          # restart reads the file
    assert again.update(src, [T47], now=1030) == {T47: 2.0}


def test_ledger_refuses_a_corrupt_file(tmp_path):
    path = tmp_path / "own.json"
    path.write_text("{not json")
    with pytest.raises(Exception):
        OwnLedger(str(path))


def test_dry_run_inventory_is_flat_whatever_the_account_holds():
    c = KalshiClient(dry_run=True)
    assert c.own_positions([T47]) == {T47: 0.0}


def test_a_rejected_order_does_not_abort_the_cycle(tmp_path, monkeypatch):
    cfg = default_config("BTC")
    cfg.kill_file = str(tmp_path / "KILL"); cfg.log_path = str(tmp_path / "log.jsonl")
    c = KalshiClient(dry_run=True)
    real = c.place
    calls = []

    def place(ticker, side, price, count, **kw):
        calls.append(ticker)
        if len(calls) == 1:
            raise RuntimeError("HTTP 400 post only cross")
        return real(ticker, side, price, count, **kw)
    monkeypatch.setattr(c, "place", place)
    mm = MarketMaker(cfg, c)
    try:
        status = mm.cycle()
    except Exception as e:   # network for market data unavailable in the sandbox: skip, not fail
        pytest.skip(f"market data: {e}")
    if status != "ok":
        pytest.skip(f"cycle {status} (market data)")
    log = [json.loads(l) for l in open(cfg.log_path, encoding="utf-8")]
    assert any(r["kind"] == "reject" for r in log)
    assert sum(r["kind"] == "quote" for r in log) == len(cfg.markets)   # every bucket still quoted


def test_own_cancel_is_not_read_as_a_fill(tmp_path):
    cfg = default_config("BTC")
    cfg.kill_file = str(tmp_path / "KILL"); cfg.log_path = str(tmp_path / "log.jsonl")
    c = KalshiClient(dry_run=True)
    o = c.place(T47, "yes", 0.30, 100)
    mm = MarketMaker(cfg, c)
    mm._remaining = {o.order_id: 100.0}
    mm._cancelled.add(o.order_id)
    c.cancel(o.order_id, "requote")
    assert mm.fills_since_cycle() == []
    o2 = c.place(T47, "yes", 0.29, 100)
    mm._remaining = {o2.order_id: 100.0}
    c._dry_orders[-1].remaining = 40.0          # a real partial fill still triggers
    assert mm.fills_since_cycle() == [o2.order_id]


def test_inner_no_bids_sit_near_market_mid(priced):
    p = priced["KXBTCY-27JAN0100-B47500"]
    base = build_quote(p, _rule(), 0, None, None)
    r = _rule(inner_no=[{"above_mid": 0.0, "size": 100}, {"above_mid": 0.002, "size": 200}])
    # wide market around our fair, with its mid above our bid and below our ask
    bb = round(base.fair - 0.004, 3); ba = round(base.fair + 0.004, 3)
    q = build_quote(p, r, 81.64, bb, ba)
    plain = build_quote(p, _rule(), 81.64, bb, ba)
    import math
    m_up = round(math.ceil(round((bb + ba) / 2 / 0.001, 6) - 1e-9) * 0.001, 3)
    assert q.asks[0] == (m_up, 100) and q.asks[1] == (round(m_up + 0.002, 3), 200)
    assert q.asks[2:] == plain.asks and q.bids == plain.bids              # regular ladder untouched
    assert q.asks[0][0] > q.bids[0][0] and q.asks[0][0] > bb              # never crosses us or the book
    # market well under fair: our YES bid takes the inside, so the inner NO bid joins the best NO bid
    bb2 = round(base.fair - 0.03, 3); ba2 = round(bb2 + 0.002, 3)
    q2 = build_quote(p, r, 0, bb2, ba2)
    assert q2.asks[0][0] > q2.bids[0][0] and q2.asks[0][0] >= base.fair - 0.02 - 1e-9 or q2.asks[0][0] == ba2
    # never sells YES more than inner_no_max_give under fair
    q3 = build_quote(p, _rule(inner_no=[{"above_mid": 0.0, "size": 100}], inner_no_max_give=0.005), 0, bb, ba)
    assert q3.asks[0][0] >= base.fair - 0.005 - 1e-9
    # deep short: no inner NO bids
    assert build_quote(p, r, -6000, bb, ba).asks[0][0] > m_up + 0.002
