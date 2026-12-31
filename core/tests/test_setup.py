"""最初のユーザーを画面で作る(/setup/)と、パスワードの変更"""
import io
import os
import stat
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from core import setup
from core.backup_io import export_zip

User = get_user_model()
GOOD = "minato-hikari-24"


class Base(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for patch in (override_settings(DATA_DIR=self.dir), mock.patch.dict(os.environ, {"ADMIN_USERNAME": "admin", "ADMIN_PASSWORD": ""})):
            self.enterContext(patch)

    def start(self):
        out = io.StringIO()
        call_command("init_admin", stdout=out)
        return out.getvalue()

    def send(self, code, client=None, **data):
        return (client or self.client).post(reverse("setup"), {"code": code, "username": "me", "password1": GOOD, "password2": GOOD, **data})


class SetupTests(Base):
    def test_from_the_log_to_home(self):
        log = self.start()
        code = setup.issue_code()
        self.assertIn(f"確認コード: {code}", log)
        self.assertRegex(code, r"^[A-HJKMNP-Z2-9]{4}(-[A-HJKMNP-Z2-9]{4}){2}$")
        self.assertIn(code, self.start())                       # 起動し直しても同じ
        self.assertEqual(stat.S_IMODE((self.dir / "setup-code").stat().st_mode), 0o600)
        self.assertRedirects(self.client.get(reverse("login")), reverse("setup"))
        self.assertNotContains(self.client.get(reverse("setup")), code)
        self.assertRedirects(self.send(code.lower().replace("-", " ")), reverse("home"))
        user = User.objects.get()
        self.assertTrue(user.is_superuser and user.check_password(GOOD))
        self.assertEqual(list(self.dir.iterdir()), [])
        for client in (self.client, Client()):
            self.assertEqual(client.get(reverse("setup")).status_code, 404)
            self.assertEqual(self.send(code, client).status_code, 404)
        self.assertEqual(Client().get(reverse("login")).status_code, 200)

    def test_env_user_is_made_as_before(self):
        code = setup.issue_code()
        with mock.patch.dict(os.environ, {"ADMIN_PASSWORD": GOOD}):
            self.assertNotIn("確認コード", self.start())
        self.assertEqual(self.send(code).status_code, 404)
        self.assertEqual((User.objects.count(), list(self.dir.iterdir())), (1, []))
        self.assertEqual(self.start(), "")

    def test_wrong_or_missing_code(self):
        self.assertContains(self.send(""), "確認コードがまだありません")          # コードを出す前は、空でも通らない
        self.start()
        for code in ("", "ABCD-EFGH-JKMN", "あ"):
            res = self.send(code, password2="x")
            self.assertContains(res, "確認コードが違います")
            self.assertNotContains(res, "一致")                     # コードが合うまで、ほかの項目の結果は見せない
        self.assertEqual(User.objects.count(), 0)

    @override_settings(AXES_FAILURE_LIMIT=3)
    def test_locked_after_failures(self):
        self.start()
        code = setup.issue_code()
        self.assertEqual([self.send("X").status_code for _ in range(3)], [200, 200, 429])
        self.assertEqual(self.send(code).status_code, 429)          # 正しいコードでも、止まっている間は作れない
        self.assertEqual(self.client.get(reverse("setup")).status_code, 429)
        self.assertEqual(User.objects.count(), 0)

    def test_password_is_checked_and_does_not_count_as_failure(self):
        self.start()
        code = setup.issue_code()
        for bad in ("short", "12345678901", "password123"):
            res = self.send(code, password1=bad, password2=bad)
            self.assertEqual(res.status_code, 200)
            self.assertTrue(res.context["form"].errors, bad)
        for _ in range(6):
            self.send(code, password2="chigau-password")
        self.assertRedirects(self.send(code), reverse("home"))

    def test_code_comes_back_when_saving_fails(self):
        self.start()
        code = setup.issue_code()
        with mock.patch.object(User, "save", side_effect=OSError("書けない")), self.assertRaises(OSError):
            self.send(code)
        self.assertEqual(setup.issue_code(), code)
        self.assertEqual(len(list(self.dir.iterdir())), 1)

    def test_code_is_not_in_the_backup(self):
        code = setup.issue_code()
        out = io.BytesIO()
        export_zip(out)
        self.assertNotIn(code.replace("-", "").encode(), out.getvalue())
        import zipfile
        with zipfile.ZipFile(out) as z:
            self.assertFalse([n for n in z.namelist() if "setup" in n or code.replace("-", "").encode() in z.read(n)])


class RaceTests(SimpleTestCase):
    def test_only_one_wins(self):
        with tempfile.TemporaryDirectory() as d, override_settings(DATA_DIR=Path(d)), mock.patch("core.setup.needed", return_value=True):
            setup.issue_code()
            form = mock.Mock()
            with ThreadPoolExecutor(8) as pool:
                made = [u for u in pool.map(lambda _: setup.create_user(form), range(40)) if u]
            self.assertEqual((len(made), form.save.call_count), (1, 1))


class PasswordChangeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("u", password="pw-12345-xyz")
        self.client.force_login(self.user)
        self.url = reverse("password_change")

    def change(self, old="pw-12345-xyz", new=GOOD):
        return self.client.post(self.url, {"old_password": old, "new_password1": new, "new_password2": new})

    def test_change(self):
        from mobile.models import AppDevice
        other = Client()
        other.force_login(self.user)
        devices = AppDevice.objects.count()
        self.assertContains(self.client.get(reverse("more")), self.url)
        self.assertNotContains(self.client.get(self.url), "パスワード:")
        self.assertRedirects(self.change(), reverse("more"))
        self.assertEqual(self.client.get("/").status_code, 200)         # 変えたブラウザはそのまま
        self.assertEqual(other.get("/").status_code, 302)
        self.assertEqual(AppDevice.objects.count(), devices)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(GOOD))
        with mock.patch.dict(os.environ, {"ADMIN_USERNAME": "u", "ADMIN_PASSWORD": "pw-12345-xyz"}):
            call_command("init_admin")                                  # 起動し直しても、.env の値に戻らない
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(GOOD))

    def test_refused(self):
        for old, new in (("chigau", GOOD), ("pw-12345-xyz", "short")):
            self.assertEqual(self.change(old, new).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("pw-12345-xyz"))
        self.assertEqual(Client().get(self.url).status_code, 302)
