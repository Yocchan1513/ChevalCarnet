"""旧サムネイル(480pxのJPEG。photos/thumbs/ の下)のファイルを消す。表示は表示用WebPに移ったので使っていない。

    python manage.py delete_old_thumbnails          # 消す対象の件数と大きさを表示するだけ(何も消さない)
    python manage.py delete_old_thumbnails --yes    # 実際に消す

表示用WebPがまだ無い写真があるときは消さない(make_photo_variants を先に実行する)。元の画像には触らない。
"""
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError

from core.backup_io import OLD_THUMBS_DIR
from core.files import walk
from horses import photos


class Command(BaseCommand):
    help = "旧サムネイル(480pxのJPEG)のファイルを消す"

    def add_arguments(self, parser):
        parser.add_argument("--yes", action="store_true", help="実際に消す(付けなければ件数を表示するだけ)")

    def handle(self, *args, **options):
        pending = photos.pending().count()
        if pending:
            raise CommandError(f"表示用WebPがまだ無い写真が{pending}枚あります。先に make_photo_variants を実行してください。")
        names = list(walk(OLD_THUMBS_DIR.rstrip("/")))
        size = sum(default_storage.size(n) for n in names)
        self.stdout.write(f"旧サムネイル: {len(names)}件 {size / 1e6:.1f}MB")
        if not options["yes"]:
            self.stdout.write("消すときは --yes を付けて実行してください。")
            return
        for name in names:
            default_storage.delete(name)
        self.stdout.write(self.style.SUCCESS(f"{len(names)}件を消しました。"))
