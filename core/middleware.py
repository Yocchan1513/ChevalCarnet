"""画面の応答に付けるヘッダー(読み込んでよいものの制限と、ブラウザに残さない指定)。"""
from django.conf import settings
from django.utils.cache import patch_cache_control

# 画面で読み込み・実行してよいもの。スクリプトはこのサイトのファイルだけ(HTML の中に直接書いたものは動かない)。
# style 属性だけは許す(クラブの色)。YouTube は、サムネイルの画像と、押した時の埋め込みだけ
CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "style-src-attr 'unsafe-inline'",
    "img-src 'self' data: https://i.ytimg.com",
    "frame-src https://www.youtube-nocookie.com",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])


class ResponseHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        # 近況やお金の画面・CSV・原本を、ブラウザのキャッシュに残さない(写真と静的ファイルは自分で指定している)
        if "Cache-Control" not in response:
            patch_cache_control(response, private=True, no_store=True)
        # 画面(HTML)だけ。PDF に付けると、ブラウザの PDF の表示が使えなくなることがある。DEBUG の時の Django のエラー画面には付けない
        is_html = response.get("Content-Type", "").startswith("text/html")
        if is_html and not (settings.DEBUG and response.status_code in (404, 500)):
            response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        return response
