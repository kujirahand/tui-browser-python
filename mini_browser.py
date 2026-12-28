"""ターミナルの中で動く小さなWebブラウザ: 画面(Textual)と通信(urllib.request)。"""

from __future__ import annotations

import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from http.client import HTTPException

import truststore
from rich.cells import cell_len
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.content import Content
from textual.events import Resize
from textual.message import Message
from textual.style import Style
from textual.widgets import Footer, Input, Static

from browser_core import (
    Block,
    BlockKind,
    History,
    InvalidURLError,
    Navigation,
    Page,
    decode_body,
    is_same_page_link,
    link_number_from_input,
    normalize_url,
    parse_html,
    parse_plain_text,
    remove_control_chars,
    url_from_input,
)

# --- 通信 -------------------------------------------------------------------

TIMEOUT_SECONDS = 10.0
MAX_BODY_BYTES = 5 * 1024 * 1024
USER_AGENT = "tui-browser-python/0.1"
_HTML_TYPES = ("text/html", "application/xhtml+xml")
_CHUNK_BYTES = 64 * 1024


class FetchError(Exception):
    """ページの取得の失敗。メッセージはそのまま画面に表示できる。"""


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """リダイレクト先もhttpとhttpsだけに限る。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            newurl = normalize_url(newurl)
        except InvalidURLError as error:
            raise FetchError(f"リダイレクト先を開けません: {error}") from error
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_page(
    url: str, *, timeout: float = TIMEOUT_SECONDS, max_bytes: int = MAX_BODY_BYTES
) -> Page:
    """ページを取得して解析する。失敗したらFetchErrorを送出する。"""
    try:
        request = urllib.request.Request(
            normalize_url(url),
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.8",
            },
        )
        # 証明書はOSの証明書ストアで検証する。Pythonが既定で参照する証明書ファイルは、
        # 環境によって(uvで入れたmacOSのPythonなど)ルート証明書が足りない
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        opener = urllib.request.build_opener(
            _SafeRedirectHandler, urllib.request.HTTPSHandler(context=context)
        )
        deadline = time.monotonic() + timeout
        with opener.open(request, timeout=timeout) as response:
            headers = response.headers
            # Content-Typeがないと、get_content_type()はtext/plainを返す
            content_type = headers.get_content_type() if "Content-Type" in headers else "text/html"
            if content_type not in (*_HTML_TYPES, "text/plain"):
                raise FetchError(f"表示できない種類のデータです: {content_type}")
            encoding = headers.get("Content-Encoding", "identity").strip().lower()
            if encoding not in ("", "identity"):
                raise FetchError(f"対応していない圧縮形式です: {encoding}")
            body = _read_body(response, deadline, max_bytes)
            final_url = normalize_url(response.geturl())
            charset = headers.get_content_charset()
    except urllib.error.HTTPError as error:
        error.close()
        raise FetchError(f"HTTP {error.code} {error.reason}".rstrip()) from error
    except InvalidURLError as error:
        raise FetchError(str(error)) from error
    except TimeoutError as error:
        raise FetchError("時間内に応答がありませんでした") from error
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise FetchError("時間内に応答がありませんでした") from error
        if isinstance(error.reason, ssl.SSLCertVerificationError):
            reason = error.reason.verify_message
            raise FetchError(f"サーバーの証明書を確認できません: {reason}") from error
        raise FetchError(f"接続できませんでした: {error.reason}") from error
    except (OSError, HTTPException) as error:
        raise FetchError(f"通信に失敗しました: {error or type(error).__name__}") from error

    text = decode_body(body, charset)
    if content_type == "text/plain":
        return parse_plain_text(text, final_url)
    return parse_html(text, final_url)


def _read_body(response, deadline: float, max_bytes: int) -> bytes:
    """本文を読む。少しずつ送り続けるサーバーも、期限で打ち切る。"""
    body = bytearray()
    while chunk := response.read1(_CHUNK_BYTES):
        body += chunk
        if len(body) > max_bytes:
            raise FetchError(f"ページが大きすぎます(上限{max_bytes:,}バイト)")
        if time.monotonic() > deadline:
            raise TimeoutError
    expected = response.headers.get("Content-Length", "")
    if expected.isdecimal() and "Transfer-Encoding" not in response.headers:
        if len(body) < int(expected):
            raise FetchError("通信が途中で切れました")
    return bytes(body)


# --- 本文の描画 -------------------------------------------------------------

_NO_BREAK_BEFORE = frozenset("、。，．,.:;!?！？：；)]}）」』】〕〉》］｝・ー…ぁぃぅぇぉっゃゅょァィゥェォッャュョ々\u200d")
_NO_BREAK_AFTER = frozenset("([{（「『【〔〈《［｛]\u200d")  # 「]」は番号とリンク名を離さないため


def wrap_line(text: str, width: int) -> list[tuple[int, int]]:
    """改行を含まない1行を幅widthで折り返し、各行の(開始, 終了)を返す。

    Textual標準の折り返しは空白だけを区切りにするため、空白のない日本語の
    リンクが丸ごと次の行に送られてしまう。ここでは全角文字の間でも折り返す。
    """
    if width <= 0 or cell_len(text) <= width:
        return [(0, len(text))]

    lines = []
    start = used = 0
    break_at = None  # この行で最後に見つけた、折り返せる位置
    previous_wide = False
    index = 0
    while index < len(text):
        char = text[index]
        size = cell_len(char)
        if index > start and char != " ":
            previous = text[index - 1]
            if previous == " " or (
                (size == 2 or previous_wide)
                and size > 0
                and char not in _NO_BREAK_BEFORE
                and previous not in _NO_BREAK_AFTER
            ):
                break_at = index
        if used + size > width and index > start and char != " ":
            end = break_at if break_at is not None else index
            lines.append((start, start + len(text[start:end].rstrip(" "))))
            start = index = end
            used = 0
            break_at = None
            previous_wide = False
            continue
        used += size
        previous_wide = size == 2
        index += 1
    lines.append((start, start + len(text[start:].rstrip(" "))))
    return lines


def render_block(block: Block, width: int) -> Content:
    """1つのブロックを、折り返し済みのContentにする。"""
    base = Style(bold=True) if block.kind is BlockKind.HEADING else Style()
    parts: list[tuple[str, Style]] = []
    if block.kind is BlockKind.LIST_ITEM:
        parts.append(("• ", base))
    for span in block.spans:
        style = base
        if span.link is not None:
            style += Style(underline=True)
            style += Style.from_meta({"@click": f"app.open_link({span.link})"})
        parts.append((span.text, style))
    # ページの文字列はマークアップとして解釈させない(assembleは解釈しない)
    content = Content.assemble(*parts)

    lines = []
    offset = 0
    for line in content.plain.split("\n"):
        lines += [content[offset + start : offset + end] for start, end in wrap_line(line, width)]
        offset += len(line) + 1
    return Content("\n").join(lines)


def render_page(page: Page, width: int) -> Content:
    """ページ全体を描画する。続いた箇条書きの間だけは空行を入れない。"""
    parts: list[Content] = []
    previous: BlockKind | None = None
    for block in page.blocks:
        if previous is not None:
            both_items = previous is block.kind is BlockKind.LIST_ITEM
            parts.append(Content("\n" if both_items else "\n\n"))
        parts.append(render_block(block, width))
        previous = block.kind
    return Content("").join(parts) if parts else Content("(表示できる本文がありません)")


class PageView(Static):
    """ページの本文。幅が変わると折り返し直す。"""

    def __init__(self) -> None:
        super().__init__(id="page")
        self._page: Page | None = None
        self._wrapped_width = 0

    def show(self, page: Page) -> None:
        self._page = page
        self._redraw()

    def on_resize(self, event: Resize) -> None:
        if event.size.width != self._wrapped_width:
            self._redraw()

    def _redraw(self) -> None:
        if self._page is not None:
            self._wrapped_width = self.size.width
            self.update(render_page(self._page, self._wrapped_width))


# --- 画面 -------------------------------------------------------------------

Fetcher = Callable[[str], Page]


class MiniBrowser(App[None]):
    TITLE = "Mini Browser"
    ENABLE_COMMAND_PALETTE = False  # Ctrl+Pを「戻る」に使う

    CSS = """
    #body { height: 1fr; padding: 0 1; scrollbar-gutter: stable; }
    #page { height: auto; }
    #status { height: 1; padding: 0 1; background: $panel; }
    #status.error { background: $error; color: $text; }
    """

    # 入力欄で文字を打っている間も効くよう、priorityを付ける
    BINDINGS = [
        Binding("ctrl+p", "back", "戻る", priority=True),
        Binding("ctrl+n", "forward", "進む", priority=True),
        Binding("ctrl+r", "reload", "再読込", priority=True),
        Binding("ctrl+l", "focus_address", "入力欄", priority=True),
        Binding("ctrl+q", "quit", "終了", priority=True),
        Binding("up", "scroll_body('up')", show=False),
        Binding("down", "scroll_body('down')", show=False),
        Binding("pageup", "scroll_body('page_up')", show=False),
        Binding("pagedown", "scroll_body('page_down')", show=False),
    ]

    class FetchFinished(Message):
        """別スレッドでの取得が終わった。"""

        def __init__(self, request_id: int, result: Page | str) -> None:
            super().__init__()
            self.request_id = request_id
            self.result = result  # 成功ならPage、失敗ならエラーの説明

    def __init__(self, start_url: str | None = None, fetcher: Fetcher = fetch_page) -> None:
        super().__init__()
        self.history = History()
        self.page: Page | None = None
        self._fetcher = fetcher
        self._start_url = start_url
        self._request_id = 0
        self._navigation = Navigation.VISIT
        self._address_at_request = ""

    def compose(self) -> ComposeResult:
        yield Input(placeholder="URL、またはリンクの番号", id="address")
        # 本文はフォーカスを受け取らない。常に入力欄へ番号を打てるようにする
        with VerticalScroll(id="body", can_focus=False):
            yield PageView()
        yield Static("URLを入力してEnterを押してください", id="status", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        address = self.query_one("#address", Input)
        address.focus()
        if self._start_url:
            address.value = self._start_url
            self._open_input(self._start_url)

    # 操作

    def on_input_submitted(self, event: Input.Submitted) -> None:
        number = link_number_from_input(event.value)
        if number is None:
            self._open_input(event.value)
        else:
            self.action_open_link(number)

    def action_open_link(self, number: int) -> None:
        url = self.page.link_url(number) if self.page else None
        if url is None:
            self._show_status("その番号のリンクはありません", error=True)
        elif is_same_page_link(self.page.url, url):
            # 取得し直さない。見出しの位置へのスクロールには、まだ対応していない
            self._show_status(f"[{number}]は、このページの中へのリンクです")
        else:
            self._load(url, Navigation.VISIT)

    def action_back(self) -> None:
        self._move(Navigation.BACK, "これより前のページはありません")

    def action_forward(self) -> None:
        self._move(Navigation.FORWARD, "これより先のページはありません")

    def action_reload(self) -> None:
        self._move(Navigation.RELOAD, "再読込するページがありません")

    def action_focus_address(self) -> None:
        address = self.query_one("#address", Input)
        address.focus()
        address.select_all()

    def action_scroll_body(self, direction: str) -> None:
        body = self.query_one("#body", VerticalScroll)
        getattr(body, f"scroll_{direction}")(animate=False)

    # ページの取得

    def _open_input(self, text: str) -> None:
        try:
            url = url_from_input(text)
        except InvalidURLError as error:
            self._show_status(str(error), error=True)
        else:
            self._load(url, Navigation.VISIT)

    def _move(self, navigation: Navigation, message: str) -> None:
        url = self.history.target(navigation)
        if url is None:
            self._show_status(message, error=True)
        else:
            self._load(url, navigation)

    def _load(self, url: str, navigation: Navigation) -> None:
        # 番号が変わることで、先に始めた取得の結果は無視される
        self._request_id += 1
        self._navigation = navigation
        self._address_at_request = self.query_one("#address", Input).value
        self._show_status(f"取得中: {url}")
        # Textualのスレッドワーカーは終了時に通信の完了を待つため、
        # すぐに終了できるデーモンスレッドを使う
        threading.Thread(target=self._fetch, args=(self._request_id, url), daemon=True).start()

    def _fetch(self, request_id: int, url: str) -> None:
        """別スレッドで動く。画面には触れず、結果をメッセージで送る。"""
        result: Page | str
        try:
            result = self._fetcher(url)
        except FetchError as error:
            result = str(error)
        except Exception as error:  # 想定外でも「取得中」のまま止まらないようにする
            result = f"ページを処理できませんでした: {type(error).__name__}: {error}"
        try:
            self.post_message(self.FetchFinished(request_id, result))
        except RuntimeError:
            pass  # アプリが先に終了した

    def on_mini_browser_fetch_finished(self, message: FetchFinished) -> None:
        if message.request_id != self._request_id:
            return
        if isinstance(message.result, str):
            self._show_status(f"エラー: {message.result}", error=True)
            return

        page = message.result
        self.history.commit(self._navigation, page.url)
        self.page = page
        self.query_one(PageView).show(page)
        self.query_one("#body", VerticalScroll).scroll_home(animate=False)
        address = self.query_one("#address", Input)
        # 取得中に入力を始めていたら、その内容を残す
        if address.value == self._address_at_request:
            address.value = page.url
            address.select_all()  # 続けて番号を打てば置き換わる
        self._show_status(f"{page.title or '(無題)'} — リンク{len(page.links)}件")

    def _show_status(self, message: str, *, error: bool = False) -> None:
        status = self.query_one("#status", Static)
        # エラーの説明には、サーバーから届いた文字が含まれることがある
        status.update(remove_control_chars(message).replace("\n", " "))
        status.set_class(error, "error")


def main() -> None:
    MiniBrowser(sys.argv[1] if len(sys.argv) > 1 else None).run()


if __name__ == "__main__":
    main()
