from core.csvutil import csv_response as _response
from .models import Invoice, InvoiceLine, Prize
from .stats import summarize
from horses.models import Club, Horse


def export_lines(year=None, bom=True):
    qs = InvoiceLine.objects.select_related("invoice", "invoice__club", "horse").filter(
        invoice__status=Invoice.CONFIRMED)
    if year:
        qs = qs.filter(invoice__billing_month__startswith=f"{year}-")
    qs = qs.order_by("invoice__billing_month", "invoice__club__name", "horse__name", "id")
    rows = [[l.invoice.billing_month, l.invoice.club.name, l.invoice.debit_date or "",
             l.horse.name if l.horse else "(クラブ共通)", l.category, l.amount, l.memo] for l in qs]
    return _response(f"invoice-lines{'-' + str(year) if year else ''}",
                     ["請求の対象月", "クラブ", "引落日", "馬", "区分", "金額", "メモ"], rows, bom)


def export_prizes(year=None, bom=True):
    qs = Prize.objects.select_related("horse", "horse__club")
    if year:
        qs = qs.filter(date__year=year)
    rows = [[p.date, p.horse.club.name, p.horse.name, p.race_name, p.kind, p.amount, p.withholding, p.memo] for p in qs.order_by("date", "id")]
    return _response(f"prizes{'-' + str(year) if year else ''}",
                     ["日付", "クラブ", "馬", "レース名", "種別", "金額", "源泉徴収税額", "メモ"], rows, bom)


def export_summary(year=None, bom=True):
    s = summarize(year)
    clubs = {c.id: c.name for c in Club.objects.all()}
    horses = {h.id: h for h in Horse.objects.select_related("club")}
    rows = []
    for hid, t in sorted(s["by_horse"].items(), key=lambda kv: (horses[kv[0]].club.name, horses[kv[0]].name)):
        h = horses[hid]
        rows.append([h.club.name, h.name, t.invest, t.maint, t.spend, t.prize,
                     "" if t.rate_all is None else round(t.rate_all, 1),
                     "" if t.rate_maint is None else round(t.rate_maint, 1)])
    for cid, t in s["club_common"].items():
        rows.append([clubs[cid], "(クラブ共通)", t.invest, t.maint, t.spend, 0, "", ""])
    return _response(f"summary-by-horse{'-' + str(year) if year else ''}",
                     ["クラブ", "馬", "出資金", "維持費等", "支出合計", "回収", "回収率(出資金込み)%", "回収率(維持費のみ)%"],
                     rows, bom)


def export_monthly(year=None, bom=True):
    s = summarize(year)
    rows = [[m["month"], m["invest"], m["maint"], m["invest"] + m["maint"], m["prize"],
             "" if m["cum_rate"] is None else round(m["cum_rate"], 1)] for m in s["monthly"]]
    return _response(f"summary-monthly{'-' + str(year) if year else ''}",
                     ["月", "出資金", "維持費等", "支出合計", "回収", "累計回収率(出資金込み)%"], rows, bom)


def export_yearly(y, bom=True):
    """年間の収支(stats.yearly の結果)。どの日付で年を区切ったかを、各行の「区切り」の列とファイル名に入れる"""
    from .stats import YEARLY_COLUMNS
    basis = y["basis_label"]
    rows = []
    for r in y["rows"]:
        name = r.horse.name if r.horse else "(クラブ共通)"
        status = r.horse.status if r.horse else ""
        rows.append([y["year"], r.club.name, name, status] + r.values() + [basis])
    rows.append([y["year"], "合計", "", ""] + y["total"].values() + [basis])
    return _response(f"yearly-{y['year']}-{y['basis']}", ["年", "クラブ", "馬", "ステータス"] + [label for _, label in YEARLY_COLUMNS] + ["区切り"],
                     rows, bom)


EXPORTS = {"lines": export_lines, "prizes": export_prizes, "summary": export_summary, "monthly": export_monthly}
