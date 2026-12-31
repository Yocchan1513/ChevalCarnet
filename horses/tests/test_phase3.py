import json
from datetime import date, datetime, time
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from finance.models import Invoice
from horses import push, reminders
from horses.models import Club, Event, Horse, NotificationLog, PushSubscription, get_setting, set_setting
from horses.notify import Notice, deliver


def aware(y, m, d, hh=0, mm=0):
    return timezone.make_aware(datetime(y, m, d, hh, mm))


class Base(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club = Club.objects.create(name="クラブA", check_weekdays="1")
        self.horse = Horse.objects.create(club=self.club, name="ホースA")
        set_setting("discord_webhook_url", "https://discord.com/api/webhooks/1/abc")
        self.post = mock.Mock()
        self.push = mock.Mock()


class EventViewTests(Base):
    def test_pages_and_countdown(self):
        today = timezone.localdate()
        Event.objects.create(date=today + timezone.timedelta(days=19), title="JRA番組発表")
        Event.objects.create(date=today - timezone.timedelta(days=2), title="期限切れ")
        for name in ("event_list", "event_create", "home", "more"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)
        page = self.client.get(reverse("event_list")).content.decode()
        self.assertIn("あと19日", page)
        self.assertIn("2日超過", page)
        self.assertIn("あと19日", self.client.get(reverse("home")).content.decode())

    def test_crud_and_done(self):
        res = self.client.post(reverse("event_create"), {"date": "2026-11-16", "title": "番組発表", "horse": self.horse.pk})
        self.assertEqual(res.status_code, 302)
        ev = Event.objects.get()
        self.client.post(reverse("event_done", args=[ev.pk]))
        ev.refresh_from_db()
        self.assertTrue(ev.done)
        self.assertContains(self.client.get(reverse("event_list")), "終わった予定・お知らせ")
        self.client.post(reverse("event_delete", args=[ev.pk]))
        self.assertEqual(Event.objects.count(), 0)

    def test_horse_deleted_keeps_event(self):
        Event.objects.create(date=date(2026, 11, 16), title="x", horse=self.horse)
        self.horse.delete()
        self.assertEqual(Event.objects.get().horse, None)

    def test_settings_new_fields(self):
        res = self.client.post(reverse("settings"), {"discord_webhook_url": "", "stale_days": 14,
                                                     "notify_time": "19:15", "event_notify_days": "1, 7,0"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(get_setting("notify_time"), "19:15")
        self.assertEqual(get_setting("event_notify_days"), "7,1,0")
        bad = self.client.post(reverse("settings"), {"stale_days": 14, "notify_time": "18:30", "event_notify_days": "x"})
        self.assertContains(bad, "数字をカンマで区切って")


class EventReminderTests(Base):
    def run_at(self, *args):
        reminders.send_event_reminders(aware(*args), post=self.post, push=self.push)

    def test_staged_notifications(self):
        Event.objects.create(date=date(2026, 11, 16), title="JRA番組発表")
        self.run_at(2026, 11, 8, 18, 30)    # 8日前: 対象外
        self.post.assert_not_called()
        self.run_at(2026, 11, 9, 18, 29)    # 7日前だが時刻前
        self.post.assert_not_called()
        self.run_at(2026, 11, 9, 18, 30)
        self.run_at(2026, 11, 9, 18, 40)    # 二重送信しない
        self.assertEqual(self.post.call_count, 1)
        self.assertIn("7日後", self.post.call_args[0][1])
        self.run_at(2026, 11, 15, 19, 0)
        self.assertIn("明日", self.post.call_args[0][1])
        self.run_at(2026, 11, 16, 19, 0)
        self.assertIn("今日", self.post.call_args[0][1])
        self.assertEqual(self.post.call_count, 3)
        self.run_at(2026, 11, 17, 19, 0)    # 過ぎた日は送らない
        self.assertEqual(self.post.call_count, 3)

    def test_done_event_is_silent(self):
        Event.objects.create(date=date(2026, 11, 16), title="x", done=True)
        self.run_at(2026, 11, 15, 19, 0)
        self.post.assert_not_called()

    def test_custom_days_and_time(self):
        set_setting("event_notify_days", "3")
        set_setting("notify_time", "20:00")
        Event.objects.create(date=date(2026, 11, 16), title="x", horse=self.horse)
        self.run_at(2026, 11, 15, 19, 0)
        self.run_at(2026, 11, 13, 19, 59)
        self.post.assert_not_called()
        self.run_at(2026, 11, 13, 20, 0)
        self.assertIn("ホースA", self.post.call_args[0][1])


class DebitReminderTests(Base):
    def test_day_before_debit(self):
        inv = Invoice.objects.create(club=self.club, billing_month="2026-09", debit_date=date(2026, 11, 12),
                                     net_total=5381, status="draft")
        reminders.send_debit_reminders(aware(2026, 11, 10, 19), post=self.post, push=self.push)
        self.post.assert_not_called()
        reminders.send_debit_reminders(aware(2026, 11, 11, 19), post=self.post, push=self.push)
        msg = self.post.call_args[0][1]
        self.assertIn("¥5,381", msg)
        self.assertIn("下書き", msg)
        reminders.send_debit_reminders(aware(2026, 11, 11, 20), post=self.post, push=self.push)
        self.assertEqual(self.post.call_count, 1)

    def test_paid_invoice_is_silent(self):
        Invoice.objects.create(club=self.club, billing_month="2026-09", debit_date=date(2026, 11, 12), paid=True)
        reminders.send_debit_reminders(aware(2026, 11, 11, 19), post=self.post, push=self.push)
        self.post.assert_not_called()

    def test_send_all_survives_errors(self):
        Event.objects.create(date=date(2026, 11, 16), title="x")
        self.post.side_effect = OSError("down")
        reminders.send_all(aware(2026, 11, 15, 19), post=self.post, push=self.push)  # 例外を外に出さない


class DeliverTests(Base):
    def notice(self, **kw):
        return Notice(key="k1", title="t", body="b", discord="d", club=kw.get("club"))

    def test_push_only_when_subscribed_and_each_channel_logged_separately(self):
        now = aware(2026, 11, 1, 18)
        deliver(self.notice(), now, self.post, self.push)
        self.post.assert_called_once()
        self.push.assert_not_called()      # 登録端末なし
        PushSubscription.objects.create(endpoint="https://push.example/1", p256dh="p", auth="a")
        deliver(self.notice(), now, self.post, self.push)
        self.assertEqual(self.post.call_count, 1)   # Discordは送信済み
        self.push.assert_called_once_with("t", "b", "/")
        self.assertEqual(set(NotificationLog.objects.values_list("channel", flat=True)), {"discord", "push"})

    def test_one_channel_failing_does_not_block_other(self):
        PushSubscription.objects.create(endpoint="https://push.example/1", p256dh="p", auth="a")
        self.post.side_effect = OSError("down")
        deliver(self.notice(), aware(2026, 11, 1, 18), self.post, self.push)
        self.push.assert_called_once()
        self.assertIsNone(NotificationLog.objects.get(channel="discord").sent_at)
        self.assertIsNotNone(NotificationLog.objects.get(channel="push").sent_at)

    def test_club_channel_preferences(self):
        PushSubscription.objects.create(endpoint="https://push.example/1", p256dh="p", auth="a")
        self.club.notify_chat = False
        self.club.notify_push = False
        self.club.save()
        deliver(self.notice(club=self.club), aware(2026, 11, 1, 18), self.post, self.push)
        self.post.assert_not_called()
        self.push.assert_not_called()

    def test_club_reminder_pushes_too(self):
        PushSubscription.objects.create(endpoint="https://push.example/1", p256dh="p", auth="a")
        reminders.send_reminders(aware(2026, 10, 27, 18, 30), post=self.post, push=self.push)
        title, body, url = self.push.call_args[0]
        self.assertIn("クラブA", title)
        self.assertIn("ホースA", body)


class PushTests(Base):
    def test_vapid_key_is_generated_once(self):
        a = push.vapid_public_key()
        b = push.vapid_public_key()
        self.assertEqual(a, b)
        self.assertTrue(a.startswith("B"))          # 非圧縮の公開鍵(65バイト)はbase64urlで "B…" になる
        self.assertEqual(len(a), 87)
        self.assertTrue(get_setting("vapid_private_key").startswith("-----BEGIN"))

    def test_subscribe_endpoints(self):
        body = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "P", "auth": "A"}}
        res = self.client.post(reverse("push_subscribe"), json.dumps(body), content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.client.post(reverse("push_subscribe"), "{}", content_type="application/json").status_code, 400)
        self.assertEqual(PushSubscription.objects.count(), 1)
        self.client.post(reverse("push_unsubscribe"), json.dumps({"endpoint": body["endpoint"]}), content_type="application/json")
        self.assertEqual(PushSubscription.objects.count(), 0)

    def test_subscribe_requires_login(self):
        self.client.logout()
        res = self.client.post(reverse("push_subscribe"), "{}", content_type="application/json")
        self.assertEqual(res.status_code, 302)

    def test_send_push_delivers_and_prunes_gone_endpoints(self):
        PushSubscription.objects.create(endpoint="https://push.example/ok", p256dh="p", auth="a")
        PushSubscription.objects.create(endpoint="https://push.example/gone", p256dh="p", auth="a")

        def fake(info, **kw):
            if info["endpoint"].endswith("gone"):
                err = push.WebPushException("gone")
                err.response = mock.Mock(status_code=410)
                raise err
            payload = json.loads(kw["data"])
            assert payload["title"] == "題名"

        with mock.patch.object(push, "webpush", side_effect=fake):
            self.assertEqual(push.send_push("題名", "本文", "/x"), 1)
        self.assertEqual(list(PushSubscription.objects.values_list("endpoint", flat=True)), ["https://push.example/ok"])

    def test_send_push_raises_when_nothing_delivered(self):
        PushSubscription.objects.create(endpoint="https://push.example/ok", p256dh="p", auth="a")
        with mock.patch.object(push, "webpush", side_effect=OSError("network")):
            with self.assertRaises(OSError):
                push.send_push("t", "b")
        self.assertEqual(PushSubscription.objects.count(), 1)   # 一時的な失敗では消さない

    def test_settings_page_has_push_ui(self):
        page = self.client.get(reverse("settings")).content.decode()
        self.assertIn('data-vapid-key="', page)
        self.assertIn("core/push.", page)
