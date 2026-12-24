from notifications import init_mail, booking_notice, reminders
from penalties import refresh
from attendance import init_attendance, settle
from db_backend import connect, target, is_pg, lock_write
from contextlib import closing
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from uuid import uuid4
from devices import init_devices
from group_booking import init_group_booking, promote_waitlist

MIN_CHANGE_NOTICE = timedelta(hours=3)

def local_now():
    return datetime.now(ZoneInfo("Asia/Taipei")).replace(tzinfo=None)


def local_today():
    return local_now().date()


def week_start():
    today = local_today()
    return today - timedelta(days=today.weekday())


# Generate recurring slots only for the dates being read. Explicit days
# (including those created before this feature) always replace the whole day.
_HOURS = ", ".join(f"('{h:02}:00','{h+1:02}:00')" for h in range(23))


def effective_slots(days):
    values = ", ".join("(CAST(? AS TEXT), CAST(? AS INTEGER))" for day in days)
    params = tuple(value for day in days for value in (day.isoformat(), day.weekday()))
    return f"""
        WITH dates(day, dow) AS (VALUES {values}),
        hours(first_hour, last_hour) AS (VALUES {_HOURS}),
        openings AS (
            SELECT s.* FROM schedule_slots s JOIN dates d ON d.day=s.slot_date
            UNION ALL
            SELECT w.room, d.day, h.first_hour, h.last_hour, 0
            FROM weekly_hours w JOIN dates d ON d.dow=w.weekday AND d.day>=w.since_day
            JOIN hours h ON h.first_hour>=w.start_time AND h.last_hour<=w.end_time
            WHERE NOT EXISTS (SELECT 1 FROM schedule_slots s
                              WHERE s.room=w.room AND s.slot_date=d.day)
        )
    """, params


def weekly_rules(path):
    with closing(connect(path, named=True)) as db:
        return db.execute("SELECT * FROM weekly_hours ORDER BY room, weekday").fetchall()


def record_room_change(db, actor, action, room, detail):
    db.execute("INSERT INTO room_changes VALUES (?, ?, ?, ?, ?, ?)",
               (uuid4().hex, local_now().isoformat(), actor, action, room, detail))


def recent_room_changes(path, page=1):
    with closing(connect(path, named=True)) as db:
        return db.execute("SELECT * FROM room_changes ORDER BY occurred_at DESC, id DESC LIMIT 11 OFFSET ?",
                          ((page - 1) * 10,)).fetchall()


def set_weekly(path, room, days, start, end, remove=False, *, actor="系統"):
    if not days or any(day not in tuple("0123456") for day in days):
        return "請選擇星期。"
    valid = {f"{h:02}:00" for h in range(24)}
    if not remove and (start not in valid or end not in valid or start >= end):
        return "每週時段須為整點，結束時間須晚於開始時間。"
    weekdays = sorted({int(day) for day in days})
    with closing(connect(path)) as db, db:
        lock_write(db)
        if not db.execute("SELECT room FROM room_status WHERE room=? UNION SELECT room FROM schedule_slots WHERE room=?",
                          (room, room)).fetchone():
            return "找不到這間討論室。"
        now = local_now()
        today = now.date().isoformat()
        pending = db.execute("""
            SELECT slot_date, start_time, end_time FROM reservations r
            WHERE room=? AND cancelled_at IS NULL AND slot_date>=?
              AND (slot_date>? OR end_time>?)
              AND NOT EXISTS (SELECT 1 FROM reservation_outcomes WHERE booking_id=r.id)
              AND NOT EXISTS (SELECT 1 FROM schedule_slots s
                              WHERE s.room=r.room AND s.slot_date=r.slot_date)
        """, (room, today, today, now.strftime("%H:%M")))
        for day, first, last in pending:
            if date.fromisoformat(day).weekday() in weekdays and (remove or first < start or last > end):
                return f"{day} 已有預約 {first}–{last}，本次設定未變更。"
        db.execute("INSERT INTO room_status VALUES (?, 1) ON CONFLICT DO NOTHING", (room,))
        changes = []
        for weekday in weekdays:
            previous = db.execute(
                "SELECT start_time, end_time FROM weekly_hours WHERE room=? AND weekday=?",
                (room, weekday),
            ).fetchone()
            before = "–".join(previous) if previous else "未設定"
            after = "已移除固定時段" if remove else f"{start}–{end}"
            changes.append(f"週{'一二三四五六日'[weekday]}　{before} → {after}")
            db.execute("DELETE FROM weekly_hours WHERE room=? AND weekday=?", (room, weekday))
            if not remove:
                db.execute("INSERT INTO weekly_hours VALUES (?,?,?,?,?)",
                           (room, weekday, start, end, today))
        detail = "\n".join(changes)
        record_room_change(db, actor, "移除每週時段" if remove else "設定每週時段", room, detail)


def weekly_slots(db_path, *, exclude_id=None, anchor=None):
    monday = week_start() if anchor is None else anchor - timedelta(days=anchor.weekday())
    sql, params = effective_slots([monday + timedelta(days=i)
                                   for i in range(min(7, (date.max - monday).days + 1))])
    with closing(connect(db_path, named=True)) as connection:
        return connection.execute(
            sql + """
            SELECT room, slot_date, start_time, end_time, capacity, equipment,
                   (reserved = 1 OR EXISTS (
                       SELECT 1 FROM reservations
                       WHERE reservations.cancelled_at IS NULL AND reservations.id NOT IN (SELECT booking_id FROM reservation_outcomes)
                         AND (CAST(? AS INTEGER) IS NULL OR reservations.id != ?)
                         AND reservations.room = schedule_slots.room
                         AND reservations.slot_date = schedule_slots.slot_date
                         AND reservations.start_time < schedule_slots.end_time
                         AND schedule_slots.start_time < reservations.end_time
                   )) AS reserved
            FROM openings AS schedule_slots LEFT JOIN room_profiles USING (room)
            WHERE NOT EXISTS (
                SELECT 1 FROM room_status
                WHERE room_status.room = schedule_slots.room AND active = 0
            )
            ORDER BY slot_date, room, start_time
            """,
            params + (exclude_id, exclude_id),
        ).fetchall()


def reschedule_options(db_path, reservation_id, earliest, anchor=None):
    """List contiguous whole-hour options in the selected week's opening hours."""
    hours = {}
    for slot in weekly_slots(db_path, exclude_id=reservation_id, anchor=anchor):
        if slot["reserved"]:
            continue
        day = slot["slot_date"]
        start = datetime.fromisoformat(f'{day}T{slot["start_time"]}')
        end = datetime.fromisoformat(f'{day}T{slot["end_time"]}')
        hour = start.replace(minute=0, second=0, microsecond=0)
        if hour < start:
            hour += timedelta(hours=1)
        while hour + timedelta(hours=1) <= end:
            if hour >= earliest:
                hours.setdefault((day, slot["room"]), set()).add(hour)
            hour += timedelta(hours=1)

    options = []
    for (day, room), openings in sorted(hours.items()):
        for start in sorted(openings):
            for duration in range(1, 5):
                if start + timedelta(hours=duration - 1) not in openings:
                    break
                end = start + timedelta(hours=duration)
                if end.date() != start.date():
                    break
                options.append({
                    "room": room, "slot_date": day,
                    "start_time": start.strftime("%H:%M"), "end_time": end.strftime("%H:%M"),
                })
    return options


def slots_for_time_range(db_path, slot_date, start_time="00:00", end_time="24:00"):
    sql, params = effective_slots([date.fromisoformat(slot_date)])
    with closing(connect(db_path, named=True)) as connection:
        return connection.execute(
            sql + """
            SELECT room, slot_date, start_time, end_time, capacity, equipment,
                   (reserved = 1 OR EXISTS (
                       SELECT 1 FROM reservations
                       WHERE reservations.cancelled_at IS NULL AND reservations.id NOT IN (SELECT booking_id FROM reservation_outcomes)
                         AND reservations.room = schedule_slots.room
                         AND reservations.slot_date = schedule_slots.slot_date
                         AND reservations.start_time < schedule_slots.end_time
                         AND schedule_slots.start_time < reservations.end_time
                   )) AS reserved
            FROM openings AS schedule_slots LEFT JOIN room_profiles USING (room)
            WHERE NOT EXISTS (
                SELECT 1 FROM room_status
                WHERE room_status.room = schedule_slots.room AND active = 0
            ) AND slot_date = ? AND start_time >= ? AND end_time <= ?
            ORDER BY room, start_time
            """,
            params + (slot_date, start_time, end_time),
        ).fetchall()


def init_schedule(db_path, *, demo=False):
    with closing(connect(db_path)) as connection, connection:
        lock_write(connection)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS schedule_slots (
                room TEXT NOT NULL,
                slot_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved IN (0, 1)),
                PRIMARY KEY (room, slot_date, start_time)
            )
        """)
        columns = [] if is_pg(db_path) else connection.execute("PRAGMA table_info(reservations)").fetchall()
        legacy = bool(columns) and not any(column[1] == "cancelled_at" for column in columns)
        if legacy:
            connection.execute("ALTER TABLE reservations RENAME TO reservations_before_cancellation")
        identity = "GENERATED BY DEFAULT AS IDENTITY" if is_pg(db_path) else ""
        connection.execute(f"""
            CREATE TABLE IF NOT EXISTS reservations (
                id INTEGER {identity} PRIMARY KEY,
                room TEXT NOT NULL,
                slot_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                username TEXT NOT NULL,
                cancelled_at TEXT
            )
        """)
        if legacy:
            connection.execute("""
                INSERT INTO reservations (room, slot_date, start_time, end_time, username)
                SELECT room, slot_date, start_time, end_time, username
                FROM reservations_before_cancellation
            """)
            connection.execute("DROP TABLE reservations_before_cancellation")
        connection.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS reservations_active_slot
            ON reservations (room, slot_date, start_time) WHERE cancelled_at IS NULL
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS check_ins (
                reservation_id INTEGER PRIMARY KEY REFERENCES reservations(id),
                checked_at TEXT NOT NULL,
                staff TEXT NOT NULL
            )
        """)
        init_attendance(connection)
        init_mail(connection)
        init_devices(connection)
        init_group_booking(connection)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS room_status (
                room TEXT PRIMARY KEY,
                active INTEGER NOT NULL CHECK (active IN (0, 1))
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS room_profiles (
                room TEXT PRIMARY KEY, capacity INTEGER NOT NULL CHECK(capacity > 0),
                equipment TEXT NOT NULL
            )
        """)
        connection.execute("""CREATE TABLE IF NOT EXISTS weekly_hours (
            room TEXT NOT NULL, weekday INTEGER NOT NULL CHECK(weekday BETWEEN 0 AND 6),
            start_time TEXT NOT NULL, end_time TEXT NOT NULL, since_day TEXT NOT NULL,
            PRIMARY KEY(room, weekday))""")
        connection.execute("""CREATE TABLE IF NOT EXISTS room_changes (
            id TEXT PRIMARY KEY, occurred_at TEXT NOT NULL, actor TEXT NOT NULL,
            action TEXT NOT NULL, room TEXT NOT NULL, detail TEXT NOT NULL)""")
        if demo:
            monday = week_start()
            demo_slots = [
                (
                    f"示範討論室 {room}",
                    (monday + timedelta(days=day)).isoformat(),
                    start_time,
                    end_time,
                    int((day + room_index + slot_index) % 3 == 0),
                )
                for day in range(5)
                for room_index, room in enumerate(("A", "B"))
                for slot_index, (start_time, end_time) in enumerate(
                    (("10:00", "11:00"), ("11:00", "12:00"))
                )
            ]
            connection.executemany(
                "INSERT INTO schedule_slots VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                demo_slots,
            )


def reservations_for_student(db_path, username):
    with closing(connect(db_path, named=True)) as connection, connection:
        lock_write(connection)
        settle(connection, local_now(), "username=?", (username,))
        return connection.execute(
            """
            SELECT id, room, slot_date, start_time, end_time, cancelled_at, checked_at, outcome, recorded_at, reason,
                   (SELECT points FROM no_show_points WHERE booking_id=reservations.id) AS penalty
            FROM reservations LEFT JOIN check_ins ON reservation_id = id
            LEFT JOIN reservation_outcomes ON booking_id = id
            WHERE username = ?
            ORDER BY slot_date DESC, start_time DESC, room
            """,
            (username,),
        ).fetchall()


def _opening_covers_range(connection, room, day, start_time, end_time):
    """Check whether the room's opening slots cover the requested range."""
    sql, params = effective_slots([day])
    openings = connection.execute(
        sql + """
        SELECT start_time, end_time FROM openings
        WHERE room = ? AND slot_date = ? AND start_time < ? AND end_time > ?
        ORDER BY start_time
        """,
        params + (room, day.isoformat(), end_time, start_time),
    )
    covered_until = start_time
    for opening_start, opening_end in openings:
        if opening_start > covered_until:
            break
        covered_until = max(covered_until, opening_end)
        if covered_until >= end_time:
            break
    return covered_until >= end_time


def reservation_error(
    connection, username, target, now,
    exclude_id=None, *, waitlist=False,
    pending=False, ignore_occupied=False
):
    room, slot_date, start_time, end_time = target
    try:
        start = datetime.fromisoformat(f"{slot_date}T{start_time}")
        end = datetime.fromisoformat(f"{slot_date}T{end_time}")
    except ValueError:
        return "請輸入有效的日期與起訖時間。"
    if (
        start.date().isoformat() != slot_date
        or start.strftime("%H:00") != start_time
        or end.strftime("%H:00") != end_time
    ):
        return "開始與結束時間必須是整點。"
    if not timedelta(hours=1) <= end - start <= timedelta(hours=4):
        return "每筆預約限 1～4 小時。"
    if start <= now:
        return "請選擇尚未開始的有效時段。"

    inactive = connection.execute(
        "SELECT 1 FROM room_status WHERE room = ? AND active = 0", (room,),
    ).fetchone()
    if inactive:
        return "這間討論室已停用。"

    if not _opening_covers_range(connection, room, start.date(), start_time, end_time):
        return "整段預約必須落在連續的開放時段內。"

    settle(connection, now, """(room=? AND slot_date=? AND start_time<? AND end_time>?)
           OR username=?""",
           (room, slot_date, end_time, start_time, username))
    if waitlist:
        conflict = connection.execute("""
            SELECT 1 FROM reservations
            WHERE cancelled_at IS NULL
              AND id NOT IN (
                  SELECT booking_id FROM reservation_outcomes
              )
              AND room = ?
              AND slot_date = ?
              AND start_time < ?
              AND ? < end_time
            LIMIT 1
        """, (
            room, slot_date, end_time, start_time
        )).fetchone()

        if not conflict:
            return "目前沒有有效預約衝突，請直接預約。"

        return None
    if waitlist:
        conflict = connection.execute("""
            SELECT 1 FROM reservations
            WHERE cancelled_at IS NULL
              AND id NOT IN (
                  SELECT booking_id FROM reservation_outcomes
              )
              AND room = ?
              AND slot_date = ?
              AND start_time < ?
              AND ? < end_time
            LIMIT 1
        """, (
            room, slot_date, end_time, start_time
        )).fetchone()

        if not conflict:
            return "目前沒有有效預約衝突，請直接預約。"

        return None
    if exclude_id is None and refresh(connection, username, now).until:
        return "目前停權中，無法建立新預約。"
    if pending:
        return None
    occupied = connection.execute(
        """
        SELECT 1 FROM reservations
        WHERE cancelled_at IS NULL AND id NOT IN (SELECT booking_id FROM reservation_outcomes)
          AND (CAST(? AS INTEGER) IS NULL OR id != ?)
          AND room = ? AND slot_date = ? AND start_time < ? AND ? < end_time
        UNION ALL
        SELECT 1 FROM schedule_slots
        WHERE room = ? AND slot_date = ? AND reserved = 1
          AND start_time < ? AND ? < end_time
        LIMIT 1
        """,
        (exclude_id, exclude_id, room, slot_date, end_time, start_time, room, slot_date, end_time, start_time),
    ).fetchone()
    if occupied and not ignore_occupied:
        return "這個時段已被預約，請選擇其他時段。"
    active_count, day_seconds = connection.execute(
        """
        SELECT COUNT(*), COALESCE(SUM(
            CASE WHEN slot_date = ? THEN
                (CAST(substr(end_time, 1, 2) AS INTEGER) - CAST(substr(start_time, 1, 2) AS INTEGER)) * 3600
                + (CAST(substr(end_time, 4, 2) AS INTEGER) - CAST(substr(start_time, 4, 2) AS INTEGER)) * 60
            ELSE 0 END
        ), 0)
        FROM reservations
        WHERE username = ? AND cancelled_at IS NULL AND id NOT IN (SELECT booking_id FROM reservation_outcomes) AND (CAST(? AS INTEGER) IS NULL OR id != ?)
          AND (slot_date > ? OR (slot_date = ? AND end_time > ?))
        """,
        (
            slot_date, username, exclude_id, exclude_id, now.date().isoformat(),
            now.date().isoformat(), now.strftime("%H:%M"),
        ),
    ).fetchone()
    if active_count >= 10:
        return "同時最多可保有 10 筆有效預約。"
    if day_seconds + (end - start).total_seconds() > 8 * 3600:
        return "同一天的有效預約合計不可超過 8 小時。"
    return None


def book_slot(db_path, username, room, slot_date, start_time, end_time):
    """Reserve a continuous range of opening hours. The lock covers conflict checks and insertion."""
    with closing(connect(db_path)) as connection, connection:
        lock_write(connection)
        error = reservation_error(connection, username, (room, slot_date, start_time, end_time), local_now())
        if error:
            return error

        key = connection.execute(
            "INSERT INTO reservations (room, slot_date, start_time, end_time, username) VALUES (?, ?, ?, ?, ?) RETURNING id",
            (room, slot_date, start_time, end_time, username),
        ).fetchone()[0]
        booking_notice(connection, key, "預約成立")
    return None


def cancel_reservation(db_path, username, room, slot_date, start_time, reservation_id):
    with closing(connect(db_path)) as connection, connection:
        lock_write(connection)
        row = connection.execute(
            """
            SELECT id, slot_date, start_time
            FROM reservations
            WHERE username = ? AND room = ? AND slot_date = ? AND start_time = ?
              AND cancelled_at IS NULL AND id NOT IN (SELECT booking_id FROM reservation_outcomes) AND (CAST(? AS INTEGER) IS NULL OR CAST(id AS TEXT) = CAST(? AS TEXT))
            """,
            (username, room, slot_date, start_time, reservation_id, reservation_id),
        ).fetchone()
        if row is None:
            return False, "找不到可以取消的預約。"
        now = local_now()
        start = datetime.fromisoformat(f"{row[1]}T{row[2]}")
        if start - now < MIN_CHANGE_NOTICE:
            return True, "距開始時間至少 3 小時才能取消預約。"
        connection.execute(
            "UPDATE reservations SET cancelled_at = ? WHERE id = ?",
            (now.isoformat(timespec="seconds"), row[0]),
        )
        booking_notice(connection, row[0], "預約取消")
        promote_waitlist(connection, room, now)
    return True, None


def reschedule_reservation(db_path, username, reservation_id, target):
    with closing(connect(db_path)) as connection, connection:
        lock_write(connection)
        original = connection.execute(
            """
            SELECT slot_date, start_time FROM reservations
            WHERE id = ? AND username = ? AND cancelled_at IS NULL AND id NOT IN (SELECT booking_id FROM reservation_outcomes)
            """,
            (reservation_id, username),
        ).fetchone()
        if original is None:
            return False, None
        now = local_now()
        earliest = now + MIN_CHANGE_NOTICE
        if datetime.fromisoformat(f"{original[0]}T{original[1]}") < earliest:
            return True, "距原預約開始時間至少 3 小時才能修改。"
        error = reservation_error(connection, username, target, now, exclude_id=reservation_id)
        if error:
            return True, error
        members = [
            row[0] for row in connection.execute("""
                SELECT username FROM reservation_members
                WHERE reservation_id = ?
            """, (reservation_id,)).fetchall()
        ]

        if members:
            from invitations import capacity_error
            error = capacity_error(connection, target[0], members)
            if error:
                return True, error

        if datetime.fromisoformat(f"{target[1]}T{target[2]}") < earliest:
            return True, "新時段開始時間也必須距現在至少 3 小時。"
        connection.execute(
            """
            UPDATE reservations SET room = ?, slot_date = ?, start_time = ?, end_time = ?
            WHERE id = ?
            """,
            (*target, reservation_id),
        )
        booking_notice(connection, reservation_id, "預約修改")
    return True, None


def managed_rooms(db_path):
    with closing(connect(db_path, named=True)) as connection:
        return connection.execute(
            """
            SELECT rooms.room, COALESCE(room_status.active, 1) AS active, profile.capacity, profile.equipment
            FROM (SELECT room FROM schedule_slots UNION SELECT room FROM room_status) AS rooms
            LEFT JOIN room_status ON room_status.room = rooms.room
            LEFT JOIN room_profiles profile ON profile.room = rooms.room
            ORDER BY rooms.room
            """
        ).fetchall()


def set_room_status(db_path, room, active, *, actor="系統"):
    with closing(connect(db_path)) as connection, connection:
        lock_write(connection)
        exists = connection.execute(
            "SELECT room FROM schedule_slots WHERE room = ? UNION SELECT room FROM room_status WHERE room = ?",
            (room, room),
        ).fetchone()
        if not exists:
            return "找不到這間討論室。"
        previous = connection.execute("SELECT active FROM room_status WHERE room=?", (room,)).fetchone()
        before = "已停用" if previous and not previous[0] else "啟用中"
        after = "啟用中" if active else "已停用"
        if not active:
            now = local_now()
            occupied = connection.execute(
                """
                SELECT 1 FROM reservations WHERE room = ? AND cancelled_at IS NULL AND id NOT IN (SELECT booking_id FROM reservation_outcomes)
                AND (slot_date > ? OR (slot_date = ? AND end_time > ?))
                LIMIT 1
                """,
                (room, now.date().isoformat(), now.date().isoformat(), now.strftime("%H:%M")),
            ).fetchone()
            if occupied:
                return "這間討論室仍有有效預約，無法停用。"
        connection.execute(
            """
            INSERT INTO room_status (room, active) VALUES (?, ?)
            ON CONFLICT(room) DO UPDATE SET active = excluded.active
            """,
            (room, int(active)),
        )
        record_room_change(connection, actor, "啟用討論室" if active else "停用討論室", room, f"{before} → {after}")
    return None


def set_room_opening_hours(db_path, room, slot_date, start_time, end_time, *, actor="系統"):
    try:
        start = datetime.fromisoformat(f"{slot_date}T{start_time}")
        end = datetime.fromisoformat(f"{slot_date}T{end_time}")
    except ValueError:
        return "請輸入有效的日期與起訖時間。"
    if (
        start.date().isoformat() != slot_date
        or start.strftime("%H:00") != start_time
        or end.strftime("%H:00") != end_time
        or start >= end
    ):
        return "請使用同一天的整點，結束時間須晚於開始時間。"
    with closing(connect(db_path)) as connection, connection:
        lock_write(connection)
        now = local_now()
        if start.date() < now.date():
            return "請選擇今天或之後的日期。"
        exists = connection.execute(
            "SELECT room FROM schedule_slots WHERE room = ? UNION SELECT room FROM room_status WHERE room = ?",
            (room, room),
        ).fetchone()
        if not exists:
            return "找不到這間討論室。"
        excluded = connection.execute(
            """
            SELECT 1 FROM reservations
            WHERE room = ? AND slot_date = ? AND cancelled_at IS NULL AND id NOT IN (SELECT booking_id FROM reservation_outcomes)
              AND (slot_date > ? OR end_time > ?)
              AND (start_time < ? OR end_time > ?)
            LIMIT 1
            """,
            (room, slot_date, now.date().isoformat(), now.strftime("%H:%M"), start_time, end_time),
        ).fetchone()
        if excluded:
            return "新的開放時間未涵蓋既有有效預約，無法儲存。"

        sql, params = effective_slots([start.date()])
        previous = connection.execute(
            sql + "SELECT start_time, end_time FROM openings WHERE room=? ORDER BY start_time",
            params + (room,),
        ).fetchall()
        ranges = []
        for first, last in previous:
            if ranges and first <= ranges[-1][1]:
                ranges[-1][1] = max(last, ranges[-1][1])
            else:
                ranges.append([first, last])
        before = "、".join("–".join(span) for span in ranges) or "未開放"
        demo_bookings = connection.execute(
            "SELECT start_time, end_time FROM schedule_slots WHERE room = ? AND slot_date = ? AND reserved = 1",
            (room, slot_date),
        ).fetchall()
        connection.execute("DELETE FROM schedule_slots WHERE room = ? AND slot_date = ?", (room, slot_date))
        hour = timedelta(hours=1)
        slots = []
        while start < end:
            next_start = start + hour
            first, last = start.strftime("%H:%M"), next_start.strftime("%H:%M")
            reserved = any(demo_start < last and first < demo_end for demo_start, demo_end in demo_bookings)
            slots.append((room, slot_date, first, last, int(reserved)))
            start = next_start
        connection.executemany("INSERT INTO schedule_slots VALUES (?, ?, ?, ?, ?)", slots)
        record_room_change(connection, actor, "設定單日時段", room, f"{slot_date}　{before} → {start_time}–{end_time}")
    return None


def in_check_in_window(day, start_time, now):
    start = datetime.fromisoformat(day + "T" + start_time)
    return start <= now <= start + timedelta(minutes=10)


def check_in(db_path, reservation_id, owner, staff):
    with closing(connect(db_path, named=True)) as db, db:
        lock_write(db)
        now = local_now()
        settle(db, now, "id=?", (reservation_id,))
        row = db.execute("""
            SELECT slot_date, start_time, username, cancelled_at, checked_at
            FROM reservations LEFT JOIN check_ins ON reservation_id = id
            WHERE id = ?
        """, (reservation_id,)).fetchone()
        if not row:
            return "找不到預約。"
        if row["cancelled_at"]:
            return "已取消的預約不能報到。"
        if row["checked_at"]:
            return "已報到，不可重複辦理。"
        if not owner or row["username"] != owner:
            return "請確認預約者本人到場。"
        if not in_check_in_window(row["slot_date"], row["start_time"], now):
            return "目前不在報到時間內。"
        db.execute("""
            INSERT INTO check_ins (reservation_id, checked_at, staff) VALUES (?, ?, ?)
        """, (reservation_id, now.isoformat(), staff))
    return None


def reservations_for_admin(db_path, day, room, start_time, end_time, mode="all"):
    with closing(connect(db_path, named=True)) as connection, connection:
        lock_write(connection)
        now = local_now()
        if mode != "start":
            scope = """slot_date = ? AND (? = '' OR room = ?)
                       AND (? = '' OR (start_time < ? AND end_time > ?))"""
            if mode == "end":
                scope += " AND checked_at IS NOT NULL"
            settle(connection, now, scope, (day, room, room, start_time, end_time, start_time))
        rows = connection.execute(
            """
            SELECT id, room, start_time, end_time, username, cancelled_at, checked_at, outcome, recorded_at, reason,
                   (SELECT points FROM no_show_points WHERE booking_id=reservations.id) AS penalty
            FROM reservations LEFT JOIN check_ins ON reservation_id = id
            LEFT JOIN reservation_outcomes ON booking_id = id
            WHERE slot_date = ? AND (? = '' OR room = ?)
              AND (? = '' OR (start_time < ? AND end_time > ?))
            ORDER BY start_time, room, id
            """,
            (day, room, room, start_time, end_time, start_time),
        ).fetchall()
        rows = reminders(connection, rows, day, now, mode)
    return [dict(row, in_window=in_check_in_window(day, row["start_time"], now))
            for row in rows]


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    init_schedule(target(), demo=args.demo)


def save_room(db_path, original, name, capacity, equipment):
    name = name.strip()
    if not name:
        return "請輸入討論室名稱。"
    if not capacity.isascii() or not capacity.isdecimal() or len(capacity) > 10 or not 1 <= int(capacity) <= 2147483647:
        return "容量須為正整數（最大 2147483647）。"
    tags = equipment.replace("，", ",").replace("、", ",").split(",")
    labels = "、".join(dict.fromkeys(tag.strip() for tag in tags if tag.strip()))
    with closing(connect(db_path)) as db, db:
        lock_write(db)
        rooms = {r[0] for r in db.execute("""
            SELECT room FROM room_status UNION SELECT room FROM schedule_slots
            UNION SELECT room FROM reservations UNION SELECT room FROM room_profiles
        """)}
        if original and original not in rooms:
            return "找不到原討論室，請重新整理。"
        if name != original and name in rooms:
            return "討論室名稱已存在。"
        if original:
            oversized = db.execute("""
                SELECT 1 FROM reservations r
                WHERE r.room = ?
                  AND r.cancelled_at IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM reservation_outcomes o
                      WHERE o.booking_id = r.id
                  )
                  AND (r.slot_date || 'T' || r.end_time) > ?
                  AND (
                      SELECT COUNT(*) FROM reservation_members m
                      WHERE m.reservation_id = r.id
                  ) + 1 > ?
                LIMIT 1
            """, (
                original,
                local_now().isoformat(),
                int(capacity)
            )).fetchone()

            if oversized:
                return "新容量不足以容納既有有效預約。"

        if original and original != name:
            for table in (
                "room_status",
                "schedule_slots",
                "reservations",
                "room_profiles",
                "weekly_hours",
                "device_states",
                "device_logs",
                "invitation_requests",
                "waitlist_entries",
            ):                
                db.execute(
                    f"UPDATE {table} SET room = ? WHERE room = ?",
                    (name, original)
                )
        db.execute("INSERT INTO room_status VALUES (?, 1) ON CONFLICT DO NOTHING", (name,))
        db.execute("""
            INSERT INTO room_profiles(room, capacity, equipment) VALUES (?, ?, ?)
            ON CONFLICT(room) DO UPDATE SET capacity = excluded.capacity, equipment = excluded.equipment
        """, (name, int(capacity), labels))
    return None
