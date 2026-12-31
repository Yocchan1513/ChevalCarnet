"""馬体重・レース・調教時計の記録の CSV(あとで表計算などで解析するため)。horse を渡すと、その馬だけ。"""
from itertools import groupby

from core.csvutil import csv_response

from .models import Horse, HorseWeight, Race, TrainingTime, with_weight_changes


def export_horses(horse=None):
    """「CSV から登録」でそのまま読める形"""
    from .importing.horse import HorseKind
    fields = HorseKind.fields
    rows = [[h.club.name if f.key == "club" else "" if (v := getattr(h, f.key)) is None else v for f in fields]
            for h in Horse.objects.select_related("club")]
    return csv_response("horses", [f.label for f in fields], rows)


def export_weights(horse=None):
    qs = HorseWeight.objects.select_related("horse", "horse__club")
    if horse:
        qs = qs.filter(horse=horse)
    rows = [[w.date, w.horse.club.name, w.horse.name, w.kg, w.get_source_display()]
            for w in qs.order_by("horse__name", "date", "id")]
    return csv_response("horse-weights", ["日付", "クラブ", "馬", "馬体重(kg)", "出どころ"], rows)


def export_races(horse=None):
    qs = Race.objects.select_related("horse", "horse__club")
    if horse:
        qs = qs.filter(horse=horse)
    rows = []
    for _, races in groupby(qs.order_by("horse__name", "horse_id", "date", "id"), key=lambda r: r.horse_id):
        for r in sorted(with_weight_changes(races), key=lambda r: (r.date, r.id)):
            rows.append([r.date, r.horse.club.name, r.horse.name, r.get_kind_display(), r.get_circuit_display(), r.race_name, r.venue,
                         r.surface, r.distance, r.going, r.weather, r.jockey, r.carried_weight, r.gate_number, r.horse_number,
                         r.field_size, r.popularity, r.win_odds, r.result_label(), r.time_display, r.time_seconds, r.margin,
                         r.last_3f, r.passing, r.weight_kg, r.weight_change, r.memo, r.plan_status if r.kind == Race.PLAN else ""])
    return csv_response("horse-races", ["日付", "クラブ", "馬", "種別", "中央/地方", "レース名", "場所", "芝/ダート", "距離(m)", "馬場状態", "天気",
                                        "騎手", "斤量", "枠番", "馬番", "頭数", "人気", "単勝オッズ", "着順・区分", "タイム", "タイム(秒)", "着差",
                                        "上がり3F", "通過順", "馬体重(kg)", "増減(kg)", "メモ", "予定の状態"], rows)


def export_training(horse=None):
    qs = TrainingTime.objects.select_related("horse", "horse__club")
    if horse:
        qs = qs.filter(horse=horse)
    rows = []
    for t in qs.order_by("horse__name", "date", "id"):
        total = t.total
        rows.append([t.date, t.horse.club.name, t.horse.name, t.course, t.course_text, "追い切り" if t.workout else "乗り込み", t.splits,
                     f"{total[0]}F" if total else "", total[1] if total else "", t.last_3f if t.last_3f is not None else "", t.last_1f,
                     t.rider, t.strength, t.partner, t.get_source_display()])
    return csv_response("horse-training", ["日付", "クラブ", "馬", "コース", "コース(書かれたとおり)", "種類", "時計", "全体(ハロン)", "全体(秒)",
                                           "3F", "ラスト1F", "騎乗者", "強さ", "併せ", "出どころ"], rows)


EXPORTS = {"horses": export_horses, "weights": export_weights, "races": export_races, "training": export_training}
