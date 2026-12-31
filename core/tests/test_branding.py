"""アプリの名前とロゴ"""
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class BrandingTests(TestCase):
    def test_name_and_logo(self):
        get_user_model().objects.create_user("logo", password="pw-12345-xyz")       # ユーザーがいないと、ログイン画面は出ない
        login = self.client.get(reverse("login"))
        self.assertContains(login, "<title>ログイン | ChevalCarnet</title>")
        self.assertRegex(login.content.decode(), r'class="login-art" src="[^"]*core/brand/app-logo\.[^"]*svg" alt="ChevalCarnet"')
        manifest = self.client.get(reverse("manifest")).json()
        self.assertEqual((manifest["name"], manifest["short_name"]), ("ChevalCarnet", "ChevalCarnet"))

    def test_old_name_is_gone(self):
        old = "一口馬主" + " 管理"
        for app in ("core", "horses", "finance", "api"):
            for path in Path(settings.BASE_DIR, app).rglob("*"):
                if path.suffix in (".py", ".html", ".js") and "migrations" not in path.parts:
                    self.assertNotIn(old, path.read_text(encoding="utf-8"), path)

    def test_logos_have_no_metadata(self):
        for path in Path(settings.BASE_DIR, "core/static/core/brand").glob("*.svg"):
            self.assertNotIn("<metadata", path.read_text(encoding="utf-8"), path)
