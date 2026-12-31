import os

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from core import setup


class Command(BaseCommand):
    help = "ADMIN_USERNAME / ADMIN_PASSWORD から、1人用のユーザーを作る。無ければ、画面で作るための確認コードを出す(すでにユーザーがいれば何もしない)"

    def check_password(self, username, password):
        """見本の値や弱いパスワードでは作らない(作らずに止まるので、アプリは起動しない)。開発中(DEBUG)は見ない"""
        if settings.DEBUG:
            return
        try:
            if password == "change-me":
                raise ValidationError("見本の値(change-me)のままです。")
            validate_password(password, get_user_model()(username=username))
        except ValidationError as e:
            raise CommandError(f".env の ADMIN_PASSWORD は使えないので、起動しません: {' '.join(e.messages)}\n"
                               "直すか、空にしてください(空にすると、ログに出る確認コードを使って画面で作れます)。") from e

    def handle(self, *args, **options):
        if not setup.needed():
            setup.drop_code()
            return
        username = os.environ.get("ADMIN_USERNAME")
        password = os.environ.get("ADMIN_PASSWORD")
        if username and password:
            self.check_password(username, password)
            get_user_model().objects.create_superuser(username=username, password=password)
            setup.drop_code()
            self.stdout.write(f"ユーザー {username} を作りました。")
            return
        line = "=" * 60
        self.stdout.write(f"{line}\nまだユーザーがいません。ブラウザでこのアプリを開き、次の確認コードでユーザーを作ってください。\n\n"
                          f"    確認コード: {setup.issue_code()}\n\n{line}")
        self.stdout.flush()
