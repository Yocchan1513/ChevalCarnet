"""どのクラブの請求書でも使う、汎用の読み取り。専用のルール(PARSERS)が無い時に使う。

単語と位置(PDFの文字のデータ、またはOCR)から、
1. 対象月・日付・請求額を、見出しの言葉の右か下で探す
2. 馬ごとの表を探す。馬が縦に並ぶ表(見出しが上)と、横に並ぶ表(見出しが左)の両方を試す
3. 読み方のうち、検算(内訳 = 小計、合計 + 会費 = 請求額)が合うものを採る
意味の分からない見出しは推測せず、検算が合わない時に「何の金額か分からない」と出す。
"""
import re
from dataclasses import dataclass, field
from datetime import date
from itertools import combinations
from statistics import median

from core.formats import format_yen

from .base import ParseResult, find_single_fix
from .numbers import normalize

# 見出しの言葉 → 意味。上から順に見て、最初に当たったものを使う
KINDS = [
    ("number", r"馬番号|募集番号|会員馬番|^(番号|no\.?)$"),
    ("name", r"馬名|馬.?名|^(馬|募集馬|出資馬|所有馬)$"),
    ("ignore", r"口数|総.数|持口|累計|残高|残口|税率|消費税|課税|ポイント|前回|入金|年齢|性別|厩舎"),
    ("payout", r"分配金|配当|支払(金|額)"),
    ("total", r"小計|合計|^(計|金額|総額)$|請求(金)?額|発生額"),
    ("割引", r"割引|値引|充当"),
    ("返金", r"返金|返還"),
    ("補助金", r"補助"),
    ("遡り維持費", r"遡|過月"),
    ("保険料", r"保険"),
    ("入会費", r"入会"),
    ("月会費", r"会費"),
    ("維持費", r"維持|預託|飼養|育成費"),
    ("その他", r"その他|雑費|手数料|事務"),
    ("出資金", r"出資|代金|分割|購入"),
]
NEGATIVE = {"割引", "返金", "補助金"}           # 請求額から引く区分(請求書には正の数で書かれることが多い)
CLUB_KINDS = {"月会費", "入会費"}               # 馬ではなくクラブ共通の費用
NOT_AMOUNT = {"number", "name", "ignore", "payout", "total"}

MAX_FIT_COLUMNS = 12

_AMOUNT = re.compile(r"^([▲△\-−]?)[¥\\]?([▲△\-−]?)(\d{1,3}(?:[,.]\d{3})+|\d+)円?$")
_DATE = r"(?:(\d{4})年|令和(\d{1,2}|元)年|(\d{4})[/.\-])?(\d{1,2})(?:月|[/.\-])(\d{1,2})(?!\d)日?"
_MONTH = r"(?:(\d{4})年|令和(\d{1,2}|元)年|(\d{4})[/.\-])(\d{1,2})(?:月)?(?:分|度)"


@dataclass
class Cell:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float

    @property
    def amount(self):
        return cell_amount(self.text)

    @property
    def mid(self):
        return (self.x0 + self.x1) / 2


@dataclass
class Table:
    """1つの表の読み方。columns: [(見出し, 意味, {馬の番号: 金額})]"""
    horses: list = field(default_factory=list)       # [{"name", "number"}]
    columns: list = field(default_factory=list)
    club_lines: list = field(default_factory=list)
    grand_total: int | None = None
    unread_rows: list = field(default_factory=list)  # [(行の見出し, 金額)]: 小計の欄だけに数字があり、会費か合計か分からない行


def label_key(text):
    """見出しを比べる形にそろえる(空白・括弧の中・記号を除く)"""
    t = re.sub(r"[(（\[【][^)）\]】]*[)）\]】]?", "", normalize(text))
    return re.sub(r"[\s:：・,、。|]|^\d+[.．]", "", t).casefold()


def kind_of(text, labels=None):
    """見出しの意味。分からなければ None。labels: クラブごとに覚えた {見出し: 意味}(言葉の一覧より先)"""
    key = label_key(text)
    if not key or key.isdigit():
        return None
    if labels and key in labels:
        return labels[key]
    return next((kind for kind, pattern in KINDS if re.search(pattern, key)), None)


def cell_amount(text):
    """金額の升目を整数にする。数字として読めなければ None(日付・割合・番号のような文字は金額にしない)"""
    t = re.sub(r"\s", "", normalize(text))
    if t in ("O", "o", "-", "―", "—", "–", "0円"):
        return 0
    m = _AMOUNT.match(t)
    if not m:
        return None
    value = int(re.sub(r"[,.]", "", m.group(3)))
    return -value if m.group(1) or m.group(2) else value


# --- 単語 → 行と升目 -------------------------------------------------------------------------

def to_lines(words, gap=.45):
    """単語を行に分け、近い文字をつないで升目にする。「維 持 費」のように空けて書いた見出しもつなぐ"""
    rows = []
    for w in sorted(words, key=lambda w: (w["top"] + w["bottom"]) / 2):
        mid, height = (w["top"] + w["bottom"]) / 2, w["bottom"] - w["top"]
        if rows and mid - rows[-1]["mid"] <= max(height, rows[-1]["height"]) * .5:
            rows[-1]["words"].append(w)
        else:
            rows.append({"mid": mid, "height": height, "words": [w]})
    return [_cells(sorted(r["words"], key=lambda w: w["x0"]), gap) for r in rows]


def _cells(words, text_gap):
    cells = []
    for w in words:
        text = normalize(w["text"])
        height = w["bottom"] - w["top"]
        if cells:
            last, space = cells[-1], w["x0"] - cells[-1].x1
            single = len(text) == 1 and last_word_single and not (text.isdigit() or last.text[-1].isdigit())
            if re.search(r"\d[,.]$", last.text) and re.match(r"\d{3}(?!\d)", text) and space < height:
                last.text += text                        # OCR が「13, 665」と分けて返した1つの金額
                last.x1 = max(last.x1, w["x1"])
                continue
            numeric = cell_amount(text) is not None or last.amount is not None
            if space < height * (.15 if numeric else 1.6 if single else text_gap):
                last.text += text
                last.x1, last.top, last.bottom = max(last.x1, w["x1"]), min(last.top, w["top"]), max(last.bottom, w["bottom"])
                last_word_single = len(text) == 1
                continue
        cells.append(Cell(text, w["x0"], w["x1"], w["top"], w["bottom"]))
        last_word_single = len(text) == 1
    return cells


# --- 見出しの右か下にある値 -------------------------------------------------------------------

def _overlap(a, b):
    return min(a.x1, b.x1) - max(a.x0, b.x0)


def near_values(lines, pattern, parse, exclude=None):
    """pattern に当たる見出しの、同じ升目の続き → 右 → 下 の順に、parse で読めた値を並べて返す"""
    right, below = [], []
    for i, line in enumerate(lines):
        for j, cell in enumerate(line):
            text = re.sub(r"\s", "", cell.text)
            m = re.search(pattern, text)
            if not m and j + 1 < len(line) and cell.amount is None and line[j + 1].amount is None and line[j + 1].x0 - cell.x1 < 4 * (cell.bottom - cell.top):
                both = Cell(text + line[j + 1].text, cell.x0, line[j + 1].x1, cell.top, cell.bottom)      # 「当月」「発生」と離れた見出し
                m = re.search(pattern, both.text)
                if m and m.start() < len(text) < m.end():
                    cell, text, j = both, both.text, j + 1
                else:
                    m = None
            if not m or (exclude and re.search(exclude, text)):
                continue
            tail = re.sub(r"^(\(.*?\)|[:：])*", "", text[m.end():])
            joined = tail
            found = parse(tail) if tail else None
            for other in line[j + 1:j + 9]:                  # 日付は「2026 年 3 月 27 日」と細かく分かれることがある
                if found is not None:
                    break
                if kind_of(other.text) and parse(other.text) is None:
                    break                                # 隣の見出しに届いた
                joined += other.text
                found = parse(other.text)
                if found is None:
                    found = parse(joined)
            if found is not None:
                right.append(found)
                continue
            for following in lines[i + 1:i + 4]:
                hits = [c for c in following if _overlap(c, cell) > 0 and parse(c.text) is not None]
                if hits:
                    below.append(parse(hits[0].text))
                    break
    return right + below


def _year(m):
    if m.group(1) or m.group(3):
        return int(m.group(1) or m.group(3))
    return 2018 + (1 if m.group(2) == "元" else int(m.group(2))) if m.group(2) else None


def _find_date(text):
    m = re.search(_DATE, re.sub(r"\s", "", normalize(text)))
    if not m or not (1 <= int(m.group(4)) <= 12 and 1 <= int(m.group(5)) <= 31):
        return None
    return _year(m), int(m.group(4)), int(m.group(5))


def _iso(parts, base=None):
    """(年, 月, 日) → 'YYYY-MM-DD'。年が無ければ、base(発行日か対象月の初日)以後で最初に来る年"""
    if not parts:
        return None
    year, month, day = parts
    if year is None:
        if base is None:
            return None
        year = base.year + (1 if (month, day) < (base.month, base.day) else 0)
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


# --- 表 --------------------------------------------------------------------------------------

def _nearest(cell, heads):
    """升目が入る列。重なる列のうち重なりが最も大きいもの、無ければ中心が最も近いもの"""
    best = max(range(len(heads)), key=lambda i: (_overlap(cell, heads[i]), -abs(cell.mid - heads[i].mid)))
    if _overlap(cell, heads[best]) > 0:
        return best
    # 右ぞろえの数字は見出しと重ならないことがある。右端・左端・中心のどれかが近い列
    return min(range(len(heads)), key=lambda i: min(abs(cell.x1 - heads[i].x1), abs(cell.mid - heads[i].mid), abs(cell.x0 - heads[i].x0)))


def _assign(rows, heads):
    """行ごとに、升目が入る列の番号を決める。戻り値: [[列の番号, …], …]

    見出しが左寄せ・数字が右寄せだと、数字はとなりの見出しに近くなる。升目の数が見出しとそろう行は並び順で決め、
    欠けのある行は、そろった行の数字の位置(無ければ見出しの位置)から決める。
    """
    def in_order(row):
        """並び順どおりとみなせるか: 数がそろい、どの升目も、となりの見出しより向こうへは出ていない"""
        return len(row) == len(heads) and all(
            (i == 0 or c.mid > heads[i - 1].mid) and (i == len(heads) - 1 or c.mid < heads[i + 1].mid) for i, c in enumerate(row))

    full = [r for r in rows if in_order(r)]
    spots = heads
    if full:
        spots = [Cell("", median(r[i].x0 for r in full), median(r[i].x1 for r in full), 0, 0) for i in range(len(heads))]
    return [list(range(len(heads))) if in_order(r) else [_nearest(c, spots) for c in r] for r in rows]


def _stacked_heads(lines, i, labels=None):
    """2段・3段に分けて書いた見出し(「維持費」の下に「出資金」)を1つにまとめる。戻り値: (見出しの升目, 中身が始まる行)"""
    base = lines[i]
    height = max(c.bottom - c.top for c in base)
    rows, start = [base], i + 1
    for k in (i - 1, i + 1):
        if not 0 <= k < len(lines) or not lines[k]:
            continue
        other = lines[k]
        gap = abs(sum(c.top + c.bottom for c in other) / len(other) - sum(c.top + c.bottom for c in base) / len(base)) / 2
        if gap > height * 1.8 or any(c.amount is not None for c in other) or sum(bool(kind_of(c.text, labels)) for c in other) * 2 < len(other):
            continue
        rows = [other] + rows if k < i else rows + [other]
        start = max(start, k + 1)
    heads = []
    for row in rows:
        for c in row:
            over = next((h for h in heads if _overlap(c, h) > 0), None)
            if over:
                over.text += c.text
                over.x0, over.x1 = min(over.x0, c.x0), max(over.x1, c.x1)
            else:
                heads.append(Cell(c.text, c.x0, c.x1, c.top, c.bottom))
    out = []
    for c in sorted(heads, key=lambda c: c.x0):          # 「小　　計」のように、大きく空けて書いた1文字ずつの見出し
        if out and len(out[-1].text) == 1 and len(c.text) == 1 and kind_of(out[-1].text + c.text, labels):
            out[-1].text += c.text
            out[-1].x1 = c.x1
        else:
            out.append(c)
    return out, start


def tables_down(lines, labels=None):
    """馬が縦に並ぶ表(見出しが上の行)"""
    out = []
    for i, base in enumerate(lines):
        if not base or any(c.amount is not None for c in base) or not ({"name", "number"} & {kind_of(c.text, labels) for c in base}):
            continue
        line, start = _stacked_heads(lines, i, labels)
        kinds = [kind_of(c.text, labels) for c in line]
        money = [k for k in kinds if k and k not in ("number", "name", "ignore")]
        if not money:
            continue
        t = Table(columns=[(c.text, k, {}) for c, k in zip(line, kinds)])
        rows = [[c for c in l if c.text != "円"] for l in lines[start:]]
        for row, cols in zip(rows, _assign(rows, line)):
            where = {id(c): col for c, col in zip(row, cols)}
            row_kinds = [kind_of(c.text, labels) for c in row]
            amounts = [c for c in row if c.amount is not None]
            if not amounts:
                if sum(k is not None for k in row_kinds) >= 3:
                    break                                # 次の表の見出し
                continue
            texts = [c for c in row if c.amount is None and re.search(r"\w", c.text)]
            values, number = {}, None
            for c in amounts:
                col = where[id(c)]
                if kinds[col] == "number":
                    number = c.text
                elif kinds[col] == "name":
                    continue                             # 行の番号など
                elif col in values:
                    values[col] = None                   # 1つの升目に2つの数字: どちらか分からない
                else:
                    values[col] = c.amount
            values = {k: v for k, v in values.items() if v is not None}
            first = texts[0] if texts else None
            row_kind = kind_of(first.text, labels) if first else None
            taught = first is not None and bool(labels) and label_key(first.text) in labels and row_kind not in NOT_AMOUNT
            if row_kind in CLUB_KINDS or taught:
                amount = _row_total(values, kinds)
                if amount:
                    t.club_lines.append({"category": row_kind, "amount": amount})
                continue
            if row_kind == "total":
                t.grand_total = _row_total(values, kinds)
                break
            if row_kind is not None or not (first or number) or not values:
                continue
            if number is None and "number" in kinds:
                number = next((c.text for c in texts if kinds[where[id(c)]] == "number"), None)
            names = [c for c in texts if c.text != number and ("name" not in kinds or kinds[where[id(c)]] in ("name", None, "ignore"))]
            if not names and not number:
                continue
            shares = [c for c, k in enumerate(kinds) if k == "ignore" and "口" in line[c].text]
            if t.horses and shares and not any(c in values for c in shares) and {kinds[c] for c, v in values.items() if v and kinds[c] not in NOT_AMOUNT} == {"その他"}:
                amount = _row_total(values, kinds)       # 口数の欄が空で「その他」だけの行 = 馬ではない(グッズなど)
                same = next((l for l in t.club_lines if l["category"] == "その他"), None)
                if same:
                    same["amount"] += amount
                else:
                    t.club_lines.append({"category": "その他", "amount": amount, "name": names[0].text if names else number})
                continue
            totals = [v for c, v in values.items() if kinds[c] == "total"]
            done = sum(v for c in t.columns if c[1] == "total" for v in c[2].values()) + sum(l["amount"] for l in t.club_lines) + sum(a for _, a in t.unread_rows)
            own = sum(_signed(kinds[c], v) for c, v in values.items() if kinds[c] not in NOT_AMOUNT)
            if t.horses and totals and totals[-1] == done != own:    # 見出しを読めなかった合計の行(ここまでの足し算と同じで、自分の内訳とは合わない)
                t.grand_total = done
                break
            if t.horses and "total" in kinds and all(kinds[c] == "total" for c in values) and any(len(c[2]) > 1 for c in t.columns if c[1] not in NOT_AMOUNT):
                t.unread_rows.append((names[0].text if names else number, totals[-1]))
                continue
            index = len(t.horses)
            t.horses.append({"name": names[0].text if names else None, "number": number})
            for col, v in values.items():
                t.columns[col][2][index] = v
        if t.horses:
            out.append(t)
    return out


def _row_total(values, kinds):
    """会費・合計の行の金額: 小計の列、無ければ右端の数字"""
    col = next((c for c in values if kinds[c] == "total"), None)
    usable = [c for c in values if kinds[c] not in ("payout", "ignore", "number", "name")]
    return values[col] if col is not None else values[max(usable)] if usable else None


def tables_across(lines, labels=None):
    """馬が横に並ぶ表(見出しが左の列)"""
    out = []
    for i, line in enumerate(lines):
        if len(line) < 2 or kind_of(line[0].text, labels) not in ("name", "number"):
            continue
        heads = line[1:]
        if any(kind_of(c.text, labels) for c in heads):
            continue                                     # 縦に並ぶ表の見出しの行
        kind = kind_of(line[0].text, labels)
        if any(kind_of(l[0].text, labels) in ("name", "number") and len(l) == len(line) for l in lines[max(0, i - 1):i] if l):
            continue                                     # 馬名と番号の行が続く時は、上の行から始める
        closed = False
        t = Table(horses=[{"name": c.text if kind == "name" else None, "number": c.text if kind == "number" else None} for c in heads])
        rows = [[c for c in l if c.text != "円"] for l in lines[i + 1:]]
        for row, cols in zip(rows, _assign([r[1:] for r in rows], heads)):
            if len(row) < 2:
                continue
            row_kind = kind_of(row[0].text, labels)
            if row_kind in ("name", "number"):
                if t.columns or len(row) != len(line):
                    break                                # 次のまとまり
                for c, col in zip(row[1:], cols):
                    t.horses[col][row_kind] = c.text
                continue
            if row_kind in CLUB_KINDS:
                break
            if closed and row_kind != "payout":
                continue                                 # 合計より下は別の計算(分配金の内訳など)。お支払額だけ見る
            values = {}
            for c, col in zip(row[1:], cols):
                if c.amount is not None:
                    values[col] = c.amount
            if values:
                t.columns.append((row[0].text, row_kind, values))
                closed = closed or (row_kind == "total" and len(t.columns) > 1)
        if t.columns:
            out.append(t)
    return out


def _signed(kind, value):
    return -abs(value) if kind in NEGATIVE else value


def _drop_subtotals(columns, count):
    """すぐ前の2つ以上の列を足しただけの列(「維持費出資金」のような途中の計)を除く。二重に数えないため"""
    kept = []
    for label, kind, values in columns:
        current = [values.get(h, 0) for h in range(count)]
        is_sum = False
        if any(current):
            for start in range(len(kept) - 1):
                run = kept[start:]
                if [sum(_signed(k, v.get(h, 0)) for _, k, v in run) for h in range(count)] == current:
                    is_sum = True
                    break
        if not is_sum:
            kept.append((label, kind, values))
    return kept


def _fit_total(columns, totals, count):
    """小計にちょうど合う列の組を探す。どの馬でも合うものだけ。列の多い組 → 前にある列の順に選ぶ。無ければ None

    「相当額・割引・差し引いた額」のように、同じお金が何度も書かれている表で、二重に数えないため。
    """
    used = [c for c in columns if any(c[2].get(h) for h in range(count))]
    if len(used) > MAX_FIT_COLUMNS:
        return None
    signed = [[_signed(kind, values.get(h, 0)) for h in range(count)] for _, kind, values in used]
    for size in range(len(used), 0, -1):
        for combo in combinations(range(len(used)), size):
            if any(all(sum(signed[i][h] for i in combo) == total[2][h] for h in range(count)) for total in totals):
                return [used[i] for i in combo]
    return None


def table_fields(table):
    """表の読み方を、候補の形(馬ごとの明細)にする。戻り値: (馬のリスト, 分からなかった見出し, 金額があるのに使わなかった割引などの見出し)"""
    # 小計の列があるのに、小計も意味の分かる金額も無い行は、馬ではない(紙の汚れや注記)
    if any(c[1] == "total" for c in table.columns):
        keep = [h for h in range(len(table.horses)) if any(h in c[2] for c in table.columns if c[1] and c[1] not in ("name", "number", "ignore"))]
        table.columns = [(label, kind, {keep.index(h): v for h, v in values.items() if h in keep}) for label, kind, values in table.columns]
        table.horses = [table.horses[h] for h in keep]
    n = len(table.horses)
    totals = [c for c in table.columns if c[1] == "total"]
    payouts = [c for c in table.columns if c[1] == "payout"]
    amounts = [c for c in table.columns if c[1] not in NOT_AMOUNT]
    full = [c for c in totals if len(c[2]) == n]
    # 意味の分かる列だけで小計に合えば、分からない列は金額ではない(累計や簿価など)とみなす
    amounts = (_fit_total([c for c in amounts if c[1]], full, n) or _fit_total(amounts, full, n) if full else None) or _drop_subtotals(amounts, n)
    if not full:                                         # 小計の見出しを読めなかった: ほかの列の合計とどの馬でも同じ列があれば、それが小計
        known, others = [c for c in amounts if c[1]], [c for c in amounts if not c[1] and len(c[2]) == n]
        guess = next((c for c in others if _fit_total(known, [c], n)), None) if len(known) > 1 or n > 1 else None
        if guess:
            totals, amounts = [guess], _fit_total(known, [guess], n)
            table.columns = [(c[0], "total", c[2]) if c is guess else c for c in table.columns]
    skipped = [c[0] for c in table.columns if c[1] in NEGATIVE and any(c[2].values()) and c not in amounts]
    known = [c for c in amounts if c[1] is not None]
    unknown = [c for c in amounts if c[1] is None]
    horses = []
    for h, who in enumerate(table.horses):
        merged = {}
        for _, kind, values in known:
            if values.get(h):
                merged[kind] = merged.get(kind, 0) + _signed(kind, values[h])
        lines = [{"category": k, "amount": v} for k, v in merged.items() if v]
        s = sum(l["amount"] for l in lines)
        options = [c[2][h] for c in totals if h in c[2]]
        total = s if s in options else options[-1] if options else None
        horses.append({"club_horse_no": who["number"], "name": who["name"], "lines": lines, "total": total,
                       "payout": abs(payouts[0][2].get(h, 0)) if payouts else 0})
    return horses, [{"label": label, "amounts": [values.get(h, 0) for h in range(n)]} for label, _, values in unknown], skipped


def headings(table):
    """画面で「何の金額か」を選び直せるように、金額のある見出しと、今の意味(分からなければ None)を並べる"""
    out = []
    for label, kind, values in table.columns:
        if kind not in ("name", "number") and any(values.values()):
            out.append({"label": label, "kind": kind, "amounts": [v for _, v in sorted(values.items())]})
    return out + [{"label": label, "kind": None, "amounts": [amount]} for label, amount in table.unread_rows if label]


def horse_sum(h):
    return h["total"] if h.get("total") is not None else sum(l["amount"] for l in h["lines"])


class GenericParser:
    name = "generic"
    label = "汎用(どのクラブでも)"

    def matches(self, pages):
        return False                                     # 専用のルールより先に選ばれないように。使うのは pipeline

    def parse(self, pages):
        res = ParseResult(self.name)
        res.check("文字の位置を読めた", False, "PDF・画像から読み取る方式で処理します")
        return res

    def parse_layout(self, pages_words, labels=None, ocr=False):
        """pages_words: ページごとの単語(text・x0・x1・top・bottom。長さはページの幅に対する割合)"""
        pages = [to_lines(words, .8 if ocr else .45) for words in pages_words]     # OCR は1つの言葉も細かく分けて返す
        lines = [l for page in pages for l in page]
        res = ParseResult(self.name)
        f = res.fields
        f.update({"billing_month": None, "issue_date": None, "debit_date": None, "billed_total": None,
                  "payout_total": None, "net_total": None, "carryover": 0, "club_lines": [], "horses": []})
        self._dates(f, lines)
        billed = near_values(lines, r"(当月|今月|当期)(ご)?発生(金)?額?|(?<!差引)(?<!差引ご)請求(金額|額|合計)(?!の)", cell_amount, r"差引|前回|前月|繰越")
        accrued = near_values(lines, r"(当月|今月|当期)(ご)?発生(金)?額?", cell_amount)
        net = near_values(lines, r"差引(ご)?請求(金)?額|(引落|振替|引き落とし)(金)?額", cell_amount)
        carry = near_values(lines, r"(前回|前月)?繰越(金)?額?", cell_amount, r"次回|翌月")
        payout = near_values(lines, r"(お)?支払(金)?額|分配金(合計|額)", cell_amount, r"方法|期限")
        club = self._club_lines(lines)

        best = None
        for page in pages:
            for table in tables_down(page, labels) + tables_across(page, labels):
                horses, unknown, skipped = table_fields(table)
                fees = {l["category"]: l for l in club + table.club_lines}
                s = sum(horse_sum(h) for h in horses) + sum(l["amount"] for l in fees.values())
                inner = all(h["total"] is None or h["total"] == sum(l["amount"] for l in h["lines"]) for h in horses)
                detail = sum(bool(h["lines"]) for h in horses)
                score = (detail > 0, s in billed and s != 0, inner, detail, sum(len(h["lines"]) for h in horses))
                if best is None or score > best[0]:
                    best = (score, horses, unknown, list(fees.values()), s, table.grand_total, skipped, table)
        if best:
            _, f["horses"], unknown, f["club_lines"], s, f["table_total"], f["skipped_labels"], table = best
            unread = table.unread_rows
            f["unknown_labels"] = unknown + [{"label": label, "amounts": [amount]} for label, amount in unread]
            f["headings"] = headings(table)
            self._names_from_others(f["horses"], pages, labels)
        else:
            f["club_lines"], s = club, None
        # 請求額の候補がいくつもある時(馬ごとの「請求額」の列など)は、内訳の合計と同じ数字を採る
        f["billed_total"] = s if s and s in billed else (accrued or billed or [None])[0]
        # 「当月発生」と「当月請求額」が分かれている請求書は、繰り越しのある引落額が後ろにある
        if carry and accrued:
            f["carryover"] = carry[0]
        paid = sum(h["payout"] for h in f["horses"])
        others = net + (billed if accrued else [])
        due = None if f["billed_total"] is None else f["billed_total"] + f["carryover"]
        # お支払額は、引落額と合うものを採る(裏面の分配金の明細には、出資者全員の分の「総支払額」なども載っている)
        proven = [p for p in [paid, *payout, 0] if due is not None and due - p in others]
        f["payout_total"] = proven[0] if proven else paid if paid in payout or not payout else payout[0]
        expected = None if due is None else due - f["payout_total"]
        f["net_total"] = expected if expected in others or not net else net[0]
        # 引落額が読めない時は計算した値を入れるので、検算は必ず合う → 分配金らしい金額があるのに、引落額を別に読めていなければ知らせる
        seen = due is not None and (expected in net or billed.count(expected) > 1)
        f["unproven_payout"] = bool(f["payout_total"] or any(payout)) and not seen
        self._checks(res)
        if not res.ok and all("diff" in c for c in res.checks if not c["ok"]):
            f["fix"] = find_single_fix(f, self.recheck, self.cells(f))
        res.raw_text = "\n".join("  ".join(c.text for c in l) for l in lines)
        return res

    @staticmethod
    def _dates(f, lines):
        text = "\n".join(re.sub(r"\s", "", "".join(c.text for c in l)) for l in lines)
        m = re.search(_MONTH + r"(?!分?まで)", text)      # 「2026年10月分までの集計額」のような注意書きは、対象月ではない
        if m and 1 <= int(m.group(4)) <= 12:
            f["billing_month"] = f"{_year(m):04d}-{int(m.group(4)):02d}"
        issue = near_values(lines, r"発行(年月)?日?|作成日|請求日", _find_date)
        f["issue_date"] = _iso(issue[0] if issue else None)
        if f["issue_date"] is None:                      # 見出しの無い日付: 書類の上の方にある、年の付いた最初の日付
            top = [_find_date("".join(c.text for c in l)) for l in lines[:max(8, len(lines) // 6)]]
            f["issue_date"] = _iso(next((d for d in top if d and d[0]), None))
        start = date.fromisoformat(f["issue_date"] or f["billing_month"] + "-01") if f["issue_date"] or f["billing_month"] else None
        debit = near_values(lines, r"(引落|引き?落とし|振替|口座振替)(予定)?日?", _find_date)
        f["debit_date"] = _iso(debit[0] if debit else None, start)
        if f["debit_date"] is None:                      # 「11月12日にご指定の口座から引き落とし」のような文
            m = re.search(_DATE + r"に?[^\n]{0,20}(引落|引き?落とし|振替)", text)
            f["debit_date"] = _iso((_year(m), int(m.group(4)), int(m.group(5))), start) if m else None

    @staticmethod
    def _club_lines(lines):
        found = {}
        for line in lines:
            kind = kind_of(line[0].text) if line else None
            if kind in CLUB_KINDS and kind not in found:
                amount = next((c.amount for c in line[1:] if c.amount), None)
                if amount:
                    found[kind] = {"category": kind, "amount": amount}
        return list(found.values())

    @staticmethod
    def _names_from_others(horses, pages, labels):
        """名前か番号しか読めなかった馬を、ほかの表の同じ番号の行から補う"""
        if all(h["name"] for h in horses):
            return
        names = {t["number"]: t["name"] for page in pages for table in tables_down(page, labels) for t in table.horses if t["number"] and t["name"]}
        for h in horses:
            h["name"] = h["name"] or names.get(h["club_horse_no"])

    def _checks(self, res):
        f = res.fields
        res.check("請求の対象月を読めた", f["billing_month"] is not None)
        res.check("請求金額を読めた", f["billed_total"] is not None)
        res.check("馬別の内訳を読めた", any(h["lines"] for h in f["horses"]),
                  "" if f["horses"] else "馬ごとの表を見つけられませんでした。明細は手で入れてください")
        res.check("引落(振替)日を読めた", f["debit_date"] is not None)
        if f.get("unproven_payout"):
            res.check("お支払額(分配金)を引落額と突き合わせた", False, "分配金らしい金額がありますが、引落額から引かれているか分かりません。原本を見てください")
        for label in f.get("skipped_labels") or []:
            res.check(f"「{label}」を明細に分けられた", False, "金額がありますが、引いたあとの額だけで合計に合っています。原本を見て分けてください")
        checks = self.recheck(f)
        if not all(c["ok"] for c in checks):
            for u in f.get("unknown_labels") or []:
                res.check(f"「{u['label']}」が何の金額か分からない", False, "、".join(format_yen(a) for a in u["amounts"]))
        res.checks += checks

    @staticmethod
    def recheck(f):
        """計算の検算だけ(読み終わった結果から計算し直せる)"""
        res = ParseResult("generic")
        horses = f.get("horses") or []
        for h in horses:
            if h.get("total") is not None:
                s = sum(l["amount"] for l in h["lines"])
                res.equal(f"{h['name'] or h['club_horse_no']}: 内訳の合計が小計と一致", s, h["total"],
                          f"内訳 {format_yen(s)} / 小計 {format_yen(h['total'])}")
        if horses and f.get("billed_total") is not None:
            s = sum(horse_sum(h) for h in horses) + sum(l["amount"] for l in f.get("club_lines") or [])
            res.equal("馬別の合計+会費などが請求金額と一致", s, f["billed_total"], f"{format_yen(s)} / 請求金額 {format_yen(f['billed_total'])}")
        if None not in (f.get("billed_total"), f.get("net_total")):
            res.equal("請求金額+繰越−お支払額が引落額と一致",
                      f["billed_total"] + (f.get("carryover") or 0) - (f.get("payout_total") or 0), f["net_total"])
        return res.checks

    @staticmethod
    def cells(f):
        out = [(["billed_total"], "請求金額"), (["net_total"], "引落額"), (["payout_total"], "お支払額")]
        out += [(["club_lines", i, "amount"], l["category"]) for i, l in enumerate(f.get("club_lines") or [])]
        for i, h in enumerate(f.get("horses") or []):
            who = h["name"] or h["club_horse_no"]
            out += [(["horses", i, "lines", j, "amount"], f"{who}の{l['category']}") for j, l in enumerate(h["lines"])]
            out.append((["horses", i, "total"], f"{who}の小計"))
        return out
