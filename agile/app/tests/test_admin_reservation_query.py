from db_fixture import isolated_db
from contextlib import closing
import os
from pathlib import Path
from db_backend import connect
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.dict(os.environ, {"SECRET_KEY": "admin-query-test-only"}):
    import app

from weekly_schedule import init_schedule


class AdminReservationQueryTest(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        db = isolated_db(self, Path(temp) / "booking.db")
        init_schedule(db)
        with closing(connect(db)) as connection, connection:
            connection.executemany(
                """INSERT INTO reservations
                   (room, slot_date, start_time, end_time, username, cancelled_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [
                    ("A", "2099-04-01", "09:00", "11:00", "matching-student", None),
                    ("A", "2099-04-01", "11:00", "12:00", "adjacent-student", None),
                    ("B", "2099-04-01", "10:00", "11:00", "other-room", None),
                    ("A", "2099-04-02", "10:00", "11:00", "other-date", None),
                    ("A", "2099-04-01", "10:00", "11:00", "cancelled-student", "2099-03-31T10:00:00"),
                ],
            )
        self.enterContext(patch.object(app, "DB_PATH", db))
        self.client = app.app.test_client()

    def sign_in(self, role):
        with self.client.session_transaction() as session:
            session.update(username="tester", role=role)

    def test_admin_filters_by_date_room_and_overlapping_time(self):
        self.sign_in("admin")
        response = self.client.get("/admin/reservations", query_string={
            "date": "2099-04-01", "room": "A", "start_time": "10:00", "end_time": "11:00",
        })
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("matching-student", page)
        self.assertIn("cancelled-student", page)
        self.assertIn("已取消", page)
        for name in ("adjacent-student", "other-room", "other-date"):
            self.assertNotIn(name, page)

    def test_student_cannot_read_admin_reservations(self):
        self.sign_in("student")
        self.assertEqual(self.client.get("/admin/reservations").status_code, 403)

    def test_rejects_reversed_time_range(self):
        self.sign_in("admin")
        response = self.client.get("/admin/reservations?date=2099-04-01&start_time=12:00&end_time=11:00")
        self.assertEqual(response.status_code, 400)
