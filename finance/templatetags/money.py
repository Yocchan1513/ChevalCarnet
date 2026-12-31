from django import template

from core.formats import format_month, format_yen

register = template.Library()
register.filter("yen", format_yen)
register.filter("month", format_month)


@register.filter
def pct(value):
    return "-" if value is None else f"{value:.1f}%"


@register.simple_tag
def paperless_on():
    """Paperless の設定があるか(無ければ、収支のメニューに出さない)"""
    from finance import paperless
    return paperless.configured()
