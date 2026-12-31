"""写真の取り込み。JPEGに変換し、向きを直し、位置情報(GPS)などのメタデータを取り除く。表示用のWebPも作る。

ファイルはすべて Django のストレージ(default_storage)を通して読み書きする(保存先を S3 互換に移しても、そのまま動くように)。
"""
import io
import logging
import uuid
from pathlib import PurePosixPath

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.http import FileResponse, Http404
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from core.files import save_exact

from .models import Photo

register_heif_opener()  # iPhoneのHEICを読めるようにする

logger = logging.getLogger(__name__)

MAX_EDGE = 3200
# 表示用WebP: 名前 → (長辺, 品質)。小はサムネイル・一覧・近況、大はメイン写真・ライトボックス(4Kモニターでも粗くならない大きさ)
VARIANTS = {"small": (400, 75), "large": (2048, 80)}
# 表示用の作り方(大きさ・品質など)を変えたら上げる。版が古い写真は、定期処理とコマンドで作り直される
VARIANTS_VERSION = 1
VARIANTS_DIR = "variants"   # 元の画像とは別の場所に置く(作り直せるので、バックアップには入れない)
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}


class PhotoError(ValueError):
    pass


def _open(upload):
    try:
        upload.seek(0)
        img = Image.open(upload)
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError) as e:
        raise PhotoError("画像として読み込めませんでした") from e
    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        if img.mode in ("RGBA", "LA", "P"):
            rgba = img.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[-1])
            return background
        return img.convert("RGB")
    return img


def _jpeg(img, edge, quality):
    copy = img.copy()
    copy.thumbnail((edge, edge))
    buf = io.BytesIO()
    copy.save(buf, "JPEG", quality=quality, optimize=True)  # exif を渡さないので、位置情報などは残らない
    return buf.getvalue()


def validate(upload):
    """アップロードされたファイルが読める画像か確かめる(読めなければ PhotoError)。"""
    _open(upload)
    upload.seek(0)


def add_photo(horse, upload, report=None, **meta):
    img = _open(upload)
    name = uuid.uuid4().hex + ".jpg"
    photo = Photo(horse=horse, report=report, **meta)
    photo.image.save(name, ContentFile(_jpeg(img, MAX_EDGE, 88)), save=False)
    photo.save()
    stored = img.copy()
    stored.thumbnail((MAX_EDGE, MAX_EDGE))   # 元の画像として保存したものと同じ大きさから作る
    make_variants(photo, stored)
    return photo


def variant_name(photo, size):
    """表示用ファイルの名前。元の画像の名前から決まる(例: photos/ab12.jpg → variants/photos/ab12-400.webp)"""
    edge = VARIANTS[size][0]
    return f"{VARIANTS_DIR}/{PurePosixPath(photo.image.name).with_suffix('')}-{edge}.webp"


def make_variants(photo, img=None):
    """表示用のWebP(小・大)を作り、版と元の画像の大きさを記録する。img が無ければ元の画像を読む"""
    if img is None:
        with photo.image.open("rb") as fh:
            img = _open(fh)
    for size, (edge, quality) in VARIANTS.items():
        copy = img.copy()
        copy.thumbnail((edge, edge), Image.LANCZOS)
        buf = io.BytesIO()
        copy.save(buf, "WEBP", quality=quality, method=4)   # exif を渡さないので、メタデータは入らない
        save_exact(variant_name(photo, size), buf.getvalue())
    photo.width, photo.height = img.size
    photo.variants = VARIANTS_VERSION
    photo.save(update_fields=["width", "height", "variants"])


def delete_variants(photo):
    if not photo.image.name:
        return
    for size in VARIANTS:
        name = variant_name(photo, size)
        if default_storage.exists(name):
            default_storage.delete(name)


def pending():
    """表示用がまだ無い(または版が古い)写真"""
    return Photo.objects.filter(variants__lt=VARIANTS_VERSION).order_by("id")


def make_missing(limit):
    """表示用が無い写真を、古い順に limit 枚まで作る。作れなかった写真は記録して飛ばす(次の処理を止めない)。
    戻り値: (作った枚数, 作れなかった写真のid)"""
    done, failed = 0, []
    for photo in pending()[:limit]:
        try:
            make_variants(photo)
            done += 1
        except (PhotoError, OSError) as e:
            # 元の画像が無い・壊れている写真は、同じ失敗を毎分くり返さないよう、版だけ進める(表示は元の画像で代用される)
            logger.warning("photo %s: 表示用の画像を作れませんでした: %s", photo.pk, e)
            Photo.objects.filter(pk=photo.pk).update(variants=VARIANTS_VERSION)
            failed.append(photo.pk)
    return done, failed


def _original(photo, cache):
    try:
        fh = photo.image.open("rb")
    except (FileNotFoundError, ValueError):
        raise Http404
    response = FileResponse(fh, content_type="image/jpeg")
    response["Cache-Control"] = cache
    return response


def original_response(photo):
    """元の画像を返す(画面とアプリ用 API で共通。ログイン・トークンは呼ぶ側で確かめる)"""
    return _original(photo, "private, max-age=86400")


def variant_response(photo, size):
    """表示用のWebP(small / large)を返す。まだ作っていなければ、元の画像で代わりに返す"""
    if photo.variants:
        try:
            fh = default_storage.open(variant_name(photo, size), "rb")
        except FileNotFoundError:
            pass
        else:
            response = FileResponse(fh, content_type="image/webp")
            # URL に版の番号が付いていて、中身は変わらない。ログインが必要な画像なので private(共有キャッシュには置かせない)
            response["Cache-Control"] = "private, max-age=31536000, immutable"
            return response
    return _original(photo, "private, max-age=300")   # 表示用ができたらURLが変わるので、短くてよい
