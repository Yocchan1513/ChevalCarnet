"""CSV からのまとめて登録の共通部分: 列を合わせる → 1行ずつ確かめる → 登録する → 取り消す。

種類ごとの違い(項目・必須・もうあるかの判定・作り方)は Kind を継いだクラスに書く(horse.py)。
守ること: もうあるものは上書きしない。似た名前では結び付けない。登録は全部か無しか。取り消しは、あとから手を入れたものがあれば行わない。
"""
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta

from django.apps import apps
from django.core import serializers
from django.db import transaction
from django.utils import timezone

from ..models import ImportBatch, ImportColumns
from .table import plain

UNUSED = "-"                # 使わない列。値の選び直しでは「空にする」
REASON_HEADER = "直す理由"      # 直してほしい行の CSV に足す列。もう一度入れた時は使わない
KEEP = timedelta(days=1)    # 確かめる途中のものと、登録したあとの元の行を残す時間


class ImportFailed(Exception):
    """画面にそのまま出す、登録・取り消しできない理由"""


@dataclass
class Field:
    key: str
    label: str
    read: object = None             # 文字 → 値。読めなければ ValueError。None なら文字のまま
    names: tuple = ()               # 見出しの、ほかの言い方
    required: bool = False
    choices: object = None          # 選ぶ項目なら、(ctx, row) から [(値, 見せる名前)] を返す関数。row が None ならすべて
    match: object = None            # (ctx, 文字, row) → 値。None なら分からない(画面で選んでもらう)
    scope: object = None            # (ctx, row) → 文字。同じ文字でも分けて選んでもらう時の区切り(馬の名前ならクラブ)
    longest: int = 0                # 文字の長さの上限(0 なら見ない)
    sample: str = ""


@dataclass
class Row:
    n: int
    raw: dict
    cells: list
    values: dict = field(default_factory=dict)
    errors: list = field(default_factory=list)
    exists: str = ""                # もうある、とみなした理由
    title: str = ""

    @property
    def state(self):
        return "fix" if self.errors else "exists" if self.exists else "new"


class Kind:
    key = label = ""
    fields = ()
    ignored = ()                    # アプリの書き出しに付くが、読まない列
    volatile = ()                   # 取り消しの時、変わっていても「手を入れた」とみなさない項目
    counted = ""                    # 件数に数えるモデル(空なら作ったものすべて)
    title_keys = ("name", "horse", "date")      # 直してほしい行などの一覧に出す列
    # 選べること: (名前, 見せる文, 説明)。check_option は確かめる画面で選んで確かめ直し、run_option は登録のボタンの横に出す。初めはどちらも外しておく
    check_option = run_option = None

    def start(self, batch):
        """行を確かめる前に1回だけ読むもの(クラブ・今ある馬など)"""
        return {}

    def check(self, row, ctx):
        """row.values から、足りないもの・もうあるものを row に書く"""

    def finish(self, rows, ctx):
        """全部の行を確かめたあとに、行どうしを見比べる(請求書の月ごと、など)"""

    def summary(self, checked):
        """確かめる画面に出すまとめの表: {"title", "note", "headers", "rows"}。無ければ None"""

    def count(self, created):
        return sum(1 for label, *_ in created if self.counted in ("", label))

    def save(self, rows, ctx, options):
        """登録する行を保存して、作ったものを返す"""
        return [self.create(row, ctx) for row in rows]

    def describe(self, obj):
        """知らせに出す、作ったものの名前"""
        return str(obj)

    def create(self, row, ctx):
        """1行ぶんを保存して、作ったものを返す"""
        raise NotImplementedError

    def field(self, key):
        return next(f for f in self.fields if f.key == key)

    @property
    def needs_club(self):
        return any(f.key == "club" for f in self.fields)


# --- 列を合わせる ---
def _header(text):
    return plain(re.sub(r"[(（][^)）]*[)）]\s*$", "", text)).strip("*※:")


def _signature(headers):
    return hashlib.sha256(json.dumps([plain(h) for h in headers], ensure_ascii=False).encode()).hexdigest()


def guess_columns(kind, headers):
    """戻り値: 列ごとの項目の key。使わない列は UNUSED、分からない列は空"""
    saved = ImportColumns.objects.filter(kind=kind.key, signature=_signature(headers)).first()
    keys = {f.key for f in kind.fields} | {UNUSED}
    if saved and len(saved.mapping) == len(headers) and set(saved.mapping) <= keys:
        return saved.mapping
    known = {}
    for f in kind.fields:
        for name in (f.label, *f.names):
            known.setdefault(_header(name), f.key)
    known |= {plain(name): UNUSED for name in (*kind.ignored, REASON_HEADER)}
    out = []
    for h in headers:
        key = known.get(plain(h)) or known.get(_header(h), "")
        out.append("" if key in out and key != UNUSED else key)      # 同じ項目の列が2つあれば、2つめは選んでもらう
    return out


def column_errors(kind, mapping, default_club):
    used = [m for m in mapping if m and m != UNUSED]
    label = {f.key: f.label for f in kind.fields}
    errors = [f"「{label[key]}」の列が2つ以上選ばれています。" for key, count in Counter(used).items() if count > 1]
    for f in kind.fields:
        if f.required and f.key not in used and not (f.key == "club" and default_club):
            errors.append(f"「{f.label}」の列を選んでください。" + ("列が無ければ、クラブを1つ選んでください。" if f.key == "club" else ""))
    return errors


def remember_columns(kind, headers, mapping):
    ImportColumns.objects.update_or_create(kind=kind.key, signature=_signature(headers), defaults={"mapping": mapping})


# --- 確かめる ---
@dataclass
class Checked:
    rows: list
    unknown: list                   # 選んでもらう値: {"field", "raw", "count", "options", "chosen", "required"}
    ctx: dict

    def of(self, state):
        return [r for r in self.rows if r.state == state]

    @property
    def digest(self):
        """画面で見た内容と、登録する時の内容が同じかを比べるためのもの"""
        return hashlib.sha256(json.dumps([[r.n, r.state, r.values] for r in self.rows], default=str, ensure_ascii=False).encode()).hexdigest()


def check(batch, kind):
    chosen, unknown, rows = batch.choices or {}, {}, []
    ctx = {**kind.start(batch), "options": chosen.get("options", {}), "ask_option": False}
    for item in batch.rows:
        raw = {key: item["cells"][i] for i, key in enumerate(batch.mapping) if key and key != UNUSED}
        row = Row(item["n"], raw, item["cells"])
        for f in kind.fields:
            text = raw.get(f.key, "")
            if not text:
                if f.key == "club" and batch.default_club_id:
                    row.values["club"] = batch.default_club_id
                elif f.required:
                    row.errors.append(f"{f.label}がありません")
                continue
            if f.choices:
                value = f.match(ctx, text, row)
                if value is None:
                    scope = f.scope(ctx, row) if f.scope else ""
                    pick = f"{scope}/{text}" if scope else text              # 選んだ値を覚える時の名前
                    slot = unknown.setdefault((f.key, pick), {"field": f, "raw": text, "scope": scope, "pick": pick, "count": 0,
                                                              "options": f.choices(ctx, row), "required": f.required,
                                                              "chosen": chosen.get(f.key, {}).get(pick, "")})
                    slot["count"] += 1
                    value = next((v for v, _ in slot["options"] if str(v) == slot["chosen"]), None)
                    if value is None and not (slot["chosen"] == UNUSED and not f.required):
                        row.errors.append(f"{f.label}「{text}」が分かりません")
                        continue
                if value is not None:
                    row.values[f.key] = value
                continue
            try:
                if f.longest and len(text) > f.longest:
                    raise ValueError(f"長すぎます({f.longest}文字まで)")
                row.values[f.key] = f.read(text) if f.read else text
            except ValueError as e:
                row.errors.append(f"{f.label}「{text[:40]}」: {e}")
        if not row.errors:
            kind.check(row, ctx)
        row.title = " ".join(filter(None, (raw.get(key) for key in kind.title_keys)))
        rows.append(row)
    kind.finish(rows, ctx)
    return Checked(rows, [{**u, "name": f"value-{i}"} for i, u in enumerate(unknown.values())], ctx)


# --- 登録する・取り消す ---
def _fingerprint(obj, volatile):
    fields = json.loads(serializers.serialize("json", [obj]))[0]["fields"]
    for name in volatile:
        fields.pop(name, None)
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def run(batch, kind, digest, run_option=False):
    """確かめた内容のとおりに登録する。run_option: 登録のボタンの横で選んだこと(kind.run_option)。戻り値: 登録した件数"""
    from core.backup import backup_db
    if not check(batch, kind).of("new"):
        raise ImportFailed("登録する行がありません。")
    backup_db(before_import=True)
    with transaction.atomic():
        # 続けて2回押された時に、2回入れない
        if not ImportBatch.objects.filter(pk=batch.pk, state=ImportBatch.DRAFT).update(state=ImportBatch.DONE, done_at=timezone.now()):
            raise ImportFailed("この CSV は、もう登録したか取り消したものです。")
        checked = check(batch, kind)
        if checked.digest != digest:
            raise ImportFailed("確かめたあとに、アプリの中身が変わりました。もう一度見てから登録してください。")
        made = kind.save(checked.of("new"), checked.ctx, bool(kind.run_option and run_option))
        batch.refresh_from_db()
        batch.created = []
        for obj in made:
            obj.refresh_from_db()
            batch.created.append([obj._meta.label_lower, obj.pk, _fingerprint(obj, kind.volatile)])
        batch.exists_count = len(checked.of("exists"))
        fix = checked.of("fix")
        batch.fix_count = len(fix)
        batch.rows = [{"n": r.n, "cells": r.cells, "why": "、".join(r.errors)} for r in fix]      # 元の行は、直してほしい分だけ残す(1日)
        batch.save()
    return kind.count(batch.created)


def undo(batch, kind):
    """その回に入れたものだけを消す。あとから手を入れたもの・記録が付いたものがあれば、何も消さない。戻り値: 消した件数"""
    with transaction.atomic():
        if not ImportBatch.objects.filter(pk=batch.pk, state=ImportBatch.DONE).update(state=ImportBatch.UNDONE, undone_at=timezone.now(), rows=[]):
            raise ImportFailed("取り消せる登録ではありません。")
        groups, problems = {}, []
        for label, pk, mark in batch.created:
            groups.setdefault(label, {})[pk] = mark
        found = []
        for label, marks in groups.items():
            model = apps.get_model(label)
            objects = list(model._base_manager.filter(pk__in=marks))         # もう自分で消したものは、そのままでよい
            problems += [f"{kind.describe(o)}(あとから直した)" for o in objects if _fingerprint(o, kind.volatile) != marks[o.pk]]
            for rel in model._meta.related_objects:
                mine = groups.get(rel.related_model._meta.label_lower, {})
                linked = rel.related_model._base_manager.filter(**{f"{rel.field.name}__in": objects}).exclude(pk__in=mine)
                busy = set(linked.values_list(rel.field.attname, flat=True))
                problems += [f"{kind.describe(o)}(ほかの記録が付いている)" for o in objects if o.pk in busy]
            found += objects
        if problems:
            names = list(dict.fromkeys(problems))
            more = f" ほか{len(names) - 10}件" if len(names) > 10 else ""
            raise ImportFailed("あとから手を入れたものがあるので、取り消しませんでした。1件ずつ消すか直してください: " + "、".join(names[:10]) + more)
        for obj in reversed(found):
            obj.delete()
    return kind.count([[obj._meta.label_lower] for obj in found])


def purge(now=None):
    """確かめる途中で放っておいたものと、登録したあとに残した行を、1日で消す"""
    limit = (now or timezone.now()) - KEEP
    ImportBatch.objects.filter(state=ImportBatch.DRAFT, created_at__lt=limit).delete()
    ImportBatch.objects.filter(state=ImportBatch.DONE, done_at__lt=limit).exclude(rows=[]).update(rows=[])
