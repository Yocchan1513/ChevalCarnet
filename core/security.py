"""ログイン画面の守り(django-axes)。接続元IPの取り方と、ロックした時の通知。"""
from axes.models import AccessAttempt
from axes.signals import user_locked_out
from django.conf import settings
from django.dispatch import receiver
from django.shortcuts import render
from django.utils import timezone


def client_ip(request):
    """接続元のIPアドレス。

    Caddy などのリバースプロキシは、受け取った接続元を X-Forwarded-For の末尾に足す。
    手前のプロキシの数(TRUSTED_PROXY_COUNT)だけ末尾から数えた値を使う。それより前の値は利用者が自由に書けるので信用しない。
    プロキシの数が0、またはヘッダーが無ければ REMOTE_ADDR を使う。
    """
    count = settings.TRUSTED_PROXY_COUNT
    forwarded = [ip.strip() for ip in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if ip.strip()]
    if count > 0 and len(forwarded) >= count:
        return forwarded[-count]
    return request.META.get("REMOTE_ADDR")


def proxy_warning(request):
    """TRUSTED_PROXY_COUNT が実際のつなぎ方と合っていなければ、その説明(ホームに出す)。合っていれば空。

    見るのは、今この画面を開いている自分の接続だけ。多すぎると接続元を偽れてしまい、少なすぎると全員が同じ接続元に見えて一緒に締め出される。"""
    count = settings.TRUSTED_PROXY_COUNT
    forwarded = [ip for ip in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if ip.strip()]
    if count > len(forwarded):
        return (f"手前のプロキシの数(TRUSTED_PROXY_COUNT)が {count} ですが、この接続は {len(forwarded)} 台しか通っていません。"
                f"接続元を偽って、ログインのロックを避けられるおそれがあります。.env の値を {len(forwarded)} にしてください。")
    if count == 0 and forwarded:
        return ("手前のプロキシの数(TRUSTED_PROXY_COUNT)が 0 ですが、この接続はプロキシを通っています。"
                f"だれかがログインに失敗すると、全員が一緒に締め出されます。.env の値を {len(forwarded)} にしてください。")
    return ""


@receiver(user_locked_out)
def notify_locked_out(sender, request=None, username=None, ip_address=None, **kwargs):
    """ロックした時に Discord・Web Push へ知らせる。ロック中にまた失敗しても、同じロックにつき1回だけ"""
    from horses.notify import Notice, deliver

    # 同じロックかどうかは、axes の失敗記録(ロックが明けると消える)で見分ける
    attempt = AccessAttempt.objects.filter(ip_address=ip_address).order_by("-id").first()
    lock_id = attempt.pk if attempt else f"{timezone.now():%Y%m%d%H%M}"
    minutes = int(settings.AXES_COOLOFF_TIME.total_seconds() // 60)
    # 入力されたユーザー名は書かない(パスワードを間違えてユーザー名の欄に入れた時に、それが通知に載ってしまうので)
    text = f"ログインに{settings.AXES_FAILURE_LIMIT}回失敗したため、{ip_address} からのログインを{minutes}分止めました。"
    deliver(Notice(key=f"lockout:{ip_address}:{lock_id}", title="ログインをロックしました",
                   body=text, discord=f"**ログインをロックしました**\n{text}\n心当たりが無ければ、パスワードの変更を検討してください。"),
            timezone.now())


def lockout_response(request, credentials, *args, **kwargs):
    """ロック中の画面(日本語)。axes の既定は英語の短い文なので差し替える"""
    minutes = int(settings.AXES_COOLOFF_TIME.total_seconds() // 60)
    return render(request, "registration/locked_out.html",
                  {"failure_limit": settings.AXES_FAILURE_LIMIT, "lock_minutes": minutes, "cooloff_timedelta": True}, status=429)
