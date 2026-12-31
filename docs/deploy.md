# 置き方と手入れ

コマンドは、どれも `compose.yaml` のあるフォルダで打ちます。

## HTTPS

ログインの Cookie は HTTPS の時だけ保存されるので、`http://` ではログインできません。スマホの通知(Web Push)にも HTTPS が要ります。
付属の Caddy は、`.env` の `SITE_HOST` の名前によって証明書を変えます。

| `SITE_HOST` | 証明書 | 向いている使い方 |
|---|---|---|
| `localhost` | Caddy が自分で作る(警告が出る) | その PC だけで試す |
| `horse.home.arpa`・`horse.internal` など | 同上 | 家の中だけ。家の DNS か各端末の hosts で、その名前をサーバーのIPに向ける |
| 自分のドメインの名前(`horse.example.com`) | Let's Encrypt(警告なし) | 証明書を取る時に、インターネットから 80 か 443 番に届く必要がある |

- **IP アドレスは使えません**(`https://192.0.2.10` では証明書を選べないため)。名前を付けてください
- **自分で作る証明書の警告を消す**: Caddy の認証局の証明書を取り出し、使う端末に「信頼する証明書」として入れます。iPhone の Web Push は、これをしないと使えません

  ```sh
  docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt ./caddy-root.crt
  ```

- **自分のドメインで、外に公開したくない時**: すでに使っているリバースプロキシで DNS を使って証明書を取るか、Tailscale の `tailscale serve` などを使い、次の「すでにリバースプロキシがある時」の形にします

`SITE_HOST` を変えたら `docker compose up -d` を打ちます。

### すでにリバースプロキシがある時

1. もう動かしているなら、**先に** `docker compose down` で止める(あとから止めると、付属の Caddy が残る)。
   `.env` の `COMPOSE_PROFILES=caddy` を `COMPOSE_PROFILES=` にする
2. `compose.override.yaml` を作り、同じ機械のプロキシからつなげるようにする(Git には入らない):

   ```yaml
   services:
     web:
       ports:
         - "127.0.0.1:8000:8000"
   ```

3. プロキシで HTTPS を受け、`http://127.0.0.1:8000` に渡す。`Host`・`X-Forwarded-For`・`X-Forwarded-Proto` を付ける
   (Caddy は何もしなくても付く。nginx は `proxy_set_header` で付ける)

4. `docker compose up -d` を打つ

プロキシが2段以上なら、同じファイルの `web` に `environment: {TRUSTED_PROXY_COUNT: "2"}` を足します。
この数が実際と違うと、接続元を偽ってログインのロックを避けられることがあります。合っていなければ、ホームに注意が出ます。
8000 番を `127.0.0.1` 以外に開かないでください。

## 更新

```sh
docker compose exec -T web python manage.py backup_db        # 先にバックアップ
git pull --ff-only
GIT_COMMIT=$(git rev-parse --short HEAD) docker compose up -d --build
docker compose ps                                            # web が healthy になる
```

上げる前に `CHANGELOG.md` を見てください。**1つ目の数字が変わる版は、手でする作業があります。**
データベースの形は起動の時に自動で変わります。前の版に戻す時は、上げる前のバックアップに戻してください。

## バックアップ

| 種類 | 中身 | 場所 |
|---|---|---|
| 毎日 03:00 の自動 | データベースだけ(30世代) | `data/backups/` |
| 画面の「その他 → バックアップ」 | 全部(写真・請求書の原本を含む ZIP) | ダウンロードした先 |
| S3 互換ストレージ(任意) | 全部の ZIP(毎日。30世代) | `.env` の `S3_…` の4つを入れると送る |

- **動いている間に `data/db.sqlite3` だけをコピーしない**でください。最近の変更が抜けます。手で取る時は `backup_db` を使います
- ZIP には氏名やお金の記録が入ります。置き場所に気をつけてください
- ZIP に入らないもの: ログインのユーザー、API トークン、アプリの端末、Web Push の登録、Discord の Webhook URL

### 戻す

**全部を戻す**: 新しく動かしたアプリにログインし、「その他 → バックアップ → 復元」で ZIP を選びます。今のデータはすべて置き換わります(直前のデータベースは `data/backups/` に残ります)。

**データベースだけを戻す**(`YYYYMMDD` は戻す日):

```sh
docker compose down
mkdir data/before-restore
mv data/db.sqlite3* data/before-restore/                     # -wal・-shm も一緒によける(残すと壊れる)
cp data/backups/db-YYYYMMDD.sqlite3 data/db.sqlite3
docker compose up -d
```

## ログイン

- **パスワードを忘れた**: `docker compose exec web python manage.py changepassword <ユーザー名>`
- **間違えすぎて入れない**: 5回間違えると30分止まります。すぐ解除するには `docker compose exec -T web python manage.py axes_reset`
- **確認コードが見つからない**: `docker compose logs web | grep -A2 確認コード`。ユーザーが1人でもいれば、最初のユーザーを作る画面は出ません

## 任意の設定

どれも `.env` に入れて `docker compose up -d` を打つと動きます。入れなければ何もしません。

- **クラブから届くメールの知らせ**(`MAIL_IMAP_…`): メールの受信箱を見て、クラブからのメールを Discord で知らせます。読むだけで、既読にも削除にもしません。
  パスワードはメールの「アプリパスワード」を使い、クラブの画面で差出人のアドレスを入れます。確かめる: `docker compose exec -T web python manage.py check_mail --check`
- **Paperless-ngx からの取り込み**(`PAPERLESS_…`): 「請求書」の種類の書類を読み、下書きにします(確定はしません)。クラブの画面で「Paperless の発信元」を入れます。
  確かめる: `docker compose exec -T web python manage.py import_paperless_invoices --check`
- **外からの見張り**: `https://<SITE_HOST>/healthz`(アプリ)と `/healthz/scheduler`(定期処理)が、正常なら 200 を返します。ログインは要りません

## 困った時

まず `docker compose ps` と `docker compose logs --tail=50 web` を見てください。

| 出る文・様子 | 直し方 |
|---|---|
| 「データの置き場に書き込めないので、起動しません」 | `data/` の持ち主が違います。ログに出るコマンドを打ちます。`id -u` が 1000 でなければ、`.env` の `APP_UID`・`APP_GID` も合わせます |
| `DJANGO_SECRET_KEY` の注意が出て起動しない | `.env` に長い乱数を入れます |
| ログインしても、またログイン画面に戻る | `http://` で開いています。`https://` で開きます |
| Bad Request (400) | 開いた名前が `SITE_HOST` と違います |
| CSRF の検証に失敗した | 同じく `SITE_HOST` を確かめます。自前のプロキシなら `X-Forwarded-Proto` を付けているかも |
| 80・443 番がもう使われている | すでにあるプロキシを使います(上の「すでにリバースプロキシがある時」) |
| 請求書が「要確認」ばかりになる | できればクラブのサイトからダウンロードした PDF を使います。紙はスキャナーで 300dpi。写真は、明るい所で請求書の全体が入るように |
| 毎朝 08:00 の「動いています」が来ない | `docker compose logs --tail=50 scheduler` を見ます |
