"""定期処理の見張り。値はすべて架空で、Discord にはつながない。"""
from datetime import datetime, time, timedelta
from pathlib import Path
from unittest import mock
import tempfile

from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core import health, scheduler
from horses import mailwatch
from horses.models import NotificationLog, set_setting
from horses.notify import Notice

MAIL = dict(MAIL_IMAP_HOST="imap.example.com", MAIL_IMAP_USER="u", MAIL_IMAP_PASSWORD="p")


def at(day, hour=8, minute=0):
    return timezone.make_aware(datetime(2026, 10, day, hour, minute))


class Base(TestCase):
    def setUp(self):
        set_setting("discord_webhook_url", "https://discord.com/api/webhooks/example")
        patcher = mock.patch("horses.discord.post_discord")
        self.post = patcher.start()
        self.addCleanup(patcher.stop)

    def sent(self):
        return [c.args[1] for c in self.post.call_args_list]


class DailyTests(Base):
    def test_sends_once_after_the_time_with_details(self):
        health.record_backup(at(10, 3), True, health.OK)
        with override_settings(**MAIL):
            health.record_mail(at(10, 7, 55), True)
            health.send_daily(at(10, 7, 59))
            self.assertEqual(self.sent(), [])
            health.send_daily(at(10, 8, 0))
            health.send_daily(at(10, 8, 1))
        self.assertEqual(len(self.sent()), 1)
        text = self.sent()[0]
        self.assertIn("定期処理は動いています", text)
        self.assertIn("バックアップ: 2026/10/10 03:00 成功、外部ストレージへも送信", text)
        self.assertIn("メールの確認: 2026/10/10 07:55 成功", text)
        self.assertIn("確認が必要なもの: なし", text)
        health.send_daily(at(11, 8, 0))
        self.assertEqual(len(self.sent()), 2)

    def test_adds_the_number_of_things_to_check(self):
        with mock.patch("horses.attention.items", return_value=[{}, {}, {}]):
            health.send_daily(at(10))
        self.assertIn("確認が必要なもの: 3件", self.sent()[0])

    def test_catches_up_when_started_late_and_reports_failures(self):
        health.record_backup(at(9, 3), True, health.OK)
        health.record_backup(at(10, 3), False, health.FAILED)
        with override_settings(**MAIL):
            health.record_mail(at(10, 7), True)
            health.record_mail(at(10, 7, 5), False)
            health.send_daily(at(10, 21, 0))
        text = self.sent()[0]
        self.assertIn("⚠ 失敗(最後の成功 2026/10/09 03:00)", text)
        self.assertIn("⚠ 外部ストレージへの送信は失敗", text)
        self.assertIn("メールの確認: ⚠ 2026/10/10 07:05 に失敗(最後の成功 2026/10/10 07:00)", text)

    def test_nothing_yet_and_mail_not_configured(self):
        with override_settings(MAIL_IMAP_HOST=""):
            health.send_daily(at(10))
        self.assertIn("バックアップ: まだありません\nメールの確認: 未設定", self.sent()[0])

    @override_settings(HEALTH_DAILY_ENABLED=False)
    def test_can_be_turned_off(self):
        health.send_daily(at(10))
        self.assertEqual(self.sent(), [])

    @override_settings(HEALTH_DAILY_TIME=time(6, 30))
    def test_time_can_be_changed(self):
        health.send_daily(at(10, 6, 29))
        self.assertEqual(self.sent(), [])
        health.send_daily(at(10, 6, 30))
        self.assertEqual(len(self.sent()), 1)

    def test_daily_is_discord_only_but_alerts_also_push(self):
        with mock.patch("horses.notify.push_module.has_subscribers", return_value=True), mock.patch("horses.notify.push_module.send_push") as push:
            health.send_daily(at(10))
            push.assert_not_called()
            health._alert("backup", "バックアップ", at(1), at(10))
            push.assert_called_once()


class LateTests(Base):
    def test_backup_late_after_26_hours_once_per_episode(self):
        NOT_SET = health.NOT_SET
        health.record_backup(at(10, 3), True, NOT_SET)
        health.check_late(at(11, 5, 0))
        self.assertEqual(self.sent(), [])
        health.check_late(at(11, 5, 1))
        health.check_late(at(11, 5, 2))
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("止まっているかもしれません", self.sent()[0])
        self.assertIn("バックアップが予定より遅れています。最後の成功は 2026/10/10 03:00", self.sent()[0])
        health.record_backup(at(12, 3), True, NOT_SET)
        health.check_late(at(12, 4))
        self.assertEqual(len(self.sent()), 1)
        health.check_late(at(13, 6))
        self.assertEqual(len(self.sent()), 2)

    def test_failed_backup_counts_as_late(self):
        health.record_backup(at(10, 3), True, health.NOT_SET)
        health.record_backup(at(11, 3), False, health.NOT_SET)
        health.check_late(at(11, 5, 1))
        self.assertEqual(len(self.sent()), 1)

    def test_no_alert_right_after_install(self):
        with override_settings(**MAIL):
            health.check_late(at(10))
            self.assertEqual(self.sent(), [])
            health.check_late(at(10, 8, 30))
            self.assertEqual(self.sent(), [])
            health.check_late(at(10, 9, 1))             # メールは1時間、1回も成功していない
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("メールの確認が予定より遅れています", self.sent()[0])

    @override_settings(MAIL_CHECK_MINUTES=5, HEALTH_MAIL_LATE_MINUTES=60, **MAIL)
    def test_mail_late(self):
        health.record_mail(at(10, 7), True)
        health.check_late(at(10, 8))
        self.assertEqual(self.sent(), [])
        health.check_late(at(10, 8, 1))
        self.assertEqual(len(self.sent()), 1)

    @override_settings(MAIL_IMAP_HOST="")
    def test_mail_not_configured_is_ignored(self):
        health.check_late(at(10))
        health.check_late(at(20))
        self.assertTrue(all("バックアップ" in t for t in self.sent()))

    @override_settings(HEALTH_ALERT_ENABLED=False)
    def test_alerts_can_be_turned_off(self):
        health.record_backup(at(1, 3), True, health.NOT_SET)
        health.check_late(at(20))
        self.assertEqual(self.sent(), [])

    @override_settings(HEALTH_BACKUP_LATE_HOURS=2)
    def test_limit_can_be_changed(self):
        health.record_backup(at(10, 3), True, health.NOT_SET)
        health.check_late(at(10, 5, 1))
        self.assertEqual(len(self.sent()), 1)

    def test_failure_to_send_is_retried_by_the_notice_log(self):
        self.post.side_effect = OSError("つながらない")
        health.send_daily(at(10))
        log = NotificationLog.objects.get(key="health-daily:20261010")
        self.assertIsNone(log.sent_at)
        self.post.side_effect = None
        health.send_daily(at(10, 8, 11))
        log.refresh_from_db()
        self.assertIsNotNone(log.sent_at)

    def test_run_never_raises(self):
        with mock.patch.object(health, "check_late", side_effect=RuntimeError("x")):
            health.run(at(10))


class MailRecordTests(TestCase):
    def test_success_and_failure_are_recorded(self):
        with override_settings(**MAIL), mock.patch.object(mailwatch, "check", return_value=[]):
            mailwatch.check_and_notify(at(10, 7))
        self.assertEqual(health._time(health.MAIL_OK_AT), at(10, 7))
        with override_settings(**MAIL), mock.patch.object(mailwatch, "check", side_effect=OSError("つながらない")):
            mailwatch.check_and_notify(at(10, 8))
        self.assertEqual(health._time(health.MAIL_ERROR_AT), at(10, 8))
        self.assertEqual(health._time(health.MAIL_OK_AT), at(10, 7))

    @override_settings(MAIL_IMAP_HOST="")
    def test_not_configured_records_nothing(self):
        mailwatch.check_and_notify(at(10, 7))
        self.assertIsNone(health._time(health.MAIL_OK_AT))


class SchedulerTests(TransactionTestCase):
    def tick(self, now, **patches):
        with mock.patch.object(scheduler, "send_all"), mock.patch.object(scheduler, "make_photo_variants"), mock.patch.object(scheduler.offsite, "send_and_notify", return_value=patches.get("sent")), \
                mock.patch.object(scheduler.offsite.s3, "configured", return_value=patches.get("configured", False)):
            scheduler.tick(now)

    def test_backup_result_is_recorded(self):
        with tempfile.TemporaryDirectory() as d, override_settings(BACKUP_DIR=Path(d), MEDIA_ROOT=Path(d) / "u"):
            self.tick(at(10, 3), sent="key", configured=True)
        self.assertEqual(health._time(health.BACKUP_OK_AT), at(10, 3))
        self.assertEqual(health.get_setting(health.OFFSITE_RESULT), health.OK)

    def test_failed_local_backup_is_recorded_and_the_rest_still_runs(self):
        with mock.patch.object(scheduler, "backup_db", side_effect=OSError("書けない")), mock.patch.object(scheduler.mailwatch, "prune_archive") as prune:
            self.tick(at(10, 3), configured=True)
        self.assertEqual(health.get_setting(health.BACKUP_RESULT), health.FAILED)
        self.assertEqual(health.get_setting(health.OFFSITE_RESULT), health.FAILED)
        self.assertIsNone(health._time(health.BACKUP_OK_AT))
        prune.assert_called_once()

    def test_tick_runs_the_health_check_every_minute(self):
        with mock.patch.object(scheduler.health, "run") as run:
            self.tick(at(10, 12, 34))
        run.assert_called_once_with(at(10, 12, 34))


class NoticeTests(TestCase):
    def test_push_stays_on_by_default(self):
        self.assertTrue(Notice(key="k", title="t", body="b", discord="d").push)


class HealthzTests(TestCase):
    """外の死活監視(Uptime Kuma)が見る URL。ログイン不要で、短い文字だけを返す"""

    def test_ok_and_not_cached(self):
        res = self.client.get("/healthz")
        self.assertEqual((res.status_code, res.content), (200, b"ok"))
        self.assertIn("no-store", res["Cache-Control"])
        self.assertNotIn("Set-Cookie", res.headers)

    def test_db_error_is_503(self):
        with mock.patch("core.views.connection.cursor", side_effect=Exception("壊れた")):
            res = self.client.get("/healthz")
        self.assertEqual((res.status_code, res.content), (503, b"db error"))

    def test_scheduler_ok_only_within_ten_minutes(self):
        url = "/healthz/scheduler"
        self.assertEqual((self.client.get(url).status_code, self.client.get(url).content), (503, b"stale"))   # まだ一度も動いていない
        scheduler.tick(timezone.now())
        res = self.client.get(url)
        self.assertEqual((res.status_code, res.content), (200, b"ok"))
        self.assertIn("no-store", res["Cache-Control"])
        health.record_tick(timezone.now() - timedelta(minutes=9))
        self.assertEqual(self.client.get(url).status_code, 200)
        health.record_tick(timezone.now() - timedelta(minutes=11))
        self.assertEqual((self.client.get(url).status_code, self.client.get(url).content), (503, b"stale"))
