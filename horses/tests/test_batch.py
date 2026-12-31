"""近況のまとめて登録(horses/batch.py)。馬名・場所・文は架空。"""
import io
from datetime import date
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from horses import batch, reminders
from horses.models import Club, Horse, HorseWeight, Photo, RaceCandidate, Report, TrainingTime

from .test_phase3 import Base, aware

BODY = "見本育成牧場で調整されています。10日に坂路で54.2-39.8-26.1-13.0を馬なりで計時しました。12日現在の馬体重は470キロ。"


def image(name="a.jpg"):
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), "green").save(buf, "JPEG")
    return SimpleUploadedFile(name, buf.getvalue(), "image/jpeg")


class BatchTests(Base):
    def setUp(self):
        super().setUp()
        self.second = Horse.objects.create(club=self.club, name="ホースB", location="美浦・見本厩舎")
        self.third = Horse.objects.create(club=self.club, name="ホースC")
        self.url = reverse("report_batch") + f"?club={self.club.pk}"

    def data(self, rows, **extra):
        out = {"date": "2026-11-12", "kind": "週報", "horse": [h.pk for h in (self.horse, self.second, self.third)], **extra}
        for horse, fields in rows.items():
            out.update({f"h{horse.pk}-{k}": v for k, v in fields.items()})
        return out

    def send(self, rows, **extra):
        return self.client.post(self.url, self.data(rows, **extra))

    def test_page(self):
        Report.objects.create(horse=self.horse, date=date(2026, 11, 5), location="前の牧場", body="x")
        Report.objects.create(horse=self.horse, date=date(2026, 11, 6), body="場所なし")
        Horse.objects.create(club=self.club, name="引退馬", status="引退", is_active=False)
        other = Club.objects.create(name="クラブB")
        Horse.objects.create(club=other, name="別の馬")
        page = self.client.get(self.url)
        for text in ("ホースA", "ホースB", "前回 2026/11/06", 'value="前の牧場"', 'value="美浦・見本厩舎"', "クラブB"):
            self.assertContains(page, text)
        self.assertNotContains(page, "引退馬")
        self.assertNotContains(page, "別の馬")
        for path in ("home", "report_list", "report_create"):
            self.assertEqual(self.client.get(reverse(path)).status_code, 200)

    def test_same_result_as_single_registration(self):
        single = Horse.objects.create(club=self.club, name="ホースS")
        fields = {"location": "見本育成牧場", "body": BODY + "12月20日(日)中山・芝2000mに出走予定です。", "weight_kg": 470}
        self.client.post(reverse("report_create"), {"horse": single.pk, "date": "2026-11-12", "kind": "週報", "checked": "on", **fields})
        self.assertRedirects(self.send({self.horse: fields}), reverse("home"))

        def picked(horse):
            return (list(horse.reports.values_list("date", "kind", "location", "body", "checked")), list(horse.weights.values_list("date", "kg", "source")),
                    list(horse.training_times.values_list("date", "course", "splits")), list(horse.race_candidates.values_list("date", "venue", "distance")))
        self.assertEqual(picked(self.horse), picked(single))
        self.assertTrue(TrainingTime.objects.filter(horse=self.horse).exists())
        self.assertTrue(RaceCandidate.objects.filter(horse=self.horse).exists())
        self.horse.refresh_from_db()
        self.assertIsNotNone(self.horse.last_checked_at)

    def test_only_filled_rows_and_nochange(self):
        self.send({self.horse: {"body": "本文A"}, self.second: {"nochange": "on"}})
        self.assertEqual([r.horse for r in Report.objects.all()], [self.horse])
        self.second.refresh_from_db()
        self.third.refresh_from_db()
        self.assertIsNotNone(self.second.last_checked_at)
        self.assertIsNone(self.third.last_checked_at)

    def test_row_overrides_and_status(self):
        self.send({self.horse: {"body": "本文A", "date": "2026-11-10", "kind": "月報", "new_status": "放牧中", "location": "見本牧場", "update_location": "on"},
                   self.second: {"body": "本文B"}})
        a, b = Report.objects.get(horse=self.horse), Report.objects.get(horse=self.second)
        self.assertEqual((a.date, a.kind, b.date, b.kind), (date(2026, 11, 10), "月報", date(2026, 11, 12), "週報"))
        self.horse.refresh_from_db()
        self.assertEqual((self.horse.status, self.horse.location), ("放牧中", "見本牧場"))
        self.assertEqual(self.horse.status_changes.get().date, date(2026, 11, 10))

    def test_error_keeps_everything_and_saves_nothing(self):
        for bad in ({"weight_kg": "abc", "body": "本文B"}, {"note": "メモだけ"}, {"body": "x", "nochange": "on"}):
            page = self.send({self.horse: {"body": "消えてはいけない本文"}, self.second: bad})
            self.assertContains(page, "消えてはいけない本文")
            self.assertContains(page, "まだ何も保存していません")
        self.assertContains(self.send({self.horse: {"body": "日付なしの本文"}}, date=""), "日付なしの本文")
        self.assertContains(self.send({}), "本文を貼った馬も")
        self.assertEqual(Report.objects.count(), 0)

    def test_all_or_nothing(self):
        real = Report.save

        def save(report, *args, **kwargs):
            if report.horse_id == self.second.pk:
                raise RuntimeError("x")
            return real(report, *args, **kwargs)
        with mock.patch.object(Report, "save", save), self.assertRaises(RuntimeError):
            self.send({self.horse: {"body": "本文A", "weight_kg": 470}, self.second: {"body": "本文B"}})
        self.assertEqual((Report.objects.count(), HorseWeight.objects.count()), (0, 0))

    def test_wrong_horse_and_duplicate_need_confirm(self):
        rows = {self.horse: {"body": "ホースBは順調です。"}}
        page = self.send(rows)
        self.assertContains(page, "貼る欄を確かめてください")
        self.assertContains(page, "このまま保存する")
        self.assertEqual(Report.objects.count(), 0)
        self.send(rows, confirm="1")
        self.assertEqual(Report.objects.count(), 1)
        self.assertContains(self.send({self.horse: {"body": "ホースBは順調です。\r\n"}}), "もう登録されています")
        self.send({self.horse: {"body": "ホースAはホースBと併せました。"}})       # 自分の名前もあれば、知らせない
        self.assertEqual(Report.objects.count(), 2)

    def test_retired_while_open_is_not_dropped(self):
        self.horse.change_status("引退", date(2026, 11, 12))
        self.send({self.horse: {"body": "最後の近況"}})
        self.assertEqual(Report.objects.get().horse, self.horse)

    def test_photos(self):
        self.send({self.horse: {"photos": image(), "kind": "写真"}, self.second: {"body": "本文B", "photos": image("b.jpg")}})
        self.assertEqual(sorted(Photo.objects.values_list("horse__name", "report__horse__name")), [("ホースA", "ホースA"), ("ホースB", "ホースB")])
        with mock.patch("horses.photos.add_photo", side_effect=OSError("書けない")):
            page = self.client.post(self.url, self.data({self.third: {"body": "本文C", "photos": image()}}), follow=True)
        self.assertContains(page, "写真を取り込めませんでした")
        self.assertTrue(Report.objects.filter(horse=self.third).exists())
        page = self.send({self.horse: {"photos": SimpleUploadedFile("x.txt", b"x")}})
        self.assertContains(page, "もう一度選んで")

    def test_notes(self):
        place = lambda body, now: [n["place"] for n in batch.notes(self.horse, body, now, []) if n["kind"] == "place"]
        self.assertEqual(place("引き続き、見本ヒルズで調整されています。", "栗東・見本厩舎"), ["見本ヒルズ"])
        self.assertEqual(place("見本共同育成場で休養中です。", "見本共同育成場"), [])
        self.assertEqual(place("美浦・見本厩舎で調整されています。", "美浦 見本厩舎"), [])
        self.assertEqual(place("今週は坂路で追い切りました。", "見本牧場"), [])
        res = self.client.post(reverse("report_weight_guess"), {"body": BODY, "horse": self.horse.pk, "location": "別の牧場"}).json()
        self.assertEqual((res["kg"], [n["kind"] for n in res["notes"]]), (470, ["place"]))
        self.assertEqual(self.client.post(reverse("report_weight_guess"), {"body": BODY}).json(), {"kg": 470, "candidates": [470]})

    def test_notification_opens_this_page(self):
        with self.settings(APP_BASE_URL="https://example.com"):
            notice = reminders._club_notice(self.club, "check", date(2026, 11, 10), aware(2026, 11, 10, 18))
        self.assertTrue(notice.url.endswith(f"/reports/batch/?club={self.club.pk}"))
        self.assertIn(f"/reports/batch/?club={self.club.pk}", notice.discord)

    def test_no_horses(self):
        Horse.objects.all().delete()
        self.assertContains(self.client.get(reverse("report_batch")), "現役の馬がいません")
        Club.objects.all().delete()
        self.assertContains(self.client.get(reverse("report_batch")), "現役の馬がいません")
