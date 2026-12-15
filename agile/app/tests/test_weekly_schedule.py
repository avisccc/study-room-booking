import os
import unittest
from unittest.mock import patch

# Flask reads SECRET_KEY when app.py is imported.
with patch.dict(os.environ, {"SECRET_KEY": "weekly-schedule-test-only"}):
    from app import app


class WeeklyScheduleTest(unittest.TestCase):
    def test_student_dashboard_shows_weekly_schedule(self):
        with app.test_client() as client:
            with client.session_transaction() as session:
                session["username"] = "test-student"
                session["role"] = "student"

            response = client.get("/dashboard")

        self.assertEqual(response.status_code, 200)
        self.assertIn("本週討論室時段", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
