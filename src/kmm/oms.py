"""Order management: diff desired quotes against working orders, enforce risk limits.

One working order per side at most. ``sync`` cancels and replaces only the side whose price
or size changed, places nothing that cannot be posted (price outside 1..99, size 0) and
applies the risk checks below. Every exit path pulls quotes: ``cancel_all`` on stale data,
on errors and on shutdown, and ``kill`` halts trading for the rest of the run.

Risk:

* ``max_position``: order sizes are cut so a full fill cannot exceed it;
* ``max_open_orders``: never more working orders than this;
* ``daily_loss_limit``: when marked P&L falls to ``-limit`` dollars, kill;
* ``max_consecutive_errors``: repeated API failures kill;
* stale market data is detected by the engine, which calls ``cancel_all``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from kmm.book import Side
from kmm.kalshi.rest import KalshiAPIError, OrderAck, RestingOrder
from kmm.kalshi.ws import FillMsg
from kmm.model.quoting import Quotes

log = logging.getLogger(__name__)


class Broker(Protocol):
    async def create_order(
        self, ticker: str, side: Side, price: int, count: int, client_order_id: str
    ) -> OrderAck: ...
    async def cancel_order(self, order_id: str, ticker: str) -> int: ...
    async def cancel_orders(self, order_ids: list[str], ticker: str) -> list[dict]: ...
    async def get_resting_orders(self, ticker: str) -> list[RestingOrder]: ...


@dataclass(frozen=True, slots=True)
class RiskLimits:
    max_position: int = 30
    max_open_orders: int = 2
    daily_loss_limit: float = 25.0
    stale_seconds: float = 10.0
    max_consecutive_errors: int = 5


@dataclass
class WorkingOrder:
    order_id: str
    client_order_id: str
    side: Side
    price: int
    size: int


@dataclass(frozen=True, slots=True)
class FillRecord:
    ts_ms: int | None
    order_id: str
    side: Side
    price: int
    count: int
    position: int
    pnl: float


@dataclass
class OrderManager:
    broker: Broker
    ticker: str
    limits: RiskLimits = field(default_factory=RiskLimits)
    position: int = 0
    cash: float = 0.0  # dollars: -cost of YES bought + proceeds of YES sold
    mark: float | None = None  # YES fair value in cents, for P&L
    halted: bool = False
    halt_reason: str | None = None
    errors: int = 0
    working: dict[Side, WorkingOrder] = field(default_factory=dict)
    fills: list[FillRecord] = field(default_factory=list)
    on_fill: Callable[[FillRecord], None] | None = None
    _seen_orders: dict[str, Side] = field(default_factory=dict)

    # --- accounting ------------------------------------------------------------------------

    @property
    def pnl(self) -> float:
        """Dollars, marking inventory at ``mark`` (0 if unknown)."""
        mark = self.mark if self.mark is not None else 0.0
        return self.cash + self.position * mark / 100

    def handle_fill(self, fill: FillMsg) -> FillRecord | None:
        side = self._seen_orders.get(fill.order_id) or fill.book_side
        if side is None:
            log.warning("fill for unknown order %s ignored", fill.order_id)
            return None
        signed = fill.count if side is Side.BID else -fill.count
        self.position += signed
        self.cash -= signed * fill.price / 100
        if fill.post_position is not None and fill.post_position != self.position:
            log.warning("position drift: local %d, exchange %d", self.position, fill.post_position)
            self.position = fill.post_position
        w = self.working.get(side)
        if w is not None and w.order_id == fill.order_id:
            w.size -= fill.count
            if w.size <= 0:
                del self.working[side]
        rec = FillRecord(
            fill.ts_ms, fill.order_id, side, fill.price, fill.count, self.position, self.pnl
        )
        self.fills.append(rec)
        if self.on_fill:
            self.on_fill(rec)
        return rec

    def check_loss(self) -> bool:
        """True (and halted) if the daily loss limit is breached."""
        if self.limits.daily_loss_limit > 0 and self.pnl <= -self.limits.daily_loss_limit:
            self.halted = True
            self.halt_reason = f"daily loss limit: pnl {self.pnl:.2f}"
            return True
        return False

    # --- order flow ------------------------------------------------------------------------

    def _target(self, side: Side, price: int, size: int) -> tuple[int, int] | None:
        if side is Side.BID:
            size = min(size, self.limits.max_position - self.position)
        else:
            size = min(size, self.limits.max_position + self.position)
        if size <= 0 or not 1 <= price <= 99:
            return None
        return price, size

    async def sync(self, quotes: Quotes) -> None:
        """Make working orders match ``quotes`` (subject to risk limits)."""
        if self.halted:
            return
        if self.check_loss():
            await self.kill(self.halt_reason or "loss limit")
            return
        targets = {
            Side.BID: self._target(Side.BID, quotes.bid, quotes.bid_size),
            Side.ASK: self._target(Side.ASK, quotes.ask, quotes.ask_size),
        }
        for side, target in targets.items():
            current = self.working.get(side)
            if current is not None and target == (current.price, current.size):
                continue
            try:
                if current is not None:
                    await self._cancel(current)
                if target is not None:
                    if len(self.working) >= self.limits.max_open_orders:
                        log.info("max open orders reached; not placing %s", side)
                        continue
                    await self._place(side, *target)
            except KalshiAPIError as exc:
                if exc.code == "insufficient_balance":
                    log.error("insufficient balance for %s order; skipping side", side)
                    continue
                await self._error(exc)
                return
        self.errors = 0

    async def _place(self, side: Side, price: int, size: int) -> None:
        coid = f"kmm-{uuid.uuid4().hex[:20]}"
        ack = await self.broker.create_order(self.ticker, side, price, size, coid)
        self._seen_orders[ack.order_id] = side
        if ack.remaining_count > 0:
            self.working[side] = WorkingOrder(ack.order_id, coid, side, price, ack.remaining_count)
        log.info("placed %s %d @ %d (%s)", side, size, price, ack.order_id)

    async def _cancel(self, order: WorkingOrder) -> None:
        try:
            await self.broker.cancel_order(order.order_id, self.ticker)
        except KalshiAPIError as exc:
            if exc.status != 404:  # already filled or gone
                raise
        self.working.pop(order.side, None)

    async def _error(self, exc: Exception) -> None:
        self.errors += 1
        log.error("order error %d/%d: %s", self.errors, self.limits.max_consecutive_errors, exc)
        if self.errors >= self.limits.max_consecutive_errors:
            await self.kill(f"too many consecutive errors: {exc}")
        else:
            await self.cancel_all()

    async def cancel_all(self) -> None:
        """Cancel every resting order on the market, including ones we lost track of."""
        ids = {w.order_id for w in self.working.values()}
        try:
            ids |= {o.order_id for o in await self.broker.get_resting_orders(self.ticker)}
        except Exception as exc:
            log.error("could not list resting orders: %s", exc)
        self.working.clear()
        if not ids:
            return
        try:
            await self.broker.cancel_orders(sorted(ids), self.ticker)
        except Exception as exc:
            log.error("batch cancel failed (%s); cancelling one by one", exc)
            for oid in sorted(ids):
                try:
                    await self.broker.cancel_order(oid, self.ticker)
                except Exception as exc2:
                    log.error("cancel %s failed: %s", oid, exc2)

    async def kill(self, reason: str) -> None:
        log.critical("kill switch: %s", reason)
        self.halted = True
        self.halt_reason = reason
        await self.cancel_all()
