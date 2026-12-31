"""トークンの範囲(scopes): 入口ごとに要る範囲を宣言し、範囲の無いトークンは断る。"""
import io

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import URLPattern, get_resolver, reverse

from api.models import DEBITS_WRITE, READ, ApiToken

# 入口と、要る範囲(足したらここにも足す。足し忘れると test_every_endpoint_declares_its_scope が失敗する)
EXPECTED = {
    "api_info": READ, "api_horses": READ, "api_horse_summary": READ, "api_weights": READ, "api_races": READ,
    "api_status_changes": READ, "api_training": READ, "api_reports": READ, "api_clubs": READ,
    "api_debits": DEBITS_WRITE,
}
GET_URLS = ["/api/v1/info", "/api/v1/horses", "/api/v1/horses/1/summary", "/api/v1/horses/1/weights", "/api/v1/horses/1/races",
            "/api/v1/horses/1/status-changes", "/api/v1/horses/1/training", "/api/v1/reports", "/api/v1/clubs"]


@override_settings(ROOT_URLCONF="api.urls")
class ScopeTests(TestCase):
    def setUp(self):
        self.reader, self.read_text = ApiToken.issue("MCP", scope=READ)
        self.sender, self.sender_text = ApiToken.issue("見本のアシスタント", scope=DEBITS_WRITE)

    def get(self, url, text):
        return self.client.get(url, HTTP_AUTHORIZATION=f"Bearer {text}")

    def post_debit(self, text):
        return self.client.post("/api/v1/debits", "{}", content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {text}")

    def test_every_endpoint_declares_its_scope(self):
        found = {}
        for pattern in get_resolver("api.urls").url_patterns:
            if isinstance(pattern, URLPattern) and pattern.name and pattern.name != "healthz":
                found[pattern.name] = getattr(pattern.callback, "api_scope", None)
        self.assertEqual(found, EXPECTED)
        self.assertEqual(len(GET_URLS), sum(1 for s in EXPECTED.values() if s == READ))

    def test_debits_token_cannot_read_anything(self):
        for url in GET_URLS:
            res = self.get(url, self.sender_text)
            self.assertEqual(res.status_code, 403, url)
            self.assertIn("この入口は使えません", res.json()["error"])
        # 知らせの入口には届く(中身が空なので 400。範囲では断られない)
        self.assertEqual(self.post_debit(self.sender_text).status_code, 400)

    def test_read_token_cannot_send_debits(self):
        self.assertEqual(self.get("/api/v1/info", self.read_text).status_code, 200)
        self.assertEqual(self.post_debit(self.read_text).status_code, 403)

    def test_token_with_both_scopes_keeps_working(self):
        # v1.11.0 の「書き込みも許す」から移したトークン
        ApiToken.objects.filter(pk=self.sender.pk).update(scopes=f"{READ},{DEBITS_WRITE}")
        self.assertEqual(self.get("/api/v1/info", self.sender_text).status_code, 200)
        self.assertEqual(self.post_debit(self.sender_text).status_code, 400)

    def test_refused_requests_do_not_mark_the_token_used(self):
        self.get("/api/v1/info", self.sender_text)
        self.sender.refresh_from_db()
        self.assertIsNone(self.sender.last_used_at)

    def test_issue_takes_one_known_scope(self):
        with self.assertRaises(ValueError):
            ApiToken.issue("x", scope="admin")
        with self.assertRaises(ValueError):
            ApiToken.issue("x", scope=f"{READ},{DEBITS_WRITE}")


class TokenScreenTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))

    def test_screen_issues_one_scope_and_shows_it(self):
        self.client.post(reverse("api_token_list"), {"name": "MCP"})          # 選ばなければ…
        self.assertFalse(ApiToken.objects.exists())                           # 発行しない(範囲は必ず選ぶ)
        page = self.client.get(reverse("api_token_list")).content.decode()
        self.assertIn('value="read" required id="id_scope_0" checked', page)  # 既定は「読む」
        self.client.post(reverse("api_token_list"), {"name": "MCP", "scope": READ})
        self.client.post(reverse("api_token_list"), {"name": "見本のアシスタント", "scope": DEBITS_WRITE})
        self.assertEqual(sorted(t.scopes for t in ApiToken.objects.all()), [DEBITS_WRITE, READ])
        self.client.post(reverse("api_token_list"), {"name": "x", "scope": "admin"})
        self.assertEqual(ApiToken.objects.count(), 2)

    def test_command_list_shows_scopes(self):
        call_command("api_token", "create", "見本のアシスタント", "--scope", DEBITS_WRITE, stdout=io.StringIO())
        out = io.StringIO()
        call_command("api_token", "list", stdout=out)
        self.assertIn("範囲: 口座振替の知らせ", out.getvalue())


class MigrationTests(TransactionTestCase):
    """0003: 読むだけ → read、書き込みも許す → read,debits:write(今の動きを変えない)"""

    def test_can_write_becomes_scopes(self):
        executor = MigrationExecutor(connection)
        executor.migrate([("api", "0002_apitoken_can_write")])
        old = executor.loader.project_state([("api", "0002_apitoken_can_write")]).apps.get_model("api", "ApiToken")
        old.objects.create(name="読むだけ", token_hash="a" * 64, hint="hwc_a", can_write=False)
        old.objects.create(name="書き込みも許す", token_hash="b" * 64, hint="hwc_b", can_write=True)
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())
        self.assertEqual(dict(ApiToken.objects.values_list("name", "scopes")),
                         {"読むだけ": READ, "書き込みも許す": f"{READ},{DEBITS_WRITE}"})
