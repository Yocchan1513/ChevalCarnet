import ipaddress
import os
from datetime import datetime, timedelta
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)


def env_list(name, default=""):
    """カンマ区切りの環境変数。無い時と空の時は default(compose で ${X:-} と空を渡すことがある)"""
    return [v.strip() for v in (os.environ.get(name) or default).split(",") if v.strip()]


DEBUG = os.environ.get("DJANGO_DEBUG") == "1"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "").strip()
if SECRET_KEY in ("", "change-me"):        # 見本の値のままだと、だれでもログインの Cookie を作れてしまう
    raise ImproperlyConfigured("DJANGO_SECRET_KEY が空か、見本の値(change-me)のままなので起動しません。.env に長い乱数を入れてください。"
                               '作り方: python3 -c "import secrets; print(secrets.token_urlsafe(50))"')
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "axes",
    "core",
    "horses",
    "finance",
    "api",
    "mobile",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "core.middleware.ResponseHeadersMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "config.urls"

# api コンテナ(APP_ROLE=api)は読み取り専用の API だけを持ち、画面・ログイン・セッションを持たない。
# web コンテナは API の URL を持たないので、リバースプロキシの側から API は呼べない
APP_ROLE = os.environ.get("APP_ROLE", "web")
if APP_ROLE == "api":
    ROOT_URLCONF = "api.urls"
    MIDDLEWARE = ["django.middleware.security.SecurityMiddleware", "django.middleware.common.CommonMiddleware"]
    ALLOWED_HOSTS = env_list("API_ALLOWED_HOSTS", "localhost,127.0.0.1")
    SILENCED_SYSTEM_CHECKS = ["axes.W002"]     # API にはログインが無いので、axes のミドルウェアは要らない
# API を呼べる接続元(既定はプライベートの範囲。家の LAN の範囲に絞れる。docs/mcp.md)
API_ALLOWED_NETWORKS = [ipaddress.ip_network(n) for n in env_list("API_ALLOWED_NETWORKS", "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16")]
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context.nav",
            ],
            # {% icon "名前" %} を、どのテンプレートでも {% load %} なしで使えるようにする
            "builtins": ["core.templatetags.icons"],
        },
    },
]

# web・scheduler・api の3つのコンテナが同じファイルを開くので WAL にする(読む側と書く側が互いを止めにくい)。
# WAL はファイルに残る設定なので、一度切り替われば以後もそのまま。待ち時間(timeout)は書き込みが重なった時の待ち
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DATA_DIR / "db.sqlite3",
        "OPTIONS": {
            "init_command": "PRAGMA journal_mode=WAL;PRAGMA synchronous=NORMAL",
            "timeout": 20,
        },
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "ja"
TIME_ZONE = "Asia/Tokyo"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        if not DEBUG
        else "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}

# 認証(1人用)
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]
LOGIN_URL = "login"
# 画面で決めるパスワードの条件(最初のユーザー・変更・changepassword コマンド)。今のパスワードには影響しない
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
]
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

# ログイン試行の制限(django-axes)。既定は5回失敗で30分、接続元のIPアドレスごとに止める
AXES_FAILURE_LIMIT = int(os.environ.get("LOGIN_FAILURE_LIMIT", "5"))
AXES_COOLOFF_TIME = timedelta(minutes=int(os.environ.get("LOGIN_LOCK_MINUTES", "30")))
AXES_LOCKOUT_PARAMETERS = ["ip_address"]
AXES_RESET_ON_SUCCESS = True
AXES_LOCKOUT_CALLABLE = "core.security.lockout_response"   # ロック中は日本語の画面を出す
# 接続元のIPは Caddy が付ける X-Forwarded-For から取る(取らないと全員が Caddy のIPに見え、まとめて締め出される)
AXES_CLIENT_IP_CALLABLE = "core.security.client_ip"
# 手前にあるリバースプロキシの数(Caddy だけなら1)。プロキシを通さずに直接つなぐ環境では、必ず0にする
# (1のままだと、接続元のIPを偽ってログインのロックを避けられる)。合っていなければ、ホームに注意が出る(core/security.py)
TRUSTED_PROXY_COUNT = int(os.environ.get("TRUSTED_PROXY_COUNT", "1"))

# Caddy(リバースプロキシ)の背後で動かす
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_HTTPONLY = True        # JS は Cookie ではなく画面の中の値を使う(push.js・report-weight.js)
# 次からも必ず https でつなぐよう、ブラウザに覚えさせる(1年)。https の応答にだけ付く。
# ほかのサービスもある親ドメインを巻き込まないよう、includeSubDomains と preload は付けない
SECURE_HSTS_SECONDS = 0 if DEBUG else 365 * 24 * 3600
WHITENOISE_ALLOW_ALL_ORIGINS = False      # 静的ファイルを、ほかのサイトのスクリプトから読ませない
SESSION_COOKIE_AGE = 60 * 60 * 24 * 30

APP_BASE_URL = os.environ.get("APP_BASE_URL", "").rstrip("/")
# Web Push の送信元(https のURL か mailto:)
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT") or APP_BASE_URL or "mailto:noreply@example.com"

MEDIA_ROOT = DATA_DIR / "uploads"
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
MAX_UPLOAD_BYTES = 20 * 1024 * 1024

BACKUP_DIR = DATA_DIR / "backups"
BACKUP_KEEP = 30

# S3互換ストレージ(RustFS・MinIO など)。4つとも設定した時だけ使う。接続は core/s3.py にまとめる
S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL", "")
S3_ACCESS_KEY_ID = os.environ.get("S3_ACCESS_KEY_ID", "")
S3_SECRET_ACCESS_KEY = os.environ.get("S3_SECRET_ACCESS_KEY", "")
S3_BUCKET = os.environ.get("S3_BUCKET", "")
S3_REGION = os.environ.get("S3_REGION", "us-east-1")
# 毎日のバックアップ(全データのZIP)を送る場所と、残す世代数
S3_BACKUP_PREFIX = os.environ.get("S3_BACKUP_PREFIX", "backups/")
S3_BACKUP_KEEP = int(os.environ.get("S3_BACKUP_KEEP", "30"))
# クラブから届くメールの見張り(IMAP)。HOST・USER・PASSWORD の3つがそろった時だけ動く。読むだけで、既読にも削除にもしない
MAIL_IMAP_HOST = os.environ.get("MAIL_IMAP_HOST", "")
MAIL_IMAP_PORT = int(os.environ.get("MAIL_IMAP_PORT", "993"))
MAIL_IMAP_USER = os.environ.get("MAIL_IMAP_USER", "")
MAIL_IMAP_PASSWORD = os.environ.get("MAIL_IMAP_PASSWORD", "")
MAIL_IMAP_FOLDER = os.environ.get("MAIL_IMAP_FOLDER", "INBOX")
MAIL_CHECK_MINUTES = max(1, int(os.environ.get("MAIL_CHECK_MINUTES", "5")))   # 何分おきに見るか
MAIL_FETCH_LIMIT = int(os.environ.get("MAIL_FETCH_LIMIT", "50"))              # 1回に見る新しいメールの上限
# Paperless-ngx(書類の管理)から請求書を取り込む(finance/paperless.py)。URL とトークンの2つがそろった時だけ動く。読むだけ
PAPERLESS_URL = os.environ.get("PAPERLESS_URL", "").rstrip("/")
PAPERLESS_TOKEN = os.environ.get("PAPERLESS_TOKEN", "")
PAPERLESS_DOCUMENT_TYPE = os.environ.get("PAPERLESS_DOCUMENT_TYPE", "請求書")   # 取り込むドキュメントタイプの名前
PAPERLESS_HOURS = sorted({int(h) for h in env_list("PAPERLESS_HOURS", "0,6,12,18")})   # 定期処理で取り込む時(その時の10分)
# 定期処理の1回で読む書類の数の上限(読み取りに時間がかかり、その間は毎分の処理が止まるので。残りは次の回。手で流すコマンドは上限なし)
PAPERLESS_PER_RUN = int(os.environ.get("PAPERLESS_PER_RUN", "5"))
# Paperless から1回に読む量の上限(原本のダウンロードも、API の答えも)
PAPERLESS_MAX_BYTES = int(os.environ.get("PAPERLESS_MAX_MB", "50")) * 1024 * 1024
# 定期処理の見張り(core/health.py)
HEALTH_DAILY_ENABLED = os.environ.get("HEALTH_DAILY_ENABLED", "1") != "0"     # 毎朝の「動いています」
HEALTH_DAILY_TIME = datetime.strptime(os.environ.get("HEALTH_DAILY_TIME", "08:00"), "%H:%M").time()
HEALTH_ALERT_ENABLED = os.environ.get("HEALTH_ALERT_ENABLED", "1") != "0"     # 遅れている時の知らせ
HEALTH_BACKUP_LATE_HOURS = int(os.environ.get("HEALTH_BACKUP_LATE_HOURS", "26"))
HEALTH_MAIL_LATE_MINUTES = int(os.environ.get("HEALTH_MAIL_LATE_MINUTES", "60"))

# 一致したメール本体(.eml)の置き場と保存日数。メールの読み取りを作る時のサンプル用。Git にもバックアップZIPにも入れない
MAIL_ARCHIVE_DIR = DATA_DIR / "mail-archive"
MAIL_ARCHIVE_DAYS = int(os.environ.get("MAIL_ARCHIVE_DAYS", "365"))
# 写真の表示用WebPを、定期処理(毎分)で作る枚数の上限(サーバーが重くならないように)
PHOTO_VARIANTS_PER_RUN = int(os.environ.get("PHOTO_VARIANTS_PER_RUN", "5"))
