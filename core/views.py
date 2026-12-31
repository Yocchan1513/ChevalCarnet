import tempfile
from datetime import datetime

from axes.handlers.proxy import AxesProxyHandler
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.db import connection
from django.http import FileResponse, Http404, HttpResponse, HttpResponsePermanentRedirect, JsonResponse
from django.shortcuts import redirect, render
from django.templatetags.static import static
from django.urls import reverse_lazy
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from . import health, setup
from .backup_io import BackupError, export_zip, import_zip
from .security import lockout_response


class Login(auth_views.LoginView):
    template_name = "registration/login.html"

    def dispatch(self, request, *args, **kwargs):
        if setup.needed():
            return redirect("setup")
        return super().dispatch(request, *args, **kwargs)


@never_cache
@sensitive_post_parameters()
def setup_user(request):
    """最初のユーザーを作る。1人でもいれば無い画面(404)"""
    if not setup.needed():
        raise Http404
    if not AxesProxyHandler.is_allowed(request):
        return lockout_response(request, None)
    form = setup.SetupForm(request.POST or None)
    if request.method == "POST":
        if not setup.code_matches(request.POST.get("code")):
            setup.record_failure(request)
            if not AxesProxyHandler.is_allowed(request):
                return lockout_response(request, None)
            # ほかの項目の誤りは出さず、コードのことだけを知らせる
            form = setup.SetupForm(initial={"username": request.POST.get("username", "")[:150]})
            return render(request, "registration/setup.html", {"form": form, "ready": bool(setup.read_code()), "wrong_code": True})
        elif form.is_valid():
            user = setup.create_user(form)
            if user is None:                                    # 同時に送られて、もう1つの方が先に作った
                return redirect("login")
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            return redirect("home")
    return render(request, "registration/setup.html", {"form": form, "ready": bool(setup.read_code())})


class PasswordChange(auth_views.PasswordChangeView):
    template_name = "registration/password_change.html"
    form_class = setup.ChangeForm
    success_url = reverse_lazy("more")

    def form_valid(self, form):
        messages.success(self.request, "パスワードを変更しました。ほかのブラウザのログインは切れました。")
        return super().form_valid(form)


@login_required
def more(request):
    return render(request, "core/more.html")


@login_required
def backup_export(request):
    # 一時ファイルに作って、少しずつ返す(写真が多くてもメモリに載せない)。ファイルは返し終わって閉じた時に消える
    tmp = tempfile.TemporaryFile()
    try:
        export_zip(tmp)
    except BaseException:
        tmp.close()
        raise
    tmp.seek(0)
    return FileResponse(tmp, as_attachment=True, filename=f"horse-backup-{datetime.now():%Y%m%d-%H%M}.zip",
                        content_type="application/zip")


@login_required
@require_POST
def backup_import(request):
    upload = request.FILES.get("file")
    if request.POST.get("confirm") != "復元" or not upload:
        messages.error(request, "ファイルを選び、確認欄に「復元」と入力してください。")
        return redirect("more")
    try:
        count = import_zip(upload)
    except BackupError as e:
        messages.error(request, str(e))
    else:
        messages.success(request, f"{count}件のデータを復元しました。")
    return redirect("more")


def _status(text, status=200):
    return HttpResponse(text, content_type="text/plain", status=status)


@never_cache
def healthz(request):
    """Docker の healthcheck と外の死活監視用。ログイン不要。DB に1回だけ問い合わせ、短い文字だけを返す"""
    try:
        with connection.cursor() as cursor:
            cursor.execute("select 1")
    except Exception:
        return _status("db error", 503)
    return _status("ok")


@never_cache
def healthz_scheduler(request):
    """定期処理が動いているか(外の死活監視用)。時刻などの中身は返さない"""
    try:
        alive = health.scheduler_alive(timezone.now())
    except Exception:
        return _status("db error", 503)
    return _status("ok") if alive else _status("stale", 503)


def favicon(request):
    # ブラウザが <link rel="icon"> を見ずに /favicon.ico を取りに来ることがある(無いと404がコンソールに出る)
    return HttpResponsePermanentRedirect(static("core/icons/favicon.ico"))


def manifest(request):
    return JsonResponse(
        {
            "name": "ChevalCarnet",
            "short_name": "ChevalCarnet",
            "lang": "ja",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "background_color": "#101827",
            "theme_color": "#0b111d",
            "icons": [
                {"src": static("core/icons/icon-192.png"), "sizes": "192x192", "type": "image/png", "purpose": "any"},
                {"src": static("core/icons/icon-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "any"},
                {"src": static("core/brand/favicon.svg"), "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
            ],
        },
        content_type="application/manifest+json",
    )


@never_cache
def service_worker(request):
    # アイコンと静的ファイルのキャッシュ、通知の受信だけに使う。画面はオフライン対応しない
    js = """
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('push', (event) => {
  const data = event.data ? event.data.json() : {};
  event.waitUntil(self.registration.showNotification(data.title || 'ChevalCarnet', {
    body: data.body || '',
    icon: '%s',
    data: { url: data.url || '/' },
  }));
});
self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  event.waitUntil(clients.openWindow(event.notification.data.url));
});
""" % static("core/icons/icon-192.png")
    return HttpResponse(js, content_type="application/javascript")
