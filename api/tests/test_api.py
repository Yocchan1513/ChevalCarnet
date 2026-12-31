"""読み取り専用の API。値はすべて架空。"""
import io
import json
from datetime import date, timedelta
from decimal import Decimal

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from api.models import ApiToken
from finance.models import Invoice, InvoiceLine
from horses.models import Club, Horse, HorseStatusChange, HorseWeight, Race, Report, TrainingTime

SECRETS = ("90001", "ひみつのメモ", "出資金メモ", "近況の自分用メモ", "レースのメモ", "https://example.com/report", "98765", "7770", "777")


@override_settings(ROOT_URLCONF="api.urls")
class Base(TestCase):
    def setUp(self):
        self.club = Club.objects.create(name="見本ホースクラブ")
        self.horse = Horse.objects.create(club=self.club, name="ミナトノヒカリ", sex="牡", birth_year=2024, status="入厩", location="見本トレセン",
                                          club_horse_no="90001", shares=777, total_shares=7770, purchase_note="出資金メモ", memo="ひみつのメモ",
                                          report_url="https://example.com/report", stable="見本厩舎", stable_area="栗東")
        self.retired = Horse.objects.create(club=self.club, name="ミホンノキセキ", is_active=False, status="引退")
        self.token, self.text = ApiToken.issue("テスト")

    def get(self, url, token=None, **extra):
        return self.client.get(url, HTTP_AUTHORIZATION=f"Bearer {token or self.text}", **extra)

    def data(self, url, **extra):
        res = self.get(url, **extra)
        self.assertEqual(res.status_code, 200, res.content.decode())
        return res.json()


class GuardTests(Base):
    def test_token_is_required_and_checked(self):
        url = "/api/v1/info"
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.get(url, token="hwc_wrong").status_code, 401)
        self.assertEqual(self.get(url).status_code, 200)
        self.token.revoked_at = timezone.now()
        self.token.save()
        self.assertEqual(self.get(url).status_code, 401)

    def test_only_get(self):
        for method in ("post", "put", "patch", "delete"):
            res = getattr(self.client, method)("/api/v1/horses", HTTP_AUTHORIZATION=f"Bearer {self.text}")
            self.assertEqual(res.status_code, 405, method)

    def test_only_from_lan_and_not_through_a_proxy(self):
        self.assertEqual(self.get("/api/v1/info", REMOTE_ADDR="203.0.113.5").status_code, 403)
        self.assertEqual(self.get("/api/v1/info", HTTP_X_FORWARDED_FOR="203.0.113.5").status_code, 403)
        self.assertEqual(self.get("/api/v1/info", REMOTE_ADDR="10.20.30.40").status_code, 200)
        with override_settings(API_ALLOWED_NETWORKS=[__import__("ipaddress").ip_network("10.99.0.0/24")]):
            self.assertEqual(self.get("/api/v1/info", REMOTE_ADDR="10.20.30.40").status_code, 403)
            self.assertEqual(self.get("/api/v1/info", REMOTE_ADDR="10.99.0.5").status_code, 200)

    def test_last_used_is_recorded_but_not_every_time(self):
        self.get("/api/v1/info")
        self.token.refresh_from_db()
        first = self.token.last_used_at
        self.assertIsNotNone(first)
        self.get("/api/v1/info")
        self.token.refresh_from_db()
        self.assertEqual(self.token.last_used_at, first)
        ApiToken.objects.filter(pk=self.token.pk).update(last_used_at=first - timedelta(minutes=2))
        self.get("/api/v1/info")
        self.token.refresh_from_db()
        self.assertGreater(self.token.last_used_at, first - timedelta(minutes=2))

    def test_token_is_stored_only_as_a_hash(self):
        self.assertNotIn(self.text, json.dumps(list(ApiToken.objects.values()), default=str))
        self.assertTrue(self.text.startswith("hwc_"))
        self.assertEqual(self.token.hint, self.text[:10])

    def test_health_check_needs_no_token(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)


class ContentTests(Base):
    def setUp(self):
        super().setUp()
        r1 = Report.objects.create(horse=self.horse, date=date(2026, 10, 1), kind="週報", location="見本育成場", body="1日現在の馬体重は４５０kgです。順調です。",
                                   note="近況の自分用メモ")
        HorseWeight.objects.create(horse=self.horse, date=r1.date, kg=450, source="report", report=r1)
        Report.objects.create(horse=self.horse, date=date(2026, 10, 20), kind="月報", body="坂路で調整中")
        Report.objects.create(horse=self.retired, date=date(2026, 9, 1), body="引退しました")
        Race.objects.create(horse=self.horse, kind=Race.RESULT, date=date(2026, 10, 10), race_name="見本特別", finish=2, distance=1600, surface="芝",
                            time_seconds=Decimal("94.5"), weight_kg=454, memo="レースのメモ")
        HorseStatusChange.objects.create(horse=self.horse, date=date(2026, 9, 1), from_status="育成中", to_status="入厩")
        Race.objects.create(horse=self.horse, kind=Race.PLAN, date=date(2026, 10, 30), race_name="見本賞", plan_status="回避")
        # 調教時計(架空): 追い切り・乗り込み・コースの分からない ⚠ の時計
        TrainingTime.objects.create(horse=self.horse, date=date(2026, 10, 5), course="坂路", splits="53.8-39.2-25.6-12.9", rider="助手",
                                    strength="馬なり", partner="併せ馬 先着")
        TrainingTime.objects.create(horse=self.horse, date=date(2026, 10, 7), course="坂路", splits="64.2-47.8-31.5-15.6", workout=False)
        TrainingTime.objects.create(horse=self.horse, date=date(2026, 10, 9), course="その他", splits="83.2-67.0-52.1-37.6-11.8",
                                    source=TrainingTime.REPORT, report=r1)
        invoice = Invoice.objects.create(club=self.club, billing_month="2026-09", billed_total=98765, net_total=98765)
        InvoiceLine.objects.create(invoice=invoice, horse=self.horse, category="維持費", amount=98765)

    def urls(self):
        h = self.horse.pk
        return ["/api/v1/info", "/api/v1/horses?status=all", f"/api/v1/horses/{h}/summary?range=all", "/api/v1/reports?limit=100",
                f"/api/v1/horses/{h}/weights", f"/api/v1/horses/{h}/races", f"/api/v1/horses/{h}/status-changes",
                f"/api/v1/horses/{h}/training?light=1"]

    def test_no_money_member_number_or_memos_anywhere(self):
        for url in self.urls():
            text = self.get(url).content.decode()
            for secret in SECRETS:
                self.assertNotIn(secret, text, (url, secret))

    def test_nothing_is_written(self):
        counts = lambda: {m.__name__: m.objects.count() for m in apps.get_models() if m is not ApiToken}
        before = counts()
        rows = [list(m.objects.values()) for m in (Horse, Report, Race, HorseWeight, TrainingTime)]
        for url in self.urls():
            self.get(url)
        self.assertEqual(counts(), before)
        self.assertEqual([list(m.objects.values()) for m in (Horse, Report, Race, HorseWeight, TrainingTime)], rows)

    def test_info(self):
        d = self.data("/api/v1/info")
        self.assertEqual((d["latest_report_date"], d["horses"]), ("2026-10-20", {"active": 1, "all": 2}))
        self.assertIn("version", d)

    def test_horses(self):
        d = self.data("/api/v1/horses")
        self.assertEqual([h["name"] for h in d["horses"]], ["ミナトノヒカリ"])
        h = d["horses"][0]
        self.assertEqual((h["status"], h["stable"], h["club"], h["latest_report_date"], h["latest_weight"]["kg"]),
                         ("入厩", "栗東 見本厩舎", "見本ホースクラブ", "2026-10-20", 454))
        self.assertEqual([h["name"] for h in self.data("/api/v1/horses?status=retired")["horses"]], ["ミホンノキセキ"])
        self.assertEqual(self.data("/api/v1/horses?status=all")["count"], 2)
        self.assertEqual(self.get("/api/v1/horses?status=x").status_code, 400)
        closed = Horse.objects.create(club=self.club, name="ミホンノアサギリ", status="出資終了", is_active=False)   # 現役でない側
        retired = self.data("/api/v1/horses?status=retired")["horses"]
        self.assertEqual(sorted(h["name"] for h in retired), sorted(["ミホンノキセキ", closed.name]))
        self.assertTrue(all(h["retired"] for h in retired))
        self.assertEqual(self.data("/api/v1/info")["horses"], {"active": 1, "all": 3})

    def test_summary_is_the_ai_page_without_memos(self):
        d = self.data(f"/api/v1/horses/{self.horse.pk}/summary?range=all")
        self.assertIn("# ミナトノヒカリ", d["markdown"])
        self.assertIn("(作成: ", d["markdown"])
        self.assertIn("坂路で調整中", d["markdown"])
        self.assertEqual(self.get("/api/v1/horses/9999/summary").status_code, 404)
        self.assertEqual(self.get(f"/api/v1/horses/{self.horse.pk}/summary?range=since").status_code, 400)

    def test_report_search(self):
        d = self.data(f"/api/v1/reports?horse={self.horse.pk}")
        self.assertEqual(([r["date"] for r in d["reports"]], d["total"]), (["2026-10-20", "2026-10-01"], 2))
        self.assertEqual(d["reports"][1]["weight_kg"], 450)
        self.assertEqual([r["date"] for r in self.data("/api/v1/reports?q=450")["reports"]], ["2026-10-01"])   # 全角の４５０に当たる
        self.assertEqual([r["date"] for r in self.data("/api/v1/reports?q=見本育成場")["reports"]], ["2026-10-01"])
        self.assertEqual(self.data("/api/v1/reports?q=坂路 順調")["total"], 0)
        self.assertEqual(self.data("/api/v1/reports?from=2026-09-15&to=2026-10-10")["total"], 1)
        self.assertEqual(self.data("/api/v1/reports?kind=月報")["total"], 1)
        page = self.data("/api/v1/reports?limit=1&offset=1")
        self.assertEqual((page["total"], len(page["reports"]), page["reports"][0]["date"]), (3, 1, "2026-10-01"))
        self.assertEqual(self.data("/api/v1/reports?limit=1000")["limit"], 100)
        self.assertEqual(self.get("/api/v1/reports?from=10/1").status_code, 400)

    def test_weights_races_status(self):
        w = self.data(f"/api/v1/horses/{self.horse.pk}/weights")
        self.assertEqual([(r["kg"], r["source"]) for r in w["records"]], [(450, "近況"), (454, "レース")])
        self.assertIn("直近2回:450 → 454kg", w["summary"])
        races = self.data(f"/api/v1/horses/{self.horse.pk}/races")["races"]
        self.assertEqual((races[0]["name"], races[0]["result"], races[0]["time"], races[0]["distance"]), ("見本特別", "2", "1:34.5", 1600))
        self.assertIsNone(races[0]["plan_status"])
        self.assertEqual((races[1]["kind"], races[1]["plan_status"]), ("予定", "回避"))
        self.assertIn("状態 回避", self.data(f"/api/v1/horses/{self.horse.pk}/summary?range=all")["markdown"])
        s = self.data(f"/api/v1/horses/{self.horse.pk}/status-changes")
        self.assertEqual((s["current"], s["changes"][0]["from"], s["changes"][0]["to"]), ("入厩", "育成中", "入厩"))
        self.assertIsNone(s["changes"][0]["reason"])

    def test_status_near_restart_is_active(self):
        """「乗り出し間近」は現役のステータスとして、一覧・履歴にそのまま出る"""
        self.horse.change_status("乗り出し間近", date(2026, 10, 20))
        horses = self.data("/api/v1/horses")["horses"]
        self.assertIn(("ミナトノヒカリ", "乗り出し間近"), [(h["name"], h["status"]) for h in horses])
        self.assertNotIn("ミナトノヒカリ", [h["name"] for h in self.data("/api/v1/horses?status=retired")["horses"]])
        s = self.data(f"/api/v1/horses/{self.horse.pk}/status-changes")
        self.assertEqual((s["current"], s["changes"][-1]["from"], s["changes"][-1]["to"]), ("乗り出し間近", "入厩", "乗り出し間近"))

    def test_training(self):
        """調教時計: 既定は追い切りだけ、light=1 で乗り込みも、期間、⚠ の印"""
        url = f"/api/v1/horses/{self.horse.pk}/training"
        records = self.data(url)["records"]
        self.assertEqual([r["date"] for r in records], ["2026-10-05", "2026-10-09"])
        first = records[0]
        self.assertEqual((first["kind"], first["course"], first["splits"], first["total"], first["last_3f"], first["last_1f"], first["rider"],
                          first["strength"], first["partner"], first["needs_check"]),
                         ("追い切り", "坂路", "53.8-39.2-25.6-12.9", {"furlongs": 4, "seconds": 53.8}, 39.2, 12.9, "助手", "馬なり", "併せ馬 先着", []))
        self.assertEqual(records[1]["needs_check"], ["コースが分かりません"])
        data = self.data(url + "?light=1&from=2026-10-06&to=2026-10-08")
        self.assertEqual(([r["kind"] for r in data["records"]], data["include_light"]), (["乗り込み"], True))
        self.assertEqual(self.get(url + "?from=10/6").status_code, 400)
        self.assertEqual(self.get("/api/v1/horses/9999/training").status_code, 404)


class RoleTests(TestCase):
    def test_web_does_not_serve_the_api(self):
        token, text = ApiToken.issue("テスト")
        self.assertEqual(self.client.get("/api/v1/info", HTTP_AUTHORIZATION=f"Bearer {text}").status_code, 404)

    @override_settings(ROOT_URLCONF="api.urls")
    def test_api_does_not_serve_pages(self):
        for url in ("/", "/login/", "/more/", "/more/api-tokens/", "/money/"):
            res = self.client.get(url)
            self.assertEqual((res.status_code, res["Content-Type"]), (404, "application/json"), url)


class TokenPageTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.url = reverse("api_token_list")

    def test_issue_shows_once_and_revoke(self):
        res = self.client.post(self.url, {"name": "メインPCの Claude", "scope": "read"})
        token = ApiToken.objects.get()
        text = res.context["issued"]
        self.assertIn(text, res.content.decode())
        self.assertEqual(ApiToken.find(text), token)
        page = self.client.get(self.url).content.decode()
        self.assertNotIn(text, page)
        self.assertIn(token.hint, page)
        self.assertIn("まだ使われていません", page)
        self.client.post(reverse("api_token_revoke", args=[token.pk]))
        self.assertIsNone(ApiToken.find(text))
        self.assertIn("に取り消し", self.client.get(self.url).content.decode())

    def test_login_required_and_more_link(self):
        self.assertIn(self.url, self.client.get(reverse("more")).content.decode())
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_command(self):
        out = io.StringIO()
        call_command("api_token", "create", "コマンドで発行", stdout=out)
        text = out.getvalue().splitlines()[-1]
        self.assertIsNotNone(ApiToken.find(text))
        out = io.StringIO()
        call_command("api_token", "list", stdout=out)
        self.assertIn("コマンドで発行", out.getvalue())
        call_command("api_token", "revoke", str(ApiToken.objects.get().pk), stdout=io.StringIO())
        self.assertIsNone(ApiToken.find(text))
