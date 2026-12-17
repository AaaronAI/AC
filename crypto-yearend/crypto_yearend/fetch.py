"""Live fetchers for Deribit, Kalshi and Polymarket public endpoints. Writes a snapshot folder."""
from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import urllib.request

UA = "crypto-yearend-pricer/0.1"


def _get(url: str, timeout: int = 30, retries: int = 5):
    """GET JSON with exponential backoff on 429/5xx and transport errors.

    Kalshi rate-limits bursts of unauthenticated requests (HTTP 429); a naive
    fetcher dies there and a quoting loop built on it goes dark.
    """
    import time
    import urllib.error
    delay = 0.5
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504):
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
        time.sleep(delay)
        delay = min(8.0, delay * 2)
    raise RuntimeError(f"GET {url} failed after {retries} attempts: {last}")


KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
DERIBIT = "https://www.deribit.com/api/v2/public"
GAMMA = "https://gamma-api.polymarket.com"

KALSHI_SERIES = ["KXBTCY", "KXETHY", "KXBTCMAXY", "KXBTCMINY", "KXETHMINY", "KXBTC2026200", "KXBTC2026250"]
POLY_SLUGS = ["what-price-will-bitcoin-hit-before-2027", "what-price-will-ethereum-hit-before-2027"]


def snapshot(folder: str) -> str:
    os.makedirs(folder, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    meta = {"as_of_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
    for c in ["BTC", "ETH"]:
        json.dump(_get(f"{DERIBIT}/get_book_summary_by_currency?currency={c}&kind=option"), open(f"{folder}/deribit_{c}_options.json", "w"))
        json.dump(_get(f"{DERIBIT}/get_book_summary_by_currency?currency={c}&kind=future"), open(f"{folder}/deribit_{c}_futures.json", "w"))
        idx = _get(f"{DERIBIT}/get_index_price?index_name={c.lower()}_usd")
        json.dump(idx, open(f"{folder}/deribit_{c}_index.json", "w"))
        meta[f"{c.lower()}_index"] = idx["result"]["index_price"]
    start = int(dt.datetime(now.year, 1, 1, tzinfo=dt.timezone.utc).timestamp() * 1000)
    hist = {}
    for c in ["BTC", "ETH"]:
        r = _get(f"{DERIBIT}/get_tradingview_chart_data?instrument_name={c}-PERPETUAL&resolution=1D&start_timestamp={start}&end_timestamp={int(now.timestamp()*1000)}")["result"]
        hist[c] = {k: r[k] for k in ("ticks", "high", "low", "close")}
    json.dump(hist, open(f"{folder}/history_perp_daily.json", "w"))
    for s in KALSHI_SERIES:
        json.dump(_get(f"{KALSHI}/markets?series_ticker={s}&status=open&limit=200"), open(f"{folder}/kalshi_{s}.json", "w"))
    for s in POLY_SLUGS:
        json.dump(_get(f"{GAMMA}/events?slug={s}"), open(f"{folder}/poly_{s}.json", "w"))
    json.dump(meta, open(f"{folder}/meta.json", "w"), indent=1)
    return meta["as_of_utc"]
