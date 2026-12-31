"""CSV と、表計算から貼り付けた表を読む。値の読み方(日付・数)もここにまとめる。"""
import csv
import io
import re
import unicodedata
from datetime import date

from core.csvutil import FORMULA_START

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 5000
MAX_COLUMNS = 100
_DASHES = str.maketrans({c: "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63"})


class TableError(ValueError):
    """画面にそのまま出す、読めない理由"""


def plain(text):
    """名前や見出しを比べるための形(全角・半角、大文字・小文字、ダッシュの種類、空白をそろえる)"""
    return "".join(unicodedata.normalize("NFKC", str(text)).casefold().translate(_DASHES).split())


def decode(data):
    if data.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0")):
        raise TableError("Excel のファイル(.xlsx・.xls)はそのままでは読めません。「CSV で保存」するか、表をコピーして貼り付けてください。")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ["utf-16"]
    else:
        encodings = ["utf-8-sig", "cp932"]          # Excel の「CSV(コンマ区切り)」は Shift_JIS(CP932)
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise TableError("文字コードが分かりません。UTF-8 か Shift_JIS の CSV にしてください。")


def _cell(value):
    value = value.strip()
    # アプリの CSV は、数式に見える文字の先頭に ' を付けて書き出している(core.csvutil.safe_cell)
    return value[1:] if value[:1] == "'" and value[1:2] in FORMULA_START and value[1:] else value


def read_table(text):
    """戻り値: (見出し, 行)。行は {"n": 表計算で見た時の行番号, "cells": [文字, …]}。空の行は飛ばす"""
    if len(text.encode("utf-8", "replace")) > MAX_BYTES * 2:
        raise TableError("大きすぎます(2MBまで)。年ごとなどに分けてください。")
    first = next((line for line in text.splitlines() if line.strip()), "")
    if not first:
        raise TableError("中身がありません。")
    header, rows = None, []
    try:
        for n, record in enumerate(csv.reader(io.StringIO(text, newline=""), delimiter="\t" if "\t" in first else ","), start=1):
            cells = [_cell(c) for c in record]
            if not any(cells):
                continue
            if header is None:
                while cells and not cells[-1]:
                    cells.pop()
                header = cells
                continue
            if any(cells[len(header):]):
                raise TableError(f"{n}行目の列が、見出しの行より多くあります。1行目が見出しになっているか確かめてください。")
            rows.append({"n": n, "cells": (cells + [""] * len(header))[:len(header)]})
            if len(rows) > MAX_ROWS:
                raise TableError(f"行が多すぎます({MAX_ROWS:,}行まで)。年ごとなどに分けてください。")
    except csv.Error as e:
        raise TableError("CSV として読めませんでした。") from e
    if len(header) > MAX_COLUMNS:
        raise TableError(f"列が多すぎます({MAX_COLUMNS}列まで)。")
    if not rows:
        raise TableError("見出しの行だけで、データの行がありません。1行目は見出しにしてください。")
    return header, rows


def to_date(text):
    """2026/9/1・2026-09-01・2026年9月1日。年の無い日付は読まない(推測しない)"""
    m = re.fullmatch(r"(\d{4})[/\-.年](\d{1,2})[/\-.月](\d{1,2})日?(?:\s+0?0:00(?::00)?)?", unicodedata.normalize("NFKC", text).strip())
    if not m:
        raise ValueError("日付を読めません(例: 2026/9/1。年も要ります)")
    try:
        return date(*map(int, m.groups()))
    except ValueError:
        raise ValueError("ありえない日付です") from None


def to_int(text, units=""):
    """12,345・１２・「1口」(units に「口」)。小数・マイナスは読まない"""
    value = re.sub(rf"[{re.escape(units)}]$", "", unicodedata.normalize("NFKC", text).strip()) if units else unicodedata.normalize("NFKC", text).strip()
    value = value.strip()
    if not re.fullmatch(r"\d+|\d{1,3}(?:,\d{3})+", value):
        raise ValueError("数字を読めません")
    return int(value.replace(",", ""))


def to_month(text):
    """2026/9・2026-09・2026年9月(分)。その月の日付(2026/9/1)でもよい"""
    value = unicodedata.normalize("NFKC", text).strip()
    m = re.fullmatch(r"(\d{4})[/\-.年](\d{1,2})(?:月(?:分|度)?)?", value)
    if m is None:
        try:
            day = to_date(value)
        except ValueError:
            raise ValueError("月を読めません(例: 2026/9。年も要ります)") from None
        return f"{day:%Y-%m}"
    if not 1 <= int(m.group(2)) <= 12:
        raise ValueError("ありえない月です")
    return f"{m.group(1)}-{int(m.group(2)):02d}"


def to_yen(text):
    """12,345・¥12,345・12,345円。マイナスは -・▲・△・(500)。小数は読まない"""
    value = "".join(unicodedata.normalize("NFKC", text).translate(_DASHES).split())
    minus = False
    if m := re.fullmatch(r"\((.+)\)", value):
        minus, value = True, m.group(1)
    m = re.fullmatch(r"([-▲△]?)[¥\\]?([-▲△]?)(\d+|\d{1,3}(?:,\d{3})+)円?", value)
    if m is None or (minus and (m.group(1) or m.group(2))) or (m.group(1) and m.group(2)):
        raise ValueError("金額を読めません(例: 12,345。1円より細かい数は入れられません)")
    amount = int(m.group(3).replace(",", ""))
    if amount > 1_000_000_000:
        raise ValueError("金額が大きすぎます")
    return -amount if minus or m.group(1) or m.group(2) else amount
