r"""ロゴとファビコン一式を作る。

使い方(リポジトリの直下で。cairosvg が libcairo を使うので Docker で動かす):

    docker run --rm -e UID_GID="$(id -u):$(id -g)" -v "$PWD":/w -w /w python:3.13-slim sh -c \
      "apt-get update -qq && apt-get install -y -qq libcairo2 >/dev/null && pip install -q cairosvg pillow \
       && python tools/make_icons.py && chown -R \$UID_GID core/static/core/brand core/static/core/icons"

1. 元データ(Illustratorの書き出し。リポジトリには入れない)があれば、加工して core/static/core/brand/ に書き出す。
   無いものは飛ばす(brand/ にある加工済みのものを使う)
   - ChevalCarnet/new/ の new-ChevalCarnet-cion.svg.svg → app-image.svg(文字なし)、new-ChevalCarnet-icon-text.svg.svg → app-logo.svg(文字入り。ログイン画面):
     メタデータ(XMP・来歴)とレイヤーのIDを取り除く
2. brand/app-image.svg から、アイコン一式を作る
   - メニューの「馬」: brand/horse-head.svg。馬の頭だけを currentColor の1色にし、目と鼻の穴を「くり抜き」(透明)にする
   - ブラウザのタブ用: brand/favicon.svg・icons/favicon.ico(16・32・48px)。小さいので、馬の頭に寄せて切り出す(背景は手帳の紺)
   - ホーム画面用: icons/apple-touch-icon.png(180px)、icons/icon-192.png・icon-512.png(PWA)。白の背景に手帳の全体
"""
import io
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGO_SRC = ROOT / "ChevalCarnet" / "new"
BRAND = ROOT / "core" / "static" / "core" / "brand"
ICONS = ROOT / "core" / "static" / "core" / "icons"

NAVY = "#12274a"               # 手帳の色
HEAD_BOX = "90 78 284 284"      # app-image.svg の中の、馬の頭のまわり(手帳の輪は入らない)
PATH = re.compile(r'<path class="[^"]+" d="([^"]+)"\s*/>')
EYE, NOSTRIL = (231.03, 202.04, 11.36), (312.28, 287.76, 5.73, 9.33, -14.6)   # 目(中心と半径)、鼻の穴(中心・半径2つ・傾き)


def strip_illustrator(svg):
    """XML宣言・メタデータ・レイヤーのID(日本語名)を除き、空白を詰める"""
    svg = re.sub(r"<\?xml[^>]*\?>\s*", "", svg)
    svg = re.sub(r"<metadata>.*?</metadata>", "", svg, flags=re.S)
    svg = re.sub(r'\s(?:id|data-name)="[^"]*"', "", svg)
    return re.sub(r">\s+<", "><", svg).strip() + "\n"


def make_horse_head(logo):
    """メニュー用の馬の頭(1色)。いちばん長いパスが頭の輪郭、次がたてがみ。目と鼻の穴は、輪郭と1つのパスにまとめて evenodd でくり抜く"""
    head, mane = sorted(PATH.findall(logo), key=len, reverse=True)[:2]
    (ex, ey, er), (nx, ny, rx, ry, tilt) = EYE, NOSTRIL
    er += 3                                                # 小さく出すので、目は少し大きめに抜く
    eye = f"M{ex - er:.2f},{ey}a{er:.2f},{er:.2f},0,1,0,{2 * er:.2f},0a{er:.2f},{er:.2f},0,1,0,{-2 * er:.2f},0Z"
    dx, dy = -ry * math.sin(math.radians(tilt)), ry * math.cos(math.radians(tilt))
    nostril = f"M{nx - dx:.2f},{ny - dy:.2f}A{rx},{ry},{tilt},1,0,{nx + dx:.2f},{ny + dy:.2f}A{rx},{ry},{tilt},1,0,{nx - dx:.2f},{ny - dy:.2f}Z"
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{HEAD_BOX}" fill="currentColor">'
            f'<path fill-rule="evenodd" d="{head}Z{eye}{nostril}"/><path d="{mane}"/></svg>\n')


def _inner(svg):
    return re.search(r"<svg[^>]*>(.*)</svg>", svg, re.S).group(1)


def favicon_svg(logo):
    """タブ用: 紺の角丸に、馬の頭"""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128"><defs><clipPath id="r"><rect width="128" height="128" rx="28"/></clipPath></defs>'
            f'<g clip-path="url(#r)"><rect width="128" height="128" fill="{NAVY}"/>'
            f'<svg width="128" height="128" viewBox="{HEAD_BOX}">{_inner(logo)}</svg></g></svg>\n')


def app_icon_svg(logo, rounded=True):
    """ホーム画面用: 白の背景に手帳の全体(apple-touch-icon は角を丸めない。iOSが自分で丸める)"""
    view_box = re.search(r'viewBox="([^"]+)"', logo).group(1)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128"><rect width="128" height="128" rx="{28 if rounded else 0}" fill="#fff"/>'
            f'<svg x="14" y="14" width="100" height="100" viewBox="{view_box}">{_inner(logo)}</svg></svg>\n')


def png(svg, size):
    import cairosvg
    from PIL import Image
    return Image.open(io.BytesIO(cairosvg.svg2png(bytestring=svg.encode(), output_width=size, output_height=size))).convert("RGBA")


def check_eye_is_transparent(head_svg):
    """くり抜きの確認: 目と鼻の穴が透明で、ほおは塗られている"""
    img = png(head_svg.replace('fill="currentColor"', 'fill="#000"'), 568)
    left, top, size, _ = map(float, HEAD_BOX.split())
    alpha = lambda x, y: img.getpixel((round((x - left) * 568 / size), round((y - top) * 568 / size)))[3]
    assert alpha(*EYE[:2]) == 0, "目がくり抜かれていません"
    assert alpha(*NOSTRIL[:2]) == 0, "鼻の穴がくり抜かれていません"
    assert alpha(200, 230) > 200, "頭が塗られていません"


def main():
    BRAND.mkdir(parents=True, exist_ok=True)
    sources = [(LOGO_SRC / "new-ChevalCarnet-cion.svg.svg", "app-image.svg", strip_illustrator),
               (LOGO_SRC / "new-ChevalCarnet-icon-text.svg.svg", "app-logo.svg", strip_illustrator)]
    for src, name, convert in sources:
        if src.exists():
            (BRAND / name).write_text(convert(src.read_text(encoding="utf-8")), encoding="utf-8")
            print(f"{src.relative_to(ROOT)} から brand/{name} を作りました")
        else:
            print(f"{src.relative_to(ROOT)} が無いので、brand/{name} は今のものを使います")

    logo = (BRAND / "app-image.svg").read_text(encoding="utf-8")
    head = make_horse_head(logo)
    check_eye_is_transparent(head)
    (BRAND / "horse-head.svg").write_text(head, encoding="utf-8")
    tab, app = favicon_svg(logo), app_icon_svg(logo)
    (BRAND / "favicon.svg").write_text(tab, encoding="utf-8")
    png(tab, 256).save(ICONS / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    png(app_icon_svg(logo, rounded=False), 180).save(ICONS / "apple-touch-icon.png", optimize=True)
    for size in (192, 512):
        png(app, size).save(ICONS / f"icon-{size}.png", optimize=True)
    print("ファビコン一式を作りました:", ", ".join(p.name for p in sorted(ICONS.iterdir())))


if __name__ == "__main__":
    sys.exit(main())
