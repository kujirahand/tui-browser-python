import pytest

from tui_browser import i18n


@pytest.fixture(autouse=True)
def _japanese_ui(monkeypatch, tmp_path):
    """既存のテストは日本語の文言を前提にしている。設定や環境に左右されないよう日本語に固定する。"""
    monkeypatch.setenv("KTB_CONFIG_FILE", str(tmp_path / "no-such-config.toml"))
    monkeypatch.setenv("LANGUAGE", "ja")
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(name, raising=False)
    i18n.set_language("ja")
    yield
    i18n.set_language(None)  # 言語の状態をテストの外に残さない
