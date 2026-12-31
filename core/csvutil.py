"""CSVの書き出しの共通部品。"""
import csv
import re

from django.http import HttpResponse

# Excel などで開いた時に数式として動く先頭の文字(CSV インジェクション)。メモやレース名、メールから来た文字に混ざりうる
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
NUMBER_LIKE = re.compile(r"-[\d.,:]*")   # 「-0.2」「-1,000」のような数は、そのまま数として残す


def safe_cell(value):
    """文字の値が数式に見える時は、先頭に ' を付けて文字として開かせる。数・日付などはそのまま"""
    if isinstance(value, str) and value.startswith(FORMULA_START) and not NUMBER_LIKE.fullmatch(value):
        return "'" + value
    return value


def csv_response(name, header, rows, bom=True):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    if bom:
        response.write("\ufeff")                # Excel で文字化けしないように
    w = csv.writer(response)
    w.writerow(header)
    w.writerows([safe_cell(v) for v in row] for row in rows)
    return response
