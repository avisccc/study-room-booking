from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.services.time_slot import TimeSlot

TAIPEI = ZoneInfo("Asia/Taipei")
START = datetime(2026, 12, 31, 10, tzinfo=TAIPEI).astimezone(timezone.utc)


def slot(start, end):
    return TimeSlot.create(start, end, campus_tz=TAIPEI)


@pytest.mark.parametrize("hours", [1, 2, 3, 4])
def test_whole_hour_durations(hours):
    assert slot(START, START + timedelta(hours=hours)).hours_by_date() == {
        date(2026, 12, 31): hours
    }


@pytest.mark.parametrize("hours", [-1, 0, 5])
def test_reject_invalid_duration(hours):
    with pytest.raises(ValueError):
        slot(START, START + timedelta(hours=hours))


@pytest.mark.parametrize("offset", [
    timedelta(minutes=30), timedelta(seconds=1), timedelta(microseconds=1)
])
def test_both_endpoints_must_be_on_the_hour(offset):
    end = START + timedelta(hours=2)
    with pytest.raises(ValueError):
        slot(START + offset, end + offset)
    with pytest.raises(ValueError):
        slot(START + offset, end)
    with pytest.raises(ValueError):
        slot(START, end + offset)


def test_reject_naive_endpoints_even_on_direct_construction():
    end = START + timedelta(hours=1)
    with pytest.raises(ValueError):
        TimeSlot(START.replace(tzinfo=None), end, campus_tz=TAIPEI)
    with pytest.raises(ValueError):
        slot(START, end.replace(tzinfo=None))


@pytest.mark.parametrize(("start", "end", "overlaps"), [
    (-2, 0, False), (2, 3, False), (3, 4, False),
    (-1, 1, True), (1, 3, True), (0, 2, True), (0, 1, True), (-1, 3, True),
])
def test_half_open_overlap_is_symmetric(start, end, overlaps):
    first = slot(START, START + timedelta(hours=2))
    second = slot(START + timedelta(hours=start), START + timedelta(hours=end))
    assert first.overlaps(second) is overlaps
    assert second.overlaps(first) is overlaps


def test_taipei_midnight_and_24_hour_end():
    midnight = datetime(2026, 12, 31, 16, tzinfo=timezone.utc)
    start = midnight - timedelta(hours=1)
    assert slot(start, midnight).hours_by_date() == {date(2026, 12, 31): 1}
    assert slot(start, midnight + timedelta(hours=3)).hours_by_date() == {
        date(2026, 12, 31): 1,
        date(2027, 1, 1): 3,
    }
