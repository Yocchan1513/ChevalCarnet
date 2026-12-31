"""データの置き場に書けない時は、直し方を出して起動しない(tools/check_data_dir.py)"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import skipIf

from django.conf import settings
from django.test import SimpleTestCase


class DataDirTests(SimpleTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "uploads" / "photos").mkdir(parents=True)
        for name in ("db.sqlite3", "uploads/photos/a.jpg"):
            (self.root / name).write_text("x")

    def check(self, root=None):
        return subprocess.run([sys.executable, "tools/check_data_dir.py"], cwd=settings.BASE_DIR, capture_output=True, text=True,
                              env={**os.environ, "DATA_DIR": str(root or self.root)})

    def test_usable(self):
        res = self.check()
        self.assertEqual((res.returncode, res.stderr), (0, ""))

    def test_missing_folder(self):
        self.assertEqual(self.check(self.root / "none").returncode, 1)

    @skipIf(os.getuid() == 0, "root は何でも書ける")
    def test_unusable_file_or_folder_is_reported(self):
        for name, mode in (("db.sqlite3", 0o444), ("uploads/photos/a.jpg", 0o000), ("uploads/photos", 0o500)):
            with self.subTest(name):
                path = self.root / name
                before = path.stat().st_mode
                path.chmod(mode)
                res = self.check()
                path.chmod(before)
                self.assertEqual(res.returncode, 1)
                self.assertIn(name, res.stderr)
                self.assertIn(f"sudo chown -R {os.getuid()}:{os.getgid()} data", res.stderr)

    def test_image_runs_as_a_normal_user(self):
        self.assertIn("\nUSER 1000:1000\n", (Path(settings.BASE_DIR) / "Dockerfile").read_text(encoding="utf-8"))
