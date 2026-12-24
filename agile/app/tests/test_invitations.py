import os
import unittest

from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from database import init_db
from db_backend import connect, is_pg
from db_fixture import isolated_db
from student_identity import set_student_identity
from invitations import (
    create_invitation,
    respond_invitation,
    cancel_invitation,
)
from weekly_schedule import (
    init_schedule,
    cancel_reservation,
)


class InvitationTest(unittest.TestCase):

    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.db = isolated_db(self, Path(root) / "test.db")

        self.now = datetime(2099, 1, 1, 8, 0)
        self.day = "2099-01-02"

        with patch.dict(os.environ, {
            "DB_PATH": str(self.db),
            "DATABASE_URL": str(self.db) if is_pg(self.db) else "",
            "STUDENT_PASSWORD": "test-student",
            "ADMIN_PASSWORD": "test-admin",
        }):
            init_db()

        init_schedule(self.db)

        with closing(connect(self.db)) as db, db:
            for number in (2, 3, 4):
                db.execute("""
                    INSERT INTO users (
                        username, password_hash, role
                    )
                    VALUES (?, ?, 'student')
                """, (
                    f"student0{number}", "test"
                ))

            for number in (1, 2, 3, 4):
                self.assertIsNone(
                    set_student_identity(
                        db,
                        f"student0{number}",
                        f"S{number:03}",
                        f"s{number}@example.invalid"
                    )
                )

            db.execute("""
                INSERT INTO room_profiles
                VALUES ('A', 3, '白板')
            """)

            db.executemany("""
                INSERT INTO schedule_slots
                VALUES (?, ?, ?, ?, 0)
            """, [
                ("A", self.day, "10:00", "11:00"),
                ("A", self.day, "11:00", "12:00"),
            ])

    def invite(self, members=None, allow=False):

        if members is None:
            members = ["S002", "s3@example.invalid"]

        return create_invitation(
            self.db, "student01", "A",
            self.day, "10:00", "12:00",
            members, allow_waitlist=allow,
            now=self.now
        )

    def reply(self, key, user, accept=True, now=None):

        return respond_invitation(
            self.db, key, user, accept,
            now=now or self.now
        )

    def status(self, key):
        with closing(connect(self.db)) as db:
            return db.execute("""
                SELECT status
                FROM invitation_requests
                WHERE id = ?
            """, (key,)).fetchone()[0]

    def reservation_count(self):
        with closing(connect(self.db)) as db:
            return db.execute("""
                SELECT COUNT(*) FROM reservations
            """).fetchone()[0]

    def test_all_members_must_accept(self):
        key, error = self.invite()

        self.assertIsNone(error)
        self.assertEqual(self.status(key), "pending")
        self.assertEqual(self.reservation_count(), 0)

        self.assertEqual(
            self.reply(key, "student02"),
            ("pending", None)
        )
        self.assertEqual(self.reservation_count(), 0)

        self.assertEqual(
            self.reply(key, "student03"),
            ("confirmed", None)
        )

        self.assertEqual(self.status(key), "confirmed")
        self.assertEqual(self.reservation_count(), 1)

        with closing(connect(self.db)) as db:
            rows = db.execute("""
                SELECT username FROM reservation_members
                ORDER BY username
            """).fetchall()

        self.assertEqual(
            [row[0] for row in rows],
            ["student02", "student03"]
        )

    def test_invalid_invitation_members(self):
        cases = [
            [],
            ["unknown"],
            ["S001"],
            ["S002", "s2@example.invalid"],
        ]

        for members in cases:
            with self.subTest(members=members):
                key, error = self.invite(members)

                self.assertIsNone(key)
                self.assertIsNotNone(error)

    def test_capacity_limit(self):
        key, error = self.invite(
            ["S002", "S003", "S004"]
        )

        self.assertIsNone(key)
        self.assertIsNotNone(error)

    def test_reject_cancels_request(self):
        key, error = self.invite()
        self.assertIsNone(error)

        self.assertEqual(
            self.reply(key, "student02", False),
            ("cancelled", None)
        )

        self.assertEqual(self.status(key), "cancelled")
        self.assertEqual(self.reservation_count(), 0)

    def test_unrelated_and_duplicate_replies(self):
        key, error = self.invite()
        self.assertIsNone(error)

        result, error = self.reply(
            key, "student04"
        )
        self.assertIsNotNone(error)

        self.assertEqual(
            self.reply(key, "student02"),
            ("pending", None)
        )

        result, error = self.reply(
            key, "student02"
        )
        self.assertIsNotNone(error)

    def test_owner_can_cancel(self):
        key, error = self.invite()
        self.assertIsNone(error)

        self.assertIsNotNone(
            cancel_invitation(
                self.db, key, "student02",
                now=self.now
            )
        )

        self.assertIsNone(
            cancel_invitation(
                self.db, key, "student01",
                now=self.now
            )
        )

        self.assertEqual(self.status(key), "cancelled")

    def test_invitation_expires(self):
        key, error = self.invite()
        self.assertIsNone(error)

        result, error = self.reply(
            key, "student02",
            now=datetime(2099, 1, 2, 10, 0)
        )

        self.assertIsNotNone(error)
        self.assertEqual(self.status(key), "cancelled")
        self.assertEqual(self.reservation_count(), 0)

    def test_group_waitlist_and_promotion(self):
        with closing(connect(self.db)) as db, db:
            db.execute("""
                INSERT INTO reservations (
                    room, slot_date, start_time,
                    end_time, username
                )
                VALUES (?, ?, ?, ?, ?)
            """, (
                "A", self.day, "10:00", "12:00",
                "student04"
            ))

        key, error = self.invite(allow=True)
        self.assertIsNone(error)

        self.assertEqual(
            self.reply(key, "student02"),
            ("pending", None)
        )

        self.assertEqual(
            self.reply(key, "student03"),
            ("waiting", None)
        )

        with closing(connect(self.db)) as db:
            row = db.execute("""
                SELECT id, status
                FROM waitlist_entries
                WHERE request_id = ?
            """, (key,)).fetchone()

        self.assertEqual(row[1], "waiting")

        with patch(
            "weekly_schedule.local_now",
            return_value=self.now
        ):
            found, error = cancel_reservation(
                self.db, "student04", "A",
                self.day, "10:00", None
            )

        self.assertTrue(found)
        self.assertIsNone(error)

        with closing(connect(self.db)) as db:
            result = db.execute("""
                SELECT status, reservation_id
                FROM waitlist_entries
                WHERE id = ?
            """, (row[0],)).fetchone()

            self.assertEqual(result[0], "promoted")

            members = db.execute("""
                SELECT username
                FROM reservation_members
                WHERE reservation_id = ?
                ORDER BY username
            """, (result[1],)).fetchall()

        self.assertEqual(
            [member[0] for member in members],
            ["student02", "student03"]
        )