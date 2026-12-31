"""写真の表示用WebP(小・大)を一括で作る。既存の写真に一度だけ実行する。途中で止めても、もう一度実行すれば続きから作る。

    python manage.py make_photo_variants              # 表示用が無い(版が古い)写真だけ
    python manage.py make_photo_variants --dry-run    # 対象の枚数だけ表示する
    python manage.py make_photo_variants --all        # すべて作り直す
    python manage.py make_photo_variants --prune      # 元の写真が無くなった表示用ファイルを消す
"""
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand

from core.files import walk

from horses import photos
from horses.models import Photo


class Command(BaseCommand):
    help = "写真の表示用WebP(小・大)を作る"

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="作成済みの写真も作り直す")
        parser.add_argument("--dry-run", action="store_true", help="作らずに、対象の枚数だけ表示する")
        parser.add_argument("--prune", action="store_true", help="元の写真が無くなった表示用ファイルを消す")

    def handle(self, *args, **options):
        if options["prune"]:
            self.prune(options["dry_run"])
            return
        targets = Photo.objects.order_by("id") if options["all"] else photos.pending()
        total = targets.count()
        self.stdout.write(f"対象: {total}枚(写真は全部で{Photo.objects.count()}枚)")
        if options["dry_run"] or not total:
            return
        made, failed = 0, []
        for i, photo in enumerate(targets.iterator(), 1):
            try:
                photos.make_variants(photo)
                made += 1
            except (photos.PhotoError, OSError) as e:
                failed.append(photo.pk)
                self.stderr.write(f"  写真 {photo.pk}: 作れませんでした({e})")
            if i % 20 == 0 or i == total:
                self.stdout.write(f"  {i}/{total}")
        self.stdout.write(self.style.SUCCESS(f"作成: {made}枚") + (f" / 作れなかった写真: {failed}" if failed else ""))

    def prune(self, dry_run):
        wanted = {photos.variant_name(p, size) for p in Photo.objects.exclude(image="") for size in photos.VARIANTS}
        removed = 0
        for name in walk(f"{photos.VARIANTS_DIR}/photos"):
            if name not in wanted:
                removed += 1
                if not dry_run:
                    default_storage.delete(name)
        self.stdout.write(f"{'消す対象' if dry_run else '消した表示用ファイル'}: {removed}件")

