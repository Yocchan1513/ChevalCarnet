"""アプリ用 API の答えの形。出す項目を1つずつ書く(モデルを丸ごと返さない)。

自分の端末のアプリだけが受け取るので、MCP・外部のアシスタントの API(api/)では出さないメモ・持口・お金も出す。
金額は円の整数、日付は「2026-10-15」、日時は時差付きの ISO 8601。形を変えたら docs/app-api.md も直す。
"""
from django.conf import settings
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone

from finance.stats import YEARLY_COLUMNS
from horses.models import HorseWeight, Race


def iso(value):
    return value.isoformat() if value else None


def iso_time(value):
    return timezone.localtime(value).replace(microsecond=0).isoformat() if value else None


def number(value):
    return float(value) if value is not None else None


def base_url(request):
    """画面(Web)の先頭の URL。QRコードに入れる接続先と、「Web で開く」に使う"""
    return settings.APP_BASE_URL or request.build_absolute_uri("/").rstrip("/")


def web_url(request, path):
    return path if path.startswith(("http://", "https://")) else base_url(request) + path


# --- クラブ・馬 ---
def club(c):
    return {"id": c.pk, "name": c.name, "short_name": c.label_short, "color": c.css_color}


def club_detail(c):
    return {**club(c), "login_url": c.login_url or None, "check_weekdays": c.weekday_list(), "check_time": f"{c.check_time:%H:%M}",
            "debit_day": c.debit_day, "memo": c.memo}


def horse_ref(h):
    return {"id": h.pk, "name": h.name} if h else None


def horse_row(row):
    """一覧の1頭。row は horses.views.horse_rows の1行"""
    h, w = row["horse"], row["weight"]
    return {
        **horse_ref(h), "club": club(h.club), "sex": h.sex, "age": h.age(), "status": h.status, "status_group": h.status_group,
        "active": h.is_current, "location": h.location, "stable": h.stable_label(), "stable_planned": h.stable_planned, "race_class": h.race_class,
        "latest_report_date": iso(row["horse"].last_report), "last_checked_at": iso_time(h.last_checked_at),
        "days_since_check": row["days"], "stale": row["stale"],
        "photo": photo(row["photo"]) if row["photo"] else None,
        "latest_weight": {"date": iso(w.date), "kg": w.kg, "change": w.change, "is_race": w.is_race, "needs_check": w.flags} if w else None,
    }


def horse_detail(row, outlook):
    h = row["horse"]
    record = h.record()
    return {
        **horse_row(row),
        "record": {"starts": record["starts"], "wins": record["wins"], "text": record["text"]},
        "recruit_name": h.recruit_name, "club_horse_no": h.club_horse_no, "coat": h.coat, "birth_date": iso(h.birth_date),
        "birth_year": h.birth_date.year if h.birth_date else h.birth_year, "sire": h.sire, "dam": h.dam, "dam_sire": h.dam_sire, "cross": h.cross,
        "breeder": h.breeder, "rearing_farm": h.rearing_farm, "english_name": h.english_name, "name_meaning": h.name_meaning,
        "shares": h.shares, "total_shares": h.total_shares, "report_url": h.report_url or None, "memo": h.memo,
        "next_outlook": event(outlook) if outlook else None,
        "counts": {"reports": h.reports.count(), "photos": h.photos.count(), "races": h.races.count(), "weights": h.weights.count(),
                   "training": h.training_times.count()},
    }


# --- 近況・写真 ---
def photo(p):
    version = f"?v={p.variants}"
    return {
        "id": p.pk, "horse_id": p.horse_id, "report_id": p.report_id,
        "small": reverse("app_photo_file", args=[p.pk, "small"]) + version, "large": reverse("app_photo_file", args=[p.pk, "large"]) + version,
        "original": reverse("app_photo_file", args=[p.pk, "original"]), "width": p.width, "height": p.height,
        "taken_on": iso(p.taken_on), "taken_at": p.taken_at, "source": p.source, "caption": p.caption,
    }


def report(r):
    return {
        "id": r.pk, "horse": {**horse_ref(r.horse), "club": club(r.horse.club)}, "date": iso(r.date), "kind": r.kind, "location": r.location,
        "body": r.body, "note": r.note, "checked": r.checked, "weight_kg": getattr(getattr(r, "weight", None), "kg", None),
        "photos": [photo(p) for p in r.photos.all()], "youtube": r.youtube_videos(), "created_at": iso_time(r.created_at),
    }


# --- 推移 ---
def weight(w):
    return {"id": w.pk, "date": iso(w.date), "months_old": w.horse.months_old(w.date), "kg": w.kg, "source": w.source, "needs_check": w.flags,
            "monthly_change": w.monthly_change, "smooth": w.smooth, "report_id": w.report_id, "race_id": w.race_id,
            "can_confirm": bool(w.flags) and w.source == HorseWeight.REPORT}


def training(t):
    total = t.total
    return {"id": t.pk, "date": iso(t.date), "course": t.course, "course_text": t.course_text, "splits": t.splits, "workout": t.workout,
            "total": {"furlongs": total[0], "seconds": total[1]} if total else None, "last_3f": t.last_3f, "last_1f": t.last_1f,
            "rider": t.rider, "strength": t.strength, "partner": t.partner, "source": t.source, "report_id": t.report_id,
            "needs_check": t.flags, "can_confirm": bool(t.flags) and t.source == t.REPORT}


def status_change(c):
    return {"id": c.pk, "date": iso(c.date), "from": c.from_status or None, "to": c.to_status, "reason": c.reason, "report_id": c.report_id}


def race(r):
    """出走予定・結果。weight_change は with_weight_changes を通した時だけ(ホームの一覧では、手で入れた増減だけ)"""
    result = r.kind == Race.RESULT
    return {
        "id": r.pk, "horse": horse_ref(r.horse), "kind": r.kind, "circuit": r.circuit, "date": iso(r.date), "name": r.race_name, "venue": r.venue,
        "plan_status": None if result else r.plan_status, "confirmed_on": iso(r.confirmed_on), "outcome": r.outcome if result else None,
        "finish": r.finish, "result": r.result_label() or None, "surface": r.surface, "distance": r.distance, "going": r.going, "weather": r.weather,
        "jockey": r.jockey, "carried_weight": number(r.carried_weight), "gate_number": r.gate_number, "horse_number": r.horse_number,
        "field_size": r.field_size, "popularity": r.popularity, "win_odds": number(r.win_odds), "time": r.time_display or None, "margin": r.margin,
        "last_3f": number(r.last_3f), "passing": r.passing, "weight_kg": r.weight_kg,
        "weight_change": getattr(r, "weight_change", r.weight_diff), "memo": r.memo,
    }


def timeline_node(n, today):
    return {"date": iso(n.date), "future": n.date > today, "kind": n.kind, "group": n.group, "tone": n.tone, "title": str(n.title), "when": n.when or None,
            "lines": [str(x) for x in n.lines], "tags": list(n.tags), "source": n.source, "photos": [photo(p) for p in n.photos]}


# --- 予定・お知らせ ---
def event(e):
    today = timezone.localdate()
    group = "notice" if e.is_notice else "outlook" if e.is_outlook else "deadline"
    return {"id": e.pk, "kind": e.kind, "group": group, "title": e.title, "when": e.when_label, "date": iso(e.date), "end_date": iso(e.end_date),
            "date_is_fixed": not e.when_text, "days_left": None if e.when_text else e.days_left(today), "ongoing": e.is_notice and e.is_on(today),
            "overdue": not e.done and not e.is_notice and e.date < today, "horse": horse_ref(e.horse), "club": club(e.club) if e.club else None,
            "memo": e.memo, "pinned": e.pinned, "done": e.done}


# --- 確認が必要なもの ---
# 画面の送り先の名前 → アプリの操作(種類, アプリの入口, 送る中身)。ここに無い操作(候補の登録・請求書など)は「Web で開く」
ACTIONS = {
    "weight_confirm": ("confirm_weight", "app_weight_confirm", {}), "training_confirm": ("confirm_training", "app_training_confirm", {}),
    "event_done": ("complete_event", "app_event_done", {"done": True}),
}
TARGETS = {"horse_detail": "horse", "report_update": "report", "event_update": "event", "invoice_detail": "invoice"}


def _resolve(url):
    try:
        return resolve(url.split("#")[0].split("?")[0])
    except Resolver404:
        return None


def attention(item, request):
    """horses.attention.items() の1件。画面の送り先の URL を、アプリの入口に読み替える"""
    actions = []
    for url, label in [(item.get("confirm"), "確認した"), *((a["url"], a["label"]) for a in item.get("actions", []))]:
        match = _resolve(url) if url else None
        if match and match.url_name in ACTIONS:
            kind, name, body = ACTIONS[match.url_name]
            actions.append({"type": kind, "label": label, "path": reverse(name, args=[match.kwargs["pk"]]), "body": body})
    match = None if item.get("external") else _resolve(item["url"])
    target = {"type": TARGETS[match.url_name], "id": match.kwargs["pk"]} if match and match.url_name in TARGETS else None
    return {"kind": item["kind"], "title": item["title"], "detail": item["detail"], "target": target, "actions": actions,
            "web_url": web_url(request, item["url"])}


# --- お金(見るだけ) ---
def invoice(inv):
    return {"id": inv.pk, "club": club(inv.club), "billing_month": inv.billing_month, "issue_date": iso(inv.issue_date), "debit_date": iso(inv.debit_date),
            "status": inv.status, "paid": inv.paid, "billed_total": inv.billed_total, "payout_total": inv.payout_total, "carryover": inv.carryover,
            "net_total": inv.net_total}


def invoice_detail(inv):
    lines = list(inv.lines.select_related("horse"))
    return {**invoice(inv), "lines_total": sum(x.amount for x in lines), "memo": inv.memo, "attachment_count": inv.attachments.count(),
            "lines": [{"id": x.pk, "horse": horse_ref(x.horse), "category": x.category, "amount": x.amount, "memo": x.memo,
                       "debit_checked": x.checked_at is not None} for x in lines]}


def year_row(r):
    return {"horse": horse_ref(r.horse), "club": club(r.club) if r.club else None, **{key: getattr(r, key) for key, _ in YEARLY_COLUMNS}}


def yearly(y):
    return {"year": y["year"], "basis": y["basis"], "basis_label": y["basis_label"], "columns": [{"key": k, "label": v} for k, v in YEARLY_COLUMNS],
            "horse_rows": [year_row(r) for r in y["horse_rows"]], "fee_rows": [year_row(r) for r in y["fee_rows"]],
            "horse_total": year_row(y["horse_total"]), "fee_total": year_row(y["fee_total"]), "total": year_row(y["total"]),
            "drafts": [invoice(i) for i in y["drafts"]]}


def _totals(t):
    return {"invest": t.invest, "upkeep": t.upkeep, "fees": t.fees, "adjust": t.adjust, "total": t.total}


def forecast(f):
    return {
        "months": [{"month": m.month, **_totals(m.totals), "ending": m.ending, "parts": [
            {"club": club(p.club), "billing_month": p.billing_month, "invoice_id": p.invoice.pk if p.invoice else None, "estimated": p.invoice is None,
             **_totals(p.totals), "lines": [{"horse": horse_ref(x.horse), "category": x.category, "amount": x.amount} for x in p.lines]}
            for p in m.parts]} for m in f["months"]],
        "total": _totals(f["total"]), "later": {"count": f["later_count"], "total": f["later_total"]},
        "no_upkeep": [horse_ref(h) for h in f["no_upkeep"]],
    }
