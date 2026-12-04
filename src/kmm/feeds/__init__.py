"""SPX price feeds. Every feed is an async iterator of ``SpxTick``."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class SpxTick:
    ts: float
    price: float


class SpxFeed(Protocol):
    def ticks(self) -> AsyncIterator[SpxTick]: ...
