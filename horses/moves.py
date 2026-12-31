"""近況の本文から移動(入厩・帰厩・放牧・牧場から牧場への移動)の「候補」を拾う。確定はせず、「確認が必要なもの」で見てから歩みに反映する。

拾う形: 「<日>に(<日>の検疫で)<場所>へ 移動/入厩/帰厩/到着/入場/放牧に出」。本文に日付の付いた移動が無い時だけ「昨日」「明日」なども読む。
  例(架空): 「10日の検疫で美浦・見本厩舎へ入厩しました」「3日に見本町の見本牧場へ移動して」「5日に見本ヒルズへ放牧に出ています」
済んだ移動(「しました」「しており」など)と、予定(「する予定です」「出します」など)を分ける。どちらとも読めなければ拾わない。
日付の読み方は調教時計・出走予定と同じ(training.resolve_day)。済んだ移動は近況より前、予定は近況の日付から後
(月報は、日付より数日後の移動が書かれていることがあるので、AHEAD_DAYS まで認める)。
放牧地・練習場・競馬場・病院への移動と、「〇日から」(放牧地の切り替えなど)は拾わない。
"""
import re
import unicodedata
from datetime import date, timedelta

from .raceplans import VENUES
from .training import normalize, resolve_day

HOME_KINDS = ("入厩", "帰厩")
KINDS = ("入厩", "帰厩", "放牧", "移動")
AHEAD_DAYS = 10             # 月報の日付(15日など)より後に移っていることがある。月まで書かれた済んだ移動だけ、ここまで認める
MAX_DAYS = 60               # これより前の移動(振り返りの文)と、これより先の予定は拾わない
_VERB = r"(?P<verb>移動|入厩|帰厩|到着|入場|放牧(?:に|へ)出)"
_PLACE = r"(?:(?P<place>[^。、「」『』を]{1,40}?)(?:へと?|に))?"
_DATED = re.compile(r"(?:(?P<month>\d{1,2})月)?(?P<day>\d{1,2})日(?:\([月火水木金土日]\))?(?:の検疫(?:で|にて)|付けで|に)、?" + _PLACE + _VERB)
_RELATIVE = re.compile(r"(?P<word>一昨日|昨日|本日|今日|明日|明後日)(?:の検疫で|に)?、?" + _PLACE + _VERB)
_WORDS = {"一昨日": -2, "昨日": -1, "本日": 0, "今日": 0, "明日": 1, "明後日": 2}
_DONE = re.compile(r"(?:し)?(?:ました|た(?!い|ら)|て(?:い|お|き|から|、)|、)")
_PLANNED = re.compile(r"予定|見込|します|出ます|したい|ことにな|事にな|ことが決|でしょう|思います|検討|目指")
_OFF = re.compile(r"予定でした|予定だった|延期|中止|見送|取りやめ")
_NOT_PLACE = re.compile(r"放牧地|練習場|競馬場|馬場|コース|坂路|馬房|診療|病院|クリニック|検査")
_VAGUE = re.compile(r"こちら|当地|当場|当牧場|本州|北海道$|外厩$|放牧先|^同|^(?:無事に?|一旦|再度|再び|急遽)?$")
_LEAD = re.compile(r"^(?:無事に?|一旦|再度|再び|急遽|は)")
_REGION = re.compile(r"^.*?(?:町|市|村|区|県|道|府|都|近郊)[^の]{0,4}の(?=.)")


def norm(place):
    return re.sub(r"[\s・･()]", "", unicodedata.normalize("NFKC", place or ""))


def _place(text):
    """(場所, 拾ってよいか)。はっきりしない場所(こちら・本州など)は空にする"""
    text = _LEAD.sub("", (text or "").strip()).strip()
    if _NOT_PLACE.search(text) or text in VENUES:
        return "", False
    if _VAGUE.search(text):
        return "", True
    return _REGION.sub("", text).strip(), True


def _resolve(report_date, m, planned):
    if m["month"] and not planned:
        try:
            near = date(report_date.year, int(m["month"]), int(m["day"]))
        except ValueError:
            return None
        if 0 < (near - report_date).days <= AHEAD_DAYS:
            return near
    return resolve_day(report_date, int(m["month"]) if m["month"] else None, int(m["day"]), past=not planned)


def find_moves(body, report_date):
    """戻り値: [dict(date, verb, place, planned, sentence)]。同じ日の移動は1つにまとめる"""
    text = normalize(body)
    for pattern in (_DATED, _RELATIVE):
        found = {}
        for sentence in re.split(r"(?<=。)|\n", text):
            for m in pattern.finditer(sentence):
                rest = sentence[m.end():]
                place, ok = _place(m["place"])
                if not ok or _OFF.search(rest):
                    continue
                planned = not _DONE.match(rest)
                if planned and not _PLANNED.search(rest):
                    continue
                if pattern is _DATED:
                    day = _resolve(report_date, m, planned)
                else:
                    day = report_date + timedelta(days=_WORDS[m["word"]])
                gap = (day - report_date).days if day else None
                if gap is None or not (0 <= gap <= MAX_DAYS if planned else -MAX_DAYS <= gap <= AHEAD_DAYS):
                    continue
                move = {"date": day, "verb": "放牧" if m["verb"].startswith("放牧") else m["verb"], "place": place, "planned": planned,
                        "sentence": sentence.strip()[:300]}
                same = found.setdefault((day, planned), move)
                if same is not move:
                    same["place"] = same["place"] or place
                    if move["verb"] in ("放牧", *HOME_KINDS):
                        same["verb"] = move["verb"]
        if found:
            return list(found.values())
    return []


def classify(report, move):
    """拾った移動に、種別(入厩・帰厩・放牧・移動)と、書かれていない場所を足す"""
    from .models import Race
    from .timeline import _SKIP_REPORTS, is_stable_place
    horse, place = report.horse, move["place"]
    before = [x for x in horse.reports.filter(date__lt=move["date"]).exclude(pk=report.pk).exclude(kind__in=_SKIP_REPORTS)
              .exclude(location="").values_list("location", flat=True)]          # 新しい順
    home = move["verb"] in HOME_KINDS or (move["verb"] != "放牧" and is_stable_place(place or report.location, horse.stable))
    if home:
        been = (any(is_stable_place(x, horse.stable) for x in before) or horse.races.filter(kind=Race.RESULT, date__lt=move["date"]).exists()
                or horse.status_changes.filter(to_status="入厩", date__lt=move["date"]).exists())
        kind = "帰厩" if been else "入厩"
    elif move["verb"] == "放牧" or (before and is_stable_place(before[0], horse.stable)):
        kind = "放牧"
    else:
        kind = "移動"
    if not place and not move["planned"] and report.location and is_stable_place(report.location, horse.stable) == home:
        place = report.location
    if not place and home:
        place = horse.stable_label() if horse.stable else ""
    return kind, place[:100]


def decide(report, move):
    """拾った移動をどうするか: (結果, 理由, 種別, 場所)。結果は new・skip。コマンドの --dry-run も、これで出す"""
    from django.utils import timezone

    from . import timeline
    from .models import MoveCandidate
    kind, place = classify(report, move)
    horse = report.horse
    if move["planned"] and move["date"] < timezone.localdate():
        return "skip", "過ぎた予定", kind, place
    if MoveCandidate.objects.filter(horse=horse, date=move["date"], planned=move["planned"]).exclude(status=MoveCandidate.NEW).exists():
        return "skip", "この日の候補は反映した・無視した", kind, place
    if move["planned"]:
        return "new", "", kind, place
    if horse.timeline_entries.filter(date=move["date"], kind__in=KINDS).exists():
        return "skip", "歩みに手で足してある", kind, place
    shown = any(n.date == move["date"] and n.kind == kind and norm(place) in ("", norm(n.title)) for n in timeline._moves(horse))
    if shown and not suggestion(horse, kind, place, move["date"], report)["status"]:
        return "skip", "歩みは、もうこの日付と場所", kind, place
    return "new", "", kind, place


def suggestion(horse, kind, place, day, report=None):
    """この移動がいちばん新しい動きの時に、馬のほうも変えるなら何にするか: {"status", "location"}(変えなくてよければ空)"""
    from .timeline import is_stable_place
    out = {"status": "", "location": ""}
    if not horse.is_current:
        return out
    home = kind in HOME_KINDS
    later = horse.reports.filter(date__gt=day).exclude(location="").exclude(pk=report.pk if report else None)
    if any(is_stable_place(x, horse.stable) != home for x in later.values_list("location", flat=True)):
        return out
    if not horse.status_changes.filter(date__gt=day).exists():
        if home and horse.status in ("育成中", "放牧中", "休養", "乗り出し間近", "乗り出し再開"):
            out["status"] = "入厩"
        elif kind == "放牧" and horse.status in ("入厩", "デビュー予定", "出走済み"):
            out["status"] = "放牧中"
    if place and norm(place) != norm(horse.location) and not any(norm(x) != norm(place) for x in later.values_list("location", flat=True)):
        out["location"] = place
    return out


def apply(cand, status="", update_location=False):
    """候補を歩みに反映する。status・update_location を渡した時だけ、馬のほうも変える"""
    from .models import Horse, MoveCandidate
    cand.status = MoveCandidate.DONE
    cand.save()
    if status:
        cand.horse.change_status(status, cand.date, cand.report)
    if update_location and cand.place:
        Horse.objects.filter(pk=cand.horse_id).update(location=cand.place)


def scan_report(report):
    """近況から候補を作り直す(この近況の未確認の候補だけ。反映した・無視した候補は残す)。戻り値: 作った候補のリスト"""
    from .models import MoveCandidate
    old = MoveCandidate.objects.filter(report=report)
    (old.filter(status=MoveCandidate.NEW) | old.exclude(horse_id=report.horse_id)).delete()          # 近況の馬を直した時は、前の馬から外す
    created = []
    for move in find_moves(report.body, report.date):
        action, _, kind, place = decide(report, move)
        if action == "skip":
            continue
        other = MoveCandidate.objects.filter(horse_id=report.horse_id, date=move["date"], planned=move["planned"]).first()
        if other:                       # 別の近況の同じ移動: 分かることだけ補う
            if len(place) > len(other.place):
                other.place = place
            if other.kind == "移動":
                other.kind = kind
            other.save()
            continue
        created.append(MoveCandidate.objects.create(horse_id=report.horse_id, report=report, kind=kind, date=move["date"], place=place,
                                                    planned=move["planned"], sentence=move["sentence"]))
    return created
