"""Use a secondary feed while the primary is silent or failing."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable

from kmm.feeds import SpxFeed, SpxTick

log = logging.getLogger(__name__)


class FallbackFeed:
    """Forward primary ticks; forward secondary ticks only when the primary has produced
    nothing for ``stale_after`` seconds (or has failed)."""

    def __init__(
        self,
        primary: SpxFeed,
        secondary: SpxFeed,
        *,
        stale_after: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.primary = primary
        self.secondary = secondary
        self.stale_after = stale_after
        self._clock = clock
        self._last_primary = -float("inf")
        self.primary_failed = False

    def _primary_live(self) -> bool:
        return not self.primary_failed and self._clock() - self._last_primary < self.stale_after

    async def ticks(self) -> AsyncIterator[SpxTick]:
        queue: asyncio.Queue[tuple[str, SpxTick | None]] = asyncio.Queue()

        async def pump(name: str, feed: SpxFeed) -> None:
            try:
                async for tick in feed.ticks():
                    await queue.put((name, tick))
            except Exception as exc:
                log.warning("%s feed failed: %s", name, exc)
            await queue.put((name, None))

        tasks = [
            asyncio.create_task(pump("primary", self.primary)),
            asyncio.create_task(pump("secondary", self.secondary)),
        ]
        done = set()
        try:
            while len(done) < 2:
                name, tick = await queue.get()
                if tick is None:
                    done.add(name)
                    if name == "primary":
                        self.primary_failed = True
                    continue
                if name == "primary":
                    self._last_primary = self._clock()
                    yield tick
                elif not self._primary_live():
                    yield tick
        finally:
            for t in tasks:
                t.cancel()
            for t in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await t
