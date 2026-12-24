from db_fixture import isolated_db
from contextlib import closing
import os
from pathlib import Path
from db_backend import connect
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.dict(os.environ, {"SECRET_KEY": "my-reservations-test-only"}):
    import app

from weekly_schedule import init_schedule


class MyReservationsTest(unittest.TestCase):
    def test_student_can_only_see_own_reservations(self):
        with TemporaryDirectory() as directory:
            database = isolated_db(self, Path(directory) / "schedule.db")
            init_schedule(database)
            with closing(connect(database)) as connection, connection:
                connection.executemany(
                    """INSERT INTO reservations
                       (room, slot_date, start_time, end_time, username)
                       VALUES (?, ?, ?, ?, ?)""",
                    [
                        ("本人測試房間", "2099-01-05", "10:00", "11:00", "student-a"),
                        ("他人測試房間", "2099-01-05", "11:00", "12:00", "student-b"),
                    ],
                )
            with patch.object(app, "DB_PATH", database), app.app.test_client() as client:
                with client.session_transaction() as session:
                    session.update(username="student-a", role="student")

                response = client.get("/reservations/mine?username=student-b")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("本人測試房間", page)
        self.assertIn("10:00–11:00", page)
        self.assertNotIn("他人測試房間", page)
