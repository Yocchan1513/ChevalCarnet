import io
import tempfile
from datetime import date, timedelta
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from horses import photos as photo_utils
from horses.models import Club, Horse, Photo, Race, Report


def image_bytes(fmt="JPEG", size=(1200, 800), color=(30, 90, 160), exif=None, mode="RGB"):
    buf = io.BytesIO()
    img = Image.new(mode, size, color if mode == "RGB" else (30, 90, 160, 255))
    kwargs = {"exif": exif} if exif is not None else {}
    img.save(buf, fmt, **kwargs)
    return buf.getvalue()


class Base(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        ctx = override_settings(MEDIA_ROOT=Path(self.tmp.name))
        ctx.enable()
        self.addCleanup(ctx.disable)
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club = Club.objects.create(name="見本クラブ")
        self.horse = Horse.objects.create(club=self.club, name="ミナトノヒカリ", sex="牡", birth_year=timezone.localdate().year - 2,
                                          location="見本ヒルズ", race_class="新馬", report_url="https://example.com/h")


class HorseModelTests(Base):
    def test_age_and_sex_age(self):
        today = date(2026, 10, 29)
        self.assertEqual(self.horse.sex_age(date(2026, 10, 29)), f"牡{2026 - self.horse.birth_year}")
        h = Horse(club=self.club, name="x", sex="牝", birth_date=date(2025, 2, 27))
        self.assertEqual((h.age(today), h.sex_age(today)), (1, "牝1"))
        self.assertIsNone(Horse(club=self.club, name="y").age())

    def test_record_counts_results_including_local_races(self):
        today = timezone.localdate()
        Race.objects.create(horse=self.horse, kind="result", circuit="jra", date=today, finish=1)
        Race.objects.create(horse=self.horse, kind="result", circuit="nar", date=today, finish=2)
        Race.objects.create(horse=self.horse, kind="result", circuit="jra", date=today, finish=3)
        Race.objects.create(horse=self.horse, kind="result", circuit="nar", date=today, finish=9)
        Race.objects.create(horse=self.horse, kind="result", circuit="jra", date=today, outcome="競走中止")   # 着外として数える
        Race.objects.create(horse=self.horse, kind="plan", circuit="jra", date=today)                           # 予定は数えない
        rec = self.horse.record()
        self.assertEqual((rec["text"], rec["summary"], rec["starts"]), ("1-1-1-2", "5戦1勝", 5))

    def test_outcomes_that_do_not_count(self):
        today = timezone.localdate()
        Race.objects.create(horse=self.horse, kind="result", date=today, finish=1)
        Race.objects.create(horse=self.horse, kind="result", date=today, outcome="失格")
        Race.objects.create(horse=self.horse, kind="result", date=today, outcome="競走中止")
        for outcome in ("出走取消", "競走除外", "開催中止"):
            Race.objects.create(horse=self.horse, kind="result", date=today, outcome=outcome)
        Race.objects.create(horse=self.horse, kind="result", date=today, outcome="完走", finish=None)   # 着順が無い完走は数えない
        rec = self.horse.record()
        self.assertEqual((rec["text"], rec["summary"]), ("1-0-0-2", "3戦1勝"))

    def test_result_label_and_counts_flag(self):
        done = Race(horse=self.horse, kind="result", date=date(2026, 1, 1), finish=3)
        self.assertEqual((done.result_label(), done.counts_in_record), ("3", True))
        for outcome, counted in (("競走中止", True), ("失格", True), ("出走取消", False), ("競走除外", False), ("開催中止", False)):
            r = Race(horse=self.horse, kind="result", date=date(2026, 1, 1), outcome=outcome)
            self.assertEqual((r.result_label(), r.counts_in_record), (outcome, counted), outcome)
        self.assertEqual(Race(horse=self.horse, kind="plan", date=date(2026, 1, 1)).result_label(), "")

    def test_record_empty(self):
        self.assertEqual(self.horse.record()["text"], "0-0-0-0")

    def test_report_oneword(self):
        r = Report(horse=self.horse, kind="週報", location="栗東トレセン", body="x")
        self.assertEqual(r.oneword(), "週報:栗東トレセン")
        self.assertEqual(Report(horse=self.horse, kind="月報", body="本文が\n続きます").oneword(), "月報:本文が 続きます")
        self.assertEqual(Report(horse=self.horse, kind="写真").oneword(), "写真")


class PhotoProcessingTests(Base):
    def upload(self, data, name="a.jpg"):
        return SimpleUploadedFile(name, data)

    def test_gps_and_exif_are_removed(self):
        exif = Image.Exif()
        exif[0x010F] = "SomeCamera"
        exif[0x8825] = {1: "N", 2: (35.0, 40.0, 0.0), 3: "E", 4: (139.0, 45.0, 0.0)}   # GPS
        data = image_bytes(exif=exif)
        self.assertIn(b"SomeCamera", data)
        photo = photo_utils.add_photo(self.horse, self.upload(data))
        out = Image.open(photo.image.open("rb"))
        self.assertEqual(len(out.getexif()), 0)
        self.assertNotIn(b"Exif", Path(photo.image.path).read_bytes()[:400])
        self.assertNotIn(b"SomeCamera", Path(photo.image.path).read_bytes())

    def test_orientation_is_applied(self):
        exif = Image.Exif()
        exif[0x0112] = 6   # 90度回転して表示する指定
        photo = photo_utils.add_photo(self.horse, self.upload(image_bytes(size=(1200, 800), exif=exif)))
        self.assertEqual(Image.open(photo.image.open("rb")).size, (800, 1200))

    def test_size_limit_and_no_old_thumbnail(self):
        photo = photo_utils.add_photo(self.horse, self.upload(image_bytes(size=(4000, 3000))))
        self.assertLessEqual(max(Image.open(photo.image.open("rb")).size), photo_utils.MAX_EDGE)
        self.assertFalse((Path(self.tmp.name) / "photos" / "thumbs").exists())   # 旧サムネイル(480pxのJPEG)は作らない

    def test_heic_is_converted_to_jpeg(self):
        data = image_bytes("HEIF")
        photo = photo_utils.add_photo(self.horse, self.upload(data, "IMG_0001.HEIC"))
        self.assertEqual(Image.open(photo.image.open("rb")).format, "JPEG")

    def test_png_with_alpha_and_garbage(self):
        photo = photo_utils.add_photo(self.horse, self.upload(image_bytes("PNG", mode="RGBA"), "a.png"))
        self.assertEqual(Image.open(photo.image.open("rb")).mode, "RGB")
        with self.assertRaises(photo_utils.PhotoError):
            photo_utils.add_photo(self.horse, self.upload(b"not an image"))

    def test_files_are_deleted_with_photo(self):
        photo = photo_utils.add_photo(self.horse, self.upload(image_bytes()))
        paths = [Path(photo.image.path)] + [Path(self.tmp.name) / photo_utils.variant_name(photo, s) for s in photo_utils.VARIANTS]
        self.assertTrue(all(p.exists() for p in paths))
        photo.delete()
        self.assertFalse(any(p.exists() for p in paths))


class PhotoViewTests(Base):
    def test_add_photos_and_serve_them(self):
        files = [SimpleUploadedFile(f"{i}.jpg", image_bytes()) for i in range(2)]
        res = self.client.post(reverse("photo_add"), {"horse": self.horse.pk, "photos": files, "photo_taken_on": "2026-10-22",
                                                       "photo_taken_at": "NFしがらき", "photo_source": "club", "photo_caption": "調教"})
        self.assertEqual(res.status_code, 302)
        photos = list(Photo.objects.all())
        self.assertEqual(len(photos), 2)
        self.assertEqual((photos[0].taken_at, photos[0].source, photos[0].caption), ("NFしがらき", "club", "調教"))
        res = self.client.get(reverse("photo_file", args=[photos[0].pk, "full"]))
        self.assertEqual((res.status_code, res["Content-Type"]), (200, "image/jpeg"))
        self.assertIn("private", res["Cache-Control"])
        self.assertEqual(self.client.get(reverse("photo_file", args=[photos[0].pk, "thumb"])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("photo_file", args=[photos[0].pk, "full"])).status_code, 302)

    def test_rejects_non_images_and_requires_a_file(self):
        bad = SimpleUploadedFile("x.jpg", b"not an image")
        res = self.client.post(reverse("photo_add"), {"horse": self.horse.pk, "photos": [bad]})
        self.assertContains(res, "画像として読み込めませんでした")
        self.assertEqual(self.client.post(reverse("photo_add"), {"horse": self.horse.pk}).status_code, 200)
        exe = SimpleUploadedFile("x.exe", b"MZ")
        self.assertContains(self.client.post(reverse("photo_add"), {"horse": self.horse.pk, "photos": [exe]}), "選んでください")
        self.assertEqual(Photo.objects.count(), 0)

    def test_edit_and_delete(self):
        photo = photo_utils.add_photo(self.horse, SimpleUploadedFile("a.jpg", image_bytes()))
        self.assertEqual(self.client.get(reverse("photo_edit", args=[photo.pk])).status_code, 200)
        self.client.post(reverse("photo_edit", args=[photo.pk]), {"taken_at": "札幌", "source": "self", "caption": "c"})
        photo.refresh_from_db()
        self.assertEqual((photo.taken_at, photo.source), ("札幌", "self"))
        self.client.post(reverse("photo_delete", args=[photo.pk]))
        self.assertEqual(Photo.objects.count(), 0)

    def test_report_with_photos(self):
        files = [SimpleUploadedFile("1.jpg", image_bytes())]
        res = self.client.post(reverse("report_create"), {
            "horse": self.horse.pk, "date": "2026-10-23", "kind": "週報", "location": "栗東トレセン", "body": "入厩しました",
            "checked": "on", "update_location": "on", "photos": files, "photo_source": "club", "photo_caption": "入厩"})
        self.assertEqual(res.status_code, 302)
        report = Report.objects.get()
        self.assertEqual(report.photos.count(), 1)
        self.assertEqual(report.photos.get().source, "club")
        self.horse.refresh_from_db()
        self.assertEqual(self.horse.location, "栗東トレセン")     # 在厩地も更新される

    def test_report_needs_body_or_photo(self):
        res = self.client.post(reverse("report_create"), {"horse": self.horse.pk, "date": "2026-10-23", "kind": "週報"})
        self.assertContains(res, "本文を入力するか、写真を選んでください")
        files = [SimpleUploadedFile("1.jpg", image_bytes())]
        res = self.client.post(reverse("report_create"), {"horse": self.horse.pk, "date": "2026-10-23", "kind": "写真", "photos": files})
        self.assertEqual(res.status_code, 302)

    def test_report_form_prefills_horse_location(self):
        res = self.client.get(reverse("report_create"), {"horse": self.horse.pk})
        self.assertContains(res, 'value="見本ヒルズ"')


class ReportFoldTests(Base):
    """近況の折りたたみ: 開いた時に抜粋と全文が二重に見えない(在厩場所・写真の有無にかかわらず同じ形)"""

    def test_excerpt_only_while_closed(self):
        for location in ("", "見本育成場"):
            Report.objects.create(horse=self.horse, date=date(2026, 9, 1), kind="その他", location=location, body="架空の本文。" * 30)
        page = self.client.get(reverse("report_list"), {"view": "timeline"}).content.decode()
        self.assertEqual(page.count('<details class="report-fold">'), 2)
        self.assertEqual(page.count('<span class="when-open">閉じる</span></summary>'), 2)
        feed = self.client.get(reverse("report_list")).content.decode()
        self.assertIn('<span class="fc-oneword">', feed)


class HomeAndListTests(Base):
    def test_home_table_columns_and_tabs(self):
        Report.objects.create(horse=self.horse, date=date(2026, 10, 2), body="x")
        Horse.objects.create(club=self.club, name="引退馬", is_active=False, sex="牝")
        page = self.client.get(reverse("home"), {"view": "table"}).content.decode()
        for text in ("ミナトノヒカリ", "見本ヒルズ", "10/02", 'class="muted">未確認</td>', "sex-m", "現役 1頭", "すべて 2頭"):
            self.assertIn(text, page)
        self.assertNotIn("引退馬", page)
        everything = self.client.get(reverse("home"), {"tab": "all"}).content.decode()
        self.assertIn("引退馬", everything)
        self.assertIn("ミナトノヒカリ", everything)
        self.assertIn("引退馬", self.client.get(reverse("home"), {"tab": "retired"}).content.decode())   # 前の URL は「すべて」

    def test_long_location_has_tooltip(self):
        self.horse.location = "とても長い在厩地の名前ですとても長い在厩地の名前です"
        self.horse.save()
        self.assertIn(f'title="{self.horse.location}"', self.client.get(reverse("home")).content.decode())

    def test_horse_list_tabs(self):
        Horse.objects.create(club=self.club, name="引退馬", status="引退", is_active=False, sex="牝")
        self.assertContains(self.client.get(reverse("horse_list")), "ミナトノヒカリ")
        self.assertNotContains(self.client.get(reverse("horse_list")), "引退馬")
        self.assertContains(self.client.get(reverse("horse_list"), {"tab": "all"}), "引退馬")

    def test_sex_badges(self):
        Horse.objects.create(club=self.club, name="牝馬", sex="牝")
        Horse.objects.create(club=self.club, name="セン馬", sex="セン")
        page = self.client.get(reverse("home")).content.decode()
        self.assertIn("sex-f", page)
        self.assertIn("sex-g", page)


class FeedTests(Base):
    def setUp(self):
        super().setUp()
        for d, kind, loc, body in ((date(2026, 10, 20), "週報", "栗東トレセン", "古い"), (date(2026, 10, 23), "週報", "栗東トレセン", "入厩"),
                                   (date(2026, 10, 25), "写真", "", "")):
            Report.objects.create(horse=self.horse, date=d, kind=kind, location=loc, body=body)
        self.other = Horse.objects.create(club=self.club, name="ソラノカナタ", sex="牡")
        Report.objects.create(horse=self.other, date=date(2026, 10, 27), kind="月報", location="NEW ERA", body="月報本文", checked=True)

    def test_one_card_per_horse_with_latest(self):
        page = self.client.get(reverse("report_list")).content.decode()
        self.assertEqual(page.count('class="feed-card"'), 2)
        self.assertIn("10/27 更新", page)                  # 最新の更新だけを閉じた状態で見せる
        self.assertIn("月報:NEW ERA", page)
        self.assertIn("※地方含む", page)
        self.assertIn("馬の詳細へ", page)
        self.assertLess(page.index("ソラノカナタ"), page.index("ミナトノヒカリ"))   # 更新日の新しい順

    def test_sorting(self):
        old = self.client.get(reverse("report_list"), {"sort": "old"}).content.decode()
        self.assertLess(old.index("ミナトノヒカリ"), old.index("ソラノカナタ"))
        club = self.client.get(reverse("report_list"), {"sort": "club"})
        self.assertEqual(club.status_code, 200)

    def test_up_to_three_reports_inside_card(self):
        Report.objects.create(horse=self.horse, date=date(2026, 10, 10), kind="週報", body="さらに古い")
        page = self.client.get(reverse("report_list")).content.decode()
        self.assertNotIn("さらに古い", page)

    def test_pagination(self):
        for i in range(12):
            h = Horse.objects.create(club=self.club, name=f"馬{i:02d}")
            Report.objects.create(horse=h, date=date(2026, 9, 1), body="x")
        first = self.client.get(reverse("report_list")).content.decode()
        self.assertEqual(first.count('class="feed-card"'), 10)
        self.assertIn("次へ", first)
        self.assertEqual(self.client.get(reverse("report_list"), {"page": 2}).content.decode().count('class="feed-card"'), 4)

    def test_filters_switch_to_timeline(self):
        page = self.client.get(reverse("report_list"), {"q": "入厩"}).content.decode()
        self.assertNotIn('class="feed-card"', page)
        self.assertIn("入厩", page)
        timeline = self.client.get(reverse("report_list"), {"view": "timeline"})
        self.assertContains(timeline, "時系列・検索")

    def test_unchecked_badge(self):
        self.assertIn("badge unchecked", self.client.get(reverse("report_list")).content.decode())


class DetailTests(Base):
    def test_header_badges_and_info_table(self):
        self.horse.coat = "鹿毛"
        self.horse.stable = "栗東 見本厩舎"
        self.horse.stable_planned = True
        self.horse.sire, self.horse.dam, self.horse.dam_sire = "父A", "母B", "母父C"
        self.horse.cross = "4S×4D Halo"
        self.horse.recruit_name = "ユキミザクラの25"
        self.horse.save()
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        for text in ("sex-m", "鹿毛", "栗東 見本厩舎", "<em>予定</em>", "父A", "母B", "母父C", "4S×4D Halo", "ユキミザクラの25",
                     "見本ヒルズ", "新馬", "0-0-0-0", "※地方含む"):
            self.assertIn(text, page)

    def test_empty_rows_are_hidden(self):
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        for label in ("英語名", "馬名の意味", "クロス", "生産 / 育成", "募集馬名"):
            self.assertNotIn(f"<th>{label}</th>", page)

    def test_tabs(self):
        url = reverse("horse_detail", args=[self.horse.pk])
        Race.objects.create(horse=self.horse, kind="plan", circuit="jra", date=date(2026, 11, 8), race_name="新馬戦", venue="京都")
        Race.objects.create(horse=self.horse, kind="result", circuit="nar", date=date(2026, 9, 1), race_name="地方戦", finish=1)
        self.assertContains(self.client.get(url, {"tab": "races"}), "新馬戦")
        self.assertContains(self.client.get(url, {"tab": "races"}), "1-0-0-0")
        self.assertContains(self.client.get(url, {"tab": "photos"}), "写真はまだありません")
        self.assertContains(self.client.get(url, {"tab": "memo"}), "メモ")
        self.assertEqual(self.client.get(url, {"tab": "bogus"}).status_code, 200)

    def test_report_tab_year_month_filter(self):
        Report.objects.create(horse=self.horse, date=date(2025, 5, 1), body="去年の五月")
        Report.objects.create(horse=self.horse, date=date(2026, 10, 1), body="今年の十月")
        url = reverse("horse_detail", args=[self.horse.pk])
        page = self.client.get(url, {"tab": "reports", "year": "2025", "month": "5"}).content.decode()
        self.assertIn("去年の五月", page)
        self.assertNotIn("今年の十月", page)
        self.assertIn("今年の十月", self.client.get(url).content.decode())

    def test_gallery_and_photo_grid(self):
        photo = photo_utils.add_photo(self.horse, SimpleUploadedFile("a.jpg", image_bytes()), taken_at="NFしがらき", source="club")
        photo_utils.add_photo(self.horse, SimpleUploadedFile("b.jpg", image_bytes()))
        url = reverse("horse_detail", args=[self.horse.pk])
        page = self.client.get(url).content.decode()
        self.assertIn('id="gallery-main"', page)
        self.assertIn(photo.small_url, page)                              # サムネイルは表示用の小
        self.assertIn("photo-grid", self.client.get(url, {"tab": "photos"}).content.decode())


class RaceViewTests(Base):
    def post(self, **kw):
        data = {"horse": self.horse.pk, "kind": "result", "circuit": "nar", "date": "2026-09-01", "race_name": "地方戦",
                "venue": "大井", "outcome": "完走", "finish": 2}
        data.update(kw)
        return self.client.post(reverse("race_create"), data)

    def test_crud_with_circuit(self):
        self.assertEqual(self.post().status_code, 302)
        race = Race.objects.get()
        self.assertEqual((race.get_circuit_display(), race.outcome), ("地方", "完走"))
        self.client.post(reverse("race_update", args=[race.pk]), {"horse": self.horse.pk, "kind": "result", "circuit": "jra",
                                                                    "date": "2026-09-01", "outcome": "完走", "finish": 1})
        race.refresh_from_db()
        self.assertEqual((race.circuit, race.finish), ("jra", 1))
        self.client.post(reverse("race_delete", args=[race.pk]))
        self.assertEqual(Race.objects.count(), 0)

    def test_finish_only_for_results(self):
        res = self.post(kind="plan", outcome="完走", finish=1)
        self.assertContains(res, "結果のレースにだけ")

    def test_completed_race_needs_a_finish(self):
        self.assertContains(self.post(finish=""), "着順を入力してください")
        self.assertEqual(Race.objects.count(), 0)

    def test_other_outcomes_have_no_finish(self):
        self.assertContains(self.post(outcome="失格", finish=3), "着順を入力できません")
        for outcome in ("競走中止", "失格", "出走取消", "競走除外", "開催中止"):
            self.assertEqual(self.post(outcome=outcome, finish="").status_code, 302, outcome)
        self.assertEqual(Race.objects.count(), 5)

    def test_plan_ignores_outcome(self):
        self.assertEqual(self.post(kind="plan", outcome="開催中止", finish="").status_code, 302)
        self.assertEqual(Race.objects.get().outcome, "完走")

    def test_list_shows_outcome_names_and_excludes_from_record(self):
        self.post(outcome="完走", finish=1)
        self.post(outcome="競走中止", finish="", race_name="中止戦")
        self.post(outcome="出走取消", finish="", race_name="取消戦")
        self.post(outcome="開催中止", finish="", race_name="雨天中止")
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk]), {"tab": "races"}).content.decode()
        for text in ("競走中止", "出走取消", "開催中止", "(成績外)", "1-0-0-1", "2戦1勝"):
            self.assertIn(text, page)
        self.assertEqual(page.count("(成績外)"), 2)       # 出走取消と開催中止だけ

    def test_cancelled_meeting_stays_and_can_be_reregistered(self):
        self.post(outcome="開催中止", finish="", race_name="雨天中止", venue="東京", circuit="jra")
        original = Race.objects.get()
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk]), {"tab": "races"}).content.decode()
        self.assertIn("別日に登録し直す", page)
        form = self.client.get(reverse("race_create"), {"copy": original.pk}).content.decode()
        self.assertIn('value="雨天中止"', form)
        self.assertIn('value="東京"', form)
        self.post(kind="plan", date="2026-09-08", race_name="雨天中止", venue="東京", circuit="jra", outcome="完走", finish="")
        self.assertEqual(Race.objects.count(), 2)          # 元のレースも残る
        self.assertTrue(Race.objects.filter(pk=original.pk, outcome="開催中止").exists())
        self.assertEqual(self.horse.record()["starts"], 0)


class HorseFormTests(Base):
    def test_all_new_fields_are_saved(self):
        res = self.client.post(reverse("horse_create"), {
            "club": self.club.pk, "name": "新しい馬", "shares": 1, "status": "放牧中", "is_active": "on", "sex": "牝", "coat": "栗毛",
            "birth_date": "2025-02-27", "location": "NF早来", "stable_planned": "on", "race_class": "新馬", "recruit_name": "〇〇の25",
            "cross": "5S×5S Northern Dancer", "breeder": "牧場A", "rearing_farm": "牧場B", "english_name": "New Horse",
            "name_meaning": "意味", "sire": "父", "dam": "母", "dam_sire": "母父", "stable": "栗東 厩舎"})
        self.assertEqual(res.status_code, 302)
        h = Horse.objects.get(name="新しい馬")
        self.assertEqual((h.sex, h.coat, str(h.birth_date), h.location, h.stable_planned), ("牝", "栗毛", "2025-02-27", "NF早来", True))
        self.assertEqual((h.sire, h.dam, h.dam_sire, h.stable, h.cross), ("父", "母", "母父", "栗東 厩舎", "5S×5S Northern Dancer"))

    def test_form_page_groups_fields(self):
        page = self.client.get(reverse("horse_create")).content.decode()
        for group in ("基本", "預け先・在厩地", "血統", "牧場・名前", "出資", "メモ"):
            self.assertIn(f"<header>{group}</header>", page)
        self.assertIn("coat-list", page)


class ThemeTests(Base):
    def test_dark_theme_is_fixed(self):
        page = self.client.get(reverse("home")).content.decode()
        self.assertIn('data-theme="dark"', page)
        self.assertIn('content="dark"', page)


class LayoutMarkupTests(Base):
    def test_caption_lines_are_separate_and_have_no_leading_slash(self):
        photo = photo_utils.add_photo(self.horse, SimpleUploadedFile("a.jpg", image_bytes()), taken_on=date(2026, 10, 22),
                                      taken_at="NFしがらき", caption="調教前", source="club")
        photo_utils.add_photo(self.horse, SimpleUploadedFile("b.jpg", image_bytes()), source="self")   # 撮影日・場所・説明なし
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        self.assertIn('<span class="cap-line">2026/10/22 NFしがらき 調教前</span>', page)
        self.assertIn('<span class="cap-line">出典: クラブ提供</span>', page)
        self.assertNotIn("/ 出典", page)
        self.assertNotIn("> / ", page)
        self.assertIn('data-line2="出典: 自分で撮影"', page)
        # 撮影日・場所・説明が無い写真は、1行目が空で、出典の1行だけが出る(切り替えのスクリプトが読む属性)
        self.assertIn('data-line1=""', page)
        timeline = self.client.get(reverse("report_list"), {"view": "timeline"})
        self.assertEqual(timeline.status_code, 200)
        self.assertEqual(photo.get_source_display(), "クラブ提供")


class ClubLabelTests(Base):
    def test_defaults_after_migration(self):
        self.assertEqual(self.club.color, "#8A94A6")
        self.assertEqual(self.club.short_name, "")
        self.assertEqual(self.club.label_short, "見本クラブ")

    def test_dot_and_name_on_home_feed_and_detail(self):
        self.club.color, self.club.short_name = "#1E90FF", "MHC"
        self.club.save()
        Report.objects.create(horse=self.horse, date=date(2026, 10, 27), kind="週報", body="調整中")
        for url in (reverse("home"), reverse("report_list"), reverse("horse_detail", args=[self.horse.pk])):
            page = self.client.get(url).content.decode()
            self.assertIn('style="--club-color: #1E90FF"', page, url)
            self.assertIn('<span class="club-dot" aria-hidden="true"></span>', page, url)
            self.assertIn("見本クラブ", page, url)          # 色だけで区別させず、クラブ名を必ず出す
        home = self.client.get(reverse("home")).content.decode()
        self.assertIn('<span class="club-dot" aria-hidden="true"></span>MHC</span>', home)   # 一覧の表は略称(PC・スマホとも)
        self.assertNotIn("見本クラブ</span>\n</td>", home)
        self.assertIn('title="見本クラブ"', home)

    def test_short_name_falls_back_to_full_name(self):
        home = self.client.get(reverse("home")).content.decode()
        self.assertIn('<span class="club-dot" aria-hidden="true"></span>見本クラブ</span>', home)   # 略称が空ならクラブ名
        self.assertIn("見本クラブ", home)

    def test_invalid_color_is_not_put_into_style(self):
        self.club.color = "red;}"
        self.assertEqual(self.club.css_color, "#8A94A6")

    def test_form_uses_color_picker_and_validates(self):
        page = self.client.get(reverse("club_update", args=[self.club.pk])).content.decode()
        self.assertIn('type="color"', page)
        data = {"name": "見本クラブ", "short_name": "MHC", "color": "#123abc", "check_time": "18:30",
                "maintenance_mode": "fixed", "debit_lag_months": 1, "debit_day": 27}
        self.assertEqual(self.client.post(reverse("club_update", args=[self.club.pk]), data).status_code, 302)
        self.club.refresh_from_db()
        self.assertEqual((self.club.color, self.club.short_name), ("#123abc", "MHC"))
        bad = self.client.post(reverse("club_update", args=[self.club.pk]), dict(data, color="blue", short_name="長すぎる略称"))
        self.assertEqual(bad.status_code, 200)


class IconTests(Base):
    def test_icon_tag_outputs_decorative_inline_svg(self):
        from django.template import Context, Template
        html = Template('{% icon "house" %}{% icon "chevron-right" "end" %}').render(Context())
        self.assertIn('<svg class="icon icon-house" ', html)
        self.assertIn('class="icon icon-chevron-right end"', html)
        self.assertEqual(html.count('aria-hidden="true"'), 2)
        self.assertIn('stroke="currentColor"', html)
        self.assertNotIn("@license", html)

    def test_icon_names_are_validated(self):
        from core.templatetags.icons import icon
        with self.assertRaises(ValueError):
            icon("../settings")

    def test_icons_on_pages_keep_their_text(self):
        Report.objects.create(horse=self.horse, date=date(2026, 10, 27), kind="週報", body="調整中")
        home = self.client.get(reverse("home")).content.decode()
        for name, text in (("house", "ホーム"), ("newspaper", "近況"), ("wallet", "収支"), ("horse", "馬"),
                           ("ellipsis", "その他"), ("log-out", "ログアウト"), ("plus", "近況を登録"), ("external-link", "")):
            self.assertIn(f"icon-{name}", home, name)
            self.assertIn(text, home)
        feed = self.client.get(reverse("report_list")).content.decode()
        for name in ("square", "chevron-down", "chevron-up", "chevron-right"):
            self.assertIn(f"icon-{name}", feed, name)
        for text in ("未確認", "続きを読む", "閉じる", "馬の詳細へ"):
            self.assertIn(text, feed)
        self.assertNotIn("☐", feed)
        detail = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        for name in ("image-plus", "pencil", "funnel", "square"):
            self.assertIn(f"icon-{name}", detail, name)


class BrandTests(Base):
    def test_horse_icon_is_filled_silhouette_with_cutout_eye(self):
        from django.template import Context, Template
        html = Template('{% icon "horse" %}').render(Context())
        self.assertIn('class="icon icon-horse filled"', html)
        self.assertIn('fill="currentColor"', html)
        self.assertIn('fill-rule="evenodd"', html)      # 目はくり抜き
        self.assertIn('aria-hidden="true"', html)
        self.assertNotIn("#231815", html)
        self.assertNotIn("#fff", html)

    def test_favicons_and_manifest(self):
        page = self.client.get(reverse("home")).content.decode()
        for path in ("core/brand/favicon.", "core/icons/favicon.", "core/icons/apple-touch-icon.", "core/brand/app-image."):   # 名前にハッシュが付く
            self.assertIn(path, page)
        res = self.client.get("/favicon.ico")
        self.assertEqual(res.status_code, 301)
        self.assertRegex(res["Location"], r"core/icons/favicon\.(\w+\.)?ico$")
        icons = self.client.get(reverse("manifest")).json()["icons"]
        self.assertEqual({i["sizes"] for i in icons}, {"192x192", "512x512", "any"})

    def test_favicon_is_public(self):
        self.client.logout()
        self.assertEqual(self.client.get("/favicon.ico").status_code, 301)

    def test_login_and_empty_states_show_the_illustration(self):
        self.client.logout()
        self.assertContains(self.client.get(reverse("login")), 'class="login-art"')
        self.client.force_login(get_user_model().objects.get(username="u"))
        Horse.objects.all().delete()
        self.assertContains(self.client.get(reverse("home")), 'class="empty-art"')
        self.assertContains(self.client.get(reverse("report_list")), 'class="empty-art"')


class SampleDataTests(TestCase):
    def test_fills_an_empty_db_with_fictional_data(self):
        from django.core.management import call_command
        with tempfile.TemporaryDirectory() as d, override_settings(MEDIA_ROOT=Path(d)):
            call_command("sample_data", stdout=io.StringIO())
            self.assertEqual(Club.objects.count(), 2)
            self.assertTrue(Horse.objects.filter(name="ミナトノヒカリ").exists())
            self.assertEqual(Photo.objects.count(), 3)
            self.assertTrue(Race.objects.exists() and Report.objects.exists())

    def test_refuses_when_horses_exist(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError
        Horse.objects.create(club=Club.objects.create(name="実データ"), name="実在の馬")
        with self.assertRaises(CommandError):
            call_command("sample_data", stdout=io.StringIO())
        self.assertEqual(Club.objects.count(), 1)


class StatusColumnTests(Base):
    def make(self, name, status):
        return Horse.objects.create(club=self.club, name=name, sex="牝", status=status)

    def test_status_badge_in_table_and_detail(self):
        self.horse.status = "出走済み"
        self.horse.save()
        page = self.client.get(reverse("home"), {"view": "table"}).content.decode()
        self.assertIn("<th>ステータス</th>", page)
        self.assertIn('<td data-label="ステータス"><span class="badge status status-racing">出走済み</span>', page)
        detail = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        self.assertIn('<span class="badge status status-racing">出走済み</span>', detail.split('class="detail-top"')[0])

    def test_status_groups(self):
        groups = {s: Horse(status=s).status_group for s in ("育成中", "入厩", "デビュー予定", "出走済み", "放牧中", "休養", "乗り出し間近", "乗り出し再開", "引退")}
        self.assertEqual(groups, {"育成中": "prep", "入厩": "prep", "デビュー予定": "prep", "出走済み": "racing",
                                  "放牧中": "rest", "休養": "rest", "乗り出し間近": "rest", "乗り出し再開": "rest", "引退": "retired"})

    def test_near_restart_status(self):
        """「乗り出し間近」: 休養と乗り出し再開のあいだ。現役のまま(一覧に出る)、履歴に残る"""
        from horses.models import HORSE_STATUSES, active_q
        self.assertEqual(HORSE_STATUSES.index("乗り出し間近") + 1, HORSE_STATUSES.index("乗り出し再開"))
        self.horse.change_status("乗り出し間近", date(2026, 10, 20))
        self.horse.refresh_from_db()
        self.assertTrue(self.horse.is_current)
        self.assertTrue(Horse.objects.filter(active_q(), pk=self.horse.pk).exists())
        self.assertEqual(self.horse.status_changes.last().to_status, "乗り出し間近")
        page = self.client.get(reverse("home")).content.decode()
        self.assertIn('<span class="badge status status-rest">乗り出し間近</span>', page)

    def test_sort_by_status(self):
        self.horse.status = "休養"
        self.horse.save()
        for name, status in (("あ放牧", "放牧中"), ("い育成", "育成中"), ("う出走", "出走済み"), ("え入厩", "入厩")):
            self.make(name, status)
        for url in (reverse("home"), reverse("horse_list")):
            page = self.client.get(url, {"sort": "status", "view": "table"}).content.decode()
            body = page.split("<tbody>")[1]
            order = sorted(["い育成", "え入厩", "う出走", "あ放牧", "ミナトノヒカリ"], key=body.index)
            self.assertEqual(order, ["い育成", "え入厩", "う出走", "あ放牧", "ミナトノヒカリ"], url)
            self.assertIn('<option value="status" selected>ステータス順</option>', page)
            self.assertIn("?tab=all&amp;sort=status", page)                     # タブを切り替えても並びを保つ
        default = self.client.get(reverse("home")).content.decode().split("<tbody>")[1]
        self.assertLess(default.index("あ放牧"), default.index("い育成"))          # 既定はクラブ順(同じクラブなら名前順)
