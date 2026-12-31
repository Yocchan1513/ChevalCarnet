"""見直し(2026-11-13)で直したところ: 削除の守り、URL の値、通知の文面、用語。データは sample_data の架空のもの。"""
import io
import json
import tempfile
import urllib.error
from datetime import date
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from finance.models import Invoice, Prize
from horses import discord
from horses.models import Club, Horse, Report, set_setting


class Base(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        media = override_settings(MEDIA_ROOT=Path(tmp.name))
        media.enable()
        self.addCleanup(media.disable)
        call_command("sample_data", stdout=io.StringIO())
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club = Club.objects.get(name="見本ホースクラブ")


class DeleteGuardTests(Base):
    def test_horse_with_money_records_cannot_be_deleted(self):
        horse = Prize.objects.first().horse
        page = self.client.get(reverse("horse_delete", args=[horse.pk])).content.decode()
        self.assertIn("削除できません", page)
        self.assertNotIn(">削除する</button>", page)
        res = self.client.post(reverse("horse_delete", args=[horse.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertTrue(Horse.objects.filter(pk=horse.pk).exists())
        self.assertTrue(Prize.objects.filter(horse=horse).exists())

    def test_horse_without_money_records_can_be_deleted_and_the_page_lists_what_goes(self):
        horse = Horse.objects.create(club=self.club, name="サクジョテスト")
        Report.objects.create(horse=horse, date=date(2026, 5, 1), kind="週報", body="架空の近況")
        page = self.client.get(reverse("horse_delete", args=[horse.pk])).content.decode()
        self.assertIn("一緒に削除されるもの: 近況 1件", page)
        res = self.client.post(reverse("horse_delete", args=[horse.pk]))
        self.assertEqual(res.status_code, 302)
        self.assertFalse(Horse.objects.filter(pk=horse.pk).exists())

    def test_club_with_invoices_but_no_horses_cannot_be_deleted(self):
        club = Club.objects.create(name="馬のいないクラブ")
        Invoice.objects.create(club=club, billing_month="2026-04", billed_total=1000, net_total=1000)
        res = self.client.post(reverse("club_delete", args=[club.pk]))
        self.assertContains(res, "請求書 1件 が登録されているため、削除できません")
        self.assertTrue(Club.objects.filter(pk=club.pk).exists())
        empty = Club.objects.create(name="空のクラブ")
        self.assertEqual(self.client.post(reverse("club_delete", args=[empty.pk])).status_code, 302)
        self.assertFalse(Club.objects.filter(pk=empty.pk).exists())


class BadParameterTests(Base):
    def test_non_numeric_ids_do_not_cause_errors(self):
        for url in (reverse("report_create") + "?horse=abc", reverse("report_create") + "?horse=1&continue=1&prev=x",
                    reverse("race_create") + "?copy=abc"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        res = self.client.post(reverse("report_create"), {"horse": "abc", "date": "2026-05-01", "kind": "週報", "body": "x"})
        self.assertEqual(res.status_code, 200)


class NotificationTests(Base):
    def test_discord_does_not_mention_anyone(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            discord.post_discord("https://discord.com/api/webhooks/1/x", "件名: @everyone 見本")
        payload = json.loads(urlopen.call_args[0][0].data)
        self.assertEqual(payload["allowed_mentions"], {"parse": []})

    def test_lockout_notice_does_not_include_the_username(self):
        from core.security import notify_locked_out
        with mock.patch("horses.notify.deliver") as deliver:
            notify_locked_out(None, username="pw-typed-by-mistake", ip_address="192.0.2.1")
        notice = deliver.call_args[0][0]
        self.assertNotIn("pw-typed-by-mistake", notice.body + notice.discord)

    def test_discord_test_error_does_not_show_the_webhook(self):
        url = "https://discord.com/api/webhooks/1/secret-part"
        set_setting("discord_webhook_url", url)
        err = urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        with mock.patch("horses.discord.post_discord", side_effect=err), self.assertLogs("horses.views", "WARNING"):
            res = self.client.post(reverse("settings"), {"stale_days": 14, "notify_time": "18:30", "event_notify_days": "7,1,0", "test": "1"})
        self.assertContains(res, "送信に失敗しました(HTTP 404)")
        self.assertNotContains(res, "secret-part")


class TermTests(Base):
    def test_horse_location_is_called_zaikyu_chi(self):
        horse = Horse.objects.get(name="ミナトノヒカリ")
        page = self.client.get(reverse("horse_detail", args=[horse.pk])).content.decode()
        self.assertIn("<th>在厩地</th>", page)
        self.assertNotIn("<th>在厩場所</th>", page)
