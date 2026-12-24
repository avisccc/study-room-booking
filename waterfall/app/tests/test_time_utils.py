from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from app.time_utils import CampusTime, FixedClock, SystemClock


def test_clocks_return_utc_aware() -> None:
    sys_now = SystemClock().now()
    assert sys_now.tzinfo is not None
    assert sys_now.utcoffset() == timezone.utc.utcoffset(sys_now)

    fixed = datetime(2026, 12, 24, 16, 30, tzinfo=timezone.utc)
    assert FixedClock(fixed).now() == fixed


def test_ensure_utc_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError):
        CampusTime.ensure_utc(datetime(2026, 12, 24, 10, 0))


def test_taipei_date_and_midnight_bounds() -> None:
    # 2026-12-24 16:00 UTC == 2026-12-25 00:00 Asia/Taipei
    utc_dt = datetime(2026, 12, 24, 16, 0, tzinfo=timezone.utc)
    assert CampusTime.local_date(utc_dt) == date(2026, 12, 25)
    assert CampusTime.make_taipei_datetime(date(2026, 12, 24), 24, 0) == utc_dt

    start_utc, end_utc = CampusTime.taipei_day_bounds(date(2026, 12, 25))
    assert start_utc == utc_dt
    assert end_utc == datetime(2026, 12, 25, 16, 0, tzinfo=timezone.utc)


def test_make_taipei_datetime_validation() -> None:
    with pytest.raises(ValueError):
        CampusTime.make_taipei_datetime(date(2026, 12, 25), 24, 30)
    with pytest.raises(ValueError):
        CampusTime.make_taipei_datetime(date(2026, 12, 25), 25, 0)