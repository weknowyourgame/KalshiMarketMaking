"""Replay SPX ticks from a recorded day or any sequence of ticks."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from pathlib import Path

from kmm.feeds import SpxTick
from kmm.sim.data import SpotTick, iter_events


class ReplayFeed:
    """Yields recorded ticks. ``speed`` > 0 replays in (scaled) real time; 0 = no waiting."""

    def __init__(
        self,
        ticks: Iterable[SpxTick],
        *,
        speed: float = 0.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ticks = ticks
        self.speed = speed
        self._sleep = sleep
        self._clock = clock

    @classmethod
    def from_csv(cls, path: str | Path, **kw: object) -> ReplayFeed:
        ticks = (SpxTick(e.ts, e.price) for e in iter_events(path) if isinstance(e, SpotTick))
        return cls(ticks, **kw)  # type: ignore[arg-type]

    async def ticks(self) -> AsyncIterator[SpxTick]:
        first_ts: float | None = None
        start = self._clock()
        for tick in self._ticks:
            if self.speed > 0:
                if first_ts is None:
                    first_ts = tick.ts
                due = (tick.ts - first_ts) / self.speed
                wait = due - (self._clock() - start)
                if wait > 0:
                    await self._sleep(wait)
            yield tick
