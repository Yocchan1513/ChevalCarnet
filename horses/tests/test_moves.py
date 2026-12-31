"""移動の候補(horses/moves.py)。場所・文はすべて架空で、書き方だけを本物に似せた。"""
from datetime import date, timedelta

from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from horses import moves, timeline
from horses.forms import scan_report_extras
from horses.models import Event, MoveCandidate, Report

from .test_phase3 import Base

DAY = date(2026, 11, 18)


def found(body, on=DAY):
    return [(m["date"].isoformat(), m["verb"], m["place"], m["planned"]) for m in moves.find_moves(body, on)]


class FindTests(Base):
    def test_done(self):
        for body, want in (
            ("見本ヒルズで調整されて、14日の検疫で美浦・見本厩舎に入厩しました。", ("2026-11-14", "入厩", "美浦・見本厩舎", False)),
            ("放牧に出る事になり、15日に見本ヒルズへ移動しました。到着後も変わりありません。", ("2026-11-15", "移動", "見本ヒルズ", False)),
            ("16日に美浦トレセンを出発して、17日に北海道見本町の見本共同育成場へ移動しました。", ("2026-11-17", "移動", "見本共同育成場", False)),
            ("11月5日に見本町のSample Village に移動した。", ("2026-11-05", "移動", "Sample Village", False)),
            ("合格後、11月12日（木）にSAMPLEへ移動し、乗り込みを開始しています。", ("2026-11-12", "移動", "SAMPLE", False)),
            ("なお、17日に見本馬事センターへ放牧に出ています。", ("2026-11-17", "放牧", "見本馬事センター", False)),
            ("8日に放牧へ出た後は、10日まで曳き運動を行いました。", ("2026-11-08", "放牧", "", False)),
            ("25日に見本牧場へ移動しました。", ("2026-10-25", "移動", "見本牧場", False)),
            ("引き続き、見本第二分場で過ごし、9日に同第一分場へ移動した。", ("2026-11-09", "移動", "", False)),
            ("昨日無事に見本ヒルズへ到着しております。", ("2026-11-17", "到着", "見本ヒルズ", False)),
            ("11月2日に美浦・見本厩舎へと入厩しています。明日、試験を受ける予定です。", ("2026-11-02", "入厩", "美浦・見本厩舎", False)),
            ("本日の検疫で美浦・見本厩舎へ帰厩しました。目標は年明けの予定です。", ("2026-11-18", "帰厩", "美浦・見本厩舎", False)),
            ("第二分場で過ごし、11月21日に見本町東の見本第一分場へ移動した。", ("2026-11-21", "移動", "見本第一分場", False)),
            ("12日の検疫で帰厩しました。", ("2026-11-12", "帰厩", "", False)),
        ):
            self.assertEqual(found(body), [want], body)
        self.assertEqual(found("12月25日に見本牧場へ移動しました。", date(2027, 1, 13)), [("2026-12-25", "移動", "見本牧場", False)])

    def test_planned(self):
        for body, want in (
            ("19日の検疫で栗東・見本厩舎に入厩する予定です。", ("2026-11-19", "入厩", "栗東・見本厩舎", True)),
            ("12月2日の検疫で帰厩します。", ("2026-12-02", "帰厩", "", True)),
            ("明日放牧に出して見本ヒルズで乗り込んでもらおうと思います。", ("2026-11-19", "放牧", "", True)),
            ("3日に見本ヒルズへ移動することになりました。", ("2026-12-03", "移動", "見本ヒルズ", True)),
        ):
            self.assertEqual(found(body), [want], body)

    def test_not_moves(self):
        for body in ("11月11日からは、さらに広い放牧地へ移動しています。", "5日には、半周した後、練習場へ移動して試験を受けました。",
                     "5日に練習場へ移動して試験を受けました。", "12日に東京競馬場へ移動しました。", "来週の本州への移動を予定しています。",
                     "見本1(移動日11月1日)は見本牧場へ移動しました。", "10日に入厩する予定でしたが、延期になりました。",
                     "8月下旬に外厩へ移動する予定です。", "3日に坂路で追い切りました。", "9月1日に見本牧場へ移動しました。",
                     "14時に放牧を開始しています。"):
            self.assertEqual(found(body), [], body)

    def test_same_day_is_one(self):
        body = "10日に見本牧場へ移動しました。場長は「10日にこちらへ到着しています」とのこと。昨日乗り出しました。"
        self.assertEqual(found(body), [("2026-11-10", "移動", "見本牧場", False)])


class CandidateTests(Base):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()

    def day(self, ago):
        return self.today - timedelta(days=ago)

    def report(self, ago, body="", location="", horse=None):
        r = Report.objects.create(horse=horse or self.horse, date=self.day(ago), kind="週報", location=location, body=body)
        scan_report_extras(r)
        return r

    def moved(self, ago, text="見本ヒルズへ放牧に出ました"):
        d = self.day(ago)
        return f"{d.month}月{d.day}日に{text}。"

    def steps(self):
        return [(n.kind, n.date, n.title) for n in timeline.build(self.horse, self.today, group="move", order="old")]

    def stable_then_farm(self):
        self.horse.change_status("入厩", self.day(40))
        self.report(40, "見本", "美浦トレセン")
        return self.report(3, self.moved(6), "見本ヒルズ")

    def test_apply_corrects_the_timeline(self):
        self.stable_then_farm()
        before = self.steps()
        self.assertEqual(before[-1], ("放牧", self.day(3), "見本ヒルズ"))
        cand = MoveCandidate.objects.get()
        self.assertEqual((cand.kind, cand.date, cand.place, cand.planned), ("放牧", self.day(6), "見本ヒルズ", False))
        page = self.client.get(reverse("attention_list"))
        self.assertContains(page, "反映して馬も更新")
        self.client.post(reverse("move_apply", args=[cand.pk]))
        self.assertEqual(self.steps(), before[:-1] + [("放牧", self.day(6), "見本ヒルズ")])
        self.horse.refresh_from_db()
        self.assertEqual((self.horse.status, self.horse.location), ("入厩", ""))         # 馬は選んだ時だけ変える
        self.assertNotContains(self.client.get(reverse("attention_list")), "反映して馬も更新")

    def test_apply_with_horse(self):
        report = self.stable_then_farm()
        self.client.post(reverse("move_apply", args=[MoveCandidate.objects.get().pk]), {"horse": "1"})
        self.horse.refresh_from_db()
        self.assertEqual((self.horse.status, self.horse.location), ("放牧中", "見本ヒルズ"))
        change = self.horse.status_changes.last()
        self.assertEqual((change.to_status, change.date, change.report), ("放牧中", self.day(6), report))
        self.assertEqual([k for k, *_ in self.steps()], ["入厩", "放牧"])

    def test_ignore_keeps_the_timeline_and_does_not_come_back(self):
        report = self.stable_then_farm()
        before = self.steps()
        self.client.post(reverse("move_ignore", args=[MoveCandidate.objects.get().pk]))
        self.assertEqual(self.steps(), before)
        scan_report_extras(report)
        self.report(1, self.moved(6), "見本ヒルズ")
        self.assertEqual(MoveCandidate.objects.count(), 1)

    def test_status_changed_before_the_move(self):
        """「放牧に出します」でステータスを変えたあと、実際に移った日が分かる"""
        self.horse.change_status("入厩", self.day(40))
        self.horse.change_status("放牧中", self.day(9))
        self.report(8, "見本", "美浦トレセン")
        self.report(3, self.moved(7), "見本ヒルズ")
        moves.apply(MoveCandidate.objects.get())
        self.assertEqual(self.steps(), [("入厩", self.day(40), ""), ("放牧", self.day(7), "見本ヒルズ")])

    def test_source_report_still_has_the_old_place(self):
        self.report(40, "見本", "見本ヒルズ")
        self.report(3, self.moved(4, "美浦・見本厩舎へ入厩しました"), "見本ヒルズ")
        cand = MoveCandidate.objects.get()
        self.assertEqual((cand.kind, cand.place), ("入厩", "美浦・見本厩舎"))
        moves.apply(cand)
        self.assertEqual(self.steps(), [("入厩", self.day(4), "美浦・見本厩舎")])

    def test_farm_to_farm(self):
        self.report(40, "見本", "見本牧場")
        self.report(3, self.moved(5, "見本ヒルズへ移動しました"), "見本ヒルズ")
        self.assertEqual(self.steps(), [])
        cand = MoveCandidate.objects.get()
        self.assertEqual(moves.suggestion(self.horse, cand.kind, cand.place, cand.date, cand.report), {"status": "", "location": "見本ヒルズ"})
        moves.apply(cand)
        self.assertEqual(self.steps(), [("移動", self.day(5), "見本ヒルズ")])

    def test_merge_and_return(self):
        self.report(60, "見本", "美浦トレセン")
        self.report(50, "見本", "見本ヒルズ")
        self.report(4, self.moved(5, "帰厩しました"), "")
        self.report(3, self.moved(5, "美浦・見本厩舎へ入厩しました"), "美浦・見本厩舎")
        cand = MoveCandidate.objects.get()
        self.assertEqual((cand.kind, cand.place), ("帰厩", "美浦・見本厩舎"))

    def test_nothing_new(self):
        """歩みがもう同じ日付・場所で、馬も合っている時は出さない"""
        self.horse.change_status("入厩", self.day(40))
        self.report(40, "見本", "美浦トレセン")
        self.horse.change_status("放牧中", self.day(5))
        self.report(5, self.moved(5), "見本ヒルズ")
        self.assertEqual(MoveCandidate.objects.count(), 0)

    def test_older_move_does_not_offer_the_horse(self):
        self.stable_then_farm()
        self.report(1, "見本", "美浦トレセン")
        cand = MoveCandidate.objects.get()
        self.assertEqual(moves.suggestion(self.horse, cand.kind, cand.place, cand.date, cand.report), {"status": "", "location": ""})

    def test_planned_goes_to_outlook(self):
        d = self.today + timedelta(days=2)
        report = self.report(0, f"{d.month}月{d.day}日の検疫で美浦・見本厩舎に入厩する予定です。", "見本ヒルズ")
        cand = MoveCandidate.objects.get()
        self.assertTrue(cand.planned)
        self.assertEqual(self.steps(), [])
        page = self.client.get(reverse("attention_list"))
        url = reverse("event_create") + f"?report={report.pk}&move={cand.pk}"
        self.assertContains(page, url.replace("&", "&amp;"))
        self.assertNotContains(page, "歩みに反映")
        self.assertContains(self.client.get(url), "美浦・見本厩舎へ入厩")
        self.client.post(url, {"kind": "復帰", "horse": self.horse.pk, "title": "入厩", "date": d.isoformat(), "memo": ""})
        self.assertEqual(Event.objects.get().report, report)
        cand.refresh_from_db()
        self.assertEqual(cand.status, MoveCandidate.DONE)
        self.assertEqual([k for k, *_ in self.steps()], [])
        self.assertEqual(self.client.post(reverse("move_apply", args=[cand.pk])).status_code, 404)

    def test_past_plan_is_not_shown(self):
        cand = MoveCandidate.objects.create(horse=self.horse, report=self.report(9, "見本"), kind="入厩", date=self.day(1), planned=True)
        self.assertNotContains(self.client.get(reverse("attention_list")), reverse("move_ignore", args=[cand.pk]))

    def test_edit_form_and_remove(self):
        self.stable_then_farm()
        cand = MoveCandidate.objects.get()
        url = reverse("move_update", args=[cand.pk])
        self.assertContains(self.client.get(url), "見本ヒルズ")
        data = {"date": self.day(7).isoformat(), "kind": "放牧", "place": "別の牧場", "new_status": "休養"}
        self.assertContains(self.client.post(url, {**data, "date": (self.today + timedelta(days=1)).isoformat()}), "これから")
        self.assertRedirects(self.client.post(url, data), reverse("horse_detail", args=[self.horse.pk]) + "?tab=timeline")
        self.assertEqual(self.steps()[-1], ("放牧", self.day(7), "別の牧場"))
        self.horse.refresh_from_db()
        self.assertEqual((self.horse.status, self.horse.location), ("休養", ""))
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk]) + "?tab=timeline")
        self.assertContains(page, "歩みから外す")
        self.client.post(reverse("move_ignore", args=[cand.pk]))
        self.assertNotIn("別の牧場", [t for *_, t in self.steps()])

    def test_rescan_edit_and_command(self):
        from io import StringIO
        report = self.stable_then_farm()
        report.body = "移動はありません。"
        report.save()
        scan_report_extras(report)
        self.assertEqual(MoveCandidate.objects.count(), 0)
        Report.objects.filter(pk=report.pk).update(body=self.moved(6))
        out = StringIO()
        call_command("scan_reports", "--dry-run", stdout=out)
        self.assertIn("候補を作る", out.getvalue())
        self.assertEqual(MoveCandidate.objects.count(), 0)
        call_command("scan_reports", stdout=StringIO())
        call_command("scan_reports", stdout=StringIO())
        self.assertEqual(MoveCandidate.objects.count(), 1)
