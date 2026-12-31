import sqlite3
from datetime import datetime

from django.conf import settings
from django.db import connection


RESTORE_PREFIX = "db-before-restore-"
IMPORT_PREFIX = "db-before-import-"
DEMO_PREFIX = "db-before-demo-"
RESTORE_KEEP = 10      # 復元の前に取ったコピーを残す数(毎日の分とは別に数える)


def backup_db(now=None, before_restore=False, before_import=False, before_demo=False):
    """SQLite を一貫した状態でコピーし、古いものを消す。

    sqlite3 の backup を使うので、WAL(db.sqlite3-wal)にだけある最近の変更も入る。
    ほかのコンテナが書いている最中でも、コミット済みの内容を1つの時点でそろえてコピーする。
    毎日の分は db-YYYYMMDD.sqlite3(同じ日は上書き、BACKUP_KEEP 世代)。
    before_restore: 復元の直前のコピー。db-before-restore-YYYYMMDD-HHMMSS.sqlite3 に取り、毎日の分を上書きしない(RESTORE_KEEP 世代)
    before_import: CSV からのまとめて登録の直前のコピー。db-before-import-…(同じく RESTORE_KEEP 世代)
    before_demo: お試しデータを消す直前のコピー。db-before-demo-…(同じく RESTORE_KEEP 世代)
    """
    now = now or datetime.now()
    backup_dir = settings.BACKUP_DIR
    backup_dir.mkdir(parents=True, exist_ok=True)
    prefix = RESTORE_PREFIX if before_restore else IMPORT_PREFIX if before_import else DEMO_PREFIX if before_demo else ""
    dest = backup_dir / (f"{prefix}{now:%Y%m%d-%H%M%S}.sqlite3" if prefix else f"db-{now:%Y%m%d}.sqlite3")
    connection.ensure_connection()
    dst = sqlite3.connect(dest)
    try:
        connection.connection.backup(dst)
    finally:
        dst.close()
    # 毎日の分(db-数字)と復元の前の分は、別々に数えて古いものを消す
    for pattern, keep in (("db-[0-9]*.sqlite3", settings.BACKUP_KEEP), (f"{RESTORE_PREFIX}*.sqlite3", RESTORE_KEEP),
                          (f"{IMPORT_PREFIX}*.sqlite3", RESTORE_KEEP), (f"{DEMO_PREFIX}*.sqlite3", RESTORE_KEEP)):
        for old in sorted(backup_dir.glob(pattern))[:-keep]:
            old.unlink()
    return dest
