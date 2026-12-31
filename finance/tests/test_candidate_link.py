"""読み取り候補の「未登録の馬」を、その場で馬に結び付ける。馬名・別名・金額はすべて架空"""
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from finance.extract.apply import add_alias, apply_candidate, match_horse
from finance.extract.numbers import norm_name
from finance.models import Attachment, ExtractionCandidate, Invoice
from horses.models import Club, Horse


def candidate_data(name, parser="generic"):
    return {"parser": parser, "billing_month": "2026-09", "billed_total": 9000, "net_total": 9000, "carryover": 0,
            "horses": [{"club_horse_no": None, "name": "ミナトノヒカリ", "total": 3000, "payout": 0,
                        "lines": [{"category": "維持費", "amount": 3000}]},
                       {"club_horse_no": None, "name": name, "total": 6000, "payout": 0,
                        "lines": [{"category": "出資金", "amount": 6000}]}],
            "club_lines": [],
            "checks": [{"name": "請求の対象月を読めた", "ok": True, "detail": ""},
                       {"name": "古い検算", "ok": False, "detail": "", "diff": 1}]}


class LinkTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club = Club.objects.create(name="見本ホースクラブ")
        self.other = Club.objects.create(name="サンプル愛馬会")
        self.minato = Horse.objects.create(club=self.club, name="ミナトノヒカリ")
        self.sora = Horse.objects.create(club=self.club, name="ソラノカナタ")
        self.ended = Horse.objects.create(club=self.club, name="ミホンノキセキ", status="出資終了", is_active=False)
        self.stranger = Horse.objects.create(club=self.other, name="アオバトン")
        self.invoice = Invoice.objects.create(club=self.club, billing_month="2026-09", billed_total=9000)
        self.att = Attachment.objects.create(invoice=self.invoice, original_name="見本.pdf",
                                             file=SimpleUploadedFile("x.pdf", b"%PDF-1.4 sample"))

    def make(self, name="Hero-99", parser="generic"):
        return ExtractionCandidate.objects.create(attachment=self.att, method="ocr_local", fields_json=candidate_data(name, parser))

    def link(self, cand, horse, remember=True, index=1):
        data = {"horse": horse.pk if horse else ""}
        if remember:
            data["remember"] = "1"
        return self.client.post(reverse("candidate_link", args=[cand.pk, index]), data)

    def test_unregistered_row_has_form_with_inactive_horses(self):
        self.make()
        res = self.client.get(reverse("invoice_detail", args=[self.invoice.pk]))
        self.assertContains(res, "未登録の馬(反映されません)")
        self.assertContains(res, "この馬として扱う")
        self.assertContains(res, f'<option value="{self.ended.pk}">ミホンノキセキ(出資終了)</option>', html=True)
        self.assertNotContains(res, f'<option value="{self.stranger.pk}">')

    def test_row_without_a_name_is_shown_by_its_position(self):
        """名前を読めなかった行。検算OK でも、反映で抜けることを上に出す"""
        cand = self.make(name="")
        url = reverse("invoice_detail", args=[self.invoice.pk])
        res = self.client.get(url)
        self.assertContains(res, "<strong>名前を読めなかった行(上から2頭目)</strong>", html=True)
        self.assertNotContains(res, "<strong>None</strong>", html=True)
        self.assertContains(res, "馬に結び付いていない行が1つあります(合わせて ¥6,000)")
        self.assertNotContains(res, 'name="remember"')
        self.assertIn("上から2頭目", " ".join(apply_candidate(self.invoice, cand.fields_json)))
        self.link(cand, self.sora)                       # 名前が空なら、別名には足さない
        self.sora.refresh_from_db()
        self.assertEqual(self.sora.aliases, "")
        res = self.client.get(url)
        self.assertNotContains(res, "馬に結び付いていない行")
        self.assertNotContains(res, "名前が空です")

    def test_link_and_remember_alias(self):
        cand = self.make()
        self.link(cand, self.sora)
        cand.refresh_from_db()
        self.sora.refresh_from_db()
        self.assertEqual(self.sora.aliases, "Hero-99")
        self.assertEqual(cand.fields_json["horses"][1]["horse_id"], self.sora.pk)
        self.assertEqual(cand.fields_json["horses"][1]["name"], "Hero-99")  # 読み取った名前は残す
        # 検算だけ計算し直す: 古い計算の検算は消え、読めたかの確認と結び付けの記録が残る
        names = [c["name"] for c in cand.fields_json["checks"]]
        self.assertNotIn("古い検算", names)
        self.assertIn("請求の対象月を読めた", names)
        self.assertIn("Hero-99: 手で結び付けた → ソラノカナタ", names)
        self.assertTrue(cand.ok)
        # 次の請求書: 表記ゆれ(全角・ダッシュの種類)があっても、別名で結び付く
        for variant in ("Ｈｅｒｏ－９９", "Hero‐99", "Hero−99", "hero - 99"):
            self.assertEqual(match_horse(self.club, {"name": variant}), self.sora, variant)
        res = self.client.get(reverse("invoice_detail", args=[self.invoice.pk]))
        self.assertNotContains(res, "未登録の馬(反映されません)")

    def test_link_without_alias_still_applies(self):
        cand = self.make("7Yaho")
        self.link(cand, self.ended, remember=False)
        self.ended.refresh_from_db()
        self.assertEqual(self.ended.aliases, "")
        cand.refresh_from_db()
        apply_candidate(self.invoice, cand.fields_json)
        self.assertTrue(self.invoice.lines.filter(horse=self.ended, category="出資金", amount=6000).exists())
        self.assertIsNone(match_horse(self.club, {"name": "7Yaho"}))  # ほかの候補には効かない

    def test_unlink_and_relink_keep_one_note(self):
        cand = self.make()
        self.link(cand, self.sora, remember=False)
        self.link(cand, None)
        cand.refresh_from_db()
        self.assertNotIn("horse_id", cand.fields_json["horses"][1])
        self.link(cand, self.ended, remember=False)
        cand.refresh_from_db()
        notes = [c["name"] for c in cand.fields_json["checks"] if "link" in c]
        self.assertEqual(notes, ["Hero-99: 手で結び付けた → ミホンノキセキ"])

    def test_other_club_horse_rejected(self):
        cand = self.make()
        self.link(cand, self.stranger)
        cand.refresh_from_db()
        self.assertNotIn("horse_id", cand.fields_json["horses"][1])
        self.stranger.refresh_from_db()
        self.assertEqual(self.stranger.aliases, "")

    def test_bad_index(self):
        cand = self.make()
        self.assertEqual(self.link(cand, self.sora, index=5).status_code, 404)

    def test_without_parser_keeps_checks(self):
        cand = self.make(parser="")
        self.link(cand, self.sora, remember=False)
        cand.refresh_from_db()
        self.assertIn("古い検算", [c["name"] for c in cand.fields_json["checks"]])
        self.assertFalse(cand.ok)

    def test_login_required(self):
        cand = self.make()
        self.client.logout()
        self.link(cand, self.sora)
        self.sora.refresh_from_db()
        self.assertEqual(self.sora.aliases, "")

    def test_add_alias_rules(self):
        self.assertEqual(add_alias(self.sora, "Hero-99"), (True, ""))
        self.assertFalse(add_alias(self.sora, "Hero–99")[0])  # そろえると同じ
        self.assertFalse(add_alias(self.sora, "ソラノカナタ")[0])
        self.assertFalse(add_alias(self.sora, "A,B")[0])
        self.assertFalse(add_alias(self.sora, "")[0])
        self.sora.aliases = "x" * 195
        added, reason = add_alias(self.sora, "Hero-77")
        self.assertFalse(added)
        self.assertIn("いっぱい", reason)

    def test_norm_name_dashes(self):
        self.assertEqual({norm_name(s) for s in ("Ｈｅｒｏ－９９", "Hero–99", "Hero‐99", "Hero-99", "Hero−99")}, {norm_name("Hero-99")})
        self.assertNotEqual(norm_name("ソラノカナター"), norm_name("ソラノカナタ-"))  # 長音はダッシュにしない


class KnownNamesTests(TestCase):
    """読み取りで馬名を寄せる先に、現役でない馬(出資終了・引退)も入れる"""

    def test_inactive_horses_are_known_after_active(self):
        from finance.extract.pipeline import _known_names
        club = Club.objects.create(name="見本ホースクラブ")
        Horse.objects.create(club=club, name="ミホンノキセキ", status="出資終了", is_active=False, aliases="Hero-99")
        Horse.objects.create(club=club, name="ミナトノヒカリ")
        self.assertEqual(_known_names(club), ["ミナトノヒカリ", "ミホンノキセキ", "Hero-99"])
