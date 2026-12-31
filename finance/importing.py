"""CSV からのまとめて登録: 請求書の明細と、賞金・分配金(共通の部品は horses/importing/)"""
from django.utils import timezone

from core.formats import format_month, format_yen
from horses.importing.base import Field, Kind
from horses.importing.horse import club_field, horse_context, horse_field
from horses.importing.table import plain, to_date, to_month, to_yen

from .models import LINE_CATEGORIES, PRIZE_KINDS, Installment, Invoice, InvoiceLine, Prize
from .months import add_months, month_of

COMMON = {plain(name) for name in ("(クラブ共通)", "クラブ共通", "共通", "-")}
CATEGORY_NAMES = {plain(k): v for k, v in {**{c: c for c in LINE_CATEGORIES}, "競走馬出資金": "出資金", "保険": "保険料", "会費": "月会費", "一般会費": "月会費",
                                          "クラブ会費": "月会費", "入会金": "入会費", "値引き": "割引", "値引": "割引"}.items()}
MINUS = ("割引", "返金")
SAME = ("same", "同じに見える行も、別のものとして登録する", "同じ日に同じ額が2回あった、など、正しい時だけ選んでください。")


def _horse(required):
    """請求書の明細では、空か「(クラブ共通)」ならクラブ共通(馬なし)"""
    f = horse_field()
    if not required:
        match = f.match
        f.required, f.match = False, lambda ctx, text, row: "" if plain(text) in COMMON else match(ctx, text, row)
    return f


class LineKind(Kind):
    key, label, counted = "lines", "請求書の明細", "finance.invoiceline"
    title_keys = ("billing_month", "horse", "category", "amount")
    check_option = SAME
    run_option = ("confirm", "確定済みとして登録する",
                  "集計に入るのは、確定した請求書だけです。上の月ごとの合計を見て、過去の分をまとめて確定してよい時だけ選んでください。選ばなければ下書きになります。")
    fields = (
        Field("billing_month", "対象月", to_month, names=("請求の対象月", "請求月", "月", "年月", "請求対象月"), required=True, sample="2026/9"),
        club_field(),
        _horse(required=False),
        Field("category", "区分", names=("費目", "項目", "種類", "内訳"), required=True, sample="維持費", choices=lambda ctx, row: [(c, c) for c in LINE_CATEGORIES],
              match=lambda ctx, text, row: CATEGORY_NAMES.get(plain(text))),
        Field("amount", "金額", to_yen, names=("請求額", "支払額", "費用"), required=True, sample="3000"),
        Field("debit_date", "引落日", to_date, names=("振替日", "引き落とし日", "支払日"), sample="2026/11/27"),
        Field("memo", "メモ", names=("備考",), longest=200),
    )

    def start(self, batch):
        return {**horse_context(), "have": set(Invoice.objects.values_list("club_id", "billing_month")), "seen": {}}

    def check(self, row, ctx):
        v = row.values
        if (v["club"], v["billing_month"]) in ctx["have"]:
            row.exists = "この月の請求書が登録済み"
            return
        if v["billing_month"] > month_of(timezone.localdate()):
            row.errors.append("先の月です")
        if v["category"] in MINUS and v["amount"] > 0:
            row.errors.append(f"「{v['category']}」はマイナスで入れてください")
        key = (v["club"], v["billing_month"], v.get("horse") or None, v["category"], v["amount"], v.get("memo", ""))
        before = ctx["seen"].setdefault(key, row.n)
        if before != row.n:
            ctx["ask_option"] = True
            if not ctx["options"].get("same"):
                row.errors.append(f"{before}行目と全く同じです")

    def finish(self, rows, ctx):
        """1行でも直しが要る月は、月ごと登録しない(足りない合計の請求書を作らないため)"""
        groups = {}
        for row in rows:
            v = row.values
            if v.get("club") and v.get("billing_month") and not row.exists:
                groups.setdefault((v["club"], v["billing_month"]), []).append(row)
        for group in groups.values():
            if len({r.values["debit_date"] for r in group if r.values.get("debit_date")}) > 1:
                group[0].errors.append("同じ月の中で、引落日が違います")
            bad = [r.n for r in group if r.errors]
            if bad:
                for r in group:
                    if not r.errors:
                        r.errors.append(f"同じ月の{bad[0]}行目を直すと登録できます")
        for row in rows:
            if row.errors and not row.exists and not (row.values.get("club") and row.values.get("billing_month")):
                row.errors.append("どの月の分か分からないので、この行の金額はどの月の合計にも入りません")

    def _groups(self, rows):
        groups = {}
        for row in rows:
            groups.setdefault((row.values["billing_month"], row.values["club"]), []).append(row)
        return sorted(groups.items())

    def summary(self, checked):
        clubs, out = {pk: name for pk, name in checked.ctx["clubs"]}, []
        lags = dict(Invoice.club.field.related_model.objects.values_list("pk", "debit_lag_months"))
        planned = set(Installment.objects.filter(invoice_line__isnull=True).values_list("horse_id", "due_month"))
        for (month, club), rows in self._groups(checked.of("new")):
            twice = any(r.values["category"] == "出資金" and (r.values.get("horse"), add_months(month, lags[club])) in planned for r in rows)
            out.append([format_month(month), clubs[club], f"{len(rows)}行", format_yen(sum(r.values["amount"] for r in rows)),
                        "出資金の予定表にも、この月の分が残っています" if twice else ""])
        return {"title": f"作る請求書({len(out)}か月分)", "headers": ["対象月", "クラブ", "明細", "合計", "気をつけること"], "rows": out,
                "note": "請求金額と引落額には、明細の合計を入れます。分配金との差し引きや繰越があった月は、実際の引落額と違うことがあります。"}

    def describe(self, obj):
        invoice = getattr(obj, "invoice", obj)
        return f"{invoice.club.name} {format_month(invoice.billing_month)}分"

    def save(self, rows, ctx, options):
        made, lines = [], []
        for (month, club), group in self._groups(rows):
            total = sum(r.values["amount"] for r in group)
            invoice = Invoice.objects.create(club_id=club, billing_month=month, billed_total=total, net_total=total, source="csv",
                                             debit_date=next((r.values["debit_date"] for r in group if r.values.get("debit_date")), None),
                                             status=Invoice.CONFIRMED if options else Invoice.DRAFT)
            made.append(invoice)
            lines += [InvoiceLine.objects.create(invoice=invoice, horse_id=r.values.get("horse") or None, category=r.values["category"],
                                                 amount=r.values["amount"], memo=r.values.get("memo", "")) for r in group]
        return made + lines


def _withholding(text):
    amount = to_yen(text)
    if amount < 0:
        raise ValueError("マイナスは入れられません")
    return amount


class PrizeKind(Kind):
    key, label = "prizes", "賞金・分配金"
    title_keys = ("date", "horse", "amount")
    check_option = SAME
    fields = (
        Field("date", "日付", to_date, names=("支払日", "受取日", "入金日", "年月日"), required=True, sample="2026/9/27"),
        club_field(required=False),
        _horse(required=True),
        Field("amount", "金額", to_yen, names=("受取額", "分配額", "実受取額", "入金額"), required=True, sample="12000"),
        Field("kind", "種別", names=("種類", "区分"), sample="分配金", choices=lambda ctx, row: [(k, k) for k in PRIZE_KINDS],
              match=lambda ctx, text, row: next((k for k in PRIZE_KINDS if plain(k) == plain(text)), None)),
        Field("race_name", "レース名", names=("レース", "競走名"), longest=100, sample="見本特別"),
        Field("withholding", "源泉徴収税額", _withholding, names=("源泉税", "源泉徴収", "源泉徴収額", "所得税"), sample="0"),
        Field("memo", "メモ", names=("備考",), longest=200),
    )

    @staticmethod
    def _values(v):
        return v.get("kind") or PRIZE_KINDS[0], v.get("race_name", "")

    def start(self, batch):
        have = {}
        for horse, day, amount, kind, race in Prize.objects.values_list("horse_id", "date", "amount", "kind", "race_name"):
            have.setdefault((horse, day, amount), set()).add((kind, race))
        return {**horse_context(), "have": have, "seen": {}}

    def check(self, row, ctx):
        v = row.values
        key, detail = (v["horse"], v["date"], v["amount"]), self._values(v)
        if v["date"] > timezone.localdate():
            row.errors.append("先の日付です")
        if detail in ctx["have"].get(key, ()):
            row.exists, row.errors = "同じものが登録済み", []
            return
        same, before = ctx["have"].get(key), ctx["seen"].setdefault(key, row.n)
        if same or before != row.n:
            ctx["ask_option"] = True
            if not ctx["options"].get("same"):
                row.errors.append(f"同じ馬・同じ日・同じ額の「{sorted(same)[0][0]}」が登録済みです" if same else f"{before}行目と、馬・日付・金額が同じです")

    def describe(self, obj):
        return f"{obj.horse.name} {obj.date:%Y/%m/%d} {format_yen(obj.amount)}"

    def create(self, row, ctx):
        v, (kind, race) = row.values, self._values(row.values)
        return Prize.objects.create(horse_id=v["horse"], date=v["date"], amount=v["amount"], kind=kind, race_name=race,
                                    withholding=v.get("withholding", 0), memo=v.get("memo", ""))
