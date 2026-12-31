"""クラブから届くメールを、今すぐ確認する(定期処理でも MAIL_CHECK_MINUTES 分おきに確認している)。

    python manage.py check_mail            # 今すぐ確認して、一致したメールを知らせる
    python manage.py check_mail --check    # 接続とフォルダを確かめるだけ(メールの数を表示。何も記録しない)
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from horses import mailwatch


class Command(BaseCommand):
    help = "クラブから届くメールを今すぐ確認する"

    def add_arguments(self, parser):
        parser.add_argument("--check", action="store_true", help="接続とフォルダを確かめるだけ")

    def handle(self, *args, **options):
        if not mailwatch.configured():
            raise CommandError("MAIL_IMAP_HOST・MAIL_IMAP_USER・MAIL_IMAP_PASSWORD を .env に設定してください。")
        where = f"{settings.MAIL_IMAP_USER}@{settings.MAIL_IMAP_HOST} の {settings.MAIL_IMAP_FOLDER}"
        try:
            if options["check"]:
                box = mailwatch.Mailbox.open()
                try:
                    count = len(box.uids())
                finally:
                    box.close()
                self.stdout.write(self.style.SUCCESS(f"{where} に接続できました(メール {count}通。読み取り専用で開いています)"))
                return
            found = mailwatch.check()
        except Exception as e:
            raise CommandError(f"{where} を確認できませんでした: {e}")
        for m in found:
            self.stdout.write(f"  {m.club.name}: {m.subject}")
        self.stdout.write(self.style.SUCCESS(f"確認しました。知らせたメール: {len(found)}通"))
