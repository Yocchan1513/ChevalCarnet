"""API の入口の確かめ: GET だけ(書く API は POST だけ)、LAN の中からだけ、プロキシを通っていないこと、
トークンと、その範囲(scopes)。各ビューは要る範囲を1つ宣言する: @api_view(READ)・@api_write_view(DEBITS_WRITE)。
宣言した範囲はビューの api_scope に残る(全部の入口が範囲を持つことをテストで確かめる)。"""
import ipaddress
from functools import wraps

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from .models import SCOPE_LABELS, ApiToken


def error(status, message):
    return JsonResponse({"error": message}, status=status, json_dumps_params={"ensure_ascii": False})


def _from_lan(request):
    try:
        address = ipaddress.ip_address(request.META.get("REMOTE_ADDR", ""))
    except ValueError:
        return False
    return any(address in network for network in settings.API_ALLOWED_NETWORKS)


def _check(request, method, message):
    """入口の確かめ。(エラーの応答, トークン)"""
    if request.method != method:
        response = error(405, message)
        response["Allow"] = method
        return response, None
    # Caddy などのプロキシを通った要求は断る(外から来た可能性がある)
    if "HTTP_X_FORWARDED_FOR" in request.META or "HTTP_FORWARDED" in request.META or not _from_lan(request):
        return error(403, "この API は家の中(LAN)からだけ使えます。"), None
    header = request.META.get("HTTP_AUTHORIZATION", "")
    token = ApiToken.find(header[7:].strip() if header.startswith("Bearer ") else "")
    if token is None:
        return error(401, "トークンが無いか、正しくないか、取り消されています。"), None
    return None, token


def _scope_problem(token, scope):
    if token.has_scope(scope):
        return None
    return error(403, f"このトークンでは、この入口は使えません(要る範囲: {SCOPE_LABELS[scope]})。")


def api_view(scope):
    """読む API。GET だけ、scope を持つトークンだけ"""
    if scope not in SCOPE_LABELS:
        raise ValueError(f"知らない範囲です: {scope}")

    def decorate(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            problem, token = _check(request, "GET", "読み取り専用です(GET だけ)。")
            problem = problem or _scope_problem(token, scope)
            if problem:
                return problem
            token.touch()
            return view(request, *args, **kwargs)
        wrapper.api_scope = scope
        return wrapper
    return decorate


def api_write_view(scope):
    """書く API。POST だけ、scope を持つトークンだけ。view は (request, token, *args) で呼ぶ。
    api コンテナにはセッションも CSRF も無い(トークンで確かめる)ので、csrf_exempt にする"""
    if scope not in SCOPE_LABELS:
        raise ValueError(f"知らない範囲です: {scope}")

    def decorate(view):
        @csrf_exempt
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            problem, token = _check(request, "POST", "この URL は POST だけです。")
            problem = problem or _scope_problem(token, scope)
            if problem:
                return problem
            token.touch()
            return view(request, token, *args, **kwargs)
        wrapper.api_scope = scope
        return wrapper
    return decorate
