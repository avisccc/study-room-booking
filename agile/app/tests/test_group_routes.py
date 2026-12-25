from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import re
import unittest
from unittest.mock import patch

from db_backend import connect
from db_fixture import isolated_db
from weekly_schedule import init_schedule
from student_identity import init_student_identities
from invitations import create_invitation

with patch.dict(os.environ, {"SECRET_KEY": "test-only"}):
    import app


class GroupRouteTest(unittest.TestCase):

    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.db = isolated_db(self, Path(root) / "test.db")
        self.now = datetime(2099, 1, 1, 9, 0)
        self.day = "2099-01-02"

        self.enterContext(patch.object(app, "DB_PATH", self.db))
        self.enterContext(
            patch.object(app, "local_now", return_value=self.now)
        )
        self.enterContext(
            patch("weekly_schedule.local_now", return_value=self.now)
        )
        self.enterContext(
            patch("group_routes.local_now", return_value=self.now)
        )
        self.enterContext(
            patch.dict(os.environ, {"MOCK_MAIL_MODE": "success"})
        )
        self.enterContext(
            patch.dict(app.app.config, {
                "WTF_CSRF_ENABLED": True,
                "TESTING": True
            })
        )

        with closing(connect(self.db)) as db, db:
            db.execute("""
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL
                )
            """)

            init_student_identities(db)

            for i in range(1, 5):
                username = f"student{i:02d}"
                db.execute("""
                    INSERT INTO users VALUES (?, ?, ?, ?)
                """, (i, username, "unused", "student"))

                db.execute("""
                    INSERT INTO student_identities
                        (username, student_id, email)
                    VALUES (?, ?, ?)
                """, (
                    username, f"S{i:03d}",
                    f"s{i}@example.invalid"
                ))

        init_schedule(self.db)

        with closing(connect(self.db)) as db, db:
            db.execute("INSERT INTO room_status VALUES ('A', 1)")
            db.execute("""
                INSERT INTO room_profiles VALUES ('A', 4, '白板')
            """)
            db.execute("""
                INSERT INTO schedule_slots
                VALUES ('A', ?, '10:00', '11:00', 0)
            """, (self.day,))

        self.client = app.app.test_client()

    def login(self, username, role="student"):
        with self.client.session_transaction() as session:
            session.clear()
            session["username"] = username
            session["role"] = role

    def token(self, url="/notifications"):
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        match = re.search(
            r'name="csrf_token"\s+value="([^"]+)"',
            page.text
        )
        self.assertIsNotNone(match)
        return match.group(1)

    def invite(self):
        key, error = create_invitation(
            self.db, "student01", "A",
            self.day, "10:00", "11:00",
            ["S002"], now=self.now
        )
        self.assertIsNone(error)
        return key

    def status(self, key):
        with closing(connect(self.db)) as db:
            return db.execute("""
                SELECT status FROM invitation_requests
                WHERE id = ?
            """, (key,)).fetchone()[0]

    def reply(self, key, action):
        return self.client.post(
            "/group-bookings",
            data={
                "id": key,
                "action": action,
                "return_to": "notifications",
                "csrf_token": self.token()
            },
            follow_redirects=True
        )


    def test_expired_invitation_from_notifications(self):
        key = self.invite()
        expired = datetime.fromisoformat(
            self.day + "T10:00"
        )

        with patch(
            "weekly_schedule.local_now",
            return_value=expired
        ):
            self.login("student03")
            self.assertEqual(
                self.client.get("/notifications").status_code,
                200
            )
            self.assertEqual(self.status(key), "pending")

            self.login("student02")
            self.assertEqual(
                self.client.get("/notifications").status_code,
                200
            )
            self.assertEqual(self.status(key), "cancelled")

            self.client.get("/notifications")

            self.login("student01")
            self.client.get("/notifications")

        with closing(connect(self.db)) as db:
            member = db.execute("""
                SELECT status FROM invitation_members
                WHERE request_id = ? AND username = ?
            """, (key, "student02")).fetchone()

            self.assertEqual(member[0], "closed")

            notices = db.execute("""
                SELECT recipient FROM notifications
                WHERE event_key = ?
                  AND kind = '邀請取消'
                ORDER BY recipient
            """, (f"invitation:{key}",)).fetchall()

            self.assertEqual(
                notices,
                [("student01",), ("student02",)]
            )

    def test_owner_expires_invitation_from_notifications(self):
        key = self.invite()
        expired = datetime.fromisoformat(
            self.day + "T10:00"
        )

        self.login("student01")

        with patch(
            "weekly_schedule.local_now",
            return_value=expired
        ):
            response = self.client.get("/notifications")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.status(key), "cancelled")

    def test_accept_from_notifications(self):
        key = self.invite()
        self.login("student02")

        page = self.client.get("/notifications")
        self.assertIn("接受邀請", page.text)

        response = self.reply(key, "accept")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.request.path, "/notifications")
        self.assertEqual(self.status(key), "confirmed")
        self.assertNotIn('name="action" value="accept"', response.text)

    def test_reject_from_notifications(self):
        key = self.invite()
        self.login("student02")

        response = self.reply(key, "reject")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.status(key), "cancelled")
        self.assertIn("已拒絕", response.text)

    def test_other_student_cannot_reply(self):
        key = self.invite()
        self.login("student03")

        response = self.reply(key, "accept")

        self.assertIn("無權回覆此邀請", response.text)
        self.assertEqual(self.status(key), "pending")

    def test_missing_csrf_token_rejected(self):
        key = self.invite()
        self.login("student02")

        response = self.client.post(
            "/group-bookings",
            data={"id": key, "action": "accept"}
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.status(key), "pending")

    def test_guest_and_admin_denied(self):
        self.assertEqual(
            self.client.get("/group-bookings").status_code, 302
        )

        self.login("admin01", "admin")
        self.assertEqual(
            self.client.get("/group-bookings").status_code, 403
        )

    def test_waitlist_from_dashboard(self):
        with closing(connect(self.db)) as db, db:
            db.execute("""
                INSERT INTO reservations
                    (room, slot_date, start_time, end_time, username)
                VALUES ('A', ?, '10:00', '11:00', 'student01')
            """, (self.day,))

        self.login("student04")

        url = f"/dashboard?date={self.day}"
        page = self.client.get(url)

        self.assertEqual(page.status_code, 200)
        self.assertIn('class="waitlist-join"', page.text)

        response = self.client.post(
            "/group-bookings",
            data={
                "action": "join",
                "room": "A",
                "date": self.day,
                "start_time": "10:00",
                "end_time": "11:00",
                "csrf_token": self.token(url)
            },
            follow_redirects=True
        )

        self.assertEqual(response.status_code, 200)

        with closing(connect(self.db)) as db:
            row = db.execute("""
                SELECT status FROM waitlist_entries
                WHERE username = 'student04'
            """).fetchone()

        self.assertIsNotNone(row)
        self.assertEqual(row[0], "waiting")


    def test_group_booking_changes_notify_members(self):
        from weekly_schedule import (
            reschedule_reservation,
            cancel_reservation
        )

        key = self.invite()
        self.login("student02")
        self.reply(key, "accept")

        with closing(connect(self.db)) as db, db:
            reservation_id = db.execute("""
                SELECT reservation_id
                FROM invitation_requests WHERE id = ?
            """, (key,)).fetchone()[0]

            db.execute("""
                INSERT INTO schedule_slots
                VALUES ('A', ?, '11:00', '12:00', 0)
            """, (self.day,))

        found, error = reschedule_reservation(
            self.db, "student01", reservation_id,
            ("A", self.day, "11:00", "12:00")
        )
        self.assertTrue(found)
        self.assertIsNone(error)

        found, error = cancel_reservation(
            self.db, "student01", "A",
            self.day, "11:00", reservation_id
        )
        self.assertTrue(found)
        self.assertIsNone(error)

        with closing(connect(self.db)) as db:
            for kind in ("預約修改", "預約取消"):
                recipients = {
                    row[0] for row in db.execute("""
                        SELECT recipient FROM notifications
                        WHERE kind = ?
                    """, (kind,)).fetchall()
                }

                self.assertEqual(
                    recipients, {"student01", "student02"}
                )

    def test_group_booking_capacity_protection(self):
        from weekly_schedule import (
            save_room, reschedule_reservation
        )

        key = self.invite()
        self.login("student02")
        self.reply(key, "accept")

        with closing(connect(self.db)) as db:
            reservation_id = db.execute("""
                SELECT reservation_id
                FROM invitation_requests WHERE id = ?
            """, (key,)).fetchone()[0]

        # 不可縮小既有多人預約的房間容量
        error = save_room(self.db, "A", "A", "1", "白板")
        self.assertIsNotNone(error)

        # 建立容量不足的另一間房間
        self.assertIsNone(
            save_room(self.db, "", "B", "1", "白板")
        )

        with closing(connect(self.db)) as db, db:
            db.execute("""
                INSERT INTO schedule_slots
                VALUES ('B', ?, '10:00', '11:00', 0)
            """, (self.day,))

        found, error = reschedule_reservation(
            self.db, "student01", reservation_id,
            ("B", self.day, "10:00", "11:00")
        )
        self.assertTrue(found)
        self.assertIsNotNone(error)

        with closing(connect(self.db)) as db:
            room = db.execute("""
                SELECT room FROM reservations WHERE id = ?
            """, (reservation_id,)).fetchone()[0]

            capacity = db.execute("""
                SELECT capacity FROM room_profiles
                WHERE room = 'A'
            """).fetchone()[0]

        self.assertEqual(room, "A")
        self.assertEqual(capacity, 4)


if __name__ == "__main__":
    unittest.main()
