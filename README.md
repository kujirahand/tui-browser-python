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
| Ctrl+L | 入力欄を選択 |
| ↑ ↓ PageUp PageDown | スクロール |
| Ctrl+Q | 終了 |

## 制限

- 開けるのはhttpとhttpsの、HTMLとプレーンテキストだけです(5MBまで)。
- HTTPSの証明書は、[truststore](https://truststore.readthedocs.io/)を使い、OSの証明書ストアで検証します。
- CSS、JavaScript、表の整形、ページ内検索には対応していません。
- 同じページの中へのリンク(`#見出し`)では、ページを取得し直しません。見出しの位置への移動も、まだしません。

## 開発

```sh
uv run pytest
```

- `browser_core.py`: HTMLの解析、URLの解決、履歴。画面と通信には依存しません。
- `mini_browser.py`: 画面(Textual)と通信(urllib.request)。

テストは外部のサイトに接続しません。
