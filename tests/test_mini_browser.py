import ssl
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import truststore
from rich.cells import cell_len
from textual.widgets import Input, Static

from browser_core import Navigation, parse_html
from mini_browser import FetchError, MiniBrowser, PageView, fetch_page, render_page, wrap_line

# --- 通信: 127.0.0.1に立てたサーバーだけに接続する ---------------------------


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


def test_fetch_decodes_and_parses(server):
    assert fetch_page(server + "/sjis").blocks[0].text == "日本語"
    assert fetch_page(server + "/text").blocks[0].text == "<b>x</b>"
    assert fetch_page(server + "/no-type").blocks[0].text == "x"


def test_fetch_uses_final_url_after_redirect(server):
    page = fetch_page(server + "/redirect")
    assert page.url == server + "/dir/final"
    assert page.links == (server + "/dir/next",)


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
    assert wrapped("詳細は [1]日本語の説明", 14) == ["詳細は [1]日本", "語の説明"]


def test_wrap_line_always_fits_and_keeps_text():
    text = "日本語とEnglishが(混ざった) 文章です。[12]リンク、👨‍👩‍👧「かっこ」とlooooooooooong word"
    for width in range(2, 40):
        lines = wrapped(text, width)
        assert all(cell_len(line) <= width for line in lines)
        assert "".join(lines).replace(" ", "") == text.replace(" ", "")


def test_render_does_not_interpret_markup():
    page = parse_html("<h1>[red]x[/red]</h1><ul><li>a<li>b</ul>", "https://a.example/")
    assert render_page(page, 40).plain == "[red]x[/red]\n\n• a\n• b"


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
        assert any("前 [1]Bへ [2]中 [3]無" in line for line in screen_lines(app))
        segments = [s for strip in app.screen._compositor.render_strips() for s in strip]
        assert next(s for s in segments if "見出し" in s.text).style.bold
        assert next(s for s in segments if "[1]Bへ" in s.text).style.underline


async def test_type_number_right_after_load(app):
    async with app.run_test() as pilot:
        await visit(pilot, A)
        await pilot.press("1", "enter")  # URLが選択済みなので、番号で置き換わる
        await wait_until(pilot, lambda: app.page.url == B)
        assert app.history.urls == (A, B)


async def test_click_link(app):
    async with app.run_test(size=(60, 20)) as pilot:
        await visit(pilot, A)
        # 「前 [1]Bへ」は見出しと空行の次の行。前(2桁)と空白の後から
        await pilot.click(PageView, offset=(4, 2))
        await wait_until(pilot, lambda: app.page.url == B)
        assert isinstance(app.focused, Input)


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
        await pilot.resize_terminal(20, 20)
        await pilot.pause()
        assert "前 [1]Bへ [2]中" in app.query_one(PageView).content.plain.split("\n")


async def test_start_url(web):
    app = MiniBrowser("https://site.example/a", fetcher=web)
    async with app.run_test() as pilot:
        await wait_until(pilot, lambda: app.page is not None)
        assert app.page.url == A
