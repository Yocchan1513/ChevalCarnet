"""金額と日付の書き方。値はすべて架空。"""
from datetime import date, datetime, timezone as dt_timezone

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from core.formats import format_date, format_month, format_yen
from finance.extract.apply import candidate_preview
from finance.extract.base import ParseResult
from finance.models import Invoice, Prize
from horses.models import Club, Event, Horse, Race, Report


class FormatTests(SimpleTestCase):
    def test_yen(self):
        self.assertEqual(format_yen(12345), "¥12,345")
        self.assertEqual(format_yen(0), "¥0")
        self.assertEqual(format_yen(-1200), "-¥1,200")
        self.assertEqual(format_yen(None), "-")
        self.assertEqual(format_yen(""), "-")

    def test_date(self):
        self.assertEqual(format_date(date(2026, 1, 5)), "2026/01/05")
        self.assertEqual(format_date("2026-01-05"), "2026/01/05")
        self.assertEqual(format_date(None), "-")
        # 日本時間に直してから書く
        self.assertEqual(format_date(datetime(2026, 1, 5, 20, tzinfo=dt_timezone.utc)), "2026/01/06")

    def test_month(self):
        self.assertEqual(format_month("2026-09"), "2026/09")
        self.assertEqual(format_month(None), "-")

    def test_check_details_use_yen(self):
        res = ParseResult("x")
        res.equal("検算", 12345, 12000)
        self.assertEqual(res.checks[0]["detail"], "¥12,345 / ¥12,000")


class PagesTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club = Club.objects.create(name="見本ホースクラブ")
        self.horse = Horse.objects.create(club=self.club, name="ミナトノヒカリ", birth_date=date(2024, 3, 9))
        self.invoice = Invoice.objects.create(club=self.club, billing_month="2026-09", billed_total=12345, net_total=12345,
                                              issue_date=date(2026, 10, 15), debit_date=date(2026, 11, 12))

    def test_candidate_table(self):
        data = {"billing_month": "2026-09", "issue_date": "2026-10-15", "debit_date": "2026-11-12", "billed_total": 23456, "net_total": 23456}
        rows = {f["label"]: f for f in candidate_preview(self.invoice, data)["fields"]}
        self.assertEqual((rows["請求金額"]["candidate_text"], rows["請求金額"]["current_text"]), ("¥23,456", "¥12,345"))
        self.assertEqual((rows["発行日"]["candidate_text"], rows["発行日"]["current_text"]), ("2026/10/15", "2026/10/15"))
        self.assertEqual(rows["請求の対象月"]["candidate_text"], "2026/09")
        self.assertTrue(rows["請求金額"]["differs"])
        self.assertFalse(rows["発行日"]["differs"])

    def test_invoice_pages(self):
        listing = self.client.get(reverse("invoice_list")).content.decode()
        self.assertIn("2026/09", listing)
        self.assertIn("2026/11/12", listing)
        self.assertIn("¥12,345", listing)
        self.assertNotIn(">2026-09<", listing)
        detail = self.client.get(reverse("invoice_detail", args=[self.invoice.pk])).content.decode()
        self.assertIn("見本ホースクラブ 2026/09分", detail)
        self.assertIn('data-yen="1"', detail)
        self.assertIn('value="12345"', detail)       # 入力欄は数字のまま

    def test_weekdays_only_on_races_events_and_report_headings(self):
        Report.objects.create(horse=self.horse, date=date(2026, 10, 23), body="本文")
        Event.objects.create(date=date(2026, 12, 25), title="見本の予定")
        Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 9, 6), finish=1)
        Prize.objects.create(horse=self.horse, date=date(2026, 10, 1), amount=1000, kind="賞金", invoice=self.invoice)
        get = lambda url, **params: self.client.get(url, params).content.decode()
        detail = reverse("horse_detail", args=[self.horse.pk])
        self.assertIn("2026/10/23 (金)", get(detail, tab="reports"))
        self.assertIn("2026/10/23 (金)", get(reverse("report_list"), view="feed"))
        self.assertIn("2026/09/06 (日)", get(detail, tab="races"))
        self.assertIn("2026/12/25 (金)", get(reverse("event_list")))
        self.assertIn("2026/12/25 (金)", get(reverse("home")))
        # 一覧や表は曜日なし
        for page in (get(reverse("horse_list")), get(detail, tab="trend"), get(reverse("invoice_detail", args=[self.invoice.pk]))):
            self.assertNotRegex(page, r"\d\d/\d\d \([月火水木金土日]\)")
        self.assertIn("2026/10/23", get(reverse("horse_list")))
        self.assertIn("2024/03/09", get(detail))
        self.assertIn("2026/10/01", get(reverse("invoice_detail", args=[self.invoice.pk])))
