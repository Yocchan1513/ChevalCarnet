"""PDF・画像から、ページごとの文字列を取り出す(PDFのテキスト層、またはローカルのOCR)。"""
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MAX_PAGES = 8
OCR_DPI = 300
MAX_PAPER = 1300            # 用紙の長い辺(ポイント)。A3(約1191)より大きければ、写真の画素数をそのまま用紙の大きさにした PDF とみなす
MAX_EDGE = 5000             # その時の長い辺の画素数の上限
OCR_TIMEOUT = 120


def ocr_available():
    return shutil.which("tesseract") is not None


def pdf_text_pages(path):
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        return [(page.extract_text() or "") for page in pdf.pages[:MAX_PAGES]]


def pdf_words(path):
    """ページごとの単語と位置。位置はページの幅・高さに対する割合(0〜1)。列を位置で決める帳票のため。"""
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        return [[{"text": w["text"], "x0": w["x0"] / page.width, "x1": w["x1"] / page.width, "top": w["top"] / page.height}
                 for w in page.extract_words()] for page in pdf.pages[:MAX_PAGES]]


def layout_words(path):
    """ページごとの単語と位置(汎用の読み取り用)。長さは縦も横もページの幅に対する割合(文字の高さと横の間隔を比べるため)"""
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        return [[{"text": w["text"], **{k: w[k] / page.width for k in ("x0", "x1", "top", "bottom")}}
                 for w in page.extract_words()] for page in pdf.pages[:MAX_PAGES]]


def ocr_layout_words(path, pages=None):
    """layout_words と同じ形を、画像のOCRから作る。傾きを直し、罫線を消してから読む(罫線は文字に化けやすい)"""
    from .scan import ScanPage, table_words, tesseract_words
    pages = [ScanPage(image) for image in (images(path) if pages is None else pages)]
    with ThreadPoolExecutor(max_workers=min(4, len(pages) or 1)) as pool:
        words = list(pool.map(lambda p: tesseract_words(p.without_lines((0, 0, *p.size))), pages))
    return [table_words(page, found) for page, found in zip(pages, words)]     # 罫線の表は、升目ごとに読み直す


def _photo_scale(edge):
    """写真の画素数が用紙の大きさになっている PDF を開く倍率。1倍なら元の画素のまま(半端な倍率は文字がぼける)"""
    return MAX_EDGE / edge if edge > MAX_EDGE else 2 if edge < 2000 else 1


def images(path):
    """PDFならページを画像にし、画像ファイルならそのまま返す。"""
    from PIL import Image, ImageOps
    if Path(path).suffix.lower() == ".pdf":
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages[:MAX_PAGES]:
                edge = max(page.width, page.height)
                yield page.to_image(resolution=OCR_DPI if edge <= MAX_PAPER else 72 * _photo_scale(edge)).original
    else:
        yield ImageOps.exif_transpose(Image.open(path))


def _tesseract(image, workdir, index):
    png = Path(workdir) / f"p{index}.png"
    image.convert("L").save(png)
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    out = subprocess.run(
        ["tesseract", str(png), "stdout", "-l", "jpn", "--psm", "6"],
        capture_output=True, text=True, timeout=OCR_TIMEOUT, env=env, check=False,
    )
    return out.stdout


def ocr_pages(path, pages=None):
    with tempfile.TemporaryDirectory() as workdir:
        pages = list(images(path) if pages is None else pages)
        with ThreadPoolExecutor(max_workers=min(4, len(pages) or 1)) as pool:
            return list(pool.map(lambda a: _tesseract(a[1], workdir, a[0]), enumerate(pages)))
