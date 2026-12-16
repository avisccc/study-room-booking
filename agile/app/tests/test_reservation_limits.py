from db_fixture import isolated_db
from contextlib import closing
from pathlib import Path
from db_backend import connect
from tempfile import TemporaryDirectory
import unittest

from weekly_schedule import book_slot, init_schedule


class ReservationLimitsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = isolated_db(self, Path(directory.name) / "schedule.db")
        init_schedule(self.db)

    def prepare(self, bookings, candidate):
        with closing(connect(self.db)) as connection, connection:
            connection.executemany(
                """INSERT INTO reservations (room, slot_date, start_time, end_time, username)
                   VALUES (?, ?, ?, ?, ?)""",
                [(*slot, "student-a") for slot in bookings],
            )
            connection.execute(
                "INSERT INTO schedule_slots VALUES (?, ?, ?, ?, 0)", candidate,
            )

    def test_daily_limit_allows_eight_hours_and_rejects_nine(self):
        day = "2099-04-01"
        candidate = ("C", day, "16:00", "17:00")
        self.prepare([("A", day, "08:00", "12:00"), ("B", day, "12:00", "15:00")], candidate)
        self.assertIsNone(book_slot(self.db, "student-a", *candidate))
        extra = ("C", day, "17:00", "18:00")
        self.prepare([], extra)
        self.assertIn("8 小時", book_slot(self.db, "student-a", *extra) or "")

    def test_active_limit_allows_tenth_and_rejects_eleventh(self):
        candidate = ("C", "2099-04-10", "16:00", "17:00")
        bookings = [("A", f"2099-04-{day:02}", "08:00", "09:00") for day in range(1, 10)]
        bookings.append(("A", "2020-04-01", "08:00", "09:00"))
        self.prepare(bookings, candidate)
        self.assertIsNone(book_slot(self.db, "student-a", *candidate))
        extra = ("C", "2099-04-11", "16:00", "17:00")
        self.prepare([], extra)
        self.assertIn("10 筆", book_slot(self.db, "student-a", *extra) or "")
        self.assertIsNone(book_slot(self.db, "student-b", *extra))
