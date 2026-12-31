"""近況の本文の YouTube。ID は架空のもの。再生そのものはブラウザで確認する。"""
from datetime import date

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from horses.models import Club, Horse, Report
from horses.youtube import videos

A = "Abc_def-123"
B = "Zz9-Yy8_Xx7"


class VideoIdTests(SimpleTestCase):
    def test_url_forms(self):
        cases = {
            f"https://youtu.be/{A}": False,
            f"https://youtu.be/{A}?si=QQQQ&t=10": False,
            f"https://www.youtube.com/watch?v={A}": False,
            f"https://m.youtube.com/watch?feature=share&v={A}&t=3s": False,
            f"https://youtube.com/shorts/{A}?si=QQQQwwwwEEEErrrr": True,
            f"https://www.youtube.com/live/{A}": False,
            f"https://www.youtube-nocookie.com/embed/{A}": False,
        }
        for url, short in cases.items():
            with self.subTest(url=url):
                self.assertEqual(videos(f"動画です。\r\n{url}\r\n"), [{"id": A, "short": short}])

    def test_order_and_duplicates(self):
        text = f"https://youtu.be/{B}\nhttps://www.youtube.com/watch?v={A}\nhttps://youtu.be/{B}"
        self.assertEqual([v["id"] for v in videos(text)], [B, A])

    def test_not_videos(self):
        for text in ["", "動画はありません", f"https://youtu.be/{A}X",           # 12文字は ID でない
                     "https://youtu.be/short", "https://www.youtube.com/@channel",
                     f"https://example.com/watch?v={A}", f"https://notyoutube.com/shorts/{A}",
                     'https://youtu.be/"><script>x</scr']:
            with self.subTest(text=text):
                self.assertEqual(videos(text), [])


class VideoMarkupTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.horse = Horse.objects.create(club=Club.objects.create(name="見本ホースクラブ"), name="ミナトノヒカリ")
        Report.objects.create(horse=self.horse, date=date(2026, 10, 1),
                              body=f"動画を公開します。\nhttps://youtube.com/shorts/{A}?si=QQQQwwwwEEEErrrr\nhttps://youtu.be/{B}")

    def check(self, page):
        self.assertIn(f'<button type="button" class="yt-play" data-yt="{A}"', page)
        self.assertIn(f'src="https://i.ytimg.com/vi/{A}/hqdefault.jpg"', page)
        self.assertIn(f'href="https://www.youtube.com/shorts/{A}"', page)
        self.assertIn(f'href="https://www.youtube.com/watch?v={B}"', page)
        self.assertIn('class="yt yt-short"', page)
        self.assertNotIn("<iframe", page)                       # 押すまでは埋め込みを読まない

    def test_pages(self):
        for url in [reverse("horse_detail", args=[self.horse.pk]), reverse("report_list"),
                    reverse("report_list") + "?view=timeline"]:
            with self.subTest(url=url):
                self.check(self.client.get(url).content.decode())

    def test_no_video(self):
        Report.objects.all().update(body="動画はありません")
        self.assertNotIn("yt-play", self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode())
