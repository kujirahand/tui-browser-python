import re
import string
from pathlib import Path

import pytest

from tui_browser import i18n
from tui_browser.app import MiniBrowser
from tui_browser.i18n import (
    DEFAULT_LANGUAGE,
    STRINGS,
    SUPPORTED_LANGUAGES,
    config_path,
    detect_language,
    get_language,
    language_from_config,
    language_from_environment,
    normalize_language,
    set_language,
    t,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("ja", "ja"),
        ("ja_JP.UTF-8", "ja"),
        ("ja-JP", "ja"),
        ("JA", "ja"),
        ("zh-Hans-CN", "zh"),
        ("zh_TW", "zh"),
        ("ko_KR.UTF-8", "ko"),
        ("en_US", "en"),
        ("en", "en"),
        ("C", None),
        ("POSIX", None),
        ("", None),
        (None, None),
        ("fr_FR.UTF-8", None),
        ("de", None),
        ("  ja_JP ", "ja"),
        ("123", None),
        ("ja_JP@modifier", "ja"),
        ("ja_JP.UTF-8@modifier", "ja"),
        ("ja!", None),
        ("en123", None),
        ("ko KR", None),
        ("zh---", None),
        ("ja_", None),
        ("fr_FR", None),
    ],
)
def test_normalize_language(value, expected):
    assert normalize_language(value) == expected


def test_config_path(monkeypatch, tmp_path):
    monkeypatch.delenv("KTB_CONFIG_FILE", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert config_path() == tmp_path / ".config" / "ktb" / "config.toml"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert config_path() == tmp_path / "xdg" / "ktb" / "config.toml"
    monkeypatch.setenv("KTB_CONFIG_FILE", str(tmp_path / "x.toml"))
    assert config_path() == tmp_path / "x.toml"


def write_config(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_language_from_config(tmp_path):
    assert language_from_config(write_config(tmp_path, '[ui]\nlanguage = "ko"\n')) == "ko"
    assert language_from_config(write_config(tmp_path, '[ui]\nlanguage = "ja_JP.UTF-8"\n')) == "ja"


@pytest.mark.parametrize(
    "text",
    [
        '[other]\nlanguage = "ja"\n',  # [ui]がない
        "[ui]\n",  # languageがない
        '[ui]\nlanguage = "fr"\n',  # 未対応
        "[ui]\nlanguage = 3\n",  # 文字列でない
        'ui = "ja"\n',  # [ui]がテーブルでない
        "[ui\nlanguage = ",  # 壊れたTOML
    ],
)
def test_language_from_config_invalid(tmp_path, text):
    assert language_from_config(write_config(tmp_path, text)) is None


def test_language_from_config_missing_file(tmp_path):
    assert language_from_config(tmp_path / "none.toml") is None


def test_language_from_config_uses_config_path(tmp_path, monkeypatch):
    path = write_config(tmp_path, '[ui]\nlanguage = "zh"\n')
    monkeypatch.setenv("KTB_CONFIG_FILE", str(path))
    assert language_from_config() == "zh"


def test_language_from_environment_priority():
    env = {"LANGUAGE": "ko", "LC_ALL": "ja_JP", "LC_MESSAGES": "zh_CN", "LANG": "en_US"}
    assert language_from_environment(env) == "ko"
    del env["LANGUAGE"]
    assert language_from_environment(env) == "ja"
    del env["LC_ALL"]
    assert language_from_environment(env) == "zh"
    del env["LC_MESSAGES"]
    assert language_from_environment(env) == "en"


def test_language_from_environment_colon_list():
    assert language_from_environment({"LANGUAGE": "fr:ko:ja"}) == "ko"
    assert language_from_environment({"LANGUAGE": ":zh_CN:ja"}) == "zh"
    # LANGUAGEが解釈できなければ、次の変数に進む
    assert language_from_environment({"LANGUAGE": "fr:de", "LANG": "ja_JP.UTF-8"}) == "ja"


def test_language_from_environment_only_language_is_a_list():
    # LC_ALLなどはコロン区切りの一覧として扱わず、値全体を1つのロケール名として見る
    assert language_from_environment({"LC_ALL": "fr:ko", "LANG": "ja"}) == "ja"


def test_language_from_environment_unknown():
    assert language_from_environment({}) is None
    assert language_from_environment({"LANG": "C", "LC_ALL": "POSIX", "LANGUAGE": "fr"}) is None


def test_detect_language_prefers_config(tmp_path):
    path = write_config(tmp_path, '[ui]\nlanguage = "zh"\n')
    assert detect_language({"LANGUAGE": "ko"}, path) == "zh"


def test_detect_language_falls_back_to_environment(tmp_path):
    assert detect_language({"LANGUAGE": "ko"}, tmp_path / "none.toml") == "ko"


def test_detect_language_falls_back_to_locale(tmp_path, monkeypatch):
    monkeypatch.setattr(i18n.locale, "getlocale", lambda *args: ("ja_JP", "UTF-8"))
    assert detect_language({}, tmp_path / "none.toml") == "ja"


def test_detect_language_default(tmp_path, monkeypatch):
    monkeypatch.setattr(i18n.locale, "getlocale", lambda *args: (None, None))
    assert detect_language({}, tmp_path / "none.toml") == DEFAULT_LANGUAGE == "en"

    def broken(*args):
        raise ValueError("unknown locale")

    monkeypatch.setattr(i18n.locale, "getlocale", broken)
    assert detect_language({"LANG": "C"}, tmp_path / "none.toml") == "en"


def test_set_language():
    set_language("ko_KR.UTF-8")
    assert get_language() == "ko"
    set_language("fr")
    assert get_language() == "en"
    set_language(None)
    assert get_language() == "en"


def test_translate_current_language():
    set_language("ja")
    assert t("nav.quit") == "[q] 終了"
    set_language("en")
    assert t("nav.quit") == "[q] Quit"
    set_language("zh")
    assert t("nav.quit") == "[q] 退出"
    set_language("ko")
    assert t("nav.quit") == "[q] 종료"


def test_translate_params():
    set_language("en")
    assert t("status.fetching", url="http://x/") == "Loading: http://x/"
    set_language("ja")
    assert t("fetch.too_big", max_bytes=5_242_880) == "データが大きすぎます(上限5,242,880バイト)"
    assert t("table.column", n=2) == "列2"


def test_translate_without_params_keeps_braces(monkeypatch):
    monkeypatch.setitem(STRINGS, "test.braces", {"en": "a {b} c"})
    set_language("en")
    assert t("test.braces") == "a {b} c"


def test_translate_unknown_key_returns_key():
    assert t("no.such.key") == "no.such.key"
    assert t("no.such.key", x=1) == "no.such.key"


def test_translate_falls_back_to_english(monkeypatch):
    monkeypatch.setitem(STRINGS, "test.only_en", {"en": "English only"})
    set_language("ko")
    assert t("test.only_en") == "English only"


def test_catalog_is_complete():
    for key, translations in STRINGS.items():
        assert set(translations) == set(SUPPORTED_LANGUAGES), key
        assert all(text.strip() for text in translations.values()), key
        # 埋め込みの名前は、どの言語でも同じ
        names = {
            lang: {field for _, field, _, _ in string.Formatter().parse(text) if field}
            for lang, text in translations.items()
        }
        assert len({frozenset(n) for n in names.values()}) == 1, key


def test_all_keys_used_in_source_exist_in_catalog():
    source_dir = Path(i18n.__file__).parent
    pattern = re.compile(r"""\bt\(\s*(?:"([^"\\]+)"|'([^'\\]+)')""")
    used = set()
    for path in source_dir.rglob("*.py"):
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            used.add(match.group(1) or match.group(2))
    assert used, "t('...')の呼び出しが1つも見つからない"
    assert not used - set(STRINGS), sorted(used - set(STRINGS))


# --- アプリへの組み込み ---


async def bar_labels(app):
    async with app.run_test(size=(120, 20)) as pilot:
        await pilot.pause()
        return [str(button.content) for button in app.query("#bar NavButton")]


async def test_app_english():
    labels = await bar_labels(MiniBrowser(language="en"))
    assert labels == [
        "[●] Reload", "[←] Back", "[→] Forward", "[i] Enter URL/search", "[:] Command", "[q] Quit",
    ]  # fmt: skip


async def test_app_japanese():
    labels = await bar_labels(MiniBrowser(language="ja"))
    assert labels == [
        "[●] 再読込", "[←] 戻る", "[→] 進む", "[i] URL/検索語句入力", "[:] コマンド", "[q] 終了",
    ]  # fmt: skip


async def test_app_status_and_header_follow_language():
    app = MiniBrowser(language="en")
    async with app.run_test(size=(120, 20)) as pilot:
        await pilot.pause()
        assert str(app.query_one("#status").content) == "Enter a URL and press Enter"
        assert str(app.query_one("#header").content) == "Mini Browser | Enter a URL"


async def test_app_reads_language_from_config(tmp_path, monkeypatch):
    path = write_config(tmp_path, '[ui]\nlanguage = "ko"\n')
    monkeypatch.setenv("KTB_CONFIG_FILE", str(path))  # conftestのLANGUAGE=jaより優先される
    labels = await bar_labels(MiniBrowser())
    assert labels[-1] == "[q] 종료"
    assert get_language() == "ko"


async def test_app_reads_language_from_environment():
    labels = await bar_labels(MiniBrowser())  # conftestのLANGUAGE=ja
    assert labels[-1] == "[q] 終了"
