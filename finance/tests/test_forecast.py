"""支払いの見通し。金額・馬名は架空。"""
from datetime import date

from django.contrib.auth import get_user_model
from django.core import serializers
from django.test import TestCase
from django.urls import reverse

from finance.drafts import generate_draft
from finance.forecast import forecast
from finance.models import FeeTemplate, Installment, Invoice, InvoiceLine, Prize
from horses.models import Club, Horse

TODAY = date(2026, 12, 10)


class ForecastTests(TestCase):
    def setUp(self):
        self.a = Club.objects.create(name="クラブA", debit_lag_months=1, maintenance_mode="variable")
        self.b = Club.objects.create(name="クラブB", debit_lag_months=2)
        self.ha = Horse.objects.create(club=self.a, name="ホースA")
        self.hb = Horse.objects.create(club=self.b, name="ホースB")
        FeeTemplate.objects.create(club=self.a, horse=None, category="月会費", amount=3000, valid_from="2026-01")
        FeeTemplate.objects.create(club=self.a, horse=self.ha, category="維持費", amount=10000, valid_from="2026-01")
        FeeTemplate.objects.create(club=self.b, horse=self.hb, category="維持費", amount=7000, valid_from="2026-01", valid_to="2027-01")
        for month in ("2026-12", "2027-01", "2027-02", "2028-03", "2028-04"):
            Installment.objects.create(horse=self.hb, due_month=month, amount=5000)

    def months(self, **kwargs):
        return {m.month: m for m in forecast(TODAY, **kwargs)["months"]}

    def test_twelve_debit_months(self):
        m = self.months()
        self.assertEqual((len(m), min(m), max(m)), (12, "2026-12", "2027-11"))
        t = m["2027-01"].totals
        self.assertEqual((t.invest, t.upkeep, t.fees, t.adjust, t.total), (5000, 17000, 3000, 0, 25000))
        self.assertEqual(m["2027-03"].totals.upkeep, 17000)      # B は 2027-01 分(3月引落)まで
        self.assertEqual(m["2027-04"].totals.total, 13000)

    def test_same_as_draft_for_every_month(self):
        for key, month in self.months().items():
            for part in month.parts:
                invoice, created = generate_draft(part.club, part.billing_month)
                self.assertTrue(created)
                self.assertEqual(invoice.net_total, part.totals.total, (key, part.club))
                self.assertEqual(sorted((l.horse_id, l.category, l.amount) for l in invoice.lines.all() if l.horse_id),
                                 sorted((l.horse.pk, l.category, l.amount) for l in part.lines if l.horse))
        # 下書きになった後も、月ごとの金額は変わらない
        self.assertTrue(all(p.invoice for m in self.months().values() for p in m.parts))
        self.assertEqual(self.months()["2027-01"].totals.total, 25000)

    def test_invoice_is_used_and_not_counted_twice(self):
        inv = Invoice.objects.create(club=self.a, billing_month="2026-11", status=Invoice.CONFIRMED, net_total=13500, payout_total=1000,
                                     debit_date=date(2027, 1, 4))      # 12月末が休みで、1月に引き落とされる
        InvoiceLine.objects.create(invoice=inv, horse=None, category="月会費", amount=3000)
        InvoiceLine.objects.create(invoice=inv, horse=self.ha, category="維持費", amount=11500)
        m = self.months()
        self.assertEqual([p.club for p in m["2026-12"].parts], [self.b])
        a = [p for p in m["2027-01"].parts if p.club == self.a]
        self.assertEqual([(p.billing_month, bool(p.invoice), p.totals.total) for p in a], [("2026-11", True, 13500), ("2026-12", False, 14500)])
        self.assertEqual(a[0].totals.adjust, -1000)

    def test_variable_upkeep_uses_last_confirmed(self):
        inv = Invoice.objects.create(club=self.a, billing_month="2026-10", status=Invoice.CONFIRMED, debit_date=date(2026, 11, 27))
        InvoiceLine.objects.create(invoice=inv, horse=self.ha, category="維持費", amount=12345)
        self.assertEqual(self.months()["2027-10"].totals.total, 15345)

    def test_later_installments_ending_and_missing_upkeep(self):
        extra = Horse.objects.create(club=self.a, name="ホースC")
        Installment.objects.create(horse=extra, due_month="2027-03", amount=1)
        f = forecast(TODAY)
        self.assertEqual((f["later_count"], f["later_total"]), (2, 10000))
        self.assertEqual({m.month: m.ending for m in f["months"] if m.ending}, {"2027-03": ["ホースC"]})
        self.assertEqual(f["no_upkeep"], [extra])
        extra.change_status("引退", TODAY)
        self.assertEqual(forecast(TODAY)["no_upkeep"], [])

    def test_retired_horse_and_prizes_are_not_counted(self):
        self.ha.change_status("引退", TODAY)
        Prize.objects.create(horse=self.hb, date=date(2027, 1, 5), amount=99999, kind="賞金")
        self.assertEqual(self.months()["2027-01"].totals.total, 3000 + 12000)

    def test_page_changes_nothing(self):
        def dump():
            return [serializers.serialize("json", m.objects.order_by("pk")) for m in (Invoice, InvoiceLine, Installment, FeeTemplate)]
        url = reverse("forecast")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        before = dump()
        page = self.client.get(url)
        self.assertContains(page, "今わかっている分だけ")
        self.assertContains(page, "見込み")
        self.assertNotContains(page, "差引・繰越")
        self.assertEqual(dump(), before)

    def test_empty(self):
        Installment.objects.all().delete()
        FeeTemplate.objects.all().delete()
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.assertContains(self.client.get(reverse("forecast")), "¥0")
