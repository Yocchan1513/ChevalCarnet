"""写真の拡大表示(ライトボックス)のための属性。動きそのものはブラウザで確認する。"""
import re
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from horses.models import Club, Horse, Photo, Report


class LightboxMarkupTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.horse = Horse.objects.create(club=Club.objects.create(name="見本ホースクラブ"), name="ミナトノヒカリ")
        self.report = Report.objects.create(horse=self.horse, date=date(2026, 10, 1), body="近況")
        self.photos = [Photo.objects.create(horse=self.horse, report=self.report if i < 2 else None, image=f"photos/{i}.jpg", taken_on=date(2026, 10, 3 - i), taken_at="見本牧場",
                                            caption=f"説明{i}") for i in range(3)]

    def links(self, page):
        return re.findall(r"<a [^>]*data-lightbox=[^>]*>", page)

    def test_detail_main_photo_and_hidden_items(self):
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        group = f'data-lightbox="horse-{self.horse.pk}"'
        main = re.search(r'<a [^>]*id="gallery-link"[^>]*>', page).group()
        self.assertIn(group, main)
        self.assertIn('data-index="0"', main)
        items = [l for l in self.links(page) if "data-lb-item" in l and group in l]
        self.assertEqual(len(items), 3)                                  # この馬の写真すべてを前後に送れる
        self.assertIn('data-line1="2026/10/03 見本牧場 説明0"', items[0])
        self.assertIn('data-line2="出典: 自分で撮影"', items[0])
        for tag in self.links(page):
            self.assertIn('hx-boost="false"', tag)                       # リンクは hx-boost の対象外のまま
            self.assertRegex(tag, r'href="/photos/\d+/large\.webp\?v=\d+"')   # JS が無ければ表示用の大が開く

    def test_photo_tab_grid_opens_lightbox_and_keeps_edit_link(self):
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk]), {"tab": "photos"}).content.decode()
        grid = page.split('class="photo-grid"')[1]
        cells = [l for l in self.links(grid) if "data-index" in l and "data-lb-item" not in l]
        self.assertEqual([re.search(r'data-index="(\d+)"', c).group(1) for c in cells], ["0", "1", "2"])
        for p in self.photos:
            self.assertIn(reverse("photo_edit", args=[p.pk]), grid)

    def test_report_photos_are_grouped_by_report(self):
        for url in (reverse("report_list"), reverse("horse_detail", args=[self.horse.pk])):
            page = self.client.get(url).content.decode()
            report_links = [l for l in self.links(page) if f'data-lightbox="report-{self.report.pk}"' in l]
            self.assertEqual(len(report_links), 2, url)                  # その近況の写真だけ
            self.assertTrue(all("data-lb-item" in l for l in report_links))

    def test_dialog_and_script_once(self):
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        self.assertEqual(page.count('<dialog id="lightbox"'), 1)
        self.assertEqual(page.count("core/lightbox."), 1)
        dialog = page.split('<dialog id="lightbox"')[1].split("</dialog>")[0]
        for text in ("icon-chevron-left", "icon-chevron-right", "icon-x", "閉じる", "元の画像を開く", 'hx-boost="false"'):
            self.assertIn(text, dialog)

    def test_no_dialog_when_logged_out(self):
        self.client.logout()
        self.assertNotIn('<dialog id="lightbox"', self.client.get(reverse("login")).content.decode())
