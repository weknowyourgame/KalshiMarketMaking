"""Find the band contract to quote from Kalshi's events API.

The S&P 500 daily range series (``KXINX`` by default) lists one event per session, e.g.
``KXINX-26DEC07H1600``, with contiguous ``between`` markets carrying ``floor_strike`` and
``cap_strike``. Market tickers are read from the API, never assembled from strings.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol

from kmm.clock import ny_date


class NoMarketFound(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class MarketSpec:
    ticker: str
    event_ticker: str
    lower: float
    upper: float
    close_ts: float

    @property
    def width(self) -> float:
        return self.upper - self.lower


def _close_ts(market: dict[str, Any]) -> float:
    return datetime.fromisoformat(market["close_time"].replace("Z", "+00:00")).timestamp()


def band_markets(event: dict[str, Any]) -> list[MarketSpec]:
    out = []
    for m in event.get("markets") or []:
        if m.get("strike_type") != "between":
            continue
        if m.get("floor_strike") is None or m.get("cap_strike") is None:
            continue
        if m.get("status") not in (None, "active", "open", "initialized"):
            continue
        out.append(
            MarketSpec(
                ticker=m["ticker"],
                event_ticker=m.get("event_ticker") or event["event_ticker"],
                lower=float(m["floor_strike"]),
                upper=float(m["cap_strike"]),
                close_ts=_close_ts(m),
            )
        )
    return sorted(out, key=lambda s: s.lower)


def select_market(events: Iterable[dict[str, Any]], spot: float, day: date) -> MarketSpec:
    """The band containing ``spot`` in the event that closes on ``day`` (New York date)."""
    candidates = [s for e in events for s in band_markets(e) if ny_date(s.close_ts) == day]
    if not candidates:
        raise NoMarketFound(f"no open band markets closing on {day}")
    for spec in candidates:
        if spec.lower <= spot <= spec.upper:
            return spec
    raise NoMarketFound(
        f"spot {spot} outside listed bands {candidates[0].lower}..{candidates[-1].upper}"
    )


class EventSource(Protocol):
    async def get_events(self, series_ticker: str) -> list[dict]: ...


async def discover_market(
    rest: EventSource, series_ticker: str, spot: float, day: date
) -> MarketSpec:
    return select_market(await rest.get_events(series_ticker), spot, day)
