import re
import unicodedata

_OCR_DIGITS = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1"})


def normalize(text):
    return unicodedata.normalize("NFKC", text)


def to_int(token):
    """'1,120' / '1.052'(OCRの誤読)/ 'O' などを整数にする。数字として読めなければ None。"""
    t = normalize(token).strip().translate(_OCR_DIGITS)
    t = re.sub(r"[.,，．]", "", t)
    return int(t) if t.isdigit() else None


def row_numbers(line, label_pattern):
    """'維持費   1,120   975   0' → [1120, 975, 0]。ラベルが違う、数字以外が混じる場合は None。"""
    m = re.match(label_pattern + r"\s*(?:[(（][^)）]*[)）])?\s*(.*)$", normalize(line))
    if not m:
        return None
    values = [to_int(t) for t in m.group(m.lastindex).split()]
    return values if values and all(v is not None for v in values) else None


# NFKC で「-」にならないダッシュ(ハイフン・en/em ダッシュ・マイナスなど)。長音の「ー」は名前の一部なので含めない
_DASHES = str.maketrans({c: "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63"})


def norm_name(name):
    """OCRで紛れやすい文字(l・1・I・|・!、O・0)とダッシュの種類をそろえ、空白と枠線の記号を除く。"""
    s = normalize(name).casefold().translate(_DASHES)
    s = "".join(ch for ch in s if not ch.isspace() and ch not in "|｜")
    return s.translate(str.maketrans({"l": "i", "1": "i", "!": "i", "o": "0"}))


def name_similarity(a, b):
    from difflib import SequenceMatcher
    return SequenceMatcher(None, norm_name(a), norm_name(b)).ratio()
