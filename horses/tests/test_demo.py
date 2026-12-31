"""お試しデータ(horses/demo.py): 入れて、触って、消したあとに、自分の記録だけが残ること。名前・金額はすべて架空"""
import io
import json
import tempfile
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core import serializers
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.backup_io import export_zip, import_zip
from finance.drafts import generate_for_previous_month
from finance.models import Attachment, FeeTemplate, Installment, Invoice, InvoiceLine, Prize, Refund
from horses import attention, demo, guide, reminders
from horses.models import (AppSetting, Club, ClubCheck, Event, Horse, HorseWeight, NotificationLog, Photo, Race, Report, TrainingTime, set_setting)
from horses.photos import add_photo


def rows():
    """すべての表の中身(ログインと案内の状態を除く)"""
    models = [m for label in ("horses", "finance", "api", "mobile") for m in apps.get_app_config(label).get_models()]
    return {m._meta.label: json.loads(serializers.serialize("json", m._base_manager.order_by("pk"))) for m in models if m is not AppSetting}


class Base:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.enterContext(override_settings(MEDIA_ROOT=self.dir / "uploads", BACKUP_DIR=self.dir / "backups"))
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))

    def files(self):
        return sorted(str(p.relative_to(self.dir / "uploads")) for p in (self.dir / "uploads").rglob("*") if p.is_file())

    def begin(self):
        return self.client.post(reverse("demo_start"), follow=True)

    def end(self):
        return self.client.post(reverse("demo_end"), follow=True)


class DemoTests(Base, TestCase):
    def setUp(self):
        super().setUp()
        self.backup = self.enterContext(mock.patch("horses.demo.backup_db"))      # 本物のコピーは下の RealBackupTests で

    def own(self):
        """自分の記録一式"""
        club = Club.objects.create(name="じぶんのクラブ")
        horse = Horse.objects.create(club=club, name="ミホンジブン")
        report = Report.objects.create(horse=horse, body="見本")
        add_photo(horse, SimpleUploadedFile("a.jpg", self.jpeg()), report=report)
        invoice = Invoice.objects.create(club=club, billing_month="2026-09")
        InvoiceLine.objects.create(invoice=invoice, horse=horse, category="維持費", amount=100)
        Attachment.objects.create(invoice=invoice, original_name="a.pdf", file=SimpleUploadedFile("a.pdf", b"%PDF-1"))
        Event.objects.create(title="じぶんの予定", date=timezone.localdate())
        return club, horse, invoice

    def jpeg(self):
        from PIL import Image
        out = io.BytesIO()
        Image.new("RGB", (40, 30), (9, 9, 9)).save(out, "JPEG")
        return out.getvalue()

    def test_start_and_end_leaves_nothing(self):
        self.assertContains(self.client.get("/"), "先にお試しデータで見てみる")
        before = rows()
        res = self.begin()
        self.assertContains(res, "お試し中です")
        self.assertIsNone(res.context["guide"])
        self.assertEqual((Club.objects.count(), Horse.objects.count(), Photo.objects.count()), (2, 4, 4))
        self.assertTrue(self.files())
        page = self.client.get(reverse("demo_end"))
        self.assertEqual((page.context["plan"].added, page.context["plan"].problems), ([], []))
        self.assertContains(self.end(), "お試しデータを消しました")
        self.backup.assert_called_once_with(before_demo=True)
        self.assertEqual((rows(), self.files(), demo.is_on()), (before, [], False))
        res = self.client.get("/")
        self.assertEqual([s.key for s in res.context["guide"]["steps"] if s.current], ["club"])
        self.assertNotContains(res, "お試し中です")
        self.assertContains(self.begin(), "お試し中です")                           # もう一度入れられる
        self.assertEqual(Horse.objects.count(), 4)

    def test_only_when_there_is_nothing(self):
        club = Club.objects.create(name="じぶんのクラブ")
        self.assertNotContains(self.client.get("/"), reverse("demo_start"))
        self.assertContains(self.begin(), "1つも無い時だけ")
        self.assertEqual((Club.objects.count(), Horse.objects.count(), demo.is_on()), (1, 0, False))
        self.assertRedirects(self.client.get(reverse("demo_end")), "/")
        self.assertContains(self.end(), "もう終わっています")
        self.assertTrue(Club.objects.filter(pk=club.pk).exists())
        self.assertEqual(self.client.get(reverse("demo_start")).status_code, 405)

    def test_twice(self):
        self.begin()
        self.assertContains(self.begin(), "1つも無い時だけ")
        self.assertEqual(Horse.objects.count(), 4)

    def test_own_records_stay(self):
        self.begin()
        self.own()
        demo_ids = {k: set(v) for k, v in demo._state().items()}
        mine = {label: [r for r in items if r["pk"] not in demo_ids.get(label.lower(), ())] for label, items in rows().items()}
        plan = self.client.get(reverse("demo_end")).context["plan"]
        self.assertEqual((plan.kept_clubs, plan.kept_horses, plan.added, plan.problems), (1, 1, [], []))
        self.end()
        self.assertEqual(rows(), mine)
        self.assertEqual(len(self.files()), 4)                                      # 写真(元・小・大)と原本
        self.assertIsNotNone(Photo.objects.get().image.open().read(1))

    def test_demo_horses_can_be_played_with(self):
        self.begin()
        horse = Horse.objects.get(name="ミナトノヒカリ")
        report = Report.objects.create(horse=horse, body="触ってみた")
        add_photo(horse, SimpleUploadedFile("a.jpg", self.jpeg()), report=report)
        Event.objects.create(title="触ってみた予定", date=timezone.localdate(), horse=horse)
        draft = Invoice.objects.filter(status=Invoice.DRAFT).first()
        self.client.post(reverse("invoice_detail", args=[draft.pk]), {})
        line = InvoiceLine.objects.create(invoice=draft, horse=horse, category="返金", amount=-10)
        Attachment.objects.create(invoice=draft, original_name="a.pdf", file=SimpleUploadedFile("a.pdf", b"%PDF-1"))
        Refund.objects.create(club=draft.club, horse=horse, amount=10, line=line, file=SimpleUploadedFile("r.pdf", b"%PDF-1"))
        Horse.objects.filter(pk=horse.pk).update(name="書き換えた名前")
        res = self.client.get(reverse("demo_end"))
        self.assertEqual(dict(res.context["plan"].added), {"近況": 1, "写真": 1, "予定・お知らせ": 1, "返金": 1, "請求書の明細": 1, "請求書の原本": 1})
        self.assertContains(res, "書き換えた名前")
        self.end()
        self.assertEqual((Horse.objects.count(), Report.objects.count(), Event.objects.count(), Refund.objects.count(), self.files()), (0, 0, 0, 0, []))

    def test_stops_where_own_records_are_mixed(self):
        self.begin()
        club, horse, invoice = self.own()
        demo_club, demo_horse = Club.objects.get(name="見本ホースクラブ"), Horse.objects.get(name="ミナトノヒカリ")
        demo_invoice = demo_club.invoices.first()

        def blocked(text, undo):
            before = rows()
            self.assertContains(self.client.get(reverse("demo_end")), text)
            self.assertNotContains(self.client.get(reverse("demo_end")), "消して、自分の記録を始める")
            self.assertContains(self.end(), "何も消していません")
            self.assertEqual(rows(), before)
            undo()
        Horse.objects.filter(pk=horse.pk).update(club=demo_club)
        blocked("「ミホンジブン」が、お試しのクラブ「見本ホースクラブ」に入っています", lambda: Horse.objects.filter(pk=horse.pk).update(club=club))
        for obj, text in ((InvoiceLine.objects.create(invoice=invoice, horse=demo_horse, category="維持費", amount=1), "お試しの馬「ミナトノヒカリ」の明細があります"),
                          (InvoiceLine.objects.create(invoice=demo_invoice, horse=horse, category="維持費", amount=1), "「ミホンジブン」の明細があります"),
                          (Refund.objects.create(club=demo_club, horse=horse, amount=1), "の返金に、「ミホンジブン」"),
                          (FeeTemplate.objects.create(club=demo_club, horse=horse, category="維持費", amount=1, valid_from="2026-01"), "の定額費用に、「ミホンジブン」")):
            blocked(text, obj.delete)
        self.assertContains(self.end(), "お試しデータを消しました")
        self.assertEqual(list(Horse.objects.values_list("pk", flat=True)), [horse.pk])

    def test_every_table_that_points_to_a_horse_or_club_is_known(self):
        """表が増えた時に、消し忘れ・数え忘れがないように"""
        known = {qs.model for _, qs in demo._attached([], [])}
        ignored = {"horses.ClubMail", "horses.ImportBatch", "finance.PaperlessDocument"}     # 参照が外れるだけで、記録は残す
        for model in (Horse, Club, Invoice, Report, Attachment):
            for rel in model._meta.related_objects:
                if rel.related_model._meta.label not in ignored:
                    self.assertIn(rel.related_model, known, rel)

    def test_no_notifications_and_no_drafts(self):
        set_setting("discord_webhook_url", "https://example.com/hook")
        self.begin()
        self.assertNotContains(self.client.get("/"), "Discord通知が未設定です")
        invoices = Invoice.objects.count()
        post = mock.Mock()
        now = timezone.localtime()
        for days in range(0, 40):
            for hour in (8, 18, 20, 23):
                reminders.send_all(now.replace(hour=hour, minute=40) + timedelta(days=days), post, post)
        post.assert_not_called()
        self.assertFalse(NotificationLog.objects.exists())
        self.assertEqual(generate_for_previous_month(timezone.localdate() + timedelta(days=40)), [])
        self.assertEqual(Invoice.objects.count(), invoices)
        self.end()
        Club.objects.create(name="じぶんのクラブ", check_weekdays="0,1,2,3,4,5,6")
        reminders.send_all(now.replace(hour=18, minute=40), post, post)
        self.assertTrue(post.called)

    def test_contents_are_worth_looking_at_on_any_day(self):
        for day in (date(2026, 12, 31), date(2027, 1, 1), date(2027, 3, 1), date(2028, 2, 29), date(2027, 5, 31), date(2027, 7, 3), date(2027, 8, 15)):
            with self.subTest(day), mock.patch("django.utils.timezone.now", return_value=timezone.make_aware(datetime(day.year, day.month, day.day, 12))):
                if demo.is_on():
                    demo.end()
                demo.start(day)
                self.client.force_login(get_user_model().objects.get())      # 時刻を進めるので、ログインの期限が切れる
                res = self.client.get("/")
                self.assertEqual((len(res.context["race_plans"]), len(res.context["race_results"])), (1, 1))
                self.assertEqual(Counter(a["kind"] for a in attention.items()).total(), 1, [a["kind"] for a in attention.items()])
                self.assertEqual(TrainingTime.objects.count(), 6)
                self.assertFalse(Report.objects.filter(date__gt=day).exists() or Prize.objects.filter(date__gt=day).exists())
                self.assertEqual(Invoice.objects.filter(status=Invoice.DRAFT).count(), 2)
                self.assertTrue(Installment.objects.filter(invoice_line=None).exists() and HorseWeight.objects.count() > 15)
                for horse in Horse.objects.all():
                    for tab in ("reports", "trend", "races", "timeline"):
                        self.assertEqual(self.client.get(reverse("horse_detail", args=[horse.pk]), {"tab": tab}).status_code, 200)
                for name in ("summary", "horse_list", "report_list", "event_list", "more"):
                    self.assertEqual(self.client.get(reverse(name)).status_code, 200)
                demo.end()

    def test_nothing_real_can_flow_into_the_demo_clubs(self):
        self.begin()
        for c in Club.objects.all():
            self.assertEqual((c.mail_senders, c.paperless_correspondent, c.debit_payee_names, c.invoice_mail_subject), ("", "", "", ""))

    def test_photo_failure_does_not_stop_the_demo(self):
        with mock.patch("horses.demo_data.add_photos", side_effect=OSError("書けない")), self.assertLogs("horses.demo", "ERROR"):
            self.assertContains(self.begin(), "お試し中です")
        self.end()
        self.assertFalse(Horse.objects.exists())


class RealBackupTests(Base, TransactionTestCase):
    def test_copy_is_made_and_a_restored_demo_can_be_ended(self):
        self.begin()
        zipped = io.BytesIO()
        export_zip(zipped)
        self.end()
        self.assertEqual(len(list((self.dir / "backups").glob("db-before-demo-*.sqlite3"))), 1)
        self.assertFalse(Horse.objects.exists())
        import_zip(zipped)
        self.assertContains(self.client.get("/"), "お試し中です")
        self.assertContains(self.end(), "お試しデータを消しました")
        self.assertEqual((Horse.objects.count(), Club.objects.count(), self.files()), (0, 0, []))

    def test_files_stay_when_the_database_fails(self):
        self.begin()
        before, files = rows(), self.files()
        with mock.patch.object(guide, "reopen"), mock.patch("django.db.models.query.QuerySet.delete", autospec=True,
                                                            side_effect=self._fail_on_club()), self.assertRaises(RuntimeError):
            demo.end()
        self.assertEqual((rows(), self.files(), demo.is_on()), (before, files, True))

    def _fail_on_club(self):
        from django.db.models.query import QuerySet
        real = QuerySet.delete

        def delete(qs):
            if qs.model is Club:
                raise RuntimeError("途中で失敗")
            return real(qs)
        return delete
