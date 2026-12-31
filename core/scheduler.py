"""毎分呼ばれる定期処理の入口(scheduler コンテナの run_scheduler から)。

通知・確認日の知らせ、毎日のバックアップ、毎月1日の請求書の下書き、写真の表示用WebP、メールの確認、Paperless の取り込み。
1つの処理が失敗しても、ほかの処理は続ける(_safe)。バックアップと毎月の下書きは、その時刻に動けなかった時
(止まっていた・前の処理が長くかかった)も、次に動いた時に追いつく(_due)。
"""
import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone

from finance import paperless
from finance.drafts import generate_for_previous_month
from horses import mailwatch, photos
from horses.importing.base import purge as purge_imports
from horses.models import get_setting, set_setting
from horses.notify import Notice, deliver
from horses.reminders import send_all

from . import health, offsite
from .formats import format_month, format_yen
from .backup import backup_db

logger = logging.getLogger(__name__)

BACKUP_HOUR = 3
DRAFT_HOUR = 6
# 最後に動き始めた時刻(AppSetting)。動く前に書くので、途中で失敗しても毎分くり返さない
BACKUP_RUN_AT, DRAFTS_RUN_AT = "scheduler_backup_run_at", "scheduler_drafts_run_at"


def _safe(name, fn, *args):
    """1つの処理の失敗で、毎分の残りの処理を止めない"""
    try:
        return fn(*args)
    except Exception:
        logger.exception("%s failed", name)
        return None


def _time(key):
    value = get_setting(key)
    return datetime.fromisoformat(value) if value else None


def backup_slot(now):
    """今より前で、いちばん新しいバックアップの時刻(毎日 03:00)"""
    slot = now.replace(hour=BACKUP_HOUR, minute=0, second=0, microsecond=0)
    return slot if slot <= now else slot - timedelta(days=1)


def drafts_slot(now):
    """今より前で、いちばん新しい下書きの時刻(毎月1日 06:00)"""
    slot = now.replace(day=1, hour=DRAFT_HOUR, minute=0, second=0, microsecond=0)
    return slot if slot <= now else (slot - timedelta(days=1)).replace(day=1)


def _due(key, slot, now, fallback=None):
    """その時刻の分をまだ動かしていないか。記録が1つも無ければ(入れた直後)、その時刻ちょうどの時だけ動く
    (途中で入れた日に、昼間に動き出さないように)。fallback: 前の版から使っている記録(バックアップの試した時刻)"""
    last = _time(key) or (_time(fallback) if fallback else None)
    if last is None:
        return now.replace(second=0, microsecond=0) == slot
    return last < slot


def tick(now=None):
    now = now or timezone.localtime()
    _safe("health tick", health.record_tick, now)
    _safe("health check", health.run, now)       # ほかの処理で例外が起きても確かめられるよう、先に
    if _due(BACKUP_RUN_AT, backup_slot(now), now, fallback=health.BACKUP_AT):
        set_setting(BACKUP_RUN_AT, now.isoformat())
        _safe("backup", run_backup, now)
    if _due(DRAFTS_RUN_AT, drafts_slot(now), now):
        set_setting(DRAFTS_RUN_AT, now.isoformat())
        _safe("monthly drafts", create_monthly_drafts, now)
    _safe("reminders", send_all, now)
    _safe("photo variants", make_photo_variants)
    if now.minute == 0:
        _safe("import cleanup", purge_imports, now)      # CSV からのまとめて登録の、残った元の行を1日で消す
    if now.minute % settings.MAIL_CHECK_MINUTES == 0:
        _safe("mail watch", mailwatch.check_and_notify, now)  # 設定があれば、クラブから届いたメールを見て知らせる
    # 設定があれば、Paperless-ngx から請求書を取り込む(届かなくても止めない)。読み取りに時間がかかるので最後に。
    # 画面の「今すぐ取り込む」の予約があれば、別のスレッドで取り込む(毎分の処理は待たない)
    _safe("paperless", paperless.scheduler_tick, now)


def run_backup(now):
    """毎日のバックアップ。結果は、毎朝の知らせと、遅れの確認に使う"""
    ok = True
    try:
        logger.info("backup: %s", backup_db(now))
    except Exception:
        ok = False
        logger.exception("backup failed")
    sent = offsite.send_and_notify(now)  # 設定があれば、全データのZIPをS3互換ストレージにも送る
    health.record_backup(now, ok, (health.OK if sent else health.FAILED) if offsite.s3.configured() else health.NOT_SET)
    mailwatch.prune_archive(now)         # 保存期間を過ぎたメール本体(.eml)を消す


def make_photo_variants():
    """写真の表示用WebPが無ければ(復元の後や、作成に失敗した時)、1回あたり上限の枚数まで作る。"""
    done, failed = photos.make_missing(settings.PHOTO_VARIANTS_PER_RUN)
    if done or failed:
        logger.info("photo variants: made %s, failed %s", done, failed)


def create_monthly_drafts(now):
    """毎月1日: 前月分の請求書の下書きを作り、知らせる。"""
    created = generate_for_previous_month(now.date())
    if not created:
        return
    lines = [f"・{i.club.name} {format_month(i.billing_month)}分(想定 {format_yen(i.expected_total)})" for i in created]
    link = f"{settings.APP_BASE_URL}/money/invoices/?draft=1" if settings.APP_BASE_URL else "/money/invoices/?draft=1"
    text = "請求書の下書きを作りました。届いた請求書と見比べて確定してください。\n" + "\n".join(lines)
    notice = Notice(key=f"drafts:{now:%Y-%m}", title="請求書の下書きができました",
                    body="、".join(f"{i.club.name} {format_month(i.billing_month)}分" for i in created),
                    discord=text + ("\n" + link if settings.APP_BASE_URL else ""), url=link)
    try:
        deliver(notice, now)
    except Exception:
        logger.exception("draft notification failed")
