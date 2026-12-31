"""見直し(2026-11-13)で直したところ: 原本の種類、Paperless の通信、画面の文言。データは sample_data の架空のもの。"""
import http.server
import io
import tempfile
import threading
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from finance import paperless
from finance.models import Attachment, ExtractionCandidate, Invoice, PaperlessDocument, attachment_type
from finance.tests.test_paperless import PAPERLESS, TOKEN, FakeClient, ImportTests


class AttachmentTypeTests(TestCase):
    def test_types(self):
        self.assertEqual(attachment_type("a.PDF"), "application/pdf")
        self.assertEqual(attachment_type("scan.jpeg"), "image/jpeg")
        self.assertIsNone(attachment_type("page.html"))
        self.assertIsNone(attachment_type("noext"))


@override_settings(**PAPERLESS)
class PaperlessTypeTests(TestCase):
    """PDF・PNG・JPEG 以外の原本は取り込まない(ダウンロードもしない)。中身の先頭が拡張子と合わないものも取り込まない"""
    setUp = ImportTests.setUp
    fake_read = ImportTests.fake_read
    run_import = ImportTests.run_import

    def test_other_types_are_failed_without_download(self):
        self.client_.docs = [{"id": 201, "title": "見本 ウェブページ", "correspondent": 1, "original_file_name": "page.html", "mime_type": "text/html"},
                             {"id": 202, "title": "見本 種類が食い違う", "correspondent": 1, "original_file_name": "a.pdf", "mime_type": "image/svg+xml"}]
        outcomes = self.run_import()
        self.assertEqual([o.result for o in outcomes], [PaperlessDocument.FAILED] * 2)
        self.assertEqual(self.client_.downloads, [])
        self.assertIn("PDF・PNG・JPEG だけ", PaperlessDocument.objects.get(doc_id=201).reason)

    def test_content_must_match_the_extension(self):
        class HtmlClient(FakeClient):
            def original(self, doc_id):
                self.downloads.append(doc_id)
                return b"<html><script>alert(1)</script></html> " + str(doc_id).encode()
        self.client_ = HtmlClient([{"id": 203, "title": "見本 中身が違う", "correspondent": 1, "original_file_name": "a.pdf",
                                    "mime_type": "application/pdf"}], self.names)
        before = Attachment.objects.count()
        outcomes = self.run_import()
        self.assertEqual(outcomes[0].result, PaperlessDocument.FAILED)
        self.assertIn("中身", outcomes[0].reason)
        self.assertEqual(Attachment.objects.count(), before)

    def test_supported_original_keeps_the_type_from_the_extension(self):
        self.client_.docs = [self.docs[0]]
        self.run_import()
        att = Invoice.objects.get(club=self.mihon, billing_month="2026-03").attachments.get()
        self.assertEqual(att.mime, "application/pdf")


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
            self.end_headers()
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"%PDF-1.4 " + b"x" * 2000)

    def log_message(self, *args):
        pass


class ClientNetworkTests(TestCase):
    """本物の Client を手元の HTTP サーバーにつなぐ: リダイレクトに付いて行かない、読む量の上限"""

    def setUp(self):
        self.server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def test_redirect_is_refused(self):
        client = paperless.Client(self.base, TOKEN)
        with self.assertRaisesMessage(paperless.PaperlessError, "リダイレクト"):
            client._get("/redirect")

    def test_size_limit(self):
        self.assertTrue(paperless.Client(self.base, TOKEN, max_bytes=5000)._get("/doc").startswith(b"%PDF"))
        with self.assertRaisesMessage(paperless.PaperlessError, "大きすぎます"):
            paperless.Client(self.base, TOKEN, max_bytes=1000)._get("/doc")


class ViewTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        media = override_settings(MEDIA_ROOT=Path(tmp.name))
        media.enable()
        self.addCleanup(media.disable)
        call_command("sample_data", stdout=io.StringIO())
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.att = Attachment.objects.first()

    def test_download_type_comes_from_the_extension(self):
        res = self.client.get(reverse("attachment_download", args=[self.att.pk]))
        self.assertEqual(res["Content-Type"], "application/pdf")
        self.assertEqual(res["Content-Disposition"], "inline")
        self.assertNotIn("Content-Security-Policy", res)
        # 前の版で入った、ほかの種類のファイル(保存した MIME は使わない)
        odd = Attachment.objects.create(invoice=self.att.invoice, original_name="page.html", mime="text/html",
                                        file=ContentFile(b"<script>alert(1)</script>", name="page.html"))
        res = self.client.get(reverse("attachment_download", args=[odd.pk]))
        self.assertEqual(res["Content-Type"], "application/octet-stream")
        self.assertTrue(res["Content-Disposition"].startswith("attachment"))
        png = Attachment.objects.create(invoice=self.att.invoice, original_name="a.png", mime="text/html",
                                        file=ContentFile(b"\x89PNG", name="a.png"))
        res = self.client.get(reverse("attachment_download", args=[png.pk]))
        self.assertEqual((res["Content-Type"], res["Content-Security-Policy"]), ("image/png", "sandbox"))

    def test_bad_club_parameter_is_ignored(self):
        self.assertEqual(self.client.get(reverse("invoice_list") + "?club=abc").status_code, 200)

    def test_extract_error_does_not_show_the_exception_text(self):
        with mock.patch("finance.views.pipeline.extract", side_effect=RuntimeError("/data/uploads/秘密のパス")), \
                self.assertLogs("finance.views", "ERROR"):
            res = self.client.post(reverse("extract_run", args=[self.att.pk]), follow=True)
        page = res.content.decode()
        self.assertIn("読み取りに失敗しました", page)
        self.assertNotIn("秘密のパス", page)

    def test_summary_and_annual_report_rows(self):
        self.assertEqual(self.client.get(reverse("summary")).status_code, 200)
        self.assertEqual(self.client.get(reverse("annual_report", args=[2026])).status_code, 200)

    def test_fix_button_works_on_the_sample_candidate(self):
        """見本データの読み取り候補でも、「候補をこの値に直す」が動く(parser の名前が抜けていて、動かなかった)"""
        cand = ExtractionCandidate.objects.get()
        invoice = reverse("invoice_detail", args=[cand.attachment.invoice_id])
        self.assertContains(self.client.get(invoice), reverse("candidate_fix", args=[cand.pk]))
        res = self.client.post(reverse("candidate_fix", args=[cand.pk]), follow=True)
        self.assertContains(res, "の維持費」を ¥13,500 に直しました。検算はすべて合っています。")
        cand.refresh_from_db()
        self.assertEqual(cand.fields_json["horses"][0]["lines"][0]["amount"], 13500)
        self.assertTrue(cand.ok, cand.fields_json["checks"])
        self.assertNotContains(res, reverse("candidate_fix", args=[cand.pk]))       # 直したあとは、ボタンが消える
