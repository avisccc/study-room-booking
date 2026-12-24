from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo

_HOUR = timedelta(hours=1)


@dataclass(frozen=True)
class TimeSlot:
    """FR-12、13、15：以 UTC 保存 [start, end)，由呼叫端注入 CampusTime.TZ。"""

    start: datetime
    end: datetime
    campus_tz: tzinfo = field(kw_only=True, repr=False)

    @classmethod
    def create(cls, start: datetime, end: datetime, *, campus_tz: tzinfo) -> TimeSlot:
        return cls(start, end, campus_tz=campus_tz)

    def __post_init__(self) -> None:
        for instant in (self.start, self.end):
            if instant.utcoffset() != timedelta(0):
                raise ValueError("起訖時間須為帶時區的 UTC 時間")
            local = instant.astimezone(self.campus_tz)
            if local.minute or local.second or local.microsecond:
                raise ValueError("起訖時間須為整點")
        if self.end <= self.start:
            raise ValueError("結束時間須晚於開始時間")
        if not _HOUR <= self.end - self.start <= 4 * _HOUR:
            raise ValueError("預約時長須為 1 至 4 小時")

    def overlaps(self, other: TimeSlot) -> bool:
        return self.start < other.end and other.start < self.end

    def hours_by_date(self) -> Counter[date]:
        # 每段恰為一小時，以該段起點歸日，24:00 結束不另計隔日。
        return Counter(
            (self.start + i * _HOUR).astimezone(self.campus_tz).date()
            for i in range((self.end - self.start) // _HOUR)
        )
