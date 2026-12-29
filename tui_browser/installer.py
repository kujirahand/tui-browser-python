"""ktbコマンドを、PATHの通った場所にインストールする。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
_PACKAGE = "tui-browser-python"  # pyproject.tomlのname


class InstallError(Exception):
    """インストールの失敗。メッセージはそのまま画面に表示できる。"""


def install_command() -> str:
    """uvでktbコマンドをインストールし、結果の説明を返す。

    専用の環境に写しを入れるので、元のフォルダを移動しても動く。
    """
    if not (PROJECT_DIR / "pyproject.toml").is_file():
        raise InstallError(
            "インストール済みのktbからは実行できません。"
            "更新するときは、ソースコードのフォルダで uv run ktb.py --install を実行してください"
        )
    uv = os.environ.get("UV") or shutil.which("uv")  # uv runは、環境変数UVに自分の場所を入れる
    if uv is None:
        raise InstallError("uvが見つかりません。https://docs.astral.sh/uv/ からインストールしてください")

    bin_dir = Path(_run([uv, "tool", "dir", "--bin"], capture=True).strip())
    if other := _find_other_command(bin_dir):
        raise InstallError(
            f"別のktbコマンドがすでにあるため、中止しました: {other}\n"
            "インストールするには、そのコマンドを取り除くか、PATHから外してください"
        )

    # --reinstall-packageがないと、versionが同じ間は古い内容のままになる。
    # インストール先にある別のktbコマンドを上書きしないよう、--forceは付けない
    _run([uv, "tool", "install", "--reinstall-package", _PACKAGE, str(PROJECT_DIR)])

    message = f"ktbコマンドを {bin_dir} にインストールしました"
    if not _is_on_path(bin_dir):
        message += (
            "\nこの場所にはPATHが通っていません。"
            "uv tool update-shell を実行して、ターミナルを開き直してください"
        )
    return message


def _run(command: list[str], *, capture: bool = False) -> str:
    """uvを実行する。captureしないときの出力は、そのまま端末に表示される。"""
    try:
        result = subprocess.run(
            command, check=True, encoding="utf-8", stdout=subprocess.PIPE if capture else None
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise InstallError(f"インストールできませんでした: {error}") from error
    return result.stdout or ""


def _path_dirs() -> list[Path]:
    entries = os.environ.get("PATH", "").split(os.pathsep)
    return [Path(entry).resolve() for entry in entries if entry]


def _is_on_path(directory: Path) -> bool:
    return directory.resolve() in _path_dirs()


def _find_other_command(bin_dir: Path) -> Path | None:
    """PATHにある、別のktbコマンドを探す。

    インストール先は、再インストールかどうかをuvが判断するので調べない。
    uv runがPATHに加える、開発用の環境のktbも除く。
    """
    # sys.executableは元のPythonへのリンクなので、たどる前の場所を使う
    ignored = (bin_dir.resolve(), Path(sys.executable).parent.resolve())
    for directory in _path_dirs():
        if directory not in ignored:
            found = shutil.which("ktb", path=str(directory))
            # Windowsのwhichは、指定していない現在のフォルダも探す
            if found and Path(found).parent.resolve() == directory:
                return Path(found)
    return None
