# tui-browser-python

`ktb`(kujirahand tui browser)は、ターミナルの中で動く小さなWebブラウザです。ページを読み、リンクをたどれます。
Windows、macOS、Linuxで動くように作っています。

> 書籍掲載時のバージョンは、[こちら](https://github.com/kujirahand/tui-browser-python/tree/v0.0.1)から確認できます。

## 起動

[uv](https://docs.astral.sh/uv/)が必要です。

```sh
uv run ktb.py
uv run ktb.py https://www.python.org/   # 開くページを指定する場合
uv run ktb.py --no-images               # 画像を取得せずに起動する場合
```

[just](https://github.com/casey/just)を入れていれば、次のようにも起動できます。

```sh
just run
just run https://www.python.org/
```

### ktbコマンドのインストール

```sh
uv run ktb.py --install
```

これで、どのフォルダからでも`ktb`や`ktb https://www.python.org/`で起動できます。
`uv tool install`を使って、専用の環境にプログラムの写しを入れます。

- 別の`ktb`コマンドがPATHにあれば、その場所を示して中止します。
- PATHが通っていない場合は、表示される案内に従ってください。
- ソースコードを更新したら、同じコマンドをもう一度実行すると反映されます。
- 取り除くときは`uv tool uninstall tui-browser-python`を実行します。

## 使い方

入力欄にURLを入れてEnterを押します。`https://`は省略できます。
リンクは`[1]説明`のように表示されます。番号を入力してEnterを押すか、クリックすると移動します。
数字だけの入力は、常にリンクの番号として扱います。
URLでない言葉(`python チュートリアル`、`プログラミング`など)は、[DuckDuckGo Lite](https://lite.duckduckgo.com/lite/)で検索します。

ページを開くと、本文にフォーカスが移ります。番号はそのまま打てます。
別のURLを入力するときは、Ctrl+Lか、クリックで入力欄を選びます。Escで本文に戻ります。

| キー | 操作 |
|---|---|
| Ctrl+P | 戻る |
| Ctrl+N | 進む |
| Ctrl+R | 再読込 |
| Ctrl+T | 本文だけの表示と、ページ全体の表示を切り替え |
| Ctrl+L | 入力欄を選択 |
| Ctrl+G / Ctrl+I | 画像のONとOFFを切り替え |
| Esc | 本文を選択 |
| ↑ ↓ PageUp PageDown | スクロール |
| k j | 1行ずつ上、下にスクロール(本文を選択しているとき) |
| h l | 1画面ずつ上、下にスクロール(本文を選択しているとき) |
| Ctrl+Q | 終了 |

### 本文だけの表示

ページを開くと、メニューなどを除いた本文だけを表示します。今の表示は、画面の下の`[本文のみ]`か`[ページ全体]`で分かります。
リンクの番号は、表示している範囲に1から付くので、切り替えると変わります。

- 見出しは`#`の数(h1が`#`、h6が`######`)と背景色で段階を表します。h1はオレンジ、h2は緑です。
- 画面の幅に収まらない表は、1行ずつ「列名: 値」の形で表示します。
  見出し(`th`や`caption`)のない表なら、セルの中身を順に普通の文章として表示します。
- `#見出し`へのリンクは、取得し直さずにその位置へ移動します。移動先が本文の外にあれば、ページ全体の表示に切り替えます。

### 画像

kittyの画像表示の方式(Unicodeプレースホルダー)かSixelに対応したターミナルでは、
`[画像: 説明]`の下に画像を表示します。対応しているかは、起動時に自動で調べます。
対応していないターミナルでは、これまでどおり文字だけを表示し、画像は取得しません。

- 表示するのはPNG、JPEG、GIF(最初のコマだけ)、WebPです。SVGなどは文字だけになります。
- 1ページで取得するのは50枚までです。5MBか2500万画素を超える画像と、縦か横が32ピクセル未満の画像は表示しません。
- 画面の幅と、20行の高さに収まるように縮めます。表の中の画像は、表の下にまとめて表示します。
- Ctrl+G / Ctrl+Iか`--no-images`で画像をOFFにできます。OFFの間は画像を取得しないので、画像の多いページを軽く読めます。
  画面の下に`[画像OFF]`と表示します。もう一度Ctrl+G / Ctrl+Iを押すと、そのページの画像を改めて取得します。

## 制限

- 開けるのはhttpとhttpsの、HTMLとプレーンテキストだけです(5MBまで)。
- HTTPSの証明書は、[truststore](https://truststore.readthedocs.io/)を使い、OSの証明書ストアで検証します。
- CSS、JavaScript、ページ内検索には対応していません。

## 開発

```sh
uv run pytest
just test   # justを使う場合
```

- `ktb.py`: 起動用のファイル。
- `tui_browser/browser_core.py`: HTMLの解析、URLの解決、履歴。画面と通信には依存しません。
- `tui_browser/installer.py`: `ktb`コマンドのインストール。
- `tui_browser/app.py`: 画面(Textual)、通信(urllib.request)、画像(Pillowと[textual-image](https://github.com/lnqs/textual-image))。

テストは外部のサイトに接続しません。
