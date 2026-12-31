"""API トークンの発行・一覧・取り消し(画面を開かずに作る時と、確認用)。

    python manage.py api_token create "メインPCの Claude"   # トークンを1回だけ表示する
    python manage.py api_token create "アシスタント" --scope debits:write   # 口座振替の知らせを送るだけ(読めない)
    python manage.py api_token list
    python manage.py api_token revoke <番号>
"""
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from api.models import READ, SCOPE_LABELS, ApiToken


class Command(BaseCommand):
    help = "API トークンの発行・一覧・取り消し"

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["create", "list", "revoke"])
        parser.add_argument("value", nargs="?", help="create なら名前、revoke なら番号")
        parser.add_argument("--scope", choices=list(SCOPE_LABELS), default=READ,
                            help="create の時の範囲(1つ)。read=読む(既定・MCP 用)、debits:write=口座振替の知らせを送るだけ(外部のアシスタント用)")

    def handle(self, action, value=None, scope=READ, **options):
        if action == "create":
            if not value:
                raise CommandError("名前を指定してください。")
            token, text = ApiToken.issue(value, scope=scope)
            kind = token.scope_labels()
            self.stdout.write(f"番号 {token.pk}「{token.name}」({kind})を発行しました。このトークンは二度と表示できません:")
            self.stdout.write(text)
        elif action == "list":
            for t in ApiToken.objects.all():
                used = f"{timezone.localtime(t.last_used_at):%Y/%m/%d %H:%M}" if t.last_used_at else "未使用"
                state = ("有効" if t.active else "取り消し済み") + f"  範囲: {t.scope_labels()}"
                self.stdout.write(f"{t.pk}  {t.name}  {t.hint}…  最後に使われた日時: {used}  {state}")
        else:
            token = ApiToken.objects.filter(pk=value or 0, revoked_at__isnull=True).first()
            if token is None:
                raise CommandError("その番号の有効なトークンはありません。")
            token.revoked_at = timezone.now()
            token.save(update_fields=["revoked_at"])
            self.stdout.write(f"「{token.name}」を取り消しました。")
