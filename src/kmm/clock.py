"""Session times in New York time, independent of the machine's time zone."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")
SESSION_OPEN = time(9, 30)
SESSION_CLOSE = time(16, 0)


def session_open(day: date) -> datetime:
    return datetime.combine(day, SESSION_OPEN, tzinfo=NEW_YORK)


def session_close(day: date) -> datetime:
    """16:00 America/New_York on ``day`` as an aware datetime (DST handled by zoneinfo)."""
    return datetime.combine(day, SESSION_CLOSE, tzinfo=NEW_YORK)


def ny_date(ts: float) -> date:
    return datetime.fromtimestamp(ts, NEW_YORK).date()


def next_weekday(day: date) -> date:
    """Next Monday-Friday on or after ``day`` (exchange holidays are not modelled)."""
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day
