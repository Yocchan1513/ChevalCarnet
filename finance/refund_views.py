"""返金の画面: 通知を入れて読む → 内容を確かめて予定にする → その月の請求書に足す。どれも、押した時だけ動く"""
import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.formats import format_yen

from . import refunds
from .extract import refund as notice
from .forms import RefundForm, RefundUploadForm
from .models import Refund
from .months import month_of

logger = logging.getLogger(__name__)
ENDED = "出資終了"


@login_required
def refund_list(request):
    form = RefundUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        club, f = form.cleaned_data["club"], form.cleaned_data["file"]
        refund = Refund.objects.create(club=club, file=f or "", original_name=f.name[:200] if f else "")
        if f:
            _read(request, refund)
        return redirect("refund_detail", pk=refund.pk)
    return render(request, "finance/refund_list.html", {"form": form, "refunds": Refund.objects.select_related("club", "horse", "line__invoice")})


def _read(request, refund):
    try:
        fields, refund.raw_text = notice.read(refund.file.path)
    except Exception:
        logger.exception("refund notice %s", refund.pk)
        messages.error(request, "読み取りに失敗しました(詳しくはサーバーのログ)。通知を見て、手で入れてください。")
        return
    refund.name, refund.amount, refund.paid_on = fields["name"][:100], fields["amount"], fields["paid_on"]
    refund.reason, refund.checks = fields["reason"], fields["checks"]
    refund.billing_month = month_of(refund.paid_on) if refund.paid_on else ""
    refund.horse = refunds.find_horse(refund.club, refund.name)
    refund.save()
    if fields["ok"]:
        messages.success(request, "読み取りました。通知と見比べて、「この内容で予定に入れる」を押してください。")
    else:
        messages.info(request, "読めなかった項目か、合わない項目があります。通知と見比べて直してください。")


@login_required
def refund_detail(request, pk):
    refund = get_object_or_404(Refund.objects.select_related("club", "horse", "line__invoice"), pk=pk)
    if request.method == "POST" and refund.line_id:
        messages.error(request, "請求書に入れたあとは、請求書の明細で直してください。")
        return redirect("refund_detail", pk=pk)
    form = RefundForm(request.POST or None, instance=refund)
    if request.method == "POST" and form.is_valid():
        refund = form.save(commit=False)
        refund.confirmed_at, refund.resolved_at = timezone.now(), None
        refund.save()
        text = "返金の予定に入れました。"
        if form.cleaned_data.get("remember") and refund.name:
            from .extract.apply import add_alias
            if add_alias(refund.horse, refund.name)[0]:
                text += f"「{refund.name}」を{refund.horse.name}の別名として覚えました。"
        messages.success(request, text)
        return redirect("refund_detail", pk=pk)
    refund = Refund.objects.select_related("club", "horse", "line__invoice").get(pk=pk)      # フォームの検査で書き換わる前の値で表示する
    planned = refund.is_planned
    return render(request, "finance/refund_detail.html", {
        "refund": refund, "form": form, "invoice": refunds.invoice_of(refund) if planned else None,
        "entered": refunds.entered_line(refund) if planned else None,
        "suggest_end": bool(refund.horse and refund.confirmed_at and refund.horse.status != ENDED), "ended": ENDED,
    })


@login_required
def refund_file(request, pk):
    from .views import serve_original
    refund = get_object_or_404(Refund, pk=pk)
    return serve_original(refund.file, refund.original_name)


@login_required
@require_POST
def refund_add(request, pk):
    """その月の請求書に返金の行を足す(手で入れてあれば結び付けるだけ)"""
    refund = get_object_or_404(Refund.objects.select_related("club", "horse"), pk=pk)
    try:
        messages.success(request, refunds.add_to_invoice(refund))
    except refunds.RefundError as e:
        messages.error(request, str(e))
    return redirect("refund_detail", pk=pk)


@login_required
@require_POST
def refund_end(request, pk):
    """勧めた「出資終了」にする。日付は振込日(先の日付なら今日)"""
    refund = get_object_or_404(Refund.objects.select_related("horse"), pk=pk, horse__isnull=False, confirmed_at__isnull=False)
    today = timezone.localdate()
    change = refund.horse.change_status(ENDED, min(refund.paid_on or today, today))
    if change:
        change.reason = refund.reason
        change.save(update_fields=["reason"])
        messages.success(request, f"{refund.horse.name}を「{ENDED}」にしました。近況やお金の記録は残ります。")
    return redirect("refund_detail", pk=pk)


@login_required
@require_POST
def refund_resolve(request, pk):
    refund = get_object_or_404(Refund, pk=pk, line__isnull=True)
    refund.resolved_at = timezone.now()
    refund.save(update_fields=["resolved_at"])
    messages.success(request, "対応済みにしました(請求書には何もしていません)。")
    return redirect("refund_list")


@login_required
@require_POST
def refund_delete(request, pk):
    refund = get_object_or_404(Refund, pk=pk)
    if refund.line_id:
        messages.error(request, f"請求書に入れた返金({format_yen(refund.amount)})は消せません。先に請求書の明細から行を消してください。")
        return redirect("refund_detail", pk=pk)
    name = refund.file.name
    refund.delete()
    if name:
        refund.file.storage.delete(name)
    messages.success(request, "返金の記録と通知の原本を削除しました。")
    return redirect("refund_list")
