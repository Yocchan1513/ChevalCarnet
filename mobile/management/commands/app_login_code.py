"""アプリのログイン用の文字(QRコードの中身)を1つ出す。アプリの開発・エミュレーター用(ふだんは「その他 → アプリの端末」のQRコード)。

    python manage.py app_login_code --server http://10.0.2.2:8000
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from mobile.manage_views import login_payload
from mobile.models import LoginCode


class Command(BaseCommand):
    help = "アプリのログイン用の文字(QRコードの中身)を出す。5分の間に1回だけ使える"

    def add_arguments(self, parser):
        parser.add_argument("--server", default=settings.APP_BASE_URL, help="アプリがつなぐ先(省略すると APP_BASE_URL)")

    def handle(self, *args, server, **options):
        if not server.startswith(("http://", "https://")):
            raise CommandError("--server に http:// か https:// で始まる URL を指定してください。")
        self.stdout.write(login_payload(server.rstrip("/"), LoginCode.issue()[1]))
