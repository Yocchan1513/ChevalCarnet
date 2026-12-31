"""ログイン画面の守り: 接続元IPの取り方(Caddy の後ろ)、ロック、ロック時の通知。"""
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from core.security import client_ip
from horses.models import NotificationLog


class ClientIpTests(TestCase):
    def ip(self, xff=None, remote="172.18.0.5"):
        meta = {"REMOTE_ADDR": remote}
        if xff is not None:
            meta["HTTP_X_FORWARDED_FOR"] = xff
        return client_ip(RequestFactory().post("/login/", **meta))

    @override_settings(TRUSTED_PROXY_COUNT=1)
    def test_behind_caddy(self):
        self.assertEqual(self.ip("100.64.1.2"), "100.64.1.2")               # Caddy が付けた接続元
        self.assertEqual(self.ip("1.2.3.4, 100.64.1.2"), "100.64.1.2")      # 利用者が書いた偽の値は使わない
        self.assertEqual(self.ip(None), "172.18.0.5")

    @override_settings(TRUSTED_PROXY_COUNT=0)
    def test_direct_connection_ignores_header(self):
        self.assertEqual(self.ip("1.2.3.4"), "172.18.0.5")

    def test_defaults(self):
        self.assertEqual(settings.AXES_FAILURE_LIMIT, 5)
        self.assertEqual(settings.AXES_COOLOFF_TIME, timedelta(minutes=30))


@override_settings(TRUSTED_PROXY_COUNT=1, AXES_FAILURE_LIMIT=3)
class LockoutTests(TestCase):
    def setUp(self):
        get_user_model().objects.create_user("admin", password="right-pass-123")

    def login(self, password, ip):
        return self.client.post(reverse("login"), {"username": "admin", "password": password},
                                REMOTE_ADDR="172.18.0.5", HTTP_X_FORWARDED_FOR=ip)

    def test_locks_only_the_attacking_ip_and_notifies_once(self):
        with mock.patch("horses.notify.deliver") as deliver:
            for _ in range(3):
                self.login("wrong", "203.0.113.9")
            res = self.login("right-pass-123", "203.0.113.9")               # 正しいパスワードでも、ロック中は入れない
            self.assertEqual(res.status_code, 429)
            self.assertContains(res, "ログインを止めています", status_code=429)
            self.login("wrong", "203.0.113.9")
        keys = {c[0][0].key for c in deliver.call_args_list}
        self.assertEqual(len(keys), 1)                                       # 同じロックにつき通知は1つ
        notice = deliver.call_args_list[0][0][0]
        self.assertIn("203.0.113.9", notice.discord)
        self.assertIn("3回失敗", notice.discord)
        # 自分(別のIP)は締め出されない(以前は全員が Caddy のIPに見えて、まとめて締め出されていた)
        res = self.login("right-pass-123", "100.64.1.2")
        self.assertEqual(res.status_code, 302)

    def test_notification_is_deduplicated_by_notify_log(self):
        with mock.patch("horses.discord.post_discord"), mock.patch("horses.notify.get_setting", return_value="https://discord.com/api/webhooks/x/y"):
            for _ in range(5):
                self.login("wrong", "203.0.113.9")
        self.assertEqual(NotificationLog.objects.filter(key__startswith="lockout:203.0.113.9:", channel="discord").count(), 1)

    def test_success_resets_the_count(self):
        for _ in range(2):
            self.login("wrong", "100.64.1.2")
        self.assertEqual(self.login("right-pass-123", "100.64.1.2").status_code, 302)
        self.client.logout()
        for _ in range(2):
            self.login("wrong", "100.64.1.2")
        self.assertEqual(self.login("right-pass-123", "100.64.1.2").status_code, 302)   # 失敗が積み重ならない

    def test_login_form_is_not_boosted(self):
        page = self.client.get(reverse("login")).content.decode()
        self.assertIn('<form method="post" hx-boost="false">', page)
