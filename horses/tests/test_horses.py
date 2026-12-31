from datetime import date, datetime, time, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from horses import reminders
from horses.models import Club, ClubCheck, Horse, NotificationLog, Report, set_setting


def aware(y, m, d, hh=0, mm=0):
    return timezone.make_aware(datetime(y, m, d, hh, mm))


class Base(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("u", password="pw-12345-xyz")
        self.client.force_login(self.user)
        self.club = Club.objects.create(name="クラブA", check_weekdays="1,4", login_url="https://example.com/login")
        self.horse = Horse.objects.create(club=self.club, name="ホースA", report_url="https://example.com/h/1")
        self.horse2 = Horse.objects.create(club=self.club, name="ホースB")


class ModelTests(Base):
    def test_weekdays(self):
        self.assertEqual(self.club.weekday_list(), [1, 4])
        self.assertEqual(self.club.weekday_display(), "火・金")
        self.assertTrue(self.club.is_check_day(date(2026, 10, 27)))  # 火曜
        self.assertFalse(self.club.is_check_day(date(2026, 10, 28)))

    def test_checked_report_updates_last_checked(self):
        self.assertIsNone(self.horse.last_checked_at)
        Report.objects.create(horse=self.horse, body="x", checked=True)
        self.horse.refresh_from_db()
        self.assertIsNotNone(self.horse.last_checked_at)

    def test_unchecked_report_does_not(self):
        Report.objects.create(horse=self.horse, body="x", checked=False)
        self.horse.refresh_from_db()
        self.assertIsNone(self.horse.last_checked_at)


class ViewTests(Base):
    def test_pages_render(self):
        r = Report.objects.create(horse=self.horse, body="週報の本文", note="メモ")
        for name, args in [
            ("home", []), ("horse_list", []), ("horse_create", []), ("horse_detail", [self.horse.pk]),
            ("horse_update", [self.horse.pk]), ("club_list", []), ("club_create", []),
            ("club_update", [self.club.pk]), ("report_list", []), ("report_create", []),
            ("report_update", [r.pk]), ("settings", []),
        ]:
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 200, name)

    def test_login_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("horse_list")).status_code, 302)
        self.assertEqual(self.client.post(reverse("horse_nochange", args=[self.horse.pk])).status_code, 302)
        self.horse.refresh_from_db()
        self.assertIsNone(self.horse.last_checked_at)

    def test_create_report_updates_status_and_check(self):
        res = self.client.post(reverse("report_create"), {
            "horse": self.horse.pk, "date": "2026-10-27", "kind": "週報", "body": "乗り出し開始",
            "note": "", "checked": "on", "new_status": "乗り出し再開",
        })
        self.assertEqual(res.status_code, 302)
        self.horse.refresh_from_db()
        self.assertEqual(self.horse.status, "乗り出し再開")
        self.assertIsNotNone(self.horse.last_checked_at)

    def test_filters_and_search(self):
        Report.objects.create(horse=self.horse, kind="週報", body="坂路で15-15", date=date(2026, 10, 1))
        Report.objects.create(horse=self.horse2, kind="月報", body="放牧先で順調", date=date(2026, 10, 2), checked=True)
        url = reverse("report_list")
        self.assertContains(self.client.get(url, {"q": "坂路"}), "坂路で15-15")
        self.assertNotContains(self.client.get(url, {"q": "坂路"}), "放牧先")
        self.assertNotContains(self.client.get(url, {"unchecked": "on"}), "放牧先")
        self.assertNotContains(self.client.get(url, {"horse": self.horse.pk}), "放牧先")
        self.assertNotContains(self.client.get(url, {"kind": "週報"}), "放牧先")
        self.assertNotContains(self.client.get(url, {"date_from": "2026-10-02"}), "坂路")

    def test_toggle_report(self):
        r = Report.objects.create(horse=self.horse, body="x")
        self.client.post(reverse("report_toggle", args=[r.pk]), {"next": "/reports/"})
        r.refresh_from_db()
        self.assertTrue(r.checked)

    def test_nochange_and_club_check(self):
        self.client.post(reverse("horse_nochange", args=[self.horse.pk]))
        self.horse.refresh_from_db()
        self.assertIsNotNone(self.horse.last_checked_at)
        self.client.post(reverse("club_check", args=[self.club.pk]), {"date": "2026-10-27"})
        self.assertTrue(ClubCheck.objects.filter(club=self.club, check_date=date(2026, 10, 27)).exists())

    def test_next_param_open_redirect_blocked(self):
        res = self.client.post(reverse("horse_nochange", args=[self.horse.pk]), {"next": "https://evil.example/"})
        self.assertEqual(res["Location"], reverse("home"))

    def test_dashboard_stale_and_unchecked(self):
        self.horse.last_checked_at = timezone.now() - timedelta(days=20)
        self.horse.save()
        res = self.client.get(reverse("home"), {"view": "table"})
        self.assertContains(res, '20日前) <svg class="icon icon-triangle-alert warn"')   # 14日以上: ⚠と赤
        self.assertContains(res, 'class="muted">未確認</td>')                             # ホースB: 一度も確認していない

    def test_club_form_saves_weekdays(self):
        self.client.post(reverse("club_create"), {"name": "B", "weekdays": ["0", "3"], "check_time": "19:00", "notify_chat": "on",
                                                  "maintenance_mode": "fixed", "debit_lag_months": 1, "debit_day": 27})
        self.assertEqual(Club.objects.get(name="B").check_weekdays, "0,3")

    def test_club_with_horses_cannot_be_deleted(self):
        self.client.post(reverse("club_delete", args=[self.club.pk]))
        self.assertTrue(Club.objects.filter(pk=self.club.pk).exists())

    def test_settings_validation_and_save(self):
        extra = {"notify_time": "18:30", "event_notify_days": "7,1,0"}
        res = self.client.post(reverse("settings"), {"discord_webhook_url": "https://evil.example/x", "stale_days": 14, **extra})
        self.assertContains(res, "DiscordのWebhook URL")
        self.client.post(reverse("settings"), {
            "discord_webhook_url": "https://discord.com/api/webhooks/1/abc", "stale_days": 10, **extra})
        from horses.models import get_setting
        self.assertEqual(get_setting("discord_webhook_url"), "https://discord.com/api/webhooks/1/abc")
        self.assertEqual(get_setting("stale_days"), "10")
        # 空欄で保存しても変更されない
        self.client.post(reverse("settings"), {"discord_webhook_url": "", "stale_days": 10, **extra})
        self.assertEqual(get_setting("discord_webhook_url"), "https://discord.com/api/webhooks/1/abc")


class ReminderTests(Base):
    def setUp(self):
        super().setUp()
        set_setting("discord_webhook_url", "https://discord.com/api/webhooks/1/abc")
        self.post = mock.Mock()

    def run_at(self, *args):
        reminders.send_reminders(aware(*args), post=self.post)

    def test_no_webhook_no_send(self):
        set_setting("discord_webhook_url", "")
        self.run_at(2026, 10, 27, 18, 30)
        self.post.assert_not_called()

    def test_sends_once_at_check_time(self):
        self.run_at(2026, 10, 27, 18, 29)   # 火曜・時刻前
        self.post.assert_not_called()
        self.run_at(2026, 10, 27, 18, 30)
        self.run_at(2026, 10, 27, 18, 31)   # 二重送信しない
        self.assertEqual(self.post.call_count, 1)
        msg = self.post.call_args[0][1]
        self.assertIn("クラブA", msg)
        self.assertIn("ホースA", msg)
        self.assertIn("未確認", msg)

    def test_not_check_day(self):
        self.run_at(2026, 10, 29, 18, 30)  # 木曜(前日も確認日ではない)
        self.post.assert_not_called()

    def test_no_notification_when_already_checked(self):
        ClubCheck.objects.create(club=self.club, check_date=date(2026, 10, 27))
        self.run_at(2026, 10, 27, 18, 30)
        self.post.assert_not_called()

    def test_recheck_next_day_if_unchecked(self):
        self.run_at(2026, 10, 27, 18, 30)
        self.run_at(2026, 10, 28, 18, 30)   # 翌日・未確認 → 再通知
        self.assertEqual(self.post.call_count, 2)
        self.assertIn("まだ確認済みになっていません", self.post.call_args[0][1])
        self.run_at(2026, 10, 28, 19, 0)
        self.assertEqual(self.post.call_count, 2)

    def test_no_recheck_if_checked(self):
        self.run_at(2026, 10, 27, 18, 30)
        ClubCheck.objects.create(club=self.club, check_date=date(2026, 10, 27))
        self.run_at(2026, 10, 28, 18, 30)
        self.assertEqual(self.post.call_count, 1)

    def test_catch_up_after_downtime(self):
        self.run_at(2026, 10, 27, 22, 0)   # 起動が遅れても、その日のうちに送る
        self.assertEqual(self.post.call_count, 1)

    def test_failure_retries_then_gives_up(self):
        self.post.side_effect = OSError("boom")
        self.run_at(2026, 10, 27, 18, 30)
        self.run_at(2026, 10, 27, 18, 32)   # 10分未満は再試行しない
        self.assertEqual(self.post.call_count, 1)
        self.run_at(2026, 10, 27, 18, 41)
        self.run_at(2026, 10, 27, 18, 52)
        self.run_at(2026, 10, 27, 19, 10)   # 3回で打ち切り
        self.assertEqual(self.post.call_count, 3)
        log = NotificationLog.objects.get()
        self.assertIsNone(log.sent_at)
        self.assertIn("boom", log.result)

    def test_notify_chat_off(self):
        self.club.notify_chat = False
        self.club.save()
        self.run_at(2026, 10, 27, 18, 30)
        self.post.assert_not_called()
