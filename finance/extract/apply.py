"""読み取り候補を、請求書の下書きに反映する。確定は行わない(必ず自分で確認して確定する)。"""
from django.utils import timezone

from core.formats import format_date, format_month, format_yen
from horses.models import Horse

from ..models import InvoiceLine, Prize

HEADER_FIELDS = ["issue_date", "debit_date", "billed_total", "payout_total", "carryover", "net_total"]


from .numbers import name_similarity as _similar, norm_name  # noqa: E402


def horse_aliases(horse):
    return [a.strip() for a in horse.aliases.split(",") if a.strip()]


def match_horse(club, entry):
    """手で結び付けた馬 → 愛馬番号 → 馬名 → 別名 → (OCRの誤読を許す)似た名前 の順で、クラブの馬を探す。

    名前と別名は norm_name でそろえて比べる(全角・半角、ダッシュの種類、空白)。現役でない馬も対象。
    """
    horses = list(Horse.objects.filter(club=club))
    linked = entry.get("horse_id")
    for h in horses:
        if linked and h.pk == linked:
            return h
    no, name = entry.get("club_horse_no"), entry.get("name")
    for h in horses:
        if no and h.club_horse_no == str(no):
            return h
    key = norm_name(name) if name else ""
    for h in horses:
        if key and norm_name(h.name) == key:
            return h
    for h in horses:
        if key and key in [norm_name(a) for a in horse_aliases(h)]:
            return h
    if name:
        scored = []
        for h in horses:
            names = [h.name] + horse_aliases(h)
            scored.append((max(_similar(name, n) for n in names), h))
        scored.sort(key=lambda s: -s[0])
        # 1位が十分似ていて、2位と差がある時だけ採る(別の馬と取り違えないため)
        if scored and scored[0][0] >= 0.65 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.15):
            return scored[0][1]
    return None


def entry_label(entry, index):
    """画面と知らせに出す、候補の行の名前。名前も愛馬番号も読めなかった時は、原本で探せるように上からの順番"""
    return entry.get("name") or entry.get("club_horse_no") or f"名前を読めなかった行(上から{index + 1}頭目)"


def add_alias(horse, name):
    """請求書の名前を馬の別名として覚える。戻り値: (覚えたか, 理由)。すでに同じ名前(そろえて同じ)なら覚えない"""
    name = (name or "").strip()
    if not name:
        return False, "名前が空です"
    if "," in name or "，" in name:
        return False, "名前にカンマが入っているので、別名にできません"
    key = norm_name(name)
    if key in [norm_name(n) for n in [horse.name] + horse_aliases(horse)]:
        return False, "すでに馬名か別名にあります"
    joined = ",".join(horse_aliases(horse) + [name])
    if len(joined) > Horse._meta.get_field("aliases").max_length:
        return False, "別名の欄がいっぱいです。馬の編集で、要らない別名を消してください"
    horse.aliases = joined
    horse.save(update_fields=["aliases"])
    return True, ""


def _parse_date(value):
    from datetime import date
    return date.fromisoformat(value) if value else None


def candidate_preview(invoice, data):
    """画面に出す、候補と現在値の比較。"""
    fields = []
    labels = {"billing_month": "請求の対象月", "issue_date": "発行日", "debit_date": "引落(振替)日",
              "billed_total": "請求金額", "payout_total": "お支払額", "net_total": "引落額(差引)", "carryover": "前回繰越"}
    for key, label in labels.items():
        cand = data.get(key)
        current = invoice.billing_month if key == "billing_month" else getattr(invoice, key)
        show = format_month if key == "billing_month" else format_date if key.endswith("_date") else format_yen
        fields.append({"label": label, "candidate": cand, "current": current, "candidate_text": show(cand), "current_text": show(current),
                       "differs": cand is not None and str(cand) != str(current)})
    horses = []
    lines = list(invoice.lines.select_related("horse"))
    choices = None
    for index, entry in enumerate(data.get("horses", [])):
        horse = match_horse(invoice.club, entry)
        rows = []
        for l in entry["lines"]:
            cur = next((x for x in lines if horse and x.horse_id == horse.id and x.category == l["category"]), None)
            rows.append({**l, "current": cur.amount if cur else None})
        if horse is None and choices is None:
            # 結び付ける馬の選択肢: そのクラブの馬すべて(現役でない馬も。現役を先に)
            choices = sorted(Horse.objects.filter(club=invoice.club), key=lambda h: (not h.is_active, h.name))
        horses.append({"entry": entry, "horse": horse, "rows": rows, "index": index, "label": entry_label(entry, index),
                       "linked": bool(horse and entry.get("horse_id") == horse.pk)})
    unlinked = [h for h in horses if h["horse"] is None]
    return {"fields": fields, "horses": horses, "unlinked": unlinked,
            "unlinked_total": sum(l["amount"] for h in unlinked for l in h["entry"]["lines"]), "club_lines": data.get("club_lines", []), "horse_choices": choices or [],
            "month_mismatch": bool(data.get("billing_month")) and data["billing_month"] != invoice.billing_month}


def apply_candidate(invoice, data, delete_missing=False, create_prizes=True):
    """戻り値: 反映の結果を説明するメッセージのリスト。"""
    messages = []
    for key in HEADER_FIELDS:
        value = data.get(key)
        if value is None:
            continue
        setattr(invoice, key, _parse_date(value) if key.endswith("_date") else value)
    invoice.save()
    seen = set()

    def upsert(horse, category, amount):
        qs = invoice.lines.filter(horse=horse, category=category, refund__isnull=True)     # 返金の通知から足した行は書き換えない
        line = qs.first()
        if line:
            line.amount = amount
            line.save(update_fields=["amount"])
        else:
            line = InvoiceLine.objects.create(invoice=invoice, horse=horse, category=category, amount=amount)
        seen.add(line.pk)

    for index, entry in enumerate(data.get("horses", [])):
        horse = match_horse(invoice.club, entry)
        if horse is None:
            messages.append(f"未登録の馬があります: {entry_label(entry, index)}。"
                            "候補の「この馬として扱う」で馬に結び付けるか、馬を登録してから、もう一度反映してください。")
            continue
        for l in entry["lines"]:
            upsert(horse, l["category"], l["amount"])
        if create_prizes and entry.get("payout"):
            when = _parse_date(data.get("debit_date")) or _parse_date(data.get("issue_date")) or timezone.localdate()
            _, created = Prize.objects.get_or_create(
                invoice=invoice, horse=horse, defaults={"date": when, "amount": entry["payout"], "kind": "分配金"})
            if created:
                messages.append(f"{horse.name}の分配金 {format_yen(entry['payout'])}を登録しました。")
    for l in data.get("club_lines", []):
        upsert(None, l["category"], l["amount"])
    # 返金は、請求書に載らないものを自分で足す決まりなので、請求書に無くても消さない
    missing = invoice.lines.exclude(pk__in=seen).exclude(category="返金")
    if delete_missing:
        removed = missing.delete()[0]
        if removed:
            messages.append(f"請求書に無い明細を{removed}件削除しました。")
    else:
        extra = missing.count()
        if extra:
            messages.append(f"請求書に記載が無い明細が{extra}件残っています(下書きの想定分)。不要なら削除してください。")
    return messages
