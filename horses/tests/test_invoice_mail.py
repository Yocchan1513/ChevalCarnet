"""請求書の発行のお知らせのメール → 「確認が必要なもの」。件名・差出人・本文はすべて架空"""
import io
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from finance.models import Attachment, Invoice
from horses import attention, mailwatch
from horses.forms import ClubForm
from horses.models import Club, ClubMail
from horses.tests.test_mailwatch import IMAP, JST, FakeMailbox, make_mail

PATTERN = "【見本】{年}年{月}月 ご請求のご案内"


class MonthTests(TestCase):
    def club(self, **kw):
        return Club(name="見本ホースクラブ", invoice_mail_subject=PATTERN, **kw)

    def test_month_from_subject_with_offset(self):
        self.assertEqual(self.club().invoice_mail_month("【見本】2026年11月 ご請求のご案内"), "2026-11")
        club = self.club(invoice_mail_month_offset=1)
        self.assertEqual(club.invoice_mail_month("【見本】2026年11月 ご請求のご案内"), "2026-10")
        self.assertEqual(club.invoice_mail_month("Fwd: 【見本】 2027年 1月 ご請求のご案内(再送)"), "2026-12")   # 含まれれば当たり・年をまたぐ
        self.assertEqual(club.invoice_mail_month("【見本】２０２６年１１月　ご請求のご案内"), "2026-10")     # 全角・空白はそろえる
        for subject in ("【見本】2026年11月 近況のご案内", "【見本】2026年13月 ご請求のご案内", "", None):
            self.assertIsNone(club.invoice_mail_month(subject), subject)
        self.assertIsNone(Club(name="x").invoice_mail_month("【見本】2026年11月 ご請求のご案内"))   # 空欄なら使わない

    def test_form_requires_both_placeholders(self):
        base = {"name": "見本ホースクラブ", "check_time": "18:30", "maintenance_mode": "fixed", "debit_lag_months": 1, "debit_day": 27,
                "invoice_mail_month_offset": 1}
        self.assertTrue(ClubForm({**base, "invoice_mail_subject": PATTERN}).is_valid())
        for bad in ("【見本】{年}年 ご請求", "{年}{年}{月}"):
            form = ClubForm({**base, "invoice_mail_subject": bad})
            self.assertFalse(form.is_valid())
            self.assertIn("invoice_mail_subject", form.errors)


@override_settings(**IMAP)
class WatchTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for ctx in (override_settings(MAIL_ARCHIVE_DIR=Path(self.tmp.name) / "mail"), override_settings(MEDIA_ROOT=Path(self.tmp.name) / "media")):
            ctx.enable()
            self.addCleanup(ctx.disable)
        # 件名の条件(近況だけ)に関係なく、お知らせは拾う
        self.club = Club.objects.create(name="見本ホースクラブ", short_name="見本", mail_senders="info@mihon-club.example",
                                        mail_subject_include="近況", invoice_mail_subject=PATTERN, invoice_mail_month_offset=1,
                                        login_url="https://members.mihon-club.example/")
        self.box = FakeMailbox()
        self.now = datetime(2026, 11, 5, 9, 0, tzinfo=JST)
        self.check(self.now)                                  # 起点を決める

    def check(self, now):
        with mock.patch("horses.notify.deliver") as deliver:
            found = mailwatch.check(now, mailbox=self.box)
        return found, deliver

    def receive(self, uid, subject, minutes=5, sender="info@mihon-club.example"):
        when = self.now + timedelta(minutes=minutes)
        self.box.add(uid, make_mail(sender, subject, when, f"<n{uid}@mihon>"), when)
        return self.check(when + timedelta(minutes=1))

    def test_notice_is_picked_up_notified_and_listed_until_original_is_attached(self):
        found, deliver = self.receive(11, "【見本】2026年11月 ご請求のご案内")
        self.assertEqual([m.invoice_month for m in found], ["2026-10"])
        self.assertIn("2026/10分の請求書をダウンロードして入れてください", deliver.call_args[0][0].discord)
        items = [a for a in attention.items() if a.get("done")]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "見本 2026/10分の請求書をダウンロードして入れてください")
        self.assertEqual((items[0]["url"], items[0]["external"]), ("https://members.mihon-club.example/", True))
        # 下書きがあっても、原本が無ければ出たまま
        invoice = Invoice.objects.create(club=self.club, billing_month="2026-10")
        self.assertEqual(len(attention.invoice_mails()), 1)
        # 原本が付いたら消える(Paperless から取り込んだ時も、手で添付した時も、請求書に原本が付く)
        Attachment.objects.create(invoice=invoice, original_name="見本.pdf", file=SimpleUploadedFile("x.pdf", b"%PDF-1.4"))
        self.assertEqual(attention.invoice_mails(), [])

    def test_other_month_or_other_club_does_not_clear(self):
        self.receive(11, "【見本】2026年11月 ご請求のご案内")
        other = Club.objects.create(name="サンプル愛馬会")
        for club, month in ((self.club, "2026-09"), (other, "2026-10")):
            inv = Invoice.objects.create(club=club, billing_month=month)
            Attachment.objects.create(invoice=inv, original_name="x.pdf", file=SimpleUploadedFile("x.pdf", b"%PDF-1.4"))
        self.assertEqual(len(attention.invoice_mails()), 1)

    def test_ordinary_mail_and_other_senders(self):
        found, _ = self.receive(11, "【見本】11月のご案内")                 # 件名の条件(近況)に合わない普通のメールは、今までどおり拾わない
        self.assertEqual(found, [])
        found, _ = self.receive(12, "【見本】2026年11月 ご請求のご案内", sender="someone@other.example")   # 差出人が違えば拾わない
        self.assertEqual(found, [])
        found, deliver = self.receive(13, "11月の近況")                      # 近況はこれまでどおり(お知らせではない)
        self.assertEqual([m.invoice_month for m in found], [""])
        self.assertNotIn("請求書をダウンロード", deliver.call_args[0][0].discord)
        self.assertEqual(attention.invoice_mails(), [])

    def test_resend_is_one_item_and_done_clears_it(self):
        self.receive(11, "【見本】2026年11月 ご請求のご案内")
        self.receive(12, "【見本】2026年11月 ご請求のご案内(再送)", minutes=30)
        self.assertEqual(len(attention.invoice_mails()), 1)                 # 同じ月は1つにまとめる
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        page = self.client.get(reverse("attention_list")).content.decode()
        self.assertIn("対応済みにする", page)
        mail = attention.invoice_mails()[0]
        res = self.client.post(reverse("invoice_mail_done", args=[mail.pk]), {"next": reverse("attention_list")})
        self.assertEqual(res.status_code, 302)
        self.assertEqual(attention.invoice_mails(), [])
        self.assertEqual(ClubMail.objects.filter(resolved_at__isnull=True).exclude(invoice_month="").count(), 0)   # 再送の分もまとめて

    def test_done_requires_login(self):
        self.receive(11, "【見本】2026年11月 ご請求のご案内")
        mail = attention.invoice_mails()[0]
        self.client.post(reverse("invoice_mail_done", args=[mail.pk]))
        self.assertEqual(len(attention.invoice_mails()), 1)


class SampleDataTests(TestCase):
    def test_sample_shows_one_invoice_mail(self):
        from django.core.management import call_command
        with tempfile.TemporaryDirectory() as d, override_settings(MEDIA_ROOT=Path(d)):
            call_command("sample_data", stdout=io.StringIO())
            self.assertEqual(len(attention.invoice_mails()), 1)


class ClubFormWeekdaysTests(TestCase):
    def test_edit_form_keeps_weekdays_initial(self):
        club = Club.objects.create(name="見本ホースクラブ", check_weekdays="1,4")
        self.assertEqual(ClubForm(instance=club).fields["weekdays"].initial, ["1", "4"])
