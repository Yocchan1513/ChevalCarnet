"""マイグレーションの作り忘れを防ぐ。モデルを変えたのに makemigrations していなければ、このテストが失敗する。"""
import io

from django.core.management import call_command
from django.test import TestCase


class MissingMigrationTests(TestCase):
    def test_no_missing_migrations(self):
        out = io.StringIO()
        try:
            call_command("makemigrations", "--check", "--dry-run", stdout=out, stderr=out)
        except SystemExit:
            self.fail("マイグレーションの作り忘れがあります。`python manage.py makemigrations` を実行してください。\n" + out.getvalue())
