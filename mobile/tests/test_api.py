"""アプリ用 API(/app/v1/)。"""
import io
import re
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from PIL import Image

from finance.models import Invoice, InvoiceLine
from horses.forms import ReportForm
from horses.models import Club, ClubCheck, Event, Horse, HorseWeight, Photo, Race, Report, TrainingTime
from mobile import urls
from mobile.models import AppRequest, LoginCode

# 入口とメソッド(足したらここと docs/app-api.md にも足す)
EXPECTED = {
    "ping": "GET", "login": "POST", "logout": "POST", "me": "GET", "home": "GET", "attention": "GET", "clubs": "GET",
    "clubs/{id}/check": "POST", "horses": "GET", "horses/{id}": "GET", "horses/{id}/checked": "POST", "horses/{id}/timeline": "GET",
    "horses/{id}/photos": "GET POST", "horses/{id}/races": "GET", "horses/{id}/weights": "GET POST", "horses/{id}/training": "GET",
    "horses/{id}/status-changes": "GET", "weights/{id}/confirm": "POST", "training/{id}/confirm": "POST", "reports": "GET POST",
    "reports/weight-guess": "POST", "reports/{id}": "GET PATCH", "photos/{id}/{size}": "GET", "events": "GET", "events/{id}/done": "POST",
    "money/invoices": "GET", "money/invoices/{id}": "GET", "money/yearly": "GET", "money/forecast": "GET",
}
PUBLIC = {"ping", "login"}
JSON = "application/json"
BODY = "坂路で乗り込んでいます。10月1日時点の馬体重は452kgです。"


def picture(name="a.jpg", kind="JPEG"):
    buf = io.BytesIO()
    Image.new("RGB", (640, 480), "navy").save(buf, kind)
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/jpeg")


class Base(TestCase):
    def setUp(self):
        self.device, self.token = LoginCode.redeem(LoginCode.issue()[1], "見本の電話", "ios")
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.token}"}
        self.today = timezone.localdate()
        self.club = Club.objects.create(name="見本クラブ", short_name="見本", check_weekdays="0,1,2,3,4,5,6")
        self.horse = Horse.objects.create(club=self.club, name="ミホンノウマ", location="見本牧場", birth_year=self.today.year - 2, shares=3, memo="自分のメモ")

    def get(self, path, **params):
        return self.client.get(f"/app/v1/{path}", params, **self.auth)

    def ok(self, path, **params):
        r = self.get(path, **params)
        self.assertEqual(r.status_code, 200, r.content.decode())
        return r.json()

    def post(self, path, data=None, method="post", **extra):
        return getattr(self.client, method)(f"/app/v1/{path}", data if data is not None else {}, content_type=JSON, **self.auth, **extra)

    def patch(self, path, data):
        return self.post(path, data, "patch")


class EndpointTests(Base):
    def routes(self):
        found = {}
        for p in urls.urlpatterns:
            if p.name != "app_not_found":
                path = re.sub(r"<(?:\w+:)?(\w+)>", lambda m: "{id}" if m.group(1) == "pk" else "{%s}" % m.group(1), str(p.pattern))
                found[path] = p.callback
        return found

    def test_list_of_endpoints(self):
        self.assertEqual({k: " ".join(v.app_methods) for k, v in self.routes().items()}, EXPECTED)
        self.assertEqual({k for k, v in self.routes().items() if v.app_public}, PUBLIC)

    def test_money_is_read_only(self):
        self.assertEqual({m for k, m in EXPECTED.items() if k.startswith("money/")}, {"GET"})

    def test_every_endpoint_needs_a_token(self):
        for path, methods in EXPECTED.items():
            if path in PUBLIC:
                continue
            for method in methods.split():
                r = self.client.generic(method, "/app/v1/" + path.replace("{id}", "1").replace("{size}", "small"))
                self.assertEqual(r.status_code, 401, (method, path))
                self.assertEqual(r["WWW-Authenticate"], "Bearer")

    def test_spec_lists_every_endpoint(self):
        spec = Path(settings.BASE_DIR) / "docs" / "app-api.md"
        if not spec.exists():                       # イメージには docs を入れない(手元で -v を付けた時だけ動く)
            self.skipTest("docs がありません")
        listed = {}
        for method, path in re.findall(r"^#### `(GET|POST|PATCH) /([^`?]*)(?:\?[^`]*)?`", spec.read_text(), re.M):
            listed.setdefault(path, set()).add(method)
        self.assertEqual(listed, {k: set(v.split()) for k, v in EXPECTED.items()})

    def test_errors_are_json(self):
        for r, status, code in [(self.get("nothing"), 404, "not_found"), (self.get(""), 404, "not_found"), (self.get("horses/99999"), 404, "not_found"),
                                (self.get("horses/99999999999999999999999"), 404, "not_found"), (self.post("home"), 405, "method_not_allowed"),
                                (self.get("reports", limit="x"), 400, "invalid"), (self.get("reports", **{"from": "2026/10/01"}), 400, "invalid"),
                                (self.get("reports", horse="9" * 30), 400, "invalid"), (self.get("horses", status="retired"), 400, "invalid")]:
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (status, code))
            self.assertTrue(r.json()["error"]["message"])

    def test_unexpected_error_is_json_without_details(self):
        with mock.patch("mobile.views.home_data", side_effect=RuntimeError("秘密")), self.assertLogs("mobile.guard", "ERROR"):
            r = self.get("home")
        self.assertEqual(r.status_code, 500)
        self.assertNotIn("秘密", r.content.decode())

    def test_too_large_json(self):
        r = self.post("reports", {"horse_id": self.horse.pk, "body": "あ" * 1_000_000})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (413, "too_large"))

    def test_broken_json(self):
        r = self.client.post("/app/v1/reports", "{", content_type=JSON, **self.auth)
        self.assertEqual(r.json()["error"]["code"], "invalid")


class ReadTests(Base):
    def test_home(self):
        Race.objects.create(horse=self.horse, date=self.today, race_name="見本特別", venue="東京")
        Event.objects.create(title="番組発表", date=self.today + timedelta(days=3))
        home = self.ok("home")
        self.assertEqual([(c["name"], c["done"]) for c in home["check_clubs"]], [("見本クラブ", False)])
        self.assertEqual([c["name"] for c in home["missed_clubs"]], ["見本クラブ"])
        self.assertEqual(home["race_plans"][0]["name"], "見本特別")
        self.assertEqual((home["events"][0]["title"], home["events"][0]["days_left"]), ("番組発表", 3))

    def test_horses_and_detail(self):
        Horse.objects.create(club=self.club, name="ヤメタウマ", status="引退", is_active=False)
        Report.objects.create(horse=self.horse, date=self.today, body="近況")
        data = self.ok("horses")
        self.assertEqual((data["counts"], [h["name"] for h in data["items"]]), ({"active": 1, "all": 2}, ["ミホンノウマ"]))
        self.assertEqual(data["items"][0]["latest_report_date"], self.today.isoformat())
        self.assertEqual(len(self.ok("horses", status="all")["items"]), 2)
        detail = self.ok(f"horses/{self.horse.pk}")
        self.assertEqual((detail["shares"], detail["memo"], detail["age"], detail["counts"]["reports"]), (3, "自分のメモ", 2, 1))
        self.assertEqual(detail["record"], {"starts": 0, "wins": 0, "text": "0-0-0-0"})

    def test_all_lists_work_with_data(self):
        report = self.post("reports", {"horse_id": self.horse.pk, "body": BODY + "\n坂路 52.8-38.4-25.1-12.6"}).json()
        Race.objects.create(horse=self.horse, kind="result", date=self.today, finish=1, race_name="見本戦", weight_kg=460, time_seconds="94.5", win_odds="3.2")
        r = self.client.post(f"/app/v1/horses/{self.horse.pk}/photos", {"photo": picture(), "report_id": report["id"]}, **self.auth)
        self.assertEqual(r.status_code, 201, r.content)
        base = f"horses/{self.horse.pk}/"
        self.assertEqual(self.ok(base + "races")["results"][0]["time"], "1:34.5")
        self.assertEqual({w["source"] for w in self.ok(base + "weights")["items"]}, {"report", "race"})
        self.assertEqual(self.ok(base + "training")["items"][0]["total"], {"furlongs": 4, "seconds": 52.8})
        self.assertEqual(self.ok(base + "photos")["total"], 1)
        nodes = self.ok(base + "timeline")["items"]
        self.assertIn("出走結果", [n["kind"] for n in nodes])
        self.assertEqual(sum(len(n["photos"]) for n in nodes), 1)
        self.assertEqual(self.ok(base + "timeline", group="race")["items"][0]["group"], "race")
        self.assertEqual(self.ok(base + "status-changes")["current"], "育成中")
        self.assertEqual(self.ok("clubs")["items"][0]["check_weekdays"], [0, 1, 2, 3, 4, 5, 6])

    def test_reports_filter_and_page(self):
        for i in range(5):
            Report.objects.create(horse=self.horse, date=self.today - timedelta(days=i), body=f"本文{i} 447kg", checked=i > 1)
        page = self.ok("reports", limit=2, offset=1)
        self.assertEqual((page["total"], page["limit"], [r["body"][:3] for r in page["items"]]), (5, 2, ["本文1", "本文2"]))
        self.assertEqual(self.ok("reports", unchecked=1)["total"], 2)
        self.assertEqual(self.ok("reports", q="４４７")["total"], 5)
        self.assertEqual(self.ok("reports", horse=self.horse.pk + 1)["total"], 0)
        self.assertEqual(self.ok("reports", to=(self.today - timedelta(days=3)).isoformat())["total"], 2)

    def test_attention_actions_point_to_app_endpoints(self):
        report = Report.objects.create(horse=self.horse, date=self.today, body="目標は480kgです")
        weight = HorseWeight.objects.create(horse=self.horse, date=self.today, kg=480, source="report", report=report)
        event = Event.objects.create(horse=self.horse, kind="検査", title="再検査", date=self.today - timedelta(days=1))
        items = {a["kind"]: a for a in self.ok("attention")["items"]}
        self.assertEqual(items["馬体重"]["actions"], [{"type": "confirm_weight", "label": "確認した", "path": f"/app/v1/weights/{weight.pk}/confirm", "body": {}}])
        self.assertEqual(items["馬体重"]["target"], {"type": "horse", "id": self.horse.pk})
        self.assertEqual(items["検査"]["target"], {"type": "event", "id": event.pk})
        self.assertTrue(items["検査"]["web_url"].startswith("http"))
        for item in items.values():                                  # 書かれたとおりに送れば、消える
            action = item["actions"][0]
            r = self.client.post(action["path"], action["body"], content_type=JSON, **self.auth)
            self.assertEqual(r.status_code, 200)
        self.assertEqual(self.ok("attention"), {"count": 0, "items": []})

    def test_money(self):
        month = f"{self.today:%Y-%m}"
        inv = Invoice.objects.create(club=self.club, billing_month=month, billed_total=3000, net_total=3000, status="confirmed", debit_date=self.today)
        InvoiceLine.objects.create(invoice=inv, horse=self.horse, category="維持費", amount=2000)
        InvoiceLine.objects.create(invoice=inv, category="月会費", amount=1000)
        self.assertEqual(self.ok("money/invoices", year=self.today.year)["items"][0]["net_total"], 3000)
        self.assertEqual(self.ok("money/invoices", status="draft")["total"], 0)
        detail = self.ok(f"money/invoices/{inv.pk}")
        self.assertEqual((detail["lines_total"], {x["horse"]["name"] if x["horse"] else None for x in detail["lines"]}), (3000, {"ミホンノウマ", None}))
        yearly = self.ok("money/yearly")
        self.assertEqual((yearly["horse_total"]["maint"], yearly["fee_total"]["other"], yearly["total"]["net"]), (2000, 1000, -3000))
        first = self.ok("money/forecast")["months"][0]
        self.assertEqual((first["month"], first["total"], first["parts"][0]["estimated"]), (month, 3000, False))


class WriteTests(Base):
    def test_report_is_saved_like_the_web_form(self):
        r = self.post("reports", {"horse_id": self.horse.pk, "body": BODY, "new_status": "入厩", "location": "見本トレセン", "update_location": True})
        self.assertEqual(r.status_code, 201, r.content)
        data = r.json()
        self.assertEqual((data["weight_kg"], data["checked"], data["kind"], data["date"]), (452, True, "週報", self.today.isoformat()))
        self.horse.refresh_from_db()
        self.assertEqual((self.horse.status, self.horse.location), ("入厩", "見本トレセン"))
        self.assertIsNotNone(self.horse.last_checked_at)
        self.assertEqual(self.horse.status_changes.get().report_id, data["id"])
        web = ReportForm({"horse": self.horse.pk, "date": self.today, "kind": "週報", "body": BODY, "location": "見本トレセン", "weight_kg": 452, "checked": "on"})
        self.assertTrue(web.is_valid(), web.errors)
        saved = web.save()
        app = Report.objects.get(pk=data["id"])
        for name in ("date", "kind", "location", "body", "note", "checked"):
            self.assertEqual(getattr(app, name), getattr(saved, name), name)
        self.assertEqual(app.weight.kg, saved.weight.kg)

    def test_weight_can_be_left_out(self):
        self.assertIsNone(self.post("reports", {"horse_id": self.horse.pk, "body": BODY, "weight_kg": None}).json()["weight_kg"])

    def test_report_errors_name_the_field(self):
        for body, field in [({"body": "x"}, "horse_id"), ({"horse_id": self.horse.pk}, "body"), ({"horse_id": self.horse.pk, "body": "x", "date": "10/1"}, "date"),
                            ({"horse_id": self.horse.pk, "body": "x", "kind": "日報"}, "kind"), ({"horse_id": self.horse.pk, "body": "x", "weight_kg": "452"}, "weight_kg"),
                            ({"horse_id": self.horse.pk, "body": "x", "weight_kg": 5}, "weight_kg"), ({"horse_id": self.horse.pk, "body": "x", "memo": "y"}, "memo"),
                            ({"horse_id": self.horse.pk, "body": "x", "checked": 1}, "checked")]:
            r = self.post("reports", body)
            self.assertEqual(r.status_code, 400, body)
            self.assertEqual(list(r.json()["error"]["fields"]), [field])
        self.assertEqual(Report.objects.count(), 0)

    def test_patch_changes_only_what_was_sent(self):
        pk = self.post("reports", {"horse_id": self.horse.pk, "body": BODY, "note": "メモ"}).json()["id"]
        data = self.patch(f"reports/{pk}", {"note": "直した"}).json()
        self.assertEqual((data["note"], data["body"], data["weight_kg"], data["checked"]), ("直した", BODY, 452, True))
        self.assertIsNone(self.patch(f"reports/{pk}", {"weight_kg": None}).json()["weight_kg"])
        self.assertFalse(self.patch(f"reports/{pk}", {"checked": False}).json()["checked"])
        self.assertEqual(self.patch(f"reports/{pk}", {"horse_id": 1}).status_code, 400)

    def test_retry_with_same_key_makes_one_report(self):
        body = {"horse_id": self.horse.pk, "body": BODY}
        first = self.post("reports", body, HTTP_IDEMPOTENCY_KEY="k1")
        again = self.post("reports", body, HTTP_IDEMPOTENCY_KEY="k1")
        self.assertEqual((again.status_code, again.json(), again["Idempotent-Replayed"]), (201, first.json(), "true"))
        self.assertEqual(Report.objects.count(), 1)
        self.assertEqual(self.post(f"horses/{self.horse.pk}/checked", HTTP_IDEMPOTENCY_KEY="k1").json()["error"]["code"], "key_reused")
        self.post("reports", body, HTTP_IDEMPOTENCY_KEY="k2")
        self.assertEqual(Report.objects.count(), 2)

    def test_failed_request_can_be_sent_again_with_the_same_key(self):
        self.assertEqual(self.post("reports", {"horse_id": self.horse.pk}, HTTP_IDEMPOTENCY_KEY="k").status_code, 400)
        self.assertEqual(self.post("reports", {"horse_id": self.horse.pk, "body": "x"}, HTTP_IDEMPOTENCY_KEY="k").status_code, 201)

    def test_same_key_while_running_and_after_it_got_stuck(self):
        record = AppRequest.objects.create(device=self.device, key="k", target="POST /app/v1/reports")
        body = {"horse_id": self.horse.pk, "body": "x"}
        r = self.post("reports", body, HTTP_IDEMPOTENCY_KEY="k")
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "in_progress"))
        AppRequest.objects.filter(pk=record.pk).update(created_at=timezone.now() - timedelta(minutes=6))
        self.assertEqual(self.post("reports", body, HTTP_IDEMPOTENCY_KEY="k").status_code, 201)

    def test_photo(self):
        url = f"/app/v1/horses/{self.horse.pk}/photos"
        report = Report.objects.create(horse=self.horse, body="x")
        r = self.client.post(url, {"photo": picture(), "taken_on": "2026-10-01", "caption": "見本"}, **self.auth)
        self.assertEqual(r.status_code, 201, r.content)
        data = r.json()
        self.assertEqual((data["source"], data["taken_on"], data["caption"], data["width"]), ("self", "2026-10-01", "見本", 640))
        self.assertEqual(self.client.post(url, {"photo": picture(), "report_id": report.pk}, **self.auth).json()["source"], "club")
        self.assertEqual(self.ok(f"reports/{report.pk}")["photos"][0]["report_id"], report.pk)
        for size, kind in (("small", "image/webp"), ("large", "image/webp"), ("original", "image/jpeg")):
            r = self.client.get(data[size], **self.auth)
            self.assertEqual((r.status_code, r["Content-Type"]), (200, kind))
            self.assertIn("private", r["Cache-Control"])
            b"".join(r.streaming_content)
            self.assertEqual(self.client.get(data[size]).status_code, 401)
        self.assertEqual(self.get(f"photos/{data['id']}/huge").status_code, 404)

    def test_photo_errors(self):
        url = f"/app/v1/horses/{self.horse.pk}/photos"
        other = Report.objects.create(horse=Horse.objects.create(club=self.club, name="ベツノウマ"), body="x")
        for data, field in [({}, "photo"), ({"photo": [picture(), picture()]}, "photo"), ({"photo": SimpleUploadedFile("a.jpg", b"no")}, "photo"),
                            ({"photo": picture("a.txt")}, "photo"), ({"photo": picture(), "report_id": other.pk}, "report_id"),
                            ({"photo": picture(), "taken_on": "昨日"}, "taken_on"), ({"photo": picture(), "source": "x"}, "source")]:
            r = self.client.post(url, data, **self.auth)
            self.assertEqual((r.status_code, list(r.json()["error"].get("fields", {}))), (400, [field]), r.content.decode())
        self.assertEqual(Photo.objects.count(), 0)

    def test_checks(self):
        self.assertEqual(self.post(f"clubs/{self.club.pk}/check").json()["date"], self.today.isoformat())
        yesterday = (self.today - timedelta(days=1)).isoformat()
        for _ in range(2):
            self.assertEqual(self.post(f"clubs/{self.club.pk}/check", {"date": yesterday}).status_code, 200)
        self.assertEqual(ClubCheck.objects.count(), 2)
        self.assertEqual(self.post(f"clubs/{self.club.pk}/check", {"date": (self.today + timedelta(days=1)).isoformat()}).status_code, 400)
        self.post(f"horses/{self.horse.pk}/checked")
        self.assertEqual(self.ok(f"horses/{self.horse.pk}")["days_since_check"], 0)

    def test_weight_add_and_guess(self):
        r = self.post(f"horses/{self.horse.pk}/weights", {"date": "2026-10-01", "kg": 455})
        self.assertEqual((r.status_code, r.json()["kg"], r.json()["source"]), (201, 455, "manual"))
        self.assertEqual(self.post(f"horses/{self.horse.pk}/weights", {"date": "2026-10-01", "kg": 9}).status_code, 400)
        self.assertEqual(self.post("reports/weight-guess", {"body": BODY}).json(), {"kg": 452, "candidates": [452]})
        self.assertEqual(self.post(f"weights/{r.json()['id']}/confirm").status_code, 404)        # 手入力の記録には ⚠ が付かない

    def test_training_confirm_and_event_done(self):
        t = TrainingTime.objects.create(horse=self.horse, date=self.today, splits="52.8-60.0-25.1-12.6", source="report")
        self.assertTrue(self.ok(f"horses/{self.horse.pk}/training")["items"][0]["can_confirm"])
        self.assertEqual(self.post(f"training/{t.pk}/confirm").json()["needs_check"], [])
        e = Event.objects.create(title="番組発表", date=self.today)
        for done in (True, True, False):
            self.assertEqual(self.post(f"events/{e.pk}/done", {"done": done}).json()["done"], done)
        self.assertEqual(self.post(f"events/{e.pk}/done").status_code, 400)
        self.post(f"events/{e.pk}/done", {"done": True})
        self.assertEqual((self.ok("events")["total"], self.ok("events", past=1)["total"]), (0, 1))
