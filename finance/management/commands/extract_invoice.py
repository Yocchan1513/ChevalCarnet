"""請求書の読み取りを、画面を通さずに試す(なぜ OCR で読まれたかなどを調べる時用)。請求書や候補は変えない。

    python manage.py extract_invoice --attachment 12     # 請求書に添付した原本(番号は「原本」のリンクの /money/attachments/<番号>/)
    python manage.py extract_invoice path/to/file.pdf --club 1

    python manage.py extract_invoice --attachment 12 --show-text   # ハッシュと、請求金額のあたりの文字(数字は伏せる)も出す

PDF の文字のデータと OCR のそれぞれで読んだ結果(検算・直し方の候補)と、採る結果、PDF を読むライブラリの版を表示する。
--show-text は、手元のファイルと同じものか(ハッシュ)、文字の並び・空白・全角/半角の違いを比べる時に使う(数字は # に伏せる)。
金額などは画面に出るだけで、どこにも保存しない。
"""
import hashlib
import re
import unicodedata
from importlib.metadata import PackageNotFoundError, version

from django.core.management.base import BaseCommand, CommandError

from finance.extract import pipeline, reader
from finance.models import Attachment
from horses.models import Club


def _version(name):
    try:
        return version(name)
    except PackageNotFoundError:
        return "なし"


class Command(BaseCommand):
    help = "請求書の読み取りを試す(何も保存しない)"

    def add_arguments(self, parser):
        parser.add_argument("path", nargs="?", help="PDF・画像のファイル")
        parser.add_argument("--attachment", type=int, help="請求書に添付した原本の番号")
        parser.add_argument("--club", type=int, help="クラブの番号(読み取りルールを使う)")
        parser.add_argument("--show-text", action="store_true", help="ハッシュと、請求金額のあたりの文字(数字は伏せる)も出す")

    def handle(self, *args, **options):
        if options["attachment"]:
            att = Attachment.objects.select_related("invoice__club").filter(pk=options["attachment"]).first()
            if att is None:
                raise CommandError("その番号の原本はありません。")
            path, club = att.file.path, att.invoice.club
            stored = att.sha256
        elif options["path"]:
            path = options["path"]
            club = Club.objects.filter(pk=options["club"]).first() if options["club"] else None
            stored = None
        else:
            raise CommandError("ファイルか --attachment を指定してください。")
        w = self.stdout.write
        w(f"pdfplumber {_version('pdfplumber')} / pdfminer.six {_version('pdfminer.six')} / "
          f"tesseract {'あり' if reader.ocr_available() else 'なし'}")
        w(f"クラブの読み取りルール: {(club.invoice_parser or '自動で判別') if club else '(指定なし)'}")
        if str(path).lower().endswith(".pdf"):
            pages = reader.pdf_text_pages(path)
            w(f"PDFの文字のデータ: {len(pages)}ページ / 文字数 {[len(p) for p in pages]} / "
              f"読めない文字(cid) {sum(p.count('(cid:') for p in pages)}個")
            if options["show_text"]:
                self._show_text(path, stored, pages)
            self._show("PDFの文字のデータで読んだ結果", pipeline._pdf_text_attempt(path, club)[2])
        if reader.ocr_available():
            self._show("OCRで読んだ結果", pipeline._ocr_attempt(path, club)[2])
        method, _, result = pipeline.extract(path, club)
        w(self.style.SUCCESS(f"採る結果: {method}(検算 {'OK' if result.ok else '要確認'})"))
        for a in result.fields.get("attempts", []):
            w(f"  {a['method']}: {a['note']}")

    def _show(self, title, result):
        w = self.stdout.write
        w(f"--- {title}: {'検算OK' if result.ok else '要確認'}(読み取りルール: {result.parser or '判別できず'})")
        for c in result.checks:
            if not c["ok"]:
                w(f"  ⚠ {c['name']} {c.get('detail', '')}")
        fix = result.fields.get("fix")
        if fix:
            w(f"  直し方の候補: {fix['label']} {fix['from']:,} → {fix['to']:,}")

    def _show_text(self, path, stored, pages):
        """同じファイルか(ハッシュ)と、請求金額のあたりの文字。数字は # に伏せ、目に見えない文字や全角の記号は名前で出す"""
        w = self.stdout.write
        with open(path, "rb") as fh:
            w(f"ファイルの SHA-256: {hashlib.sha256(fh.read()).hexdigest()}")
        if stored:
            w(f"添付した時の SHA-256: {stored}")
        w(f"ページごとの文字の SHA-256(先頭12桁): {[hashlib.sha256(p.encode()).hexdigest()[:12] for p in pages]}")
        for i, page in enumerate(pages, 1):
            lines = page.splitlines()
            for j, line in enumerate(lines):
                if "請求金額" in line:
                    # その行と次の行だけ(金額が次の行に分かれていないか見る)。宛名や住所の行は出さない
                    for k in range(j, min(len(lines), j + 2)):
                        w(f"  p{i} 行{k + 1}: {_mask(lines[k])}")


def _mask(line):
    """数字を # に伏せ、ふつうの空白以外の空白・制御文字・全角の英数記号は {名前} で見せる"""
    out = []
    for ch in re.sub(r"[0-9０-９]", "#", line):
        if ch != " " and (ch.isspace() or unicodedata.category(ch).startswith("C") or unicodedata.east_asian_width(ch) == "F"):
            out.append("{" + unicodedata.name(ch, hex(ord(ch))) + "}")
        else:
            out.append(ch)
    return repr("".join(out))
