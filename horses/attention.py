"""ホームの「確認が必要なもの」: 確認していない馬体重の ⚠、本文から決められなかった馬体重、要確認のままの読み取り候補、
Paperless から取り込んだ確定前の下書きと、読めなかった書類、請求書の発行のお知らせ(原本がまだ入っていない月)、
近況から拾った出走予定と移動の候補、日付が過ぎた予定(結果を入れる)、確認していない ⚠ の調教時計、
外部のアシスタントから届いた口座振替の知らせで、請求書に印を付けられなかったもの、確かめていない・請求書に足していない返金。"""
from itertools import groupby

from django.urls import reverse
from django.utils import timezone

from core.formats import format_month, format_yen

from . import moves
from .models import Club, HorseWeight, Report, with_weight_flags
from .weights import find_weights, guess_weight


def flagged_weights():
    """確認していない ⚠ の記録(馬ごとに前の記録と比べるので、全部の記録を読んで判定する)"""
    out = []
    records = HorseWeight.objects.select_related("horse", "report").order_by("horse_id", "date", "id")
    for _, rows in groupby(records, key=lambda w: w.horse_id):
        out += [w for w in with_weight_flags(rows) if w.flags]
    return sorted(out, key=lambda w: (w.date, w.id), reverse=True)


def undecided_reports():
    """本文に馬体重らしい数字が2つ以上あって決められず、馬体重が入っていない近況"""
    out = []
    for r in Report.objects.filter(weight__isnull=True, body__regex=r"[0-9０-９]{3}").select_related("horse").order_by("-date", "-id"):
        found = find_weights(r.body)
        if len(found) > 1 and guess_weight(r.body) is None:
            r.candidates = found
            out.append(r)
    return out


def paperless_drafts():
    """Paperless から取り込んだ(または原本を付けた)下書き。検算が合っていても、確定するまで出す。最新の読み取り候補を .candidate に"""
    from finance.models import ExtractionCandidate, Invoice, PaperlessDocument
    invoices = (Invoice.objects.filter(status=Invoice.DRAFT, paperless_documents__result__in=[PaperlessDocument.IMPORTED, PaperlessDocument.ATTACHED])
                .select_related("club").distinct().order_by("-billing_month", "club__name"))
    out = []
    for inv in invoices:
        inv.candidate = ExtractionCandidate.objects.filter(attachment__invoice=inv).first()
        doc = inv.paperless_documents.filter(result=PaperlessDocument.IMPORTED).first()
        inv.paperless_note = doc.reason if doc and inv.candidate and inv.candidate.applied_at else ""
        out.append(inv)
    return out


def paperless_failed():
    """Paperless の書類で、読めなかったもの(やり直すまで出す)"""
    from finance.models import PaperlessDocument
    return list(PaperlessDocument.objects.filter(result=PaperlessDocument.FAILED).select_related("club"))


def invoice_mails():
    """請求書の発行のお知らせのうち、その月の請求書に原本がまだ付いていないもの(クラブ・月ごとに最新の1通)"""
    from finance.models import Attachment
    from .models import ClubMail
    seen, out = set(), []
    for m in ClubMail.objects.exclude(invoice_month="").filter(resolved_at__isnull=True, club__isnull=False).select_related("club"):
        key = (m.club_id, m.invoice_month)
        if key in seen:
            continue
        seen.add(key)
        if not Attachment.objects.filter(invoice__club_id=m.club_id, invoice__billing_month=m.invoice_month).exists():
            out.append(m)
    return out


def refund_items(today=None):
    """返金: まだ確かめていない通知と、請求書に足せる予定(月が終わっても請求書が無い時も、忘れないように出す)"""
    from finance import refunds
    from finance.models import Refund
    from finance.months import month_of
    this_month, out = month_of(today or timezone.localdate()), []
    for r in Refund.objects.filter(line__isnull=True, resolved_at__isnull=True).select_related("club", "horse"):
        url = reverse("refund_detail", args=[r.pk])
        if r.needs_review:
            out.append({"kind": "返金", "title": f"{r.club.label_short} {r.name or '返金の通知'}", "url": url,
                        "detail": "読み取った内容を確かめて、予定に入れてください"})
            continue
        title = f"{r.horse.name} の返金 {format_yen(r.amount)}"
        month, invoice, entered = format_month(r.billing_month), refunds.invoice_of(r), refunds.entered_line(r)
        add = {"url": reverse("refund_add", args=[r.pk]), "label": "入っている行に結び付ける" if entered else "返金の行を足す"}
        if entered:
            out.append({"kind": "返金", "title": title, "detail": "同じ額の返金の行が、もう請求書にあります", "url": url, "actions": [add]})
        elif invoice and invoice.is_confirmed:
            out.append({"kind": "返金", "title": title, "detail": f"{month}分の請求書は確定済みです。下書きに戻すと足せます", "url": url})
        elif invoice:
            out.append({"kind": "返金", "title": title, "detail": f"{month}分の下書きに、まだ入っていません", "url": url, "actions": [add]})
        elif r.billing_month < this_month:
            out.append({"kind": "返金", "title": title, "detail": f"{month}分の請求書がまだありません。「収支 → 請求書」で下書きを作ると足せます", "url": url})
    return out


def race_candidates():
    """近況から拾った出走予定の候補(未確認)"""
    from .models import RaceCandidate
    return list(RaceCandidate.objects.filter(status=RaceCandidate.NEW).select_related("horse", "report", "race").order_by("date", "id"))


def move_candidates(today=None):
    """近況から拾った移動の候補(未確認)。予定は、その日まで"""
    from .models import MoveCandidate
    today = today or timezone.localdate()
    return [c for c in MoveCandidate.objects.filter(status=MoveCandidate.NEW).select_related("horse", "report") if not c.planned or c.date >= today]


def plans_without_result(today=None):
    """日付が過ぎたのに「予定」のままのレース(結果を入れるか、回避・除外にするまで)"""
    from .models import Race
    today = today or timezone.localdate()
    return list(Race.objects.filter(kind=Race.PLAN, plan_status="予定", date__lt=today).select_related("horse").order_by("date"))


def past_outlooks(today=None):
    """時期を過ぎた見込み(検査・復帰・目標)で、完了にしていないもの。現役でない馬の分は出さない"""
    from .models import OUTLOOK_KINDS, Event
    today = today or timezone.localdate()
    events = Event.objects.filter(done=False, date__lt=today, kind__in=OUTLOOK_KINDS).select_related("horse").order_by("date", "id")
    return [e for e in events if e.horse is None or e.horse.is_current]


def flagged_training():
    """近況から入れた調教時計で、確認していない ⚠ のあるもの"""
    from django.db.models import F
    from .models import TrainingTime
    from .training import with_flags
    records = TrainingTime.objects.filter(source=TrainingTime.REPORT).exclude(checked_splits=F("splits")).select_related("horse", "report")
    return [r for r in with_flags(records) if r.flags]


def pending_candidates(exclude_invoices=()):
    """請求書ごとに最新の読み取り候補が「要確認」で、まだ反映していないもの(下書きの請求書だけ)"""
    from finance.models import ExtractionCandidate, Invoice
    latest = {}
    for c in (ExtractionCandidate.objects.filter(attachment__invoice__status=Invoice.DRAFT).exclude(attachment__invoice__in=exclude_invoices)
              .select_related("attachment__invoice__club").order_by("-created_at", "-id")):
        latest.setdefault(c.attachment.invoice_id, c)
    out = []
    for c in latest.values():
        if not c.ok and c.applied_at is None:
            c.failed = [x["name"] for x in c.fields_json.get("checks", []) if not x.get("ok")]
            out.append(c)
    return out


def items():
    """[{"kind", "title", "detail", "url", "confirm", "retry", "external", "done"}]。confirm は ⚠ の馬体重だけ(「確認した」の送り先)、
    retry・resolve は読めなかった Paperless の書類だけ(「やり直す」「解決済みにする」の送り先)。done は請求書のお知らせだけ(「対応済みにする」の送り先)。
    external は url が外の画面(Paperless・クラブの会員ページ)。何も無ければ空"""
    from finance import debits
    from finance.models import DebitNotice
    out = []
    clubs = list(Club.objects.all())
    for n in debits.pending():
        inv = n.invoice
        where = f"{format_month(inv.billing_month)}分の請求書" if inv else "請求書"
        title = f"{n.club.label_short if n.club else n.payee or '振替先の分からない'} {n.date:%Y/%m/%d} の口座振替 {format_yen(n.amount)}"
        resolve = {"url": reverse("debit_resolve", args=[n.pk]), "label": "対応済みにする"}
        if n.conflict_at:
            out.append({"kind": "引落", "title": title,
                        "detail": f"同じ明細IDで、違う中身の知らせが届きました({n.conflict_date:%Y/%m/%d} {format_yen(n.conflict_amount)})。"
                                  "前の値のまま照合しています",
                        "url": reverse("invoice_detail", args=[inv.pk]) if inv else reverse("invoice_list"),
                        "actions": [{"url": reverse("debit_adopt", args=[n.pk]), "label": "届いた値にして照合し直す"}, resolve]})
            continue
        if n.result == DebitNotice.UNKNOWN_PAYEE:
            out.append({"kind": "引落", "title": title,
                        "detail": f"振替先の名前「{n.payee}」からクラブを決められません。クラブを選ぶと、その名前をクラブに覚えて照合します",
                        "url": reverse("club_list"),
                        "actions": [{"url": reverse("debit_assign", args=[n.pk, c.pk]), "label": f"{c.label_short}にする"} for c in clubs]
                        + [resolve]})
            continue
        if n.result == DebitNotice.DRAFT:
            detail = f"{where}がまだ下書きです。確定すると照合し直します"
        elif n.result == DebitNotice.MISMATCH:
            detail = f"{where}の引落額 {format_yen(inv.net_total)} と違います。請求書を直すと照合し直します"
        else:
            detail = f"振替日の前後{debits.WINDOW_DAYS}日に、このクラブの請求書がありません"
        out.append({"kind": "引落", "title": title, "detail": detail,
                    "url": reverse("invoice_detail", args=[inv.pk]) if inv else reverse("invoice_list") + f"?club={n.club_id}",
                    "actions": [{"url": reverse("debit_recheck", args=[n.pk]), "label": "照合し直す"}, resolve]})
    out += refund_items()
    for m in invoice_mails():
        out.append({"kind": "請求書", "title": f"{m.club.label_short} {format_month(m.invoice_month)}分の請求書をダウンロードして入れてください",
                    "detail": f"お知らせのメール {timezone.localtime(m.received_at):%Y/%m/%d}。Paperless から取り込むか、請求書に原本を添付すると消えます",
                    "url": m.club.login_url or reverse("invoice_list"), "external": bool(m.club.login_url),
                    "done": reverse("invoice_mail_done", args=[m.pk])})
    for c in race_candidates():
        ignore = {"url": reverse("race_candidate_ignore", args=[c.pk]), "label": "無視"}
        if c.kind == c.CHANGE:
            status = reverse("race_candidate_status", args=[c.pk])
            out.append({"kind": "出走", "title": f"{c.horse.name} {c.race.date:%Y/%m/%d} {c.race.venue} の予定が変わったかもしれません" if c.race
                        else f"{c.horse.name} の予定が変わったかもしれません", "detail": f"近況: {c.sentence[:80]}",
                        "url": reverse("race_update", args=[c.race_id]) if c.race_id else reverse("horse_detail", args=[c.horse_id]) + "?tab=races",
                        "actions": [{"url": status, "label": "回避にする", "fields": {"status": "回避"}},
                                    {"url": status, "label": "除外にする", "fields": {"status": "除外"}}, ignore]})
            continue
        notes = ["近況から拾った出走予定の候補です。確かめて登録してください"]
        if c.lottery:
            notes.append("抽選・除外の可能性あり")
        if c.race_id:
            notes.append("登録済みの同じ日の予定と中身が違います")
        out.append({"kind": "出走", "title": f"{c.horse.name} {c.summary()}", "detail": "。".join(notes), "lottery": c.lottery,
                    "url": reverse("race_create") + f"?candidate={c.pk}", "actions": [ignore]})
    for c in move_candidates():
        ignore = {"url": reverse("move_ignore", args=[c.pk]), "label": "無視"}
        title = f"{c.horse.name} {c.date:%Y/%m/%d} {c.place + 'へ' if c.place else ''}{c.kind}"
        if c.planned:
            out.append({"kind": "移動", "title": title + "の予定", "detail": f"題名を押すと、見込みに足せます。近況: {c.sentence[:80]}",
                        "url": reverse("event_create") + f"?report={c.report_id}&move={c.pk}", "actions": [ignore]})
            continue
        change = moves.suggestion(c.horse, c.kind, c.place, c.date, c.report)
        parts = [f"{label}を「{value}」" for label, value in (("ステータス", change["status"]), ("在厩地", change["location"])) if value]
        apply_url = reverse("move_apply", args=[c.pk])
        both = [{"url": apply_url, "label": "反映して馬も更新", "fields": {"horse": "1"}}] if parts else []
        out.append({"kind": "移動", "title": title, "url": reverse("move_update", args=[c.pk]),
                    "detail": (f"「馬も更新」は{'、'.join(parts)}にします。" if parts else "") + f"近況: {c.sentence[:80]}",
                    "actions": [{"url": apply_url, "label": "歩みに反映"}, *both, ignore]})
    for r in plans_without_result():
        out.append({"kind": "出走", "title": f"{r.horse.name} {r.date:%Y/%m/%d} {r.venue} {r.race_name} の結果を入れてください".replace("  ", " "),
                    "detail": "日付が過ぎた予定です。結果を入れるか、予定を回避・除外にしてください",
                    "url": reverse("race_create") + f"?from_plan={r.pk}"})
    for e in past_outlooks():
        out.append({"kind": e.kind, "title": f"{e.horse.name + ' ' if e.horse else ''}{e.when_label} {e.title}",
                    "detail": "見込みの時期を過ぎました。その後どうなったか、近況で確かめてください(延びた時は時期を直す)",
                    "url": reverse("event_update", args=[e.pk]),
                    "actions": [{"url": reverse("event_done", args=[e.pk]), "label": "完了にする", "fields": {"done": "1"}}]})
    for t in flagged_training():
        out.append({"kind": "調教", "title": f"{t.horse.name} {t.date:%Y/%m/%d} {t.course} {t.splits}", "detail": "、".join(t.flags),
                    "url": reverse("horse_detail", args=[t.horse_id]) + "?tab=trend#training", "confirm": reverse("training_confirm", args=[t.pk])})
    for w in flagged_weights():
        out.append({"kind": "馬体重", "title": f"{w.horse.name} {w.date:%Y/%m/%d} {w.kg}kg", "detail": "、".join(w.flags),
                    "url": reverse("horse_detail", args=[w.horse_id]) + "?tab=trend", "confirm": reverse("weight_confirm", args=[w.pk])})
    for r in undecided_reports():
        detail = "・".join(f"{kg}kg" for kg in r.candidates) + (" のどちらか" if len(r.candidates) == 2 else " のどれか") + "決められません"
        out.append({"kind": "馬体重", "title": f"{r.horse.name} {r.date:%Y/%m/%d} {r.kind}", "detail": detail,
                    "url": reverse("report_update", args=[r.pk])})
    drafts = paperless_drafts()
    for inv in drafts:
        c = inv.candidate
        if c is None:
            detail = "読み取り候補がありません"
        elif c.applied_at:
            detail = "読み取りを反映しました。原本と見比べて確定してください" + (f"({inv.paperless_note})" if inv.paperless_note else "")
        elif c.ok:
            detail = "検算は合っています。候補を反映して確定してください"
        else:
            failed = [x["name"] for x in c.fields_json.get("checks", []) if not x.get("ok")]
            detail = ("検算が合わない: " + "、".join(failed[:3])) if failed else "必要な項目を読めなかった"
        out.append({"kind": "請求書", "title": f"{inv.club.name} {format_month(inv.billing_month)} の下書き(Paperless から)", "detail": detail,
                    "url": reverse("invoice_detail", args=[inv.pk])})
    for d in paperless_failed():
        out.append({"kind": "請求書", "title": f"Paperless「{d.title or d.doc_id}」", "detail": d.reason,
                    "url": d.url or reverse("invoice_list"), "external": bool(d.url),
                    "retry": reverse("paperless_retry", args=[d.doc_id]), "resolve": reverse("paperless_resolve", args=[d.doc_id])})
    for c in pending_candidates(exclude_invoices=[inv.pk for inv in drafts]):
        inv = c.attachment.invoice
        detail = ("検算が合わない: " + "、".join(c.failed[:3])) if c.failed else "必要な項目を読めなかった"
        out.append({"kind": "請求書", "title": f"{inv.club.name} {format_month(inv.billing_month)} の読み取り候補", "detail": detail,
                    "url": reverse("invoice_detail", args=[inv.pk])})
    return out
