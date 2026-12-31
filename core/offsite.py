"""毎日のバックアップを、S3互換ストレージ(RustFS・MinIO など)にも送る。

送るのは全データのZIP(データ + 写真の元の画像 + 請求書の原本。画面の「バックアップをダウンロード」と同じ)。
サーバー内のDBのバックアップ(backup.py)とは別に持つので、送信に失敗してもサーバー内のバックアップは残る。
"""
import logging
import re
import tempfile

from django.conf import settings
from django.utils import timezone

from . import s3
from .backup_io import export_zip

logger = logging.getLogger(__name__)
NAME = re.compile(r"horse-backup-\d{8}-\d{6}\.zip$")


class OffsiteError(Exception):
    pass


def _prefix():
    return settings.S3_BACKUP_PREFIX.strip("/") + "/" if settings.S3_BACKUP_PREFIX.strip("/") else ""


def list_backups(client=None):
    """送ったバックアップ(古い順)。[(キー, 大きさ, 更新日時)]"""
    client = client or s3.client()
    found = []
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=settings.S3_BUCKET, Prefix=_prefix()):
        for obj in page.get("Contents", []):
            if NAME.search(obj["Key"]):
                found.append((obj["Key"], obj["Size"], obj["LastModified"]))
    return sorted(found)                    # 名前に日時が入っているので、名前順 = 古い順


def prune(client=None):
    """S3_BACKUP_KEEP 世代より古いものを消す。消したキーを返す"""
    client = client or s3.client()
    keep = max(1, settings.S3_BACKUP_KEEP)     # 0 などが設定されても、最新の1つは必ず残す
    keys = [key for key, _, _ in list_backups(client)]
    old = keys[:-keep] if len(keys) > keep else []
    for key in old:
        client.delete_object(Bucket=settings.S3_BUCKET, Key=key)
    return old


def send_backup(now=None, client=None):
    """全データのZIPを作って送り、古い世代を消す。送ったキーを返す。未設定なら None"""
    if not s3.configured():
        return None
    now = timezone.localtime(now)
    client = client or s3.client()
    key = f"{_prefix()}horse-backup-{now:%Y%m%d-%H%M%S}.zip"
    with tempfile.TemporaryFile() as tmp:   # 一時ファイルに作る(写真が多くてもメモリに載せない)
        export_zip(tmp)
        size = tmp.tell()
        tmp.seek(0)
        try:
            client.upload_fileobj(tmp, settings.S3_BUCKET, key)
            sent = client.head_object(Bucket=settings.S3_BUCKET, Key=key)["ContentLength"]
        except Exception as e:              # 接続できない・認証できない・バケットが無い など
            raise OffsiteError(f"{type(e).__name__}: {e}") from e
    if sent != size:
        raise OffsiteError(f"送った大きさが合いません({size} → {sent} バイト)")
    removed = prune(client)
    logger.info("offsite backup: %s (%s bytes), removed %s", key, size, len(removed))
    return key


def send_and_notify(now=None):
    """定期処理から呼ぶ。失敗したら Discord・Web Push で知らせる(例外は外に出さない)"""
    from horses.notify import Notice, deliver
    now = now or timezone.now()
    try:
        return send_backup(now)
    except Exception as e:                  # 何があっても、ほかの定期処理は止めない
        logger.exception("offsite backup failed")
        text = f"外部ストレージ(S3互換)へのバックアップの送信に失敗しました。サーバー内のバックアップは残っています。\n{e}"
        deliver(Notice(key=f"offsite-failed:{timezone.localtime(now):%Y%m%d}", title="バックアップの送信に失敗しました",
                       body=text, discord=f"**バックアップの送信に失敗しました**\n{text}"), now)
        return None
