from db_fixture import isolated_db
from contextlib import closing
from datetime import datetime
import os
from pathlib import Path
import re
from db_backend import connect
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.dict(os.environ, {"SECRET_KEY": "cancel-test-only"}):
    import app

from weekly_schedule import init_schedule


class CancelReservationTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = isolated_db(self, Path(directory.name) / "schedule.db")
        init_schedule(database)
        self.day = "2099-04-01"
        self.cancel_path = "/reservations/cancel"
        with closing(connect(database)) as connection, connection:
            connection.executemany(
                """INSERT INTO schedule_slots
                   (room, slot_date, start_time, end_time, reserved) VALUES (?, ?, ?, ?, 0)""",
                [("A", self.day, "13:00", "14:00"), ("B", self.day, "13:00", "14:00")],
            )
            connection.executemany(
                """INSERT INTO reservations
                   (room, slot_date, start_time, end_time, username) VALUES (?, ?, ?, ?, ?)""",
                [("A", self.day, "13:00", "14:00", "student-a"),
                 ("B", self.day, "13:00", "14:00", "student-b")],
            )
        self.enterContext(patch.object(app, "DB_PATH", database))
        self.clock = self.enterContext(patch("weekly_schedule.local_now"))
        self.clock.return_value = datetime(2099, 4, 1, 10, 0)
        self.client = app.app.test_client()
        self.sign_in("student-a")

    def sign_in(self, username):
        with self.client.session_transaction() as session:
            session.update(username=username, role="student")

    def cancel(self, room):
        page = self.client.get("/reservations/mine").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page)
        self.assertIsNotNone(token)
        return self.client.post(self.cancel_path, data={
            "room": room, "date": self.day, "start_time": "13:00",
            "csrf_token": token.group(1),
        }, follow_redirects=True)

    def test_owner_can_cancel_three_hours_before_and_slot_reopens(self):
        page = self.cancel("A")
        self.assertEqual(page.status_code, 200)
        self.assertIn("已取消", page.get_data(as_text=True))
        schedule = self.client.get(f"/dashboard?date={self.day}").get_data(as_text=True)
        self.assertIn('class="status">可預約', schedule)

    def test_other_student_cannot_cancel_reservation(self):
        self.assertEqual(self.cancel("B").status_code, 403)

    def test_owner_cannot_cancel_with_less_than_three_hours_left(self):
        self.clock.return_value = datetime(2099, 4, 1, 10, 1)
        page = self.cancel("A")
        self.assertEqual(page.status_code, 200)
        self.assertIn("至少 3 小時", page.get_data(as_text=True))
        self.assertNotIn("已取消", page.get_data(as_text=True))
