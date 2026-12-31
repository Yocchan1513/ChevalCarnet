"""口座振替の知らせ(外部のアシスタントから)と請求書の照合。値はすべて架空。"""
import json
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from api.models import DEBITS_WRITE, READ, ApiToken
from finance import debits
from finance.models import DebitNotice, Invoice, InvoiceLine
from horses import attention, reminders
from horses.models import Club, Horse, set_setting

AMOUNT = 31415          # 架空の引落額


class Base(TestCase):
    def setUp(self):
        self.club = Club.objects.create(name="見本ホースクラブ", short_name="見本", debit_lag_months=2, debit_day=27)
        self.other = Club.objects.create(name="架空サラブレッドクラブ")
        self.horse = Horse.objects.create(club=self.club, name="ミナトノヒカリ")
        # 2026/09 分 → 2026/11/27 に引き落とし(引落日は空のまま)
        self.invoice = Invoice.objects.create(club=self.club, billing_month="2026-09", billed_total=AMOUNT, net_total=AMOUNT,
                                              status=Invoice.CONFIRMED)
        self.lines = [InvoiceLine.objects.create(invoice=self.invoice, horse=self.horse, category="維持費", amount=AMOUNT - 2718),
                      InvoiceLine.objects.create(invoice=self.invoice, category="月会費", amount=2718)]

    def receive(self, day=date(2026, 11, 27), amount=AMOUNT, club=None, transaction_id=""):
        return debits.receive(club or self.club, day, amount, transaction_id, "テスト")[0]


class MatchTests(Base):
    def test_matched_marks_paid_and_checks_every_line(self):
        notice = self.receive()
        self.invoice.refresh_from_db()
        self.assertEqual(notice.result, DebitNotice.MATCHED)
        self.assertEqual(notice.invoice, self.invoice)
        self.assertTrue(self.invoice.paid)
        self.assertEqual(self.invoice.debit_date, date(2026, 11, 27))   # 空だった引落日は振替日で埋める
        self.assertFalse(self.invoice.lines.filter(checked_at__isnull=True).exists())
        self.assertEqual(self.invoice.status, Invoice.CONFIRMED)

    def test_debit_date_moved_by_a_holiday_still_matches(self):
        self.invoice.debit_date = date(2026, 11, 27)
        self.invoice.save()
        notice = self.receive(day=date(2026, 11, 30))
        self.invoice.refresh_from_db()
        self.assertEqual(notice.result, DebitNotice.MATCHED)
        self.assertEqual(self.invoice.debit_date, date(2026, 11, 27))   # 入っている引落日は変えない

    def test_too_far_is_not_found(self):
        notice = self.receive(day=date(2026, 12, 27))
        self.assertEqual(notice.result, DebitNotice.NOT_FOUND)
        self.assertIsNone(notice.invoice)
        self.assertEqual(self.receive(club=self.other).result, DebitNotice.NOT_FOUND)

    def test_mismatch_does_not_mark(self):
        notice = self.receive(amount=AMOUNT + 1)
        self.invoice.refresh_from_db()
        self.assertEqual(notice.result, DebitNotice.MISMATCH)
        self.assertFalse(self.invoice.paid)
        self.assertTrue(self.invoice.lines.filter(checked_at__isnull=True).exists())

    def test_draft_is_not_marked_until_confirmed(self):
        self.invoice.status = Invoice.DRAFT
        self.invoice.save()
        notice = self.receive()
        self.invoice.refresh_from_db()
        self.assertEqual(notice.result, DebitNotice.DRAFT)
        self.assertFalse(self.invoice.paid)
        self.invoice.status = Invoice.CONFIRMED
        self.invoice.save()
        self.assertEqual(debits.recheck_club(self.club), 1)
        notice.refresh_from_db()
        self.invoice.refresh_from_db()
        self.assertEqual(notice.result, DebitNotice.MATCHED)
        self.assertTrue(self.invoice.paid)

    def test_same_amount_wins_over_the_nearest(self):
        near = Invoice.objects.create(club=self.club, billing_month="2026-10", net_total=999, status=Invoice.CONFIRMED,
                                      debit_date=date(2026, 11, 28))
        notice = self.receive()
        self.assertEqual(notice.invoice, self.invoice)
        near.refresh_from_db()
        self.assertFalse(near.paid)

    def test_same_transaction_is_one_notice(self):
        first = self.receive(transaction_id="mf-1")
        again = self.receive(transaction_id="mf-1")
        self.assertEqual(first.pk, again.pk)
        self.assertEqual(again.result, DebitNotice.ALREADY)
        self.assertEqual(DebitNotice.objects.count(), 1)
        self.assertEqual(again.receive_count, 2)
        # ID が無い時は クラブ・日付・金額 で同じ明細とみる
        self.receive()
        self.receive()
        self.assertEqual(DebitNotice.objects.count(), 2)


class AttentionTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_user("d", password="pw-12345-xyz"))

    def titles(self):
        return [a["title"] for a in attention.items() if a["kind"] == "引落"]

    def test_pending_notice_is_listed_until_resolved(self):
        notice = self.receive(amount=AMOUNT + 1)
        self.assertEqual(len(self.titles()), 1)
        self.assertIn("2026/11/27", self.titles()[0])
        self.assertContains(self.client.get(reverse("attention_list")), "照合し直す")
        self.client.post(reverse("debit_resolve", args=[notice.pk]))
        self.assertEqual(self.titles(), [])

    def test_matched_is_not_listed_and_manual_paid_hides_it(self):
        self.receive()
        self.assertEqual(self.titles(), [])
        Invoice.objects.filter(pk=self.invoice.pk).update(paid=False)
        self.receive(amount=AMOUNT + 1)
        self.assertEqual(len(self.titles()), 1)
        Invoice.objects.filter(pk=self.invoice.pk).update(paid=True)     # 画面で手で「引落を確認した」
        self.assertEqual(self.titles(), [])

    def test_recheck_button(self):
        notice = self.receive(amount=AMOUNT + 1)
        Invoice.objects.filter(pk=self.invoice.pk).update(net_total=AMOUNT + 1)   # 請求書の引落額を直した
        self.client.post(reverse("debit_recheck", args=[notice.pk]))
        notice.refresh_from_db()
        self.assertEqual(notice.result, DebitNotice.MATCHED)

    def test_confirming_the_invoice_rechecks(self):
        self.invoice.status = Invoice.DRAFT
        self.invoice.save()
        self.receive()
        data = {"issue_date": "", "debit_date": "", "billed_total": AMOUNT, "payout_total": 0, "carryover": 0, "net_total": AMOUNT,
                "memo": "", "action": "confirm", "lines-TOTAL_FORMS": 2, "lines-INITIAL_FORMS": 2, "lines-MIN_NUM_FORMS": 0,
                "lines-MAX_NUM_FORMS": 1000}
        for i, line in enumerate(self.lines):
            data.update({f"lines-{i}-id": line.pk, f"lines-{i}-invoice": self.invoice.pk, f"lines-{i}-horse": line.horse_id or "club",
                         f"lines-{i}-category": line.category, f"lines-{i}-amount": line.amount, f"lines-{i}-memo": ""})
        res = self.client.post(reverse("invoice_detail", args=[self.invoice.pk]), data)
        self.assertRedirects(res, reverse("invoice_list"), fetch_redirect_response=False)
        self.invoice.refresh_from_db()
        self.assertTrue(self.invoice.is_confirmed)
        self.assertTrue(self.invoice.paid)
        page = self.client.get(reverse("invoice_detail", args=[self.invoice.pk])).content.decode()
        self.assertIn("口座振替の知らせ(テスト)", page)
        self.assertEqual(page.count('aria-label="確認済み"'), 2)


@override_settings(ROOT_URLCONF="api.urls")
class ApiTests(Base):
    def setUp(self):
        super().setUp()
        self.club.debit_payee_names = "ミホンホース"
        self.club.save()
        self.reader, self.read_text = ApiToken.issue("読むだけ")
        self.writer, self.write_text = ApiToken.issue("見本のアシスタント", scope=DEBITS_WRITE)

    def post(self, body, token=None, **extra):
        raw = body if isinstance(body, (bytes, str)) else json.dumps(body)
        return self.client.post("/api/v1/debits", raw, content_type="application/json",
                                HTTP_AUTHORIZATION=f"Bearer {token or self.write_text}", **extra)

    def test_answer_is_only_accepted(self):
        res = self.post({"payee": "ＤＦ．ミホンホース", "date": "2026-11-27", "amount": -AMOUNT, "transaction_id": "mf-9"})
        self.assertEqual(res.status_code, 200, res.content.decode())
        notice = DebitNotice.objects.get()
        self.assertEqual(res.json(), {"accepted": True, "notice_id": notice.pk, "duplicate": False})
        # 照合はアプリの中で済んでいる(答えには出さない)
        self.invoice.refresh_from_db()
        self.assertEqual((notice.result, notice.club, notice.payee, notice.amount, notice.sender), (DebitNotice.MATCHED, self.club, "ＤＦ．ミホンホース", AMOUNT, "見本のアシスタント"))
        self.assertTrue(self.invoice.paid)
        # 合わない時も答えは同じ形
        res = self.post({"payee": "ミホンホース", "date": "2026-11-27", "amount": 12})
        self.assertEqual(set(res.json()), {"accepted", "notice_id", "duplicate"})
        for text in (str(AMOUNT), "2026-09", "見本", "mismatch", "invoice"):
            self.assertNotIn(text, res.content.decode())

    def test_duplicate_counts_and_says_duplicate(self):
        body = {"payee": "ミホンホース", "date": "2026-11-27", "amount": AMOUNT, "transaction_id": "mf-9"}
        first = self.post(body).json()
        again = self.post(body).json()
        self.assertEqual((again["notice_id"], again["duplicate"]), (first["notice_id"], True))
        notice = DebitNotice.objects.get()
        self.assertEqual(notice.receive_count, 2)
        self.assertGreaterEqual(notice.last_received_at, notice.received_at)

    def test_unknown_payee_is_accepted_and_kept(self):
        res = self.post({"payee": "どこかの振替先", "date": "2026-11-27", "amount": AMOUNT})
        self.assertEqual(res.status_code, 200)
        notice = DebitNotice.objects.get()
        self.assertEqual((notice.club, notice.result, notice.payee), (None, DebitNotice.UNKNOWN_PAYEE, "どこかの振替先"))
        self.invoice.refresh_from_db()
        self.assertFalse(self.invoice.paid)

    def test_without_payee_is_refused(self):
        # 前の形(club)は受け付けない(0 章の e で消した)。クラブを指定しても payee が無ければ 400
        for body in ({"club": "見本", "date": "2026-11-27", "amount": AMOUNT}, {"club": self.club.pk, "date": "2026-11-27", "amount": AMOUNT},
                     {"payee": None, "club": "見本", "date": "2026-11-27", "amount": AMOUNT}):
            res = self.post(body)
            self.assertEqual(res.status_code, 400, body)
            self.assertIn("payee", res.json()["error"])
        self.assertFalse(DebitNotice.objects.exists())

    def test_read_token_cannot_write(self):
        self.assertEqual(self.post({"payee": "ミホンホース", "date": "2026-11-27", "amount": AMOUNT}, token=self.read_text).status_code, 403)
        self.assertFalse(DebitNotice.objects.exists())
        self.assertEqual(self.post({}, token="hwc_wrong").status_code, 401)

    def test_post_only_and_from_lan_only(self):
        res = self.client.get("/api/v1/debits", HTTP_AUTHORIZATION=f"Bearer {self.write_text}")
        self.assertEqual(res.status_code, 405)
        self.assertEqual(res["Allow"], "POST")
        ok = {"payee": "ミホンホース", "date": "2026-11-27", "amount": AMOUNT}
        self.assertEqual(self.post(ok, HTTP_X_FORWARDED_FOR="203.0.113.5").status_code, 403)
        self.assertEqual(self.post(ok, REMOTE_ADDR="203.0.113.5").status_code, 403)
        # ほかの URL は GET だけ。知らせのトークンでは読めない
        self.assertEqual(self.client.post("/api/v1/horses", HTTP_AUTHORIZATION=f"Bearer {self.write_text}").status_code, 405)
        self.assertEqual(self.client.get("/api/v1/info", HTTP_AUTHORIZATION=f"Bearer {self.write_text}").status_code, 403)

    def test_bad_input(self):
        ok = {"payee": "ミホンホース", "date": "2026-11-27", "amount": 1}
        for body in (b"not json", b"[1]", {"date": "2026-11-27", "amount": 1}, {**ok, "payee": ""}, {**ok, "payee": 5}, {**ok, "payee": "x" * 101},
                     {**ok, "date": "11/27"}, {**ok, "amount": "1"}, {**ok, "amount": 0}, {**ok, "amount": True}, {**ok, "transaction_id": "x" * 101}):
            self.assertEqual(self.post(body).status_code, 400, body)
        self.assertEqual(self.post(b"{" + b" " * 5000 + b"}").status_code, 413)
        self.assertFalse(DebitNotice.objects.exists())

    def test_clubs_is_read_only_scope(self):
        res = self.client.get("/api/v1/clubs", HTTP_AUTHORIZATION=f"Bearer {self.read_text}")
        self.assertEqual([c["name"] for c in res.json()["clubs"]], ["架空サラブレッドクラブ", "見本ホースクラブ"])
        self.assertEqual(self.client.get("/api/v1/clubs", HTTP_AUTHORIZATION=f"Bearer {self.write_text}").status_code, 403)


class PayeeTests(Base):
    def test_find_club(self):
        self.club.debit_payee_names = "ミホンホース, ＭＩＨＯＮ"
        self.club.save()
        self.other.short_name = "架空"
        self.other.save()
        for payee, club in (("DF.ミホンホース", self.club), ("ｍｉｈｏｎ 会費", self.club), ("架空", self.other),
                            ("架空サラブレッドクラブ", self.other), ("見本", self.club), ("どこか", None), ("", None)):
            self.assertEqual(debits.find_club(payee), club, payee)

    def test_ambiguous_payee_is_unknown(self):
        self.club.debit_payee_names = "ホース"
        self.club.save()
        self.other.debit_payee_names = "ホースクラブ"
        self.other.save()
        self.assertIsNone(debits.find_club("ホースクラブ"))

    def test_choosing_the_club_remembers_the_payee(self):
        self.client.force_login(get_user_model().objects.create_user("p", password="pw-12345-xyz"))
        notice = debits.receive(None, date(2026, 11, 27), AMOUNT, "mf-1", "テスト", payee="ミホンＨＣ")[0]
        later = debits.receive(None, date(2026, 11, 27), AMOUNT + 1, "mf-2", "テスト", payee="ミホンＨＣ")[0]
        item = next(a for a in attention.items() if a["kind"] == "引落")
        self.assertIn("ミホンＨＣ", item["title"])
        self.assertIn("見本にする", [a["label"] for a in item["actions"]])
        self.client.post(reverse("debit_assign", args=[notice.pk, self.club.pk]))
        notice.refresh_from_db()
        later.refresh_from_db()
        self.club.refresh_from_db()
        self.assertEqual((notice.club, notice.result), (self.club, DebitNotice.MATCHED))
        self.assertEqual((later.club, later.result), (self.club, DebitNotice.MISMATCH))      # 同じ名前の知らせも決まる
        self.assertEqual(self.club.debit_payee_names, "ミホンＨＣ")
        self.assertEqual(debits.find_club("ミホンＨＣ"), self.club)

    def test_saving_the_club_rechecks_unknown_notices(self):
        self.client.force_login(get_user_model().objects.create_user("p", password="pw-12345-xyz"))
        notice = debits.receive(None, date(2026, 11, 27), AMOUNT, "", "テスト", payee="カクウ")[0]
        self.assertEqual(notice.result, DebitNotice.UNKNOWN_PAYEE)
        data = {"name": self.club.name, "short_name": "見本", "color": "#336699", "check_time": "18:30", "debit_lag_months": 2, "debit_day": 27,
                "debit_payee_names": "カクウ", "maintenance_mode": self.club.maintenance_mode, "invoice_mail_month_offset": 0}
        res = self.client.post(reverse("club_update", args=[self.club.pk]), data)
        self.assertEqual(res.status_code, 302, res.context["form"].errors if res.status_code == 200 else "")
        notice.refresh_from_db()
        self.assertEqual((notice.club, notice.result), (self.club, DebitNotice.MATCHED))


class ConflictTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_user("c", password="pw-12345-xyz"))

    def test_same_id_with_another_amount_is_not_overwritten(self):
        first = self.receive(transaction_id="mf-1")
        self.assertEqual(first.result, DebitNotice.MATCHED)
        again = self.receive(amount=AMOUNT + 5, transaction_id="mf-1")
        again.refresh_from_db()
        self.assertEqual((again.pk, again.amount, again.result), (first.pk, AMOUNT, DebitNotice.MATCHED))     # 前の値のまま
        self.assertEqual((again.conflict_amount, again.receive_count), (AMOUNT + 5, 2))
        # 請求書は確認済みでも「確認が必要なもの」に出る
        item = next(a for a in attention.items() if a["kind"] == "引落")
        self.assertIn("違う中身の知らせ", item["detail"])
        self.assertIn("届いた値にして照合し直す", [a["label"] for a in item["actions"]])
        self.client.post(reverse("debit_resolve", args=[first.pk]))
        self.assertFalse([a for a in attention.items() if a["kind"] == "引落"])
        # 対応済みのあとに、また違う中身が来たら出し直す
        self.receive(amount=AMOUNT + 6, transaction_id="mf-1")
        self.assertTrue([a for a in attention.items() if a["kind"] == "引落"])

    def test_adopting_the_new_value(self):
        first = self.receive(amount=AMOUNT + 5, transaction_id="mf-1")
        self.assertEqual(first.result, DebitNotice.MISMATCH)
        self.receive(transaction_id="mf-1")
        self.client.post(reverse("debit_adopt", args=[first.pk]))
        first.refresh_from_db()
        self.assertEqual((first.amount, first.result, first.conflict_at), (AMOUNT, DebitNotice.MATCHED, None))
        self.assertFalse([a for a in attention.items() if a["kind"] == "引落"])


class ConfirmationNoticeTests(Base):
    """B: 一致して「引落を確認した」にしたら、定期処理が知らせる。クラブと対象月だけで、金額は書かない"""

    def setUp(self):
        super().setUp()
        set_setting("discord_webhook_url", "https://discord.com/api/webhooks/1/abc")
        self.post, self.push = mock.Mock(), mock.Mock()

    def send(self, now=None):
        reminders.send_debit_confirmations(now or timezone.now(), post=self.post, push=self.push)

    def test_matched_is_announced_once_without_amounts(self):
        notice = self.receive(transaction_id="mf-1")
        self.assertIsNotNone(notice.matched_at)
        self.send()
        self.assertEqual(self.post.call_count, 1)
        message = self.post.call_args[0][1]
        self.assertIn("引落を確認しました", message)
        self.assertIn("見本ホースクラブ 2026/09分", message)
        title, body = self.push.call_args[0][:2] if self.push.called else ("", "")
        for text in (message, title, body):
            for amount in (str(AMOUNT), f"{AMOUNT:,}", "¥"):
                self.assertNotIn(amount, text)
        self.send()                                            # 2回目は送らない
        self.receive(transaction_id="mf-1")                    # 同じ明細がもう一度来ても(確認済み)
        self.send()
        self.assertEqual(self.post.call_count, 1)

    def test_not_matched_is_silent(self):
        self.receive(amount=AMOUNT + 1)                        # 金額が違う
        debits.receive(None, date(2026, 11, 27), AMOUNT, "", "テスト", payee="どこか")   # 振替先が分からない
        self.send()
        self.post.assert_not_called()

    def test_matched_later_by_recheck_is_announced(self):
        notice = self.receive(amount=AMOUNT + 1)
        self.send()
        self.post.assert_not_called()
        Invoice.objects.filter(pk=self.invoice.pk).update(net_total=AMOUNT + 1)
        debits.evaluate(notice)                               # 請求書を直して照合し直した
        self.send()
        self.assertEqual(self.post.call_count, 1)

    def test_old_matches_are_not_announced(self):
        # 反映した時に、前に一致した知らせをまとめて送らない
        self.receive()
        self.send(timezone.now() + reminders.DEBIT_MATCHED_WITHIN + timedelta(minutes=1))
        self.post.assert_not_called()
        DebitNotice.objects.update(matched_at=None)            # 前の版で一致した知らせ(一致した日時が無い)
        self.send()
        self.post.assert_not_called()

    def test_club_preferences_are_kept(self):
        self.club.notify_chat = False
        self.club.save()
        self.receive()
        self.send()
        self.post.assert_not_called()

    def test_scheduler_sends_it(self):
        self.receive()
        reminders.send_all(timezone.now(), post=self.post, push=self.push)
        self.assertIn("引落を確認しました", self.post.call_args[0][1])


class TokenTests(TestCase):
    def test_command_issues_a_debits_token(self):
        import io
        out = io.StringIO()
        call_command("api_token", "create", "見本のアシスタント", "--scope", DEBITS_WRITE, stdout=out)
        self.assertIn("口座振替の知らせ", out.getvalue())
        self.assertEqual(ApiToken.objects.get().scope_list, [DEBITS_WRITE])
        call_command("api_token", "create", "メインPCの Claude", stdout=io.StringIO())
        self.assertEqual(ApiToken.objects.get(name="メインPCの Claude").scope_list, [READ])

    def test_screen_issues_a_debits_token(self):
        self.client.force_login(get_user_model().objects.create_user("t", password="pw-12345-xyz"))
        self.client.post(reverse("api_token_list"), {"name": "見本のアシスタント", "scope": DEBITS_WRITE})
        self.assertEqual(ApiToken.objects.get().scope_list, [DEBITS_WRITE])
        self.assertContains(self.client.get(reverse("api_token_list")), "口座振替の知らせ")
