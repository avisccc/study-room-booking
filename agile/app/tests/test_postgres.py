import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "requires isolated PostgreSQL test server")
class PostgresTest(unittest.TestCase):
    def test_login_and_competing_reservations(self):
        from db_backend import connect
        from db_fixture import isolated_db
        from database import init_db
        from weekly_schedule import init_schedule, book_slot
        with patch.dict(os.environ, SECRET_KEY="test-only"):
            import app

        url = isolated_db(self, None)
        with patch.dict(os.environ, DATABASE_URL=url, STUDENT_PASSWORD="test-only",
                        ADMIN_PASSWORD="admin-test"):
            init_db()
            init_db()
        with patch.object(app, "DB_PATH", url), patch.dict(app.app.config, WTF_CSRF_ENABLED=False):
            client = app.app.test_client()
            client.post("/", data=dict(username="student01", password="test-only"))
            with client.session_transaction() as session:
                self.assertEqual(session["role"], "student")
        init_schedule(url, demo=True)
        with connect(url) as db:
            db.execute("INSERT INTO schedule_slots VALUES ('X','2099-02-01','10:00','11:00',0)")
        def reserve(user):
            return book_slot(url, user, "X", "2099-02-01", "10:00", "11:00")
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(reserve, ["a", "b"])).count(None), 1)
