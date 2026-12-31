"""ホームの「はじめに」: 使い始めの手順のカード。

終わったかどうかはデータを見て決める(途中でやめても、別の画面から登録しても合う)。
前から使っているアプリには出さない: クラブが1つも無い状態でホームを開いた時だけ「案内中」にする。"""
from dataclasses import dataclass

from django.utils import timezone

from core import health

from . import demo
from .models import Club, Horse, PushSubscription, Report, get_setting, set_setting

KEY = "guide_state"             # AppSetting。空: 出したことが無い / on: 案内中 / closed: 閉じた・終わった
ON, CLOSED = "on", "closed"


@dataclass
class Step:
    key: str
    label: str
    done: bool
    optional: bool = False
    current: bool = False       # ボタンを出す手順(しなくてもよい手順は、ほかが済んでから全部)


def steps():
    out = [
        Step("club", "クラブを登録する", Club.objects.exists()),
        Step("horse", "馬を登録する", Horse.objects.exists()),
        Step("report", "近況を1つ入れる", Report.objects.exists()),
        Step("notify", "通知を受け取る", bool(get_setting("discord_webhook_url")) or PushSubscription.objects.exists(), optional=True),
        Step("backup", "バックアップを確かめる", bool(get_setting(health.BACKUP_OK_AT)), optional=True),
    ]
    todo = [s for s in out if not s.done and not s.optional][:1] or [s for s in out if not s.done]
    for s in todo:
        s.current = True
    return out


def is_on():
    return get_setting(KEY) == ON


def current():
    """ホームに出すカードの中身。出さない時は None"""
    if demo.is_on():            # 架空の馬で「済み」にならないように、お試し中は出さない
        return None
    state = get_setting(KEY)
    if state == "" and not Club.objects.exists():
        set_setting(KEY, ON)
        state = ON
    if state != ON:
        return None
    found = steps()
    if all(s.done for s in found):
        set_setting(KEY, CLOSED)
        return None
    return {"steps": found, "done": sum(s.done for s in found), "scheduler_alive": health.scheduler_alive(timezone.now()),
            "demo_available": demo.available()}


def close():
    set_setting(KEY, CLOSED)


def reopen():
    """もう一度出す。全部終わっていれば出すものが無いので False"""
    if all(s.done for s in steps()):
        return False
    set_setting(KEY, ON)
    return True
