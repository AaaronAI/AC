import datetime as dt
import json
import math
import os

import numpy as np
import pytest

from crypto_yearend.bs import call_price, digital_call, digital_put, range_prob, vega, norm_cdf
from crypto_yearend.fees import kalshi_fee, kalshi_fee_per_contract, polymarket_taker_fee_per_share
from crypto_yearend.markets import Instrument, load_snapshot_instruments, parse_kalshi
from crypto_yearend.pricer import price_all, price_instrument
from crypto_yearend.replication import load_calls, digital_bounds, range_bounds
from crypto_yearend.surface import Smile, Surface, parse_deribit_expiry
from crypto_yearend.touch import one_touch_prob, touch_bounds
from crypto_yearend.hedge import build_hedge, portfolio_greeks
from crypto_yearend.quote import make_quote

UTC = dt.timezone.utc
SNAP = os.path.join(os.path.dirname(__file__), "..", "snapshots", "2026-12-16")
AS_OF = dt.datetime(2026, 12, 16, 15, 17, tzinfo=UTC)
SETTLE = dt.datetime(2027, 1, 1, 5, 0, tzinfo=UTC)
T = (SETTLE - AS_OF).total_seconds() / (365 * 86400)


# ---------------------------------------------------------------- Black-Scholes
def test_digital_call_put_parity():
    for K in (30000, 43000, 60000):
        assert abs(digital_call(43000, K, 0.04, 0.8) + digital_put(43000, K, 0.04, 0.8) - 1) < 1e-12


def test_digital_equals_minus_dC_dK_flat_vol():
    F, T_, s = 43000, 0.04, 0.8
    for K in (38000, 43000, 50000):
        h = 1.0
        fd = -(call_price(F, K + h, T_, s) - call_price(F, K - h, T_, s)) / (2 * h)
        assert abs(fd - digital_call(F, K, T_, s)) < 1e-6


def test_digital_with_skew_equals_minus_dC_dK_along_smile():
    """-d/dK C(K, sigma(K)) must equal N(d2) - vega * sigma'(K)."""
    F, T_ = 43000, 0.04
    sig = lambda K: 0.7 + (-2.5e-5) * (K - F)        # linear put skew
    K = 41000
    h = 1.0
    fd = -(call_price(F, K + h, T_, sig(K + h)) - call_price(F, K - h, T_, sig(K - h))) / (2 * h)
    assert abs(fd - digital_call(F, K, T_, sig(K), -2.5e-5)) < 1e-6


def test_put_skew_raises_digital_call():
    assert digital_call(43000, 40000, 0.04, 0.8, -2e-5) > digital_call(43000, 40000, 0.04, 0.8, 0.0)


def test_range_probs_sum_to_one():
    F, T_, s = 43000, 0.04, 0.75
    edges = [None, 20000, 30000, 40000, 45000, 50000, 60000, None]
    tot = sum(range_prob(F, T_, lo, hi, lambda K: s, lambda K: 0.0) for lo, hi in zip(edges, edges[1:]))
    assert abs(tot - 1) < 1e-9


def test_expiry_degenerate():
    assert digital_call(43000, 40000, 0.0, 0.8) == 1.0
    assert digital_call(43000, 50000, 0.0, 0.8) == 0.0


# ---------------------------------------------------------------------- touch
def test_touch_limits_and_monotonicity():
    S = 43000
    assert one_touch_prob(S, S, 0.04, 0.8) == 1.0
    p1 = one_touch_prob(S, 40000, 0.04, 0.8)
    p2 = one_touch_prob(S, 35000, 0.04, 0.8)
    p3 = one_touch_prob(S, 40000, 0.04, 1.0)
    assert 0 < p2 < p1 < 1 and p3 > p1
    # touch probability must exceed the terminal probability of finishing beyond the barrier
    assert p1 > digital_put(S, 40000, 0.04, 0.8)


def test_touch_reflection_principle_zero_drift():
    """With mu=0, P(min <= H) = 2 P(S_T <= H) exactly."""
    S, H, T_, s = 43000, 40000, 0.04, 0.8
    p = one_touch_prob(S, H, T_, s, mu=0.0)
    terminal = norm_cdf(math.log(H / S) / (s * math.sqrt(T_)))
    assert abs(p - 2 * terminal) < 1e-12


def test_touch_up_symmetry():
    S, T_, s = 100.0, 0.04, 0.8
    up = one_touch_prob(S, 110.0, T_, s, mu=0.0)
    dn = one_touch_prob(S, 100.0 / 1.1, T_, s, mu=0.0)
    assert abs(up - dn) < 1e-12


def test_touch_vs_monte_carlo():
    rng = np.random.default_rng(0)
    S, H, T_, s = 43000, 40000, 0.04, 0.8
    n, steps = 40000, 1500
    dtm = T_ / steps
    z = rng.standard_normal((n, steps))
    logp = np.cumsum((-0.5 * s * s) * dtm + s * math.sqrt(dtm) * z, axis=1) + math.log(S)
    mc = float(np.mean(logp.min(axis=1) <= math.log(H)))
    cf = one_touch_prob(S, H, T_, s)
    # discrete monitoring under-counts touches; allow a one-sided tolerance of ~2.5 pts
    assert cf - 0.03 < mc <= cf + 0.01


def test_touch_bounds_shape():
    tb = touch_bounds(43000, 43000, 40000, 0.04, 0.74, 0.82, -2.5e-5)
    assert tb["lo"] <= tb["mid"] <= tb["hi"]
    assert tb["mid"] == tb["barrier"]


# ----------------------------------------------------------------------- fees
def test_kalshi_fee_formula():
    assert kalshi_fee(0.5, 100, multiplier=1.0) == 1.75
    assert kalshi_fee(0.5, 100, multiplier=0.0) == 0.0
    assert kalshi_fee(0.1, 1, multiplier=1.0) == 0.01            # rounds up to the cent
    assert abs(kalshi_fee_per_contract(0.6, 1.0) - 0.07 * 0.24) < 1e-12
    assert kalshi_fee(0.5, 100, 1.0, maker_fraction=0.25) == pytest.approx(0.44, abs=0.005)


def test_polymarket_fee_formula():
    assert abs(polymarket_taker_fee_per_share(0.5, 0.07) - 0.0175) < 1e-12
    assert polymarket_taker_fee_per_share(0.01) < polymarket_taker_fee_per_share(0.5)


# -------------------------------------------------------------------- surface
def _flat_surface(iv=0.75, F=43000.0):
    exp = dt.datetime(2027, 1, 1, 8, tzinfo=UTC)
    Tm = (exp - AS_OF).total_seconds() / (365 * 86400)
    Ks = np.array([30000, 35000, 40000, 43000, 46000, 50000, 60000.0])
    sm = Smile(expiry=exp, T=Tm, F=F, strikes=Ks, ivs=np.full(len(Ks), iv))
    exp2 = dt.datetime(2027, 1, 29, 8, tzinfo=UTC)
    Tm2 = (exp2 - AS_OF).total_seconds() / (365 * 86400)
    sm2 = Smile(expiry=exp2, T=Tm2, F=F, strikes=Ks, ivs=np.full(len(Ks), iv))
    return Surface(as_of=AS_OF, spot=F, smiles=[sm, sm2])


def test_flat_surface_reproduces_flat_vol_everywhere():
    s = _flat_surface()
    for K in (25000, 38000, 43000, 55000, 80000):
        for Tq in (0.02, T, 0.1):
            assert abs(s.iv(K, Tq) - 0.75) < 1e-9
            assert abs(s.dsigma_dK(K, Tq)) < 1e-9


def test_calendar_arbitrage_rejected():
    exp = dt.datetime(2027, 1, 1, 8, tzinfo=UTC); exp2 = dt.datetime(2027, 1, 29, 8, tzinfo=UTC)
    Ks = np.array([40000, 43000, 46000.0])
    a = Smile(exp, (exp - AS_OF).total_seconds() / 31536000, 43000, Ks, np.full(3, 0.9))
    b = Smile(exp2, (exp2 - AS_OF).total_seconds() / 31536000, 43000, Ks, np.full(3, 0.3))
    with pytest.raises(ValueError):
        Surface(as_of=AS_OF, spot=43000, smiles=[a, b])


def test_parse_deribit_expiry():
    e = parse_deribit_expiry("1JAN27")
    assert e == dt.datetime(2027, 1, 1, 8, tzinfo=UTC)


@pytest.fixture(scope="module")
def btc():
    surf = Surface.from_snapshot(SNAP, "BTC", AS_OF, ["25DEC26", "1JAN27", "29JAN27"])
    insts = load_snapshot_instruments(SNAP, "BTC")
    calls = load_calls(json.load(open(f"{SNAP}/deribit_BTC_options.json")), "1JAN27")
    return surf, insts, calls


def test_snapshot_surface_has_put_skew(btc):
    surf, _, _ = btc
    F = surf.forward(T)
    assert surf.iv(0.9 * F, T) > surf.iv(F, T) > surf.iv(1.1 * F, T)


def test_snapshot_implied_cdf_monotone(btc):
    """Raw smile digitals need at most a tiny monotone repair after wing filtering; repaired CDF is monotone."""
    from crypto_yearend.density import ImpliedCDF
    surf, _, _ = btc
    F = surf.forward(T)
    cdf = ImpliedCDF(surf, T, F)
    assert cdf.repair < 0.01, cdf.repair
    assert all(b <= a + 1e-12 for a, b in zip(cdf.D, cdf.D[1:]))
    # repair must not touch the core (0.8F..1.25F)
    core = (cdf.lnK > math.log(0.8 * F)) & (cdf.lnK < math.log(1.25 * F))
    assert np.max(np.abs(cdf.D[core] - cdf.raw[core])) < 1e-9


def test_snapshot_model_matches_deribit_central_differences(btc):
    """Model digitals vs model-free (C(K-d)-C(K+d))/2d from Deribit marks at symmetric 1k strikes."""
    surf, _, calls = btc
    T_d = (dt.datetime(2027, 1, 1, 8, tzinfo=UTC) - AS_OF).total_seconds() / 31536000
    F = surf.forward(T_d)
    by = {c.K: c for c in calls}
    for K in (42000, 43000, 44000, 45000, 46000, 47000, 50000, 51000):
        cd = (by[K - 1000].mark - by[K + 1000].mark) / 2000
        D = digital_call(F, K, T_d, surf.iv(K, T_d), surf.dsigma_dK(K, T_d))
        assert abs(D - cd) < 0.006, (K, D, cd)


def test_snapshot_model_inside_replication_bounds(btc):
    surf, _, calls = btc
    T_d = (dt.datetime(2027, 1, 1, 8, tzinfo=UTC) - AS_OF).total_seconds() / 31536000
    F = surf.forward(T_d)
    for K in (40000, 41000, 43000, 45000, 48000, 52000):
        b = digital_bounds(calls, K)
        D = digital_call(F, K, T_d, surf.iv(K, T_d), surf.dsigma_dK(K, T_d))
        assert b["lo_mid"] - 0.005 <= D <= b["hi_mid"] + 0.005, (K, D, b)


# -------------------------------------------------------------------- markets
def test_parse_kalshi_range_edges():
    payload = {"markets": [
        {"ticker": "KXBTCY-27JAN0100-B42500", "strike_type": "between", "floor_strike": 40000, "cap_strike": 44999.99,
         "close_time": "2027-01-01T05:00:00Z", "yes_bid_dollars": "0.29", "yes_ask_dollars": "0.30"},
        {"ticker": "KXBTCY-27JAN0100-T20000.00", "strike_type": "less", "cap_strike": 20000, "close_time": "2027-01-01T05:00:00Z"},
        {"ticker": "KXBTCY-27JAN0100-T149999.99", "strike_type": "greater", "floor_strike": 149999.99, "close_time": "2027-01-01T05:00:00Z"},
    ]}
    a, b, c = parse_kalshi(payload, "BTC", 0.0, "range")
    assert (a.lo, a.hi) == (40000, 45000.0) and a.mid == pytest.approx(0.295)
    assert (b.lo, b.hi) == (None, 20000)
    assert (c.lo, c.hi) == (pytest.approx(150000.0), None)


def test_snapshot_instruments_load(btc):
    _, insts, _ = btc
    kinds = {i.kind for i in insts}
    assert {"range", "touch_down", "touch_up"} <= kinds
    assert any(i.venue == "polymarket" for i in insts)
    rng = [i for i in insts if i.kind == "range"]
    # buckets tile the line: each hi equals the next lo
    rng.sort(key=lambda i: (i.lo if i.lo is not None else -1))
    for a, b in zip(rng, rng[1:]):
        assert a.hi == pytest.approx(b.lo)


# --------------------------------------------------------------------- pricer
def test_snapshot_bucket_probabilities_sum_to_one(btc):
    surf, insts, calls = btc
    priced = price_all(surf, [i for i in insts if i.venue == "kalshi" and i.kind == "range"], calls)
    assert abs(sum(p.fair for p in priced) - 1) < 1e-6


def test_snapshot_touch_consistency(btc):
    surf, insts, calls = btc
    pr = {p.inst.ticker: p for p in price_all(surf, insts, calls)}
    t40 = pr["KXBTCMINY-27JAN01-40000.00"]; t35 = pr["KXBTCMINY-27JAN01-35000.00"]
    assert t40.fair > t35.fair
    # one-touch >= probability of finishing below the barrier
    below40 = sum(p.fair for p in pr.values() if p.inst.kind == "range" and p.inst.venue == "kalshi" and (p.inst.hi or 1e12) <= 40000)
    assert t40.fair >= below40
    assert t40.delta < 0 and t40.vega > 0


def test_greeks_signs_for_range(btc):
    surf, insts, calls = btc
    pr = {p.inst.ticker: p for p in price_all(surf, insts, calls)}
    atm = pr["KXBTCY-27JAN0100-B42500"]     # 40-45k straddles spot: vega negative, small delta
    up = pr["KXBTCY-27JAN0100-B52500"]      # 50-55k: positive delta
    dn = pr["KXBTCY-27JAN0100-B32500"]      # 30-35k: negative delta
    assert atm.vega < 0 and up.delta > 0 and dn.delta < 0 and abs(atm.delta) < up.delta


def test_already_breached_barrier_prices_at_one():
    surf = _flat_surface()
    inst = Instrument("kalshi", "X", "BTC", "touch_down", barrier=50000, settle=SETTLE, fee_multiplier=1.0)
    p = price_instrument(surf, inst)
    assert p.fair == 1.0 and "breached" in p.notes[0]


# ---------------------------------------------------------------------- hedge
def test_hedge_flattens_delta(btc):
    surf, insts, calls = btc
    priced = price_all(surf, insts, calls)
    pos = {"KXBTCY-27JAN0100-B47500": 10000, "KXBTCMINY-27JAN01-40000.00": -3000}
    d, g, v = portfolio_greeks(priced, pos)
    rep = build_hedge(surf, priced, pos)
    assert rep.hedge_coins == pytest.approx(-d)
    base = [r for r in rep.stress if r["spot_move"] == 0 and r["vol_bump"] == 0][0]
    assert abs(base["pnl"]) < 1e-6
    # hedged book: small moves should be near-flat relative to the unhedged delta P&L
    s5 = [r for r in rep.stress if abs(r["spot_move"] - 0.05) < 1e-9 and r["vol_bump"] == 0][0]
    assert abs(s5["pnl"]) < abs(d * 0.05 * surf.spot)


def test_replication_bounds_bracket_and_tile(btc):
    _, _, calls = btc
    b = range_bounds(calls, 45000, 50000)
    assert b["lo_mid"] < b["hi_mid"]
    # executable covers sit outside the mid bounds: you receive less than lo_mid selling, pay more than hi_mid buying
    assert b["cover_long"] <= b["lo_mid"] + 1e-9
    assert b["cover_short"] >= b["hi_mid"] - 1e-9
    d = digital_bounds(calls, 45000)
    assert d["sell_sub"] <= d["lo_mid"] <= d["hi_mid"] <= d["buy_super"]


# ---------------------------------------------------------------------- quote
def test_quote_widens_with_uncertainty_and_skews_with_inventory(btc):
    surf, insts, calls = btc
    pr = {p.inst.ticker: p for p in price_all(surf, insts, calls)}
    p = pr["KXBTCY-27JAN0100-B47500"]
    q0 = make_quote(p, inventory=0)
    q1 = make_quote(p, inventory=5000, inventory_limit=5000)
    assert q0.bid < q0.fair < q0.ask
    assert q1.ask < q0.ask and q1.bid < q0.bid          # long inventory -> lower both quotes
    assert make_quote(p, iv_bid_ask=0.10).half_spread > q0.half_spread


# ------------------------------------------------------------------ local vol
@pytest.fixture(scope="module")
def btc_mc(btc):
    from crypto_yearend.localvol import LocalVolMC
    surf, _, _ = btc
    return LocalVolMC(surf, T, n_paths=20000, steps_per_day=12, seed=3)


def test_localvol_flat_surface_recovers_flat_vol():
    from crypto_yearend.localvol import LocalVolMC
    s = _flat_surface(iv=0.75)
    mc = LocalVolMC(s, T, n_paths=2000, steps_per_day=4)
    for m in (0.8, 1.0, 1.25):
        for t in (0.3 * T, 0.9 * T):
            assert abs(mc.local_vol(s.spot * m, t) - 0.75) < 0.02


def test_localvol_mc_matches_implied_cdf(btc, btc_mc):
    """Dupire local vol must reproduce the terminal distribution it was built from."""
    from crypto_yearend.density import ImpliedCDF
    surf, _, _ = btc
    F = surf.forward(T)
    cdf = ImpliedCDF(surf, T, F)
    for lo, hi in ((None, 0.8 * F), (0.8 * F, 0.9 * F), (0.9 * F, F), (F, 1.1 * F), (1.1 * F, 1.2 * F), (1.2 * F, None)):
        a = cdf.prob_range(lo, hi)
        b, se = btc_mc.range_prob(lo, hi)
        assert abs(a - b) < 0.006 + 3 * se, (lo, hi, a, b)


def test_localvol_touch_between_closed_forms_and_above_terminal(btc, btc_mc):
    from crypto_yearend.touch import touch_bounds
    from crypto_yearend.density import ImpliedCDF
    surf, _, _ = btc
    F = surf.forward(T)
    for H in (40000, 35000):
        tb = touch_bounds(surf.spot, F, H, T, surf.iv(F, T), surf.iv(H, T), surf.dsigma_dK(H, T))
        p, se = btc_mc.touch_prob(H, "touch_down")
        assert tb["lo"] - 0.02 <= p <= tb["hi"] + 0.02
        assert p >= ImpliedCDF(surf, T, F).prob_range(None, H)      # touch >= finish below
    p_up, _ = btc_mc.touch_prob(55000, "touch_up")
    assert 0 < p_up < 0.2


def test_touch_bump_through_barrier_pays_one(btc):
    from crypto_yearend.pricer import price_on_bumped
    surf, insts, _ = btc
    inst = next(i for i in insts if i.ticker == "KXBTCMINY-27JAN01-40000.00")
    assert price_on_bumped(surf, inst, T, S=39000) == 1.0
    assert price_on_bumped(surf, inst, T, S=41000) < 1.0
    up = next(i for i in insts if i.ticker == "KXBTCMAXY-26DEC31-99999.99")
    assert price_on_bumped(surf, up, T, S=100001) == 1.0


def test_stress_table_short_touch_unhedged_vs_hedged(btc):
    from crypto_yearend.hedge import stress_table
    surf, insts, calls = btc
    priced = price_all(surf, insts, calls)
    pos = {"KXBTCMINY-27JAN01-40000.00": -1000}
    p = next(p for p in priced if p.inst.ticker == "KXBTCMINY-27JAN01-40000.00")
    unhedged = stress_table(surf, priced, pos, hedge_coins=0.0)
    row = [r for r in unhedged if abs(r["spot_move"] + 0.20) < 1e-9 and r["vol_bump"] == 0][0]
    # at -20% the barrier is breached: short touch loses exactly (1 - model price) per contract
    assert row["pnl"] == pytest.approx(-1000 * (1 - p.fair), abs=1e-6)
    rep = build_hedge(surf, priced, pos)
    hedged = [r for r in rep.stress if abs(r["spot_move"] + 0.20) < 1e-9 and r["vol_bump"] == 0][0]
    assert hedged["pnl"] > row["pnl"]


# -------------------------------------------------------------------- history
def test_window_start_parsing():
    from crypto_yearend.markets import parse_window_start
    assert parse_window_start("If the Bitcoin spot price ... is below $40000.00 starting Feb 5, 2026 and before Jan 1, 2027") == dt.datetime(2026, 2, 5, tzinfo=UTC)
    assert parse_window_start("is above $129999.99 starting 01/01/2026 12:00 AM and before Dec 31") == dt.datetime(2026, 1, 1, tzinfo=UTC)
    assert parse_window_start("any Binance 1 minute candle ... between November 24, 2025, 14:00 and December 31, 2026, 23:59") == dt.datetime(2025, 11, 24, tzinfo=UTC)
    assert parse_window_start("no date here") is None


def test_extremes_respect_window(btc):
    from crypto_yearend.history import load_history, extremes_since
    h = load_history(SNAP, "BTC")
    all_time = extremes_since(h, None)
    recent = extremes_since(h, dt.datetime(2026, 12, 9, tzinfo=UTC))
    assert recent["high"] < all_time["high"]          # January high excluded from a December window
    assert recent["low"] >= all_time["low"]


def test_snapshot_breach_notes_use_window(btc):
    surf, insts, calls = btc
    from crypto_yearend.history import load_history
    priced = price_all(surf, insts, calls, history=load_history(SNAP, "BTC"))
    by = {p.inst.ticker: p for p in priced}
    dec9 = next(p for p in priced if p.inst.venue == "polymarket" and "55000" in p.inst.ticker)
    assert not any("PROXY BREACH" in n for n in dec9.notes)
    assert any("near-miss" in n for n in by["KXBTCMINY-27JAN01-40000.00"].notes)


def test_breach_notes():
    from crypto_yearend.history import breach_note, load_extremes
    assert "PROXY BREACH" in breach_note("touch_down", 1250, {"low": 1241, "high": 3400})
    assert "near-miss" in breach_note("touch_down", 40000, {"low": 40500, "high": 98000})
    assert breach_note("touch_up", 100000, {"low": 40500, "high": 98000}) is not None     # within 2%
    assert breach_note("touch_up", 150000, {"low": 40500, "high": 98000}) is None
    ext = load_extremes(SNAP, "BTC")
    assert ext and ext["low"] < 43000 < ext["high"]
