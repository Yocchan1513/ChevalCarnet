"""アプリ(iOS・Android)の端末と、QRコードのログイン。

端末のトークンもログインのコードも、そのものは保存せず SHA-256 のハッシュだけを持つ。
MCP・外部のアシスタントの API トークン(api.ApiToken)とは別の表で、互いの入口では使えない(お金はアプリにだけ出すため)。
"""
import hashlib
import secrets
from datetime import timedelta

from django.db import models, transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone

TOKEN_PREFIX = "cca_"
CODE_TTL = timedelta(minutes=5)           # QRコードの有効期限
IDLE_LIMIT = timedelta(days=90)           # この間使わなかった端末は、ログインし直してもらう
LAST_USED_EVERY = timedelta(minutes=10)   # 最後に使われた日時を書き込む間隔(読むたびに書かないように)
PLATFORMS = [("ios", "iOS"), ("android", "Android")]


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class AppDevice(models.Model):
    """ログインしているアプリの端末。1台に1つのトークン"""
    name = models.CharField("端末の名前", max_length=100)
    platform = models.CharField("種類", max_length=10, choices=PLATFORMS)
    app_version = models.CharField("アプリの版", max_length=50, blank=True)
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    created_at = models.DateTimeField("ログインした日時", default=timezone.now)
    last_used_at = models.DateTimeField("最後に使われた日時", null=True, blank=True)
    revoked_at = models.DateTimeField("ログアウトした日時", null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    @classmethod
    def live(cls, now=None):
        """ログインしている端末(ログアウトしていない・90日の間に使われた)"""
        since = (now or timezone.now()) - IDLE_LIMIT
        return cls.objects.annotate(seen=Coalesce("last_used_at", "created_at")).filter(revoked_at__isnull=True, seen__gt=since)

    @classmethod
    def find(cls, token):
        return cls.live().filter(token_hash=digest(token)).first() if token else None

    def touch(self, app_version="", now=None):
        """最後に使われた日時と、アプリの版(更新された時)を残す"""
        now, changes = now or timezone.now(), {}
        if not self.last_used_at or now - self.last_used_at >= LAST_USED_EVERY:
            changes["last_used_at"] = now
        if app_version and app_version[:50] != self.app_version:
            changes["app_version"] = app_version[:50]
        if changes:
            AppDevice.objects.filter(pk=self.pk).update(**changes)
            for key, value in changes.items():
                setattr(self, key, value)

    def revoke(self):
        AppDevice.objects.filter(pk=self.pk, revoked_at__isnull=True).update(revoked_at=timezone.now())


class LoginCode(models.Model):
    """QRコードに入れる、1回だけ使えるコード。ログイン済みの画面で出し、アプリがトークンに引き換える"""
    code_hash = models.CharField(max_length=64, unique=True, editable=False)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    device = models.ForeignKey(AppDevice, null=True, blank=True, on_delete=models.SET_NULL, related_name="login_codes")

    @classmethod
    def issue(cls):
        """(LoginCode, コードの文字列)。使っていない前のコードと、古い記録は消す(有効なのは最後に出した1つだけ)"""
        now, code = timezone.now(), secrets.token_urlsafe(32)
        with transaction.atomic():
            cls.objects.filter(Q(used_at__isnull=True) | Q(created_at__lt=now - timedelta(days=1))).delete()
            return cls.objects.create(code_hash=digest(code), created_at=now, expires_at=now + CODE_TTL), code

    @classmethod
    def redeem(cls, code, name, platform, app_version=""):
        """コードを端末のトークンに引き換える。(AppDevice, トークン)。使えないコードなら None"""
        now, token = timezone.now(), TOKEN_PREFIX + secrets.token_urlsafe(32)
        with transaction.atomic():
            # 「まだ使っていない」を条件に更新し、1行変わった時だけ進む(同時に2台が読んでも1台だけ)
            mine = cls.objects.filter(code_hash=digest(code), used_at__isnull=True, expires_at__gt=now)
            if mine.update(used_at=now) != 1:
                return None
            device = AppDevice.objects.create(name=name, platform=platform, app_version=app_version, token_hash=digest(token),
                                              created_at=now, last_used_at=now)
            cls.objects.filter(code_hash=digest(code)).update(device=device)
        return device, token

    @property
    def expired(self):
        return self.expires_at <= timezone.now()


class AppRequest(models.Model):
    """書き込みの送り直しを1回にまとめるための記録(Idempotency-Key)。電波が切れて送り直しても、近況が2件にならない"""
    KEEP = timedelta(days=7)
    STUCK = timedelta(minutes=5)          # 処理の途中で止まった記録とみなすまで
    device = models.ForeignKey(AppDevice, on_delete=models.CASCADE, related_name="requests")
    key = models.CharField(max_length=100)
    target = models.CharField(max_length=200)          # 「POST /app/v1/reports」
    status = models.PositiveSmallIntegerField(null=True, blank=True)      # 空なら処理の途中
    response = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["device", "key"], name="uniq_app_request")]
