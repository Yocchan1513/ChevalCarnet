import logging
from datetime import datetime, time, timedelta

from django.conf import settings
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from core.formats import format_month, format_yen
from finance.models import DebitNotice, Invoice

from . import demo
from .models import NOTICE_KINDS, RECRUIT, Club, ClubCheck, Event, Horse, NotificationLog, Race, active_q, get_setting
from .notify import Notice, deliver

logger = logging.getLogger(__name__)


def _app_url(path="/"):
    return f"{settings.APP_BASE_URL}{path}" if settings.APP_BASE_URL else path


def _horse_lines(club, now):
    horses = Horse.objects.filter(active_q(), club=club).order_by("last_checked_at", "name")[:20]
    out = []
    for h in horses:
        days = h.days_since_check(now.date())
        out.append((h, "未確認" if days is None else f"{days}日前"))
    return out


def build_message(club, kind, check_date, now):
    head = f"**{club.name}** の更新確認日です"
    if kind == "recheck":
        head = f"**{club.name}** の{check_date:%Y/%m/%d}分がまだ確認済みになっていません"
    lines = [head, "最終確認が古い順:"]
    for h, ago in _horse_lines(club, now):
        label = f"[{h.name}](<{h.report_url}>)" if h.report_url else h.name
        lines.append(f"・{label}({ago})")
    if club.login_url:
        lines.append(f"会員ページ: <{club.login_url}>")
    if settings.APP_BASE_URL:
        lines.append(f"近況をまとめて登録: <{_app_url(f'/reports/batch/?club={club.id}')}>")
        lines.append(f"確認したら: {settings.APP_BASE_URL}/")
    return "\n".join(lines)


def _club_notice(club, kind, check_date, now):
    title = f"{club.name}の更新確認日" if kind == "check" else f"{club.name}の{check_date:%Y/%m/%d}分が未確認"
    names = "、".join(f"{h.name}({ago})" for h, ago in _horse_lines(club, now)[:6])
    return Notice(key=f"{kind}:{club.id}:{check_date}", title=title, body=f"最終確認が古い順: {names}",
                  discord=build_message(club, kind, check_date, now), url=_app_url(f"/reports/batch/?club={club.id}"), club=club)


def _notify_club(club, check_date, kind, now, post, push):
    if ClubCheck.objects.filter(club=club, check_date=check_date).exists():
        return
    deliver(_club_notice(club, kind, check_date, now), now, post, push)


def send_reminders(now=None, post=None, push=None):
    """確認日の確認時刻に通知し、確認が押されていなければ翌日の同時刻に再通知する。"""
    now = now or timezone.localtime()
    today = now.date()
    for club in Club.objects.all():
        if now.time() < club.check_time:
            continue
        if club.is_check_day(today):
            _notify_club(club, today, "check", now, post, push)
        yesterday = today - timedelta(days=1)
        if club.is_check_day(yesterday):
            _notify_club(club, yesterday, "recheck", now, post, push)


def _notify_time():
    try:
        return datetime.strptime(get_setting("notify_time"), "%H:%M").time()
    except ValueError:
        return datetime.strptime("18:30", "%H:%M").time()


def _when(n):
    return "今日" if n == 0 else "明日" if n == 1 else f"{n}日後"


def send_event_reminders(now=None, post=None, push=None):
    """期限・予定を「7日前・前日・当日」などの段階で通知する(完了にしたものは通知しない)。時期だけの見込みは1回だけ。

    クラブのお知らせ(休業・メンテなど)は知らせない(メールが届いた時に1回知らせている)。募集だけは、終わりの日(締切)に向けて知らせる。"""
    now = now or timezone.localtime()
    if now.time() < _notify_time():
        return
    days_list = [int(x) for x in get_setting("event_notify_days").split(",") if x.strip().isdigit()]
    today = now.date()
    for event in Event.objects.filter(Q(date__gte=today) | Q(end_date__gte=today), done=False).exclude(
            kind__in=[k for k in NOTICE_KINDS if k != RECRUIT]).select_related("horse", "club"):
        day = event.last_day
        n = (day - today).days
        who = f"({event.horse.name})" if event.horse else (f"({event.club.name})" if event.club else "")
        if event.when_text:
            # 1日に決まっていない時期は「明日」「今日」と書かず、期間の終わりの日に1回だけ知らせる
            if n == 0:
                text = f"{event.when_label} {event.title}{who}"
                deliver(Notice(
                    key=f"event:{event.id}:period:{event.date}", title=f"見込みの時期の終わり: {event.title}{who}",
                    body=f"{text}。その後どうなったか、近況で確かめてください",
                    discord=f"**見込みの時期の終わりです** {text}\nその後どうなったか、近況で確かめてください", url=_app_url("/events/")),
                    now, post, push)
            continue
        if n not in days_list:
            continue
        text = f"{event.title}{who} {day:%Y/%m/%d}"
        deliver(Notice(
            key=f"event:{event.id}:{n}", title=f"{_when(n)}: {event.title}", body=f"{day:%Y/%m/%d} {event.title}{who}",
            discord=f"**{_when(n)}** {text}" + (f"\n{event.memo}" if event.memo else ""), url=_app_url("/events/")),
            now, post, push)


def send_debit_reminders(now=None, post=None, push=None):
    """引落日の前日に、引落額と、請求書が未確定かどうかを知らせる。"""
    now = now or timezone.localtime()
    if now.time() < _notify_time():
        return
    tomorrow = now.date() + timedelta(days=1)
    for inv in Invoice.objects.filter(debit_date=tomorrow, paid=False).select_related("club"):
        note = "" if inv.is_confirmed else "(請求書がまだ下書きです。届いた請求書で確認してください)"
        amount, month = format_yen(inv.net_total), format_month(inv.billing_month)
        deliver(Notice(
            key=f"debit:{inv.id}", title=f"明日引落: {inv.club.name} {amount}",
            body=f"{month}分 {amount}。口座の残高を確認してください。{note}",
            discord=f"**明日は引落日**です: {inv.club.name} {month}分 {amount}\n口座残高を確認してください。(土日祝は翌営業日になる場合があります){note}",
            url=_app_url(f"/money/invoices/{inv.id}/")), now, post, push)


# 一致してからこの時間までの知らせだけを送る(反映した時に、前に一致した知らせをまとめて送らないため)
DEBIT_MATCHED_WITHIN = timedelta(hours=24)


def send_debit_confirmations(now=None, post=None, push=None):
    """口座振替の知らせが請求書と一致して「引落を確認した」にした時に知らせる。クラブと対象月だけで、金額は書かない。
    api コンテナは Discord の設定を持たないので、定期処理(毎分)がここで送る。同じ知らせには1回だけ(key)"""
    now = now or timezone.localtime()
    notices = (DebitNotice.objects.filter(matched_at__gte=now - DEBIT_MATCHED_WITHIN, invoice__isnull=False, club__isnull=False)
               .select_related("club", "invoice"))
    for n in notices:
        month = format_month(n.invoice.billing_month)
        deliver(Notice(
            key=f"debit-matched:{n.id}", title=f"引落を確認しました: {n.club.name} {month}分",
            body=f"{n.club.name} {month}分の請求書。口座振替の知らせと一致したので、引落を確認済みにしました。",
            discord=f"**引落を確認しました**: {n.club.name} {month}分の請求書\n口座振替の知らせと一致したので、引落を確認済みにしました。",
            url=_app_url(f"/money/invoices/{n.invoice_id}/"), club=n.club), now, post, push)


# 当日の朝の知らせを送る時間帯。止まっていた定期処理が午後に動き始めた時、レースの後に「今日の出走」を送らない
RACE_MORNING, RACE_MORNING_UNTIL = time(8, 0), time(12, 0)
# 「結果を入れる」の知らせは、通知の時刻を早くしていても、この時刻より前には送らない
RACE_RESULT_FROM = time(17, 0)


def _race_line(race):
    jockey = race.jockey if not race.jockey or race.jockey.endswith("騎手") else f"{race.jockey}騎手"
    return " ".join(p for p in (race.horse.name, race.venue, race.race_name, race.course_display, jockey) if p)


def _race_batches(prefix, races):
    """[(key, レースの一覧)]。同じ日の分は1通にまとめる。

    key にレースの ID を並べ、前に送った組はそのまま(失敗した送り先だけ送り直せるように)、後から足した予定だけを新しい組にする。
    1頭を回避にしても、残りの馬の分をもう一度送ることはない。"""
    left = {r.pk: r for r in races}
    batches = []
    for key in NotificationLog.objects.filter(key__startswith=prefix).order_by("key").values_list("key", flat=True).distinct():
        batch = [left.pop(pk) for pk in map(int, key[len(prefix):].split(",")) if pk in left]
        if batch:
            batches.append((key, batch))
    if left:
        batches.append((prefix + ",".join(str(pk) for pk in left), list(left.values())))
    return batches


def _send_races(stage, day, heading, link, now, post, push):
    """day に出走する予定(状態が「予定」で、結果がまだのもの)を知らせる。link(race) は1頭ごとの行き先"""
    done = Race.objects.filter(kind=Race.RESULT, date=day).values("horse_id")
    races = (Race.objects.filter(kind=Race.PLAN, plan_status="予定", date=day).exclude(horse_id__in=done)
             .select_related("horse").order_by("id"))
    day_text = f"{day:%Y/%m/%d} ({'月火水木金土日'[day.weekday()]})"
    for key, batch in _race_batches(f"race:{stage}:{day}:", races):
        lines = [f"・[{_race_line(r)}](<{_app_url(link(r))}>)" if settings.APP_BASE_URL else f"・{_race_line(r)}" for r in batch]
        deliver(Notice(
            key=key, title=f"{heading}: {'、'.join(r.horse.name for r in batch)}",
            body="\n".join([day_text] + [_race_line(r) for r in batch]),
            discord="\n".join([f"**{heading}** {day_text}"] + lines),
            url=_app_url(link(batch[0]) if len(batch) == 1 else "/")), now, post, push)


def send_race_reminders(now=None, post=None, push=None):
    """出走を、前日の通知時刻・当日の朝に知らせ、当日の通知時刻に結果の入力を促す。"""
    now = now or timezone.localtime()
    today, clock = now.date(), now.time()

    def races_tab(race):
        return reverse("horse_detail", args=[race.horse_id]) + "?tab=races"

    def result_form(race):
        return reverse("race_create") + f"?from_plan={race.pk}"

    if clock >= _notify_time():
        _send_races("eve", today + timedelta(days=1), "明日の出走", races_tab, now, post, push)
    if RACE_MORNING <= clock < RACE_MORNING_UNTIL:
        _send_races("morning", today, "今日の出走", races_tab, now, post, push)
    if clock >= max(_notify_time(), RACE_RESULT_FROM):
        _send_races("result", today, "結果が出たら入れてください", result_form, now, post, push)


def send_all(now=None, post=None, push=None):
    if demo.is_on():            # お試し中は、架空の馬の知らせを送らない(自分で足した分も、終えるまで送らない)
        return
    now = now or timezone.localtime()
    for fn in (send_reminders, send_event_reminders, send_race_reminders, send_debit_reminders, send_debit_confirmations):
        try:
            fn(now, post, push)
        except Exception:
            logger.exception("%s failed", fn.__name__)
