"""同じ馬・同じ日付・同じ本文の近況が2件以上ある組を一覧で出す(消さない。一覧を出すだけ)。

    python manage.py find_duplicate_reports

本文は、改行の形(CRLF/LF)・全角半角(NFKC)・前後の空白の違いを無視して比べる。本文が空の近況は比べない。
組ごとに、近況のID・種別・在厩場所・確認済みか・登録日時と、結び付いた写真・馬体重・調教時計・出走予定の候補・
ステータスの履歴の数を出す(どれを残すかを決める材料。本文は出さない)。消す時は画面から1件ずつ。
"""
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db.models import Count
from django.utils import timezone

from horses.models import Report
from horses.training import normalize


def duplicate_groups():
    """[[Report, ...], ...](組の中は登録順)。組は馬名・日付の順"""
    groups = defaultdict(list)
    reports = (Report.objects.select_related("horse")
               .annotate(n_photos=Count("photos", distinct=True), n_times=Count("training_times", distinct=True),
                         n_candidates=Count("race_candidates", distinct=True), n_status=Count("status_changes", distinct=True))
               .order_by("id"))
    for r in reports:
        body = normalize(r.body).strip()
        if body:
            groups[(r.horse_id, r.date, body)].append(r)
    found = [g for g in groups.values() if len(g) > 1]
    return sorted(found, key=lambda g: (g[0].horse.name, g[0].date, g[0].pk))


class Command(BaseCommand):
    help = "同じ馬・同じ日付・同じ本文の近況の組を一覧で出す(消さない)"

    def handle(self, *args, **options):
        w = self.stdout.write
        groups = duplicate_groups()
        if not groups:
            w("同じ馬・同じ日付・同じ本文の近況はありません。")
            return
        weights = set(Report.objects.filter(weight__isnull=False).values_list("pk", flat=True))
        for g in groups:
            w(f"{g[0].horse.name} {g[0].date:%Y/%m/%d}: {len(g)}件")
            for r in g:
                links = [f"{label} {n}" for label, n in (("写真", r.n_photos), ("調教時計", r.n_times),
                                                         ("予定の候補", r.n_candidates), ("ステータスの履歴", r.n_status)) if n]
                if r.pk in weights:
                    links.insert(0, "馬体重あり")
                created = timezone.localtime(r.created_at).strftime("%Y/%m/%d %H:%M")
                w(f"  近況 {r.pk}  {r.kind}  {r.location or '-'}  {'確認済み' if r.checked else '未確認'}  登録 {created}"
                  + (f"  ({'、'.join(links)})" if links else ""))
        total = sum(len(g) for g in groups)
        w(f"{len(groups)}組・{total}件(何も消していません。残すのは各組の1件だけでよければ、ほかを画面から消してください)")
        # 調教時計は、同じ日・同じ時計を1つしか作らないので、重なった近況の片方にだけ付いていることがある
        if any(r.n_times for g in groups for r in g):
            w("※ 調教時計は先に登録した近況の側に付いています。そちらを消すと時計も消えるので、消した後に scan_reports で入れ直してください。")
