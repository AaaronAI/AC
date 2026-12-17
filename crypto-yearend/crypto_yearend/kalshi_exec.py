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


@dataclass
class KalshiClient:
    dry_run: bool = True
    key_id: str | None = None
    timeout: int = 15
    log: list = field(default_factory=list)

    def __post_init__(self):
        self.key_id = self.key_id or os.environ.get("KALSHI_API_KEY_ID")
        self._key = None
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

    def resting_orders(self, ticker: str | None = None) -> list[RestingOrder]:
        if self.dry_run:
            return [o for o in self._dry_orders if (ticker is None or o.ticker == ticker)]
        q = "status=resting&limit=200" + (f"&ticker={ticker}" if ticker else "")
        r = self._request("GET", "/portfolio/orders", query=q)
        out = []
        for o in r.get("orders", []):
            side = o["side"]
            px = o.get(f"{side}_price_dollars")
            price = float(px) if px is not None else float(o.get(f"{side}_price", 0)) / 100.0
            rem = o.get("remaining_count_fp", o.get("remaining_count", 0))
            out.append(RestingOrder(o["order_id"], o["ticker"], side, o["action"], price, float(rem), o.get("client_order_id")))
        return out

    # --- orders ----------------------------------------------------------
    _dry_orders: list = field(default_factory=list)

    def place(self, ticker: str, side: str, price: float, count: int, post_only: bool = True,
              client_order_id: str | None = None) -> RestingOrder:
        """Buy `count` contracts of `side` ('yes'|'no') at `price` dollars (that side's price)."""
        price = round(price, 3)
        body = {"ticker": ticker, "action": "buy", "side": side, "type": "limit", "count": int(count),
                f"{side}_price_dollars": f"{price:.4f}", "post_only": bool(post_only),
                "client_order_id": client_order_id or str(uuid.uuid4())}
        self.log.append(("place", body))
        if self.dry_run:
            o = RestingOrder("dry-" + body["client_order_id"][:8], ticker, side, "buy", price, count, body["client_order_id"])
            self._dry_orders.append(o)
            return o
        r = self._request("POST", "/portfolio/orders", body)["order"]
        return RestingOrder(r["order_id"], ticker, side, "buy", price, float(r.get("remaining_count_fp", r.get("remaining_count", count))), body["client_order_id"])

    def cancel(self, order_id: str, reason: str = "") -> None:
        self.log.append(("cancel", {"order_id": order_id, "reason": reason}))
        if self.dry_run:
            self._dry_orders = [o for o in self._dry_orders if o.order_id != order_id]
            return
        self._request("DELETE", f"/portfolio/orders/{order_id}")

    def cancel_all(self, ticker: str | None = None, reason: str = "kill") -> int:
        n = 0
        for o in self.resting_orders(ticker):
            self.cancel(o.order_id, reason)
            n += 1
        return n
