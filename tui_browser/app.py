"""ターミナルの中で動く小さなWebブラウザ: 画面(Textual)、通信(urllib.request)、画像。"""

from __future__ import annotations

import argparse
import io
import os
import re
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from bisect import bisect_right
from collections import Counter, deque
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from email.message import Message as Headers
from http.client import HTTPException
from http.cookiejar import DefaultCookiePolicy, MozillaCookieJar
from itertools import takewhile
from pathlib import Path
from urllib.parse import urldefrag, urlparse

import truststore
from PIL import Image as PILImage
from PIL import ImageOps
from rich.cells import cell_len
from rich.style import Style as RichStyle
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.color import Color
from textual.containers import Horizontal, VerticalScroll
from textual.content import Content
from textual.content import Span as StyleSpan
from textual.events import (
    Click,
    DescendantBlur,
    DescendantFocus,
    Event,
    Key,
    MouseUp,
    Paste,
    Resize,
)
from textual.message import Message
from textual.style import Style
from textual.widget import Widget
from textual.widgets import Input, Static

from tui_browser.browser_core import (
    Block,
    BlockKind,
    FieldValue,
    FormField,
    History,
    InvalidURLError,
    Navigation,
    Nest,
    Page,
    Span,
    Table,
    build_form_request,
    decode_body,
    format_field_text,
    is_same_page_link,
    link_number_from_input,
    meta_refresh_url,
    normalize_url,
    parse_html,
    parse_plain_text,
    remove_control_chars,
    url_from_input,
)
from tui_browser.i18n import detect_language, set_language, t
from tui_browser.installer import InstallError, install_command

# --- 通信 -------------------------------------------------------------------

TIMEOUT_SECONDS = 10.0
MAX_BODY_BYTES = 5 * 1024 * 1024
USER_AGENT = "tui-browser-python/0.1"
_HTML_TYPES = ("text/html", "application/xhtml+xml")
_CHUNK_BYTES = 64 * 1024
# 「image/jpg」は誤りだが、送ってくるサーバーがある
_IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp", "image/jpg")
_IMAGE_FORMATS = ("PNG", "JPEG", "GIF", "WEBP")
MAX_IMAGE_PIXELS = 25_000_000  # 小さなファイルでも、展開すると巨大な画像がある
MIN_IMAGE_SIDE = 32  # これより小さい画像は、アイコンや計測用とみなす
_STORED_IMAGE_SIDE = 1200  # メモリを節約するため、この大きさまで縮めて持つ


class FetchError(Exception):
    """ページの取得の失敗。メッセージはそのまま画面に表示できる。"""


_COOKIE_FILE_ENV = "KTB_COOKIE_FILE"
# extract_cookies・add_cookie_header・saveを直列にするための、共有のロック
_cookie_lock = threading.RLock()
_shared_cookie_jar: MozillaCookieJar | None = None


def _cookie_path() -> Path:
    """クッキーの保存先。環境変数KTB_COOKIE_FILEがあればそれを使う。"""
    if path := os.environ.get(_COOKIE_FILE_ENV):
        return Path(path)
    return Path.home() / ".local" / "share" / "ktb" / "cookies.txt"


# よくある複合サフィックス(完全な一覧ではない)。これらを指定したDomainクッキーは受け付けない
_PUBLIC_SUFFIXES = frozenset(
    """
    co.uk org.uk me.uk ltd.uk plc.uk net.uk sch.uk ac.uk gov.uk
    com.au net.au org.au edu.au gov.au asn.au id.au
    co.jp ne.jp or.jp go.jp ac.jp ad.jp ed.jp gr.jp lg.jp
    com.tw org.tw gov.tw edu.tw net.tw
    com.cn net.cn org.cn gov.cn com.hk com.kr co.kr or.kr go.kr ne.kr
    com.br com.mx gob.mx com.ar co.in net.in org.in firm.in gen.in ind.in
    com.sg com.my co.nz org.nz com.pl com.tr co.za com.vn com.ph
    co.id com.co com.pe com.ve com.cl com.ec com.py com.uy com.gt com.do
    """.split()
)


def _request_hostname(request) -> str:
    return (urlparse(request.get_full_url()).hostname or "").lower()


class _CookiePolicy(DefaultCookiePolicy):
    """標準のポリシーに、公開サフィックスの拒否と単一ラベルホストの扱いの修正を足す。"""

    def __init__(self) -> None:
        # Domain属性なしのクッキーはそのホストだけに送る(サブドメインには送らない)
        super().__init__(strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain)

    @staticmethod
    def _is_public_suffix(cookie) -> bool:
        if not cookie.domain_specified:
            return False
        d = cookie.domain.lstrip(".").lower()
        return "." not in d or d in _PUBLIC_SUFFIXES

    def set_ok_domain(self, cookie, request):
        if self._is_public_suffix(cookie):
            return False
        if not cookie.domain_specified:
            # 標準ライブラリは http://foo/ を foo.local と読み替える。元のホスト名に戻す
            raw = _request_hostname(request)
            if raw and "." not in raw and cookie.domain == raw + ".local":
                cookie.domain = raw
        return super().set_ok_domain(cookie, request)

    def return_ok_domain(self, cookie, request):
        if self._is_public_suffix(cookie):
            return False
        if not cookie.domain_specified:
            # ホスト限定クッキーは、実ホスト名の完全一致だけで送る(foo.localをfooと読み替えさせない)
            return _request_hostname(request) == cookie.domain
        return super().return_ok_domain(cookie, request)


def _cookie_fingerprint(c) -> tuple:
    return (
        c.value,
        c.expires,
        c.secure,
        c.domain,
        c.domain_specified,
        c.path,
        c.discard,
    )


def _cookie_state(jar) -> dict[tuple[str, str, str], tuple]:
    return {(c.domain, c.path, c.name): _cookie_fingerprint(c) for c in jar}


class _CookieJar(MozillaCookieJar):
    """最後に保存ファイルと同期した時点のクッキーの状態を覚えておくJar。"""

    def __init__(self, filename=None, policy=None) -> None:
        super().__init__(filename, policy=policy)
        self.synced: dict[tuple[str, str, str], tuple] = {}

    def load(self, *args, **kwargs) -> None:
        super().load(*args, **kwargs)
        self.synced = _cookie_state(self)


def _new_cookie_jar(filename: str | None) -> MozillaCookieJar:
    return _CookieJar(filename, policy=_CookiePolicy())


def _cookie_jar() -> MozillaCookieJar:
    """全ての通信で共有するCookieJar。初回に保存ファイルを読み込む(壊れていれば空から始める)。"""
    global _shared_cookie_jar
    with _cookie_lock:
        if _shared_cookie_jar is None:
            try:
                jar = _new_cookie_jar(str(_cookie_path()))
            except Exception:  # 保存先を決められないときは、メモリ上だけで続ける
                jar = _new_cookie_jar(None)
            try:
                # セッションクッキーも再起動後に残す。期限切れのものは読み込まない
                jar.load(ignore_discard=True)
            except (OSError, ValueError):  # 無い・壊れている・読めない
                jar.clear()
            _shared_cookie_jar = jar
        return _shared_cookie_jar


def _save_cookies(jar: MozillaCookieJar) -> None:
    """クッキーを保存する。失敗してもブラウジングは止めず、メモリ上だけで続ける。

    別プロセスが先に保存したクッキーを消さないよう、保存ファイルの最新内容に、
    自分が変えた(追加・値の変更・削除した)キーだけを反映して書く。
    """
    if not jar.filename:
        return
    tmp_name = None
    lock_file = None
    try:
        with _cookie_lock:
            path = Path(jar.filename)
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                import fcntl

                lock_file = open(path.parent / (path.name + ".lock"), "a")
                fcntl.flock(lock_file, fcntl.LOCK_EX)
            except (OSError, ImportError):  # ロックできない環境では、そのまま続ける
                pass
            merged = _new_cookie_jar(str(path))
            try:
                merged.load(ignore_discard=True)
            except (OSError, ValueError):  # 無い・壊れている・読めない
                merged.clear()
            current = _cookie_state(jar)
            synced = getattr(jar, "synced", {})
            file_state = _cookie_state(merged)
            for cookie in jar:
                key = (cookie.domain, cookie.path, cookie.name)
                if key in synced and synced[key] == current[key]:
                    continue  # 自分は変えていない
                # 別プロセスが先に変えていたら、そのキーには適用しない
                if file_state.get(key) == synced.get(key):
                    merged.set_cookie(cookie)
            for key in synced.keys() - current.keys():
                # 別プロセスが変えた(期限を延長した等)クッキーは消さない
                if file_state.get(key) == synced[key]:
                    try:
                        merged.clear(*key)
                    except KeyError:  # 既に別プロセスが消している
                        pass
            # 認証情報を含むので、同じフォルダの一時ファイル(権限0600)に書いて置き換える
            fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
            os.close(fd)
            merged.save(filename=tmp_name, ignore_discard=True)
            os.replace(tmp_name, path)
            tmp_name = None
            if hasattr(jar, "synced"):
                jar.synced = current
    except (OSError, ValueError):
        pass
    finally:
        if lock_file:
            lock_file.close()  # ロックも解放される
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


class _SavingCookieProcessor(urllib.request.HTTPCookieProcessor):
    """応答を受けるたび(リダイレクトの途中も含む)に、クッキーを保存する。"""

    def http_request(self, request):
        with _cookie_lock:
            return super().http_request(request)

    def http_response(self, request, response):
        with _cookie_lock:
            response = super().http_response(request, response)
            headers = response.info()
            if headers.get_all("Set-Cookie") or headers.get_all("Set-Cookie2"):
                _save_cookies(self.cookiejar)
        return response

    https_request = http_request
    https_response = http_response


# <meta http-equiv="refresh">をたどる回数の上限(循環で止まらなくなるのを防ぐ)
MAX_META_REFRESHES = 5


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """リダイレクト先もhttpとhttpsだけに限る。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            newurl = normalize_url(newurl)
        except InvalidURLError as error:
            raise FetchError(t("fetch.redirect_blocked", error=error)) from error
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_page(
    url: str, *, timeout: float = TIMEOUT_SECONDS, max_bytes: int = MAX_BODY_BYTES
) -> Page:
    """ページを取得して解析する。失敗したらFetchErrorを送出する。"""
    return _fetch_document(url, timeout=timeout, max_bytes=max_bytes)


def fetch_page_post(
    url: str, data: bytes, *, timeout: float = TIMEOUT_SECONDS, max_bytes: int = MAX_BODY_BYTES
) -> Page:
    """フォームのデータをPOSTして、返ってきたページを解析する。失敗したらFetchErrorを送出する。"""
    return _fetch_document(
        url,
        method="POST",
        data=data,
        content_type="application/x-www-form-urlencoded",
        timeout=timeout,
        max_bytes=max_bytes,
    )


def _fetch_document(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    content_type: str | None = None,
    timeout: float,
    max_bytes: int,
) -> Page:
    for hops in range(MAX_META_REFRESHES + 1):
        response = _download(
            url,
            accept="text/html,application/xhtml+xml,text/plain;q=0.8",
            content_types=(*_HTML_TYPES, "text/plain"),
            timeout=timeout,
            max_bytes=max_bytes,
            method=method,
            data=data,
            content_type=content_type,
        )
        text = decode_body(response.body, response.headers.get_content_charset())
        if response.content_type == "text/plain":
            return parse_plain_text(text, response.url)
        refresh_url = meta_refresh_url(text, response.url) if hops < MAX_META_REFRESHES else None
        if refresh_url is None:
            break
        # meta refreshは、POSTで送った場合でもGETで開き直す
        url, method, data, content_type = refresh_url, "GET", None, None
    return parse_html(text, response.url)


def fetch_image(
    url: str, *, timeout: float = TIMEOUT_SECONDS, max_bytes: int = MAX_BODY_BYTES
) -> PILImage.Image:
    """画像を取得して、表示用に整える。表示できなければFetchErrorを送出する。"""
    response = _download(
        url,
        accept="image/png,image/jpeg,image/webp,image/gif;q=0.8",
        content_types=_IMAGE_TYPES,
        timeout=timeout,
        max_bytes=max_bytes,
    )
    return decode_image(response.body)


def decode_image(body: bytes) -> PILImage.Image:
    """画像を復号し、縮小して、透明な部分を白で塗る。"""
    try:
        with PILImage.open(io.BytesIO(body), formats=_IMAGE_FORMATS) as source:
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise FetchError(t("fetch.image_too_large"))
            if min(source.size) < MIN_IMAGE_SIDE:
                raise FetchError(t("fetch.image_too_small"))
            source.draft("RGB", (_STORED_IMAGE_SIDE, _STORED_IMAGE_SIDE))
            image = ImageOps.exif_transpose(source).convert("RGBA")
    except FetchError:
        raise
    except Exception as error:  # 壊れた画像では、Pillowがさまざまな例外を送出する
        raise FetchError(t("fetch.image_unreadable", error=error)) from error
    image.thumbnail((_STORED_IMAGE_SIDE, _STORED_IMAGE_SIDE))
    # Webの画像は白い背景を想定していることが多く、暗い端末では見えなくなる
    result = PILImage.new("RGB", image.size, "white")
    result.paste(image, mask=image.getchannel("A"))
    return result


@dataclass(frozen=True)
class _Response:
    body: bytes
    url: str  # リダイレクト後のURL
    content_type: str
    headers: Headers


def _download(
    url: str,
    *,
    accept: str,
    content_types: Collection[str],
    timeout: float,
    max_bytes: int,
    method: str = "GET",
    data: bytes | None = None,
    content_type: str | None = None,
) -> _Response:
    """URLの中身を取得する。失敗したらFetchErrorを送出する。"""
    try:
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        if content_type:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(
            normalize_url(url), data=data, headers=headers, method=method
        )
        # 証明書はOSの証明書ストアで検証する。Pythonが既定で参照する証明書ファイルは、
        # 環境によって(uvで入れたmacOSのPythonなど)ルート証明書が足りない
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        opener = urllib.request.build_opener(
            _SafeRedirectHandler,
            urllib.request.HTTPSHandler(context=context),
            _SavingCookieProcessor(_cookie_jar()),
        )
        deadline = time.monotonic() + timeout
        with opener.open(request, timeout=timeout) as response:
            headers = response.headers
            # Content-Typeがないと、get_content_type()はtext/plainを返す
            content_type = headers.get_content_type() if "Content-Type" in headers else "text/html"
            if content_type not in content_types:
                raise FetchError(t("fetch.unsupported_type", content_type=content_type))
            encoding = headers.get("Content-Encoding", "identity").strip().lower()
            if encoding not in ("", "identity"):
                raise FetchError(t("fetch.unsupported_encoding", encoding=encoding))
            body = _read_body(response, deadline, max_bytes)
            final_url = normalize_url(response.geturl())
            # リダイレクト先に#以降がなければ、元のURLのものを引き継ぐ
            fragment = urldefrag(url).fragment
            if fragment and not urldefrag(final_url).fragment:
                final_url = normalize_url(f"{final_url}#{fragment}")
            return _Response(body, final_url, content_type, headers)
    except urllib.error.HTTPError as error:
        error.close()
        raise FetchError(f"HTTP {error.code} {error.reason}".rstrip()) from error
    except InvalidURLError as error:
        raise FetchError(str(error)) from error
    except TimeoutError as error:
        raise FetchError(t("fetch.timeout")) from error
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise FetchError(t("fetch.timeout")) from error
        if isinstance(error.reason, ssl.SSLCertVerificationError):
            reason = error.reason.verify_message
            raise FetchError(t("fetch.certificate", reason=reason)) from error
        raise FetchError(t("fetch.connect_failed", reason=error.reason)) from error
    except (OSError, HTTPException) as error:
        raise FetchError(t("fetch.comm_failed", error=error or type(error).__name__)) from error


def _read_body(response, deadline: float, max_bytes: int) -> bytes:
    """本文を読む。少しずつ送り続けるサーバーも、期限で打ち切る。"""
    body = bytearray()
    while chunk := response.read1(_CHUNK_BYTES):
        body += chunk
        if len(body) > max_bytes:
            raise FetchError(t("fetch.too_big", max_bytes=max_bytes))
        if time.monotonic() > deadline:
            raise TimeoutError
    expected = response.headers.get("Content-Length", "")
    if expected.isdecimal() and "Transfer-Encoding" not in response.headers:
        if len(body) < int(expected):
            raise FetchError(t("fetch.cut_off"))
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
# ANSIカラーなので、実際の色は端末のパレットで決まる(rgbの値は(0, 0, 255)のまま)
_LINK_COLOR = Color.parse("ansi_bright_blue")
# リンク番号「[NN]」は、黄色背景・白文字・太字のバッジにして目立たせる
_LINK_BADGE_STYLE = Style(
    foreground=Color.parse("#ffffff"), background=Color.parse("#ffff00"), bold=True
)
_QUOTE_BAR = "│ "
_COLUMN_SEPARATOR = " │ "
_MIN_TEXT_WIDTH = 4


def render_spans(
    spans: tuple[Span, ...], base: Style = Style(), badged: set[int] | None = None
) -> Content:
    """リンクに青文字と下線とクリックの動作を付ける。

    文字色が既に決まっている文字(見出しなど)は、青が背景と合わないことがあるため、
    文字色を変えず下線だけにする。先頭のリンク番号「[NN]」だけは、見出しの中でも
    バッジの色にする。フォームの欄は、色を付けずに下線とクリックの動作を付ける。

    badgedは、既に現れたリンクの番号。リンクが複数のブロックにまたがると、後ろの
    ブロックの本文が偶然「[NN]」で始まることがあるため、バッジは最初に現れたSpanに
    だけ付ける。ページ全体で共有するときに渡し、省略するとこの呼び出しの中だけで判定する。
    """
    if badged is None:
        badged = set()
    parts = []
    for span in spans:
        style = base
        if span.form is not None:
            style += Style(underline=True)
            style += Style.from_meta({"@click": f"app.form_field({span.form})"})
        elif span.link is not None:
            if base.foreground is None:
                style += Style(foreground=_LINK_COLOR)
            style += Style(underline=True)
            click = Style.from_meta({"@click": f"app.open_link({span.link})"})
            style += click
            number = f"[{span.link:02d}]"
            first = span.link not in badged
            badged.add(span.link)
            if first and span.text.startswith(number):
                # 番号部分は下線なしのバッジにし、残りは従来のリンクの装飾にする
                parts.append((number, base + _LINK_BADGE_STYLE + click))
                parts.append((span.text[len(number) :], style))
                continue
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


FormValues =Mapping[tuple[int, int], FieldValue]  # (formの位置, 欄の位置) -> 上書きした値


def _refresh_spans(spans: tuple[Span, ...], page: Page, form_values: FormValues) -> tuple[Span, ...]:
    """欄の文字を、上書きした値で作り直す。"""
    result = []
    for span in spans:
        location = page.form_location(span.form) if span.form is not None else None
        if location is not None and location in form_values:
            field: FormField = page.forms[location[0]].fields[location[1]]
            value = form_values[location]
            if isinstance(value, bool):
                text = format_field_text(field, span.form, checked=value)
            else:
                text = format_field_text(field, span.form, value=value)
            span = replace(span, text=text)
        result.append(span)
    return tuple(result)


def _refresh_block(block: Block, page: Page, form_values: FormValues) -> Block:
    if block.table is None:
        return replace(block, spans=_refresh_spans(block.spans, page, form_values))
    rows = tuple(
        tuple(
            replace(cell, spans=_refresh_spans(cell.spans, page, form_values)) for cell in row
        )
        for row in block.table.rows
    )
    return replace(block, table=replace(block.table, rows=rows))


def render_block(
    block: Block,
    width: int,
    badged: set[int] | None = None,
    form_values: FormValues | None = None,
    page: Page | None = None,
) -> list[Content]:
    """1つのブロックを、折り返し済みの行にする。badgedはrender_spansと同じ。

    欄の値を上書きするときは、欄の位置を引くために、ブロックを含むpageも渡す。
    """
    if badged is None:
        badged = set()
    if form_values and page is not None:
        block = _refresh_block(block, page, form_values)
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
        lines = render_table(block.table, text_width, badged)
    else:
        wrapper = wrap_preformatted if block.kind is BlockKind.PREFORMATTED else wrap_line
        lines = _wrap(render_spans(block.spans, base, badged), text_width, wrapper)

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


def render_table(table: Table, width: int, badged: set[int] | None = None) -> list[Content]:
    """列をそろえた表。幅に収まらなければ、1行ずつ「列名: 値」にする。

    ただし、見出しのない表は、見た目のために使われていることが多い。
    幅に収まらないときは、仮の列名を付けずに普通の文章にする。
    列の位置が分からない表も、別の列の見出しを付けないよう文章にする。
    badgedはrender_spansと同じ。
    """
    if badged is None:
        badged = set()
    if not table.has_columns:
        return _render_prose(table, width, badged)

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
        if table.has_heading:
            return _render_records(table, width, badged)
        return _render_prose(table, width, badged)

    lines = []
    for index, row in enumerate(table.rows):
        base = Style(bold=True) if index < table.header_rows else Style()
        parts: list[Content] = []
        column = 0
        for cell in row:
            parts += [Content(" " * size) for size in widths[column : cell.column]]
            size = _span_width(widths, cell.column, cell.colspan)
            content = Content("") if cell.repeated else render_spans(cell.spans, base, badged)
            parts.append(content + " " * (size - cell_len(content.plain)))
            column = cell.column + cell.colspan
        parts += [Content(" " * size) for size in widths[column:]]
        lines.append(Content(_COLUMN_SEPARATOR).join(parts))
        if index == table.header_rows - 1:
            lines.append(Content("─┼─".join("─" * size for size in widths)))
    return lines


def _span_width(widths: list[int], column: int, count: int) -> int:
    return sum(widths[column : column + count]) + len(_COLUMN_SEPARATOR) * (count - 1)


def _render_prose(table: Table, width: int, badged: set[int]) -> list[Content]:
    """表の1行を1つの段落にし、セルの中身を順につなげる。"""
    lines: list[Content] = []
    for row in table.rows:
        if lines:
            lines.append(Content(""))
        cells = [
            render_spans(cell.spans, badged=badged) for cell in row if cell.spans and not cell.repeated
        ]
        lines += _wrap(Content(" ").join(cells), width)
    return lines


def _render_records(table: Table, width: int, badged: set[int]) -> list[Content]:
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
                # 複数の列にまたがる列名は、1度だけ描画して使い回す(2列目以降もバッジを保つ)
                name = render_spans(cell.spans, Style(bold=True), badged)
                for column in range(cell.column, cell.column + cell.colspan):
                    names.setdefault(column, []).append(name)

    lines: list[Content] = []
    for row in body:
        if lines:
            lines.append(Content(""))
        cells = [cell for cell in row if cell.spans]
        row_name = None
        if not names and len(cells) == 2 and cells[0].is_header and not cells[1].is_header:
            # 列名がなく左端が<th>の表では、その<th>が値の名前になっている
            row_name = render_spans(cells.pop(0).spans, Style(bold=True), badged)
        for cell in cells:
            value = render_spans(cell.spans, badged=badged)
            if row_name is not None:
                value = Content.assemble(row_name, ": ", value)
            elif not table.is_title_row(row):
                default = [Content.styled(t("table.column", n=cell.column + 1), Style(bold=True))]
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


# 画像のURLと使える幅(桁)から、表示する大きさ(桁, 行)を返す。表示しない画像ならNone
ImageSizer = Callable[[str, int], tuple[int, int] | None]


@dataclass(frozen=True)
class ImagePlace:
    """画像を重ねて表示する場所。単位は桁と行。"""

    url: str
    x: int
    y: int
    width: int
    height: int


def layout_page(
    page: Page,
    width: int,
    image_size: ImageSizer = lambda url, width: None,
    form_values: FormValues | None = None,
) -> tuple[Content, list[int], list[ImagePlace]]:
    """ページ全体の表示内容と、各ブロックが始まる行の番号と、画像の場所を返す。

    画像の場所は、画像を含むブロックのすぐ下に、空の行として確保する。
    """
    lines: list[Content] = []
    starts: list[int] = []
    places: list[ImagePlace] = []
    previous: Block | None = None
    badged: set[int] = set()  # バッジを付けたリンクの番号。ページ全体で共有する
    for block in page.blocks:
        # 続いた箇条書きの間だけは空行を入れない
        if previous and not (previous.kind is block.kind is BlockKind.LIST_ITEM):
            shared = tuple(
                a for a, _ in takewhile(lambda pair: pair[0] is pair[1], zip(previous.nest, block.nest))
            )
            lines.append(Content(_nest_prefix(shared, width).rstrip()))
        starts.append(len(lines))
        lines += render_block(block, width, badged, form_values, page)
        prefix = _nest_prefix(block.nest, width)
        x = cell_len(prefix)
        for url in block.images:
            if size := image_size(url, max(width - x, 1)):
                places.append(ImagePlace(url, x, len(lines), *size))
                lines += [Content(prefix.rstrip())] * size[1]
        previous = block
    if not lines:
        return Content(t("page.empty")), [], []
    return Content("\n").join(lines), starts, places


def render_page(page: Page, width: int, form_values: FormValues | None = None) -> Content:
    return layout_page(page, width, form_values=form_values)[0]


# --- 画像 -------------------------------------------------------------------

MAX_IMAGES = 50  # 1ページで取得する画像の数
_IMAGE_THREADS = 4
_MAX_IMAGE_COLUMNS = 200  # kittyの方式で表せるのは297桁まで
_MAX_IMAGE_ROWS = 20


@dataclass(frozen=True)
class ImageSupport:
    """端末に画像を表示する方法。"""

    widget: type[Widget]  # textual-imageの、画像を表示する部品
    cell_width: int  # 1文字分の大きさ(ピクセル)
    cell_height: int

    def fit(self, size: tuple[int, int], max_columns: int) -> tuple[int, int]:
        """画像の大きさ(ピクセル)から、縦横比を保って収まる(桁, 行)を求める。"""
        width, height = size
        max_columns = min(max_columns, _MAX_IMAGE_COLUMNS)
        scale = min(
            1, max_columns * self.cell_width / width, _MAX_IMAGE_ROWS * self.cell_height / height
        )
        return (
            max(round(width * scale / self.cell_width), 1),
            max(round(height * scale / self.cell_height), 1),
        )


def detect_image_support() -> ImageSupport | None:
    """端末が画像の表示(kittyの方式かSixel)に対応しているかを調べる。

    端末に問い合わせて返事を標準入力から読むので、Textualが動き出す前に呼ぶこと。
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    # 大きさが未設定(0)の端末では、textual-imageが0で割って失敗する
    try:
        if 0 in os.get_terminal_size(sys.stdout.fileno()):
            return None
    except OSError:
        return None
    # 問い合わせはimportしたときに行われるため、ここでimportする
    from textual_image import renderable
    from textual_image._terminal import get_cell_size
    from textual_image.widget import Image

    # 未対応の端末用の、文字で描いた粗い画像は使わない
    if renderable.Image not in (renderable.TGPImage, renderable.SixelImage):
        return None
    return ImageSupport(Image, *get_cell_size())


class PageView(Static):
    """ページの本文。幅が変わると折り返し直す。

    画像は、本文の中に空けた行の上に、別の部品として重ねる。
    """

    def __init__(self, image_support: ImageSupport | None = None) -> None:
        super().__init__(id="page")
        self._page: Page | None = None
        self._wrapped_width = 0
        self._block_lines: list[int] = []
        self._image_support = image_support
        self._images: Mapping[str, PILImage.Image] = {}
        self._form_values: FormValues = {}
        # (URL, そのURLの何番目か) -> 表示中の部品
        self._image_widgets: dict[tuple[str, int], Widget] = {}

    def show(
        self,
        page: Page,
        images: Mapping[str, PILImage.Image],
        form_values: FormValues | None = None,
    ) -> None:
        self._page = page
        self._images = images
        self._form_values = form_values or {}
        self._redraw()

    @property
    def link_style(self) -> RichStyle:
        # Textualの既定の動作では、見出しの中のリンクまで本文用の文字色になり、
        # 背景色によっては読めない。色は変えず、下線だけを付ける
        return RichStyle(underline=True)

    def line_of(self, block_index: int) -> int:
        """ブロックが始まる行の番号。"""
        return self._block_lines[block_index]

    def block_at(self, line: int) -> int | None:
        """その行を含むブロックの番号。最初のブロックより前ならNone。"""
        index = bisect_right(self._block_lines, line) - 1
        return index if index >= 0 else None

    def on_resize(self, event: Resize) -> None:
        if event.size.width != self._wrapped_width:
            self._redraw()

    def _redraw(self) -> None:
        if self._page is not None:
            self._wrapped_width = self.size.width
            content, self._block_lines, places = layout_page(
                self._page, self._wrapped_width, self._image_size, self._form_values
            )
            self.update(content)
            self._place_images(places)

    def _image_size(self, url: str, width: int) -> tuple[int, int] | None:
        image = self._images.get(url)
        if image is None or self._image_support is None:
            return None
        return self._image_support.fit(image.size, width)

    def _place_images(self, places: list[ImagePlace]) -> None:
        """画像の部品を場所に合わせる。送り直しを避けるため、同じ画像の部品は使い回す。"""
        old, self._image_widgets = self._image_widgets, {}
        added = []
        counts: Counter[str] = Counter()
        for place in places:
            key = (place.url, counts[place.url])
            counts[place.url] += 1
            image = self._images[place.url]
            widget = old.pop(key, None)
            if widget is not None and widget.image is not image:  # 再読込した
                old[key] = widget
                widget = None
            if widget is None:
                widget = self._image_support.widget(image, classes="image")
                added.append(widget)
            widget.styles.width = place.width
            widget.styles.height = place.height
            widget.styles.offset = (place.x, place.y)
            self._image_widgets[key] = widget
        for widget in old.values():
            widget.image = None  # 端末が覚えている画像も消す
            widget.remove()
        if added:
            self.parent.mount(*added)


# --- 画面 -------------------------------------------------------------------

Fetcher = Callable[[str], Page]
Poster = Callable[[str, bytes], Page]
# :fillで値を入れられない欄(selectは別に扱う)
_NO_FILL_TYPES = frozenset({"checkbox", "radio", "submit", "image", "reset", "button", "file", "hidden"})
ImageFetcher = Callable[[str], PILImage.Image]
_IMAGE_REDRAW_SECONDS = 0.1  # 続けて届いた画像を、まとめて表示する間隔


# 行は画面の幅で折り返され、横には動かせないので、hとlは1画面ずつの移動に使う
_VI_KEYS = {"j": "down", "k": "up", "h": "page_up", "l": "page_down"}


class Body(VerticalScroll, inherit_bindings=False):
    """本文の領域。矢印キーなどはアプリの割り当てに任せ、親クラスの割り当ては引き継がない。"""


class NavButton(Static):
    """下部バーやコマンド候補のボタン。クリックすると、押されたことをMessageで知らせる。"""

    class Pressed(Message):
        def __init__(self, button: NavButton) -> None:
            super().__init__()
            self.button = button

    def __init__(self, label: str, id: str) -> None:
        super().__init__(label, id=id, markup=False)

    def on_click(self, event: Click) -> None:
        event.stop()
        self.post_message(self.Pressed(self))


# 下部バーのボタン: (id, 表示の翻訳キー, 押したときの動作)。
# 言語は起動時に決まるので、表示はcompose()でt()に通す
_NAV_BUTTONS = (
    ("nav-reload", "nav.reload", "reload"),
    ("nav-back", "nav.back", "back"),
    ("nav-forward", "nav.forward", "forward"),
    ("nav-address", "nav.address", "focus_address"),
    ("nav-command", "nav.command", "command_mode"),
    ("nav-quit", "nav.quit", "quit"),
)


# コマンドモードで見せる候補。openだけは、続けてURLを打てるよう入力欄に残す
_COMMAND_CHIPS = ("back", "forward", "reload", "toggle", "open", "q")


class MiniBrowser(App[None]):
    TITLE = "KTB"
    ENABLE_COMMAND_PALETTE = False  # Ctrl+Pを「戻る」に使う

    CSS = """
    #body { height: 1fr; padding: 0 1; scrollbar-gutter: stable; }
    #page { height: auto; }
    .image { position: absolute; }
    #header { height: 1; padding: 0 1; background: #ffffff; color: #000000; text-wrap: nowrap; text-overflow: ellipsis; }
    #address-line { height: 1; display: none; }
    #address-line.active { display: block; }
    #address { width: 1fr; height: 1; border: none; padding: 0 1; }
    #bar { height: 1; background: #ffffff; color: #000000; }
    NavButton { width: auto; height: 1; margin: 0; background: #ffffff; color: #000000; }
    NavButton:hover { text-style: bold underline; }
    #mode { width: auto; height: 1; text-style: bold; }
    #status { width: 1fr; height: 1; padding: 0 1; background: #ffffff; color: #000000; text-wrap: nowrap; text-overflow: ellipsis; }
    #status.error { background: $error; color: $text; }
    #command-help { height: 1; background: #ffffff; color: #000000; display: none; }
    #command-help.active { display: block; }
    #command-line { height: 1; display: none; }
    #command-line.active { display: block; }
    #command-prompt { width: 1; }
    #command { width: 1fr; height: 1; border: none; padding: 0; }
    #form-line { height: 1; display: none; }
    #form-line.active { display: block; }
    #form-label { width: auto; padding-right: 1; text-style: bold; }
    #form-input { width: 1fr; height: 1; border: none; padding: 0; }
    """

    # 入力欄で文字を打っている間も効くよう、priorityを付ける
    BINDINGS = [
        Binding("ctrl+p", "back", "戻る", priority=True),
        Binding("ctrl+n", "forward", "進む", priority=True),
        Binding("ctrl+r", "reload", "再読込", priority=True),
        Binding("ctrl+t", "toggle_view", "本文/全体", priority=True),
        Binding("ctrl+l", "focus_address", "入力欄", priority=True),
        Binding("ctrl+g", "toggle_images", "画像", priority=True),
        Binding("ctrl+i", "toggle_images", "画像", show=False, priority=True),
        Binding("ctrl+q", "quit", "終了", priority=True),
        Binding("escape", "focus_body", show=False, priority=True),
        Binding("up", "scroll_body('up')", show=False),
        Binding("down", "scroll_body('down')", show=False),
        Binding("pageup", "scroll_body('page_up')", show=False),
        Binding("pagedown", "scroll_body('page_down')", show=False),
        Binding("home", "scroll_body('home')", show=False),
        Binding("end", "scroll_body('end')", show=False),
    ]

    class FetchFinished(Message):
        """別スレッドでの取得が終わった。"""

        def __init__(self, request_id: int, result: Page | str) -> None:
            super().__init__()
            self.request_id = request_id
            self.result = result  # 成功ならPage、失敗ならエラーの説明

    class ImageFetched(Message):
        """別スレッドで、画像の取得が終わった。"""

        def __init__(self, page: Page, url: str, image: PILImage.Image) -> None:
            super().__init__()
            self.page = page
            self.url = url
            self.image = image

    def __init__(
        self,
        start_url: str | None = None,
        fetcher: Fetcher = fetch_page,
        image_support: ImageSupport | None = None,
        image_fetcher: ImageFetcher = fetch_image,
        images_enabled: bool = True,
        poster: Poster = fetch_page_post,
        language: str | None = None,
    ) -> None:
        super().__init__()
        set_language(language if language is not None else detect_language())
        self.history = History()
        self.page: Page | None = None  # 開いているページの全体
        self.view: Page | None = None  # 表示している範囲。pageかpage.main
        self._fetcher = fetcher
        self._poster = poster
        # フォームの欄の、編集した値。キーはPage.form_field_keyで、表示の範囲が変わっても残る
        self._form_overrides: dict[tuple[int, int], FieldValue] = {}
        self._editing: tuple[int, int] | None = None  # 編集行で編集中の欄
        # POSTのスレッドが動いている間はTrue(二重送信を防ぐ)。画面遷移では解除しない
        self._posting = False
        self._post_request_id: int | None = None  # 動いているPOSTの取得の番号
        self._start_url = start_url
        self._request_id = 0
        self._navigation = Navigation.VISIT
        self._address_at_request = ""
        self._address_focused_while_loading = False
        self._address_focused_at_load = False
        self._image_support = image_support  # Noneなら、画像は取得も表示もしない
        self._image_fetcher = image_fetcher
        self._images_enabled = images_enabled
        self._images: dict[str, PILImage.Image] = {}  # 開いているページの、取得した画像
        self._requested_images: set[str] = set()
        self._image_generation = 0  # 画像をOFFにするたびに増やす
        self._image_redraw_pending = False
        self._address_hide_pending = False  # クリック中に外れたアドレス行を、Clickの後で隠す
        self._address_hide_generation = 0  # 保留が変わるたびに増やす(古いタイマーの無効化用)
        self._pending_link_digit: str | None = None  # 本文で打った、リンク番号の1桁目

    def compose(self) -> ComposeResult:
        yield Static(t("header.empty"), id="header", markup=False)
        # ページを開くまでは、入力欄を出しておく
        with Horizontal(id="address-line", classes="active"):
            yield Input(placeholder=t("address.placeholder"), id="address")
        # 最初のページを開くまで、本文はフォーカスを受け取らない
        with Body(id="body", can_focus=False):
            yield PageView(self._image_support)
        with Horizontal(id="command-help"):
            for name in _COMMAND_CHIPS:
                yield NavButton(f"[{name}]", id=f"chip-{name}")
        with Horizontal(id="command-line"):
            yield Static(":", id="command-prompt", markup=False)
            yield Input(id="command")
        with Horizontal(id="form-line"):
            yield Static("", id="form-label", markup=False)
            yield Input(id="form-input")
        # ボタンと表示範囲と状態を1行に並べる。幅が足りなければ、右端の状態が省略される
        with Horizontal(id="bar"):
            for button_id, label_key, _ in _NAV_BUTTONS:
                yield NavButton(t(label_key), id=button_id)
            yield Static("", id="mode", markup=False)
            yield Static(t("status.initial"), id="status", markup=False)

    def on_mount(self) -> None:
        address = self.query_one("#address", Input)
        address.focus()
        if self._start_url:
            address.value = self._start_url
            self._open_input(self._start_url)

    # 操作

    async def on_event(self, event: Event) -> None:
        # 本文が受け取ってから入力欄に移ると、その間に届いたEnterなどが本文に送られてしまう。
        # そのため、フォーカスのある部品に送られる前に、ここで移す
        if (
            isinstance(event, (Key, Paste))
            and not event.is_forwarded
            and isinstance(self.focused, Body)
            and self._handle_body_input(event)
        ):
            return
        await super().on_event(event)

    def _handle_body_input(self, event: Key | Paste) -> bool:
        """本文にフォーカスがあるときの入力。ここで処理が済めばTrue。

        数字は2桁そろった時点でリンクを開く。数字以外の入力で、1桁目は破棄する。
        貼り付けは、内容をすべて選択した入力欄に送り、置き換えさせる。
        """
        if isinstance(event, Key) and event.is_printable and event.character.isdecimal():
            self._type_link_digit(event.character)
            return True
        if self._pending_link_digit is not None:
            self._pending_link_digit = None
            # 「もう1桁入力」の表示を戻す。Ctrl+Lの案内などは、この後で上書きする
            if self.view is not None:
                self._show_summary()
        if isinstance(event, Paste):
            self.action_focus_address()
            return False
        if not event.is_printable:
            return False
        if event.character in (":", "："):
            self._enter_command_mode()
        elif event.character in _VI_KEYS:
            self.action_scroll_body(_VI_KEYS[event.character])
        else:
            self._show_status(t("status.press_ctrl_l"))
        return True

    def _type_link_digit(self, digit: str) -> None:
        """本文で打った数字。1桁目は覚えておき、2桁目でそのリンクを開く。"""
        if self._pending_link_digit is None:
            self._pending_link_digit = digit
            self._show_status(t("status.link_digit", digit=digit))
            return
        text = self._pending_link_digit + digit
        self._pending_link_digit = None
        self.action_open_link(link_number_from_input(text))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "command":
            self.action_focus_body()  # 入力欄を隠してから実行する
            self._execute_command(event.value)
            return
        if event.input.id == "form-input":
            self._commit_form_edit(event.value)
            return
        number = link_number_from_input(event.value)
        if number is None:
            self._open_input(event.value)
        else:
            self.action_open_link(number)

    def action_open_link(self, number: int) -> None:
        self._pending_link_digit = None  # クリックで開いたときも、入力途中の1桁目は破棄する
        url =self.view.link_url(number) if self.view else None
        if url is None:
            self._show_status(t("status.no_such_link"), error=True)
        elif is_same_page_link(self.page.url, url):
            # 取得し直さず、履歴にも追加しない
            if self._go_to_fragment(urldefrag(url).fragment):
                self.action_focus_body()
                self._show_status(t("status.moved_to", number=number))
            else:
                message = t("status.fragment_not_found", number=number)
                self._show_status(message, error=True)
        else:
            self._load(url, Navigation.VISIT)

    def action_back(self) -> None:
        self._move(Navigation.BACK, t("status.no_back"))

    def action_forward(self) -> None:
        self._move(Navigation.FORWARD, t("status.no_forward"))

    def action_reload(self) -> None:
        self._move(Navigation.RELOAD, t("status.no_reload"))

    def action_toggle_view(self) -> None:
        if self.page is None:
            self._show_status(t("status.no_page"), error=True)
        elif self.page.main is None:
            self._show_status(t("status.no_main"))
        else:
            self._show_view(self.page.main if self.view is self.page else self.page)
            self._show_summary()

    def action_toggle_images(self) -> None:
        if self._image_support is None:
            self._show_status(t("status.images_unsupported"), error=True)
            return
        self._images_enabled = not self._images_enabled
        if self._images_enabled:
            self._show_status(t("status.images_on"))
            self._load_images()
        else:
            self._image_generation += 1  # 取得中のスレッドを止める
            self._images = {}
            self._requested_images = set()
            self._redraw_view()
            self._show_status(t("status.images_off"))
        if self.view is not None:
            self._show_mode()

    def action_focus_address(self) -> None:
        self._pending_link_digit = None
        self._leave_command_mode()
        self._address_focused_while_loading = True
        self.query_one("#address-line").add_class("active")
        address = self.query_one("#address", Input)
        # address.focus()と違ってすぐに移るので、続けて届いたキーも入力欄に送られる
        self.screen.set_focus(address)
        address.select_all()

    def action_focus_body(self) -> None:
        self._leave_command_mode()
        self._leave_form_edit()
        body = self.query_one(Body)
        if not body.can_focus:
            # ページを開く前は本文に移れないので、入力欄を出したまま、そこへ戻す
            self.query_one("#address-line").add_class("active")
            self.screen.set_focus(self.query_one("#address", Input))
            return
        self.query_one("#address-line").remove_class("active")
        self.screen.set_focus(body)

    def action_scroll_body(self, direction: str) -> None:
        body = self.query_one("#body", VerticalScroll)
        getattr(body, f"scroll_{direction}")(animate=False)

    # コマンドモード

    def on_nav_button_pressed(self, message: NavButton.Pressed) -> None:
        button_id = message.button.id
        if button_id.startswith("chip-"):
            self._press_command_chip(button_id.removeprefix("chip-"))
            return
        action = next(action for id, _, action in _NAV_BUTTONS if id == button_id)
        if action == "command_mode":
            self._enter_command_mode()
        elif action == "quit":
            self.exit()  # action_quitはasyncなので、直接は呼べない
        else:
            getattr(self, f"action_{action}")()

    def _press_command_chip(self, name: str) -> None:
        if name == "open":
            # 続けてURLを打てるよう、入力欄に残す
            command = self.query_one("#command", Input)
            command.value = "open "
            command.cursor_position = len(command.value)
            self.screen.set_focus(command)
        else:
            self.action_focus_body()  # 入力欄を隠してから実行する
            self._execute_command(name)

    def _enter_command_mode(self) -> None:
        self._pending_link_digit = None
        self.query_one("#command-line").add_class("active")
        self.query_one("#command-help").add_class("active")
        # action_focus_addressと同じく、続けて届いたキーもコマンド入力欄に送られる
        self.screen.set_focus(self.query_one("#command", Input))

    def _leave_command_mode(self) -> None:
        self.query_one("#command-line").remove_class("active")
        self.query_one("#command-help").remove_class("active")
        self.query_one("#command", Input).value = ""

    def on_descendant_blur(self, event: DescendantBlur) -> None:
        # Esc以外(Tab、クリックなど)で抜けたときも、入力欄を隠す
        if event.widget.id == "command":
            self._leave_command_mode()
        elif event.widget.id == "form-input":
            self._leave_form_edit()
        elif event.widget.id == "address" and self.query_one(Body).can_focus:
            # クリックなどで本文へ移ったときに、入力行が残り続けないようにする。
            # ページを開く前は、戻る先がなくならないよう出したままにする
            if self.screen._mouse_down_offset is not None:
                # マウスボタンを押している間に行を消すと、本文が1行上へずれ、
                # 離したときに押した位置と別の部品になってClickが発生しない。
                # クリックの処理が終わるまで待つ
                self._address_hide_pending = True
                self._address_hide_generation += 1
            else:
                self.query_one("#address-line").remove_class("active")

    def on_descendant_focus(self, event: DescendantFocus) -> None:
        # 保留中にアドレスへ戻ったら、古い保留を持ち越さない
        if event.widget.id == "address":
            self._address_hide_pending = False
            self._address_hide_generation += 1

    def _flush_address_hide_pending(self, generation: int | None = None) -> None:
        """保留していたアドレス行の非表示を実行する(冪等)。

        generation を渡した場合、予約時点から保留が変わっていれば何もしない。
        """
        if not self._address_hide_pending:
            return
        if generation is not None and generation != self._address_hide_generation:
            return
        if self.screen._mouse_down_offset is not None:
            # 押下中の保留は、その操作自身のClick/MouseUp予約が解消する
            return
        self._address_hide_pending = False
        if not self._address_has_focus() and self.query_one(Body).can_focus:
            self.query_one("#address-line").remove_class("active")

    def on_mouse_up(self, event: MouseUp) -> None:
        # Click の配送(Pilot ではMouseUpの後にレイアウトを見て宛先が決まる)より
        # 先に隠すと着地点がずれるため、Clickの処理が終わる頃まで待つ。
        # Clickが無いドラッグでも、この予約で最終的に隠れる
        # 予約時点の世代を渡し、その後に保留が変わったら古い予約は無効にする
        if self._address_hide_pending:
            generation = self._address_hide_generation
            self.set_timer(0.1, lambda: self._flush_address_hide_pending(generation))

    def on_click(self, event: Click) -> None:
        # MouseUpを経ないClick配送への保険(二重実行しても無害)
        self._flush_address_hide_pending()

    def _execute_command(self, text: str) -> None:
        """「:」のあとに入力されたコマンドを実行する。"""
        text = text.strip()
        if text.startswith((":", "：")):
            text = text[1:].strip()
        if not text:
            return
        number = link_number_from_input(text)
        if number is not None:
            self.action_open_link(number)
            return
        name, *rest = text.split(maxsplit=1)
        argument = rest[0].strip() if rest else ""
        if name in ("open", "o"):
            if argument:
                self._open_input(argument)
            else:
                self._show_status(t("command.need_url", name=name), error=True)
            return
        if name == "submit":
            self._command_submit(argument)
            return
        if name == "fill":
            self._command_fill(argument)
            return
        actions = {
            "q": self.exit,  # action_quitはasyncなので、直接は呼べない
            "quit": self.exit,
            "back": self.action_back,
            "forward": self.action_forward,
            "reload": self.action_reload,
            "toggle": self.action_toggle_view,
        }
        action = actions.get(name)
        if action is None:
            self._show_status(t("command.unknown", text=text), error=True)
        elif argument:
            self._show_status(t("command.no_args", name=name, text=text), error=True)
        else:
            action()

    # フォーム

    def action_form_field(self, number: int) -> None:
        """欄のクリック。欄の種類に応じて、送信、切り替え、編集を行う。"""
        location = self.view.form_location(number) if self.view else None
        if location is None:
            self._show_status(t("form.no_such_field"), error=True)
            return
        form_index, field_index = location
        form = self.view.forms[form_index]
        field = form.fields[field_index]
        kind = field.type
        if field.disabled:
            self._show_status(t("form.disabled_field", number=number), error=True)
        elif kind in ("submit", "image"):
            self._submit_form(form_index, field_index)
        elif kind == "checkbox":
            checked = self._field_override(form_index, field_index, field.checked)
            self._set_field(form_index, field_index, not checked)
            self._redraw_view()
        elif kind == "radio":
            self._set_field(form_index, field_index, True)
            if field.name:
                for index, other in enumerate(form.fields):
                    if index != field_index and other.type == "radio" and other.name == field.name:
                        self._set_field(form_index, index, False)
            self._redraw_view()
        elif kind == "select" and field.multiple:
            self._show_status(t("form.multiple_select"), error=True)
        elif kind == "select":
            self._cycle_select(number, form_index, field_index)
        elif kind in ("reset", "button"):
            self._show_status(t("form.button_unsupported", number=number), error=True)
        elif kind == "file":
            self._show_status(t("form.file_unsupported_status"), error=True)
        else:
            self._open_form_edit(number, form_index, field_index)

    def _field_override(self, form_index: int, field_index: int, default):
        key = self.view.form_field_key(form_index, field_index)
        return self._form_overrides.get(key, default)

    def _set_field(self, form_index: int, field_index: int, value: FieldValue) -> None:
        self._form_overrides[self.view.form_field_key(form_index, field_index)] = value

    def _form_values(self) -> dict[tuple[int, int], FieldValue]:
        """表示している範囲の、編集した値。"""
        values = {}
        if self.view is not None and self._form_overrides:
            for form_index, form in enumerate(self.view.forms):
                for field_index in range(len(form.fields)):
                    key = self.view.form_field_key(form_index, field_index)
                    if key in self._form_overrides:
                        values[(form_index, field_index)] = self._form_overrides[key]
        return values

    def _redraw_view(self) -> None:
        if self.view is not None:
            self.query_one(PageView).show(self.view, self._images, self._form_values())

    def _cycle_select(self, number: int, form_index: int, field_index: int) -> None:
        """selectの選択を、次の(disabledでない)optionに移す。上書きには位置を入れる。"""
        field = self.view.forms[form_index].fields[field_index]
        candidates = [i for i in range(len(field.options)) if i not in field.disabled_options]
        if not candidates:
            self._show_status(t("form.no_options", number=number), error=True)
            return
        current = self._field_override(form_index, field_index, None)
        if isinstance(current, tuple):
            current = current[0] if current else None
        if isinstance(current, bool):
            current = None
        if isinstance(current, int):
            position = current
        elif isinstance(current, str):
            position = next((i for i in candidates if field.options[i][0] == current), -1)
        else:
            position = field.selected_options[0] if field.selected_options else -1
        chosen = next((i for i in candidates if i > position), candidates[0])
        self._set_field(form_index, field_index, chosen)
        self._redraw_view()
        self._show_status(format_field_text(field, number, value=chosen))

    def _open_form_edit(self, number: int, form_index: int, field_index: int) -> None:
        field = self.view.forms[form_index].fields[field_index]
        value = self._field_override(form_index, field_index, field.value)
        self._editing = self.view.form_field_key(form_index, field_index)
        # 欄の名前はページ側の生の値なので、_show_statusと同じく無害化してから表示する
        label = remove_control_chars(field.name or field.type).replace("\n", " ")
        self.query_one("#form-label", Static).update(f"[F{number}]{label}")
        self.query_one("#form-line").add_class("active")
        form_input = self.query_one("#form-input", Input)
        # 値を入れる前に隠す設定にして、パスワードが一瞬でも見えないようにする
        form_input.password = field.type == "password"
        form_input.value = value
        # action_focus_addressと同じく、続けて届いたキーも編集行に送られる
        self.screen.set_focus(form_input)
        form_input.cursor_position = len(value)

    def _leave_form_edit(self) -> None:
        self._editing = None
        self.query_one("#form-line").remove_class("active")
        form_input = self.query_one("#form-input", Input)
        form_input.value = ""
        form_input.password = False

    def _commit_form_edit(self, value: str) -> None:
        key = self._editing
        self.action_focus_body()  # 編集行を隠してから反映する
        if key is not None:
            self._form_overrides[key] = value
            self._redraw_view()

    def _command_submit(self, argument: str) -> None:
        """:submit [N] — N番目(省略なら最初)のフォームを、submitを押さずに送信する。"""
        forms = self.view.forms if self.view else ()
        if not forms:
            self._show_status(t("form.none_to_submit"), error=True)
            return
        index = 0
        if argument:
            if not argument.isdecimal() or len(argument) > 9:
                self._show_status(t("form.need_number"), error=True)
                return
            index = int(argument) - 1
            if not 0 <= index < len(forms):
                self._show_status(t("form.no_such_form"), error=True)
                return
        self._submit_form(index, None)

    def _command_fill(self, argument: str) -> None:
        """:fill F番号 値 — 欄に値を入れる。"""
        number_text, *rest = argument.split(maxsplit=1) or [""]
        match = re.fullmatch(r"\[?[Ff]?(\d{1,9})\]?", number_text)
        if match is None:
            self._show_status(t("form.need_field_number"), error=True)
            return
        number = int(match.group(1))
        location = self.view.form_location(number) if self.view else None
        if location is None:
            self._show_status(t("form.no_such_field"), error=True)
            return
        form_index, field_index = location
        field = self.view.forms[form_index].fields[field_index]
        value = rest[0] if rest else ""
        if field.disabled:
            self._show_status(t("form.disabled_field", number=number), error=True)
            return
        if field.type == "select" and field.multiple:
            self._show_status(t("form.multiple_select"), error=True)
            return
        if field.type == "select":
            candidates = [i for i in range(len(field.options)) if i not in field.disabled_options]
            chosen = next((i for i in candidates if field.options[i][0] == value), None)
            if chosen is None:
                chosen = next((i for i in candidates if field.options[i][1] == value), None)
            if chosen is None:
                self._show_status(t("form.no_such_item", number=number, value=value), error=True)
                return
            self._set_field(form_index, field_index, chosen)
        elif field.type == "password":
            # コマンドの入力は隠されないので、パスワードは編集行で入れてもらう
            message = t("form.password_field", number=number)
            self._show_status(message, error=True)
            return
        elif field.type in _NO_FILL_TYPES:
            self._show_status(t("form.cannot_fill", number=number), error=True)
            return
        else:
            self._set_field(form_index, field_index, value)
        self._redraw_view()
        self._show_status(t("form.filled", number=number))

    def _submit_form(self, form_index: int, submitter: int | None) -> None:
        form = self.view.forms[form_index]
        if form.incomplete:
            message = t("form.incomplete")
            self._show_status(message, error=True)
            return
        overrides = {}
        for field_index in range(len(form.fields)):
            key = self.view.form_field_key(form_index, field_index)
            if key in self._form_overrides:
                overrides[field_index] = self._form_overrides[key]
        try:
            url, method, body = build_form_request(self.page.url, form, overrides, submitter)
        except InvalidURLError as error:
            self._show_status(str(error), error=True)
            return
        if method == "POST" and self._posting:
            self._show_status(t("form.already_sending"), error=True)
            return
        self._load(url, Navigation.VISIT, body=body, sending=True)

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

    def _load(
        self, url: str, navigation: Navigation, *, body: bytes | None = None, sending: bool = False
    ) -> None:
        """urlを開く。bodyがあればPOSTする。sendingは、フォームの送信であることを表す。"""
        # 番号が変わることで、先に始めた取得の結果は無視される
        self._request_id += 1
        if body is not None:
            self._posting = True
            self._post_request_id = self._request_id
        self._navigation = navigation
        self._pending_link_digit = None
        self._address_at_request = self.query_one("#address", Input).value
        self._address_focused_while_loading = False
        self._address_focused_at_load = self._address_has_focus()
        self._show_status(t("status.sending" if sending else "status.fetching", url=url))
        # Textualのスレッドワーカーは終了時に通信の完了を待つため、
        # すぐに終了できるデーモンスレッドを使う
        threading.Thread(
            target=self._fetch, args=(self._request_id, url, body), daemon=True
        ).start()

    def _address_has_focus(self) -> bool:
        return self.focused is not None and self.focused.id == "address"

    def _fetch(self, request_id: int, url: str, body: bytes | None = None) -> None:
        """別スレッドで動く。画面には触れず、結果をメッセージで送る。"""
        result: Page | str
        try:
            result = self._fetcher(url) if body is None else self._poster(url, body)
        except FetchError as error:
            result = str(error)
        except Exception as error:  # 想定外でも「取得中」のまま止まらないようにする
            result = t("status.process_failed", error=f"{type(error).__name__}: {error}")
        try:
            self.post_message(self.FetchFinished(request_id, result))
        except RuntimeError:
            pass  # アプリが先に終了した

    def on_mini_browser_fetch_finished(self, message: FetchFinished) -> None:
        if message.request_id == self._post_request_id:
            # POSTのスレッドが終わった。結果を画面に使わない場合も、次の送信を受け付ける
            self._posting = False
            self._post_request_id = None
        if message.request_id != self._request_id:
            return
        if isinstance(message.result, str):
            self._show_status(t("status.error", message=message.result), error=True)
            return

        page = message.result
        self._pending_link_digit = None  # 取得中に打った1桁目は、新しいページに持ち越さない
        if self._editing is not None:
            self.action_focus_body()  # 編集中の欄は、別のページのものになる
        self.history.commit(self._navigation, page.url)
        self.page = page
        self._form_overrides = {}
        self._images = {}
        self._requested_images = set()
        self._show_view(page.main or page)
        self._go_to_fragment(urldefrag(page.url).fragment)
        self.query_one(Body).can_focus = True
        address = self.query_one("#address", Input)
        # コマンドを入力中なら、内容もフォーカスもそのまま残す
        command_active = self.query_one("#command-line").has_class("active")
        # 取得中に入力を始めていたら、その内容とフォーカスを残す
        if address.value == self._address_at_request:
            address.value = page.url
            address.select_all()
            # 取得中にクリックやTabで入力欄に移った場合も、フォーカスを残す
            moved_to_address = not self._address_focused_at_load and self._address_has_focus()
            if not (command_active or self._address_focused_while_loading or moved_to_address):
                self.action_focus_body()
        self._show_summary()

    # 画像の取得

    def _load_images(self) -> None:
        """表示している範囲の、まだ取得していない画像を取得する。"""
        if not self._images_enabled or self._image_support is None or self.page is None or self.view is None:
            return
        urls: deque[str] = deque()
        for url in dict.fromkeys(url for block in self.view.blocks for url in block.images):
            if len(self._requested_images) >= MAX_IMAGES:
                break
            if url not in self._requested_images:
                self._requested_images.add(url)
                urls.append(url)
        for _ in range(min(len(urls), _IMAGE_THREADS)):
            threading.Thread(target=self._fetch_images, args=(self.page, urls, self._image_generation), daemon=True).start()

    def _fetch_images(self, page: Page, urls: deque[str], generation: int) -> None:
        """別スレッドで動く。別のページを開くか画像をOFFにしたら、残りは取得しない。"""
        while self.page is page and self._image_generation == generation and self._images_enabled:
            try:
                url = urls.popleft()
            except IndexError:
                return
            try:
                image = self._image_fetcher(url)
            except Exception:  # 表示できない画像は、代わりの文字だけにする
                continue
            try:
                self.post_message(self.ImageFetched(page, url, image))
            except RuntimeError:
                return  # アプリが先に終了した

    def on_mini_browser_image_fetched(self, message: ImageFetched) -> None:
        if message.page is not self.page or not self._images_enabled:
            return
        self._images[message.url] = message.image
        if not self._image_redraw_pending:
            self._image_redraw_pending = True
            self.set_timer(_IMAGE_REDRAW_SECONDS, self._show_images)

    def _show_images(self) -> None:
        """届いた画像を加える。上に画像が増えても、読んでいる位置を保つ。"""
        self._image_redraw_pending = False
        if self.view is None:
            return
        page_view = self.query_one(PageView)
        top = round(self.query_one("#body", VerticalScroll).scroll_y)
        block = page_view.block_at(top) if top > 0 else None
        offset = top - page_view.line_of(block) if block is not None else 0
        page_view.show(self.view, self._images, self._form_values())
        if block is not None and page_view.line_of(block) + offset != top:
            self.call_after_refresh(self._scroll_to_block, self.view, block, offset)

    # 表示

    def _show_view(self, view: Page) -> None:
        """表示する範囲を切り替え、先頭に移動する。"""
        self.view = view
        self.query_one(PageView).show(view, self._images, self._form_values())
        self._load_images()
        self._show_mode()
        self.query_one("#body", VerticalScroll).scroll_home(animate=False)

    def _show_mode(self) -> None:
        """下部バーのボタンの右に、表示している範囲と、画像がOFFであることを表示する。"""
        mode = t("mode.page") if self.view is self.page else t("mode.main")
        if not self._images_enabled:
            mode += t("mode.images_off")
        self.query_one("#mode", Static).update(mode)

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

    def _scroll_to_block(self, view: Page, index: int, offset: int = 0) -> None:
        if view is self.view:  # 待っている間に、表示が変わっていないとき
            line = self.query_one(PageView).line_of(index) + offset
            self.query_one("#body", VerticalScroll).scroll_to(y=line, animate=False)

    def _show_summary(self) -> None:
        title = self.view.title or t("page.untitled")
        self._show_status(t("page.summary", title=title, count=len(self.view.links)))
        self._show_header()

    def _show_header(self) -> None:
        """画面上部に、タイトルとURLを表示する。"""
        if self.page is None or self.view is None:
            text = t("header.empty")
        else:
            text = f"{self.view.title or t('page.untitled')} | {self.page.url}"
        # タイトルには、サーバーから届いた文字が含まれる
        self.query_one("#header", Static).update(remove_control_chars(text).replace("\n", " "))

    def _show_status(self, message: str, *, error: bool = False) -> None:
        status = self.query_one("#status", Static)
        # エラーの説明には、サーバーから届いた文字が含まれることがある
        status.update(remove_control_chars(message).replace("\n", " "))
        status.set_class(error, "error")


def main() -> None:
    language = detect_language()
    set_language(language)
    parser = argparse.ArgumentParser(prog="ktb", description=t("cli.description"))
    parser.add_argument("url", nargs="?", help=t("cli.url_help"))
    parser.add_argument("--install", action="store_true", help=t("cli.install_help"))
    parser.add_argument("--no-images", action="store_true", help=t("cli.no_images_help"))
    args = parser.parse_args()
    if args.install:
        if args.url is not None:
            parser.error(t("cli.install_with_url"))
        if args.no_images:
            parser.error(t("cli.install_with_no_images"))
        try:
            print(install_command())
        except InstallError as error:
            sys.exit(str(error))
        return
    MiniBrowser(
        args.url,
        image_support=detect_image_support(),
        images_enabled=not args.no_images,
        language=language,
    ).run()
