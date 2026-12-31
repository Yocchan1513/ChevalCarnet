"""CSV からのまとめて登録の画面(horses/importing/)。確かめる画面を必ず通り、「登録する」を押すまで何も登録しない"""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core.csvutil import csv_response
from core.forms import NoColonMixin

from .importing import base, kinds
from .importing.table import MAX_BYTES, TableError, decode, read_table
from .models import Club, ImportBatch

PREVIEW = 50        # 確かめる画面に並べる行数(件数はすべて数える)


class ImportStartForm(NoColonMixin, forms.Form):
    kind = forms.ChoiceField(label="登録するもの")
    club = forms.ModelChoiceField(label="クラブ(CSV にクラブの列が無い時)", queryset=Club.objects.all(), required=False)
    file = forms.FileField(label="CSV ファイル", required=False, help_text="Excel では「名前を付けて保存」で CSV を選びます。UTF-8 と Shift_JIS を読めます。")
    text = forms.CharField(label="または、表をコピーして貼り付け", required=False, strip=False, widget=forms.Textarea(attrs={"rows": 6}),
                           help_text="Excel などで、見出しの行から選んでコピーします。")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = [(k.key, k.label) for k in kinds().values()]

    def clean(self):
        data = super().clean()
        f, text = data.get("file"), data.get("text") or ""
        if bool(f) == bool(text.strip()):
            raise forms.ValidationError("CSV ファイルか、貼り付けのどちらか1つを入れてください。")
        if f and f.size > MAX_BYTES:
            raise forms.ValidationError("ファイルが大きすぎます(2MBまで)。年ごとなどに分けてください。")
        try:
            data["table"] = read_table(decode(f.read()) if f else text)
        except TableError as e:
            raise forms.ValidationError(str(e)) from e
        return data


def _batch(pk, state=ImportBatch.DRAFT):
    batch = get_object_or_404(ImportBatch, pk=pk, state=state)
    kind = kinds().get(batch.kind)
    if kind is None:
        raise Http404
    return batch, kind


@login_required
def start(request):
    base.purge()
    form = ImportStartForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        data, kind = form.cleaned_data, kinds()[form.cleaned_data["kind"]]
        headers, rows = data["table"]
        batch = ImportBatch.objects.create(kind=kind.key, headers=headers, rows=rows, default_club=data["club"],
                                           source=data["file"].name[:200] if data["file"] else "貼り付け")
        mapping = base.guess_columns(kind, headers)
        if all(mapping) and not base.column_errors(kind, mapping, batch.default_club_id):
            batch.mapping = mapping
            batch.save(update_fields=["mapping"])
            return redirect("import_review", pk=batch.pk)
        return redirect("import_columns", pk=batch.pk)
    labels = {k.key: k.label for k in kinds().values()}
    history = [{"batch": b, "label": labels.get(b.kind, b.kind), "count": kinds()[b.kind].count(b.created) if b.kind in labels else len(b.created)} for b in ImportBatch.objects.all()[:20]]
    return render(request, "horses/import_start.html", {"form": form, "history": history, "kinds": kinds().values(), "has_club": Club.objects.exists()})


@login_required
def columns(request, pk):
    batch, kind = _batch(pk)
    guessed = batch.mapping or base.guess_columns(kind, batch.headers)
    mapping, errors = guessed, []
    if request.method == "POST":
        keys = {f.key for f in kind.fields}
        mapping = [value if (value := request.POST.get(f"col-{i}")) in keys else base.UNUSED for i in range(len(batch.headers))]
        club = request.POST.get("club", "")
        batch.default_club = Club.objects.filter(pk=club).first() if club.isdigit() else None
        errors = base.column_errors(kind, mapping, batch.default_club_id)
        if not errors:
            batch.mapping = mapping
            batch.save(update_fields=["mapping", "default_club"])
            base.remember_columns(kind, batch.headers, mapping)
            return redirect("import_review", pk=pk)
    cols = [{"index": i, "header": h or f"(見出しなし・{i + 1}列目)", "key": mapping[i], "unknown": not guessed[i],
             "samples": [r["cells"][i] for r in batch.rows if r["cells"][i]][:3]} for i, h in enumerate(batch.headers)]
    return render(request, "horses/import_columns.html", {"batch": batch, "kind": kind, "cols": cols, "errors": errors, "clubs": Club.objects.all()})


@login_required
def review(request, pk):
    batch, kind = _batch(pk)
    if not batch.mapping:
        return redirect("import_columns", pk=pk)
    checked = base.check(batch, kind)
    if request.method == "POST":
        for u in checked.unknown:
            value = request.POST.get(u["name"], "")
            batch.choices.setdefault(u["field"].key, {})[u["pick"]] = value
        if kind.check_option:
            batch.choices["options"] = {kind.check_option[0]: bool(request.POST.get("option"))}
        batch.save(update_fields=["choices"])
        return redirect("import_review", pk=pk)
    used = [f for f in kind.fields if f.key in batch.mapping or (f.key == "club" and batch.default_club_id)]
    names = {f.key: {str(v): n for v, n in f.choices(checked.ctx, None)} for f in used if f.choices}

    def shown(row):
        return [names[f.key].get(str(row.values.get(f.key, "")), "") if f.key in names else row.values.get(f.key, "") for f in used]

    new, exists, fix = (checked.of(s) for s in ("new", "exists", "fix"))
    return render(request, "horses/import_review.html", {
        "batch": batch, "kind": kind, "used": used, "unknown": checked.unknown, "digest": checked.digest, "preview": PREVIEW,
        "summary": kind.summary(checked), "option": kind.check_option if checked.ctx["ask_option"] else None,
        "option_on": bool(kind.check_option and checked.ctx["options"].get(kind.check_option[0])),
        "new": [{"n": r.n, "cells": shown(r)} for r in new[:PREVIEW]], "new_count": len(new),
        "exists": exists[:PREVIEW], "exists_count": len(exists), "fix": fix[:PREVIEW], "fix_count": len(fix)})


@login_required
@require_POST
def run(request, pk):
    batch, kind = _batch(pk)
    try:
        count = base.run(batch, kind, request.POST.get("digest", ""), bool(request.POST.get("run_option")))
    except base.ImportFailed as e:
        messages.error(request, str(e))
        if ImportBatch.objects.filter(pk=pk, state=ImportBatch.DRAFT).exists():
            return redirect("import_review", pk=pk)
        return redirect("import_start")
    messages.success(request, f"{kind.label}を{count}件登録しました。間違えた時は、下の一覧から取り消せます。")
    return redirect("import_start")


@login_required
@require_POST
def undo(request, pk):
    batch, kind = _batch(pk, ImportBatch.DONE)
    try:
        messages.success(request, f"取り消しました。{kind.label}を{base.undo(batch, kind)}件消しました。")
    except base.ImportFailed as e:
        messages.error(request, str(e))
    return redirect("import_start")


@login_required
@require_POST
def cancel(request, pk):
    batch, _ = _batch(pk)
    batch.delete()
    messages.info(request, "やめました。何も登録していません。")
    return redirect("import_start")


@login_required
def rest(request, pk):
    """直してほしい行だけの CSV(理由の列つき)。直してもう一度入れる用"""
    batch = get_object_or_404(ImportBatch, pk=pk)
    if batch.state == ImportBatch.DRAFT:
        batch, kind = _batch(pk)
        rows = [r.cells + ["、".join(r.errors)] for r in base.check(batch, kind).of("fix")] if batch.mapping else []
    else:
        rows = [r["cells"] + [r.get("why", "")] for r in batch.rows]
    if not rows:
        raise Http404
    return csv_response("import-rest", batch.headers + [base.REASON_HEADER], rows)


@login_required
def sample(request, kind):
    kind = kinds().get(kind)
    if kind is None:
        raise Http404
    fields = [f for f in kind.fields if f.sample]
    return csv_response(f"sample-{kind.key}", [f.label for f in fields], [[f.sample for f in fields]])
