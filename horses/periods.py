"""「2027年1月ごろ」「2月下旬」のような、1日に決まらない時期の読み方。期間の終わりの日を並びと通知に使う。"""
import calendar
import re
import unicodedata
from datetime import date

_PERIOD = re.compile(r"(?:(\d{4})年)?(\d{1,2})月(上旬|初旬|初め|中旬|半ば|下旬|末|中)?(?:ごろ|頃)?")
_LAST_DAY = {"上旬": 10, "初旬": 10, "初め": 10, "中旬": 20, "半ば": 20}      # ほか(下旬・末・月だけ)は月の終わり


def parse_period(text, base):
    """(年を付けた書き方, 期間の終わりの日)。読めなければ None。年が無ければ、base(近況の日付か今日)から見て次に来る年にする"""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or ""))
    m = _PERIOD.fullmatch(text)
    if not m or not 1 <= int(m[2]) <= 12:
        return None
    month = int(m[2])

    def end(year):
        return date(year, month, _LAST_DAY.get(m[3]) or calendar.monthrange(year, month)[1])

    if m[1]:
        return (text, end(int(m[1]))) if int(m[1]) >= 2000 else None
    last = end(base.year)
    if last < base:
        last = end(base.year + 1)
    return f"{last.year}年{text}", last
