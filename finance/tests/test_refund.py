"""返金の通知の読み取りと、請求書に足すところ。通知の文・馬名・金額はすべて架空"""
from datetime import date
from io import BytesIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from finance import refunds
from finance.extract import refund as notice
from finance.extract.apply import apply_candidate
from finance.models import Invoice, InvoiceLine, Refund
from horses import attention
from horses.models import Club, Horse

TEXT = """2026年12月10日
見本 太郎 様
この度はミホン 1 1 が取り下げとなりまして、誠に申し訳ございませんでした。お振り込みいただきました競走馬出資金の下記金
額を1 2月2 5日にご登録の口座へ通常の配当とは別にお振り込みいたしますので、ご査収ください。
ご出資の際に金券を使用された方には、金券を再発行いたします。
記
ミホン11   出資口数 1口
競走馬出資金       34,500 円
金券使用額            円
合計 34,500 円 振込額
"""


def failed(fields):
    return [c["name"] for c in fields["checks"] if not c["ok"]]


class ParseTests(SimpleTestCase):
    def test_reads_everything(self):
        f = notice.parse(TEXT)
        self.assertEqual(failed(f), [])
        self.assertEqual((f["name"], f["amount"], f["issue_date"], f["paid_on"], f["reason"]),
                         ("ミホン11", 34500, date(2026, 12, 10), date(2026, 12, 25), "募集取り下げ"))

    def test_year_of_the_payment(self):
        self.assertEqual(notice.parse(TEXT.replace("1 2月2 5日", "1月8日"))["paid_on"], date(2027, 1, 8))
        self.assertIsNone(notice.parse(TEXT.replace("2026年12月10日", ""))["paid_on"])       # 発行日が無ければ、年を決めない
        self.assertIsNone(notice.parse(TEXT.replace("1 2月2 5日", "2月30日"))["paid_on"])

    def test_things_that_need_a_look(self):
        for old, new, name in (("金券使用額            円", "金券使用額  4,500 円", "金券で払った分が無い"),
                               ("金券使用額            円", "", "金券で払った分が無い"),
                               ("合計 34,500", "合計 34,600", "内訳と合計が合う"),
                               ("ミホン11   出資", "ミホン17   出資", "本文と表の馬の名前が同じ"),
                               ("記\n", "記\nベツノウマ 出資口数 1口\n", "馬の名前を1頭だけ読めた")):
            self.assertIn(name, failed(notice.parse(TEXT.replace(old, new))), name)

    def test_other_papers(self):
        self.assertFalse(notice.parse("2026年12月10日\nご請求書\n合計 9,000 円")["ok"])
        self.assertFalse(notice.parse("")["ok"])

    def test_reading_stops_at_the_first_complete_result(self):
        with mock.patch("finance.extract.reader.pdf_text_pages", side_effect=ValueError), self.assertLogs("finance.extract.refund", "ERROR"), \
                mock.patch("finance.extract.reader.ocr_pages", return_value=[TEXT]) as ocr:
            self.assertTrue(notice.read("x.pdf")[0]["ok"])
        self.assertEqual(ocr.call_count, 1)


class Base(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club = Club.objects.create(name="見本ホースクラブ")
        self.horse = Horse.objects.create(club=self.club, name="Mihon-11")
        self.near = Horse.objects.create(club=self.club, name="ミホン17")
        self.invoice = Invoice.objects.create(club=self.club, billing_month="2026-12", billed_total=9000, net_total=9000)
        InvoiceLine.objects.create(invoice=self.invoice, horse=self.near, category="維持費", amount=9000)

    def planned(self, **kwargs):
        return Refund.objects.create(**{"club": self.club, "horse": self.horse, "name": "ミホン11", "amount": 34500, "paid_on": date(2026, 12, 25),
                                        "billing_month": "2026-12", "reason": "募集取り下げ", "confirmed_at": timezone.now(), **kwargs})

    def post(self, name, refund, **data):
        return self.client.post(reverse(name, args=[refund.pk]), data, follow=True)

    def lines(self):
        return list(self.invoice.lines.filter(category="返金").values_list("horse", "amount"))


class FlowTests(Base):
    def upload(self, text=TEXT):
        with mock.patch("finance.extract.reader.ocr_pages", return_value=[text]), mock.patch("finance.extract.reader.images", return_value=[]):
            res = self.client.post(reverse("refund_list"), {"club": self.club.pk, "file": SimpleUploadedFile("t.png", b"x", "image/png")}, follow=True)
        return res, Refund.objects.get()

    def test_from_the_notice_to_the_invoice(self):
        res, r = self.upload()
        self.assertContains(res, "この内容で予定に入れる")
        self.assertIsNone(r.horse)                                 # 似ている「ミホン17」を選ばない
        self.assertEqual((r.billing_month, r.state_label, self.lines()), ("2026-12", "未確認", []))
        self.assertIn("返金", [a["kind"] for a in attention.items()])
        self.post("refund_add", r)                                 # 確かめる前は足せない
        self.assertEqual(self.lines(), [])
        res = self.post("refund_detail", r, horse=self.horse.pk, amount=34500, paid_on="2026-12-25", billing_month="", reason="募集取り下げ", remember="1")
        r.refresh_from_db(), self.horse.refresh_from_db()
        self.assertEqual((r.state_label, r.billing_month, self.horse.aliases), ("予定", "2026-12", "ミホン11"))
        self.assertEqual(self.lines(), [])
        self.assertContains(res, "「出資終了」にしますか")
        self.assertEqual([a["label"] for i in attention.items() if i["kind"] == "返金" for a in i["actions"]], ["返金の行を足す"])
        self.assertContains(self.client.get(reverse("invoice_detail", args=[self.invoice.pk])), "この月に入れる返金の予定があります")
        self.post("refund_add", r)
        self.post("refund_add", r)                                 # 2回押しても1行
        self.assertEqual(self.lines(), [(self.horse.pk, -34500)])
        self.assertNotIn("返金", [a["kind"] for a in attention.items()])
        self.assertEqual(self.client.get(reverse("refund_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("refund_file", args=[r.pk])).status_code, 200)
        self.post("refund_delete", r)                              # 入れたあとは消せない
        self.invoice.lines.filter(category="返金").delete()         # 明細から消すと、予定に戻る
        r.refresh_from_db()
        self.assertEqual(r.state_label, "予定")

    def test_unreadable_notice_and_no_file(self):
        _, r = self.upload("読めない")
        self.assertEqual((r.amount, r.state_label), (None, "未確認"))
        res = self.client.post(reverse("refund_list"), {"club": self.club.pk}, follow=True)
        self.assertContains(res, "この内容で予定に入れる")
        self.assertContains(self.post("refund_detail", r, horse=self.horse.pk, amount=0, paid_on="2026-12-25"), "1円以上")
        storage, name = r.file.storage, r.file.name
        self.post("refund_delete", r)
        self.assertFalse(storage.exists(name))

    def test_misread_name_is_not_remembered_by_default(self):
        res, _ = self.upload(TEXT.replace("ミホン11   出資", "ミダレ1   出資"))
        self.assertFalse(res.context["form"].fields["remember"].initial)

    def test_same_refund_twice(self):
        self.planned()
        other = self.planned(confirmed_at=None)
        res = self.post("refund_detail", other, horse=self.horse.pk, amount=34500, paid_on="2026-12-25")
        self.assertContains(res, "もう登録されています")

    def test_ended_status(self):
        r = self.planned()
        self.post("refund_end", r)
        self.horse.refresh_from_db()
        change = self.horse.status_changes.get()
        self.assertEqual((self.horse.status, self.horse.is_active, change.reason), ("出資終了", False, "募集取り下げ"))
        self.assertLessEqual(change.date, timezone.localdate())
        self.assertNotContains(self.client.get(reverse("refund_detail", args=[r.pk])), "にしますか")

    def test_resolve_and_login(self):
        r = self.planned()
        self.post("refund_resolve", r)
        self.assertNotIn("返金", [a["kind"] for a in attention.items()])
        self.client.logout()
        for name in ("refund_detail", "refund_file"):
            self.assertEqual(self.client.get(reverse(name, args=[r.pk])).status_code, 302)


class InvoiceTests(Base):
    def test_line_entered_by_hand_is_linked(self):
        """手で入れてある返金(ほかの月・確定済みでも)には、足さずに結び付ける"""
        old = Invoice.objects.create(club=self.club, billing_month="2026-11", status=Invoice.CONFIRMED)
        line = InvoiceLine.objects.create(invoice=old, horse=self.horse, category="返金", amount=-34500)
        r = self.planned()
        self.assertContains(self.post("refund_add", r), "足さずに結び付けました")
        r.refresh_from_db()
        self.assertEqual((r.line, self.lines()), (line, []))

    def test_no_invoice_or_confirmed(self):
        self.invoice.status = Invoice.CONFIRMED
        self.invoice.save()
        self.assertContains(self.post("refund_add", self.planned()), "確定済みです")
        later = self.planned(billing_month="2027-01", amount=100)
        self.assertContains(self.post("refund_add", later), "まだありません")
        self.assertEqual(self.lines(), [])
        self.assertEqual([i["title"] for i in attention.refund_items(date(2027, 1, 20))], ["Mihon-11 の返金 ¥34,500"])      # その月の間は待つ
        self.assertEqual(len(attention.refund_items(date(2027, 2, 1))), 2)

    def test_applying_a_candidate_keeps_the_refund(self):
        r = self.planned()
        refunds.add_to_invoice(r)
        InvoiceLine.objects.create(invoice=self.invoice, horse=self.near, category="返金", amount=-10)       # 手で入れた返金も残す
        data = {"billed_total": 9000, "horses": [{"name": "ミホン17", "lines": [{"category": "維持費", "amount": 9000}]},
                                                 {"name": "Mihon-11", "lines": [{"category": "返金", "amount": -5}]}], "club_lines": []}
        apply_candidate(self.invoice, data, delete_missing=True)
        self.assertEqual(sorted(a for _, a in self.lines()), [-34500, -10, -5])

    def confirm(self):
        lines = list(self.invoice.lines.all())
        data = {"action": "confirm", "billed_total": 9000, "payout_total": 0, "carryover": 0, "net_total": 9000,
                "lines-TOTAL_FORMS": len(lines), "lines-INITIAL_FORMS": len(lines), "lines-MIN_NUM_FORMS": 0, "lines-MAX_NUM_FORMS": 1000}
        for i, l in enumerate(lines):
            data |= {f"lines-{i}-id": l.pk, f"lines-{i}-horse": l.horse_id, f"lines-{i}-category": l.category, f"lines-{i}-amount": l.amount}
        self.client.post(reverse("invoice_detail", args=[self.invoice.pk]), data)
        self.invoice.refresh_from_db()
        return self.invoice.is_confirmed

    def test_difference_explained_by_the_refund(self):
        refunds.add_to_invoice(self.planned())
        self.assertContains(self.client.get(reverse("invoice_detail", args=[self.invoice.pk])), "差は返金の ¥34,500 だけです")
        self.assertTrue(self.confirm())

    def test_other_difference_still_stops(self):
        refunds.add_to_invoice(self.planned())
        self.invoice.lines.filter(category="維持費").update(amount=8000)
        self.assertNotContains(self.client.get(reverse("invoice_detail", args=[self.invoice.pk])), "だけです")
        self.assertFalse(self.confirm())

    def test_club_with_a_refund_cannot_be_deleted(self):
        club = Club.objects.create(name="記録だけのクラブ")
        Refund.objects.create(club=club)
        self.assertContains(self.client.post(reverse("club_delete", args=[club.pk])), "返金の記録")


class BackupTests(TransactionTestCase):
    def test_backup_and_restore(self):
        from core.backup_io import export_zip, import_zip
        club = Club.objects.create(name="見本ホースクラブ")
        horse = Horse.objects.create(club=club, name="Mihon-11")
        invoice = Invoice.objects.create(club=club, billing_month="2026-12")
        r = Refund.objects.create(club=club, horse=horse, amount=34500, paid_on=date(2026, 12, 25), billing_month="2026-12",
                                  confirmed_at=timezone.now(), file=SimpleUploadedFile("t.pdf", b"%PDF-1.4 sample"))
        refunds.add_to_invoice(r)
        data = export_zip()
        r.file.storage.delete(r.file.name)
        import_zip(BytesIO(data))
        back = Refund.objects.get()
        self.assertEqual((back.line.amount, back.file.read()), (-34500, b"%PDF-1.4 sample"))
