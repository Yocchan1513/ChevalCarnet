"""ホームの「確認が必要なもの」。値と本文はすべて架空。"""
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from finance.models import Attachment, ExtractionCandidate, Invoice
from horses.models import Club, Horse, HorseWeight, Report


class AttentionTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club = Club.objects.create(name="見本ホースクラブ")
        self.horse = Horse.objects.create(club=self.club, name="ミナトノヒカリ", sex="牡")

    def home(self):
        return self.client.get(reverse("home")).content.decode()

    def weight(self, day, kg, body):
        r = Report.objects.create(horse=self.horse, date=date(2026, 5, day), body=body)
        return HorseWeight.objects.create(horse=self.horse, date=r.date, kg=kg, source="report", report=r)

    def test_nothing_hides_the_section(self):
        self.weight(1, 450, "1日現在の馬体重は450kgです")
        Report.objects.create(horse=self.horse, date=date(2026, 5, 3), body="坂路で調整中です")
        self.assertNotIn("確認が必要なもの", self.home())

    def test_flagged_weight_until_confirmed(self):
        self.weight(1, 450, "1日現在の馬体重は450kgです")
        flagged = self.weight(5, 426, "5日現在の馬体重は426kgです")
        page = self.home()
        self.assertIn("確認が必要なもの 1件", page)
        self.assertIn("ミナトノヒカリ 2026/05/05 426kg", page)
        self.assertIn("前回から −24kg", page)
        self.assertIn(reverse("horse_detail", args=[self.horse.pk]) + "?tab=trend", page)
        self.assertIn(f'action="{reverse("weight_confirm", args=[flagged.pk])}"', page)
        self.assertNotIn("すべて見る</a>", page.split("確認が必要なもの")[1].split("</section>")[0])
        res = self.client.post(reverse("weight_confirm", args=[flagged.pk]), {"next": reverse("home")})   # ホームから押す
        self.assertRedirects(res, reverse("home"))
        self.assertNotIn("確認が必要なもの", self.home())

    def test_home_shows_five_and_the_list_shows_all(self):
        self.weight(1, 480, "1日現在の馬体重は480kgです")
        for day in range(2, 9):         # 450kg と 480kg を毎日行き来する、架空の怪しい値を7件
            self.weight(day, 450 + (day % 2) * 30, f"{day}日現在の馬体重は{450 + (day % 2) * 30}kgです")
        page = self.home()
        self.assertIn("確認が必要なもの 7件", page)
        section = page.split("確認が必要なもの 7件")[1].split("</section>")[0]
        self.assertEqual(section.count('class="event-line"'), 5)
        self.assertIn(f'href="{reverse("attention_list")}"', section)
        listing = self.client.get(reverse("attention_list")).content.decode()
        self.assertEqual(listing.count('class="event-line"'), 7)
        res = self.client.post(reverse("weight_confirm", args=[HorseWeight.objects.order_by("date").last().pk]),
                               {"next": reverse("attention_list")})
        self.assertRedirects(res, reverse("attention_list"))
        self.client.logout()
        self.assertEqual(self.client.get(reverse("attention_list")).status_code, 302)

    def test_undecided_report_until_weight_is_entered(self):
        r = Report.objects.create(horse=self.horse, date=date(2025, 6, 15), kind="月報",
                                  body="体重は先月の時点で405キロありました。6月上旬の体高150cm、馬体重418キロ。")
        page = self.home()
        self.assertIn("ミナトノヒカリ 2025/06/15 月報", page)
        self.assertIn("405kg・418kg のどちらか決められません", page)
        self.assertIn(reverse("report_update", args=[r.pk]), page)
        HorseWeight.objects.create(horse=self.horse, date=r.date, kg=418, source="report", report=r)
        self.assertNotIn("決められません", self.home())

    def test_pending_candidate_until_applied_or_read_again(self):
        invoice = Invoice.objects.create(club=self.club, billing_month="2026-09")
        att = Attachment.objects.create(invoice=invoice, file="invoices/sample.pdf", original_name="sample.pdf")
        cand = ExtractionCandidate.objects.create(attachment=att, method="pdf_text", ok=False, fields_json={
            "checks": [{"name": "馬別の合計", "ok": False}, {"name": "請求額", "ok": True}]})
        page = self.home()
        self.assertIn("見本ホースクラブ 2026/09 の読み取り候補", page)
        self.assertIn("検算が合わない: 馬別の合計", page)
        self.assertIn(reverse("invoice_detail", args=[invoice.pk]), page)
        ExtractionCandidate.objects.create(attachment=att, method="ocr_local", ok=True)     # 読み直して検算が合った
        self.assertNotIn("読み取り候補", self.home())
        ExtractionCandidate.objects.filter(ok=True).delete()
        cand.applied_at = cand.created_at
        cand.save()
        self.assertNotIn("読み取り候補", self.home())
        cand.applied_at = None
        cand.save()
        invoice.status = Invoice.CONFIRMED
        invoice.save()
        self.assertNotIn("読み取り候補", self.home())
