from collections import defaultdict
from contextlib import closing
from datetime import datetime, date, time, timedelta

from db_backend import connect
from devices import DEVICES


DEVICE_NAMES = {
    "light": "照明",
    "air_conditioner": "空調",
    "door": "門禁",
    "power": "電源",
}


def hours(seconds):
    return round(seconds / 3600, 2)


def overlap_seconds(start, end, lower, upper):
    left = max(start, lower)
    right = min(end, upper)
    return max(0, (right - left).total_seconds())


def history_start(db_path, today):
    with closing(connect(db_path)) as db:
        booking = db.execute("""
            SELECT MIN(slot_date)
            FROM reservations
        """).fetchone()[0]

        device = db.execute("""
            SELECT MIN(occurred_at)
            FROM device_logs
        """).fetchone()[0]

    days = [today]

    if booking:
        days.append(date.fromisoformat(booking))

    if device:
        days.append(datetime.fromisoformat(device).date())

    return min(days)


def build_report(db_path, start_day, end_day, now):

    if not isinstance(start_day, date):
        raise ValueError("開始日期無效。")

    if not isinstance(end_day, date):
        raise ValueError("結束日期無效。")

    if start_day > end_day:
        raise ValueError("開始日期不可晚於結束日期。")

    if end_day > now.date():
        raise ValueError("統計日期不可包含未來日期。")

    lower = datetime.combine(start_day, time.min)
    upper = min(
        datetime.combine(end_day + timedelta(days=1), time.min),
        now
    )

    total_bookings = 0
    cancelled = 0
    checked_in = 0
    no_show = 0
    unresolved = 0

    scheduled_seconds = 0
    actual_seconds = 0

    room_usage = defaultdict(float)
    room_bookings = defaultdict(int)
    room_devices = defaultdict(float)

    hourly = [0.0] * 24

    heatmap = [
        [0.0] * 24 for _ in range(7)
    ]

    complete_upper = upper.replace(
        minute=0, second=0, microsecond=0
    )

    completed_heat = [
        [0.0] * 24 for _ in range(7)
    ]

    trend = defaultdict(float)
    monthly = (end_day - start_day).days >= 90

    device_seconds = {
        device: 0.0 for device in DEVICES
    }

    with closing(connect(db_path)) as db:

        bookings = db.execute("""
            SELECT r.id, r.room, r.slot_date,
                   r.start_time, r.end_time,
                   r.cancelled_at, c.checked_at,
                   o.outcome, o.recorded_at
            FROM reservations r
            LEFT JOIN check_ins c
                ON c.reservation_id = r.id
            LEFT JOIN reservation_outcomes o
                ON o.booking_id = r.id
            WHERE r.slot_date >= ?
              AND r.slot_date <= ?
            ORDER BY r.slot_date, r.start_time
        """, (
            start_day.isoformat(),
            end_day.isoformat()
        )).fetchall()

        logs = db.execute("""
            SELECT room, device, action, occurred_at
            FROM device_logs
            WHERE occurred_at < ?
            ORDER BY occurred_at, id
        """, (upper.isoformat(),)).fetchall()

        rooms = db.execute("""
            SELECT room FROM room_status
            UNION
            SELECT room FROM room_profiles
        """).fetchall()

    room_names = {row[0] for row in rooms}

    # 預約、報到及使用時間統計
    for row in bookings:

        (
            key, room, day, start, end,
            cancelled_at, checked_at,
            outcome, recorded_at
        ) = row

        booking_start = datetime.fromisoformat(
            f"{day}T{start}"
        )

        booking_end = datetime.fromisoformat(
            f"{day}T{end}"
        )

        if booking_start >= upper:
            continue

        room_names.add(room)
        total_bookings += 1

        if cancelled_at:
            cancelled += 1
            continue

        room_bookings[room] += 1

        scheduled_seconds += overlap_seconds(
            booking_start, booking_end, lower, upper
        )

        if outcome == "未到場":
            no_show += 1
            continue

        if not checked_at:
            unresolved += 1
            continue

        checked_in += 1

        actual_start = max(
            booking_start,
            datetime.fromisoformat(checked_at),
            lower
        )

        actual_end = min(booking_end, upper)

        if outcome == "已完成" and recorded_at:
            actual_end = min(
                actual_end,
                datetime.fromisoformat(recorded_at)
            )

        duration = max(
            0,
            (actual_end - actual_start).total_seconds()
        )

        actual_seconds += duration
        room_usage[room] += duration

        # 將使用區間切分至各小時
        cursor = actual_start

        while cursor < actual_end:

            next_hour = cursor.replace(
                minute=0, second=0, microsecond=0
            ) + timedelta(hours=1)

            boundary = min(next_hour, actual_end)

            seconds = (
                boundary - cursor
            ).total_seconds()

            hourly[cursor.hour] += seconds

            heatmap[cursor.weekday()][cursor.hour] += seconds

            completed_seconds = max(
                0,
                (min(boundary, complete_upper) - cursor).total_seconds()
            )

            completed_heat[cursor.weekday()][cursor.hour] += completed_seconds

            label = cursor.strftime(
                "%Y-%m" if monthly else "%Y-%m-%d"
            )

            trend[label] += seconds

            cursor = boundary

    # 設備 ON / OFF 歷史區間統計
    opened = {}

    def add_device_interval(room, device, start, end):

        seconds = overlap_seconds(
            start, end, lower, upper
        )

        device_seconds[device] += seconds
        room_devices[room] += seconds

    for room, device, action, stamp in logs:

        if device not in DEVICES:
            continue

        room_names.add(room)

        occurred = datetime.fromisoformat(stamp)
        key = (room, device)

        if action == "ON":

            # 重複 ON 不重複累計
            opened.setdefault(key, occurred)

        elif action == "OFF":

            started = opened.pop(key, None)

            if started is not None:
                add_device_interval(
                    room, device, started, occurred
                )

    # 尚未有 OFF 紀錄者，累計至查詢截止時間
    for (room, device), started in opened.items():

        add_device_interval(
            room, device, started, upper
        )

    attendance_known = checked_in + no_show

    no_show_rate = (
        round(no_show / attendance_known * 100, 1)
        if attendance_known else None
    )

    room_rows = [
        {
            "room": room,
            "bookings": room_bookings[room],
            "usage_hours": hours(room_usage[room]),
            "device_hours": hours(room_devices[room]),
        }
        for room in sorted(room_names)
    ]

    room_rows.sort(
        key=lambda row: row["usage_hours"],
        reverse=True
    )

    device_rows = [
        {
            "device": device,
            "label": DEVICE_NAMES[device],
            "hours": hours(device_seconds[device])
        }
        for device in DEVICES
    ]

    full_days = (
        complete_upper.date() - lower.date()
    ).days

    weeks, remainder = divmod(full_days, 7)

    counts = [
        [
            weeks + int(
                (weekday - lower.weekday()) % 7 < remainder
            )
        ] * 24
        for weekday in range(7)
    ]

    for h in range(complete_upper.hour):
        counts[complete_upper.weekday()][h] += 1

    averages = [
        [
            round(completed_heat[d][h] / 3600 / counts[d][h], 2)
            if counts[d][h] else 0
            for h in range(24)
        ]
        for d in range(7)
    ]

    average_hourly = []

    for h in range(24):
        samples = sum(counts[d][h] for d in range(7))
        seconds = sum(completed_heat[d][h] for d in range(7))

        average_hourly.append(
            round(seconds / 3600 / samples, 2)
            if samples else 0
        )

    peak_hour = (
        max(range(24), key=lambda h: average_hourly[h])
        if any(average_hourly) else None
    )

    # 日期趨勢補零，避免沒有使用的日期消失
    trend_rows = []
    cursor_day = start_day

    while cursor_day <= end_day:

        label = cursor_day.strftime(
            "%Y-%m" if monthly else "%Y-%m-%d"
        )

        trend_rows.append({
            "date": label,
            "hours": hours(trend[label])
        })

        if monthly:
            next_month = (
                cursor_day.replace(day=28) + timedelta(days=4)
            ).replace(day=1)
            cursor_day = next_month
        else:
            cursor_day += timedelta(days=1)

    return {
        "start_date": start_day.isoformat(),
        "end_date": end_day.isoformat(),
        "summary": {
            "bookings": total_bookings,
            "cancelled": cancelled,
            "checked_in": checked_in,
            "no_show": no_show,
            "unresolved": unresolved,
            "no_show_rate": no_show_rate,
            "scheduled_hours": hours(scheduled_seconds),
            "usage_hours": hours(actual_seconds),
            "device_hours": hours(sum(device_seconds.values())),
            "open_device_intervals": len(opened),
            "peak_hour": peak_hour
        },
        "rooms": room_rows,
        "devices": device_rows,
        "hourly": [hours(value) for value in hourly],
        "heatmap": [
            [hours(value) for value in row]
            for row in heatmap
        ],
        "average_heatmap": averages,
        "heatmap_counts": counts,
        "average_hourly": average_hourly,
        "trend": trend_rows,
        "monthly": monthly
    }
