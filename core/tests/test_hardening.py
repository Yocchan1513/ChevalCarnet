"""見直し(2026-11-13)で直したところ: バックアップと復元、定期処理の追いつき、CSV、設定の読み方。データは sample_data の架空のもの。"""
import io
import os
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import backup_io, health, scheduler
from core.backup import backup_db
from core.csvutil import safe_cell
from finance.models import Attachment, ExtractionCandidate
from horses.models import Club, Horse, get_setting, set_setting


class SampleMixin:
    """sample_data を一時のフォルダ(写真・原本・バックアップ)に入れる"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        files = override_settings(MEDIA_ROOT=self.dir / "u", BACKUP_DIR=self.dir / "bk")
        files.enable()
        self.addCleanup(files.disable)
        call_command("sample_data", stdout=io.StringIO())

    def media(self):
        return sorted(str(p.relative_to(self.dir / "u")) for p in (self.dir / "u").rglob("*") if p.is_file())


class RestoreTests(SampleMixin, TransactionTestCase):
    """復元: ファイルを先に一時の場所へ書き、DB を置き換えてから写す。途中で失敗しても、DB を置き換える前なら何も変えない"""

    def test_roundtrip_keeps_extraction_candidates(self):
        before = list(ExtractionCandidate.objects.values_list("method", "ok", "fields_json"))
        self.assertTrue(before)
        data = backup_io.export_zip()
        ExtractionCandidate.objects.all().delete()
        backup_io.import_zip(io.BytesIO(data))
        self.assertEqual(list(ExtractionCandidate.objects.values_list("method", "ok", "fields_json")), before)
        self.assertEqual(list(backup_io.walk(backup_io.STAGING_DIR)), [])   # 一時の場所のファイルは消える

    def test_old_backup_without_candidates_still_restores(self):
        data = backup_io.export_zip()
        src = zipfile.ZipFile(io.BytesIO(data))
        import json
        meta = json.loads(src.read("data.json"))
        meta["objects"] = [o for o in meta["objects"] if o["model"] != "finance.extractioncandidate"]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name in src.namelist():
                zf.writestr(name, json.dumps(meta) if name == "data.json" else src.read(name))
        backup_io.import_zip(io.BytesIO(buf.getvalue()))
        self.assertEqual(ExtractionCandidate.objects.count(), 0)
        self.assertTrue(Attachment.objects.exists())

    def test_before_restore_copy_does_not_overwrite_the_daily_backup(self):
        daily = backup_db(datetime.now())
        daily_bytes = daily.read_bytes()
        backup_io.import_zip(io.BytesIO(backup_io.export_zip()))
        names = sorted(p.name for p in (self.dir / "bk").iterdir())
        self.assertIn(daily.name, names)
        self.assertEqual(daily.read_bytes(), daily_bytes)
        self.assertEqual(len([n for n in names if n.startswith("db-before-restore-")]), 1)

    def test_failure_while_staging_files_changes_nothing(self):
        data = backup_io.export_zip()
        Club.objects.create(name="あとから足したクラブ")
        files_before = self.media()
        with mock.patch.object(backup_io, "save_exact", side_effect=OSError("空きが無い")), \
                self.assertRaisesMessage(backup_io.BackupError, "何も変えていません"):
            backup_io.import_zip(io.BytesIO(data))
        self.assertTrue(Club.objects.filter(name="あとから足したクラブ").exists())
        self.assertEqual(self.media(), files_before)
        self.assertFalse((self.dir / "bk").exists() and any((self.dir / "bk").glob("db-before-restore-*")))

    def test_failure_in_database_changes_nothing(self):
        from django.core.serializers.base import DeserializationError
        data = backup_io.export_zip()
        Club.objects.create(name="あとから足したクラブ")
        files_before = self.media()
        with mock.patch.object(backup_io.serializers, "deserialize", side_effect=DeserializationError("壊れている")), \
                self.assertRaisesMessage(backup_io.BackupError, "何も変えていません"):
            backup_io.import_zip(io.BytesIO(data))
        self.assertTrue(Club.objects.filter(name="あとから足したクラブ").exists())
        self.assertEqual(self.media(), files_before)

    def test_failure_while_moving_files_keeps_old_files(self):
        data = backup_io.export_zip()
        files_before = [f for f in self.media() if not f.startswith("variants/")]
        real = backup_io.save_exact

        def fail_outside_staging(name, content):
            if not name.startswith(backup_io.STAGING_DIR):
                raise OSError("空きが無い")
            return real(name, content)
        with mock.patch.object(backup_io, "save_exact", side_effect=fail_outside_staging), \
                self.assertRaisesMessage(backup_io.BackupError, "同じファイルでもう一度復元"):
            backup_io.import_zip(io.BytesIO(data))
        for name in files_before:
            self.assertTrue(default_storage.exists(name), name)
        backup_io.import_zip(io.BytesIO(data))                 # もう一度で、そろう
        self.assertEqual(list(backup_io.walk(backup_io.STAGING_DIR)), [])
        self.assertEqual([f for f in self.media() if not f.startswith(("variants/", backup_io.STAGING_DIR))], files_before)

    def test_files_not_in_the_backup_are_removed_after_restore(self):
        data = backup_io.export_zip()
        default_storage.save("invoices/extra.pdf", io.BytesIO(b"%PDF-1.4 extra"))
        backup_io.import_zip(io.BytesIO(data))
        self.assertFalse(default_storage.exists("invoices/extra.pdf"))

    def test_secret_settings_in_a_foreign_zip_do_not_break_restore(self):
        import json
        set_setting("discord_webhook_url", "https://discord.com/api/webhooks/1/now")
        src = zipfile.ZipFile(io.BytesIO(backup_io.export_zip()))
        meta = json.loads(src.read("data.json"))
        meta["objects"].append({"model": "horses.appsetting", "pk": 99999, "fields": {"key": "discord_webhook_url", "value": "old"}})
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name in src.namelist():
                zf.writestr(name, json.dumps(meta) if name == "data.json" else src.read(name))
        backup_io.import_zip(io.BytesIO(buf.getvalue()))
        self.assertEqual(get_setting("discord_webhook_url"), "https://discord.com/api/webhooks/1/now")


class BackupFileTests(TransactionTestCase):
    def test_daily_and_before_restore_are_rotated_separately(self):
        with tempfile.TemporaryDirectory() as d, override_settings(BACKUP_DIR=Path(d), BACKUP_KEEP=2):
            for day in (1, 2, 3):
                backup_db(datetime(2026, 1, day, 3, 0))
            for minute in range(12):
                backup_db(datetime(2026, 1, 3, 10, minute), before_restore=True)
            names = sorted(p.name for p in Path(d).iterdir())
        self.assertEqual([n for n in names if n[3].isdigit()], ["db-20260102.sqlite3", "db-20260103.sqlite3"])
        self.assertEqual(len([n for n in names if n.startswith("db-before-restore-")]), 10)


class ExportViewTests(SampleMixin, TestCase):
    def test_download_is_streamed_from_a_temporary_file(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        res = self.client.get(reverse("backup_export"))
        self.assertTrue(res.streaming)
        self.assertEqual(res["Content-Type"], "application/zip")
        self.assertIn("attachment;", res["Content-Disposition"])
        names = zipfile.ZipFile(io.BytesIO(b"".join(res.streaming_content))).namelist()
        self.assertIn("data.json", names)
        self.assertTrue(any(n.startswith("uploads/invoices/") for n in names))


def at(day, hour, minute=0, month=1):
    return timezone.make_aware(datetime(2026, month, day, hour, minute))


class SchedulerCatchUpTests(TransactionTestCase):
    """バックアップと毎月の下書きは、その時刻に動けなかった時も追いつく。処理ごとの失敗で、ほかの処理を止めない"""

    def tick(self, now):
        with mock.patch.object(scheduler, "run_backup") as backup, mock.patch.object(scheduler, "create_monthly_drafts") as drafts, \
                mock.patch.object(scheduler, "send_all"), mock.patch.object(scheduler, "make_photo_variants"), \
                mock.patch.object(scheduler.paperless, "scheduler_tick"):
            scheduler.tick(now)
        return backup.called, drafts.called

    def test_without_records_only_the_exact_minute_runs(self):
        self.assertEqual(self.tick(at(5, 12)), (False, False))
        self.assertEqual(self.tick(at(6, 3)), (True, False))

    def test_backup_catches_up_once_after_a_missed_minute(self):
        self.tick(at(5, 3))                                  # 5日の分
        self.assertEqual(self.tick(at(6, 2, 59)), (False, False))
        self.assertEqual(self.tick(at(6, 3, 7)), (True, False))    # 03:00 に動けなかった(前の処理が長かった)
        self.assertEqual(self.tick(at(6, 3, 8)), (False, False))   # 2回は動かない

    def test_old_record_of_backup_attempt_is_used(self):
        set_setting(health.BACKUP_AT, at(4, 3).isoformat())      # 前の版のバックアップの記録
        self.assertEqual(self.tick(at(5, 9)), (True, False))

    def test_monthly_drafts_catch_up(self):
        self.tick(at(1, 6))
        self.assertEqual(self.tick(at(20, 9))[1], False)
        self.assertEqual(self.tick(at(1, 5, 59, month=2))[1], False)
        self.assertEqual(self.tick(at(2, 9, month=2))[1], True)    # 2/1 06:00 は止まっていた
        self.assertEqual(self.tick(at(2, 9, 1, month=2))[1], False)

    def test_a_failing_step_does_not_stop_the_rest(self):
        with mock.patch.object(scheduler, "send_all", side_effect=RuntimeError("壊れた")), \
                mock.patch.object(scheduler, "make_photo_variants"), \
                mock.patch.object(scheduler.mailwatch, "check_and_notify") as mail, \
                mock.patch.object(scheduler.paperless, "scheduler_tick") as paper, self.assertLogs("core.scheduler", "ERROR"):
            scheduler.tick(at(5, 12, 5))
        mail.assert_called_once()
        paper.assert_called_once()


class CsvTests(SimpleTestCase):
    def test_formula_like_text_is_quoted(self):
        for text in ("=1+2", "+81", "@SUM(A1)", "-cmd", "\tx"):
            self.assertEqual(safe_cell(text), "'" + text)
        for value in ("-0.2", "-1,000", "1:34.5", "見本特別", "", 12, -300, None):
            self.assertEqual(safe_cell(value), value)


class EnvListTests(SimpleTestCase):
    def test_empty_value_means_default(self):
        from config.settings import env_list
        with mock.patch.dict(os.environ, {"X_TEST_LIST": ""}):
            self.assertEqual(env_list("X_TEST_LIST", "a,b"), ["a", "b"])
        with mock.patch.dict(os.environ, {"X_TEST_LIST": "c, d"}):
            self.assertEqual(env_list("X_TEST_LIST", "a,b"), ["c", "d"])
