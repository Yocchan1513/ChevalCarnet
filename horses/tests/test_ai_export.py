"""AI用のページ。値はすべて架空。"""
import io
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from horses.ai_export import build_markdown
from horses.models import Club, Horse, HorseWeight, Race, Report

SECRETS = ("90001", "ひみつのメモ", "出資金メモ", "自分用のメモ", "レースのメモ", "https://example.com/report", "別名の馬", "持口", "総口数", "777")


class Base(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.horse = Horse.objects.create(
            club=Club.objects.create(name="見本ホースクラブ"), name="ミナトノヒカリ", sex="牡", birth_year=date.today().year - 2, sire="サンプルパパ",
            dam="ミナトノユメ", dam_sire="ミホンオジイ", stable="見本厩舎", stable_area="栗東", status="育成中", location="見本牧場", club_horse_no="90001",
            shares=777, total_shares=7770, purchase_note="出資金メモ", memo="ひみつのメモ", report_url="https://example.com/report", aliases="別名の馬")

    def report(self, day, body="順調です", **kw):
        return Report.objects.create(horse=self.horse, date=date(2026, 5, day), kind="週報", body=body, **kw)


class MarkdownTests(Base):
    def test_intro_and_basics(self):
        text = build_markdown(self.horse)
        self.assertTrue(text.startswith("以下は一口馬主の出資馬の近況です。2歳・牡・育成中・在厩地 見本牧場\n"))
        for line in ("- 馬名:ミナトノヒカリ", "- 性別:牡", "- 年齢:2歳", "- 父:サンプルパパ", "- 母:ミナトノユメ", "- 母の父:ミホンオジイ",
                     "- 厩舎と所属:栗東 見本厩舎", "- ステータス:育成中", "- 在厩地:見本牧場", "- クラブ:見本ホースクラブ"):
            self.assertIn(line, text)

    def test_private_values_are_never_included(self):
        r = self.report(1, note="自分用のメモ")
        HorseWeight.objects.create(horse=self.horse, date=r.date, kg=450, source="report", report=r)
        Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 5, 2), finish=1, memo="レースのメモ")
        text = build_markdown(self.horse, "all")
        for secret in SECRETS:
            self.assertNotIn(secret, text)

    def test_body_is_kept_verbatim_and_fence_stays_closed(self):
        body = "## 見出しのような行\n\n  字下げ *強調* <b>タグ</b> & 記号\n```\nコード\n```\n末尾の空白  "
        self.report(1, body)
        text = build_markdown(self.horse, "all")
        self.assertIn(f"````text\n{body}\n````", text)

    def test_only_line_endings_are_normalized(self):
        self.report(1, "1行目\r\n2行目")
        text = build_markdown(self.horse)
        self.assertIn("1行目\n2行目", text)
        self.assertNotIn("\r", text)

    def test_report_details_and_newest_first(self):
        old = self.report(1, "古い近況", location="見本育成場")
        self.report(9, "新しい近況")
        HorseWeight.objects.create(horse=self.horse, date=old.date, kg=450, source="report", report=old)
        text = build_markdown(self.horse, "all")
        self.assertLess(text.index("新しい近況"), text.index("古い近況"))
        self.assertIn("### 2026/05/01 週報\n- 在厩場所:見本育成場\n- 馬体重:450kg", text)

    def test_empty_body(self):
        self.report(1, "")
        self.assertIn("(本文なし)", build_markdown(self.horse))

    def test_ranges(self):
        for day in range(1, 13):
            self.report(day, f"本文{day:02d}")
        def bodies(*args):
            text = build_markdown(self.horse, *args)
            return [d for d in range(1, 13) if f"本文{d:02d}" in text], text
        self.assertEqual(bodies("5")[0], [8, 9, 10, 11, 12])
        self.assertIn("直近5件 / 全12件", bodies("5")[1])
        self.assertEqual(bodies("10")[0], list(range(3, 13)))
        self.assertEqual(bodies("all")[0], list(range(1, 13)))
        found, text = bodies("since", date(2026, 5, 11))
        self.assertEqual(found, [11, 12])
        self.assertIn("2026/05/11 以降の2件 / 全12件", text)
        self.assertIn("該当する近況はありません", build_markdown(self.horse, "since", date(2030, 1, 1)))

    def test_weight_summary_is_short(self):
        self.assertIn("## 馬体重\n\n記録なし", build_markdown(self.horse))
        for day, kg in ((1, 460), (2, 474), (3, 488), (4, 492)):
            HorseWeight.objects.create(horse=self.horse, date=date(2026, 5, day), kg=kg)
        text = build_markdown(self.horse)
        self.assertIn("直近3回:474 → 488 → 492kg(2026/05/02〜2026/05/04)", text)
        self.assertNotIn("460", text)

    def test_unconfirmed_flagged_weight_is_marked(self):
        first = self.report(1, "x")
        HorseWeight.objects.create(horse=self.horse, date=first.date, kg=450, source="report", report=first)
        second = self.report(5, "y")
        flagged = HorseWeight.objects.create(horse=self.horse, date=second.date, kg=426, source="report", report=second)
        self.assertIn("直近2回:450 → 426kg（要確認）(", build_markdown(self.horse))
        HorseWeight.objects.create(horse=self.horse, date=date(2026, 5, 6), kg=428)
        self.assertIn("直近3回:450 → 426（要確認） → 428kg(", build_markdown(self.horse))
        flagged.checked_kg = flagged.kg
        flagged.save()
        self.assertNotIn("要確認", build_markdown(self.horse))

    def test_flag_uses_older_record_outside_the_recent_three(self):
        for day, kg in ((1, 450), (2, 452), (3, 454)):
            HorseWeight.objects.create(horse=self.horse, date=date(2026, 5, day), kg=kg)
        r = self.report(4, "x")
        HorseWeight.objects.create(horse=self.horse, date=r.date, kg=426, source="report", report=r)
        self.assertIn("直近3回:452 → 454 → 426kg（要確認）(", build_markdown(self.horse))

    def test_memos_only_when_asked(self):
        self.report(1, note="自分用のメモ\r\n2行目")
        Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 5, 2), finish=1, memo="レースのメモ")
        off = build_markdown(self.horse, "all")
        on = build_markdown(self.horse, "all", memo=True)
        for memo in ("ひみつのメモ", "自分用のメモ", "レースのメモ", "自分用メモ"):
            self.assertNotIn(memo, off)
        self.assertIn("## 自分用メモ\n\n```text\nひみつのメモ\n```", on)
        self.assertIn("自分用メモ:\n```text\n自分用のメモ\n2行目\n```", on)
        self.assertIn("自分用メモ レースのメモ", on)
        for secret in ("90001", "出資金メモ", "https://example.com/report"):
            self.assertNotIn(secret, on)

    def test_races(self):
        Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 3, 1), race_name="架空賞", finish=4, weight_kg=450)
        Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 4, 1), race_name="見本特別", venue="東京", finish=1, distance=1600, surface="芝", going="良",
                            jockey="見本 太郎", carried_weight=Decimal("55.0"), time_seconds=Decimal("94.5"), last_3f=Decimal("34.2"), passing="5-5-3", weight_kg=462)
        Race.objects.create(horse=self.horse, kind=Race.PLAN, date=date(2026, 12, 1), race_name="予定のレース")
        Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 4, 2), race_name="中止のレース", outcome="競走中止")
        text = build_markdown(self.horse)
        for part in ("見本特別(東京・", "1着 / 芝1600m / 馬場 良", "騎手 見本 太郎", "斤量 55.0kg", "タイム 1:34.5", "上がり3F 34.2", "通過順 5-5-3", "馬体重 462kg(+12)", "予定のレース", "競走中止"):
            self.assertIn(part, text)
        self.assertNotIn("中止着", text)


class ViewTests(Base):
    def url(self, name="horse_ai"):
        return reverse(name, args=[self.horse.pk])

    def test_login_required(self):
        self.client.logout()
        for name in ("horse_ai", "horse_ai_md"):
            self.assertEqual(self.client.get(self.url(name)).status_code, 302)

    def test_detail_links_to_the_page(self):
        self.assertIn(self.url(), self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode())

    def test_page_has_copy_and_download_and_keeps_range(self):
        self.report(1)
        res = self.client.get(self.url(), {"range": "since", "since": "2026-05-01"})
        page = res.content.decode()
        self.assertIn('data-copy-target="ai-text"', page)
        self.assertIn('id="ai-text"', page)
        self.assertIn(self.url("horse_ai_md") + "?range=since&amp;since=2026-05-01", page)
        self.assertIn("以下は一口馬主の出資馬の近況です", page)
        self.assertIn("2026/05/01 以降の1件", res.context["markdown"])

    def test_markdown_file(self):
        self.report(1, "<b>本文</b>")
        res = self.client.get(self.url("horse_ai_md"), {"range": "all"})
        self.assertEqual(res["Content-Type"], "text/markdown; charset=utf-8")
        self.assertIn("attachment", res["Content-Disposition"])
        self.assertIn("filename*=", res["Content-Disposition"])
        self.assertIn("<b>本文</b>", res.content.decode())

    def test_memo_checkbox_is_off_by_default_and_carried_to_the_file(self):
        res = self.client.get(self.url())
        self.assertNotIn("ひみつのメモ", res.context["markdown"])
        self.assertNotRegex(res.content.decode(), r'name="memo"[^>]*checked')
        res = self.client.get(self.url(), {"memo": "1"})
        self.assertIn("ひみつのメモ", res.context["markdown"])
        self.assertRegex(res.content.decode(), r'name="memo"[^>]*checked')
        self.assertIn("memo=1", res.context["query"])
        self.assertIn("ひみつのメモ", self.client.get(self.url("horse_ai_md"), {"memo": "1"}).content.decode())
        self.assertNotIn("ひみつのメモ", self.client.get(self.url("horse_ai_md")).content.decode())

    def test_bad_range_falls_back_with_a_message(self):
        for params in ({"range": "x"}, {"range": "since", "since": "abc"}, {"range": "since"}):
            res = self.client.get(self.url(), params)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.context["range"], "5")
            self.assertTrue(res.context["range_error"])

    def test_sample_data_page(self):
        Horse.objects.all().delete()
        Club.objects.all().delete()
        with tempfile.TemporaryDirectory() as d, override_settings(MEDIA_ROOT=Path(d)):
            call_command("sample_data", stdout=io.StringIO())
        horse = Horse.objects.get(name="ハルカゼレイナ")
        res = self.client.get(reverse("horse_ai", args=[horse.pk]), {"range": "all"})
        self.assertIn("直近3回:", res.context["markdown"])
