"""One order book for every mode.

Kalshi publishes two bid ladders: YES bids and NO bids. A NO bid at ``p`` is economically a
YES ask at ``100 - p``. ``OrderBook`` stores the conventional view (bids/asks on YES, integer
cents) and offers parsers for Kalshi's websocket/REST payloads, which carry prices as dollar
strings (``"0.5600"``) and sizes as fixed-point strings (``"10.00"``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from enum import StrEnum
from typing import Any


class Side(StrEnum):
    BID = "bid"
    ASK = "ask"

    @property
    def opposite(self) -> Side:
        return Side.ASK if self is Side.BID else Side.BID


def dollars_to_cents(value: str | float | int) -> int:
    """``"0.5600"`` -> ``56``. Sub-cent prices are rounded half-even to a cent."""
    d = Decimal(str(value)) * 100
    return int(d.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def cents_to_dollars(cents: int) -> str:
    """``56`` -> ``"0.5600"`` (the format the order API expects)."""
    return f"{Decimal(cents) / 100:.4f}"


def parse_count(value: str | float | int) -> int:
    """Fixed-point count string (``"10.00"``) -> whole contracts (truncated toward zero)."""
    return int(Decimal(str(value)))


@dataclass
class OrderBook:
    """Price level -> resting size, on the YES contract, in cents."""

    bids: dict[int, int] = field(default_factory=dict)
    asks: dict[int, int] = field(default_factory=dict)

    def levels(self, side: Side) -> dict[int, int]:
        return self.bids if side is Side.BID else self.asks

    @property
    def best_bid(self) -> int | None:
        return max(self.bids) if self.bids else None

    @property
    def best_ask(self) -> int | None:
        return min(self.asks) if self.asks else None

    @property
    def two_sided(self) -> bool:
        return bool(self.bids) and bool(self.asks)

    def size_at(self, side: Side, price: int) -> int:
        return self.levels(side).get(price, 0)

    def clear(self) -> None:
        self.bids.clear()
        self.asks.clear()

    def change(self, side: Side, price: int, delta: int, *, drop_zero: bool = True) -> int:
        """Add ``delta`` (may be negative) at ``price``; returns the new level size.

        With ``drop_zero`` a level that ends at exactly 0 is removed. Levels are never
        allowed below 0 (a negative result is clamped and dropped).
        """
        book = self.levels(side)
        new = book.get(price, 0) + delta
        if new < 0:
            new = 0
        if new == 0 and drop_zero:
            book.pop(price, None)
        else:
            book[price] = new
        return new

    def set_snapshot(
        self, bids: Iterable[tuple[int, int]], asks: Iterable[tuple[int, int]]
    ) -> None:
        self.clear()
        for p, q in bids:
            if q > 0:
                self.bids[p] = self.bids.get(p, 0) + q
        for p, q in asks:
            if q > 0:
                self.asks[p] = self.asks.get(p, 0) + q

    # --- Kalshi payloads -------------------------------------------------------------------

    def apply_kalshi_snapshot(self, msg: Mapping[str, Any]) -> None:
        """Apply an ``orderbook_snapshot`` ``msg`` (or a REST ``orderbook_fp`` body).

        Accepts ``yes_dollars_fp``/``no_dollars_fp`` (websocket) and ``yes_dollars``/
        ``no_dollars`` (REST). Missing keys mean an empty side.
        """
        yes = msg.get("yes_dollars_fp", msg.get("yes_dollars")) or []
        no = msg.get("no_dollars_fp", msg.get("no_dollars")) or []
        self.set_snapshot(
            ((dollars_to_cents(p), parse_count(q)) for p, q in yes),
            ((100 - dollars_to_cents(p), parse_count(q)) for p, q in no),
        )

    def apply_kalshi_delta(self, msg: Mapping[str, Any]) -> None:
        """Apply an ``orderbook_delta`` msg (``side``, ``price_dollars``, ``delta_fp``)."""
        price = dollars_to_cents(msg["price_dollars"])
        delta = parse_count(msg["delta_fp"])
        if msg["side"] == "yes":
            self.change(Side.BID, price, delta)
        elif msg["side"] == "no":
            self.change(Side.ASK, 100 - price, delta)
        else:
            raise ValueError(f"unknown book side {msg['side']!r}")


class SequenceGap(Exception):
    """A websocket message arrived out of sequence; the book must be resynced."""


@dataclass
class SequenceTracker:
    """Checks that ``seq`` increases by exactly 1 per subscription id."""

    last: dict[int, int] = field(default_factory=dict)

    def reset(self, sid: int | None = None) -> None:
        if sid is None:
            self.last.clear()
        else:
            self.last.pop(sid, None)

    def check(self, sid: int, seq: int, *, snapshot: bool = False) -> None:
        """Record ``seq``; a snapshot restarts the count. Raises ``SequenceGap`` on a gap."""
        prev = self.last.get(sid)
        if not snapshot and prev is not None and seq != prev + 1:
            self.last.pop(sid, None)
            raise SequenceGap(f"sid {sid}: expected seq {prev + 1}, got {seq}")
        if not snapshot and prev is None:
            raise SequenceGap(f"sid {sid}: delta seq {seq} before any snapshot")
        self.last[sid] = seq
