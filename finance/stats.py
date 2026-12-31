from collections import defaultdict

from .models import INVEST_CATEGORIES, Invoice, InvoiceLine, Prize
from .months import month_of


def _rate(numerator, denominator):
    return numerator / denominator * 100 if denominator > 0 else None


class Totals:
    def __init__(self):
        self.invest = 0
        self.maint = 0
        self.prize = 0
        self.by_category = defaultdict(int)

    @property
    def spend(self):
        return self.invest + self.maint

    @property
    def rate_all(self):
        return _rate(self.prize, self.spend)

    @property
    def rate_maint(self):
        return _rate(self.prize, self.maint)

    def category_items(self):
        return list(self.by_category.items())

    def add_line(self, category, amount):
        self.by_category[category] += amount
        if category in INVEST_CATEGORIES:
            self.invest += amount
        else:
            self.maint += amount


def _lines(year=None):
    qs = InvoiceLine.objects.filter(invoice__status=Invoice.CONFIRMED)
    if year:
        qs = qs.filter(invoice__billing_month__startswith=f"{year}-")
    return qs.values_list("invoice__billing_month", "invoice__club_id", "horse_id", "category", "amount")


def _prizes(year=None):
    qs = Prize.objects.select_related("horse")
    if year:
        qs = qs.filter(date__year=year)
    return qs


def summarize(year=None):
    """全体・クラブ別・馬別・月別の集計。確定済みの請求書のみ。"""
    overall = Totals()
    by_club = defaultdict(Totals)
    by_horse = defaultdict(Totals)
    club_common = defaultdict(Totals)  # 馬に紐づかない明細(月会費など)
    monthly = defaultdict(Totals)
    for month, club_id, horse_id, category, amount in _lines(year):
        for t in (overall, by_club[club_id], monthly[month]):
            t.add_line(category, amount)
        (by_horse[horse_id] if horse_id else club_common[club_id]).add_line(category, amount)
    for p in _prizes(year):
        month = month_of(p.date)
        club_id = p.horse.club_id
        for t in (overall, by_club[club_id], by_horse[p.horse_id], monthly[month]):
            t.prize += p.amount
    months = sorted(monthly)
    series, cum_spend, cum_prize = [], 0, 0
    for m in months:
        t = monthly[m]
        cum_spend += t.spend
        cum_prize += t.prize
        series.append({"month": m, "invest": t.invest, "maint": t.maint, "prize": t.prize,
                       "cum_rate": _rate(cum_prize, cum_spend), "totals": t})
    return {"overall": overall, "by_club": dict(by_club), "by_horse": dict(by_horse),
            "club_common": dict(club_common), "monthly": series}


def draft_months(year=None):
    qs = Invoice.objects.filter(status=Invoice.DRAFT)
    if year:
        qs = qs.filter(billing_month__startswith=f"{year}-")
    return list(qs.values_list("club__name", "billing_month"))


# --- 年間の収支(確定申告などの資料用) ---
# 費用の年の区切り: 請求の対象月(既定)/ 引落日(空なら対象月で代わりにする)。賞金・分配金は、どちらでも支払日(Prize.date)
YEARLY_BASES = {
    "month": "費用は請求の対象月、賞金・分配金は支払日で区切っています",
    "debit": "費用は引落日(空の請求書は請求の対象月)、賞金・分配金は支払日で区切っています",
}
# 列 → 明細の区分。割引は出資金から引く(回収率の数え方と同じ)。月会費はクラブ共通の行に出る(馬に付いていれば「その他」)
YEARLY_COLUMNS = [("invest", "出資金"), ("maint", "維持費"), ("insurance", "保険料"), ("other", "その他"), ("refund", "返金"),
                  ("prize", "賞金・分配金"), ("returned", "出資返戻"), ("withholding", "源泉徴収税額"), ("net", "差し引き")]
_LINE_COLUMN = {"出資金": "invest", "割引": "invest", "維持費": "maint", "遡り維持費": "maint", "保険料": "insurance",
                "返金": "refund", "月会費": "other", "入会費": "other", "補助金": "other", "その他": "other"}


class YearRow:
    def __init__(self, club, horse=None):
        self.club, self.horse = club, horse
        self.invest = self.maint = self.insurance = self.other = self.refund = 0
        self.prize = self.returned = self.withholding = 0

    @property
    def cost(self):
        return self.invest + self.maint + self.insurance + self.other + self.refund

    @property
    def net(self):
        """受け取った額(賞金・分配金は源泉徴収の後の実受取額)+ 出資返戻 − 費用。源泉徴収税額は引かない(実受取額で引かれている)"""
        return self.prize + self.returned - self.cost

    def add(self, other):
        for key, _ in YEARLY_COLUMNS[:-1]:
            setattr(self, key, getattr(self, key) + getattr(other, key))

    def values(self):
        return [getattr(self, key) for key, _ in YEARLY_COLUMNS]


def _year_invoices(year, basis):
    """その年に数える請求書(状態は問わない)。引落日で区切る時、引落日が空の請求書は対象月で代わりにする"""
    from django.db.models import Q
    by_month = Q(billing_month__startswith=f"{year}-")
    if basis == "debit":
        return Invoice.objects.filter(Q(debit_date__year=year) | (Q(debit_date__isnull=True) & by_month))
    return Invoice.objects.filter(by_month)


def yearly(year, basis="month"):
    """年間の収支: 馬ごと(現役でない馬も)と、クラブごとのクラブ共通の行と、合計。確定した請求書だけを数える。

    戻り値: {"horse_rows": [YearRow...](クラブ順・馬名順), "fee_rows": [クラブ共通の YearRow...](クラブ順。画面では「会費」),
            "rows": 馬の行 + クラブ共通の行(CSV の順), "horse_total" / "fee_total" / "total": YearRow, "drafts": [未確定の請求書]}
    """
    from horses.models import Club, Horse
    if basis not in YEARLY_BASES:
        basis = "month"
    invoices = _year_invoices(year, basis)
    clubs = {c.id: c for c in Club.objects.all()}
    horses = {h.id: h for h in Horse.objects.all()}
    by_horse, common = {}, {}

    def row(horse_id, club_id):
        if horse_id:
            return by_horse.setdefault(horse_id, YearRow(clubs[horses[horse_id].club_id], horses[horse_id]))
        return common.setdefault(club_id, YearRow(clubs[club_id]))

    lines = InvoiceLine.objects.filter(invoice__in=invoices.filter(status=Invoice.CONFIRMED))
    for club_id, horse_id, category, amount in lines.values_list("invoice__club_id", "horse_id", "category", "amount"):
        r = row(horse_id, club_id)
        key = _LINE_COLUMN.get(category, "other")
        setattr(r, key, getattr(r, key) + amount)
    for p in Prize.objects.filter(date__year=year):
        r = row(p.horse_id, None)
        if p.kind == "出資返戻":
            r.returned += p.amount
        else:
            r.prize += p.amount
        r.withholding += p.withholding
    horse_rows, fee_rows = [], []
    for club in sorted(clubs.values(), key=lambda c: c.name):
        horse_rows += sorted((r for r in by_horse.values() if r.club.id == club.id), key=lambda r: r.horse.name)
        if club.id in common:
            fee_rows.append(common[club.id])

    def sum_rows(rs):
        t = YearRow(None)
        for r in rs:
            t.add(r)
        return t
    drafts = list(invoices.filter(status=Invoice.DRAFT).select_related("club").order_by("billing_month", "club__name"))
    return {"year": year, "basis": basis, "basis_label": YEARLY_BASES[basis], "rows": horse_rows + fee_rows,
            "horse_rows": horse_rows, "fee_rows": fee_rows, "horse_total": sum_rows(horse_rows), "fee_total": sum_rows(fee_rows),
            "total": sum_rows(horse_rows + fee_rows), "drafts": drafts}
