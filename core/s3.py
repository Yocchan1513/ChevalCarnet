"""S3互換ストレージ(RustFS・MinIO など)との接続。接続情報は .env(settings の S3_*)から読む。

バックアップの送信で使う。写真の保存先を移す時も、storage_options() を django-storages の設定に渡して使い回す。
"""
import boto3
from botocore.config import Config
from django.conf import settings


def configured():
    """接続情報(エンドポイント・アクセスキー・シークレット・バケット)がそろっているか"""
    return all([settings.S3_ENDPOINT_URL, settings.S3_ACCESS_KEY_ID, settings.S3_SECRET_ACCESS_KEY, settings.S3_BUCKET])


def _config():
    # RustFS・MinIO はパス形式のアドレス(http://host:9000/バケット/キー)を使う
    return Config(signature_version="s3v4", s3={"addressing_style": "path"},
                  retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=10, read_timeout=120)


def client():
    return boto3.client("s3", endpoint_url=settings.S3_ENDPOINT_URL, region_name=settings.S3_REGION,
                        aws_access_key_id=settings.S3_ACCESS_KEY_ID, aws_secret_access_key=settings.S3_SECRET_ACCESS_KEY,
                        config=_config())


def storage_options(bucket=None, location=""):
    """django-storages(storages.backends.s3.S3Storage)の OPTIONS。写真の保存先を移す時に使う(バケットは非公開のまま)"""
    return {"endpoint_url": settings.S3_ENDPOINT_URL, "access_key": settings.S3_ACCESS_KEY_ID,
            "secret_key": settings.S3_SECRET_ACCESS_KEY, "bucket_name": bucket or settings.S3_BUCKET,
            "region_name": settings.S3_REGION, "location": location, "addressing_style": "path",
            "signature_version": "s3v4", "default_acl": None, "querystring_auth": True, "file_overwrite": True}
