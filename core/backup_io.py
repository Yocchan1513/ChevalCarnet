"""全データのバックアップ(ZIP)と復元。データは data.json、請求書の原本と写真の元の画像は uploads/ に入れる。
ファイルはストレージ(default_storage)を通して読み書きする(保存先を S3 互換に移しても動くように)。"""
import io
import json
import logging
import shutil
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from django.core import serializers
from django.core.serializers.base import DeserializationError
from django.core.files.storage import default_storage
from django.db import DatabaseError, transaction

from finance.models import (Attachment, DebitNotice, ExtractionCandidate, FeeTemplate, Installment, Invoice, InvoiceLabel, InvoiceLine, PaperlessDocument,
                            Prize, Refund)
from horses.models import (TimelineEntry, AppSetting, Club, ClubCheck, ClubMail, Event, Horse, HorseStatusChange, HorseWeight, ImportBatch, ImportColumns, Photo, Race, RaceCandidate, MoveCandidate,
                           Report, TrainingTime)
from horses.models import keep_photo_files
from horses.photos import VARIANTS_DIR

from .files import delete_tree, save_exact, walk

logger = logging.getLogger(__name__)

# 親から順に。復元時は逆順に消す。
# 入れないもの: ログインのユーザー、API トークン、Web Push の登録(端末ごとに登録し直す)、通知の送信記録、ログインの失敗の記録。
# 入れない設定: SECRET_SETTINGS(Discord の Webhook と Web Push の秘密鍵。復元しても今の値を残す)
MODELS = [Club, Horse, Race, Report, HorseWeight, HorseStatusChange, TimelineEntry, RaceCandidate, MoveCandidate, TrainingTime, Photo, ClubCheck, ClubMail, Event, FeeTemplate, Invoice, InvoiceLine, Installment, Attachment, ExtractionCandidate, InvoiceLabel, Prize, Refund, PaperlessDocument, DebitNotice, ImportBatch, ImportColumns, AppSetting]
SECRET_SETTINGS = {"discord_webhook_url", "vapid_private_key"}
FORMAT_VERSION = 1      # 読み取り候補(ExtractionCandidate)の無い前のバックアップも、同じ版のまま読める
ALLOWED_DIRS = ("invoices/", "photos/")  # 復元で書き込んでよい場所(アップロードされたファイルの置き場)
OLD_THUMBS_DIR = "photos/thumbs/"        # 旧サムネイルの置き場(今は使わない)
STAGING_DIR = "restore-staging"          # 復元の途中で、ファイルを先に書いておく場所(終わったら消す)


class BackupError(Exception):
    pass


def _queryset(model):
    qs = model.objects.all().order_by("pk")
    if model is AppSetting:
        qs = qs.exclude(key__in=SECRET_SETTINGS)
    return qs


def export_zip(fileobj=None):
    """全データのZIPを作る。fileobj を渡すとそこへ書き(写真が多くてもメモリに載せない)、渡さなければ中身を返す"""
    # 1つの読み取りのトランザクションで読む(WAL なので、途中でほかのコンテナが書いても、全部の表が同じ時点の内容になる)
    with transaction.atomic():
        objects = []
        for model in MODELS:
            objects.extend(json.loads(serializers.serialize("json", _queryset(model))))
        names = [a.file.name for a in Attachment.objects.all()] + [r.file.name for r in Refund.objects.all()] + [p.image.name for p in Photo.objects.all()]
    buf = fileobj if fileobj is not None else io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        meta = {"version": FORMAT_VERSION, "exported_at": datetime.now().isoformat(timespec="seconds"), "objects": objects}
        zf.writestr("data.json", json.dumps(meta, ensure_ascii=False, indent=1))
        # 請求書の原本と、写真の元の画像だけを入れる。表示用のWebPは作り直せるので入れない
        for name in names:
            if name and default_storage.exists(name):
                with default_storage.open(name, "rb") as src, zf.open(f"uploads/{name}", "w") as dst:
                    shutil.copyfileobj(src, dst)
    return None if fileobj is not None else buf.getvalue()


def import_zip(fileobj):
    """全データを置き換える。

    順番: 中身を確かめる → ファイルを一時の場所(STAGING_DIR)に全部書く → DB を置き換える(1つのトランザクション)
    → ファイルを本来の場所に写す → バックアップに無い古いファイルを消す。
    DB を置き換える前に失敗したら、何も変えない。ファイルを写す途中で失敗したら、DB は戻した後の中身で、
    古いファイルは消さずに残る(同じ ZIP でもう一度復元すればそろう)。
    """
    try:
        zf = zipfile.ZipFile(fileobj)
        meta = json.loads(zf.read("data.json"))
    except (zipfile.BadZipFile, KeyError, ValueError):
        raise BackupError("バックアップファイルを読み込めませんでした。")
    if meta.get("version") != FORMAT_VERSION:
        raise BackupError("対応していない形式のバックアップです。")
    labels = {m._meta.label_lower for m in MODELS}
    if any(o.get("model", "").lower() not in labels for o in meta["objects"]):
        raise BackupError("未知のデータが含まれています。")
    files = {}
    for name in zf.namelist():
        if not name.startswith("uploads/") or name.endswith("/"):
            continue
        rel = name[len("uploads/"):]
        if ".." in Path(rel).parts or Path(rel).is_absolute() or not rel.startswith(ALLOWED_DIRS):
            raise BackupError("不正なファイル名が含まれています。")
        if rel.startswith(OLD_THUMBS_DIR):
            continue      # 古いバックアップの旧サムネイル(480pxのJPEG)は使わない
        files[rel] = name
    for o in meta["objects"]:
        if o.get("model", "").lower() == "horses.photo":
            o["fields"].pop("thumb", None)   # 古いバックアップには、消した項目「旧サムネイル」がある

    from .backup import backup_db

    # 1. ファイルを一時の場所に書く(前の復元が途中で止まった残りは消す)
    delete_tree(STAGING_DIR)
    staging = f"{STAGING_DIR}/{uuid.uuid4().hex}"
    try:
        for rel, name in files.items():
            save_exact(f"{staging}/{rel}", zf.read(name))
    except (OSError, zipfile.BadZipFile, EOFError) as e:
        logger.exception("restore: staging files failed")
        delete_tree(STAGING_DIR)
        raise BackupError("ファイルを書き込めませんでした(空き容量など)。何も変えていません。") from e

    # 2. 復元前の DB を残し、DB を置き換える
    try:
        backup_db(before_restore=True)
        with transaction.atomic(), keep_photo_files():     # 写真の行を消しても、ファイルは消さない(巻き戻った時のため。3 で片づける)
            for model in reversed(MODELS):
                qs = model.objects.all()
                if model is AppSetting:
                    qs = qs.exclude(key__in=SECRET_SETTINGS)
                qs.delete()
            by_model = {}
            for o in meta["objects"]:
                by_model.setdefault(o["model"].lower(), []).append(o)
            for model in MODELS:
                objs = by_model.get(model._meta.label_lower, [])
                if model is AppSetting:
                    objs = [o for o in objs if o.get("fields", {}).get("key") not in SECRET_SETTINGS]
                for d in serializers.deserialize("json", json.dumps(objs)):
                    d.save()
    except (OSError, DatabaseError, DeserializationError) as e:
        logger.exception("restore: database failed")
        delete_tree(STAGING_DIR)
        raise BackupError("データを読み込めませんでした。何も変えていません。") from e

    # 3. ファイルを本来の場所に写し、バックアップに無い古いファイルを消す
    try:
        for rel in files:
            with default_storage.open(f"{staging}/{rel}", "rb") as fh:
                save_exact(rel, fh.read())
    except OSError as e:
        logger.exception("restore: moving files failed")
        raise BackupError("データは復元しましたが、写真・原本のファイルの一部を書き込めませんでした。"
                          "古いファイルは残しています。空き容量を確かめて、同じファイルでもう一度復元してください。") from e
    for folder in ALLOWED_DIRS:
        for name in list(walk(folder.rstrip("/"))):
            if name not in files:
                default_storage.delete(name)
    delete_tree(VARIANTS_DIR)
    delete_tree(STAGING_DIR)
    # 表示用のWebPは入っていないので、未作成に戻す(定期処理が少しずつ作り直す。それまでは元の画像で代用される)
    Photo.objects.update(variants=0)
    return len(meta["objects"])
