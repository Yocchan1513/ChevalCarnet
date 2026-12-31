"""クラブ全体のお知らせ(予定・お知らせ)。クラブ名・文面は架空。"""
import tempfile
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from horses import attention, mailwatch, reminders
from horses.models import ClubMail, Event

from .test_phase3 import Base, aware


class NoticeTests(Base):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()

    def day(self, n):
        return self.today + timedelta(days=n)

    def notice(self, start, end=None, **kwargs):
        return Event.objects.create(**{"kind": "休業", "title": "見本の休業", "club": self.club, "date": self.day(start),
                                       "end_date": None if end is None else self.day(end), **kwargs})

    def on_home(self, *args, **kwargs):
        e = self.notice(*args, **kwargs)
        found = any(row["event"] == e for row in self.client.get(reverse("home")).context["events"])
        e.delete()
        return found

    def test_home_shows_only_near_running_or_pinned(self):
        self.assertTrue(self.on_home(14, 20))
        self.assertFalse(self.on_home(15, 20))
        self.assertTrue(self.on_home(-3, 0))        # 終わりの日まで
        self.assertFalse(self.on_home(-3, -1))
        self.assertTrue(self.on_home(0))
        self.assertFalse(self.on_home(-1))
        self.assertTrue(self.on_home(-30, pinned=True))
        self.assertFalse(self.on_home(0, 1, done=True))

    def test_home_and_list_text(self):
        self.notice(-1, 2, memo="見本のメモ")
        page = self.client.get(reverse("home"))
        for text in ("予定・お知らせ", "見本の休業", "期間中", "見本のメモ"):
            self.assertContains(page, text)
        self.notice(-9, -5, title="前の休業")
        page = self.client.get(reverse("event_list"))
        self.assertEqual([r["event"].title for r in page.context["upcoming"]], ["見本の休業"])
        self.assertEqual([e.title for e in page.context["past"]], ["前の休業"])

    def test_list_groups(self):
        self.notice(1)
        Event.objects.create(title="ふつうの期限", date=self.day(1))
        titles = lambda g: [r["event"].title for r in self.client.get(reverse("event_list"), {"group": g}).context["upcoming"]]
        self.assertEqual(titles("notice"), ["見本の休業"])
        self.assertEqual(titles("plan"), ["ふつうの期限"])
        self.assertEqual(len(titles("x")), 2)

    def test_closed_badge(self):
        self.club.check_weekdays = str(self.today.weekday())
        self.club.save()
        self.notice(1, 3)
        self.assertNotContains(self.client.get(reverse("home")), "休業中")
        Event.objects.update(date=self.today)
        self.assertContains(self.client.get(reverse("home")), "休業中")

    def test_form_rules(self):
        def post(**data):
            return self.client.post(reverse("event_create"), {"kind": "休業", "title": "x", "date": "2027-01-05", **data})
        self.assertContains(post(horse=self.horse.pk), "馬を選べません")
        self.assertContains(post(end_date="2027-01-04"), "始まりの日より前")
        self.assertContains(post(kind="期限", end_date="2027-01-06"), "終わりの日は")
        self.assertContains(post(when_text="1月ごろ"), "始まりの日と終わりの日で")
        self.assertEqual(Event.objects.count(), 0)
        post(kind="期限", pinned="on")
        self.assertFalse(Event.objects.get().pinned)
        post(club=self.club.pk, end_date="2027-01-08", pinned="on")
        e = Event.objects.get(kind="休業")
        self.assertEqual((e.club, e.pinned, e.when_label), (self.club, True, "2027/01/05 (火) 〜 2027/01/08 (金)"))

    def test_not_an_outlook(self):
        self.notice(-9, -5)
        self.assertEqual(attention.past_outlooks(), [])

    def test_only_recruit_is_notified_for_its_deadline(self):
        now = aware(2027, 1, 10, 18, 30)
        d = now.date()
        self.notice(0, date=d, end_date=d)
        e = self.notice(0, kind="募集", title="見本の募集", date=d - timedelta(days=5), end_date=d + timedelta(days=1))
        reminders.send_event_reminders(now, post=self.post, push=self.push)
        self.assertEqual(self.post.call_count, 1)
        self.assertIn(f"見本の募集({self.club.name}) {e.end_date:%Y/%m/%d}", self.post.call_args[0][1])

    def mail(self, message=None):
        record = ClubMail.objects.create(message_id="<n@example.com>", club=self.club, sender="info@example.com",
                                         subject="見本のお知らせ", received_at=timezone.now())
        if message:
            record.archive_name = "a/m.eml"
            record.save()
            path = Path(self.dir.name) / record.archive_name
            path.parent.mkdir()
            path.write_bytes(message.as_bytes())
        return record

    def test_register_from_mail(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        msg = EmailMessage()
        msg.set_content("見本の本文です。\n\n\n\n休みは<架空>です。" + "あ" * 5000)
        with override_settings(MAIL_ARCHIVE_DIR=Path(self.dir.name)):
            record = self.mail(msg)
            url = f"{reverse('event_create')}?mail={record.pk}"
            self.assertContains(self.client.get(reverse("mail_list")), "お知らせにする")
            initial = self.client.get(url).context["form"].initial
            self.assertEqual((initial["kind"], initial["club"], initial["title"]), ("お知らせ", self.club.pk, "見本のお知らせ"))
            self.assertTrue(initial["memo"].startswith("見本の本文です。\n\n休みは<架空>です。"))
            self.assertEqual(len(initial["memo"]), mailwatch.BODY_LIMIT)
            data = {"kind": "休業", "title": "休み", "club": self.club.pk, "date": str(self.today)}
            self.client.post(url, data)
            e = Event.objects.get()
            self.assertEqual(e.mail, record)
            self.assertRedirects(self.client.get(url), reverse("event_update", args=[e.pk]))      # 1通から2件作らない
            self.assertContains(self.client.get(reverse("mail_list")), "お知らせを開く")
            record.delete()
            e.refresh_from_db()
            self.assertIsNone(e.mail)

    def test_mail_body_html_missing_and_outside(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        msg = EmailMessage()
        msg.set_content("<style>p{}</style><p>一行目</p><p>二行目<script>x()</script></p>", subtype="html")
        with override_settings(MAIL_ARCHIVE_DIR=Path(self.dir.name) / "in"):
            record = ClubMail(archive_name="")
            self.assertEqual(mailwatch.body_text(record), "")
            (Path(self.dir.name) / "in").mkdir()
            (Path(self.dir.name) / "in" / "m.eml").write_bytes(msg.as_bytes())
            (Path(self.dir.name) / "out.eml").write_bytes(msg.as_bytes())
            self.assertEqual(mailwatch.body_text(ClubMail(archive_name="m.eml")), "一行目\n二行目")
            self.assertEqual(mailwatch.body_text(ClubMail(archive_name="../out.eml")), "")
            self.assertEqual(mailwatch.body_text(ClubMail(archive_name="gone.eml")), "")
