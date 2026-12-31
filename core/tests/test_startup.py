"""見本の設定のままでは起動しないこと、プロキシの数の間違いに気づけること"""
import os
import subprocess
import sys
import tempfile
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from core.security import proxy_warning


class SecretKeyTests(SimpleTestCase):
    def start(self, **env):
        base = {k: v for k, v in os.environ.items() if k not in ("DJANGO_SECRET_KEY", "DJANGO_DEBUG")}
        with tempfile.TemporaryDirectory() as tmp:
            return subprocess.run([sys.executable, "-c", "import config.settings"], cwd=settings.BASE_DIR, capture_output=True, text=True,
                                  env={**base, "DATA_DIR": tmp, **env})

    def test_sample_value_does_not_start(self):
        for env in ({}, {"DJANGO_SECRET_KEY": ""}, {"DJANGO_SECRET_KEY": "change-me"}, {"DJANGO_SECRET_KEY": " change-me ", "APP_ROLE": "api"}):
            with self.subTest(env):
                res = self.start(**env)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("DJANGO_SECRET_KEY が空か", res.stderr)
        self.assertEqual(self.start(DJANGO_SECRET_KEY="some-real-key").returncode, 0)


class AdminPasswordTests(TestCase):
    def init(self, password):
        with mock.patch.dict(os.environ, {"ADMIN_USERNAME": "owner", "ADMIN_PASSWORD": password}):
            call_command("init_admin")

    def test_weak_passwords_stop_the_first_start(self):
        for password in ("change-me", "short", "password123", "9182736450"):
            with self.subTest(password), self.assertRaisesMessage(CommandError, "ADMIN_PASSWORD は使えないので、起動しません"):
                self.init(password)
        self.assertFalse(get_user_model().objects.exists())
        self.init("pw-12345-xyz")
        self.assertTrue(get_user_model().objects.get().check_password("pw-12345-xyz"))

    def test_running_app_is_not_stopped(self):
        """もうユーザーがいるアプリは、.env に見本の値が残っていても今までどおり起動する"""
        get_user_model().objects.create_user("owner", password="old")
        self.init("change-me")
        self.assertTrue(get_user_model().objects.get().check_password("old"))

    @override_settings(DEBUG=True)
    def test_development(self):
        self.init("admin")
        self.assertTrue(get_user_model().objects.exists())


class RealStartTests(SimpleTestCase):
    """起動の時と同じ呼び方(manage.py)。call_command は一部の処理を飛ばすので、それだけでは気づけない誤りがある"""

    def test_first_start_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            def manage(password, *args):
                return subprocess.run([sys.executable, "manage.py", *args], cwd=settings.BASE_DIR, capture_output=True, text=True,
                                      env={**os.environ, "DATA_DIR": tmp, "DJANGO_SECRET_KEY": "k", "DJANGO_DEBUG": "", "ADMIN_USERNAME": "owner", "ADMIN_PASSWORD": password})
            self.assertEqual(manage("", "migrate", "-v0").returncode, 0)
            weak = manage("change-me", "init_admin")
            self.assertNotEqual(weak.returncode, 0)
            self.assertIn("見本の値(change-me)のままです", weak.stderr)
            self.assertIn("確認コード:", manage("", "init_admin").stdout)
            self.assertIn("ユーザー owner を作りました", manage("pw-12345-xyz", "init_admin").stdout)
            again = manage("change-me", "init_admin")
            self.assertEqual((again.returncode, again.stderr), (0, ""))


class ProxyWarningTests(TestCase):
    def warn(self, count, forwarded=None):
        with override_settings(TRUSTED_PROXY_COUNT=count):
            return proxy_warning(RequestFactory().get("/", **({"HTTP_X_FORWARDED_FOR": forwarded} if forwarded else {})))

    def test_matches(self):
        self.assertEqual((self.warn(0), self.warn(1, "192.0.2.1"), self.warn(2, "192.0.2.1, 192.0.2.2"), self.warn(1, "192.0.2.9, 192.0.2.1")), ("", "", "", ""))

    def test_mismatch(self):
        self.assertIn("値を 0 に", self.warn(1))
        self.assertIn("値を 1 に", self.warn(2, "192.0.2.1"))
        self.assertIn("値を 1 に", self.warn(0, "192.0.2.1"))

    def test_shown_on_home(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        with override_settings(TRUSTED_PROXY_COUNT=1):
            self.assertContains(self.client.get("/"), "TRUSTED_PROXY_COUNT")
            self.assertNotContains(self.client.get("/", HTTP_X_FORWARDED_FOR="192.0.2.1"), "TRUSTED_PROXY_COUNT")
