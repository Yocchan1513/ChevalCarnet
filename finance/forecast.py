"""支払いの見通し: 引落月ごとに、この先の引落額を出す。何も保存しない。

請求書がある分はその金額、無い分は下書きの自動生成と同じ規則(drafts.planned_lines)で計算する。
賞金・分配金、これから出資する馬、料金の改定は入らない(分かっているものだけ)。"""
from dataclasses import dataclass, field

from django.db.models import Count, Max, Sum
from django.utils import timezone

from horses.models import Club, Horse, active_q

from .drafts import planned_lines
from .models import INVEST_CATEGORIES, FeeTemplate, Installment, Invoice
from .months import add_months, month_of

MONTHS = 12


@dataclass
class Totals:
    invest: int = 0       # 出資金(割引・返金を引く)
    upkeep: int = 0       # 馬ごとの維持費・保険料など
    fees: int = 0         # クラブ共通の会費など
    adjust: int = 0       # 請求書の引落額と明細の合計の差(分配金の差し引き・前回の繰越)

    @property
    def total(self):
        return self.invest + self.upkeep + self.fees + self.adjust

    def add(self, other):
        for key in ("invest", "upkeep", "fees", "adjust"):
            setattr(self, key, getattr(self, key) + getattr(other, key))


@dataclass
class ClubPart:
    """1つの引落月の、1クラブ分。invoice が無ければ見込み"""
    club: Club
    billing_month: str
    lines: list           # horse(None はクラブ共通)・category・amount を持つもの
    invoice: Invoice = None
    totals: Totals = field(default_factory=Totals)

    def __post_init__(self):
        for line in self.lines:
            key = "invest" if line.category in INVEST_CATEGORIES else "upkeep" if line.horse else "fees"
            setattr(self.totals, key, getattr(self.totals, key) + line.amount)
        if self.invoice:
            self.totals.adjust = self.invoice.net_total - self.totals.total


@dataclass
class Month:
    month: str
    parts: list = field(default_factory=list)
    ending: list = field(default_factory=list)      # 出資金の支払いがこの月で終わる馬
    totals: Totals = field(default_factory=Totals)


def forecast(today=None, count=MONTHS):
    """{"months": [Month...], "total": Totals, "later_count" / "later_total": 期間より先の出資金, "no_upkeep": [維持費の登録が無い現役の馬]}"""
    first = month_of(today or timezone.localdate())
    keys = [add_months(first, i) for i in range(count)]
    months = {k: Month(k) for k in keys}
    clubs = list(Club.objects.order_by("name"))
    invoiced = set()
    # 請求書は、引落日の月に置く(引落日が空なら、対象月 + 引落月のずれ)。土日で翌月にずれた分も、実際の月に出る
    for inv in Invoice.objects.select_related("club").prefetch_related("lines__horse").order_by("club__name", "billing_month"):
        invoiced.add((inv.club_id, inv.billing_month))
        key = month_of(inv.debit_date) if inv.debit_date else add_months(inv.billing_month, inv.club.debit_lag_months)
        if key in months:
            months[key].parts.append(ClubPart(inv.club, inv.billing_month, list(inv.lines.all()), inv))
    for key, month in months.items():
        for club in clubs:
            billing = add_months(key, -club.debit_lag_months)
            if (club.pk, billing) in invoiced:
                continue
            lines = planned_lines(club, billing)
            if lines:
                month.parts.append(ClubPart(club, billing, lines))
        month.parts.sort(key=lambda p: (p.club.name, p.billing_month))
        for part in month.parts:
            month.totals.add(part.totals)
    for row in Installment.objects.values("horse__name").annotate(last=Max("due_month")).order_by("horse__name"):
        if row["last"] in months:
            months[row["last"]].ending.append(row["horse__name"])
    total = Totals()
    for month in months.values():
        total.add(month.totals)
    later = Installment.objects.filter(due_month__gt=keys[-1], invoice_line__isnull=True).aggregate(n=Count("id"), total=Sum("amount"))
    billed = {t.horse_id for t in FeeTemplate.objects.filter(category="維持費", horse__isnull=False)
              if not t.valid_to or t.valid_to >= first}
    adjusted = any(m.totals.adjust for m in months.values())      # 差引・繰越の列は、ある時だけ出す
    return {"months": list(months.values()), "total": total, "total_adjust": adjusted, "later_count": later["n"], "later_total": later["total"] or 0,
            "no_upkeep": [h for h in Horse.objects.filter(active_q()).select_related("club").order_by("club__name", "name") if h.pk not in billed]}
