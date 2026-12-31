import re
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from horses.models import Club

from .models import FeeTemplate, Installment, Invoice, InvoiceLine
from .months import add_months, date_in_month, month_of


def _previous_amount(horse_id, category, before_month):
    line = (
        InvoiceLine.objects.filter(invoice__status=Invoice.CONFIRMED, horse_id=horse_id, category=category,
                                   invoice__billing_month__lt=before_month)
        .order_by("-invoice__billing_month").first()
    )
    return line.amount if line else None


@dataclass
class PlannedLine:
    horse: object          # None はクラブ共通
    category: str
    amount: int
    installment: Installment = None


def planned_lines(club, billing_month):
    """定額費用と出資金の予定表から、その対象月の明細を計算する(保存しない)。下書きと、支払いの見通し(forecast.py)で共通の規則"""
    lines = []
    for t in FeeTemplate.objects.filter(club=club).select_related("horse"):
        if not t.is_valid_for(billing_month) or (t.horse and not t.horse.is_active):
            continue
        amount = t.amount
        if t.category == "維持費" and t.horse_id and club.maintenance_mode == "variable":
            prev = _previous_amount(t.horse_id, "維持費", billing_month)
            if prev is not None:
                amount = prev
        lines.append(PlannedLine(t.horse, t.category, amount))
    debit_month = add_months(billing_month, club.debit_lag_months)
    for inst in Installment.objects.filter(horse__club=club, due_month=debit_month, invoice_line__isnull=True).select_related("horse"):
        lines.append(PlannedLine(inst.horse, "出資金", inst.amount, inst))
    return lines


def generate_draft(club, billing_month, allow_empty=True):
    """クラブの請求書の下書きを、定額費用と出資金の予定表から作る。すでにあればそれを返す。"""
    existing = Invoice.objects.filter(club=club, billing_month=billing_month).first()
    if existing:
        return existing, False
    debit_month = add_months(billing_month, club.debit_lag_months)
    with transaction.atomic():
        invoice = Invoice.objects.create(
            club=club, billing_month=billing_month, source="template",
            debit_date=date_in_month(debit_month, club.debit_day),
        )
        for planned in planned_lines(club, billing_month):
            line = InvoiceLine.objects.create(invoice=invoice, horse=planned.horse, category=planned.category,
                                              amount=planned.amount, expected_amount=planned.amount)
            if planned.installment:
                planned.installment.invoice_line = line
                planned.installment.save(update_fields=["invoice_line"])
        total = sum(l.amount for l in invoice.lines.all())
        if not total and not invoice.lines.exists() and not allow_empty:
            transaction.set_rollback(True)
            return None, False
        invoice.billed_total = invoice.expected_total = total
        invoice.net_total = total
        invoice.save()
    return invoice, True


def generate_for_previous_month(today=None):
    """毎月1日: 前月分(対象月=前月)の下書きを、まだ無いクラブ分だけ作る。作ったものを返す。"""
    today = today or timezone.localdate()
    month = add_months(month_of(today), -1)
    from horses.demo import club_ids
    created = []
    for club in Club.objects.exclude(pk__in=club_ids()):       # お試しのクラブの分は作らない
        invoice, was_created = generate_draft(club, month, allow_empty=False)
        if was_created:
            created.append(invoice)
    return created


SEGMENT_RE = re.compile(r"([\d,]*\d)\s*[x×*＊]\s*(\d+)", re.I)


def parse_segments(text):
    """'4800x1, 2,900×5\n2400 × 12' → [(4800, 1), (2900, 5), (2400, 12)]"""
    text = text.replace("，", ",").replace("、", ",")
    segments, pos = [], 0
    for m in SEGMENT_RE.finditer(text):
        gap = text[pos:m.start()].strip(" ,;/\n\t")
        if gap:
            raise ValueError(f"「{gap}」は読み取れません。『金額×回数』の形式で入力してください")
        amount, count = int(m.group(1).replace(",", "")), int(m.group(2))
        if count < 1 or count > 120:
            raise ValueError(f"回数が不正です: {m.group(0)}")
        segments.append((amount, count))
        pos = m.end()
    rest = text[pos:].strip(" ,;/\n\t")
    if rest:
        raise ValueError(f"「{rest}」は読み取れません。『金額×回数』の形式で入力してください")
    if not segments:
        raise ValueError("金額×回数を入力してください")
    return segments


def set_installments(horse, start_month, segments):
    """未消込の予定を作り直す。請求書に紐づいた行(消込済み)は残す。戻り値は作った件数。"""
    horse.installments.filter(invoice_line__isnull=True).delete()
    months = []
    i = 0
    for amount, count in segments:
        for _ in range(count):
            months.append((add_months(start_month, i), amount))
            i += 1
    kept = set(horse.installments.values_list("due_month", flat=True))
    created = 0
    for month, amount in months:
        if month in kept:
            continue
        Installment.objects.create(horse=horse, due_month=month, amount=amount)
        created += 1
    return created
