"""汎用の読み取り。架空の請求書を PDF にして、文字のデータと画像(OCR)の両方で読む。名前・金額・クラブはすべて架空"""
import tempfile
from pathlib import Path
from unittest import mock, skipUnless

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from finance import paperless
from finance.extract import pipeline, reader, scan
from finance.extract.generic import GenericParser, cell_amount, kind_of, near_values, to_lines
from finance.models import Attachment, ExtractionCandidate, Invoice
from horses.models import Club, Horse

STYLE = """<style>@page{size:A4;margin:15mm} body{font-family:'Noto Sans CJK JP';font-size:11pt} table{border-collapse:collapse;width:100%;margin:6mm 0}
td,th{border:1px solid #000;padding:2mm;font-weight:normal} td.n{text-align:right}</style>"""
HEAD = "<p>発行日 2026年4月10日</p><h2>2026年3月分 ご請求書</h2><p>見本ホースクラブ</p><p>ご請求金額 {total} 円</p><p>お引き落とし日 2026年4月27日</p>"


def table(rows):
    body = "".join("<tr>" + "".join(f"<td class='{'n' if cell_amount(c) is not None else ''}'>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table>{body}</table>"


DOWN = [["馬名", "出資口数", "競走馬出資金", "維持費", "保険料", "小計"],
        ["ミホンノカゼ", "1", "5,000", "1,200", "300", "6,500"],
        ["ミホンノソラ", "2", "0", "2,400", "0", "2,400"],
        ["月会費", "", "", "", "", "3,300"],
        ["合計", "", "", "", "", "12,200"]]
ACROSS = [["馬名", "ミホンノカゼ", "ミホンノソラ"], ["出資金相当額", "5,000", "0"], ["割引額", "500", "0"], ["差引出資金", "4,500", "0"],
          ["維持費", "1,200", "2,400"], ["当月合計額", "5,700", "2,400"], ["分配金", "0", "0"]]


class Base(SimpleTestCase):
    def pdf(self, html):
        from weasyprint import HTML
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "x.pdf"
        HTML(string=STYLE + html).write_pdf(path)
        return path

    def read(self, html):
        return GenericParser().parse_layout(reader.layout_words(self.pdf(html)))

    def lines(self, res):
        return {h["name"]: {l["category"]: l["amount"] for l in h["lines"]} for h in res.fields["horses"]}

    def bad(self, res):
        return [c["name"] for c in res.checks if not c["ok"]]


class WordTests(SimpleTestCase):
    def test_amounts(self):
        self.assertEqual([cell_amount(x) for x in ("1,200", "¥1,200", "▲500", "-500", "1.200", "0円", "-")], [1200, 1200, -500, -500, 1200, 0, 0])
        self.assertEqual([cell_amount(x) for x in ("2026/03", "10%", "ミホン", "No.1")], [None] * 4)

    def test_kinds(self):
        pairs = {"維持費出資金": "維持費", "保険料出資金": "保険料", "競走馬出資金": "出資金", "その他出資金": "その他", "維持費出資金累計": "ignore",
                 "愛馬番号": "number", "当月出資金合計額（ご請求額）": "total", "割引充当額（▲）": "割引", "見たことのない欄": None}
        self.assertEqual({k: kind_of(k) for k in pairs}, pairs)


class LayoutTests(Base):
    def test_horses_down(self):
        res = self.read(HEAD.format(total="12,200") + table(DOWN))
        self.assertTrue(res.ok, self.bad(res))
        f = res.fields
        self.assertEqual((f["billing_month"], f["issue_date"], f["debit_date"], f["billed_total"]), ("2026-03", "2026-04-10", "2026-04-27", 12200))
        self.assertEqual(self.lines(res), {"ミホンノカゼ": {"出資金": 5000, "維持費": 1200, "保険料": 300}, "ミホンノソラ": {"維持費": 2400}})
        self.assertEqual(f["club_lines"], [{"category": "月会費", "amount": 3300}])

    def test_horses_across_with_discount_does_not_count_twice(self):
        res = self.read(HEAD.format(total="11,400") + "<p>月会費 3,300 円</p>" + table(ACROSS))
        self.assertTrue(res.ok, self.bad(res))
        self.assertEqual(self.lines(res), {"ミホンノカゼ": {"出資金": 5000, "割引": -500, "維持費": 1200}, "ミホンノソラ": {"維持費": 2400}})

    def test_heading_in_two_lines(self):
        rows = [[c.replace("競走馬出資金", "競走馬<br>出資金").replace("維持費", "維持費<br>出資金") for c in DOWN[0]]] + DOWN[1:]
        res = self.read(HEAD.format(total="12,200") + table(rows))
        self.assertTrue(res.ok, self.bad(res))
        self.assertEqual(self.lines(res)["ミホンノカゼ"], {"出資金": 5000, "維持費": 1200, "保険料": 300})

    def test_no_subtotal_column(self):
        rows = [r[:5] for r in DOWN[:3]]
        res = self.read(HEAD.format(total="8,900") + table(rows))
        self.assertTrue(res.ok, self.bad(res))

    def test_unknown_heading_is_asked_not_guessed(self):
        rows = [[c.replace("保険料", "見本調整") for c in DOWN[0]]] + DOWN[1:]
        res = self.read(HEAD.format(total="12,200") + table(rows))
        self.assertFalse(res.ok)
        self.assertTrue(any("見本調整" in n for n in self.bad(res)))
        words = reader.layout_words(self.pdf(HEAD.format(total="12,200") + table(rows)))
        res = GenericParser().parse_layout(words, labels={"見本調整": "その他"})      # クラブごとに覚えた見出し
        self.assertTrue(res.ok, self.bad(res))
        self.assertEqual(self.lines(res)["ミホンノカゼ"]["その他"], 300)

    def test_cumulative_column_is_not_an_amount(self):
        rows = [r + [x] for r, x in zip(DOWN, ("維持費累計", "99,000", "88,000", "", ""))]
        self.assertTrue(self.read(HEAD.format(total="12,200") + table(rows)).ok)

    def test_wrong_total_is_flagged(self):
        self.assertFalse(self.read(HEAD.format(total="12,300") + table(DOWN)).ok)

    def test_other_documents_are_rejected(self):
        letter = "<p>2026年4月15日</p><p>会員各位</p><p>募集の取り下げについて</p><p>出資金の下記金額を4月29日にお振り込みいたします。</p><p>競走馬出資金 27,000 円</p><p>合計 27,000 円</p>"
        for html in (letter, "<h1>2026年度 募集馬のご案内</h1>" + table([["馬名", "性別", "募集価格"], ["ミホンノカゼ", "牡", "40,000"]])):
            res = self.read(html)
            self.assertFalse(res.ok)
            self.assertFalse(res.has_required)

    def test_empty_page(self):
        self.assertFalse(GenericParser().parse_layout([[]]).ok)

    def test_row_without_shares_is_a_club_cost(self):
        rows = [["馬名", "総口数", "維持費", "その他", "小計"], ["ミホンノカゼ", "1000", "1,200", "0", "1,200"], ["ミホンノソラ", "500", "2,400", "0", "2,400"], ["見本グッズ", "", "", "800", "800"]]
        res = self.read(HEAD.format(total="4,400") + table(rows))
        self.assertTrue(res.ok, self.bad(res))
        self.assertEqual(len(res.fields["horses"]), 2)
        self.assertEqual(res.fields["club_lines"], [{"category": "その他", "amount": 800, "name": "見本グッズ"}])

    def test_month_in_a_note_is_not_the_billing_month(self):
        html = HEAD.format(total="12,200").replace("2026年3月分 ご請求書", "ご請求書") + table(DOWN) + "<p>2026年1月分までの集計額です。</p>"
        self.assertIsNone(self.read(html).fields["billing_month"])

    def test_payout_of_all_members_is_not_subtracted(self):
        """裏面の分配金の明細(出資者全員の分)を引かない。引落額を別に読めなければ、OK にしない"""
        back = "<p>総支払額 987,000</p>"
        res = self.read(HEAD.format(total="12,200") + table(DOWN) + back)
        self.assertEqual((res.fields["payout_total"], res.fields["net_total"]) if res.ok else None, None)
        self.assertTrue(any("お支払額" in n for n in self.bad(res)))
        res = self.read(HEAD.format(total="12,200") + "<p>差引ご請求金額 12,200 円</p>" + table(DOWN) + back)
        self.assertTrue(res.ok, self.bad(res))
        self.assertEqual((res.fields["payout_total"], res.fields["net_total"]), (0, 12200))

    def test_payout_is_subtracted_when_the_net_amount_agrees(self):
        res = self.read(HEAD.format(total="12,200") + "<p>お支払金額 700 円</p><p>差引ご請求金額 11,500 円</p>" + table(DOWN))
        self.assertTrue(res.ok, self.bad(res))
        self.assertEqual((res.fields["payout_total"], res.fields["net_total"]), (700, 11500))


class SplitWordTests(SimpleTestCase):
    """OCR が1つの言葉・数字を分けて返した時"""
    @staticmethod
    def word(text, x, y=.1, w=.04):
        return {"text": text, "x0": x, "x1": x + w, "top": y, "bottom": y + .015}

    def test_amount_split_at_the_comma(self):
        cells = to_lines([self.word("12,", .1, w=.02), self.word("345", .128, w=.03)], .8)[0]
        self.assertEqual([c.amount for c in cells], [12345])
        far = to_lines([self.word("12,", .1, w=.02), self.word("345", .5, w=.03)], .8)[0]
        self.assertEqual(len(far), 2)                                 # 離れた数字はつなげない

    def test_heading_split_in_two(self):
        lines = to_lines([self.word("当月", .1), self.word("発生", .16), self.word("4,560", .12, y=.14, w=.06)], .3)
        self.assertEqual(near_values(lines, r"当月発生", cell_amount), [4560])


class RereadTests(SimpleTestCase):
    """内訳が小計に合わない行だけを、升目ごとに読み直す"""
    KINDS = ["name", "出資金", "維持費", "total"]

    def run_row(self, texts, votes):
        texts = {(1, c): t for c, t in enumerate(texts)}
        votes = {(1, c): v for c, v in votes.items()}
        full = {(1, c): votes.get((1, c), {}) for c in range(4)}
        with mock.patch.object(scan, "vote_cells", return_value=full) as m:
            return scan._reread_row(None, [], [], 1, [1, 2], self.KINDS, texts), m.called

    def test_fixes_one_cell_only_when_the_sum_agrees(self):
        self.assertEqual(self.run_row(["ミホン", "5,000", "1,260", "6,200"], {2: {"1,200": 3, "1,260": 4}})[0], {(1, 2): "1200"})
        self.assertEqual(self.run_row(["ミホン", "5,000", "1,260", "6,200"], {2: {"1,280": 5}})[0], {})          # 合わない数字は採らない
        self.assertEqual(self.run_row(["ミホン", "5,000", "1,260", "6,200"], {2: {"1,200": 1}})[0], {})          # 1回だけでは採らない

    def test_row_that_already_agrees_is_not_read_again(self):
        self.assertEqual(self.run_row(["ミホン", "5,000", "1,200", "6,200"], {}), ({}, False))


@skipUnless(reader.ocr_available(), "tesseract が無い")
class OcrTests(Base):
    def test_scan_never_passes_with_wrong_amounts(self):
        path = self.pdf(HEAD.format(total="12,200") + table(DOWN))
        res = GenericParser().parse_layout(reader.ocr_layout_words(path), ocr=True)
        self.assertEqual((res.fields["billing_month"], res.fields["billed_total"]), ("2026-03", 12200))
        if res.ok:
            self.assertEqual(sorted(sum(l.values()) for l in self.lines(res).values()), [2400, 6500])


class PipelineTests(Base):
    def test_unknown_club_uses_the_generic_parser(self):
        path = self.pdf(HEAD.format(total="12,200") + table(DOWN))
        method, _, res = pipeline.extract(path, Club(name="見本"), use_ocr=False)
        self.assertEqual((method, res.parser, res.ok), ("pdf_text", "generic", True))

    def test_works_without_the_dedicated_parsers(self):
        with mock.patch.object(pipeline, "_DEDICATED", [("no_such_club", "X")]):
            self.assertEqual(list(pipeline._load_dedicated()), [])


class LabelTests(Base, TestCase):
    """候補の画面で見出しの意味を選ぶ → クラブごとに覚える → 読み直す"""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        ctx = self.settings(MEDIA_ROOT=Path(folder.name))
        ctx.enable()
        self.addCleanup(ctx.disable)
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club = Club.objects.create(name="見本ホースクラブ")
        self.horse = Horse.objects.create(club=self.club, name="登録名A")
        self.invoice = Invoice.objects.create(club=self.club, billing_month="2026-03")
        rows = [[c.replace("保険料", "見本調整") for c in DOWN[0]]] + DOWN[1:]
        content = self.pdf(HEAD.format(total="12,200") + table(rows)).read_bytes()
        self.att = Attachment.objects.create(invoice=self.invoice, original_name="x.pdf", file=ContentFile(content, name="x.pdf"))
        with mock.patch.object(reader, "ocr_available", return_value=False):
            self.client.post(reverse("extract_run", args=[self.att.pk]))
        self.cand = ExtractionCandidate.objects.get()

    def post(self, club_label, value, cand=None):
        cand = cand or self.cand
        data = {f"kind-{i}": h["kind"] or "" for i, h in enumerate(cand.fields_json["headings"])}
        index = next(i for i, h in enumerate(cand.fields_json["headings"]) if h["label"] == club_label)
        with mock.patch.object(reader, "ocr_available", return_value=False):
            return self.client.post(reverse("candidate_labels", args=[cand.pk]), {**data, f"kind-{index}": value}, follow=True)

    def test_choose_remember_and_read_again(self):
        self.assertFalse(self.cand.ok)
        self.assertContains(self.client.get(reverse("invoice_detail", args=[self.invoice.pk])), "分からない見出しがあります")
        self.cand.fields_json["horses"][0]["horse_id"] = self.horse.pk       # 手で結び付けた馬は、読み直しても残る
        self.cand.save()
        self.post("見本調整", "その他")
        self.assertEqual(list(self.club.invoice_labels.values_list("label", "kind")), [("見本調整", "その他")])     # 変えていない見出しは覚えない
        cand = ExtractionCandidate.objects.get()                              # 反映していない前の候補は置き換わる
        self.assertTrue(cand.ok, cand.fields_json["checks"])
        self.assertEqual(cand.fields_json["horses"][0]["horse_id"], self.horse.pk)
        self.assertIn({"category": "その他", "amount": 300}, cand.fields_json["horses"][0]["lines"])
        # 分からないに戻すと忘れる
        self.post("見本調整", "", cand)
        self.assertFalse(self.club.invoice_labels.exists())
        self.assertFalse(ExtractionCandidate.objects.get().ok)

    def test_other_clubs_are_not_affected(self):
        self.post("見本調整", "その他")
        self.assertEqual(pipeline._labels(Club.objects.create(name="別のクラブ")), {})

    def test_ignore_and_bad_values(self):
        self.post("見本調整", "でたらめ")
        self.assertFalse(self.club.invoice_labels.exists())
        self.post("見本調整", "ignore")
        self.assertFalse(ExtractionCandidate.objects.get().ok)                # 本当は金額なので、除くと合計に合わない

    def test_applied_candidate_is_kept(self):
        self.cand.applied_at = timezone.now()
        self.cand.save()
        self.post("見本調整", "その他")
        self.assertEqual(ExtractionCandidate.objects.count(), 2)

    def test_requires_login_and_post(self):
        url = reverse("candidate_labels", args=[self.cand.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.post(url).status_code, 302)


class AutoApplyTests(TestCase):
    def test_generic_result_is_applied_automatically_only_after_the_user_applied_one(self):
        club = Club.objects.create(name="見本")

        def candidate(month, parser="generic", method="pdf_text", **kw):
            inv = Invoice.objects.create(club=club, billing_month=month)
            att = Attachment.objects.create(invoice=inv, file="x.pdf", original_name="x.pdf")
            return ExtractionCandidate.objects.create(attachment=att, method=method, ok=True, fields_json={"parser": parser}, **kw)

        self.assertFalse(paperless._may_apply(club, candidate("2026-01")))
        self.assertTrue(paperless._may_apply(club, candidate("2026-02", parser="blooming")))
        candidate("2026-03", applied_at=timezone.now())
        self.assertTrue(paperless._may_apply(club, candidate("2026-04")))
        self.assertFalse(paperless._may_apply(club, candidate("2026-05", method="ocr_local")))
