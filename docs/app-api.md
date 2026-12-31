# ChevalCarnet アプリ(iOS・Android)用 API 仕様書

一口馬主の近況・収支管理アプリ ChevalCarnet(自分1人用)の、ネイティブアプリから使う API の仕様です。
**アプリを作る人(別の Claude Code)は、この1枚だけで作れます**。サーバー側のコードを読む必要はありません。
API の版は 1、サーバーは v1.24.0 から。例に出てくるクラブ・馬・金額はすべて架空です。

目次: 1 できること / 2 つなぎ方 / 3 QRコードログイン / 4 共通の決まり / 5 型 / 6 入口の一覧 / 7 画面の案 / 8 アプリ側で守ること / 9 開発のしかた / 10 サーバー側のメモ

## 1. できること・できないこと

| | アプリでできる | Web(PWA)で行う |
|---|---|---|
| 見る | ホーム、馬、歩み、近況、写真、レース、馬体重、調教時計、予定・お知らせ、確認が必要なもの | クラブのメール、馬体重の比べ、AI用ページ、CSV |
| お金 | 請求書と明細、年間の収支、支払いの見通し(**見るだけ**) | 入力、確定、原本の表示と読み取り、賞金・定額費用の登録、回収率の集計 |
| 書く | 近況の登録・編集、写真の追加、クラブの確認済み、馬の「更新なし」、馬体重の手入力、⚠ の「確認した」、予定の完了 | 馬・クラブ・レース・予定の登録と編集、近況のまとめて登録、**削除すべて** |
| 通知 | なし | Discord と Web Push(今までどおり) |

できない操作は、`web_url` を外部ブラウザで開いて Web に任せます(Web のログインは別。アプリのトークンでは Web に入れない)。

## 2. つなぎ方

- 入口は `<server>/app/v1/`。`<server>` はログインのQRコードに入っている(例: `https://horse.example.com`)。**アプリに固定で書かない**
- サーバーは**インターネットに公開しない**前提。家の Wi-Fi か、VPN(Tailscale など)でつないだ端末からだけ届く。
  届かない時は「サーバーにつながりません。家の外では VPN をオンにしてください」と出す(ログアウトはしない)
- 本番は HTTPS だけ。HTTP は開発用サーバーだけで、開発ビルドでだけ許す
- 読み書きの待ち時間の上限の目安: ふつう 15秒、写真の送信 60秒

## 3. QRコードログイン

パスワードはアプリに入れません。ログイン済みの Web 画面でQRコードを出し、アプリがそれを読みます。

```
Web(ログイン済み)            アプリ                         サーバー
「その他 → アプリの端末」
「QRコードを出す」 ─────────────────────────────→ コードを作る(5分・1回だけ)
QRコードを表示  ──→ カメラで読む
                     POST /app/v1/login {code, …} ─────→ コードを使用済みにして
                     ←──────── {token, device} ───────── 端末のトークンを発行
「〇〇がログインしました」    token を安全な場所に保存
```

QRコードの中身(文字):

```
chevalcarnet://login?v=1&server=https%3A%2F%2Fhorse.example.com&code=<43文字の英数字・-・_>
```

アプリの読み方:

1. **アプリの中のカメラ画面**で読む。スキームが `chevalcarnet`、ホストが `login` でなければ「ChevalCarnet のQRコードではありません」
2. `v` が `1` でなければ「アプリを更新してください」
3. `server` と `code` を URL デコードして取り出す。`server` が `https://` で始まらなければ断る(開発ビルドは `http://` も可)
4. 接続先のホスト名を画面に見せ、押したら `POST <server>/app/v1/login` を送る
5. 成功したら `token` と `server` を保存する

- **`chevalcarnet://` を OS に登録しない**(ディープリンクにしない)。同じスキームを登録した別のアプリに、ログインのコードが渡るのを防ぐため。
  OS 標準のカメラで読んでも開かなくてよい
- アプリと Web が同じ端末の時は画面のQRコードを撮れないので、「コードを貼り付ける」の欄も置く。
  Web の画面の「この端末のアプリでログインする」でコピーした文字(上と同じ形)を、同じ手順で読む。クリップボードを勝手に読まない(貼り付けはユーザーが行う)
- コードは5分・1回だけ。Web で新しいQRコードを出すと前のものは使えなくなる。使えない時は `invalid_code` が返る
- 入力の誤り(`invalid`)ではコードは使用済みにならない。**送信のあと答えを受け取れなかった時は、コードが使用済みのことがある**ので、もう一度QRコードを出してもらう

トークン:

- `cca_` で始まる文字。1台に1つ。以後のすべての要求に `Authorization: Bearer <token>` を付ける
- 期限は「最後に使ってから90日」。使っている間は延びる。更新用のトークンは無い
- サーバーに残るのはハッシュだけなので、なくしたらログインし直す
- Web の「アプリの端末」でログアウトさせると、すぐ使えなくなる
- **どの入口でも 401 が返ったら、保存したトークンを消してログイン画面へ**(下書きは残す)
- ログインすると、サーバーから Discord・Web Push に「アプリにログインしました」と知らせる

## 4. 共通の決まり

### 要求

- 本文は JSON(`Content-Type: application/json`)。写真の追加だけ `multipart/form-data`。JSON の本文は約2.5MBまで
- 知らない項目・型の違う項目を送ると 400(黙って捨てない)。数字は数、真偽は `true`/`false` で送る。`null` は「空にする」
- 付けるヘッダー:
  - `Authorization: Bearer <token>`(`ping` と `login` のほか、写真の画像も含めてすべて)
  - `X-App-Version: 1.0.0`(任意。Web の端末の一覧に出る)
  - `Idempotency-Key`(書き込みの時。下)

### 値の形

| もの | 形 |
|---|---|
| 日付 | `"2026-10-15"`(日本時間の日付) |
| 日時 | `"2026-10-15T18:30:00+09:00"` |
| 月 | `"2026-10"` |
| 金額 | 円の整数。マイナスもある |
| 無い値 | 数・日付・オブジェクトは `null`、文字は `""`(型に `| null` と書いたものは `null`) |

- 「今日」は日本時間で決める(`home` の `today` を使う)
- 画面での書き方は Web とそろえる: 金額「¥12,345」、日付「2026/10/15」、月「2026/10」。
  曜日「2026/10/15 (木)」を付けるのは、レースの日付・予定・近況の見出しだけ
- 答えには**あとから項目が増えることがある**。知らない項目は無視する。知らない `kind`・`status`・`tone` が来ても落ちないようにする
- 今のアプリが動かなくなる変え方をする時は、`/app/v2/` を足す

### 一覧のページ送り

`limit`(件数。最大100)と `offset`(何件目から。0 から)で送り、`{total, offset, limit, items}` が返る。`offset + items.length < total` なら続きがある。

### エラー

```json
{"error": {"code": "invalid", "message": "日付を正しく入力してください。", "fields": {"date": ["日付を正しく入力してください。"]}}}
```

`message` は日本語で、そのまま画面に出してよい。判断には `code` を使う。`fields` は入力の誤りの時だけで、項目名は送った名前と同じ。

| 状態 | code | 意味 | アプリの動き |
|---|---|---|---|
| 400 | `invalid` | 送った値の誤り | `fields` を欄の下に出す |
| 400 | `invalid_code` | QRコードが期限切れ・使用済み | 出し直してもらう |
| 400 | `key_reused` | 同じ `Idempotency-Key` を別の入口で使った | アプリの不具合。新しいキーで送る |
| 401 | `unauthorized` | トークンが無い・切れた・ログアウトさせられた | トークンを消してログイン画面へ |
| 404 | `not_found` | 無い(Web で消した時も) | 一覧を読み直す |
| 405 | `method_not_allowed` | メソッドの誤り | アプリの不具合 |
| 409 | `in_progress` | 同じキーの送信を処理中 | 数秒待って同じキーで送り直す |
| 413 | `too_large` | 本文が大きすぎる | |
| 500 | `server_error` | サーバーの不具合 | 「時間をおいて」と出す |

サーバーの手前(Caddy)が返す 413・502・503 などは JSON でないことがある。JSON として読めなければ、状態の番号だけで判断する。

### 送り直し(Idempotency-Key)

電波が切れると「送ったのに答えが来ない」ことがある。近況や写真が2件にならないよう、**書き込み(POST・PATCH)には必ず** `Idempotency-Key` を付ける。

- 値は送信1回ごとの UUID。**同じ内容を送り直す時は同じキー**、内容を変えたら新しいキー
- 済んでいれば、サーバーは処理をせずに前と同じ答えを返す(ヘッダー `Idempotent-Replayed: true`)
- 400 などで失敗した時はキーは残らない。直して、同じキーでも新しいキーでも送れる
- 覚えているのは7日間。`login` では使わない
- まれに(サーバーが処理の途中で落ちた時)、5分たってからの送り直しで2件になることがある

## 5. 型

TypeScript の書き方で書く(アプリの言語は何でもよい)。

```ts
type Club = { id: number; name: string; short_name: string; color: string }   // short_name は略称(無ければクラブ名)。color は "#4C8DD6"
type HorseRef = { id: number; name: string }

type Horse = HorseRef & {
  club: Club; sex: string;                 // "牡" "牝" "セン" ""
  age: number | null; status: string; status_group: "prep" | "racing" | "rest" | "retired";   // 色分け用
  active: boolean;                         // 現役か
  location: string;                        // 在厩地
  stable: string; stable_planned: boolean; // 「栗東 見本厩舎」。planned なら「(入厩予定)」を添える
  race_class: string; latest_report_date: string | null;
  last_checked_at: string | null; days_since_check: number | null;   // null は一度も確認していない → 控えめに「未確認」
  stale: boolean;                          // 最終確認から stale_days 日以上 → ⚠ と赤
  photo: Photo | null;                     // いちばん新しい写真
  latest_weight: { date: string; kg: number; change: number | null; is_race: boolean; needs_check: string[] } | null
}

type HorseDetail = Horse & {
  record: { starts: number; wins: number; text: string };   // text は「1-0-0-1」(1着-2着-3着-着外。地方を含む)
  recruit_name: string; club_horse_no: string; coat: string; birth_date: string | null; birth_year: number | null;
  sire: string; dam: string; dam_sire: string; cross: string; breeder: string; rearing_farm: string;
  english_name: string; name_meaning: string; shares: number; total_shares: number | null;
  report_url: string | null; memo: string;
  next_outlook: Event | null;              // 次の見込み(検査・復帰・目標)
  counts: { reports: number; photos: number; races: number; weights: number; training: number }
}

type Photo = {
  id: number; horse_id: number; report_id: number | null;
  small: string; large: string; original: string;   // "/app/v1/photos/1/small?v=1"。<server> を前に付ける。取得にもトークンが要る
  width: number | null; height: number | null;      // 元の画像の大きさ(縦横比に使う)
  taken_on: string | null; taken_at: string;        // 撮影日・撮影場所
  source: "club" | "self"; caption: string          // クラブ提供・自分で撮影
}

type Report = {
  id: number; horse: HorseRef & { club: Club }; date: string; kind: string; location: string;
  body: string;                            // 改行は \n か \r\n。そのまま出す
  note: string;                            // 自分用メモ
  checked: boolean; weight_kg: number | null; photos: Photo[];
  youtube: { id: string; short: boolean }[];   // 本文の動画。サムネイルは https://i.ytimg.com/vi/<id>/hqdefault.jpg
  created_at: string
}

type Race = {
  id: number; horse: HorseRef; kind: "plan" | "result"; circuit: "jra" | "nar";   // 中央・地方
  date: string; name: string; venue: string;
  plan_status: string | null;              // 予定だけ: "予定" "出走" "回避" "除外"
  confirmed_on: string | null;             // 予定だけ: 出走が確定した日
  outcome: string | null;                  // 結果だけ: "完走" "競走中止" "失格" "出走取消" "競走除外" "開催中止"
  finish: number | null; result: string | null;   // result は表示用(着順の数字か、結果区分)
  surface: string; distance: number | null; going: string; weather: string; jockey: string;
  carried_weight: number | null; gate_number: number | null; horse_number: number | null; field_size: number | null;
  popularity: number | null; win_odds: number | null; time: string | null;   // "1:34.5"
  margin: string; last_3f: number | null; passing: string;
  weight_kg: number | null;
  weight_change: number | null;            // 前走との差。ホームの一覧では、手で入れた値だけ(馬のレース一覧では計算した値も)
  memo: string
}

type Weight = {
  id: number; date: string; months_old: number | null; kg: number; source: "report" | "race" | "manual";
  needs_check: string[];                   // 空でなければ ⚠(怪しい理由)。グラフに入れない
  monthly_change: number | null;           // 1か月あたりの増え方(kg)
  smooth: number | null;                   // ならした線(直近3回の平均)
  report_id: number | null; race_id: number | null;
  can_confirm: boolean                     // 「確認した」を出すか
}

type Training = {
  id: number; date: string; course: string; course_text: string;   // 坂路・ウッド・芝・ダート・ポリトラック・その他
  splits: string;                          // "52.8-38.4-25.1-12.6"
  workout: boolean;                        // true 追い切り / false 乗り込み
  total: { furlongs: number; seconds: number } | null; last_3f: number | null; last_1f: number | null;
  rider: string; strength: string; partner: string; source: "report" | "manual"; report_id: number | null;
  needs_check: string[]; can_confirm: boolean
}

type TimelineNode = {
  date: string; future: boolean;           // future は明日以降。並びの中で future が変わる所に「今日」の線を引く
  kind: string;                            // 出走予定・出走確定・出走結果・次走想定・放牧・帰厩・入厩・移動・写真・その他 など
  group: "race" | "move" | "photo" | "other"; tone: string;   // tone は色分け用: plan fixed result next away home photo other
  title: string; when: string | null;      // when があれば、日付の代わりにそれを出す(「2027年2月中旬」)
  lines: string[]; tags: string[]; source: string; photos: Photo[]
}

type Event = {
  id: number; kind: string;                // 期限 / 検査・復帰・目標 / お知らせ・休業・メンテ・募集
  group: "deadline" | "outlook" | "notice"; title: string;
  when: string;                            // 表示用。「2027/01/04 (月)」「2027年2月下旬」「2027/01/05 (火) 〜 2027/01/10 (日)」
  date: string; end_date: string | null;
  date_is_fixed: boolean;                  // false なら日が決まっていない。date と「あと◯日」を出さず、when だけを出す
  days_left: number | null;                // 「あと◯日」。0 は今日。マイナスは過ぎた
  ongoing: boolean;                        // お知らせの期間中
  overdue: boolean;                        // 過ぎたのに完了にしていない(お知らせのほか)
  horse: HorseRef | null; club: Club | null; memo: string; pinned: boolean; done: boolean
}

type Attention = {
  kind: string; title: string; detail: string;
  target: { type: "horse" | "report" | "event" | "invoice"; id: number } | null;   // アプリの中で開く先
  actions: { type: string; label: string; path: string; body: object }[];          // 押したら path に body を POST する
  web_url: string                          // Web で開く先(クラブの会員ページなど、外のサイトのこともある)
}

type Invoice = {
  id: number; club: Club; billing_month: string; issue_date: string | null; debit_date: string | null;
  status: "draft" | "confirmed"; paid: boolean;     // 下書き・確定、引落を確認したか
  billed_total: number; payout_total: number; carryover: number;   // 請求金額・お支払額(分配金)・前回繰越
  net_total: number                                 // 引落額(差引)
}
```

## 6. 入口の一覧

パスは `/app/v1` を省いて書く。`?` は省ける項目。

### 6-1. 接続とログイン

#### `GET /ping`

トークン不要。つながるかの確認。`{"app": "ChevalCarnet", "api_version": 1}`。`app` が違えば、別のサーバー。

#### `POST /login`

トークン不要。→ 201

```json
{"code": "<QRコードの code>", "device_name": "見本の電話", "platform": "ios", "app_version": "1.0.0"}
```

`device_name` は端末の名前(100字まで。Web の端末の一覧に出る)、`platform` は `ios` か `android`、`app_version` は任意。

```json
{"token": "cca_…", "device": {"id": 1, "name": "見本の電話", "platform": "ios", "created_at": "2026-12-30T21:41:06+09:00"}}
```

#### `POST /logout`

この端末のトークンを使えなくする。`{"ok": true}`。つながらなくても、端末の中のトークンは消してよい。

#### `GET /me`

起動した時に1回読む。トークンの確認と、選択肢・上限。

```json
{
  "device": {"id": 1, "name": "見本の電話", "platform": "ios", "created_at": "2026-12-30T21:41:06+09:00"},
  "server_version": "v1.24.0", "api_version": 1, "server_time": "2026-12-30T21:41:30+09:00",
  "web_url": "https://horse.example.com", "idle_logout_days": 90, "stale_days": 14,
  "report_kinds": ["週報", "月報", "調教時計", "レース結果", "写真", "その他"],
  "horse_statuses": [{"name": "育成中", "group": "prep"}, {"name": "出走済み", "group": "racing"}],
  "weight_kg": {"min": 200, "max": 800},
  "photo": {"max_mb": 15, "extensions": [".heic", ".heif", ".jpeg", ".jpg", ".png", ".webp"]}
}
```

近況の種類とステータスの選択肢は、アプリに書かずここから作る(`horse_statuses` は流れの順に全部入る)。

### 6-2. ホームと確認

#### `GET /home`

```ts
{
  today: string;
  check_clubs: (Club & { done: boolean; login_url: string | null; closed_label: string | null })[];   // 今日確認するクラブ。closed_label は「休業中」「メンテ中」
  missed_clubs: (Club & { date: string; login_url: string | null; closed_label: string | null })[];   // 昨日が確認日で、まだのクラブ
  attention_counts: { kind: string; count: number }[];   // 「確認が必要なもの」の種類ごとの件数。中身は GET /attention
  race_plans: Race[];                                    // 今日から来週の日曜まで
  race_results: Race[];                                  // ここ4日間
  events: Event[]                                        // 予定・お知らせ(7件まで)
}
```

#### `GET /attention`

`{count: number, items: Attention[]}`。Web のホームの「確認が必要なもの」と同じ。

`actions` は書かれたとおりに送ればよい(`path` は `/app/v1/` から始まる)。成功したら読み直す。今ある `type`:
`confirm_weight`・`confirm_training`(「確認した」)、`complete_event`(「完了にする」)。
候補の登録・請求書の確定などアプリでできないものは `actions` が空なので、「Web で開く」(`web_url`)を出す。
`kind` が「引落」「請求書」「返金」の `title`・`detail` には金額が入ることがある。

#### `GET /clubs`

`{items: (Club & {login_url: string | null, check_weekdays: number[], check_time: string, debit_day: number, memo: string})[]}`。`check_weekdays` は 0 が月曜、6 が日曜。

#### `POST /clubs/{id}/check`

確認日の「確認した」。`{"date"?: "2026-12-29"}`(省くと今日。昨日の分は `missed_clubs` の `date` を送る。これからの日付は 400)。
→ `{"club_id": 1, "date": "2026-12-29", "done": true}`。何度送ってもよい。取り消しは無い。

### 6-3. 馬

#### `GET /horses?status=&sort=`

`status`: `active`(現役。既定)・`all`。`sort`: `club`(クラブ順。既定)・`status`(ステータスの流れの順)。ページ送りは無い。

`{counts: {active: number, all: number}, items: Horse[]}`

#### `GET /horses/{id}`

`HorseDetail`

#### `POST /horses/{id}/checked`

「更新なし」。近況は登録せず、最終確認だけを今にする。本文は不要。→ `{"horse_id": 1, "last_checked_at": "…"}`

#### `GET /horses/{id}/timeline?group=&order=`

歩み。`group`: `all`(既定)・`race`・`move`・`photo`・`other`。`order`: `new`(既定)・`old`。

`{today: string, items: TimelineNode[]}`。写真は、添えられるものが全部入る(1行に出すのは3枚くらいにして、残りは「ほかN枚」)。

#### `GET /horses/{id}/photos?limit=&offset=`

ページ送り(既定60)の `Photo[]`。撮影日の新しい順。

#### `POST /horses/{id}/photos`

`multipart/form-data` で**1枚ずつ**。→ 201 `Photo`

| 項目 | |
|---|---|
| `photo` | 画像ファイル。ファイル名に拡張子を付ける(`me` の `photo.extensions`)。`photo.max_mb` MB まで |
| `report_id`? | 添える近況(この馬のもの) |
| `taken_on`? | 撮影日 `2026-10-15` |
| `taken_at`? | 撮影場所(100字まで) |
| `source`? | `club` か `self`。省くと、近況に添えるなら `club`、そうでなければ `self` |
| `caption`? | 200字まで |

位置情報などのメタデータは**サーバーで必ず取り除く**。HEIC のままでよい。サーバーは長辺3200pxに縮めるので、アプリで先に縮めると速い。
撮影日は写真から自動では入らない(アプリで Exif の日付を読み、`taken_on` の初めの値にするとよい)。

#### `GET /horses/{id}/races`

`{record: string, plans: Race[], results: Race[]}`。予定は日付の古い順、結果は新しい順。`plans` には回避・除外・済んだ予定も入る(`plan_status` で分ける)。

#### `GET /horses/{id}/weights`

`{age_is_assumed: boolean, items: Weight[]}`。日付の古い順。`age_is_assumed` が true なら、月齢は生年の4月1日生まれとして数えた値。

#### `POST /horses/{id}/weights`

手入力の馬体重。`{"date": "2026-10-15", "kg": 455}` → 201 `Weight`。直す・消すのは Web。

#### `GET /horses/{id}/training`

`{items: Training[]}`。日付の古い順。乗り込みも入る。コースの違う時計は比べられないので、グラフはコースごとに分ける。

#### `GET /horses/{id}/status-changes`

`{current: string, items: {id, date, from: string | null, to: string, reason: string, report_id: number | null}[]}`。日付の古い順。

#### `POST /weights/{id}/confirm`

⚠ の馬体重の「確認した」。本文は不要。→ `Weight`。近況から入った記録だけ(ほかは 404)。

#### `POST /training/{id}/confirm`

⚠ の調教時計の「確認した」。本文は不要。→ `Training`。近況から入った時計だけ(ほかは 404)。

### 6-4. 近況

#### `GET /reports?horse=&club=&kind=&from=&to=&q=&unchecked=&limit=&offset=`

ページ送り(既定30)の `Report[]`。**近況の日付**の新しい順(登録した順ではない)。

`horse`・`club` は id、`from`・`to` は日付、`q` は本文・メモ・在厩場所の検索(空白区切りで全部を含む。全角・半角は問わない)、`unchecked=1` で未確認だけ。

#### `GET /reports/{id}`

`Report`

#### `POST /reports`

→ 201 `Report`

```json
{"horse_id": 1, "date": "2026-12-30", "kind": "週報", "location": "見本トレセン", "body": "クラブの近況の本文"}
```

| 項目 | 省いた時 | |
|---|---|---|
| `horse_id` | 必須 | |
| `body` | 種類が「写真」の時だけ省ける | クラブの文をそのまま |
| `date` | 今日 | |
| `kind` | 週報 | `me` の `report_kinds` のどれか |
| `location` | 馬の今の在厩地 | 在厩場所(100字まで) |
| `note` | 空 | 自分用メモ |
| `checked` | `true` | 確認済み。true なら馬の最終確認も今になる |
| `weight_kg` | **本文から自動で拾う**(1つに決まる時だけ) | `null` を送ると入れない |
| `new_status` | 変えない | 馬のステータスも変える(`horse_statuses` の `name`) |
| `update_location` | `false` | `true` なら、馬の在厩地も `location` にする |

- 本文から調教時計・出走予定の候補・移動の候補もサーバーが拾う(候補は `GET /attention` に出る)。アプリは何もしなくてよい
- 写真は、返ってきた `id` を `report_id` にして `POST /horses/{id}/photos` で1枚ずつ送る。写真だけ失敗しても近況は残るので、写真だけ送り直す
- 同じ近況が既にあっても止めない(同じ日・同じ馬の近況があれば、保存の前に `GET /reports?horse=&from=&to=` で見て知らせるとよい)

#### `PATCH /reports/{id}`

送った項目だけを変える(`horse_id` は変えられない)。→ `Report`

- 確認済みの切り替えは `{"checked": true}` だけを送る
- `weight_kg` を送らなければ今の値のまま(本文を直しても拾い直さない)。消す時は `null`

#### `POST /reports/weight-guess`

登録画面で、本文を貼った時に馬体重の欄へ入れる候補。何も保存しない。
`{"body": "…"}` → `{"kg": 452, "candidates": [452]}`。`kg` が `null` で `candidates` が2つ以上なら決められないので、選んでもらう。手で入れた値を上書きしない。

### 6-5. 写真の画像

#### `GET /photos/{id}/{size}`

`size`: `small`(長辺400px。一覧用)・`large`(2048px。拡大用)・`original`(3200px)。中身は WebP(`original` と、表示用がまだ無い時は JPEG)。

- パスは自分で組み立てず、`Photo` の `small`・`large`・`original` を使う(`?v=` で中身の版が変わる)
- **`Authorization` が要る**。画像の部品にヘッダーを渡せるものを使う(トークンを URL に付ける方法は無い)
- 端末に覚えておく鍵は、`?v=` を含むパスにする。`small`・`large` は中身が変わらないので長く覚えてよい

### 6-6. 予定・お知らせ

#### `GET /events?group=&past=&limit=&offset=`

ページ送り(既定50)の `Event[]`。`group`: `all`(既定)・`plan`(期限・見込み)・`notice`(クラブ全体のお知らせ)。
ピン留めが先、あとは日付の古い順。`past=1` で終わったもの(新しい順)。

#### `POST /events/{id}/done`

`{"done": true}`(戻す時は `false`)→ `Event`

### 6-7. お金(見るだけ)

#### `GET /money/invoices?club=&year=&status=&limit=&offset=`

ページ送り(既定30)の `Invoice[]`。対象月の新しい順。`year` は請求の対象月の年、`status`: `all`(既定)・`draft`・`confirmed`。

#### `GET /money/invoices/{id}`

`Invoice` に次を足したもの。原本は出さない(`attachment_count` で有無だけ。見る時は `web_url` + `/money/invoices/{id}/`)。

```ts
{ lines_total: number;                     // 明細の合計。billed_total と違えば、合っていない印を出す
  memo: string; attachment_count: number;
  lines: { id: number; horse: HorseRef | null; category: string; amount: number; memo: string; debit_checked: boolean }[] }   // horse が null はクラブ共通
```

#### `GET /money/yearly?year=&basis=`

年間の収支。確定した請求書だけを数える。`year` は省くと今年。`basis` は費用の年の区切り: `month`(請求の対象月。既定)・`debit`(引落日)。

```ts
type YearRow = { horse: HorseRef | null; club: Club | null;
  invest: number; maint: number; insurance: number; other: number; refund: number;
  prize: number; returned: number; withholding: number; net: number }
{ year: number; basis: "month" | "debit"; basis_label: string;   // basis_label は画面に必ず出す(区切り方の説明)
  columns: { key: string; label: string }[];                     // 列の順と見出し
  horse_rows: YearRow[]; fee_rows: YearRow[];                    // 馬ごと、クラブ共通(「会費」)
  horse_total: YearRow; fee_total: YearRow; total: YearRow;
  drafts: Invoice[] }                                            // まだ確定していないので数えていない請求書。あれば知らせる
```

`net` = 賞金・分配金 + 出資返戻 − 費用。源泉徴収税額(`withholding`)は参考の値で、`net` から引いていない(賞金は引かれた後の額)。

#### `GET /money/forecast`

支払いの見通し。今月から12か月、引落の月ごと。

```ts
type Totals = { invest: number; upkeep: number; fees: number; adjust: number; total: number }   // 出資金・維持費など・会費・差引や繰越・合計
{ months: (Totals & { month: string; ending: string[];           // ending は、出資金の支払いがこの月で終わる馬
    parts: (Totals & { club: Club; billing_month: string; invoice_id: number | null;
      estimated: boolean;                                        // true は見込み、false は請求書の金額
      lines: { horse: HorseRef | null; category: string; amount: number }[] })[] })[];
  total: Totals; later: { count: number; total: number };        // later は12か月より先の出資金
  no_upkeep: HorseRef[] }                                        // 維持費の登録が無い現役の馬(見通しに入っていない)
```

賞金・分配金、これから出資する馬、料金の改定は入らない。画面にそう書く。

## 7. 画面の案

下のタブは Web と同じ「ホーム / 近況 / 収支 / 馬 / その他」。並びや見せ方は作る人に任せます。

| 画面 | 使う入口 |
|---|---|
| ログイン(QRコードを読む・貼り付ける) | `login` |
| ホーム: 今日確認するクラブ → 確認が必要なもの(件数)→ 出走予定・結果 → 予定・お知らせ → 馬 | `home`・`horses` |
| 確認が必要なもの | `attention` |
| 近況の一覧(検索・絞り込み)、詳細、登録・編集 | `reports`・`reports/weight-guess` |
| 馬の一覧(現役/すべて)、詳細(近況・歩み・写真・レース・推移) | `horses/…` |
| 収支: 請求書・年間の収支・見通し | `money/…` |
| 予定・お知らせ | `events` |
| その他: 端末の名前・版・Web で開く・ログアウト | `me`・`logout` |

見た目は Web に合わせてダーク固定: 地 `#101827`、カード `#1a2438`、枠 `#33425e`、文字 `#f0eadc`、控えめな文字 `#a9b4c6`、
主要ボタンと選択中の印だけ金 `#d8ba80`(上の文字は `#141c2b`)、リンク `#b3c8e8`。書体は端末のゴシック体。

## 8. アプリ側で守ること

- トークンは **iOS は Keychain(`WhenUnlockedThisDeviceOnly`)、Android は Keystore で暗号化した保存場所**に置く。ふつうの設定ファイル・ログ・クラッシュ報告に出さない
- iCloud・Google の自動バックアップに、トークンと覚えておいたデータを入れない
- `Authorization` は `<server>` への要求にだけ付ける。別のホストへのリダイレクトには付いて行かない(YouTube・クラブのサイト・`web_url` にも付けない)
- 証明書の検証を切らない
- お金と近況の本文を扱うので、**外の解析・広告・クラッシュ報告のサービスを入れない**。使うなら先にユーザーに確かめる
- オフライン: 前に読んだものを「〇〇時点」と付けて見せるのはよい。書き込みは下書きとして残し、つながってから**同じ Idempotency-Key** で送る。ログアウトしたら、覚えたデータを消す(まだ送っていない下書きがあれば、先に知らせる)
- 近況の本文はクラブが会員向けに書いた文。共有ボタンなどで外に出す入口を作らない
- カメラの許可は、QRコードを読む時と写真を撮る時だけ求める
- App Store・Google Play に出す予定は無い(自分の端末に入れるだけ)

## 9. 開発のしかた

**本番のサーバーにつないで開発しない**。答えに本物の馬名・近況・金額が入り、開発に使う AI(Claude Code など)にそのまま渡ってしまう。架空データのサーバーを使う。

架空データのサーバー(ChevalCarnet のリポジトリで。止めるとデータは消える):

```sh
docker build -q -t horse-web-console:dev .
docker run --rm --name cc-app-dev -p 8000:8000 -e DJANGO_SECRET_KEY=t -e DJANGO_DEBUG=1 -e DATA_DIR=/tmp/sample \
  -e TRUSTED_PROXY_COUNT=0 -e DJANGO_ALLOWED_HOSTS='*' -e ADMIN_USERNAME=admin -e ADMIN_PASSWORD=admin \
  -e APP_BASE_URL=http://10.0.2.2:8000 horse-web-console:dev \
  sh -c "python manage.py migrate -v0 && python manage.py init_admin && python manage.py sample_data && gunicorn config.wsgi:application --bind 0.0.0.0:8000"
```

`APP_BASE_URL` は**アプリから見たサーバー**の URL(QRコードに入る): Android エミュレーターは `http://10.0.2.2:8000`、iOS シミュレーターは `http://localhost:8000`、
実機は `http://<PC の LAN の IP>:8000`(WSL2 で動かす時は、Windows 側のポート転送も要る)。

ログイン用の文字は、PC のブラウザで http://localhost:8000 (admin / admin)→「その他 → アプリの端末」、またはコマンドで出す:

```sh
docker exec cc-app-dev python manage.py app_login_code      # chevalcarnet://login?… が1行出る。アプリの「コードを貼り付ける」へ
```

curl で試す:

```sh
CODE=$(docker exec cc-app-dev python manage.py app_login_code | sed 's/.*code=//')
TOKEN=$(curl -s localhost:8000/app/v1/login -H 'Content-Type: application/json' \
  -d "{\"code\":\"$CODE\",\"device_name\":\"curl\",\"platform\":\"ios\"}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')
curl -s localhost:8000/app/v1/home -H "Authorization: Bearer $TOKEN" | python3 -m json.tool --no-ensure-ascii
```

確かめておきたいこと: 期限切れ・使用済みのQRコード / 違うQRコード / 401 でログイン画面に戻る / 機内モード・VPN オフ /
近況の送信中に電波を切って送り直しても1件 / HEIC の写真 / 近況0件・写真0枚の馬 / 長い本文 / 金額のマイナス。

API に足りないもの・分かりにくい所があれば、アプリの側で無理に合わせず、ChevalCarnet の側に頼む(この仕様書を先に直す)。

## 10. サーバー側のメモ(ChevalCarnet を直す人へ)

- コードは `mobile/`。`web` コンテナが持ち、画面と同じ Caddy の入口を通る。Caddy・compose・`.env` の変更は要らない(`APP_BASE_URL` がQRコードの接続先になる)
- MCP・外部のアシスタントの API(`api/`。`api` コンテナ)とは**別の入口・別のトークン**。端末のトークンで `/api/v1/` は使えず、API トークンで `/app/v1/` は使えない。
  お金・自分用メモ・持口を出すのは `/app/v1/` だけ
- 画面のログイン(Cookie)では入れないので、CSRF は起きない。CORS は許していない(ブラウザの別サイトからは読めない)
- 端末・コード・送り直しの記録は、バックアップの ZIP に入れない(API トークンと同じ)。DB のコピーには入る
- 入口を足す時: `mobile/urls.py` → `mobile/tests/test_api.py` の `EXPECTED` → この仕様書の 6 章(見出しの形 `` #### `GET /…` `` をテストが数える。`docs/` を付けた時だけ)
- 項目を足すのはよい。消す・意味を変えるのは、アプリも一緒に直す時だけ
- プッシュ通知は無い。足すなら `AppDevice` に送り先を持たせ、`horses/notify.py` の `_channels` に足す(Apple・Google のサーバーを通ることを先に決める)
