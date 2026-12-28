"""ブラウザの中核: HTMLの解析、URLの解決、履歴、文字の無害化。

画面(Textual)にも通信(urllib.request)にも依存しない。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from html.parser import HTMLParser
from urllib.parse import quote, urldefrag, urljoin, urlsplit, urlunsplit

# --- 文字の無害化 -----------------------------------------------------------

# 表示順を入れ替えて、URLや文章を偽装できる双方向制御文字
_BIDI_CONTROLS = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_LINE_SEPARATORS = frozenset("\u2028\u2029")


def remove_control_chars(text: str) -> str:
    """端末に影響する制御文字を取り除く。改行は残し、タブは空白にする。"""
    if text.isascii() and text.isprintable():
        return text
    result = []
    for char in text.replace("\r\n", "\n").replace("\r", "\n"):
        if char == "\n":
            result.append(char)
        elif char == "\t":
            result.append("    ")
        elif char in _LINE_SEPARATORS:
            result.append(" ")
        elif char in _BIDI_CONTROLS:
            continue
        else:
            category = unicodedata.category(char)
            if category == "Cs":  # 単独のサロゲートは端末に出力できない
                result.append("\ufffd")
            elif category != "Cc":
                result.append(char)
    return "".join(result)


# --- URL --------------------------------------------------------------------


class InvalidURLError(ValueError):
    """開けないURL。メッセージはそのまま画面に表示できる。"""


_ALLOWED_SCHEMES = ("http", "https")
_SCHEME = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*:")
_HOST_AND_PORT = re.compile(r"[^/?#:]+:\d+(?=[/?#]|$)")
_DNS_HOST = re.compile(r"[A-Za-z0-9._-]+")
_IPV6_HOST = re.compile(r"[0-9A-Fa-f:.]+")
_URL_SAFE = "%/:=&?~+!$,;'@()*[]"


def normalize_url(url: str) -> str:
    """http/httpsのURLを検証し、通信に使えるASCIIの形にそろえる。"""
    url = remove_control_chars(url).strip()
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError as error:
        raise InvalidURLError("URLの形式が正しくありません") from error

    if parts.scheme not in _ALLOWED_SCHEMES:
        raise InvalidURLError("開けるURLはhttpとhttpsだけです")
    if not host:
        raise InvalidURLError("URLにホスト名がありません")
    if parts.username is not None or parts.password is not None:
        raise InvalidURLError("ユーザー名やパスワードを含むURLは開けません")

    if ":" in host:
        valid = _IPV6_HOST.fullmatch(host)
        netloc = f"[{host}]"
    else:
        try:
            netloc = host.encode("idna").decode("ascii")
        except UnicodeError as error:
            raise InvalidURLError("ホスト名が正しくありません") from error
        valid = _DNS_HOST.fullmatch(netloc)
    if not valid:
        raise InvalidURLError("ホスト名が正しくありません")
    if port is not None:
        netloc += f":{port}"

    return urlunsplit(
        (
            parts.scheme,
            netloc,
            _quote(parts.path) or "/",
            _quote(parts.query),
            _quote(parts.fragment),
        )
    )


def _quote(text: str) -> str:
    return quote(text, safe=_URL_SAFE, errors="replace")


def url_from_input(text: str) -> str:
    """入力欄の文字列をURLにする。スキームがなければhttpsを補う。"""
    text = text.strip()
    if not text:
        raise InvalidURLError("URLかリンクの番号を入力してください")
    if text.startswith("//"):
        text = "https:" + text
    elif _HOST_AND_PORT.match(text) or not _SCHEME.match(text):
        text = "https://" + text
    return normalize_url(text)


def link_number_from_input(text: str) -> int | None:
    """入力が数字だけならリンクの番号を返す。それ以外はNone。"""
    text = text.strip()
    if not text.isdecimal():
        return None
    # 極端に長い数字はintへの変換が失敗する。どのみち該当するリンクはない
    return int(text) if len(text) <= 9 else 0


def resolve_link(base_url: str, href: str) -> str:
    """ページ内のhrefを絶対URLにする。"""
    try:
        joined = urljoin(base_url, href.strip())
    except ValueError as error:
        raise InvalidURLError("URLの形式が正しくありません") from error
    return normalize_url(joined)


def is_same_page_link(page_url: str, link_url: str) -> bool:
    """link_urlが、表示中のページの中の位置(#見出し)を指すかを返す。"""
    link_base, fragment = urldefrag(link_url)
    return bool(fragment) and link_base == urldefrag(page_url).url


# --- 履歴 -------------------------------------------------------------------


class Navigation(Enum):
    """ページの開き方。"""

    VISIT = "visit"
    BACK = "back"
    FORWARD = "forward"
    RELOAD = "reload"


class History:
    """閲覧履歴。

    target()で移動先を調べ、取得に成功してからcommit()で確定する。
    取得に失敗したときはcommit()を呼ばなければ、履歴は変わらない。
    """

    _OFFSETS = {Navigation.BACK: -1, Navigation.FORWARD: 1, Navigation.RELOAD: 0}

    def __init__(self) -> None:
        self._urls: list[str] = []
        self._index = -1

    @property
    def urls(self) -> tuple[str, ...]:
        return tuple(self._urls)

    @property
    def current(self) -> str | None:
        return self._urls[self._index] if self._urls else None

    def target(self, navigation: Navigation) -> str | None:
        """戻る・進む・再読込の移動先。移動できなければNone。"""
        index = self._index + self._OFFSETS[navigation]
        return self._urls[index] if 0 <= index < len(self._urls) else None

    def commit(self, navigation: Navigation, url: str) -> None:
        """移動を確定する。urlはリダイレクト後の最終的なURL。"""
        if navigation is Navigation.VISIT:
            if url != self.current:
                del self._urls[self._index + 1 :]
                self._urls.append(url)
                self._index += 1
            return
        if self.target(navigation) is None:
            raise ValueError(f"移動先がありません: {navigation}")
        self._index += self._OFFSETS[navigation]
        self._urls[self._index] = url


# --- 文書 -------------------------------------------------------------------


class BlockKind(Enum):
    TEXT = "text"
    HEADING = "heading"
    LIST_ITEM = "list_item"
    PREFORMATTED = "preformatted"


@dataclass(frozen=True)
class Span:
    """同じ性質の文字の並び。linkはリンクの番号(1から)。"""

    text: str
    link: int | None = None


@dataclass(frozen=True)
class Block:
    """段落や見出しなど、前後で改行されるまとまり。"""

    kind: BlockKind
    spans: tuple[Span, ...]

    @property
    def text(self) -> str:
        return "".join(span.text for span in self.spans)


@dataclass(frozen=True)
class Page:
    """表示する内容。文字列はすべて無害化済み。"""

    url: str
    title: str = ""
    blocks: tuple[Block, ...] = ()
    links: tuple[str, ...] = field(default=())

    def link_url(self, number: int) -> str | None:
        """リンクの番号(1から)に対応するURL。"""
        return self.links[number - 1] if 1 <= number <= len(self.links) else None


# --- 文字コード -------------------------------------------------------------

_BOMS = (
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xff\xfe", "utf-16-le"),
    (b"\xfe\xff", "utf-16-be"),
)
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w.:-]+)""", re.IGNORECASE)
_META_SEARCH_BYTES = 4096
# Webでの実際の使われ方に合わせ、上位互換の文字コードで読む
_CHARSET_ALIASES = {
    "shift_jis": "cp932",
    "shift-jis": "cp932",
    "sjis": "cp932",
    "x-sjis": "cp932",
    "windows-31j": "cp932",
    "x-euc-jp": "euc_jp",
    "gb2312": "gb18030",
    "gbk": "gb18030",
    "iso-8859-1": "cp1252",
    "us-ascii": "cp1252",
}


def decode_body(body: bytes, header_charset: str | None = None) -> str:
    """BOM、HTTPヘッダー、metaタグ、UTF-8の順で文字コードを決めて復号する。"""
    for bom, encoding in _BOMS:
        if body.startswith(bom):
            return body[len(bom) :].decode(encoding, errors="replace")

    candidates = []
    if header_charset:
        candidates.append(header_charset)
    if match := _META_CHARSET.search(body[:_META_SEARCH_BYTES]):
        charset = match.group(1).decode("ascii", errors="ignore")
        # metaタグをASCIIとして読めた時点で、UTF-16という指定は誤り
        if not charset.lower().startswith("utf-16"):
            candidates.append(charset)

    for charset in candidates:
        name = charset.strip().lower()
        try:
            return body.decode(_CHARSET_ALIASES.get(name, name), errors="replace")
        except (LookupError, ValueError):  # 未知の、または文字用でないコーデック
            continue
    return body.decode("utf-8", errors="replace")


# --- HTMLの解析 -------------------------------------------------------------

_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_HIDDEN_TAGS = frozenset({"script", "style", "template"})
_CELL_TAGS = frozenset({"td", "th", "option"})
_BLOCK_TAGS = _HEADING_TAGS | {
    "address", "article", "aside", "blockquote", "body", "caption", "center",
    "dd", "details", "dialog", "div", "dl", "dt", "fieldset", "figcaption",
    "figure", "footer", "form", "header", "hr", "legend", "li", "main", "menu",
    "nav", "ol", "p", "pre", "section", "summary", "table", "tbody", "tfoot",
    "thead", "tr", "ul",
}  # fmt: skip
# nbspなどを残すため、\sではなくHTMLの定義する空白だけをまとめる
_HTML_SPACES = re.compile(r"[ \t\n\r\f]+")


def parse_html(html: str, url: str) -> Page:
    """HTMLを、表示用のPageにする。"""
    parser = _PageParser(url)
    parser.feed(html)
    parser.close()
    return parser.build()


def parse_plain_text(text: str, url: str) -> Page:
    """プレーンテキストを、整形済みの1ブロックにする。"""
    text = remove_control_chars(text).strip("\n")
    blocks = (Block(BlockKind.PREFORMATTED, (Span(text),)),) if text.strip() else ()
    return Page(url=url, blocks=blocks)


class _PageParser(HTMLParser):
    def __init__(self, url: str) -> None:
        super().__init__(convert_charrefs=True)
        self._url = url
        self._base_url = url
        self._base_found = False

        self._title: list[str] = []
        self._title_done = False
        self._in_title = False

        self._blocks: list[Block] = []
        self._spans: list[Span] = []
        self._links: list[str] = []

        self._hidden: list[str] = []
        self._heading = False
        self._pre_depth = 0
        self._list_item = False

        # リンクは中身が現れたときに番号を付ける。中身のない<a>で番号が
        # 欠けたり、「[1]」だけが表示されたりするのを防ぐ。
        self._link_target: str | None = None
        self._link_label = ""
        self._link_number: int | None = None

    def build(self) -> Page:
        self._end_link()
        self._flush()
        return Page(
            url=self._url,
            title=_clean("".join(self._title)).strip(),
            blocks=tuple(self._blocks),
            links=tuple(self._links),
        )

    # HTMLParserから呼ばれるメソッド

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # HTMLでは「<script/>」の「/」は無視され、開始タグとして扱われる
        self.handle_starttag(tag, attrs)
        if tag in self.CDATA_CONTENT_ELEMENTS:
            self.set_cdata_mode(tag)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _HIDDEN_TAGS:
            self._hidden.append(tag)
        if self._hidden:
            return
        if tag == "title":
            self._in_title = True
            return
        self._end_title()  # </title>の閉じ忘れで本文が消えないようにする

        # 同じ属性が重なったときは、ブラウザと同じく最初の値を使う
        values = {name: value or "" for name, value in reversed(attrs)}

        if tag in _BLOCK_TAGS:
            self._flush()
        if tag in _HEADING_TAGS:
            self._heading = True
        elif tag == "li":
            self._list_item = True
        elif tag == "pre":
            self._pre_depth += 1
        elif tag == "br":
            self._append("\n")
        elif tag in _CELL_TAGS:
            self._add_text(" ")
        elif tag == "a":
            self._end_link()
            if "href" in values:
                self._start_link(values)
        elif tag == "img":
            self._add_image(values.get("alt"))
        elif tag == "base" and "href" in values and not self._base_found:
            self._base_found = True
            try:
                self._base_url = resolve_link(self._url, values["href"])
            except InvalidURLError:
                pass

    def handle_endtag(self, tag: str) -> None:
        if self._hidden:
            if tag == self._hidden[-1]:
                self._hidden.pop()
            return
        if tag == "title":
            self._end_title()
            return
        if tag == "a":
            self._end_link()
        if tag in _BLOCK_TAGS:
            self._flush()
        if tag in _HEADING_TAGS:
            self._heading = False
        elif tag == "li":
            self._list_item = False
        elif tag == "pre":
            self._pre_depth = max(0, self._pre_depth - 1)

    def handle_data(self, data: str) -> None:
        if self._hidden:
            return
        if self._in_title:
            if not self._title_done:
                self._title.append(data)
            return
        self._add_text(data)

    # 組み立て

    def _end_title(self) -> None:
        if self._in_title:
            self._in_title = False
            self._title_done = True  # SVGの中などの2つ目以降の<title>は使わない

    def _start_link(self, attrs: dict[str, str]) -> None:
        try:
            self._link_target = resolve_link(self._base_url, attrs["href"])
        except InvalidURLError:
            return  # mailto:やjavascript:などは、番号のない普通の文字にする
        self._link_label = attrs.get("aria-label") or attrs.get("title") or ""

    def _end_link(self) -> None:
        if self._link_target is not None and self._link_number is None:
            self._add_text(self._link_label)
        self._link_target = None
        self._link_number = None

    def _add_image(self, alt: str | None) -> None:
        description = _clean(alt or "").strip()
        if description:
            self._add_text(f"[画像: {description}]")
        elif alt is None or self._link_target is not None:
            # alt=""は飾りの画像なので表示しない。ただしリンクの中では、
            # リンクそのものが見えなくなるため表示する
            self._add_text("[画像]")

    def _add_text(self, data: str) -> None:
        if self._pre_depth:
            text = remove_control_chars(data)
        else:
            text = _clean(data)
            if not self._spans or self._spans[-1].text.endswith((" ", "\n")):
                text = text.lstrip(" ")
        if not text:
            return

        if self._link_target is not None and self._link_number is None:
            content = text.lstrip(" \n")
            # リンクの先頭の空白は、番号と下線の外に出す
            self._append(text[: len(text) - len(content)])
            if not content:
                return
            self._links.append(self._link_target)
            self._link_number = len(self._links)
            text = f"[{self._link_number}]{content}"
        self._append(text)

    def _append(self, text: str) -> None:
        if not text:
            return
        if self._spans and self._spans[-1].link == self._link_number:
            text = self._spans.pop().text + text
        self._spans.append(Span(text, self._link_number))

    def _flush(self) -> None:
        """たまった文字を1つのブロックとして確定する。"""
        spans = _trim(self._spans, "\n" if self._pre_depth else " \n")
        self._spans = []
        if not any(span.text.strip() for span in spans):
            return
        if self._heading:
            kind = BlockKind.HEADING
        elif self._pre_depth:
            kind = BlockKind.PREFORMATTED
        elif self._list_item:
            kind = BlockKind.LIST_ITEM
        else:
            kind = BlockKind.TEXT
        self._list_item = False  # 印を付けるのは、項目の最初のブロックだけ
        self._blocks.append(Block(kind, tuple(spans)))


def _clean(text: str) -> str:
    return remove_control_chars(_HTML_SPACES.sub(" ", text))


def _trim(spans: list[Span], chars: str) -> list[Span]:
    spans = list(spans)
    while spans:
        text = spans[0].text.lstrip(chars)
        if text:
            spans[0] = Span(text, spans[0].link)
            break
        spans.pop(0)
    while spans:
        text = spans[-1].text.rstrip(chars)
        if text:
            spans[-1] = Span(text, spans[-1].link)
            break
        spans.pop()
    return spans
