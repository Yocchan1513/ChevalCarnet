"""API(/api/v1/)。お金・会員番号・持口・自分用メモ・メール・写真は出さない。

読み取りは GET(api_view)。書くのは口座振替の知らせ(POST /api/v1/debits。api_write_view)だけで、ほかに書き込みをするビューを置かない
(トークンの「最後に使われた日時」は guard が書く)。書く API の答えは受け取ったかどうかだけ(照合の結果・請求書・金額を返さない)。
"""
import json
import unicodedata
from datetime import date

from django.db.models import Max, Q
from django.http import JsonResponse
from django.utils import timezone

from core.version import version_info
from finance import debits as finance_debits
from horses import ai_export
from horses.models import Club, Horse, Race, Report, active_q, with_weight_changes, with_weight_growth
from horses.training import with_flags as with_training_flags

from .guard import api_view, api_write_view, error
from .models import DEBITS_WRITE, READ

MAX_LIMIT = 100
DEFAULT_LIMIT = 20


def _json(data):
    return JsonResponse(data, json_dumps_params={"ensure_ascii": False})


def _iso(value):
    return value.isoformat() if value else None


def _horse_or_404(pk):
    return Horse.objects.select_related("club").filter(pk=pk).first()


def _stable(horse):
    label = horse.stable_label() or horse.stable_area
    return label + ("(入厩予定)" if label and horse.stable_planned else "")


def _horse(horse):
    return {"id": horse.pk, "name": horse.name}


def _date_param(request, name):
    value = request.GET.get(name)
    return date.fromisoformat(value) if value else None


@api_view(READ)
def info(request):
    return _json({
        "app": "ChevalCarnet", "version": version_info()["label"], "server_time": timezone.localtime().replace(microsecond=0).isoformat(),
        "latest_report_date": _iso(Report.objects.aggregate(d=Max("date"))["d"]),
        "horses": {"active": Horse.objects.filter(active_q()).count(), "all": Horse.objects.count()},
    })


@api_view(READ)
def horses(request):
    status = request.GET.get("status", "active")
    qs = Horse.objects.select_related("club").order_by("club__name", "name")
    if status == "active":
        qs = qs.filter(active_q())
    elif status == "retired":              # 現役でない(引退・出資終了など)
        qs = qs.exclude(active_q())
    elif status != "all":
        return error(400, "status は active・retired・all のどれかです。")
    items = []
    for h in qs:
        weights = with_weight_growth(h.weights.select_related("report"))
        latest = weights[-1] if weights else None
        items.append({
            **_horse(h), "sex": h.sex, "age": h.age(), "status": h.status, "location": h.location, "stable": _stable(h),
            "club": h.club.name, "retired": not h.is_current,
            "latest_report_date": _iso(h.reports.aggregate(d=Max("date"))["d"]),
            "latest_weight": {"date": _iso(latest.date), "kg": latest.kg, "needs_check": bool(latest.flags)} if latest else None,
        })
    return _json({"status": status, "count": len(items), "horses": items})


@api_view(READ)
def horse_summary(request, pk):
    horse = _horse_or_404(pk)
    if horse is None:
        return error(404, "その馬はいません。")
    key, since, problem = ai_export.parse_range(request.GET)
    if problem:
        return error(400, problem)
    return _json({**_horse(horse), "range": key, "since": _iso(since),
                  "markdown": ai_export.build_markdown(horse, key, since, memo=False)})


def _variants(text):
    """全角・半角の違いでも当たるように(「447」と「４４７」)"""
    half = unicodedata.normalize("NFKC", text)
    full = half.translate({c: c + 0xFEE0 for c in range(0x21, 0x7F)})
    return {text, half, full}


@api_view(READ)
def reports(request):
    try:
        date_from, date_to = _date_param(request, "from"), _date_param(request, "to")
        limit = min(MAX_LIMIT, max(1, int(request.GET.get("limit", DEFAULT_LIMIT))))
        offset = max(0, int(request.GET.get("offset", 0)))
    except ValueError:
        return error(400, "日付は 2026-10-15 の形、limit と offset は数字で指定してください。")
    qs = Report.objects.select_related("horse", "weight").order_by("-date", "-id")
    if request.GET.get("horse"):
        qs = qs.filter(horse_id=request.GET["horse"]) if request.GET["horse"].isdigit() else qs.none()
    if date_from:
        qs = qs.filter(date__gte=date_from)
    if date_to:
        qs = qs.filter(date__lte=date_to)
    if request.GET.get("kind"):
        qs = qs.filter(kind=request.GET["kind"])
    for word in request.GET.get("q", "").split():
        match = Q()
        for variant in _variants(word):
            match |= Q(body__icontains=variant) | Q(location__icontains=variant)
        qs = qs.filter(match)
    total = qs.count()
    items = [{"id": r.pk, "date": _iso(r.date), "horse": _horse(r.horse), "kind": r.kind, "location": r.location,
              "weight_kg": getattr(getattr(r, "weight", None), "kg", None), "body": r.body} for r in qs[offset:offset + limit]]
    return _json({"total": total, "offset": offset, "limit": limit, "reports": items})


@api_view(READ)
def weights(request, pk):
    horse = _horse_or_404(pk)
    if horse is None:
        return error(404, "その馬はいません。")
    records = with_weight_growth(horse.weights.select_related("report", "race"))
    return _json({**_horse(horse), "summary": ai_export.weight_summary(horse), "records": [{
        "date": _iso(w.date), "months_old": horse.months_old(w.date), "kg": w.kg, "source": w.get_source_display(),
        "needs_check": w.flags, "monthly_change": w.monthly_change, "smooth": w.smooth,
        "race": w.race.race_name if w.race_id else None} for w in records],
        "note": "増え方とならした線には、レースの当日の体重と、確認していない値を使っていません。"})


@api_view(READ)
def races(request, pk):
    horse = _horse_or_404(pk)
    if horse is None:
        return error(404, "その馬はいません。")
    kind = request.GET.get("kind", "all")
    qs = horse.races.all() if kind == "all" else horse.races.filter(kind=Race.PLAN if kind == "plan" else Race.RESULT)
    items = []
    for r in sorted(with_weight_changes(qs), key=lambda r: (r.date, r.id)):
        items.append({
            "date": _iso(r.date), "kind": r.get_kind_display(), "circuit": r.get_circuit_display(), "name": r.race_name, "venue": r.venue,
            "result": r.result_label() or None, "surface": r.surface, "distance": r.distance, "going": r.going, "weather": r.weather,
            "jockey": r.jockey, "carried_weight": float(r.carried_weight) if r.carried_weight is not None else None,
            "gate_number": r.gate_number, "horse_number": r.horse_number, "field_size": r.field_size, "popularity": r.popularity,
            "win_odds": float(r.win_odds) if r.win_odds is not None else None, "time": r.time_display or None, "margin": r.margin,
            "last_3f": float(r.last_3f) if r.last_3f is not None else None, "passing": r.passing,
            "weight_kg": r.weight_kg, "weight_change": r.weight_change,
            "plan_status": r.plan_status if r.kind == Race.PLAN else None,
        })
    return _json({**_horse(horse), "kind": kind, "races": items})


@api_view(READ)
def training(request, pk):
    """調教時計。既定は追い切りだけ(light=1 で乗り込みも)。from・to で期間(日付)。needs_check が空でない時計は、確認していない ⚠ の時計"""
    horse = _horse_or_404(pk)
    if horse is None:
        return error(404, "その馬はいません。")
    try:
        date_from, date_to = _date_param(request, "from"), _date_param(request, "to")
    except ValueError:
        return error(400, "日付は 2026-10-15 の形で指定してください。")
    light = request.GET.get("light") == "1"
    qs = horse.training_times.select_related("report").order_by("date", "id")
    if not light:
        qs = qs.filter(workout=True)
    if date_from:
        qs = qs.filter(date__gte=date_from)
    if date_to:
        qs = qs.filter(date__lte=date_to)
    items = []
    for t in with_training_flags(qs):
        total = t.total
        items.append({"date": _iso(t.date), "kind": "追い切り" if t.workout else "乗り込み", "course": t.course, "course_text": t.course_text or None,
                      "splits": t.splits, "total": {"furlongs": total[0], "seconds": total[1]} if total else None,
                      "last_3f": t.last_3f, "last_1f": t.last_1f, "rider": t.rider or None, "strength": t.strength or None,
                      "partner": t.partner or None, "source": t.get_source_display(), "needs_check": t.flags})
    return _json({**_horse(horse), "include_light": light, "from": _iso(date_from), "to": _iso(date_to), "records": items,
                  "note": "時計は秒。コースが違う時計(坂路とウッドなど)は比べられない。needs_check が空でない時計は、確認していない怪しい値。"})


@api_view(READ)
def status_changes(request, pk):
    horse = _horse_or_404(pk)
    if horse is None:
        return error(404, "その馬はいません。")
    return _json({**_horse(horse), "current": horse.status, "changes": [
        {"date": _iso(c.date), "from": c.from_status or None, "to": c.to_status, "reason": c.reason or None, "months_old": horse.months_old(c.date)}
        for c in horse.status_changes.all()]})


@api_view(READ)
def clubs(request):
    """クラブの一覧(範囲 read。MCP など)。お金と会員ページの情報は出さない"""
    return _json({"clubs": [{"id": c.pk, "name": c.name, "short_name": c.short_name or None, "debit_day": c.debit_day}
                            for c in Club.objects.all()]})


MAX_BODY = 4096


@api_write_view(DEBITS_WRITE)
def debits(request, token):
    """口座振替の知らせ。JSON {"payee": "振替先の名前", "date": "2026-11-27", "amount": 12345, "transaction_id": "(任意)"}。
    突き合わせはアプリの中で行い、答えは受け取ったかどうかだけ(照合の結果・請求書・クラブ・金額は返さない)。
    同じ明細を何度送っても1件にまとめる(duplicate: true)"""
    if len(request.body) > MAX_BODY:
        return error(413, "送る中身が大きすぎます。")
    try:
        body = json.loads(request.body.decode("utf-8") or "null")
    except (UnicodeDecodeError, ValueError):
        return error(400, "中身は JSON で送ってください。")
    if not isinstance(body, dict):
        return error(400, "中身は JSON のオブジェクト({...})で送ってください。")
    payee = body.get("payee")
    if not isinstance(payee, str) or not payee.strip() or len(payee) > 100:
        return error(400, "payee(振替先の名前。100字まで)を指定してください。")
    payee = payee.strip()
    club = finance_debits.find_club(payee)              # 決まらなくても受け取る(「確認が必要なもの」でクラブを選ぶ)
    try:
        day = date.fromisoformat(body.get("date") or "")
    except (TypeError, ValueError):
        return error(400, "date は 2026-11-27 の形で指定してください。")
    amount = body.get("amount")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount == 0:
        return error(400, "amount は 0 でない整数(円)で指定してください。マイナス(出金)でも構いません。")
    transaction_id = body.get("transaction_id") or ""
    if not isinstance(transaction_id, str) or len(transaction_id) > 100:
        return error(400, "transaction_id は100字までの文字で指定してください。")
    notice, created = finance_debits.receive(club, day, abs(amount), transaction_id.strip(), token.name, payee=payee)
    return _json({"accepted": True, "notice_id": notice.pk, "duplicate": not created})


def not_found(request, exception=None):
    """api コンテナには画面が無いので、見つからない時も JSON で返す"""
    return error(404, "その URL はありません。/api/v1/ の下を使ってください。")


def server_error(request):
    return error(500, "サーバーでエラーが起きました。")
