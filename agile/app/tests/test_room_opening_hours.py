from db_fixture import isolated_db
from contextlib import closing
import os
from pathlib import Path
import re
from db_backend import connect
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.dict(os.environ, {"SECRET_KEY": "opening-hours-test-only"}):
    import app

from weekly_schedule import book_slot, init_schedule, slots_for_time_range


class OpeningHoursTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.db = isolated_db(self, Path(directory) / "test.db")
        self.day = "2099-04-01"
        init_schedule(self.db)
        with closing(connect(self.db)) as connection, connection:
            connection.execute("INSERT INTO schedule_slots VALUES ('A', ?, '10:00', '11:00', 0)", (self.day,))
        self.enterContext(patch.object(app, "DB_PATH", self.db))
        self.client = app.app.test_client()

    def update(self, start, end, role="admin"):
        with self.client.session_transaction() as session:
            session.update(username=role, role=role)
        url = "/admin/rooms" if role == "admin" else f"/dashboard?date={self.day}"
        page = self.client.get(url).get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        return self.client.post("/admin/rooms/opening-hours", data={
            "name": "A", "date": self.day, "start_time": start,
            "end_time": end, "csrf_token": token,
        }, follow_redirects=True)

    def openings(self):
        return [(slot["start_time"], slot["end_time"]) for slot in slots_for_time_range(self.db, self.day)]

    def test_admin_replaces_openings_for_one_date(self):
        response = self.update("11:00", "13:00")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.openings(), [("11:00", "12:00"), ("12:00", "13:00")])
        self.assertIsNone(book_slot(self.db, "student", "A", self.day, "11:00", "13:00"))

    def test_changes_cannot_exclude_an_effective_reservation(self):
        self.assertIsNone(book_slot(self.db, "student", "A", self.day, "10:00", "11:00"))
        response = self.update("11:00", "13:00")
        self.assertIn("有效預約", response.get_data(as_text=True))
        self.assertEqual(self.openings(), [("10:00", "11:00")])

    def test_student_cannot_update_opening_hours(self):
        response = self.update("11:00", "13:00", role="student")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.openings(), [("10:00", "11:00")])
