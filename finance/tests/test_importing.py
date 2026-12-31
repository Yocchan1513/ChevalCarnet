"""CSV からのまとめて登録(請求書の明細、賞金・分配金)。馬名・クラブ名・金額はすべて架空"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from finance.models import Attachment, Installment, Invoice, InvoiceLine, Prize
from finance.stats import summarize, yearly
from horses.importing.table import to_month, to_yen
from horses.models import Club, Horse, ImportBatch

HEAD = "対象月,クラブ,馬,区分,金額,引落日\n"
SEPTEMBER = "2026/9,見本,ミホンA,維持費,\"3,000\",2026/11/27\n2026/9,見本,,月会費,¥1100,\n2026/9,見本,ミホンA,割引,▲500,\n"


class ValueTests(SimpleTestCase):
    def test_month(self):
        for text in ("2026/9", "2026-09", "2026年9月", "２０２６年９月分", "2026/9/1"):
            self.assertEqual(to_month(text), "2026-09")
        for text in ("9月", "2026/13", "202609", "Sep-26"):
            with self.assertRaises(ValueError):
                to_month(text)

    def test_yen(self):
        for text, value in (("12,345", 12345), ("￥1,000円", 1000), ("-500", -500), ("▲500", -500), ("△ 500", -500), ("(500)", -500), ("−1,000", -1000),
                            ("¥-500", -500), ("0", 0)):
            self.assertEqual(to_yen(text), value, text)
        for text in ("1.5", "12,34", "(-500)", "--5", "千円", "", "9999999999"):
            with self.assertRaises(ValueError, msg=text):
                to_yen(text)


class Base(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club = Club.objects.create(name="見本ホースクラブ", short_name="見本")
        self.a = Horse.objects.create(club=self.club, name="ミホンA")
        self.b = Horse.objects.create(club=self.club, name="ミホンB")
        patch = mock.patch("core.backup.backup_db")
        patch.start()
        self.addCleanup(patch.stop)

    def send(self, text, kind="lines"):
        return self.client.post(reverse("import_start"), {"kind": kind, "text": text}, follow=True)

    def send_file(self, data, kind):
        return self.client.post(reverse("import_start"), {"kind": kind, "file": SimpleUploadedFile("x.csv", data)}, follow=True)

    def choose(self, res, **data):
        return self.client.post(res.request["PATH_INFO"], data, follow=True)

    def run_it(self, res, **data):
        return self.client.post(reverse("import_run", args=[res.context["batch"].pk]), {"digest": res.context["digest"], **data}, follow=True)

    def undo(self):
        return self.client.post(reverse("import_undo", args=[ImportBatch.objects.first().pk]), follow=True)


class LineTests(Base):
    def test_draft_by_default_and_undo(self):
        res = self.send(HEAD + SEPTEMBER)
        self.assertContains(res, "作る請求書(1か月分)")
        self.assertContains(res, "¥3,600")
        self.assertContains(self.run_it(res), "請求書の明細を3件登録しました")
        inv = Invoice.objects.get()
        self.assertEqual((inv.billing_month, inv.status, inv.billed_total, inv.net_total, str(inv.debit_date), inv.paid),
                         ("2026-09", "draft", 3600, 3600, "2026-11-27", False))
        self.assertEqual(sorted(inv.lines.values_list("horse", "category", "amount"), key=str),
                         sorted([(self.a.pk, "維持費", 3000), (None, "月会費", 1100), (self.a.pk, "割引", -500)], key=str))
        self.assertContains(self.client.get(reverse("import_start")), "3件")
        self.assertContains(self.undo(), "請求書の明細を3件消しました")
        self.assertEqual((Invoice.objects.count(), InvoiceLine.objects.count()), (0, 0))

    def test_confirmed_only_when_chosen(self):
        res = self.send(HEAD + SEPTEMBER)
        self.assertNotContains(res, 'name="run_option" value="1" checked')
        self.run_it(res, run_option="1")
        self.assertTrue(Invoice.objects.get().is_confirmed)
        self.assertEqual(self.client.get(reverse("invoice_detail", args=[Invoice.objects.get().pk])).context["diff"], 0)

    def test_existing_month_is_skipped_as_a_whole(self):
        Invoice.objects.create(club=self.club, billing_month="2026-09", billed_total=1)
        res = self.send(HEAD + SEPTEMBER + "2026/8,見本,ミホンA,維持費,3000,\n")
        self.assertEqual((res.context["new_count"], res.context["exists_count"]), (1, 3))
        self.run_it(res)
        self.assertEqual(Invoice.objects.get(billing_month="2026-09").billed_total, 1)

    def test_month_with_a_bad_row_is_not_registered(self):
        """1行だけ抜けた、合計の足りない請求書を作らない"""
        res = self.send(HEAD + SEPTEMBER + "2026/9,見本,ミホンB,維持費,三千円,\n2026/8,見本,ミホンA,維持費,3000,\n9月,見本,ミホンA,維持費,10,\n")
        self.assertEqual((res.context["new_count"], res.context["fix_count"]), (1, 5))
        self.assertContains(res, "同じ月の5行目を直すと登録できます", count=3)
        self.assertContains(res, "どの月の合計にも入りません", count=1)
        self.run_it(res)
        self.assertEqual(Invoice.objects.get().billing_month, "2026-08")

    def test_things_to_fix(self):
        res = self.send(HEAD + "2026/5,見本,ミホンA,割引,500,\n2099/1,見本,ミホンA,維持費,500,\n2026/6,見本,ミホンA,維持費,1,2026/8/1\n2026/6,見本,ミホンB,維持費,1,2026/8/2\n")
        self.assertEqual(res.context["new_count"], 0)
        for text in ("マイナスで入れてください", "先の月です", "引落日が違います"):
            self.assertContains(res, text)

    def test_unknown_horse_and_category(self):
        res = self.send(HEAD + "2026/9,見本,なぞ,預託料,3000,\n2026/9,見本,(クラブ共通),会費,1100,\n")
        self.assertEqual([u["raw"] for u in res.context["unknown"]], ["なぞ", "預託料"])
        res = self.choose(res, **{"value-0": self.b.pk, "value-1": "維持費"})
        self.run_it(res)
        self.assertEqual(set(InvoiceLine.objects.values_list("horse", "category")), {(self.b.pk, "維持費"), (None, "月会費")})

    def test_identical_rows_are_asked(self):
        row = "2026/9,見本,ミホンA,維持費,3000,\n"
        res = self.send(HEAD + row + row)
        self.assertEqual((res.context["new_count"], res.context["fix_count"]), (0, 2))
        self.assertContains(res, "同じに見える行も")
        res = self.choose(res, option="1")
        self.run_it(res)
        self.assertEqual(Invoice.objects.get().billed_total, 6000)

    def test_warns_about_the_installment_plan(self):
        Installment.objects.create(horse=self.a, due_month="2026-10", amount=5000)
        self.assertContains(self.send(HEAD + "2026/9,見本,ミホンA,出資金,5000,\n"), "予定表にも、この月の分が残っています")

    def test_undo_stops_when_an_invoice_was_used(self):
        self.run_it(self.send(HEAD + SEPTEMBER))
        inv = Invoice.objects.get()
        att = Attachment.objects.create(invoice=inv, original_name="x.pdf", file=SimpleUploadedFile("x.pdf", b"%PDF"))
        self.assertContains(self.undo(), "見本ホースクラブ 2026/09分(ほかの記録が付いている)")
        att.delete()
        Invoice.objects.filter(pk=inv.pk).update(status=Invoice.CONFIRMED)
        self.assertContains(self.undo(), "あとから直した")
        self.assertEqual(InvoiceLine.objects.count(), 3)


class PrizeTests(Base):
    HEAD = "支払日,馬,金額,種別,レース名,源泉税\n"

    def test_register_and_twice(self):
        text = self.HEAD + "2026/9/27,ミホンA,\"12,000\",分配金,見本特別,100\n2026/9/28,ミホンB,500,,,\n"
        self.run_it(self.send(text, "prizes"))
        self.assertEqual(list(Prize.objects.order_by("date").values_list("horse", "amount", "kind", "race_name", "withholding")),
                         [(self.a.pk, 12000, "分配金", "見本特別", 100), (self.b.pk, 500, "賞金", "", 0)])
        self.assertEqual(self.send(text, "prizes").context["exists_count"], 2)

    def test_looks_like_the_same_money(self):
        """請求書から入った「分配金」と、表の「賞金」が同じお金のことがある"""
        Prize.objects.create(horse=self.a, date="2026-09-27", amount=12000, kind="分配金")
        res = self.send(self.HEAD + "2026/9/27,ミホンA,12000,賞金,見本特別,\n2026/9/28,ミホンB,5,,,\n2026/9/28,ミホンB,5,,,\n2099/1/1,ミホンB,5,,,\n", "prizes")
        self.assertEqual((res.context["new_count"], res.context["fix_count"]), (1, 3))
        self.assertContains(res, "「分配金」が登録済みです")
        res = self.choose(res, option="1")
        self.assertEqual((res.context["new_count"], res.context["fix_count"]), (3, 1))


class RoundTripTests(Base):
    def test_totals_are_the_same_after_export_and_import(self):
        other = Club.objects.create(name="サンプル愛馬会")
        c = Horse.objects.create(club=other, name="ミホンA", status="出資終了", is_active=False)       # 別のクラブの、同じ名前の馬
        for i, (club, month, debit) in enumerate(((self.club, "2025-12", "2026-01-27"), (self.club, "2026-03", None), (other, "2026-03", "2026-05-27"))):
            inv = Invoice.objects.create(club=club, billing_month=month, debit_date=debit, status=Invoice.CONFIRMED)
            horses = [c] if club == other else [self.a, self.b]
            for h in horses:
                for category, amount in (("出資金", 30000 + i), ("維持費", 3000 + i), ("保険料", 700), ("割引", -200), ("返金", -1000)):
                    InvoiceLine.objects.create(invoice=inv, horse=h, category=category, amount=amount, memo="=メモ")
            InvoiceLine.objects.create(invoice=inv, category="月会費", amount=1100)
        for h, day, kind in ((self.a, "2026-02-01", "賞金"), (c, "2026-04-01", "出資返戻"), (self.b, "2025-12-30", "分配金")):
            Prize.objects.create(horse=h, date=day, amount=8000, kind=kind, withholding=30, race_name="見本, 特別")

        def totals():
            out = []
            for year in (2025, 2026):
                for basis in ("month", "debit"):
                    y = yearly(year, basis)
                    out += [[(r.horse.pk if r.horse else None, r.club.pk, r.values()) for r in y["rows"]], y["total"].values()]
                s = summarize(year)
                out += [{k: (t.invest, t.maint, t.prize) for k, t in s["by_horse"].items()},
                        [{k: v for k, v in m.items() if k != "totals"} for m in s["monthly"]]]
            return out
        before, counts = totals(), (InvoiceLine.objects.count(), Prize.objects.count())
        files = {name: self.client.get(reverse("export_csv", args=[name])).content for name in ("lines", "prizes")}
        Prize.objects.all().delete()
        Invoice.objects.all().delete()
        self.run_it(self.send_file(files["lines"], "lines"), run_option="1")
        self.run_it(self.send_file(files["prizes"], "prizes"))
        self.assertEqual((InvoiceLine.objects.count(), Prize.objects.count()), counts)
        self.assertEqual(totals(), before)

    def test_samples(self):
        for kind in ("lines", "prizes"):
            res = self.send_file(self.client.get(reverse("import_sample", args=[kind])).content, kind)
            self.assertNotIn("errors", res.context or {})
