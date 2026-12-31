"""応答のヘッダーと、画面に直接書いたスクリプトが無いこと(CSP で動かなくなるため)"""
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from core.middleware import CONTENT_SECURITY_POLICY, ResponseHeadersMiddleware

TEMPLATES = [p for app in ("core", "horses", "finance", "api", "mobile") for p in (Path(settings.BASE_DIR) / app / "templates").rglob("*.html")]


class HeaderTests(TestCase):
    def setUp(self):
        get_user_model().objects.create_user("u", password="pw-12345-xyz")

    def test_pages(self):
        for login in (False, True):
            if login:
                self.client.login(request=RequestFactory().post("/"), username="u", password="pw-12345-xyz")
            res = self.client.get("/" if login else reverse("login"), secure=True)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res["Content-Security-Policy"], CONTENT_SECURITY_POLICY)
            self.assertIn("no-store", res["Cache-Control"])
            self.assertIn("private", res["Cache-Control"])
            self.assertRegex(res["Strict-Transport-Security"], r"^max-age=31536000$")
        self.assertNotIn("Strict-Transport-Security", self.client.get("/"))

    def test_policy_does_not_allow_inline_scripts(self):
        rules = dict(r.split(" ", 1) for r in CONTENT_SECURITY_POLICY.split("; "))
        self.assertEqual((rules["script-src"], rules["style-src"], rules["object-src"]), ("'self'", "'self'", "'none'"))

    def test_csrf_cookie(self):
        cookie = self.client.get(reverse("login"), secure=True).cookies["csrftoken"]
        self.assertTrue(cookie["httponly"] and cookie["secure"])

    def test_error_page_and_other_kinds(self):
        def through(response):
            return ResponseHeadersMiddleware(lambda request: response)(RequestFactory().get("/"))
        self.assertIn("Content-Security-Policy", through(HttpResponse("x", status=500)))
        with override_settings(DEBUG=True):
            self.assertNotIn("Content-Security-Policy", through(HttpResponse("x", status=500)))
        pdf = through(HttpResponse(b"%PDF", content_type="application/pdf"))
        self.assertNotIn("Content-Security-Policy", pdf)
        self.assertIn("no-store", pdf["Cache-Control"])
        # 自分で決めている応答は変えない(写真のキャッシュ・原本の画像の sandbox)
        own = through(HttpResponse("x", headers={"Cache-Control": "private, max-age=9", "Content-Security-Policy": "sandbox"}))
        self.assertEqual((own["Cache-Control"], own["Content-Security-Policy"]), ("private, max-age=9", "sandbox"))

    def test_token_form_does_not_reflect_html(self):
        self.client.force_login(get_user_model().objects.get())
        res = self.client.post(reverse("api_token_list"), {"name": '"><b id=x>', "scope": '"><script>alert(1)</script>'})
        self.assertNotContains(res, "<script>alert(1)")
        self.assertNotContains(res, "<b id=x>")

    def test_forms_still_need_the_token(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post(reverse("login"), {"username": "u", "password": "pw-12345-xyz"}).status_code, 403)


class TemplateTests(SimpleTestCase):
    def test_no_inline_scripts(self):
        self.assertTrue(TEMPLATES)
        for path in TEMPLATES:
            text = path.read_text(encoding="utf-8")
            with self.subTest(path.name):
                self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)", text), "スクリプトは core/static/core/ のファイルに書く")
                self.assertIsNone(re.search(r"\son[a-z]+\s*=\s*[\"']", text), "onclick= などは page.js の data-… を使う")
                self.assertNotIn("javascript:", text)
                self.assertNotIn("hx-on", text)
                if path.name != "annual_report.html":           # PDF にするための HTML(ブラウザには出さない)
                    self.assertNotIn("<style", text)
