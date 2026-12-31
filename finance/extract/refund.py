"""出資金の返金の通知(募集の取り下げ・ファンドの解散など)から、馬・振り込まれる額・振込日を読む。

請求書と同じく、読んだものは「候補」。馬・金額・日付は、必ず画面で自分が確かめてから予定に入れる。
見本は1通だけなので、決まった様式ではなく言葉で探し、足りない時は「要確認」にして手で入れてもらう。
"""
import logging
import re
from datetime import date
from pathlib import Path

from .numbers import norm_name, normalize, to_int

logger = logging.getLogger(__name__)

_DATE = re.compile(r"(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日")
_PAY = re.compile(r"振り?込|返金|返還|入金|送金")
_REASON = re.compile(r"取り?下げ|解散|募集中止|返金|返還")
_AMOUNT = r"[^\d円]*([\d,.]+)円"


def _date(year, month, day):
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def _dates(compact):
    """(発行日, 振込日)。年の無い振込日は、発行日から見て次に来る年にする。発行日を読めなければ、振込日も決めない"""
    found = list(_DATE.finditer(compact))
    head = next((m for m in found if m.group(1)), None)
    issued = _date(*head.groups()) if head else None
    for m in found:
        sentence = compact[m.end():m.end() + 60].split("。")[0]
        if m is head or not _PAY.search(sentence):
            continue
        if m.group(1):
            return issued, _date(*m.groups())
        if issued:
            return issued, _date(issued.year + (int(m.group(2)) < issued.month), m.group(2), m.group(3))
    return issued, None


def parse(text):
    """文字から項目を読む。戻り値: {name, amount, issue_date, paid_on, reason, checks, ok}"""
    lines = [re.sub(r"\s+", "", normalize(line)) for line in text.splitlines()]
    compact = "".join(lines)
    issued, paid = _dates(compact)

    def amount(label):
        return next((to_int(m.group(1)) for line in lines if (m := re.search(label + _AMOUNT, line))), None)

    total, invested = amount("合計"), amount("(?:出資金|返金額|返還金)")
    names = [m.group(1) for line in lines if (m := re.match(r"(.{2,30}?)出資口数", line))]
    told = re.search(r"この(?:度|たび)は、?(.{2,30}?)[がの](?:取り?下げ|解散|募集)", compact)
    same_name = not (names and told) or norm_name(names[0]) == norm_name(told.group(1))
    if not names and told:
        names = [told.group(1)]
    voucher = next((to_int(m.group(1)) if m.group(1) else 0 for line in lines
                    if (m := re.match(r"(?:金券|ポイント)(?:使用|利用)額?[^\d円]*([\d,.]*)円", line))), None)
    no_voucher = voucher == 0 or (voucher is None and not re.search("金券|ポイント", compact))
    reason = _REASON.search(compact)
    checks = [
        ("返金の通知の言葉がある", bool(reason), ""),
        ("馬の名前を1頭だけ読めた", len(names) == 1, "、".join(names)),
        ("本文と表の馬の名前が同じ", same_name, "" if same_name else f"{told.group(1)}・{names[0]}"),
        ("振込日を読めた", paid is not None, ""),
        ("合計を読めた", total is not None, ""),
        ("内訳と合計が合う", total is not None and total == invested, ""),
        ("金券で払った分が無い", no_voucher, "" if no_voucher else "金券の分は現金で戻りません。振り込まれた額を入れてください"),
    ]
    word = reason.group(0) if reason else ""
    return {"name": names[0] if len(names) == 1 else "", "amount": total if total is not None else invested,
            "issue_date": issued, "paid_on": paid, "reason": "募集取り下げ" if "下げ" in word else word,
            "checks": [{"name": n, "ok": bool(ok), "detail": d} for n, ok, d in checks], "ok": all(c[1] for c in checks)}


def _score(fields):
    return sum(c["ok"] for c in fields["checks"])


def read(path):
    """戻り値: (項目, 読み取った文字)。PDFの文字のデータ → OCR → 向きと影を直してOCR の順で、全部読めたところで止める"""
    from . import reader
    from .flatten import readable

    def pdf_text():
        return reader.pdf_text_pages(path) if Path(path).suffix.lower() == ".pdf" else []

    best = None
    for attempt in (pdf_text, lambda: reader.ocr_pages(path),
                    lambda: reader.ocr_pages(path, [readable(image) for image in list(reader.images(path))[:2]])):
        try:
            text = "\n".join(attempt())
        except Exception:                                # 1つの方法が失敗しても、次の方法を試す
            logger.exception("refund notice: reading failed")
            continue
        fields = parse(text)
        if best is None or _score(fields) > _score(best[0]):
            best = fields, text
        if fields["ok"]:
            break
    return best or (parse(""), "")
