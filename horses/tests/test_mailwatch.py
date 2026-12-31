"""クラブから届くメールの見張り。本物のメールサーバーにはつながず、架空のメールで確かめる(差出人・件名はすべて架空)。"""
import tempfile
from datetime import datetime, timedelta, timezone as dt_timezone
from email.header import Header
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from horses import mailwatch
from horses.models import Club, ClubMail, get_setting

JST = dt_timezone(timedelta(hours=9))
IMAP = dict(MAIL_IMAP_HOST="imap.example.com", MAIL_IMAP_USER="me@example.com", MAIL_IMAP_PASSWORD="app-pass")


def make_mail(sender, subject, when, message_id):
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "me@example.com"
    msg["Subject"] = subject
    msg["Date"] = when.strftime("%a, %d %b %Y %H:%M:%S +0900")
    msg["Message-ID"] = message_id
    msg.set_content("これは架空のテスト用メールです。")
    return msg.as_bytes()


class FakeMailbox:
    """mailwatch.Mailbox と同じ形の偽物。読んだ UID と、本体を取った UID を記録する"""

    def __init__(self, validity=1):
        self.validity, self.mails, self.raw_fetched = validity, {}, []

    def add(self, uid, raw, received):
        self.mails[uid] = (raw, received)

    def uidvalidity(self):
        return self.validity

    def uids(self, after=0):
        return [u for u in sorted(self.mails) if u > after]

    def headers(self, uid):
        raw, received = self.mails[uid]
        return received, raw.split(b"\n\n", 1)[0]

    def raw(self, uid):
        self.raw_fetched.append(uid)
        return self.mails[uid][0]


@override_settings(**IMAP)
class CheckTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        ctx = override_settings(MAIL_ARCHIVE_DIR=Path(self.tmp.name) / "mail-archive")
        ctx.enable()
        self.addCleanup(ctx.disable)
        self.club = Club.objects.create(name="見本ホースクラブ", mail_senders="info@mihon-club.example\n@news.mihon-club.example",
                                        mail_subject_exclude="追加募集")
        self.other = Club.objects.create(name="サンプル愛馬会", mail_senders="noreply@sample-club.example",
                                         mail_subject_include="ご請求, 近況")
        self.box = FakeMailbox()
        self.now = datetime(2026, 10, 29, 18, 0, tzinfo=JST)

    def run_check(self, now=None):
        with mock.patch("horses.notify.deliver") as deliver:
            found = mailwatch.check(now or self.now, mailbox=self.box)
        return found, deliver

    def test_first_run_only_sets_the_starting_point(self):
        self.box.add(10, make_mail("info@mihon-club.example", "10月の近況", self.now, "<old@x>"), self.now - timedelta(days=1))
        found, deliver = self.run_check()
        self.assertEqual(found, [])
        deliver.assert_not_called()                                       # 過去のメールはまとめて知らせない
        self.assertEqual(get_setting("mail_last_uid"), "10")
        self.assertFalse(ClubMail.objects.exists())

    def test_new_matching_mail_is_recorded_saved_and_notified_once(self):
        self.run_check()                                                  # 起点を決める(メールなし)
        when = self.now + timedelta(minutes=3)
        raw = make_mail("見本 <INFO@mihon-club.example>", "【見本】11月分のご請求", when, "<a1@mihon>")
        self.box.add(11, raw, when)
        found, deliver = self.run_check(when + timedelta(minutes=2))
        self.assertEqual(len(found), 1)
        m = ClubMail.objects.get()
        self.assertEqual((m.club, m.sender, m.subject, m.received_at), (self.club, "info@mihon-club.example", "【見本】11月分のご請求", when))
        self.assertEqual((Path(self.tmp.name) / "mail-archive" / m.archive_name).read_bytes(), raw)
        self.assertTrue(m.archive_name.startswith("2026/10/20261029-180300-"))
        notice = deliver.call_args[0][0]
        self.assertEqual(notice.club, self.club)
        self.assertIn("見本ホースクラブからメールが届きました", notice.discord)
        self.assertIn("件名: 【見本】11月分のご請求", notice.discord)
        self.assertIn("受信: 2026/10/29 18:03", notice.discord)
        found, deliver = self.run_check(when + timedelta(minutes=10))     # もう一度見ても、二重に知らせない
        self.assertEqual(found, [])
        deliver.assert_not_called()

    def test_same_message_id_in_another_uid_is_not_notified_twice(self):
        self.run_check()
        when = self.now + timedelta(minutes=1)
        self.box.add(11, make_mail("info@mihon-club.example", "近況", when, "<dup@x>"), when)
        self.box.add(12, make_mail("info@mihon-club.example", "近況", when, "<dup@x>"), when)   # 別のフォルダから戻した等
        found, _ = self.run_check()
        self.assertEqual(len(found), 1)

    def test_domain_sender_and_subject_rules(self):
        self.run_check()
        when = self.now + timedelta(minutes=1)
        mails = [
            (11, "letter@news.mihon-club.example", "会報のお知らせ"),             # ドメイン指定で一致
            (12, "info@mihon-club.example", "【追加募集】見本の25"),               # 除外の語を含む → 対象外
            (13, "noreply@sample-club.example", "ご請求金額のお知らせ"),          # 含むものだけ → 一致
            (14, "noreply@sample-club.example", "キャンペーンのご案内"),          # 含む語が無い → 対象外
            (15, "someone@unrelated.example", "近況"),                        # どのクラブでもない → 何もしない
        ]
        for uid, sender, subject in mails:
            self.box.add(uid, make_mail(sender, subject, when, f"<m{uid}@x>"), when)
        found, deliver = self.run_check()
        self.assertEqual([(m.club.name, m.subject) for m in found], [("見本ホースクラブ", "会報のお知らせ"), ("サンプル愛馬会", "ご請求金額のお知らせ")])
        self.assertEqual(self.box.raw_fetched, [11, 13])                  # 一致したものだけ本体を取る
        self.assertEqual(get_setting("mail_last_uid"), "15")              # 一致しないものも「見た」ことにする

    def test_encoded_japanese_subject(self):
        self.run_check()
        when = self.now + timedelta(minutes=1)
        raw = make_mail("info@mihon-club.example", "x", when, "<enc@x>").replace(
            b"Subject: x", b"Subject: " + Header("近況のお知らせ", "iso-2022-jp").encode().encode())
        self.box.add(11, raw, when)
        found, _ = self.run_check()
        self.assertEqual(found[0].subject, "近況のお知らせ")

    def test_mail_older_than_start_is_ignored(self):
        self.run_check()
        old = self.now - timedelta(days=3)                                 # 後から別のフォルダから移された古いメール
        self.box.add(11, make_mail("info@mihon-club.example", "近況", old, "<old@x>"), old)
        self.assertEqual(self.run_check()[0], [])

    def test_uidvalidity_change_restarts_without_flood(self):
        self.run_check()
        self.box.validity = 2
        when = self.now + timedelta(minutes=1)
        self.box.add(11, make_mail("info@mihon-club.example", "近況", when, "<v@x>"), when)
        self.assertEqual(self.run_check()[0], [])                          # 起点を決め直すだけ
        self.assertEqual(get_setting("mail_uidvalidity"), "2")

    @override_settings(MAIL_FETCH_LIMIT=2)
    def test_fetch_limit_continues_next_time(self):
        self.run_check()
        when = self.now + timedelta(minutes=1)
        for uid in range(11, 16):
            self.box.add(uid, make_mail("info@mihon-club.example", f"近況{uid}", when, f"<l{uid}@x>"), when)
        self.assertEqual(len(self.run_check()[0]), 2)
        self.assertEqual(len(self.run_check()[0]), 2)
        self.assertEqual(len(self.run_check()[0]), 1)

    @override_settings(MAIL_IMAP_HOST="")
    def test_not_configured_does_nothing(self):
        with mock.patch.object(mailwatch.Mailbox, "open") as open_:
            self.assertEqual(mailwatch.check(self.now), [])
        open_.assert_not_called()

    def test_prune_archive(self):
        self.run_check()
        when = self.now + timedelta(minutes=1)
        self.box.add(11, make_mail("info@mihon-club.example", "近況", when, "<p@x>"), when)
        self.run_check()
        m = ClubMail.objects.get()
        path = Path(self.tmp.name) / "mail-archive" / m.archive_name
        later = self.now + timedelta(days=400)
        with override_settings(MAIL_ARCHIVE_DAYS=365):
            old = (later - timedelta(days=366)).timestamp()
            import os
            os.utime(path, (old, old))
            self.assertEqual(mailwatch.prune_archive(later), 1)
        self.assertFalse(path.exists())
        m.refresh_from_db()
        self.assertEqual(m.archive_name, "")                               # 一覧の記録は残す
        self.assertEqual(ClubMail.objects.count(), 1)

    def test_archive_is_not_in_backup_zip(self):
        import io
        import zipfile
        from core.backup_io import export_zip
        self.run_check()
        when = self.now + timedelta(minutes=1)
        self.box.add(11, make_mail("info@mihon-club.example", "近況", when, "<b@x>"), when)
        self.run_check()
        with override_settings(MEDIA_ROOT=Path(self.tmp.name) / "uploads"):
            names = zipfile.ZipFile(io.BytesIO(export_zip())).namelist()
        self.assertFalse(any(".eml" in n or "mail-archive" in n for n in names), names)
        self.assertIn('"horses.clubmail"', zipfile.ZipFile(io.BytesIO(export_zip())).read("data.json").decode())   # 一覧の記録は入る

    def test_failure_does_not_stop_the_scheduler(self):
        with mock.patch.object(mailwatch, "check", side_effect=OSError("つながらない")):
            self.assertEqual(mailwatch.check_and_notify(self.now), [])


class ImapAdapterTests(TestCase):
    """imaplib の応答の読み方。読み取り専用で開き、BODY.PEEK で取ること"""

    def conn(self):
        c = mock.Mock()
        c.select.return_value = ("OK", [b"3"])
        c.response.return_value = ("UIDVALIDITY", [b"777"])
        def uid(cmd, *args):
            if cmd == "search":
                return "OK", [b"5 7 9"]
            if "HEADER.FIELDS" in args[1]:
                return "OK", [(b'1 (UID 9 INTERNALDATE "29-Oct-2026 18:03:00 +0900" BODY[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)] {20}',
                               b"Subject: test\r\n\r\n"), b")"]
            return "OK", [(b"1 (UID 9 BODY[] {5}", b"hello"), b")"]
        c.uid.side_effect = uid
        return c

    @override_settings(**IMAP)
    def test_open_is_readonly_and_fetch_uses_peek(self):
        conn = self.conn()
        with mock.patch("imaplib.IMAP4_SSL", return_value=conn) as ssl_cls:
            box = mailwatch.Mailbox.open()
        import ssl
        context = ssl_cls.call_args.kwargs["ssl_context"]
        self.assertEqual((context.verify_mode, context.check_hostname), (ssl.CERT_REQUIRED, True))   # 証明書を検証する
        conn.select.assert_called_once_with("INBOX", readonly=True)
        self.assertEqual(box.uidvalidity(), 777)
        self.assertEqual(box.uids(after=7), [9])                            # 「8:*」で返った古い番号は除く
        received, headers = box.headers(9)
        self.assertEqual(received, datetime(2026, 10, 29, 18, 3, tzinfo=JST))
        self.assertEqual(box.raw(9), b"hello")
        for call in conn.uid.call_args_list:
            if call.args[0] == "fetch":
                self.assertIn("BODY.PEEK", call.args[2])                    # 既読にしない
        self.assertFalse(any(c.args and c.args[0] in ("store", "copy", "move", "expunge") for c in conn.uid.call_args_list))
        conn.store.assert_not_called()
        conn.expunge.assert_not_called()


class ClubSettingTests(TestCase):
    def test_sender_and_subject_rules(self):
        club = Club(mail_senders="A@Example.com, b@example.com\n@news.example.com", mail_subject_include="", mail_subject_exclude="追加募集")
        self.assertTrue(club.mail_from_me("a@example.com"))
        self.assertTrue(club.mail_from_me("x@news.example.com"))
        self.assertFalse(club.mail_from_me("x@example.com"))
        self.assertTrue(club.mail_subject_ok("近況"))
        self.assertFalse(club.mail_subject_ok("【追加募集】"))


class PageTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))

    def test_list_and_more_link(self):
        club = Club.objects.create(name="見本ホースクラブ")
        ClubMail.objects.create(message_id="<a@x>", club=club, sender="info@mihon-club.example", subject="近況のお知らせ",
                                received_at=datetime(2026, 10, 29, 18, 3, tzinfo=JST))
        page = self.client.get(reverse("mail_list")).content.decode()
        self.assertIn("近況のお知らせ", page)
        self.assertIn("2026/10/29 18:03", page)
        self.assertIn("見本ホースクラブ", page)
        self.assertIn("メールの見張りは動いていません", page)
        self.assertIn(reverse("mail_list"), self.client.get(reverse("more")).content.decode())

    def test_club_form_has_mail_fields(self):
        page = self.client.get(reverse("club_create")).content.decode()
        for name in ("mail_senders", "mail_subject_include", "mail_subject_exclude"):
            self.assertIn(f'name="{name}"', page)

    @override_settings(MAIL_IMAP_HOST="")
    def test_command_without_settings(self):
        with self.assertRaises(CommandError):
            call_command("check_mail")
