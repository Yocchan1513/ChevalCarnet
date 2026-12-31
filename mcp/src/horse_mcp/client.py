"""アプリの読み取り専用 API(/api/v1/)を呼ぶ。設定は環境変数か mcp/.env。"""
import os
from pathlib import Path

import httpx

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
TIMEOUT = 15


class ApiError(Exception):
    """Claude にそのまま見せる、日本語の説明付きのエラー"""


def load_env(path=ENV_FILE):
    """mcp/.env があれば読む(環境変数が先に設定されていれば、そちらを使う)"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():   # Windows のメモ帳で保存した BOM 付き・CRLF も読む
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


class ApiClient:
    def __init__(self, base_url=None, token=None, transport=None):
        self.base_url = (base_url or os.environ.get("HORSE_API_URL", "")).rstrip("/")
        self.token = token or os.environ.get("HORSE_API_TOKEN", "")
        self.transport = transport

    def get(self, path, params=None):
        if not self.base_url or not self.token:
            raise ApiError("HORSE_API_URL と HORSE_API_TOKEN が設定されていません(docs/mcp.md)。")
        params = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        try:
            with httpx.Client(base_url=self.base_url, timeout=TIMEOUT, transport=self.transport,
                              headers={"Authorization": f"Bearer {self.token}"}) as http:
                response = http.get(f"/api/v1/{path}", params=params)
        except httpx.TransportError as e:
            raise ApiError("アプリのサーバーにつながりません。家の LAN の外にいるか、サーバーが止まっている可能性があります"
                           f"({type(e).__name__})。") from e
        if response.status_code == 401:
            raise ApiError("トークンが無いか、正しくないか、取り消されています。アプリの「その他 → API トークン」で確かめてください。")
        if response.status_code == 403:
            raise ApiError("アプリが接続を断りました(家の LAN の外から、またはプロキシ経由の接続です)。")
        try:
            data = response.json()
        except ValueError:
            raise ApiError(f"アプリから思わない答えが返りました(HTTP {response.status_code})。") from None
        if response.status_code != 200:
            raise ApiError(data.get("error") or f"アプリでエラーが起きました(HTTP {response.status_code})。")
        return data
