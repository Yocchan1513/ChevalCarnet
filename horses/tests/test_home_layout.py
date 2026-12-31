"""ホームの折りたたみ・確認日のピル・馬の一覧の見せ方(カード/表)と最新の馬体重"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from horses.models import Club, ClubCheck, Horse, HorseWeight, Report
from horses.views import _latest_weights


class HomeLayoutTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("h", password="pw-12345-xyz"))
        self.today = timezone.localdate()
        self.club = Club.objects.create(name="見本ホースクラブ", check_weekdays=str(self.today.weekday()))
        self.horse = Horse.objects.create(club=self.club, name="ミナトノヒカリ", sex="牡", status="出走済み")

    def weight(self, days_ago, kg, source=HorseWeight.MANUAL, horse=None):
        return HorseWeight.objects.create(horse=horse or self.horse, date=self.today - timedelta(days=days_ago), kg=kg, source=source)

    def flagged(self, days_ago, kg):
        day = self.today - timedelta(days=days_ago)
        report = Report.objects.create(horse=self.horse, date=day, body=f"目標の馬体重は{kg}kgです", checked=True)
        return HorseWeight.objects.create(horse=self.horse, date=day, kg=kg, source=HorseWeight.REPORT, report=report)

    def page(self, name="home", **query):
        return self.client.get(reverse(name), query).content.decode()

    def latest(self):
        return _latest_weights([self.horse])[self.horse.pk]

    def test_cards_by_default_and_the_choice_is_remembered(self):
        page = self.page()
        self.assertIn('class="horse-card status-racing"', page)
        self.assertNotIn('class="horses"', page)
        self.assertIn('class="horses"', self.page(view="table"))
        for name in ("home", "horse_list"):                 # 選んだ方を、ホームと「馬」の両方でおぼえる
            self.assertIn('class="horses"', self.page(name))
        self.assertIn('class="horses"', self.page(view="x"))        # 知らない値は無視する
        self.assertIn('class="horse-cards"', self.page("horse_list", view="cards"))

    def test_view_links_keep_tab_and_sort(self):
        page = self.page(tab="all", sort="status")
        self.assertIn('?view=table&amp;tab=all&amp;sort=status"', page)

    def test_change_is_from_the_previous_record(self):
        self.weight(20, 480)
        self.weight(5, 476)
        self.assertEqual((self.latest().kg, self.latest().change_text), (476, "−4"))
        for view in ("cards", "table"):
            page = self.page(view=view)
            self.assertIn("476kg", page)
            self.assertIn(">−4</span>", page)

    def test_race_day_weight_is_compared_with_race_day_only(self):
        self.weight(40, 470, HorseWeight.RACE)
        self.weight(20, 490)
        self.weight(3, 474, HorseWeight.RACE)
        self.assertEqual(self.latest().change_text, "+4")
        self.assertIn("レース当日", self.page())

    def test_first_record_has_no_change(self):
        self.weight(3, 474)
        self.assertEqual(self.latest().change_text, "")

    def test_unconfirmed_value_has_no_change_and_is_not_compared_with(self):
        self.weight(30, 480)
        self.flagged(10, 500)
        self.assertIsNone(self.latest().change)
        self.assertIn("要確認</span>", self.page())
        self.weight(1, 482)
        self.assertEqual(self.latest().change_text, "+2")

    def test_attention_is_closed_and_stays_open_after_a_button(self):
        self.flagged(3, 500)
        page = self.page(tab="all")
        self.assertIn('<details class="attention">', page)
        self.assertIn('<span class="badge plain">馬体重 1</span>', page)
        self.assertIn('name="next" value="/?tab=all&amp;open=1"', page)
        self.assertIn('<details class="attention" open>', self.page(open="1"))

    def test_club_pill_shows_done_or_not(self):
        self.assertIn("今日の分が未確認", self.page())
        ClubCheck.objects.create(club=self.club, check_date=self.today)
        page = self.page()
        self.assertIn('<span class="badge done">確認済み</span>', page)
        self.assertNotIn("今日の分が未確認", page)

    def test_query_count_does_not_grow_with_horses(self):
        def count():
            with CaptureQueriesContext(connection) as c:
                self.page("horse_list")
            return len(c)
        self.page("horse_list")
        before = count()
        for i in range(5):
            self.weight(1, 470, horse=Horse.objects.create(club=self.club, name=f"見本{i}", sex="牝"))
        self.assertEqual(count(), before)
