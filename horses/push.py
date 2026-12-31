import base64
import json
import logging

from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.conf import settings
from py_vapid import Vapid01 as Vapid
from pywebpush import WebPushException, webpush

from .models import PushSubscription, get_setting, set_setting

logger = logging.getLogger(__name__)


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def get_vapid():
    """VAPIDの鍵(初回に作って設定に保存する)。戻り値は (Vapidオブジェクト, 公開鍵のbase64url)。"""
    pem = get_setting("vapid_private_key")
    if pem:
        vapid = Vapid.from_pem(pem.encode())
    else:
        vapid = Vapid()
        vapid.generate_keys()
        set_setting("vapid_private_key", vapid.private_pem().decode())
    public = _b64url(vapid.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))
    return vapid, public


def vapid_public_key():
    return get_vapid()[1]


def has_subscribers():
    return PushSubscription.objects.exists()


def send_push(title, body, url="/"):
    """登録されたすべての端末に送る。1台も届かなければ例外を投げる。"""
    vapid, _ = get_vapid()
    claims = {"sub": settings.VAPID_SUBJECT}
    payload = json.dumps({"title": title, "body": body, "url": url}, ensure_ascii=False)
    delivered, last_error = 0, None
    for sub in list(PushSubscription.objects.all()):
        try:
            webpush({"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
                    data=payload, vapid_private_key=vapid, vapid_claims=dict(claims), ttl=60 * 60 * 12)
            delivered += 1
        except WebPushException as e:
            status = getattr(e.response, "status_code", None)
            if status in (404, 410):  # 端末側で通知を解除された
                sub.delete()
            else:
                last_error = e
                logger.warning("web push failed: %s", e)
        except Exception as e:  # 通信エラーなど
            last_error = e
            logger.warning("web push failed: %s", e)
    if not delivered and last_error:
        raise last_error
    return delivered
