import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from db_fixture import isolated_db
from database import init_db

with patch.dict(os.environ, SECRET_KEY="test-only"):
    import app


class LoginFeedbackTest(unittest.TestCase):
    def test_retry_from_login_form(self):
        root = self.enterContext(TemporaryDirectory())
        db = isolated_db(self, Path(root) / "test.db")
        with patch.dict(os.environ, DATABASE_URL=str(db) if isinstance(db, str) else "",
                        DB_PATH=str(db), STUDENT_PASSWORD="test-only", ADMIN_PASSWORD="other"):
            init_db()
        self.enterContext(patch.object(app, "DB_PATH", db))
        client = app.app.test_client()
        page = client.get("/").text
        self.assertNotIn("登入失敗", page)

        def submit(user, password, html):
            token = re.search(r'name="csrf_token" value="([^"]+)"', html)[1]
            return client.post("/", data=dict(username=user, password=password, csrf_token=token))

        for user in ("unknown", "student01"):
            page = submit(user, "wrong-secret", page).text
            self.assertIn("登入失敗", page)
            self.assertIn(f'value="{user}"', page)
            self.assertNotIn("wrong-secret", page)
            self.assertIn('id="password"', page)
        self.assertEqual(submit("student01", "test-only", page).location, "/dashboard")
