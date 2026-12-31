from django.core.management.base import BaseCommand

from core.backup import backup_db


class Command(BaseCommand):
    help = "データベースをバックアップする"

    def handle(self, *args, **options):
        self.stdout.write(f"バックアップしました: {backup_db()}")
