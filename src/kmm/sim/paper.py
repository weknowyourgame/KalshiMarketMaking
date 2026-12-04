"""Paper broker: accepts orders locally and fills them against the live book.

Nothing is sent to Kalshi. A resting bid fills when the market's best ask trades down to its
price (and an ask when the best bid reaches it), up to the size shown at crossing levels.
This ignores queue position, so it is optimistic for touching quotes and pessimistic for
fills that would come from aggressive flow without the book crossing.
"""

from __future__ import annotations

import itertools
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from kmm.book import OrderBook, Side
from kmm.kalshi.rest import KalshiAPIError, OrderAck, RestingOrder
from kmm.kalshi.ws import FillMsg


@dataclass
class _Order:
    order_id: str
    client_order_id: str
    side: Side
    price: int
    remaining: int


@dataclass
class PaperBroker:
    ticker: str
    clock: Callable[[], float] = time.time
    orders: dict[str, _Order] = field(default_factory=dict)
    book: OrderBook = field(default_factory=OrderBook)
    _ids: itertools.count = field(default_factory=lambda: itertools.count(1))

    def _crosses(self, side: Side, price: int) -> bool:
        if side is Side.BID:
            return self.book.best_ask is not None and self.book.best_ask <= price
        return self.book.best_bid is not None and self.book.best_bid >= price

    async def create_order(
        self, ticker: str, side: Side, price: int, count: int, client_order_id: str
    ) -> OrderAck:
        if ticker != self.ticker:
            raise KalshiAPIError(400, "invalid_ticker", ticker)
        if not 1 <= price <= 99 or count <= 0:
            raise KalshiAPIError(400, "invalid_order", f"{price} x {count}")
        if self._crosses(side, price):
            raise KalshiAPIError(400, "post_only_cross", "post-only order would cross")
        oid = f"paper-{next(self._ids)}"
        self.orders[oid] = _Order(oid, client_order_id, side, price, count)
        return OrderAck(oid, client_order_id, 0, count)

    async def cancel_order(self, order_id: str, ticker: str) -> int:
        o = self.orders.pop(order_id, None)
        if o is None:
            raise KalshiAPIError(404, "not_found", order_id)
        return o.remaining

    async def cancel_orders(self, order_ids: list[str], ticker: str) -> list[dict]:
        return [
            {"order_id": oid, "reduced_by": str(self.orders.pop(oid).remaining)}
            if oid in self.orders
            else {"order_id": oid, "error": "not_found"}
            for oid in order_ids
        ]

    async def get_resting_orders(self, ticker: str) -> list[RestingOrder]:
        return [
            RestingOrder(o.order_id, o.client_order_id, o.side, o.price, o.remaining)
            for o in self.orders.values()
        ]

    def on_book(self, book: OrderBook) -> list[FillMsg]:
        """Update the reference book and return fills for orders the market crossed."""
        self.book = book
        fills = []
        for o in list(self.orders.values()):
            if o.side is Side.BID:
                avail = sum(q for p, q in book.asks.items() if p <= o.price)
            else:
                avail = sum(q for p, q in book.bids.items() if p >= o.price)
            n = min(avail, o.remaining)
            if n <= 0:
                continue
            o.remaining -= n
            if o.remaining == 0:
                del self.orders[o.order_id]
            fills.append(
                FillMsg(
                    ticker=self.ticker,
                    order_id=o.order_id,
                    client_order_id=o.client_order_id,
                    price=o.price,
                    count=n,
                    is_taker=False,
                    book_side=o.side,
                    post_position=None,
                    ts_ms=int(self.clock() * 1000),
                )
            )
        return fills
