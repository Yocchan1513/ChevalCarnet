"""ホームに出すもの(今日確認するクラブ・予定とお知らせ・出走)の組み立て。画面(horses/views.py)とアプリ用 API(mobile/)で共通。"""
from datetime import timedelta

from django.db.models import Q

from .models import CLOSED_LABELS, NOTICE_DAYS_BEFORE, NOTICE_KINDS, Club, ClubCheck, Event, Race

RECENT_RESULT_DAYS = 4      # Home に結果を出す日数(レースの日を含めて)
EVENTS_ON_HOME = 7          # ホームの「予定・お知らせ」に出す件数


def event_rows(events, today):
    return [{"event": e, "days": e.days_left(today), "on": e.is_on(today), "over": e.is_over(today)} for e in events]


def over_q(today):
    """終わった予定・お知らせ(完了にしたもの、終わりの日を過ぎたお知らせ)"""
    return Q(done=True) | Q(kind__in=NOTICE_KINDS, pinned=False) & (Q(end_date__lt=today) | Q(end_date=None, date__lt=today))


def home_data(today):
    yesterday = today - timedelta(days=1)
    clubs = list(Club.objects.all())
    done = set(ClubCheck.objects.filter(check_date__in=[today, yesterday]).values_list("club_id", "check_date"))
    # 休業・メンテの期間中のクラブ(確認日の欄に添える。確認日の通知は止めない)
    closed = {e.club_id: CLOSED_LABELS[e.kind] for e in Event.objects.filter(kind__in=CLOSED_LABELS, club__isnull=False, date__lte=today).filter(
        Q(end_date__gte=today) | Q(date=today)).exclude(done=True)}
    for c in clubs:
        c.closed_label = closed.get(c.pk, "")
    # 予定・お知らせ。お知らせは、始まりの14日前から終わりの日までと、ピン留めしたもの
    upcoming = Event.objects.filter(done=False).select_related("horse", "club").order_by("-pinned", "date", "id")
    shown = Q(pinned=True) | Q(date__lte=today + timedelta(days=NOTICE_DAYS_BEFORE), end_date__gte=today) | Q(
        date__range=(today, today + timedelta(days=NOTICE_DAYS_BEFORE)), end_date=None)
    # 出走予定(今日から来週の日曜まで。状態が「予定」のものだけ)と、終わったレースの結果(レースの日から4日間)
    week_end = today + timedelta(days=6 - today.weekday() + 7)
    return {
        "clubs": clubs, "yesterday": yesterday,
        "todays": [{"club": c, "done": (c.id, today) in done} for c in clubs if c.is_check_day(today)],
        "missed": [c for c in clubs if c.is_check_day(yesterday) and (c.id, yesterday) not in done],
        "events": event_rows(upcoming.filter(~Q(kind__in=NOTICE_KINDS) | shown)[:EVENTS_ON_HOME], today),
        "race_plans": Race.objects.filter(kind=Race.PLAN, plan_status="予定", date__gte=today, date__lte=week_end)
                                  .select_related("horse").order_by("date", "id"),
        "race_results": Race.objects.filter(kind=Race.RESULT, date__gte=today - timedelta(days=RECENT_RESULT_DAYS - 1), date__lte=today)
                                    .select_related("horse").order_by("-date", "id"),
    }
