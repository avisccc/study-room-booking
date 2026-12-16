from db_fixture import isolated_db
import os
from pathlib import Path
import re
from db_backend import connect
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlencode
from unittest.mock import patch
from contextlib import closing

with patch.dict(os.environ, {"SECRET_KEY": "reservation-test-only"}):
    import app

from weekly_schedule import init_schedule


class CreateReservationTest(unittest.TestCase):
    def test_booking_an_available_slot_updates_schedule(self):
        with TemporaryDirectory() as directory:
            database = isolated_db(self, Path(directory) / "schedule.db")
            init_schedule(database)
            slot_date = "2099-01-05"
            with closing(connect(database)) as connection, connection:
                connection.execute(
                    "INSERT INTO schedule_slots VALUES (?, ?, ?, ?, ?)",
                    ("討論室 A", slot_date, "10:00", "11:00", 0),
                )
            query = urlencode({
                "date": slot_date, "start_time": "10:00", "end_time": "11:00",
            })
            with patch.object(app, "DB_PATH", database), app.app.test_client() as client:
                with client.session_transaction() as session:
                    session["username"] = "test-student"
                    session["role"] = "student"

                page = client.get(f"/dashboard?{query}").get_data(as_text=True)
                self.assertIn('class="status">可預約', page)
                csrf = re.search(r'name="csrf_token" value="([^"]+)"', page)
                self.assertIsNotNone(csrf)
                result = client.post("/reservations", data={
                    "room": "討論室 A",
                    "date": slot_date,
                    "start_time": "10:00",
                    "end_time": "11:00",
                    "csrf_token": csrf.group(1),
                })

                self.assertIn(result.status_code, (302, 303))
                page = client.get(f"/dashboard?{query}").get_data(as_text=True)
                self.assertIn('class="status reserved">已預約', page)
