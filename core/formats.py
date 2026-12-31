"""画面・通知に出す金額と日付の書き方(アプリ全体でここにそろえる)。CSV は解析用なので数字と ISO の日付のまま。"""
from datetime import date, datetime

from django.utils import timezone


def format_yen(value):
    """¥12,345 / -¥1,200。値が無ければ -"""
    if value is None or value == "":
        return "-"
    value = int(value)
    return f"-¥{-value:,}" if value < 0 else f"¥{value:,}"


def format_date(value):
    """2026/10/15。日付の文字列(2026-10-15)も受ける。値が無ければ -"""
    if not value:
        return "-"
    if isinstance(value, str):
        value = date.fromisoformat(value)
    if isinstance(value, datetime) and timezone.is_aware(value):
        value = timezone.localtime(value)
    return f"{value:%Y/%m/%d}"


def format_month(value):
    """2026-10 → 2026/10。値が無ければ -"""
    return str(value).replace("-", "/") if value else "-"
