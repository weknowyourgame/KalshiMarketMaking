"""Event loop shared by paper and live trading.

SPX ticks and Kalshi websocket events are merged into one queue. After each batch of events
the engine prices the band, builds quotes through the strategy profile and hands them to the
order manager. It pulls all quotes when SPX data goes stale, when the book is being
resynced or the connection drops, at the close, on errors and on shutdown.
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kmm.book import OrderBook
from kmm.feeds import SpxFeed, SpxTick
from kmm.kalshi.ws import BookUpdate, Disconnected, FillMsg, Resyncing, WsEvent
from kmm.markets import MarketSpec
from kmm.model.pricing import PricingParams, band_probability
from kmm.model.quoting import QuoteParams, StrategyProfile, quote
from kmm.oms import FillRecord, OrderManager
from kmm.sim.paper import PaperBroker

log = logging.getLogger(__name__)


class WsSource:
    """Anything with an ``events()`` async iterator of websocket events."""

    def events(self) -> AsyncIterator[WsEvent]:  # pragma: no cover - protocol
        raise NotImplementedError


@dataclass
class EngineStats:
    spx_ticks: int = 0
    book_updates: int = 0
    requotes: int = 0
    stale_pulls: int = 0
    stop_reason: str = ""


@dataclass
class Engine:
    market: MarketSpec
    spx: SpxFeed
    ws: Any  # WsSource
    oms: OrderManager
    profile: StrategyProfile
    pricing: PricingParams = field(default_factory=PricingParams)
    stale_seconds: float = 10.0
    clock: Callable[[], float] = time.time
    paper: PaperBroker | None = None
    heartbeat: float = 1.0
    stop_before_close: float = 0.0
    stats: EngineStats = field(default_factory=EngineStats)

    spot: float | None = None
    spot_seen: float | None = None
    book: OrderBook | None = None
    book_ready: bool = False
    _pulled: bool = False

    async def run(self, max_seconds: float | None = None) -> EngineStats:
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        started = self.clock()

        async def pump_spx() -> None:
            async for tick in self.spx.ticks():
                await queue.put(("spx", tick))
            await queue.put(("end", "spx feed ended"))

        async def pump_ws() -> None:
            async for ev in self.ws.events():
                await queue.put(("ws", ev))
            await queue.put(("end", "websocket ended"))

        async def beat() -> None:
            while True:
                await asyncio.sleep(self.heartbeat)
                await queue.put(("beat", None))

        tasks = [asyncio.create_task(c) for c in (pump_spx(), pump_ws(), beat())]
        try:
            while True:
                kind, item = await queue.get()
                trigger = self._on(kind, item)
                while not queue.empty():  # coalesce bursts into one requote
                    kind2, item2 = queue.get_nowait()
                    t2 = self._on(kind2, item2)
                    if t2 == "end":
                        trigger = "end"
                        item = item2
                        break
                    trigger = t2 or trigger
                if trigger == "end":
                    self.stats.stop_reason = str(item)
                    break
                for fill in self._take_fills():
                    self.oms.handle_fill(fill)
                now = self.clock()
                if now >= self.market.close_ts - self.stop_before_close:
                    self.stats.stop_reason = "market close"
                    break
                if max_seconds is not None and now - started >= max_seconds:
                    self.stats.stop_reason = "duration reached"
                    break
                if self.oms.halted:
                    self.stats.stop_reason = f"halted: {self.oms.halt_reason}"
                    break
                await self._step(trigger)
        finally:
            for t in tasks:
                t.cancel()
            for t in tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
            await self.oms.cancel_all()
            log.info("engine stopped", extra={"reason": self.stats.stop_reason})
        return self.stats

    # --- state updates ---------------------------------------------------------------------

    _fills: list[FillMsg] = field(default_factory=list)

    def _take_fills(self) -> list[FillMsg]:
        out, self._fills = self._fills, []
        return out

    def _on(self, kind: str, item: Any) -> str | None:
        if kind == "end":
            return "end"
        if kind == "spx":
            tick: SpxTick = item
            self.spot = tick.price
            self.spot_seen = self.clock()
            self.stats.spx_ticks += 1
            return "spot"
        if kind == "ws":
            if isinstance(item, BookUpdate):
                if item.ticker != self.market.ticker:
                    return None
                self.book = item.book
                self.book_ready = True
                self.stats.book_updates += 1
                if self.paper is not None:
                    self._fills.extend(self.paper.on_book(item.book))
                return "book"
            if isinstance(item, FillMsg):
                if item.ticker == self.market.ticker:
                    self._fills.append(item)
                return "fill"
            if isinstance(item, (Disconnected, Resyncing)):
                log.warning("book unavailable: %s", item.reason)
                self.book_ready = False
                return "pull"
        return "beat" if kind == "beat" else None

    # --- quoting ---------------------------------------------------------------------------

    def _params(self, trigger: str) -> QuoteParams:
        return self.profile.on_spot if trigger == "spot" else self.profile.on_book

    async def _pull(self, why: str) -> None:
        if not self._pulled:
            log.warning("pulling quotes: %s", why)
            await self.oms.cancel_all()
            self._pulled = True

    async def _step(self, trigger: str | None) -> None:
        now = self.clock()
        if self.spot is None or self.spot_seen is None:
            return
        if now - self.spot_seen > self.stale_seconds:
            if not self._pulled:
                self.stats.stale_pulls += 1
            await self._pull("stale SPX data")
            return
        if not self.book_ready or self.book is None:
            await self._pull("order book not ready")
            return
        if self.profile.require_two_sided_book and not self.book.two_sided:
            return
        if trigger not in ("spot", "book", "fill"):
            return
        try:
            fair = band_probability(
                self.spot,
                self.market.lower,
                self.market.upper,
                self.market.close_ts - now,
                self.pricing,
            )
        except ValueError:
            return
        q = quote(
            fair, self.oms.position, self.book.best_bid, self.book.best_ask, self._params(trigger)
        )
        self.oms.mark = fair * 100
        self._pulled = False
        self.stats.requotes += 1
        await self.oms.sync(q)


class FillsCsv:
    """Appends every fill, with running position and marked P&L, to ``fills.csv``."""

    FIELDS = ("ts_ms", "order_id", "side", "price", "count", "position", "pnl")

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(path, "w", newline="")  # noqa: SIM115
        self._w = csv.writer(self._fh)
        self._w.writerow(self.FIELDS)
        self._fh.flush()

    def __call__(self, rec: FillRecord) -> None:
        self._w.writerow(
            [
                rec.ts_ms,
                rec.order_id,
                rec.side.value,
                rec.price,
                rec.count,
                rec.position,
                f"{rec.pnl:.4f}",
            ]
        )
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()
