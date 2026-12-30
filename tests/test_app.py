import io
import os
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import truststore
from PIL import Image as PILImage
from rich.cells import cell_len
from textual.color import Color
from textual.events import Key, Paste
from textual.style import Style
from textual.widgets import Input, Static

from tui_browser import app as app_module
from tui_browser.browser_core import Navigation, parse_html
from tui_browser.app import (
    FetchError,
    ImagePlace,
    ImageSupport,
    MiniBrowser,
    PageView,
    decode_image,
    detect_image_support,
    fetch_image,
    fetch_page,
    fetch_page_post,
    layout_page,
    render_page,
    render_spans,
    wrap_line,
)

# --- 通信: 127.0.0.1に立てたサーバーだけに接続する ---------------------------


def image_bytes(size, mode="RGB", color="red", format="PNG", **options):
    buffer = io.BytesIO()
    PILImage.new(mode, size, color).save(buffer, format, **options)
    return buffer.getvalue()


def refresh_page(content):
    return f'<html><head><meta http-equiv="Refresh" content="{content}"></head><body>'.encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body=b"", content_type="text/html", status=200, **headers):
        self.send_response(status)
        if content_type:
            self.send_header("Content-Type", content_type)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        if "Content_Length" not in headers:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        match self.path:
            case "/sjis":
                self.reply("<p>日本語</p>".encode("cp932"), "text/html; charset=Shift_JIS")
            case "/text":
                self.reply(b"<b>x</b>", "text/plain")
            case "/no-type":
                self.reply(b"<p>x</p>", None)
            case "/png":
                self.reply(b"x", "image/png")
            case "/real.png":
                self.reply(image_bytes((64, 48)), "image/png")
            case "/gzip":
                self.reply(b"x", Content_Encoding="gzip")
            case "/redirect":
                self.reply(status=302, Location="/dir/final")
            case "/dir/final":
                self.reply(b'<a href="next">n</a>')
            case "/to-file":
                self.reply(status=302, Location="file:///etc/passwd")
            case "/to-ftp":
                self.reply(status=302, Location="ftp://127.0.0.1/x")
            case "/loop":
                self.reply(status=302, Location="/loop")
            case "/big":
                self.reply(b"x" * 2000)
            case "/short":
                self.reply(b"x", Content_Length="100")
            case "/cookie-set":
                self.reply(b"<p>set</p>", Set_Cookie="sid=abc; Path=/")
            case "/cookie-session-and-expired":
                self.reply(b"<p>set</p>", Set_Cookie="old=1; Expires=Thu, 01 Jan 2004 00:00:00 GMT; Path=/")
            case "/cookie-show":
                cookie = self.headers.get("Cookie", "")
                self.reply(b"<p>cookie=" + cookie.encode() + b"</p>")
            case "/cookie-redirect":
                self.reply(status=302, Location="/cookie-show", Set_Cookie="hop=1; Path=/")
            case "/refresh":
                self.reply(refresh_page("0; url=/dir/refreshed"))
            case "/dir/refreshed":
                self.reply(b"<p>refreshed</p>")
            case "/refresh-chain":
                self.reply(refresh_page("0;URL='/refresh-chain-2'"))
            case "/refresh-chain-2":
                self.reply(refresh_page("0;url=&quot;/dir/refreshed&quot;"))
            case "/refresh-self":
                self.reply(refresh_page("0;url=/refresh-self#top"))
            case "/refresh-a":
                self.reply(refresh_page("0;url=/refresh-b") + b"<p>page-a</p>")
            case "/refresh-b":
                self.reply(refresh_page("0;url=/refresh-a") + b"<p>page-b</p>")
            case "/refresh-slow":
                self.reply(refresh_page("5;url=/dir/refreshed") + b"<p>wait</p>")
            case "/refresh-js":
                self.reply(refresh_page("0;url=javascript:alert(1)") + b"<p>stay</p>")
            case "/refresh-file":
                self.reply(refresh_page("0;url=file:///etc/passwd") + b"<p>stay</p>")
            case "/slow":
                time.sleep(1)
            case "/drip":
                self.send_response(200)
                self.end_headers()
                try:
                    for _ in range(30):
                        self.wfile.write(b"x")
                        time.sleep(0.05)
                except OSError:
                    pass
            case _:
                self.reply(b"none", status=404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        match self.path:
            case "/echo":
                content_type = self.headers.get("Content-Type", "")
                self.reply(b"<p>" + content_type.encode() + b" " + body + b"</p>")
            case "/post-redirect":
                self.reply(status=303, Location="/dir/final")
            case "/refresh-post":
                self.reply(refresh_page("0; url=/dir/refreshed"))
            case "/login":
                self.reply(status=303, Location="/cookie-show", Set_Cookie="session=s1; Path=/")
            case _:
                self.reply(b"none", status=404)


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture(autouse=True)
def no_proxy(monkeypatch):
    monkeypatch.setenv("no_proxy", "*")


@pytest.fixture(autouse=True)
def cookie_file(monkeypatch, tmp_path):
    """テストごとに、一時ファイルを保存先にした空のjarを使う(利用者のクッキーに触れない)。"""
    path = tmp_path / "ktb" / "cookies.txt"
    monkeypatch.setenv("KTB_COOKIE_FILE", str(path))
    monkeypatch.setattr(app_module, "_shared_cookie_jar", None)
    return path


def cookie_text(page):
    return page.blocks[0].text


def test_fetch_decodes_and_parses(server):
    assert fetch_page(server + "/sjis").blocks[0].text == "日本語"
    assert fetch_page(server + "/text").blocks[0].text == "<b>x</b>"
    assert fetch_page(server + "/no-type").blocks[0].text == "x"


def test_fetch_uses_final_url_after_redirect(server):
    page = fetch_page(server + "/redirect")
    assert page.url == server + "/dir/final"
    assert page.links == (server + "/dir/next",)


def test_fetch_page_post(server):
    page = fetch_page_post(server + "/echo", b"q=%E7%8C%AB&n=1")
    assert page.blocks[0].text == "application/x-www-form-urlencoded q=%E7%8C%AB&n=1"
    # 303で移った先はGETで取得する
    assert fetch_page_post(server + "/post-redirect", b"x=1").url == server + "/dir/final"
    with pytest.raises(FetchError, match="404"):
        fetch_page_post(server + "/sjis", b"")


def test_fetch_follows_meta_refresh(server):
    page = fetch_page(server + "/refresh")
    assert page.url == server + "/dir/refreshed"
    assert page.blocks[0].text == "refreshed"


def test_fetch_follows_chained_meta_refresh(server):
    page = fetch_page(server + "/refresh-chain")
    assert page.url == server + "/dir/refreshed"
    assert page.blocks[0].text == "refreshed"


def test_meta_refresh_loop_does_not_hang(server):
    # 自分自身へのrefreshはたどらない
    assert fetch_page(server + "/refresh-self").url == server + "/refresh-self"
    # 循環は回数の上限で止まる。初回+5回=6回取得し、6回目(a,b,a,b,a,b の b)のページが返る
    page = fetch_page(server + "/refresh-a")
    assert page.url == server + "/refresh-b"
    assert page.blocks[0].text == "page-b"


def test_meta_refresh_after_post_is_followed_with_get(server):
    # 遷移先は do_GET だけが応答する。POSTのまま送れば404になる
    page = fetch_page_post(server + "/refresh-post", b"x=1")
    assert page.url == server + "/dir/refreshed"
    assert page.blocks[0].text == "refreshed"


def test_meta_refresh_with_delay_is_not_followed(server):
    page = fetch_page(server + "/refresh-slow")
    assert page.url == server + "/refresh-slow"
    assert page.blocks[0].text == "wait"


def test_meta_refresh_to_unsafe_scheme_is_not_followed(server):
    for path in ("/refresh-js", "/refresh-file"):
        page = fetch_page(server + path)
        assert page.url == server + path
        assert page.blocks[0].text == "stay"


def test_cookie_is_sent_on_next_request(server):
    assert cookie_text(fetch_page(server + "/cookie-show")) == "cookie="
    fetch_page(server + "/cookie-set")
    assert cookie_text(fetch_page(server + "/cookie-show")) == "cookie=sid=abc"


def test_cookie_is_set_during_redirect(server):
    # リダイレクトの途中で受け取ったクッキーも、リダイレクト先に送られる
    assert cookie_text(fetch_page(server + "/cookie-redirect")) == "cookie=hop=1"


def test_cookie_is_not_sent_to_other_host(server):
    fetch_page(server + "/cookie-set")
    other = server.replace("127.0.0.1", "localhost")
    assert cookie_text(fetch_page(other + "/cookie-show")) == "cookie="
    assert cookie_text(fetch_page(server + "/cookie-show")) == "cookie=sid=abc"


def test_expired_cookie_is_not_sent(server, cookie_file):
    fetch_page(server + "/cookie-session-and-expired")
    assert cookie_text(fetch_page(server + "/cookie-show")) == "cookie="
    # ファイルにある期限切れのクッキーも、読み込んで送ることはない
    host = "127.0.0.1"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        f"{host}\tFALSE\t/\tFALSE\t1072915200\told\t1\n"
        f"{host}\tFALSE\t/\tFALSE\t4102444800\tnew\t2\n"
    )
    app_module._shared_cookie_jar = None
    assert cookie_text(fetch_page(server + "/cookie-show")) == "cookie=new=2"


def test_cookie_keeps_session_after_post(server):
    page = fetch_page_post(server + "/login", b"user=a")
    assert page.url == server + "/cookie-show"
    assert cookie_text(page) == "cookie=session=s1"  # リダイレクト先にも送られる
    assert cookie_text(fetch_page(server + "/cookie-show")) == "cookie=session=s1"


def test_cookie_is_saved_and_loaded(server, cookie_file):
    fetch_page(server + "/cookie-set")  # expiresのないセッションクッキー
    text = cookie_file.read_text()
    assert "sid\tabc" in text
    # 新しいjarで読み戻しても送られる(ignore_discard)
    app_module._shared_cookie_jar = None
    assert cookie_text(fetch_page(server + "/cookie-show")) == "cookie=sid=abc"


def test_cookie_file_failures_do_not_stop_browsing(server, cookie_file, tmp_path, monkeypatch):
    # 壊れたファイルは無視して空から始める
    cookie_file.parent.mkdir(parents=True)
    cookie_file.write_text("garbage\nnot a cookie file")
    assert cookie_text(fetch_page(server + "/cookie-show")) == "cookie="
    # 保存先のフォルダが作れなくても、メモリ上では続けられる
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    monkeypatch.setenv("KTB_COOKIE_FILE", str(blocker / "sub" / "cookies.txt"))
    app_module._shared_cookie_jar = None
    fetch_page(server + "/cookie-set")
    assert cookie_text(fetch_page(server + "/cookie-show")) == "cookie=sid=abc"


def _cookie_roundtrip(jar):
    path = os.path.join(os.path.dirname(jar.filename), "rt.txt")
    jar.save(filename=path, ignore_discard=True)
    loaded = app_module._new_cookie_jar(path)
    loaded.load(ignore_discard=True)
    return loaded


def _set_cookies(jar, url, *set_cookie):
    from email.message import Message

    class Resp:
        def info(self):
            msg = Message()
            for value in set_cookie:
                msg["Set-Cookie"] = value
            return msg

    jar.extract_cookies(Resp(), urllib.request.Request(url))


def _sent_cookie(jar, url):
    req = urllib.request.Request(url)
    jar.add_cookie_header(req)
    return req.get_header("Cookie")


def test_host_only_cookie_is_not_sent_to_subdomain(tmp_path):
    jar = app_module._new_cookie_jar(str(tmp_path / "c.txt"))
    _set_cookies(jar, "http://example.test/", "a=1; Path=/")
    assert _sent_cookie(jar, "http://example.test/") == "a=1"
    assert _sent_cookie(jar, "http://sub.example.test/") is None
    loaded = _cookie_roundtrip(jar)
    assert _sent_cookie(loaded, "http://example.test/") == "a=1"
    assert _sent_cookie(loaded, "http://sub.example.test/") is None


def test_explicit_domain_cookie_is_sent_to_subdomain(tmp_path):
    jar = app_module._new_cookie_jar(str(tmp_path / "c.txt"))
    _set_cookies(jar, "http://example.test/", "a=1; Domain=example.test; Path=/")
    assert _sent_cookie(jar, "http://sub.example.test/") == "a=1"
    assert _sent_cookie(_cookie_roundtrip(jar), "http://sub.example.test/") == "a=1"


def test_cookie_is_not_sent_outside_path(tmp_path):
    jar = app_module._new_cookie_jar(str(tmp_path / "c.txt"))
    _set_cookies(jar, "http://example.test/app/x", "a=1; Path=/app")
    assert _sent_cookie(jar, "http://example.test/app/y") == "a=1"
    assert _sent_cookie(jar, "http://example.test/other") is None


def test_secure_cookie_is_sent_only_over_https(tmp_path):
    jar = app_module._new_cookie_jar(str(tmp_path / "c.txt"))
    _set_cookies(jar, "https://example.test/", "a=1; Path=/; Secure")
    assert _sent_cookie(jar, "http://example.test/") is None
    assert _sent_cookie(jar, "https://example.test/") == "a=1"


def test_save_replaces_file_with_0600(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_text("old")
    path.chmod(0o644)
    jar = app_module._new_cookie_jar(str(path))
    _set_cookies(jar, "http://example.test/", "a=1; Path=/")
    app_module._save_cookies(jar)
    assert path.stat().st_mode & 0o777 == 0o600
    assert "a\t1" in path.read_text()
    # 一時ファイルが残らない(ロック用のファイルだけは残る)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cookies.txt", "cookies.txt.lock"]


def test_public_suffix_domain_cookie_is_rejected(tmp_path):
    path = tmp_path / "c.txt"
    jar = app_module._new_cookie_jar(str(path))
    _set_cookies(jar, "http://a.co.uk/", "a=1; Domain=co.uk; Path=/")
    assert _sent_cookie(jar, "http://a.co.uk/") is None
    assert _sent_cookie(jar, "http://b.co.uk/") is None
    app_module._save_cookies(jar)
    assert "a\t1" not in path.read_text()


def test_single_label_domain_cookie_is_rejected(tmp_path):
    jar = app_module._new_cookie_jar(str(tmp_path / "c.txt"))
    _set_cookies(jar, "http://example.com/", "a=1; Domain=com; Path=/")
    assert _sent_cookie(jar, "http://example.com/") is None
    assert _sent_cookie(jar, "http://other.com/") is None


def test_single_label_host_cookie_is_not_sent_to_local_host(tmp_path):
    jar = app_module._new_cookie_jar(str(tmp_path / "c.txt"))
    _set_cookies(jar, "http://foo/", "a=1; Path=/")
    assert _sent_cookie(jar, "http://foo/") == "a=1"
    assert _sent_cookie(jar, "http://foo.local/") is None
    loaded = _cookie_roundtrip(jar)
    assert _sent_cookie(loaded, "http://foo/") == "a=1"
    assert _sent_cookie(loaded, "http://foo.local/") is None


def test_save_merges_cookies_saved_by_another_jar(tmp_path):
    path = str(tmp_path / "c.txt")
    jar_a = app_module._new_cookie_jar(path)  # Bが保存する前に読み込んだ状態
    jar_b = app_module._new_cookie_jar(path)
    _set_cookies(jar_b, "http://b.example.test/", "b=2; Path=/")
    app_module._save_cookies(jar_b)
    _set_cookies(jar_a, "http://a.example.test/", "a=1; Path=/")
    app_module._save_cookies(jar_a)
    loaded = app_module._new_cookie_jar(path)
    loaded.load(ignore_discard=True)
    assert _sent_cookie(loaded, "http://a.example.test/") == "a=1"
    assert _sent_cookie(loaded, "http://b.example.test/") == "b=2"


def test_host_only_cookie_from_local_host_is_not_sent_to_short_host(tmp_path):
    jar = app_module._new_cookie_jar(str(tmp_path / "c.txt"))
    _set_cookies(jar, "http://foo.local/", "a=1; Path=/")
    assert _sent_cookie(jar, "http://foo.local/") == "a=1"
    assert _sent_cookie(jar, "http://foo/") is None


def _load_jar(path):
    jar = app_module._new_cookie_jar(path)
    jar.load(ignore_discard=True)
    return jar


def test_save_does_not_overwrite_key_changed_by_another_jar(tmp_path):
    path = str(tmp_path / "c.txt")
    seed = app_module._new_cookie_jar(path)
    _set_cookies(seed, "http://example.test/", "sid=old; Path=/")
    app_module._save_cookies(seed)
    jar_a = _load_jar(path)
    jar_b = _load_jar(path)
    _set_cookies(jar_b, "http://example.test/", "sid=new; Path=/")
    app_module._save_cookies(jar_b)
    _set_cookies(jar_a, "http://other.test/", "x=1; Path=/")
    app_module._save_cookies(jar_a)
    loaded = _load_jar(path)
    assert _sent_cookie(loaded, "http://example.test/") == "sid=new"
    assert _sent_cookie(loaded, "http://other.test/") == "x=1"


def test_save_applies_own_deletion_and_keeps_other_additions(tmp_path):
    path = str(tmp_path / "c.txt")
    seed = app_module._new_cookie_jar(path)
    _set_cookies(seed, "http://example.test/", "mine=1; Path=/")
    app_module._save_cookies(seed)
    jar_a = _load_jar(path)
    jar_b = _load_jar(path)
    _set_cookies(jar_b, "http://b.example.test/", "b=2; Path=/")
    app_module._save_cookies(jar_b)
    jar_a.clear("example.test", "/", "mine")
    app_module._save_cookies(jar_a)
    loaded = _load_jar(path)
    assert _sent_cookie(loaded, "http://example.test/") is None
    assert _sent_cookie(loaded, "http://b.example.test/") == "b=2"


def test_save_does_not_revive_cookie_deleted_by_another_jar(tmp_path):
    path = str(tmp_path / "c.txt")
    seed = app_module._new_cookie_jar(path)
    _set_cookies(seed, "http://example.test/", "sid=1; Path=/; Max-Age=100")
    app_module._save_cookies(seed)
    jar_a = _load_jar(path)
    jar_b = _load_jar(path)
    jar_b.clear("example.test", "/", "sid")
    app_module._save_cookies(jar_b)
    _set_cookies(jar_a, "http://example.test/", "sid=1; Path=/; Max-Age=100000")
    app_module._save_cookies(jar_a)
    assert _sent_cookie(_load_jar(path), "http://example.test/") is None


def test_save_applies_expiry_only_change(tmp_path):
    path = str(tmp_path / "c.txt")
    jar = app_module._new_cookie_jar(path)
    _set_cookies(jar, "http://example.test/", "sid=1; Path=/; Max-Age=100")
    app_module._save_cookies(jar)
    before = next(iter(_load_jar(path))).expires
    _set_cookies(jar, "http://example.test/", "sid=1; Path=/; Max-Age=100000")
    app_module._save_cookies(jar)
    after = next(iter(_load_jar(path))).expires
    assert after > before


def test_save_does_not_delete_cookie_extended_by_another_jar(tmp_path):
    path = str(tmp_path / "c.txt")
    seed = app_module._new_cookie_jar(path)
    _set_cookies(seed, "http://example.test/", "sid=1; Path=/; Max-Age=100")
    app_module._save_cookies(seed)
    jar_a = _load_jar(path)
    jar_b = _load_jar(path)
    _set_cookies(jar_b, "http://example.test/", "sid=1; Path=/; Max-Age=100000")
    app_module._save_cookies(jar_b)
    extended = next(iter(_load_jar(path))).expires
    jar_a.clear("example.test", "/", "sid")  # ローカルで期限切れになって消えた
    _set_cookies(jar_a, "http://other.test/", "x=1; Path=/")
    app_module._save_cookies(jar_a)
    loaded = _load_jar(path)
    sid = [c for c in loaded if c.name == "sid"]
    assert len(sid) == 1 and sid[0].expires == extended
    assert _sent_cookie(loaded, "http://other.test/") == "x=1"


def test_cookie_jar_works_when_home_is_unresolvable(server, monkeypatch):
    monkeypatch.delenv("KTB_COOKIE_FILE")

    def broken_home():
        raise RuntimeError("no home")

    monkeypatch.setattr(app_module.Path, "home", staticmethod(broken_home))
    monkeypatch.setattr(app_module, "_shared_cookie_jar", None)
    fetch_page(server + "/cookie-set")
    assert cookie_text(fetch_page(server + "/cookie-show")) == "cookie=sid=abc"


def test_fetch_keeps_fragment(server):
    assert fetch_page(server + "/text#a").url == server + "/text#a"
    assert fetch_page(server + "/redirect#a").url == server + "/dir/final#a"


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("/missing", "HTTP 404"),
        ("/png", "image/png"),
        ("/gzip", "gzip"),
        ("/to-file", "file:.*not allowed"),  # urllib自身が先に拒否する
        ("/to-ftp", "httpとhttpsだけ"),
        ("/loop", "HTTP 302"),
        ("/big", "大きすぎ"),
        ("/short", "途中で切れ"),
        ("/slow", "時間内"),
        ("/drip", "時間内"),
    ],
)
def test_fetch_errors(server, path, message):
    with pytest.raises(FetchError, match=message):
        fetch_page(server + path, timeout=0.3, max_bytes=1000)


def test_fetch_connection_refused():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_port
    httpd.server_close()
    with pytest.raises(FetchError, match="接続できません"):
        fetch_page(f"http://127.0.0.1:{port}/")


def test_fetch_certificate_error(monkeypatch):
    def fail(*args, **kwargs):
        error = ssl.SSLCertVerificationError(1, "x")
        error.verify_message = "no issuer"
        raise urllib.error.URLError(error)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fail)
    with pytest.raises(FetchError, match="証明書を確認できません: no issuer"):
        fetch_page("https://site.example/")


def test_https_verifies_with_os_trust_store(monkeypatch):
    contexts = []

    def https_open(self, request):
        contexts.append(self._context)
        raise urllib.error.URLError("stop")

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", https_open)
    with pytest.raises(FetchError, match="stop"):
        fetch_page("https://site.example/")
    [context] = contexts
    assert isinstance(context, truststore.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname


def test_fetch_rejects_other_schemes():
    with pytest.raises(FetchError):
        fetch_page("file:///etc/passwd")


# --- 描画 --------------------------------------------------------------------


def wrapped(text, width):
    return [text[start:end] for start, end in wrap_line(text, width)]


def test_wrap_line():
    assert wrapped("", 10) == [""]
    assert wrapped("hello big world", 9) == ["hello big", "world"]
    assert wrapped("abcdefgh", 3) == ["abc", "def", "gh"]
    assert wrapped("あいうえお", 4) == ["あい", "うえ", "お"]
    assert wrapped("あいう。え", 6) == ["あい", "う。え"]  # 行頭に句点を置かない
    # 空白の後の日本語リンクも、同じ行から続ける
    assert wrapped("詳細は [01]日本語の説明", 14) == ["詳細は [01]日", "本語の説明"]


def test_wrap_line_always_fits_and_keeps_text():
    text = "日本語とEnglishが(混ざった) 文章です。[12]リンク、👨‍👩‍👧「かっこ」とlooooooooooong word"
    for width in range(2, 40):
        lines = wrapped(text, width)
        assert all(cell_len(line) <= width for line in lines)
        assert "".join(lines).replace(" ", "") == text.replace(" ", "")


def test_render_does_not_interpret_markup():
    page = parse_html("<h1>[red]x[/red]</h1><ul><li>a<li>b</ul>", "https://a.example/")
    lines = render_page(page, 40).plain.split("\n")
    assert [line.rstrip() for line in lines] == ["# [red]x[/red]", "", "・a", "・b"]


def rendered(html, width):
    return render_page(parse_html(html, "https://a.example/"), width).plain.split("\n")


def test_headings_differ_without_color():
    html = "".join(f"<h{n}>見</h{n}>" for n in range(1, 7))
    page = parse_html(html, "https://a.example/")
    content = render_page(page, 40)
    lines = content.plain.split("\n")[::2]
    assert [line.rstrip() for line in lines] == ["#" * n + " 見" for n in range(1, 7)]
    assert all(cell_len(line) == 40 for line in lines)  # 背景色の帯は、行の端まで続く


async def test_heading_backgrounds(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)  # 設定されていると、Textualが色を灰色にする
    colors = {"# 一": "#ff9800", "## 二": "#2e7d32", "### 三": "#1565c0"}
    html = "<h1>一 <a href=/x>リンク</a></h1><h2>二</h2><h3><a href=/x>三</a></h3>"
    app = MiniBrowser(fetcher=lambda url: parse_html(html, url))
    async with app.run_test(size=(40, 20)) as pilot:
        await visit(pilot, A)
        strips = app.screen._compositor.render_strips()
        for text, color in colors.items():
            level, name = text.split()
            [strip] = [s for s in strips if s.text.strip().startswith(level + " ")]
            segment = next(s for s in strip if name in s.text)
            assert segment.style.bgcolor.triplet.hex == color
            # 見出しの中のリンクも、見出しと同じ文字色にする(番号バッジ[NN]は白文字なので除く)
            texts = {
                s.style.color.triplet.hex
                for s in strip
                if s.text.strip(" #") and s.style.bold and not re.fullmatch(r"\[\d+\]", s.text.strip())
            }
            assert texts == {"#000000" if level == "#" else "#ffffff"}
            # 文字の後ろの余白にも、同じ背景色が付く
            assert sum(s.cell_length for s in strip if s.style.bgcolor.triplet.hex == color) > 30


def link_styles(html):
    """描画した装飾ごとの(文字, 文字色, 下線)を返す。"""
    page = parse_html(html, "https://a.example/")
    content = render_spans(page.blocks[0].spans)
    return [
        (content.plain[s.start : s.end], s.style.foreground, s.style.underline)
        for s in content.spans
    ]


def test_valid_link_is_blue_and_underlined():
    [_, (text, color, underline)] = link_styles("<p><a href=/x>リンク</a></p>")
    assert text == "リンク"
    assert color.rgb == (0, 0, 255)
    assert color.ansi == 12  # 端末パレットの明るい青
    assert underline is True
    assert rendered("<a href=/x>リンク</a>", 20) == ["[01]リンク"]


def test_link_number_is_yellow_badge():
    page = parse_html("<p><a href=/x>リンク</a></p>", "https://a.example/")
    content = render_spans(page.blocks[0].spans)
    badge, body = content.spans
    assert content.plain[badge.start : badge.end] == "[01]"
    assert badge.style.background.hex == "#FFFF00"
    assert badge.style.foreground.hex == "#FFFFFF"
    assert badge.style.bold is True
    assert not badge.style.underline
    assert badge.style.meta["@click"] == "app.open_link(1)"
    assert content.plain[body.start : body.end] == "リンク"
    assert body.style.background is None
    assert body.style.foreground.ansi == 12
    assert body.style.underline is True
    assert body.style.meta["@click"] == "app.open_link(1)"


def test_badge_only_on_real_link_number():
    # 本文中の「[01]」や、リンク番号と違う接頭辞にはバッジを付けない
    page = parse_html("<p>[01]本文 <a href=/x>[02]だよ</a></p>", "https://a.example/")
    content = render_spans(page.blocks[0].spans)
    assert [s for s in content.spans if s.style.background is not None] == [
        s for s in content.spans if content.plain[s.start : s.end] == "[01]" and s.style.bold
    ]  # 番号「[01]」のバッジ1つだけ
    assert all(content.plain[s.start : s.end] != "[02]" for s in content.spans)


def test_link_number_badge_in_heading_and_image():
    page = parse_html("<h1><a href=/x>見出し</a></h1>", "https://a.example/")
    heading = Style(foreground=Color.parse("#000000"), background=Color.parse("#ff9800"))
    badge, body = render_spans(page.blocks[0].spans, heading).spans
    assert badge.style.background.hex == "#FFFF00"
    assert body.style.background.hex == "#FF9800"
    page = parse_html("<p><a href=/x><img src=a.png alt=猫></a></p>", "https://a.example/")
    content = render_spans(page.blocks[0].spans)
    badge = content.spans[0]
    assert content.plain[badge.start : badge.end] == "[01]"
    assert badge.style.background.hex == "#FFFF00"


def test_badge_only_on_first_block_of_link():
    # リンクが複数のブロックにまたがり、後ろの本文が偶然「[01]」で始まる場合
    page = parse_html('<a href="/x"><h2>題</h2><p>[01]文</p></a>', "https://a.example/")
    first = page.blocks[1].spans[0]
    assert (first.text, first.link) == ("[01]文", 1)
    content, _, _ = layout_page(page, 40)
    badges = [
        (s.start, content.plain[s.start : s.end])
        for s in content.spans
        if s.style.background is not None and s.style.background.hex == "#FFFF00"
    ]
    assert badges == [(content.plain.index("[01]"), "[01]")]  # 見出しの番号だけ
    assert "[01]文" in content.plain.split("\n")


def test_link_keeps_bold_style():
    page = parse_html("<p><a href=/x>リンク</a></p>", "https://a.example/")
    content = render_spans(page.blocks[0].spans, Style(bold=True))
    [span] = [s for s in content.spans if s.style.underline]
    assert span.style.bold is True
    assert span.style.foreground.ansi == 12
    assert span.style.meta["@click"] == "app.open_link(1)"


def test_invalid_links_are_plain():
    html = '<p><a href="mailto:a@example.com">m</a> <a href="javascript:void(0)">j</a> <a>n</a></p>'
    assert link_styles(html) == []  # 色も下線も付かない
    assert rendered(html, 20) == ["m j n"]  # 番号も付かない


def test_link_in_heading_keeps_heading_color():
    page = parse_html("<h1><a href=/x>見出し</a></h1>", "https://a.example/")
    heading = Style(foreground=Color.parse("#000000"), background=Color.parse("#ff9800"))
    content = render_spans(page.blocks[0].spans, heading)
    [span] = [s for s in content.spans if s.style.underline]
    assert span.style.foreground == heading.foreground


def test_render_lists():
    html = "<ul><li>あいうえおか<ol><li>b<li>c</ol><li>d</ul>"
    assert rendered(html, 10) == ["・あいうえ", "  おか", "  1. b", "  2. c", "・d"]


def test_render_quote_and_pre():
    assert rendered("<blockquote><p>あいうえ<p>b</blockquote>c", 8) == [
        "│ あいう", "│ え", "│", "│ b", "", "c",
    ]  # fmt: skip
    assert rendered("<pre>a   b\n\n  c</pre>", 4) == ["a   ", "b", "", "  c"]


TABLE = (
    "<table><tr><th>名前<th>値<tr><td rowspan=2>りんご<td><a href=/x>a</a>"
    "<tr><td>bb<tr><td colspan=2>合計</table>"
)


def test_render_table_aligned_at_exact_width():
    # 列の幅は「りんご」の6桁と「[01]a」の5桁、区切りの3桁
    assert rendered(TABLE, 14) == [
        "名前   │ 値   ",
        "───────┼──────",
        "りんご │ [01]a",
        "       │ bb   ",
        "合計          ",
    ]


def test_render_table_as_records_when_too_wide():
    assert rendered(TABLE, 12) == [
        "名前: りんご", "値: [01]a", "", "名前: りんご", "値: bb", "", "合計",
    ]  # fmt: skip


def test_wide_table_without_heading_becomes_prose():
    html = (
        "<table><tr><td rowspan=2>1.<td><a href=/x>あああああ</a><td>いいい"
        "<tr><td colspan=2>うううううう</table>"
    )
    assert rendered(html, 13) == ["1. [01]あああ", "ああ いいい", "", "うううううう"]
    # 幅に収まるときは、見出しがなくても列をそろえる
    assert rendered("<table><tr><td>あ<td>い<tr><td>う<td>え</table>", 12) == ["あ │ い", "う │ え"]


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        (
            "<table><caption>表題</caption><tr><td>あああああ<td>いいい</table>",
            ["表題", "", "列1: あああ", "  ああ", "列2: いいい"],
        ),
        (
            "<table><caption> </caption><tr><td>あああああ<td>いいい</table>",
            ["あああああ", "いいい"],
        ),
        (
            "<table><thead><tr><td>甲<td>乙<tbody><tr><td>ああああ<td>いいい</table>",
            ["甲: あああ", "  あ", "乙: いいい"],
        ),
    ],
)
def test_wide_table_heading_decides_format(html, expected):
    assert rendered(html, 11) == expected


def test_records_use_row_header_as_name():
    html = "<table><tr><th colspan=2>情報<tr><th>開発者<td><a href=/x>財団</a><tr><th>年<td>1991</table>"
    assert rendered(html, 14) == ["情報", "", "開発者: [01]財", "  団", "", "年: 1991"]


def test_records_title_row_before_column_names():
    html = "<table><tr><th colspan=2>一覧<tr><th>名前<th>値<tr><td>りんご<td>赤い</table>"
    assert rendered(html, 12) == ["一覧", "", "名前: りんご", "値: 赤い"]


@pytest.mark.parametrize("width", [40, 2000])
def test_table_with_too_many_rowspans_has_no_wrong_names(width):
    # 複製の上限を超えると列の位置が分からなくなるので、別の列の見出しを付けない
    html = (
        "<table><tr>" + "<th>固定列" * 100 + "<th>商品<th>価格"
        "<tr>" + "<td rowspan=0>固定" * 100 + "<td>みかん<td>50円"
        + "<tr><td>りんご<td>100円" * 501 + "</table>"
    )
    lines = rendered(html, width)
    assert lines[-1] == "りんご 100円"
    assert not any(": " in line or "│" in line for line in lines)


def test_every_line_fits_in_width():
    html = (
        "<h3>見出しがとても長い場合</h3><ul><li>項目<ul><li>入れ子の長い項目</ul></ul>"
        "<blockquote>引用の長い文章です</blockquote><pre>pre  の中の長い行です</pre>"
        "<table><tr><th>名前<th>説明<tr><td>とても長いセル<td>これも長い説明</table>"
    )
    for width in range(14, 60):
        assert all(cell_len(line) <= width for line in rendered(html, width))


def test_wrap_keeps_link_ranges():
    html = '<p>ab <a href="x">cdefgh ij</a> kl<br><a href="y">mn</a></p>'
    content = render_page(parse_html(html, "https://a.example/"), 7)
    links = [(content.plain[s.start : s.end], s.style.meta["@click"]) for s in content.spans]
    assert content.plain.split("\n") == ["ab", "[01]cde", "fgh ij", "kl", "[02]mn"]
    assert links == [
        ("[01]", "app.open_link(1)"),
        ("cde", "app.open_link(1)"),
        ("fgh ij", "app.open_link(1)"),
        ("[02]", "app.open_link(2)"),
        ("mn", "app.open_link(2)"),
    ]


@pytest.mark.parametrize("html", ["<pre>" + '<a href="x">a</a> b\n' * 20_000, '<a href="x">a</a><br>' * 20_000])
def test_many_links_in_one_block_do_not_freeze(html):
    page = parse_html(html, "https://a.example/")
    start = time.perf_counter()
    layout_page(page, 80)
    assert time.perf_counter() - start < 5  # 行ごとに全リンクを調べると、数十秒かかる


def test_block_start_lines():
    page = parse_html("<h1>あいうえお</h1><p>b</p><ul><li>c<li>d</ul>", "https://a.example/")
    content, starts, _ = layout_page(page, 8)
    lines = content.plain.split("\n")
    assert [lines[n].rstrip() for n in starts] == ["# あいう", "b", "・c", "・d"]


# --- 画面: 通信の代わりに、辞書から返す --------------------------------------

A, B, C = (f"https://site.example/{name}" for name in "abc")
SITE = {
    A: '<title>A</title><h1>見出し</h1><p>前 <a href="b">Bへ</a> <a href="#x">中</a> <a href="gone">無</a></p>',
    B: '<title>B</title><p>Bの本文 <a href="c">Cへ</a></p>',
    C: "<title>C</title>" + "<p>行</p>" * 100,
}


class FakeWeb:
    def __init__(self):
        self.requests = []
        self.gates = {}  # URL -> 応答を許すまで待つEvent

    def __call__(self, url):
        self.requests.append(url)
        if url in self.gates:
            self.gates[url].wait(5)
        if url not in SITE:
            raise FetchError("HTTP 404 Not\x1b[31m Found")
        return parse_html(SITE[url], url)


@pytest.fixture
def web():
    fake = FakeWeb()
    yield fake
    for gate in fake.gates.values():
        gate.set()


@pytest.fixture
def app(web):
    return MiniBrowser(fetcher=web)


def status(app):
    return str(app.query_one("#status", Static).content)


async def wait_until(pilot, condition):
    for _ in range(200):
        await pilot.pause(0.01)
        if condition():
            await pilot.pause()
            return
    raise AssertionError("時間内に条件を満たしませんでした: " + status(pilot.app))


async def enter(pilot, text):
    await pilot.press("ctrl+l")
    pilot.app.query_one("#address", Input).value = text
    await pilot.press("enter")


async def visit(pilot, url):
    await enter(pilot, url)
    await wait_until(pilot, lambda: pilot.app.page and pilot.app.page.url == url)


def screen_lines(app):
    return ["".join(s.text for s in strip) for strip in app.screen._compositor.render_strips()]


async def test_open_url_and_styles(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, A)
        assert app.history.urls == (A,)
        assert status(app) == "A — リンク3件"
        assert any("前 [01]Bへ [02]中 [03]無" in line for line in screen_lines(app))
        segments = [s for strip in app.screen._compositor.render_strips() for s in strip]
        assert next(s for s in segments if "見出し" in s.text).style.bold
        assert next(s for s in segments if "Bへ" in s.text).style.underline


async def test_type_number_right_after_load(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await pilot.press("0", "1")  # 本文にフォーカスがあっても、番号を打てる
        await wait_until(pilot, lambda: app.page.url == B)
        assert app.history.urls == (A, B)


async def test_click_link(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, A)
        # 「前 [01]Bへ」は見出しと空行の次の行。前(2桁)と空白の後から
        await pilot.click(PageView, offset=(4, 2))
        await wait_until(pilot, lambda: app.page.url == B)
        assert app.focused.id == "body"


async def test_click_link_while_address_focused(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, A)
        await pilot.press("ctrl+l")
        assert app.focused.id == "address"
        # クリックで本文へフォーカスが移っても、リンクとして処理される
        await pilot.click(PageView, offset=(4, 2))
        await wait_until(pilot, lambda: app.page.url == B)
        assert app.focused.id == "body"
        assert not app.query_one("#address-line").display


async def test_click_body_while_address_focused_hides_address_line(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, A)
        await pilot.press("ctrl+l")
        assert app.focused.id == "address"
        assert app.query_one("#address-line").display
        # リンクでない位置(行0は見出し)をクリックしても、Click 処理後にアドレス行が隠れる
        await pilot.click(PageView, offset=(0, 0))
        await pilot.pause()
        assert app.page.url == A  # 遷移していない
        assert app.focused.id == "body"
        assert not app.query_one("#address-line").display


async def test_drag_without_click_hides_address_line(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, A)
        await pilot.press("ctrl+l")
        assert app.focused.id == "address"
        assert app.query_one("#address-line").display
        await pilot.mouse_down(PageView, offset=(4, 2))
        # 別のウィジェットで離すのでClickは発生しない
        await pilot.mouse_up("#bar")
        # 解消はタイマー待ち
        await wait_until(pilot, lambda: not app.query_one("#address-line").display)
        assert app.page.url == A  # 遷移していない
        assert app.focused.id == "body"


async def test_refocus_address_while_click_pending_keeps_address_line(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, A)
        await pilot.press("ctrl+l")
        await pilot.mouse_down(PageView, offset=(4, 2))
        await pilot.press("ctrl+l")
        assert app.focused.id == "address"
        await pilot.mouse_up("#bar")
        await pilot.pause(0.3)  # タイマーが発火したあとも行が残ること
        assert app.query_one("#address-line").display
        assert app.focused.id == "address"


async def test_stale_timer_does_not_hide_address_line_during_next_press(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, A)
        await pilot.press("ctrl+l")
        await pilot.mouse_down(PageView, offset=(4, 2))
        await pilot.mouse_up("#bar")  # ドラッグ終了でタイマーが予約される
        await pilot.press("ctrl+l")  # 保留を取り消す
        await pilot.mouse_down(PageView, offset=(4, 2))  # 押したままにする
        await pilot.pause(0.3)  # 古いタイマーが発火する時間
        assert app.query_one("#address-line").display
        await pilot.mouse_up(PageView, offset=(4, 2))
        await wait_until(pilot, lambda: not app.query_one("#address-line").display)
        assert app.page.url == A  # pilotのmouse_upはClickを生成しない


async def test_same_page_link_does_not_fetch(app, web):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await enter(pilot, "2")
        await pilot.pause()
        assert web.requests == [A]
        assert app.history.urls == (A,)
        assert "このページの中" in status(app)


async def test_digits_are_never_a_url(app, web):
    async with app.run_test() as pilot:
        await enter(pilot, "1")
        await pilot.pause()
        assert "リンクはありません" in status(app)
        await visit(pilot, A)
        await enter(pilot, "99")
        await pilot.pause()
        assert "リンクはありません" in status(app)
        assert web.requests == [A]


async def test_back_forward_reload_keys(app, web):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await visit(pilot, B)
        await pilot.press("ctrl+p")
        await wait_until(pilot, lambda: app.page.url == A)
        assert len(app.screen_stack) == 1  # コマンドパレットは開かない
        await pilot.press("ctrl+p")
        await pilot.pause()
        assert "前のページはありません" in status(app)
        await pilot.press("ctrl+n")
        await wait_until(pilot, lambda: app.page.url == B)
        old = app.page
        await pilot.press("ctrl+r")
        await wait_until(pilot, lambda: app.page is not old)
        assert web.requests == [A, B, A, B, B]
        assert app.history.urls == (A, B)


async def test_failure_keeps_page_and_history(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await enter(pilot, "3")
        await wait_until(pilot, lambda: "404" in status(app))
        assert "\x1b" not in status(app)
        assert app.query_one("#status").has_class("error")
        assert app.page.url == A
        assert app.history.urls == (A,)


async def test_failed_back_does_not_move(app, monkeypatch):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await visit(pilot, B)
        monkeypatch.delitem(SITE, A)
        await pilot.press("ctrl+p")
        await wait_until(pilot, lambda: "404" in status(app))
        assert app.history.current == B
        assert app.history.target(Navigation.BACK) == A


async def test_invalid_url_is_not_fetched(app, web):
    async with app.run_test() as pilot:
        await enter(pilot, "file:///etc/passwd")
        await pilot.pause()
        assert "httpとhttpsだけ" in status(app)
        assert web.requests == []


async def test_unexpected_error_is_shown():
    def broken(url):
        raise RuntimeError("x")

    app = MiniBrowser(fetcher=broken)
    async with app.run_test() as pilot:
        await enter(pilot, A)
        await wait_until(pilot, lambda: "RuntimeError" in status(app))


async def test_ui_works_while_loading_and_latest_wins(app, web):
    web.gates[A] = threading.Event()
    async with app.run_test() as pilot:
        await enter(pilot, A)
        await wait_until(pilot, lambda: web.requests == [A])
        assert "取得中" in status(app)
        await visit(pilot, B)  # Aの応答を待っている間に、別のページを開ける
        web.gates[A].set()
        await pilot.pause(0.1)
        assert app.page.url == B
        assert app.history.urls == (B,)


async def test_typing_while_loading_is_kept(app, web):
    web.gates[A] = threading.Event()
    async with app.run_test() as pilot:
        await enter(pilot, A)
        await pilot.press("ctrl+l", "x", "y")
        web.gates[A].set()
        await wait_until(pilot, lambda: app.page is not None)
        assert app.query_one("#address", Input).value == "xy"


async def test_scroll_and_rewrap(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, C)
        body = app.query_one("#body")
        await pilot.press("pagedown")
        await pilot.pause()
        assert body.scroll_y > 0
        await visit(pilot, A)
        assert body.scroll_y == 0
        await pilot.resize_terminal(22, 20)
        await pilot.pause()
        assert "前 [01]Bへ [02]中" in app.query_one(PageView).content.plain.split("\n")


async def test_vi_keys_scroll_body(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, C)
        body = app.query_one("#body")
        positions = []
        for key in "jjklh":
            await pilot.press(key)
            await pilot.pause()
            positions.append(body.scroll_y)
        assert positions[:3] == [1, 2, 1]
        assert positions[3] > 10
        assert positions[4] < positions[3]
        assert app.query_one("#address", Input).value == C


async def test_home_and_end_scroll_body(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, C)
        body = app.query_one("#body")
        await pilot.press("end")
        await pilot.pause()
        bottom = body.scroll_y
        assert bottom > 0
        await pilot.press("j")
        await pilot.pause()
        assert body.scroll_y == bottom
        await pilot.press("home")
        await pilot.pause()
        assert body.scroll_y == 0


async def test_clicking_address_while_loading_keeps_focus(app, web):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, A)
        web.gates[B] = threading.Event()
        await pilot.click(PageView, offset=(4, 2))
        await wait_until(pilot, lambda: B in web.requests)
        await pilot.click("#nav-address")  # 入力欄は隠れているので、下部バーのボタンで開く
        assert isinstance(app.focused, Input)
        web.gates[B].set()
        await wait_until(pilot, lambda: app.page.url == B)
        assert isinstance(app.focused, Input)
        await pilot.press(*"hj")
        assert app.query_one("#address", Input).value == "hj"


async def test_vi_keys_are_typed_in_address(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await pilot.press(*"hjkl")  # 起動した直後は、入力欄にフォーカスがある
        address = app.query_one("#address", Input)
        assert address.value == "hjkl"
        await visit(pilot, C)
        await pilot.press("ctrl+l", *"hjkl")
        assert address.value == "hjkl"
        assert app.query_one("#body").scroll_y == 0
        await pilot.press("escape", "j")
        await pilot.pause()
        assert address.value == "hjkl"
        assert app.query_one("#body").scroll_y == 1


async def test_type_long_number_from_body(app, web):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await pilot.press("9", "8")  # 2桁で、入力欄に送らずにリンク98を開こうとする
        await pilot.pause()
        assert "その番号のリンクはありません" in status(app)
        assert app.query_one("#address", Input).value == A
        assert app.focused.id == "body"
        await pilot.press("x")
        await pilot.pause()
        assert app.query_one("#address", Input).value == A
        assert "Ctrl+L" in status(app)
        assert web.requests == [A]


async def test_one_digit_waits_for_second(app, web):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await pilot.press("0")
        await pilot.pause()
        assert "リンク番号: 0" in status(app)
        assert not app.query_one("#status").has_class("error")
        assert web.requests == [A]
        assert app.query_one("#address", Input).value == A
        await pilot.press("1")
        await wait_until(pilot, lambda: app.page.url == B)


async def test_other_key_discards_first_digit(app, web):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await pilot.press("9", "j")  # 9は破棄される
        await pilot.press("0")  # 「90」ではなく、新しい1桁目
        await pilot.pause()
        assert "リンク番号: 0" in status(app)
        assert web.requests == [A]
        await pilot.press("1")
        await wait_until(pilot, lambda: app.page.url == B)


async def test_other_key_clears_digit_status(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await pilot.press("0")
        await pilot.pause()
        assert "リンク番号: 0" in status(app)
        await pilot.press("j")
        await pilot.pause()
        assert "リンク番号" not in status(app)
        assert "リンク3件" in status(app)


async def test_digit_typed_while_loading_is_not_carried_over(app, web):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        web.gates[B] = threading.Event()
        await pilot.press("0", "1")
        await wait_until(pilot, lambda: B in web.requests)
        await pilot.press("0")  # 取得中に打った1桁目
        web.gates[B].set()
        await wait_until(pilot, lambda: app.page.url == B)
        await pilot.press("1")  # 「01」ではなく、新しい1桁目
        await pilot.pause()
        assert "リンク番号: 1" in status(app)
        assert web.requests == [A, B]


async def test_same_page_link_click_discards_first_digit(app, web):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, LONG)
        await pilot.press("0")
        # 「[01]B [02]節へ」の、節へをクリックする
        await pilot.click(PageView, offset=(8, 2))
        await wait_until(pilot, lambda: top_line(app) == "## 節")
        await pilot.press("1")  # 「01」ではなく、新しい1桁目
        await pilot.pause()
        assert "リンク番号: 1" in status(app)
        assert web.requests == [LONG]


def command_line_visible(app):
    return app.query_one("#command-line").display


async def run_command(pilot, text):
    await pilot.press(":")
    assert pilot.app.focused.id == "command"
    pilot.app.query_one("#command", Input).value = text
    await pilot.press("enter")


async def test_colon_opens_command_line(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        assert not command_line_visible(app)
        await pilot.press(":")
        assert app.focused.id == "command"
        assert command_line_visible(app)
        await pilot.press(*"ab")  # 続けて打った文字は、コマンド入力欄に入る
        assert app.query_one("#command", Input).value == "ab"
        assert "Ctrl+L" not in status(app)


async def test_command_reload(app, web):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        old = app.page
        await run_command(pilot, "reload")
        await wait_until(pilot, lambda: app.page is not old)
        assert web.requests == [A, A]
        assert not command_line_visible(app)
        assert app.focused.id == "body"


async def test_command_escape_cancels(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await pilot.press(":", *"rel", "escape")
        assert not command_line_visible(app)
        assert app.focused.id == "body"
        assert app.query_one("#command", Input).value == ""
        await pilot.press(":")
        assert app.query_one("#command", Input).value == ""


async def test_command_number_opens_link(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await run_command(pilot, "1")
        await wait_until(pilot, lambda: app.page.url == B)
        assert not command_line_visible(app)


async def test_command_open_url(app, web):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await run_command(pilot, "open " + B)
        await wait_until(pilot, lambda: app.page.url == B)
        await run_command(pilot, ":o " + C)  # 値に:があっても取り除く
        await wait_until(pilot, lambda: app.page.url == C)
        await run_command(pilot, "open")
        assert "URLを指定" in status(app)
        assert web.requests == [A, B, C]


async def test_command_back_forward_toggle(app):
    async with app.run_test() as pilot:
        await visit(pilot, LONG)
        await visit(pilot, B)
        await run_command(pilot, "back")
        await wait_until(pilot, lambda: app.page.url == LONG)
        await run_command(pilot, "forward")
        await wait_until(pilot, lambda: app.page.url == B)
        await visit(pilot, LONG)
        await run_command(pilot, "toggle")
        assert "ページ全体" in mode(app)


async def test_unknown_command_shows_error(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await run_command(pilot, "nothing")
        assert "不明なコマンドです: nothing" in status(app)
        assert app.query_one("#status").has_class("error")
        assert not command_line_visible(app)
        await run_command(pilot, "reload now")  # 引数を取らないコマンド
        assert "引数" in status(app)
        await run_command(pilot, "")
        assert app.focused.id == "body"
        await pilot.press("j")  # アプリは続いている
        assert app.is_running


async def test_colon_is_typed_in_address(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await pilot.press("ctrl+l", ":")
        assert app.focused.id == "address"
        assert app.query_one("#address", Input).value == ":"
        assert not command_line_visible(app)


async def test_quit_command_exits(app, monkeypatch):
    # 実際に実行すると終了してしまうため、終了の呼び出しだけを確かめる
    exits = []
    monkeypatch.setattr(app, "exit", lambda *args, **kwargs: exits.append(1))
    async with app.run_test() as pilot:
        await visit(pilot, A)
        for text in ("q", "quit", ":q"):
            await run_command(pilot, text)
        await run_command(pilot, "q now")
        assert exits == [1, 1, 1]
        assert "引数" in status(app)


def send_at_once(app, *events):
    """端末からまとめて届いたように、処理を待たずに送る。"""
    for event in events:
        app.post_message(event)


def key(name):
    return Key(name, {"enter": "\r", "escape": "\x1b"}.get(name, name))


async def test_number_and_enter_at_once(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        send_at_once(app, key("0"), key("1"))
        await wait_until(pilot, lambda: app.page.url == B)


async def test_long_number_and_enter_at_once(app, web):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        send_at_once(app, key("9"), key("8"))
        await wait_until(pilot, lambda: "その番号のリンクはありません" in status(app))
        assert app.query_one("#address", Input).value == A
        assert web.requests == [A]


async def test_paste_and_enter_at_once(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        send_at_once(app, Paste(B + "\n"), key("enter"))
        await wait_until(pilot, lambda: app.page.url == B)


async def test_escape_and_vi_key_at_once(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, C)
        await pilot.press("ctrl+l")
        send_at_once(app, key("escape"), key("j"))
        await pilot.pause()
        assert app.query_one("#address", Input).value == C
        assert app.query_one("#body").scroll_y == 1


async def test_vi_keys_after_same_page_link(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, LONG)
        await pilot.press("0", "2")
        await wait_until(pilot, lambda: top_line(app) == "## 節")
        await pilot.press("k")
        await pilot.pause()
        assert top_line(app) != "## 節"
        assert app.query_one("#body").scroll_y > 0


async def test_focusing_address_while_loading_is_kept(app, web):
    web.gates[A] = threading.Event()
    async with app.run_test() as pilot:
        await enter(pilot, A)
        await pilot.press("ctrl+l")
        web.gates[A].set()
        await wait_until(pilot, lambda: app.page is not None)
        await pilot.press(*"hj")
        assert app.query_one("#address", Input).value == "hj"


async def test_start_url(web):
    app = MiniBrowser("https://site.example/a", fetcher=web)
    async with app.run_test() as pilot:
        await wait_until(pilot, lambda: app.page is not None)
        assert app.page.url == A


# --- 本文だけの表示と、ページ内の移動 ----------------------------------------

LONG = "https://site.example/long"
SITE[LONG] = (
    '<title>長い記事</title><nav id="menu"><a href="c">C</a></nav><main><h1>題名</h1>'
    '<p><a href="b">B</a> <a href="#sec">節へ</a> <a href="#menu">メニューへ</a></p>'
    + "<p>行</p>" * 50
    + '<h2 id="sec">節</h2>'
    + "<p>続き</p>" * 50
    + "</main>"
)
NAV_ONLY = "https://site.example/nav"
SITE[NAV_ONLY] = "<nav>メニューだけ</nav>"


def mode(app):
    return str(app.query_one("#mode", Static).content)


def top_line(app):
    y = round(app.query_one("#body").scroll_y)
    return app.query_one(PageView).content.plain.split("\n")[y].rstrip()


async def test_toggle_view_renumbers_links(app, web):
    # [本文のみ]は、下部バーのボタンの右に見える
    async with app.run_test(size=(100, 20)) as pilot:
        await visit(pilot, LONG)
        assert "本文のみ" in mode(app)
        assert top_line(app) == "# 題名"
        assert any("本文のみ" in line for line in screen_lines(app))

        await pilot.press("ctrl+t")
        await pilot.pause()
        assert "ページ全体" in mode(app)
        assert top_line(app) == "[01]C"
        assert "リンク4件" in status(app)

        await pilot.press("ctrl+t")
        await pilot.pause()
        assert "本文のみ" in mode(app)
        assert web.requests == [LONG]
        assert app.history.urls == (LONG,)
        await enter(pilot, "1")  # 本文では1番がB、全体では1番がC
        await wait_until(pilot, lambda: app.page.url == B)


async def test_number_and_click_follow_full_view(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, LONG)
        await pilot.press("ctrl+t")
        await pilot.pause()
        await pilot.click(PageView, offset=(3, 0))
        await wait_until(pilot, lambda: app.page.url == C)
        assert "本文のみ" in mode(app)  # 新しいページは、本文だけから始まる


async def test_page_without_main_content(app):
    async with app.run_test() as pilot:
        await pilot.press("ctrl+t")
        await pilot.pause()
        assert "ページがありません" in status(app)
        await visit(pilot, NAV_ONLY)
        assert "ページ全体" in mode(app)
        await pilot.press("ctrl+t")
        await pilot.pause()
        assert "ページ全体" in mode(app)
        assert "本文が見つからない" in status(app)


async def test_same_page_link_scrolls(app, web):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, LONG)
        await enter(pilot, "2")
        await wait_until(pilot, lambda: top_line(app) == "## 節")
        assert "本文のみ" in mode(app)
        # 本文の外が移動先なら、ページ全体に切り替える
        await enter(pilot, "3")
        await wait_until(pilot, lambda: top_line(app) == "[01]C")
        assert "ページ全体" in mode(app)
        assert web.requests == [LONG]
        assert app.history.urls == (LONG,)


async def test_open_url_with_fragment(app):
    async with app.run_test(size=(60, 20)) as pilot:
        SITE[LONG + "#sec"] = SITE[LONG]
        await visit(pilot, LONG + "#sec")
        await wait_until(pilot, lambda: top_line(app) == "## 節")


# --- 画像 --------------------------------------------------------------------


def test_fetch_image(server):
    assert fetch_image(server + "/real.png").size == (64, 48)
    with pytest.raises(FetchError, match="読み取れません"):
        fetch_image(server + "/png")
    with pytest.raises(FetchError, match="text/html"):
        fetch_image(server + "/sjis")


def test_decode_image(monkeypatch):
    assert decode_image(image_bytes((3000, 1500))).size == (1200, 600)
    # 透明な部分は、白い背景に重ねる
    assert decode_image(image_bytes((40, 40), "RGBA", (0, 0, 0, 0))).getpixel((5, 5)) == (255,) * 3
    # 写真の向きの情報に従う
    exif = PILImage.Exif()
    exif[0x0112] = 6
    assert decode_image(image_bytes((80, 40), format="JPEG", exif=exif)).size == (40, 80)
    with pytest.raises(FetchError, match="小さすぎ"):
        decode_image(image_bytes((100, 1)))
    with pytest.raises(FetchError, match="読み取れません"):
        decode_image(image_bytes((100, 100))[:60])
    with pytest.raises(FetchError, match="読み取れません"):
        decode_image(image_bytes((40, 40), format="BMP"))
    monkeypatch.setattr("tui_browser.app.MAX_IMAGE_PIXELS", 1000)
    with pytest.raises(FetchError, match="大きすぎ"):
        decode_image(image_bytes((40, 40)))


def test_fit_keeps_aspect_ratio():
    support = ImageSupport(Static, 10, 20)
    assert support.fit((400, 200), 80) == (40, 10)
    assert support.fit((400, 200), 20) == (20, 5)  # 幅に合わせて縮める
    assert support.fit((400, 4000), 80) == (4, 20)  # 高さの上限に合わせて縮める
    assert support.fit((4000, 32), 10) == (10, 1)


def test_layout_reserves_rows_below_block():
    html = '<blockquote><p>a<img src="/i.png">b</p></blockquote><p>c</p>'
    page = parse_html(html, "https://a.example/")
    content, starts, places = layout_page(page, 20, lambda url, width: (width, 2))
    assert content.plain.split("\n") == ["│ a[画像]b", "│", "│", "", "c"]
    assert starts == [0, 4]
    assert places == [ImagePlace("https://a.example/i.png", 2, 1, 18, 2)]


def test_no_image_support_without_terminal(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO())
    assert detect_image_support() is None


@pytest.mark.parametrize("size", [(0, 0), (80, 0), (0, 24)])
def test_no_image_support_when_terminal_size_is_unset(monkeypatch, size):
    class Terminal(io.StringIO):
        def isatty(self):
            return True

        def fileno(self):
            return 1

    monkeypatch.setattr("sys.stdin", Terminal())
    monkeypatch.setattr("sys.stdout", Terminal())
    monkeypatch.setattr("os.get_terminal_size", lambda fd: os.terminal_size(size))
    # 大きさが0なら、端末に問い合わせるライブラリを読み込まない
    monkeypatch.setitem(sys.modules, "textual_image", None)
    assert detect_image_support() is None


PICTURES = "https://site.example/pictures"
SITE[PICTURES] = (
    '<main><p><img src="1.png" alt="一"></p>' + "<p>行</p>" * 30 + '<p id="mark">目印</p>'
    '<p><img src="none.png" alt="無"></p><p><img src="2.png" alt="二"></p>'
    + "<p>行</p>" * 30 + '</main><footer><img src="3.png"></footer>'
)


class FakeImages:
    """画像の代わりに、大きさの決まった単色の画像を返す。"""

    def __init__(self):
        self.requests = []
        self.gate = threading.Event()
        self.gate.set()

    def __call__(self, url):
        self.gate.wait(5)
        self.requests.append(url.rsplit("/", 1)[1])
        if "none" in url:
            raise FetchError("HTTP 404")
        return PILImage.new("RGB", (100, 100), "red")


@pytest.fixture
def images():
    fake = FakeImages()
    yield fake
    fake.gate.set()


@pytest.fixture
def image_app(web, images):
    from textual_image.widget import HalfcellImage

    support = ImageSupport(HalfcellImage, 10, 20)
    return MiniBrowser(fetcher=web, image_support=support, image_fetcher=images)


def image_regions(app):
    """表示中の画像の、本文の中での場所。"""
    origin = app.query_one(PageView).region.offset
    return [tuple(widget.region.translate(-origin)) for widget in app.query(".image")]


async def test_images_are_placed_over_reserved_rows(image_app, images):
    async with image_app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, PICTURES)
        await wait_until(pilot, lambda: len(image_app.query(".image")) == 2)
        lines = image_app.query_one(PageView).content.plain.split("\n")
        second = lines.index("[画像: 二]") + 1
        assert image_regions(image_app) == [(0, 1, 10, 5), (0, second, 10, 5)]
        assert lines[1:7] == [""] * 6  # 画像の5行と、段落の間の空行
        assert "[画像: 無]" in lines
        assert sorted(images.requests) == ["1.png", "2.png", "none.png"]  # 本文の外は取得しない

        await pilot.press("ctrl+t")  # ページ全体では、足りない画像だけを取得する
        await wait_until(pilot, lambda: len(image_app.query(".image")) == 3)
        assert sorted(images.requests) == ["1.png", "2.png", "3.png", "none.png"]

        await visit(pilot, B)
        assert len(image_app.query(".image")) == 0


async def test_images_follow_width(image_app):
    async with image_app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, PICTURES)
        await wait_until(pilot, lambda: len(image_app.query(".image")) == 2)
        before = list(image_app.query(".image"))
        await pilot.resize_terminal(10, 20)
        await wait_until(pilot, lambda: image_regions(image_app)[0][2] < 10)
        assert list(image_app.query(".image")) == before  # 部品は使い回す
        width = image_app.query_one(PageView).size.width
        assert image_regions(image_app)[0] == (0, 2, width, round(width / 2))


async def test_images_do_not_move_reading_position(image_app, images):
    SITE[PICTURES + "#mark"] = SITE[PICTURES]
    images.gate.clear()
    async with image_app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, PICTURES + "#mark")
        await wait_until(pilot, lambda: top_line(image_app) == "目印")
        await pilot.press("down")
        await pilot.press("down")
        await pilot.pause()
        assert top_line(image_app) == "[画像: 無]"
        images.gate.set()
        await wait_until(pilot, lambda: len(image_app.query(".image")) == 2)
        await pilot.pause()
        assert top_line(image_app) == "[画像: 無]"


async def test_late_images_of_old_page_are_ignored(image_app, images):
    images.gate.clear()
    async with image_app.run_test() as pilot:
        await visit(pilot, PICTURES)
        await visit(pilot, B)
        images.gate.set()
        await pilot.pause(0.3)
        assert len(image_app.query(".image")) == 0


async def test_number_of_images_is_limited(image_app, images, monkeypatch):
    monkeypatch.setattr("tui_browser.app.MAX_IMAGES", 2)
    async with image_app.run_test() as pilot:
        await visit(pilot, PICTURES)
        await wait_until(pilot, lambda: len(image_app.query(".image")) == 1)
        assert sorted(images.requests) == ["1.png", "none.png"]


async def test_images_are_not_fetched_without_support(web, images):
    app = MiniBrowser(fetcher=web, image_fetcher=images)
    async with app.run_test() as pilot:
        await visit(pilot, PICTURES)
        await pilot.pause(0.2)
        assert images.requests == []


async def test_same_image_is_shown_every_time(image_app, images):
    url = "https://site.example/repeated"
    SITE[url] = '<p><img src="1.png"><img src="2.png"><img src="1.png"><img src="1.png"></p>'
    async with image_app.run_test(size=(60, 40)) as pilot:
        await visit(pilot, url)
        await wait_until(pilot, lambda: len(image_app.query(".image")) == 4)
        assert sorted(y for _, y, _, _ in image_regions(image_app)) == [1, 6, 11, 16]
        assert sorted(images.requests) == ["1.png", "2.png"]  # 取得は1度だけ


async def test_ctrl_l_leaves_command_mode(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await pilot.press(":", *"rel", "ctrl+l")
        assert not command_line_visible(app)
        assert app.query_one("#command", Input).value == ""
        assert app.focused.id == "address"


async def test_tab_leaves_command_mode(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await pilot.press(":", *"rel", "tab")
        await pilot.pause()
        assert app.focused.id != "command"
        assert not command_line_visible(app)
        assert app.query_one("#command", Input).value == ""


async def test_command_typed_while_loading_is_kept(app, web):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        web.gates[B] = threading.Event()
        await pilot.press("ctrl+l")
        await enter(pilot, B)
        await wait_until(pilot, lambda: B in web.requests)
        await pilot.press("escape", ":", *"bac")
        web.gates[B].set()
        await wait_until(pilot, lambda: app.page.url == B)
        assert command_line_visible(app)
        assert app.focused.id == "command"
        assert app.query_one("#command", Input).value == "bac"


async def test_command_open_with_fullwidth_space(app, web):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await run_command(pilot, "open　" + B)
        await wait_until(pilot, lambda: app.page.url == B)


async def test_fullwidth_colon_opens_command_line(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        # pilot.pressは全角文字を受け付けないことがあるため、Keyイベントを直接送る
        send_at_once(app, Key("：", "："))
        await wait_until(pilot, lambda: app.focused.id == "command")
        assert command_line_visible(app)


async def test_command_typed_key_by_key(app, web):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await pilot.press(":", *"open ", *B, "enter")
        await wait_until(pilot, lambda: app.page.url == B)
        assert not command_line_visible(app)


def mode(app):
    return str(app.query_one("#mode", Static).content)


async def test_images_are_not_fetched_when_disabled(web, images):
    from textual_image.widget import HalfcellImage

    app = MiniBrowser(
        fetcher=web,
        image_support=ImageSupport(HalfcellImage, 10, 20),
        image_fetcher=images,
        images_enabled=False,
    )
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, PICTURES)
        await pilot.pause(0.2)
        assert images.requests == []
        assert len(app.query(".image")) == 0
        assert mode(app) == " [本文のみ] [画像OFF]"


async def test_toggle_images(image_app, images):
    async with image_app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, PICTURES)
        await wait_until(pilot, lambda: len(image_app.query(".image")) == 2)
        assert mode(image_app) == " [本文のみ]"

        await image_app.run_action("toggle_images")
        await pilot.pause()
        assert len(image_app.query(".image")) == 0
        assert status(image_app) == "画像をOFFにしました"
        assert mode(image_app) == " [本文のみ] [画像OFF]"
        images.requests.clear()

        await pilot.press("ctrl+t")  # OFFの間は、ページ全体にしても取得しない
        await pilot.pause(0.2)
        assert images.requests == []
        assert mode(image_app) == " [ページ全体] [画像OFF]"
        await pilot.press("ctrl+t")

        await image_app.run_action("toggle_images")
        await wait_until(pilot, lambda: len(image_app.query(".image")) == 2)
        assert status(image_app) == "画像をONにしました"
        assert sorted(images.requests) == ["1.png", "2.png", "none.png"]
        assert mode(image_app) == " [本文のみ]"


async def test_toggle_images_with_ctrl_g(image_app):
    async with image_app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, PICTURES)
        await wait_until(pilot, lambda: len(image_app.query(".image")) == 2)

        await pilot.press("ctrl+g")
        await pilot.pause()
        assert len(image_app.query(".image")) == 0
        assert status(image_app) == "画像をOFFにしました"
        assert mode(image_app) == " [本文のみ] [画像OFF]"


async def test_toggle_images_without_support(web, images):
    app = MiniBrowser(fetcher=web, image_fetcher=images)
    async with app.run_test() as pilot:
        await visit(pilot, PICTURES)
        await app.run_action("toggle_images")
        await pilot.pause(0.2)
        assert status(app) == "この端末では画像を表示できません"
        assert images.requests == []
        assert app._images_enabled  # 状態は変わらない
        assert "[画像OFF]" not in mode(app)


async def test_toggle_off_stops_image_fetching(image_app, images):
    url = "https://site.example/many-pictures"
    SITE[url] = "<main>" + "".join(f'<p><img src="{n}.png"></p>' for n in range(1, 9)) + "</main>"
    images.gate.clear()
    async with image_app.run_test(size=(60, 40)) as pilot:
        await visit(pilot, url)
        await pilot.pause(0.2)
        await image_app.run_action("toggle_images")
        await pilot.pause()
        images.gate.set()
        await pilot.pause(0.5)
        assert len(images.requests) <= 4  # 取得中だった分(スレッド数)だけ
        assert len(image_app.query(".image")) == 0

        images.requests.clear()
        await image_app.run_action("toggle_images")
        await wait_until(pilot, lambda: len(image_app.query(".image")) == 8)
        assert len(images.requests) == 8


# --- フォーム ---------------------------------------------------------------

FORM = "https://site.example/form"
FOUND = "https://site.example/find?q=%E7%8C%AB&c=on&s=%E4%BA%8C"
SITE[FORM] = (
    '<title>F</title><nav><a href="a">A</a></nav><main>'
    '<form action="/find"><p><input name=q> <input type=checkbox name=c>'
    " <select name=s><option>一<option disabled>無<option>二</select>"
    " <input type=submit value=探す></p></form>"
    '<form action="/post" method=post><p><input type=hidden name=h value=1>'
    "<textarea name=t></textarea> <input type=radio name=r value=x checked>"
    " <input type=radio name=r value=y></p></form></main>"
)
SITE[FOUND] = "<title>結果</title><p>見つかりました</p>"


class FakePoster:
    def __init__(self):
        self.requests = []
        self.gate = None  # 応答を許すまで待つEvent

    def __call__(self, url, body):
        self.requests.append((url, body))
        if self.gate is not None:
            self.gate.wait(5)
        return parse_html("<title>送信済み</title><p>受け付けました</p>", url)


@pytest.fixture
def poster():
    fake = FakePoster()
    yield fake
    if fake.gate is not None:
        fake.gate.set()


@pytest.fixture
def form_app(web, poster):
    return MiniBrowser(fetcher=web, poster=poster)


def body_lines(app):
    return str(app.query_one(PageView).content).split("\n")


async def click_field(pilot, label):
    """表示中の欄を、その表示文字列の先頭でクリックする。"""
    for y, line in enumerate(body_lines(pilot.app)):
        if label in line:
            await pilot.click(PageView, offset=(cell_len(line[: line.index(label)]) + 1, y))
            await pilot.pause()
            return
    raise AssertionError(f"{label}が表示されていません: {body_lines(pilot.app)}")


def form_line_visible(app):
    return app.query_one("#form-line").display


def test_form_fields_are_underlined_without_color():
    content = render_spans(parse_html(SITE[FORM], FORM).main.blocks[0].spans)
    [style] = [s.style for s in content.spans if "[F1]" in content.plain[s.start : s.end]]
    assert style.underline
    assert style.foreground is None
    assert style.meta["@click"] == "app.form_field(1)"


async def test_edit_text_field(form_app):
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, FORM)
        assert body_lines(form_app)[0] == "[F1]q: ____ [F2][ ] c [F3]s: 一 [F4][探す]"
        assert not form_line_visible(form_app)
        await click_field(pilot, "[F1]")
        assert form_line_visible(form_app)
        assert form_app.focused.id == "form-input"
        await pilot.press(*"neko", "enter")
        assert not form_line_visible(form_app)
        assert form_app.focused.id == "body"
        assert body_lines(form_app)[0].startswith("[F1]q: neko [F2]")

        await click_field(pilot, "[F1]")
        assert form_app.query_one("#form-input", Input).value == "neko"  # 今の値で始まる
        await pilot.press("backspace", "escape")  # Escで取り消す
        assert not form_line_visible(form_app)
        assert form_app.focused.id == "body"
        assert body_lines(form_app)[0].startswith("[F1]q: neko [F2]")


CONTROL_NAME_FORM = "https://site.example/control-name"
SITE[CONTROL_NAME_FORM] = '<form action="/search"><p><input name="a\x1b[31mb&#10;c"></p></form>'


async def test_form_label_removes_control_chars(form_app):
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, CONTROL_NAME_FORM)
        await click_field(pilot, "[F1]")
        label = str(form_app.query_one("#form-label", Static).content)
        assert "\x1b" not in label and "\n" not in label
        assert label == "[F1]a[31mb c"


async def test_click_checkbox_radio_and_select(form_app):
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, FORM)
        await click_field(pilot, "[F2]")
        assert "[F2][x] c" in body_lines(form_app)[0]
        await click_field(pilot, "[F2]")
        assert "[F2][ ] c" in body_lines(form_app)[0]

        await click_field(pilot, "[F3]")  # disabledの「無」は飛ばす
        assert "[F3]s: 二" in body_lines(form_app)[0]
        await click_field(pilot, "[F3]")
        assert "[F3]s: 一" in body_lines(form_app)[0]

        assert "[F6](●) r [F7](○) r" in body_lines(form_app)[2]
        await click_field(pilot, "[F7]")
        assert "[F6](○) r [F7](●) r" in body_lines(form_app)[2]


async def test_click_submit_sends_get(form_app, web):
    web.gates[FOUND] = threading.Event()
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, FORM)
        await run_command(pilot, "fill F1 猫")
        await click_field(pilot, "[F2]")
        await click_field(pilot, "[F3]")
        await click_field(pilot, "[F4]")
        await wait_until(pilot, lambda: status(form_app) == f"送信中: {FOUND}")
        web.gates[FOUND].set()
        await wait_until(pilot, lambda: form_app.page.url == FOUND)
        assert web.requests == [FORM, FOUND]
        assert form_app.history.urls == (FORM, FOUND)


async def test_fill_and_submit_commands_send_post(form_app, poster, web):
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, FORM)
        await run_command(pilot, "fill F5 本文 です")
        assert status(form_app) == "[F5]に値を入れました"
        assert "[F5]t: 本文 です" in body_lines(form_app)[2]
        await run_command(pilot, "fill F3 二")  # selectは値か表示ラベルで選ぶ
        assert "[F3]s: 二" in body_lines(form_app)[0]
        await run_command(pilot, "fill 7 on")  # Fは省略できる。radioには使えない
        assert status(form_app) == "[F7]には:fillで値を入れられません"

        await run_command(pilot, "submit 2")
        await wait_until(pilot, lambda: form_app.page.url == "https://site.example/post")
        assert poster.requests == [
            ("https://site.example/post", "h=1&t=%E6%9C%AC%E6%96%87+%E3%81%A7%E3%81%99&r=x".encode())
        ]
        assert form_app.history.urls == (FORM, "https://site.example/post")
        assert web.requests == [FORM]
        # 新しいページでは、入れた値は残らない
        assert form_app._form_overrides == {}


async def test_submit_command_without_number_sends_first_form(form_app, web):
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, FORM)
        await run_command(pilot, "submit")
        await wait_until(pilot, lambda: len(web.requests) == 2)
        assert web.requests[1] == "https://site.example/find?q=&s=%E4%B8%80"


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("submit 3", "その番号のフォームはありません"),
        ("submit x", "フォームの番号を指定"),
        ("fill", "欄の番号を指定"),
        ("fill F9 x", "その番号の欄はありません"),
        ("fill F2 x", ":fillで値を入れられません"),
        ("fill F4 x", ":fillで値を入れられません"),
        ("fill F3 無", "「無」という項目はありません"),  # disabledなoptionは選べない
        ("fill F3 三", "「三」という項目はありません"),
    ],
)
async def test_form_command_errors(form_app, web, poster, command, message):
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, FORM)
        await run_command(pilot, command)
        assert message in status(form_app)
        assert form_app.query_one("#status").has_class("error")
        assert web.requests == [FORM]
        assert poster.requests == []


async def test_submit_without_form_is_error(form_app):
    async with form_app.run_test() as pilot:
        await visit(pilot, A)
        await run_command(pilot, "submit")
        assert status(form_app) == "送信できるフォームがありません"


async def test_form_values_survive_toggle_view(form_app):
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, FORM)
        await run_command(pilot, "fill F1 abc")
        await pilot.press("ctrl+t")
        assert "ページ全体" in mode(form_app)
        assert any(line.startswith("[F1]q: abc") for line in body_lines(form_app))
        await pilot.press("ctrl+t")
        assert body_lines(form_app)[0].startswith("[F1]q: abc")


async def test_opening_page_closes_form_line(form_app, web):
    web.gates[B] = threading.Event()
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, FORM)
        await enter(pilot, B)
        await click_field(pilot, "[F5]")  # 取得中に編集を始める
        assert form_line_visible(form_app)
        web.gates[B].set()
        await wait_until(pilot, lambda: form_app.page.url == B)
        assert not form_line_visible(form_app)
        assert form_app.focused.id == "body"


LOGIN = "https://site.example/login"
SITE[LOGIN] = (
    '<title>L</title><form action="/session" method=post><p><input name=u>'
    " <input type=password name=p> <select name=m multiple><option selected>a<option>b</select>"
    " <input type=submit value=入る></p></form>"
)
SESSION = "https://site.example/session"


async def test_password_is_masked_in_form_line(form_app):
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, LOGIN)
        form_input = form_app.query_one("#form-input", Input)
        await click_field(pilot, "[F2]")
        assert form_input.password
        await pilot.press(*"abc", "enter")
        assert "[F2]p: ●●● " in body_lines(form_app)[0]
        assert not form_input.password  # 閉じたら戻す

        await click_field(pilot, "[F2]")
        assert form_input.password and form_input.value == "abc"
        await click_field(pilot, "[F1]")  # パスワードでない欄に移ると、隠さない
        assert form_line_visible(form_app)
        assert not form_input.password


@pytest.mark.parametrize(
    ("action", "message"),
    [
        ("fill F2 secret", "編集行"),
        ("fill F3 a", "複数選択のセレクトは編集できません"),
        ("click [F3]", "複数選択のセレクトは編集できません"),
    ],
)
async def test_password_and_multiple_select_restrictions(form_app, poster, action, message):
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, LOGIN)
        before = body_lines(form_app)
        kind, argument = action.split(" ", 1)
        if kind == "click":
            await click_field(pilot, argument)
        else:
            await run_command(pilot, action)
        assert message in status(form_app)
        assert form_app.query_one("#status").has_class("error")
        assert body_lines(form_app) == before
        assert form_app._form_overrides == {}


async def test_post_is_not_sent_twice(form_app, poster):
    poster.gate = threading.Event()
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, LOGIN)
        await click_field(pilot, "[F4]")
        await wait_until(pilot, lambda: len(poster.requests) == 1)
        await click_field(pilot, "[F4]")  # 結果を待っている間は送らない
        await run_command(pilot, "submit")
        assert "送信中です" in status(form_app)
        assert form_app.query_one("#status").has_class("error")
        poster.gate.set()
        await wait_until(pilot, lambda: form_app.page.url == SESSION)
        assert poster.requests == [(SESSION, b"u=&p=&m=a")]
        assert not form_app._posting


async def test_get_navigation_keeps_post_lock(form_app, poster, web):
    poster.gate = threading.Event()
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, LOGIN)
        await run_command(pilot, "submit")
        await wait_until(pilot, lambda: len(poster.requests) == 1)
        await visit(pilot, A)  # 別のページを開いても、先のPOSTはまだ動いている
        await pilot.press("ctrl+p")
        await wait_until(pilot, lambda: form_app.page.url == LOGIN)
        await run_command(pilot, "submit")
        assert "送信中です" in status(form_app)
        assert len(poster.requests) == 1
        poster.gate.set()  # 先のPOSTが終われば(結果は使われなくても)、また送信できる
        await wait_until(pilot, lambda: not form_app._posting)
        assert form_app.page.url == LOGIN
        await run_command(pilot, "submit")
        await wait_until(pilot, lambda: len(poster.requests) == 2)


BIG_FORM = "https://site.example/big"
SITE[BIG_FORM] = '<form action="/big" method=post>' + "<input name=a>" * 501 + "</form>"


async def test_incomplete_form_is_not_sent(form_app, poster, web):
    async with form_app.run_test(size=(80, 20)) as pilot:
        await visit(pilot, BIG_FORM)
        await run_command(pilot, "submit")
        assert "送信できません" in status(form_app)
        assert form_app.query_one("#status").has_class("error")
        assert poster.requests == []
        assert web.requests == [BIG_FORM]


# --- 画面のレイアウト: 上部バー、下部バー、コマンド候補 ------------------------


def header(app):
    return str(app.query_one("#header", Static).content)


async def test_header_shows_title_and_url(app):
    async with app.run_test(size=(100, 20)) as pilot:
        assert header(app) == "KTB | URLを入力してください"
        await visit(pilot, A)
        assert header(app) == f"A | {A}"
        assert status(app) == "A — リンク3件"  # 状態の表示は変わらない
        assert any(f"A | {A}" in line for line in screen_lines(app))


async def test_app_title_is_ktb(app):
    async with app.run_test() as pilot:
        assert app.title == "KTB"


async def test_header_without_title(web):
    SITE[B + "x"] = "<p>題なし</p>"
    app = MiniBrowser(fetcher=web)
    async with app.run_test() as pilot:
        await visit(pilot, B + "x")
        assert header(app) == f"(無題) | {B}x"


async def test_bottom_bar_has_buttons(app):
    async with app.run_test(size=(100, 20)) as pilot:
        await pilot.pause()
        labels = [str(button.content) for button in app.query("#bar NavButton")]
        assert labels == [
            "[●] 再読込", "[←] 戻る", "[→] 進む", "[i] URL/検索語句入力", "[:] コマンド", "[q] 終了",
        ]  # fmt: skip
        assert not app.query("Footer")


async def test_address_line_is_shown_only_when_needed(app):
    async with app.run_test(size=(100, 20)) as pilot:
        assert app.query_one("#address-line").display  # 起動直後は入力欄を出す
        await visit(pilot, A)
        assert app.focused.id == "body"
        assert not app.query_one("#address-line").display
        await pilot.press("ctrl+l")
        assert app.query_one("#address-line").display
        assert app.focused.id == "address"
        await pilot.press("escape")
        assert not app.query_one("#address-line").display


async def test_escape_before_first_page_keeps_address(app):
    async with app.run_test(size=(100, 20)) as pilot:
        await pilot.press("escape")  # 本文はまだフォーカスを受け取れない
        assert app.query_one("#address-line").display
        assert app.focused is not None and app.focused.id == "address"
        # コマンドモードをEscで抜けたときも、入力欄に戻る
        await pilot.click("#nav-command")
        assert app.focused.id == "command"
        await pilot.press("escape")
        assert not command_line_visible(app)
        assert app.query_one("#address-line").display
        assert app.focused is not None and app.focused.id == "address"
        await pilot.press(*"ab")
        assert app.query_one("#address", Input).value == "ab"


BAR_LABELS = ["[●] 再読込", "[←] 戻る", "[→] 進む", "[i] URL/検索語句入力", "[:] コマンド", "[q] 終了"]


@pytest.mark.parametrize("width", [80, 60])
async def test_bottom_bar_fits_terminal_width(app, width):
    # 下部バーは常に1行。80桁ではすべてのボタンと表示範囲が見える。
    # 狭いときは右側(状態の表示)が省略されるので、60桁ではボタンが見えることまでは求めない
    async with app.run_test(size=(width, 20)) as pilot:
        await visit(pilot, A)
        await pilot.pause()
        assert app.query_one("#bar").size.height == 1
        if width >= 80:
            lines = screen_lines(app)
            for label in BAR_LABELS:
                assert any(label in line for line in lines), label
            assert any(mode(app).strip() in line for line in lines)


async def test_nav_buttons_back_reload_forward(app, web):
    async with app.run_test(size=(100, 20)) as pilot:
        await visit(pilot, A)
        await visit(pilot, B)
        await pilot.click("#nav-back")
        await wait_until(pilot, lambda: app.page.url == A)
        await pilot.click("#nav-forward")
        await wait_until(pilot, lambda: app.page.url == B)
        count = len(web.requests)
        await pilot.click("#nav-reload")
        await wait_until(pilot, lambda: len(web.requests) == count + 1)


async def test_nav_address_button_opens_address_line(app):
    async with app.run_test(size=(100, 20)) as pilot:
        await visit(pilot, A)
        await pilot.click("#nav-address")
        assert app.query_one("#address-line").display
        assert app.focused.id == "address"


async def test_nav_command_button_opens_command_line(app):
    async with app.run_test(size=(100, 20)) as pilot:
        await visit(pilot, A)
        await pilot.click("#nav-command")
        assert app.focused.id == "command"
        assert command_line_visible(app)
        assert command_help_visible(app)


async def test_nav_quit_button_exits(app, monkeypatch):
    exits = []
    monkeypatch.setattr(app, "exit", lambda *args, **kwargs: exits.append(1))
    async with app.run_test(size=(100, 20)) as pilot:
        await visit(pilot, A)
        await pilot.click("#nav-quit")
        await pilot.pause()
        assert exits == [1]


def command_help_visible(app):
    return app.query_one("#command-help").display


async def test_command_chips_are_shown_in_command_mode(app):
    async with app.run_test(size=(100, 20)) as pilot:
        await visit(pilot, A)
        assert not command_help_visible(app)
        await pilot.press(":")
        assert command_help_visible(app)
        labels = [str(chip.content) for chip in app.query("#command-help NavButton")]
        assert labels == ["[back]", "[forward]", "[reload]", "[toggle]", "[open]", "[q]"]
        await pilot.press("escape")
        assert not command_help_visible(app)


async def test_clicking_command_chip_runs_command(app, web):
    async with app.run_test(size=(100, 20)) as pilot:
        await visit(pilot, A)
        await visit(pilot, B)
        await pilot.press(":")
        await pilot.click("#chip-back")
        await wait_until(pilot, lambda: app.page.url == A)
        assert not command_line_visible(app)
        assert not command_help_visible(app)
        assert app.focused.id == "body"


async def test_clicking_open_chip_keeps_command_input(app):
    async with app.run_test(size=(100, 20)) as pilot:
        await visit(pilot, A)
        await pilot.press(":")
        await pilot.click("#chip-open")
        assert app.focused.id == "command"
        assert command_line_visible(app)
        assert app.query_one("#command", Input).value == "open "
        await pilot.press(*B, "enter")
        await wait_until(pilot, lambda: app.page.url == B)


async def test_link_numbers_have_two_digits(app):
    async with app.run_test(size=(100, 20)) as pilot:
        await visit(pilot, A)
        lines = app.query_one(PageView).content.plain.split("\n")
        assert "前 [01]Bへ [02]中 [03]無" in lines
        await pilot.press("0", "1")  # 2桁打った時点で、Enterなしで移動する
        await wait_until(pilot, lambda: app.page.url == B)
