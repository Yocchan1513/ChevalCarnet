import copy
import hashlib
import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, UpdateView

from horses.models import Club, Horse

from core.formats import format_yen

from . import csvio, debits, refunds, stats
from .drafts import generate_draft, set_installments
from .forecast import forecast
from .forms import (AttachmentForm, FeeTemplateForm, InstallmentForm, InstallmentSetForm, InvoiceForm,
                    InvoiceLineFormSet, InvoiceNewForm, PrizeFilterForm, PrizeForm)
from .extract import pipeline
from .extract.base import set_path
from .extract.apply import add_alias, apply_candidate, candidate_preview, entry_label
from .extract.generic import label_key
from .models import Attachment, DebitNotice, ExtractionCandidate, FeeTemplate, Installment, Invoice, InvoiceLabel, InvoiceLine, Prize, Refund, attachment_type
from .months import month_label, month_of

logger = logging.getLogger(__name__)


# --- 請求書 ---
@login_required
def invoice_list(request):
    qs = Invoice.objects.select_related("club")
    club_id = request.GET.get("club", "")
    if club_id.isdigit():
        qs = qs.filter(club_id=club_id)
    else:
        club_id = ""
    if request.GET.get("draft"):
        qs = qs.filter(status=Invoice.DRAFT)
    return render(request, "finance/invoice_list.html", {
        "invoices": qs, "clubs": Club.objects.all(), "club_id": club_id,
        "new_form": InvoiceNewForm(initial={"billing_month": month_of(timezone.localdate())}),
    })


@login_required
@require_POST
def invoice_new(request):
    form = InvoiceNewForm(request.POST)
    if not form.is_valid():
        messages.error(request, "クラブと対象月(例: 2026-09)を入力してください。")
        return redirect("invoice_list")
    invoice, created = generate_draft(form.cleaned_data["club"], form.cleaned_data["billing_month"])
    if not created:
        messages.info(request, "その月の請求書はすでにあります。")
    return redirect("invoice_detail", pk=invoice.pk)


def _line_flags(invoice, forms):
    """想定額との差を、明細ごとに印付けする。変動する維持費は注意(△)、それ以外は警告(⚠)。"""
    for f in forms:
        line = f.instance
        f.flag = ""
        if line.pk and line.expected_amount is not None and line.expected_amount != line.amount:
            variable = line.category == "維持費" and invoice.club.maintenance_mode == "variable"
            f.flag = "note" if variable else "warn"


def _propagate_installments(invoice):
    """確定時、出資金が予定と違う馬について、残りの予定も今回の額に合わせる。"""
    for line in invoice.lines.filter(installment__isnull=False).select_related("installment"):
        inst = line.installment
        if inst.amount != line.amount:
            Installment.objects.filter(horse=inst.horse, due_month__gt=inst.due_month,
                                       invoice_line__isnull=True).update(amount=line.amount)
            inst.amount = line.amount
            inst.save(update_fields=["amount"])


@login_required
def invoice_detail(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related("club"), pk=pk)
    form = InvoiceForm(request.POST or None, instance=invoice)
    formset = InvoiceLineFormSet(request.POST or None, instance=invoice, form_kwargs={"club": invoice.club})
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        action = request.POST.get("action", "save")
        with transaction.atomic():
            form.save()
            formset.save()
            invoice.refresh_from_db()
            if action == "revert":
                invoice.status = Invoice.DRAFT
                invoice.save(update_fields=["status"])
                messages.success(request, "下書きに戻しました。")
            elif action == "confirm":
                diff = invoice.lines_total() - invoice.billed_total
                refunded = refunds.explained(invoice.lines.select_related("refund"), diff)     # 差が返金の行の分だけなら、止めない
                if diff and not refunded and not request.POST.get("allow_mismatch"):
                    messages.error(request, f"明細の合計が請求金額と{format_yen(abs(diff))}違います。直すか、「差があっても確定する」を選んでください。")
                else:
                    invoice.status = Invoice.CONFIRMED
                    invoice.save(update_fields=["status"])
                    if request.POST.get("propagate"):
                        _propagate_installments(invoice)
                    messages.success(request, "確定しました。" + (f"請求金額との差は、返金の {format_yen(refunded)}だけです。" if refunded else ""))
            else:
                messages.success(request, "下書きを保存しました。")
        # 確定済みになった(確定済みのまま直した)時は、届いている口座振替の知らせを照合し直す
        invoice.refresh_from_db()
        if invoice.is_confirmed and debits.recheck_club(invoice.club):
            messages.success(request, "届いていた口座振替の知らせと照合して、引落を確認しました。")
        if action == "confirm" and invoice.is_confirmed:
            return redirect("invoice_list")
        return redirect("invoice_detail", pk=invoice.pk)

    _line_flags(invoice, formset.forms)
    lines = list(invoice.lines.select_related("horse", "installment", "refund"))
    lines_total = sum(l.amount for l in lines)
    installment_diffs = [l for l in lines if getattr(l, "installment", None) and l.installment.amount != l.amount]
    return render(request, "finance/invoice_detail.html", {
        "invoice": invoice, "form": form, "formset": formset, "lines_total": lines_total,
        "diff": lines_total - invoice.billed_total, "refunded": refunds.explained(lines, lines_total - invoice.billed_total),
        "planned_refunds": [r for r in Refund.objects.filter(club=invoice.club, billing_month=invoice.billing_month).select_related("horse") if r.is_planned],
        "expected_diff": None if invoice.expected_total is None else invoice.billed_total - invoice.expected_total,
        "installment_diffs": installment_diffs, "attachment_form": AttachmentForm(),
        "label_kinds": InvoiceLabel._meta.get_field("kind").choices,
        "attachments": invoice.attachments.all(), "candidates": _candidates(invoice), "prizes": invoice.prizes.select_related("horse"),
        "month_label": month_label(invoice.billing_month),
        "paperless_documents": [d for d in invoice.paperless_documents.all() if d.url],
        "debit_notices": invoice.debit_notices.all(),
    })


def _candidates(invoice):
    out = []
    for c in ExtractionCandidate.objects.filter(attachment__invoice=invoice).select_related("attachment")[:3]:
        out.append({"c": c, "preview": candidate_preview(invoice, c.fields_json), "checks": c.fields_json.get("checks", []),
                    "unknown_headings": any(not h["kind"] for h in c.fields_json.get("headings") or [])})
    return out


@login_required
@require_POST
def extract_run(request, pk):
    """原本のPDF・画像から、請求書の内容を読み取って「候補」にする(請求書自体は変えない)。"""
    att = get_object_or_404(Attachment.objects.select_related("invoice", "invoice__club"), pk=pk)
    try:
        method, pages, result = pipeline.extract(att.file.path, att.invoice.club)
    except Exception:
        logger.exception("extract failed for attachment %s", att.pk)
        messages.error(request, "読み取りに失敗しました(ファイルが壊れているか、対応していない形です。詳しくはサーバーのログ)。手入力してください。")
        return redirect("invoice_detail", pk=att.invoice_id)
    _create_candidate(att, method, pages, result)
    if result.ok and result.parser == pipeline.GENERIC.name:
        messages.success(request, "読み取りました。金額の検算は合っています。区分(出資金・維持費など)が合っているかを原本と見比べて、反映してください。")
    elif result.ok:
        messages.success(request, "読み取りました。検算はすべて合っています。内容を確認して、反映してください。")
    elif result.has_required:
        messages.info(request, "読み取りました。検算が合わない項目があります。原本と見比べて確認してください。")
    else:
        messages.error(request, "うまく読み取れませんでした。手入力してください。")
    return redirect("invoice_detail", pk=att.invoice_id)


def _create_candidate(att, method, pages, result):
    return ExtractionCandidate.objects.create(
        attachment=att, method=method, ok=result.ok, fields_json=result.to_json(),
        raw_text="\n\n".join(f"--- ページ{i + 1} ---\n{p}" for i, p in enumerate(pages)))


@login_required
@require_POST
def candidate_apply(request, pk):
    cand = get_object_or_404(ExtractionCandidate.objects.select_related("attachment__invoice__club"), pk=pk)
    invoice = cand.attachment.invoice
    if invoice.is_confirmed:
        messages.error(request, "確定済みの請求書には反映できません。「下書きに戻す」を押してから反映してください。")
        return redirect("invoice_detail", pk=invoice.pk)
    with transaction.atomic():
        notes = apply_candidate(invoice, cand.fields_json, delete_missing=bool(request.POST.get("delete_missing")),
                                create_prizes=bool(request.POST.get("create_prizes")))
        invoice.source = cand.method
        invoice.save(update_fields=["source"])
        cand.applied_at = timezone.now()
        cand.save(update_fields=["applied_at"])
    messages.success(request, "候補を下書きに反映しました。内容を確認して、確定してください。")
    for n in notes:
        messages.info(request, n)
    return redirect("invoice_detail", pk=invoice.pk)


@login_required
@require_POST
def candidate_fix(request, pk):
    """「この1か所を直すと検算がすべて合う」候補を、読み取り候補に当てる(請求書そのものは変えない)"""
    cand = get_object_or_404(ExtractionCandidate.objects.select_related("attachment"), pk=pk)
    data = copy.deepcopy(cand.fields_json)
    fix, parser = data.pop("fix", None), pipeline.PARSERS.get(data.get("parser", ""))
    if not fix or parser is None:
        messages.error(request, "直し方の候補がありません。")
        return redirect("invoice_detail", pk=cand.attachment.invoice_id)
    set_path(data, fix["path"], fix["to"])
    # 読めたかの確認はそのまま、計算の検算だけをやり直す
    checks = [c for c in data.get("checks", []) if "diff" not in c] + parser.recheck(data)
    checks.append({"name": f"手で直した: {fix['label']}", "ok": True, "detail": f"{format_yen(fix['from'])} → {format_yen(fix['to'])}"})
    _save_candidate(cand, data, checks)
    messages.success(request, f"候補の「{fix['label']}」を {format_yen(fix['to'])} に直しました。" + ("検算はすべて合っています。" if cand.ok else ""))
    return redirect("invoice_detail", pk=cand.attachment.invoice_id)


def _save_candidate(cand, data, checks):
    """検算をやり直した候補を保存する。ok: 確認がすべて合い、対象月と請求金額が読めている"""
    data["checks"] = checks
    cand.fields_json = data
    cand.ok = all(c["ok"] for c in checks) and data.get("billing_month") is not None and data.get("billed_total") is not None
    cand.save(update_fields=["fields_json", "ok"])


def _recheck_candidate(cand, data, index, note):
    """読めたかの確認はそのまま、計算の検算だけをやり直して候補に保存する(OCR はやり直さない)。

    結び付けの記録は馬の行ごとに最後の1件だけ残す(付け直しても重ならない)。
    """
    parser = pipeline.PARSERS.get(data.get("parser", ""))
    checks = [c for c in data.get("checks", []) if c.get("link") != index]
    if parser:
        checks = [c for c in checks if "diff" not in c] + parser.recheck(data)
    checks.append({**note, "ok": True, "detail": "", "link": index})
    _save_candidate(cand, data, checks)


@login_required
@require_POST
def candidate_link(request, pk, index):
    """候補の「未登録の馬」を、クラブの馬に結び付ける(候補だけを直す。請求書には「候補を下書きに反映」で取り込む)。

    「別名として覚える」なら、その名前を馬の別名に足し、次の請求書からは自動で結び付く。
    覚えない時(OCR の化けなど)は、この候補の中だけで結び付ける。馬を選ばずに送ると、手の結び付けを外す。
    """
    cand = get_object_or_404(ExtractionCandidate.objects.select_related("attachment__invoice__club"), pk=pk)
    invoice = cand.attachment.invoice
    data = copy.deepcopy(cand.fields_json)
    entries = data.get("horses") or []
    if index >= len(entries):
        raise Http404
    entry = entries[index]
    name = entry_label(entry, index)
    raw = request.POST.get("horse", "")
    if not raw:
        if entry.pop("horse_id", None) is None:
            messages.error(request, "馬を選んでください。")
            return redirect("invoice_detail", pk=invoice.pk)
        _recheck_candidate(cand, data, index, {"name": f"{name}: 手の結び付けを外した"})
        messages.success(request, f"「{name}」の結び付けを外しました。")
        return redirect("invoice_detail", pk=invoice.pk)
    horse = Horse.objects.filter(club=invoice.club, pk=raw).first() if raw.isdigit() else None
    if horse is None:
        messages.error(request, "このクラブの馬を選んでください。")
        return redirect("invoice_detail", pk=invoice.pk)
    entry["horse_id"] = horse.pk
    _recheck_candidate(cand, data, index, {"name": f"{name}: 手で結び付けた → {horse.name}"})
    text = f"「{name}」を{horse.name}として扱います。"
    if request.POST.get("remember") and entry.get("name"):
        added, reason = add_alias(horse, entry.get("name"))
        if added:
            text += f"「{entry['name']}」を{horse.name}の別名として覚えました(次の請求書から自動で結び付きます)。"
        else:
            messages.info(request, f"別名は覚えませんでした: {reason}")
    messages.success(request, text + "内容を確認して「候補を下書きに反映」を押してください。")
    return redirect("invoice_detail", pk=invoice.pk)


@login_required
@require_POST
def candidate_labels(request, pk):
    """汎用の読み取りの「見出しの読み方」: 選んだ意味をクラブごとに覚えて、同じ原本を読み直す(請求書そのものは変えない)"""
    cand = get_object_or_404(ExtractionCandidate.objects.select_related("attachment__invoice__club"), pk=pk)
    att, club = cand.attachment, cand.attachment.invoice.club
    back = redirect("invoice_detail", pk=att.invoice_id)
    kinds = {value for value, _ in InvoiceLabel._meta.get_field("kind").choices}
    changed = 0
    for i, heading in enumerate(cand.fields_json.get("headings") or []):
        value, key = request.POST.get(f"kind-{i}", ""), label_key(heading["label"])[:100]
        if not key or value == (heading["kind"] or ""):
            continue                                     # 変えていない見出しは覚えない(言葉の一覧で分かるものまで固定しない)
        if value in kinds:
            InvoiceLabel.objects.update_or_create(club=club, key=key, defaults={"label": heading["label"][:100], "kind": value})
            changed += 1
        elif not value:
            changed += InvoiceLabel.objects.filter(club=club, key=key).delete()[0]
    if not changed:
        messages.info(request, "見出しの読み方は変わっていません。")
        return back
    try:
        method, pages, result = pipeline.extract(att.file.path, club)
    except Exception:
        logger.exception("extract failed for attachment %s", att.pk)
        messages.error(request, "見出しは覚えましたが、読み直しに失敗しました(詳しくはサーバーのログ)。")
        return back
    linked = {h.get("name"): h["horse_id"] for h in cand.fields_json.get("horses") or [] if h.get("horse_id") and h.get("name")}
    for h in result.fields.get("horses") or []:          # 手で結び付けた馬は引き継ぐ
        if h.get("name") in linked:
            h["horse_id"] = linked[h["name"]]
    with transaction.atomic():
        _create_candidate(att, method, pages, result)
        if cand.applied_at is None:                      # 反映済みの候補は、何を反映したかの記録として残す
            cand.delete()
    messages.success(request, f"{club.name}の見出しを{changed}件覚えて、読み直しました。"
                     + ("金額の検算は合っています。" if result.ok else "まだ合わない所があります。原本と見比べてください。"))
    return back


@login_required
@require_POST
def candidate_delete(request, pk):
    cand = get_object_or_404(ExtractionCandidate, pk=pk)
    invoice_id = cand.attachment.invoice_id
    cand.delete()
    return redirect("invoice_detail", pk=invoice_id)


PAPERLESS_LIST_SIZE = 30


@login_required
def paperless_list(request):
    """Paperless からの取り込み: 「今すぐ取り込む」と、その状態・最後の結果、取り込んだ書類の記録(新しい順)"""
    from . import paperless
    from .models import PaperlessDocument
    docs = PaperlessDocument.objects.select_related("club", "invoice").order_by("-checked_at", "-doc_id")[:PAPERLESS_LIST_SIZE]
    from django.conf import settings
    return render(request, "finance/paperless.html", {
        "status": paperless.manual_status(), "docs": docs, "list_size": PAPERLESS_LIST_SIZE,
        "hours": "・".join(str(h) for h in settings.PAPERLESS_HOURS), "per_run": settings.PAPERLESS_PER_RUN})


@login_required
@require_POST
def paperless_run(request):
    """「今すぐ取り込む」: 予約だけを記録する(取り込みは scheduler が別のスレッドで動かす。この画面では待たない)"""
    from . import paperless
    if not paperless.configured():
        messages.error(request, "Paperless の設定(PAPERLESS_URL・PAPERLESS_TOKEN)がありません。")
    elif paperless.request_manual():
        messages.success(request, "取り込みを予約しました。1分以内に始まります(この画面は自動で更新されます)。")
    else:
        messages.info(request, "すでに予約済みか、実行中です。終わるまでお待ちください。")
    return redirect("paperless_list")


@login_required
@require_POST
def paperless_retry(request, doc_id):
    """読めなかった Paperless の書類を、その場で読み直す(数十秒かかることがある)"""
    from horses.views import _back

    from . import paperless
    try:
        found = paperless.retry(doc_id)
    except ValueError as e:
        messages.error(request, str(e))
    except paperless.ManualRunning:
        messages.info(request, "取り込み中です。「今すぐ取り込む」が終わってから、もう一度押してください。")
    except paperless.PaperlessError as e:
        messages.error(request, f"Paperless に接続できませんでした({e})。")
    else:
        if found is None:
            messages.info(request, "Paperless の「請求書」の書類に見つからないので、一覧から外しました。")
        elif found.result in (paperless.NO_CLUB, paperless.ERROR):
            messages.error(request, f"読み直せませんでした: {found.reason}")
        elif found.result == "failed":
            messages.error(request, f"また読めませんでした: {found.reason}")
        else:
            messages.success(request, f"読み直しました: {found.label(False)}")
            if found.invoice is not None:
                return redirect("invoice_detail", pk=found.invoice.pk)
    return _back(request, "attention_list")


@login_required
@require_POST
def paperless_resolve(request, doc_id):
    """読めなかった Paperless の書類を「解決済み」にして、確認が必要なものから外す(手で入れた時など)"""
    from horses.views import _back

    from . import paperless
    if paperless.resolve(doc_id):
        messages.success(request, "解決済みにしました。読み直す時は import_paperless_invoices --retry を使います。")
    return _back(request, "attention_list")


@login_required
@require_POST
def debit_recheck(request, pk):
    """口座振替の知らせを照合し直す(請求書を直したあとなど)"""
    from horses.views import _back
    notice = debits.evaluate(get_object_or_404(DebitNotice.objects.select_related("club"), pk=pk))
    if notice.result in DebitNotice.PENDING:
        messages.info(request, f"照合し直しました: {notice.get_result_display()}。")
    else:
        messages.success(request, "照合し直して、引落を確認しました。")
    return _back(request, "attention_list")


@login_required
@require_POST
def debit_assign(request, pk, club_pk):
    """「振替先が分からない」知らせのクラブを選ぶ(振替先の名前をクラブに覚える)"""
    from horses.models import Club
    from horses.views import _back
    notice = get_object_or_404(DebitNotice, pk=pk, club__isnull=True)
    club = get_object_or_404(Club, pk=club_pk)
    debits.assign_club(notice, club)
    remembered = f"「{notice.payee}」を{club.label_short}の振替先の名前に覚えました。" if notice.payee else ""
    messages.success(request, f"{remembered}照合した結果: {notice.get_result_display()}。")
    return _back(request, "attention_list")


@login_required
@require_POST
def debit_adopt(request, pk):
    """同じ明細IDで届いた、違う日付・金額のほうを採って照合し直す"""
    from horses.views import _back
    notice = debits.adopt_conflict(get_object_or_404(DebitNotice.objects.select_related("club"), pk=pk))
    messages.success(request, f"届いた値にして照合し直しました: {notice.get_result_display()}。")
    return _back(request, "attention_list")


@login_required
@require_POST
def debit_resolve(request, pk):
    """口座振替の知らせを「対応済み」にして、確認が必要なものから外す(請求書には何もしない)"""
    from horses.views import _back
    notice = get_object_or_404(DebitNotice, pk=pk)
    notice.resolved_at = timezone.now()
    notice.save(update_fields=["resolved_at"])
    messages.success(request, "対応済みにしました。")
    return _back(request, "attention_list")


@login_required
@require_POST
def invoice_delete(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk)
    invoice.delete()
    messages.success(request, "請求書を削除しました。")
    return redirect("invoice_list")


@login_required
@require_POST
def attachment_add(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk)
    form = AttachmentForm(request.POST, request.FILES)
    if form.is_valid():
        f = form.cleaned_data["file"]
        digest = hashlib.sha256()
        for chunk in f.chunks():
            digest.update(chunk)
        f.seek(0)
        Attachment.objects.create(
            invoice=invoice, file=f, original_name=f.name[:200],
            mime=attachment_type(f.name), sha256=digest.hexdigest(),
        )
        messages.success(request, "原本を添付しました。")
    else:
        messages.error(request, "; ".join(form.errors.get("file", ["添付できませんでした。"])))
    return redirect("invoice_detail", pk=pk)


@login_required
def attachment_download(request, pk):
    """原本を返す。種類は保存した MIME ではなく拡張子から決め直し、PDF・PNG・JPEG 以外はダウンロードにする
    (前の版で Paperless から取り込んだ、ほかの種類のファイルを画面の中で開かないように)"""
    att = get_object_or_404(Attachment, pk=pk)
    return serve_original(att.file, att.original_name)


def serve_original(file, original_name):
    """原本(請求書・返金の通知)を返す。ログインの確認は呼ぶ側で行う"""
    if not file:
        raise Http404
    try:
        fh = file.open("rb")
    except FileNotFoundError:
        raise Http404
    kind = attachment_type(file.name)
    if kind is None:
        return FileResponse(fh, content_type="application/octet-stream", as_attachment=True, filename=original_name or "original")
    response = FileResponse(fh, content_type=kind)
    response["Content-Disposition"] = "inline"
    if kind != "application/pdf":
        # 画像はスクリプトを動かせない箱の中で開く(PDF は Chrome の表示が使えなくなるので付けない)
        response["Content-Security-Policy"] = "sandbox"
    return response


@login_required
@require_POST
def attachment_delete(request, pk):
    att = get_object_or_404(Attachment, pk=pk)
    invoice_id = att.invoice_id
    att.file.delete(save=False)
    att.delete()
    return redirect("invoice_detail", pk=invoice_id)


# --- 賞金・分配金 ---
@login_required
def prize_list(request):
    form = PrizeFilterForm(request.GET or None)
    qs = Prize.objects.select_related("horse", "horse__club")
    if form.is_valid():
        if form.cleaned_data["horse"]:
            qs = qs.filter(horse=form.cleaned_data["horse"])
        if form.cleaned_data["year"]:
            qs = qs.filter(date__year=form.cleaned_data["year"])
    return render(request, "finance/prize_list.html", {"form": form, "prizes": qs, "total": sum(p.amount for p in qs)})


class PrizeCreate(LoginRequiredMixin, CreateView):
    model = Prize
    form_class = PrizeForm
    template_name = "finance/form.html"
    success_url = reverse_lazy("prize_list")
    extra_context = {"title": "賞金・分配金を登録"}

    def get_initial(self):
        initial = {"date": timezone.localdate()}
        for key in ("horse", "invoice"):
            if self.request.GET.get(key):
                initial[key] = self.request.GET[key]
        return initial


class PrizeUpdate(LoginRequiredMixin, UpdateView):
    model = Prize
    form_class = PrizeForm
    template_name = "finance/form.html"
    success_url = reverse_lazy("prize_list")
    extra_context = {"title": "賞金・分配金を編集"}


class PrizeDelete(LoginRequiredMixin, DeleteView):
    model = Prize
    template_name = "horses/confirm_delete.html"
    success_url = reverse_lazy("prize_list")


# --- 定額費用 ---
@login_required
def fee_list(request):
    return render(request, "finance/fee_list.html", {
        "clubs": Club.objects.prefetch_related("fee_templates", "fee_templates__horse"),
    })


class FeeCreate(LoginRequiredMixin, CreateView):
    model = FeeTemplate
    form_class = FeeTemplateForm
    template_name = "finance/form.html"
    success_url = reverse_lazy("fee_list")
    extra_context = {"title": "定額費用を登録"}

    def get_initial(self):
        initial = {"valid_from": month_of(timezone.localdate())}
        for key in ("club", "horse"):
            if self.request.GET.get(key):
                initial[key] = self.request.GET[key]
        return initial


class FeeUpdate(LoginRequiredMixin, UpdateView):
    model = FeeTemplate
    form_class = FeeTemplateForm
    template_name = "finance/form.html"
    success_url = reverse_lazy("fee_list")
    extra_context = {"title": "定額費用を編集"}


class FeeDelete(LoginRequiredMixin, DeleteView):
    model = FeeTemplate
    template_name = "horses/confirm_delete.html"
    success_url = reverse_lazy("fee_list")


# --- 出資金の予定表 ---
@login_required
def installments(request, horse_pk):
    horse = get_object_or_404(Horse.objects.select_related("club"), pk=horse_pk)
    form = InstallmentSetForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            n = set_installments(horse, form.cleaned_data["start_month"], form.cleaned_data["segments"])
        messages.success(request, f"出資金の予定を{n}件作りました(請求書に紐づいた分は残しています)。")
        return redirect("installments", horse_pk=horse.pk)
    rows = list(horse.installments.select_related("invoice_line", "invoice_line__invoice"))
    current = month_of(timezone.localdate())
    remaining = [r for r in rows if r.due_month >= current and not r.invoice_line_id]
    return render(request, "finance/installments.html", {
        "horse": horse, "form": form, "rows": rows, "total": sum(r.amount for r in rows),
        "remaining_count": len(remaining), "remaining_total": sum(r.amount for r in remaining), "current": current,
    })


class InstallmentUpdate(LoginRequiredMixin, UpdateView):
    model = Installment
    form_class = InstallmentForm
    template_name = "finance/form.html"
    extra_context = {"title": "支払予定を編集"}

    def get_success_url(self):
        return reverse("installments", args=[self.object.horse_id])


@login_required
@require_POST
def installment_delete(request, pk):
    inst = get_object_or_404(Installment, pk=pk)
    horse_id = inst.horse_id
    inst.delete()
    return redirect("installments", horse_pk=horse_id)


# --- 集計・出力 ---
def _year_param(request):
    raw = request.GET.get("year", str(timezone.localdate().year))
    return int(raw) if raw.isdigit() else None


def _summary_rows(s):
    """集計(stats.summarize)の、クラブごとの行(クラブ名の順)と馬ごとの行(クラブ名・馬名の順)。集計の画面と年間レポートで共通"""
    clubs = {c.id: c for c in Club.objects.all()}
    horses = {h.id: h for h in Horse.objects.select_related("club")}
    club_rows = [{"club": clubs[cid], "t": t, "common": s["club_common"].get(cid)}
                 for cid, t in sorted(s["by_club"].items(), key=lambda kv: clubs[kv[0]].name)]
    horse_rows = [{"horse": horses[hid], "t": t}
                  for hid, t in sorted(s["by_horse"].items(), key=lambda kv: (horses[kv[0]].club.name, horses[kv[0]].name))]
    return club_rows, horse_rows


@login_required
def summary(request):
    year = _year_param(request)
    scope = request.GET.get("scope", "club")
    s = stats.summarize(year)
    club_rows, horse_rows = _summary_rows(s)
    chart = {
        "labels": [m["month"] for m in s["monthly"]],
        "invest": [m["invest"] for m in s["monthly"]],
        "maint": [m["maint"] for m in s["monthly"]],
        "prize": [m["prize"] for m in s["monthly"]],
        "rate": [None if m["cum_rate"] is None else round(m["cum_rate"], 1) for m in s["monthly"]],
    }
    this_year = timezone.localdate().year
    return render(request, "finance/summary.html", {
        "year": year, "scope": scope, "s": s, "club_rows": club_rows, "horse_rows": horse_rows, "chart": chart,
        "years": list(range(this_year, this_year - 6, -1)), "drafts": stats.draft_months(year),
    })


@login_required
def yearly(request):
    """年間の収支(確定申告などの資料用)。?csv=1 で CSV"""
    this_year = timezone.localdate().year
    raw = request.GET.get("year", "")
    year = int(raw) if raw.isdigit() else this_year
    y = stats.yearly(year, request.GET.get("basis", "month"))
    if request.GET.get("csv"):
        return csvio.export_yearly(y, bom=request.GET.get("bom", "1") == "1")
    return render(request, "finance/yearly.html", {
        "y": y, "columns": stats.YEARLY_COLUMNS, "bases": stats.YEARLY_BASES,
        "years": sorted({*range(this_year, this_year - 6, -1), year}, reverse=True),
    })


@login_required
def forecast_view(request):
    """支払いの見通し(引落月ごと、この先12か月)"""
    return render(request, "finance/forecast.html", {"f": forecast()})


@login_required
def export_csv(request, name):
    fn = csvio.EXPORTS.get(name)
    if not fn:
        raise Http404
    year = request.GET.get("year")
    return fn(int(year) if year and year.isdigit() else None, bom=request.GET.get("bom", "1") == "1")


@login_required
def annual_report(request, year):
    """年間レポートのプレビュー(?pdf=1 でPDFをダウンロード)。"""
    opts = {
        "monthly": request.GET.get("monthly", "1") == "1",
        "horses": request.GET.get("horses", "1") == "1",
        "recovery": request.GET.get("recovery", "1") == "1",
    }
    s = stats.summarize(year)
    club_rows, horse_rows = _summary_rows(s)
    context = {
        "year": year, "s": s, "opts": opts, "drafts": stats.draft_months(year),
        "club_rows": club_rows, "horse_rows": horse_rows,
        "today": timezone.localdate(), "pdf": bool(request.GET.get("pdf")),
        "query": request.GET.urlencode(),
    }
    if not request.GET.get("pdf"):
        return render(request, "finance/annual_report.html", context)
    from weasyprint import HTML
    html = render(request, "finance/annual_report.html", context).content.decode()
    pdf = HTML(string=html, base_url=str(request.build_absolute_uri("/"))).write_pdf()
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="annual-report-{year}.pdf"'
    return response
