"""Loader for recorded trading days (``data/apr-*-combined.csv``).

Each row is either an SPX tick (``Instrument == 0``, ``Price`` = index level) or a Kalshi book
event (``Instrument == 1``) with ``Operation`` Insert/Cancel, ``Side`` A/B, ``Volume`` and
``Price`` in hundredths of a cent (``6500.0`` = 65c).
"""

from __future__ import annotations

import csv
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from kmm.book import Side


@dataclass(frozen=True, slots=True)
class SpotTick:
    time: str
    ts: float
    price: float


@dataclass(frozen=True, slots=True)
class BookEvent:
    time: str
    ts: float
    side: Side
    insert: bool
    price: int
    volume: int


Event = SpotTick | BookEvent


def parse_ts(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def load_events(path: str | Path) -> list[Event]:
    return list(iter_events(path))


def iter_events(path: str | Path) -> Iterator[Event]:
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            time = row["Time"]
            ts = parse_ts(time)
            instrument = int(float(row["Instrument"]))
            if instrument == 0:
                yield SpotTick(time, ts, float(row["Price"]))
            elif instrument == 1:
                op = row["Operation"]
                if op not in ("Insert", "Cancel"):
                    continue
                yield BookEvent(
                    time=time,
                    ts=ts,
                    side=Side.ASK if row["Side"] == "A" else Side.BID,
                    insert=op == "Insert",
                    price=int(float(row["Price"]) / 100),
                    volume=int(float(row["Volume"])),
                )
