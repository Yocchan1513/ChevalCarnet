"""CSV からのまとめて登録: 馬体重。手入力の記録として入れる。

レース当日の馬体重は入れない。アプリは輸送のあとの値として分けて扱い、増え方の計算に使わないので、手入力として入れると計算が狂う。"""
import re
import unicodedata

from django.utils import timezone

from ..models import HorseWeight, Race
from ..weights import MAX_KG, MIN_KG
from .base import Field, Kind
from .horse import club_field, horse_context, horse_field
from .table import to_date, to_int


def _kg(text):
    kg = to_int(re.sub(r"\s*(?:kg|キロ)$", "", unicodedata.normalize("NFKC", text).strip(), flags=re.I))
    if not MIN_KG <= kg <= MAX_KG:
        raise ValueError(f"{MIN_KG}〜{MAX_KG}kg の数を入れてください")
    return kg


class WeightKind(Kind):
    key, label = "weights", "馬体重"
    fields = (
        club_field(required=False),
        horse_field(),
        Field("date", "日付", to_date, names=("計測日", "測定日", "年月日", "月日"), required=True, sample="2026/9/1"),
        Field("kg", "馬体重", _kg, names=("体重", "馬体重kg", "kg"), required=True, sample="474"),
        Field("source", "出どころ"),
    )

    def start(self, batch):
        weights = {}
        for horse, day, kg in HorseWeight.objects.values_list("horse_id", "date", "kg"):
            weights.setdefault((horse, day), set()).add(kg)
        races = set(Race.objects.filter(kind=Race.RESULT).values_list("horse_id", "date"))
        return {**horse_context(), "weights": weights, "races": races, "seen": {}}

    def check(self, row, ctx):
        v = row.values
        key, kg = (v["horse"], v["date"]), v["kg"]
        have, before = ctx["weights"].get(key, set()), ctx["seen"].get(key)
        if kg in have:
            row.exists = "同じ日・同じ体重の記録が登録済み"
        elif have:
            row.errors.append(f"この日は {'・'.join(map(str, sorted(have)))}kg で登録済みです(表は {kg}kg)")
        elif v["date"] > timezone.localdate():
            row.errors.append("先の日付です")
        elif key in ctx["races"] or "レース" in v.get("source", ""):
            row.errors.append("レース当日の馬体重は、レース結果に入れてください")
        elif before and before[1] == kg:
            row.exists = f"{before[0]}行目と同じ"
        elif before:
            row.errors.append(f"{before[0]}行目と同じ日で、体重が違います")
        else:
            ctx["seen"][key] = (row.n, kg)

    def describe(self, obj):
        return f"{obj.horse.name} {obj.date:%Y/%m/%d} {obj.kg}kg"

    def create(self, row, ctx):
        v = row.values
        return HorseWeight.objects.create(horse_id=v["horse"], date=v["date"], kg=v["kg"], source=HorseWeight.MANUAL)
