"""MCP サーバー本体。道具(ツール)はすべて読むだけ。

    uv run horse-mcp            # stdio で動く(Claude Desktop・Claude Code から起動される)
    uv run horse-mcp --check    # アプリにつながるかの確認
    uv run horse-mcp --http     # サーバーで常駐させる(Streamable HTTP。設定は http_app.py)
"""
import sys
import unicodedata
from datetime import datetime
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .client import ApiClient, ApiError, load_env

INSTRUCTIONS = """一口馬主の出資馬の近況・馬体重・レース・調教時計・ステータスを、自分のアプリから読む道具です(読むだけ)。
馬は名前(一部でも可)か ID で指定します。答えには、道具の結果の「取得日時」と、データの最新の日付を添えてください。
お金・会員番号・自分用メモは、この道具からは得られません。"""

mcp = FastMCP("horse", instructions=INSTRUCTIONS)
READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
api = ApiClient()      # テストでは差し替える


def _now():
    return datetime.now().astimezone().strftime("%Y/%m/%d %H:%M")


def _norm(text):
    return unicodedata.normalize("NFKC", text or "").casefold().replace(" ", "").replace("　", "")


def resolve_horse(horse):
    """名前(一部でも可)か ID から、1頭に決める。決まらない時は、候補を添えたエラー"""
    horse = str(horse or "").strip()
    if not horse:
        raise ApiError("馬を指定してください(名前か ID)。")
    horses = api.get("horses", {"status": "all"})["horses"]
    if horse.isdigit():
        found = [h for h in horses if h["id"] == int(horse)]
    else:
        key = _norm(horse)
        found = ([h for h in horses if _norm(h["name"]) == key] or [h for h in horses if _norm(h["name"]).startswith(key)]
                 or [h for h in horses if key in _norm(h["name"])])
    if len(found) == 1:
        return found[0]
    names = "、".join(h["name"] for h in (found or horses))
    raise ApiError(f"「{horse}」に当たる馬が{'複数' if found else '見つかりません'}。候補: {names}")


def _with_time(data):
    return {"取得日時": _now(), **data}


@mcp.tool(annotations=READ_ONLY)
def get_info() -> dict:
    """アプリの版、サーバーの時刻、データの最新の日付(近況のいちばん新しい日付)、馬の頭数。"""
    return _with_time(api.get("info"))


@mcp.tool(annotations=READ_ONLY)
def list_horses(status: Literal["active", "retired", "all"] = "active") -> dict:
    """馬の一覧。status: active=現役(既定)、retired=現役でない(引退・出資終了)、all=すべて。
    各馬の ID・馬名・性別・年齢・ステータス・在厩地・厩舎・クラブ・最新の近況の日付・最新の馬体重を返す。"""
    return _with_time(api.get("horses", {"status": status}))


@mcp.tool(annotations=READ_ONLY)
def get_horse_summary(horse: str, range: Literal["5", "10", "all", "since"] = "5", since: str | None = None) -> str:
    """1頭ぶんのまとめ(Markdown)。基本情報・馬体重の直近3回・近況(本文の全文)・レースの記録。
    range: 近況の範囲(5=直近5件、10=直近10件、all=全部、since=この日付以降)。since は 2026-10-15 の形。"""
    h = resolve_horse(horse)
    data = api.get(f"horses/{h['id']}/summary", {"range": range, "since": since})
    return f"(取得日時: {_now()})\n\n{data['markdown']}"


@mcp.tool(annotations=READ_ONLY)
def search_reports(horse: str | None = None, date_from: str | None = None, date_to: str | None = None, query: str | None = None,
                   kind: str | None = None, limit: int = 20, offset: int = 0) -> dict:
    """近況の検索。新しい順。horse: 馬名か ID(省略で全頭)。date_from・date_to: 2026-10-15 の形。
    query: 本文と在厩場所の言葉(空白で区切ると、すべてを含むもの。全角・半角の違いは問わない)。
    kind: 週報・月報・調教時計・レース結果・写真・その他。limit は最大100。total が全部の件数。"""
    horse_id = resolve_horse(horse)["id"] if horse else None
    return _with_time(api.get("reports", {"horse": horse_id, "from": date_from, "to": date_to, "q": query, "kind": kind,
                                          "limit": limit, "offset": offset}))


@mcp.tool(annotations=READ_ONLY)
def get_weights(horse: str) -> dict:
    """馬体重の記録(日付・月齢・kg・出どころ・要確認の印・1か月あたりの増え方・ならした線)と、直近3回のまとめ。
    needs_check が空でない値は、確認していない怪しい値。"""
    return _with_time(api.get(f"horses/{resolve_horse(horse)['id']}/weights"))


@mcp.tool(annotations=READ_ONLY)
def get_races(horse: str, kind: Literal["all", "plan", "result"] = "all") -> dict:
    """出走予定と結果。距離・馬場・騎手・着順・タイム・上がり3F・通過順・当日の馬体重と増減など。kind: all・plan・result。
    予定には plan_status(予定・出走・回避・除外)が付く。回避・除外の予定も記録として残っている。"""
    return _with_time(api.get(f"horses/{resolve_horse(horse)['id']}/races", {"kind": kind}))


@mcp.tool(annotations=READ_ONLY)
def get_training(horse: str, date_from: str | None = None, date_to: str | None = None, include_light: bool = False) -> dict:
    """調教時計(日付の古い順)。日付・追い切り/乗り込み・コース・時計の並び・全体時計(何ハロンか)・3F・ラスト1F・騎乗者・強さ・併せ。
    既定は追い切りだけ。include_light=True で乗り込み(追い切りでない時計)も。date_from・date_to: 2026-10-15 の形。
    コースが違う時計(坂路とウッドなど)は比べられない。needs_check が空でない時計は、確認していない怪しい値。"""
    return _with_time(api.get(f"horses/{resolve_horse(horse)['id']}/training",
                              {"from": date_from, "to": date_to, "light": "1" if include_light else None}))


@mcp.tool(annotations=READ_ONLY)
def get_status_history(horse: str) -> dict:
    """ステータスの移り変わり(日付・変更前・変更後・理由・月齢)と、今のステータス。"""
    return _with_time(api.get(f"horses/{resolve_horse(horse)['id']}/status-changes"))


def main():
    load_env()
    api.__init__()          # 読んだ設定を反映する
    if "--check" in sys.argv:
        # つながるかの確認(Claude に登録する前に、コマンドプロンプトで使う)
        try:
            info = api.get("info")
        except ApiError as e:
            print(f"NG: {e}")
            sys.exit(1)
        print(f"OK: {info['version']} / 近況の最新 {str(info['latest_report_date']).replace('-', '/')} / 馬 {info['horses']['all']}頭")
        return
    if "--http" in sys.argv:
        from .http_app import serve
        serve()
        return
    mcp.run()


if __name__ == "__main__":
    main()
