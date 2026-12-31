import calendar
from datetime import date

from core.formats import format_month


def add_months(month, n):
    """'2026-09' に n か月足す(マイナス可)。"""
    y, m = int(month[:4]), int(month[5:7])
    idx = y * 12 + (m - 1) + n
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def month_of(d):
    return f"{d.year:04d}-{d.month:02d}"


def date_in_month(month, day):
    """その月の day 日。月末を超える場合は月末に丸める。"""
    y, m = int(month[:4]), int(month[5:7])
    return date(y, m, min(day, calendar.monthrange(y, m)[1]))


def month_label(month):
    return format_month(month)
