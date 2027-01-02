"""Minimal Alpaca REST client (paper trading only).

Credentials come from ALPACA_API_KEY / ALPACA_SECRET_KEY (or the official
APCA_API_KEY_ID / APCA_API_SECRET_KEY names). If neither is set, requests go
out without auth headers so an egress proxy that injects them still works.
"""

from __future__ import annotations

import os
import time
import uuid
from typing import Any

import requests

from hero.journal import redact

PAPER_URL = "https://paper-api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"
FINAL = ("canceled", "filled", "expired", "rejected", "replaced")  # order states that no longer change


class AlpacaError(RuntimeError):
    def __init__(self, msg: str, status: int | None = None):
        # Broker error bodies and URLs can carry order ids and the account number, and the message
        # reaches the public Actions logs, journal and Discord; scrub it once, here.
        super().__init__(redact(msg))
        self.status = status  # HTTP status, when the broker answered


class Alpaca:
    def __init__(self, base_url: str = PAPER_URL, data_url: str = DATA_URL,
                 session: requests.Session | None = None):
        # Hard guard: this project must never touch a live account.
        if "paper" not in base_url:
            raise AlpacaError(f"refusing non-paper endpoint: {base_url}")
        self.base_url = base_url.rstrip("/")
        self.data_url = data_url.rstrip("/")
        self.s = session or requests.Session()
        key = os.getenv("ALPACA_API_KEY") or os.getenv("APCA_API_KEY_ID")
        secret = os.getenv("ALPACA_SECRET_KEY") or os.getenv("APCA_API_SECRET_KEY")
        if key and secret:
            self.s.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})

    def _req(self, method: str, url: str, retry: bool = True, **kw) -> Any:
        # Only idempotent requests are retried. Order submission is made idempotent with a
        # client_order_id (see submit_order); position closes are never retried.
        for attempt in range(4 if retry else 1):
            r = self.s.request(method, url, timeout=30, **kw)
            if (r.status_code == 429 or r.status_code >= 500) and retry:
                time.sleep(2 ** attempt)
                continue
            if r.status_code >= 400:
                raise AlpacaError(f"{method} {url} -> {r.status_code}: {r.text[:300]}", r.status_code)
            return r.json() if r.content else None
            break
        raise AlpacaError(f"{method} {url} -> {r.status_code} after {attempt + 1} attempt(s): {r.text[:300]}",
                          r.status_code)

    def _t(self, method: str, path: str, **kw) -> Any:
        return self._req(method, self.base_url + path, **kw)

    def _d(self, path: str, params: dict) -> Any:
        return self._req("GET", self.data_url + path, params=params)

    # --- trading ---
    def clock(self) -> dict:
        return self._t("GET", "/v2/clock")

    def account(self) -> dict:
        return self._t("GET", "/v2/account")

    def positions(self) -> list[dict]:
        return self._t("GET", "/v2/positions")

    def open_orders(self) -> list[dict]:
        return self._t("GET", "/v2/orders", params={"status": "open", "limit": 500})

    def submit_order(self, **order) -> dict:
        """Submit with a unique client_order_id so a retry after a lost response can never
        create a second order: the broker rejects the duplicate id and we fetch the original."""
        order.setdefault("client_order_id", uuid.uuid4().hex)
        try:
            return self._t("POST", "/v2/orders", json=order)
        except AlpacaError as e:
            if "client_order_id" not in str(e):
                raise
            return self.order_by_client_id(order["client_order_id"])

    def orders_since(self, after: str) -> list[dict]:
        """Every order (any status) submitted after `after` (RFC 3339), newest first, up to 500."""
        return self._t("GET", "/v2/orders", params={"status": "all", "after": after, "limit": 500, "direction": "desc"})

    def order_by_client_id(self, client_order_id: str) -> dict:
        return self._t("GET", "/v2/orders:by_client_order_id", params={"client_order_id": client_order_id})

    def cancel_order(self, order_id: str, wait_s: float = 5.0) -> str:
        """Cancel and wait until the broker reports a final state, so the shares the order held
        are released before we sell them. Returns that state (e.g. "canceled", or "filled" if
        the stop triggered first)."""
        self._t("DELETE", f"/v2/orders/{order_id}", retry=False)
        status, deadline = "pending_cancel", time.monotonic() + wait_s
        while time.monotonic() < deadline:
            status = self._t("GET", f"/v2/orders/{order_id}").get("status", status)
            if status in FINAL:
                break
            time.sleep(0.5)
        return status

    def cancel_orders(self, order_ids: list[str], wait_s: float = 45.0, every_s: float = 3.0) -> dict[str, str]:
        """Ask for every cancel first, then wait for all of them together. Returns {order id: state}.

        Around the 9:30 open a cancel usually stays "pending_cancel" for longer than the 5 s cancel_order
        gives it, and five stops cancelled one after another each used up their own 5 s (2026-12-31).
        Each poll is one list request plus one per order that has left the list, so a long wait stays
        well under the broker's request limit."""
        state: dict[str, str] = {}
        for oid in order_ids:
            try:
                self._t("DELETE", f"/v2/orders/{oid}", retry=False)
                state[oid] = "pending_cancel"
            except Exception as e:  # e.g. already filled: the caller must not sell on top of it
                state[oid] = f"error: {str(e)[:300]}"
        waiting = [i for i in state if state[i] == "pending_cancel"]
        deadline = time.monotonic() + wait_s
        while waiting:
            try:
                resting = {o["id"] for o in self.open_orders()}
                for oid in [i for i in waiting if i not in resting]:
                    state[oid] = self._t("GET", f"/v2/orders/{oid}").get("status", state[oid])
            except Exception:
                pass  # a failed poll is no answer: ask again until the deadline
            waiting = [i for i in waiting if state[i] not in FINAL]
            if not waiting or time.monotonic() >= deadline:
                break
            time.sleep(every_s)
        return state

    def close_position(self, symbol: str) -> dict:
        return self._t("DELETE", f"/v2/positions/{symbol}", retry=False)

    def fill_activities(self, day: str) -> list[dict]:
        """All FILL activities on a trading day (paged, oldest first)."""
        params = {"date": day, "direction": "asc", "page_size": 100}
        out: list[dict] = []
        while True:
            page = self._t("GET", "/v2/account/activities/FILL", params=params) or []
            out += page
            if len(page) < 100:
                return out
            params["page_token"] = page[-1]["id"]

    def option_contracts(self, underlying: str, **params) -> list[dict]:
        params = {"underlying_symbols": underlying, "limit": 1000, **params}
        out: list[dict] = []
        while True:
            page = self._t("GET", "/v2/options/contracts", params=params)
            out += page.get("option_contracts") or []
            token = page.get("next_page_token")
            if not token:
                return out
            params["page_token"] = token

    # --- market data ---
    def daily_bars(self, symbols: list[str], start: str, adjustment: str = "all", feed: str = "iex",
                   end: str | None = None) -> dict[str, list[dict]]:
        """Daily bars from `start`. feed "iex" is one exchange's trades, "sip" every exchange's; the free plan refuses "sip"
        for the last 15 minutes, so it needs an `end`."""
        params = {"symbols": ",".join(symbols), "timeframe": "1Day", "start": start,
                  "adjustment": adjustment, "feed": feed, "limit": 10000}
        if end:
            params["end"] = end
        out: dict[str, list[dict]] = {}
        while True:
            page = self._d("/v2/stocks/bars", params)
            for sym, bars in (page.get("bars") or {}).items():
                out.setdefault(sym, []).extend(bars)
            token = page.get("next_page_token")
            if not token:
                return out
            params["page_token"] = token

    def assets(self) -> list[dict]:
        return self._t("GET", "/v2/assets", params={"status": "active", "asset_class": "us_equity"})

    def asset(self, symbol: str) -> dict:
        """One asset: tradable, fractionable (notional orders need it), status."""
        return self._t("GET", f"/v2/assets/{symbol}")

    def stock_bars(self, symbols: list[str], start: str, end: str, timeframe: str = "1Min",
                   feed: str = "iex") -> dict[str, list[dict]]:
        """Intraday stock bars, raw prices, for a date range. feed "iex" (one exchange, always allowed) or
        "sip" (all exchanges, the real tape; the free plan only serves it more than 15 minutes back)."""
        params = {"symbols": ",".join(symbols), "timeframe": timeframe, "start": start, "end": end,
                  "adjustment": "raw", "feed": feed, "limit": 10000}
        out: dict[str, list[dict]] = {}
        while True:
            page = self._d("/v2/stocks/bars", params) or {}
            for sym, bars in (page.get("bars") or {}).items():
                out.setdefault(sym, []).extend(bars)
            token = page.get("next_page_token")
            if not token:
                return out
            params["page_token"] = token

    def option_bars(self, symbols: list[str], start: str, end: str, timeframe: str = "1Day") -> dict[str, list[dict]]:
        """Historical option bars (Alpaca has them from early 2024); timeframe e.g. 1Day, 1Min."""
        params = {"symbols": ",".join(symbols), "timeframe": timeframe, "start": start, "end": end, "limit": 10000}
        out: dict[str, list[dict]] = {}
        while True:
            page = self._d("/v1beta1/options/bars", params) or {}
            for sym, bars in (page.get("bars") or {}).items():
                out.setdefault(sym, []).extend(bars)
            token = page.get("next_page_token")
            if not token:
                return out
            params["page_token"] = token

    def stock_snapshots(self, symbols: list[str]) -> dict[str, dict]:
        """Latest trade and previous daily bar per symbol (IEX), for intraday moves."""
        return self._d("/v2/stocks/snapshots", {"symbols": ",".join(symbols), "feed": "iex"}) or {}

    def most_actives(self, top: int = 100, by: str = "volume") -> list[str]:
        """Today's most traded stocks (read only; the earnings forecast uses it to catch reports the calendars miss)."""
        return [x["symbol"] for x in (self._d("/v1beta1/screener/stocks/most-actives", {"by": by, "top": top}) or {}).get("most_actives", [])]

    def news(self, symbols: list[str], start: str, limit: int = 50) -> list[dict]:
        """Benzinga headlines via Alpaca's news API, newest first."""
        page = self._d("/v1beta1/news", {"symbols": ",".join(symbols), "start": start, "limit": limit,
                                         "sort": "desc", "include_content": "false"})
        return (page or {}).get("news", [])

    def news_range(self, symbols: list[str], start: str, end: str):
        """Every headline for the symbols between start and end (oldest first), page by page."""
        params = {"symbols": ",".join(symbols), "start": start, "end": end, "limit": 50, "sort": "asc",
                  "include_content": "false"}
        while True:
            page = self._d("/v1beta1/news", params) or {}
            yield from page.get("news") or []
            token = page.get("next_page_token")
            if not token:
                return
            params["page_token"] = token

    def option_snapshots(self, symbols: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for i in range(0, len(symbols), 100):
            page = self._d("/v1beta1/options/snapshots",
                           {"symbols": ",".join(symbols[i:i + 100]), "feed": "indicative"})
            out.update(page.get("snapshots") or {})
        return out
