"""アプリの端末の画面(ログインが必要): QRコードを出す・ログインしている端末の一覧・ログアウトさせる。"""
from urllib.parse import urlencode

import segno
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .models import CODE_TTL, IDLE_LIMIT, AppDevice, LoginCode
from .serializers import base_url

CODE_MINUTES = int(CODE_TTL.total_seconds() // 60)


def login_payload(server, code):
    """QRコードの中身。アプリの中のカメラで読む(形は docs/app-api.md の「QRコードログイン」)"""
    return "chevalcarnet://login?" + urlencode({"v": 1, "server": server, "code": code})


@login_required
@never_cache
def device_list(request):
    """POST で新しいQRコードを出す。コードはこの1回の答えにだけ入る(GET では出さない)"""
    ctx = {"devices": AppDevice.live(), "minutes": CODE_MINUTES, "idle_days": IDLE_LIMIT.days}
    if request.method == "POST":
        code, text = LoginCode.issue()
        payload = login_payload(base_url(request), text)
        # 余白(border)4 と黒地でない台紙は、読み取りに要る(画面はダーク固定なので、白の上に黒で描く)
        ctx.update({"code": code, "payload": payload,
                    "qr": segno.make(payload, error="m").svg_inline(scale=6, border=4, dark="#000", light="#fff", omitsize=True, title="ログイン用のQRコード")})
    return render(request, "mobile/device_list.html", ctx)


@login_required
@never_cache
def code_status(request, pk):
    """QRコードの欄が3秒ごとに見る。まだなら 204(htmx は何も入れ替えない)、読まれた・期限切れなら欄ごと入れ替える"""
    code = LoginCode.objects.select_related("device").filter(pk=pk).first()
    if code and not code.used_at and not code.expired:
        return HttpResponse(status=204)
    return render(request, "mobile/_code_done.html", {"device": code.device if code else None, "minutes": CODE_MINUTES})


@login_required
@require_POST
def device_revoke(request, pk):
    device = get_object_or_404(AppDevice, pk=pk, revoked_at__isnull=True)
    device.revoke()
    messages.success(request, f"「{device.name}」をログアウトさせました。")
    return redirect("app_device_list")
