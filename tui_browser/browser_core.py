"""ブラウザの中核: HTMLの解析、URLの解決、履歴、文字の無害化。

画面(Textual)にも通信(urllib.request)にも依存しない。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from html.parser import HTMLParser
from itertools import groupby
from urllib.parse import quote, quote_plus, unquote, urldefrag, urljoin, urlsplit, urlunsplit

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
_SEARCH_URL = "https://lite.duckduckgo.com/lite/?q="
_HOST_LABELS = re.compile(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*\.?")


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
    """入力欄の文字列をURLにする。スキームがなければhttpsを補い、URLらしくなければ検索にする。"""
    text = text.strip()
    if not text:
        raise InvalidURLError("URL、検索語句、またはリンクの番号を入力してください")
    if text.startswith("//"):
        text = "https:" + text
    elif _HOST_AND_PORT.match(text):
        text = "https://" + text
    elif not _SCHEME.match(text):
        if _is_search(text):
            return search_url(text)
        text = "https://" + text
    return normalize_url(text)


def search_url(query: str) -> str:
    """検索語句から、DuckDuckGo Liteの検索結果のURLを作る。"""
    return normalize_url(_SEARCH_URL + quote_plus(query.strip()))


def _is_search(text: str) -> bool:
    """スキームのない入力が、URLではなく検索語句かを返す。ホスト部で判定する。"""
    host = re.split(r"[/?#]", text, maxsplit=1)[0]
    has_path = len(text) > len(host) and text[len(host)] == "/"
    if host.startswith("["):
        return False
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")  # idnaは「。」もドットとして扱う
        except UnicodeError:
            return True
    if host.lower() == "localhost":
        return False
    if not _HOST_LABELS.fullmatch(host):
        return True
    if "." in host:
        return False
    return not has_path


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
    LIST_ITEM = "list_item"  # 項目の最初のブロック。続きのブロックはTEXTなどになる
    PREFORMATTED = "preformatted"
    TABLE = "table"


class Nest(Enum):
    """ブロックを囲む入れ物。"""

    LIST = "list"
    QUOTE = "quote"


@dataclass(frozen=True)
class Span:
    """同じ性質の文字の並び。linkはリンクの番号(1から)。

    imageは、文字が画像の代わりであるときの、その画像のURL。
    """

    text: str
    link: int | None = None
    image: str | None = None


@dataclass(frozen=True)
class Cell:
    """表のセル。columnは0からの列の位置。"""

    column: int
    spans: tuple[Span, ...]
    colspan: int = 1
    repeated: bool = False  # rowspanで、上の行から続いているセル
    is_header: bool = False  # <th>のセル

    @property
    def text(self) -> str:
        return "".join(span.text for span in self.spans)


@dataclass(frozen=True)
class Table:
    """データの表。先頭のheader_rows行が列名を表す。"""

    rows: tuple[tuple[Cell, ...], ...]
    header_rows: int = 0
    has_caption: bool = False
    has_columns: bool = True  # Falseなら、セルのcolumnは正しい列を指さない

    @property
    def has_heading(self) -> bool:
        """列名、<th>、captionのどれかがあり、データの表だと分かるか。"""
        return (
            self.has_caption
            or self.header_rows > 0
            or any(cell.is_header and cell.spans for row in self.rows for cell in row)
        )

    @property
    def column_count(self) -> int:
        return max((cell.column + cell.colspan for row in self.rows for cell in row), default=0)

    def is_title_row(self, row: tuple[Cell, ...]) -> bool:
        """全列にまたがる1つのセルだけの行か。"""
        return len(row) == 1 and 1 < row[0].colspan == self.column_count


@dataclass(frozen=True)
class Block:
    """段落や見出しなど、前後で改行されるまとまり。"""

    kind: BlockKind
    spans: tuple[Span, ...]
    level: int = 0  # 見出しの段階(1から6)
    number: int | None = None  # 番号付きの箇条書きの番号
    nest: tuple[Nest, ...] = ()  # 外側から順に
    table: Table | None = None

    @property
    def text(self) -> str:
        if self.table is not None:
            return "\n".join(" ".join(cell.text for cell in row) for row in self.table.rows)
        return "".join(span.text for span in self.spans)

    @property
    def images(self) -> tuple[str, ...]:
        """含まれる画像のURL。現れる順に、同じ画像も現れた回数だけ返す。"""
        spans = list(self.spans)
        if self.table is not None:
            for row in self.table.rows:
                for cell in row:
                    if not cell.repeated:
                        spans += cell.spans
        return tuple(span.image for span in spans if span.image is not None)


@dataclass(frozen=True)
class Page:
    """表示する内容。文字列はすべて無害化済み。

    全体を表すPageは、本文だけを取り出したPageをmainに持つ。
    リンクの番号は、それぞれのPageの中で1から付く。
    """

    url: str
    title: str = ""
    blocks: tuple[Block, ...] = ()
    links: tuple[str, ...] = ()
    # idから、その位置にあるブロックの番号(0から)を引く
    anchors: Mapping[str, int] = field(default_factory=dict, hash=False)
    main: Page | None = None  # 本文が見つからなければNone

    def link_url(self, number: int) -> str | None:
        """リンクの番号(1から)に対応するURL。"""
        return self.links[number - 1] if 1 <= number <= len(self.links) else None

    def find_anchor(self, fragment: str) -> int | None:
        """URLの#以降が指すブロックの番号。"""
        for name in (fragment, unquote(fragment)):
            if name in self.anchors:
                return self.anchors[name]
        # HTMLの決まりで、#topはページの先頭を指す
        return 0 if fragment.lower() == "top" and self.blocks else None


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
#
# 1. _TreeBuilderが、HTMLを簡単な木にする。
# 2. _PageBuilderが、木の一部または全体をたどってブロックの列にする。
# 本文がどこかは最後まで読まないと決まらないため、2段階に分けている。

_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_HIDDEN_TAGS = frozenset({"script", "style", "template"})
_LIST_TAGS = frozenset({"ul", "ol", "menu"})
_CELL_TAGS = frozenset({"td", "th"})
_ROW_GROUP_TAGS = frozenset({"thead", "tbody", "tfoot"})
_TABLE_PART_TAGS = _CELL_TAGS | _ROW_GROUP_TAGS | {"tr", "caption"}
_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "source", "track", "wbr",
})  # fmt: skip
_BLOCK_TAGS = _HEADING_TAGS | _LIST_TAGS | _TABLE_PART_TAGS | {
    "address", "article", "aside", "blockquote", "center", "dd", "details",
    "dialog", "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer",
    "form", "header", "hr", "legend", "li", "main", "nav", "p", "pre",
    "section", "summary", "table",
}  # fmt: skip
# 本文だけの表示で除く要素
_NON_CONTENT_TAGS = frozenset({"nav", "header", "footer", "aside"})
# 閉じタグの省略を補うとき、これより外側の要素には影響させない
_CELL_BOUNDARY = _CELL_TAGS | {"caption", "table"}

_USED_ATTRS = frozenset({
    "alt", "aria-label", "colspan", "data-src", "href", "id", "name", "role",
    "rowspan", "src", "start", "title", "value",
})  # fmt: skip
# 入れ子の上限。壊れたHTMLや悪意のあるHTMLで、再帰が深くなりすぎるのを防ぐ
_MAX_DEPTH = 200
# 巨大なcolspanやrowspanで、処理が終わらなくなるのを防ぐ
_MAX_COLSPAN = 50
_MAX_SPAN_COLUMN = 200
_MAX_ROWSPAN = 65534
# 1つの表の中で、rowspanの続きとして複製するセルの上限
_MAX_REPEATED_CELLS = 50_000

# nbspなどを残すため、\sではなくHTMLの定義する空白だけをまとめる
_HTML_SPACES = re.compile(r"[ \t\n\r\f]+")
_INTEGER = re.compile(r"\s*([+-]?\d{1,9})")


def parse_html(html: str, url: str) -> Page:
    """HTMLを、表示用のPageにする。返すのはページ全体で、本文はmainに入る。"""
    tree = _TreeBuilder(url)
    tree.feed(html)
    tree.close()
    title = _clean("".join(tree.title)).strip()

    main = None
    for nodes in _main_candidates(tree.root):
        builder = _PageBuilder(tree.base_url, content_only=True)
        for node in nodes:
            builder.visit_region(node)
        candidate = builder.build(url, title)
        if candidate.blocks:
            main = candidate
            break

    builder = _PageBuilder(tree.base_url, content_only=False)
    builder.visit_region(tree.root)
    return replace(builder.build(url, title), main=main)


def parse_plain_text(text: str, url: str) -> Page:
    """プレーンテキストを、整形済みの1ブロックにする。"""
    text = remove_control_chars(text).strip("\n")
    blocks = (Block(BlockKind.PREFORMATTED, (Span(text),)),) if text.strip() else ()
    return Page(url=url, blocks=blocks)


class _Node:
    __slots__ = ("tag", "attrs", "children", "is_layout")

    def __init__(self, tag: str, attrs: dict[str, str]) -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[_Node | str] = []
        self.is_layout = False  # 表を、普通の文章として扱うか

    def nodes(self) -> Iterator[_Node]:
        return (child for child in self.children if isinstance(child, _Node))


class _TreeBuilder(HTMLParser):
    """HTMLを木にする。省略や閉じ忘れは、ブラウザに近い規則で補う。

    <a>だけは入れ子にせず、開始("a")と終了("/a")の印を葉として置く。
    <a>とブロックの閉じる順が入れ違っていても、文章の構造を崩さないため。
    """

    def __init__(self, url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("body", {})
        self.title: list[str] = []
        self.base_url = url
        self._url = url
        self._base_found = False
        self._title_done = False
        self._in_title = False
        self._hidden: list[str] = []
        self._stack = [self.root]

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
        values = {name: value or "" for name, value in reversed(attrs) if name in _USED_ATTRS}
        if tag in ("html", "head"):
            return
        if tag == "body":
            self.root.attrs = self.root.attrs or values
            return
        if tag == "base":
            self._set_base(values)
            return
        if tag == "a":
            self._stack[-1].children.append(_Node(tag, values))
            return

        self._close_implied(tag)
        node = _Node(tag, values)
        if tag in _VOID_TAGS:
            self._stack[-1].children.append(node)
            return
        if tag in ("table", "pre"):
            # 中に別の表がある表は、レイアウト用とみなす。整形済みの文章を
            # 含む表も、改行と空白を残すために普通の文章として扱う
            for outer in self._stack:
                if outer.tag == "table":
                    outer.is_layout = True
        if tag == "table" and values.get("role", "").strip().lower() in ("presentation", "none"):
            node.is_layout = True
        self._push(node)

    def handle_endtag(self, tag: str) -> None:
        if self._hidden:
            if tag == self._hidden[-1]:
                self._hidden.pop()
            return
        if tag == "title":
            self._end_title()
        elif tag == "a":
            self._stack[-1].children.append(_Node("/a", {}))
        elif tag in _HEADING_TAGS:
            self._pop_to(_HEADING_TAGS, _CELL_BOUNDARY)
        elif tag == "table":
            self._pop_to({"table"}, ())
        elif tag in _TABLE_PART_TAGS:
            self._pop_to({tag}, {"table"})
        elif tag == "li":
            self._pop_to({tag}, _CELL_BOUNDARY | _LIST_TAGS)
        elif tag in _BLOCK_TAGS or "-" in tag:  # 「-」を含むのは独自の要素
            self._pop_to({tag}, _CELL_BOUNDARY)
        else:
            # 文字の装飾などの閉じタグで、間にあるブロックまで閉じない
            self._pop_to({tag}, _BLOCK_TAGS)

    def handle_data(self, data: str) -> None:
        if self._hidden:
            return
        if self._in_title:
            if not self._title_done:
                self.title.append(data)
            return
        self._stack[-1].children.append(data)

    # 木の組み立て

    def _end_title(self) -> None:
        if self._in_title:
            self._in_title = False
            self._title_done = True  # SVGの中などの2つ目以降の<title>は使わない

    def _set_base(self, attrs: dict[str, str]) -> None:
        if "href" in attrs and not self._base_found:
            self._base_found = True
            try:
                self.base_url = resolve_link(self._url, attrs["href"])
            except InvalidURLError:
                pass

    def _push(self, node: _Node) -> None:
        if len(self._stack) >= _MAX_DEPTH:
            self._stack.pop()
        self._stack[-1].children.append(node)
        self._stack.append(node)

    def _pop_to(self, tags: Collection[str], boundary: Collection[str]) -> None:
        """tagsのうち最も内側の要素を閉じる。boundaryより外は探さない。"""
        for index in range(len(self._stack) - 1, 0, -1):
            tag = self._stack[index].tag
            if tag in tags:
                del self._stack[index:]
                return
            if tag in boundary:
                return

    def _close_implied(self, tag: str) -> None:
        """tagの開始によって、暗黙に閉じる要素を閉じる。"""
        if tag in _TABLE_PART_TAGS:
            if not any(node.tag == "table" for node in self._stack):
                return
            parents = {"table"}
            if tag == "tr" or tag in _CELL_TAGS:
                parents |= _ROW_GROUP_TAGS
            if tag in _CELL_TAGS:
                parents.add("tr")
            while self._stack[-1].tag not in parents:
                self._stack.pop()
            if tag in _CELL_TAGS and self._stack[-1].tag != "tr":
                self._push(_Node("tr", {}))
            return
        if tag == "li":
            self._pop_to({"li"}, _CELL_BOUNDARY | _LIST_TAGS)
        elif tag in ("dt", "dd"):
            self._pop_to({"dt", "dd"}, _CELL_BOUNDARY | {"dl"})
        elif tag == "option":
            self._pop_to({"option"}, _BLOCK_TAGS | {"select"})
        if tag in _BLOCK_TAGS:
            self._pop_to({"p"}, _CELL_BOUNDARY | {"button"})
        if tag in _HEADING_TAGS and self._stack[-1].tag in _HEADING_TAGS:
            self._stack.pop()


def _descendants(root: _Node, skip: Collection[str] = ()) -> Iterator[_Node]:
    """rootとその子孫を、文書の順に返す。skipの要素の中はたどらない。"""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(child for child in reversed(list(node.nodes())) if child.tag not in skip)


def _main_candidates(root: _Node) -> Iterator[list[_Node]]:
    """本文の候補を、優先する順に返す。中身のない候補は呼び出し側で飛ばす。"""
    for node in _descendants(root):
        if node.tag == "main":
            yield [node]
    for node in _descendants(root):
        if node.attrs.get("role", "").strip().lower() == "main":
            yield [node]
    # 記事の一覧では<article>が並ぶため、入れ子でないものをすべて使う
    articles = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.tag == "article":
            articles.append(node)
        elif node.tag not in _NON_CONTENT_TAGS:
            stack.extend(reversed(list(node.nodes())))
    if articles:
        yield articles
    yield [root]


class _PageBuilder:
    """木をたどって、ブロックとリンクの列を作る。"""

    def __init__(self, base_url: str, *, content_only: bool) -> None:
        self._base_url = base_url
        self._content_only = content_only

        self._blocks: list[Block] = []
        self._spans: list[Span] = []
        self._links: list[str] = []
        self._anchors: dict[str, int] = {}
        self._pending_anchors: list[str] = []

        self._level = 0
        self._pre_depth = 0
        self._in_cell = False
        self._nest: list[Nest] = []
        self._item_pending = False
        self._item_number: int | None = None

        # リンクは中身が現れたときに番号を付ける。中身のない<a>で番号が
        # 欠けたり、「[1]」だけが表示されたりするのを防ぐ。
        self._link_target: str | None = None
        self._link_label = ""
        self._link_number: int | None = None
        self._image: str | None = None  # 画像の代わりの文字を追加している間の、画像のURL

    def visit_region(self, node: _Node) -> None:
        """表示する範囲の根をたどる。根が除外対象のタグでも、中身を使う。"""
        if node.tag in _NON_CONTENT_TAGS or node.tag == "body":
            self._add_anchor(node)
            self._visit_children(node)
        else:
            self._visit(node)
        self._end_link()
        self._flush()

    def build(self, url: str, title: str) -> Page:
        if self._blocks:
            for name in self._pending_anchors:
                self._anchors.setdefault(name, len(self._blocks) - 1)
        return Page(
            url=url,
            title=title,
            blocks=tuple(self._blocks),
            links=tuple(self._links),
            anchors=self._anchors,
        )

    # 木をたどる

    def _visit_children(self, node: _Node) -> None:
        for child in node.children:
            if isinstance(child, str):
                self._add_text(child)
            else:
                self._visit(child)

    def _visit(self, node: _Node) -> None:
        tag = node.tag
        if self._content_only and tag in _NON_CONTENT_TAGS:
            if tag == "header":
                self._visit_header_headings(node)
            return

        is_block = tag in _BLOCK_TAGS
        if is_block:
            self._break()
        self._add_anchor(node)

        if tag == "a":
            self._end_link()
            if "href" in node.attrs:
                self._start_link(node.attrs)
        elif tag == "/a":
            self._end_link()
        elif tag == "br":
            self._append(" " if self._in_cell else "\n")
        elif tag == "img":
            self._add_image(node.attrs)
        elif tag in _HEADING_TAGS:
            outer, self._level = self._level, int(tag[1])
            self._visit_children(node)
            self._break()
            self._level = outer
        elif tag == "pre":
            self._pre_depth += 1
            self._visit_children(node)
            if self._pre_depth == 1:
                self._break(end_of_pre=True)
            self._pre_depth -= 1
        elif tag == "blockquote":
            self._nest.append(Nest.QUOTE)
            self._visit_children(node)
            self._break()
            self._nest.pop()
        elif tag in _LIST_TAGS:
            self._visit_list(node)
        elif tag == "li":  # リストの外にある項目
            self._visit_item(node, None)
        elif tag == "table" and self._is_data_table(node):
            self._visit_table(node)
        else:
            if tag == "option":
                self._add_text(" ")
            self._visit_children(node)

        if is_block:
            self._break()

    def _visit_header_headings(self, header: _Node) -> None:
        """headerの中は、記事の題名である見出しだけを残す。"""
        skip = _NON_CONTENT_TAGS - {"header"}
        for node in _descendants(header, skip=skip):
            if node.tag in _HEADING_TAGS:
                self._visit(node)

    def _visit_list(self, node: _Node) -> None:
        number = _to_int(node.attrs.get("start"), 1)
        self._nest.append(Nest.LIST)
        for child in node.children:
            if isinstance(child, str):
                self._add_text(child)
            elif child.tag != "li":
                self._visit(child)
            elif node.tag == "ol":
                number = _to_int(child.attrs.get("value"), number)
                self._visit_item(child, number, nested=True)
                number += 1
            else:
                self._visit_item(child, None, nested=True)
        self._break()
        self._nest.pop()

    def _visit_item(self, node: _Node, number: int | None, *, nested: bool = False) -> None:
        self._break()
        self._add_anchor(node)
        if not nested:
            self._nest.append(Nest.LIST)
        self._item_pending = True
        self._item_number = number
        if self._in_cell:
            self._add_text("・" if number is None else f"{number}. ")
        self._visit_children(node)
        self._break()
        self._item_pending = False
        if not nested:
            self._nest.pop()

    # 表

    def _is_data_table(self, table: _Node) -> bool:
        if table.is_layout or self._pre_depth or self._in_cell:
            return False
        # 列が1つだけで列名もない表は、そろえる列がないので普通の文章にする
        cells_per_row = [[c.tag for c in row.nodes() if c.tag in _CELL_TAGS] for _, row in _rows(table)]
        return any(len(cells) > 1 or "th" in cells for cells in cells_per_row)

    def _visit_table(self, table: _Node) -> None:
        has_caption = False
        for child in table.children:  # captionなど、行以外の中身
            if isinstance(child, str):
                self._add_text(child)
            elif child.tag not in _ROW_GROUP_TAGS and child.tag != "tr":
                block_count = len(self._blocks)
                self._visit(child)
                if child.tag == "caption" and len(self._blocks) > block_count:
                    has_caption = True
        self._end_link()
        self._break()

        rows: list[tuple[Cell, ...]] = []
        header_rows = 0
        repeated_cells = 0
        has_columns = True
        carried: dict[int, tuple[int, Cell]] = {}  # 列 -> (残りの行数, rowspanのセル)
        for group, row_node in _rows(table):
            self._add_anchor(row_node)
            repeated_cells += len(carried)
            if repeated_cells > _MAX_REPEATED_CELLS:
                # 異常な表なので、列をそろえるのをあきらめる
                carried = {}
                has_columns = False
            row, next_carried = [], {}
            for column, (remaining, cell) in carried.items():
                row.append(replace(cell, repeated=True))
                if remaining > 1:
                    next_carried[column] = (remaining - 1, cell)
            occupied = {c.column + offset for c in row for offset in range(c.colspan)}

            is_header = True
            column = 0
            for node in row_node.nodes():
                if node.tag not in _CELL_TAGS:
                    continue
                while column in occupied:
                    column += 1
                colspan = rowspan = 1
                if column < _MAX_SPAN_COLUMN:
                    colspan = min(max(_to_int(node.attrs.get("colspan"), 1), 1), _MAX_COLSPAN)
                    rowspan = _to_int(node.attrs.get("rowspan"), 1)
                    if rowspan <= 0:  # 0は「表の最後まで」を表す
                        rowspan = _MAX_ROWSPAN if rowspan == 0 else 1
                    while any(column + offset in occupied for offset in range(colspan)):
                        colspan -= 1
                cell = Cell(
                    column, self._read_cell(node), colspan, is_header=node.tag == "th"
                )
                if node.tag != "th" and cell.spans:
                    is_header = False
                row.append(cell)
                if rowspan > 1:
                    next_carried[column] = (rowspan - 1, cell)
                column += colspan
            carried = next_carried

            if any(cell.spans and not cell.repeated for cell in row):
                if header_rows == len(rows) and (group == "thead" or is_header):
                    header_rows += 1
                rows.append(tuple(sorted(row, key=lambda cell: cell.column)))

        if rows:
            # 列名の行しかない表は、その行を中身として扱う
            header_rows = header_rows if header_rows < len(rows) else 0
            table_data = Table(tuple(rows), header_rows, has_caption, has_columns)
            # 全列にまたがる題名だけでは、列名の行とはいえない
            if all(table_data.is_title_row(row) for row in rows[:header_rows]):
                table_data = replace(table_data, header_rows=0)
            self._emit(Block(BlockKind.TABLE, (), table=table_data))

    def _read_cell(self, node: _Node) -> tuple[Span, ...]:
        """セルの中身を、改行のない1つの文章として読む。"""
        self._in_cell = True
        self._add_anchor(node)
        self._visit_children(node)
        self._end_link()
        self._in_cell = False
        spans, self._spans = _trim(self._spans, " \n"), []
        return tuple(spans) if any(span.text.strip() for span in spans) else ()

    # 位置の目印

    def _add_anchor(self, node: _Node) -> None:
        names = [node.attrs.get("id")]
        if node.tag == "a":
            names.append(node.attrs.get("name"))
        self._pending_anchors += [name for name in names if name]

    # リンクと文字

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

    def _add_image(self, attrs: dict[str, str]) -> None:
        alt = attrs.get("alt")
        description = _clean(alt or "").strip()
        # alt=""は飾りの画像なので表示しない。ただしリンクの中では、
        # リンクそのものが見えなくなるため表示する
        if description or alt is None or self._link_target is not None:
            self._image = self._image_url(attrs)
            self._add_text(f"[画像: {description}]" if description else "[画像]")
            self._image = None

    def _image_url(self, attrs: dict[str, str]) -> str | None:
        # 遅延読み込みでは、srcは仮の画像(data:)で、本物はdata-srcにあることが多い
        for name in ("src", "data-src"):
            if attrs.get(name, "").strip():
                try:
                    return resolve_link(self._base_url, attrs[name])
                except InvalidURLError:
                    pass
        return None

    def _add_text(self, data: str) -> None:
        if self._pre_depth and not self._in_cell:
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
            text = f"[{self._link_number:02d}]{content}"
        self._append(text)

    def _append(self, text: str) -> None:
        if text:
            self._spans.append(Span(text, self._link_number, self._image))

    # ブロックの確定

    def _break(self, *, end_of_pre: bool = False) -> None:
        """ブロックの境目。セルやpreの中では、ブロックを分けない。"""
        if self._in_cell:
            self._add_text(" ")
        elif self._pre_depth and not end_of_pre:
            if self._spans and not self._spans[-1].text.endswith("\n"):
                self._append("\n")
        else:
            self._flush()

    def _flush(self) -> None:
        """たまった文字を1つのブロックとして確定する。"""
        spans = _trim(self._spans, "\n" if self._pre_depth else " \n")
        self._spans = []
        if not any(span.text.strip() for span in spans):
            return
        number = None
        if self._level:
            kind = BlockKind.HEADING
        elif self._pre_depth:
            kind = BlockKind.PREFORMATTED
        elif self._item_pending:
            kind = BlockKind.LIST_ITEM
            number = self._item_number
        else:
            kind = BlockKind.TEXT
        self._emit(Block(kind, tuple(spans), level=self._level, number=number))

    def _emit(self, block: Block) -> None:
        self._item_pending = False  # 印を付けるのは、項目の最初のブロックだけ
        for name in self._pending_anchors:
            self._anchors.setdefault(name, len(self._blocks))
        self._pending_anchors = []
        self._blocks.append(replace(block, nest=tuple(self._nest)))


def _rows(table: _Node) -> Iterator[tuple[str, _Node]]:
    """表の行を、(行を囲むタグ, 行)の形で返す。"""
    for child in table.nodes():
        if child.tag == "tr":
            yield "table", child
        elif child.tag in _ROW_GROUP_TAGS:
            for row in child.nodes():
                if row.tag == "tr":
                    yield child.tag, row


def _to_int(text: str | None, default: int) -> int:
    match = _INTEGER.match(text or "")
    return int(match.group(1)) if match else default


def _clean(text: str) -> str:
    return remove_control_chars(_HTML_SPACES.sub(" ", text))


def _trim(spans: list[Span], chars: str) -> list[Span]:
    """同じリンクの続きをまとめ、両端のcharsを取り除く。画像は1つずつ残す。"""
    merged: list[Span] = []
    for (link, is_image), group in groupby(spans, key=lambda s: (s.link, s.image is not None)):
        if is_image:
            merged += group
        else:
            merged.append(Span("".join(span.text for span in group), link))
    spans = merged
    while spans:
        text = spans[0].text.lstrip(chars)
        if text:
            spans[0] = replace(spans[0], text=text)
            break
        spans.pop(0)
    while spans:
        text = spans[-1].text.rstrip(chars)
        if text:
            spans[-1] = replace(spans[-1], text=text)
            break
        spans.pop()
    return spans
