import io
import json
import tempfile
import zipfile
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import backup_io
from core.scheduler import create_monthly_drafts
from finance import stats
from finance.drafts import generate_draft, generate_for_previous_month, parse_segments, set_installments
from finance.models import Attachment, FeeTemplate, Installment, Invoice, InvoiceLine, Prize
from horses.models import Club, Horse, set_setting


class BaseMixin:
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club_b = Club.objects.create(name="見本クラブB", debit_lag_months=2, debit_day=12, maintenance_mode="fixed")
        self.club_a = Club.objects.create(name="見本クラブA", debit_lag_months=1, debit_day=27, maintenance_mode="variable")
        self.h3 = Horse.objects.create(club=self.club_b, name="Sample-03")
        self.ho = Horse.objects.create(club=self.club_a, name="ミナトノヒカリ")


class Base(BaseMixin, TestCase):
    pass


class TxBase(BaseMixin, TransactionTestCase):
    pass


class ParseTests(TestCase):
    def test_parse(self):
        self.assertEqual(parse_segments("5000×1, 3,000x6\n2500 × 10"), [(5000, 1), (3000, 6), (2500, 10)])
        self.assertEqual(parse_segments("50000x1"), [(50000, 1)])

    def test_parse_errors(self):
        for bad in ("", "abc", "5000", "5000x0"):
            with self.assertRaises(ValueError):
                parse_segments(bad)


class InstallmentTests(Base):
    def test_sample03_schedule(self):
        n = set_installments(self.h3, "2026-03", [(5000, 1), (3000, 6), (2500, 10)])
        rows = list(self.h3.installments.order_by("due_month"))
        self.assertEqual((n, len(rows)), (17, 17))
        self.assertEqual(sum(r.amount for r in rows), 48000)
        self.assertEqual((rows[0].due_month, rows[0].amount), ("2026-03", 5000))
        self.assertEqual((rows[-1].due_month, rows[-1].amount), ("2027-07", 2500))

    def test_rebuild_keeps_matched_rows(self):
        set_installments(self.h3, "2026-03", [(5000, 1), (3000, 6), (2500, 10)])
        inv = Invoice.objects.create(club=self.club_b, billing_month="2026-09")
        line = InvoiceLine.objects.create(invoice=inv, horse=self.h3, category="出資金", amount=2500)
        Installment.objects.filter(horse=self.h3, due_month="2026-11").update(invoice_line=line)
        set_installments(self.h3, "2026-03", [(1000, 18)])
        self.assertEqual(self.h3.installments.count(), 18)
        self.assertEqual(self.h3.installments.get(due_month="2026-11").amount, 2500)  # 消込済みは残る

    def test_form_view(self):
        res = self.client.post(reverse("installments", args=[self.h3.pk]),
                               {"start_month": "2026-03", "segments": "5000×1, 3000×6, 2500×10"})
        self.assertEqual(res.status_code, 302)
        self.assertContains(self.client.get(reverse("installments", args=[self.h3.pk])), "¥48,000")


class DraftTests(Base):
    def setUp(self):
        super().setUp()
        FeeTemplate.objects.create(club=self.club_b, horse=None, category="月会費", amount=3000, valid_from="2025-04")
        FeeTemplate.objects.create(club=self.club_b, horse=self.h3, category="維持費", amount=600, valid_from="2025-04")
        FeeTemplate.objects.create(club=self.club_a, horse=self.ho, category="維持費", amount=1052, valid_from="2025-04")
        set_installments(self.h3, "2026-03", [(5000, 1), (3000, 6), (2500, 10)])

    def test_tfc_draft_uses_debit_month_for_installment(self):
        inv, created = generate_draft(self.club_b, "2026-09")  # 9月分 → 11月引落
        self.assertTrue(created)
        by_cat = {l.category: l.amount for l in inv.lines.all()}
        self.assertEqual(by_cat, {"月会費": 3000, "維持費": 600, "出資金": 2500})
        self.assertEqual(inv.billed_total, 6100)
        self.assertEqual(inv.expected_total, 6100)
        self.assertEqual(inv.debit_date, date(2026, 11, 12))
        self.assertEqual(Installment.objects.get(horse=self.h3, due_month="2026-11").invoice_line.invoice, inv)

    def test_idempotent(self):
        a, c1 = generate_draft(self.club_b, "2026-09")
        b, c2 = generate_draft(self.club_b, "2026-09")
        self.assertEqual((a.pk, c1, c2), (b.pk, True, False))
        self.assertEqual(InvoiceLine.objects.filter(invoice=a, category="出資金").count(), 1)

    def test_variable_maintenance_uses_previous_confirmed_amount(self):
        prev = Invoice.objects.create(club=self.club_a, billing_month="2026-08", status="confirmed")
        InvoiceLine.objects.create(invoice=prev, horse=self.ho, category="維持費", amount=1120)
        inv, _ = generate_draft(self.club_a, "2026-09")
        self.assertEqual(inv.lines.get(category="維持費").amount, 1120)

    def test_fixed_maintenance_ignores_previous(self):
        prev = Invoice.objects.create(club=self.club_b, billing_month="2026-08", status="confirmed")
        InvoiceLine.objects.create(invoice=prev, horse=self.h3, category="維持費", amount=999)
        inv, _ = generate_draft(self.club_b, "2026-09")
        self.assertEqual(inv.lines.get(category="維持費").amount, 600)

    def test_template_validity_and_inactive_horse(self):
        FeeTemplate.objects.create(club=self.club_b, horse=self.h3, category="保険料", amount=500,
                                   valid_from="2025-04", valid_to="2026-06")
        inv, _ = generate_draft(self.club_b, "2026-09")
        self.assertFalse(inv.lines.filter(category="保険料").exists())

    def test_previous_month_job_skips_clubs_without_lines(self):
        created = generate_for_previous_month(date(2026, 10, 1))
        self.assertEqual({i.club.name for i in created}, {"見本クラブB", "見本クラブA"})
        other = Club.objects.create(name="空のクラブ")
        generate_for_previous_month(date(2026, 10, 1))
        self.assertFalse(Invoice.objects.filter(club=other).exists())

    def test_monthly_notification(self):
        set_setting("discord_webhook_url", "https://discord.com/api/webhooks/1/abc")
        with mock.patch("horses.discord.post_discord") as post:
            create_monthly_drafts(timezone.make_aware(datetime(2026, 10, 1, 6, 0)))
        self.assertIn("見本クラブB", post.call_args[0][1])


class InvoiceViewTests(Base):
    def setUp(self):
        super().setUp()
        FeeTemplate.objects.create(club=self.club_b, horse=None, category="月会費", amount=3000, valid_from="2025-04")
        set_installments(self.h3, "2026-11", [(2500, 3)])
        self.inv, _ = generate_draft(self.club_b, "2026-09")

    def post_detail(self, action, extra=None, lines=None):
        """既存の明細をそのまま送り返す(必要なら金額を差し替える)。"""
        fs = self.client.get(reverse("invoice_detail", args=[self.inv.pk])).context["formset"]
        data = {k: v for k, v in self.client.get(reverse("invoice_detail", args=[self.inv.pk])).context["form"].initial.items()}
        post = {"billed_total": self.inv.billed_total, "payout_total": 0, "carryover": 0, "net_total": "", "memo": "",
                "action": action}
        post.update({f"lines-{k}": v for k, v in fs.management_form.initial.items()})
        post["lines-TOTAL_FORMS"] = str(len(fs.forms))
        post["lines-INITIAL_FORMS"] = str(sum(1 for f in fs.forms if f.instance.pk))
        for i, f in enumerate(fs.forms):
            post[f"lines-{i}-id"] = f.instance.pk or ""
            post[f"lines-{i}-invoice"] = self.inv.pk
            post[f"lines-{i}-horse"] = f.instance.horse_id or ("club" if f.instance.pk else "")
            post[f"lines-{i}-category"] = f.instance.category or ""
            post[f"lines-{i}-amount"] = (lines or {}).get(f.instance.pk, f.instance.amount if f.instance.pk else "")
            post[f"lines-{i}-memo"] = ""
        post.update(extra or {})
        return self.client.post(reverse("invoice_detail", args=[self.inv.pk]), post)

    def test_pages(self):
        for name in ("invoice_list", "summary", "prize_list", "fee_list"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        self.assertContains(self.client.get(reverse("invoice_detail", args=[self.inv.pk])), "突合")

    def test_confirm_ok(self):
        res = self.post_detail("confirm")
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.status, "confirmed")
        self.assertEqual(self.inv.net_total, 5500)  # 請求 - お支払 + 繰越
        self.assertEqual(res.status_code, 302)

    def test_confirm_blocked_on_mismatch_then_allowed(self):
        self.post_detail("confirm", {"billed_total": 9999})
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.status, "draft")
        self.assertEqual(self.inv.billed_total, 9999)  # 入力は保存される
        self.post_detail("confirm", {"billed_total": 9999, "allow_mismatch": "1"})
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.status, "confirmed")

    def test_confirm_with_changed_installment_propagates(self):
        line = self.inv.lines.get(category="出資金")
        self.post_detail("confirm", {"propagate": "1", "billed_total": 3000 + 2500}, lines={line.pk: 2500})
        self.assertEqual(Installment.objects.get(horse=self.h3, due_month="2026-12").amount, 2500)
        self.assertEqual(Installment.objects.get(horse=self.h3, due_month="2027-01").amount, 2500)

    def test_revert(self):
        self.post_detail("confirm")
        self.post_detail("revert")
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.status, "draft")

    def test_new_invoice(self):
        res = self.client.post(reverse("invoice_new"), {"club": self.club_a.pk, "billing_month": "2026-09"})
        self.assertEqual(res.status_code, 302)
        self.assertTrue(Invoice.objects.filter(club=self.club_a, billing_month="2026-09").exists())

    def test_attachment_rules(self):
        with tempfile.TemporaryDirectory() as d, self.settings(MEDIA_ROOT=Path(d)):
            bad = SimpleUploadedFile("x.exe", b"MZ")
            self.client.post(reverse("attachment_add", args=[self.inv.pk]), {"file": bad})
            self.assertEqual(Attachment.objects.count(), 0)
            ok = SimpleUploadedFile("請求書.pdf", b"%PDF-1.4 test")
            self.client.post(reverse("attachment_add", args=[self.inv.pk]), {"file": ok})
            att = Attachment.objects.get()
            self.assertEqual(att.original_name, "請求書.pdf")
            self.assertEqual(len(att.sha256), 64)
            self.assertEqual(b"".join(self.client.get(reverse("attachment_download", args=[att.pk])).streaming_content), b"%PDF-1.4 test")
            self.client.logout()
            self.assertEqual(self.client.get(reverse("attachment_download", args=[att.pk])).status_code, 302)


class StatsTests(Base):
    def setUp(self):
        super().setUp()
        inv = Invoice.objects.create(club=self.club_a, billing_month="2026-08", status="confirmed")
        InvoiceLine.objects.create(invoice=inv, horse=self.ho, category="出資金", amount=10000)
        InvoiceLine.objects.create(invoice=inv, horse=self.ho, category="割引", amount=-1500)
        InvoiceLine.objects.create(invoice=inv, horse=self.ho, category="維持費", amount=1120)
        InvoiceLine.objects.create(invoice=inv, horse=None, category="月会費", amount=3000)
        draft = Invoice.objects.create(club=self.club_a, billing_month="2026-09")
        InvoiceLine.objects.create(invoice=draft, horse=self.ho, category="維持費", amount=99999)
        Prize.objects.create(horse=self.ho, date=date(2026, 9, 5), amount=2000, kind="賞金")

    def test_totals_and_buckets(self):
        s = stats.summarize()
        o = s["overall"]
        self.assertEqual(o.invest, 8500)       # 割引は出資金から引く
        self.assertEqual(o.maint, 4120)        # 下書きは含まない
        self.assertEqual(o.prize, 2000)
        self.assertAlmostEqual(o.rate_all, 2000 / 12620 * 100)
        self.assertAlmostEqual(o.rate_maint, 2000 / 4120 * 100)
        self.assertEqual(s["by_horse"][self.ho.pk].maint, 1120)        # 月会費は馬別に入れない
        self.assertEqual(s["club_common"][self.club_a.pk].maint, 3000)
        self.assertEqual([m["month"] for m in s["monthly"]], ["2026-08", "2026-09"])

    def test_refund_cancels_the_investment_and_is_not_recovery(self):
        inv = Invoice.objects.create(club=self.club_a, billing_month="2026-10", status="confirmed")
        InvoiceLine.objects.create(invoice=inv, horse=self.ho, category="返金", amount=-8500)   # 出資金(割引後)が全部戻った架空の例
        s = stats.summarize()
        h = s["by_horse"][self.ho.pk]
        self.assertEqual((h.invest, h.prize), (0, 2000))         # 出資金と打ち消し合い、回収には入らない
        self.assertEqual(s["overall"].invest, 0)
        self.assertAlmostEqual(s["overall"].rate_all, 2000 / 4120 * 100)
        self.assertEqual(s["overall"].by_category["返金"], -8500)

    def test_year_filter_and_zero_division(self):
        self.assertIsNone(stats.summarize(2025)["overall"].rate_all)
        self.assertEqual(stats.draft_months(2026), [("見本クラブA", "2026-09")])

    def test_views_and_csv(self):
        self.assertContains(self.client.get(reverse("summary"), {"year": "all"}), "¥12,620")
        self.assertContains(self.client.get(reverse("summary"), {"year": "2026", "scope": "horse"}), "ミナトノヒカリ")
        res = self.client.get(reverse("export_csv", args=["lines"]), {"year": 2026})
        self.assertTrue(res.content.startswith("﻿".encode()))
        self.assertIn("割引,-1500", res.content.decode("utf-8-sig"))
        self.assertIn("(クラブ共通)", res.content.decode("utf-8-sig"))
        for name in ("prizes", "summary", "monthly"):
            self.assertEqual(self.client.get(reverse("export_csv", args=[name])).status_code, 200)
        self.assertEqual(self.client.get(reverse("export_csv", args=["nope"])).status_code, 404)

    def test_annual_report_html_and_pdf(self):
        res = self.client.get(reverse("annual_report", args=[2026]))
        self.assertContains(res, "年間まとめ")
        self.assertContains(res, "未確定の請求書")
        pdf = self.client.get(reverse("annual_report", args=[2026]), {"pdf": 1})
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        Path("/tmp/annual-test.pdf").write_bytes(pdf.content)


class PrizeTests(Base):
    def test_crud(self):
        res = self.client.post(reverse("prize_create"), {"horse": self.ho.pk, "date": "2026-10-01", "race_name": "新馬戦",
                                                         "amount": 5000, "kind": "賞金"})
        self.assertEqual(res.status_code, 302)
        self.assertContains(self.client.get(reverse("prize_list")), "新馬戦")


class BackupTests(TxBase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as d, self.settings(MEDIA_ROOT=Path(d), BACKUP_DIR=Path(d) / "bk"):
            FeeTemplate.objects.create(club=self.club_b, horse=None, category="月会費", amount=3000, valid_from="2025-04")
            set_installments(self.h3, "2026-11", [(2500, 3)])
            inv, _ = generate_draft(self.club_b, "2026-09")
            Prize.objects.create(horse=self.h3, date=date(2026, 9, 5), amount=2000)
            set_setting("discord_webhook_url", "https://discord.com/api/webhooks/1/secret")
            set_setting("stale_days", "9")
            self.client.post(reverse("attachment_add", args=[inv.pk]), {"file": SimpleUploadedFile("a.pdf", b"%PDF-x")})
            data = backup_io.export_zip()
            self.assertNotIn(b"secret", data)
            # データを壊してから復元する
            Invoice.objects.all().delete()
            Horse.objects.all().delete()
            Club.objects.all().delete()
            for f in (Path(d) / "invoices").glob("*"):
                f.unlink()
            backup_io.import_zip(io.BytesIO(data))
            self.assertEqual(Club.objects.count(), 2)
            self.assertEqual(Invoice.objects.get().lines.count(), 2)
            self.assertEqual(Installment.objects.filter(invoice_line__isnull=False).count(), 1)
            att = Attachment.objects.get()
            self.assertEqual(att.file.open("rb").read(), b"%PDF-x")
            from horses.models import get_setting
            self.assertEqual(get_setting("discord_webhook_url"), "https://discord.com/api/webhooks/1/secret")  # 消さない
            self.assertEqual(get_setting("stale_days"), "9")

    def test_import_rejects_garbage_and_traversal(self):
        with self.assertRaises(backup_io.BackupError):
            backup_io.import_zip(io.BytesIO(b"not a zip"))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("data.json", json.dumps({"version": 1, "objects": []}))
            zf.writestr("uploads/../../evil.txt", "x")
        with tempfile.TemporaryDirectory() as d, self.settings(BACKUP_DIR=Path(d)):
            with self.assertRaises(backup_io.BackupError):
                backup_io.import_zip(io.BytesIO(buf.getvalue()))
        self.assertEqual(Club.objects.count(), 2)  # 失敗したら何も変えない

    def test_views(self):
        self.assertEqual(self.client.get(reverse("backup_export"))["Content-Type"], "application/zip")
        self.assertEqual(self.client.get(reverse("more")).status_code, 200)
        res = self.client.post(reverse("backup_import"), {"confirm": "no"})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(Club.objects.count(), 2)


class PhotoBackupTests(TxBase):
    def test_photos_and_races_roundtrip(self):
        from horses.models import Photo, Race
        from horses import photos as photo_utils
        import io
        from PIL import Image
        with tempfile.TemporaryDirectory() as d, self.settings(MEDIA_ROOT=Path(d), BACKUP_DIR=Path(d) / "bk"):
            buf = io.BytesIO()
            Image.new("RGB", (300, 200), (10, 20, 30)).save(buf, "JPEG")
            photo = photo_utils.add_photo(self.ho, SimpleUploadedFile("a.jpg", buf.getvalue()), taken_at="札幌", source="club")
            Race.objects.create(horse=self.ho, kind="result", circuit="nar", date=date(2026, 9, 1), finish=1)
            data = backup_io.export_zip()
            Photo.objects.all().delete()
            Race.objects.all().delete()
            for f in (Path(d) / "photos").rglob("*.jpg"):
                f.unlink()
            backup_io.import_zip(io.BytesIO(data))
            restored = Photo.objects.get()
            self.assertEqual((restored.taken_at, restored.source), ("札幌", "club"))
            self.assertTrue(Path(restored.image.path).exists())
            # 表示用のWebPと旧サムネイルはZIPに入れない(作り直せる)。復元後は「未作成」に戻り、定期処理が作り直す
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
            self.assertIn(f"uploads/{photo.image.name}", names)
            self.assertFalse(any("variants/" in n or "thumbs/" in n for n in names), names)
            self.assertEqual(restored.variants, 0)
            self.assertFalse((Path(d) / "variants").exists() and any((Path(d) / "variants").rglob("*.webp")))
            self.assertEqual(Race.objects.get().circuit, "nar")


class InvoiceLineRowTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("l", password="pw-12345-xyz"))
        self.club = Club.objects.create(name="見本ホースクラブ")
        self.horse = Horse.objects.create(club=self.club, name="ミナトノヒカリ")
        self.invoice = Invoice.objects.create(club=self.club, billing_month="2026-09", billed_total=3000, net_total=3000)
        self.url = reverse("invoice_detail", args=[self.invoice.pk])

    def post(self, rows, existing=0, **extra):
        data = {"issue_date": "", "debit_date": "", "billed_total": 3000, "payout_total": 0, "carryover": 0, "net_total": 3000, "memo": "", "action": "save",
                "lines-TOTAL_FORMS": len(rows), "lines-INITIAL_FORMS": existing, "lines-MIN_NUM_FORMS": 0, "lines-MAX_NUM_FORMS": 1000, **extra}
        for i, row in enumerate(rows):
            data.update({f"lines-{i}-{k}": v for k, v in row.items()})
        return self.client.post(self.url, data)

    def test_one_empty_row_with_nothing_selected(self):
        res = self.client.get(self.url)
        self.assertEqual(len(res.context["formset"].extra_forms), 1)
        page = res.content.decode()
        self.assertIn("（選択）", page)
        self.assertNotIn("---------", page)
        self.assertNotRegex(page, r'<option value="club" selected')
        self.assertIn('id="line-row-template"', page)
        self.assertIn("data-add-line", page)
        self.assertIn("lines-__prefix__-amount", page)

    def test_blank_row_is_ignored(self):
        self.assertEqual(self.post([{"horse": "", "category": "", "amount": "", "memo": ""}]).status_code, 302)
        self.assertFalse(self.invoice.lines.exists())

    def test_club_wide_and_horse_rows(self):
        res = self.post([{"horse": "club", "category": "月会費", "amount": 3000, "memo": ""}, {"horse": self.horse.pk, "category": "維持費", "amount": 600, "memo": ""}])
        self.assertEqual(res.status_code, 302)
        self.assertEqual(sorted((str(l.horse), l.amount) for l in self.invoice.lines.all()), [("None", 3000), ("ミナトノヒカリ", 600)])
        page = self.client.get(self.url).content.decode()
        self.assertRegex(page, r'<option value="club" selected')

    def test_amount_without_horse_is_an_error(self):
        res = self.post([{"horse": "", "category": "維持費", "amount": 600, "memo": ""}])
        self.assertEqual(res.status_code, 200)
        self.assertIn("馬かクラブ共通を選んでください", res.content.decode())
        self.assertFalse(self.invoice.lines.exists())

    def test_saved_club_row_stays_unchanged_and_can_be_deleted(self):
        line = InvoiceLine.objects.create(invoice=self.invoice, horse=None, category="月会費", amount=3000)
        res = self.post([{"id": line.pk, "horse": "club", "category": "月会費", "amount": 3000, "memo": ""}], existing=1)
        self.assertEqual(res.status_code, 302)
        line.refresh_from_db()
        self.assertIsNone(line.horse)
        res = self.post([{"id": line.pk, "horse": "club", "category": "月会費", "amount": 3000, "memo": "", "DELETE": "on"}], existing=1)
        self.assertEqual(res.status_code, 302)
        self.assertFalse(InvoiceLine.objects.filter(pk=line.pk).exists())


class HeicAttachmentTests(TestCase):
    """iPhone・iPad の写真(HEIC)は、JPEG に変えて添付する"""
    def setUp(self):
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        ctx = self.settings(MEDIA_ROOT=folder.name)
        ctx.enable()
        self.addCleanup(ctx.disable)
        self.client.force_login(get_user_model().objects.create_user("h", password="pw-12345-xyz"))
        self.inv = Invoice.objects.create(club=Club.objects.create(name="見本クラブ"), billing_month="2026-09")

    def send(self, name, content):
        self.client.post(reverse("attachment_add", args=[self.inv.pk]), {"file": SimpleUploadedFile(name, content)})
        return self.inv.attachments.first()

    def test_heic_becomes_jpeg_without_metadata(self):
        from io import BytesIO

        from PIL import Image
        from pillow_heif import register_heif_opener
        register_heif_opener()
        exif = Image.Exif()
        exif[0x010F] = "SampleMaker"
        out = BytesIO()
        Image.new("RGB", (64, 48), "white").save(out, "HEIF", exif=exif)
        att = self.send("IMG_1.HEIC", out.getvalue())
        self.assertEqual((att.original_name, att.mime), ("IMG_1.jpg", "image/jpeg"))
        with att.file.open() as f:
            image = Image.open(f)
            self.assertEqual((image.format, image.size, dict(image.getexif())), ("JPEG", (64, 48), {}))

    def test_broken_heic_is_refused(self):
        self.assertIsNone(self.send("IMG_2.heic", b"not an image"))
