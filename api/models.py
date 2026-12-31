"""API のトークン。トークンそのものは保存せず、SHA-256 のハッシュだけを持つ(発行した時に1回だけ見せる)。"""
import hashlib
import secrets

from django.db import models
from django.utils import timezone

PREFIX = "hwc_"
LAST_USED_EVERY = 60          # 最後に使われた日時を書き込む間隔(秒)。読むたびに書かないように

# トークンの範囲(使える入口)。API の各ビューは要る範囲を1つ宣言する(api/guard.py)
READ, DEBITS_WRITE = "read", "debits:write"
SCOPES = [(READ, "読む(馬・近況・馬体重・レースなど。MCP 用)"), (DEBITS_WRITE, "口座振替の知らせを送るだけ(外部のアシスタント用)")]
SCOPE_LABELS = {READ: "読む", DEBITS_WRITE: "口座振替の知らせ"}


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class ApiToken(models.Model):
    name = models.CharField("名前", max_length=100, help_text="例: メインPCの Claude")
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    hint = models.CharField("先頭", max_length=12, editable=False)
    created_at = models.DateTimeField("発行", auto_now_add=True)
    last_used_at = models.DateTimeField("最後に使われた日時", null=True, blank=True)
    revoked_at = models.DateTimeField("取り消し", null=True, blank=True)
    # 使える入口(カンマ区切り。SCOPES)。新しく発行するトークンは1つだけ。v1.11.0 までの「書き込みも許す」は read,debits:write に移した
    scopes = models.CharField("範囲", max_length=100, default=READ)

    class Meta:
        ordering = ["-created_at"]

    @classmethod
    def issue(cls, name, scope=READ):
        """(ApiToken, トークンの文字列)。文字列はここでしか分からない。範囲は1つだけ"""
        if scope not in SCOPE_LABELS:
            raise ValueError(f"範囲は {', '.join(SCOPE_LABELS)} のどれかです。")
        token = PREFIX + secrets.token_urlsafe(32)
        return cls.objects.create(name=name, token_hash=digest(token), hint=token[:10], scopes=scope), token

    @classmethod
    def find(cls, token):
        return cls.objects.filter(token_hash=digest(token), revoked_at__isnull=True).first() if token else None

    @property
    def active(self):
        return self.revoked_at is None

    @property
    def scope_list(self):
        return [s for s in self.scopes.split(",") if s]

    def has_scope(self, scope):
        return scope in self.scope_list

    def scope_labels(self):
        return "・".join(SCOPE_LABELS.get(s, s) for s in self.scope_list)

    def touch(self, now=None):
        now = now or timezone.now()
        if not self.last_used_at or (now - self.last_used_at).total_seconds() >= LAST_USED_EVERY:
            ApiToken.objects.filter(pk=self.pk).update(last_used_at=now)
            self.last_used_at = now
