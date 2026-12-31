"""出走の通知(前日・当日の朝・当日の夜)。馬名などは架空。"""
from datetime import date

from django.test import override_settings

from horses import reminders
from horses.models import Horse, NotificationLog, PushSubscription, Race, set_setting

from .test_phase3 import Base, aware

DAY = date(2026, 11, 14)      # 土曜


@override_settings(APP_BASE_URL="https://horse.example")
class RaceReminderTests(Base):
    def setUp(self):
        super().setUp()
        self.race = self.plan(self.horse)

    def plan(self, horse, **kwargs):
        return Race.objects.create(**{"horse": horse, "kind": Race.PLAN, "date": DAY, "venue": "京都", "race_name": "2歳未勝利",
                                      "surface": "芝", "distance": 1600, "jockey": "見本", **kwargs})

    def run_at(self, *args):
        reminders.send_race_reminders(aware(2026, 11, *args), post=self.post, push=self.push)

    def message(self):
        return self.post.call_args[0][1]

    def test_three_stages_once_each(self):
        self.run_at(13, 18, 29)
        self.post.assert_not_called()
        self.run_at(13, 18, 30)
        self.run_at(13, 18, 45)
        self.assertEqual(self.post.call_count, 1)
        self.assertIn("明日の出走** 2026/11/14 (土)", self.message())
        self.assertIn("ホースA 京都 2歳未勝利 芝1600m 見本騎手", self.message())
        self.run_at(14, 7, 59)
        self.assertEqual(self.post.call_count, 1)
        self.run_at(14, 8, 0)
        self.run_at(14, 9, 0)
        self.assertEqual(self.post.call_count, 2)
        self.assertIn("今日の出走", self.message())
        self.run_at(14, 18, 30)
        self.run_at(14, 19, 0)
        self.assertEqual(self.post.call_count, 3)
        self.assertIn(f"https://horse.example/races/new/?from_plan={self.race.pk}", self.message())
        self.run_at(15, 18, 30)
        self.assertEqual(self.post.call_count, 3)

    def test_morning_is_not_sent_late(self):
        self.run_at(14, 12, 0)
        self.run_at(14, 16, 0)
        self.post.assert_not_called()

    def test_early_notify_time_does_not_ask_result_before_race(self):
        set_setting("notify_time", "07:00")
        self.run_at(14, 7, 30)
        self.run_at(14, 16, 59)
        self.post.assert_not_called()
        self.run_at(14, 17, 0)
        self.assertIn("結果が出たら", self.message())

    def test_cancelled_or_finished_is_silent(self):
        for status in ("回避", "除外", "出走"):
            Race.objects.filter(pk=self.race.pk).update(plan_status=status)
            for at in ((13, 19), (14, 8), (14, 19)):
                self.run_at(*at)
        self.post.assert_not_called()

    def test_result_entered_is_silent_even_if_plan_was_added_later(self):
        Race.objects.create(horse=self.horse, kind=Race.RESULT, date=DAY, finish=3)
        self.plan(self.horse)
        self.run_at(14, 18, 30)
        self.post.assert_not_called()

    def test_same_day_is_one_message_and_changes_do_not_resend(self):
        b = self.plan(Horse.objects.create(club=self.club, name="ホースB"))
        self.run_at(13, 18, 30)
        self.assertEqual(self.post.call_count, 1)
        self.assertIn("ホースA", self.message())
        self.assertIn("ホースB", self.message())
        Race.objects.filter(pk=b.pk).update(plan_status="回避")
        self.run_at(13, 18, 40)
        self.assertEqual(self.post.call_count, 1)        # 1頭が回避しても送り直さない
        self.plan(Horse.objects.create(club=self.club, name="ホースC"))
        self.run_at(13, 19, 0)
        self.assertEqual(self.post.call_count, 2)        # 後から足した馬だけ
        self.assertIn("ホースC", self.message())
        self.assertNotIn("ホースA", self.message())

    def test_postponed_race_is_announced_again(self):
        self.run_at(13, 18, 30)
        Race.objects.filter(pk=self.race.pk).update(date=date(2026, 11, 16))
        self.run_at(15, 18, 30)
        self.assertEqual(self.post.call_count, 2)

    def test_only_failed_channel_is_retried(self):
        PushSubscription.objects.create(endpoint="https://push.example/1", p256dh="x", auth="y")
        self.push.side_effect = OSError("down")
        self.run_at(13, 18, 30)
        self.push.side_effect = None
        self.plan(Horse.objects.create(club=self.club, name="ホースB"))
        self.run_at(13, 18, 45)
        self.assertEqual(self.post.call_count, 2)        # A(済み)は送らず、B だけ
        self.assertEqual(self.push.call_count, 3)        # A の失敗 → A のやり直し + B
        self.assertFalse(NotificationLog.objects.filter(sent_at__isnull=True).exists())

    def test_sent_from_send_all_without_base_url(self):
        with override_settings(APP_BASE_URL=""):
            reminders.send_all(aware(2026, 11, 14, 8, 0), post=self.post, push=self.push)
        self.assertIn("・ホースA", self.message())
        self.assertNotIn("](<", self.message())
