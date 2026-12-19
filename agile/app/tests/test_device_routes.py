
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import unittest
from unittest.mock import patch

from db_backend import connect
from db_fixture import isolated_db
from weekly_schedule import init_schedule

with patch.dict(os.environ, {"SECRET_KEY": "test-only"}):
    import app


class DeviceRouteTest(unittest.TestCase):

    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.db = isolated_db(self, Path(root) / "test.db")
        self.now = datetime(2099, 1, 1, 9, 5)

        self.enterContext(patch.object(app, "DB_PATH", self.db))
        self.enterContext(
            patch.object(app, "local_now", return_value=self.now)
        )
        self.enterContext(
            patch("weekly_schedule.local_now", return_value=self.now)
        )
        self.enterContext(
            patch.dict(app.app.config, {"WTF_CSRF_ENABLED": False})
        )

        init_schedule(self.db)

        with closing(connect(self.db)) as db, db:
            db.executemany("""
                INSERT INTO reservations
                    (id, room, slot_date, start_time, end_time, username)
                VALUES (?, ?, '2099-01-01', '09:00', '10:00', ?)
            """, [
                (1, "A", "student1"),
                (2, "B", "student1"),
            ])

            db.execute("""
                INSERT INTO check_ins
                    (reservation_id, checked_at, staff)
                VALUES (1, '2099-01-01T09:00:00', 'staff')
            """)

        self.client = app.app.test_client()
        self.url = "/reservations/1/devices"

    def login(self, username, role):
        with self.client.session_transaction() as session:
            session.clear()
            session["username"] = username
            session["role"] = role

    def submit(self, url=None, device="light", action="on"):
        return self.client.post(
            url or self.url,
            data={"device": device, "action": action},
            follow_redirects=True
        )

    def log_count(self):
        with closing(connect(self.db)) as db:
            return db.execute(
                "SELECT COUNT(*) FROM device_logs"
            ).fetchone()[0]

    def test_guest_cannot_control_devices(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)

        response = self.client.post(
            self.url,
            data={"device": "light", "action": "on"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.log_count(), 0)

    def test_admin_and_other_student_denied(self):
        self.login("staff", "admin")
        self.assertEqual(
            self.client.get(self.url).status_code, 403
        )
        self.assertEqual(self.submit().status_code, 403)

        self.login("student2", "student")
        self.assertEqual(
            self.client.get(self.url).status_code, 403
        )
        self.assertEqual(
            self.client.get("/devices/1").status_code, 403
        )
        self.assertEqual(self.submit().status_code, 403)
        self.assertEqual(self.log_count(), 0)

    def test_unchecked_student_cannot_control_devices(self):
        self.login("student1", "student")

        response = self.submit(
            url="/reservations/2/devices"
        )
        self.assertIn("尚未報到", response.text)
        self.assertEqual(self.log_count(), 0)

    def test_owner_can_control_and_monitor(self):
        self.login("student1", "student")

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("全部啟用", response.text)

        response = self.submit()
        self.assertEqual(response.status_code, 200)

        with closing(connect(self.db)) as db:
            row = db.execute("""
                SELECT device, active
                FROM device_states
                WHERE reservation_id = 1
            """).fetchone()

            self.assertEqual(tuple(row), ("light", 1))

        response = self.client.get("/devices/1")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('name="action"', response.text)
        self.assertEqual(self.log_count(), 1)

    def test_invalid_device_and_action_rejected(self):
        self.login("student1", "student")

        self.assertEqual(
            self.submit(device="invalid").status_code, 400
        )
        self.assertEqual(
            self.submit(action="invalid").status_code, 400
        )
        self.assertEqual(self.log_count(), 0)

    def test_missing_csrf_token_rejected(self):
        self.login("student1", "student")

        with patch.dict(app.app.config, {"WTF_CSRF_ENABLED": True}):
            response = self.client.post(
                self.url,
                data={"device": "light", "action": "on"}
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.log_count(), 0)


if __name__ == "__main__":
    unittest.main()
