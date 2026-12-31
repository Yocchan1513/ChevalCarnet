# Claude から読む(API と MCP サーバー。任意)

Claude Desktop・Claude Code から、近況・馬体重・レース・調教時計を読めるようにします。使わなければ、何もしなくてかまいません。

- 読むだけです。お金の記録・愛馬番号・持口・自分用メモ・写真は出しません(出す項目は `api/views.py` に1つずつ書いてあります)
- **近況の本文はそのまま Claude に渡り、外のサービスに送られます。** 本文やステータスの「理由」に、出したくないことを書かないでください
- 暗号化していない HTTP なので、**家の LAN の中だけ**で使います。ルーターで転送したり、トンネルで公開したりしないでください

## 1. API を動かす

`.env` で `api` を足し、API を開くアドレスを決めます。アドレスはサーバーの LAN 側のIPです(下の例は架空)。

```
COMPOSE_PROFILES=caddy,api
API_BIND=192.0.2.10
```

```sh
docker compose up -d
curl http://192.0.2.10:8765/healthz        # ok
```

同じ機械の中からだけ使うなら、`API_BIND` は書かなくてかまいません(`http://127.0.0.1:8765`)。

## 2. トークンを発行する

画面の「その他 → API トークン」で名前を入れ、「読む」の範囲で発行します。**トークンはその画面でしか表示されません。**
取り消しも同じ画面で行います。トークンはバックアップの ZIP には入らないので、復元したら発行し直します。

## 3. MCP サーバーを用意する

Claude を使う PC に [uv](https://docs.astral.sh/uv/) を入れ、このリポジトリの `mcp/` を置きます。

```sh
cd mcp
cp .env.example .env          # HORSE_API_URL と HORSE_API_TOKEN を入れる
uv sync --frozen
uv run horse-mcp --check      # 「OK: v…」と出ればつながっている
```

`HORSE_API_URL` は名前ではなくIPで書きます(`http://192.0.2.10:8765`)。

## 4. Claude に登録する

Claude Code では次のコマンドを打ちます。

```sh
claude mcp add horse --scope user -- uv --directory /path/to/chevalcarnet/mcp run horse-mcp
```

Claude Desktop では、「設定 → 開発者 → 構成を編集」で開くファイルに次の内容を足し、Claude Desktop を完全に終了して起動し直します
(Windows では、フォルダの区切りを `C:\\Users\\…` のように2つ重ねます)。

```json
{
  "mcpServers": {
    "horse": {
      "command": "uv",
      "args": ["--directory", "/path/to/chevalcarnet/mcp", "run", "horse-mcp"]
    }
  }
}
```

PC ごとに置く代わりに、LAN の中の1台で `uv run horse-mcp --http` を動かし続け、URL でつなぐこともできます(`mcp/README.md`)。

## 道具の一覧

| 道具 | 返すもの |
|---|---|
| `get_info` | アプリのバージョン、近況の最新の日付、馬の頭数 |
| `list_horses` | 馬の一覧 |
| `get_horse_summary` | 1頭ぶんのまとめ(基本情報・馬体重・近況・レース) |
| `search_reports` | 近況の本文の検索 |
| `get_weights` | 馬体重の記録と増え方 |
| `get_races` | 出走予定と結果 |
| `get_training` | 調教時計 |
| `get_status_history` | ステータスの移り変わり |

## 困った時

| 出る文 | 直し方 |
|---|---|
| つながりません | PC が LAN の外か、`api` が動いていません(`docker compose ps`)。`API_BIND` のIPも確かめます |
| トークンが無いか、正しくない | `mcp/.env` のトークンを、発行し直したものに替えます |
| 接続を断りました | 接続元が `API_ALLOWED_NETWORKS` の外か、プロキシを通っています |
| HTTP 400 | `HORSE_API_URL` のIPが `API_BIND` と違います |
