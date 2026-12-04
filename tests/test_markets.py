import json
from datetime import date
from pathlib import Path

import pytest

from kmm.markets import NoMarketFound, band_markets, discover_market, select_market

FIX = Path(__file__).parent / "fixtures"


def _events() -> list[dict]:
    return [
        *json.loads((FIX / "events_page1.json").read_text())["events"],
        *json.loads((FIX / "events_page2.json").read_text())["events"],
    ]


def test_band_markets_only_between() -> None:
    specs = band_markets(_events()[0])
    assert [s.ticker[-5:] for s in specs] == ["B7062", "B7087", "B7112"]
    assert specs[0].lower == 7050 and specs[0].upper == pytest.approx(7074.9999)
    assert specs[0].close_ts == 1796677200  # 2026-12-07 21:00 UTC


def test_select_market_by_day_and_spot() -> None:
    spec = select_market(_events(), 7080.5, date(2026, 12, 7))
    assert spec.ticker == "KXINX-26DEC07H1600-B7087"
    assert spec.event_ticker == "KXINX-26DEC07H1600"
    spec = select_market(_events(), 7080.5, date(2026, 12, 8))
    assert spec.ticker == "KXINX-26DEC08H1600-B7087"
    # calling twice gives the same ticker: nothing is mutated
    assert select_market(_events(), 7080.5, date(2026, 12, 8)) == spec


def test_select_market_errors() -> None:
    with pytest.raises(NoMarketFound):
        select_market(_events(), 7080.5, date(2026, 12, 9))
    with pytest.raises(NoMarketFound):
        select_market(_events(), 9000.0, date(2026, 12, 7))


async def test_discover_market() -> None:
    class Src:
        async def get_events(self, series_ticker: str) -> list[dict]:
            assert series_ticker == "KXINX"
            return _events()

    spec = await discover_market(Src(), "KXINX", 7100.0, date(2026, 12, 7))
    assert spec.ticker.endswith("B7112")
