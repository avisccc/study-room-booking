from db_fixture import isolated_db
from contextlib import closing
import os
from pathlib import Path
import re
from db_backend import connect
from tempfile import TemporaryDirectory
import unittest

from unittest.mock import patch

with patch.dict(os.environ, {"SECRET_KEY": "room-management-test-only"}):
    import app

from weekly_schedule import book_slot, init_schedule


class RoomManagementTest(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.db = isolated_db(self, Path(temp) / "test.db")
        self.day = "2099-04-01"
        init_schedule(self.db)
        with closing(connect(self.db)) as db, db:
            db.executemany(
                "INSERT INTO schedule_slots VALUES (?, ?, '13:00', '14:00', 0)",
                [(room, self.day) for room in ("空房測試", "占用測試")],
            )
        self.assertIsNone(book_slot(self.db, "student", "占用測試", self.day, "13:00", "14:00"))
        self.enterContext(patch.object(app, "DB_PATH", self.db))
        self.client = app.app.test_client()

    def sign_in(self, role):
        with self.client.session_transaction() as session:
            session.update(username=role, role=role)

    def deactivate(self, room):
        path = "/admin/rooms" if self.role_is_admin else f"/dashboard?date={self.day}"
        page = self.client.get(path).get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page)
        self.assertIsNotNone(token)
        return self.client.post("/admin/rooms/status", data={
            "name": room, "active": "0", "csrf_token": token.group(1),
        }, follow_redirects=True)

    def test_disabled_room_is_hidden_and_cannot_be_booked(self):
        self.role_is_admin = True
        self.sign_in("admin")
        self.assertEqual(self.deactivate("空房測試").status_code, 200)
        self.sign_in("student")
        page = self.client.get(f"/dashboard?date={self.day}").get_data(as_text=True)
        self.assertNotIn("空房測試", page)
        self.assertIn("占用測試", page)
        self.assertIn("停用", book_slot(self.db, "student", "空房測試", self.day, "13:00", "14:00") or "")

    def test_cannot_disable_room_with_effective_reservation(self):
        self.role_is_admin = True
        self.sign_in("admin")
        page = self.deactivate("占用測試").get_data(as_text=True)
        self.assertIn("仍有有效預約", page)
        self.sign_in("student")
        page = self.client.get(f"/dashboard?date={self.day}").get_data(as_text=True)
        self.assertIn("占用測試", page)

    def test_student_cannot_disable_room(self):
        self.role_is_admin = False
        self.sign_in("student")
        self.assertEqual(self.deactivate("空房測試").status_code, 403)

    def save(self, name, capacity="4", original="", role="admin"):
        self.sign_in(role)
        path = "/admin/rooms" if role == "admin" else "/dashboard"
        page = self.client.get(path).get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page)
        return self.client.post("/admin/rooms/profile", data={
            "name": name, "capacity": capacity, "original": original,
            "equipment": "白板，投影機,白板", "csrf_token": token.group(1),
        }, follow_redirects=True)

    def test_create_room_and_validate_profile(self):
        self.assertIn("白板、投影機", self.save("新房").get_data(as_text=True))
        self.assertIn("名稱已存在", self.save("新房").get_data(as_text=True))
        self.assertIn("正整數", self.save("錯誤", "0").get_data(as_text=True))

    def test_rename_preserves_booking(self):
        self.assertIn("新名稱", self.save("新名稱", original="占用測試").get_data(as_text=True))
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT room FROM reservations").fetchone()[0], "新名稱")
        self.assertIn("已被預約", book_slot(self.db, "b", "新名稱", self.day, "13:00", "14:00"))

    def test_student_cannot_create_room(self):
        self.assertEqual(self.save("禁止", role="student").status_code, 403)
