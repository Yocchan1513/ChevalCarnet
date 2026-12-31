"""既存の近況の本文から、調教時計と、出走予定・移動の候補を拾う(近況を登録・編集した時と同じ拾い方)。何度実行しても同じ。

    python manage.py scan_reports --dry-run   # 拾える一覧を出すだけ(何も登録しない)
    python manage.py scan_reports             # 調教時計を入れ・直し、出走予定の候補を作る(候補は「確認が必要なもの」に出る)

すでに近況から入っている時計も読み直す: 同じ日・同じ時計の記録は残して、騎乗者・強さ・併せ・コースなどを今の読み方に直す
(「確認した」の印と、画面で手で切り替えた区分(追い切り/乗り込み)はそのまま)。本文から拾えなくなった時計は消す。
一覧の時計の行の先頭: 「+」足す、「~」直す(何が変わるか)、「=」変わらない、「・」ほかの近況・手入力に同じ時計があるので足さない、「-」消す。

一覧に出すのは日付・コース・時計・予定の日付と競馬場などだけ(本文は出さない)。
出走予定は、近況の日付より先の日のものだけを候補にする(過ぎた予定は、レースの結果として入れる)。
"""
from django.core.management.base import BaseCommand

from horses import moves, raceplans, training
from horses.models import Report, TrainingTime


class Command(BaseCommand):
    help = "既存の近況から、調教時計と出走予定の候補を拾う"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="一覧を出すだけで、登録しない")

    def handle(self, *args, **options):
        dry = options["dry_run"]
        w = self.stdout.write
        times = plans = moved = 0
        counts = {"create": 0, "update": 0, "delete": 0}
        added = set()       # --dry-run で、前の近況で足すことになった時計(同じ時計を後の近況で足さない)
        seen = set()        # 同じ予定は1つの候補にまとめる(後の近況で分かることを補う)
        for r in Report.objects.select_related("horse").order_by("horse__name", "date", "id"):
            found = training.find_times(r.body, r.date)
            found_plans = raceplans.find_plans(r.body, r.date)
            found_moves = moves.find_moves(r.body, r.date)
            sync = training.plan_sync(r)
            if dry:
                keep = []
                for f in sync["create"]:
                    (sync["skip"] if (r.horse_id, f.date, f.splits) in added else keep).append(f)
                    added.add((r.horse_id, f.date, f.splits))
                sync["create"] = keep
            if not found and not found_plans and not found_moves and not sync["delete"]:
                continue
            w(f"{r.horse.name} {r.date:%Y/%m/%d} {r.kind}")
            updates = {(t.date, t.splits): changes for t, changes in sync["update"]}
            creates = {(f.date, f.splits) for f in sync["create"]}
            skips = {(f.date, f.splits) for f in sync["skip"]}
            for f in found:
                kind = "追い切り" if f.workout else "乗り込み"
                total = TrainingTime(splits=f.splits, course=f.course).total
                shape = ("ラップ" if training.is_laps(f.splits) else "累計") + (f" 全体 {total[0]}F {total[1]:.1f}" if total else "")
                key = (f.date, f.splits)
                mark = "+" if key in creates else "~" if key in updates else "・" if key in skips else "="
                w(f"  {mark} 時計 {f.date:%Y/%m/%d} {f.course} {f.splits}({shape}) {kind}" + (f"  ⚠ {'、'.join(f.notes)}" if f.notes else ""))
                if key in updates:
                    w(f"      直す: {training.describe_change(updates[key])}")
            for t in sync["delete"]:
                w(f"  - 時計 {t.date:%Y/%m/%d} {t.course} {t.splits}(本文から拾えないので消す)")
            for k in counts:
                counts[k] += len(sync[k])
            for p in found_plans:
                action, reason, _ = raceplans.decide(r, p)
                key = (r.horse_id, p["date"], p["venue"], p["distance"])
                if action != "skip" and key in seen:
                    action, reason = "merge", ""
                seen.add(key)
                head = {"new": "候補を作る", "differs": "候補を作る(予定と違う)", "merge": "上の候補にまとめる",
                        "skip": f"作らない({reason})"}[action]
                w(f"  予定 {p['date']:%Y/%m/%d} {p['venue']} {p['race_name']} {p['surface']}{p['distance']}m"
                  + (f" {p['jockey']}騎手" if p["jockey"] else "") + ("  (抽選・除外の可能性)" if p["lottery"] else "") + f"  → {head}")
                plans += action in ("new", "differs")
            for m in found_moves:
                action, reason, kind, place = moves.decide(r, m)
                key = (r.horse_id, m["date"], m["planned"])
                if action != "skip" and key in seen:
                    action, reason = "merge", ""
                seen.add(key)
                head = {"new": "候補を作る", "merge": "上の候補にまとめる", "skip": f"作らない({reason})"}[action]
                w(f"  移動 {m['date']:%Y/%m/%d} {kind} {place}{'(予定)' if m['planned'] else ''}  → {head}")
                moved += action == "new"
            times += len(found)
            if not dry:
                training.sync_report(r, sync)
                raceplans.scan_report(r)
                moves.scan_report(r)
        w(f"時計 {times}件(足す {counts['create']}・直す {counts['update']}・消す {counts['delete']})、予定の候補 {plans}件、移動の候補 {moved}件"
          + ("(--dry-run: 何も登録していません)" if dry else "(同じ時計・登録済みの予定は飛ばしました)"))
