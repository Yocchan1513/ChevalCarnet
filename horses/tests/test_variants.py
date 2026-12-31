"""写真の表示用WebP(小・大)。作成・配信・作り直し・一括作成・定期処理。"""
import io
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from PIL import Image

from core import scheduler
from horses import photos
from horses.models import Club, Horse, Photo


def jpeg(size=(4032, 3024), exif=None):
    buf = io.BytesIO()
    kwargs = {"exif": exif} if exif else {}
    Image.new("RGB", size, (90, 120, 60)).save(buf, "JPEG", **kwargs)
    return SimpleUploadedFile("p.jpg", buf.getvalue(), content_type="image/jpeg")


class Base(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        ctx = override_settings(MEDIA_ROOT=Path(self.tmp.name))
        ctx.enable()
        self.addCleanup(ctx.disable)
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.horse = Horse.objects.create(club=Club.objects.create(name="見本ホースクラブ"), name="ミナトノヒカリ")

    def webp(self, photo, size):
        with default_storage.open(photos.variant_name(photo, size), "rb") as fh:
            img = Image.open(io.BytesIO(fh.read()))
            img.load()
        return img


class CreateTests(Base):
    def test_upload_makes_small_and_large_webp(self):
        exif = Image.Exif()
        exif[0x8825] = {2: (35, 0, 0)}                       # GPS
        photo = photos.add_photo(self.horse, jpeg(exif=exif))
        self.assertEqual(photo.variants, photos.VARIANTS_VERSION)
        self.assertEqual((photo.width, photo.height), (3200, 2400))          # 元の画像(長辺3200px)の大きさ
        small, large = self.webp(photo, "small"), self.webp(photo, "large")
        self.assertEqual((small.format, small.size), ("WEBP", (400, 300)))
        self.assertEqual((large.format, large.size), ("WEBP", (2048, 1536)))
        for img in (small, large):
            self.assertFalse(img.getexif())                                  # 位置情報などは入らない
        self.assertTrue(photos.variant_name(photo, "small").startswith("variants/photos/"))
        self.assertFalse(default_storage.exists("photos/thumbs"))            # 旧サムネイルは作らない

    def test_small_images_are_not_enlarged(self):
        photo = photos.add_photo(self.horse, jpeg((300, 200)))
        self.assertEqual(self.webp(photo, "large").size, (300, 200))

    def test_delete_removes_variants(self):
        photo = photos.add_photo(self.horse, jpeg((800, 600)))
        names = [photos.variant_name(photo, s) for s in photos.VARIANTS]
        photo.delete()
        self.assertFalse(any(default_storage.exists(n) for n in names))


class ServeTests(Base):
    def test_variant_response_and_cache(self):
        photo = photos.add_photo(self.horse, jpeg((800, 600)))
        self.assertTrue(photo.small_url.endswith(f"/small.webp?v={photos.VARIANTS_VERSION}"))
        for size in ("small", "large"):
            res = self.client.get(reverse("photo_variant", args=[photo.pk, size]))
            self.assertEqual((res.status_code, res["Content-Type"]), (200, "image/webp"))
            self.assertEqual(res["Cache-Control"], "private, max-age=31536000, immutable")
        self.assertEqual(self.client.get(reverse("photo_variant", args=[photo.pk, "huge"])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("photo_variant", args=[photo.pk, "small"])).status_code, 302)

    def test_falls_back_to_original_until_variants_exist(self):
        photo = photos.add_photo(self.horse, jpeg((800, 600)))
        Photo.objects.filter(pk=photo.pk).update(variants=0)
        for size in ("small", "large"):
            res = self.client.get(reverse("photo_variant", args=[photo.pk, size]))
            self.assertEqual((res.status_code, res["Content-Type"]), (200, "image/jpeg"))
            self.assertEqual(res["Cache-Control"], "private, max-age=300")
        default_storage.delete(photo.image.name)                              # 元の画像も無ければ 404
        self.assertEqual(self.client.get(reverse("photo_variant", args=[photo.pk, "small"])).status_code, 404)

    def test_missing_variant_file_falls_back(self):
        photo = photos.add_photo(self.horse, jpeg((800, 600)))
        default_storage.delete(photos.variant_name(photo, "large"))
        res = self.client.get(reverse("photo_variant", args=[photo.pk, "large"]))
        self.assertEqual((res.status_code, res["Content-Type"]), (200, "image/jpeg"))

    def test_original_link_in_lightbox_points_to_jpeg(self):
        photo = photos.add_photo(self.horse, jpeg((800, 600)))
        page = self.client.get(reverse("horse_detail", args=[self.horse.pk])).content.decode()
        self.assertIn(f'data-original="{photo.original_url}"', page)
        self.assertIn(f'srcset="{photo.small_url} 400w, {photo.large_url} 2048w"', page)
        self.assertIn('width="800" height="600"', page)


class BatchTests(Base):
    def make_without_variants(self, n):
        made = [photos.add_photo(self.horse, jpeg((640, 480))) for _ in range(n)]
        for p in made:
            photos.delete_variants(p)
        Photo.objects.update(variants=0, width=None, height=None)
        return made

    def test_command(self):
        self.make_without_variants(3)
        out = io.StringIO()
        call_command("make_photo_variants", "--dry-run", stdout=out)
        self.assertIn("対象: 3枚", out.getvalue())
        self.assertEqual(photos.pending().count(), 3)
        call_command("make_photo_variants", stdout=io.StringIO())
        self.assertEqual(photos.pending().count(), 0)
        self.assertTrue(all(p.width == 640 for p in Photo.objects.all()))
        out = io.StringIO()
        call_command("make_photo_variants", stdout=out)                      # 2回目は何もしない
        self.assertIn("対象: 0枚", out.getvalue())
        call_command("make_photo_variants", "--all", stdout=io.StringIO())
        self.assertEqual(photos.pending().count(), 0)

    def test_prune_removes_orphans(self):
        photo = photos.add_photo(self.horse, jpeg((640, 480)))
        default_storage.save("variants/photos/orphan-400.webp", io.BytesIO(b"x"))
        call_command("make_photo_variants", "--prune", stdout=io.StringIO())
        self.assertFalse(default_storage.exists("variants/photos/orphan-400.webp"))
        self.assertTrue(default_storage.exists(photos.variant_name(photo, "small")))

    @override_settings(PHOTO_VARIANTS_PER_RUN=2)
    def test_scheduler_makes_a_limited_number_per_run(self):
        self.make_without_variants(5)
        scheduler.make_photo_variants()
        self.assertEqual(photos.pending().count(), 3)
        scheduler.make_photo_variants()
        scheduler.make_photo_variants()
        self.assertEqual(photos.pending().count(), 0)

    def test_broken_original_does_not_block_the_queue(self):
        broken, ok = self.make_without_variants(2)
        default_storage.delete(broken.image.name)
        done, failed = photos.make_missing(1)
        self.assertEqual((done, failed), (0, [broken.pk]))                  # 失敗は記録して飛ばす
        self.assertEqual(list(photos.pending()), [ok])                      # 次の処理は先に進む
        self.assertEqual(photos.make_missing(1), (1, []))

    def test_version_bump_remakes(self):
        photos.add_photo(self.horse, jpeg((640, 480)))
        self.assertEqual(photos.pending().count(), 0)
        with mock.patch.object(photos, "VARIANTS_VERSION", photos.VARIANTS_VERSION + 1):
            self.assertEqual(photos.pending().count(), 1)
            photos.make_missing(5)
            self.assertEqual(Photo.objects.get().variants, photos.VARIANTS_VERSION)


class OldThumbnailTests(Base):
    def put_old_thumbs(self, n=2):
        for i in range(n):
            default_storage.save(f"photos/thumbs/old{i}.jpg", io.BytesIO(b"x" * 1000))

    def test_command_shows_count_then_deletes_with_yes(self):
        photo = photos.add_photo(self.horse, jpeg((640, 480)))
        self.put_old_thumbs()
        out = io.StringIO()
        call_command("delete_old_thumbnails", stdout=out)
        self.assertIn("旧サムネイル: 2件", out.getvalue())
        self.assertTrue(default_storage.exists("photos/thumbs/old0.jpg"))     # --yes が無ければ消さない
        call_command("delete_old_thumbnails", "--yes", stdout=io.StringIO())
        self.assertFalse(default_storage.exists("photos/thumbs/old0.jpg"))
        self.assertTrue(default_storage.exists(photo.image.name))             # 元の画像には触らない
        self.assertTrue(default_storage.exists(photos.variant_name(photo, "small")))

    def test_command_refuses_while_variants_are_missing(self):
        photos.add_photo(self.horse, jpeg((640, 480)))
        Photo.objects.update(variants=0)
        self.put_old_thumbs()
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("delete_old_thumbnails", "--yes", stdout=io.StringIO())
        self.assertTrue(default_storage.exists("photos/thumbs/old0.jpg"))


class OldBackupTests(TransactionTestCase):
    """復元はDBのバックアップ(sqlite の backup)を取るので、トランザクションの中では動かせない"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        ctx = override_settings(MEDIA_ROOT=Path(self.tmp.name), BACKUP_DIR=Path(self.tmp.name) / "bk")
        ctx.enable()
        self.addCleanup(ctx.disable)
        self.horse = Horse.objects.create(club=Club.objects.create(name="見本ホースクラブ"), name="ミナトノヒカリ")

    def test_restores_backup_with_old_thumbnail_field(self):
        import json
        import zipfile
        from core import backup_io
        photo = photos.add_photo(self.horse, jpeg((640, 480)))
        data = backup_io.export_zip()
        # 旧サムネイルがあった頃のバックアップを再現する(data.json に thumb、ZIP に photos/thumbs/ のファイル)
        src = zipfile.ZipFile(io.BytesIO(data))
        meta = json.loads(src.read("data.json"))
        for o in meta["objects"]:
            if o["model"] == "horses.photo":
                o["fields"]["thumb"] = "photos/thumbs/old.jpg"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name in src.namelist():
                zf.writestr(name, json.dumps(meta) if name == "data.json" else src.read(name))
            zf.writestr("uploads/photos/thumbs/old.jpg", b"old")
        backup_io.import_zip(io.BytesIO(buf.getvalue()))
        restored = Photo.objects.get()
        self.assertEqual(restored.image.name, photo.image.name)
        self.assertTrue(default_storage.exists(restored.image.name))
        self.assertFalse(default_storage.exists("photos/thumbs/old.jpg"))     # 旧サムネイルは書き戻さない
        self.assertEqual(restored.variants, 0)                                # 表示用は作り直される
