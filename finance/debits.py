"""口座振替(引落)の知らせと請求書の照合。

外部のアシスタントが、家計簿アプリの明細からクラブの口座振替を見つけ、API(POST /api/v1/debits)で振替先の名前・振替日・金額を送る。
アシスタントは何も読めない(答えは受け取ったかどうかだけ)。突き合わせはすべてここで行う:
振替先の名前からクラブを決め(Club.debit_payee_names。決まらなければ「振替先が分からない」)、その請求書を探し、確定済みで引落額(差引)が同じ時だけ「引落を確認した」(Invoice.paid)と、全部の明細の確認(checked_at)を付ける。
下書き・金額が違う・見つからない時は印を付けず、知らせ(DebitNotice)をホームの「確認が必要なもの」に出す。
請求書を確定・保存した時と、画面の「照合し直す」で、残っている知らせを照合し直す。確定はしない(確定は自分で行う)。
"""
import re
import unicodedata

from django.db import transaction
from django.utils import timezone

from horses.models import Club

from .models import DebitNotice, Invoice
from .months import add_months, date_in_month

# 振替日が土日・祝日で後ろにずれても当たるように、引落日(空ならクラブの引落月・引落日)の前後この日数までを同じ請求書とみる
WINDOW_DAYS = 7


def expected_date(invoice):
    """請求書の引落日。空ならクラブの設定(対象月 + 引落月のずれ、引落日)から"""
    if invoice.debit_date:
        return invoice.debit_date
    club = invoice.club
    return date_in_month(add_months(invoice.billing_month, club.debit_lag_months), club.debit_day)


def find_invoices(club, day):
    """振替日に近い順の、そのクラブの請求書(前後 WINDOW_DAYS 日まで)"""
    near = []
    # 対象月は振替日より前(ずれは数か月)なので、振替日の月から1年前までだけを見る
    month = f"{day.year:04d}-{day.month:02d}"
    for inv in Invoice.objects.filter(club=club, billing_month__gte=add_months(month, -12), billing_month__lte=month).select_related("club"):
        gap = abs((expected_date(inv) - day).days)
        if gap <= WINDOW_DAYS:
            near.append((gap, inv))
    return [inv for _, inv in sorted(near, key=lambda x: (x[0], x[1].billing_month))]


def _norm(text):
    return unicodedata.normalize("NFKC", text or "").casefold().replace(" ", "")


def payee_names(club):
    return [n for n in (_norm(x) for x in re.split(r"[,、\n]", club.debit_payee_names or "")) if n]


def find_club(payee):
    """振替先の名前 → クラブ。クラブの「口座振替の振替先の名前」のどれかを含むクラブが1つだけならそれ。
    無ければ、クラブ名・略称と同じ名前のクラブ。決まらなければ None"""
    key = _norm(payee)
    if not key:
        return None
    clubs = list(Club.objects.all())
    hits = [c for c in clubs if any(name in key for name in payee_names(c))]
    if not hits:
        hits = [c for c in clubs if key in {n for n in (_norm(c.name), _norm(c.short_name)) if n}]
    return hits[0] if len(hits) == 1 else None


def evaluate(notice, now=None):
    """知らせを照合して、結果を notice に入れて保存する。一致なら請求書に印を付ける。notice を返す"""
    now = now or timezone.now()
    if notice.club is None:
        notice.invoice, notice.result, notice.checked_at = None, DebitNotice.UNKNOWN_PAYEE, now
        notice.save()
        return notice
    with transaction.atomic():
        candidates = find_invoices(notice.club, notice.date)
        same = [inv for inv in candidates if inv.net_total == notice.amount]
        invoice = (same or candidates or [None])[0]
        if invoice is None:
            result = DebitNotice.NOT_FOUND
        elif not invoice.is_confirmed:
            result = DebitNotice.DRAFT
        elif invoice.net_total != notice.amount:
            result = DebitNotice.MISMATCH
        else:
            unchecked = invoice.lines.filter(checked_at__isnull=True)
            result = DebitNotice.ALREADY if invoice.paid and not unchecked.exists() else DebitNotice.MATCHED
            unchecked.update(checked_at=now)
            fields = []
            if not invoice.paid:
                invoice.paid = True
                fields.append("paid")
            if not invoice.debit_date:
                invoice.debit_date = notice.date
                fields.append("debit_date")
            if fields:
                invoice.save(update_fields=fields)
        notice.invoice, notice.result, notice.checked_at = invoice, result, now
        if result == DebitNotice.MATCHED:
            notice.matched_at = now          # 定期処理が「引落を確認しました」を知らせる(金額は書かない)
        notice.save()
    return notice


def receive(club, day, amount, transaction_id="", sender="", payee="", now=None):
    """知らせを受け取って照合する(API から)。club は振替先の名前から決めたクラブ(決まらなければ None)。

    同じ明細(ID。無ければ クラブ(無ければ振替先の名前)・日付・金額)の知らせは新しく作らず、届いた回数と日時を数えて照合し直す。
    同じIDで日付か金額が違う時は上書きしない: 届いた値を conflict_* に残し、「確認が必要なもの」に出す(対応済みでも出し直す)。
    (notice, created)"""
    now = now or timezone.now()
    with transaction.atomic():
        if transaction_id:
            existing = DebitNotice.objects.filter(transaction_id=transaction_id)
        else:
            existing = DebitNotice.objects.filter(transaction_id="", date=day, amount=amount)
            existing = existing.filter(club=club) if club else existing.filter(club__isnull=True, payee=payee)
        notice = existing.order_by("-id").first()
        if notice is None:
            notice = DebitNotice(club=club, payee=payee, transaction_id=transaction_id, date=day, amount=amount,
                                 sender=sender, receive_count=1, last_received_at=now)
            return evaluate(notice, now), True
        notice.receive_count += 1
        notice.last_received_at = now
        notice.sender = sender or notice.sender
        if (notice.date, notice.amount) != (day, amount):
            notice.conflict_date, notice.conflict_amount, notice.conflict_at = day, amount, now
            notice.resolved_at = None
            notice.save()
            return notice, False
        if notice.club is None and club is not None:
            notice.club = club
        notice.payee = notice.payee or payee
        return evaluate(notice, now), False


def assign_club(notice, club, now=None):
    """「振替先が分からない」知らせのクラブを手で決める。振替先の名前をクラブに覚え、同じ名前の知らせもまとめて照合し直す"""
    with transaction.atomic():
        if notice.payee and _norm(notice.payee) not in payee_names(club):
            club.debit_payee_names = ",".join(n for n in (club.debit_payee_names.strip(" ,"), notice.payee.replace(",", " ").strip()) if n)[:200]
            club.save(update_fields=["debit_payee_names"])
        notice.club = club
        evaluate(notice, now)
        recheck_unknown(now)
    return notice


def adopt_conflict(notice, now=None):
    """同じ明細IDで届いた、違う日付・金額のほうを採って照合し直す"""
    if notice.conflict_at is None:
        return evaluate(notice, now)
    notice.date, notice.amount = notice.conflict_date, notice.conflict_amount
    notice.conflict_date = notice.conflict_amount = notice.conflict_at = None
    return evaluate(notice, now)


def recheck_unknown(now=None):
    """クラブの決まらなかった知らせ(対応済みでないもの)を、今の振替先の名前で決め直して照合する。クラブが決まった件数"""
    count = 0
    for notice in DebitNotice.objects.filter(club__isnull=True, resolved_at__isnull=True):
        club = find_club(notice.payee)
        if club is not None:
            notice.club = club
            evaluate(notice, now)
            count += 1
    return count


def recheck_club(club, now=None):
    """そのクラブの残っている知らせ(下書き・金額が違う・見つからない。対応済みでないもの)を照合し直す。一致した件数"""
    count = 0
    for notice in DebitNotice.objects.filter(club=club, result__in=DebitNotice.PENDING, resolved_at__isnull=True).select_related("club"):
        if evaluate(notice, now).result not in DebitNotice.PENDING:
            count += 1
    return count


def pending():
    """「確認が必要なもの」に出す知らせ。請求書のほうで手で「引落を確認した」を付けたものは出さない
    (同じ明細IDで違う中身の知らせが届いたものは、請求書が確認済みでも出す)"""
    notices = (DebitNotice.objects.filter(resolved_at__isnull=True).filter(result__in=DebitNotice.PENDING)
               | DebitNotice.objects.filter(resolved_at__isnull=True, conflict_at__isnull=False))
    return [n for n in notices.select_related("club", "invoice").order_by("date", "id")
            if n.conflict_at is not None or not (n.invoice and n.invoice.paid)]
