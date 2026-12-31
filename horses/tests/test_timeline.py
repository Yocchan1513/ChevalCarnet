"""愛馬の歩み(horses/timeline.py)。馬名・場所・文は架空。"""
from datetime import date, timedelta

from django.urls import reverse
from django.utils import timezone

from horses import timeline
from horses.models import Event, HorseStatusChange, Photo, Race, RaceCandidate, Report, TimelineEntry

from .test_phase3 import Base

TODAY = date(2026, 12, 23)


class TimelineTests(Base):
    def report(self, day, location, kind="週報"):
        return Report.objects.create(horse=self.horse, date=day, location=location, kind=kind, body="見本の近況です。")

    def change(self, day, to, **kwargs):
        return HorseStatusChange.objects.create(horse=self.horse, date=day, to_status=to, **kwargs)

    def race(self, day, kind=Race.RESULT, **kwargs):
        if kind == Race.RESULT:
            kwargs.setdefault("finish", 5)
        return Race.objects.create(horse=self.horse, date=day, kind=kind, venue="東京", **kwargs)

    def kinds(self, **kwargs):
        return [(n.kind, n.date) for n in timeline.build(self.horse, TODAY, order="old", **kwargs)]

    def test_moves_from_reports(self):
        d = lambda m, n: date(2026, m, n)
        self.report(d(1, 10), "見本育成牧場")            # 育成牧場にいるだけ
        self.report(d(3, 1), "栗東トレセン")
        self.report(d(3, 8), "栗東トレセン")
        self.report(d(4, 1), "見本育成牧場")
        self.report(d(4, 8), "サンプルトレーニングセンター")       # 民間の施設。放牧のまま
        self.report(d(4, 12), "栗東近郊の牧場")
        self.report(d(5, 1), "栗東トレセン")
        self.report(d(5, 5), "東京競馬場", kind="レース結果")     # 競馬場は放牧ではない
        self.assertEqual(self.kinds(), [("入厩", d(3, 1)), ("放牧", d(4, 1)), ("帰厩", d(5, 1))])

    def test_status_and_report_are_one_move(self):
        d = lambda n: date(2026, 6, n)
        self.race(d(1))
        source = self.report(d(5), "栗東トレセン")
        self.change(d(5), "放牧中", report=source)
        self.report(d(12), "見本育成牧場")
        nodes = [n for n in timeline.build(self.horse, TODAY, "move", "old")]
        self.assertEqual([(n.kind, n.date, n.title) for n in nodes], [("放牧", d(5), "見本育成牧場")])

    def test_not_a_return_while_waiting_to_leave(self):
        d = lambda n: date(2026, 6, n)
        self.race(d(1))
        self.change(d(3), "休養")
        self.report(d(5), "美浦・見本厩舎")          # まだ厩舎にいる
        self.report(d(9), "見本馬事センター")
        self.report(d(25), "美浦TC")
        nodes = timeline.build(self.horse, TODAY, "move", "old")
        self.assertEqual([(n.kind, n.date, n.title) for n in nodes], [("放牧", d(3), "見本馬事センター"), ("帰厩", d(25), "美浦TC")])

    def test_race_result(self):
        d = lambda n: date(2026, 9, n)
        self.race(d(1), outcome="出走取消", finish=None)
        self.race(d(10), finish=2, field_size=16, distance=1600, surface="芝", weight_kg=450)
        self.race(d(20), finish=1, weight_kg=446)
        cancelled, first, win = timeline.build(self.horse, TODAY, "race", "old")
        self.assertEqual(cancelled.tags, ["出走取消"])
        self.assertEqual((first.title, first.tags, first.lines), ("東京 芝1600m", ["2着(16頭)", "初出走"], ["馬体重 450kg"]))
        self.assertEqual((win.tags, win.lines), (["1着", "初勝利"], ["馬体重 446kg(−4)"]))

    def test_plan_confirmed_result(self):
        run, known, fixed = date(2027, 1, 10), date(2026, 12, 1), date(2026, 12, 20)
        plan = self.race(run, Race.PLAN, planned_on=known)
        self.assertEqual(self.kinds(), [("出走予定", run)])
        plan.confirmed_on = fixed
        plan.save()
        self.assertEqual(self.kinds(), [("出走予定", known), ("出走確定", run)])
        self.race(run)
        self.assertEqual(self.kinds(), [("出走予定", known), ("出走確定", fixed), ("出走結果", run)])

    def test_next_and_manual_and_filters(self):
        later = date(2027, 2, 20)
        Event.objects.create(kind="目標", title="見本の目標", when_text="2027年2月中旬", date=later, horse=self.horse)
        report = self.report(date(2026, 12, 20), "")
        RaceCandidate.objects.create(horse=self.horse, report=report, date=date(2027, 1, 17), venue="中山", surface="芝", distance=1800)
        RaceCandidate.objects.create(horse=self.horse, report=report, date=date(2027, 1, 18), status=RaceCandidate.IGNORED)
        TimelineEntry.objects.create(horse=self.horse, date=date(2026, 1, 1), kind="その他", title="ゲート試験")
        self.change(date(2026, 2, 1), "引退", reason="見本")
        self.assertEqual([k for k, _ in self.kinds()], ["その他", "引退", "次走想定", "次走想定"])
        self.assertEqual([k for k, _ in self.kinds(group="race")], ["次走想定", "次走想定"])
        self.assertEqual([k for k, _ in self.kinds(group="other")], ["その他", "引退"])
        old, new = (timeline.build(self.horse, TODAY, order=o) for o in ("old", "new"))
        self.assertEqual([n.date for n in old], [n.date for n in new][::-1])
        for nodes in (old, new):
            self.assertEqual([n.divider for n in nodes], [False, False, True, False])

    def test_page_confirm_and_manual_edit(self):
        today = timezone.localdate()
        url = reverse("horse_detail", args=[self.horse.pk]) + "?tab=timeline"
        self.assertContains(self.client.get(url), "まだ歩みはありません")
        plan = self.race(today + timedelta(days=5), Race.PLAN)
        page = self.client.get(url)
        self.assertContains(page, "出走確定にする")
        self.assertContains(page, 'class="badge tl-badge">出走予定')
        res = self.client.post(reverse("race_confirm", args=[plan.pk]), {"next": url})
        self.assertRedirects(res, url)
        plan.refresh_from_db()
        self.assertEqual(plan.confirmed_on, today)
        self.assertNotContains(self.client.get(url), "出走確定にする")
        self.client.post(reverse("timeline_add", args=[self.horse.pk]), {"date": "2026-10-01", "kind": "放牧", "title": "見本牧場"})
        entry = TimelineEntry.objects.get()
        self.assertEqual(entry.horse, self.horse)
        self.client.post(reverse("timeline_update", args=[entry.pk]), {"date": "2026-10-02", "kind": "放牧", "title": "別の牧場"})
        self.assertContains(self.client.get(url + "&group=move&order=old"), "別の牧場")
        self.assertRedirects(self.client.post(reverse("timeline_delete", args=[entry.pk])), url)
        self.assertEqual(TimelineEntry.objects.count(), 0)
        self.assertEqual(self.client.get(reverse("timeline_add", args=[99999])).status_code, 404)

    def test_planned_on_is_filled_on_create(self):
        today = timezone.localdate()
        data = {"horse": self.horse.pk, "kind": "plan", "circuit": "jra", "date": str(today + timedelta(days=9)), "outcome": "完走"}
        self.client.post(reverse("race_create"), data)
        self.assertEqual(Race.objects.get().planned_on, today)
        self.client.post(reverse("race_create"), {**data, "kind": "result", "date": str(today), "finish": 3, "confirmed_on": str(today)})
        result = Race.objects.get(kind="result")
        self.assertEqual((result.planned_on, result.confirmed_on), (None, None))

    def photo(self, day=None, report=None):
        return Photo.objects.create(horse=self.horse, image="photos/x.jpg", taken_on=day, report=report)

    def test_photos_near_events_and_by_month(self):
        d = lambda m, n: date(2026, m, n)
        self.race(d(6, 1))
        TimelineEntry.objects.create(horse=self.horse, date=d(6, 5), kind="その他", title="見本")
        self.race(d(12, 26), Race.PLAN)
        near = [self.photo(d(6, 3)), self.photo(d(5, 25))]                   # 6/3 は同じ近さ → 出走結果
        entry = self.photo(d(6, 12))
        by_report = self.photo(report=self.report(d(9, 2), ""))
        month = [self.photo(d(9, 20)), self.photo(d(9, 28)), self.photo(d(12, 22))]
        self.photo()                                                          # 日付が分からない
        nodes = timeline.build(self.horse, TODAY, order="old")
        got = [(n.kind, n.date, [p.pk for p in n.photos]) for n in nodes]
        self.assertEqual(got, [("出走結果", d(6, 1), [near[1].pk, near[0].pk]), ("その他", d(6, 5), [entry.pk]),
                               ("写真", d(9, 28), [by_report.pk, month[0].pk, month[1].pk]), ("写真", d(12, 22), [month[2].pk]),
                               ("出走予定", d(12, 26), [])])
        self.assertEqual([n.when for n in nodes if n.kind == "写真"], ["2026/09", "2026/12"])
        self.assertEqual([n.kind for n in timeline.build(self.horse, TODAY, "photo", "old")], ["出走結果", "その他", "写真", "写真"])
        self.assertEqual([len(n.photos) for n in timeline.build(self.horse, TODAY, "race", "old")], [2, 0])

    def test_photo_page(self):
        url = reverse("horse_detail", args=[self.horse.pk]) + "?tab=timeline&group=photo"
        self.assertContains(self.client.get(url), "この種別の歩みはありません")
        for n in range(1, 6):
            self.photo(date(2026, 3, n))
        page = self.client.get(url)
        self.assertContains(page, "ほか2枚")
        html = page.content.decode().split('class="timeline"')[1].split("</ol>")[0]
        self.assertEqual((html.count("<img"), html.count('loading="lazy"'), html.count("data-lb-item")), (3, 3, 5))

    def test_photo_queries_do_not_grow(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def count():
            with CaptureQueriesContext(connection) as q:
                timeline.build(self.horse, TODAY)
            return len(q)
        self.photo(report=self.report(date(2026, 3, 1), ""))
        before = count()
        for n in range(1, 25):
            self.photo(report=self.report(date(2026, 4, n), ""))
        self.assertEqual(count(), before)

    def test_photo_links_match_the_shared_part(self):
        """速さのために組み立てた属性が、ほかの画面の部品(_lb_attrs.html)と同じ。文字はエスケープする"""
        import re

        from django.template.loader import render_to_string
        for caption in ("見本の<b>\"説明\"", ""):
            p = Photo.objects.create(horse=self.horse, image="photos/x.jpg", taken_on=date(2026, 3, 1), taken_at="見本牧場", caption=caption, variants=2)
            node = timeline.Node(p.taken_on, "写真", photos=[p])
            want = dict(re.findall(r'(data-[\w-]+)="([^"]*)"', render_to_string("horses/_lb_attrs.html", {"photo": p})))
            html = str(node.photo_links())
            got = dict(re.findall(r'(data-[\w-]+)="([^"]*)"', html))
            self.assertEqual({k: got[k].strip() for k in want}, {k: v.strip() for k, v in want.items()})
            self.assertIn(f'src="{p.small_url}"', html)
            self.assertIn(f'href="{p.large_url}"', html)
            self.assertNotIn("<b>", html)
