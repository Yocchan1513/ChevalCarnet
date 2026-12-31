"""1頭ぶんの情報を、外部の AI に貼り付けて相談しやすい Markdown にする。

貼り付け先が外部でも困らないよう、ここに書く項目だけを出す。
愛馬番号・持口・総口数・出資金のメモ・近況のURL・お金の情報は入れない。
馬・近況・レースの自分用メモは、「メモも入れる」を選んだ時だけ入れる。
近況の本文は手を加えない(ただし本文に書いてあることは、そのまま外に出る)。
"""
import re
from datetime import date

from django.utils import timezone

from .models import Race, with_weight_changes, with_weight_flags

RANGES = [("5", "直近5件"), ("10", "直近10件"), ("since", "この日付以降"), ("all", "全部")]
DEFAULT_RANGE = "5"
RECENT_WEIGHTS = 3


def _date(d):
    return f"{d:%Y/%m/%d}"


def parse_range(params):
    """画面の条件 → (範囲, 日付, 誤りの説明)。誤りの時は既定の範囲にする"""
    key = params.get("range") or DEFAULT_RANGE
    if key not in dict(RANGES):
        return DEFAULT_RANGE, None, "範囲の指定が正しくないので、直近5件にしました。"
    if key != "since":
        return key, None, ""
    try:
        return key, date.fromisoformat(params.get("since", "")), ""
    except ValueError:
        return DEFAULT_RANGE, None, "日付を指定してください(直近5件にしました)。"


def _select_reports(horse, key, since):
    reports = horse.reports.select_related("weight")
    if key == "since":
        return list(reports.filter(date__gte=since))
    return list(reports) if key == "all" else list(reports[:int(key)])


def _stable(horse):
    label = horse.stable_label() or horse.stable_area
    if label and horse.stable_planned:
        label += "(入厩予定)"
    return label


def _intro(horse, age):
    facts = [f"{age}歳" if age is not None else "", horse.sex, horse.status, f"在厩地 {horse.location}" if horse.location else ""]
    return "以下は一口馬主の出資馬の近況です。" + "・".join(f for f in facts if f)


def weight_summary(horse):
    # 確認していない ⚠ の値には印を付ける(判定は推移タブと同じ。前の記録と比べるので全件で判定する)
    recent = with_weight_flags(horse.weights.select_related("report"))[-RECENT_WEIGHTS:]
    if not recent:
        return "記録なし"
    mark = lambda w: "（要確認）" if w.flags else ""
    values = [f"{w.kg}{mark(w)}" for w in recent[:-1]] + [f"{recent[-1].kg}kg{mark(recent[-1])}"]
    span = _date(recent[0].date) if len(recent) == 1 else f"{_date(recent[0].date)}〜{_date(recent[-1].date)}"
    return f"直近{len(recent)}回:" + " → ".join(values) + f"({span})"


def _fenced(text):
    # 本文の中の ``` で囲みが閉じないよう、本文より長い印で囲む
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}text", text, fence]


def _report(report, memo=False):
    lines = [f"### {_date(report.date)} {report.kind}"]
    if report.location:
        lines.append(f"- 在厩場所:{report.location}")
    weight = getattr(report, "weight", None)
    if weight:
        lines.append(f"- 馬体重:{weight.kg}kg")
    lines.append("")
    if report.body:
        lines += _fenced(report.body)
    else:
        lines.append("(本文なし)")
    if memo and report.note:
        lines += ["", "自分用メモ:", *_fenced(report.note)]
    return "\n".join(lines)


def _race(race, memo=False):
    head = f"- {_date(race.date)} {race.race_name or '(名前なし)'}"
    place = "・".join(p for p in (race.venue, race.get_circuit_display()) if p)
    parts = [f"{race.result_label()}着" if race.result_label().isdigit() else race.result_label(), race.course_display]
    for label, value, unit in (("馬場", race.going, ""), ("天気", race.weather, ""), ("騎手", race.jockey, ""), ("斤量", race.carried_weight, "kg"),
                               ("枠番", race.gate_number, ""), ("馬番", race.horse_number, ""), ("頭数", race.field_size, ""),
                               ("人気", race.popularity, ""), ("単勝オッズ", race.win_odds, ""), ("タイム", race.time_display, ""),
                               ("着差", race.margin, ""), ("上がり3F", race.last_3f, ""), ("通過順", race.passing, "")):
        if value not in (None, ""):
            parts.append(f"{label} {value}{unit}")
    if race.kind == Race.PLAN:
        parts.append(f"状態 {race.plan_status}")
    if race.weight_kg:
        change = "" if race.weight_change is None else f"({race.weight_change:+d})"
        parts.append(f"馬体重 {race.weight_kg}kg{change}")
    if memo and race.memo:
        parts.append(f"自分用メモ {race.memo}")
    return f"{head}({place}):" + " / ".join(p for p in parts if p)


def build_markdown(horse, key=DEFAULT_RANGE, since=None, memo=False):
    age = horse.age()
    basics = [("馬名", horse.name), ("性別", horse.sex), ("年齢", f"{age}歳" if age is not None else ""), ("父", horse.sire), ("母", horse.dam),
              ("母の父", horse.dam_sire), ("厩舎と所属", _stable(horse)), ("ステータス", horse.status), ("在厩地", horse.location), ("クラブ", horse.club.name)]
    reports = _select_reports(horse, key, since)
    total = horse.reports.count()
    scope = f"{since:%Y/%m/%d} 以降の{len(reports)}件" if key == "since" else "全部" if key == "all" else f"直近{len(reports)}件"
    races = with_weight_changes(horse.races.all())
    made = f"(作成: {timezone.localtime():%Y/%m/%d %H:%M}。この時点の内容です)"
    sections = [_intro(horse, age) + "\n" + made, f"# {horse.name}", "## 基本情報", "\n".join(f"- {label}:{value or '未登録'}" for label, value in basics),
                *(["## 自分用メモ", "\n".join(_fenced(horse.memo))] if memo and horse.memo else []),
                "## 馬体重", weight_summary(horse), f"## 近況({scope} / 全{total}件。新しい順)"]
    sections += [_report(r, memo) for r in reports] or ["該当する近況はありません。"]
    sections += ["## レースの記録", "\n".join(_race(r, memo) for r in races) or "記録なし"]
    # 改行の形だけそろえる(フォームから入った本文は CRLF。文字は変えない)
    return "\n\n".join(sections).replace("\r\n", "\n") + "\n"
