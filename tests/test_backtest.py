from datetime import date
from pathlib import Path

import pytest

from kmm.clock import session_close
from kmm.sim.backtest import default_band, run_backtest
from kmm.sim.data import BookEvent, SpotTick, load_events

DATA = Path(__file__).resolve().parents[1] / "data"

# Reference values: (file, day, final P&L in dollars, final position)
REFERENCE = [
    ("apr-10-combined.csv", date(2023, 4, 10), -3.2200000000002547, -40),
    ("apr-13-combined.csv", date(2023, 4, 13), 15.999999999999432, 40),
    ("apr-14-combined.csv", date(2023, 4, 14), 17.45000000000006, 40),
]


def _run(name: str, day: date, **kw):
    events = load_events(DATA / name)
    first = next(e for e in events if isinstance(e, SpotTick))
    lower, upper = default_band(first.price)
    return run_backtest(
        events, lower=lower, upper=upper, close_ts=session_close(day).timestamp(), **kw
    )


@pytest.mark.parametrize(("name", "day", "pnl", "position"), REFERENCE)
def test_reference_pnl_with_zero_latency(name, day, pnl, position) -> None:
    r = _run(name, day, profile="reference", latency=0.0)
    assert r.final_pnl == pytest.approx(pnl, abs=1e-9)
    assert r.final_position == position
    assert r.sim_errors == 0


def test_latency_changes_fills_but_runs() -> None:
    name, day, *_ = REFERENCE[0]
    base = _run(name, day, profile="reference")
    slow = _run(name, day, profile="reference", latency=0.5)
    assert slow.fills != base.fills
    again = _run(name, day, profile="reference", latency=0.5)
    assert again.final_pnl == slow.final_pnl  # deterministic


def test_default_profile_runs() -> None:
    name, day, *_ = REFERENCE[1]
    r = _run(name, day)
    assert abs(r.final_position) <= 30
    assert r.contracts_traded > 0


def test_loader() -> None:
    events = load_events(DATA / "apr-10-combined.csv")
    assert isinstance(events[0], SpotTick)
    assert events[0].price == pytest.approx(4079.3899)
    book = next(e for e in events if isinstance(e, BookEvent))
    assert (book.price, book.volume, book.insert) == (65, 2, True)
    assert default_band(4079.39) == (4050, 4100)


def test_outputs(tmp_path) -> None:
    name, day, *_ = REFERENCE[2]
    r = _run(name, day, profile="reference")
    r.write_timeline(tmp_path / "t.csv")
    r.write_fills(tmp_path / "f.csv")
    assert (tmp_path / "f.csv").read_text().count("\n") == len(r.fills) + 1
