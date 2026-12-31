"""近況の本文から調教時計を拾う(近況の登録画面とコマンドで共通)。

3つの書き方を読む(どれも、近況の種別は問わない):
  文の形: 「<日>に<コース>にて<騎乗者>が騎乗して(<併せ>で)追い切りが行われて、<時計>を<強さ>で計時し、<併せの結果>」。
          「<日>現在、<コース>にて…、<時計>の時計で乗られており」は追い切りでない(乗り込み)
          騎乗者は「<騎乗者>が騎乗して/跨って」の、助手・調教助手・〇〇騎手・調教師などで終わるもの。
          併せは時計の前(「坂路を3頭併せで、<時計>を計時」)か、時計のすぐ後ろ(「<時計>を3頭併せの真ん中で計時」)
  まとまりの形: コースの行 → 「[騎乗者] <時計> [強さ]」の行 → 併せの行(内・中・外で始まる)。日付は近況の日付
                (まとまりの前の文に「<日>(曜)」と追い切り・調整があれば、その日)
  見出しの形: 「追い切り【CWチップコース】 2026-10-07撮影」の行 → 時計の行(動画の題名など)。【】の中がコース、
              「追い切り」か「乗り込み」かは書かれたとおり。日付は見出しの日(無い・近況より後なら近況の日付)
時計は「52.8-38.4-25.1-12.6」の形(累計。後ろほど小さい)か、「16.4-15.7-15.1」の形(1ハロンごとのラップ。値がすべて10.5〜20秒)。
どちらとも決められない並びは ⚠ にする。
日だけの日付(「12日」)は、近況の日付より後なら前の月とする(時計は近況より前のこと)。
"""
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

SPLITS = re.compile(r"(?<![\d.])\d{2,3}\.\d(?:\s*-\s*\d{2,3}\.\d){1,7}(?![\d.])")
COURSE_WORDS = [("坂路", "坂路"), ("ウッド", "ウッド"), ("CW", "ウッド"), ("W", "ウッド"), ("ポリ", "ポリトラック"),
                ("芝", "芝"), ("ダート", "ダート")]
STRENGTHS = ["ほぼ馬なり", "馬なり", "馬也", "末強め", "G前仕掛け", "G強", "強め", "一杯", "仕掛"]
STRENGTH_NAMES = {"馬也": "馬なり", "G強": "ゴール前強め"}
RESULTS = ["先着", "同入", "併入", "遅れ"]
# 騎乗者: 「<騎乗者>が騎乗して」「<騎乗者>が跨って」の <騎乗者>。助手・調教助手・〇〇騎手・調教師などで終わるものだけ
RIDER = re.compile(r"([^\s、。にてがでは]{0,10}?(?:騎手|助手|調教師|厩務員|騎乗スタッフ|スタッフ))が(?:騎乗|跨|乗)")
# 併せ: 「3頭併せの真ん中」「3頭併せで」「併せ馬」。時計の前(「坂路を3頭併せで、<時計>を計時」)か、
# 時計のすぐ後ろ(「<時計>を3頭併せの真ん中で計時」)に書かれたもの
PARTNER = re.compile(r"(\d頭併せ(?:の[^\s、。で]+)?|併せ馬)")
LIGHT = re.compile(r"の時計で乗|で乗られて|乗り込まれて|乗り込んで")
DAY = re.compile(r"(?:(\d{1,2})月)?(\d{1,2})日")
# 確かめる値: ラスト1F(秒)。値がすべてこの範囲に入る並びは、1ハロンごとのラップ(牧場の「16.4-15.7-15.1」など)
LAST_1F_RANGE = (10.5, 20.0)
LAP_RANGE = LAST_1F_RANGE


def _values(splits):
    return [float(x) for x in splits.split("-")]


def shape(splits):
    """時計の並びの形: laps(1ハロンごとのラップ。値がすべて1ハロンぶん)・cumulative(累計。…-3F-1F など、後ろほど小さい)・unknown(決められない)"""
    try:
        values = _values(splits)
    except ValueError:
        return "unknown"
    if len(values) >= 2 and all(LAP_RANGE[0] <= v <= LAP_RANGE[1] for v in values):
        return "laps"
    if all(a > b for a, b in zip(values, values[1:])):
        return "cumulative"
    return "unknown"


def is_laps(splits):
    return shape(splits) == "laps"


@dataclass
class Found:
    date: date
    splits: str
    course: str = "その他"
    course_text: str = ""
    workout: bool = True
    rider: str = ""
    strength: str = ""
    partner: str = ""
    notes: list = field(default_factory=list)   # 拾う時に気づいたこと(⚠ の理由)


def normalize(text):
    return unicodedata.normalize("NFKC", text or "").replace("\r\n", "\n")


def resolve_day(report_date, month, day, past=True):
    """日だけ(・月と日)の日付を、近況の日付から決める。past=True は近況より前のこと(時計)、False は先のこと(出走予定)"""
    try:
        if month:
            d = date(report_date.year, month, day)
            if past and d > report_date:
                d = date(report_date.year - 1, month, day)
            elif not past and (report_date - d).days > 180:
                d = date(report_date.year + 1, month, day)
            return d
        y, m = report_date.year, report_date.month
        if past and day > report_date.day:
            y, m = (y, m - 1) if m > 1 else (y - 1, 12)
        elif not past and day < report_date.day:
            y, m = (y, m + 1) if m < 12 else (y + 1, 1)
        return date(y, m, day)
    except ValueError:
        return None


def course_of(text):
    for word, name in COURSE_WORDS:
        if word in text:
            return name
    return ""


def _strength(text):
    for s in STRENGTHS:
        if s in text:
            return STRENGTH_NAMES.get(s, s)
    return ""


def _clean(splits):
    return re.sub(r"\s+", "", splits)


def check(splits, course):
    """値の確かめ: ⚠ の理由のリスト(無ければ空)"""
    try:
        values = [float(x) for x in splits.split("-")]
    except ValueError:
        return ["時計の形が読めません"]
    notes = []
    if shape(splits) == "unknown":
        notes.append("累計の時計か、1ハロンごとのラップか分かりません")
    if not LAST_1F_RANGE[0] <= values[-1] <= LAST_1F_RANGE[1]:
        notes.append(f"ラスト1F が {values[-1]:.1f}秒")
    if not course or course == "その他":
        notes.append("コースが分かりません")
    return notes


HEADING = re.compile(r"(追い?切り?|乗り?込み?)\s*【\s*([^】\n]{1,50}?)\s*】")
HEADING_DAY = re.compile(r"(?:(\d{4})\s*[-/.年]\s*)?(\d{1,2})\s*[-/月]\s*(\d{1,2})(?!\d)")


def _heading_day(text, report_date):
    m = HEADING_DAY.search(text)
    if not m:
        return report_date
    year, month, day = m.groups()
    if not year:
        return resolve_day(report_date, int(month), int(day)) or report_date
    try:
        when = date(int(year), int(month), int(day))
    except ValueError:
        return report_date
    return when if when <= report_date else report_date


def _headings(text, report_date):
    """見出しの形(「追い切り【コース】 日付撮影」の行と、その下の時計の行)"""
    lines = text.split("\n")
    out, used = [], set()
    for i, line in enumerate(lines):
        head = HEADING.search(line)
        if not head:
            continue
        rest = line[head.end():]
        inline = SPLITS.search(rest)
        when = _heading_day(rest[:inline.start()] if inline else rest, report_date)
        for row in [rest] if inline else lines[i + 1:]:
            if not row.strip():
                continue
            m = SPLITS.search(row)
            # 時計の行: 時計の前は騎乗者だけ、後ろは強さだけ。ほかの文が来たら、この見出しはそこまで
            before, after = ("", row[m.end():].strip()) if m and inline else (row[:m.start()].strip(), row[m.end():].strip()) if m else ("", "")
            if not m or len(before) > 10 or len(after) > 10 or "。" in row:
                break
            out.append(Found(date=when, splits=_clean(m.group(0)), course=course_of(head.group(2)) or "その他", course_text=head.group(2),
                             workout=head.group(1).startswith("追"), rider=before, strength=_strength(after)))
            used.add(m.group(0))
    return out, used


def _blocks(text, report_date):
    """まとまりの形(コースの行・時計の行・併せの行)"""
    lines = text.split("\n")
    out, used = [], set()
    for i, line in enumerate(lines):
        m = SPLITS.search(line)
        if not m or i == 0:
            continue
        head = lines[i - 1].strip()
        # 時計の行: 時計の前は騎乗者だけ、後ろは強さだけ(文の途中の時計は文の形で読む)
        before, after = line[:m.start()].strip(), line[m.end():].strip()
        if not head or SPLITS.search(head) or len(head) > 20 or "。" in head or len(before) > 10 or len(after) > 10 or "。" in line:
            continue
        course = course_of(head)
        if not course:
            continue
        partners = []
        for nxt in lines[i + 1:i + 4]:
            nxt = nxt.strip()
            if not nxt or not re.match(r"[内中外]", nxt) or "併" not in nxt:
                break
            partners.append(nxt)
        # まとまりの前の文に「<日>(曜)」と追い切り・調整があれば、その日。無ければ近況の日付
        when = report_date
        intro = "\n".join(lines[:i - 1])
        for sentence in re.split(r"[。\n]", intro):
            key = re.search(r"追い切|調整", sentence)
            if key:
                # 追い切り・調整の言葉の、すぐ前に書かれた日(「3日(月)は坂路で一本追い切り、6日(木)に移動」なら 3日)
                days = re.findall(r"(?:(\d{1,2})月)?(\d{1,2})日\s*\(", sentence[:key.start()])
                if days:
                    month, day = days[-1]
                    when = resolve_day(report_date, int(month) if month else None, int(day)) or when
        splits = _clean(m.group(0))
        partner = " ".join(partners)
        out.append(Found(date=when, splits=splits, course=course, course_text=head, workout=True, rider=before,
                         strength=_strength(after), partner=partner[:200]))
        used.add(m.group(0))
    return out, used


def _sentences(text, report_date, used):
    """文の形(週報など)"""
    out = []
    for sentence in re.split(r"[。\n]", text):
        for m in SPLITS.finditer(sentence):
            if m.group(0) in used:
                continue
            before, after = sentence[:m.start()], sentence[m.end():]
            when, notes = report_date, []
            days = list(DAY.finditer(before))
            if days:
                last = days[-1]
                when = resolve_day(report_date, int(last.group(1)) if last.group(1) else None, int(last.group(2))) or report_date
            else:
                notes.append("日付が書かれていないので、近況の日付にしました")
            course = course_of(before)
            rider = RIDER.search(before)
            # 時計の後ろは、「計時」までの短い範囲だけ(後ろの文の別の話を拾わない)
            partner = PARTNER.search(before) or PARTNER.search(after.split("計時")[0][:20])
            result = next((r for r in RESULTS if r in after), "")
            partner_text = " ".join(x for x in (partner.group(1) if partner else "", result) if x)
            out.append(Found(date=when, splits=_clean(m.group(0)), course=course or "その他", course_text=course,
                             workout=not LIGHT.search(after[:20] + before[-10:]) and ("追い切" in sentence or "計時" in after),
                             rider=rider.group(1) if rider else "", strength=_strength(after[:15]), partner=partner_text[:200],
                             notes=notes))
    return out


def find_times(body, report_date):
    """本文の調教時計を拾う。戻り値: [Found](同じ日・同じ時計は1つ)"""
    text = normalize(body)
    headings, used = _headings(text, report_date)
    blocks, block_used = _blocks(text, report_date)
    blocks = [f for f in blocks if f.splits not in {_clean(u) for u in used}]      # 見出しの形で読めたものは、そちらを採る
    found, seen = [], set()
    for f in headings + blocks + _sentences(text, report_date, used | block_used):
        key = (f.date, f.splits)
        if key in seen:
            continue
        seen.add(key)
        f.notes = f.notes + check(f.splits, f.course)
        found.append(f)
    return found


# 読み直しで本文から決め直す項目(区分 workout は、手で切り替えていない時だけ)
READ_FIELDS = ("course", "course_text", "rider", "strength", "partner")
FIELD_NAMES = {"course": "コース", "course_text": "コース(書かれたとおり)", "rider": "騎乗者", "strength": "強さ", "partner": "併せ",
               "workout": "区分"}


def _values_of(f):
    return {"course": f.course, "course_text": f.course_text[:50], "rider": f.rider[:50], "strength": f.strength[:20],
            "partner": f.partner[:200], "workout": f.workout}


def plan_sync(report):
    """近況の本文と、今入っている時計を比べる(何も書き換えない)。
    戻り値: dict(create=[Found], update=[(TrainingTime, {項目: (前, 後)})], delete=[TrainingTime], skip=[Found])。
    同じ日・同じ時計の記録はそのまま残して中身だけ直す(「確認した」の印と、手で切り替えた区分を残す)。
    同じ馬・同じ日・同じ時計がほかの近況や手入力で入っていれば、作らない(週報が前の時計を繰り返す時など)"""
    from .models import TrainingTime
    existing = {(t.date, t.splits): t for t in report.training_times.all()}
    plan = {"create": [], "update": [], "delete": [], "skip": []}
    for f in find_times(report.body, report.date):
        record = existing.pop((f.date, f.splits), None)
        if record is None:
            if TrainingTime.objects.filter(horse_id=report.horse_id, date=f.date, splits=f.splits).exists():
                plan["skip"].append(f)
            else:
                plan["create"].append(f)
            continue
        new = _values_of(f)
        if record.workout_manual:
            del new["workout"]
        changes = {k: (getattr(record, k), v) for k, v in new.items() if getattr(record, k) != v}
        if changes:
            plan["update"].append((record, changes))
    plan["delete"] = list(existing.values())
    return plan


def describe_change(changes):
    """更新の中身の短い説明(「騎乗者 (空) → 助手」)。本文は出さない"""
    def show(v):
        if isinstance(v, bool):
            return "追い切り" if v else "乗り込み"
        return v or "(空)"
    return "、".join(f"{FIELD_NAMES[k]} {show(a)} → {show(b)}" for k, (a, b) in changes.items())


def sync_report(report, plan=None):
    """近況から入れた調教時計を、本文に合わせて直す(足す・直す・消す)。戻り値: plan_sync の結果(行ったこと)"""
    from .models import TrainingTime
    plan = plan or plan_sync(report)
    for record in plan["delete"]:
        record.delete()
    for record, changes in plan["update"]:
        for k, (_, v) in changes.items():
            setattr(record, k, v)
        record.save(update_fields=list(changes))
    for f in plan["create"]:
        TrainingTime.objects.create(horse_id=report.horse_id, date=f.date, splits=f.splits, source=TrainingTime.REPORT,
                                    report=report, **_values_of(f))
    return plan


def flags(record):
    """表示のたびに判定する ⚠ の理由(近況から入ったもので、確認していないものだけ)"""
    if record.source != record.REPORT or record.checked_splits == record.splits:
        return []
    return check(record.splits, record.course)


def with_flags(records):
    records = list(records)
    for r in records:
        r.flags = flags(r)
    return records
