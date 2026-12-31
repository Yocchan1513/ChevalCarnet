"""アイコン。{% icon "house" %} で、core/static/core/lucide/ の線画SVG(Lucide)をインラインで出す。

インラインにするのは、線の色を currentColor(周りの文字色)にそろえるため。アイコンは装飾なので aria-hidden を付ける。
FILLED の名前は、自作の塗りのアイコン(core/static/core/brand/)を出す。
"""
import re
from functools import lru_cache
from pathlib import Path

from django import template
from django.utils.safestring import mark_safe

register = template.Library()

STATIC = Path(__file__).resolve().parent.parent / "static" / "core"
ICON_DIR = STATIC / "lucide"
NAME = re.compile(r"^[a-z0-9-]+$")
# 自作の塗りのアイコン(名前 → brand/ のファイル)。tools/make_icons.py が作る
FILLED = {"horse": "horse-head.svg"}


@lru_cache(maxsize=None)
def _filled_svg(name):
    """(viewBox, 中身)。塗りは呼び出し側で currentColor にする"""
    text = (STATIC / "brand" / FILLED[name]).read_text(encoding="utf-8")
    view_box = re.search(r'viewBox="([^"]+)"', text).group(1)
    return view_box, re.search(r"<svg[^>]*>(.*)</svg>", text, re.S).group(1).strip()


@lru_cache(maxsize=None)
def _svg_body(name):
    """<svg> の中身(path など)だけを1行にして返す"""
    if not NAME.match(name):
        raise ValueError(f"アイコン名が不正です: {name}")
    text = (ICON_DIR / f"{name}.svg").read_text(encoding="utf-8")
    inner = re.search(r"<svg[^>]*>(.*)</svg>", text, re.S).group(1)
    return " ".join(inner.split())


@register.simple_tag
def icon(name, extra=""):
    """extra: 追加のクラス(例: "end" は文字の後ろに置くアイコン、"warn" は注意色)"""
    cls = f"icon icon-{name}" + (f" {extra}" if extra else "")
    if name in FILLED:
        view_box, body = _filled_svg(name)
        return mark_safe(f'<svg class="{cls} filled" xmlns="http://www.w3.org/2000/svg" viewBox="{view_box}" '
                         f'fill="currentColor" aria-hidden="true" focusable="false">{body}</svg>')
    return mark_safe(
        f'<svg class="{cls}" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">{_svg_body(name)}</svg>'
    )
