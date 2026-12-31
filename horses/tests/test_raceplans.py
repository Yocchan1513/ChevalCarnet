"""出走予定の候補(近況から)と、Home の出走予定・結果。文・競馬場の組み合わせ・騎手・馬名はすべて架空"""
import io
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from horses import attention, raceplans
from horses.models import Club, Horse, Race, RaceCandidate, Report, TrainingTime

# 文の形(日だけの日付・競馬場の後ろに条件)。抽選の文が続く
PLAN_TEXT = ("デビュー戦は、12日中山、混合、2歳未勝利・ダート1200mに見本騎手で登録を行う予定ですが、"
            "フルゲートを超える想定で、抽選となる見込みで、除外の可能性があります。")
# 月と曜日つき・レース番号・斤量・頭数(次の文)
FIXED_TEXT = "10月17日(土)東京6R・未勝利(芝1600m)戦への出走が決まりました(見本騎手55kg)。14頭立ての予定です。"


class FindTests(TestCase):
    def test_sentence_with_day_only_and_lottery(self):
        found = raceplans.find_plans(PLAN_TEXT, date(2026, 10, 7))
        self.assertEqual(len(found), 1)
        p = found[0]
        self.assertEqual((p["date"], p["venue"], p["race_name"], p["surface"], p["distance"], p["jockey"], p["lottery"]),
                         (date(2026, 10, 12), "中山", "混合 2歳未勝利", "ダート", 1200, "見本", True))

    def test_day_before_report_date_is_next_month(self):
        self.assertEqual(raceplans.find_plans(PLAN_TEXT, date(2026, 10, 20))[0]["date"], date(2026, 11, 12))

    def test_month_weekday_number_weight_field_size(self):
        p = raceplans.find_plans(FIXED_TEXT, date(2026, 10, 15))[0]
        self.assertEqual((p["date"], p["venue"], p["race_name"], p["surface"], p["distance"], p["jockey"], p["carried_weight"], p["field_size"], p["lottery"]),
                         (date(2026, 10, 17), "東京", "6R 未勝利", "芝", 1600, "見本", "55", 14, False))

    def test_other_shapes(self):
        cases = [("次は17日(土)東京芝・1600m戦を予定しています。鞍上は見本騎手に決まりました。", "", "見本"),   # 騎手は次の文
                 ("10月17日(土)の東京・芝1600m戦を視野に、調整を進めます。", "", ""),
                 ("10月17日(土)東京芝1600mの一戦を目標に乗り込んでいます。", "", "")]
        for text, name, jockey in cases:
            with self.subTest(text=text):
                p = raceplans.find_plans(text, date(2026, 10, 9))[0]
                self.assertEqual((p["date"], p["venue"], p["race_name"], p["surface"], p["distance"], p["jockey"]),
                                 (date(2026, 10, 17), "東京", name, "芝", 1600, jockey))

    def test_same_plan_twice_in_a_report_fills_jockey(self):
        text = "17日(土)東京・芝1600m戦は登録が多めの見込みです。10月17日(土)の東京・芝1600m戦には見本騎手が騎乗する予定です。"
        found = raceplans.find_plans(text, date(2026, 10, 14))
        self.assertEqual([(p["date"], p["jockey"]) for p in found], [(date(2026, 10, 17), "見本")])

    def test_not_plans(self):
        for text in ("17日(土)東京・芝1600mの未勝利戦は予定どおり出走しました。",       # 終わったレース
                     "12日中山、2歳未勝利・ダート1200mでした。",                     # 予定の言葉が無い
                     "新潟開催最終週か中山開幕週のダート1800m戦を検討しています。",   # 日付が無い
                     "坂路で15-15を乗っています。"):
            self.assertEqual(raceplans.find_plans(text, date(2026, 10, 7)), [], text)
        self.assertEqual(raceplans.find_plans("10月1日中山、2歳未勝利・ダート1200mに出走予定でした。", date(2026, 10, 7)), [])   # 近況より前の日

    def test_change_words(self):
        self.assertTrue(raceplans.find_change("脚元に疲れが見られるため、今週のレースは回避します。"))
        self.assertTrue(raceplans.find_change("抽選で除外となりました。"))
        self.assertEqual(raceplans.find_change(PLAN_TEXT), "")       # 「除外の可能性」「除外の権利」は変更ではない
        self.assertEqual(raceplans.find_change("除外の権利持ち1頭を含む想定です。"), "")


class CandidateTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.horse = Horse.objects.create(club=Club.objects.create(name="見本ホースクラブ"), name="ソラノカナタ")

    def report(self, body, day=date(2026, 10, 7)):
        data = {"horse": self.horse.pk, "date": day.isoformat(), "kind": "週報", "location": "", "body": body, "note": "", "checked": "on"}
        self.assertEqual(self.client.post(reverse("report_create"), data).status_code, 302)
        return Report.objects.latest("id")

    def test_candidate_registered_from_attention(self):
        self.report(PLAN_TEXT)
        cand = RaceCandidate.objects.get()
        items = [a for a in attention.items() if a["kind"] == "出走"]
        self.assertEqual(items[0]["title"], "ソラノカナタ 2026/10/12 (月) 中山 混合 2歳未勝利 ダ1200 見本騎手")
        self.assertIn("抽選・除外の可能性あり", items[0]["detail"])
        page = self.client.get(items[0]["url"]).content.decode()
        self.assertIn("抽選・除外の可能性が書かれています", page)
        form = self.client.get(items[0]["url"]).context["form"]
        self.assertEqual((form.initial["venue"], form.initial["distance"], form.initial["kind"]), ("中山", 1200, Race.PLAN))
        data = {"horse": self.horse.pk, "kind": "plan", "circuit": "jra", "date": "2026-10-12", "race_name": "混合 2歳未勝利", "venue": "中山",
                "plan_status": "予定", "outcome": "完走", "distance": 1200, "surface": "ダート", "jockey": "見本", "memo": form.initial["memo"]}
        self.client.post(items[0]["url"], data)
        race = Race.objects.get()
        cand.refresh_from_db()
        self.assertEqual((cand.status, cand.race), (RaceCandidate.DONE, race))
        self.assertEqual(race.memo, "抽選・除外の可能性あり(近況から)")
        self.assertEqual(attention.race_candidates(), [])
        # 同じ予定が次の近況に書かれても、登録済みなので候補にしない
        self.report(PLAN_TEXT, day=date(2026, 10, 9))
        self.assertEqual(RaceCandidate.objects.filter(status=RaceCandidate.NEW).count(), 0)

    def test_repeated_plan_in_later_reports_is_one_candidate(self):
        self.report("12日中山、2歳未勝利・ダート1200mがデビュー戦の候補です。", day=date(2026, 9, 30))
        self.report(PLAN_TEXT, day=date(2026, 10, 7))
        cand = RaceCandidate.objects.get()
        self.assertEqual((cand.date, cand.jockey, cand.lottery, cand.report.date), (date(2026, 10, 12), "見本", True, date(2026, 10, 7)))

    def test_ignore(self):
        self.report(PLAN_TEXT)
        cand = RaceCandidate.objects.get()
        self.client.post(reverse("race_candidate_ignore", args=[cand.pk]))
        self.assertEqual(attention.race_candidates(), [])

    def test_existing_plan_same_or_different(self):
        Race.objects.create(horse=self.horse, kind=Race.PLAN, date=date(2026, 10, 12), venue="中山", distance=1200, surface="ダート")
        self.report(PLAN_TEXT)
        self.assertFalse(RaceCandidate.objects.exists())                       # 同じ予定
        Race.objects.all().update(venue="京都")
        self.report(PLAN_TEXT, day=date(2026, 10, 8))
        cand = RaceCandidate.objects.get()
        self.assertEqual(cand.race, Race.objects.get())                         # 予定と違います
        self.assertIn("登録済みの同じ日の予定と中身が違います", attention.items()[0]["detail"])

    def test_change_candidate_sets_status(self):
        plan = Race.objects.create(horse=self.horse, kind=Race.PLAN, date=date(2026, 10, 12), venue="中山")
        self.report("脚元に疲れが見られるため、今週のレースは回避します。", day=date(2026, 10, 8))
        cand = RaceCandidate.objects.get(kind=RaceCandidate.CHANGE)
        self.assertEqual(cand.race, plan)
        item = [a for a in attention.items() if a["kind"] == "出走"][0]
        self.assertEqual(item["title"], "ソラノカナタ 2026/10/12 中山 の予定が変わったかもしれません")
        self.assertEqual([x["label"] for x in item["actions"]], ["回避にする", "除外にする", "無視"])
        self.client.post(reverse("race_candidate_status", args=[cand.pk]), {"status": "回避"})
        plan.refresh_from_db()
        self.assertEqual(plan.plan_status, "回避")
        self.assertEqual(attention.race_candidates(), [])
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk]) + "?tab=races").content.decode()
        self.assertIn("回避", page)                                             # 馬の画面には残る

    def test_past_plan_with_result_on_the_same_day_is_not_a_candidate(self):
        Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 10, 12), venue="中山", finish=4)
        report = self.report(PLAN_TEXT)
        self.assertFalse(RaceCandidate.objects.exists())
        self.assertEqual(raceplans.decide(report, raceplans.find_plans(report.body, report.date)[0])[:2], ("skip", "同じ日にレースの結果がある"))
        out = io.StringIO()
        call_command("scan_reports", "--dry-run", stdout=out)         # --dry-run も、作らないと出す
        self.assertIn("→ 作らない(同じ日にレースの結果がある)", out.getvalue())
        self.assertIn("予定の候補 0件", out.getvalue())

    def test_dry_run_matches_what_is_made(self):
        self.report("12日中山、2歳未勝利・ダート1200mがデビュー戦の候補です。", day=date(2026, 9, 30))
        self.report(PLAN_TEXT, day=date(2026, 10, 7))
        RaceCandidate.objects.all().delete()
        out = io.StringIO()
        call_command("scan_reports", "--dry-run", stdout=out)
        self.assertIn("→ 候補を作る", out.getvalue())
        self.assertIn("→ 上の候補にまとめる", out.getvalue())
        self.assertIn("予定の候補 1件", out.getvalue())
        call_command("scan_reports", stdout=io.StringIO())
        self.assertEqual(RaceCandidate.objects.count(), 1)

    def test_no_change_candidate_without_future_plan(self):
        self.report("脚元に疲れが見られるため、今週のレースは回避します。")
        self.assertFalse(RaceCandidate.objects.exists())


class HomeAndResultTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.horse = Horse.objects.create(club=Club.objects.create(name="見本ホースクラブ"), name="ハルカゼレイナ")
        self.today = timezone.localdate()

    def race(self, days, kind=Race.PLAN, **kw):
        return Race.objects.create(horse=self.horse, kind=kind, date=self.today + timedelta(days=days), **kw)

    def test_home_shows_this_and_next_week_plans_and_recent_results(self):
        next_sunday = 6 - self.today.weekday() + 7
        self.race(0, race_name="今日の予定", venue="東京", distance=1600, surface="芝", jockey="見本")
        self.race(next_sunday, race_name="来週の日曜の予定")
        self.race(next_sunday + 1, race_name="再来週の予定")
        self.race(2, race_name="回避した予定", plan_status="回避")
        self.race(-3, Race.RESULT, race_name="3日前の結果", finish=2, field_size=12, popularity=1, time_seconds=Decimal("94.5"))
        self.race(-4, Race.RESULT, race_name="4日前の結果", finish=5)
        page = self.client.get(reverse("home")).content.decode()
        for text in ("今日の予定", "来週の日曜の予定", "芝1600m", "3日前の結果", "1:34.5", "/12頭"):
            self.assertIn(text, page)
        for text in ("再来週の予定", "回避した予定", "4日前の結果"):
            self.assertNotIn(text, page)

    def test_past_plan_asks_for_result_and_result_marks_it_run(self):
        plan = self.race(-2, race_name="未勝利", venue="福島", distance=1800, surface="ダート", jockey="見本")
        item = [a for a in attention.items() if a["kind"] == "出走"][0]
        self.assertIn("の結果を入れてください", item["title"])
        form = self.client.get(item["url"]).context["form"]
        self.assertEqual((form.initial["kind"], form.initial["venue"], form.initial["distance"]), (Race.RESULT, "福島", 1800))
        data = {"horse": self.horse.pk, "kind": "result", "circuit": "jra", "date": plan.date.isoformat(), "race_name": "未勝利", "venue": "福島",
                "plan_status": "予定", "outcome": "完走", "finish": 3}
        self.client.post(item["url"], data)
        plan.refresh_from_db()
        self.assertEqual(plan.plan_status, "出走")
        self.assertEqual(attention.plans_without_result(), [])

    def test_result_on_same_day_marks_plan_run(self):
        plan = self.race(-1)
        self.race(-1, Race.RESULT, finish=1)
        plan.refresh_from_db()
        self.assertEqual(plan.plan_status, "出走")


@override_settings(DJANGO_DEBUG=True)
class SampleAndCommandTests(TestCase):
    def test_sample_data_and_scan_command(self):
        with tempfile.TemporaryDirectory() as d, override_settings(MEDIA_ROOT=Path(d)):
            call_command("sample_data", stdout=io.StringIO())
        self.assertTrue(TrainingTime.objects.filter(source=TrainingTime.REPORT).exists())
        self.assertTrue(RaceCandidate.objects.filter(kind=RaceCandidate.PLAN, lottery=True).exists())
        self.assertTrue(RaceCandidate.objects.filter(kind=RaceCandidate.CHANGE).exists())
        before = (TrainingTime.objects.count(), RaceCandidate.objects.count())
        out = io.StringIO()
        call_command("scan_reports", "--dry-run", stdout=out)
        self.assertIn("(--dry-run: 何も登録していません)", out.getvalue())
        call_command("scan_reports", stdout=io.StringIO())                      # 何度実行しても同じ
        self.assertEqual((TrainingTime.objects.count(), RaceCandidate.objects.count()), before)
