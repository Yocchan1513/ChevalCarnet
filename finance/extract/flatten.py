"""写真に撮った請求書を、罫線を基準にまっすぐ直して、紙の部分だけを切り出す。

紙の四隅を探す方法は、机の照り返しなどを紙と間違えやすい。ここでは請求書の罫線を使う:
横罫線は同じ高さに、縦罫線は同じ横位置にそろうように、紙全体のゆがみ(遠近・傾き・たわみ)を低い次数の式で求めて戻す。
罫線の少ない請求書では何もしない(None を返す)。
"""
import numpy as np
from PIL import Image, ImageFilter

WIDTH = 2480             # A4 を 300dpi で読んだ時の幅。罫線や文字の大きさの決まりは、この幅を前提にしている
MIN_RUN = 40             # 罫線とみなす、続いた暗い画素の長さ
BIN = 12
MIN_LINES = 5            # 横罫線・縦罫線それぞれ、これより少なければ直さない
MESH = 64


def _runs(mask, min_len):
    """続いた暗い画素の (行, 始まり, 終わり)"""
    padded = np.zeros((mask.shape[0], mask.shape[1] + 2), dtype=np.int8)
    padded[:, 1:-1] = mask
    diff = np.diff(padded, axis=1)
    rows, starts = np.nonzero(diff == 1)
    ends = np.nonzero(diff == -1)[1]
    keep = ends - starts >= min_len
    return rows[keep], starts[keep], ends[keep]


def _trace(mask):
    """少しずつ高さの変わる横線をたどる。1本ごとに、[横位置, 高さ] の並びを返す"""
    rows, starts, ends = _runs(mask, MIN_RUN)
    parent = list(range(len(rows)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first = np.searchsorted(rows, np.arange(mask.shape[0] + 3))
    for i in range(len(rows)):                           # すぐ下の2行で、横に重なる(か、すぐ隣の)ものをつなぐ
        a, b = first[rows[i]], first[min(rows[i] + 3, mask.shape[0])]
        near = np.nonzero((starts[a:b] <= ends[i] + BIN) & (ends[a:b] >= starts[i] - BIN))[0] + a
        for j in near:
            if j != i:
                parent[root(int(j))] = root(i)
    groups = {}
    for i in range(len(rows)):
        groups.setdefault(root(i), []).append(i)
    out = []
    for members in groups.values():
        m = np.array(members)
        if ends[m].max() - starts[m].min() < 5 * MIN_RUN:
            continue
        b0, b1 = starts[m] // BIN, (ends[m] - 1) // BIN
        bins = np.concatenate([np.arange(p, q + 1) for p, q in zip(b0, b1)])
        ys = np.repeat(rows[m], b1 - b0 + 1)
        points = np.array([((b + .5) * BIN, np.median(ys[bins == b])) for b in np.unique(bins)])
        if len(points) < 8:
            continue
        error = np.abs(np.polyval(np.polyfit(points[:, 0] / WIDTH, points[:, 1], 3), points[:, 0] / WIDTH) - points[:, 1])
        if np.median(error) < 2 and (error < 4).sum() >= 8:
            out.append(points[error < 4])
    return out


def _lines(gray):
    """(横線, 縦線)。点はどちらも [x, y]"""
    dark = np.asarray(gray, np.int16) < np.asarray(gray.filter(ImageFilter.BoxBlur(25)), np.int16) - 12
    thick = np.asarray(Image.fromarray(dark.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(3))) > 0
    return _trace(thick), [p[:, ::-1] for p in _trace(thick.T)]


def _terms(along, across):
    """線に沿う方向(along)を含む項だけ。across だけの項は、行の間隔を変えるだけなので決められない"""
    a, b = along, across
    return np.stack([a, a * b, a * a, a * a * b, a * b * b, a ** 3, a * b ** 3, a * a * b * b], -1)


def _fit(lines, horizontal, scale):
    """それぞれの線の上で「位置 + ずれの式」が一定になるように、式の係数を最小二乗で求める。戻り値: (係数, 残りの誤差px)"""
    rows, wants = [], []
    for points in lines:
        x, y = points[:, 0] / scale, points[:, 1] / scale
        m, v = (_terms(x, y), y) if horizontal else (_terms(y, x), x)
        rows.append(m - m.mean(0))
        wants.append(v.mean() - v)
    a, b = np.concatenate(rows), np.concatenate(wants)
    keep = np.ones(len(b), bool)
    for _ in range(4):                                   # 罫線でない線(机の木目・キーボードなど)を外しながら
        coef = np.linalg.solve(a[keep].T @ a[keep] + 1e-4 * np.eye(a.shape[1]), a[keep].T @ b[keep])
        error = np.abs(a @ coef - b)
        keep = error < max(3 * np.median(error), 1e-3)
    return coef, float(np.median(error) * scale)


def _straighten(hlines, vlines, w, h):
    """罫線がそろうように直す式。戻り値: 直した後の位置(px)から元の位置(px)を求める関数。直せない時は None"""
    scale = max(w, h)
    ch, e1 = _fit(hlines, True, scale)
    cv, e2 = _fit(vlines, False, scale)
    # 表の真ん中が動かないように
    mx, my = np.mean([p[:, 0].mean() for p in hlines]) / scale, np.mean([p[:, 1].mean() for p in vlines]) / scale
    ox, oy = _terms(my, mx) @ cv, _terms(mx, my) @ ch

    def source(px, py):
        gx, gy = px / scale, py / scale
        x, y = gx, gy
        for _ in range(12):                              # 逆の計算なので、繰り返して近づける
            x, y = gx - (_terms(y, x) @ cv - ox), gy - (_terms(x, y) @ ch - oy)
        return x * scale, y * scale

    x, y = source(*np.meshgrid(np.linspace(0, w, 9), np.linspace(0, h, 9)))
    if max(e1, e2) > 4 or not (np.isfinite(x).all() and np.isfinite(y).all()) or max(np.abs(x).max(), np.abs(y).max()) > 2 * scale:
        return None
    return source


def _remap(image, size, source, mode=Image.BICUBIC):
    """source(直した後の位置 → image の位置)に従って、size の大きさの画像を作る"""
    w, h = size
    xs, ys = [np.append(np.arange(0, v, MESH), v) for v in (w, h)]
    px, py = source(*np.meshgrid(xs.astype(float), ys.astype(float)))
    mesh = []
    for i in range(len(ys) - 1):
        for j in range(len(xs) - 1):
            corners = [(i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)]
            mesh.append(((int(xs[j]), int(ys[i]), int(xs[j + 1]), int(ys[i + 1])), [float(v) for c in corners for v in (px[c], py[c])]))
    return image.transform(size, Image.MESH, mesh, mode, fillcolor=255 if image.mode == "L" else (255, 255, 255))


def _paper(small, ratio, hlines, w, h):
    """紙の範囲(左, 上, 右, 下)。罫線のある所から外へ、紙の明るさと色が続く所まで"""
    arr = np.asarray(small.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.MinFilter(9)).convert("HSV"), np.int16)     # 文字と罫線を消す
    long = [p for p in hlines if np.ptp(p[:, 0]) > w * .25]
    if len(long) < MIN_LINES:
        return None
    x0, x1 = [int(np.percentile([f(p[:, 0]) for p in long], q) * ratio) for f, q in ((np.min, 10), (np.max, 90))]
    middle = int(np.median([p[:, 1].mean() for p in long]) * ratio)
    span = slice(max(0, middle - 80), middle + 80)
    light, colour = np.median(arr[span, x0:x1, 2]), np.median(arr[span, x0:x1, 1])
    paper = (arr[..., 2] > light * .62) & (arr[..., 1] < colour + 45)

    def grow(ok, start, step):
        end = start
        while 0 <= end + step < len(ok) and ok[end + step]:
            end += step
        return end

    rows = paper[:, x0:x1].mean(1) > .6
    top, bottom = grow(rows, middle, -1), grow(rows, middle, 1)
    cols = paper[top:bottom + 1].mean(0) > .7
    left, right = grow(cols, (x0 + x1) // 2, -1), grow(cols, (x0 + x1) // 2, 1)
    box = [int(v / ratio) for v in (left, top, right + 1, bottom + 1)]
    inset = 6
    box = (max(0, box[0] + inset), max(0, box[1] + inset), min(w, box[2] - inset), min(h, box[3] - inset))
    return box if box[2] - box[0] > w * .3 and box[3] - box[1] > h * .3 else None


def _even_light(gray):
    """影と明るさのムラを消す(まわりの紙の明るさで割る)"""
    size = (max(1, gray.width // 10), max(1, gray.height // 10))
    back = gray.resize(size, Image.BOX).filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(4)).resize(gray.size, Image.BILINEAR)
    value = np.asarray(gray, np.float32) / np.maximum(np.asarray(back, np.float32), 1)
    return Image.fromarray(np.clip(value * 255, 0, 255).astype(np.uint8))


def _sideways(image):
    """文字の向きから、時計回りに何度回せば読めるか(0・90・180・270)。分からなければ 0"""
    import re
    import subprocess
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        png = Path(d) / "o.png"
        image.save(png)
        out = subprocess.run(["tesseract", str(png), "stdout", "--psm", "0", "-l", "osd"], capture_output=True, text=True, timeout=60, check=False).stdout
    turn, sure = re.search(r"Rotate: (\d+)", out), re.search(r"Orientation confidence: ([\d.]+)", out)
    return int(turn.group(1)) if turn and sure and float(sure.group(1)) >= 2 else 0


def readable(image):
    """罫線の少ない書面(返金の通知など)の写真: 向きと、影・明るさのムラだけを直す"""
    gray = image.convert("L")
    turn = _sideways(gray)
    return _even_light(gray.rotate(-turn, expand=True) if turn else gray)


def upright(image):
    """まっすぐに直し、横向き・逆さまの写真は、読める向きに直した画像。直せない時は None"""
    flat = flatten(image)
    turn = _sideways(flat) if flat else 0
    return flatten(image.rotate(-turn, expand=True)) if turn else flat


def flatten(image):
    """まっすぐに直した白黒の画像。罫線が足りず、直せない時は None"""
    image = image.convert("RGB")
    ratio = WIDTH / min(image.size)
    size = (round(image.width * ratio), round(image.height * ratio))
    if max(size) > WIDTH * 2:                            # 細長い画像は、請求書の写真ではない
        return None
    gray = image.convert("L")

    def source(x, y):
        return x / ratio, y / ratio

    page = gray.resize(size, Image.BICUBIC)
    for _ in range(2):                                   # 1回直すと、とぎれていた罫線が見つかるので、もう1回
        hlines, vlines = _lines(page)
        if min(len(hlines), len(vlines)) < MIN_LINES:
            return None
        step = _straighten(hlines, vlines, *size)
        if step is None:
            return None
        source = (lambda before, step: lambda x, y: before(*step(x, y)))(source, step)
        page = _remap(gray, size, source)                # いつも元の写真から作る(何度も変形すると、文字がぼける)
    quarter = (size[0] // 4, size[1] // 4)
    small = _remap(image, quarter, lambda x, y: source(x * 4, y * 4), Image.BILINEAR)
    box = _paper(small, .25, _lines(page)[0], *size)
    if box:
        k = (box[2] - box[0]) / WIDTH
        page = _remap(gray, (WIDTH, round((box[3] - box[1]) / k)), lambda x, y: source(x * k + box[0], y * k + box[1]))
    return _even_light(page)
