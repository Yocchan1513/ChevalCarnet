"""調教時計の拾い方・記録・画面。文・時計・騎手・馬名はすべて架空"""
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from horses import attention, training
from horses.models import Club, Horse, MoveCandidate, RaceCandidate, Report, TrainingTime

# 文の形(週報など)
SENTENCE = ("4日に坂路にて調教助手が騎乗して併せ馬で追い切りが行われて、53.8-39.2-25.6-12.9を馬なりで計時し、併せた相手に先着しました。"
            "7日現在、坂路にて調教助手が騎乗して、64.2-47.8-31.5-15.6の時計で乗られています。"
            "9月30日にウッドチップコースにて見本騎手が騎乗して3頭併せの最内で追い切りが行われて、83.2-67.0-52.1-37.6-11.8を強めで計時し、"
            "併せた2頭に同入しています。")
# まとまりの形(コースの行・時計の行・併せの行)。日付は、前の文で追い切り・調整の言葉のすぐ前に書かれた日(5日)
BLOCK = ("28日(水)は坂路で一本追い切り、1日(土)に見本競馬場へ移動しました。5日(水)の今朝、芝コースで最終調整として追い切りました。\n\n"
         "見本芝コース\n助手　71.4-55.0-39.6-12.4　馬也\n内ミホンボーイ(強め)に3F併せ0秒3遅れ\n外サンプルスター一杯と併入\n\n"
         "「動きは良かったです」(見本師)\n\n"
         "栗東CW\n82.0-66.1-51.2-36.8-22.9-11.6\n")


class FindTests(TestCase):
    def test_resolve_day(self):
        # 日だけの日付: 時計は近況より前のこと(近況の日付より後の日なら前の月)、出走予定は先のこと
        self.assertEqual(training.resolve_day(date(2026, 11, 2), None, 30), date(2026, 10, 30))
        self.assertEqual(training.resolve_day(date(2026, 11, 2), None, 1), date(2026, 11, 1))
        self.assertEqual(training.resolve_day(date(2026, 1, 3), None, 28), date(2025, 12, 28))
        self.assertEqual(training.resolve_day(date(2026, 10, 7), None, 12, past=False), date(2026, 10, 12))
        self.assertEqual(training.resolve_day(date(2026, 10, 28), None, 3, past=False), date(2026, 11, 3))
        self.assertEqual(training.resolve_day(date(2026, 12, 20), 1, 5, past=False), date(2027, 1, 5))
        self.assertEqual(training.resolve_day(date(2026, 1, 5), 12, 28), date(2025, 12, 28))
        self.assertIsNone(training.resolve_day(date(2026, 3, 1), None, 30))      # 2/30 は無い

    def test_sentence_form(self):
        found = training.find_times(SENTENCE, date(2026, 10, 7))
        self.assertEqual([(f.date, f.course, f.splits, f.workout) for f in found], [
            (date(2026, 10, 4), "坂路", "53.8-39.2-25.6-12.9", True),
            (date(2026, 10, 7), "坂路", "64.2-47.8-31.5-15.6", False),                 # 「の時計で乗られて」は乗り込み
            (date(2026, 9, 30), "ウッド", "83.2-67.0-52.1-37.6-11.8", True)])
        first, _, third = found
        self.assertEqual((first.rider, first.strength, first.partner), ("調教助手", "馬なり", "併せ馬 先着"))
        self.assertEqual((third.rider, third.strength, third.partner), ("見本騎手", "強め", "3頭併せの最内 同入"))
        self.assertTrue(all(not f.notes for f in found))

    def test_block_form(self):
        found = training.find_times(BLOCK, date(2026, 11, 5))
        self.assertEqual([(f.date, f.course, f.splits) for f in found], [
            (date(2026, 11, 5), "芝", "71.4-55.0-39.6-12.4"), (date(2026, 11, 5), "ウッド", "82.0-66.1-51.2-36.8-22.9-11.6")])
        turf = found[0]
        self.assertEqual((turf.rider, turf.strength, turf.workout), ("助手", "馬なり", True))
        self.assertEqual(turf.partner, "内ミホンボーイ(強め)に3F併せ0秒3遅れ 外サンプルスター一杯と併入")
        self.assertEqual((found[1].rider, found[1].strength), ("", ""))

    def one(self, body, day=date(2026, 10, 7)):
        found = training.find_times(body, day)
        self.assertEqual(len(found), 1, body)
        return found[0]

    def test_heading_form(self):
        """動画の題名などの「追い切り【コース】 日付撮影」と、その下の時計"""
        f = self.one("動画が追加(見本)\r\n追い切り【CWチップコース】 2026-10-07撮影\r\n88.4-70.9-55.3-39.8-12.5")
        self.assertEqual((f.date, f.course, f.course_text, f.splits, f.workout), (date(2026, 10, 7), "ウッド", "CWチップコース", "88.4-70.9-55.3-39.8-12.5", True))
        self.assertEqual((f.rider, f.strength, f.partner, f.notes), ("", "", "", []))
        t = TrainingTime(splits=f.splits, course=f.course)
        self.assertEqual((t.total, t.last_3f, t.last_1f), ((6, 88.4), 39.8, 12.5))
        for head, course, workout in (("追い切り【坂路】", "坂路", True), ("乗り込み【ウッドコース】", "ウッド", False), ("乗込み 【 坂路コース 】 2026/10/7撮影", "坂路", False),
                                      ("追切【芝コース】2026年10月7日", "芝", True), ("追い切り【ポリトラック】", "ポリトラック", True), ("乗り込み【ダート】10/7撮影", "ダート", False)):
            for gap in ("\n", "\n\n", " "):
                f = self.one(f"{head}{gap}53.8-39.2-25.6-12.9")
                self.assertEqual((f.course, f.workout, f.date, f.notes), (course, workout, date(2026, 10, 7), []), head + gap)

    def test_heading_days(self):
        for text, day in (("2026-10-05撮影", 5), ("10月5日撮影", 5), ("2026-10-09撮影", 7), ("2026-13-40撮影", 7), ("", 7)):
            self.assertEqual(self.one(f"追い切り【坂路】 {text}\n53.8-39.2-25.6-12.9").date, date(2026, 10, day), text)
        self.assertEqual(self.one("追い切り【坂路】 12/30撮影\n53.8-39.2-25.6-12.9", date(2027, 1, 3)).date, date(2026, 12, 30))

    def test_heading_with_several_times_and_other_text(self):
        body = ("追い切り【坂路】 2026-10-07撮影\n助手 53.8-39.2-25.6-12.9 馬なり\n乗り込み【ウッドコース】 2026-10-05撮影\n71.2-55.6-40.3-12.2\n\n" + SENTENCE)
        found = training.find_times(body, date(2026, 10, 7))
        self.assertEqual([(f.date.day, f.course, f.workout, f.rider, f.strength) for f in found[:2]], [(7, "坂路", True, "助手", "馬なり"), (5, "ウッド", False, "", "")])
        self.assertEqual([f.splits for f in found[2:]], ["64.2-47.8-31.5-15.6", "83.2-67.0-52.1-37.6-11.8"])
        f = self.one("追い切り【見本馬場】\n53.8-39.2-25.6-12.9")          # 知らないコースは、書かれた名前を残して ⚠
        self.assertEqual((f.course, f.course_text, f.notes), ("その他", "見本馬場", ["コースが分かりません"]))

    def test_full_width_and_no_times(self):
        found = training.find_times("３日に坂路にて助手が騎乗して、５３．８－３９．２－２５．６－１２．９を馬なりで計時しました。", date(2026, 10, 7))
        self.assertEqual([f.splits for f in found], ["53.8-39.2-25.6-12.9"])
        for body in ("坂路でハロン15秒(15-15)を乗っています。", "タイムは1:34.5、上がり3Fは34.2でした。", "単勝6.8倍の3番人気。", ""):
            self.assertEqual(training.find_times(body, date(2026, 10, 7)), [], body)

    def test_checks(self):
        self.assertEqual(training.check("53.8-39.2-25.6-12.9", "坂路"), [])
        self.assertIn("累計の時計か、1ハロンごとのラップか分かりません", training.check("53.8-39.2-45.6-12.9", "坂路"))
        self.assertIn("累計の時計か、1ハロンごとのラップか分かりません", training.check("16.4-15.7-25.1", "坂路"))
        self.assertEqual(training.check("16.4-15.7-15.1", "坂路"), [])            # ラップ(後ろほど小さくなくてよい)
        self.assertEqual(training.check("15.1-15.7-16.4", "坂路"), [])

    def test_shape(self):
        self.assertEqual(training.shape("16.4-15.7-15.1"), "laps")
        self.assertEqual(training.shape("15.2-14.8"), "laps")
        self.assertEqual(training.shape("53.8-39.2-25.6-12.9"), "cumulative")
        self.assertEqual(training.shape("25.6-12.9"), "cumulative")
        self.assertEqual(training.shape("16.4-15.7-25.1"), "unknown")
        self.assertEqual(training.shape("53.8-39.2-45.6-12.9"), "unknown")
        found = training.find_times("5日に見本育成場の坂路で、16.4-15.7-15.1のラップを刻みました。", date(2026, 10, 7))
        self.assertEqual([(f.date, f.course, f.splits, f.notes) for f in found], [(date(2026, 10, 5), "坂路", "16.4-15.7-15.1", [])])
        self.assertIn("ラスト1F が 22.5秒", training.check("63.8-49.2-35.6-22.5", "坂路"))
        self.assertIn("コースが分かりません", training.check("53.8-39.2-25.6-12.9", "その他"))


class FurlongTests(TestCase):
    def furlongs(self, splits, course="坂路"):
        return TrainingTime(splits=splits, course=course).furlongs()

    def test_furlongs(self):
        self.assertEqual([n for n, _ in self.furlongs("53.8-39.2-25.6-12.9")], [4, 3, 2, 1])
        self.assertEqual([n for n, _ in self.furlongs("64.2-47.8-31.5-15.6")], [4, 3, 2, 1])             # ゆっくりでも1ハロンずつ
        self.assertEqual([n for n, _ in self.furlongs("83.2-67.0-52.1-37.6-11.8", "ウッド")], [6, 5, 4, 3, 1])   # 3F の後にラスト1F
        self.assertEqual([n for n, _ in self.furlongs("71.2-55.6-40.3-12.2", "ウッド")], [5, 4, 3, 1])
        self.assertEqual([n for n, _ in self.furlongs("82.0-66.1-51.2-36.8-22.9-11.6", "ウッド")], [6, 5, 4, 3, 2, 1])
        t = TrainingTime(splits="83.2-67.0-52.1-37.6-11.8")
        self.assertEqual((t.total, t.last_3f, t.last_1f, t.total_text), ((6, 83.2), 37.6, 11.8, "6F 83.2"))

    def test_laps(self):
        """1ハロンごとのラップ: 全体時計は合計、何ハロンかは値の数、ラスト1F は最後の値"""
        t = TrainingTime(splits="16.4-15.7-15.1")
        self.assertEqual(self.furlongs("16.4-15.7-15.1"), [(3, 47.2), (2, 30.8), (1, 15.1)])
        self.assertEqual((t.total, t.last_3f, t.last_1f, t.total_text), ((3, 47.2), 47.2, 15.1, "3F 47.2"))
        t = TrainingTime(splits="15.2-14.8")
        self.assertEqual((t.total, t.last_3f, t.last_1f), ((2, 30.0), None, 14.8))


class RecordTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.horse = Horse.objects.create(club=Club.objects.create(name="見本ホースクラブ"), name="ミナトノヒカリ")

    def post_report(self, body, day=date(2026, 10, 7), report=None):
        data = {"horse": self.horse.pk, "date": day.isoformat(), "kind": "週報", "location": "", "body": body, "note": "", "checked": "on"}
        url = reverse("report_update", args=[report.pk]) if report else reverse("report_create")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        return report or Report.objects.latest("id")

    def test_report_creates_times_and_follows_edits(self):
        report = self.post_report(SENTENCE)
        self.assertEqual(TrainingTime.objects.filter(report=report).count(), 3)
        self.assertTrue(all(t.source == TrainingTime.REPORT for t in TrainingTime.objects.all()))
        # 近況を直すと作り直す、消すと消える
        self.post_report("4日に坂路にて助手が騎乗して追い切りが行われて、54.0-39.7-25.8-12.8を馬なりで計時しました。", report=report)
        self.assertEqual(list(TrainingTime.objects.values_list("splits", flat=True)), ["54.0-39.7-25.8-12.8"])
        report.delete()
        self.assertFalse(TrainingTime.objects.exists())

    def test_saving_again_fixes_a_record_read_the_old_way(self):
        body = "追い切り【CWチップコース】 2026-10-07撮影\n88.4-70.9-55.3-39.8-12.5"
        report = self.post_report(body)
        TrainingTime.objects.update(course="その他", course_text="", workout=False)       # 前の版で入ったもの
        old = TrainingTime.objects.get()
        self.assertTrue(training.flags(old))
        self.post_report(body, report=report)
        t = TrainingTime.objects.get()
        self.assertEqual((t.pk, t.course, t.course_text, t.workout, training.flags(t)), (old.pk, "ウッド", "CWチップコース", True, []))
        self.assertFalse(RaceCandidate.objects.exists() or MoveCandidate.objects.exists())

    def test_same_time_in_a_later_report_is_not_doubled(self):
        self.post_report(SENTENCE)
        self.post_report("先週は、" + SENTENCE[:70] + "でした。", day=date(2026, 10, 14))   # 次の週報が前の時計を繰り返す
        self.assertEqual(TrainingTime.objects.filter(splits="53.8-39.2-25.6-12.9").count(), 1)

    def test_flag_confirm_and_attention(self):
        report = self.post_report("5日に追い切りが行われて、55.0-40.1-26.0-11.9を馬なりで計時しました。")   # コースが無い
        record = TrainingTime.objects.get()
        items = [a for a in attention.items() if a["kind"] == "調教"]
        self.assertEqual(len(items), 1)
        self.assertIn("コースが分かりません", items[0]["detail"])
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk]) + "?tab=trend").content.decode()
        self.assertIn("コースが分かりません", page)
        self.assertNotIn("55.0-40.1-26.0-11.9", page.split('id="training-data"')[1].split("</script>")[0])   # ⚠ はグラフに入れない
        self.client.post(reverse("training_confirm", args=[record.pk]))
        self.assertEqual([a for a in attention.items() if a["kind"] == "調教"], [])
        # 「確認した」は、近況を保存し直しても同じ時計なら引き継ぐ
        self.post_report(report.body, report=report)
        self.assertEqual(TrainingTime.objects.get().checked_splits, "55.0-40.1-26.0-11.9")

    def test_manual_add_edit_delete_and_csv(self):
        url = reverse("training_add", args=[self.horse.pk])
        self.client.post(url, {"date": "2026-10-01", "course": "坂路", "splits": "５２．９ - 38.6 - 25.2 - 12.5", "workout": "on",
                               "rider": "助手", "strength": "馬なり", "partner": ""})
        record = TrainingTime.objects.get()
        self.assertEqual((record.splits, record.source), ("52.9-38.6-25.2-12.5", TrainingTime.MANUAL))
        res = self.client.post(url, {"date": "2026-10-01", "course": "坂路", "splits": "52秒9", "workout": "on"}, follow=True)
        self.assertContains(res, "調教時計を足せませんでした")
        self.client.post(reverse("training_update", args=[record.pk]), {"date": "2026-10-02", "course": "ウッド", "splits": "71.2-55.6-40.3-12.2",
                                                                       "rider": "", "strength": "", "partner": ""})
        record.refresh_from_db()
        self.assertEqual((record.date, record.course, record.workout), (date(2026, 10, 2), "ウッド", False))
        csv = self.client.get(reverse("horse_export", args=["training"]) + f"?horse={self.horse.pk}").content.decode("utf-8-sig")
        self.assertIn("2026-10-02,見本ホースクラブ,ミナトノヒカリ,ウッド,,乗り込み,71.2-55.6-40.3-12.2,5F,71.2,40.3,12.2", csv)
        self.client.post(reverse("training_delete", args=[record.pk]))
        self.assertFalse(TrainingTime.objects.exists())

    def test_trend_tab_chart_and_controls(self):
        self.post_report(SENTENCE)
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk]) + "?tab=trend").content.decode()
        self.assertIn('id="training-chart"', page)
        self.assertIn('id="training-light"', page)
        self.assertIn("乗り込み", page)

    def test_login_required(self):
        self.client.logout()
        self.client.post(reverse("training_add", args=[self.horse.pk]), {"date": "2026-10-01", "course": "坂路", "splits": "52.9-38.6-25.2-12.5"})
        self.assertFalse(TrainingTime.objects.exists())


class RiderPartnerTests(TestCase):
    """騎乗者(「助手」だけ・調教師など)と、牧場の書き方の併せ。文はすべて架空"""
    def one(self, body, day=date(2026, 10, 14)):
        found = training.find_times(body, day)
        self.assertEqual(len(found), 1, body)
        return found[0]

    def test_riders(self):
        cases = [
            ("12日に坂路にて助手が騎乗して、61.8-45.9-30.1-15.0を馬なりで計時しました。", "助手"),
            ("12日に坂路にて調教助手が跨って、61.8-45.9-30.1-15.0を馬なりで計時しました。", "調教助手"),
            ("12日にウッドチップコースにて見本太郎騎手が騎乗して追い切りが行われて、71.9-56.8-41.9-13.1を強めで計時しました。", "見本太郎騎手"),
            ("12日に坂路にて見本調教師が騎乗して、61.8-45.9-30.1-15.0を馬なりで計時しました。", "見本調教師"),
            ("12日に坂路にて、61.8-45.9-30.1-15.0を馬なりで計時しました。", ""),
            # 騎乗・跨るでない「が」(調教師のコメントなど)は騎乗者にしない
            ("見本調教師が見守る中、12日に坂路で61.8-45.9-30.1-15.0を馬なりで計時しました。", ""),
        ]
        for body, rider in cases:
            f = self.one(body)
            self.assertEqual((f.rider, f.strength), (rider, "馬なり" if "馬なり" in body else "強め"), body)

    def test_farm_partners(self):
        f = self.one("12日には屋内ダートでキャンターを乗られた後、坂路で17.4-15.6-14.9を3頭併せの真ん中で計時しました。")
        self.assertEqual((f.course, f.splits, f.partner), ("坂路", "17.4-15.6-14.9", "3頭併せの真ん中"))
        f = self.one("週2日は坂路を乗られており、12日には、坂路を3頭併せで、17.9-14.8-14.4を計時しています。")
        self.assertEqual((f.date, f.course, f.partner), (date(2026, 10, 12), "坂路", "3頭併せ"))
        # 時計より後ろの、別の話の併せは拾わない
        f = self.one("12日に坂路で17.4-15.6-14.9を計時し、来週からは2頭併せの予定です。")
        self.assertEqual(f.partner, "")
        # これまでの書き方は変わらない
        f = self.one("12日にウッドチップコースにて調教助手が跨って3頭併せの大外で追い切りが行われて、70.1-54.6-39.4-11.8を馬なりで計時し、併せた2頭に先着しました。")
        self.assertEqual((f.rider, f.partner), ("調教助手", "3頭併せの大外 先着"))


class RescanTests(TestCase):
    """読み直し: 同じ日・同じ時計の記録を残して中身を直す。「確認した」と、手で切り替えた区分は残す"""
    OLD = "12日に坂路にて助手が騎乗して、61.8-45.9-30.1-22.5を馬なりで計時しました。"   # ラスト1F が遅く ⚠ になる

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.horse = Horse.objects.create(club=Club.objects.create(name="見本ホースクラブ"), name="ミナトノヒカリ")
        self.report = Report.objects.create(horse=self.horse, date=date(2026, 10, 14), kind="週報", body=self.OLD)
        # 前の読み方で入った記録(騎乗者が空、区分は追い切り)
        self.record = TrainingTime.objects.create(horse=self.horse, date=date(2026, 10, 12), course="坂路", course_text="坂路",
                                                  splits="61.8-45.9-30.1-22.5", strength="馬なり", source=TrainingTime.REPORT,
                                                  report=self.report)

    def scan(self, *args):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("scan_reports", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_shows_changes_without_writing(self):
        out = self.scan("--dry-run")
        self.assertIn("~ 時計 2026/10/12", out)
        self.assertIn("直す: 騎乗者 (空) → 助手", out)
        self.assertIn("直す 1", out)
        self.record.refresh_from_db()
        self.assertEqual(self.record.rider, "")

    def test_rescan_updates_in_place_and_keeps_marks(self):
        self.client.post(reverse("training_confirm", args=[self.record.pk]))
        self.client.post(reverse("training_workout", args=[self.record.pk]))      # 手で「乗り込み」に
        self.scan()
        record = TrainingTime.objects.get()
        self.assertEqual(record.pk, self.record.pk)                                # 作り直さず、同じ記録を直す
        self.assertEqual((record.rider, record.workout, record.workout_manual, record.checked_splits),
                         ("助手", False, True, "61.8-45.9-30.1-22.5"))
        self.assertIn("= 時計 2026/10/12", self.scan("--dry-run"))                  # 2回目は変わらない
        # 近況の保存(画面)でも、手で決めた区分と「確認した」は残る
        data = {"horse": self.horse.pk, "date": "2026-10-14", "kind": "週報", "location": "", "body": self.OLD, "note": "", "checked": "on"}
        self.client.post(reverse("report_update", args=[self.report.pk]), data)
        record.refresh_from_db()
        self.assertEqual((record.workout, record.checked_splits), (False, "61.8-45.9-30.1-22.5"))

    def test_rescan_resets_workout_unless_manual(self):
        self.record.workout = False                                                # 前の読み方の区分(手で変えていない)
        self.record.save()
        self.assertIn("区分 乗り込み → 追い切り", self.scan("--dry-run"))
        self.scan()
        self.record.refresh_from_db()
        self.assertTrue(self.record.workout)

    def test_removed_and_added(self):
        self.report.body = "13日に坂路にて助手が騎乗して、60.9-44.8-29.6-14.7を馬なりで計時しました。"
        self.report.save()
        out = self.scan("--dry-run")
        self.assertIn("- 時計 2026/10/12", out)
        self.assertIn("+ 時計 2026/10/13", out)
        self.scan()
        self.assertEqual(list(TrainingTime.objects.values_list("splits", flat=True)), ["60.9-44.8-29.6-14.7"])

    def test_dry_run_does_not_double_count_repeated_times(self):
        TrainingTime.objects.all().delete()
        later = Report.objects.create(horse=self.horse, date=date(2026, 10, 21), kind="週報", body="先週は、" + self.OLD)
        out = self.scan("--dry-run")
        self.assertIn("+ 時計 2026/10/12", out)
        self.assertIn("・ 時計 2026/10/12", out)
        self.scan()
        self.assertEqual(TrainingTime.objects.get().report, self.report)
        self.assertTrue(later.pk)

    def test_workout_toggle_view(self):
        manual = TrainingTime.objects.create(horse=self.horse, date=date(2026, 10, 1), course="坂路", splits="52.9-38.6-25.2-12.5")
        res = self.client.get(reverse("horse_detail", args=[self.horse.pk]) + "?tab=trend")
        self.assertContains(res, reverse("training_workout", args=[manual.pk]))
        self.assertContains(res, "乗り込みにする")
        self.client.post(reverse("training_workout", args=[manual.pk]))
        manual.refresh_from_db()
        self.assertFalse(manual.workout)
        self.client.post(reverse("training_workout", args=[manual.pk]))
        manual.refresh_from_db()
        self.assertTrue(manual.workout)
        self.client.logout()
        self.client.post(reverse("training_workout", args=[manual.pk]))
        manual.refresh_from_db()
        self.assertTrue(manual.workout)


class DuplicateReportTests(TestCase):
    def test_lists_groups_without_deleting(self):
        from io import StringIO
        from django.core.management import call_command
        club = Club.objects.create(name="見本ホースクラブ")
        a = Horse.objects.create(club=club, name="ミナトノヒカリ")
        b = Horse.objects.create(club=club, name="サンプルスター")
        day = date(2026, 10, 14)
        Report.objects.create(horse=a, date=day, body="坂路で乗られています。\r\n")
        Report.objects.create(horse=a, date=day, body="坂路で乗られています。", kind="調教時計")   # 改行の違いは同じとみなす
        Report.objects.create(horse=a, date=day, body="坂路で乗られています。")
        Report.objects.create(horse=a, date=day, body="別の本文です。")
        Report.objects.create(horse=a, date=day + timedelta(days=1), body="坂路で乗られています。")   # 日付が違う
        Report.objects.create(horse=b, date=day, body="坂路で乗られています。")                     # 馬が違う
        Report.objects.create(horse=b, date=day, body="")
        Report.objects.create(horse=b, date=day, body="")                                          # 空の本文は比べない
        out = StringIO()
        call_command("find_duplicate_reports", stdout=out)
        text = out.getvalue()
        self.assertIn("ミナトノヒカリ 2026/10/14: 3件", text)
        self.assertIn("1組・3件", text)
        self.assertNotIn("サンプルスター", text)
        self.assertNotIn("乗られています", text)                                                     # 本文は出さない
        self.assertEqual(Report.objects.count(), 8)

    def test_none(self):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("find_duplicate_reports", stdout=out)
        self.assertIn("ありません", out.getvalue())
