"""国際化(i18n): 表示言語の決定と、文言の翻訳。

標準ライブラリだけに依存する。対応言語は en / ja / zh / ko。
言語は、設定ファイル → 環境変数 → OSのロケール → en の順に決める。
"""

from __future__ import annotations

import locale
import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path

SUPPORTED_LANGUAGES = ("en", "ja", "zh", "ko")
DEFAULT_LANGUAGE = "en"

# 主言語(2〜3文字) + "_"か"-"区切りのサブタグ + ".UTF-8"のような文字コード + "@modifier"
_LOCALE_NAME = re.compile(
    r"(?P<language>[A-Za-z]{2,3})(?:[_-][A-Za-z0-9]+)*(?:\.[A-Za-z0-9_-]+)?(?:@[A-Za-z0-9_-]+)?"
)

# 現在の言語。プロセス全体で共有する(ktbは1プロセス1アプリ前提)。
# importした時点の環境に引きずられないよう、検出はせず既定値で始める。
# 検出は、main()とMiniBrowserの生成時に明示的に行う
_current_language = DEFAULT_LANGUAGE


def normalize_language(value: str | None) -> str | None:
    """"ja_JP.UTF-8"や"zh-Hans-CN"のような値を、主言語コード(en/ja/zh/ko)にする。

    解釈できない値、"C"や"POSIX"、未対応の言語はNone。
    """
    if not value:
        return None
    match = _LOCALE_NAME.fullmatch(value.strip())
    if match is None:
        return None
    code = match.group("language").lower()
    return code if code in SUPPORTED_LANGUAGES else None


def config_path() -> Path:
    """設定ファイルの場所。環境変数KTB_CONFIG_FILEがあればそれを使う。"""
    if override := os.environ.get("KTB_CONFIG_FILE"):
        return Path(override)
    if base := os.environ.get("XDG_CONFIG_HOME"):
        return Path(base) / "ktb" / "config.toml"
    return Path.home() / ".config" / "ktb" / "config.toml"


def language_from_config(path: Path | None = None) -> str | None:
    """設定ファイルの[ui] languageを返す。読めない・無い・未対応ならNone。"""
    try:
        with open(path if path is not None else config_path(), "rb") as file:
            data = tomllib.load(file)
        ui = data.get("ui")
        language = ui.get("language") if isinstance(ui, dict) else None
    except Exception:  # ファイルなし、権限、壊れたTOML、不正な文字コードなど。起動は止めない
        return None
    return normalize_language(language) if isinstance(language, str) else None


def language_from_environment(environ: Mapping[str, str]) -> str | None:
    """環境変数LANGUAGE、LC_ALL、LC_MESSAGES、LANGの順に調べる。"""
    # LANGUAGEはコロン区切りの一覧。先頭から、最初に解釈できたものを使う
    for item in environ.get("LANGUAGE", "").split(":"):
        if language := normalize_language(item):
            return language
    # LC_ALL、LC_MESSAGES、LANGは、値全体で1つのロケール名
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        if language := normalize_language(environ.get(name)):
            return language
    return None


def language_from_locale() -> str | None:
    """OSのロケール設定から言語を調べる。"""
    # 引数なしのgetlocale()はLC_CTYPEを見るので、メッセージ用のLC_MESSAGESを先に試す
    for args in ((locale.LC_MESSAGES,), ()):
        try:
            if language := normalize_language(locale.getlocale(*args)[0]):
                return language
        except Exception:  # ロケールの解釈に失敗しても起動は止めない
            continue
    return None


def detect_language(
    environ: Mapping[str, str] | None = None, config_file: Path | None = None
) -> str:
    """設定ファイル → 環境変数 → ロケール → enの順で、表示言語を決める。"""
    return (
        language_from_config(config_file)
        or language_from_environment(os.environ if environ is None else environ)
        or language_from_locale()
        or DEFAULT_LANGUAGE
    )


def set_language(language: str | None) -> None:
    """現在の言語を設定する。解釈できなければenにする。"""
    global _current_language
    _current_language = normalize_language(language) or DEFAULT_LANGUAGE


def get_language() -> str:
    return _current_language


def t(key: str, **params: object) -> str:
    """keyの文言を、現在の言語(なければen、それもなければkey自体)で返す。

    paramsがあれば、{name}の形の部分に埋め込む。
    """
    translations = STRINGS.get(key)
    if translations is None:
        return key
    text = translations.get(_current_language) or translations.get(DEFAULT_LANGUAGE) or key
    return text.format(**params) if params else text


# キー → 言語 → 文言。埋め込みは{name}の形で、数値の書式({max_bytes:,}など)も使える
STRINGS: dict[str, dict[str, str]] = {
    # --- 画面 ---
    "nav.reload": {
        "ja": "[●] 再読込", "en": "[●] Reload", "zh": "[●] 刷新", "ko": "[●] 새로고침",
    },
    "nav.back": {
        "ja": "[←] 戻る", "en": "[←] Back", "zh": "[←] 后退", "ko": "[←] 뒤로",
    },
    "nav.forward": {
        "ja": "[→] 進む", "en": "[→] Forward", "zh": "[→] 前进", "ko": "[→] 앞으로",
    },
    "nav.address": {
        "ja": "[i] URL/検索語句入力",
        "en": "[i] Enter URL/search",
        "zh": "[i] 输入网址/搜索词",
        "ko": "[i] URL/검색어 입력",
    },
    "nav.command": {
        "ja": "[:] コマンド", "en": "[:] Command", "zh": "[:] 命令", "ko": "[:] 명령",
    },
    "nav.quit": {
        "ja": "[q] 終了", "en": "[q] Quit", "zh": "[q] 退出", "ko": "[q] 종료",
    },
    "header.empty": {
        "ja": "Mini Browser | URLを入力してください",
        "en": "Mini Browser | Enter a URL",
        "zh": "Mini Browser | 请输入网址",
        "ko": "Mini Browser | URL을 입력하세요",
    },
    "address.placeholder": {
        "ja": "URL、検索語句、またはリンクの番号",
        "en": "URL, search terms, or a link number",
        "zh": "网址、搜索词或链接编号",
        "ko": "URL, 검색어 또는 링크 번호",
    },
    "status.initial": {
        "ja": "URLを入力してEnterを押してください",
        "en": "Enter a URL and press Enter",
        "zh": "请输入网址并按回车键",
        "ko": "URL을 입력하고 Enter를 누르세요",
    },
    "mode.page": {
        "ja": " [ページ全体]", "en": " [Full page]", "zh": " [整个页面]", "ko": " [페이지 전체]",
    },
    "mode.main": {
        "ja": " [本文のみ]", "en": " [Main only]", "zh": " [仅正文]", "ko": " [본문만]",
    },
    "mode.images_off": {
        "ja": " [画像OFF]", "en": " [Images OFF]", "zh": " [图片关]", "ko": " [이미지 끔]",
    },
    "page.untitled": {
        "ja": "(無題)", "en": "(untitled)", "zh": "(无标题)", "ko": "(제목 없음)",
    },
    "page.summary": {
        "ja": "{title} — リンク{count}件",
        "en": "{title} — {count} links",
        "zh": "{title} — {count}个链接",
        "ko": "{title} — 링크 {count}개",
    },
    "page.empty": {
        "ja": "(表示できる本文がありません)",
        "en": "(No content to display)",
        "zh": "(没有可显示的正文)",
        "ko": "(표시할 본문이 없습니다)",
    },
    "table.column": {
        "ja": "列{n}", "en": "Column {n}", "zh": "列{n}", "ko": "열{n}",
    },
    # --- 状態・エラー(画面) ---
    "status.fetching": {
        "ja": "取得中: {url}", "en": "Loading: {url}", "zh": "正在获取: {url}", "ko": "가져오는 중: {url}",
    },
    "status.sending": {
        "ja": "送信中: {url}", "en": "Sending: {url}", "zh": "正在提交: {url}", "ko": "전송 중: {url}",
    },
    "status.error": {
        "ja": "エラー: {message}", "en": "Error: {message}", "zh": "错误: {message}", "ko": "오류: {message}",
    },
    "status.process_failed": {
        "ja": "ページを処理できませんでした: {error}",
        "en": "Could not process the page: {error}",
        "zh": "无法处理该页面: {error}",
        "ko": "페이지를 처리할 수 없습니다: {error}",
    },
    "status.press_ctrl_l": {
        "ja": "URLを入力するには、Ctrl+Lを押してください",
        "en": "Press Ctrl+L to enter a URL",
        "zh": "要输入网址,请按 Ctrl+L",
        "ko": "URL을 입력하려면 Ctrl+L을 누르세요",
    },
    "status.link_digit": {
        "ja": "リンク番号: {digit}(もう1桁入力してください)",
        "en": "Link number: {digit} (enter one more digit)",
        "zh": "链接编号: {digit}(请再输入一位数字)",
        "ko": "링크 번호: {digit} (한 자리 더 입력하세요)",
    },
    "status.no_such_link": {
        "ja": "その番号のリンクはありません",
        "en": "There is no link with that number",
        "zh": "没有该编号的链接",
        "ko": "해당 번호의 링크가 없습니다",
    },
    "status.moved_to": {
        "ja": "[{number}]の位置に移動しました",
        "en": "Moved to [{number}]",
        "zh": "已移动到[{number}]的位置",
        "ko": "[{number}] 위치로 이동했습니다",
    },
    "status.fragment_not_found": {
        "ja": "[{number}]の移動先が、このページの中に見つかりません",
        "en": "The target of [{number}] was not found in this page",
        "zh": "在此页面中找不到[{number}]的目标位置",
        "ko": "[{number}]의 이동 위치를 이 페이지에서 찾을 수 없습니다",
    },
    "status.no_back": {
        "ja": "これより前のページはありません",
        "en": "There is no previous page",
        "zh": "没有上一页",
        "ko": "이전 페이지가 없습니다",
    },
    "status.no_forward": {
        "ja": "これより先のページはありません",
        "en": "There is no next page",
        "zh": "没有下一页",
        "ko": "다음 페이지가 없습니다",
    },
    "status.no_reload": {
        "ja": "再読込するページがありません",
        "en": "There is no page to reload",
        "zh": "没有可刷新的页面",
        "ko": "새로고침할 페이지가 없습니다",
    },
    "status.no_page": {
        "ja": "表示しているページがありません",
        "en": "No page is displayed",
        "zh": "当前没有显示的页面",
        "ko": "표시 중인 페이지가 없습니다",
    },
    "status.no_main": {
        "ja": "本文が見つからないため、ページ全体を表示しています",
        "en": "No main content was found, so the full page is shown",
        "zh": "未找到正文,因此显示整个页面",
        "ko": "본문을 찾을 수 없어 페이지 전체를 표시합니다",
    },
    "status.images_unsupported": {
        "ja": "この端末では画像を表示できません",
        "en": "This terminal cannot display images",
        "zh": "此终端无法显示图片",
        "ko": "이 터미널에서는 이미지를 표시할 수 없습니다",
    },
    "status.images_on": {
        "ja": "画像をONにしました", "en": "Images turned ON", "zh": "已开启图片", "ko": "이미지를 켰습니다",
    },
    "status.images_off": {
        "ja": "画像をOFFにしました", "en": "Images turned OFF", "zh": "已关闭图片", "ko": "이미지를 껐습니다",
    },
    # --- コマンドモード ---
    "command.need_url": {
        "ja": "URLを指定してください: {name} <URL>",
        "en": "Specify a URL: {name} <URL>",
        "zh": "请指定网址: {name} <URL>",
        "ko": "URL을 지정하세요: {name} <URL>",
    },
    "command.unknown": {
        "ja": "不明なコマンドです: {text}",
        "en": "Unknown command: {text}",
        "zh": "未知命令: {text}",
        "ko": "알 수 없는 명령입니다: {text}",
    },
    "command.no_args": {
        "ja": "{name}には引数を付けられません: {text}",
        "en": "{name} does not take arguments: {text}",
        "zh": "{name}不能带参数: {text}",
        "ko": "{name}에는 인수를 붙일 수 없습니다: {text}",
    },
    # --- フォーム(画面) ---
    "form.no_such_field": {
        "ja": "その番号の欄はありません",
        "en": "There is no field with that number",
        "zh": "没有该编号的栏位",
        "ko": "해당 번호의 입력란이 없습니다",
    },
    "form.disabled_field": {
        "ja": "[F{number}]は無効な欄です",
        "en": "[F{number}] is a disabled field",
        "zh": "[F{number}]是已禁用的栏位",
        "ko": "[F{number}]은(는) 사용할 수 없는 입력란입니다",
    },
    "form.multiple_select": {
        "ja": "複数選択のセレクトは編集できません",
        "en": "Multiple-selection menus cannot be edited",
        "zh": "无法编辑多选下拉框",
        "ko": "다중 선택 목록은 편집할 수 없습니다",
    },
    "form.button_unsupported": {
        "ja": "[F{number}]のボタンには対応していません",
        "en": "The button [F{number}] is not supported",
        "zh": "不支持[F{number}]的按钮",
        "ko": "[F{number}] 버튼은 지원하지 않습니다",
    },
    "form.file_unsupported_status": {
        "ja": "ファイルの選択には対応していません",
        "en": "Selecting files is not supported",
        "zh": "不支持选择文件",
        "ko": "파일 선택은 지원하지 않습니다",
    },
    "form.no_options": {
        "ja": "[F{number}]には選べる項目がありません",
        "en": "[F{number}] has no selectable items",
        "zh": "[F{number}]没有可选的项目",
        "ko": "[F{number}]에는 선택할 수 있는 항목이 없습니다",
    },
    "form.none_to_submit": {
        "ja": "送信できるフォームがありません",
        "en": "There is no form to submit",
        "zh": "没有可提交的表单",
        "ko": "전송할 수 있는 폼이 없습니다",
    },
    "form.need_number": {
        "ja": "フォームの番号を指定してください: submit [N]",
        "en": "Specify a form number: submit [N]",
        "zh": "请指定表单编号: submit [N]",
        "ko": "폼 번호를 지정하세요: submit [N]",
    },
    "form.no_such_form": {
        "ja": "その番号のフォームはありません",
        "en": "There is no form with that number",
        "zh": "没有该编号的表单",
        "ko": "해당 번호의 폼이 없습니다",
    },
    "form.need_field_number": {
        "ja": "欄の番号を指定してください: fill F番号 値",
        "en": "Specify a field number: fill F<number> <value>",
        "zh": "请指定栏位编号: fill F编号 值",
        "ko": "입력란 번호를 지정하세요: fill F번호 값",
    },
    "form.no_such_item": {
        "ja": "[F{number}]に「{value}」という項目はありません",
        "en": "[F{number}] has no item \"{value}\"",
        "zh": "[F{number}]中没有“{value}”这个项目",
        "ko": "[F{number}]에 \"{value}\" 항목이 없습니다",
    },
    "form.password_field": {
        "ja": "[F{number}]はパスワードの欄です。クリックして、画面の下の編集行で入力してください",
        "en": "[F{number}] is a password field. Click it and type in the edit line at the bottom of the screen",
        "zh": "[F{number}]是密码栏位。请点击它,并在屏幕底部的编辑行中输入",
        "ko": "[F{number}]은(는) 비밀번호 입력란입니다. 클릭한 뒤 화면 아래의 편집 줄에 입력하세요",
    },
    "form.cannot_fill": {
        "ja": "[F{number}]には:fillで値を入れられません",
        "en": "[F{number}] cannot be filled with :fill",
        "zh": "无法用 :fill 向[F{number}]填入值",
        "ko": "[F{number}]에는 :fill로 값을 넣을 수 없습니다",
    },
    "form.filled": {
        "ja": "[F{number}]に値を入れました",
        "en": "Set a value in [F{number}]",
        "zh": "已向[F{number}]填入值",
        "ko": "[F{number}]에 값을 넣었습니다",
    },
    "form.incomplete": {
        "ja": "欄や項目が多すぎて読み切れなかったため、このフォームは送信できません",
        "en": "This form has too many fields or items to read completely, so it cannot be submitted",
        "zh": "此表单的栏位或项目过多,无法完整读取,因此不能提交",
        "ko": "입력란이나 항목이 너무 많아 다 읽지 못했으므로 이 폼은 전송할 수 없습니다",
    },
    "form.already_sending": {
        "ja": "送信中です。結果が届くまで、次の送信はできません",
        "en": "A submission is in progress. You cannot submit again until the result arrives",
        "zh": "正在提交。在收到结果之前,无法再次提交",
        "ko": "전송 중입니다. 결과가 도착할 때까지 다시 전송할 수 없습니다",
    },
    # --- 通信エラー ---
    "fetch.redirect_blocked": {
        "ja": "リダイレクト先を開けません: {error}",
        "en": "Cannot open the redirect target: {error}",
        "zh": "无法打开重定向目标: {error}",
        "ko": "리디렉션 대상을 열 수 없습니다: {error}",
    },
    "fetch.image_too_large": {
        "ja": "画像が大きすぎます", "en": "The image is too large", "zh": "图片太大", "ko": "이미지가 너무 큽니다",
    },
    "fetch.image_too_small": {
        "ja": "画像が小さすぎます", "en": "The image is too small", "zh": "图片太小", "ko": "이미지가 너무 작습니다",
    },
    "fetch.image_unreadable": {
        "ja": "画像を読み取れません: {error}",
        "en": "Cannot read the image: {error}",
        "zh": "无法读取图片: {error}",
        "ko": "이미지를 읽을 수 없습니다: {error}",
    },
    "fetch.unsupported_type": {
        "ja": "表示できない種類のデータです: {content_type}",
        "en": "This type of data cannot be displayed: {content_type}",
        "zh": "无法显示此类数据: {content_type}",
        "ko": "표시할 수 없는 종류의 데이터입니다: {content_type}",
    },
    "fetch.unsupported_encoding": {
        "ja": "対応していない圧縮形式です: {encoding}",
        "en": "Unsupported compression format: {encoding}",
        "zh": "不支持的压缩格式: {encoding}",
        "ko": "지원하지 않는 압축 형식입니다: {encoding}",
    },
    "fetch.timeout": {
        "ja": "時間内に応答がありませんでした",
        "en": "No response within the time limit",
        "zh": "在规定时间内没有响应",
        "ko": "제한 시간 내에 응답이 없었습니다",
    },
    "fetch.certificate": {
        "ja": "サーバーの証明書を確認できません: {reason}",
        "en": "Cannot verify the server's certificate: {reason}",
        "zh": "无法验证服务器证书: {reason}",
        "ko": "서버 인증서를 확인할 수 없습니다: {reason}",
    },
    "fetch.connect_failed": {
        "ja": "接続できませんでした: {reason}",
        "en": "Could not connect: {reason}",
        "zh": "无法连接: {reason}",
        "ko": "연결할 수 없습니다: {reason}",
    },
    "fetch.comm_failed": {
        "ja": "通信に失敗しました: {error}",
        "en": "Communication failed: {error}",
        "zh": "通信失败: {error}",
        "ko": "통신에 실패했습니다: {error}",
    },
    "fetch.too_big": {
        "ja": "データが大きすぎます(上限{max_bytes:,}バイト)",
        "en": "The data is too large (limit: {max_bytes:,} bytes)",
        "zh": "数据太大(上限{max_bytes:,}字节)",
        "ko": "데이터가 너무 큽니다(상한 {max_bytes:,}바이트)",
    },
    "fetch.cut_off": {
        "ja": "通信が途中で切れました",
        "en": "The connection was cut off midway",
        "zh": "通信中途中断",
        "ko": "통신이 도중에 끊겼습니다",
    },
    # --- コマンドライン ---
    "cli.description": {
        "ja": "ターミナルの中で動く小さなWebブラウザ",
        "en": "A small web browser that runs in the terminal",
        "zh": "在终端中运行的小型网页浏览器",
        "ko": "터미널에서 동작하는 작은 웹 브라우저",
    },
    "cli.url_help": {
        "ja": "最初に開くページのURL",
        "en": "URL of the page to open first",
        "zh": "首先打开的页面网址",
        "ko": "처음에 열 페이지의 URL",
    },
    "cli.install_help": {
        "ja": "ktbコマンドをPATHにインストールして終了する",
        "en": "Install the ktb command on the PATH and exit",
        "zh": "将 ktb 命令安装到 PATH 中并退出",
        "ko": "ktb 명령을 PATH에 설치하고 종료합니다",
    },
    "cli.no_images_help": {
        "ja": "画像を取得も表示もしない",
        "en": "Neither fetch nor display images",
        "zh": "不获取也不显示图片",
        "ko": "이미지를 가져오지도 표시하지도 않습니다",
    },
    "cli.install_with_url": {
        "ja": "--installとURLは同時に指定できません",
        "en": "--install and a URL cannot be specified together",
        "zh": "--install 不能与网址同时指定",
        "ko": "--install과 URL은 동시에 지정할 수 없습니다",
    },
    "cli.install_with_no_images": {
        "ja": "--installと--no-imagesは同時に指定できません",
        "en": "--install and --no-images cannot be specified together",
        "zh": "--install 与 --no-images 不能同时指定",
        "ko": "--install과 --no-images는 동시에 지정할 수 없습니다",
    },
    # --- browser_core ---
    "url.invalid": {
        "ja": "URLの形式が正しくありません",
        "en": "The URL format is invalid",
        "zh": "网址格式不正确",
        "ko": "URL 형식이 올바르지 않습니다",
    },
    "url.scheme_only": {
        "ja": "開けるURLはhttpとhttpsだけです",
        "en": "Only http and https URLs can be opened",
        "zh": "只能打开 http 和 https 网址",
        "ko": "열 수 있는 URL은 http와 https뿐입니다",
    },
    "url.no_host": {
        "ja": "URLにホスト名がありません",
        "en": "The URL has no host name",
        "zh": "网址中没有主机名",
        "ko": "URL에 호스트 이름이 없습니다",
    },
    "url.userinfo": {
        "ja": "ユーザー名やパスワードを含むURLは開けません",
        "en": "URLs containing a user name or password cannot be opened",
        "zh": "无法打开包含用户名或密码的网址",
        "ko": "사용자 이름이나 비밀번호가 포함된 URL은 열 수 없습니다",
    },
    "url.bad_host": {
        "ja": "ホスト名が正しくありません",
        "en": "The host name is invalid",
        "zh": "主机名不正确",
        "ko": "호스트 이름이 올바르지 않습니다",
    },
    "url.empty_input": {
        "ja": "URL、検索語句、またはリンクの番号を入力してください",
        "en": "Enter a URL, search terms, or a link number",
        "zh": "请输入网址、搜索词或链接编号",
        "ko": "URL, 검색어 또는 링크 번호를 입력하세요",
    },
    "form.submit_label": {
        "ja": "送信", "en": "Submit", "zh": "提交", "ko": "전송",
    },
    "form.file_unsupported": {
        "ja": "(ファイルは未対応)",
        "en": "(files not supported)",
        "zh": "(不支持文件)",
        "ko": "(파일 미지원)",
    },
    "form.bad_formaction": {
        "ja": "フォームの送信先(formaction)が正しくありません",
        "en": "The form's destination (formaction) is invalid",
        "zh": "表单的提交目标(formaction)不正确",
        "ko": "폼의 전송 대상(formaction)이 올바르지 않습니다",
    },
    "form.bad_action": {
        "ja": "フォームの送信先(action)が正しくありません",
        "en": "The form's destination (action) is invalid",
        "zh": "表单的提交目标(action)不正确",
        "ko": "폼의 전송 대상(action)이 올바르지 않습니다",
    },
    "form.password_get": {
        "ja": "パスワードを含むフォームはGETでは送信できません",
        "en": "A form containing a password cannot be submitted with GET",
        "zh": "包含密码的表单不能用 GET 提交",
        "ko": "비밀번호가 포함된 폼은 GET으로 전송할 수 없습니다",
    },
    "form.password_http": {
        "ja": "パスワードを含むフォームは、暗号化されない送信先(http)には送信できません",
        "en": "A form containing a password cannot be submitted to an unencrypted destination (http)",
        "zh": "包含密码的表单不能提交到未加密的目标(http)",
        "ko": "비밀번호가 포함된 폼은 암호화되지 않은 대상(http)으로 전송할 수 없습니다",
    },
    "image.alt": {
        "ja": "[画像: {description}]",
        "en": "[Image: {description}]",
        "zh": "[图片: {description}]",
        "ko": "[이미지: {description}]",
    },
    "image.plain": {
        "ja": "[画像]", "en": "[Image]", "zh": "[图片]", "ko": "[이미지]",
    },
    # --- installer ---
    "install.not_source": {
        "ja": "インストール済みのktbからは実行できません。"
        "更新するときは、ソースコードのフォルダで uv run ktb.py --install を実行してください",
        "en": "This cannot be run from an installed ktb. "
        "To update, run uv run ktb.py --install in the source code folder",
        "zh": "无法从已安装的 ktb 运行。"
        "更新时,请在源代码文件夹中运行 uv run ktb.py --install",
        "ko": "설치된 ktb에서는 실행할 수 없습니다. "
        "업데이트하려면 소스 코드 폴더에서 uv run ktb.py --install을 실행하세요",
    },
    "install.no_uv": {
        "ja": "uvが見つかりません。https://docs.astral.sh/uv/ からインストールしてください",
        "en": "uv was not found. Install it from https://docs.astral.sh/uv/",
        "zh": "未找到 uv。请从 https://docs.astral.sh/uv/ 安装",
        "ko": "uv를 찾을 수 없습니다. https://docs.astral.sh/uv/ 에서 설치하세요",
    },
    "install.other_command": {
        "ja": "別のktbコマンドがすでにあるため、中止しました: {other}\n"
        "インストールするには、そのコマンドを取り除くか、PATHから外してください",
        "en": "Aborted because another ktb command already exists: {other}\n"
        "To install, remove that command or take it off the PATH",
        "zh": "已存在另一个 ktb 命令,因此中止: {other}\n"
        "要安装,请删除该命令或将其从 PATH 中移除",
        "ko": "다른 ktb 명령이 이미 있어 중단했습니다: {other}\n"
        "설치하려면 그 명령을 제거하거나 PATH에서 빼세요",
    },
    "install.done": {
        "ja": "ktbコマンドを {bin_dir} にインストールしました",
        "en": "Installed the ktb command in {bin_dir}",
        "zh": "已将 ktb 命令安装到 {bin_dir}",
        "ko": "ktb 명령을 {bin_dir}에 설치했습니다",
    },
    "install.not_on_path": {
        "ja": "\nこの場所にはPATHが通っていません。"
        "uv tool update-shell を実行して、ターミナルを開き直してください",
        "en": "\nThis location is not on the PATH. "
        "Run uv tool update-shell and reopen the terminal",
        "zh": "\n此位置不在 PATH 中。"
        "请运行 uv tool update-shell,然后重新打开终端",
        "ko": "\n이 위치는 PATH에 포함되어 있지 않습니다. "
        "uv tool update-shell을 실행한 뒤 터미널을 다시 여세요",
    },
    "install.failed": {
        "ja": "インストールできませんでした: {error}",
        "en": "Could not install: {error}",
        "zh": "无法安装: {error}",
        "ko": "설치하지 못했습니다: {error}",
    },
}
