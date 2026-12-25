from db_fixture import isolated_db
from contextlib import closing
from pathlib import Path
from db_backend import connect
from tempfile import TemporaryDirectory
import unittest

from weekly_schedule import book_slot, init_schedule, slots_for_time_range


class ReservationDurationTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.db = isolated_db(self, Path(directory) / "test.db")
        self.day = "2099-04-01"
        init_schedule(self.db)
        with closing(connect(self.db)) as db, db:
            db.executemany(
                "INSERT INTO schedule_slots VALUES (?, ?, ?, ?, ?)",
                [
                    (room, self.day, f"{hour:02}:00", f"{hour+1:02}:00", reserved)
                    for room, hours in (
                        ("A", [(9, 0), (10, 0), (11, 0), (12, 0), (13, 0)]),
                        ("B", [(9, 0), (11, 0)]),
                        ("C", [(9, 0), (10, 1), (11, 0)]),
                    )
                    for hour, reserved in hours
                ],
            )

    def test_all_parts_of_a_four_hour_reservation_become_occupied(self):
        self.assertIsNone(book_slot(self.db, "student", "A", self.day, "09:00", "13:00"))
        slots = slots_for_time_range(self.db, self.day, "09:00", "13:00")
        room_a = [slot for slot in slots if slot["room"] == "A"]
        self.assertEqual([slot["reserved"] for slot in room_a], [1, 1, 1, 1])

    def test_rejects_five_hours_and_non_hour_aligned_times(self):
        self.assertIn("1～4 小時", book_slot(self.db, "student", "A", self.day, "09:00", "14:00") or "")
        self.assertIn("整點", book_slot(self.db, "student", "A", self.day, "09:30", "11:30") or "")

    def test_rejects_gaps_and_conflicts_without_creating_reservation(self):
        self.assertIn("開放時段", book_slot(self.db, "student", "B", self.day, "09:00", "12:00") or "")
        self.assertIn("已被預約", book_slot(self.db, "student", "C", self.day, "09:00", "12:00") or "")
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 0)
