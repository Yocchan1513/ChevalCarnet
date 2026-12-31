"""罫線のある帳票(紙のスキャン)を、罫線で升目に分けて、升目ごとにOCRする。

スキャン画像 → 傾きの補正 → 罫線の検出 → 表の升目 → 升目ごとに文字認識(数字の升目は数字だけを認識させる)。
罫線がうまく見つからない時は None を返し、呼び出し側が手入力に回す。
"""
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

OCR_TIMEOUT = 60


def dark_mask(img, block=31, offset=18):
    """局所的な明るさより暗い画素(文字・罫線)。明るさのムラや影に強い。"""
    blur = img.filter(ImageFilter.BoxBlur(block))
    return np.asarray(img, dtype=np.int16) < np.asarray(blur, dtype=np.int16) - offset


def estimate_skew(img, limit=3.0, step=0.1):
    """横罫線が最も揃う角度(度)。"""
    small = img.resize((900, max(1, int(img.height * 900 / img.width))))
    base = Image.fromarray(dark_mask(small, 15, 18).astype(np.uint8) * 255)
    best, best_score = 0.0, -1.0
    for angle in np.arange(-limit, limit + 1e-9, step):
        rows = (np.asarray(base.rotate(float(angle), resample=Image.BILINEAR)) > 0).sum(axis=1)
        score = float(np.var(rows))
        if score > best_score:
            best, best_score = float(angle), score
    return best


def estimate_lean(img, limit=1.5, step=0.05):
    """縦罫線が最も揃うように、横方向へずらす傾き(度)。写真のように紙が歪んだスキャンで、縦線だけ傾く時に使う。"""
    small = img.resize((900, max(1, int(img.height * 900 / img.width))))
    base = Image.fromarray(dark_mask(small, 15, 18).astype(np.uint8) * 255)
    best, best_score = 0.0, -1.0
    for angle in np.arange(-limit, limit + 1e-9, step):
        shear = float(np.tan(np.radians(angle)))
        sheared = base.transform(base.size, Image.AFFINE, (1, shear, 0, 0, 1, 0), resample=Image.BILINEAR)
        score = float(np.var((np.asarray(sheared) > 0).sum(axis=0)))
        if score > best_score:
            best, best_score = float(angle), score
    return best


def _runs(mask, axis):
    """各行(axis=1)/各列(axis=0)の、最も長い連続した暗画素の (長さ, 開始位置)。"""
    a = mask if axis == 1 else mask.T
    n, w = a.shape
    run = np.zeros(n, dtype=np.int32)
    best = np.zeros(n, dtype=np.int32)
    best_end = np.zeros(n, dtype=np.int32)
    for x in range(w):
        run = (run + 1) * a[:, x]
        improved = run > best
        best = np.where(improved, run, best)
        best_end = np.where(improved, x, best_end)
    return best, best_end - best + 1


def _clusters(indices, gap=6):
    groups, cur = [], []
    for i in indices:
        if cur and i - cur[-1] > gap:
            groups.append(cur)
            cur = []
        cur.append(int(i))
    if cur:
        groups.append(cur)
    return groups


@dataclass
class Line:
    pos: int     # 横罫線ならy、縦罫線ならx
    start: int   # 線の開始位置
    length: int


def _lines(runs, starts, min_len):
    out = []
    for group in _clusters(np.where(runs >= min_len)[0]):
        k = max(group, key=lambda i: runs[i])
        out.append(Line(int(np.mean(group)), int(starts[k]), int(runs[k])))
    return out


def tesseract(img, lang="jpn", psm=6, digits=False):
    with tempfile.TemporaryDirectory() as d:
        png = Path(d) / "c.png"
        img.convert("L").save(png)
        cmd = ["tesseract", str(png), "stdout", "-l", lang, "--psm", str(psm)]
        if digits:
            cmd += ["-c", "tessedit_char_whitelist=0123456789,."]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=OCR_TIMEOUT,
                             env={**os.environ, "OMP_THREAD_LIMIT": "1"}, check=False)
    return out.stdout.strip()


def tesseract_words(img, lang="jpn", psm=6, min_conf=0):
    """単語と位置。長さは画像の幅に対する割合"""
    with tempfile.TemporaryDirectory() as d:
        png = Path(d) / "c.png"
        img.convert("L").save(png)
        out = subprocess.run(["tesseract", str(png), "stdout", "-l", lang, "--psm", str(psm), "tsv"], capture_output=True, text=True,
                             timeout=OCR_TIMEOUT * 2, env={**os.environ, "OMP_THREAD_LIMIT": "1"}, check=False)
    words, w = [], img.width
    for row in out.stdout.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12 or not cols[11].strip() or float(cols[10]) < min_conf:
            continue
        x, y, cw, ch = (int(v) for v in cols[6:10])
        words.append({"text": cols[11].strip(), "x0": x / w, "x1": (x + cw) / w, "top": y / w, "bottom": (y + ch) / w})
    return words


class ScanPage:
    """傾きを直したスキャン1ページ。罫線と升目を調べ、領域や升目を文字にする。"""

    def __init__(self, image):
        gray = image.convert("L")
        angle = estimate_skew(gray)
        gray = gray.rotate(angle, resample=Image.BICUBIC, fillcolor=255) if abs(angle) > 0.05 else gray
        lean = estimate_lean(gray)
        if abs(lean) > 0.05:
            shear = float(np.tan(np.radians(lean)))
            gray = gray.transform(gray.size, Image.AFFINE, (1, shear, -shear * gray.height / 2, 0, 1, 0),
                                  resample=Image.BICUBIC, fillcolor=255)
        self.gray = gray
        self.angle, self.lean = angle, lean
        self.dark = dark_mask(self.gray)
        thick = np.asarray(Image.fromarray(self.dark.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(3))) > 0
        self.thick = thick
        w, h = self.gray.size
        hr, hs = _runs(thick, 1)
        vr, vs = _runs(thick, 0)
        self.hlines = _lines(hr, hs, int(w * 0.2))
        self.vlines = _lines(vr, vs, int(h * 0.05))
        self.size = (w, h)

    # --- 表 ---
    def find_table(self, n_cols):
        """最も幅の広い罫線の表を探し、(列の境界x, 行の境界y) を返す。見つからなければ None。n_cols が None なら列の数も調べる"""
        w, h = self.size
        # 紙の縁(ほぼ全幅の線)を除き、右端がそろった横罫線が最も多い組を、表とみなす。
        # (左端は、紙の折り目や影で途切れやすいので使わない)
        wide = sorted((l for l in self.hlines if w * 0.45 <= l.length < w * 0.95), key=lambda l: l.pos)
        groups = []
        for l in wide:
            for g in groups:
                if abs((g[-1].start + g[-1].length) - (l.start + l.length)) < 25:
                    g.append(l)
                    break
            else:
                groups.append([l])
        if not groups:
            return None
        best = max(groups, key=len)
        if len(best) < 4:
            return None
        right = int(np.median([l.start + l.length for l in best]))
        left = int(np.median([l.start for l in best[:10]]))
        rows = [l.pos for l in best]
        # 表の一番下の行は、罫線の右端が少し違って(幅広の)別の組になることがある。直後の長い横罫線を、表の下端として足す
        below = [l.pos for l in self.hlines if l.length >= w * 0.45 and rows[-1] + 30 < l.pos < rows[-1] + 120]
        if below:
            rows.append(min(below))
        y0, y1 = rows[0], rows[-1]
        inner = self._vertical_lines(left, right, y0, y1, None if n_cols is None else n_cols - 1)
        if inner is None:
            return None
        return [left] + inner + [right], rows

    def _vertical_lines(self, left, right, y0, y1, count):
        """表の中の縦罫線のx座標。線が薄くて途切れていても、表の高さ全体での暗い画素の多さで探す。"""
        margin = 40  # 表の左右の縁の線は除く
        band = self.thick[y0:y1, left + margin:right - margin].sum(axis=0).astype(float)
        smooth = np.convolve(band, np.ones(5) / 5, mode="same")
        order = np.argsort(-smooth)
        picked = []
        for x in order:
            if smooth[x] < (0.12 if count else 0.5) * (y1 - y0):
                break
            if all(abs(int(x) - q) > 60 for q in picked):
                picked.append(int(x))
            if len(picked) == count:
                break
        if count is None and not picked or count is not None and len(picked) != count:
            return None
        return sorted(left + margin + q for q in picked)

    def cell(self, cols, rows, r, c, left=3, right=3, top=4, bottom=4):
        """升目の画像(枠線のすぐ内側)。"""
        return self.gray.crop((cols[c] + left, rows[r] + top, cols[c + 1] - right, rows[r + 1] - bottom))

    def cell_ink(self, cols, rows, r, c, inset=8):
        x0, y0, x1, y1 = cols[c] + inset, rows[r] + 5, cols[c + 1] - inset, rows[r + 1] - 5
        region = self.dark[y0:y1, x0:x1]
        return float(region.mean()) if region.size else 0.0

    def cell_is_empty(self, cols, rows, r, c, threshold=0.03):
        return self.cell_ink(cols, rows, r, c) < threshold

    def ocr_cell(self, cols, rows, r, c, digits, scale=None, psms=(6, 7), post="blur"):
        """数字の升目は数字だけを認識させる(1文字だけの升目は読めないことがあるので、複数の方式を試す)。

        post: blur=拡大後に少しぼかす(文字の縁がなめらかになり、7と1の読み違いなどが減る)/ bin=二値化 / plain=そのまま
        """
        scale = scale or 2
        img = self.cell(cols, rows, r, c)
        img = img.resize((img.width * scale, img.height * scale), Image.BICUBIC)
        if post == "blur":
            img = img.filter(ImageFilter.GaussianBlur(1.2))
        elif post == "bin":
            img = img.point(lambda v: 255 if v > 150 else 0)
        canvas = Image.new("L", (img.width + 80, img.height + 80), 255)
        canvas.paste(img, (40, 40))
        if not digits:
            return tesseract(canvas, lang="jpn+eng", psm=7).strip("|!｜ ")
        for psm in psms:
            text = tesseract(canvas, lang="eng", psm=psm, digits=True)
            if text:
                return text
        return ""

    # --- 領域 ---
    def without_lines(self, box):
        """領域を切り出し、罫線を消す(罫線に邪魔されずに文字を読むため)。"""
        x0, y0, x1, y1 = box
        arr = np.asarray(self.gray).copy()
        for l in self.hlines:
            arr[max(0, l.pos - 3):l.pos + 4, l.start:l.start + l.length] = 255
        for l in self.vlines:
            arr[l.start:l.start + l.length, max(0, l.pos - 3):l.pos + 4] = 255
        return Image.fromarray(arr).crop((x0, y0, x1, y1))

    def ocr_region(self, box, psm=6, clean=True):
        img = self.without_lines(box) if clean else self.gray.crop(box)
        return tesseract(img, "jpn", psm)


def name_reads(page, cols, rows, r, workers=4):
    """名前の升目を、拡大率・言語・認識方式を変えて何通りか読む。"""
    jobs = [(scale, lang, psm) for scale in (2, 3) for lang in ("jpn+eng", "jpn") for psm in (7, 6)]

    def one(job):
        scale, lang, psm = job
        img = page.cell(cols, rows, r, 0)
        img = img.resize((img.width * scale, img.height * scale), Image.BICUBIC)
        canvas = Image.new("L", (img.width + 80, img.height + 80), 255)
        canvas.paste(img, (40, 40))
        return tesseract(canvas, lang=lang, psm=psm).replace("\n", "").strip("|!｜ ")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return [t for t in pool.map(one, jobs) if t]


def vote_cells(page, cols, rows, cells, workers=4):
    """升目を、拡大率と認識方式を変えて何度も読み、読み取り結果ごとの回数を返す。{(行, 列): Counter}"""
    from collections import Counter
    variants = [(2, "blur"), (3, "blur"), (2, "bin"), (3, "bin"), (2, "plain"), (3, "plain")]
    jobs = [(r, c, s, post, psm) for (r, c) in cells for s, post in variants for psm in (6, 7)]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        texts = list(pool.map(
            lambda j: page.ocr_cell(cols, rows, j[0], j[1], True, scale=j[2], psms=(j[4],), post=j[3]), jobs))
    votes = {cell: Counter() for cell in cells}
    for (r, c, _, _, _), text in zip(jobs, texts):
        votes[(r, c)][text] += 1
    return votes


def read_cells(page, cols, rows, plan, workers=4):
    """plan: [(行, 列, 数字か)] の升目をまとめて読む。{(行, 列): 文字列}"""
    with ThreadPoolExecutor(max_workers=workers) as pool:
        texts = list(pool.map(lambda p: page.ocr_cell(cols, rows, p[0], p[1], p[2]), plan))
    return {(r, c): t for (r, c, _), t in zip(plan, texts)}


MAX_TABLE_CELLS = 400


def _reread_row(page, cols, rows, r, money, kinds, texts):
    """内訳を足しても小計に合わない馬の行を、升目ごとに何度も読み直す。合う組み合わせのうち、読めた回数の最も多いものを返す。

    直す升目は1つだけ: いくつも変えれば、違う数字でも偶然合ってしまうため。会費・合計の行(内訳の升目が無い)は触らない。
    """
    from .generic import NEGATIVE, cell_amount
    total = kinds.index("total")
    now = {c: cell_amount(texts[(r, c)]) for c in [*money, total] if (r, c) in texts}
    if total not in now or len(now) < 3 or kinds[0] not in ("name", None):
        return {}

    def fits(values):
        return None not in values.values() and values[total] == sum(-abs(v) if kinds[c] in NEGATIVE else v for c, v in values.items() if c != total)

    if fits(now):
        return {}
    votes = vote_cells(page, cols, rows, [(r, c) for c in now])
    found = {}
    for c in now:
        for text, count in votes[(r, c)].items():
            value = cell_amount(text)
            if value is not None and value != now[c] and fits({**now, c: value}):
                found[(c, value)] = found.get((c, value), 0) + count
    if not found:
        return {}
    (c, value), count = max(found.items(), key=lambda kv: kv[1])
    return {(r, c): str(value)} if count >= 2 else {}


def table_words(page, words):
    """汎用の読み取り用: 罫線の表があれば、その中の単語を、升目ごとに読んだものに置き換える(罫線で区切られた数字を取り違えないため)"""
    from .generic import NOT_AMOUNT, kind_of
    table = page.find_table(None)
    if table is None:
        return words
    cols, rows = table
    heights = [b - a for a, b in zip(rows, rows[1:])]
    if len(rows) > 4 and heights[-1] > 1.4 * float(np.median(heights)):
        rows = rows[:-1]                                # 表の下の、別の欄の見出しの線まで拾っている
    n, w = len(cols) - 1, page.size[0]
    if n < 3 or n * (len(rows) - 1) > MAX_TABLE_CELLS:
        return words

    def head(job):
        """見出しは小さく2段のことが多い。枠線から少し離して切り、ぼかして余白を付けると読める(実物で比べて決めた値)。だめな時のために何通りか読む"""
        c, (scale, psm) = job
        img = page.cell(cols, rows, 0, c, 8, 8, 8, 8)
        img = img.resize((img.width * scale, img.height * scale), Image.BICUBIC).filter(ImageFilter.GaussianBlur(1.2))
        canvas = Image.new("L", (img.width + 80, img.height + 80), 255)
        canvas.paste(img, (40, 40))
        return "".join(tesseract(canvas, "jpn", psm).split()).strip("|!｜_-ー")

    ways = ((1, 6), (1, 11), (2, 6))
    with ThreadPoolExecutor(max_workers=4) as pool:
        reads = list(pool.map(head, [(c, way) for c in range(n) for way in ways]))

    def inside(c):
        """紙全体を読んだ時の、この見出しの中の文字"""
        found = [x for x in words if cols[c] < (x["x0"] + x["x1"]) / 2 * w < cols[c + 1] and rows[0] < (x["top"] + x["bottom"]) / 2 * w < rows[1]]
        return "".join(x["text"] for x in sorted(found, key=lambda x: (round(x["top"] * 100), x["x0"])))

    # 意味の分かる読み方のうち、いちばん長いもの(「出資金」だけ読めて「維持費」が抜けた読み方を採らないため)
    heads = [max([*reads[c * len(ways):(c + 1) * len(ways)], inside(c)], key=lambda t: (kind_of(t) is not None, len(t))) for c in range(n)]
    if not {"name", "number"} & {kind_of(h) for h in heads}:
        heads[0] = "馬名"                                # 左端は馬の名前の列(「馬　　名」と大きく空けた見出しは読めないことが多い)
    # 読めなかった見出しも列として残す(消すと、その金額がとなりの列に入ってしまう)
    heads = [h or f"読めない見出し{c + 1}" for c, h in enumerate(heads)]
    kinds = [kind_of(h) for h in heads]
    if sum(k is not None for k in kinds) < 3:           # 見出しらしくない(ただの枠など)
        return words
    texts = {(0, c): h for c, h in enumerate(heads) if h}
    plan = [(r, c, kinds[c] not in ("name", "number", None)) for r in range(1, len(rows) - 1) for c in range(n)
            if page.cell_ink(cols, rows, r, c) > .004]
    texts.update({k: "".join(t.split()) for k, t in read_cells(page, cols, rows, plan).items() if t.strip()})
    money = [c for c in range(n) if kinds[c] not in NOT_AMOUNT and kinds[c] is not None]
    for r in range(1, len(rows) - 1):
        if (r, 0) in texts and kinds.count("total") == 1:
            texts.update(_reread_row(page, cols, rows, r, money, kinds, texts))
    # 表の下の欄(請求額・引落日など)は、紙全体で読むと抜けやすい → その部分だけを読み直す
    bottom = rows[-1] + 2
    if page.size[1] - bottom > 40:
        below = tesseract_words(page.without_lines((0, bottom, w, page.size[1])))
        words = [x for x in words if x["top"] * w < bottom] + [{**x, "top": x["top"] + bottom / w, "bottom": x["bottom"] + bottom / w} for x in below]
    # 表の横にある別の表(累計など)は、同じ高さの行に混ざらないように、紙の下に続く別の行として扱う
    aside = 2 * page.size[1] / w
    words = [{**x, "top": x["top"] + aside, "bottom": x["bottom"] + aside}
             if rows[0] < (x["top"] + x["bottom"]) / 2 * w < rows[-1] and not cols[0] < (x["x0"] + x["x1"]) / 2 * w < cols[-1] else x for x in words]
    out = [x for x in words if not (cols[0] < (x["x0"] + x["x1"]) / 2 * w < cols[-1] and rows[0] < (x["top"] + x["bottom"]) / 2 * w < rows[-1])]
    for (r, c), text in texts.items():
        width, mid = cols[c + 1] - cols[c], (rows[r] + rows[r + 1]) / 2 / w
        out.append({"text": text, "x0": (cols[c] + width * .15) / w, "x1": (cols[c + 1] - width * .15) / w, "top": mid - .003, "bottom": mid + .003})
    return out
