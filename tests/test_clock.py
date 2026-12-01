from datetime import date

from kmm.clock import next_weekday, ny_date, session_close, session_open


def test_session_close_is_new_york_time() -> None:
    # EDT (UTC-4)
    assert session_close(date(2023, 4, 10)).timestamp() == 1681156800
    assert session_close(date(2023, 4, 13)).timestamp() == 1681416000
    assert session_close(date(2023, 4, 14)).timestamp() == 1681502400
    assert session_open(date(2023, 4, 10)).timestamp() == 1681133400
    # EST (UTC-5)
    assert session_close(date(2026, 12, 7)).isoformat() == "2026-12-07T16:00:00-05:00"


def test_ny_date_and_weekday() -> None:
    # 2023-04-11 02:00 UTC is still Apr 10 in New York
    assert ny_date(1681178400) == date(2023, 4, 10)
    assert next_weekday(date(2026, 12, 5)) == date(2026, 12, 7)
    assert next_weekday(date(2026, 12, 7)) == date(2026, 12, 7)
