"""読み取りの流れ: PDFのテキスト → (うまくいかなければ)ローカルOCR。どちらも同じクラブ別ルールで候補にする。"""
import importlib
import logging
from pathlib import Path

from . import reader
from .base import ParseResult
from .flatten import upright
from .generic import GenericParser

logger = logging.getLogger(__name__)

# クラブ専用のルール(モジュール名, クラス名)。ファイルが無ければ飛ばす: 専用のルールを持たない版でも、汎用の読み取りだけで動く
_DEDICATED = [("blooming", "BloomingParser"), ("tfc", "TfcParser")]


def _load_dedicated():
    for module, cls in _DEDICATED:
        full = f"{__package__}.{module}"
        try:
            yield getattr(importlib.import_module(full), cls)()
        except ModuleNotFoundError as e:
            if e.name != full:               # ファイルはあるのに、中で使うものが無い(これは隠さない)
                raise


FLATTEN_PAGES = 2            # 写真に撮った請求書は表と裏の2枚まで。長い冊子を1ページずつ直して、時間をかけないため

GENERIC = GenericParser()
PARSERS = {p.name: p for p in [*_load_dedicated(), GENERIC]}
PARSER_CHOICES = [(name, p.label) for name, p in PARSERS.items()]


def pick_parser(club, pages):
    if club is not None and club.invoice_parser in PARSERS:
        return PARSERS[club.invoice_parser]
    return next((p for p in PARSERS.values() if p.matches(pages)), None)


def _attempt(method, pages, club):
    parser = pick_parser(club, pages)
    return method, pages, parser.parse(pages)


def _labels(club):
    """そのクラブで覚えた見出しの意味(汎用の読み取り用)"""
    if club is None or club.pk is None:
        return {}
    return dict(club.invoice_labels.values_list("key", "kind"))


def _is_generic(parser):
    return parser is None or parser is GENERIC


def _pdf_text_attempt(path, club):
    """PDFの文字のデータを読む。位置で列を決める形式(紙のスキャンの文字認識)は、単語の位置も渡す。"""
    pages = reader.pdf_text_pages(path)
    parser = pick_parser(club, pages)
    if _is_generic(parser):
        return "pdf_text", pages, GENERIC.parse_layout(reader.layout_words(path), _labels(club))
    if hasattr(parser, "parse_words"):
        return "pdf_text", pages, parser.parse_words(reader.pdf_words(path), pages, known_names=_known_names(club))
    return _attempt("pdf_text", pages, club)


def _known_names(club):
    """そのクラブに登録済みの馬の名前(別名を含む)。OCRで読んだ名前を、これに寄せる。

    現役でない馬(出資終了・引退)も入れる: 精算まで請求書に載るので、化けた名前が似た現役の馬に寄せられないように。
    並びは現役の馬が先(同じくらい似ている時の選び方を、前と変えないため)。
    """
    if club is None or club.pk is None:
        return []
    names = []
    horses = list(club.horses.all())
    for h in [h for h in horses if h.is_active] + [h for h in horses if not h.is_active]:
        names.append(h.name)
        names += [a.strip() for a in h.aliases.split(",") if a.strip()]
    return names


def _ocr_attempt(path, club):
    """画像として読む。罫線の升目で読む形式(紙の請求書)は画像から、それ以外はOCRの文字列から読む。"""
    names = _known_names(club)
    parser = PARSERS.get(club.invoice_parser) if club is not None else None
    if parser is not None and hasattr(parser, "parse_images"):
        result = _read_images(path, lambda images: parser.parse_images(images, known_names=names))
        return "ocr_local", [result.raw_text], result
    if parser is GENERIC:
        return _generic_ocr(path, club)
    pages = reader.ocr_pages(path)
    parser = pick_parser(club, pages)
    if parser is not None and hasattr(parser, "parse_images"):
        result = _read_images(path, lambda images: parser.parse_images(images, known_names=names))
        return "ocr_local", pages + [result.raw_text], result
    if parser is None:
        return _generic_ocr(path, club)
    return _attempt("ocr_local", pages, club)


def _read_images(path, parse):
    """画像のまま読み、検算が合わなければ、ゆがみを直してもう一度読む(写真に撮った請求書のため)。

    そのままで検算が合うスキャンの結果は変えない。直した方を採るのは、検算が合うか、読めた項目が増えた時だけ。
    """
    images = list(reader.images(path))
    result = parse(images)
    if result.ok:
        return result
    flat = [upright(image) for image in images[:FLATTEN_PAGES]] + [None] * len(images[FLATTEN_PAGES:])
    if not any(flat):
        return result
    again = parse([f or image for f, image in zip(flat, images)])
    if not again.ok and again.score <= result.score:
        return result
    again.fields["flattened"] = True
    return again


def _generic_ocr(path, club):
    labels = _labels(club)
    result = _read_images(path, lambda images: GENERIC.parse_layout(reader.ocr_layout_words(path, images), labels, ocr=True))
    return "ocr_local", [result.raw_text], result


def _summary(method, result=None, error=None):
    """読み取りの1回ごとの記録(画面に「なぜこの方法の結果を採ったか」を出すため)"""
    if error is not None:
        return {"method": method, "ok": False, "note": f"エラー: {error}"}
    failed = [c["name"] for c in result.checks if not c["ok"]]
    note = "検算がすべて合った" if result.ok else ("必要な項目を読めなかった" if not result.has_required else "検算が合わない: " + "、".join(failed[:3]))
    if result.fields.get("flattened"):
        note = "写真のゆがみを直して読んだ。" + note
    return {"method": method, "ok": result.ok, "readable": result.has_required, "note": note}


def extract(path, club=None, use_ocr=True):
    """戻り値: (method, pages, ParseResult)。method は pdf_text / ocr_local。

    PDFに文字のデータがあれば、まずそれを読む。OCRは、文字のデータで検算が合わない時だけ試す。
    採る結果: 検算がすべて合ったもの → 文字のデータで必要な項目を読めたもの(OCRより先) → 読めた項目の多いもの。
    OCRは数字の桁を落とすことがあるので、文字のデータが読めているのに、検算の合わないOCRの結果を採らない。
    どの方法を試して、なぜその結果を採ったかは fields["attempts"] に残す。
    """
    path = Path(path)
    attempts, log = [], []
    if path.suffix.lower() == ".pdf":
        try:
            attempts.append(_pdf_text_attempt(path, club))
            log.append(_summary("pdf_text", attempts[-1][2]))
        except Exception as e:
            logger.exception("pdf text extraction failed")
            log.append(_summary("pdf_text", error=e))
    if (not attempts or not attempts[-1][2].ok) and use_ocr and reader.ocr_available():
        try:
            attempts.append(_ocr_attempt(path, club))
            log.append(_summary("ocr_local", attempts[-1][2]))
        except Exception as e:
            logger.exception("ocr failed")
            log.append(_summary("ocr_local", error=e))
    if not attempts:
        result = ParseResult(parser="")
        result.fields["attempts"] = log
        return "none", [], result
    # 片方の読み方だけでクラブが分かった時は、専用のルールで読めた方を先に見る(汎用は、専用のルールが読めなかった時だけ)
    dedicated = [a for a in attempts if a[2].parser != GENERIC.name and a[2].has_required]
    attempts = dedicated or attempts
    ok = [a for a in attempts if a[2].ok]
    readable_text = [a for a in attempts if a[0] == "pdf_text" and a[2].has_required]
    chosen = ok[0] if ok else (readable_text[0] if readable_text else max(attempts, key=lambda a: a[2].score))
    chosen[2].fields["attempts"] = log
    return chosen
