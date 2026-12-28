# tui-browser-python

ターミナルの中で動く小さなWebブラウザです。ページを読み、リンクをたどれます。
Windows、macOS、Linuxで動くように作っています。

## 起動

[uv](https://docs.astral.sh/uv/)が必要です。

```sh
uv run mini_browser.py
uv run mini_browser.py https://www.python.org/   # 開くページを指定する場合
```

## 使い方

入力欄にURLを入れてEnterを押します。`https://`は省略できます。
リンクは`[1]説明`のように表示されます。番号を入力してEnterを押すか、クリックすると移動します。
数字だけの入力は、常にリンクの番号として扱います。

| キー | 操作 |
|---|---|
| Ctrl+P | 戻る |
| Ctrl+N | 進む |
| Ctrl+R | 再読込 |
| Ctrl+T | 本文だけの表示と、ページ全体の表示を切り替え |
| Ctrl+L | 入力欄を選択 |
| ↑ ↓ PageUp PageDown | スクロール |
| Ctrl+Q | 終了 |

### 本文だけの表示

ページを開くと、メニューなどを除いた本文だけを表示します。今の表示は、画面の下の`[本文のみ]`か`[ページ全体]`で分かります。
リンクの番号は、表示している範囲に1から付くので、切り替えると変わります。

- 見出しは`#`の数(h1が`#`、h6が`######`)と背景色で段階を表します。h1はオレンジ、h2は緑です。
- 画面の幅に収まらない表は、1行ずつ「列名: 値」の形で表示します。
  見出し(`th`や`caption`)のない表なら、セルの中身を順に普通の文章として表示します。
- `#見出し`へのリンクは、取得し直さずにその位置へ移動します。移動先が本文の外にあれば、ページ全体の表示に切り替えます。

## 制限

- 開けるのはhttpとhttpsの、HTMLとプレーンテキストだけです(5MBまで)。
- HTTPSの証明書は、[truststore](https://truststore.readthedocs.io/)を使い、OSの証明書ストアで検証します。
- CSS、JavaScript、ページ内検索には対応していません。

## 開発

```sh
uv run pytest
```

- `browser_core.py`: HTMLの解析、URLの解決、履歴。画面と通信には依存しません。
- `mini_browser.py`: 画面(Textual)と通信(urllib.request)。

テストは外部のサイトに接続しません。
