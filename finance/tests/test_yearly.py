"""年間の収支。馬名・金額はすべて架空"""
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from finance import stats
from finance.models import LINE_CATEGORIES, Invoice, InvoiceLine, Prize
from horses.models import Club, Horse


class YearlyTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club = Club.objects.create(name="見本ホースクラブ")
        self.minato = Horse.objects.create(club=self.club, name="ミナトノヒカリ")
        self.ended = Horse.objects.create(club=self.club, name="ミホンノキセキ", status="出資終了", is_active=False)
        # 2026-12 分(引落は翌年1月)、2026-06 分(引落日なし)、2025-12 分(引落は 2026年1月)
        self.dec = self.invoice("2026-12", date(2027, 1, 27))
        self.add(self.dec, self.minato, "維持費", 10000)
        self.add(self.dec, None, "月会費", 3000)
        self.jun = self.invoice("2026-06", None)
        for cat, amount in (("出資金", 50000), ("割引", -1000), ("遡り維持費", 2000), ("保険料", 700), ("入会費", 5000),
                            ("補助金", -300), ("その他", 100), ("返金", -8000)):
            self.add(self.jun, self.ended if cat == "返金" else self.minato, cat, amount)
        self.prev = self.invoice("2025-12", date(2026, 1, 27))
        self.add(self.prev, self.minato, "維持費", 9000)
        draft = self.invoice("2026-11", date(2026, 12, 27), status=Invoice.DRAFT)
        self.add(draft, self.minato, "維持費", 99999)
        Prize.objects.create(horse=self.minato, date=date(2026, 5, 1), amount=8000, withholding=2000, kind="賞金")
        Prize.objects.create(horse=self.minato, date=date(2026, 7, 1), amount=1500, withholding=300, kind="分配金")
        Prize.objects.create(horse=self.ended, date=date(2026, 9, 1), amount=4000, kind="出資返戻")
        Prize.objects.create(horse=self.minato, date=date(2025, 12, 31), amount=7777, kind="賞金")

    def invoice(self, month, debit, status=Invoice.CONFIRMED):
        return Invoice.objects.create(club=self.club, billing_month=month, debit_date=debit, status=status)

    def add(self, inv, horse, category, amount):
        InvoiceLine.objects.create(invoice=inv, horse=horse, category=category, amount=amount)

    def rows(self, basis="month"):
        y = stats.yearly(2026, basis)
        return y, {(r.horse.name if r.horse else "共通"): r for r in y["rows"]}

    def test_by_billing_month(self):
        y, rows = self.rows()
        m = rows["ミナトノヒカリ"]
        self.assertEqual((m.invest, m.maint, m.insurance, m.other, m.refund), (49000, 12000, 700, 4800, 0))
        self.assertEqual((m.prize, m.returned, m.withholding), (9500, 0, 2300))
        self.assertEqual(m.net, 9500 - (49000 + 12000 + 700 + 4800))
        e = rows["ミホンノキセキ"]  # 出資終了の馬も出る。返金はマイナス、出資返戻は別の列
        self.assertEqual((e.refund, e.returned, e.prize, e.net), (-8000, 4000, 0, 12000))
        self.assertEqual(rows["共通"].other, 3000)
        self.assertEqual([r.horse.name if r.horse else "共通" for r in y["rows"]], ["ミナトノヒカリ", "ミホンノキセキ", "共通"])
        # 確定した明細だけ、全部の区分がどこかの列に入る
        lines = sum(l.amount for l in InvoiceLine.objects.filter(invoice__status="confirmed", invoice__billing_month__startswith="2026-"))
        self.assertEqual(y["total"].cost, lines)
        self.assertEqual([i.billing_month for i in y["drafts"]], ["2026-11"])

    def test_debit_basis(self):
        y, rows = self.rows("debit")
        self.assertEqual(rows["ミナトノヒカリ"].maint, 9000 + 2000)
        self.assertNotIn("共通", rows)
        self.assertEqual(rows["ミナトノヒカリ"].prize, 9500)
        self.assertEqual([i.billing_month for i in y["drafts"]], ["2026-11"])

    def test_all_categories_have_a_column(self):
        self.assertEqual(set(LINE_CATEGORIES), set(stats._LINE_COLUMN))

    def test_page_and_csv(self):
        res = self.client.get(reverse("yearly"), {"year": 2026, "basis": "debit"})
        self.assertContains(res, "費用は引落日(空の請求書は請求の対象月)、賞金・分配金は支払日で区切っています")
        self.assertContains(res, "未確定の請求書が1件")
        self.assertContains(res, "ミホンノキセキ")
        res = self.client.get(reverse("yearly"), {"year": 2026, "csv": 1})
        self.assertIn("yearly-2026-month.csv", res["Content-Disposition"])
        text = res.content.decode("utf-8-sig")
        header, *body = text.strip().splitlines()
        self.assertTrue(header.startswith("年,クラブ,馬,ステータス,出資金,維持費,保険料,その他,返金,賞金・分配金,出資返戻,源泉徴収税額,差し引き,区切り"))
        self.assertIn("費用は請求の対象月、賞金・分配金は支払日で区切っています", body[-1])
        self.assertTrue(body[-1].startswith("2026,合計"))

    def test_fees_after_horses(self):
        """クラブ共通の行は馬の行と分け、全クラブの馬のあとに「会費」としてまとめる。各行にクラブの色"""
        other = Club.objects.create(name="サンプル愛馬会", color="#E07A2F")
        Club.objects.filter(pk=self.club.pk).update(color="#4C8DD6")
        horse = Horse.objects.create(club=other, name="サンプルノユメ")
        inv = Invoice.objects.create(club=other, billing_month="2026-03", status=Invoice.CONFIRMED)
        self.add(inv, horse, "維持費", 4000)
        self.add(inv, None, "月会費", 2000)
        y = stats.yearly(2026)
        self.assertEqual([r.horse.name for r in y["horse_rows"]], ["サンプルノユメ", "ミナトノヒカリ", "ミホンノキセキ"])
        self.assertEqual([r.club.name for r in y["fee_rows"]], ["サンプル愛馬会", "見本ホースクラブ"])
        self.assertEqual(y["rows"], y["horse_rows"] + y["fee_rows"])
        self.assertEqual(y["fee_total"].other, 5000)
        self.assertEqual(y["horse_total"].cost + y["fee_total"].cost, y["total"].cost)
        res = self.client.get(reverse("yearly"), {"year": 2026})
        html = res.content.decode()
        self.assertIn('<tbody class="fees">', html)
        self.assertLess(html.index("ミホンノキセキ"), html.index('<tbody class="fees">'))
        self.assertIn('style="--club-color: #E07A2F"', html)
        self.assertIn('style="--club-color: #4C8DD6"', html)
        self.assertIn("馬の小計", html)
        # CSV も馬のあとにクラブ共通
        body = self.client.get(reverse("yearly"), {"year": 2026, "csv": 1}).content.decode("utf-8-sig").strip().splitlines()[1:]
        self.assertEqual([line.split(",")[2] for line in body], ["サンプルノユメ", "ミナトノヒカリ", "ミホンノキセキ",
                                                                 "(クラブ共通)", "(クラブ共通)", ""])

    def test_login_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("yearly")).status_code, 302)
        self.assertEqual(self.client.get(reverse("yearly"), {"csv": 1}).status_code, 302)

    def test_recovery_rate_unchanged(self):
        """収支の画面の回収率は、出資返戻を回収に含めたまま"""
        s = stats.summarize(2026)
        self.assertEqual(s["overall"].prize, 8000 + 1500 + 4000)


class PrizeWithholdingFormTests(TestCase):
    def test_blank_withholding_is_zero(self):
        from finance.forms import PrizeForm
        horse = Horse.objects.create(club=Club.objects.create(name="見本ホースクラブ"), name="ミナトノヒカリ")
        form = PrizeForm({"horse": horse.pk, "date": "2026-05-01", "amount": 1000, "withholding": "", "kind": "賞金"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().withholding, 0)
        form = PrizeForm({"horse": horse.pk, "date": "2026-05-01", "amount": 1000, "withholding": 250, "kind": "賞金"})
        self.assertEqual(form.save().withholding, 250)
