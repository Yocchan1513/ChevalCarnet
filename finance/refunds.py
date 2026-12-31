"""出資金の返金: 通知から読んだ「返金の予定」を、その月の請求書に区分「返金」のマイナスの行として足す(押した時だけ)。"""
from django.db import transaction

from core.formats import format_date, format_month, format_yen
from horses.models import Horse

from .extract.apply import horse_aliases
from .extract.numbers import norm_name
from .models import Invoice, InvoiceLine, Refund

CATEGORY = "返金"


class RefundError(Exception):
    """画面にそのまま出す、足せない理由"""


def find_horse(club, name):
    """名前か別名が同じ馬。似た名前では選ばない(番号だけが違う馬と取り違えるため)"""
    key = norm_name(name) if name else ""
    found = [h for h in Horse.objects.filter(club=club) if key and key in [norm_name(n) for n in [h.name, *horse_aliases(h)]]]
    return found[0] if len(found) == 1 else None


def invoice_of(refund):
    return Invoice.objects.filter(club=refund.club, billing_month=refund.billing_month).first()


def entered_line(refund):
    """手で入れてあった、同じ馬・同じ額の返金の行(どの月でも。同じ月を先に)。二重に足さないため"""
    lines = InvoiceLine.objects.filter(invoice__club=refund.club, horse=refund.horse, category=CATEGORY, amount=-refund.amount,
                                       refund__isnull=True).select_related("invoice")
    return min(lines, key=lambda l: l.invoice.billing_month != refund.billing_month, default=None)


def add_to_invoice(refund):
    """返金の行を足す。手で入れてあれば、足さずに結び付ける。戻り値: 画面に出す文"""
    if not refund.is_planned:
        raise RefundError("内容を確かめて予定に入れてから押してください。" if not refund.line_id else "もう請求書に入っています。")
    with transaction.atomic():
        line = entered_line(refund)
        if line:
            text = f"{format_month(line.invoice.billing_month)}分の請求書に同じ返金の行がもうあったので、足さずに結び付けました。"
        else:
            invoice = invoice_of(refund)
            if invoice is None:
                raise RefundError(f"{format_month(refund.billing_month)}分の請求書がまだありません。")
            if invoice.is_confirmed:
                raise RefundError(f"{format_month(refund.billing_month)}分の請求書は確定済みです。「下書きに戻す」を押してから足してください。")
            line = InvoiceLine.objects.create(invoice=invoice, horse=refund.horse, category=CATEGORY, amount=-refund.amount,
                                              memo=f"{format_date(refund.paid_on)} 振込"[:200])
            text = f"{format_month(refund.billing_month)}分の請求書に、返金 {format_yen(-refund.amount)}の行を足しました。"
        # 続けて2回押された時に、2行にしない
        if not Refund.objects.filter(pk=refund.pk, line__isnull=True).update(line=line):
            transaction.set_rollback(True)
            raise RefundError("もう請求書に入っています。")
    refund.line = line
    return text


def explained(lines, diff):
    """明細の合計と請求金額の差が、返金の行だけで説明できるなら、その額(正の数)。できなければ None。

    請求書に載った返金と、別に振り込まれた返金が混ざる月は、通知から足した行だけの合計とも比べる。"""
    refunds = [l for l in lines if l.category == CATEGORY]
    linked = [l for l in refunds if getattr(l, "refund", None)]
    if diff and diff in (sum(l.amount for l in refunds), sum(l.amount for l in linked)):
        return -diff
    return None
