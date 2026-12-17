"""Authenticated Kalshi REST client (RSA-PSS request signing) with a dry-run mode.

Auth (Kalshi API key): headers
  KALSHI-ACCESS-KEY        your key id
  KALSHI-ACCESS-TIMESTAMP  milliseconds since epoch
  KALSHI-ACCESS-SIGNATURE  base64( RSA-PSS-SHA256( timestamp + METHOD + path-without-query ) )
Credentials come from env: KALSHI_API_KEY_ID and either KALSHI_PRIVATE_KEY_PATH
(PEM file) or KALSHI_PRIVATE_KEY (PEM text).

Quote mapping: a YES bid at p is `buy yes @ p`; a YES ask at p is `buy no @ 1-p`
(Kalshi does not allow selling yes you do not hold; buying no is the same
exposure, and both sides then count as resting liquidity for the incentive
program). Prices are sent as dollar strings on the deci-cent grid (0.001).

Field names were written from the v2 API as known on 2026-12-17. Run in
dry-run first, then one 1-contract live order, before trusting them.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field

BASE = "https://api.elections.kalshi.com"
PREFIX = "/trade-api/v2"


def _load_private_key():
    from cryptography.hazmat.primitives import serialization
    pem = os.environ.get("KALSHI_PRIVATE_KEY")
    path = os.environ.get("KALSHI_PRIVATE_KEY_PATH")
    if not pem and path:
        pem = open(path, "rb").read()
    if not pem:
        raise RuntimeError("set KALSHI_PRIVATE_KEY_PATH or KALSHI_PRIVATE_KEY")
    if isinstance(pem, str):
        pem = pem.encode()
    return serialization.load_pem_private_key(pem, password=None)


@dataclass
class RestingOrder:
    order_id: str
    ticker: str
    side: str          # 'yes' | 'no'
    action: str        # 'buy' | 'sell'
    price: float       # dollars, in the order's own side
    remaining: float
    client_order_id: str | None = None

    @property
    def yes_bid(self) -> float | None:
        """Equivalent YES bid price if this order is a YES bid."""
        return self.price if (self.side == "yes" and self.action == "buy") else None

    @property
    def yes_ask(self) -> float | None:
        """Equivalent YES ask price if this order is a NO bid."""
        return round(1.0 - self.price, 4) if (self.side == "no" and self.action == "buy") else None


def _parse_order(o: dict) -> RestingOrder:
    """A resting order row -> RestingOrder in our side's terms. V2 rows carry book_side (bid/ask) and a
    YES price; legacy rows carry side (yes/no). Fixed-point counts first."""
    book = o.get("book_side") or ("bid" if o.get("side") == "yes" else "ask" if o.get("side") == "no" else None)
    if book not in ("bid", "ask"):
        raise RuntimeError(f"order {o.get('order_id')}: no side")
    ypx = o.get("yes_price_dollars")
    yes = float(ypx) if ypx is not None else float(o.get("yes_price", 0)) / 100.0
    if not 0.0 <= yes <= 1.0:
        raise RuntimeError(f"order {o.get('order_id')}: price {yes}")
    side, price = ("yes", round(yes, 4)) if book == "bid" else ("no", round(1.0 - yes, 4))
    rem = o.get("remaining_count_fp")
    rem = o.get("remaining_count", 0) if rem is None else rem
    return RestingOrder(str(o["order_id"]), o["ticker"], side, "buy", price, float(rem), o.get("client_order_id"))


class OwnLedger:
    """This maker's own orders and the inventory their fills built, saved to a JSON file so a restart
    keeps it. Kalshi fills carry order_id but not client_order_id, so we remember every order id we
    placed or saw resting under our prefix, and count only fills on those ids.

    A file that exists but cannot be read stops the maker (it would otherwise restart flat)."""

    KEEP_ORDER_S = 6 * 3600      # forget an order id this long after we last saw it resting
    OVERLAP_S = 300              # re-read fills this far back each pass; fill_id dedupes

    def __init__(self, path: str, now: float | None = None):
        self.path = path
        now = time.time() if now is None else now
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                d = json.load(f)   # raises on a corrupt file: fail closed
            for k in ("orders", "inv", "seen", "checked_ts"):
                if k not in d:
                    raise RuntimeError(f"{path}: missing {k}; refusing to guess inventory")
            self.d = d
        else:
            self.d = {"orders": {}, "inv": {}, "seen": {}, "checked_ts": now, "created_ts": now}
            self.save()

    def note_order(self, order_id: str, ticker: str, side: str, now: float | None = None):
        self.d["orders"][order_id] = [ticker, side, time.time() if now is None else now]

    def update(self, client, tickers: list[str], now: float | None = None) -> dict[str, float]:
        now = time.time() if now is None else now
        since = self.d["checked_ts"] - self.OVERLAP_S
        orders, seen, inv = self.d["orders"], self.d["seen"], self.d["inv"]
        for t in tickers:
            for f in client.fills(t, since):
                fid = f.get("fill_id") or f.get("trade_id")
                oid = f.get("order_id")
                if not fid or fid in seen or oid not in orders:
                    continue
                cnt = float(f.get("count_fp", f.get("count", 0)))
                side = orders[oid][1]
                inv[t] = inv.get(t, 0.0) + (cnt if side == "yes" else -cnt)
                seen[fid] = now
        self.d["checked_ts"] = now
        self.d["seen"] = {k: v for k, v in seen.items() if v >= now - 2 * 3600}
        self.d["orders"] = {k: v for k, v in orders.items() if v[2] >= now - self.KEEP_ORDER_S}
        self.save()
        return {t: float(inv.get(t, 0.0)) for t in tickers}

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.d, f)
        os.replace(tmp, self.path)


@dataclass
class KalshiClient:
    dry_run: bool = True
    key_id: str | None = None
    timeout: int = 15
    log: list = field(default_factory=list)
    # Ownership. The account is shared with other bots and hand orders, so this client only
    # ever lists, cancels or kills orders whose client_order_id starts with client_prefix,
    # and (when tickers is set) only on those tickers.
    client_prefix: str = "CYM-"
    tickers: list | None = None
    ledger: "OwnLedger | None" = None   # own orders + own-fill inventory; live only (set by mm.main)

    def __post_init__(self):
        self.key_id = self.key_id or os.environ.get("KALSHI_API_KEY_ID")
        self._key = None
        self._shards: dict = {}
        self._order_ticker: dict = {}
        if not self.client_prefix or not self.client_prefix.endswith("-"):
            raise RuntimeError("client_prefix must be a non-empty prefix ending in '-'")
        if not self.dry_run:
            if not self.key_id:
                raise RuntimeError("set KALSHI_API_KEY_ID")
            self._key = _load_private_key()

    # --- signing ---------------------------------------------------------
    def _headers(self, method: str, path: str) -> dict:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        ts = str(int(time.time() * 1000))
        msg = (ts + method.upper() + path).encode()
        sig = self._key.sign(msg, padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH), hashes.SHA256())
        return {"KALSHI-ACCESS-KEY": self.key_id, "KALSHI-ACCESS-TIMESTAMP": ts,
                "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode(), "Content-Type": "application/json"}

    def _request(self, method: str, path: str, body: dict | None = None, query: str = "", auth: bool = True, retries: int = 4):
        url = BASE + PREFIX + path + (("?" + query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        delay = 0.5
        for attempt in range(retries):
            headers = self._headers(method, PREFIX + path) if auth else {}
            headers.setdefault("Accept", "application/json")
            req = urllib.request.Request(url, data=data, method=method.upper(), headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    raw = r.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                txt = e.read().decode(errors="ignore")
                if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                    time.sleep(delay); delay = min(8.0, delay * 2); continue
                raise RuntimeError(f"{method} {path} -> HTTP {e.code}: {txt[:300]}")
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < retries - 1:
                    time.sleep(delay); delay = min(8.0, delay * 2); continue
                raise

    # --- public ----------------------------------------------------------
    def market(self, ticker: str) -> dict:
        return self._request("GET", f"/markets/{ticker}", auth=False)["market"]

    def markets(self, series_ticker: str) -> list[dict]:
        return self._request("GET", "/markets", query=f"series_ticker={series_ticker}&status=open&limit=200", auth=False)["markets"]

    def orderbook(self, ticker: str, depth: int = 10) -> dict:
        return self._request("GET", f"/markets/{ticker}/orderbook", query=f"depth={depth}", auth=False)

    # --- portfolio -------------------------------------------------------
    def balance(self) -> float:
        if self.dry_run:
            return float("nan")
        r = self._request("GET", "/portfolio/balance")
        return float(r.get("balance", 0)) / 100.0

    def positions(self, tickers: list[str] | None = None) -> dict[str, float]:
        """Signed YES contracts per ticker (negative = net NO)."""
        if self.dry_run:
            return {}
        out: dict[str, float] = {}
        cursor = ""
        while True:
            q = "limit=200" + (f"&cursor={cursor}" if cursor else "")
            r = self._request("GET", "/portfolio/positions", query=q)
            for mp in r.get("market_positions", []):
                pos = mp.get("position_fp", mp.get("position", 0))
                out[mp["ticker"]] = float(pos)
            cursor = r.get("cursor") or ""
            if not cursor:
                break
        if tickers:
            out = {t: out.get(t, 0.0) for t in tickers}
        return out

    def fills(self, ticker: str, min_ts: int) -> list[dict]:
        """Every fill on `ticker` since min_ts (unix seconds), all pages. Fills of every bot on the account."""
        out, cursor = [], ""
        for _ in range(200):
            q = f"ticker={ticker}&min_ts={int(min_ts)}&limit=200" + (f"&cursor={cursor}" if cursor else "")
            r = self._request("GET", "/portfolio/fills", query=q)
            rows = r.get("fills")
            if not isinstance(rows, list):
                raise RuntimeError("GET /portfolio/fills: no fills list")
            out.extend(rows)
            cursor = r.get("cursor") or ""
            if not cursor or not rows:
                return out
        raise RuntimeError(f"fills: too many pages for {ticker}")

    def own_positions(self, tickers: list[str]) -> dict[str, float]:
        """Signed YES contracts per ticker from THIS maker's fills only (negative = net NO).

        The account is shared with other bots and hand trades, so account positions are not ours.
        Dry run: always flat."""
        if self.dry_run or self.ledger is None:
            return {t: 0.0 for t in tickers}
        return self.ledger.update(self, tickers)

    def owns(self, client_order_id: str | None) -> bool:
        return bool(client_order_id) and client_order_id.startswith(self.client_prefix)

    def resting_orders(self, ticker: str | None = None) -> list[RestingOrder]:
        """This client's own resting orders (client_order_id prefix), on `ticker` or on self.tickers.

        Every page is read (cursor), per ticker, so a busy shared account cannot hide our orders."""
        scope = [ticker] if ticker else (list(self.tickers) if self.tickers else [None])
        if self.dry_run:
            return [o for o in self._dry_orders if (scope == [None] or o.ticker in scope) and self.owns(o.client_order_id)]
        out = []
        for t in scope:
            cursor = ""
            for _ in range(100):
                q = "status=resting&limit=200" + (f"&ticker={t}" if t else "") + (f"&cursor={cursor}" if cursor else "")
                r = self._request("GET", "/portfolio/orders", query=q)
                for o in r.get("orders", []):
                    if not self.owns(o.get("client_order_id")):
                        continue
                    out.append(_parse_order(o))
                    self._order_ticker[out[-1].order_id] = out[-1].ticker
                    if self.ledger is not None:
                        self.ledger.note_order(out[-1].order_id, out[-1].ticker, out[-1].side)
                cursor = r.get("cursor") or ""
                if not cursor or not r.get("orders"):
                    break
            else:
                raise RuntimeError(f"resting_orders: too many pages for {t}")
        return out

    # --- orders ----------------------------------------------------------
    _dry_orders: list = field(default_factory=list)

    def shard(self, ticker: str) -> int:
        """The market's exchange_index (cached). V2 writes need it; a wrong one 404s a cancel."""
        if ticker not in self._shards:
            self._shards[ticker] = 0 if self.dry_run else int(self.market(ticker).get("exchange_index") or 0)
        return self._shards[ticker]

    def place(self, ticker: str, side: str, price: float, count: int, post_only: bool = True,
              client_order_id: str | None = None) -> RestingOrder:
        """Buy `count` contracts of `side` ('yes'|'no') at `price` dollars (that side's price).

        Kalshi V2 (POST /portfolio/events/orders) speaks YES terms: a YES bid at p is side "bid" at p,
        a NO bid at p is side "ask" (sell YES) at 1 - p. Same body the desk's lipq client sends."""
        price = round(price, 3)
        if side not in ("yes", "no"):
            raise ValueError(f"side {side!r}")
        book_side, yes_px = ("bid", price) if side == "yes" else ("ask", round(1.0 - price, 4))
        body = {"ticker": ticker, "client_order_id": client_order_id or (self.client_prefix + uuid.uuid4().hex[:20]),
                "side": book_side, "count": f"{int(count)}.00", "price": f"{yes_px:.4f}",
                "time_in_force": "good_till_canceled", "post_only": bool(post_only),
                "self_trade_prevention_type": "taker_at_cross", "exchange_index": self.shard(ticker)}
        self.log.append(("place", body))
        if self.dry_run:
            o = RestingOrder("dry-" + body["client_order_id"][-8:], ticker, side, "buy", price, count, body["client_order_id"])
            self._dry_orders.append(o)
            return o
        payload = self._request("POST", "/portfolio/events/orders", body)
        r = payload.get("order", payload)
        oid = str(r["order_id"])
        self._order_ticker[oid] = ticker
        if self.ledger is not None:
            self.ledger.note_order(oid, ticker, side)
        rem = r.get("remaining_count_fp", r.get("remaining_count", count))
        return RestingOrder(oid, ticker, side, "buy", price, float(rem), body["client_order_id"])

    def cancel(self, order_id: str, reason: str = "") -> None:
        """Cancel by id. Callers only pass ids from resting_orders() or place(), which are our own."""
        self.log.append(("cancel", {"order_id": order_id, "reason": reason}))
        if self.dry_run:
            self._dry_orders = [o for o in self._dry_orders if o.order_id != order_id]
            return
        t = self._order_ticker.get(order_id)
        sh = self.shard(t) if t else 0
        try:
            self._request("DELETE", f"/portfolio/events/orders/{order_id}", query=f"exchange_index={sh}" if sh else "")
        except RuntimeError as e:
            if "HTTP 404" not in str(e):   # already gone (filled or cancelled): nothing to do
                raise

    def cancel_all(self, ticker: str | None = None, reason: str = "kill") -> int:
        n = 0
        for o in self.resting_orders(ticker):
            self.cancel(o.order_id, reason)
            n += 1
        return n
