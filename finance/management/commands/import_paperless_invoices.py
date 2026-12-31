"""Paperless-ngx から請求書の原本を取り込み、請求書の下書きにする(finance/paperless.py)。定期処理でも1日4回動く。

    python manage.py import_paperless_invoices --check     # 接続と、ドキュメントタイプ・発信元の見え方を確かめるだけ
    python manage.py import_paperless_invoices --dry-run   # 何をするかの一覧だけ(何も保存しない)
    python manage.py import_paperless_invoices             # 取り込む
    python manage.py import_paperless_invoices --retry 123 # 「読めなかった」書類か、請求書を消した書類を読み直す(Paperless の書類ID)

一覧に出すのは Paperless のタイトル・対象月・結果だけ(金額や本文は出さない)。
画面の「今すぐ取り込む」が予約済み・実行中の時は、取り込みと --retry をエラーで止める(--check・--dry-run は動く)。
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from finance import paperless
from horses.models import Club


class Command(BaseCommand):
    help = "Paperless-ngx から請求書を取り込んで、下書きにする"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="何をするかの一覧だけ(何も保存しない)")
        parser.add_argument("--check", action="store_true", help="接続を確かめるだけ")
        parser.add_argument("--retry", type=int, action="append", metavar="ID", help="「読めなかった」「解決済み」の書類か、請求書を消した書類を読み直す(書類ID。複数可)")

    def handle(self, *args, **options):
        if not paperless.configured():
            raise CommandError("PAPERLESS_URL と PAPERLESS_TOKEN を .env に設定してください。")
        now = timezone.now()
        if not options["check"] and not options["dry_run"] and paperless.manual_busy():
            raise CommandError("取り込み中です(画面の「今すぐ取り込む」が予約済みか実行中)。終わってから、もう一度実行してください。")
        try:
            if options["check"]:
                return self.check_connection()
            if options["retry"]:
                outcomes = []
                for doc_id in options["retry"]:
                    try:
                        found = paperless.retry(doc_id, now=now)
                    except ValueError as e:
                        raise CommandError(f"#{doc_id}: {e}")
                    if found is None:
                        self.stderr.write(f"#{doc_id}: 「{settings.PAPERLESS_DOCUMENT_TYPE}」の書類に見つからないので、記録を消しました")
                    else:
                        outcomes.append(found)
            else:
                outcomes = paperless.run(dry_run=options["dry_run"], now=now)
        except paperless.PaperlessError as e:
            if not options["dry_run"] and not options["check"]:
                paperless.record_health(now, False, str(e))
            raise CommandError(f"{settings.PAPERLESS_URL} に接続できませんでした: {e}")
        self.show(outcomes, options["dry_run"])

    def check_connection(self):
        client = paperless.client_from_settings()
        type_id = client.document_type_id(settings.PAPERLESS_DOCUMENT_TYPE)
        if type_id is None:
            raise CommandError(f"ドキュメントタイプ「{settings.PAPERLESS_DOCUMENT_TYPE}」が見つかりません。")
        names = set(client.correspondents().values())
        self.stdout.write(self.style.SUCCESS(f"{settings.PAPERLESS_URL} に接続できました(ドキュメントタイプ「{settings.PAPERLESS_DOCUMENT_TYPE}」= ID {type_id})。"))
        for club in Club.objects.order_by("name"):
            name = club.paperless_correspondent.strip()
            state = "未設定" if not name else ("発信元あり" if name in names else "⚠ Paperless にこの発信元がありません")
            self.stdout.write(f"  {club.name}: {name or '-'}({state})")

    def show(self, outcomes, dry_run):
        if not outcomes:
            self.stdout.write("新しい書類はありません。")
            return
        for o in outcomes:
            month = o.month[:4] + "/" + o.month[5:] if o.month else "-"
            line = f"#{o.doc_id}  {o.title}  {month}  → {o.label(dry_run)}"
            self.stdout.write(line + (f"({o.reason})" if o.reason else ""))
        if dry_run:
            self.stdout.write("(--dry-run: 何も保存していません)")
