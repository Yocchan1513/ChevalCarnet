"""見込み(検査・復帰・目標)と、1日に決まらない時期。馬名・近況は架空。"""
from datetime import date, timedelta

from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from horses import attention, reminders
from horses.models import Event, Horse, Report
from horses.periods import parse_period

from .test_phase3 import Base, aware


class PeriodTests(SimpleTestCase):
    def test_end_of_period(self):
        base = date(2026, 12, 23)
        for text, expected in [
            ("2027年1月ごろ", ("2027年1月ごろ", date(2027, 1, 31))),
            ("2027年2月上旬", ("2027年2月上旬", date(2027, 2, 10))),
            ("２月中旬頃", ("2027年2月中旬頃", date(2027, 2, 20))),
            ("2月下旬", ("2027年2月下旬", date(2027, 2, 28))),
            ("2028年2月末", ("2028年2月末", date(2028, 2, 29))),
            ("12月下旬", ("2026年12月下旬", date(2026, 12, 31))),
            ("12月中旬", ("2027年12月中旬", date(2027, 12, 20))),      # もう過ぎた時期は翌年
        ]:
            self.assertEqual(parse_period(text, base), expected, text)
        for text in ("", "春ごろ", "13月ごろ", "0月", "0000年1月", "1月12日", "3か月後"):
            self.assertIsNone(parse_period(text, base), text)


class OutlookTests(Base):
    def setUp(self):
        super().setUp()
        self.report = Report.objects.create(horse=self.horse, date=date(2026, 11, 20), kind="月報", body="見本の近況です。1月に再検査の予定です。")

    def outlook(self, **kwargs):
        return Event.objects.create(**{"kind": "検査", "title": "再検査", "when_text": "2027年1月ごろ", "date": date(2027, 1, 31),
                                       "horse": self.horse, **kwargs})

    def add(self, query="", **data):
        return self.client.post(reverse("event_create") + query, {"kind": "検査", "title": "再検査", "horse": self.horse.pk, **data})

    def test_add_from_report(self):
        url = f"{reverse('event_create')}?report={self.report.pk}"
        self.assertContains(self.client.get(reverse("horse_detail", args=[self.horse.pk])), url)
        page = self.client.get(url)
        self.assertContains(page, "見本の近況です")
        self.assertContains(page, "（選択）")
        self.assertContains(self.client.post(url, {"kind": "", "title": "x", "horse": self.horse.pk, "when_text": "1月ごろ"}), "必須")
        res = self.add(f"?report={self.report.pk}", when_text="1月ごろ")
        self.assertRedirects(res, reverse("horse_detail", args=[self.horse.pk]))
        e = Event.objects.get()
        self.assertEqual((e.when_text, e.date, e.report), ("2027年1月ごろ", date(2027, 1, 31), self.report))
        self.report.delete()
        e.refresh_from_db()
        self.assertIsNone(e.report)

    def test_other_horse_is_not_linked_to_report(self):
        other = Horse.objects.create(club=self.club, name="ホースB")
        self.add(f"?report={self.report.pk}", when_text="2027年1月ごろ", horse=other.pk)
        self.assertIsNone(Event.objects.get().report)
        self.assertEqual(self.client.get(reverse("event_create") + "?report=x").status_code, 200)

    def test_date_or_period_is_required(self):
        self.assertContains(self.add(), "日付か時期のどちらか")
        self.assertContains(self.add(when_text="春ごろ"), "日付を決められません")
        self.assertEqual(Event.objects.count(), 0)
        self.add(when_text="春ごろ", date="2027-04-30")
        self.assertEqual(Event.objects.get().when_label, "春ごろ(2027/04/30まで)")

    def test_editing_period_does_not_keep_old_date(self):
        e = self.outlook()
        url = reverse("event_update", args=[e.pk])
        data = {"kind": "検査", "title": "再検査", "horse": self.horse.pk, "date": "2027-01-31"}
        self.client.post(url, {**data, "when_text": "2027年2月上旬"})
        e.refresh_from_db()
        self.assertEqual(e.date, date(2027, 2, 10))
        data["date"] = "2027-02-10"
        self.assertContains(self.client.post(url, {**data, "when_text": ""}), "決まった日付に直してください")
        self.assertContains(self.client.post(url, {**data, "when_text": "春ごろ"}), "期間の終わりの日に直して")
        self.client.post(url, {**data, "when_text": "", "date": "2027-02-05"})
        e.refresh_from_db()
        self.assertEqual((e.when_text, e.date), ("", date(2027, 2, 5)))

    def test_period_is_not_shown_as_a_fixed_day(self):
        end = timezone.localdate() + timedelta(days=19)
        self.outlook(when_text="2099年1月ごろ", date=end)
        for url in (reverse("home"), reverse("event_list"), reverse("horse_detail", args=[self.horse.pk])):
            page = self.client.get(url)
            self.assertContains(page, "2099年1月ごろ")
            self.assertNotContains(page, "あと19日")
            self.assertNotContains(page, f"{end:%Y/%m/%d}")

    def test_horse_page_shows_next_one(self):
        today = timezone.localdate()
        self.outlook(title="過ぎた検査", when_text="", date=today - timedelta(days=5))
        self.outlook(title="次の目標", kind="目標", when_text="", date=today + timedelta(days=5))
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk]))
        self.assertContains(page, "次の目標")
        self.assertNotContains(page, "過ぎた検査")
        self.assertContains(page, "ほか1件")

    def test_attention_after_period(self):
        e = self.outlook()
        Event.objects.create(date=date(2027, 1, 1), title="ふつうの期限")
        self.assertEqual(attention.past_outlooks(date(2027, 1, 31)), [])
        self.assertEqual(attention.past_outlooks(date(2027, 2, 1)), [e])
        Event.objects.filter(pk=e.pk).update(date=timezone.localdate() - timedelta(days=1))
        self.assertContains(self.client.get(reverse("attention_list")), "見込みの時期を過ぎました")
        for _ in range(2):          # 2回押しても未完了に戻らない
            self.client.post(reverse("event_done", args=[e.pk]), {"done": "1"})
        e.refresh_from_db()
        self.assertTrue(e.done)
        self.assertEqual(attention.past_outlooks(), [])

    def test_attention_skips_retired_horse(self):
        self.outlook()
        self.horse.change_status("引退", date(2027, 1, 5))
        self.assertEqual(attention.past_outlooks(date(2027, 3, 1)), [])

    def test_period_is_notified_once_at_the_end(self):
        e = self.outlook()
        run = lambda *a: reminders.send_event_reminders(aware(*a, 18, 30), post=self.post, push=self.push)
        run(2027, 1, 24)
        run(2027, 1, 30)
        self.post.assert_not_called()
        run(2027, 1, 31)
        run(2027, 1, 31)
        self.assertEqual(self.post.call_count, 1)
        self.assertIn("2027年1月ごろ 再検査(ホースA)", self.post.call_args[0][1])
        self.assertNotIn("今日", self.post.call_args[0][1])
        Event.objects.filter(pk=e.pk).update(when_text="2027年2月上旬", date=date(2027, 2, 10))      # 延びたら、もう一度
        run(2027, 2, 10)
        self.assertEqual(self.post.call_count, 2)

    def test_fixed_day_outlook_uses_normal_stages(self):
        self.outlook(when_text="", date=date(2027, 1, 12))
        reminders.send_event_reminders(aware(2027, 1, 11, 18, 30), post=self.post, push=self.push)
        self.assertIn("明日", self.post.call_args[0][1])
