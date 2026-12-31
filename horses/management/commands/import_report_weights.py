"""既存の近況の本文から馬体重を拾って、馬体重の記録に登録する。登録済みの近況は飛ばすので、何度実行しても同じ。

    python manage.py import_report_weights --dry-run   # 拾える一覧を出すだけ(何も登録しない)
    python manage.py import_report_weights             # 1つに決まるものを登録する

数字が2つ以上あって決められない近況と、拾えなかった近況も一覧で出す(登録はしない)。
拾えた値が怪しい時は、推移タブと同じ印(⚠)と理由を出す。
登録済みの記録で、今の読み方だと違う値になる・拾わないもの(読み間違いだったかもしれないもの)も出す(直さない。消すかは自分で決める)。
"""
import re

from django.core.management.base import BaseCommand

from horses.models import HorseWeight, Report, with_weight_flags
from horses.weights import find_weights, guess_weight


class Command(BaseCommand):
    help = "既存の近況の本文から馬体重を拾う"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="一覧を出すだけで、登録しない")

    def handle(self, *args, **options):
        dry = options["dry_run"]
        found, ambiguous, none = [], [], []
        for r in Report.objects.filter(weight__isnull=True).select_related("horse").order_by("horse__name", "date", "id"):
            kg, weights = guess_weight(r.body), find_weights(r.body)
            (found if kg else ambiguous if weights else none).append((r, [kg] if kg else weights))
        w = self.stdout.write
        label = lambda r: f"{r.date:%Y/%m/%d} {r.horse.name}({r.kind}・近況 {r.pk})"
        # 印の判定は、登録済みの記録と、これから登録する分を日付順に混ぜて行う(実際に登録した後の推移タブと同じになる)
        new = [HorseWeight(horse=r.horse, date=r.date, kg=weights[0], source=HorseWeight.REPORT, report=r) for r, weights in found]
        for horse_id in {n.horse_id for n in new}:
            existing = HorseWeight.objects.filter(horse_id=horse_id).select_related("report")
            with_weight_flags([*existing, *(n for n in new if n.horse_id == horse_id)])
        w(f"拾えた近況: {len(found)}件(⚠ 怪しい値: {sum(1 for n in new if n.flags)}件)")
        for n in new:
            mark = f"  ⚠ {'、'.join(n.flags)}" if n.flags else ""
            w(f"  {label(n.report)}: {n.kg}kg{mark}")
            if not dry:
                n.save()
        w(f"数字が2つ以上あって決められない近況: {len(ambiguous)}件(近況の編集画面で入れてください)")
        for r, weights in ambiguous:
            w(f"  {label(r)}: " + "・".join(f"{kg}kg" for kg in weights))
        w(f"拾えなかった近況: {len(none)}件")
        for r, _ in none:
            w(f"  {label(r)}")
        # 本文にある数字から登録された記録だけを見る(本文に無い数字は、手で入れたもの)
        differ = [(x, guess_weight(x.report.body)) for x in HorseWeight.objects.filter(source=HorseWeight.REPORT)
                  .select_related("report__horse").order_by("report__horse__name", "date", "id")
                  if re.search(rf"(?<!\d){x.kg}(?!\d)", x.report.body) and guess_weight(x.report.body) != x.kg]
        w(f"登録済みで、今の読み方だと違う近況: {len(differ)}件(直していません。違っていれば近況の編集画面で直す・消す)")
        for x, kg in differ:
            w(f"  {label(x.report)}: 登録 {x.kg}kg → " + (f"{kg}kg" if kg else "拾わない"))
        if dry:
            w("--dry-run なので、何も登録していません。")
        else:
            w(self.style.SUCCESS(f"{len(found)}件を登録しました。"))
