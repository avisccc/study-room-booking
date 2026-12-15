import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


def week_start():
    today = datetime.now(ZoneInfo("Asia/Taipei")).date()
    return today - timedelta(days=today.weekday())


def weekly_slots(db_path):
    monday = week_start()
    next_monday = monday + timedelta(days=7)
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute(
            """
            SELECT room, slot_date, start_time, end_time, reserved
            FROM schedule_slots
            WHERE slot_date >= ? AND slot_date < ?
            ORDER BY slot_date, room, start_time
            """,
            (monday.isoformat(), next_monday.isoformat()),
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
        if demo:
            monday = week_start().isoformat()
            connection.executemany(
                "INSERT OR IGNORE INTO schedule_slots VALUES (?, ?, ?, ?, ?)",
                [
                    ("示範討論室 A", monday, "10:00", "11:00", 1),
                    ("示範討論室 A", monday, "11:00", "12:00", 0),
                ],
            )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    init_schedule(Path(__file__).with_name("booking.db"), demo=args.demo)
