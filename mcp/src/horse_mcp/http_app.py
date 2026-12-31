"""サーバー(LXC など)で常駐させるための HTTP 起動(Streamable HTTP)。

    uv run horse-mcp --http     # 待ち受けて、Claude が URL でつなぐ

設定(環境変数か mcp/.env):
    HORSE_MCP_TOKEN          つなぐ側が付ける Bearer トークン(必須。32文字以上。アプリの API トークンとは別物)
    HORSE_MCP_ALLOWED_HOSTS  つなぐ時に使うホスト名・IP をコンマで区切る(既定: localhost,127.0.0.1)
    HORSE_MCP_BIND           待ち受けるアドレス(既定: 0.0.0.0)
    HORSE_MCP_PORT           ポート(既定: 8766)
つなぐ URL は http://<ホスト>:<ポート>/mcp 。/healthz だけはトークン不要で、中身のない ok を返す(監視用)。
"""
import hmac
import os

from mcp.server.transport_security import TransportSecuritySettings

from .server import mcp

MIN_TOKEN_LENGTH = 32


class BearerAuth:
    """Authorization: Bearer <トークン> が合わない HTTP リクエストを 401 で断る(ASGI の外側の層)"""

    def __init__(self, app, token):
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":                       # 起動・終了の通知(lifespan)などはそのまま通す
            return await self.app(scope, receive, send)
        if scope["path"] == "/healthz":
            return await self._reply(send, 200, b"ok")
        headers = dict(scope["headers"])
        given = headers.get(b"authorization", b"")
        if not (given.startswith(b"Bearer ") and hmac.compare_digest(given[7:], self.token)):
            return await self._reply(send, 401, b"unauthorized", [(b"www-authenticate", b"Bearer")])
        return await self.app(scope, receive, send)

    @staticmethod
    async def _reply(send, status, body, extra=()):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"text/plain"), (b"content-length", str(len(body)).encode()), *extra]})
        await send({"type": "http.response.body", "body": body})


def build_app():
    token = os.environ.get("HORSE_MCP_TOKEN", "").strip()
    if len(token) < MIN_TOKEN_LENGTH:
        raise SystemExit(f"HORSE_MCP_TOKEN が未設定か、短すぎます({MIN_TOKEN_LENGTH}文字以上)。例: openssl rand -hex 32")
    hosts = [h.strip() for h in os.environ.get("HORSE_MCP_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
    mcp.settings.transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[x for h in hosts for x in (h, f"{h}:*")],     # ポート付きの Host も許す
        allowed_origins=[],                                           # ブラウザからの接続は許さない
    )
    return BearerAuth(mcp.streamable_http_app(), token)


def serve():
    import uvicorn
    app = build_app()
    uvicorn.run(app, host=os.environ.get("HORSE_MCP_BIND", "0.0.0.0"), port=int(os.environ.get("HORSE_MCP_PORT", "8766")),
                log_level="info", proxy_headers=False)
