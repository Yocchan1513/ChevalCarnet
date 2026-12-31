"""アプリ(iOS・Android)用の API(/app/v1/)。仕様書は docs/app-api.md。

web コンテナが持ち、画面と同じ Caddy の入口(HTTPS)を通る。家の中か VPN からだけ届く(horse の画面と同じ)。
できるのは、見ること(お金も)と、日常の書き込み(近況・写真・確認・馬体重の手入力・予定の完了)。
お金の入力・馬やクラブの設定・削除は置かない(画面で行う)。判断と保存は画面と同じ部品(フォーム・horses/home.py など)を使う。
"""
from collections import Counter

from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.datastructures import MultiValueDict

from api.views import _variants
from core.version import version_info
from finance import stats
from finance.forecast import forecast
from finance.models import Invoice
from horses import attention, photos as photo_utils, timeline
from horses.forms import HorseWeightForm, PhotoFieldsMixin, ReportForm
from horses.home import home_data, over_q
from horses.models import (HORSE_STATUSES, NOTICE_KINDS, REPORT_KINDS, STATUS_GROUPS, Club, ClubCheck, Event, Horse, HorseWeight, Photo, Race, Report,
                           TrainingTime, active_q, with_weight_changes, with_weight_growth)
from horses.notify import Notice, deliver
from horses.training import with_flags as with_training_flags
from horses.views import _next_outlook, _stale_days, horse_rows
from horses.weights import MAX_KG, MIN_KG, find_weights, guess_weight

from . import serializers as out
from .guard import ApiError, endpoint, form_error, paged, parse_date, query_choice, query_date, query_int, read_json
from .models import CODE_TTL, IDLE_LIMIT, PLATFORMS, LoginCode

API_VERSION = 1             # 今までのアプリが動かなくなる変え方をする時は、/app/v2/ を足す
MAX_PHOTO_MB = PhotoFieldsMixin.MAX_BYTES // 1024 // 1024


def _device(d):
    return {"id": d.pk, "name": d.name, "platform": d.platform, "created_at": out.iso_time(d.created_at)}


# --- 接続とログイン ---
def _ping(request):
    return {"app": "ChevalCarnet", "api_version": API_VERSION}


def _login(request):
    body = read_json(request, {"code": str, "device_name": str, "platform": str, "app_version": str})
    name, platform = (body.get("device_name") or "").strip()[:100], body.get("platform")
    fields = {}
    if not name:
        fields["device_name"] = ["端末の名前を送ってください。"]
    if platform not in dict(PLATFORMS):
        fields["platform"] = ["ios か android で送ってください。"]
    if fields:
        raise ApiError(400, "invalid", " ".join(m for ms in fields.values() for m in ms), fields)
    issued = LoginCode.redeem(body.get("code") or "", name, platform, (body.get("app_version") or "")[:50])
    if issued is None:
        raise ApiError(400, "invalid_code",
                       f"このQRコードは使えません({int(CODE_TTL.total_seconds() // 60)}分を過ぎたか、もう使われています)。画面で新しいQRコードを出してください。")
    device, token = issued
    text = f"{device.get_platform_display()} の端末「{device.name}」がアプリにログインしました。"
    deliver(Notice(key=f"app-login:{device.pk}", title="アプリにログインしました", body=text, url="/more/app-devices/",
                   discord=f"**アプリにログインしました**\n{text}\n心当たりが無ければ、「その他 → アプリの端末」でログアウトさせてください。"), timezone.now())
    return 201, {"token": token, "device": _device(device)}


def _logout(request):
    request.device.revoke()
    return {"ok": True}


def _me(request):
    return {
        "device": _device(request.device), "server_version": version_info()["version"], "api_version": API_VERSION,
        "server_time": out.iso_time(timezone.now()), "web_url": out.base_url(request), "idle_logout_days": IDLE_LIMIT.days,
        "stale_days": _stale_days(), "report_kinds": REPORT_KINDS,
        "horse_statuses": [{"name": s, "group": STATUS_GROUPS[s]} for s in HORSE_STATUSES],
        "weight_kg": {"min": MIN_KG, "max": MAX_KG}, "photo": {"max_mb": MAX_PHOTO_MB, "extensions": sorted(photo_utils.ALLOWED_EXTENSIONS)},
    }


# --- ホーム ---
def _home(request):
    today = timezone.localdate()
    data = home_data(today)
    return {
        "today": out.iso(today),
        "check_clubs": [{**out.club(t["club"]), "done": t["done"], "login_url": t["club"].login_url or None,
                         "closed_label": t["club"].closed_label or None} for t in data["todays"]],
        "missed_clubs": [{**out.club(c), "date": out.iso(data["yesterday"]), "login_url": c.login_url or None,
                          "closed_label": c.closed_label or None} for c in data["missed"]],
        "attention_counts": [{"kind": k, "count": n} for k, n in Counter(a["kind"] for a in attention.items()).items()],
        "race_plans": [out.race(r) for r in data["race_plans"]], "race_results": [out.race(r) for r in data["race_results"]],
        "events": [out.event(row["event"]) for row in data["events"]],
    }


def _attention(request):
    items = attention.items()
    return {"count": len(items), "items": [out.attention(a, request) for a in items]}


# --- クラブ ---
def _clubs(request):
    return {"items": [out.club_detail(c) for c in Club.objects.all()]}


def _club_check(request, pk):
    club, today = get_object_or_404(Club, pk=pk), timezone.localdate()
    body = read_json(request, {"date": str})
    day = parse_date("date", body["date"]) if body.get("date") else today
    if day > today:
        raise ApiError(400, "invalid", "これからの日付は確認済みにできません。", {"date": ["これからの日付です。"]})
    ClubCheck.objects.get_or_create(club=club, check_date=day)
    return {"club_id": club.pk, "date": out.iso(day), "done": True}


# --- 馬 ---
def _horses(request):
    tab = query_choice(request, "status", ("active", "all"), "active")
    sort = query_choice(request, "sort", ("club", "status"), "club")
    active = Horse.objects.filter(active_q())
    rows = horse_rows(active if tab == "active" else Horse.objects.all(), timezone.localdate(), _stale_days(), sort)
    return {"counts": {"active": active.count(), "all": Horse.objects.count()}, "items": [out.horse_row(r) for r in rows]}


def _horse_row(pk):
    rows = horse_rows(Horse.objects.filter(pk=pk), timezone.localdate(), _stale_days())
    if not rows:
        raise Http404
    return rows[0]


def _horse(request, pk):
    row = _horse_row(pk)
    return out.horse_detail(row, _next_outlook(row["horse"], timezone.localdate())["outlook"])


def _horse_checked(request, pk):
    """「更新なし」: 近況は登録せず、最終確認だけを今にする"""
    get_object_or_404(Horse, pk=pk)
    now = timezone.now()
    Horse.objects.filter(pk=pk).update(last_checked_at=now)
    return {"horse_id": pk, "last_checked_at": out.iso_time(now)}


def _timeline(request, pk):
    horse, today = get_object_or_404(Horse.objects.select_related("club"), pk=pk), timezone.localdate()
    group, order = query_choice(request, "group", tuple(timeline.GROUPS), "all"), query_choice(request, "order", tuple(timeline.ORDERS), "new")
    return {"today": out.iso(today), "items": [out.timeline_node(n, today) for n in timeline.build(horse, today, group, order)]}


def _horse_photos(request, pk):
    return paged(request, get_object_or_404(Horse, pk=pk).photos.all(), out.photo, default=60)


def _races(request, pk):
    horse = get_object_or_404(Horse, pk=pk)
    races = sorted(with_weight_changes(horse.races.select_related("horse")), key=lambda r: (r.date, r.id))
    return {"record": horse.record()["text"], "plans": [out.race(r) for r in races if r.kind == Race.PLAN],
            "results": [out.race(r) for r in reversed(races) if r.kind == Race.RESULT]}


def _weight_records(horse):
    return with_weight_growth(horse.weights.select_related("report", "race", "horse"))


def _weights(request, pk):
    horse = get_object_or_404(Horse, pk=pk)
    return {"age_is_assumed": horse.age_is_assumed, "items": [out.weight(w) for w in _weight_records(horse)]}


def _weight_add(request, pk):
    horse = get_object_or_404(Horse, pk=pk)
    form = HorseWeightForm(read_json(request, {"date": str, "kg": int}))
    if not form.is_valid():
        raise form_error(form)
    record = form.save(commit=False)
    record.horse, record.source = horse, HorseWeight.MANUAL
    record.save()
    return 201, next(out.weight(w) for w in _weight_records(horse) if w.pk == record.pk)


def _weight_confirm(request, pk):
    record = get_object_or_404(HorseWeight, pk=pk, source=HorseWeight.REPORT)
    HorseWeight.objects.filter(pk=pk).update(checked_kg=record.kg)
    return next(out.weight(w) for w in _weight_records(record.horse) if w.pk == pk)


def _training(request, pk):
    horse = get_object_or_404(Horse, pk=pk)
    return {"items": [out.training(t) for t in with_training_flags(horse.training_times.select_related("report"))]}


def _training_confirm(request, pk):
    record = get_object_or_404(TrainingTime, pk=pk, source=TrainingTime.REPORT)
    record.checked_splits = record.splits
    record.save(update_fields=["checked_splits"])
    return out.training(with_training_flags([record])[0])


def _status_changes(request, pk):
    horse = get_object_or_404(Horse, pk=pk)
    return {"current": horse.status, "items": [out.status_change(c) for c in horse.status_changes.all()]}


# --- 近況 ---
REPORTS = Report.objects.select_related("horse__club", "weight").prefetch_related("photos")
REPORT_FIELDS = {"date": str, "kind": str, "location": str, "body": str, "note": str, "checked": bool, "weight_kg": int, "new_status": str,
                 "update_location": bool}


def _reports(request):
    """並びは近況の日付の新しい順(同じ日なら、後から登録した方が先)"""
    qs, horse, kind = REPORTS.all(), query_int(request, "horse"), query_choice(request, "kind", ("", *REPORT_KINDS), "")
    date_from, date_to = query_date(request, "from"), query_date(request, "to")
    if horse is not None:
        qs = qs.filter(horse_id=horse)
    if request.GET.get("club"):
        qs = qs.filter(horse__club_id=query_int(request, "club"))
    if kind:
        qs = qs.filter(kind=kind)
    if date_from:
        qs = qs.filter(date__gte=date_from)
    if date_to:
        qs = qs.filter(date__lte=date_to)
    if query_choice(request, "unchecked", ("0", "1"), "0") == "1":
        qs = qs.filter(checked=False)
    for word in request.GET.get("q", "").split()[:10]:
        match = Q()
        for v in _variants(word):               # 全角・半角のどちらでも当たるように
            match |= Q(body__icontains=v) | Q(note__icontains=v) | Q(location__icontains=v)
        qs = qs.filter(match)
    return paged(request, qs.order_by("-date", "-id"), out.report)


def _report(request, pk):
    return out.report(get_object_or_404(REPORTS, pk=pk))


def _save_report(data, instance=None):
    """画面と同じフォームで保存する(馬体重・調教時計・出走予定や移動の候補も、同じように入る)"""
    form = ReportForm(data, instance=instance, initial={"horse": data["horse"]})
    if not form.is_valid():
        raise form_error(form)
    return out.report(REPORTS.get(pk=form.save().pk))


def _report_create(request):
    body = read_json(request, {"horse_id": int, **REPORT_FIELDS})
    horse = Horse.objects.filter(pk=body.pop("horse_id", None)).first()
    if horse is None:
        raise ApiError(400, "invalid", "馬を選んでください。", {"horse_id": ["その馬はいません。"]})
    data = {"date": out.iso(timezone.localdate()), "kind": REPORT_KINDS[0], "location": horse.location, "checked": True, **body, "horse": horse.pk}
    if "weight_kg" not in body:                 # 送らなければ本文から拾う(画面で本文を貼った時と同じ)。null なら入れない
        data["weight_kg"] = guess_weight(body.get("body") or "")
    return 201, _save_report(data)


def _report_update(request, pk):
    """送った項目だけを変える。weight_kg を送らなければ今の値のまま(本文を変えても拾い直さない)"""
    report, body = get_object_or_404(REPORTS, pk=pk), read_json(request, REPORT_FIELDS)
    if set(body) == {"checked"}:                # 確認済みの切り替えだけなら、本文の拾い直しはしない
        report.checked = bool(body["checked"])
        report.save()
        return out.report(REPORTS.get(pk=pk))
    weight = HorseWeight.objects.filter(report=report).first()
    now = {"date": out.iso(report.date), "kind": report.kind, "location": report.location, "body": report.body, "note": report.note,
           "checked": report.checked, "weight_kg": weight.kg if weight else None}
    return _save_report({**now, **body, "horse": report.horse_id}, report)


def _weight_guess(request):
    body = read_json(request, {"body": str}).get("body") or ""
    return {"kg": guess_weight(body), "candidates": find_weights(body)}


# --- 写真 ---
def _photo_add(request, pk):
    """1枚ずつ送る(multipart/form-data)。report_id を付けると、その近況に添える"""
    horse, report = get_object_or_404(Horse, pk=pk), None
    files = request.FILES.getlist("photo")
    if len(files) != 1:
        raise ApiError(400, "invalid", "写真は photo に1枚ずつ付けて送ってください。", {"photo": ["1枚だけ付けてください。"]})
    if request.POST.get("report_id"):
        key = request.POST["report_id"]
        report = horse.reports.filter(pk=key).first() if key.isascii() and key.isdigit() else None
        if report is None:
            raise ApiError(400, "invalid", "その近況は、この馬にはありません。", {"report_id": ["この馬の近況ではありません。"]})
    names = {"photo_taken_on": "taken_on", "photo_taken_at": "taken_at", "photo_source": "source", "photo_caption": "caption", "photos": "photo"}
    form = PhotoFieldsMixin({k: request.POST.get(v, "") for k, v in names.items()}, MultiValueDict({"photos": files}))
    if not form.is_valid():
        raise form_error(form, names)
    if not form.cleaned_data["photo_source"]:   # 画面と同じ既定: 近況に添えるならクラブ提供、写真だけなら自分で撮影
        form.cleaned_data["photo_source"] = Photo.CLUB if report else Photo.SELF
    return 201, out.photo(form.save_photos(horse, report)[0])


def _photo_file(request, pk, size):
    photo = get_object_or_404(Photo, pk=pk)
    if size == "original":
        return photo_utils.original_response(photo)
    if size not in photo_utils.VARIANTS:
        raise Http404
    return photo_utils.variant_response(photo, size)


# --- 予定・お知らせ ---
def _events(request):
    today = timezone.localdate()
    group = query_choice(request, "group", ("all", "plan", "notice"), "all")
    qs = Event.objects.select_related("horse", "club")
    if group != "all":
        qs = qs.filter(kind__in=NOTICE_KINDS) if group == "notice" else qs.exclude(kind__in=NOTICE_KINDS)
    past = query_choice(request, "past", ("0", "1"), "0") == "1"
    qs = qs.filter(over_q(today)).order_by("-date", "-id") if past else qs.exclude(over_q(today)).order_by("-pinned", "date", "id")
    return paged(request, qs, out.event, default=50)


def _event_done(request, pk):
    event, body = get_object_or_404(Event.objects.select_related("horse", "club"), pk=pk), read_json(request, {"done": bool})
    if body.get("done") is None:
        raise ApiError(400, "invalid", "done を true か false で送ってください。", {"done": ["必須です。"]})
    event.done = body["done"]
    event.save(update_fields=["done"])
    return out.event(event)


# --- お金(見るだけ。GET のほかを足さない) ---
def _invoices(request):
    qs, club, year = Invoice.objects.select_related("club"), query_int(request, "club"), query_int(request, "year", low=1900, high=9999)
    status = query_choice(request, "status", ("all", Invoice.DRAFT, Invoice.CONFIRMED), "all")
    if club is not None:
        qs = qs.filter(club_id=club)
    if year:
        qs = qs.filter(billing_month__startswith=f"{year}-")
    if status != "all":
        qs = qs.filter(status=status)
    return paged(request, qs, out.invoice)


def _invoice(request, pk):
    return out.invoice_detail(get_object_or_404(Invoice.objects.select_related("club"), pk=pk))


def _yearly(request):
    year = query_int(request, "year", timezone.localdate().year, 1900, 9999)
    return out.yearly(stats.yearly(year, query_choice(request, "basis", tuple(stats.YEARLY_BASES), "month")))


def _forecast(request):
    return out.forecast(forecast())


def _not_found(request, path=""):
    raise ApiError(404, "not_found", "その URL はありません。")


ping, login, logout, me = endpoint(public=True, GET=_ping), endpoint(public=True, POST=_login), endpoint(POST=_logout), endpoint(GET=_me)
home, attention_items = endpoint(GET=_home), endpoint(GET=_attention)
clubs, club_check = endpoint(GET=_clubs), endpoint(POST=_club_check)
horses, horse, horse_checked = endpoint(GET=_horses), endpoint(GET=_horse), endpoint(POST=_horse_checked)
horse_timeline, races, status_changes = endpoint(GET=_timeline), endpoint(GET=_races), endpoint(GET=_status_changes)
weights, weight_confirm = endpoint(GET=_weights, POST=_weight_add), endpoint(POST=_weight_confirm)
training, training_confirm = endpoint(GET=_training), endpoint(POST=_training_confirm)
reports, report = endpoint(GET=_reports, POST=_report_create), endpoint(GET=_report, PATCH=_report_update)
weight_guess = endpoint(POST=_weight_guess)
horse_photos, photo_file = endpoint(GET=_horse_photos, POST=_photo_add), endpoint(GET=_photo_file)
events, event_done = endpoint(GET=_events), endpoint(POST=_event_done)
invoices, invoice, yearly, money_forecast = endpoint(GET=_invoices), endpoint(GET=_invoice), endpoint(GET=_yearly), endpoint(GET=_forecast)
not_found = endpoint(public=True, GET=_not_found, POST=_not_found, PATCH=_not_found, PUT=_not_found, DELETE=_not_found)
