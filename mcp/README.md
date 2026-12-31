# horse-mcp

ChevalCarnet(一口馬主の近況・収支管理アプリ)の読み取り専用 API を、Claude Desktop・Claude Code から使うための MCP サーバー。
家の中(LAN)だけで使う。動かし方は 2 通り。
設定と登録の手順は `../docs/mcp.md`。

## 手元で動かす(stdio)

Claude から起動される。使う Claude と同じ側に置く(Windows の Claude Desktop なら Windows のフォルダ、WSL の Claude Code なら WSL の中)。
`.venv` は OS ごとに別なので、両方で使うなら、このフォルダをそれぞれに置く。

```sh
uv sync --frozen        # 初回と更新の時(版は uv.lock で固定)
uv run horse-mcp        # Claude から起動されるコマンド(stdio)
uv run horse-mcp --check  # アプリにつながるかの確認
uv run pytest           # テスト(アプリにはつながない)
```

## サーバーで動かす(Streamable HTTP)

家の LAN の中の1台で常駐させ、Claude は URL(`http://<ホスト>:8766/mcp`)でつなぐ。つなぐ側の PC に、このフォルダも `.env` も要らない。

```sh
uv run horse-mcp --http   # HORSE_MCP_TOKEN が必須。設定は .env.example を見る
```

- つなぐ側は `Authorization: Bearer <HORSE_MCP_TOKEN>` を付ける(合わなければ 401)
- `HORSE_MCP_ALLOWED_HOSTS` にないホスト名でのアクセスは断る
- `/healthz` だけトークン不要(中身のない `ok`)。家の外には出さない
- `.env` の値・確かめ方・Claude Code と Claude Desktop(`mcp-remote`)への登録は `../docs/mcp.md` の「サーバーで動かす(HTTP)」。常駐のさせ方(systemd など)は、使う機械に合わせて用意する
