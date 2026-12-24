from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Protocol
from zoneinfo import ZoneInfo

TAIPEI_TZ = ZoneInfo("Asia/Taipei")


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FixedClock:
    def __init__(self, current: datetime) -> None:
        self._current = CampusTime.ensure_utc(current)

    def now(self) -> datetime:
        return self._current


class CampusTime:
    TZ = TAIPEI_TZ

    @staticmethod
    def ensure_utc(dt: datetime) -> datetime:
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValueError("datetime 必須包含時區資訊（不接受 naive datetime）。")
        return dt.astimezone(timezone.utc)

    @staticmethod
    def to_taipei(dt: datetime) -> datetime:
        return CampusTime.ensure_utc(dt).astimezone(TAIPEI_TZ)

    @staticmethod
    def local_date(dt: datetime) -> date:
        return CampusTime.to_taipei(dt).date()

    @staticmethod
    def make_taipei_datetime(d: date, hour: int, minute: int = 0) -> datetime:
        if not (0 <= minute <= 59):
            raise ValueError(f"minute 必須介於 0..59，收到 {minute}")
        if hour == 24:
            if minute != 0:
                raise ValueError("hour=24 時 minute 必須為 0")
            next_day = d + timedelta(days=1)
            local_dt = datetime(next_day.year, next_day.month, next_day.day, 0, 0, tzinfo=TAIPEI_TZ)
        elif 0 <= hour <= 23:
            local_dt = datetime(d.year, d.month, d.day, hour, minute, tzinfo=TAIPEI_TZ)
        else:
            raise ValueError(f"hour 必須介於 0..24，收到 {hour}")
        return local_dt.astimezone(timezone.utc)

    @staticmethod
    def taipei_day_bounds(d: date) -> tuple[datetime, datetime]:
        start_utc = CampusTime.make_taipei_datetime(d, 0, 0)
        end_utc = CampusTime.make_taipei_datetime(d, 24, 0)
        return start_utc, end_utc