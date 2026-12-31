import json
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from core.backup import backup_db
from core.scheduler import tick
from core.version import version_info


class AuthTests(TestCase):
    def test_home_requires_login(self):
        res = self.client.get("/")
        self.assertRedirects(res, "/login/?next=/", fetch_redirect_response=False)

    def test_login_then_home(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.assertContains(self.client.get("/"), "ホーム")

    def test_healthz_is_public(self):
        self.assertEqual(self.client.get("/healthz").content, b"ok")

    def test_pwa_files(self):
        self.assertEqual(self.client.get("/manifest.webmanifest").json()["lang"], "ja")
        self.assertIn("javascript", self.client.get("/sw.js")["Content-Type"])


class InitAdminTests(TestCase):
    def test_creates_user_once(self):
        import os
        os.environ["ADMIN_USERNAME"] = "me"
        os.environ["ADMIN_PASSWORD"] = "pw-12345-xyz"
        call_command("init_admin")
        call_command("init_admin")
        self.assertEqual(get_user_model().objects.count(), 1)


class BackupTests(TransactionTestCase):
    def test_backup_and_rotation(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as d, self.settings(BACKUP_DIR=Path(d), BACKUP_KEEP=2):
            get_user_model().objects.create_user("u", password="pw-12345-xyz")
            for day in (1, 2, 3):
                dest = backup_db(datetime(2026, 1, day, 3, 0))
            self.assertEqual(len(list(Path(d).glob("db-*.sqlite3"))), 2)
            self.assertFalse((Path(d) / "db-20260101.sqlite3").exists())
            con = sqlite3.connect(dest)
            self.assertEqual(con.execute("select count(*) from auth_user").fetchone()[0], 1)
            con.close()

    def test_tick_only_at_backup_time(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as d, self.settings(BACKUP_DIR=Path(d)):
            tick(datetime(2026, 1, 1, 12, 0))
            self.assertEqual(list(Path(d).glob("*")), [])
            tick(datetime(2026, 1, 1, 3, 0))
            self.assertEqual(len(list(Path(d).glob("*"))), 1)


class VersionTests(TestCase):
    def setUp(self):
        version_info.cache_clear()
        self.addCleanup(version_info.cache_clear)

    def test_label_with_build_info(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "build.json"
            path.write_text(json.dumps({"commit": "a1b2c3d", "built_at": "2026-10-30T13:30:00+00:00"}), encoding="utf-8")
            info = version_info(path)
        self.assertEqual(info["label"], f"v{(Path(settings.BASE_DIR) / 'VERSION').read_text().strip()}(a1b2c3d・2026/10/30 22:30)")

    def test_missing_or_broken_build_info_is_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            broken = Path(d) / "x.json"
            broken.write_text("{", encoding="utf-8")
            for path in (Path(d) / "none.json", broken):
                info = version_info(path)
                self.assertEqual((info["commit"], info["built_at"]), ("不明", "不明"))

    def test_empty_commit_is_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "b.json"
            path.write_text(json.dumps({"commit": "", "built_at": "2026-10-30T13:30:00+00:00"}), encoding="utf-8")
            self.assertEqual(version_info(path)["commit"], "不明")

    def test_shown_on_pages(self):
        self.client.force_login(get_user_model().objects.create_user("v", password="pw-12345-xyz"))
        page = self.client.get(reverse("more")).content.decode()
        self.assertIn('class="side-version"', page)
        self.assertIn("イメージの作成", page)
