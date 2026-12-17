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
def priced():
    surf = Surface.from_snapshot(SNAP, "BTC", AS_OF, ["18DEC26", "25DEC26", "1JAN27", "29JAN27"])
    insts = [i for i in load_snapshot_instruments(SNAP, "BTC") if i.ticker in CORE]
    calls = load_calls(json.load(open(f"{SNAP}/deribit_BTC_options.json")), "1JAN27")
    return {p.inst.ticker: p for p in price_all(surf, insts, calls)}


def _rule(**kw):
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
    assert long_.bid_size == 20 and long_.ask_size == 100      # adding side shrinks to min_size, reducing side full
    assert short.ask_size == 20 and short.bid_size == 100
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
    assert c.log[0][0] == "place" and c.log[0][1]["no_price_dollars"] == "0.6200" and c.log[0][1]["post_only"] is True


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
