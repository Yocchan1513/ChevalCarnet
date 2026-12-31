r"""ロゴとファビコン一式を作る。

使い方(リポジトリの直下で。cairosvg が libcairo を使うので Docker で動かす):

    docker run --rm -e UID_GID="$(id -u):$(id -g)" -v "$PWD":/w -w /w python:3.13-slim sh -c \
      "apt-get update -qq && apt-get install -y -qq libcairo2 >/dev/null && pip install -q cairosvg pillow \
       && python tools/make_icons.py && chown -R \$UID_GID core/static/core/brand core/static/core/icons"

1. 元データ(Illustratorの書き出し。リポジトリには入れない)があれば、加工して core/static/core/brand/ に書き出す。
   無いものは飛ばす(brand/ にある加工済みのものを使う)
   - svg/favicon.svg → horse-head.svg: 塗りを currentColor に変え、目の白い図形を「くり抜き」(透明)にする(メニューの「馬」のアイコン)
   - ChevalCarnet/ChevalCarnet-cion.svg → app-image.svg(文字なし)、ChevalCarnet-icon-text.svg → app-logo.svg(文字入り。ログイン画面):
     メタデータ(XMP・来歴)とレイヤーのIDを取り除く
2. brand/app-image.svg から、アイコン一式を作る
   - ブラウザのタブ用: brand/favicon.svg・icons/favicon.ico(16・32・48px)。小さいので、馬の頭に寄せて切り出す(背景は手帳の紺)
   - ホーム画面用: icons/apple-touch-icon.png(180px)、icons/icon-192.png・icon-512.png(PWA)。白の背景に手帳の全体
"""
import io
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "svg"
LOGO_SRC = ROOT / "ChevalCarnet"
BRAND = ROOT / "core" / "static" / "core" / "brand"
ICONS = ROOT / "core" / "static" / "core" / "icons"

NAVY = "#12274a"               # 手帳の色
HEAD_BOX = "87 92 260 260"      # app-image.svg の中の、馬の頭のまわり(手帳の輪は入らない)
PATH = re.compile(r'<path class="(cls-\d+)" d="([^"]+)"\s*/>')


def strip_illustrator(svg):
    """XML宣言・メタデータ・レイヤーのID(日本語名)を除き、空白を詰める"""
    svg = re.sub(r"<\?xml[^>]*\?>\s*", "", svg)
    svg = re.sub(r"<metadata>.*?</metadata>", "", svg, flags=re.S)
    svg = re.sub(r'\s(?:id|data-name)="[^"]*"', "", svg)
    return re.sub(r">\s+<", "><", svg).strip() + "\n"


def make_horse_head(src):
    """馬の頭: 塗りは currentColor。目は、白い図形(cls-3)と瞳を頭の輪郭と1つのパスにまとめ、evenodd でくり抜く"""
    view_box = re.search(r'viewBox="([^"]+)"', src).group(1)
    paths = PATH.findall(src)
    eye = next(i for i, (cls, _) in enumerate(paths) if cls == "cls-3")
    pupil = eye + 1                                         # 瞳は白目の直後のパス
    head = max(range(len(paths)), key=lambda i: len(paths[i][1]))   # いちばん長いパスが頭の輪郭
    combined = " ".join(paths[i][1] for i in (head, eye, pupil))
    others = [d for i, (_, d) in enumerate(paths) if i not in (head, eye, pupil)]
    body = f'<path fill-rule="evenodd" d="{combined}"/>' + "".join(f'<path d="{d}"/>' for d in others)
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view_box}" fill="currentColor">{body}</svg>\n'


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
    """くり抜きの確認: 白目の位置(瞳の左側)が透明で、瞳と頭は塗られている"""
    img = png(head_svg.replace('fill="currentColor"', 'fill="#000"'), 512)
    s = 512 / 125.97
    alpha = lambda x, y: img.getpixel((round(x * s), round(y * s)))[3]
    assert alpha(90.0, 42.3) == 0, "目がくり抜かれていません"
    assert alpha(94.2, 41.2) > 200, "瞳が消えています"
    assert alpha(70.0, 40.0) > 200, "頭が塗られていません"


def main():
    BRAND.mkdir(parents=True, exist_ok=True)
    sources = [(SRC / "favicon.svg", "horse-head.svg", make_horse_head),
               (LOGO_SRC / "ChevalCarnet-cion.svg", "app-image.svg", strip_illustrator),
               (LOGO_SRC / "ChevalCarnet-icon-text.svg", "app-logo.svg", strip_illustrator)]
    for src, name, convert in sources:
        if src.exists():
            (BRAND / name).write_text(convert(src.read_text(encoding="utf-8")), encoding="utf-8")
            print(f"{src.relative_to(ROOT)} から brand/{name} を作りました")
        else:
            print(f"{src.relative_to(ROOT)} が無いので、brand/{name} は今のものを使います")

    check_eye_is_transparent((BRAND / "horse-head.svg").read_text(encoding="utf-8"))
    logo = (BRAND / "app-image.svg").read_text(encoding="utf-8")
    tab, app = favicon_svg(logo), app_icon_svg(logo)
    (BRAND / "favicon.svg").write_text(tab, encoding="utf-8")
    png(tab, 256).save(ICONS / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    png(app_icon_svg(logo, rounded=False), 180).save(ICONS / "apple-touch-icon.png", optimize=True)
    for size in (192, 512):
        png(app, size).save(ICONS / f"icon-{size}.png", optimize=True)
    print("ファビコン一式を作りました:", ", ".join(p.name for p in sorted(ICONS.iterdir())))


if __name__ == "__main__":
    sys.exit(main())
