"""通知の送り先(Discord と Web Push)を束ねる。同じ key・同じ送り先には二重に送らない。"""
import logging
from dataclasses import dataclass
from datetime import timedelta

from . import discord, push as push_module
from .models import NotificationLog, get_setting

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=10)


@dataclass
class Notice:
    key: str
    title: str
    body: str            # Web Push 用(プレーンテキスト)
    discord: str         # Discord 用(Markdown)
    url: str = "/"
    club: object = None  # クラブごとの通知設定(Discord/Push)を見る場合
    push: bool = True    # False なら Discord だけ


def _channels(notice, post, push_fn):
    webhook = get_setting("discord_webhook_url")
    club = notice.club
    discord_ok = bool(webhook) and (club is None or club.notify_chat)
    push_ok = notice.push and push_module.has_subscribers() and (club is None or club.notify_push)
    return [
        ("discord", discord_ok, lambda: (post or discord.post_discord)(webhook, notice.discord)),
        ("push", push_ok, lambda: (push_fn or push_module.send_push)(notice.title, notice.body, notice.url)),
    ]


def deliver(notice, now, post=None, push_fn=None):
    for name, available, send in _channels(notice, post, push_fn):
        if not available:
            continue
        log, _ = NotificationLog.objects.get_or_create(key=notice.key, channel=name)
        if log.sent_at or log.attempts >= MAX_ATTEMPTS:
            continue
        if log.last_attempt_at and now - log.last_attempt_at < RETRY_AFTER:
            continue
        log.attempts += 1
        log.last_attempt_at = now
        try:
            send()
        except Exception as e:
            log.result = f"error: {e}"[:300]
            logger.warning("notify failed (%s, %s): %s", notice.key, name, e)
        else:
            log.sent_at = now
            log.result = "ok"
        log.save()
