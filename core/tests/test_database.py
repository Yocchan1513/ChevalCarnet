"""SQLite の設定(3つのコンテナが同じファイルを開くので WAL)。"""
import shutil
import sqlite3
import tempfile
from pathlib import Path
from unittest import mock

from django.db import connection
from django.db.backends.sqlite3.base import DatabaseWrapper
from django.test import TransactionTestCase, override_settings

from core.backup import backup_db


class WalTests(TransactionTestCase):
    def test_connection_uses_wal(self):
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode")
            mode = cursor.fetchone()[0]
        # テストの DB がメモリ上のときは WAL にできない(memory)。ファイルなら wal
        self.assertIn(mode, ("wal", "memory"))
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA synchronous")
            self.assertEqual(cursor.fetchone()[0], 1)          # NORMAL

    def test_file_database_switches_to_wal_and_backup_opens(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "db.sqlite3"
            sqlite3.connect(path).execute("create table t (x)").connection.close()
            db = sqlite3.connect(path)
            for command in connection.settings_dict["OPTIONS"]["init_command"].split(";"):
                db.execute(command)
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            db.close()
            # 次に開いた時も WAL のまま(ファイルに残る)
            self.assertEqual(sqlite3.connect(path).execute("PRAGMA journal_mode").fetchone()[0], "wal")
        with tempfile.TemporaryDirectory() as d, override_settings(BACKUP_DIR=Path(d)):
            copy = backup_db()
            self.assertEqual(sqlite3.connect(copy).execute("select count(*) from django_migrations").fetchone()[0] > 0, True)

    def test_backup_includes_changes_still_in_wal(self):
        """ほかのコンテナが書いて、まだ本体のファイルに移っていない(-wal にだけある)変更も、毎日のバックアップに入る"""
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "db.sqlite3"
            app = DatabaseWrapper({**connection.settings_dict, "NAME": str(path)})   # このアプリの設定(WAL)で開く
            app.ensure_connection()
            app.connection.execute("create table t (x)")
            other = sqlite3.connect(path)                                            # ほかのコンテナの代わり
            other.execute("PRAGMA wal_autocheckpoint=0")
            other.execute("insert into t values (1)")
            other.commit()
            self.assertGreater((Path(d) / "db.sqlite3-wal").stat().st_size, 0)
            # 本体のファイルだけをコピーすると、最近の変更が抜ける(動いている間に cp で取ってはいけない理由)
            shutil.copy(path, Path(d) / "cp.sqlite3")
            plain = sqlite3.connect(Path(d) / "cp.sqlite3")
            self.assertEqual(plain.execute("select count(*) from sqlite_master where name = 't'").fetchone()[0], 0)
            plain.close()
            with override_settings(BACKUP_DIR=Path(d) / "backups"), mock.patch("core.backup.connection", app):
                copy = sqlite3.connect(backup_db())
            self.assertEqual(copy.execute("select x from t").fetchall(), [(1,)])
            for c in (copy, other, app):
                c.close()
