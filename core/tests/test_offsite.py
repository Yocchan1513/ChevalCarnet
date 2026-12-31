"""バックアップを S3互換ストレージ(RustFS)に送る。S3 はメモリ上の小さな偽物で確かめる(実物は開発環境の RustFS で確認)。"""
import io
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core import offsite, scheduler
from horses.models import Club

S3 = dict(S3_ENDPOINT_URL="http://rustfs:9000", S3_ACCESS_KEY_ID="k", S3_SECRET_ACCESS_KEY="s", S3_BUCKET="b",
          S3_BACKUP_PREFIX="backups/", S3_BACKUP_KEEP=3)


class FakeS3:
    """boto3 の S3 クライアントのうち、使う所だけ"""

    def __init__(self, fail=False, wrong_size=False):
        self.objects, self.fail, self.wrong_size = {}, fail, wrong_size

    def upload_fileobj(self, fh, bucket, key):
        if self.fail:
            raise ConnectionError("接続できません")
        self.objects[key] = fh.read()

    def head_object(self, Bucket, Key):
        return {"ContentLength": len(self.objects[Key]) + (1 if self.wrong_size else 0)}

    def get_paginator(self, name):
        objects = self.objects

        class Paginator:
            def paginate(self, Bucket, Prefix):
                return [{"Contents": [{"Key": k, "Size": len(v), "LastModified": datetime(2026, 10, 1)}
                                      for k, v in sorted(objects.items()) if k.startswith(Prefix)]}]
        return Paginator()

    def delete_object(self, Bucket, Key):
        del self.objects[Key]

    def head_bucket(self, Bucket):
        return {}


def at(day, hour=3, minute=0):
    return timezone.make_aware(datetime(2026, 10, day, hour, minute))


@override_settings(**S3)
class SendTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        ctx = override_settings(MEDIA_ROOT=Path(self.tmp.name))
        ctx.enable()
        self.addCleanup(ctx.disable)
        Club.objects.create(name="見本ホースクラブ")
        self.s3 = FakeS3()

    def test_sends_full_zip(self):
        key = offsite.send_backup(at(29), client=self.s3)
        self.assertEqual(key, "backups/horse-backup-20261029-030000.zip")
        zf = zipfile.ZipFile(io.BytesIO(self.s3.objects[key]))
        self.assertIn("data.json", zf.namelist())
        self.assertIn("見本ホースクラブ", zf.read("data.json").decode())

    def test_keeps_only_the_newest_generations(self):
        for day in range(20, 25):
            self.s3.objects[f"backups/horse-backup-202610{day}-030000.zip"] = b"old"
        self.s3.objects["backups/memo.txt"] = b"keep"                      # 名前の形が違うものには触らない
        offsite.send_backup(at(29), client=self.s3)
        names = sorted(k for k in self.s3.objects if k.endswith(".zip"))
        self.assertEqual(names, ["backups/horse-backup-20261023-030000.zip", "backups/horse-backup-20261024-030000.zip",
                                 "backups/horse-backup-20261029-030000.zip"])
        self.assertIn("backups/memo.txt", self.s3.objects)

    @override_settings(S3_BACKUP_KEEP=0)
    def test_keep_zero_still_keeps_the_latest(self):
        offsite.send_backup(at(28), client=self.s3)
        offsite.send_backup(at(29), client=self.s3)
        self.assertEqual(list(self.s3.objects), ["backups/horse-backup-20261029-030000.zip"])

    def test_size_mismatch_is_an_error(self):
        with self.assertRaises(offsite.OffsiteError):
            offsite.send_backup(at(29), client=FakeS3(wrong_size=True))

    @override_settings(S3_BUCKET="")
    def test_not_configured_does_nothing(self):
        with mock.patch("core.s3.client") as client:
            self.assertIsNone(offsite.send_backup(at(29)))
        client.assert_not_called()

    def test_failure_is_notified_and_not_raised(self):
        with mock.patch("core.s3.client", return_value=FakeS3(fail=True)), mock.patch("horses.notify.deliver") as deliver:
            self.assertIsNone(offsite.send_and_notify(at(29)))
        notice = deliver.call_args[0][0]
        self.assertEqual(notice.key, "offsite-failed:20261029")
        self.assertIn("サーバー内のバックアップは残っています", notice.discord)
        self.assertIn("接続できません", notice.discord)

    def test_export_to_file_matches_bytes(self):
        with tempfile.TemporaryFile() as fh:
            from core.backup_io import export_zip
            export_zip(fh)
            fh.seek(0)
            self.assertEqual(sorted(zipfile.ZipFile(fh).namelist()), sorted(zipfile.ZipFile(io.BytesIO(export_zip())).namelist()))

    def test_command(self):
        with mock.patch("core.s3.client", return_value=self.s3):
            out = io.StringIO()
            call_command("offsite_backup", stdout=out)
            self.assertIn("に送りました: backups/horse-backup-", out.getvalue())
            out = io.StringIO()
            call_command("offsite_backup", "--list", stdout=out)
            self.assertIn("1件(残す世代: 3)", out.getvalue())
            call_command("offsite_backup", "--check", stdout=io.StringIO())
        with mock.patch("core.s3.client", return_value=FakeS3(fail=True)), self.assertRaises(CommandError):
            call_command("offsite_backup", stdout=io.StringIO())

    @override_settings(S3_ENDPOINT_URL="")
    def test_command_without_settings(self):
        with self.assertRaises(CommandError):
            call_command("offsite_backup", stdout=io.StringIO())


class SchedulerTests(TransactionTestCase):
    """03:00 のバックアップのあとに送る。送信に失敗しても、サーバー内のバックアップは残る(sqlite の backup を使うので TransactionTestCase)"""

    def test_local_backup_survives_offsite_failure(self):
        with tempfile.TemporaryDirectory() as d, override_settings(BACKUP_DIR=Path(d), MEDIA_ROOT=Path(d) / "u", **S3), \
                mock.patch("core.s3.client", return_value=FakeS3(fail=True)), mock.patch("horses.notify.deliver") as deliver, \
                mock.patch.object(scheduler, "send_all"), mock.patch.object(scheduler, "make_photo_variants"):
            scheduler.tick(at(29))
            self.assertTrue((Path(d) / "db-20261029.sqlite3").exists())
            self.assertEqual(deliver.call_args[0][0].title, "バックアップの送信に失敗しました")

    def test_not_sent_at_other_times(self):
        with mock.patch.object(scheduler.offsite, "send_and_notify") as send, mock.patch.object(scheduler, "send_all"), \
                mock.patch.object(scheduler, "make_photo_variants"):
            scheduler.tick(at(29, 4, 0))
        send.assert_not_called()
