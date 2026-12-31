"""MCP サーバーの道具。アプリの API は偽物に差し替える(架空の値だけ)。"""
import json

import httpx
import pytest

from horse_mcp import server
from horse_mcp.client import ApiClient, ApiError

HORSES = [{"id": 1, "name": "ミナトノヒカリ"}, {"id": 2, "name": "ミナトノユメ"}, {"id": 3, "name": "ソラノカナタ"}]


def fake(handler):
    server.api = ApiClient("http://api.test", "hwc_test", transport=httpx.MockTransport(handler))


@pytest.fixture
def calls():
    seen = []

    def handler(request):
        seen.append(request)
        path = request.url.path.removeprefix("/api/v1/")
        if request.headers["Authorization"] != "Bearer hwc_test":
            return httpx.Response(401, json={"error": "x"})
        if path == "horses":
            return httpx.Response(200, json={"status": request.url.params["status"], "count": 3, "horses": HORSES})
        if path == "horses/3/summary":
            return httpx.Response(200, json={"markdown": "# ソラノカナタ\n本文"})
        if path == "reports":
            return httpx.Response(200, json={"total": 1, "reports": [{"date": "2026-10-01"}], "params": dict(request.url.params)})
        if path in ("horses/1/weights", "horses/1/races", "horses/1/status-changes", "horses/1/training", "info"):
            return httpx.Response(200, json={"path": path, "params": dict(request.url.params)})
        return httpx.Response(404, json={"error": "その馬はいません。"})
    fake(handler)
    return seen


def test_resolve_by_name_part_or_id(calls):
    assert server.resolve_horse("ソラノ")["id"] == 3
    assert server.resolve_horse("ミナトノヒカリ")["id"] == 1
    assert server.resolve_horse("２")["id"] == 2              # 全角の数字も ID として読む
    assert server.resolve_horse("3")["name"] == "ソラノカナタ"
    with pytest.raises(ApiError, match="複数"):
        server.resolve_horse("ミナトノ")
    with pytest.raises(ApiError, match="見つかりません。候補: ミナトノヒカリ"):
        server.resolve_horse("アオバトン")


def test_tools_call_the_right_api_and_add_time(calls):
    assert "取得日時" in server.get_info()
    assert server.list_horses("retired")["status"] == "retired"
    text = server.get_horse_summary("ソラノ", "all")
    assert text.startswith("(取得日時: ") and "# ソラノカナタ" in text
    data = server.search_reports(horse="ヒカリ", query="坂路 調整", date_from="2026-10-01", limit=5)
    assert data["params"] == {"horse": "1", "q": "坂路 調整", "from": "2026-10-01", "limit": "5", "offset": "0"}
    assert server.get_weights("ヒカリ")["path"] == "horses/1/weights"
    assert server.get_races("ヒカリ", "plan")["params"] == {"kind": "plan"}
    assert server.get_status_history("1")["path"] == "horses/1/status-changes"
    assert server.get_training("ヒカリ")["params"] == {}                                  # 既定は追い切りだけ
    assert server.get_training("ヒカリ", date_from="2026-10-01", date_to="2026-10-31", include_light=True)["params"] == {
        "from": "2026-10-01", "to": "2026-10-31", "light": "1"}
    assert all(r.method == "GET" for r in calls)


def test_errors_are_explained_in_japanese():
    def down(request):
        raise httpx.ConnectError("no route")
    fake(down)
    with pytest.raises(ApiError, match="つながりません"):
        server.get_info()
    fake(lambda r: httpx.Response(401, json={"error": "x"}))
    with pytest.raises(ApiError, match="トークン"):
        server.get_info()
    fake(lambda r: httpx.Response(403, json={"error": "x"}))
    with pytest.raises(ApiError, match="LAN の外"):
        server.get_info()
    server.api = ApiClient("", "")
    with pytest.raises(ApiError, match="設定されていません"):
        server.get_info()


def test_env_file(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("# メモ\nHORSE_API_URL=http://192.0.2.10:8765\nHORSE_API_TOKEN=hwc_x\n", encoding="utf-8")
    monkeypatch.delenv("HORSE_API_URL", raising=False)
    monkeypatch.setenv("HORSE_API_TOKEN", "hwc_from_env")
    from horse_mcp.client import load_env
    load_env(path)
    client = ApiClient()
    assert (client.base_url, client.token) == ("http://192.0.2.10:8765", "hwc_from_env")


def test_env_file_saved_by_windows_notepad(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_bytes("﻿HORSE_API_URL=http://192.0.2.10:8765\r\nHORSE_API_TOKEN=hwc_x\r\n".encode("utf-8"))
    monkeypatch.delenv("HORSE_API_URL", raising=False)
    monkeypatch.delenv("HORSE_API_TOKEN", raising=False)
    from horse_mcp.client import load_env
    load_env(path)
    client = ApiClient()
    assert (client.base_url, client.token) == ("http://192.0.2.10:8765", "hwc_x")


def test_all_tools_are_read_only():
    import asyncio
    tools = asyncio.run(server.mcp.list_tools())
    assert sorted(t.name for t in tools) == sorted(["get_info", "list_horses", "get_horse_summary", "search_reports", "get_weights",
                                                     "get_races", "get_status_history", "get_training"])
    assert all(t.annotations.readOnlyHint for t in tools)
    assert all(t.description for t in tools)


def test_check_command(calls, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["horse-mcp", "--check"])
    monkeypatch.setattr(server, "load_env", lambda: None)
    monkeypatch.setattr(server.api, "__init__", lambda: None)
    server.api.get = lambda path, params=None: {"version": "v1.1.0(abc・2026/11/04 10:00)", "latest_report_date": "2026-11-03", "horses": {"all": 7}}
    server.main()
    assert capsys.readouterr().out.startswith("OK: v1.1.0")
