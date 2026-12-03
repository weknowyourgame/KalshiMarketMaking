"""Async REST client for the Kalshi trade API (``/trade-api/v2``).

Orders go through the event-order endpoints (``/portfolio/events/orders``): ``side`` is
``bid`` (buy YES) or ``ask`` (sell YES), ``price`` is a dollar string and ``count`` a
fixed-point string. Writes against production are refused unless the client was built with
``allow_prod=True``; the CLI only does that behind ``--env prod --live --i-understand``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx

from kmm.book import OrderBook, Side, cents_to_dollars, dollars_to_cents, parse_count
from kmm.config import HOSTS, KalshiEnv
from kmm.kalshi.auth import KalshiAuth, KalshiSigner

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 500, 502, 503, 504}


class KalshiAPIError(Exception):
    def __init__(self, status: int, code: str | None, message: str) -> None:
        super().__init__(f"HTTP {status} {code or ''}: {message}".strip())
        self.status = status
        self.code = code
        self.message = message


class ProdWriteRefused(RuntimeError):
    """Raised when a write is attempted against production without explicit opt-in."""


@dataclass(frozen=True, slots=True)
class OrderAck:
    order_id: str
    client_order_id: str | None
    fill_count: int
    remaining_count: int


@dataclass(frozen=True, slots=True)
class RestingOrder:
    order_id: str
    client_order_id: str | None
    side: Side
    price: int
    remaining: int


class KalshiRest:
    def __init__(
        self,
        env: KalshiEnv = KalshiEnv.DEMO,
        signer: KalshiSigner | None = None,
        *,
        allow_prod: bool = False,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = 4,
        backoff: float = 0.25,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        timeout: float = 10.0,
    ) -> None:
        self.env = env
        self.allow_prod = allow_prod
        self.base_url = (base_url or HOSTS[env][0]).rstrip("/")
        self.max_retries = max_retries
        self.backoff = backoff
        self._sleep = sleep
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            auth=KalshiAuth(signer) if signer else None,
            transport=transport,
            timeout=timeout,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> KalshiRest:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # --- transport -------------------------------------------------------------------------

    def _check_write(self) -> None:
        if self.env is KalshiEnv.PROD and not self.allow_prod:
            raise ProdWriteRefused("order writes to Kalshi production are disabled")

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        idempotent: bool = True,
    ) -> Any:
        if params:
            params = {k: v for k, v in params.items() if v is not None}
        attempt = 0
        while True:
            try:
                resp = await self._client.request(method, path, params=params, json=json)
            except httpx.TransportError as exc:
                if not idempotent or attempt >= self.max_retries:
                    raise
                log.warning("kalshi %s %s transport error: %s; retrying", method, path, exc)
            else:
                retryable = resp.status_code == 429 or (
                    idempotent and resp.status_code in RETRY_STATUSES
                )
                if resp.is_success:
                    return resp.json() if resp.content else {}
                if not retryable or attempt >= self.max_retries:
                    raise _api_error(resp)
                log.warning("kalshi %s %s -> %s; retrying", method, path, resp.status_code)
            await self._sleep(self.backoff * 2**attempt)
            attempt += 1

    async def _paginate(self, path: str, key: str, params: dict[str, Any]) -> list[dict]:
        out: list[dict] = []
        cursor: str | None = None
        while True:
            body = await self._request("GET", path, params={**params, "cursor": cursor})
            out.extend(body.get(key) or [])
            cursor = body.get("cursor") or None
            if not cursor:
                return out

    # --- market data -----------------------------------------------------------------------

    async def get_events(
        self,
        series_ticker: str,
        *,
        status: str | None = "open",
        with_nested_markets: bool = True,
    ) -> list[dict]:
        return await self._paginate(
            "/events",
            "events",
            {
                "series_ticker": series_ticker,
                "status": status,
                "with_nested_markets": str(with_nested_markets).lower(),
                "limit": 200,
            },
        )

    async def get_market(self, ticker: str) -> dict:
        return (await self._request("GET", f"/markets/{ticker}"))["market"]

    async def get_orderbook(self, ticker: str, depth: int = 0) -> OrderBook:
        body = await self._request("GET", f"/markets/{ticker}/orderbook", params={"depth": depth})
        book = OrderBook()
        book.apply_kalshi_snapshot(body.get("orderbook_fp") or {})
        return book

    # --- portfolio -------------------------------------------------------------------------

    async def get_resting_orders(self, ticker: str) -> list[RestingOrder]:
        rows = await self._paginate(
            "/portfolio/orders", "orders", {"ticker": ticker, "status": "resting", "limit": 1000}
        )
        return [_resting(r) for r in rows]

    async def get_position(self, ticker: str) -> int:
        rows = await self._paginate(
            "/portfolio/positions", "market_positions", {"ticker": ticker, "limit": 1000}
        )
        return sum(
            parse_count(r.get("position_fp", "0")) for r in rows if r.get("ticker") == ticker
        )

    async def create_order(
        self,
        ticker: str,
        side: Side,
        price: int,
        count: int,
        client_order_id: str,
        *,
        post_only: bool = True,
        time_in_force: str = "good_till_canceled",
    ) -> OrderAck:
        """Place a limit order. ``price`` is YES cents, 1..99; ``side`` BID buys YES."""
        self._check_write()
        if not 1 <= price <= 99:
            raise ValueError(f"price {price} outside 1..99")
        if count <= 0:
            raise ValueError("count must be positive")
        body = {
            "ticker": ticker,
            "side": side.value,
            "count": f"{count}.00",
            "price": cents_to_dollars(price),
            "time_in_force": time_in_force,
            "self_trade_prevention_type": "maker",
            "client_order_id": client_order_id,
            "post_only": post_only,
        }
        r = await self._request("POST", "/portfolio/events/orders", json=body, idempotent=False)
        return OrderAck(
            order_id=r["order_id"],
            client_order_id=r.get("client_order_id"),
            fill_count=parse_count(r.get("fill_count", "0")),
            remaining_count=parse_count(r.get("remaining_count", count)),
        )

    async def cancel_order(self, order_id: str, ticker: str) -> int:
        """Cancel one order; returns how many contracts were cancelled."""
        self._check_write()
        r = await self._request(
            "DELETE",
            f"/portfolio/events/orders/{order_id}",
            params={"market_ticker": ticker},
        )
        return parse_count(r.get("reduced_by", "0"))

    async def cancel_orders(self, order_ids: list[str], ticker: str) -> list[dict]:
        """Batch cancel (not atomic): returns per-order results, each may carry ``error``."""
        self._check_write()
        if not order_ids:
            return []
        r = await self._request(
            "DELETE",
            "/portfolio/events/orders/batched",
            json={"orders": [{"order_id": o, "market_ticker": ticker} for o in order_ids]},
        )
        return r.get("orders", [])


def _api_error(resp: httpx.Response) -> KalshiAPIError:
    code = None
    message = resp.text
    try:
        err = resp.json().get("error") or {}
        code = err.get("code")
        message = err.get("message") or message
    except ValueError:
        pass
    return KalshiAPIError(resp.status_code, code, message)


def _resting(r: dict) -> RestingOrder:
    side = Side(r.get("book_side") or ("bid" if r.get("side") == "yes" else "ask"))
    price = dollars_to_cents(r["yes_price_dollars"])
    return RestingOrder(
        order_id=r["order_id"],
        client_order_id=r.get("client_order_id"),
        side=side,
        price=price,
        remaining=parse_count(r.get("remaining_count_fp", "0")),
    )
