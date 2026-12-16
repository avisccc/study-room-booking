from db_fixture import isolated_db
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.dict(os.environ, {"SECRET_KEY": "schedule-test-only"}):
    import app

from weekly_schedule import init_schedule, week_start


class ScheduleFilterTest(unittest.TestCase):
    def test_filters_slots_by_date_and_time(self):
        with TemporaryDirectory() as directory:
            database = isolated_db(self, Path(directory) / "schedule.db")
            init_schedule(database, demo=True)

            with patch.object(app, "DB_PATH", database), app.app.test_client() as client:
                with client.session_transaction() as session:
                    session["username"] = "test-student"
                    session["role"] = "student"

                response = client.get("/dashboard", query_string={
                    "date": week_start().isoformat(),
                    "start_time": "10:00",
                    "end_time": "11:00",
                })

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("10:00–11:00", html)
        self.assertNotIn("11:00–12:00", html)
