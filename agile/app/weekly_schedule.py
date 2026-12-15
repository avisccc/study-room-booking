import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


def local_now():
    return datetime.now(ZoneInfo("Asia/Taipei")).replace(tzinfo=None)


def local_today():
    return local_now().date()


def week_start():
    today = local_today()
    return today - timedelta(days=today.weekday())


def weekly_slots(db_path):
    monday = week_start()
    next_monday = monday + timedelta(days=7)
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute(
            """
            SELECT room, slot_date, start_time, end_time,
                   (reserved OR EXISTS (
                       SELECT 1 FROM reservations
                       WHERE reservations.room = schedule_slots.room
                         AND reservations.slot_date = schedule_slots.slot_date
                         AND reservations.start_time < schedule_slots.end_time
                         AND schedule_slots.start_time < reservations.end_time
                   )) AS reserved
            FROM schedule_slots
            WHERE slot_date >= ? AND slot_date < ?
            ORDER BY slot_date, room, start_time
            """,
            (monday.isoformat(), next_monday.isoformat()),
        ).fetchall()


def slots_for_time_range(db_path, slot_date, start_time="00:00", end_time="24:00"):
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute(
            """
            SELECT room, slot_date, start_time, end_time,
                   (reserved OR EXISTS (
                       SELECT 1 FROM reservations
                       WHERE reservations.room = schedule_slots.room
                         AND reservations.slot_date = schedule_slots.slot_date
                         AND reservations.start_time < schedule_slots.end_time
                         AND schedule_slots.start_time < reservations.end_time
                   )) AS reserved
            FROM schedule_slots
            WHERE slot_date = ? AND start_time >= ? AND end_time <= ?
            ORDER BY room, start_time
            """,
            (slot_date, start_time, end_time),
        ).fetchall()


def init_schedule(db_path, *, demo=False):
    with closing(sqlite3.connect(db_path)) as connection, connection:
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
        connection.execute("""
            CREATE TABLE IF NOT EXISTS reservations (
                room TEXT NOT NULL,
                slot_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                username TEXT NOT NULL,
                PRIMARY KEY (room, slot_date, start_time)
            )
        """)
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
                "INSERT OR IGNORE INTO schedule_slots VALUES (?, ?, ?, ?, ?)",
                demo_slots,
            )


def reservations_for_student(db_path, username):
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute(
            """
            SELECT room, slot_date, start_time, end_time
            FROM reservations
            WHERE username = ?
            ORDER BY slot_date DESC, start_time DESC, room
            """,
            (username,),
        ).fetchall()


def book_slot(db_path, username, room, slot_date, start_time, end_time):
    """Reserve one exact opening. The lock covers conflict checks and insertion."""
    with closing(sqlite3.connect(db_path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        slot = connection.execute(
            """
            SELECT reserved FROM schedule_slots
            WHERE room = ? AND slot_date = ? AND start_time = ? AND end_time = ?
            """,
            (room, slot_date, start_time, end_time),
        ).fetchone()
        if slot is None:
            return "找不到這個開放時段。"
        start = datetime.fromisoformat(f"{slot_date}T{start_time}")
        end = datetime.fromisoformat(f"{slot_date}T{end_time}")
        now = local_now()
        if start <= now or end <= start:
            return "請選擇尚未開始的有效時段。"
        occupied = connection.execute(
            """
            SELECT 1 FROM reservations
            WHERE room = ? AND slot_date = ? AND start_time < ? AND ? < end_time
            UNION ALL
            SELECT 1 FROM schedule_slots
            WHERE room = ? AND slot_date = ? AND reserved = 1
              AND start_time < ? AND ? < end_time
            LIMIT 1
            """,
            (room, slot_date, end_time, start_time, room, slot_date, end_time, start_time),
        ).fetchone()
        if occupied:
            return "這個時段已被預約，請選擇其他時段。"
        active_count, day_seconds = connection.execute(
            """
            SELECT COUNT(*), COALESCE(SUM(
                CASE WHEN slot_date = ? THEN
                    unixepoch(slot_date || ' ' || end_time)
                    - unixepoch(slot_date || ' ' || start_time)
                ELSE 0 END
            ), 0)
            FROM reservations
            WHERE username = ?
              AND (slot_date > ? OR (slot_date = ? AND end_time > ?))
            """,
            (
                slot_date, username, now.date().isoformat(),
                now.date().isoformat(), now.strftime("%H:%M"),
            ),
        ).fetchone()
        if active_count >= 10:
            return "同時最多可保有 10 筆有效預約。"
        if day_seconds + (end - start).total_seconds() > 8 * 3600:
            return "同一天的有效預約合計不可超過 8 小時。"

        connection.execute(
            "INSERT INTO reservations (room, slot_date, start_time, end_time, username) VALUES (?, ?, ?, ?, ?)",
            (room, slot_date, start_time, end_time, username),
        )
    return None


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    init_schedule(Path(__file__).with_name("booking.db"), demo=args.demo)
