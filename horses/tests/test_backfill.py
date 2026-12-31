"""本番で使い始めて気づいた点: 厩舎の所属、ステータスの並び、過去の近況のまとめ入力、写真リンクと hx-boost、フォームの見た目。"""
import re
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from horses.forms import EventForm, HorseForm, ReportForm
from horses.models import HORSE_STATUSES, Club, Event, Horse, NotificationLog, Photo, Report


class Base(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club = Club.objects.create(name="見本ホースクラブ")
        self.horse = Horse.objects.create(club=self.club, name="ミナトノヒカリ", sex="牡", stable="見本厩舎", status="入厩")


class StableAreaTests(Base):
    def test_labels(self):
        h = self.horse
        self.assertEqual(h.stable_label(), "見本厩舎")                 # 既存の馬(未定)は今と同じ
        h.stable_area = "美浦"
        self.assertEqual(h.stable_label(), "美浦 見本厩舎")
        h.stable_area = "栗東"
        self.assertEqual(h.stable_label(), "栗東 見本厩舎")
        h.stable_area, h.stable_track = "地方", "大井"
        self.assertEqual(h.stable_label(), "大井 見本厩舎")
        h.stable_track = ""
        self.assertEqual(h.stable_label(), "地方 見本厩舎")
        h.stable = ""
        self.assertEqual(h.stable_label(), "")

    def test_default_is_undecided(self):
        self.assertEqual(Horse.objects.get(pk=self.horse.pk).stable_area, "")
        choices = HorseForm().fields["stable_area"].choices
        self.assertEqual(choices[0], ("", "未定"))
        self.assertEqual([c[0] for c in choices], ["", "美浦", "栗東", "地方"])

    def test_track_is_kept_only_for_local(self):
        data = {"club": self.club.pk, "name": "X", "shares": 1, "status": "育成中", "is_active": "on",
                "stable": "見本厩舎", "stable_area": "美浦", "stable_track": "大井"}
        form = HorseForm(data)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().stable_track, "")
        form = HorseForm(dict(data, stable_area="地方"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().stable_label(), "大井 見本厩舎")

    def test_detail_badge_and_info_table(self):
        self.horse.stable_area = "栗東"
        self.horse.save()
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        self.assertIn('<span class="badge stable">栗東 見本厩舎', page)
        self.assertIn("<td>栗東 見本厩舎</td>", page)


class StatusTests(Base):
    def test_order_and_default(self):
        self.assertEqual(HORSE_STATUSES, ["育成中", "入厩", "デビュー予定", "出走済み", "放牧中", "休養", "乗り出し間近", "乗り出し再開", "引退", "出資終了"])
        self.assertEqual(HorseForm().initial.get("status", HorseForm().fields["status"].initial), "育成中")
        self.assertEqual(Horse.objects.create(club=self.club, name="新馬").status, "育成中")

    def test_existing_status_is_kept(self):
        self.assertEqual(Horse.objects.get(pk=self.horse.pk).status, "入厩")


class BackfillOrderTests(Base):
    """過去の近況をさかのぼって登録しても、登録した順ではなく近況の日付どおりに並ぶ"""

    def setUp(self):
        super().setUp()
        self.other = Horse.objects.create(club=self.club, name="ソラノカナタ", sex="牡")
        # 新しい日付から先に登録し、そのあと過去の分をさかのぼって入れる
        self.new = Report.objects.create(horse=self.horse, date=date(2026, 10, 20), kind="週報", body="新しい", checked=True)
        self.old = Report.objects.create(horse=self.horse, date=date(2026, 9, 1), kind="月報", body="過去", checked=True)
        self.other_r = Report.objects.create(horse=self.other, date=date(2026, 10, 10), kind="週報", body="他の馬", checked=True)

    def test_last_update_is_latest_date_not_last_registered(self):
        page = self.client.get(reverse("home"), {"view": "table"}).content.decode()
        self.assertIn('<td data-label="最終更新">2026/10/20</td>', page)
        self.assertNotIn('<td data-label="最終更新">09/01</td>', page)

    def test_feed_card_shows_latest_by_date_and_sorts_by_date(self):
        page = self.client.get(reverse("report_list")).content.decode()
        self.assertIn("10/20 更新", page)
        self.assertLess(page.index("ミナトノヒカリ"), page.index("ソラノカナタ"))     # 10/20 の馬が先
        old = self.client.get(reverse("report_list"), {"sort": "old"}).content.decode()
        self.assertLess(old.index("ソラノカナタ"), old.index("ミナトノヒカリ"))
        # 開いた中の近況も日付の新しい順
        self.assertLess(page.index("新しい"), page.index("過去"))

    def test_same_date_later_registration_comes_first(self):
        Report.objects.create(horse=self.other, date=date(2026, 10, 20), kind="週報", body="同じ日・後から登録")
        page = self.client.get(reverse("report_list")).content.decode()
        self.assertLess(page.index("ソラノカナタ"), page.index("ミナトノヒカリ"))
        same = Report.objects.create(horse=self.horse, date=date(2026, 10, 20), kind="週報", body="同じ日2")
        self.assertEqual(list(self.horse.reports.all()[:2]), [same, self.new])

    def test_timeline_and_detail_tab_are_by_date(self):
        tl = self.client.get(reverse("report_list"), {"view": "timeline"}).content.decode()
        self.assertLess(tl.index("新しい"), tl.index("他の馬"))
        self.assertLess(tl.index("他の馬"), tl.index("過去"))
        detail = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        self.assertLess(detail.index("新しい"), detail.index("過去"))

    def test_photos_by_taken_on_then_report_date(self):
        def photo(**kw):
            return Photo.objects.create(horse=self.horse, image="photos/x.jpg", **kw)
        p_new = photo(taken_on=date(2026, 10, 18))
        p_old_report = photo(report=self.old)                    # 撮影日なし → 近況の日付(9/1)
        p_mid = photo(taken_on=date(2026, 9, 15))
        p_none = photo()                                         # どちらも無い → 最後
        self.assertEqual(list(self.horse.photos.all()), [p_new, p_mid, p_old_report, p_none])


class PastReportEntryTests(Base):
    def test_form_defaults_do_not_overwrite_current_state(self):
        form = self.client.get(reverse("report_create"), {"horse": self.horse.pk}).context["form"]
        self.assertTrue(form.initial["checked"])                 # 確認済みが初期値(未確認の赤い表示にならない)
        self.assertEqual(form["new_status"].value() or "", "")   # ステータスは「変更しない」
        self.assertFalse(form["update_location"].value())

    def test_registering_past_report_keeps_status_and_sends_nothing(self):
        with mock.patch("horses.discord.post_discord") as post, mock.patch("horses.notify.deliver") as deliver:
            res = self.client.post(reverse("report_create"), {
                "horse": self.horse.pk, "date": "2025-04-01", "kind": "月報", "location": "昔の牧場",
                "body": "1年半前の近況", "checked": "on", "new_status": ""})
        self.assertEqual(res.status_code, 302)
        post.assert_not_called()
        deliver.assert_not_called()
        self.assertEqual(NotificationLog.objects.count(), 0)
        h = Horse.objects.get(pk=self.horse.pk)
        self.assertEqual((h.status, h.location), ("入厩", ""))
        r = Report.objects.get(body="1年半前の近況")
        self.assertTrue(r.checked)
        feed = self.client.get(reverse("report_list")).content.decode()
        self.assertNotIn('class="badge unchecked"', feed)


class NeverCheckedTests(Base):
    def test_never_checked_is_muted_and_stale_is_red(self):
        page = self.client.get(reverse("home"), {"view": "table"}).content.decode()
        self.assertIn('class="muted">未確認</td>', page)
        self.assertNotIn("icon-triangle-alert warn", page.split("最終確認から")[0])
        self.horse.last_checked_at = timezone.now() - timedelta(days=20)
        self.horse.save()
        page = self.client.get(reverse("home"), {"view": "table"}).content.decode()
        self.assertIn('class="stale">', page)
        self.assertIn("icon-triangle-alert warn", page)
        detail = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        self.assertIn('<td class="stale">', detail)
        self.horse.last_checked_at = None
        self.horse.save()
        detail = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        self.assertIn('<td class="muted">未確認</td>', detail)


class BoostTests(Base):
    """画像・PDF・ZIP へのリンクは hx-boost の対象外(アドレスバーが画像のURLにならない)"""

    def test_file_links_are_not_boosted(self):
        r = Report.objects.create(horse=self.horse, date=date(2026, 10, 1), body="x")
        for i in range(2):
            Photo.objects.create(horse=self.horse, report=r, image=f"photos/{i}.jpg", taken_on=date(2026, 10, 1))
        pages = [self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode(),
                 self.client.get(reverse("report_list")).content.decode(),
                 self.client.get(reverse("photo_edit", args=[Photo.objects.first().pk])).content.decode()]
        links = [tag for page in pages for tag in re.findall(r"<a [^>]*href=\"[^\"]*/photos/\d+/(?:full\.jpg|thumb\.jpg|large\.webp|small\.webp)[^\"]*\"[^>]*>", page)]
        self.assertGreaterEqual(len(links), 4)
        for tag in links:
            self.assertIn('hx-boost="false"', tag)

    def test_scripts_are_loaded_once_from_base(self):
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        self.assertEqual(page.count("core/gallery."), 1)
        self.assertEqual(page.count("core/feed."), 1)

    def test_backup_links(self):
        page = self.client.get(reverse("more")).content.decode()
        self.assertRegex(page, r'href="/backup/export/"[^>]*hx-boost="false"')
        self.assertRegex(page, r'<form [^>]*action="/backup/import/"[^>]*hx-boost="false"')
        self.assertIn('<button type="submit" class="danger">復元する</button>', page)


class FormLookTests(Base):
    def test_no_colon_after_labels(self):
        for url in (reverse("event_create"), reverse("report_create"), reverse("horse_create"), reverse("club_create")):
            page = self.client.get(url).content.decode()
            self.assertNotRegex(page, r"</?label[^>]*>[^<]*:</label>", url)
            self.assertNotIn(":</label>", page, url)

    def test_event_form(self):
        form = EventForm()
        self.assertNotIn("done", form.fields)                     # 新しく登録するときは「完了」を出さない
        self.assertEqual(form.fields["horse"].empty_label, "(選択しない)")
        event = Event.objects.create(date=date(2026, 11, 1), title="締切")
        self.assertIn("done", EventForm(instance=event).fields)
        page = self.client.get(reverse("event_update", args=[event.pk])).content.decode()
        self.assertRegex(page, r'<div class="field check"><label><input type="checkbox" name="done"[^>]*>完了</label>')
        self.assertIn('class="page-form"', page)

    def test_report_form_checkboxes_on_their_own_rows(self):
        page = self.client.get(reverse("report_create")).content.decode()
        self.assertRegex(page, r'<div class="field check"><label><input type="checkbox" name="checked"[^>]*>確認済み</label></div>')
        self.assertIn('<div class="field"><label for="id_new_status">馬のステータスも更新する</label>', page)

    def test_club_list_short_name_next_to_name(self):
        self.club.short_name = "見本"
        self.club.save()
        page = self.client.get(reverse("club_list")).content.decode()
        self.assertRegex(page, re.compile(r"<span><strong>.*見本ホースクラブ.*</strong> <small class=\"muted\">略称: 見本</small></span>", re.S))

    def test_feed_heading_uses_normal_text_color(self):
        css = open("core/static/core/app.css", encoding="utf-8").read()
        self.assertIn(".fc-name { font-size: 1.25rem; font-weight: 600; color: var(--pico-color); }", css)


class SaveAndContinueTests(Base):
    def post(self, **extra):
        data = {"horse": self.horse.pk, "date": "2025-06-01", "kind": "月報", "location": "見本牧場",
                "body": "6月の近況", "checked": "on", "new_status": ""}
        data.update(extra)
        return self.client.post(reverse("report_create"), data)

    def test_button_only_on_create(self):
        page = self.client.get(reverse("report_create")).content.decode()
        self.assertIn('name="save_continue"', page)
        report = Report.objects.create(horse=self.horse, date=date(2026, 10, 1), body="x")
        self.assertNotIn('name="save_continue"', self.client.get(reverse("report_update", args=[report.pk])).content.decode())

    def test_continue_returns_to_new_form_with_same_horse_and_kind(self):
        res = self.post(save_continue="1")
        self.assertEqual(Report.objects.get().body, "6月の近況")
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res["Location"].startswith(reverse("report_create") + "?"))
        page = self.client.get(res["Location"])
        form = page.context["form"]
        self.assertEqual(form["horse"].value(), self.horse.pk)                   # 同じ馬
        self.assertEqual(form["kind"].value(), "月報")                          # 同じ種類
        self.assertTrue(form["checked"].value())                                # 確認済み
        self.assertIn(form["date"].value(), ("", None))                         # 日付は空
        self.assertIn(form["body"].value(), ("", None))                         # 本文も空
        self.assertEqual(form["new_status"].value() or "", "")                  # ステータスは「変更しない」のまま
        self.assertContains(page, "を保存しました。続けて登録できます。")
        self.assertRegex(page.content.decode(), r'<input type="date" name="date"(?![^>]*value="\d)[^>]*>')

    def test_plain_save_goes_to_horse_detail(self):
        res = self.post()
        self.assertEqual(res["Location"], reverse("horse_detail", args=[self.horse.pk]))

    def test_invalid_kind_in_url_is_ignored(self):
        form = self.client.get(reverse("report_create"), {"horse": self.horse.pk, "kind": "不明", "continue": 1}).context["form"]
        self.assertEqual(form["kind"].value(), "週報")

    def test_continue_keeps_previous_location_not_current(self):
        self.horse.location = "今の在厩地"
        self.horse.save()
        res = self.post(save_continue="1")                                       # 直前の近況の在厩場所は「見本牧場」
        self.assertEqual(self.client.get(res["Location"]).context["form"]["location"].value(), "見本牧場")
        res = self.post(save_continue="1", location="")                         # 直前が空なら空のまま
        self.assertIn(self.client.get(res["Location"]).context["form"]["location"].value(), ("", None))
        plain = self.client.get(reverse("report_create"), {"horse": self.horse.pk}).context["form"]
        self.assertEqual(plain["location"].value(), "今の在厩地")                 # 通常の新規登録は今までどおり

    def test_prev_of_another_horse_is_ignored(self):
        self.horse.location = "今の在厩地"
        self.horse.save()
        other = Horse.objects.create(club=self.club, name="ソラノカナタ")
        theirs = Report.objects.create(horse=other, date=date(2026, 10, 1), location="別の馬の場所", body="x")
        form = self.client.get(reverse("report_create"), {"horse": self.horse.pk, "prev": theirs.pk, "continue": 1}).context["form"]
        self.assertEqual(form["location"].value(), "今の在厩地")
