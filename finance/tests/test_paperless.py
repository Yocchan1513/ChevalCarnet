"""Paperless-ngx からの請求書の取り込み。Paperless の API は偽物(FakeClient)、データは sample_data の架空のもの。金額もすべて架空。"""
import io
import tempfile
import urllib.error
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import health, scheduler
from finance import paperless
from finance.extract.base import ParseResult
from finance.models import Attachment, ExtractionCandidate, Invoice, PaperlessDocument
from finance.months import add_months, month_of
from horses import attention
from horses.models import AppSetting, Club, Horse

TOKEN = "fake-token-0123456789abcdef"
PAPERLESS = dict(PAPERLESS_URL="https://paperless.example", PAPERLESS_TOKEN=TOKEN)
JST = dt_timezone(timedelta(hours=9))


class FakeClient:
    """paperless.Client と同じ形の偽物。読むだけ(書き込む道具を持たない)。ダウンロードした書類IDを記録する"""

    def __init__(self, docs, correspondents, fail=False, broken=()):
        self.docs, self.names, self.fail, self.broken = docs, correspondents, fail, set(broken)
        self.downloads = []

    def document_type_id(self, name):
        if self.fail:
            raise paperless.PaperlessError("接続できません: [Errno -2] Name or service not known")
        return 7 if name == "請求書" else None

    def correspondents(self):
        return dict(self.names)

    def documents(self, type_id):
        assert type_id == 7
        return iter([dict(d) for d in self.docs])

    def original(self, doc_id):
        self.downloads.append(doc_id)
        if doc_id in self.broken:
            raise paperless.PaperlessError("HTTP 404(/api/documents/%d/download/)" % doc_id)
        return b"%PDF-1.4 fake " + str(doc_id).encode()


def parsed(month, horse_name=None, total=9900, ok=True):
    """読み取りの結果(架空)。month が None なら対象月を読めなかった"""
    res = ParseResult(parser="fake")
    res.fields.update({"billing_month": month, "billed_total": total if month else None, "net_total": total, "payout_total": 0,
                       "carryover": 0, "issue_date": None, "debit_date": None,
                       "horses": [{"club_horse_no": None, "name": horse_name, "payout": 0, "lines": [{"category": "維持費", "amount": total}]}]
                       if horse_name else [], "club_lines": [] if horse_name else [{"category": "月会費", "amount": total}],
                       "attempts": [{"method": "pdf_text", "ok": ok, "note": "検算がすべて合った" if ok else "必要な項目を読めなかった"}]})
    res.check("請求の対象月を読めた", month is not None)
    if month:
        res.check("明細の合計が請求金額と一致", ok)
    return res


@override_settings(**PAPERLESS)
class ImportTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        media = override_settings(MEDIA_ROOT=Path(self.tmp.name))
        media.enable()
        self.addCleanup(media.disable)
        call_command("sample_data", stdout=io.StringIO())
        PaperlessDocument.objects.all().delete()     # sample_data の例は画面の確認用。ここでは空から始める
        AppSetting.objects.filter(key=paperless.LAST_RUN).delete()
        self.mihon, self.sample = Club.objects.get(name="見本ホースクラブ"), Club.objects.get(name="サンプル愛馬会")
        today = timezone.localdate()
        self.last, self.before = add_months(month_of(today), -1), add_months(month_of(today), -2)
        self.draft = Invoice.objects.get(club=self.mihon, billing_month=self.last)       # 原本の付いた下書き
        self.done = Invoice.objects.get(club=self.mihon, billing_month=self.before)      # 確定済み
        self.empty_draft = Invoice.objects.create(club=self.sample, billing_month="2026-02", billed_total=5000, net_total=5000)  # 手で作った下書き(原本なし)
        self.names = {1: "見本ホースクラブ", 2: "サンプル愛馬会", 3: "どこかの会社"}
        self.docs = [
            {"id": 101, "title": "見本 新しい月の請求書", "correspondent": 1, "original_file_name": "seikyu-101.pdf", "mime_type": "application/pdf"},
            {"id": 102, "title": "見本 確定済みの月", "correspondent": 1},
            {"id": 103, "title": "見本 原本の付いた下書きの月", "correspondent": 1},
            {"id": 104, "title": "サンプル 手で作った下書きの月", "correspondent": 2},
            {"id": 105, "title": "サンプル 読めないスキャン", "correspondent": 2},
            {"id": 106, "title": "ほかの会社の請求書", "correspondent": 3},
            {"id": 107, "title": "サンプル 新しい月(検算が合わない)", "correspondent": 2},
        ]
        self.reads = {101: parsed("2026-03", "ミナトノヒカリ"), 102: parsed(self.before), 103: parsed(self.last),
                      104: parsed("2026-02", "ハルカゼレイナ"), 105: parsed(None, ok=False), 107: parsed("2026-04", "ハルカゼレイナ", ok=False)}
        self.client_ = FakeClient(self.docs, self.names)
        self.now = datetime(2026, 5, 10, 6, 10, tzinfo=JST)

    def fake_read(self, content, filename, club):
        doc_id = int(content.rsplit(b" ", 1)[1])
        return "pdf_text", ["(架空の文字)"], self.reads[doc_id]

    def run_import(self, **kw):
        with mock.patch.object(paperless, "_read", side_effect=self.fake_read):
            return paperless.run(client=self.client_, now=self.now, **kw)

    def test_dry_run_lists_and_saves_nothing(self):
        before = (Invoice.objects.count(), Attachment.objects.count(), ExtractionCandidate.objects.count())
        out = {o.doc_id: o for o in self.run_import(dry_run=True)}
        self.assertEqual({k: o.result for k, o in out.items()}, {
            101: "imported", 102: "exists", 103: "exists", 104: "attached", 105: "failed", 106: "no_club", 107: "imported"})
        self.assertEqual(out[102].reason, "確定済みの請求書がある")
        self.assertEqual(out[103].reason, "原本の付いた下書きがある")
        self.assertEqual((Invoice.objects.count(), Attachment.objects.count(), ExtractionCandidate.objects.count()), before)
        self.assertFalse(PaperlessDocument.objects.exists())
        self.assertNotIn(106, self.client_.downloads)      # 対象外のクラブはダウンロードもしない

    def test_import_creates_drafts_attaches_and_records(self):
        self.run_import()
        rec = {d.doc_id: d for d in PaperlessDocument.objects.all()}
        self.assertEqual(sorted(rec), [101, 102, 103, 104, 105, 107])     # 対象外(106)は記録しない
        # 新しい月: 下書きを作り、原本と候補を付け、検算が合ったので反映(確定はしない)
        new = Invoice.objects.get(club=self.mihon, billing_month="2026-03")
        self.assertEqual(new.status, Invoice.DRAFT)
        self.assertEqual(new.billed_total, 9900)
        self.assertEqual(rec[101].invoice, new)
        att = new.attachments.get()
        self.assertEqual(att.original_name, "seikyu-101.pdf")
        self.assertEqual(att.file.read(), b"%PDF-1.4 fake 101")
        self.assertIsNotNone(att.candidates.get().applied_at)
        self.assertTrue(new.lines.filter(horse__name="ミナトノヒカリ", category="維持費", amount=9900).exists())
        # 検算が合わない新しい月: 下書きと候補は作るが、反映しない
        unsure = Invoice.objects.get(club=self.sample, billing_month="2026-04")
        self.assertIsNone(unsure.attachments.get().candidates.get().applied_at)
        self.assertEqual(rec[107].reason, "読み取りの検算が合わない")
        # 手で作った下書き(原本なし): 原本と候補を付けるだけで、数字は変えない
        self.empty_draft.refresh_from_db()
        self.assertEqual((rec[104].result, rec[104].invoice), ("attached", self.empty_draft))
        self.assertEqual(self.empty_draft.billed_total, 5000)
        self.assertIsNone(self.empty_draft.attachments.get().candidates.get().applied_at)
        # 確定済み・原本の付いた下書きは何もしない(記録とリンクだけ)
        self.assertEqual((rec[102].result, rec[102].invoice), ("exists", self.done))
        self.assertEqual(self.done.attachments.count(), 0)
        self.assertEqual(self.draft.attachments.count(), 1)
        self.assertEqual(rec[105].result, "failed")
        self.assertIn("請求の対象月を読めなかった", rec[105].reason)
        self.assertEqual(Invoice.objects.filter(status=Invoice.CONFIRMED).count(), 1)     # 自動で確定しない

    def test_second_run_does_not_repeat(self):
        self.run_import()
        self.client_.downloads.clear()
        self.assertEqual([o.result for o in self.run_import()], ["no_club"])
        self.assertEqual(self.client_.downloads, [])
        self.assertEqual(Invoice.objects.filter(club=self.mihon, billing_month="2026-03").count(), 1)

    def test_club_set_later_is_picked_up(self):
        self.run_import()
        Club.objects.filter(pk=self.sample.pk).update(paperless_correspondent="どこかの会社")
        self.reads[106] = parsed("2026-06", "ハルカゼレイナ")
        self.assertEqual([o.result for o in self.run_import()], ["imported"])

    def test_download_failure_is_not_recorded_and_others_continue(self):
        self.client_.broken = {101}
        out = {o.doc_id: o.result for o in self.run_import()}
        self.assertEqual(out[101], "error")
        self.assertEqual(out[104], "attached")
        self.assertFalse(PaperlessDocument.objects.filter(doc_id=101).exists())   # 次の回にまた試す

    def test_error_while_importing_is_recorded_once(self):
        with mock.patch.object(paperless, "apply_candidate", side_effect=RuntimeError("こわれた")):
            out = {o.doc_id: o for o in self.run_import()}
        self.assertEqual(out[101].result, "failed")
        self.assertEqual(PaperlessDocument.objects.get(doc_id=101).reason, "取り込みでエラー(RuntimeError)")
        self.assertFalse(Invoice.objects.filter(club=self.mihon, billing_month="2026-03").exists())   # 書き込みは巻き戻る

    def test_retry_failed_document(self):
        self.run_import()
        with self.assertRaises(ValueError):
            paperless.retry(101, client=self.client_)          # 取り込めたものはやり直さない
        self.reads[105] = parsed("2026-01", "ハルカゼレイナ")
        with mock.patch.object(paperless, "_read", side_effect=self.fake_read):
            found = paperless.retry(105, client=self.client_, now=self.now)
        self.assertEqual(found.result, "imported")
        self.assertEqual(PaperlessDocument.objects.get(doc_id=105).result, "imported")

    def test_retry_after_deleting_the_draft(self):
        self.run_import()
        Invoice.objects.get(club=self.mihon, billing_month="2026-03").delete()      # 間違えた月の下書きを消した
        self.reads[101] = parsed("2026-05", "ミナトノヒカリ")
        with mock.patch.object(paperless, "_read", side_effect=self.fake_read):
            found = paperless.retry(101, client=self.client_, now=self.now)
        self.assertEqual((found.result, found.month), ("imported", "2026-05"))
        self.assertEqual(PaperlessDocument.objects.get(doc_id=101).invoice.billing_month, "2026-05")

    def test_retry_of_document_no_longer_an_invoice_removes_the_record(self):
        self.run_import()
        self.client_.docs = [d for d in self.docs if d["id"] != 105]       # Paperless でドキュメントタイプを直した
        self.assertIsNone(paperless.retry(105, client=self.client_))
        self.assertFalse(PaperlessDocument.objects.filter(doc_id=105).exists())
        self.assertFalse(any(a.get("retry") for a in attention.items()))

    def test_scheduled_run_is_limited_and_continues_next_time(self):
        with override_settings(PAPERLESS_PER_RUN=2), mock.patch.object(paperless, "client_from_settings", return_value=self.client_), \
                mock.patch.object(paperless, "_read", side_effect=self.fake_read):
            self.assertEqual(paperless.run_and_record(self.now), 1)            # 101(作った)・102(既にある)
            self.assertEqual(sorted(PaperlessDocument.objects.values_list("doc_id", flat=True)), [101, 102])
            paperless.run_and_record(self.now)
            paperless.run_and_record(self.now)
        self.assertEqual(sorted(PaperlessDocument.objects.values_list("doc_id", flat=True)), [101, 102, 103, 104, 105, 107])

    def test_notes_from_applying_are_kept(self):
        self.reads[101] = parsed("2026-03", "まだ登録していない馬")
        self.run_import()
        self.assertIn("未登録の馬があります", PaperlessDocument.objects.get(doc_id=101).reason)
        self.assertIn("未登録の馬があります", next(a["detail"] for a in attention.items() if "2026/03 の下書き" in a["title"]))

    def test_retry_keeps_record_when_unreachable(self):
        self.run_import()
        self.client_.fail = True
        with self.assertRaises(paperless.PaperlessError):
            paperless.retry(105, client=self.client_)
        self.assertEqual(PaperlessDocument.objects.get(doc_id=105).result, "failed")

    # --- 画面 ---
    def login(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))

    def test_attention_shows_drafts_until_confirmed_and_failed_with_retry(self):
        self.run_import()
        self.login()
        page = self.client.get(reverse("attention_list")).content.decode()
        self.assertIn("見本ホースクラブ 2026/03 の下書き(Paperless から)", page)
        self.assertIn("読み取りを反映しました。原本と見比べて確定してください", page)     # 検算が合っていても出す
        self.assertIn("サンプル愛馬会 2026/02 の下書き(Paperless から)", page)
        self.assertIn("サンプル愛馬会 2026/04 の下書き(Paperless から)", page)
        self.assertEqual(page.count("サンプル愛馬会 2026/04"), 1)                 # 要確認の候補と二重に出さない
        self.assertIn("Paperless「サンプル 読めないスキャン」", page)
        self.assertIn("請求の対象月を読めなかった(必要な項目を読めなかった)", page)
        self.assertIn(f'action="{reverse("paperless_retry", args=[105])}"', page)
        self.assertIn('href="https://paperless.example/documents/105/details" target="_blank"', page)
        self.assertNotIn("見本 確定済みの月", page)
        new = Invoice.objects.get(club=self.mihon, billing_month="2026-03")
        new.status = Invoice.CONFIRMED
        new.save()
        self.assertNotIn("見本ホースクラブ 2026/03 の下書き", self.client.get(reverse("attention_list")).content.decode())

    def test_resolve_hides_failed_document_and_retry_still_works(self):
        self.run_import()
        self.login()
        page = self.client.get(reverse("attention_list")).content.decode()
        self.assertIn(f'action="{reverse("paperless_resolve", args=[105])}"', page)
        res = self.client.post(reverse("paperless_resolve", args=[105]), {"next": reverse("home")})
        self.assertRedirects(res, reverse("home"), fetch_redirect_response=False)
        rec = PaperlessDocument.objects.get(doc_id=105)
        self.assertEqual(rec.result, "resolved")
        self.assertIn("請求の対象月を読めなかった", rec.reason)                     # 理由は残す
        self.assertNotIn("サンプル 読めないスキャン", self.client.get(reverse("attention_list")).content.decode())
        self.client_.downloads.clear()
        self.run_import()
        self.assertNotIn(105, self.client_.downloads)                          # 二度と試さない
        self.client.post(reverse("paperless_resolve", args=[101]))             # 読めなかった書類だけ
        self.assertEqual(PaperlessDocument.objects.get(doc_id=101).result, "imported")
        self.reads[105] = parsed("2026-01", "ハルカゼレイナ")
        with mock.patch.object(paperless, "_read", side_effect=self.fake_read):
            self.assertEqual(paperless.retry(105, client=self.client_, now=self.now).result, "imported")

    def test_retry_view(self):
        self.run_import()
        self.login()
        self.reads[105] = parsed("2026-01", "ハルカゼレイナ")
        with mock.patch.object(paperless, "client_from_settings", return_value=self.client_), \
                mock.patch.object(paperless, "_read", side_effect=self.fake_read):
            res = self.client.post(reverse("paperless_retry", args=[105]))
        invoice = Invoice.objects.get(club=self.sample, billing_month="2026-01")
        self.assertRedirects(res, reverse("invoice_detail", args=[invoice.pk]), fetch_redirect_response=False)
        self.client_.fail = True
        with mock.patch.object(paperless, "client_from_settings", return_value=self.client_):
            res = self.client.post(reverse("paperless_retry", args=[105]), {"next": reverse("attention_list")})
        self.assertRedirects(res, reverse("attention_list"), fetch_redirect_response=False)

    def test_invoice_detail_links_to_paperless(self):
        self.run_import()
        self.login()
        page = self.client.get(reverse("invoice_detail", args=[self.done.pk])).content.decode()
        self.assertIn('href="https://paperless.example/documents/102/details"', page)
        self.assertIn("この書類は取り込んでいません(確定済みの請求書がある)", page)
        with override_settings(PAPERLESS_URL=""):
            self.assertNotIn("Paperless で開く", self.client.get(reverse("invoice_detail", args=[self.done.pk])).content.decode())

    def test_club_form_has_correspondent_field(self):
        self.login()
        self.assertContains(self.client.get(reverse("club_update", args=[self.mihon.pk])), 'name="paperless_correspondent"')

    # --- コマンド ---
    def command(self, *args):
        out = io.StringIO()
        with mock.patch.object(paperless, "client_from_settings", return_value=self.client_), \
                mock.patch.object(paperless, "_read", side_effect=self.fake_read):
            call_command("import_paperless_invoices", *args, stdout=out, stderr=io.StringIO())
        return out.getvalue()

    def test_command_dry_run_shows_titles_and_months_only(self):
        text = self.command("--dry-run")
        self.assertIn("#101  見本 新しい月の請求書  2026/03  → 作る", text)
        self.assertIn("#104  サンプル 手で作った下書きの月  2026/02  → 原本を付ける", text)
        self.assertIn("→ 飛ばす(既にある)(確定済みの請求書がある)", text)
        self.assertIn("#105  サンプル 読めないスキャン  -  → 読めない", text)
        self.assertIn("#106  ほかの会社の請求書  -  → 飛ばす(対象外)", text)
        self.assertIn("何も保存していません", text)
        self.assertNotIn("9,900", text)
        self.assertNotIn("9900", text)
        self.assertFalse(PaperlessDocument.objects.exists())

    def test_command_import_and_retry(self):
        self.assertIn("→ 下書きを作った", self.command())
        self.assertEqual(self.command(), "#106  ほかの会社の請求書  -  → 飛ばした(対象外)(発信元「どこかの会社」のクラブが無い)\n")   # 2回目は対象外だけ
        self.reads[105] = parsed("2026-01", "ハルカゼレイナ")
        self.assertIn("#105  サンプル 読めないスキャン  2026/01  → 下書きを作った", self.command("--retry", "105"))

    def test_command_unreachable(self):
        self.client_.fail = True
        with self.assertRaises(CommandError) as ctx:
            self.command()
        self.assertNotIn(TOKEN, str(ctx.exception))

    @override_settings(PAPERLESS_URL="", PAPERLESS_TOKEN="")
    def test_command_not_configured(self):
        with self.assertRaises(CommandError):
            call_command("import_paperless_invoices", stdout=io.StringIO())


@override_settings(**PAPERLESS)
class ScheduleAndHealthTests(TestCase):
    def test_scheduler_runs_at_ten_past_every_six_hours(self):
        with mock.patch.object(paperless, "run_and_record") as run, mock.patch.object(scheduler, "send_all"), \
                mock.patch.object(scheduler, "make_photo_variants"), mock.patch.object(scheduler.health, "run"), \
                mock.patch.object(scheduler.mailwatch, "check_and_notify"):
            for h, m in ((0, 10), (6, 10), (12, 10), (18, 10), (6, 0), (7, 10), (6, 11)):
                scheduler.tick(datetime(2026, 5, 10, h, m, tzinfo=JST))
        self.assertEqual([c.args[0].hour for c in run.call_args_list], [0, 6, 12, 18])

    def test_unreachable_is_recorded_not_raised_and_shown_daily(self):
        now = datetime(2026, 5, 10, 6, 10, tzinfo=JST)
        with mock.patch.object(paperless, "client_from_settings", return_value=FakeClient([], {}, fail=True)), \
                self.assertLogs("finance.paperless", "WARNING") as logs:
            self.assertEqual(paperless.run_and_record(now), 0)
        self.assertNotIn(TOKEN, "\n".join(logs.output))
        with mock.patch("core.health.deliver") as deliver:
            health.send_daily(datetime(2026, 5, 11, 8, 0, tzinfo=JST))
        text = deliver.call_args.args[0].body
        self.assertIn("Paperless の取り込み: ⚠ 2026/05/10 06:10 に失敗(接続できません", text)
        self.assertIn("最後の成功 まだありません)", text)
        with mock.patch.object(paperless, "client_from_settings", return_value=FakeClient([], {})):
            paperless.run_and_record(now + timedelta(hours=6))
        self.assertEqual(paperless.health_line(health._text), "Paperless の取り込み: 2026/05/10 12:10 成功")

    @override_settings(PAPERLESS_URL="", PAPERLESS_TOKEN="")
    def test_not_configured_does_nothing(self):
        with mock.patch.object(paperless, "run") as run:
            paperless.run_and_record(datetime(2026, 5, 10, 6, 10, tzinfo=JST))
        run.assert_not_called()
        self.assertEqual(paperless.health_line(health._text), "Paperless の取り込み: 未設定")


class ClientTests(TestCase):
    """本物の Client の HTTP の組み立て(送る部分は偽物。GET だけ、トークンはヘッダーだけ)"""

    def response(self, body):
        res = mock.MagicMock()
        res.__enter__.return_value.read.return_value = body
        return res

    def test_pages_header_and_original(self):
        calls = []

        def urlopen(req, timeout):
            calls.append(req)
            url = req.full_url
            if "/api/document_types/" in url:
                return self.response(b'{"next": null, "results": [{"id": 7, "name": "\\u8acb\\u6c42\\u66f8"}]}')
            if "/api/documents/" in url and "download" not in url:
                nxt = b'"https://paperless.example/api/documents/?page=2"' if "page=1" in url else b"null"
                return self.response(b'{"next": %s, "results": [{"id": %d}]}' % (nxt, 1 if "page=1" in url else 2))
            return self.response(b"%PDF-1.4")
        client = paperless.Client("https://paperless.example/", TOKEN)
        with mock.patch.object(client._opener, "open", side_effect=urlopen):
            self.assertEqual(client.document_type_id("請求書"), 7)
            self.assertEqual([d["id"] for d in client.documents(7)], [1, 2])
            self.assertEqual(client.original(1), b"%PDF-1.4")
        self.assertTrue(all(r.get_method() == "GET" for r in calls))
        self.assertTrue(all(r.get_header("Authorization") == f"Token {TOKEN}" for r in calls))
        self.assertFalse(any(TOKEN in r.full_url for r in calls))
        self.assertIn("document_type__id=7", calls[1].full_url)
        self.assertTrue(calls[-1].full_url.endswith("/api/documents/1/download/?original=true"))
        self.assertNotIn(TOKEN, repr(client))

    def test_errors_do_not_include_token(self):
        client = paperless.Client("https://paperless.example", TOKEN)
        for err in (urllib.error.URLError("Name or service not known"),
                    urllib.error.HTTPError("https://paperless.example/api/", 401, "Unauthorized", {}, None)):
            with mock.patch.object(client._opener, "open", side_effect=err), self.assertRaises(paperless.PaperlessError) as ctx:
                client.correspondents()
            self.assertNotIn(TOKEN, str(ctx.exception))


@override_settings(**PAPERLESS)
class ManualRunTests(TestCase):
    """画面の「今すぐ取り込む」: 予約 → scheduler が別のスレッドで取り込む。Paperless の API は偽物、データは sample_data"""
    setUp = ImportTests.setUp
    fake_read = ImportTests.fake_read

    def tearDown(self):
        paperless._manual_thread = None

    def tick(self, now=None, start=None):
        """scheduler の毎分の処理。スレッドは使わず、その場で動かす(テストの DB は別のスレッドから見えないため)"""
        start = start or (lambda fn, *args: fn(*args))
        with override_settings(PAPERLESS_PER_RUN=1), mock.patch.object(paperless, "client_from_settings", return_value=self.client_), \
                mock.patch.object(paperless, "_read", side_effect=self.fake_read), mock.patch.object(paperless, "_start", side_effect=start), \
                mock.patch.object(scheduler, "send_all"), mock.patch.object(scheduler, "make_photo_variants"), \
                mock.patch.object(scheduler.mailwatch, "check_and_notify"):
            scheduler.tick(now or datetime(2026, 5, 10, 9, 3, tzinfo=JST))

    def test_reserve_then_scheduler_imports_everything_without_limit(self):
        self.assertTrue(paperless.request_manual())
        self.assertFalse(paperless.request_manual())        # 続けて押しても、予約は1つ
        self.assertEqual(paperless.manual_status()["label"], "予約済み")
        self.assertFalse(PaperlessDocument.objects.exists())  # 押しただけでは取り込まない
        self.tick()
        # 1回の上限(ここでは1件)を外して、残りを全部
        self.assertEqual(sorted(PaperlessDocument.objects.values_list("doc_id", flat=True)), [101, 102, 103, 104, 105, 107])
        status = paperless.manual_status()
        self.assertEqual((status["state"], status["label"], status["busy"]), ("done", "完了", False))
        last = status["last"]
        self.assertEqual(last["trigger"], "manual")
        self.assertEqual(last["counts"], {"imported": 2, "attached": 1, "skipped": 2, "failed": 1, "no_club": 1})
        self.assertEqual(last["error"], "")
        self.assertTrue(paperless.request_manual())          # 終われば、また押せる

    def test_no_reservation_does_nothing_outside_the_schedule(self):
        self.tick()
        self.assertFalse(PaperlessDocument.objects.exists())
        self.assertIsNone(paperless.last_run())

    def test_scheduled_run_is_also_recorded_as_last_run(self):
        self.tick(datetime(2026, 5, 10, 6, 10, tzinfo=JST))
        last = paperless.last_run()
        self.assertEqual((last["trigger"], PaperlessDocument.objects.count()), ("auto", 1))   # 定期は今までどおり上限あり

    def test_while_running_no_second_run_and_scheduled_run_is_skipped(self):
        paperless.request_manual()
        started = []
        alive = mock.Mock(is_alive=mock.Mock(return_value=True))
        self.tick(start=lambda fn, *args: started.append(fn) or alive)   # 始めたまま終わらないスレッド
        self.assertEqual(len(started), 1)
        self.assertEqual(paperless.manual_status()["label"], "実行中")
        self.assertFalse(paperless.request_manual())          # 実行中は予約できない
        with mock.patch.object(paperless, "run_and_record") as run:
            self.tick(datetime(2026, 5, 10, 6, 10, tzinfo=JST), start=lambda fn, *args: started.append(fn) or alive)
        run.assert_not_called()                               # 定期の取り込みも飛ばす(同じ書類を二重に取り込まない)
        self.assertEqual(len(started), 1)

    def test_running_left_by_a_restarted_scheduler_is_marked_failed(self):
        paperless.request_manual()
        self.tick(start=lambda fn, *args: None)              # 始めたが、この scheduler にはスレッドが無い(再起動した)
        self.tick()
        status = paperless.manual_status()
        self.assertEqual(status["label"], "失敗")
        self.assertIn("途中で止まりました", status["last"]["error"])
        self.assertTrue(paperless.request_manual())

    def test_unreachable_is_failed(self):
        self.client_ = FakeClient([], {}, fail=True)
        paperless.request_manual()
        with self.assertLogs("finance.paperless", "WARNING"):
            self.tick()
        status = paperless.manual_status()
        self.assertEqual(status["label"], "失敗")
        self.assertIn("接続できません", status["last"]["error"])
        self.assertNotIn(TOKEN, status["last"]["error"])

    def test_tick_does_not_wait_for_the_import(self):
        """本物のスレッドで: 取り込みが終わらなくても、毎分の処理は先へ進み、時刻(死活監視)も書く"""
        import threading
        release = threading.Event()
        paperless.request_manual()
        with mock.patch.object(paperless, "_run_manual", side_effect=lambda now: release.wait(5)):
            with mock.patch.object(scheduler, "send_all"), mock.patch.object(scheduler, "make_photo_variants"), \
                    mock.patch.object(scheduler.mailwatch, "check_and_notify"):
                scheduler.tick(datetime(2026, 5, 10, 9, 3, tzinfo=JST))
                self.assertTrue(paperless._manual_thread.is_alive())
                scheduler.tick(datetime(2026, 5, 10, 9, 4, tzinfo=JST))
            self.assertEqual(health._time(health.TICK_AT), datetime(2026, 5, 10, 9, 4, tzinfo=JST))
            release.set()
            paperless._manual_thread.join(5)
        self.assertFalse(paperless._manual_thread.is_alive())

    def test_menu_only_when_configured(self):
        self.client.force_login(get_user_model().objects.create_user("menu", password="pw-12345-xyz"))
        link = f'<a href="{reverse("paperless_list")}"'
        self.assertContains(self.client.get(reverse("invoice_list")), link)
        with override_settings(PAPERLESS_URL="", PAPERLESS_TOKEN=""):
            self.assertNotContains(self.client.get(reverse("invoice_list")), link)

    def test_page_button_and_status(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        res = self.client.get(reverse("paperless_list"))
        self.assertContains(res, "今すぐ取り込む")
        self.assertContains(res, "まだ動いていません")
        self.assertNotContains(res, 'hx-trigger="every 10s"')
        res = self.client.post(reverse("paperless_run"), follow=True)
        self.assertContains(res, "取り込みを予約しました")
        self.assertContains(res, "予約済み")
        self.assertContains(res, 'hx-trigger="every 10s"')   # 予約・実行中は自動で読み直す
        res = self.client.post(reverse("paperless_run"), follow=True)
        self.assertContains(res, "すでに予約済みか、実行中です")
        self.tick()
        res = self.client.get(reverse("paperless_list"))
        self.assertContains(res, "完了")
        self.assertContains(res, "下書きを作った: 2件")
        self.assertContains(res, "読めなかった: 1件")
        self.assertContains(res, "見本 新しい月の請求書")
        self.assertNotContains(res, 'hx-trigger="every 10s"')

    @override_settings(PAPERLESS_URL="", PAPERLESS_TOKEN="")
    def test_not_configured(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        res = self.client.post(reverse("paperless_run"), follow=True)
        self.assertContains(res, "Paperless の設定(PAPERLESS_URL・PAPERLESS_TOKEN)がありません")
        self.assertEqual(paperless.manual_status()["state"], "")

    def test_command_and_retry_are_blocked_while_reserved_or_running(self):
        def command(*args):
            out = io.StringIO()
            with mock.patch.object(paperless, "client_from_settings", return_value=self.client_), \
                    mock.patch.object(paperless, "_read", side_effect=self.fake_read):
                call_command("import_paperless_invoices", *args, stdout=out)
            return out.getvalue()
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        PaperlessDocument.objects.create(doc_id=105, title="サンプル 読めないスキャン", club=self.sample,
                                         result=PaperlessDocument.FAILED, reason="読めなかった", checked_at=self.now)
        paperless.request_manual()
        for state in ("reserved", "running"):
            AppSetting.objects.filter(key=paperless.MANUAL_STATE).update(value=state)
            for args in ((), ("--retry", "105")):
                with self.subTest(state=state, args=args), self.assertRaises(CommandError) as ctx:
                    command(*args)
                self.assertIn("取り込み中です", str(ctx.exception))
            res = self.client.post(reverse("paperless_retry", args=[105]), {"next": reverse("attention_list")}, follow=True)
            self.assertContains(res, "取り込み中です")
            with self.assertRaises(paperless.ManualRunning):
                paperless.retry(105, client=self.client_)
        self.assertEqual(self.client_.downloads, [])                         # どれも Paperless に触れていない
        self.assertEqual(PaperlessDocument.objects.get(doc_id=105).result, "failed")   # 記録もそのまま
        self.assertIn("(--dry-run: 何も保存していません)", command("--dry-run"))   # 何も保存しない確認は動く
        AppSetting.objects.filter(key=paperless.MANUAL_STATE).update(value="done")
        self.assertIn("→ 下書きを作った", command())                         # 終われば動く

    def test_login_required(self):
        self.assertEqual(self.client.get(reverse("paperless_list")).status_code, 302)
        self.client.post(reverse("paperless_run"))
        self.assertEqual(paperless.manual_status()["state"], "")
