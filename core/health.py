"""定期処理が動いているかを知らせる。毎朝の「動いています」と、バックアップ・メールの確認が遅れている時の知らせ。

定期処理そのものが止まると、ここからは何も送れない。その時は、毎朝の知らせが届かなくなることで気づく。
状態は AppSetting に残す(スキーマを増やさない)。
"""
import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone

from horses.models import get_setting, set_setting
from horses.notify import Notice, deliver

logger = logging.getLogger(__name__)

BACKUP_AT, BACKUP_OK_AT, BACKUP_RESULT = "health_backup_at", "health_backup_ok_at", "health_backup_result"
OFFSITE_RESULT = "health_offsite_result"
MAIL_OK_AT, MAIL_ERROR_AT = "health_mail_ok_at", "health_mail_error_at"
BACKUP_SINCE, MAIL_SINCE = "health_backup_since", "health_mail_since"
TICK_AT = "health_tick_at"              # 定期処理が最後に動いた時刻(外の死活監視の /healthz/scheduler が見る)
SCHEDULER_STALE_MINUTES = 10
OK, FAILED, NOT_SET = "ok", "failed", "not_set"


def record_backup(now, ok, offsite):
    set_setting(BACKUP_AT, now.isoformat())
    set_setting(BACKUP_RESULT, OK if ok else FAILED)
    set_setting(OFFSITE_RESULT, offsite)
    if ok:
        set_setting(BACKUP_OK_AT, now.isoformat())


def record_tick(now):
    set_setting(TICK_AT, now.isoformat())


def scheduler_alive(now):
    """定期処理が SCHEDULER_STALE_MINUTES 分以内に動いたか(記録が無ければ False)"""
    at = _time(TICK_AT)
    return at is not None and now - at <= timedelta(minutes=SCHEDULER_STALE_MINUTES)


def record_mail(now, ok):
    set_setting(MAIL_OK_AT if ok else MAIL_ERROR_AT, now.isoformat())


def _time(key):
    value = get_setting(key)
    return datetime.fromisoformat(value) if value else None


def _text(moment):
    return f"{timezone.localtime(moment):%Y/%m/%d %H:%M}" if moment else "まだありません"


def _backup_line():
    at = _time(BACKUP_AT)
    if not at:
        return "バックアップ: まだありません"
    if get_setting(BACKUP_RESULT) == OK:
        line = f"バックアップ: {_text(at)} 成功"
    else:
        line = f"バックアップ: {_text(at)} ⚠ 失敗(最後の成功 {_text(_time(BACKUP_OK_AT))})"
    offsite = {OK: "外部ストレージへも送信", FAILED: "⚠ 外部ストレージへの送信は失敗"}.get(get_setting(OFFSITE_RESULT))
    return f"{line}、{offsite}" if offsite else line


def _mail_line():
    from horses import mailwatch
    if not mailwatch.configured():
        return "メールの確認: 未設定"
    ok_at, error_at = _time(MAIL_OK_AT), _time(MAIL_ERROR_AT)
    if error_at and (not ok_at or error_at > ok_at):
        return f"メールの確認: ⚠ {_text(error_at)} に失敗(最後の成功 {_text(ok_at)})"
    return f"メールの確認: {_text(ok_at)} 成功"


def _attention_line():
    from horses import attention
    count = len(attention.items())
    return f"確認が必要なもの: {count}件" if count else "確認が必要なもの: なし"


def send_daily(now):
    """毎朝1回。朝の時刻に動いていなかった日は、動き出した時に送る。Web Push は鳴らさない(毎日のことなので Discord だけ)"""
    if not settings.HEALTH_DAILY_ENABLED or now.time() < settings.HEALTH_DAILY_TIME:
        return
    from finance import paperless
    text = f"{_backup_line()}\n{_mail_line()}\n{paperless.health_line(_text)}\n{_attention_line()}"
    deliver(Notice(key=f"health-daily:{now:%Y%m%d}", title="定期処理は動いています", body=text, push=False,
                   discord=f"**定期処理は動いています**\n{text}"), now)


def _baseline(ok_key, since_key, now):
    """最後に成功した時刻。まだ1回も無ければ、見始めた時刻(入れた直後に知らせないように)"""
    ok_at = _time(ok_key)
    if ok_at:
        return ok_at
    if not get_setting(since_key):
        set_setting(since_key, now.isoformat())
    return _time(since_key)


def _alert(name, what, since, now):
    # 同じ「最後の成功」につき1回だけ知らせる。また成功して、また遅れたら、もう一度知らせる
    text = f"{what}が予定より遅れています。最後の成功は {_text(since)} です。"
    deliver(Notice(key=f"health-late:{name}:{since.isoformat()}", title="定期処理が止まっているかもしれません", body=text,
                   discord=f"**定期処理が止まっているかもしれません**\n{text}"), now)


def check_late(now):
    """バックアップとメールの確認が、予定より大きく遅れていないか"""
    from horses import mailwatch
    if not settings.HEALTH_ALERT_ENABLED:
        return
    backup = _baseline(BACKUP_OK_AT, BACKUP_SINCE, now)
    if now - backup > timedelta(hours=settings.HEALTH_BACKUP_LATE_HOURS):
        _alert("backup", "バックアップ", backup, now)
    if mailwatch.configured():
        mail = _baseline(MAIL_OK_AT, MAIL_SINCE, now)
        limit = max(settings.HEALTH_MAIL_LATE_MINUTES, settings.MAIL_CHECK_MINUTES * 2)
        if now - mail > timedelta(minutes=limit):
            _alert("mail", "メールの確認", mail, now)


def run(now):
    """定期処理から毎分呼ぶ。失敗しても、ほかの定期処理は止めない"""
    try:
        check_late(now)
        send_daily(now)
    except Exception:
        logger.exception("health check failed")
