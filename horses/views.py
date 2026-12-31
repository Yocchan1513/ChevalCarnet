import json
import logging
import re
from collections import Counter
from datetime import datetime
from itertools import groupby

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.db.models import Case, Max, OuterRef, Q, Subquery, Value, When
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.http import content_disposition_header, url_has_allowed_host_and_scheme, urlencode
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, DetailView, ListView, UpdateView

from core.security import proxy_warning

from . import ai_export, attention, batch, csvio, demo, guide, moves, discord, push, timeline
from . import photos as photo_utils
from .forms import (ClubForm, EventForm, HorseForm, HorseWeightForm, PhotoAddForm, PhotoEditForm, RaceForm, ReportFilterForm, ReportForm, StatusChangeForm,
                    SettingsForm, MoveCandidateForm, TimelineEntryForm, TrainingTimeForm)
from .home import event_rows, home_data, over_q
from .models import (MoveCandidate, NOTICE_KINDS, OUTLOOK_KINDS, TimelineEntry, HORSE_STATUSES, REPORT_KINDS, Club, ClubCheck, ClubMail, Event, Horse, HorseStatusChange, HorseWeight, Photo, PushSubscription, Race,
                     RaceCandidate, Report, TrainingTime, active_q, get_setting, set_setting, with_weight_changes, with_weight_flags,
                     with_weight_growth)
from .weights import find_weights, guess_weight

logger = logging.getLogger(__name__)


def _pk(value):
    """URL やフォームから来た ID。数字でなければ None(そのまま filter に渡すと 500 になる)"""
    value = str(value or "").strip()
    return int(value) if value.isdigit() else None


def _back(request, default="home"):
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    return redirect(default)


def _stale_days():
    return int(get_setting("stale_days") or 14)


SORTS = {"club": "クラブ順", "status": "ステータス順"}
ATTENTION_ON_HOME = 5       # ホームの「確認が必要なもの」に出す件数(残りは「すべて見る」)


def _sort(request):
    return "status" if request.GET.get("sort") == "status" else "club"


VIEWS = {"cards": "カード", "table": "表"}


def _list_view(request):
    """一覧の見せ方(カード/表)。選んだ方をログインの間おぼえる(ホームと「馬」で共通)"""
    if request.GET.get("view") in VIEWS:
        request.session["horse_view"] = request.GET["view"]
    return request.session.get("horse_view", "cards")


def _latest_photos(horses):
    """馬ごとの、いちばん新しい写真(並びは Photo の既定: 撮影日の新しい順)"""
    found = {}
    for p in Photo.objects.filter(horse__in=horses):
        found.setdefault(p.horse_id, p)
    return found


def _latest_weights(horses):
    """馬ごとの、いちばん新しい馬体重。.change に前回からの増減(前回の記録は .since)。

    比べるのは同じ性格の記録どうし(レース当日の体重は輸送のあとの値なので、レースどうし)。
    確認していない ⚠ の値は、増減を出さず、比べる相手にもしない(推移タブの増え方と同じ考え方)"""
    found = {}
    records = HorseWeight.objects.filter(horse__in=horses).select_related("report").order_by("horse_id", "date", "id")
    for horse_id, group in groupby(records, key=lambda w: w.horse_id):
        *before, last = with_weight_flags(group)
        last.is_race = last.source == HorseWeight.RACE
        last.since = next((w for w in reversed(before) if not w.flags and (w.source == HorseWeight.RACE) == last.is_race), None)
        last.change = None if last.flags or last.since is None else last.kg - last.since.kg
        last.change_text = "" if last.change is None else ("±0" if last.change == 0 else f"{last.change:+d}".replace("-", "−"))
        found[horse_id] = last
    return found


def horse_rows(qs, today, stale_days, sort="club"):
    """一覧表・カードに出す行。最終更新日(近況の最新日)と、最終確認からの日数を付ける。
    sort="status" なら、ステータスの流れの順(育成中 → 入厩 → … → 乗り出し間近 → 乗り出し再開)。同じステータスの中はクラブ順"""
    rows = []
    qs = qs.select_related("club").annotate(last_report=Max("reports__date"))
    if sort == "status":
        order = Case(*[When(status=s, then=Value(i)) for i, s in enumerate(HORSE_STATUSES)], default=Value(len(HORSE_STATUSES)))
        qs = qs.order_by(order, "club__name", "name")
    qs = list(qs)
    photos, weights = _latest_photos(qs), _latest_weights(qs)
    for h in qs:
        days = h.days_since_check(today)
        # ⚠と赤は、最終確認から stale_days 日以上たった時だけ。一度も確認していない馬は控えめな「未確認」
        rows.append({"horse": h, "days": days, "stale": days is not None and days >= stale_days, "sex_age": h.sex_age(today),
                     "photo": photos.get(h.pk), "weight": weights.get(h.pk)})
    return rows


def _tab(request):
    return "all" if request.GET.get("tab") in ("all", "retired") else "active"     # retired は前の URL(今は「すべて」)


def _tab_horses(tab):
    """タブの馬と、タブに出す頭数。現役 = active_q、すべて = 全頭"""
    active = Horse.objects.filter(active_q())
    return (active if tab == "active" else Horse.objects.all()), {"active": active.count(), "all": Horse.objects.count()}


@login_required
def dashboard(request):
    today = timezone.localdate()
    stale_days = _stale_days()
    data = home_data(today)
    tab, sort = _tab(request), _sort(request)
    horses, counts = _tab_horses(tab)
    rows = horse_rows(horses, today, stale_days, sort)
    needs_webhook = not get_setting("discord_webhook_url") and any(c.notify_chat for c in data["clubs"])
    needs = attention.items()
    steps = guide.current()
    # 「確認が必要なもの」は閉じた状態で出す。中のボタンを押して戻った時は、開いたまま続けられるようにする
    params = request.GET.copy()
    params["open"] = "1"
    return render(request, "horses/dashboard.html", {
        **{k: data[k] for k in ("race_plans", "race_results", "events", "todays", "missed", "yesterday")}, "view": _list_view(request), "views": VIEWS,
        "attention_kinds": Counter(a["kind"] for a in needs).items(), "attention_open": request.GET.get("open") == "1",
        "attention_next": f"{reverse('home')}?{params.urlencode()}",
        "attention": needs[:ATTENTION_ON_HOME], "attention_count": len(needs), "counts": counts, "tab": tab, "sort": sort, "sorts": SORTS, "base_url": reverse("home"),
        "rows": rows,
        "stale_days": stale_days, "proxy_warning": proxy_warning(request), "needs_webhook": needs_webhook and not steps and not demo.is_on(), "guide": steps,
    })


@login_required
@require_POST
def guide_close(request):
    guide.close()
    messages.success(request, "案内を閉じました。「その他」からもう一度出せます。")
    return redirect("home")


@login_required
@require_POST
def guide_open(request):
    if not guide.reopen():
        messages.success(request, "「はじめに」の手順は、すべて終わっています。")
    return redirect("home")


@login_required
@require_POST
def demo_start(request):
    try:
        demo.start()
    except demo.DemoError as e:
        messages.error(request, str(e))
    else:
        messages.success(request, "お試しデータを入れました。自由に触ってみてください。")
    return redirect("home")


@login_required
def demo_end(request):
    if request.method == "POST":
        try:
            demo.end()
        except demo.DemoError as e:
            messages.error(request, str(e))
            return redirect("demo_end" if demo.is_on() else "home")
        guide.reopen()
        messages.success(request, "お試しデータを消しました。ここから自分の記録を始められます。")
        return redirect("home")
    if not demo.is_on():
        return redirect("home")
    return render(request, "horses/demo_end.html", {"plan": demo.plan()})


@login_required
def attention_list(request):
    """「確認が必要なもの」の全部(ホームには ATTENTION_ON_HOME 件まで)"""
    needs = attention.items()
    return render(request, "horses/attention_list.html", {"attention": needs, "attention_count": len(needs)})


@login_required
@require_POST
def club_check(request, pk):
    club = get_object_or_404(Club, pk=pk)
    try:
        day = datetime.strptime(request.POST.get("date", ""), "%Y-%m-%d").date()
    except ValueError:
        day = timezone.localdate()
    ClubCheck.objects.get_or_create(club=club, check_date=day)
    return _back(request)


@login_required
@require_POST
def horse_nochange(request, pk):
    horse = get_object_or_404(Horse, pk=pk)
    horse.last_checked_at = timezone.now()
    horse.save(update_fields=["last_checked_at"])
    return _back(request)


# --- 馬 ---
@login_required
def horse_list(request):
    tab, sort = _tab(request), _sort(request)
    horses, counts = _tab_horses(tab)
    rows = horse_rows(horses, timezone.localdate(), _stale_days(), sort)
    return render(request, "horses/horse_list.html", {"rows": rows, "tab": tab, "sort": sort, "sorts": SORTS, "counts": counts,
                                                       "view": _list_view(request), "views": VIEWS,
                                                       "base_url": reverse("horse_list"), "stale_days": _stale_days()})


def _ms(d):
    return int(datetime(d.year, d.month, d.day).timestamp() * 1000)


def _chart_points(horse, weights):
    return [{"t": _ms(w.date), "age": horse.months_old(w.date), "kg": w.kg, "source": w.source, "flags": w.flags, "rate": w.monthly_text,
             "note": w.race.race_name if w.race_id else ""} for w in weights]


def _info_rows(h, today):
    rec = h.record()
    age = h.age(today)
    born = f"{h.birth_date:%Y/%m/%d}" if h.birth_date else (f"{h.birth_year}年生" if h.birth_year else "")
    stable = h.stable_label() + ("(入厩予定)" if h.stable_planned and h.stable else "")
    cross = [x.strip() for x in re.split(r"\s{2,}|[、/／]", h.cross) if x.strip()]
    rows = [
        ("クラブ", h.club_horse_no, "club"),   # クラブ名と色の丸はテンプレートで出す。値は愛馬番号
        ("募集馬名", h.recruit_name, "text"),
        ("在厩地", h.location, "text"),
        ("クラス", h.race_class, "text"),
        ("成績", f"{rec['text']} / {rec['summary']} ※地方含む", "text"),
        ("性別 / 毛色", " / ".join(x for x in (h.sex, h.coat) if x), "text"),
        ("年齢 / 生年月日", " / ".join(x for x in ((f"{age}歳" if age is not None else ""), born) if x), "text"),
        ("父", h.sire, "text"),
        ("母", h.dam, "text"),
        ("母の父", h.dam_sire, "text"),
        ("クロス", cross, "cross"),
        ("厩舎", stable, "text"),
        ("生産 / 育成", " / ".join(x for x in (h.breeder, h.rearing_farm) if x), "text"),
        ("英語名", h.english_name, "text"),
        ("馬名の意味", h.name_meaning, "text"),
        ("出資", f"持口 {h.shares}" + (f" / 総口数 {h.total_shares}" if h.total_shares else ""), "text"),
    ]
    return [row for row in rows if row[1] or row[2] == "club"]


class HorseDetail(LoginRequiredMixin, DetailView):
    model = Horse
    template_name = "horses/horse_detail.html"
    TABS = ("reports", "timeline", "photos", "races", "trend", "memo")

    def get_queryset(self):
        return Horse.objects.select_related("club")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        h, today = self.object, timezone.localdate()
        tab = self.request.GET.get("tab")
        tab = tab if tab in self.TABS else "reports"
        photos = list(h.photos.all())
        ctx.update({
            "tab": tab, "days": h.days_since_check(today), "stale_days": _stale_days(), "info_rows": _info_rows(h, today),
            "months": range(1, 13),
            "age": h.age(today), "gallery": photos[:12], "photos": photos,
            **_next_outlook(h, today),
        })
        if tab == "reports":
            reports = h.reports.prefetch_related("photos")
            year, month = self.request.GET.get("year", ""), self.request.GET.get("month", "")
            if year.isdigit():
                reports = reports.filter(date__year=int(year))
                if month.isdigit():
                    reports = reports.filter(date__month=int(month))
            ctx.update({"reports": reports[:50], "years": [d.year for d in h.reports.dates("date", "year", order="DESC")],
                        "sel_year": year, "sel_month": month})
        elif tab == "timeline":
            group, order = self.request.GET.get("group"), self.request.GET.get("order")
            group, order = group if group in timeline.GROUPS else "all", order if order in timeline.ORDERS else "new"
            ctx.update({"nodes": timeline.build(h, today, group, order), "today": today, "tl_group": group, "tl_order": order,
                        "tl_groups": timeline.GROUPS, "tl_orders": timeline.ORDERS})
        elif tab == "races":
            ctx["plans"] = list(h.races.filter(kind=Race.PLAN).order_by("date"))
            ctx["results"] = list(h.races.filter(kind=Race.RESULT))
            ctx["record"] = h.record()
        elif tab == "trend":
            weights = with_weight_growth(h.weights.select_related("report", "race"))
            changes = list(h.status_changes.select_related("report"))
            for change in changes:
                change.months = h.months_old(change.date)
            races = with_weight_changes(h.races.filter(kind=Race.RESULT))
            ctx.update({
                "weights": weights, "weights_desc": weights[::-1], "race_rows": races, "flagged_count": sum(1 for w in weights if w.flags),
                "points": _chart_points(h, weights),
                "chart": {
                    "points": _chart_points(h, weights),
                    "smooth": [{"t": _ms(w.date), "age": h.months_old(w.date), "kg": w.smooth} for w in weights if w.smooth is not None],
                    "statuses": [{"t": _ms(c.date), "age": c.months, "label": c.to_status} for c in changes],
                },
                "weight_form": HorseWeightForm(initial={"date": today}),
                **_training_context(h, today),
                "status_changes": changes, "status_form": StatusChangeForm(horse=h, initial={"date": today}),
                "has_age": h.birth_for_months() is not None, "age_is_assumed": h.age_is_assumed,
            })
        return ctx


def _next_outlook(horse, today):
    """馬の詳細の上に出す、次の見込み(検査・復帰・目標)を1つと、残りの件数。これからのものが無ければ、時期を過ぎたもの"""
    events = list(horse.events.filter(done=False).filter(kind__in=OUTLOOK_KINDS).order_by("date", "id"))
    event = next((e for e in events if e.date >= today), events[-1] if events else None)
    return {"outlook": event, "outlook_days": event.days_left(today) if event else None, "outlook_more": len(events) - 1}


def _training_context(horse, today):
    """推移タブの調教時計: 一覧(新しい順)とグラフの点(確認していない ⚠ の時計はグラフに入れない)"""
    from .training import with_flags
    records = with_flags(horse.training_times.select_related("report"))
    points = []
    for t in records:
        total = t.total
        if t.flags or total is None:
            continue
        points.append({"t": _ms(t.date), "course": t.course, "workout": t.workout, "last1f": t.last_1f, "total": total[1], "f": total[0],
                       "splits": t.splits, "rider": t.rider, "strength": t.strength, "partner": t.partner})
    return {"training": records, "training_desc": records[::-1], "training_chart": {"points": points},
            "training_form": TrainingTimeForm(initial={"date": today})}


class HorseCreate(LoginRequiredMixin, CreateView):
    model = Horse
    form_class = HorseForm
    template_name = "horses/horse_form.html"
    extra_context = {"title": "馬を登録"}

    def get_success_url(self):
        return reverse("horse_detail", args=[self.object.pk])


class HorseUpdate(LoginRequiredMixin, UpdateView):
    model = Horse
    form_class = HorseForm
    template_name = "horses/horse_form.html"
    extra_context = {"title": "馬を編集"}

    def get_success_url(self):
        return reverse("horse_detail", args=[self.object.pk])


def _counts_text(items):
    """[("近況", 3), ("写真", 0)] → 「近況 3件・…」(0件は書かない)"""
    return "・".join(f"{label} {n}件" for label, n in items if n)


class HorseDelete(LoginRequiredMixin, DeleteView):
    """請求書の明細か賞金・分配金がある馬は消せない(お金の記録が消える・明細は消せない)。出資終了・引退のステータスにしてもらう"""
    model = Horse
    template_name = "horses/confirm_delete.html"
    success_url = reverse_lazy("horse_list")
    KEEP = "引退した馬は、削除せずステータスを「引退」(ファンド解散などは「出資終了」)にすると、現役の一覧から外れます(記録は残ります)。"

    def _blocked(self):
        from finance.models import InvoiceLine
        money = _counts_text([("請求書の明細", InvoiceLine.objects.filter(horse=self.object).count()),
                              ("賞金・分配金", self.object.prizes.count())])
        return f"この馬には {money} があるため、削除できません。{self.KEEP}" if money else ""

    def get_context_data(self, **kwargs):
        from finance.models import FeeTemplate
        ctx = super().get_context_data(**kwargs)
        h = self.object
        ctx["error"] = self._blocked()
        gone = _counts_text([("近況", h.reports.count()), ("写真", h.photos.count()), ("出走予定・結果", h.races.count()),
                             ("馬体重", h.weights.count()), ("歩みに足したもの", h.timeline_entries.count()), ("調教時計", h.training_times.count()),
                             ("出資金の支払予定", h.installments.count()), ("定額費用", FeeTemplate.objects.filter(horse=h).count())])
        ctx["warning"] = (f"一緒に削除されるもの: {gone}。" if gone else "") + self.KEEP
        return ctx

    def form_valid(self, form):
        error = self._blocked()
        if error:
            return render(self.request, self.template_name, {"object": self.object, "error": error})
        return super().form_valid(form)


# --- クラブ ---
class ClubList(LoginRequiredMixin, ListView):
    model = Club
    template_name = "horses/club_list.html"
    context_object_name = "clubs"


class ClubCreate(LoginRequiredMixin, CreateView):
    model = Club
    form_class = ClubForm
    template_name = "horses/club_form.html"
    extra_context = {"title": "クラブを登録"}

    def get_success_url(self):
        return reverse("home" if guide.is_on() else "club_list")      # 案内中は、次の手順が見えるホームに戻る


class ClubUpdate(LoginRequiredMixin, UpdateView):
    model = Club
    form_class = ClubForm
    template_name = "horses/club_form.html"
    success_url = reverse_lazy("club_list")
    extra_context = {"title": "クラブを編集"}


class ClubDelete(LoginRequiredMixin, DeleteView):
    model = Club
    template_name = "horses/confirm_delete.html"
    success_url = reverse_lazy("club_list")
    extra_context = {"warning": "クラブの定額費用と確認日の記録も一緒に削除されます。"}

    def _blocked(self):
        held = _counts_text([("馬", self.object.horses.count()), ("請求書", self.object.invoices.count()),
                              ("返金の記録", self.object.refunds.count())])
        return f"このクラブには {held} が登録されているため、削除できません。" if held else ""

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["error"] = self._blocked()
        return ctx

    def form_valid(self, form):
        error = self._blocked()
        if error:
            return render(self.request, self.template_name, {"object": self.object, "error": error})
        return super().form_valid(form)


# --- 近況 ---
FILTER_KEYS = ("horse", "kind", "date_from", "date_to", "q", "unchecked")


def _timeline(request):
    form = ReportFilterForm(request.GET or None)
    qs = Report.objects.select_related("horse", "horse__club").prefetch_related("photos")
    if form.is_valid():
        d = form.cleaned_data
        if d["horse"]:
            qs = qs.filter(horse=d["horse"])
        if d["kind"]:
            qs = qs.filter(kind=d["kind"])
        if d["date_from"]:
            qs = qs.filter(date__gte=d["date_from"])
        if d["date_to"]:
            qs = qs.filter(date__lte=d["date_to"])
        if d["unchecked"]:
            qs = qs.filter(checked=False)
        for word in d["q"].split():
            qs = qs.filter(Q(body__icontains=word) | Q(note__icontains=word) | Q(location__icontains=word))
    page = Paginator(qs, 30).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "horses/report_timeline.html", {"form": form, "page": page, "querystring": params.urlencode()})


def _feed(request):
    """馬ごとに1枚のカード。最新の更新だけを閉じた状態で見せ、開くと新しい近況を2〜3件出す。"""
    today = timezone.localdate()
    sort = request.GET.get("sort", "new")
    # 並びは近況の日付(登録した日ではない)。同じ日付なら、その日の近況を後から登録した馬を先に
    latest = Report.objects.filter(horse=OuterRef("pk")).order_by("-date", "-id")
    horses = (Horse.objects.filter(is_active=True).select_related("club")
              .annotate(last=Subquery(latest.values("date")[:1]), last_id=Subquery(latest.values("id")[:1]))
              .filter(last__isnull=False))
    order = {"old": ["last", "last_id"], "club": ["club__name", "-last", "-last_id"]}.get(sort, ["-last", "-last_id"])
    horses = horses.order_by(*order, "name")
    page = Paginator(horses, 10).get_page(request.GET.get("page"))
    by_horse = {}
    reports = Report.objects.filter(horse__in=list(page)).prefetch_related("photos").order_by("-date", "-id")
    for r in reports:
        by_horse.setdefault(r.horse_id, [])
        if len(by_horse[r.horse_id]) < 3:
            by_horse[r.horse_id].append(r)
    cards = []
    for h in page:
        rec = h.record()
        cards.append({"horse": h, "sex_age": h.sex_age(today), "latest": by_horse[h.id][0], "reports": by_horse[h.id],
                      "summary": " / ".join(x for x in (h.sex, f"{h.age(today)}歳" if h.age(today) is not None else "", h.race_class) if x),
                      "record": rec})
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "horses/report_feed.html", {"cards": cards, "page": page, "sort": sort, "querystring": params.urlencode()})


@login_required
def report_list(request):
    if request.GET.get("view") == "timeline" or any(request.GET.get(k) for k in FILTER_KEYS):
        return _timeline(request)
    return _feed(request)


class ReportCreate(LoginRequiredMixin, CreateView):
    model = Report
    form_class = ReportForm
    template_name = "horses/report_form.html"

    def get_initial(self):
        initial = {"checked": True}
        horse = Horse.objects.filter(pk=_pk(self.request.GET.get("horse"))).first()
        if horse:
            initial.update({"horse": horse.pk, "location": horse.location})
        if self.request.GET.get("continue"):
            # 「保存して続けて登録」: 同じ馬・同じ種類・確認済みのまま。日付と本文は空にする(過去の分をまとめて入れる時に使う)
            initial["date"] = ""
            if self.request.GET.get("kind") in REPORT_KINDS:
                initial["kind"] = self.request.GET["kind"]
            # 在厩場所は、馬の今の在厩地ではなく、直前に保存した近況のものを引き継ぐ(同じ時期の近況を続けて入れるため)
            prev = Report.objects.filter(pk=_pk(self.request.GET.get("prev")), horse=horse).first() if horse else None
            if prev:
                initial["location"] = prev.location
        return initial

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["title"] = "近況を登録"
        ctx["can_continue"] = True
        horse_id = self.request.GET.get("horse") or self.request.POST.get("horse")
        ctx["horse"] = Horse.objects.filter(pk=_pk(horse_id)).first() if _pk(horse_id) else None
        return ctx

    def get_success_url(self):
        if "save_continue" in self.request.POST:
            r = self.object
            messages.success(self.request, f"{r.horse.name}の{r.date:%Y/%m/%d}の{r.kind}を保存しました。続けて登録できます。")
            return reverse("report_create") + "?" + urlencode({"horse": r.horse_id, "kind": r.kind, "prev": r.pk, "continue": 1})
        return reverse("horse_detail", args=[self.object.horse_id])


@login_required
def report_batch(request):
    """1つのクラブの近況をまとめて登録する(horses/batch.py)"""
    clubs = batch.clubs_with_horses()
    club = Club.objects.filter(pk=_pk(request.GET.get("club"))).first() or batch.default_club(clubs, timezone.localdate())
    if request.method != "POST":
        return render(request, "horses/report_batch.html", {"clubs": clubs, "club": club, "batch": batch.Batch(club)})
    page = batch.Batch(club, request.POST, request.FILES)
    if not page.is_valid(confirmed=request.POST.get("confirm") == "1"):
        return render(request, "horses/report_batch.html", {"clubs": clubs, "club": club, "batch": page, "had_files": bool(request.FILES)})
    saved, same, failed = page.save()
    done = "、".join(t for t, n in ((f"近況を{saved}頭分登録", saved), (f"{same}頭を「更新なし」に", same)) if n)
    messages.success(request, f"{club.name}: {done}しました。")
    if failed:
        messages.error(request, f"{'、'.join(failed)}の写真を取り込めませんでした。近況は登録してあるので、「写真を追加」から入れてください。")
    return redirect("home")


class ReportUpdate(LoginRequiredMixin, UpdateView):
    model = Report
    form_class = ReportForm
    template_name = "horses/report_form.html"
    extra_context = {"title": "近況を編集"}

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["horse"] = self.object.horse
        return ctx

    def get_success_url(self):
        return reverse("report_list") + f"?horse={self.object.horse_id}"


class ReportDelete(LoginRequiredMixin, DeleteView):
    model = Report
    template_name = "horses/confirm_delete.html"
    success_url = reverse_lazy("report_list")


@login_required
@require_POST
def report_toggle(request, pk):
    report = get_object_or_404(Report, pk=pk)
    report.checked = not report.checked
    report.save()
    return _back(request, "report_list")


# --- 写真 ---
@login_required
def photo_file(request, pk, size):
    """元の画像(長辺3200pxのJPEG)"""
    if size != "full":
        raise Http404
    return photo_utils.original_response(get_object_or_404(Photo, pk=pk))


@login_required
def photo_variant(request, pk, size):
    """表示用のWebP(small / large)。まだ作っていなければ、元の画像で代わりに返す"""
    if size not in photo_utils.VARIANTS:
        raise Http404
    return photo_utils.variant_response(get_object_or_404(Photo, pk=pk), size)


@login_required
def photo_add(request):
    initial = {}
    if request.GET.get("horse"):
        initial["horse"] = request.GET["horse"]
    form = PhotoAddForm(request.POST or None, request.FILES or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        horse = form.cleaned_data["horse"]
        n = len(form.save_photos(horse))
        messages.success(request, f"写真を{n}枚登録しました。")
        return redirect(reverse("horse_detail", args=[horse.pk]) + "?tab=photos")
    return render(request, "horses/photo_form.html", {"form": form, "title": "写真を追加"})


@login_required
def photo_edit(request, pk):
    photo = get_object_or_404(Photo.objects.select_related("horse", "report"), pk=pk)
    form = PhotoEditForm(request.POST or None, instance=photo)
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect(reverse("horse_detail", args=[photo.horse_id]) + "?tab=photos")
    return render(request, "horses/photo_detail.html", {"form": form, "photo": photo})


@login_required
@require_POST
def photo_delete(request, pk):
    photo = get_object_or_404(Photo, pk=pk)
    horse_id = photo.horse_id
    photo.delete()
    return redirect(reverse("horse_detail", args=[horse_id]) + "?tab=photos")


# --- 出走予定・結果 ---
class RaceCreate(LoginRequiredMixin, CreateView):
    model = Race
    form_class = RaceForm
    template_name = "horses/race_form.html"
    extra_context = {"title": "出走予定・結果を登録"}

    def get_initial(self):
        initial = {"date": timezone.localdate()}
        if self.request.GET.get("horse"):
            initial["horse"] = self.request.GET["horse"]
        # 開催中止などのレースを、別日の予定として登録し直す時の入力の写し(元のレースは消さない)
        source = Race.objects.filter(pk=_pk(self.request.GET.get("copy"))).first()
        if source:
            initial.update({"horse": source.horse_id, "kind": Race.PLAN, "circuit": source.circuit,
                            "race_name": source.race_name, "venue": source.venue})
        # 近況から拾った候補を、予定として登録する
        cand = self._candidate()
        if cand:
            from .raceplans import circuit_of
            initial.update({"horse": cand.horse_id, "kind": Race.PLAN, "circuit": circuit_of(cand.venue), "date": cand.date,
                            "race_name": cand.race_name, "venue": cand.venue, "surface": cand.surface, "distance": cand.distance,
                            "jockey": cand.jockey, "carried_weight": cand.carried_weight, "field_size": cand.field_size,
                            "memo": "抽選・除外の可能性あり(近況から)" if cand.lottery else ""})
        # 予定から結果を入れる(日付が過ぎた予定の「結果を入れる」)
        plan = self._plan()
        if plan:
            initial.update({"horse": plan.horse_id, "kind": Race.RESULT, "circuit": plan.circuit, "date": plan.date,
                            "race_name": plan.race_name, "venue": plan.venue, "surface": plan.surface, "distance": plan.distance,
                            "jockey": plan.jockey, "carried_weight": plan.carried_weight, "field_size": plan.field_size})
        return initial

    def _candidate(self):
        key = self.request.GET.get("candidate") or self.request.POST.get("candidate")
        return RaceCandidate.objects.filter(pk=key, kind=RaceCandidate.PLAN).first() if key and key.isdigit() else None

    def _plan(self):
        key = self.request.GET.get("from_plan") or self.request.POST.get("from_plan")
        return Race.objects.filter(pk=key, kind=Race.PLAN).first() if key and key.isdigit() else None

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["candidate"], ctx["from_plan"] = self._candidate(), self._plan()
        return ctx

    def form_valid(self, form):
        cand, plan = self._candidate(), self._plan()
        race = form.instance
        if race.kind == Race.PLAN and not race.planned_on:      # 予定が分かった日: 近況から拾った時は近況の日付、手で入れた時は今日
            race.planned_on = min(cand.report.date if cand else timezone.localdate(), race.date)
        response = super().form_valid(form)
        if cand:
            cand.status, cand.race = RaceCandidate.DONE, self.object
            cand.save(update_fields=["status", "race"])
        if plan and self.object.kind == Race.RESULT and plan.plan_status == "予定":
            plan.plan_status = "出走"           # 予定と違う日に走った時も(同じ日なら Race.save でも変わる)
            plan.save(update_fields=["plan_status"])
        return response

    def get_success_url(self):
        return reverse("horse_detail", args=[self.object.horse_id]) + "?tab=races"


class RaceUpdate(LoginRequiredMixin, UpdateView):
    model = Race
    form_class = RaceForm
    template_name = "horses/race_form.html"
    extra_context = {"title": "出走予定・結果を編集"}

    def get_success_url(self):
        return reverse("horse_detail", args=[self.object.horse_id]) + "?tab=races"


@login_required
@require_POST
def race_delete(request, pk):
    race = get_object_or_404(Race, pk=pk)
    horse_id = race.horse_id
    race.delete()
    return redirect(reverse("horse_detail", args=[horse_id]) + "?tab=races")


@login_required
@require_POST
def race_confirm(request, pk):
    """「歩み」の「出走確定にする」。日付は今日(違う時はレースの編集で直す)"""
    race = get_object_or_404(Race, pk=pk, kind=Race.PLAN)
    if not race.confirmed_on:
        race.confirmed_on = min(timezone.localdate(), race.date)
        race.save(update_fields=["confirmed_on"])
    return _back(request)


# --- 歩み(horses/timeline.py)に手で足す ---
def _timeline_url(horse_id):
    return reverse("horse_detail", args=[horse_id]) + "?tab=timeline"


class TimelineCreate(LoginRequiredMixin, CreateView):
    model = TimelineEntry
    form_class = TimelineEntryForm
    template_name = "horses/form.html"

    def dispatch(self, request, *args, **kwargs):
        self.horse = Horse.objects.filter(pk=kwargs["pk"]).first()
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self):
        return {"date": timezone.localdate()}

    def get_context_data(self, **kwargs):
        if not self.horse:
            raise Http404
        return super().get_context_data(title=f"{self.horse.name}の歩みに足す", **kwargs)

    def form_valid(self, form):
        if not self.horse:
            raise Http404
        form.instance.horse = self.horse
        return super().form_valid(form)

    def get_success_url(self):
        return _timeline_url(self.object.horse_id)


class TimelineUpdate(LoginRequiredMixin, UpdateView):
    model = TimelineEntry
    form_class = TimelineEntryForm
    template_name = "horses/form.html"
    extra_context = {"title": "歩みを編集"}

    def get_success_url(self):
        return _timeline_url(self.object.horse_id)


@login_required
@require_POST
def timeline_delete(request, pk):
    entry = get_object_or_404(TimelineEntry, pk=pk)
    entry.delete()
    return redirect(_timeline_url(entry.horse_id))


# --- ステータスの移り変わり ---
def _trend_url(horse_id):
    return reverse("horse_detail", args=[horse_id]) + "?tab=trend"


@login_required
@require_POST
def status_change_add(request, pk):
    horse = get_object_or_404(Horse, pk=pk)
    form = StatusChangeForm(request.POST, horse=horse)
    if form.is_valid():
        change = form.save(commit=False)
        change.horse = horse
        change.save()
    else:
        messages.error(request, "移り変わりを足せませんでした: " + " ".join(e for errs in form.errors.values() for e in errs))
    return redirect(_trend_url(pk))


class StatusChangeUpdate(LoginRequiredMixin, UpdateView):
    model = HorseStatusChange
    form_class = StatusChangeForm
    template_name = "horses/form.html"
    extra_context = {"title": "ステータスの移り変わりを編集"}

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "horse": self.object.horse}

    def get_success_url(self):
        return _trend_url(self.object.horse_id)


@login_required
@require_POST
def status_change_delete(request, pk):
    change = get_object_or_404(HorseStatusChange, pk=pk)
    change.delete()
    return redirect(_trend_url(change.horse_id))


# --- 馬体重の比べ ---
COMPARE_GROUPS = {"all": "すべて", "active": "現役", "retired": "現役でない"}


@login_required
def weight_compare(request):
    """自分の馬の馬体重を、月齢を横軸に重ねる。色は馬ごとに固定(絞り込んでも変わらない)"""
    group = request.GET.get("group") if request.GET.get("group") in COMPARE_GROUPS else "all"
    club = request.GET.get("club", "")
    horses = Horse.objects.select_related("club").order_by("club__name", "name")
    if group == "active":
        horses = horses.filter(active_q())
    elif group == "retired":
        horses = horses.exclude(active_q())
    if club.isdigit():
        horses = horses.filter(club_id=club)
    slots = {pk: i for i, pk in enumerate(Horse.objects.order_by("pk").values_list("pk", flat=True))}
    series, rows, assumed, excluded = [], [], False, 0
    for h in horses:
        weights = with_weight_growth(h.weights.select_related("report", "race"))
        usable = [w for w in weights if not w.flags]
        excluded += len(weights) - len(usable)
        has_age = h.birth_for_months() is not None
        rows.append({"horse": h, "count": len(usable), "has_age": has_age, "latest": usable[-1] if usable else None,
                     "months": h.months_old(usable[-1].date) if usable and has_age else None})
        if not usable or not has_age:
            continue
        assumed = assumed or h.age_is_assumed
        series.append({"name": h.name, "slot": slots[h.pk], "points": _chart_points(h, usable),
                       "smooth": [{"t": _ms(w.date), "age": h.months_old(w.date), "kg": w.smooth} for w in usable if w.smooth is not None]})
    return render(request, "horses/weight_compare.html", {
        "series": series, "rows": rows, "groups": COMPARE_GROUPS, "group": group, "clubs": Club.objects.all(), "club": club,
        "assumed": assumed, "excluded": excluded})


# --- AI用のページ ---
def _ai_markdown(request, pk):
    horse = get_object_or_404(Horse.objects.select_related("club"), pk=pk)
    key, since, error = ai_export.parse_range(request.GET)
    memo = request.GET.get("memo") == "1"
    return horse, key, since, memo, error, ai_export.build_markdown(horse, key, since, memo)


@login_required
def horse_ai(request, pk):
    horse, key, since, memo, error, markdown = _ai_markdown(request, pk)
    query = urlencode({"range": key, **({"since": since.isoformat()} if since else {}), **({"memo": 1} if memo else {})})
    return render(request, "horses/horse_ai.html", {"object": horse, "markdown": markdown, "ranges": ai_export.RANGES, "range": key,
                                                    "since": since, "memo": memo, "range_error": error, "query": query})


@login_required
def horse_ai_md(request, pk):
    horse, _, _, _, _, markdown = _ai_markdown(request, pk)
    response = HttpResponse(markdown, content_type="text/markdown; charset=utf-8")
    response["Content-Disposition"] = content_disposition_header(True, f"{horse.name}.md")
    return response


# --- 馬体重・CSV ---
@login_required
@require_POST
def weight_add(request, pk):
    horse = get_object_or_404(Horse, pk=pk)
    form = HorseWeightForm(request.POST)
    if form.is_valid():
        record = form.save(commit=False)
        record.horse, record.source = horse, HorseWeight.MANUAL
        record.save()
    else:
        messages.error(request, "馬体重を登録できませんでした: " + " ".join(e for errs in form.errors.values() for e in errs))
    return redirect(reverse("horse_detail", args=[pk]) + "?tab=trend")


@login_required
@require_POST
def weight_delete(request, pk):
    """手入力の記録だけ消せる(近況・レースの記録は、元を直す)"""
    record = get_object_or_404(HorseWeight, pk=pk, source=HorseWeight.MANUAL)
    record.delete()
    return redirect(reverse("horse_detail", args=[record.horse_id]) + "?tab=trend")


@login_required
@require_POST
def invoice_mail_done(request, pk):
    """請求書のお知らせを「対応済み」にして、確認が必要なものから外す(同じクラブ・同じ月のお知らせをまとめて)"""
    mail = get_object_or_404(ClubMail.objects.exclude(invoice_month=""), pk=pk)
    ClubMail.objects.filter(club=mail.club, invoice_month=mail.invoice_month, resolved_at__isnull=True).update(resolved_at=timezone.now())
    messages.success(request, "対応済みにしました。")
    return _back(request, "attention_list")


@login_required
@require_POST
def race_candidate_ignore(request, pk):
    """近況から拾った出走予定の候補を「無視」にする(確認が必要なものから外す)"""
    cand = get_object_or_404(RaceCandidate, pk=pk)
    cand.status = RaceCandidate.IGNORED
    cand.save(update_fields=["status"])
    return _back(request, "attention_list")


@login_required
@require_POST
def race_candidate_status(request, pk):
    """「予定が変わったかもしれない」候補から、その予定を回避・除外にする"""
    cand = get_object_or_404(RaceCandidate, pk=pk, kind=RaceCandidate.CHANGE)
    status = request.POST.get("status")
    if cand.race and status in ("回避", "除外"):
        cand.race.plan_status = status
        cand.race.save(update_fields=["plan_status"])
        messages.success(request, f"{cand.horse.name}の{cand.race.date:%Y/%m/%d}の予定を「{status}」にしました。")
    cand.status = RaceCandidate.DONE
    cand.save(update_fields=["status"])
    return _back(request, "attention_list")


# --- 移動の候補 ---
class MoveCandidateUpdate(LoginRequiredMixin, UpdateView):
    """日付・種別・行き先を直して、歩みに反映する(反映したあとに直す時も同じ画面)"""
    queryset = MoveCandidate.objects.filter(planned=False).select_related("horse", "report")
    form_class = MoveCandidateForm
    template_name = "horses/form.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(title=f"{self.object.horse.name}の移動を歩みに反映", quote=self.object.sentence, **kwargs)

    def form_valid(self, form):
        moves.apply(form.instance, form.cleaned_data["new_status"], form.cleaned_data["update_location"])
        return redirect(_timeline_url(form.instance.horse_id))


@login_required
@require_POST
def move_apply(request, pk):
    """候補をそのまま歩みに反映する。horse=1 の時だけ、馬のステータスと在厩地も変える"""
    cand = get_object_or_404(MoveCandidate, pk=pk, planned=False)
    change = moves.suggestion(cand.horse, cand.kind, cand.place, cand.date, cand.report) if request.POST.get("horse") else {}
    moves.apply(cand, change.get("status", ""), bool(change.get("location")))
    messages.success(request, f"{cand.horse.name}の歩みに反映しました。")
    return _back(request, "attention_list")


@login_required
@require_POST
def move_ignore(request, pk):
    """候補を無視する(反映したものは、歩みから外す)"""
    MoveCandidate.objects.filter(pk=get_object_or_404(MoveCandidate, pk=pk).pk).update(status=MoveCandidate.IGNORED)
    return _back(request, "attention_list")


# --- 調教時計 ---
@login_required
@require_POST
def training_add(request, pk):
    horse = get_object_or_404(Horse, pk=pk)
    form = TrainingTimeForm(request.POST)
    if form.is_valid():
        record = form.save(commit=False)
        record.horse, record.source = horse, TrainingTime.MANUAL
        record.save()
    else:
        messages.error(request, "調教時計を足せませんでした: " + " ".join(e for errs in form.errors.values() for e in errs))
    return redirect(_trend_url(pk) + "#training")


class TrainingUpdate(LoginRequiredMixin, UpdateView):
    model = TrainingTime
    form_class = TrainingTimeForm
    template_name = "horses/form.html"
    extra_context = {"title": "調教時計を編集"}

    def get_success_url(self):
        return _trend_url(self.object.horse_id) + "#training"


@login_required
@require_POST
def training_delete(request, pk):
    record = get_object_or_404(TrainingTime, pk=pk)
    record.delete()
    return redirect(_trend_url(record.horse_id) + "#training")


@login_required
@require_POST
def training_confirm(request, pk):
    """⚠ の印を消す(この時計は確認済みとして覚える)"""
    record = get_object_or_404(TrainingTime, pk=pk, source=TrainingTime.REPORT)
    record.checked_splits = record.splits
    record.save(update_fields=["checked_splits"])
    return _back(request, _trend_url(record.horse_id) + "#training")


@login_required
@require_POST
def training_workout(request, pk):
    """区分(追い切り/乗り込み)を切り替える。近況から入った時計も、手で決めた区分は読み直しで上書きしない(workout_manual)"""
    record = get_object_or_404(TrainingTime, pk=pk)
    record.workout = not record.workout
    record.workout_manual = True
    record.save(update_fields=["workout", "workout_manual"])
    messages.success(request, f"{record.date:%Y/%m/%d} の時計を「{'追い切り' if record.workout else '乗り込み'}」にしました。")
    return _back(request, _trend_url(record.horse_id) + "#training")


@login_required
@require_POST
def weight_confirm(request, pk):
    """怪しい値の印を消す(この値は確認済みとして覚える)"""
    record = get_object_or_404(HorseWeight, pk=pk, source=HorseWeight.REPORT)
    record.checked_kg = record.kg
    record.save(update_fields=["checked_kg"])
    return _back(request, reverse("horse_detail", args=[record.horse_id]) + "?tab=trend")   # ホームから押した時はホームへ


@login_required
@require_POST
def report_weight_guess(request):
    """近況の本文から馬体重を拾う(登録画面の馬体重の欄の初期値)"""
    body = request.POST.get("body", "")
    out = {"kg": guess_weight(body), "candidates": find_weights(body)}
    horse = Horse.objects.filter(pk=_pk(request.POST.get("horse"))).first()        # まとめて登録の時だけ付く
    if horse:
        out["notes"] = batch.notes(horse, body, request.POST.get("location", ""), list(Horse.objects.all()))
    return JsonResponse(out)


@login_required
def horse_export(request, name):
    fn = csvio.EXPORTS.get(name)
    if not fn:
        raise Http404
    horse = get_object_or_404(Horse, pk=request.GET["horse"]) if request.GET.get("horse", "").isdigit() else None
    return fn(horse)


# --- 予定(カウントダウン) ---
@login_required
def event_list(request):
    """予定・お知らせ。終わったお知らせは、完了にしなくても「終わったもの」に移る"""
    today = timezone.localdate()
    group = request.GET.get("group") if request.GET.get("group") in EVENT_GROUPS else "all"
    events = Event.objects.select_related("horse", "club", "report", "mail")
    if group != "all":
        events = events.filter(kind__in=NOTICE_KINDS) if group == "notice" else events.exclude(kind__in=NOTICE_KINDS)
    over = over_q(today)
    return render(request, "horses/event_list.html", {
        "upcoming": event_rows(events.exclude(over).order_by("-pinned", "date", "id"), today), "past": events.filter(over).order_by("-date")[:100],
        "group": group, "groups": EVENT_GROUPS})


EVENT_GROUPS = {"all": "すべて", "plan": "予定", "notice": "お知らせ"}


class EventCreate(LoginRequiredMixin, CreateView):
    model = Event
    form_class = EventForm
    template_name = "horses/event_form.html"

    def _source(self):
        """元の近況(近況の「見込みを足す」から。?report=)"""
        return Report.objects.select_related("horse").filter(pk=_pk(self.request.GET.get("report"))).first()

    def _move(self):
        """元の移動の予定(「確認が必要なもの」から。?report=&move=)"""
        return MoveCandidate.objects.filter(pk=_pk(self.request.GET.get("move")), report=self._source(), planned=True).first()

    def _mail(self):
        """元のメール(「クラブから届いたメール」の「お知らせにする」から。?mail=)"""
        return ClubMail.objects.select_related("club").filter(pk=_pk(self.request.GET.get("mail"))).first()

    def get(self, request, *args, **kwargs):
        mail = self._mail()
        made = mail and mail.events.first()
        return redirect("event_update", made.pk) if made else super().get(request, *args, **kwargs)      # 1通から2件作らない

    def get_initial(self):
        source, move = self._source(), self._move()
        if move:
            return {"kind": "復帰" if move.kind in moves.HOME_KINDS else "", "horse": move.horse_id, "date": move.date,
                    "title": f"{move.place + 'へ' if move.place else ''}{move.kind}"}
        if source:
            return {"kind": "", "horse": source.horse_id}
        mail = self._mail()
        if mail:
            from . import mailwatch
            return {"kind": NOTICE_KINDS[0], "club": mail.club_id, "title": mail.subject[:100], "memo": mailwatch.body_text(mail),
                    "date": timezone.localtime(mail.received_at).date()}
        if self.request.GET.get("kind") in NOTICE_KINDS:
            return {"kind": self.request.GET["kind"], "date": timezone.localdate()}
        return {"horse": self.request.GET.get("horse")} if self.request.GET.get("horse") else {}

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "source": self._source()}

    def get_context_data(self, **kwargs):
        source, mail = self._source(), self._mail()
        title = "見込みを足す" if source else "お知らせを登録" if mail or self.request.GET.get("kind") in NOTICE_KINDS else "予定を登録"
        return super().get_context_data(source=source, mail=mail, title=title, **kwargs)

    def form_valid(self, form):
        source = form.source
        if source and source.horse_id == form.instance.horse_id:      # 馬を選び直した時は、近況と結び付けない
            form.instance.report = source
        mail, move = self._mail(), self._move()
        if move:
            MoveCandidate.objects.filter(pk=move.pk).update(status=MoveCandidate.DONE)
        if mail and not mail.events.exists():
            form.instance.mail = mail
        return super().form_valid(form)

    def get_success_url(self):
        if self.object.report_id:
            return reverse("horse_detail", args=[self.object.horse_id])
        return reverse("event_list")


class EventUpdate(LoginRequiredMixin, UpdateView):
    model = Event
    form_class = EventForm
    template_name = "horses/event_form.html"
    success_url = reverse_lazy("event_list")
    extra_context = {"title": "予定を編集"}

    def get_context_data(self, **kwargs):
        return super().get_context_data(source=self.object.report, mail=self.object.mail, **kwargs)


class EventDelete(LoginRequiredMixin, DeleteView):
    model = Event
    template_name = "horses/confirm_delete.html"
    success_url = reverse_lazy("event_list")


@login_required
@require_POST
def event_done(request, pk):
    event = get_object_or_404(Event, pk=pk)
    # 「確認が必要なもの」からは done=1 を送る(2回押しても未完了に戻らないように)。予定の一覧では切り替え
    event.done = True if request.POST.get("done") == "1" else not event.done
    event.save(update_fields=["done"])
    return _back(request, "event_list")


# --- Web Push ---
@login_required
@require_POST
def push_subscribe(request):
    try:
        data = json.loads(request.body)
        endpoint, keys = data["endpoint"], data["keys"]
        p256dh, auth = keys["p256dh"], keys["auth"]
    except (ValueError, KeyError, TypeError):
        return HttpResponseBadRequest("invalid subscription")
    PushSubscription.objects.update_or_create(
        endpoint=endpoint,
        defaults={"p256dh": p256dh, "auth": auth, "user_agent": request.META.get("HTTP_USER_AGENT", "")[:300]},
    )
    return JsonResponse({"ok": True})


@login_required
@require_POST
def push_unsubscribe(request):
    try:
        endpoint = json.loads(request.body)["endpoint"]
    except (ValueError, KeyError, TypeError):
        return HttpResponseBadRequest("invalid")
    PushSubscription.objects.filter(endpoint=endpoint).delete()
    return JsonResponse({"ok": True})


@login_required
@require_POST
def push_test(request):
    try:
        n = push.send_push("テスト通知", "ChevalCarnetからのテスト通知です。", "/")
        messages.success(request, f"{n}台の端末にテスト通知を送りました。")
    except Exception:
        logger.exception("push test failed")
        messages.error(request, "送信に失敗しました。端末の通知の許可と、サーバーのログを確かめてください。")
    return redirect("settings")


# --- 設定 ---
@login_required
def settings_view(request):
    initial = {"stale_days": get_setting("stale_days"), "notify_time": get_setting("notify_time"),
               "event_notify_days": get_setting("event_notify_days")}
    form = SettingsForm(request.POST or None, initial=initial)
    sent = None
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        if d["clear_webhook"]:
            set_setting("discord_webhook_url", "")
        elif d["discord_webhook_url"]:
            set_setting("discord_webhook_url", d["discord_webhook_url"])
        set_setting("stale_days", str(d["stale_days"]))
        set_setting("notify_time", d["notify_time"].strftime("%H:%M"))
        set_setting("event_notify_days", d["event_notify_days"])
        if "test" in request.POST:
            url = get_setting("discord_webhook_url")
            try:
                if not url:
                    raise ValueError("Webhook URLが未設定です")
                discord.post_discord(url, "ChevalCarnet: テスト通知です")
                sent = "テスト通知を送りました。"
            except ValueError as e:
                sent = f"送信に失敗しました: {e}"
            except Exception as e:
                # 例外の文に Webhook の URL が入ることがあるので、画面には種類だけ出す
                logger.warning("discord test failed: %s", type(e).__name__)
                code = getattr(e, "code", None)
                sent = f"送信に失敗しました(HTTP {code})。Webhook URL を確かめてください。" if code else \
                    "送信に失敗しました(Discord に接続できません)。サーバーのネットワークを確かめてください。"
        else:
            return redirect("settings")
    return render(request, "horses/settings.html", {
        "form": form, "has_webhook": bool(get_setting("discord_webhook_url")), "sent": sent,
        "vapid_key": push.vapid_public_key(), "push_count": PushSubscription.objects.count(),
    })


@login_required
def mail_list(request):
    """クラブから届いたメール(差出人と件名の条件に合ったもの)の一覧"""
    from . import mailwatch
    page = Paginator(ClubMail.objects.select_related("club").prefetch_related("events"), 50).get_page(request.GET.get("page"))
    return render(request, "horses/mail_list.html", {"page": page, "configured": mailwatch.configured(),
                                                      "started": get_setting(mailwatch.STATE_STARTED)})
