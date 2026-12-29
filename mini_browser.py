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
from itertools import takewhile
from urllib.parse import urldefrag

import truststore
from rich.cells import cell_len
from rich.style import Style as RichStyle
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.color import Color
from textual.containers import Horizontal, VerticalScroll
from textual.content import Content
from textual.content import Span as StyleSpan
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
    Nest,
    Page,
    Span,
    Table,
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
            # リダイレクト先に#以降がなければ、元のURLのものを引き継ぐ
            fragment = urldefrag(url).fragment
            if fragment and not urldefrag(final_url).fragment:
                final_url = normalize_url(f"{final_url}#{fragment}")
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


def wrap_preformatted(text: str, width: int) -> list[tuple[int, int]]:
    """空白を残したまま、幅を超えたところだけで折り返す。"""
    if width <= 0 or cell_len(text) <= width:
        return [(0, len(text))]
    lines = []
    start = used = 0
    for index, char in enumerate(text):
        size = cell_len(char)
        if used + size > width and index > start:
            lines.append((start, index))
            start, used = index, 0
        used += size
    lines.append((start, len(text)))
    return lines


# 段階は記号の数で区別できる。色は補助として付ける。(文字色, 背景色)
_HEADING_COLORS = (
    ("#000000", "#ff9800"),  # h1 オレンジ
    ("#ffffff", "#2e7d32"),  # h2 緑
    ("#ffffff", "#1565c0"),  # h3 青
    ("#ffffff", "#7b1fa2"),  # h4 紫
    ("#ffffff", "#00695c"),  # h5 青緑
    ("#ffffff", "#616161"),  # h6 灰
)
_HEADING_STYLES = [
    Style(bold=True, foreground=Color.parse(text), background=Color.parse(background))
    for text, background in _HEADING_COLORS
]
_QUOTE_BAR = "│ "
_COLUMN_SEPARATOR = " │ "
_MIN_TEXT_WIDTH = 4


def render_spans(spans: tuple[Span, ...], base: Style = Style()) -> Content:
    """リンクに下線とクリックの動作を付ける。"""
    parts = []
    for span in spans:
        style = base
        if span.link is not None:
            style += Style(underline=True)
            style += Style.from_meta({"@click": f"app.open_link({span.link})"})
        parts.append((span.text, style))
    # ページの文字列はマークアップとして解釈させない(assembleは解釈しない)
    return Content.assemble(*parts)


def _wrap(content: Content, width: int, wrapper=wrap_line) -> list[Content]:
    """contentを折り返す。装飾の範囲は、重ならずに前から順に並んでいること。

    Contentの切り出しは毎回すべての装飾を調べるため、行とリンクの多いページで
    画面が固まる。ここでは装飾を前から順に1度だけたどる。
    """
    text = content.plain
    spans = content.spans
    first = 0  # まだ終わっていない最初の装飾
    lines = []
    offset = 0
    for line in text.split("\n"):
        for start, end in wrapper(line, width):
            start, end = offset + start, offset + end
            while first < len(spans) and spans[first].end <= start:
                first += 1
            line_spans = []
            for index in range(first, len(spans)):
                span = spans[index]
                if span.start >= end:
                    break
                line_spans.append(
                    StyleSpan(max(span.start, start) - start, min(span.end, end) - start, span.style)
                )
            lines.append(Content(text[start:end], line_spans))
        offset += len(line) + 1
    return lines


def _nest_prefix(nest: tuple[Nest, ...], width: int) -> str:
    """引用の線と、箇条書きの字下げ。深すぎるときは、外側から省く。"""
    limit = max(width // 4, 1)  # 1段が2桁なので、幅の半分まで
    return "".join(_QUOTE_BAR if item is Nest.QUOTE else "  " for item in nest[-limit:])


def render_block(block: Block, width: int) -> list[Content]:
    """1つのブロックを、折り返し済みの行にする。"""
    base = Style()
    marker = ""
    nest = block.nest
    if block.kind is BlockKind.HEADING:
        base = _HEADING_STYLES[block.level - 1]
        marker = "#" * block.level + " "
    elif block.kind is BlockKind.LIST_ITEM:
        nest = nest[:-1]  # 最も内側の字下げの代わりに、印を置く
        marker = "・" if block.number is None else f"{block.number}. "

    prefix = _nest_prefix(nest, width)
    text_width = max(width - cell_len(prefix) - cell_len(marker), _MIN_TEXT_WIDTH)
    if block.table is not None:
        lines = render_table(block.table, text_width)
    else:
        wrapper = wrap_preformatted if block.kind is BlockKind.PREFORMATTED else wrap_line
        lines = _wrap(render_spans(block.spans, base), text_width, wrapper)

    if block.kind is BlockKind.HEADING:
        # 背景色の帯を、行の端まで伸ばす
        lines = [
            Content.assemble(line, (" " * (text_width - cell_len(line.plain)), base))
            for line in lines
        ]

    hanging = " " * cell_len(marker)
    return [
        Content.assemble(prefix, (marker if index == 0 else hanging, base), line)
        for index, line in enumerate(lines)
    ]


def render_table(table: Table, width: int) -> list[Content]:
    """列をそろえた表。幅に収まらなければ、1行ずつ「列名: 値」にする。

    ただし、見出しのない表は、見た目のために使われていることが多い。
    幅に収まらないときは、仮の列名を付けずに普通の文章にする。
    列の位置が分からない表も、別の列の見出しを付けないよう文章にする。
    """
    if not table.has_columns:
        return _render_prose(table, width)

    # セルのtextは、表示する文字(リンクの番号を含む)と同じ
    widths = [0] * table.column_count
    for row in table.rows:
        for cell in row:
            if cell.colspan == 1 and not cell.repeated:
                widths[cell.column] = max(widths[cell.column], cell_len(cell.text))
    for row in table.rows:
        for cell in row:
            if cell.colspan > 1 and not cell.repeated:
                last = cell.column + cell.colspan - 1
                shortage = cell_len(cell.text) - _span_width(widths, cell.column, cell.colspan)
                widths[last] += max(shortage, 0)
    if _span_width(widths, 0, len(widths)) > width:
        return _render_records(table, width) if table.has_heading else _render_prose(table, width)

    lines = []
    for index, row in enumerate(table.rows):
        base = Style(bold=True) if index < table.header_rows else Style()
        parts: list[Content] = []
        column = 0
        for cell in row:
            parts += [Content(" " * size) for size in widths[column : cell.column]]
            size = _span_width(widths, cell.column, cell.colspan)
            content = Content("") if cell.repeated else render_spans(cell.spans, base)
            parts.append(content + " " * (size - cell_len(content.plain)))
            column = cell.column + cell.colspan
        parts += [Content(" " * size) for size in widths[column:]]
        lines.append(Content(_COLUMN_SEPARATOR).join(parts))
        if index == table.header_rows - 1:
            lines.append(Content("─┼─".join("─" * size for size in widths)))
    return lines


def _span_width(widths: list[int], column: int, count: int) -> int:
    return sum(widths[column : column + count]) + len(_COLUMN_SEPARATOR) * (count - 1)


def _render_prose(table: Table, width: int) -> list[Content]:
    """表の1行を1つの段落にし、セルの中身を順につなげる。"""
    lines: list[Content] = []
    for row in table.rows:
        if lines:
            lines.append(Content(""))
        cells = [render_spans(cell.spans) for cell in row if cell.spans and not cell.repeated]
        lines += _wrap(Content(" ").join(cells), width)
    return lines


def _render_records(table: Table, width: int) -> list[Content]:
    """表の1行を、「列名: 値」の並びにする。表の行の間は空ける。"""
    names: dict[int, list[Content]] = {}
    body = list(table.rows[table.header_rows :])
    for row in reversed(table.rows[: table.header_rows]):
        if table.is_title_row(row):
            body.insert(0, row)  # 題名は列名にせず、先頭に表示する
    for row in table.rows[: table.header_rows]:
        if table.is_title_row(row):
            continue
        for cell in row:
            if cell.spans and not cell.repeated:
                for column in range(cell.column, cell.column + cell.colspan):
                    names.setdefault(column, []).append(render_spans(cell.spans, Style(bold=True)))

    lines: list[Content] = []
    for row in body:
        if lines:
            lines.append(Content(""))
        cells = [cell for cell in row if cell.spans]
        row_name = None
        if not names and len(cells) == 2 and cells[0].is_header and not cells[1].is_header:
            # 列名がなく左端が<th>の表では、その<th>が値の名前になっている
            row_name = render_spans(cells.pop(0).spans, Style(bold=True))
        for cell in cells:
            value = render_spans(cell.spans)
            if row_name is not None:
                value = Content.assemble(row_name, ": ", value)
            elif not table.is_title_row(row):
                default = [Content.styled(f"列{cell.column + 1}", Style(bold=True))]
                name = Content(" ").join(names.get(cell.column, default))
                value = Content.assemble(name, ": ", value)
            first, *_ = _wrap(value, width)
            lines.append(first)
            rest = value[len(first.plain) :]
            if rest.plain.strip():
                skipped = len(rest.plain) - len(rest.plain.lstrip(" "))
                indent = "  " if width > _MIN_TEXT_WIDTH else ""
                for line in _wrap(rest[skipped:], width - len(indent)):
                    lines.append(Content(indent) + line)
    return lines


def layout_page(page: Page, width: int) -> tuple[Content, list[int]]:
    """ページ全体の表示内容と、各ブロックが始まる行の番号を返す。"""
    lines: list[Content] = []
    starts: list[int] = []
    previous: Block | None = None
    for block in page.blocks:
        # 続いた箇条書きの間だけは空行を入れない
        if previous and not (previous.kind is block.kind is BlockKind.LIST_ITEM):
            shared = tuple(
                a for a, _ in takewhile(lambda pair: pair[0] is pair[1], zip(previous.nest, block.nest))
            )
            lines.append(Content(_nest_prefix(shared, width).rstrip()))
        starts.append(len(lines))
        lines += render_block(block, width)
        previous = block
    if not lines:
        return Content("(表示できる本文がありません)"), []
    return Content("\n").join(lines), starts


def render_page(page: Page, width: int) -> Content:
    return layout_page(page, width)[0]


class PageView(Static):
    """ページの本文。幅が変わると折り返し直す。"""

    def __init__(self) -> None:
        super().__init__(id="page")
        self._page: Page | None = None
        self._wrapped_width = 0
        self._block_lines: list[int] = []

    def show(self, page: Page) -> None:
        self._page = page
        self._redraw()

    @property
    def link_style(self) -> RichStyle:
        # Textualの既定の動作では、見出しの中のリンクまで本文用の文字色になり、
        # 背景色によっては読めない。色は変えず、下線だけを付ける
        return RichStyle(underline=True)

    def line_of(self, block_index: int) -> int:
        """ブロックが始まる行の番号。"""
        return self._block_lines[block_index]

    def on_resize(self, event: Resize) -> None:
        if event.size.width != self._wrapped_width:
            self._redraw()

    def _redraw(self) -> None:
        if self._page is not None:
            self._wrapped_width = self.size.width
            content, self._block_lines = layout_page(self._page, self._wrapped_width)
            self.update(content)


# --- 画面 -------------------------------------------------------------------

Fetcher = Callable[[str], Page]


class MiniBrowser(App[None]):
    TITLE = "Mini Browser"
    ENABLE_COMMAND_PALETTE = False  # Ctrl+Pを「戻る」に使う

    CSS = """
    #body { height: 1fr; padding: 0 1; scrollbar-gutter: stable; }
    #page { height: auto; }
    #bar { height: 1; background: $panel; }
    #mode { width: auto; text-style: bold; }
    #status { width: 1fr; height: 1; padding: 0 1; }
    #status.error { background: $error; color: $text; }
    """

    # 入力欄で文字を打っている間も効くよう、priorityを付ける
    BINDINGS = [
        Binding("ctrl+p", "back", "戻る", priority=True),
        Binding("ctrl+n", "forward", "進む", priority=True),
        Binding("ctrl+r", "reload", "再読込", priority=True),
        Binding("ctrl+t", "toggle_view", "本文/全体", priority=True),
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
        self.page: Page | None = None  # 開いているページの全体
        self.view: Page | None = None  # 表示している範囲。pageかpage.main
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
        with Horizontal(id="bar"):
            yield Static("", id="mode", markup=False)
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
        url = self.view.link_url(number) if self.view else None
        if url is None:
            self._show_status("その番号のリンクはありません", error=True)
        elif is_same_page_link(self.page.url, url):
            # 取得し直さず、履歴にも追加しない
            if self._go_to_fragment(urldefrag(url).fragment):
                self._show_status(f"[{number}]の位置に移動しました")
            else:
                message = f"[{number}]の移動先が、このページの中に見つかりません"
                self._show_status(message, error=True)
        else:
            self._load(url, Navigation.VISIT)

    def action_back(self) -> None:
        self._move(Navigation.BACK, "これより前のページはありません")

    def action_forward(self) -> None:
        self._move(Navigation.FORWARD, "これより先のページはありません")

    def action_reload(self) -> None:
        self._move(Navigation.RELOAD, "再読込するページがありません")

    def action_toggle_view(self) -> None:
        if self.page is None:
            self._show_status("表示しているページがありません", error=True)
        elif self.page.main is None:
            self._show_status("本文が見つからないため、ページ全体を表示しています")
        else:
            self._show_view(self.page.main if self.view is self.page else self.page)
            self._show_summary()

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
        self._show_view(page.main or page)
        self._go_to_fragment(urldefrag(page.url).fragment)
        address = self.query_one("#address", Input)
        # 取得中に入力を始めていたら、その内容を残す
        if address.value == self._address_at_request:
            address.value = page.url
            address.select_all()  # 続けて番号を打てば置き換わる
        self._show_summary()

    # 表示

    def _show_view(self, view: Page) -> None:
        """表示する範囲を切り替え、先頭に移動する。"""
        self.view = view
        self.query_one(PageView).show(view)
        self.query_one("#mode", Static).update(
            " [ページ全体]" if view is self.page else " [本文のみ]"
        )
        self.query_one("#body", VerticalScroll).scroll_home(animate=False)

    def _go_to_fragment(self, fragment: str) -> bool:
        """#以降が指す位置に移動する。本文になければ、ページ全体から探す。"""
        if not fragment or self.page is None or self.view is None:
            return False
        index = self.view.find_anchor(fragment)
        if index is None:
            index = self.page.find_anchor(fragment)
            if index is None:
                return False
            self._show_view(self.page)
        # 表示した内容の高さが決まってから移動する
        self.call_after_refresh(self._scroll_to_block, self.view, index)
        return True

    def _scroll_to_block(self, view: Page, index: int) -> None:
        if view is self.view:  # 待っている間に、表示が変わっていないとき
            line = self.query_one(PageView).line_of(index)
            self.query_one("#body", VerticalScroll).scroll_to(y=line, animate=False)

    def _show_summary(self) -> None:
        self._show_status(f"{self.view.title or '(無題)'} — リンク{len(self.view.links)}件")

    def _show_status(self, message: str, *, error: bool = False) -> None:
        status = self.query_one("#status", Static)
        # エラーの説明には、サーバーから届いた文字が含まれることがある
        status.update(remove_control_chars(message).replace("\n", " "))
        status.set_class(error, "error")


def main() -> None:
    MiniBrowser(sys.argv[1] if len(sys.argv) > 1 else None).run()


if __name__ == "__main__":
    main()
