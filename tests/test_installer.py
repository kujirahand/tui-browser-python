import os
import subprocess
import sys

import pytest

from tui_browser import app, installer
from tui_browser.installer import InstallError, install_command


@pytest.fixture
def uv(monkeypatch, tmp_path):
    """uvの代わりに、実行しようとしたコマンドを記録する。"""
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=f"{tmp_path}\n")

    monkeypatch.setenv("UV", "/path/to/uv")
    monkeypatch.setattr(subprocess, "run", run)
    return commands


def test_install_runs_uv(uv, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", os.pathsep.join(["/other", str(tmp_path)]))
    message = install_command()
    assert str(tmp_path) in message
    assert "update-shell" not in message
    assert uv[0][:3] == ["/path/to/uv", "tool", "install"]
    assert uv[0][-1] == str(installer.PROJECT_DIR)
    assert "--force" not in uv[0]  # 別のktbコマンドを上書きしない


def test_install_explains_missing_path(uv, monkeypatch):
    monkeypatch.setenv("PATH", "/other")
    assert "uv tool update-shell" in install_command()


def test_install_errors(uv, monkeypatch, tmp_path):
    def fail(command, **kwargs):
        raise subprocess.CalledProcessError(2, command)

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(InstallError, match="インストールできませんでした"):
        install_command()

    monkeypatch.delenv("UV")
    monkeypatch.setenv("PATH", "")
    with pytest.raises(InstallError, match="uvが見つかりません"):
        install_command()

    monkeypatch.setattr(installer, "PROJECT_DIR", tmp_path)
    with pytest.raises(InstallError, match="インストール済み"):
        install_command()


def test_main_install_does_not_start_browser(monkeypatch, capsys):
    monkeypatch.setattr(app, "install_command", lambda: "完了")
    monkeypatch.setattr(app.MiniBrowser, "run", lambda self: pytest.fail("起動した"))
    monkeypatch.setattr(sys, "argv", ["ktb", "--install"])
    app.main()
    assert capsys.readouterr().out == "完了\n"

    monkeypatch.setattr(sys, "argv", ["ktb", "--install", "https://a.example/"])
    with pytest.raises(SystemExit):
        app.main()


@pytest.mark.parametrize("args", [[], ["https://a.example/"]])
def test_main_starts_browser(monkeypatch, args):
    started = []
    monkeypatch.setattr(app, "detect_image_support", lambda: None)
    monkeypatch.setattr(app.MiniBrowser, "run", lambda self: started.append(self._start_url))
    monkeypatch.setattr(sys, "argv", ["ktb", *args])
    app.main()
    assert started == [args[0] if args else None]
