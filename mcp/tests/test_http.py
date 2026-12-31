"""HTTP 起動(サーバー用)。トークンの確認、Host の確認、MCP の呼び出しまで。アプリの API は偽物(架空の値だけ)。"""
import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from horse_mcp import http_app, server
from horse_mcp.client import ApiClient

TOKEN = "t" * 40


@pytest.fixture
def live(monkeypatch):
    """本物の HTTP サーバーを一時的に立てる(アプリの API だけ偽物)"""
    monkeypatch.setenv("HORSE_MCP_TOKEN", TOKEN)
    monkeypatch.setenv("HORSE_MCP_ALLOWED_HOSTS", "horse.test,127.0.0.1")
    monkeypatch.setattr(server.mcp, "_session_manager", None)      # 本番では起動は 1 回だけ。テストでは毎回作り直す

    def api(request):
        path = request.url.path.removeprefix("/api/v1/")
        return httpx.Response(200, json={"path": path, "horses": [{"id": 1, "name": "ミナトノヒカリ"}], "count": 1, "status": "active"})
    server.api = ApiClient("http://api.test", "hwc_test", transport=httpx.MockTransport(api))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(http_app.build_app(), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(5)


def test_token_is_required(live):
    assert httpx.get(f"{live}/healthz").text == "ok"                                   # 監視用。トークン不要
    assert httpx.post(f"{live}/mcp", json={}).status_code == 401                       # トークンなし
    assert httpx.post(f"{live}/mcp", json={}, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert httpx.post(f"{live}/mcp", json={}, headers={"Authorization": f"Basic {TOKEN}"}).status_code == 401


def test_unlisted_host_is_refused(live):
    r = httpx.post(f"{live}/mcp", json={}, headers={"Authorization": f"Bearer {TOKEN}", "Host": "evil.example"})
    assert r.status_code in (400, 421)                                                 # 許可していない Host


def test_tools_work_over_http(live):
    async def run():
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}) as http, \
                streamable_http_client(f"{live}/mcp", http_client=http) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                names = {t.name for t in (await session.list_tools()).tools}
                result = await session.call_tool("list_horses", {"status": "all"})
                return names, result
    names, result = asyncio.run(run())
    assert {"list_horses", "get_horse_summary", "search_reports", "get_races"} <= names
    assert not result.isError and "ミナトノヒカリ" in result.content[0].text


def test_short_or_missing_token_is_refused(monkeypatch):
    monkeypatch.delenv("HORSE_MCP_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        http_app.build_app()
    monkeypatch.setenv("HORSE_MCP_TOKEN", "short")
    with pytest.raises(SystemExit):
        http_app.build_app()
