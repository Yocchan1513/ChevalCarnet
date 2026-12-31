"""近況の本文から出走予定の「候補」を拾う(確定はしない。「確認が必要なもの」で見てから予定に登録する)。

拾う形: 1つの文に「<日>(曜)<競馬場> … (芝|ダート)<距離>m」があり、予定の言葉(予定・視野・候補・向け・臨・登録・確定・想定・出走)
がある。騎手(「〇〇騎手」)・斤量(「〇〇騎手55kg」)・頭数(「12頭立て」)も同じ文(と次の文)から拾う。
  例(架空): 「15日中山、2歳未勝利・芝1600mに見本騎手で出走を予定」「3月8日(土)阪神6R・未勝利(ダート1400m)戦へ見本騎手56kgで出走予定」
出走した後の文(「出走しました」「出走しています」)と、近況の日付より前の日は拾わない。
日だけの日付(「12日」)は、近況の日付より前なら次の月とする(予定は近況より先のこと)。
抽選・除外の可能性が書かれていれば、候補に印(lottery)を付ける。
先の予定がある馬の近況に「回避」「取消」「延期」「見送り」「除外され」などがあれば、「予定が変わったかもしれない」候補にする。
"""
import re

from .training import normalize, resolve_day

JRA_VENUES = ["札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉"]
NAR_VENUES = ["門別", "帯広", "盛岡", "水沢", "浦和", "船橋", "大井", "川崎", "金沢", "笠松", "名古屋", "園田", "姫路", "高知", "佐賀"]
VENUES = JRA_VENUES + NAR_VENUES
PLAN = re.compile(r"(?:(\d{1,2})月)?(\d{1,2})日(?:\([月火水木金土日]\))?(?:の)?[、 ]?(" + "|".join(VENUES) + r")(?:競馬)?(.{0,40}?)"
                  r"(芝|ダート|ダ)[・ ]?(\d{3,4})\s*m")
PLAN_WORDS = re.compile(r"予定|視野|候補|向け|向か|臨|登録|確定|想定|出走|目標|検討|目指")
DONE_WORDS = re.compile(r"出走しました|出走しています")
# 騎手の名前は漢字・カタカナだけ(前の「に」「き」などを含めない)
JOCKEY = re.compile(r"([一-龥々ァ-ヶー]{2,6})騎手(?:\s*(\d{2}(?:\.\d)?)\s*kg)?")
FIELD = re.compile(r"(\d{1,2})頭立て")
LOTTERY = re.compile(r"抽選|除外の可能性|除外対象|除外濃厚")
CHANGE = re.compile(r"回避|取り消|取消|延期|見送|白紙|除外され|除外とな|除外にな|自重")


def _race_name(text):
    """競馬場と距離のあいだ(「、混合、2歳未勝利・」「6R・未勝利(」)を、レース名にする"""
    name = re.sub(r"[、・()\s]+", " ", text).strip()
    return re.sub(r"\s*(の|戦)$", "", name).strip()


def find_plans(body, report_date):
    """戻り値: [dict(date, venue, race_name, surface, distance, jockey, carried_weight, field_size, lottery, sentence)]"""
    text = normalize(body)
    sentences = [s for s in re.split(r"(?<=。)|\n", text) if s.strip()]
    out, seen = [], set()
    for i, sentence in enumerate(sentences):
        if DONE_WORDS.search(sentence) or not PLAN_WORDS.search(sentence):
            continue
        for m in PLAN.finditer(sentence):
            when = resolve_day(report_date, int(m.group(1)) if m.group(1) else None, int(m.group(2)), past=False)
            if when is None or when < report_date:
                continue
            tail = sentence[m.end():]
            near = sentence + (sentences[i + 1] if i + 1 < len(sentences) else "")
            # 騎手は距離の後ろ(無ければ次の文の「引き続き〇〇騎手」など)
            jockey = JOCKEY.search(tail) or JOCKEY.search(sentences[i + 1] if i + 1 < len(sentences) else "")
            field = FIELD.search(near)
            key = (when, m.group(3), int(m.group(6)))
            if key in seen:
                # 同じ近況に同じ予定が2回: 先の分に無い項目を補う
                first = next(p for p in out if (p["date"], p["venue"], p["distance"]) == key)
                if jockey and not first["jockey"]:
                    first["jockey"], first["carried_weight"] = jockey.group(1), jockey.group(2)
                if field and not first["field_size"]:
                    first["field_size"] = int(field.group(1))
                first["lottery"] = first["lottery"] or bool(LOTTERY.search(near))
                continue
            seen.add(key)
            out.append({"date": when, "venue": m.group(3), "race_name": _race_name(m.group(4)),
                        "surface": "ダート" if m.group(5) in ("ダ", "ダート") else "芝", "distance": int(m.group(6)),
                        "jockey": jockey.group(1) if jockey else "", "carried_weight": jockey.group(2) if jockey and jockey.group(2) else None,
                        "field_size": int(field.group(1)) if field else None, "lottery": bool(LOTTERY.search(near)),
                        "sentence": sentence.strip()[:300]})
    return out


def find_change(body):
    """予定が変わったかもしれない文(無ければ空)"""
    for sentence in re.split(r"(?<=。)|\n", normalize(body)):
        if CHANGE.search(sentence):
            return sentence.strip()[:300]
    return ""


def decide(report, plan):
    """拾った予定をどうするか: (結果, 理由, 同じ日の予定)。結果は new(候補を作る)・differs(予定と違う候補を作る)・skip(作らない)。
    コマンドの --dry-run も、これで「作る・作らない」を出す(実際に作るものと同じにする)"""
    from .models import Race, RaceCandidate
    if Race.objects.filter(horse_id=report.horse_id, date=plan["date"], kind=Race.RESULT).exists():
        return "skip", "同じ日にレースの結果がある", None
    same_day = Race.objects.filter(horse_id=report.horse_id, date=plan["date"], kind=Race.PLAN).first()
    if same_day and _same(same_day, plan):
        return "skip", "同じ予定が登録済み", None
    done = RaceCandidate.objects.filter(horse_id=report.horse_id, kind=RaceCandidate.PLAN, date=plan["date"], venue=plan["venue"],
                                        distance=plan["distance"]).exclude(status=RaceCandidate.NEW)
    if done.exists():
        return "skip", "この予定の候補は登録した・無視した", None
    return ("differs", "登録済みの予定と中身が違う", same_day) if same_day else ("new", "", None)


def scan_report(report):
    """近況から候補を作り直す(この近況の未確認の候補だけ。登録した・無視した候補は残す)。戻り値: 作った候補のリスト"""
    from .models import Race, RaceCandidate
    RaceCandidate.objects.filter(report=report, status=RaceCandidate.NEW).delete()
    kept = RaceCandidate.objects.filter(report=report).exclude(status=RaceCandidate.NEW)
    created = []
    for plan in find_plans(report.body, report.date):
        action, _, same_day = decide(report, plan)
        if action == "skip":
            continue
        other = RaceCandidate.objects.filter(horse_id=report.horse_id, kind=RaceCandidate.PLAN, date=plan["date"],
                                             venue=plan["venue"], distance=plan["distance"]).exclude(report=report).first()
        if other:
            # 別の近況に同じ予定の候補がある: 未確認なら、新しい近況の分かることで補う(何度も同じ候補を出さない)
            if other.status == RaceCandidate.NEW and report.date >= other.report.date:
                for key in ("race_name", "jockey", "carried_weight", "field_size", "sentence"):
                    if plan[key]:
                        setattr(other, key, plan[key])
                other.lottery = plan["lottery"]
                other.report = report
                other.save()
            continue
        created.append(RaceCandidate.objects.create(horse_id=report.horse_id, report=report, kind=RaceCandidate.PLAN,
                                                    race=same_day, **plan))
    sentence = find_change(report.body)
    if sentence and not kept.filter(kind=RaceCandidate.CHANGE).exists():
        plan = (Race.objects.filter(horse_id=report.horse_id, kind=Race.PLAN, plan_status="予定", date__gte=report.date)
                .order_by("date").first())
        if plan:
            created.append(RaceCandidate.objects.create(horse_id=report.horse_id, report=report, kind=RaceCandidate.CHANGE,
                                                        date=plan.date, venue=plan.venue, race_name=plan.race_name,
                                                        race=plan, sentence=sentence))
    return created


def _same(race, plan):
    """登録済みの予定と、候補の中身が同じか(書かれていない項目は比べない)"""
    pairs = [(race.venue, plan["venue"]), (race.distance, plan["distance"]), (race.surface, plan["surface"]), (race.jockey, plan["jockey"])]
    return all(not a or not b or a == b for a, b in pairs)


def circuit_of(venue):
    from .models import Race
    return Race.NAR if venue in NAR_VENUES else Race.JRA
