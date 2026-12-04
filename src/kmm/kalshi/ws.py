"""Kalshi websocket client: order book (snapshot + deltas) and our fills.

``KalshiWebSocket.events()`` is an async iterator of typed events. It keeps one
``OrderBook`` per market, checks ``seq`` on the order-book subscription and, on a gap,
drops the subscription and resubscribes to get a fresh snapshot. On disconnect it yields
``Disconnected`` (so the caller can pull quotes), backs off and reconnects; subscriptions do
not survive a reconnect, so they are re-sent.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

from websockets.exceptions import WebSocketException

from kmm.book import OrderBook, SequenceGap, SequenceTracker, Side, dollars_to_cents, parse_count
from kmm.kalshi.auth import KalshiSigner

log = logging.getLogger(__name__)


class WsConnection(Protocol):
    async def send(self, message: str) -> None: ...
    async def recv(self) -> str | bytes: ...
    async def close(self) -> None: ...


Connector = Callable[..., Awaitable[WsConnection]]


@dataclass(frozen=True, slots=True)
class BookUpdate:
    ticker: str
    book: OrderBook
    snapshot: bool


@dataclass(frozen=True, slots=True)
class FillMsg:
    ticker: str
    order_id: str
    client_order_id: str | None
    price: int  # YES cents
    count: int
    is_taker: bool
    book_side: Side | None
    post_position: int | None
    ts_ms: int | None


@dataclass(frozen=True, slots=True)
class Disconnected:
    reason: str


@dataclass(frozen=True, slots=True)
class Resyncing:
    reason: str


WsEvent = BookUpdate | FillMsg | Disconnected | Resyncing


async def _default_connect(url: str, **kw: Any) -> WsConnection:
    from websockets.asyncio.client import connect

    return await connect(url, ping_interval=10, ping_timeout=10, **kw)


class KalshiWebSocket:
    def __init__(
        self,
        url: str,
        signer: KalshiSigner | None,
        tickers: list[str],
        *,
        connect: Connector = _default_connect,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        backoff: float = 0.5,
        max_backoff: float = 30.0,
        subscribe_fills: bool = True,
    ) -> None:
        self.url = url
        self.signer = signer
        self.tickers = list(tickers)
        self.books: dict[str, OrderBook] = {t: OrderBook() for t in self.tickers}
        self._connect = connect
        self._sleep = sleep
        self.backoff = backoff
        self.max_backoff = max_backoff
        self.subscribe_fills = subscribe_fills
        self._seq = SequenceTracker()
        self._next_id = 1
        self._pending: dict[int, str] = {}  # command id -> channel
        self._book_sid: int | None = None
        self._resyncing = False
        self._ws: WsConnection | None = None
        self._closed = False
        self.reconnects = 0

    async def close(self) -> None:
        self._closed = True
        if self._ws is not None:
            await self._ws.close()

    # --- commands --------------------------------------------------------------------------

    async def _send(self, cmd: str, params: dict[str, Any], channel: str | None = None) -> int:
        assert self._ws is not None
        cid = self._next_id
        self._next_id += 1
        if channel:
            self._pending[cid] = channel
        await self._ws.send(json.dumps({"id": cid, "cmd": cmd, "params": params}))
        return cid

    async def _subscribe_book(self) -> None:
        await self._send(
            "subscribe",
            {"channels": ["orderbook_delta"], "market_tickers": self.tickers},
            channel="orderbook_delta",
        )

    async def _subscribe(self) -> None:
        self._book_sid = None
        self._seq.reset()
        await self._subscribe_book()
        if self.subscribe_fills:
            await self._send(
                "subscribe", {"channels": ["fill"], "market_tickers": self.tickers}, "fill"
            )

    async def _resync(self, reason: str) -> None:
        log.warning("order book resync: %s", reason)
        self._resyncing = True
        if self._book_sid is not None:
            await self._send("unsubscribe", {"sids": [self._book_sid]})
        self._book_sid = None
        self._seq.reset()
        await self._subscribe_book()

    # --- main loop -------------------------------------------------------------------------

    async def events(self) -> AsyncIterator[WsEvent]:
        delay = self.backoff
        while not self._closed:
            try:
                headers = self.signer.headers("GET", urlsplit(self.url).path) if self.signer else {}
                self._ws = await self._connect(self.url, additional_headers=headers)
                await self._subscribe()
                delay = self.backoff
                while True:
                    raw = await self._ws.recv()
                    for event in await self._handle(json.loads(raw)):
                        yield event
            except (TimeoutError, WebSocketException, ConnectionError, OSError) as exc:
                reason = str(exc) or type(exc).__name__
            if self._closed:
                return
            self._ws = None
            self.reconnects += 1
            yield Disconnected(reason)
            await self._sleep(delay)
            delay = min(delay * 2, self.max_backoff)

    async def _handle(self, data: dict[str, Any]) -> list[WsEvent]:
        kind = data.get("type")
        msg = data.get("msg") or {}
        if kind == "subscribed":
            channel = self._pending.pop(data.get("id", -1), None) or msg.get("channel")
            if channel == "orderbook_delta":
                self._book_sid = msg.get("sid")
            return []
        if kind == "error":
            log.error("kalshi ws error: %s", msg)
            return []
        if kind == "orderbook_snapshot":
            sid = data.get("sid")
            if self._book_sid is not None and sid != self._book_sid:
                return []
            ticker = msg.get("market_ticker")
            book = self.books.get(ticker)
            if book is None:
                return []
            self._seq.check(sid, data.get("seq", 0), snapshot=True)
            book.apply_kalshi_snapshot(msg)
            self._resyncing = False
            return [BookUpdate(ticker, book, snapshot=True)]
        if kind == "orderbook_delta":
            sid = data.get("sid")
            if self._book_sid is not None and sid != self._book_sid:
                return []
            ticker = msg.get("market_ticker")
            book = self.books.get(ticker)
            if book is None:
                return []
            try:
                self._seq.check(sid, data.get("seq", 0))
            except SequenceGap as gap:
                if self._resyncing:
                    return []
                await self._resync(str(gap))
                return [Resyncing(str(gap))]
            book.apply_kalshi_delta(msg)
            return [BookUpdate(ticker, book, snapshot=False)]
        if kind == "fill":
            return [_fill(msg)]
        return []


def _fill(msg: dict[str, Any]) -> FillMsg:
    side = msg.get("book_side")
    post = msg.get("post_position_fp")
    return FillMsg(
        ticker=msg["market_ticker"],
        order_id=msg["order_id"],
        client_order_id=msg.get("client_order_id"),
        price=dollars_to_cents(msg["yes_price_dollars"]),
        count=parse_count(msg["count_fp"]),
        is_taker=bool(msg.get("is_taker", False)),
        book_side=Side(side) if side in ("bid", "ask") else None,
        post_position=parse_count(post) if post is not None else None,
        ts_ms=msg.get("ts_ms"),
    )
