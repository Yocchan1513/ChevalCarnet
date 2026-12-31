"""愛馬の歩み: レース・ステータスの移り変わり・近況の在厩場所・見込みから、1頭の縦のタイムラインを組み立てる。

自動の分は保存せず、表示のたびに作る(元の記録を直せば、ここも変わる)。手で足した分だけを TimelineEntry に持つ。

日付の決め方:
- 出走結果はレースの日。出走予定・出走確定は、これからのレースなら今の段階をレースの日に置き、
  済んだ段階は、分かった日(Race.planned_on・confirmed_on)に置く(空ならレースの日)
- 写真は撮影日(無ければ近況の日付)で、近い出来事に添える。近い出来事が無ければ月ごとの「写真」の行にまとめる
- 放牧・帰厩は、ステータスを変えた日か、在厩場所が変わった近況の日付(実際に移った日とは数日ずれることがある)。
  近況から拾った移動の候補(MoveCandidate)を反映すると、その日付と行き先になる
"""
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from core.formats import format_month

from .models import OUTLOOK_KINDS, MoveCandidate, Race, RaceCandidate, with_weight_changes

RACE, MOVE, PHOTO, OTHER = "race", "move", "photo", "other"
GROUPS = {"all": "すべて", RACE: "レース", MOVE: "移動", PHOTO: "写真", OTHER: "その他"}
ORDERS = {"new": "新しい順", "old": "古い順"}
# 種別 → (絞り込みの組, 色の組)。色は app.css の .tl-*
KINDS = {"出走予定": (RACE, "plan"), "出走確定": (RACE, "fixed"), "出走結果": (RACE, "result"), "次走想定": (RACE, "next"),
         "放牧": (MOVE, "away"), "帰厩": (MOVE, "home"), "入厩": (MOVE, "home"), "移動": (MOVE, "away"), "写真": (PHOTO, "photo")}
# 同じ日の並び(古い順の時): 移動 → 予定 → 確定 → 結果 → そのほか
_RANK = {"入厩": 0, "帰厩": 0, "出走予定": 1, "出走確定": 2, "出走結果": 3, "放牧": 4, "移動": 4}
# 在厩場所がトレセン・厩舎か。「〇〇トレーニングセンター」は民間の施設のことがあるので、栗東・美浦が付く時だけ
_STABLE = re.compile(r"トレセン|栗東|美浦|厩舎")
_NEAR = re.compile(r"近郊|近隣")
# レースの日の競馬場や撮影場所が入るので、移動の手がかりにしない近況の種類
_SKIP_REPORTS = ("レース結果", "写真")
_HOME_KINDS = ("入厩", "帰厩")
_AWAY_STATUSES, _HOME_STATUSES = ("放牧中", "休養"), ("入厩",)
PHOTO_DAYS = 7           # 写真を添える出来事は、前後この日数までのいちばん近いもの
PHOTOS_SHOWN = 3         # 1行に出す枚数(残りは「ほかN枚」。拡大表示では全部を送れる)
LEAVE_DAYS = 14          # 放牧・休養に変えてから、実際に移るまでの猶予(この間に厩舎の近況があっても、帰厩にしない)
_NOTABLE_STATUSES = ("乗り出し再開", "引退", "出資終了")


@dataclass
class Node:
    date: date
    kind: str
    title: str = ""
    when: str = ""                  # 日付の代わりに出す時期(「2027年2月下旬」)
    lines: list = field(default_factory=list)
    tags: list = field(default_factory=list)
    source: str = ""                # どこから作ったか
    url: str = ""                   # 元の記録を直す画面
    url_label: str = "編集"
    confirm_url: str = ""           # 「出走確定にする」
    entry: object = None            # 手で足した分(TimelineEntry)
    remove_url: str = ""            # 「歩みから外す」(反映した移動の候補)
    photos: list = field(default_factory=list)      # 日付の古い順
    seq: int = 0
    divider: bool = False           # この前に「今日」の印を入れる

    @property
    def group(self):
        return KINDS.get(self.kind, (OTHER, ""))[0]

    def photo_links(self):
        """小さい写真のリンク(ライトボックスは、この行の写真だけを前後に送る)。
        写真の多い馬でも歩みを開く速さを保つため、テンプレートの部品(_lb_attrs.html)を1枚ずつ読まずに、ここで組み立てる。
        属性の中身は _lb_attrs.html と同じにする"""
        group, shown, rest = f"tl-{self.photos[0].pk}", [], []
        base = reverse("photo_variant", args=[0, "large"]), reverse("photo_variant", args=[0, "small"]), reverse("photo_file", args=[0, "full"])
        for i, p in enumerate(self.photos):
            large, small, original = (u.replace("/0/", f"/{p.pk}/", 1) for u in base)
            large, small = f"{large}?v={p.variants}", f"{small}?v={p.variants}"
            line = _join(f"{p.taken_on:%Y/%m/%d}" if p.taken_on else "", p.taken_at, p.caption)
            attrs = format_html('href="{}" hx-boost="false" data-lightbox="{}" data-lb-item data-full="{}" data-original="{}" data-line1="{}" data-line2="出典: {}"',
                                large, group, large, original, line, p.get_source_display())
            if i < PHOTOS_SHOWN:
                shown.append(format_html('<a {} target="_blank" rel="noopener"><img src="{}" alt="{}" loading="lazy" decoding="async" width="88" height="66"></a>',
                                         attrs, small, p.caption or "写真"))
            else:
                rest.append(format_html("<a {}></a>", attrs))
        if rest:
            shown.append(format_html('<a href="{}" target="_blank" rel="noopener" hx-boost="false" class="tl-more" data-lightbox="{}" data-index="{}">ほか{}枚</a><span hidden>{}</span>',
                                     self.photos[PHOTOS_SHOWN].large_url, group, PHOTOS_SHOWN, len(rest), mark_safe("".join(rest))))
        return mark_safe("".join(shown))

    @property
    def tone(self):
        return KINDS.get(self.kind, (OTHER, "other"))[1]


def is_stable_place(location, stable=""):
    """在厩場所がトレセン・厩舎か(牧場なら False)"""
    text = unicodedata.normalize("NFKC", location or "")
    if _NEAR.search(text):
        return False
    return bool(_STABLE.search(text) or (stable and stable in text))


def _day(d):
    return f"{d:%Y/%m/%d} ({'月火水木金土日'[d.weekday()]})"


def _join(*parts):
    return " ".join(str(p) for p in parts if p)


def _race_title(r):
    return _join(r.venue, r.race_name, r.course_display) or "レース"


def _races(horse, today):
    races = with_weight_changes(horse.races.all())
    results = sorted((r for r in races if r.kind == Race.RESULT), key=lambda r: (r.date, r.id))
    result_days = {r.date for r in results}
    counted = [r for r in results if r.counts_in_record]
    first_run = counted[0] if counted else None
    first_win = next((r for r in counted if r.finish == 1), None)
    nodes = []
    for r in results:
        tags = [t for t, on in (("初出走", r is first_run), ("初勝利", r is first_win)) if on]
        place = f"{r.finish}着" if r.outcome == "完走" and r.finish else r.outcome
        field_size = f"({r.field_size}頭)" if r.field_size and r.finish else ""
        weight = ""
        if r.weight_kg:
            change = "" if r.weight_change is None else f"({'±0' if r.weight_change == 0 else f'{r.weight_change:+d}'.replace('-', '−')})"
            weight = f"馬体重 {r.weight_kg}kg{change}"
        nodes.append(Node(r.date, "出走結果", _join(_race_title(r)), tags=[place + field_size, *tags],
                          lines=[x for x in (_join(f"{r.jockey}騎手" if r.jockey else "", f"{r.popularity}番人気" if r.popularity else "",
                                                   f"タイム {r.time_display}" if r.time_display else ""), weight, r.memo) if x],
                          source="レースの記録", url=reverse("race_update", args=[r.pk]), seq=r.pk))
    for r in (r for r in races if r.kind == Race.PLAN):
        over = r.date in result_days or r.date < today or r.plan_status in ("回避", "除外")
        tags = [r.plan_status] if r.plan_status in ("回避", "除外") else []
        common = {"title": _race_title(r), "url": reverse("race_update", args=[r.pk]), "source": "レースの記録", "seq": r.pk}
        # 今の段階はレースの日に、済んだ段階は分かった日に置く
        plan_day = r.planned_on if r.planned_on and (over or r.confirmed_on) else r.date
        fixed_day = r.confirmed_on if over else r.date

        def lines(day):         # レースの日と違う日に置いた時だけ、いつのレースかを書く
            return [x for x in (_join("" if day == r.date else f"{_day(r.date)} の出走", f"{r.jockey}騎手" if r.jockey else ""), r.memo) if x]

        nodes.append(Node(plan_day, "出走予定", tags=tags, lines=lines(plan_day), confirm_url="" if over or r.confirmed_on else reverse("race_confirm", args=[r.pk]), **common))
        if r.confirmed_on:
            nodes.append(Node(fixed_day, "出走確定", lines=lines(fixed_day), **common))
    return nodes


def _moves(horse):
    """放牧・帰厩(入厩)。ステータスの移り変わりと、近況の在厩場所の変わり目を合わせ、同じ移動を2回出さない。
    反映した移動の候補がいちばん確か: 近くの自動の分は、その日付と行き先に直す"""
    signals, sources = [], {}
    for c in horse.move_candidates.filter(status=MoveCandidate.DONE, planned=False):
        signals.append((c.date, -1, c.pk, "move", c))
        sources[c.report_id] = c.kind in _HOME_KINDS
    for r in horse.reports.exclude(kind__in=_SKIP_REPORTS).exclude(location="").only("id", "date", "location", "kind", "horse_id"):
        signals.append((r.date, 0, r.pk, "place", r))
    for c in horse.status_changes.select_related("report"):
        signals.append((c.date, 1, c.pk, "status", c))
    for d in horse.races.filter(kind=Race.RESULT).values_list("date", flat=True):
        signals.append((d, 2, 0, "ran", None))
    away, been_home, last, nodes = None, False, None, []       # away: None = まだ分からない、last = 直前の移動
    for day, _, pk, what, obj in sorted(signals, key=lambda s: s[:3]):
        if what == "ran":
            away, been_home = False, True
            continue
        if what == "move":
            at_stable = obj.kind in _HOME_KINDS
            same = away is (not at_stable) and last and not last.remove_url and 0 <= (day - last.date).days <= LEAVE_DAYS
            if same and (obj.kind != "移動" or last.title in ("", obj.place)):
                nodes.remove(last)
            last = Node(day, obj.kind, obj.place, source="近況から拾った移動", url=reverse("move_update", args=[pk]),
                        remove_url=reverse("move_ignore", args=[pk]), seq=pk)
            nodes.append(last)
            away, been_home = not at_stable, been_home or at_stable
            continue
        if what == "place" and pk in sources and is_stable_place(obj.location, horse.stable) != sources[pk]:
            continue                    # 移動を知らせる近況の在厩場所が、移る前のまま
        if what == "place":
            at_stable, place, status = is_stable_place(obj.location, horse.stable), obj.location, ""
        else:
            status, place = obj.to_status, obj.report.location if obj.report else ""
            if status in _NOTABLE_STATUSES:
                nodes.append(Node(day, status, obj.reason, source="ステータスの移り変わり", url=reverse("status_change_update", args=[pk]), seq=pk))
            if status not in _AWAY_STATUSES + _HOME_STATUSES:
                continue
            at_stable = status in _HOME_STATUSES
            if place and is_stable_place(place, horse.stable) != at_stable:
                place = ""              # 「放牧に出します」と書かれた近況の在厩場所は、まだトレセンのことがある
        if away is (not at_stable):
            # 同じ所にいるまま。行き先がまだ分からなかった移動には、後の近況の在厩場所を足す
            if last and not last.title and place:
                last.title = place
            continue
        if what == "place" and at_stable and last and last.kind == "放牧" and not last.title and (day - last.date).days <= LEAVE_DAYS:
            continue                    # 放牧に出ると決まったが、まだ厩舎にいる
        first_farm = not at_stable and not been_home and what == "place"      # 育成牧場にいるだけ(放牧ではない)
        away = not at_stable
        if first_farm:
            continue
        kind = "放牧" if away else ("帰厩" if been_home else "入厩")
        been_home = been_home or at_stable
        url = reverse("report_update", args=[pk]) if what == "place" else reverse("status_change_update", args=[pk])
        last = Node(day, kind, place, source="近況の在厩場所" if what == "place" else "ステータスの移り変わり", url=url, seq=pk)
        if status == "休養":
            last.tags = ["休養"]
        if what == "status" and obj.reason:
            last.lines = [obj.reason]
        nodes.append(last)
    for n in nodes:
        if n.kind in ("帰厩", "入厩") and horse.stable and horse.stable not in n.title and n is last:
            n.title = _join(n.title, f"({horse.stable_label()})") if n.title else horse.stable_label()
    return nodes


def _outlooks(horse, today):
    """次走想定: 見込みの「目標」と、近況から拾ったまま未確認の出走予定の候補。検査・復帰の見込みは「その他」に"""
    nodes = []
    for e in horse.events.filter(done=False, kind__in=OUTLOOK_KINDS):
        nodes.append(Node(e.date, "次走想定" if e.kind == "目標" else e.kind, e.title, when=e.when_text, lines=[e.memo] if e.memo else [],
                          tags=["時期を過ぎました"] if e.date < today else [], source="見込み", url=reverse("event_update", args=[e.pk]), seq=e.pk))
    for c in horse.race_candidates.filter(kind=RaceCandidate.PLAN, status=RaceCandidate.NEW, date__gte=today, race=None):
        title = _join(c.venue, c.race_name, f"{c.surface}{c.distance}m" if c.distance else c.surface) or "出走予定"
        nodes.append(Node(c.date, "次走想定", title, tags=["未確認の候補"], lines=["抽選・除外の可能性あり"] if c.lottery else [],
                          source="近況から拾った候補", url=reverse("race_create") + f"?candidate={c.pk}", url_label="予定に登録", seq=c.pk))
    return nodes


def _manual(horse):
    return [Node(e.date, e.kind, e.title, lines=[e.memo] if e.memo else [], source="手で追加", entry=e,
                 url=reverse("timeline_update", args=[e.pk]), seq=e.pk) for e in horse.timeline_entries.all()]


def _add_photos(horse, nodes, today):
    """写真を近い出来事に添え、残りを月ごとの行にして返す。同じ近さなら、出走結果 → 先にあった出来事"""
    events = [n for n in nodes if n.date <= today and n.kind not in ("出走予定", "出走確定", "次走想定")]
    months = {}
    for p in reversed(horse.photos.select_related("report")):       # 古い順
        day = p.taken_on or (p.report.date if p.report else None)
        if not day:
            continue
        near = min(events, key=lambda n: (abs((n.date - day).days), n.kind != "出走結果", n.date), default=None)
        if near and abs((near.date - day).days) <= PHOTO_DAYS:
            near.photos.append(p)
            continue
        row = months.setdefault((day.year, day.month), Node(day, "写真", when=format_month(f"{day:%Y-%m}"), source="写真",
                                                            url=reverse("horse_detail", args=[horse.pk]) + "?tab=photos", url_label="写真のタブで見る"))
        row.date = day
        row.photos.append(p)
    for row in months.values():
        row.title = f"{len(row.photos)}枚"
    return list(months.values())


def build(horse, today, group="all", order="new"):
    """[Node, …]。order="old" なら古い順"""
    nodes = _races(horse, today) + _moves(horse) + _outlooks(horse, today) + _manual(horse)
    nodes += _add_photos(horse, nodes, today)
    if group == PHOTO:
        nodes = [n for n in nodes if n.photos]
    elif group != "all":
        nodes = [n for n in nodes if n.group == group]
    nodes.sort(key=lambda n: (n.date, _RANK.get(n.kind, 5), n.seq), reverse=order != "old")
    # これから(明日以降)と、これまでの境目に「今日」の印
    for before, after in zip(nodes, nodes[1:]):
        if (before.date > today) != (after.date > today):
            after.divider = True
    return nodes
