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
from urllib.parse import (
    quote,
    quote_plus,
    unquote,
    urldefrag,
    urlencode,
    urljoin,
    urlsplit,
    urlunsplit,
)

from tui_browser.i18n import t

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
        raise InvalidURLError(t("url.invalid")) from error

    if parts.scheme not in _ALLOWED_SCHEMES:
        raise InvalidURLError(t("url.scheme_only"))
    if not host:
        raise InvalidURLError(t("url.no_host"))
    if parts.username is not None or parts.password is not None:
        raise InvalidURLError(t("url.userinfo"))

    if ":" in host:
        valid = _IPV6_HOST.fullmatch(host)
        netloc = f"[{host}]"
    else:
        try:
            netloc = host.encode("idna").decode("ascii")
        except UnicodeError as error:
            raise InvalidURLError(t("url.bad_host")) from error
        valid = _DNS_HOST.fullmatch(netloc)
    if not valid:
        raise InvalidURLError(t("url.bad_host"))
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
        raise InvalidURLError(t("url.empty_input"))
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
        raise InvalidURLError(t("url.invalid")) from error
    return normalize_url(joined)


class _MetaRefreshScanner(HTMLParser):
    """<meta http-equiv="refresh">のcontent属性を、出現順に集める。<noscript>の中も対象にし、<template>の中は除く。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.contents: list[str] = []
        self._template_depth = 0

    def handle_endtag(self, tag: str) -> None:
        if tag == "template" and self._template_depth > 0:
            self._template_depth -= 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "template":
            self._template_depth += 1
            return
        if tag != "meta" or self._template_depth > 0:
            return
        values = {name: value or "" for name, value in attrs}
        if values.get("http-equiv", "").strip().lower() == "refresh" and "content" in values:
            self.contents.append(values["content"])


_REFRESH_CONTENT = re.compile(r"\s*(\d+(?:\.\d*)?|\.\d+)\s*(?:[;,\s]\s*(.*))?\Z", re.DOTALL)
_REFRESH_URL_PREFIX = re.compile(r"url\s*=\s*", re.IGNORECASE)


_DEFAULT_PORT_SUFFIX = {"http": ":80", "https": ":443"}


def _without_default_port(url: str) -> str:
    """http の :80、https の :443 を取り除いたURLを返す(自己参照の比較用)。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    suffix = _DEFAULT_PORT_SUFFIX.get(parts.scheme.lower())
    # IPv6の"[::1]:443"は末尾が":443"、"[::443]"は末尾が"]"なので、末尾一致で区別できる
    if suffix and parts.netloc.endswith(suffix):
        return urlunsplit(parts._replace(netloc=parts.netloc[: -len(suffix)]))
    return url


def meta_refresh_url(html: str, base_url: str) -> str | None:
    """遅延0の<meta http-equiv="refresh">が指す、移動先の絶対URLを返す。

    移動先がない、遅延が0でない、URLが開けない、自分自身を指す場合はNone。
    """
    scanner = _MetaRefreshScanner()
    scanner.feed(html)
    scanner.close()
    own_url = _without_default_port(urldefrag(base_url).url)
    for content in scanner.contents:
        matched = _REFRESH_CONTENT.match(content)
        # floatだと極小の正の遅延が0.0になるため、数字がすべて0かどうかで判定する
        if matched is None or matched.group(1).replace(".", "").strip("0"):
            continue
        target = (matched.group(2) or "").strip()
        target = _REFRESH_URL_PREFIX.sub("", target, count=1) if target[:3].lower() == "url" else target
        target = target.strip()
        if target[:1] in ("'", '"'):
            quote = target[0]
            target = target[1:]
            if target.endswith(quote):
                target = target[:-1]
            target = target.strip()
        if not target:
            continue
        try:
            resolved = resolve_link(base_url, target)
        except InvalidURLError:
            continue
        if _without_default_port(urldefrag(resolved).url) != own_url:
            return resolved
    return None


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
    formは、文字がフォームの欄であるときの、そのビューでの欄の番号(1から)。
    """

    text: str
    link: int | None = None
    image: str | None = None
    form: int | None = None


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
class FormField:
    """フォームの欄(input、textarea、select、button)。"""

    name: str = ""
    type: str = "text"
    value: str = ""
    checked: bool = False  # checkboxとradioだけで意味を持つ
    options: tuple[tuple[str, str], ...] = ()  # selectの(値, 表示ラベル)
    disabled: bool = False
    multiple: bool = False  # selectだけで意味を持つ
    label: str = ""  # 表示用。buttonの中身や、submitなどのvalue
    selected: tuple[str, ...] = ()  # selectで、選択中のoptionの値
    disabled_options: tuple[int, ...] = ()  # selectで、disabledなoptionの位置
    selected_options: tuple[int, ...] = ()  # selectで、選択中のoptionの位置
    # submitの欄のformaction(絶対URL。指定なしはNone、解決できなければ空文字)、
    # formmethod、formenctype
    submit_action: str | None = None
    submit_method: str = ""  # "get"か"post"か、指定なしの""
    submit_enctype: str = ""
    # 元のHTMLの要素(_Nodeのid())。本文とページ全体で同じ欄を対応付けるのに使う。
    # 直接組み立てたときは0
    node: int = field(default=0, compare=False)


@dataclass(frozen=True)
class Form:
    """<form>。actionは絶対URLで、解決できなければ空文字(送信時にエラーにする)。"""

    action: str
    method: str = "get"  # "get"か"post"
    enctype: str = "application/x-www-form-urlencoded"
    fields: tuple[FormField, ...] = ()
    incomplete: bool = False  # 欄やoptionが多すぎて、一部を読み捨てた
    node: int = field(default=0, compare=False)  # 元のHTMLのform要素(_Nodeのid())。直接組み立てたときは0


@dataclass(frozen=True)
class Page:
    """表示する内容。文字列はすべて無害化済み。

    全体を表すPageは、本文だけを取り出したPageをmainに持つ。
    リンクと欄の番号は、それぞれのPageの中で1から付く。
    """

    url: str
    title: str = ""
    blocks: tuple[Block, ...] = ()
    links: tuple[str, ...] = ()
    # idから、その位置にあるブロックの番号(0から)を引く
    anchors: Mapping[str, int] = field(default_factory=dict, hash=False)
    main: Page | None = None  # 本文が見つからなければNone
    forms: tuple[Form, ...] = ()
    # formsと並行に、そのformの、ページ全体のformsの中での位置
    form_ids: tuple[int, ...] = ()
    # 欄の番号(1から)の順に、(formの位置, 欄の位置)。hiddenの欄には番号がない
    field_locations: tuple[tuple[int, int], ...] = ()

    def form_location(self, number: int) -> tuple[int, int] | None:
        """欄の番号(1から)に対応する、(formの位置, 欄の位置)。"""
        if 1 <= number <= len(self.field_locations):
            return self.field_locations[number - 1]
        return None

    def form_field_key(self, form_index: int, field_index: int) -> tuple[int, int]:
        """表示の範囲が変わっても同じ欄を指す、(ページ全体でのformの位置, 欄の位置)。"""
        form_id = self.form_ids[form_index] if form_index < len(self.form_ids) else form_index
        return (form_id, field_index)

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


# --- フォーム ---------------------------------------------------------------

_MASK = "●"
_EMPTY_VALUE = "____"
_SUBMIT_TYPES = frozenset({"submit", "image"})
_NEVER_SENT_TYPES = frozenset({"reset", "button", "file"})
_BUTTON_TYPES = frozenset({"submit", "reset", "button"})

# 欄の値の上書き。テキスト系とtextareaはstr、checkboxとradioはbool(checkedの上書き)。
# selectは、optionの位置(int)か値(str)、またはその並び(tuple)
FieldValue = str | bool | int | tuple[str, ...] | tuple[int, ...]


def format_field_text(
    field: FormField,
    number: int,
    value: FieldValue | None = None,
    checked: bool | None = None,
) -> str:
    """欄の表示文字列。parse時と、編集後の再表示で同じ書式にそろえる。

    valueとcheckedがNoneなら、欄の既定値を使う。
    """
    tag = f"[F{number}]"
    kind = field.type
    name = field.name or kind
    if kind == "hidden":
        return ""
    if kind in _SUBMIT_TYPES:
        text = f"{tag}[{_one_line(field.label or field.value) or t('form.submit_label')}]"
    elif kind in _NEVER_SENT_TYPES and kind != "file":
        text = f"{tag}[{_one_line(field.label or field.value) or kind}]"
    elif kind == "file":
        text = f"{tag}{name}: {t('form.file_unsupported')}"
    elif kind in ("checkbox", "radio"):
        on = field.checked if checked is None else checked
        if kind == "checkbox":
            text = f"{tag}[{'x' if on else ' '}] {name}"
        else:
            text = f"{tag}({'●' if on else '○'}) {name}"
    elif kind == "select":
        text = f"{tag}{name}: {_select_label(field, value)}"
    else:
        text = value if isinstance(value, str) else field.value
        if kind == "password":
            text = _MASK * len(text)
        # textareaの改行で、表のセルなどの1行の表示が崩れないようにする
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "↵")
        text = f"{tag}{name}: {text or _EMPTY_VALUE}"
    # 欄名などは生の値なので、改行で1行の表示が崩れないようにする
    return remove_control_chars(text).replace("\n", " ")


def _select_label(field: FormField, value: FieldValue | None) -> str:
    """selectの、選択中の(送信される)optionの表示ラベル。"""
    labels = [field.options[index][1] for index in _chosen_options(field, value)]
    return ",".join(labels) or _EMPTY_VALUE


def _chosen_options(field: FormField, override: FieldValue | None) -> list[int]:
    """selectで選択中の、disabledでないoptionの位置。文書の順に並べる。"""
    options = field.options
    enabled = [i for i in range(len(options)) if i not in field.disabled_options]
    if isinstance(override, bool):  # boolはintの一種なので、先に除く
        override = None
    if isinstance(override, int):
        chosen = [override] if override in enabled else []
    elif isinstance(override, str):
        chosen = next(([i] for i in enabled if options[i][0] == override), [])
    elif isinstance(override, tuple):
        positions = {i for i in override if isinstance(i, int) and not isinstance(i, bool)}
        values = {item for item in override if isinstance(item, str)}
        chosen = [i for i in enabled if i in positions or options[i][0] in values]
    elif field.selected_options:
        chosen = [i for i in enabled if i in field.selected_options]
    elif field.selected:
        # FormFieldを直接組み立てたとき(位置を持たない)のための、値での照合
        chosen = [i for i in enabled if options[i][0] in field.selected]
    elif field.value:  # 未選択のselectのvalueは""なので、value=""のoptionと照合しない
        chosen = next(([i] for i in enabled if options[i][0] == field.value), [])
    else:
        chosen = []
    return chosen if field.multiple else chosen[:1]


def form_data(
    form: Form,
    overrides: Mapping[int, FieldValue] | None = None,
    submitter: int | None = None,
) -> list[tuple[str, str]]:
    """送信するデータ。HTMLの「成功するコントロール」の規則に従い、文書の順に並べる。

    overridesは、formの中の欄の位置から、上書きする値への対応。
    submitterは、押されたsubmitの欄の位置。
    type=imageは、本来はname.xとname.yを送るが、簡略化してname=valueとして扱う。
    """
    overrides = overrides or {}
    data: list[tuple[str, str]] = []
    for index, field in enumerate(form.fields):
        if field.disabled or not field.name or field.type in _NEVER_SENT_TYPES:
            continue
        if field.type in _SUBMIT_TYPES:
            if index == submitter:
                data.append((field.name, field.value))
        elif field.type in ("checkbox", "radio"):
            if bool(overrides.get(index, field.checked)):
                data.append((field.name, field.value))
        elif field.type == "select":
            data += [(field.name, value) for value in _selected_values(field, overrides.get(index))]
        else:
            value = overrides.get(index, field.value)
            data.append((field.name, value if isinstance(value, str) else field.value))
    return data


def _selected_values(field: FormField, override: FieldValue | None) -> list[str]:
    """selectで送る値。disabledなoptionは送らない。"""
    return [field.options[index][0] for index in _chosen_options(field, override)]


def _crlf(text: str) -> str:
    """送信する文字列の改行を、HTMLの決まりどおりCRLFにそろえる。"""
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")


def build_form_request(
    page_url: str,
    form: Form,
    overrides: Mapping[int, FieldValue] | None = None,
    submitter: int | None = None,
) -> tuple[str, str, bytes | None]:
    """フォームの送信に使う(URL, メソッド(大文字), body)を作る。

    GETは、actionのクエリをフォームのデータで置き換える。POSTは、
    enctypeによらずapplication/x-www-form-urlencodedとして送る。
    押されたsubmitにformactionやformmethodがあれば、それを使う。
    """
    action, method = form.action, form.method
    if submitter is not None and 0 <= submitter < len(form.fields):
        button = form.fields[submitter]
        if button.type in _SUBMIT_TYPES:
            if button.submit_action == "":
                # formactionの指定が正しくない。既定の送信先には送らない
                raise InvalidURLError(t("form.bad_formaction"))
            if button.submit_action is not None:
                action = button.submit_action
            method = button.submit_method or method
    if not action:
        raise InvalidURLError(t("form.bad_action"))
    action = urldefrag(resolve_link(page_url, action)).url
    has_password = any(
        field.type == "password" and field.name and not field.disabled for field in form.fields
    )
    if has_password and method != "post":
        # パスワードが送信先のURLに入り、履歴やサーバーの記録に残ってしまう
        raise InvalidURLError(t("form.password_get"))
    if has_password and urlsplit(page_url).scheme == "https" and urlsplit(action).scheme == "http":
        raise InvalidURLError(t("form.password_http"))
    data = [(_crlf(name), _crlf(value)) for name, value in form_data(form, overrides, submitter)]
    query = urlencode(data, quote_via=quote_plus, errors="replace")
    if method == "post":
        return normalize_url(action), "POST", query.encode("utf-8")
    parts = urlsplit(action)
    return normalize_url(urlunsplit(parts._replace(query=query, fragment=""))), "GET", None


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
    "action", "alt", "aria-label", "checked", "colspan", "data-src", "disabled",
    "enctype", "formaction", "formenctype", "formmethod", "href", "id", "method",
    "multiple", "name", "placeholder", "role", "rowspan", "selected", "size", "src",
    "start", "title", "type", "value",
})  # fmt: skip
_CONTROL_TAGS = frozenset({"input", "textarea", "select", "button"})
# 悪意のあるHTMLで、欄が際限なく増えるのを防ぐ
_MAX_FORM_FIELDS = 500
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
        builder = _PageBuilder(tree.base_url, content_only=True, page_url=url)
        contexts = _region_contexts(tree.root, nodes)
        for node in nodes:
            builder.visit_region(node, *contexts.get(id(node), (None, False)))
        candidate = builder.build(url, title)
        if candidate.blocks:
            main = candidate
            break

    builder = _PageBuilder(tree.base_url, content_only=False, page_url=url)
    builder.visit_region(tree.root)
    page = builder.build(url, title)
    if main is not None:
        main = _settle_radios(_link_forms(main, page))
    return replace(_settle_radios(page), main=main)


def _link_forms(main: Page, page: Page) -> Page:
    """本文の各formを、ページ全体の同じformに差し替える。

    本文の範囲の外にある欄(hiddenのトークンなど)も送信するため。
    対応は元のHTMLの要素の同一性で決める。要素が分からない(直接組み立てた)ときは、
    文書の順に、actionとmethodが同じで、本文の欄の並びを順に含むformを選ぶ。
    """
    used: set[int] = set()
    forms: list[Form] = []
    form_ids: list[int] = []
    field_maps: list[list[int] | None] = []
    for index, form in enumerate(main.forms):
        chosen, mapping = None, None
        if form.node:
            # 本文の範囲が飛び飛びだと、同じformが本文に2回現れることがあるので、usedは見ない
            chosen = next((i for i, whole in enumerate(page.forms) if whole.node == form.node), None)
            if chosen is not None:
                mapping = _node_map(form.fields, page.forms[chosen].fields)
        else:
            candidates = [
                i
                for i, whole in enumerate(page.forms)
                if i not in used and (whole.action, whole.method) == (form.action, form.method)
            ]
            for i in candidates:
                mapping = _field_map(form.fields, page.forms[i].fields, ordered=True)
                if mapping is not None:
                    chosen = i
                    break
            if chosen is None and candidates:
                chosen = candidates[0]
                mapping = _field_map(form.fields, page.forms[chosen].fields, ordered=False)
        if chosen is None or mapping is None:
            # 対応するformが分からない。欄が欠けているかもしれないので送信させない。
            # 番号は、ページ全体のformと重ならないものにする
            forms.append(replace(form, incomplete=True))
            form_ids.append(len(page.forms) + index)
            field_maps.append(None)
            continue
        used.add(chosen)
        forms.append(page.forms[chosen])
        form_ids.append(chosen)
        field_maps.append(mapping)
    locations = tuple(
        (form_index, field_index if (fields := field_maps[form_index]) is None else fields[field_index])
        for form_index, field_index in main.field_locations
    )
    return replace(main, forms=tuple(forms), form_ids=tuple(form_ids), field_locations=locations)


def _node_map(fields: tuple[FormField, ...], whole: tuple[FormField, ...]) -> list[int] | None:
    """fieldsの各欄の、wholeの中で同じ要素から作られた欄の位置。見つからない欄があればNone。

    要素が分からない欄があれば、従来どおり値の並びで対応付ける。
    """
    if not all(field.node for field in fields):
        return _field_map(fields, whole, ordered=True) or _field_map(fields, whole, ordered=False)
    positions = {field.node: i for i, field in enumerate(whole) if field.node}
    if any(field.node not in positions for field in fields):
        return None
    return [positions[field.node] for field in fields]


def _field_map(
    fields: tuple[FormField, ...], whole: tuple[FormField, ...], *, ordered: bool
) -> list[int] | None:
    """fieldsの各欄の、wholeの中での位置。見つからない欄があればNone。

    orderedなら、fieldsがwholeの部分列であるときだけ対応を返す。
    """
    mapping: list[int] = []
    start = 0
    for field in fields:
        found = next(
            (
                i
                for i in range(start, len(whole))
                if whole[i] == field and (ordered or i not in mapping)
            ),
            None,
        )
        if found is None:
            return None
        mapping.append(found)
        if ordered:
            start = found + 1
    return mapping


def _settle_radios(page: Page) -> Page:
    """同じnameのradioが複数checkedなら、最後のものだけをcheckedにする。表示も合わせる。"""
    forms = tuple(_exclusive_radios(form) for form in page.forms)
    if all(new is old for new, old in zip(forms, page.forms)):
        return page
    texts = {}
    for number, (form_index, field_index) in enumerate(page.field_locations, 1):
        field = forms[form_index].fields[field_index]
        if field is not page.forms[form_index].fields[field_index]:
            texts[number] = format_field_text(field, number)
    blocks = tuple(_replace_field_texts(block, texts) for block in page.blocks)
    return replace(page, forms=forms, blocks=blocks)


def _exclusive_radios(form: Form) -> Form:
    last = {
        field.name: i
        for i, field in enumerate(form.fields)
        if field.type == "radio" and field.checked
    }
    fields = tuple(
        replace(field, checked=False)
        if field.type == "radio" and field.checked and field.name and last[field.name] != i
        else field
        for i, field in enumerate(form.fields)
    )
    if all(new is old for new, old in zip(fields, form.fields)):
        return form
    return replace(form, fields=fields)


def _replace_field_texts(block: Block, texts: Mapping[int, str]) -> Block:
    """欄の番号から表示文字列への対応で、ブロックの中の欄の文字を置き換える。"""

    def spans_of(spans: tuple[Span, ...]) -> tuple[Span, ...]:
        return tuple(
            replace(span, text=texts[span.form]) if span.form in texts else span for span in spans
        )

    if block.table is None:
        return replace(block, spans=spans_of(block.spans))
    rows = tuple(
        tuple(replace(cell, spans=spans_of(cell.spans)) for cell in row) for row in block.table.rows
    )
    return replace(block, table=replace(block.table, rows=rows))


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
        if tag == "form" and any(node.tag == "form" for node in self._stack):
            # HTMLの決まりで、formの中のformの開始タグは無視する。
            # 続く最初の</form>で、外側のformが閉じる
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


def _region_contexts(root: _Node, targets: list[_Node]) -> dict[int, tuple[_Node | None, bool]]:
    """id(targetsの要素)から、(それを囲む<form>, disabledなfieldsetの中か)への対応。

    ASP.NETのページなどでは、ページ全体が1つの<form>で囲まれているため、
    本文だけを表示するときも、その<form>の欄として扱う。
    """
    wanted = {id(node) for node in targets}
    found: dict[int, tuple[_Node | None, bool]] = {}
    stack: list[tuple[_Node, _Node | None, bool]] = [(root, None, False)]
    while stack and len(found) < len(wanted):
        node, form, disabled = stack.pop()
        if id(node) in wanted:
            found[id(node)] = (form, disabled)
        if node.tag == "form":
            form = node
        children = list(node.nodes())
        legend = _fieldset_legend(node, children)
        for child in children:
            stack.append((child, form, disabled or (legend is not False and child is not legend)))
    return found


def _fieldset_legend(node: _Node, children: list[_Node]) -> _Node | None | bool:
    """disabledなfieldsetなら、その最初の<legend>(なければNone)。そうでなければFalse。

    HTMLの決まりで、disabledなfieldsetの中の欄は、最初のlegendの中を除いてdisabledになる。
    """
    if node.tag != "fieldset" or "disabled" not in node.attrs:
        return False
    return next((child for child in children if child.tag == "legend"), None)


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

    def __init__(self, base_url: str, *, content_only: bool, page_url: str | None = None) -> None:
        self._base_url = base_url
        self._page_url = page_url or base_url
        self._content_only = content_only

        self._blocks: list[Block] = []
        self._spans: list[Span] = []
        self._links: list[str] = []
        self._forms: list[Form] = []
        self._form_node: _Node | None = None  # たどっている<form>
        self._form_fields: list[FormField] | None = None  # <form>の中をたどっている間の欄
        self._form_incomplete = False  # たどっている<form>の欄を、読み捨てたか
        self._fieldset_disabled = False  # disabledなfieldsetの中をたどっているか
        self._field_locations: list[tuple[int, int]] = []
        self._field_count = 0  # hiddenも含めた、欄の総数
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

    def visit_region(self, node: _Node, form: _Node | None = None, disabled: bool = False) -> None:
        """表示する範囲の根をたどる。根が除外対象のタグでも、中身を使う。

        formは、範囲を外から囲む<form>。範囲の中の欄は、そのformに属する。
        disabledは、範囲がdisabledなfieldsetの中にあるか。
        """
        if form is not self._form_node:
            self._close_form()
            if form is not None:
                self._open_form(form)
        self._fieldset_disabled = disabled
        if node.tag in _NON_CONTENT_TAGS or node.tag == "body":
            self._add_anchor(node)
            self._visit_children(node)
        else:
            self._visit(node)
        self._fieldset_disabled = False
        self._end_link()
        self._flush()

    def build(self, url: str, title: str) -> Page:
        self._close_form()
        if self._blocks:
            for name in self._pending_anchors:
                self._anchors.setdefault(name, len(self._blocks) - 1)
        return Page(
            url=url,
            title=title,
            blocks=tuple(self._blocks),
            links=tuple(self._links),
            anchors=self._anchors,
            forms=tuple(self._forms),
            form_ids=tuple(range(len(self._forms))),
            field_locations=tuple(self._field_locations),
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
        elif tag == "form":
            self._visit_form(node)
        elif tag == "fieldset":
            self._visit_fieldset(node)
        elif tag in _CONTROL_TAGS and self._form_fields is not None:
            self._add_control(node)  # フォームの外の制御要素は、従来どおり普通にたどる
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

    # フォーム

    def _visit_form(self, node: _Node) -> None:
        if self._form_fields is not None:  # 木を作る段階で入れ子は除かれているが、念のため
            self._visit_children(node)
            return
        self._open_form(node)
        self._visit_children(node)
        self._close_form()

    def _visit_fieldset(self, node: _Node) -> None:
        children = list(node.nodes())
        legend = _fieldset_legend(node, children)
        if legend is False:
            self._visit_children(node)
            return
        outer = self._fieldset_disabled
        for child in node.children:
            if isinstance(child, str):
                self._add_text(child)
            else:
                self._fieldset_disabled = outer or child is not legend
                self._visit(child)
        self._fieldset_disabled = outer

    def _open_form(self, node: _Node) -> None:
        self._form_node = node
        self._form_fields = []
        self._form_incomplete = False

    def _close_form(self) -> None:
        """たどっているformを確定する。"""
        if self._form_node is None or self._form_fields is None:
            return
        attrs = self._form_node.attrs
        self._forms.append(
            Form(
                action=self._form_action(attrs.get("action")),
                method="post" if attrs.get("method", "").strip().lower() == "post" else "get",
                enctype=attrs.get("enctype", "").strip().lower() or Form.enctype,
                fields=tuple(self._form_fields),
                incomplete=self._form_incomplete,
                node=id(self._form_node),
            )
        )
        self._form_node = None
        self._form_fields = None

    def _form_action(self, action: str | None) -> str:
        """送信先の絶対URL。省略か空ならページのURL(#以降を除く)。解決できなければ空文字。"""
        return _form_action(action, self._base_url, self._page_url)

    def _add_control(self, node: _Node) -> None:
        """フォームの欄を加える。hiddenでなければ、本文の中に表示する文字を置く。"""
        if self._field_count >= _MAX_FORM_FIELDS:
            self._form_incomplete = True
            return
        self._field_count += 1
        fields = self._form_fields
        field, truncated = _read_field(node, self._base_url, self._page_url)
        if truncated:
            self._form_incomplete = True
        if self._fieldset_disabled:
            field = replace(field, disabled=True)
        fields.append(field)
        if field.type == "hidden":
            return
        self._field_locations.append((len(self._forms), len(fields) - 1))
        number = len(self._field_locations)
        if self._spans and not self._spans[-1].text.endswith((" ", "\n")):
            self._append(" ")  # 前の文字と欄がくっつかないようにする
        self._spans.append(Span(format_field_text(field, number), form=number))
        self._append(" ")  # 続く文字と欄がくっつかないようにする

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
            self._add_text(t("image.alt", description=description) if description else t("image.plain"))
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


_MAX_OPTIONS = 1000


def _one_line(text: str) -> str:
    return remove_control_chars(text).replace("\n", "")


def _text_of(node: _Node, *, with_alt: bool = False) -> str:
    """子孫の文字列を、文書の順につなげる。with_altなら、画像のaltも文字として含める。"""
    parts = []
    stack: list[_Node | str] = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            parts.append(item)
        else:
            if with_alt and item.tag == "img":
                parts.append(item.attrs.get("alt", ""))
            stack.extend(reversed(item.children))
    return "".join(parts)


def _form_action(action: str | None, base_url: str, page_url: str) -> str:
    """送信先の絶対URL。省略か空ならページのURL(#以降を除く)。解決できなければ空文字。"""
    try:
        if action is None or not action.strip():
            return normalize_url(urldefrag(page_url).url)
        return resolve_link(base_url, action)
    except InvalidURLError:
        return ""


def _read_field(node: _Node, base_url: str, page_url: str) -> tuple[FormField, bool]:
    """input、textarea、select、buttonの要素を、フォームの欄にする。

    optionが多すぎて読み捨てたときは、2つ目の値がTrueになる。
    値は、送信するため生のまま持つ。表示はformat_field_textで無害化する。
    """
    field, truncated = _read_control(node, base_url, page_url)
    return replace(field, node=id(node)), truncated


def _read_control(node: _Node, base_url: str, page_url: str) -> tuple[FormField, bool]:
    attrs = node.attrs
    name = attrs.get("name", "")
    disabled = "disabled" in attrs
    if node.tag == "textarea":
        text = _text_of(node)
        # HTMLの決まりで、開始タグの直後の改行は1つだけ除く
        for newline in ("\r\n", "\n", "\r"):
            if text.startswith(newline):
                text = text[len(newline) :]
                break
        return FormField(name, "textarea", text, disabled=disabled), False
    if node.tag == "select":
        return _read_select(node, name, disabled)

    value = attrs.get("value", "")
    kind = attrs.get("type", "").strip().lower()
    if node.tag == "button":
        kind = kind if kind in _BUTTON_TYPES else "submit"
        label = _clean(_text_of(node, with_alt=True)).strip()
    else:
        kind = kind or "text"
        label = ""
        if kind in _BUTTON_TYPES:
            label = _one_line(value)
        elif kind == "image":
            label = _one_line(attrs.get("alt", ""))
    if kind in ("checkbox", "radio"):
        field = FormField(
            name,
            kind,
            value if "value" in attrs else "on",
            checked="checked" in attrs,
            disabled=disabled,
        )
        return field, False
    field = FormField(name, kind, value, disabled=disabled, label=label)
    if node.tag == "button" or kind in _SUBMIT_TYPES:
        action = None
        if "formaction" in attrs:
            action = _form_action(attrs["formaction"], base_url, page_url)
        method = ""
        if "formmethod" in attrs:
            # 正しくない値は、HTMLの決まりでGETとして扱う
            method = "post" if attrs["formmethod"].strip().lower() == "post" else "get"
        field = replace(
            field,
            submit_action=action,
            submit_method=method,
            submit_enctype=attrs.get("formenctype", "").strip().lower(),
        )
    return field, False


def _read_select(node: _Node, name: str, disabled: bool) -> tuple[FormField, bool]:
    options: list[tuple[str, str]] = []
    selected: list[str] = []
    selected_options: list[int] = []
    disabled_options: list[int] = []
    truncated = False
    # (要素, disabledなoptgroupの中か)
    stack: list[tuple[_Node, bool]] = [(node, False)]
    while stack:
        item, in_disabled_group = stack.pop()
        if item.tag == "optgroup" and "disabled" in item.attrs:
            in_disabled_group = True
        stack.extend((child, in_disabled_group) for child in reversed(list(item.nodes())))
        if item.tag != "option":
            continue
        if len(options) >= _MAX_OPTIONS:
            truncated = True
            continue
        label = _clean(_text_of(item)).strip()
        value = item.attrs["value"] if "value" in item.attrs else label
        if "selected" in item.attrs:
            selected.append(value)
            selected_options.append(len(options))
        if "disabled" in item.attrs or in_disabled_group:
            disabled_options.append(len(options))
        options.append((value, label))
    multiple = "multiple" in node.attrs
    if not multiple:
        # 複数のoptionがselectedなら、最後のものが選ばれる。selectedがなければ最初の
        # (disabledでない)option。ただし、一覧で表示するselect(size>1)では何も選ばれない
        enabled = [i for i in range(len(options)) if i not in disabled_options]
        if selected_options:
            selected_options = selected_options[-1:]
        elif enabled and _to_int(node.attrs.get("size"), 1) <= 1:
            selected_options = enabled[:1]
        selected = [options[i][0] for i in selected_options]
    field = FormField(
        name,
        "select",
        selected[0] if selected else "",
        options=tuple(options),
        disabled=disabled,
        multiple=multiple,
        selected=tuple(selected),
        disabled_options=tuple(disabled_options),
        selected_options=tuple(selected_options),
    )
    return field, truncated


def _to_int(text: str | None, default: int) -> int:
    match = _INTEGER.match(text or "")
    return int(match.group(1)) if match else default


def _clean(text: str) -> str:
    return remove_control_chars(_HTML_SPACES.sub(" ", text))


def _trim(spans: list[Span], chars: str) -> list[Span]:
    """同じリンクの続きをまとめ、両端のcharsを取り除く。画像は1つずつ残す。"""
    merged: list[Span] = []
    for (link, is_single), group in groupby(
        spans, key=lambda s: (s.link, s.image is not None or s.form is not None)
    ):
        if is_single:  # 画像と欄は、1つずつ残す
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
