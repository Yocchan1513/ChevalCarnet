"""全データのバックアップ(ZIP)を、今すぐ S3互換ストレージ(RustFS・MinIO など)に送る。毎日 03:00 にも自動で送っている。

    python manage.py offsite_backup            # 今すぐ送る(古い世代は S3_BACKUP_KEEP まで残して消す)
    python manage.py offsite_backup --list     # 送ってあるバックアップの一覧
    python manage.py offsite_backup --check    # 接続とバケットを確かめるだけ(送らない)
    python manage.py offsite_backup --create-bucket   # バケットを作る(開発環境用。本番はストレージの側で作る)
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core import offsite, s3


class Command(BaseCommand):
    help = "全データのバックアップを S3互換ストレージに送る"

    def add_arguments(self, parser):
        parser.add_argument("--list", action="store_true", help="送ってあるバックアップの一覧")
        parser.add_argument("--check", action="store_true", help="接続とバケットを確かめるだけ")
        parser.add_argument("--create-bucket", action="store_true", help="バケットを作る(開発環境用)")

    def handle(self, *args, **options):
        if not s3.configured():
            raise CommandError("S3_ENDPOINT_URL・S3_ACCESS_KEY_ID・S3_SECRET_ACCESS_KEY・S3_BUCKET を .env に設定してください。")
        where = f"{settings.S3_ENDPOINT_URL} のバケット {settings.S3_BUCKET}"
        try:
            if options["create_bucket"]:
                s3.client().create_bucket(Bucket=settings.S3_BUCKET)
                self.stdout.write(self.style.SUCCESS(f"{where} を作りました。"))
                return
            if options["check"]:
                s3.client().head_bucket(Bucket=settings.S3_BUCKET)
                self.stdout.write(self.style.SUCCESS(f"{where} に接続できました。"))
                return
            if options["list"]:
                backups = offsite.list_backups()
                for key, size, modified in backups:
                    self.stdout.write(f"{key}  {size / 1e6:.1f}MB  {modified:%Y-%m-%d %H:%M}")
                self.stdout.write(f"{len(backups)}件(残す世代: {settings.S3_BACKUP_KEEP})")
                return
            key = offsite.send_backup()
        except Exception as e:
            raise CommandError(f"{where} への送信に失敗しました: {e}")
        self.stdout.write(self.style.SUCCESS(f"{where} に送りました: {key}"))
