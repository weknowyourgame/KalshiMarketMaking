"""Backtest driver: replays a recorded day through the shared pricing/quoting core."""

from __future__ import annotations

import csv
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from kmm.book import Side
from kmm.model.pricing import PricingParams, band_probability
from kmm.model.quoting import PROFILES, QuoteParams, StrategyProfile, quote
from kmm.sim.data import BookEvent, Event, SpotTick, load_events
from kmm.sim.exchange import Fill, SimExchange


@dataclass(frozen=True, slots=True)
class Snapshot:
    time: str
    pnl: float
    position: int
    spot: float


@dataclass
class BacktestResult:
    final_pnl: float
    final_position: int
    final_spot: float
    resolved_yes: bool
    fills: list[Fill]
    timeline: list[Snapshot] = field(repr=False)
    sim_errors: int = 0

    @property
    def contracts_traded(self) -> int:
        return sum(f.count for f in self.fills)

    def write_timeline(self, path: str | Path) -> None:
        with open(path, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["time", "pnl", "position", "spot"])
            for s in self.timeline:
                w.writerow([s.time, f"{s.pnl:.2f}", s.position, s.spot])

    def write_fills(self, path: str | Path) -> None:
        with open(path, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["ts", "side", "price", "count", "resting"])
            for f in self.fills:
                w.writerow([f.ts, f.side.value, f.price, f.count, int(f.resting)])


def default_band(first_spot: float, width: int = 50) -> tuple[int, int]:
    """The ``width``-point band containing ``first_spot`` (e.g. 4079.39 -> (4050, 4100))."""
    low = int(first_spot / width) * width
    return low, low + width


def run_backtest(
    events: Sequence[Event] | str | Path,
    *,
    lower: float,
    upper: float,
    close_ts: float,
    profile: StrategyProfile | str = "default",
    pricing: PricingParams = PricingParams(),
    latency: float = 0.0,
) -> BacktestResult:
    """Replay ``events`` and quote the ``[lower, upper)`` band that settles at ``close_ts``.

    The contract settles YES when ``lower <= spot <= upper - 0.01`` (index levels are quoted
    to the cent).
    """
    if isinstance(events, (str, Path)):
        events = load_events(events)
    if isinstance(profile, str):
        profile = PROFILES[profile]

    ex = SimExchange(band_low=lower, band_high=upper - 0.01, latency=latency)
    timeline: list[Snapshot] = []

    def requote(params: QuoteParams) -> None:
        if ex.spot <= 0:
            return
        book = ex.book
        if profile.require_two_sided_book and not book.two_sided:
            return
        seconds = close_ts - ex.now
        if seconds <= 0:
            return
        try:
            fair = band_probability(ex.spot, lower, upper, seconds, pricing)
        except ValueError:
            return
        if math.isnan(fair):
            return
        q = quote(fair, ex.position, book.best_bid, book.best_ask, params)
        try:
            ex.submit(Side.BID, q.bid, q.bid_size)
            ex.submit(Side.ASK, q.ask, q.ask_size)
        except (KeyError, ValueError):
            # A failed action abandons the rest of this requote (reference behaviour).
            ex.errors += 1

    n = len(events)
    for i, ev in enumerate(events):
        ex.advance(ev.ts)
        if isinstance(ev, SpotTick):
            ex.spot = ev.price
            pnl = ex.account.pnl(ex.in_band())
            if pnl != ex.pnl:
                ex.pnl = pnl
                timeline.append(Snapshot(ev.time, pnl, ex.position, ex.spot))
            requote(profile.on_spot)
        elif isinstance(ev, BookEvent):
            ex.apply(ev.side, ev.price, ev.volume, insert=ev.insert)
            # Book events sharing a timestamp are one update: requote after the last one.
            if i + 1 < n and events[i + 1].time == ev.time:
                continue
            timeline.append(Snapshot(ev.time, ex.pnl, ex.position, ex.spot))
            requote(profile.on_book)

    resolved_yes = ex.in_band()
    return BacktestResult(
        final_pnl=ex.account.pnl(resolved_yes),
        final_position=ex.position,
        final_spot=ex.spot,
        resolved_yes=resolved_yes,
        fills=ex.fills,
        timeline=timeline,
        sim_errors=ex.errors,
    )
