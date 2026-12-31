"""QRコードのログインと、端末のトークン。"""
from datetime import timedelta
from io import StringIO
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from api.models import READ, ApiToken
from horses.models import NotificationLog, set_setting
from mobile.models import CODE_TTL, IDLE_LIMIT, AppDevice, LoginCode, digest


def bearer(token):
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@override_settings(APP_BASE_URL="https://app.example.com")
class LoginTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("tester", password="pw")
        self.page = reverse("app_device_list")

    def login(self, code, **extra):
        body = {"code": code, "device_name": "見本の電話", "platform": "ios", "app_version": "1.0.0", **extra}
        return self.client.post("/app/v1/login", body, content_type="application/json")

    def test_qr_page_needs_login_and_get_makes_no_code(self):
        self.assertRedirects(self.client.get(self.page), f"/login/?next={self.page}")
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(self.page), "qr-box")
        self.assertEqual(LoginCode.objects.count(), 0)

    def test_whole_flow_from_page_to_token(self):
        self.client.force_login(self.user)
        page = self.client.post(self.page)
        self.assertContains(page, "<svg")
        self.assertIn("no-store", page["Cache-Control"])
        payload = urlsplit(page.context["payload"])
        query = parse_qs(payload.query)
        self.assertEqual((payload.scheme, payload.netloc, query["v"], query["server"]), ("chevalcarnet", "login", ["1"], ["https://app.example.com"]))
        status = reverse("app_code_status", args=[page.context["code"].pk])
        self.assertEqual(self.client.get(status).status_code, 204)
        self.client.logout()                                   # アプリは画面のログインを持たない
        r = self.login(query["code"][0])
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r["Cache-Control"], "no-store")
        token = r.json()["token"]
        me = self.client.get("/app/v1/me", **bearer(token)).json()
        self.assertEqual((me["device"]["name"], me["web_url"]), ("見本の電話", "https://app.example.com"))
        self.client.force_login(self.user)
        self.assertContains(self.client.get(status), "「見本の電話」がログインしました")
        self.assertContains(self.client.get(self.page), "見本の電話")

    def test_only_hashes_are_stored(self):
        _, code = LoginCode.issue()
        token = self.login(code).json()["token"]
        self.assertEqual(LoginCode.objects.get().code_hash, digest(code))
        self.assertEqual(AppDevice.objects.get().token_hash, digest(token))

    def test_code_works_once_and_expires(self):
        _, code = LoginCode.issue()
        self.assertEqual(self.login(code).status_code, 201)
        self.assertEqual(self.login(code).json()["error"]["code"], "invalid_code")
        row, code = LoginCode.issue()
        LoginCode.objects.filter(pk=row.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.login(code).status_code, 400)
        self.assertEqual(AppDevice.objects.count(), 1)

    def test_new_code_replaces_unused_one(self):
        old, code = LoginCode.issue()
        LoginCode.issue()
        self.assertEqual(self.login(code).json()["error"]["code"], "invalid_code")
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("app_code_status", args=[old.pk])), "使えなくなりました")

    def test_wrong_input_does_not_use_up_the_code(self):
        _, code = LoginCode.issue()
        for extra in ({"platform": "windows"}, {"device_name": " "}, {"device_name": 5}, {"other": "x"}):
            self.assertEqual(self.login(code, **extra).json()["error"]["code"], "invalid", extra)
        self.assertEqual(self.login("").json()["error"]["code"], "invalid_code")
        self.assertEqual(self.login(code).status_code, 201)

    def test_login_is_announced_without_secrets(self):
        set_setting("discord_webhook_url", "https://discord.com/api/webhooks/1/x")
        _, code = LoginCode.issue()
        with mock.patch("horses.discord.post_discord") as post:
            token = self.login(code).json()["token"]
        text = post.call_args.args[1]
        self.assertIn("見本の電話", text)
        self.assertNotIn(token, text)
        self.assertNotIn(code, text)

    def test_login_works_even_if_the_announcement_fails(self):
        set_setting("discord_webhook_url", "https://discord.com/api/webhooks/1/x")
        _, code = LoginCode.issue()
        with mock.patch("horses.discord.post_discord", side_effect=OSError("down")), self.assertLogs("horses.notify", "WARNING"):
            self.assertEqual(self.login(code).status_code, 201)
        self.assertIsNone(NotificationLog.objects.get(channel="discord").sent_at)

    def device(self):
        return LoginCode.redeem(LoginCode.issue()[1], "見本の電話", "android")

    def test_logout_and_revoke(self):
        device, token = self.device()
        self.assertEqual(self.client.post("/app/v1/logout", **bearer(token)).status_code, 200)
        self.assertEqual(self.client.get("/app/v1/me", **bearer(token)).status_code, 401)
        device, token = self.device()
        url = reverse("app_device_revoke", args=[device.pk])
        self.assertEqual(self.client.post(url).status_code, 302)          # ログインしていなければ、ログイン画面へ
        self.assertEqual(self.client.get("/app/v1/me", **bearer(token)).status_code, 200)
        self.client.force_login(self.user)
        self.client.post(url)
        self.assertEqual(self.client.get("/app/v1/me", **bearer(token)).status_code, 401)

    def test_idle_device_is_logged_out_and_use_extends_it(self):
        device, token = self.device()
        AppDevice.objects.update(last_used_at=timezone.now() - IDLE_LIMIT + timedelta(hours=1))
        self.assertEqual(self.client.get("/app/v1/me", HTTP_X_APP_VERSION="1.2.0", **bearer(token)).status_code, 200)
        device.refresh_from_db()
        self.assertGreater(device.last_used_at, timezone.now() - timedelta(minutes=1))
        self.assertEqual(device.app_version, "1.2.0")
        AppDevice.objects.update(last_used_at=timezone.now() - IDLE_LIMIT - timedelta(seconds=1))
        self.assertEqual(self.client.get("/app/v1/me", **bearer(token)).status_code, 401)

    def test_other_credentials_do_not_open_the_app_api(self):
        """画面のログイン(Cookie)でも、MCP のトークンでも入れない。端末のトークンでは MCP の API に入れない"""
        self.client.force_login(self.user)
        _, mcp = ApiToken.issue("MCP", scope=READ)
        for headers in ({}, bearer(mcp), bearer(""), {"HTTP_AUTHORIZATION": "Basic eDp5"}):
            r = self.client.get("/app/v1/money/invoices", **headers)
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (401, "unauthorized"))
        _, token = self.device()
        with override_settings(ROOT_URLCONF="api.urls"):
            self.assertEqual(self.client.get("/api/v1/horses", **bearer(token)).status_code, 401)
            self.assertEqual(self.client.get("/app/v1/ping").status_code, 404)       # api コンテナはアプリの入口を持たない

    def test_code_lives_five_minutes(self):
        self.assertEqual(CODE_TTL, timedelta(minutes=5))

    def test_command_prints_a_working_payload(self):
        out = StringIO()
        call_command("app_login_code", server="http://10.0.2.2:8000/", stdout=out)
        query = parse_qs(urlsplit(out.getvalue().strip()).query)
        self.assertEqual(query["server"], ["http://10.0.2.2:8000"])
        self.assertEqual(self.login(query["code"][0]).status_code, 201)
        with self.assertRaises(CommandError):
            call_command("app_login_code", server="example.com")
