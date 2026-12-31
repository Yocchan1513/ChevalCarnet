# 使っているもののライセンス

ChevalCarnet 本体のライセンスは MIT です(`LICENSE`)。本体のほかに、ほかの人が作った次のものを使っています。

## このリポジトリに入っているもの

| もの | 場所 | ライセンス | 著作権表示 |
|---|---|---|---|
| [htmx](https://htmx.org/) 2.0.4 | `core/static/core/vendor/htmx.min.js` | 0BSD | Big Sky Software |
| [Pico CSS](https://picocss.com/) 2.0.6 | `core/static/core/vendor/pico.min.css` | MIT | Copyright (c) 2019-2024 Pico |
| [Chart.js](https://www.chartjs.org/) 4.4.7 | `core/static/core/vendor/chart.umd.min.js` | MIT | Copyright (c) 2014-2024 Chart.js Contributors |
| [@kurkle/color](https://github.com/kurkle/color) 0.3.2(Chart.js の中) | 同上 | MIT | Copyright (c) 2018-2024 Jukka Kurkela |
| [Lucide](https://lucide.dev/) 1.63.0(アイコンの一部) | `core/static/core/lucide/` | ISC(一部 MIT) | 同じフォルダの `LICENSE` |

上の表で MIT のものはそれぞれの著作権表示と次の条文のもとで使えます。

> Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

## イメージを作る時に取りに行くもの

次のものはこのリポジトリには入っていません。`docker compose build` などの時に、それぞれの配布元から取りに行きます。
**出来上がったイメージを人に配る時は、それぞれのライセンスの条件も守ってください。**

- Python のライブラリ(`requirements.txt`): Django・WeasyPrint(BSD)、gunicorn・WhiteNoise・pdfplumber・django-axes(MIT)、boto3(Apache-2.0)、
  pywebpush・py-vapid・certifi(MPL-2.0)、Pyphen(GPL-2.0-or-later / LGPL-2.1-or-later / MPL-1.1 から選べる)など。正確な条件は各ライブラリの配布物を見てください
- Debian のパッケージ: Tesseract OCR(Apache-2.0)、Pango(LGPL)、Noto CJK フォント(SIL Open Font License)など
- MCP サーバー(`mcp/`、使う人だけ): `mcp/uv.lock` のライブラリ
- [Caddy](https://caddyserver.com/)(Apache-2.0): compose で動かす公式のイメージ
