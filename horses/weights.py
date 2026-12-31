"""近況の本文から馬体重を拾う。登録画面の初期値と、既存の近況から拾うコマンドの両方で使う。"""
import re
import unicodedata

MIN_KG, MAX_KG = 200, 800
_UNIT = r"(?:kg|キロ(?:グラム)?)"
# 怪しい値に印を付ける条件(近況から入った記録だけ。数値と言葉はここで変える)
CHECK_RECENT_DAYS = 14          # この日数以内なら
CHECK_RECENT_CHANGE = 15        # 前の記録からこのkg以上の変化で印
CHECK_ANY_CHANGE = 30           # 間が空いていても、このkg以上の変化で印
CHECK_MIN_KG = 300              # これ未満は印
CHECK_MAX_KG = 650              # これを超えると印
CHECK_WORDS = ("目標", "理想", "前走")
_ROUGH = re.compile(r"\d{3}\s*" + _UNIT + r"?\s*台", re.I)     # 「450キロ台」
_SENTENCE_END = re.compile(r"[。!?\n]+")
# 増え方とならした線
DAYS_PER_MONTH = 30.4375
GROWTH_MIN_DAYS = 7             # 前の記録からこれより短い間隔では、増え方を出さない(1か月あたりに直すと振れが大きすぎる)
SMOOTH_WINDOW = 3               # ならした線: 直近この回数の平均
# 「馬体重は447kg」「体重:447キロ」「馬体重447」。途中に数字や文の切れ目を挟まない
_LABELLED = re.compile(r"体重[^\d\n。]{0,12}?(?<!\d)(\d{3})(?:\.\d)?(?!\d)(?!\s*(?:日|年|回|頭|円|万|m))", re.I)
# 「450キロ」。増減(+10kg)や小数の一部は拾わない
_BARE = re.compile(r"(?<![\d.+\-−])(\d{3})(?:\.\d)?\s*" + _UNIT, re.I)
# いちばん確かな形: 「6月上旬の馬体重は386キロ」「21日現在の馬体重は496kg」「12日計測の馬体重は…」、
# 行の頭の項目「■馬体重:532kg」、測尺の見出し「測尺(10月8日時点)」の次の行の「…、体重:493kg」(体高・胸囲・管囲は cm なので拾わない)
_WHEN = r"(?:\d{1,2}月\d{1,2}日|\d{1,2}日|\d{1,2}/\d{1,2}|\d{1,2}月[上中下]旬|[上中下]旬|時点|現在)"
_DATED = re.compile(_WHEN + r"\s*(?:時点|現在|計測)?\s*の\s*馬?体重\s*(?:は|が|:)?\s*(?<!\d)(\d{3})(?!\d)"
                    r"|^[\s■□●○◆◇・*\-]*馬体重\s*:\s*(\d{3})(?!\d)"
                    r"|^[^\n]*測尺[^\n]*" + _WHEN + r"[^\n]*\n[^\n]*?(?<!馬)体重\s*:?\s*(\d{3})(?!\d)", re.I | re.M)
# 数字のすぐ後ろがこれなら、見込みやおおよその数字なので採らない(「500キロ前後」「500キロは超えて」「480kgを目指し」)
_APPROX = re.compile(r"(?:\.\d)?\s*" + _UNIT + r"?\s*(?:前後|くらい|ぐらい|位|程度|ほど|台|弱|強|近く|以上|以下|超|"
                     r"[はをに]?(?:超え|越え|目指|目標|届))", re.I)   # 「492キロまで増えた」は実際の体重なので「まで」は入れない


def _numbers(pattern, text):
    """パターンに当たった数字(出てきた順、重複なし)。範囲の外と、おおよその数字は除く"""
    found = []
    for m in pattern.finditer(text):
        group = next(i for i in range(1, (pattern.groups or 0) + 1) if m.group(i))
        if not _APPROX.match(text, m.end(group)):
            found.append(int(m.group(group)))
    return list(dict.fromkeys(kg for kg in found if MIN_KG <= kg <= MAX_KG))


def find_weights(text):
    """本文にある馬体重の候補。「〜の馬体重は」の形 → 「体重」と書かれた数字 → kg の付いた数字 の順に、見つかった段の分だけを返す"""
    text = unicodedata.normalize("NFKC", text or "")
    for pattern in (_DATED, _LABELLED, _BARE):
        found = _numbers(pattern, text)
        if found:
            return found
    return []


def is_dated(kg, text):
    """その数字が「(日付・時点)の馬体重は」か、行の頭の「馬体重:」の形で書かれているか"""
    return kg in _numbers(_DATED, unicodedata.normalize("NFKC", text or ""))


def _sentences_with(kg, text):
    number = re.compile(rf"(?<![\d.]){kg}(?!\d)")
    return [s for s in _SENTENCE_END.split(unicodedata.normalize("NFKC", text or "")) if number.search(s)]


def weight_flags(kg, previous_kg=None, days=None, text=""):
    """怪しいと思う理由の一覧。previous_kg と days は前の記録の体重と、そこからの日数(無ければ None)"""
    flags = []
    if kg < CHECK_MIN_KG or kg > CHECK_MAX_KG:
        flags.append(f"ありえない範囲({kg}kg)")
    if previous_kg is not None:
        change = kg - previous_kg
        if abs(change) >= CHECK_ANY_CHANGE or (days <= CHECK_RECENT_DAYS and abs(change) >= CHECK_RECENT_CHANGE):
            flags.append(f"前回から {change:+d}kg".replace("-", "−"))
    sentences = _sentences_with(kg, text)
    words = [word for word in CHECK_WORDS if any(word in s for s in sentences)]
    if any(_ROUGH.search(s) for s in sentences):
        words.append("〜台")
    if words:
        flags.append("拾った文に" + "・".join(f"「{word}」" for word in words))
    if sentences and guess_weight(text) == kg and not is_dated(kg, text):
        flags.append("日付・時点の無い書き方")
    return flags


def guess_weight(text):
    """1つに決まる時だけ、その数字を返す(無い時・2つ以上ある時は None)。
    「〜の馬体重は」の形が1つだけなら、ほかに数字があってもそれを採る"""
    found = find_weights(text)
    return found[0] if len(found) == 1 else None
