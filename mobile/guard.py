"""アプリ用 API の入口。端末のトークン(Bearer)だけで確かめ、画面のログイン(Cookie)では入れない。

エラーはすべて JSON: {"error": {"code": "…", "message": "日本語の文", "fields": {…}}}。code は docs/app-api.md の表と同じにする。
"""
import json
import logging
from datetime import date

from django.core.exceptions import SuspiciousOperation, TooManyFilesSent
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponseBase, JsonResponse, UnreadablePostError
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .models import AppDevice, AppRequest

logger = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(self, status, code, message, fields=None):
        super().__init__(message)
        self.status, self.code, self.message, self.fields = status, code, message, fields


def json_response(data, status=200):
    response = JsonResponse(data, status=status, json_dumps_params={"ensure_ascii": False})
    response["Cache-Control"] = "no-store"
    return response


def error_response(e):
    body = {"code": e.code, "message": e.message}
    if e.fields:
        body["fields"] = e.fields
    response = json_response({"error": body}, e.status)
    if e.status == 401:
        response["WWW-Authenticate"] = "Bearer"
    return response


def form_error(form, names=None):
    """Django のフォームの誤りを、API の項目名にして返す"""
    names = names or {}
    fields = {names.get(k, k): list(v) for k, v in form.errors.items()}
    return ApiError(400, "invalid", " ".join(m for messages in fields.values() for m in messages), fields)


def _authenticate(request):
    header = request.META.get("HTTP_AUTHORIZATION", "")
    device = AppDevice.find(header[7:].strip() if header.startswith("Bearer ") else "")
    if device is None:
        raise ApiError(401, "unauthorized", "ログインし直してください(この端末のログインが無いか、切れています)。")
    device.touch(request.META.get("HTTP_X_APP_VERSION", ""))
    return device


def _run(handler, request, args, kwargs):
    """ビューを呼ぶ。dict なら 200 の JSON、(status, dict) ならその状態"""
    result = handler(request, *args, **kwargs)
    if isinstance(result, HttpResponseBase):
        return result
    status, data = result if isinstance(result, tuple) else (200, result)
    return json_response(data, status)


def _run_once(handler, request, args, kwargs, key):
    """同じ Idempotency-Key の書き込みは1回だけ行い、2回目からは前の答えを返す。失敗した時は記録を消す(直して送り直せる)"""
    if len(key) > 100:
        raise ApiError(400, "invalid", "Idempotency-Key は100字までです。")
    now, target = timezone.now(), f"{request.method} {request.path}"[:200]
    AppRequest.objects.filter(created_at__lt=now - AppRequest.KEEP).delete()
    mine = AppRequest.objects.filter(device=request.device, key=key)
    mine.filter(status__isnull=True, created_at__lt=now - AppRequest.STUCK).delete()
    try:
        with transaction.atomic():
            record = AppRequest.objects.create(device=request.device, key=key, target=target)
    except IntegrityError:
        before = mine.first()
        if before is None or (before.target == target and before.status is None):
            raise ApiError(409, "in_progress", "同じ送信を処理しています。少し待ってから送り直してください。")
        if before.target != target:
            raise ApiError(400, "key_reused", "この Idempotency-Key は、別の送信で使われています。")
        response = json_response(json.loads(before.response), before.status)
        response["Idempotent-Replayed"] = "true"
        return response
    try:
        response = _run(handler, request, args, kwargs)
    except BaseException:
        record.delete()
        raise
    AppRequest.objects.filter(pk=record.pk).update(status=response.status_code, response=response.content.decode())
    return response


def endpoint(public=False, **handlers):
    """メソッドごとのビューから、1つの URL の入口を作る: endpoint(GET=report_list, POST=report_create)"""

    @csrf_exempt                    # Cookie を見ないので CSRF は起きない
    def view(request, *args, **kwargs):
        try:
            handler = handlers.get(request.method)
            if handler is None:
                response = error_response(ApiError(405, "method_not_allowed", f"この URL は {'・'.join(handlers)} だけです。"))
                response["Allow"] = ", ".join(handlers)
                return response
            request.device = None if public else _authenticate(request)
            key = request.META.get("HTTP_IDEMPOTENCY_KEY", "").strip()
            if key and request.device and request.method != "GET":
                return _run_once(handler, request, args, kwargs, key)
            return _run(handler, request, args, kwargs)
        except ApiError as e:
            return error_response(e)
        except Http404:
            return error_response(ApiError(404, "not_found", "見つかりません(削除されたかもしれません)。"))
        except (SuspiciousOperation, TooManyFilesSent):
            return error_response(ApiError(413, "too_large", "送る中身が大きすぎます。"))
        except UnreadablePostError:
            return error_response(ApiError(400, "invalid", "送信が途中で切れました。もう一度送ってください。"))
        except Exception:
            logger.exception("app api failed: %s %s", request.method, request.path)
            return error_response(ApiError(500, "server_error", "サーバーでエラーが起きました。"))

    view.app_methods, view.app_public = tuple(handlers), public
    return view


# --- 送られてきた値の読み方 ---
def read_json(request, allowed):
    """本文の JSON を読む。allowed は {項目名: 型}。知らない項目・型の違いは断る(黙って捨てると、入ったつもりになるので)。null は「空」"""
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ApiError(400, "invalid", "中身は JSON で送ってください。")
    if not isinstance(body, dict):
        raise ApiError(400, "invalid", "中身は JSON のオブジェクト({...})で送ってください。")
    names = {str: "文字", int: "整数", bool: "true か false"}
    fields = {}
    for key, value in body.items():
        kind = allowed.get(key)
        if kind is None:
            fields[key] = ["この項目は送れません。"]
        elif value is not None and type(value) is not kind:          # bool は int の仲間なので、型そのものを比べる
            fields[key] = [f"{names[kind]}で送ってください。"]
    if fields:
        raise ApiError(400, "invalid", "送った項目に誤りがあります: " + "、".join(fields), fields)
    return body


def _bad(name, message):
    return ApiError(400, "invalid", f"{name}: {message}", {name: [message]})


def parse_date(name, value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise _bad(name, "2026-10-15 の形で指定してください。")


def query_date(request, name):
    value = request.GET.get(name)
    return parse_date(name, value) if value else None


def query_int(request, name, default=None, low=0, high=2**31):
    value = request.GET.get(name)
    if not value:
        return default
    if not (value.isascii() and value.isdigit()) or not low <= int(value[:12]) <= high:
        raise _bad(name, f"{low} 以上の数字で指定してください。")
    return int(value)


def query_choice(request, name, choices, default):
    value = request.GET.get(name) or default
    if value not in choices:
        raise _bad(name, f"{'・'.join(choices)} のどれかで指定してください。")
    return value


def paged(request, qs, build, default=30, high=100):
    """{"total", "offset", "limit", "items"}"""
    limit, offset = min(high, query_int(request, "limit", default, 1)), query_int(request, "offset", 0)
    return {"total": qs.count(), "offset": offset, "limit": limit, "items": [build(x) for x in qs[offset:offset + limit]]}
