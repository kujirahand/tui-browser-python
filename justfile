set positional-arguments := true

# レシピの一覧を表示する
default:
    @just --list

# ミニブラウザ(ktb)を起動する。URLを渡すとそのページを開く(例: just run https://www.python.org/)
run *ARGS:
    uv run ktb.py "$@"

# テストを実行する
test:
    uv run pytest

# ktbコマンドをPATHにインストールする
install:
    uv run ktb.py --install
