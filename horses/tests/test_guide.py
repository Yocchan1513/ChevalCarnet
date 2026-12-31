"""ホームの「はじめに」と、クラブの登録の画面。名前はすべて架空"""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core import health
from horses import guide
from horses.models import Club, Event, Horse, PushSubscription, Report, get_setting, set_setting


class Base(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))

    def home(self):
        return self.client.get(reverse("home"))

    def marks(self):
        g = self.home().context["guide"]
        return g and ([s.key for s in g["steps"] if s.done], [s.key for s in g["steps"] if s.current])


class GuideTests(Base):
    def test_from_empty_to_the_end(self):
        res = self.home()
        self.assertContains(res, "はじめに")
        self.assertNotContains(res, "出走予定・結果")
        self.assertNotContains(res, "マイホース")
        self.assertEqual(self.marks(), ([], ["club"]))
        res = self.client.post(reverse("club_create"), {"name": "見本ホースクラブ", "check_time": "18:30", "maintenance_mode": "fixed", "debit_lag_months": 1, "debit_day": 27,
                                                        "notify_chat": "on"})
        self.assertRedirects(res, reverse("home"))
        self.assertEqual(self.marks(), (["club"], ["horse"]))
        horse = Horse.objects.create(club=Club.objects.get(), name="ミナトノヒカリ")
        self.assertEqual(self.marks(), (["club", "horse"], ["report"]))
        self.assertContains(self.home(), "出走予定・結果")
        Report.objects.create(horse=horse, body="見本")
        self.assertEqual(self.marks(), (["club", "horse", "report"], ["notify", "backup"]))
        self.assertNotContains(self.home(), "Discord通知が未設定です")
        PushSubscription.objects.create(endpoint="https://example.com/x", p256dh="a", auth="b")
        health.record_backup(timezone.now(), True, health.NOT_SET)
        self.assertIsNone(self.marks())
        self.assertEqual(get_setting(guide.KEY), guide.CLOSED)
        Report.objects.all().delete()
        self.assertIsNone(self.marks())         # 終わったあとに消しても、また出てこない

    def test_any_order(self):
        self.home()
        set_setting("discord_webhook_url", "https://example.com/hook")
        self.assertEqual(self.marks(), (["notify"], ["club"]))

    def test_not_shown_where_it_is_already_used(self):
        club = Club.objects.create(name="見本ホースクラブ")
        self.assertIsNone(self.marks())
        club.delete()
        self.assertEqual(self.marks(), ([], ["club"]))
        self.assertRedirects(self.client.post(reverse("guide_close")), reverse("home"))
        self.assertIsNone(self.marks())

    def test_reopen(self):
        self.home()
        self.client.post(reverse("guide_close"))
        res = self.home()
        self.assertContains(res, "まだ馬が登録されていません")
        self.assertContains(self.client.get(reverse("more")), reverse("guide_open"))
        self.client.post(reverse("guide_open"))
        self.assertEqual(self.marks(), ([], ["club"]))
        self.assertEqual(self.client.get(reverse("guide_close")).status_code, 405)

    def test_reopen_when_everything_is_done(self):
        Report.objects.create(horse=Horse.objects.create(club=Club.objects.create(name="見本"), name="ミナトノヒカリ"), body="見本")
        set_setting("discord_webhook_url", "https://example.com/hook")
        health.record_backup(timezone.now(), True, health.NOT_SET)
        self.assertContains(self.client.post(reverse("guide_open"), follow=True), "すべて終わっています")

    def test_warns_when_the_scheduler_is_stopped(self):
        self.home()
        Report.objects.create(horse=Horse.objects.create(club=Club.objects.create(name="見本"), name="ミナトノヒカリ"), body="見本")
        self.assertContains(self.home(), "定期処理が動いていない")
        health.record_tick(timezone.now())
        self.assertContains(self.home(), "毎日 03:00 に自動で取ります")

    def test_events_are_shown_even_without_horses(self):
        self.home()
        Event.objects.create(title="見本の期限", date=timezone.localdate())
        self.assertContains(self.home(), "見本の期限")


class EmptyPageTests(Base):
    def test_empty_pages_have_somewhere_to_go(self):
        for scope in ("club", "horse"):
            res = self.client.get(reverse("summary"), {"scope": scope})
            self.assertContains(res, reverse("invoice_new"))
            self.assertContains(res, reverse("import_start"))
        self.assertContains(self.client.get(reverse("report_batch")), reverse("horse_create"))


class ClubFormTests(Base):
    DATA = {"name": "見本ホースクラブ", "check_time": "18:30", "maintenance_mode": "fixed", "debit_lag_months": 1, "debit_day": 27, "notify_chat": "on", "notify_push": "on"}

    def opened(self, res):
        return [g["label"] for g in res.context["form"].fold_groups() if g["open"]]

    def test_every_field_is_on_the_page_once(self):
        res = self.client.get(reverse("club_create"))
        form = res.context["form"]
        names = [f.name for f in form.main_fields()] + [f.name for g in form.fold_groups() for f in g["fields"]]
        self.assertEqual(sorted(names), sorted(form.fields))
        self.assertEqual(len(form.main_fields()), 8)
        self.assertEqual(self.opened(res), [])

    def test_used_folds_are_open_and_values_are_kept(self):
        club = Club.objects.create(name="見本ホースクラブ", mail_senders="@example.com", notify_push=False, memo="見本")
        url = reverse("club_update", args=[club.pk])
        res = self.client.get(url)
        self.assertEqual(self.opened(res), ["通知の切り替え", "メールの見張り", "メモ"])
        form = res.context["form"]
        data = {name: form[name].value() for name in form.fields if form[name].value() not in (None, False)}
        self.assertRedirects(self.client.post(url, data), reverse("club_list"))
        before = {f.name: getattr(club, f.name) for f in Club._meta.fields}
        club = Club.objects.get()
        self.assertEqual({f.name: getattr(club, f.name) for f in Club._meta.fields}, before)

    def test_fold_with_an_error_is_open(self):
        res = self.client.post(reverse("club_create"), {**self.DATA, "invoice_mail_subject": "ご請求のご案内"})
        self.assertEqual(self.opened(res), ["メールの見張り"])
        self.assertContains(res, "を1つずつ入れてください")
