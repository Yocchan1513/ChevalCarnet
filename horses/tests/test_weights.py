"""馬体重の記録とレースの詳しい記録、推移タブ、CSV。値はすべて架空。"""
import io
import json
import tempfile
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import backup_io
from horses.forms import HorseForm, RaceForm
from horses.models import (Club, Horse, HorseStatusChange, HorseWeight, Race, Report, format_race_time, with_weight_changes, with_weight_flags,
                           with_weight_growth)
from horses.weights import find_weights, guess_weight, weight_flags


class FindWeightsTests(SimpleTestCase):
    def test_usual_ways_of_writing(self):
        for text in ("馬体重は447kgです。", "体重:447キロ", "馬体重 447㎏", "現在の馬体重は447キログラム", "馬体重447", "馬体重は447.5kg",
                     "体重は４４７ｋｇ", "現在447キロです", "馬体重は約447kgです"):
            self.assertEqual(find_weights(text), [447], text)
            self.assertEqual(guess_weight(text), 447, text)

    def test_nothing_to_find(self):
        for text in ("", None, "坂路で15-15を乗っています", "1600mを走りました", "斤量55kg", "馬体重は未計測です", "前走から+10kg",
                     "体重は100日ぶりに", "2026年の馬体重", "馬体重は1000kg"):
            self.assertEqual(find_weights(text), [], text)

    def test_two_numbers_cannot_be_decided(self):
        text = "馬体重は450kg。前回の馬体重は440kgでした。"
        self.assertEqual(find_weights(text), [450, 440])
        self.assertIsNone(guess_weight(text))
        self.assertEqual(find_weights("470kgから460kgになりました"), [470, 460])

    def test_dated_form_wins_over_other_numbers(self):
        cases = {
            "全姉は今の体重が455キロあるそうです。5月中旬の馬体重は392キロです。": 392,          # 他の馬の話の数字があっても
            "体重は510キロ前後で推移しています。18日現在の馬体重は503キロでした。": 503,        # おおよその数字は採らない
            "到着時の馬体重は470キロでしたが、9日計測の馬体重は466キロです。": 466,
            "10月1日時点の馬体重は452kg": 452,
            "■馬体重：541kg(先月比+6kg)\n■体高:160cm": 541,                                  # 行の頭の項目
        }
        for text, kg in cases.items():
            self.assertEqual(guess_weight(text), kg, text)
            self.assertEqual(weight_flags(kg, text=text), [], text)
        self.assertIsNone(guess_weight("3日現在の馬体重は470キロ。10日現在の馬体重は475キロ。"))

    def test_measurement_heading_then_weight_on_next_line(self):
        text = "※ 募集時のコメント\r\n\r\n架空の紹介文です。\r\n----------\r\n測尺（9月1日時点）\r\n体高：151.0cm、胸囲：176.0cm、管囲：20.5cm、体重：468kg"
        self.assertEqual((find_weights(text), guess_weight(text)), ([468], 468))
        self.assertEqual(weight_flags(468, text=text), [])                 # 見出しに日付があるので確かな形
        self.assertEqual(find_weights("測尺(9月1日時点)\n体高:151.0cm、胸囲:176.0cm\n\n体重:468kg"), [468])   # 次の行でなければ今までどおり
        self.assertEqual(weight_flags(468, text="測尺(9月1日時点)\n体高:151.0cm\n\n体重:468kg"), ["日付・時点の無い書き方"])

    def test_measurement_without_weight_takes_nothing(self):
        for text in ("1歳6月上旬時点測尺\n体高 152cm / 胸囲 172cm / 管囲 20.0cm",
                     "測尺(9月1日時点)\n体高:151.0cm、胸囲:176.0cm、管囲:20.5cm"):
            self.assertEqual(find_weights(text), [], text)               # cm の数字は体重の候補にも出さない

    def test_rough_or_expected_numbers_are_not_taken(self):
        for text in ("この調子なら520キロは超えてきそうです。", "体重は480キロ前後です", "460キロくらいで出走させたい", "490kgを目指して",
                     "馬体重は450キロ台です"):
            self.assertIsNone(guess_weight(text), text)
        self.assertEqual(guess_weight("乗り込みながらも488キロまで増えました"), 488)   # 「まで」は実際の体重

    def test_undated_single_number_is_taken_with_a_mark(self):
        self.assertEqual(guess_weight("馬体重は447kgです"), 447)
        self.assertEqual(weight_flags(447, text="馬体重は447kgです"), ["日付・時点の無い書き方"])
        self.assertEqual(weight_flags(447, text="順調です"), [])           # 本文に無い数字(手で入れたもの)には付けない

    def test_labelled_number_wins_and_same_number_is_one(self):
        self.assertEqual(find_weights("馬体重は450kgで、理想は470kgです"), [450])
        self.assertEqual(find_weights("馬体重は450kg。馬体重450kgを維持"), [450])
        self.assertEqual(find_weights("馬体重は前走から10kg増えて450kgです"), [450])


class Base(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.horse = Horse.objects.create(club=Club.objects.create(name="見本ホースクラブ"), name="ミナトノヒカリ", sex="牡")

    def post_report(self, url=None, **extra):
        data = {"horse": self.horse.pk, "date": "2026-10-01", "kind": "週報", "body": "順調です", "checked": "on", "new_status": ""}
        data.update(extra)
        return self.client.post(url or reverse("report_create"), data)


class ReportWeightTests(Base):
    def test_saved_edited_and_cleared_with_the_report(self):
        self.assertEqual(self.post_report(weight_kg="447").status_code, 302)
        record = HorseWeight.objects.get()
        self.assertEqual((record.kg, record.date, record.source, record.horse), (447, date(2026, 10, 1), "report", self.horse))
        url = reverse("report_update", args=[record.report_id])
        self.assertEqual(self.client.get(url).context["form"]["weight_kg"].value(), 447)
        self.post_report(url, weight_kg="450", date="2026-10-02")
        record.refresh_from_db()
        self.assertEqual((record.kg, record.date), (450, date(2026, 10, 2)))
        self.post_report(url, weight_kg="")
        self.assertFalse(HorseWeight.objects.exists())

    def test_without_weight_nothing_is_recorded_and_out_of_range_is_rejected(self):
        self.post_report()
        self.assertFalse(HorseWeight.objects.exists())
        self.assertEqual(self.post_report(weight_kg="50").status_code, 200)

    def test_deleted_with_the_report(self):
        self.post_report(weight_kg="447")
        Report.objects.get().delete()
        self.assertFalse(HorseWeight.objects.exists())

    def test_guess_endpoint_and_form(self):
        url = reverse("report_weight_guess")
        self.assertEqual(self.client.post(url, {"body": "馬体重は447kg"}).json(), {"kg": 447, "candidates": [447]})
        self.assertEqual(self.client.post(url, {"body": "馬体重は450kg、前回の馬体重は440kg"}).json(), {"kg": None, "candidates": [450, 440]})
        page = self.client.get(reverse("report_create")).content.decode()
        self.assertIn('name="weight_kg"', page)
        self.assertIn(f'data-weight-guess="{url}"', page)
        self.client.logout()
        self.assertEqual(self.client.post(url, {"body": "x"}).status_code, 302)


class ImportCommandTests(Base):
    def setUp(self):
        super().setUp()
        self.one = Report.objects.create(horse=self.horse, date=date(2026, 9, 1), body="馬体重は447kgです")
        self.two = Report.objects.create(horse=self.horse, date=date(2026, 9, 8), body="馬体重は450kg、前回の馬体重は440kg")
        self.none = Report.objects.create(horse=self.horse, date=date(2026, 9, 15), body="坂路で調整中")

    def run_command(self, *args):
        out = io.StringIO()
        call_command("import_report_weights", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_only_lists(self):
        out = self.run_command("--dry-run")
        self.assertIn("拾えた近況: 1件", out)
        self.assertIn("447kg", out)
        self.assertIn("決められない近況: 1件", out)
        self.assertIn("450kg・440kg", out)
        self.assertIn("拾えなかった近況: 1件", out)
        self.assertIn("2026/09/15", out)
        self.assertFalse(HorseWeight.objects.exists())

    def test_lists_registered_ones_read_differently_now(self):
        wrong = Report.objects.create(horse=self.horse, date=date(2026, 9, 20), body="このまま520キロは超えてくると思います")
        HorseWeight.objects.create(horse=self.horse, date=wrong.date, kg=520, source="report", report=wrong)
        typed = Report.objects.create(horse=self.horse, date=date(2026, 9, 22), body="順調です")
        HorseWeight.objects.create(horse=self.horse, date=typed.date, kg=455, source="report", report=typed)
        out = self.run_command("--dry-run")
        self.assertIn("今の読み方だと違う近況: 1件", out)
        self.assertIn("登録 520kg → 拾わない", out)
        self.assertEqual(HorseWeight.objects.count(), 2)

    def test_registers_only_decided_ones_and_is_repeatable(self):
        self.run_command()
        record = HorseWeight.objects.get()
        self.assertEqual((record.report, record.kg, record.source, record.date), (self.one, 447, "report", date(2026, 9, 1)))
        out = self.run_command()
        self.assertIn("拾えた近況: 0件", out)
        self.assertEqual(HorseWeight.objects.count(), 1)


class RaceDetailTests(Base):
    def race(self, day, kg=None, **kw):
        return Race.objects.create(horse=self.horse, kind=kw.pop("kind", Race.RESULT), date=date(2026, 1, day), finish=kw.pop("finish", 1), weight_kg=kg, **kw)

    def form(self, **extra):
        data = {"horse": self.horse.pk, "kind": "result", "circuit": "jra", "date": "2026-09-01", "outcome": "完走", "finish": 3}
        data.update(extra)
        return RaceForm(data)

    def test_existing_style_race_needs_no_details(self):
        form = self.form()
        self.assertTrue(form.is_valid(), form.errors)
        race = form.save()
        self.assertIsNone(race.time_seconds)
        self.assertEqual((race.surface, race.going, race.passing, race.time_display), ("", "", "", ""))

    def test_time_is_entered_as_minutes_and_stored_as_seconds(self):
        for text, seconds in (("1:34.5", Decimal("94.5")), ("58.3", Decimal("58.3")), ("１:３４.５", Decimal("94.5")), ("2:01", Decimal("121"))):
            form = self.form(time_seconds=text)
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(form.save().time_seconds, seconds)
        for bad in ("1:75.0", "abc", "1分34秒"):
            self.assertIn("time_seconds", self.form(time_seconds=bad).errors, bad)
        self.assertEqual(format_race_time(Decimal("94.5")), "1:34.5")
        self.assertEqual(format_race_time(Decimal("64.0")), "1:04.0")
        self.assertEqual(format_race_time(Decimal("58.3")), "58.3")
        self.assertEqual(RaceForm(instance=Race(time_seconds=Decimal("94.5")))["time_seconds"].value(), "1:34.5")

    def test_other_formats(self):
        self.assertTrue(self.form(passing="3-3-2-1", last_3f="34.2").is_valid())
        self.assertIn("passing", self.form(passing="3,3").errors)

    def test_weight_is_recorded_for_results_only(self):
        form = self.form(kind="plan", finish="", weight_kg=460)
        self.assertIn("weight_kg", form.errors)
        race = self.race(5, kg=460)
        record = HorseWeight.objects.get(race=race)
        self.assertEqual((record.kg, record.source, record.date), (460, "race", date(2026, 1, 5)))
        race.weight_kg, race.date = 462, date(2026, 1, 6)
        race.save()
        record.refresh_from_db()
        self.assertEqual((record.kg, record.date), (462, date(2026, 1, 6)))
        race.weight_kg = None
        race.save()
        self.assertFalse(HorseWeight.objects.exists())
        self.race(7, kg=450).delete()
        self.assertFalse(HorseWeight.objects.exists())

    def test_weight_change_from_previous_race(self):
        first, third = self.race(1, kg=450), self.race(20, kg=456)
        self.assertEqual({r.id: r.weight_change for r in with_weight_changes(Race.objects.all())}, {first.id: None, third.id: 6})
        second = self.race(10, kg=460)                                     # 過去のレースを後から入れても、ずれない
        no_weight = self.race(15)
        changes = {r.id: r.weight_change for r in with_weight_changes(Race.objects.all())}
        self.assertEqual(changes, {first.id: None, second.id: 10, no_weight.id: None, third.id: -4})
        third.weight_diff = 99                                             # 手で入れた値が優先
        third.save()
        self.assertEqual({r.id: r.weight_change for r in with_weight_changes(Race.objects.all())}[third.id], 99)

    def test_race_form_page_has_groups(self):
        page = self.client.get(reverse("race_create")).content.decode()
        for text in ("コース", "結果の詳細", 'name="time_seconds"', 'name="weight_diff"', 'name="last_3f"'):
            self.assertIn(text, page)
        self.assertEqual(self.client.post(reverse("race_create"), {
            "horse": self.horse.pk, "kind": "result", "circuit": "jra", "date": "2026-09-01", "outcome": "完走", "finish": 3,
            "time_seconds": "1:34.5", "weight_kg": 460}).status_code, 302)
        race = Race.objects.get()
        self.assertEqual(self.client.get(reverse("race_update", args=[race.pk])).context["form"]["time_seconds"].value(), "1:34.5")


class TrendTabTests(Base):
    def setUp(self):
        super().setUp()
        self.url = reverse("horse_detail", args=[self.horse.pk])

    def test_empty(self):
        page = self.client.get(self.url, {"tab": "trend"}).content.decode()
        self.assertIn("馬体重の記録はありません", page)
        self.assertNotIn('id="trend-chart"', page)
        self.assertIn("?tab=trend", page)

    def test_chart_and_table(self):
        Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 3, 1), race_name="見本特別", finish=2, distance=1600, surface="芝",
                            going="稍重", time_seconds=Decimal("94.5"), last_3f=Decimal("34.2"), weight_kg=460)
        Race.objects.create(horse=self.horse, kind=Race.PLAN, date=date(2026, 12, 1), race_name="予定のレース")
        report = Report.objects.create(horse=self.horse, date=date(2026, 2, 1), body="x")
        HorseWeight.objects.create(horse=self.horse, date=report.date, kg=450, source="report", report=report)
        res = self.client.get(self.url, {"tab": "trend"})
        page = res.content.decode()
        self.assertEqual([(p["kg"], p["source"]) for p in res.context["points"]], [(450, "report"), (460, "race")])
        for text in ('id="trend-chart"', 'id="trend-data"', "vendor/chart.umd", "見本特別", "芝1600m", "稍重", "1:34.5", "34.2", "460kg"):
            self.assertIn(text, page)
        self.assertNotIn("予定のレース", page)
        self.assertNotRegex(page, r"""<script[^>]+src=["']https?://""")

    def test_manual_add_and_delete(self):
        self.client.post(reverse("weight_add", args=[self.horse.pk]), {"date": "2026-05-01", "kg": 455})
        record = HorseWeight.objects.get()
        self.assertEqual((record.kg, record.source, record.horse), (455, "manual", self.horse))
        self.client.post(reverse("weight_add", args=[self.horse.pk]), {"date": "2026-05-02", "kg": 10})     # 範囲外は登録しない
        self.assertEqual(HorseWeight.objects.count(), 1)
        self.client.post(reverse("weight_delete", args=[record.pk]))
        self.assertFalse(HorseWeight.objects.exists())

    def test_race_weight_cannot_be_deleted_directly(self):
        race = Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 3, 1), finish=1, weight_kg=460)
        self.assertEqual(self.client.post(reverse("weight_delete", args=[race.weight_record.pk])).status_code, 404)


class CsvTests(Base):
    def rows(self, name, **params):
        res = self.client.get(reverse("horse_export", args=[name]), params)
        self.assertEqual(res.status_code, 200)
        self.assertIn("attachment", res["Content-Disposition"])
        return [line.split(",") for line in res.content.decode("utf-8-sig").splitlines()]

    def test_weights_and_races(self):
        other = Horse.objects.create(club=self.horse.club, name="ソラノカナタ")
        Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 3, 1), race_name="見本特別", finish=2, distance=1600, surface="芝",
                            time_seconds=Decimal("94.5"), weight_kg=460)
        Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 4, 1), race_name="架空賞", finish=1, weight_kg=464)
        HorseWeight.objects.create(horse=other, date=date(2026, 1, 1), kg=430)
        weights = self.rows("weights")
        self.assertEqual(weights[0], ["日付", "クラブ", "馬", "馬体重(kg)", "出どころ"])
        self.assertIn(["2026-03-01", "見本ホースクラブ", "ミナトノヒカリ", "460", "レース"], weights)
        self.assertEqual(len(self.rows("weights", horse=other.pk)), 2)
        races = self.rows("races", horse=self.horse.pk)
        head = races[0]
        first, second = (dict(zip(head, r)) for r in races[1:])
        self.assertEqual((first["タイム"], first["タイム(秒)"], first["距離(m)"], first["着順・区分"]), ("1:34.5", "94.5", "1600", "2"))
        self.assertEqual(second["増減(kg)"], "4")

    def test_unknown_and_login(self):
        self.assertEqual(self.client.get(reverse("horse_export", args=["nope"])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("horse_export", args=["weights"])).status_code, 302)


class SampleDataTests(TestCase):
    def test_has_weights_and_detailed_races(self):
        with tempfile.TemporaryDirectory() as d, override_settings(MEDIA_ROOT=Path(d)):
            call_command("sample_data", stdout=io.StringIO())
        self.assertEqual(set(HorseWeight.objects.values_list("source", flat=True)), {"manual", "race", "report"})
        self.assertTrue(Race.objects.filter(time_seconds__isnull=False, last_3f__isnull=False, passing__gt="").exists())


class BackupTests(TransactionTestCase):
    def test_roundtrip_keeps_links_without_duplicates(self):
        with tempfile.TemporaryDirectory() as d, override_settings(MEDIA_ROOT=Path(d) / "u", BACKUP_DIR=Path(d) / "b"):
            horse = Horse.objects.create(club=Club.objects.create(name="見本"), name="ミナトノヒカリ")
            race = Race.objects.create(horse=horse, kind=Race.RESULT, date=date(2026, 3, 1), finish=1, time_seconds=Decimal("94.5"), weight_kg=460)
            report = Report.objects.create(horse=horse, date=date(2026, 2, 1), body="x")
            HorseWeight.objects.create(horse=horse, date=report.date, kg=450, source="report", report=report)
            data = backup_io.export_zip()
            backup_io.import_zip(io.BytesIO(data))
            self.assertEqual(HorseWeight.objects.count(), 2)
            self.assertEqual(HorseWeight.objects.get(race_id=race.pk).kg, 460)
            self.assertEqual(Race.objects.get().time_seconds, Decimal("94.5"))

    def test_old_backup_without_new_fields_restores(self):
        with tempfile.TemporaryDirectory() as d, override_settings(MEDIA_ROOT=Path(d) / "u", BACKUP_DIR=Path(d) / "b"):
            horse = Horse.objects.create(club=Club.objects.create(name="見本"), name="ミナトノヒカリ")
            Race.objects.create(horse=horse, kind=Race.RESULT, date=date(2026, 3, 1), finish=1)
            src = zipfile.ZipFile(io.BytesIO(backup_io.export_zip()))
            meta = json.loads(src.read("data.json"))
            keep = {"horse", "kind", "circuit", "date", "race_name", "venue", "outcome", "finish", "memo"}
            for o in meta["objects"]:
                if o["model"] == "horses.race":
                    o["fields"] = {k: v for k, v in o["fields"].items() if k in keep}
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("data.json", json.dumps(meta))
            backup_io.import_zip(io.BytesIO(buf.getvalue()))
            race = Race.objects.get()
            self.assertEqual((race.finish, race.distance, race.weight_kg), (1, None, None))


class WeightFlagsTests(SimpleTestCase):
    def test_change_limits(self):
        self.assertEqual(weight_flags(426, 450, 14), ["前回から −24kg"])
        self.assertEqual(weight_flags(465, 450, 14), ["前回から +15kg"])
        self.assertEqual(weight_flags(464, 450, 14), [])
        self.assertEqual(weight_flags(470, 450, 15), [])
        self.assertEqual(weight_flags(479, 450, 200), [])
        self.assertEqual(weight_flags(480, 450, 200), ["前回から +30kg"])
        self.assertEqual(weight_flags(450), [])

    def test_range_limits(self):
        self.assertEqual(weight_flags(299), ["ありえない範囲(299kg)"])
        self.assertEqual(weight_flags(300), [])
        self.assertEqual(weight_flags(650), [])
        self.assertEqual(weight_flags(651), ["ありえない範囲(651kg)"])

    def test_words_only_in_the_sentence_with_the_number(self):
        self.assertEqual(weight_flags(450, text="1日現在の馬体重は450kgで、理想は470kgです"), ["拾った文に「理想」"])
        self.assertEqual(weight_flags(450, text="前走は3着でした。\n1日現在の馬体重は450kgです。"), [])
        self.assertEqual(weight_flags(450, text="1日現在の馬体重は450キロ台です。"), ["拾った文に「〜台」"])
        self.assertEqual(weight_flags(450, text="目標は450kg台、前走より増やします。"), ["拾った文に「目標」・「前走」・「〜台」"])
        self.assertEqual(weight_flags(450, text="1日現在の馬体重は４５０ｋｇ、前走より増"), ["拾った文に「前走」"])
        self.assertEqual(weight_flags(450, text="舞台は東京、1日現在の馬体重は450kg。"), [])
        self.assertEqual(weight_flags(450, text="目標は1450mです。"), [])

    def test_thresholds_are_in_one_place(self):
        with patch("horses.weights.CHECK_RECENT_CHANGE", 5), patch("horses.weights.CHECK_MIN_KG", 400), patch("horses.weights.CHECK_WORDS", ("順調",)):
            self.assertEqual(weight_flags(390, 395, 3, "1日現在の馬体重は390kgで順調"), ["ありえない範囲(390kg)", "前回から −5kg", "拾った文に「順調」"])


class WeightFlagRecordsTests(Base):
    def report(self, day, kg, body="馬体重です"):
        r = Report.objects.create(horse=self.horse, date=date(2026, 5, day), body=body)
        return HorseWeight.objects.create(horse=self.horse, date=r.date, kg=kg, source="report", report=r)

    def flags(self):
        return {w.pk: w.flags for w in with_weight_flags(self.horse.weights.select_related("report"))}

    def page(self):
        return self.client.get(reverse("horse_detail", args=[self.horse.pk]), {"tab": "trend"})

    def test_manual_and_race_are_never_flagged_but_count_as_previous(self):
        manual = HorseWeight.objects.create(horse=self.horse, date=date(2026, 5, 1), kg=280)
        race = Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 5, 2), finish=1, weight_kg=700)
        report = self.report(3, 450)
        self.assertEqual(self.flags(), {manual.pk: [], race.weight_record.pk: [], report.pk: ["前回から −250kg"]})

    def test_page_shows_reason_and_opens_the_list(self):
        self.report(1, 450)
        flagged = self.report(5, 426, "1日現在の馬体重は426kgです")
        res = self.page()
        page = res.content.decode()
        self.assertEqual(res.context["flagged_count"], 1)
        self.assertIn("前回から −24kg", page)
        self.assertIn('class="weight-list" open', page)
        self.assertIn(reverse("weight_confirm", args=[flagged.pk]), page)
        self.assertEqual([p["flags"] for p in res.context["points"]], [[], ["前回から −24kg"]])

    def test_confirm_clears_until_the_value_changes(self):
        self.report(1, 450)
        flagged = self.report(5, 426)
        self.assertEqual(self.client.post(reverse("weight_confirm", args=[flagged.pk])).status_code, 302)
        self.assertEqual(self.flags()[flagged.pk], [])
        page = self.page().content.decode()
        self.assertNotIn("weight-flag", page)
        self.assertNotIn('class="weight-list" open', page)
        self.client.post(reverse("report_update", args=[flagged.report_id]), {
            "horse": self.horse.pk, "date": "2026-05-05", "kind": "週報", "body": "x", "checked": "on", "new_status": "", "weight_kg": 420})
        self.assertEqual(self.flags()[flagged.pk], ["前回から −30kg"])

    def test_confirm_is_post_and_report_only(self):
        manual = HorseWeight.objects.create(horse=self.horse, date=date(2026, 5, 1), kg=450)
        self.assertEqual(self.client.post(reverse("weight_confirm", args=[manual.pk])).status_code, 404)
        report = self.report(2, 450)
        self.assertEqual(self.client.get(reverse("weight_confirm", args=[report.pk])).status_code, 405)

    def test_command_shows_same_flags_as_after_registering(self):
        HorseWeight.objects.create(horse=self.horse, date=date(2026, 5, 1), kg=450)
        Report.objects.create(horse=self.horse, date=date(2026, 5, 8), body="1日現在の馬体重は426kgです")
        Report.objects.create(horse=self.horse, date=date(2026, 5, 10), body="1日現在の馬体重は428kgで、目標は460kgです")
        Report.objects.create(horse=self.horse, date=date(2026, 5, 12), body="1日現在の馬体重は430kgです")
        out = io.StringIO()
        call_command("import_report_weights", "--dry-run", stdout=out)
        text = out.getvalue()
        self.assertIn("怪しい値: 2件", text)
        self.assertIn("426kg  ⚠ 前回から −24kg", text)
        self.assertIn("428kg  ⚠ 拾った文に「目標」", text)
        self.assertRegex(text, r"430kg\n")
        self.assertEqual(HorseWeight.objects.count(), 1)
        call_command("import_report_weights", stdout=io.StringIO())
        self.assertEqual(sorted(sum(self.flags().values(), [])), sorted(["前回から −24kg", "拾った文に「目標」"]))


class GrowthTests(Base):
    def record(self, on, kg, **kw):
        return HorseWeight.objects.create(horse=self.horse, date=on, kg=kg, **kw)

    def report_record(self, on, kg):
        r = Report.objects.create(horse=self.horse, date=on, body="x")
        return self.record(on, kg, source="report", report=r)

    def growth(self):
        return {w.pk: w for w in with_weight_growth(self.horse.weights.select_related("report", "race"))}

    def test_monthly_change_text(self):
        self.record(date(2026, 1, 1), 400)
        up = self.record(date(2026, 1, 31), 408)
        down = self.record(date(2026, 3, 2), 400)
        records = self.growth()
        self.assertEqual(records[up.pk].monthly_text, "1か月あたり +8kg")
        self.assertEqual(records[down.pk].monthly_text, "1か月あたり −8kg")

    def test_short_gap_has_no_rate(self):
        self.record(date(2026, 1, 1), 400)
        near = self.record(date(2026, 1, 7), 404)
        self.assertEqual(self.growth()[near.pk].monthly_text, "")

    def test_flagged_values_are_left_out_until_confirmed(self):
        self.record(date(2026, 1, 1), 400)
        bad = self.report_record(date(2026, 1, 11), 470)
        after = self.record(date(2026, 2, 10), 408)
        records = self.growth()
        self.assertEqual((records[bad.pk].monthly_change, records[bad.pk].smooth), (None, None))
        self.assertEqual(records[after.pk].monthly_change, 6)                 # 400 からの増え方(40日で +8kg)
        self.assertEqual(records[after.pk].smooth, 404.0)
        bad.checked_kg = 470
        bad.save()
        self.assertEqual(self.growth()[bad.pk].smooth, 435.0)

    def test_race_weight_is_left_out_of_rate_and_smooth(self):
        self.record(date(2026, 1, 1), 400)
        race = Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 1, 16), finish=1, weight_kg=450)
        after = self.record(date(2026, 1, 31), 408)
        records = self.growth()
        self.assertIsNone(records[race.weight_record.pk].smooth)
        self.assertEqual(records[race.weight_record.pk].monthly_text, "")
        self.assertEqual(records[after.pk].monthly_change, 8)                 # レースをまたいで、近況どうしで計算する
        self.assertEqual(records[after.pk].smooth, 404.0)

    def test_smooth_uses_the_last_three(self):
        for i, kg in enumerate((400, 410, 420, 430)):
            last = self.record(date(2026, 1 + i, 1), kg)
        self.assertEqual(self.growth()[last.pk].smooth, 420.0)

    def test_months_old(self):
        self.horse.birth_date = date(2024, 3, 1)
        self.assertEqual(self.horse.months_old(date(2026, 3, 1)), 24.0)
        self.assertFalse(self.horse.age_is_assumed)
        self.horse.birth_date, self.horse.birth_year = None, 2024
        self.assertEqual(self.horse.birth_for_months(), date(2024, 4, 1))
        self.assertTrue(self.horse.age_is_assumed)
        self.horse.birth_year = None
        self.assertIsNone(self.horse.months_old(date(2026, 3, 1)))

    def test_trend_page_shows_rate_and_chart_data(self):
        self.horse.birth_year = 2024
        self.horse.save()
        self.record(date(2026, 1, 1), 400)
        self.record(date(2026, 1, 31), 408)
        res = self.client.get(reverse("horse_detail", args=[self.horse.pk]), {"tab": "trend"})
        page = res.content.decode()
        self.assertIn("1か月あたり +8kg", page)
        self.assertIn('name="trend-axis"', page)
        self.assertIn("4月1日生まれとして", page)
        chart = res.context["chart"]
        self.assertEqual(chart["points"][1]["rate"], "1か月あたり +8kg")
        self.assertEqual(chart["points"][0]["age"], round((date(2026, 1, 1) - date(2024, 4, 1)).days / 30.4375, 1))
        self.assertEqual(len(chart["smooth"]), 2)


class StatusChangeTests(Base):
    def horse_data(self, **kw):
        form = HorseForm(instance=self.horse)
        data = {name: form[name].value() for name in form.fields if form[name].value() is not None}
        data = {k: v for k, v in data.items() if v not in (False,)}
        data.update(kw)
        return data

    def test_manual_change_is_recorded_with_today(self):
        self.horse.status = "育成中"
        self.horse.save()
        res = self.client.post(reverse("horse_update", args=[self.horse.pk]), self.horse_data(status="入厩"))
        self.assertEqual(res.status_code, 302, getattr(res, "context", None) and res.context["form"].errors)
        change = HorseStatusChange.objects.get()
        self.assertEqual((change.from_status, change.to_status, change.date, change.report), ("育成中", "入厩", timezone.localdate(), None))

    def test_active_flag_follows_status_there_and_back(self):
        url = reverse("horse_update", args=[self.horse.pk])
        self.client.post(url, self.horse_data(status="引退"))          # 「現役」のチェックは付いたまま送られてくる
        self.horse.refresh_from_db()
        self.assertEqual((self.horse.status, self.horse.is_active), ("引退", False))
        self.client.post(url, self.horse_data(status="休養"))          # 引退の時はチェックが外れた画面から送られてくる
        self.horse.refresh_from_db()
        self.assertEqual((self.horse.status, self.horse.is_active), ("休養", True))
        self.post_report(new_status="引退", date="2026-04-01")       # 近況から変えた時も合わせる
        self.horse.refresh_from_db()
        self.assertFalse(self.horse.is_active)
        self.client.post(url, self.horse_data(status="育成中"))      # 現役でない馬は近況の登録で選べないので、馬の編集で戻す
        self.horse.refresh_from_db()
        self.assertTrue(self.horse.is_active)

    def test_fund_closed_is_not_current_and_shows_only_in_all(self):
        other = Horse.objects.create(club=self.horse.club, name="ミナトノアサヒ", sex="牝")
        self.client.post(reverse("horse_update", args=[self.horse.pk]), self.horse_data(status="出資終了"))
        self.horse.refresh_from_db()
        self.assertEqual((self.horse.status, self.horse.is_active, self.horse.is_current), ("出資終了", False, False))
        for url in (reverse("home"), reverse("horse_list")):
            active = self.client.get(url).content.decode()
            self.assertIn("現役 1頭", active)
            self.assertIn("すべて 2頭", active)
            self.assertNotIn(f'href="/horses/{self.horse.pk}/"', active)
            self.assertIn(f'href="/horses/{other.pk}/"', active)
            everything = self.client.get(url, {"tab": "all"}).content.decode()
            self.assertIn(f'href="/horses/{self.horse.pk}/"', everything)
            self.assertIn('status-retired">出資終了', everything)
        self.client.post(reverse("horse_update", args=[self.horse.pk]), self.horse_data(status="育成中"))   # 追加募集などで戻す
        self.horse.refresh_from_db()
        self.assertTrue(self.horse.is_current)
        self.assertEqual(self.horse.status_changes.count(), 2)                                  # 履歴は残る

    def test_reason_on_timeline(self):
        change = HorseStatusChange.objects.create(horse=self.horse, date=date(2026, 5, 1), from_status="育成中", to_status="出資終了")
        res = self.client.post(reverse("status_change_update", args=[change.pk]),
                               {"date": "2026-05-01", "from_status": "育成中", "to_status": "出資終了", "reason": "募集取り下げ"})
        self.assertEqual(res.status_code, 302)
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk]), {"tab": "trend"}).content.decode()
        self.assertIn("募集取り下げ", page)

    def test_report_for_horse_not_current_only_from_its_page(self):
        self.horse.change_status("出資終了", date(2026, 5, 1))
        page = self.client.get(reverse("report_create"), {"horse": self.horse.pk}).content.decode()
        self.assertIn(f'<option value="{self.horse.pk}" selected>', page)
        self.assertNotIn(f'<option value="{self.horse.pk}"', self.client.get(reverse("report_create")).content.decode())
        url = reverse("report_create") + f"?horse={self.horse.pk}"
        self.assertEqual(self.post_report(url, body="精算の書面が届いた(架空)").status_code, 302)
        self.assertEqual(Report.objects.get().horse, self.horse)

    def test_flag_can_still_be_changed_by_hand_without_changing_status(self):
        data = self.horse_data(name="ミナトノヒカリ")
        data.pop("is_active", None)                                    # チェックを外す
        self.client.post(reverse("horse_update", args=[self.horse.pk]), data)
        self.horse.refresh_from_db()
        self.assertEqual((self.horse.status, self.horse.is_active), ("育成中", False))

    def test_editing_other_fields_records_nothing_nor_creating(self):
        self.client.post(reverse("horse_update", args=[self.horse.pk]), self.horse_data(name="別の名前"))
        self.assertFalse(HorseStatusChange.objects.exists())
        self.assertFalse(HorseStatusChange.objects.filter(horse__name="別の名前").exists())

    def test_change_from_report_uses_report_date_and_follows_it(self):
        self.assertEqual(self.post_report(new_status="放牧中", date="2026-04-01").status_code, 302)
        self.horse.refresh_from_db()
        self.assertEqual(self.horse.status, "放牧中")
        change = HorseStatusChange.objects.get()
        self.assertEqual((change.from_status, change.to_status, change.date, change.report), ("育成中", "放牧中", date(2026, 4, 1), Report.objects.get()))
        self.post_report(reverse("report_update", args=[change.report_id]), date="2026-04-05")
        change.refresh_from_db()
        self.assertEqual(change.date, date(2026, 4, 5))

    def test_same_status_from_report_is_not_recorded(self):
        self.post_report(new_status="育成中")
        self.assertFalse(HorseStatusChange.objects.exists())

    def test_deleting_the_report_keeps_the_history(self):
        self.post_report(new_status="放牧中")
        Report.objects.get().delete()
        self.assertIsNone(HorseStatusChange.objects.get().report)

    def test_add_past_change_by_hand_does_not_change_current_status(self):
        url = reverse("status_change_add", args=[self.horse.pk])
        self.client.post(url, {"date": "2025-05-01", "from_status": "", "to_status": "入厩"})
        change = HorseStatusChange.objects.get()
        self.assertEqual((change.date, change.from_status, change.to_status), (date(2025, 5, 1), "", "入厩"))
        self.horse.refresh_from_db()
        self.assertEqual(self.horse.status, "育成中")

    def test_add_with_report_takes_its_date_and_bad_input_is_rejected(self):
        url = reverse("status_change_add", args=[self.horse.pk])
        r = Report.objects.create(horse=self.horse, date=date(2025, 6, 1), body="入厩しました")
        self.client.post(url, {"date": "", "to_status": "入厩", "report": r.pk})
        self.assertEqual(HorseStatusChange.objects.get().date, date(2025, 6, 1))
        self.client.post(url, {"date": "", "to_status": "入厩"})
        self.client.post(url, {"date": "2025-07-01", "from_status": "入厩", "to_status": "入厩"})
        self.assertEqual(HorseStatusChange.objects.count(), 1)

    def test_other_horses_report_cannot_be_linked(self):
        other = Horse.objects.create(club=self.horse.club, name="ソラノカナタ")
        r = Report.objects.create(horse=other, date=date(2025, 6, 1), body="x")
        self.client.post(reverse("status_change_add", args=[self.horse.pk]), {"date": "2025-06-01", "to_status": "入厩", "report": r.pk})
        self.assertFalse(HorseStatusChange.objects.exists())

    def test_edit_and_delete(self):
        change = HorseStatusChange.objects.create(horse=self.horse, date=date(2026, 1, 1), from_status="育成中", to_status="入厩")
        url = reverse("status_change_update", args=[change.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {"date": "2026-02-02", "from_status": "育成中", "to_status": "入厩"}).status_code, 302)
        change.refresh_from_db()
        self.assertEqual(change.date, date(2026, 2, 2))
        self.client.post(reverse("status_change_delete", args=[change.pk]))
        self.assertFalse(HorseStatusChange.objects.exists())

    def test_timeline_and_chart_on_trend_tab(self):
        self.horse.birth_date = date(2024, 3, 1)
        self.horse.save()
        HorseStatusChange.objects.create(horse=self.horse, date=date(2026, 3, 1), from_status="", to_status="入厩")
        HorseWeight.objects.create(horse=self.horse, date=date(2026, 3, 1), kg=450)
        res = self.client.get(reverse("horse_detail", args=[self.horse.pk]), {"tab": "trend"})
        page = res.content.decode()
        self.assertIn("(不明) → <strong>入厩</strong>", page)
        self.assertIn("24か月", page)
        self.assertEqual(res.context["chart"]["statuses"][0]["age"], 24.0)
        self.assertEqual(res.context["chart"]["statuses"][0]["label"], "入厩")


class CompareTests(Base):
    def setUp(self):
        super().setUp()
        self.horse.birth_year = 2024
        self.horse.save()
        self.other_club = Club.objects.create(name="サンプル愛馬会")
        self.retired = Horse.objects.create(club=self.other_club, name="ミホンノキセキ", birth_year=2015, is_active=False)
        self.url = reverse("weight_compare")
        HorseWeight.objects.create(horse=self.horse, date=date(2026, 1, 1), kg=420)
        HorseWeight.objects.create(horse=self.retired, date=date(2017, 1, 1), kg=430)

    def names(self, **params):
        return [s["name"] for s in self.client.get(self.url, params).context["series"]]

    def test_filters(self):
        self.assertEqual(sorted(self.names()), sorted(["ミナトノヒカリ", "ミホンノキセキ"]))
        self.assertEqual(self.names(group="active"), ["ミナトノヒカリ"])
        self.assertEqual(self.names(group="retired"), ["ミホンノキセキ"])
        self.assertEqual(self.names(club=self.other_club.pk), ["ミホンノキセキ"])
        self.assertEqual(self.names(group="active", club=self.other_club.pk), [])
        self.horse.status = "引退"
        self.horse.save()
        self.assertEqual(self.names(group="active"), [])

    def test_color_slot_stays_with_the_horse_when_filtered(self):
        everyone = {s["name"]: s["slot"] for s in self.client.get(self.url).context["series"]}
        only = self.client.get(self.url, {"group": "retired"}).context["series"][0]
        self.assertEqual(only["slot"], everyone["ミホンノキセキ"])

    def test_flagged_and_no_birth_year_are_left_out_of_the_chart(self):
        r = Report.objects.create(horse=self.horse, date=date(2026, 1, 3), body="x")
        HorseWeight.objects.create(horse=self.horse, date=r.date, kg=290, source="report", report=r)
        unknown = Horse.objects.create(club=self.horse.club, name="ソラノカナタ")
        HorseWeight.objects.create(horse=unknown, date=date(2026, 1, 1), kg=400)
        res = self.client.get(self.url)
        series = {s["name"]: s for s in res.context["series"]}
        self.assertNotIn("ソラノカナタ", series)
        self.assertEqual(len(series["ミナトノヒカリ"]["points"]), 1)
        self.assertEqual(res.context["excluded"], 1)
        self.assertIn("生年なし", res.content.decode())

    def test_login_and_links(self):
        self.assertIn(self.url, self.client.get(reverse("more")).content.decode())
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
