import pytest

from browser_core import (
    BlockKind,
    History,
    InvalidURLError,
    Navigation,
    Span,
    decode_body,
    is_same_page_link,
    link_number_from_input,
    normalize_url,
    parse_html,
    parse_plain_text,
    remove_control_chars,
    resolve_link,
    url_from_input,
)

BASE = "https://example.com/dir/page.html"


def texts(html: str) -> list[str]:
    return [block.text for block in parse_html(html, BASE).blocks]


# 文字の無害化


def test_control_chars_are_removed():
    assert remove_control_chars("a\x1b[31mb\x07\x00\x7f\x9bc") == "a[31mbc"
    assert remove_control_chars("a\u202eb\u2066c") == "abc"
    assert remove_control_chars("1\r\n2\r3\t4") == "1\n2\n3    4"
    assert remove_control_chars("\ud800") == "\ufffd"
    assert remove_control_chars("日本語👨‍👩‍👧") == "日本語👨‍👩‍👧"


@pytest.mark.parametrize("escape", ["\x1b", "&#27;", "&#x1b;", "&#x9b;", "&#155;"])
def test_control_chars_never_reach_page(escape):
    html = (
        f"<title>t{escape}]0;x</title><p>a{escape}[2Jb</p><pre>c{escape}[0m</pre>"
        f'<img alt="d{escape}[0m"><a href="/x{escape}" title="e{escape}"></a>'
    )
    page = parse_html(html, BASE)
    everything = page.title + "".join(b.text for b in page.blocks) + "".join(page.links)
    assert "\x1b" not in everything
    assert "\x9b" not in everything


# URL


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://example.com", "https://example.com/"),
        (" HTTP://Example.com/A ", "http://example.com/A"),
        ("example.com/a?b=c", "https://example.com/a?b=c"),
        ("localhost:8000", "https://localhost:8000/"),
        ("//example.com/x", "https://example.com/x"),
        ("http://[::1]:80/", "http://[::1]:80/"),
        ("https://example.com/日本?q=語", "https://example.com/%E6%97%A5%E6%9C%AC?q=%E8%AA%9E"),
        ("https://日本語.jp/", "https://xn--wgv71a119e.jp/"),
        ("https://example.com/%E6%97%A5", "https://example.com/%E6%97%A5"),
    ],
)
def test_url_from_input(text, expected):
    assert url_from_input(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "", "   ", "file:///etc/passwd", "ftp://example.com/", "javascript:alert(1)",
        "data:text/html,x", "about:blank", "https://", "https://user:pw@example.com/",
        "https://exa mple.com/", "https://a..b/", "https://example.com:99999/", "http://[::1",
    ],
)  # fmt: skip
def test_bad_input_is_rejected(text):
    with pytest.raises(InvalidURLError):
        url_from_input(text)


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        ("next.html", "https://example.com/dir/next.html"),
        ("../up", "https://example.com/up"),
        ("/root", "https://example.com/root"),
        ("?q=1", "https://example.com/dir/page.html?q=1"),
        ("#top", "https://example.com/dir/page.html#top"),
        ("//other.example/", "https://other.example/"),
        (" http://a.example/ ", "http://a.example/"),
    ],
)
def test_resolve_link(href, expected):
    assert resolve_link(BASE, href) == expected


def test_obfuscated_scheme_is_rejected():
    with pytest.raises(InvalidURLError):
        resolve_link(BASE, "java\nscript:alert(1)")
    with pytest.raises(InvalidURLError):
        normalize_url("example.com")


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1", 1), (" 12 ", 12), ("３", 3), ("0", 0), ("9" * 5000, 0),
     ("1.1", None), ("-1", None), ("", None), ("example.com", None)],
)  # fmt: skip
def test_link_number_from_input(text, expected):
    assert link_number_from_input(text) == expected


def test_same_page_link():
    assert is_same_page_link(BASE, BASE + "#a")
    assert is_same_page_link(BASE + "#a", BASE + "#b")
    assert not is_same_page_link(BASE, BASE)
    assert not is_same_page_link(BASE, "https://example.com/other#a")
    assert not is_same_page_link(BASE, BASE + "?q=1#a")


# 履歴


def test_history_moves_and_branches():
    history = History()
    assert history.current is None
    assert all(
        history.target(n) is None for n in (Navigation.BACK, Navigation.FORWARD, Navigation.RELOAD)
    )
    for url in "abc":
        history.commit(Navigation.VISIT, url)
    assert history.target(Navigation.BACK) == "b"
    assert history.current == "c"  # target()だけでは動かない
    history.commit(Navigation.BACK, "b")
    assert history.target(Navigation.FORWARD) == "c"
    history.commit(Navigation.VISIT, "d")
    assert history.urls == ("a", "b", "d")
    assert history.target(Navigation.FORWARD) is None


def test_history_same_url_and_redirect():
    history = History()
    history.commit(Navigation.VISIT, "a")
    history.commit(Navigation.VISIT, "a")
    assert history.urls == ("a",)
    history.commit(Navigation.RELOAD, "a2")
    assert history.urls == ("a2",)
    with pytest.raises(ValueError):
        history.commit(Navigation.BACK, "x")


# HTML


def test_link_stays_inside_sentence():
    page = parse_html('<p>詳しくは<a href="a.html">説明</a>を\n 読む。<a href="/b">次</a></p>', BASE)
    assert len(page.blocks) == 1
    assert page.blocks[0].spans == (
        Span("詳しくは"), Span("[1]説明", 1), Span("を 読む。"), Span("[2]次", 2),
    )  # fmt: skip
    assert page.links == ("https://example.com/dir/a.html", "https://example.com/b")
    assert page.link_url(2) == "https://example.com/b"
    assert page.link_url(0) is None
    assert page.link_url(3) is None


def test_link_edge_cases():
    # 開けないリンク、hrefなし、中身なしには番号を付けない
    html = (
        '<a href="mailto:a@example.com">メール</a> <a href="javascript:x()">JS</a> '
        '<a name="n">印</a> <a href="/empty"></a><a href="/ok">可</a>'
    )
    assert texts(html) == ["メール JS 印 [1]可"]
    assert texts('a<a href="/x"> b</a>') == ["a [1]b"]
    assert texts('<a href="/x">一<a href="/y">二') == ["[1]一[2]二"]
    assert texts('<a href="/x" aria-label="検索"></a>') == ["[1]検索"]


def test_link_containing_blocks_has_one_number():
    page = parse_html('<a href="/x"><h2>題</h2><p>文</p></a>後', BASE)
    assert [b.spans for b in page.blocks] == [(Span("[1]題", 1),), (Span("文", 1),), (Span("後"),)]


def test_blocks_and_kinds():
    page = parse_html("<h1>見<em>出</em>し</h1><p>一<br>二<p>三<ul><li>四<li><p>五</ul>六", BASE)
    assert [(b.kind, b.text) for b in page.blocks] == [
        (BlockKind.HEADING, "見出し"),
        (BlockKind.TEXT, "一\n二"),
        (BlockKind.TEXT, "三"),
        (BlockKind.LIST_ITEM, "四"),
        (BlockKind.LIST_ITEM, "五"),
        (BlockKind.TEXT, "六"),
    ]


def test_pre_keeps_whitespace():
    page = parse_html("<pre>\n  a\n    b  c\n</pre>", BASE)
    assert page.blocks[0].kind is BlockKind.PREFORMATTED
    assert page.blocks[0].text == "  a\n    b  c"


def test_hidden_content():
    html = (
        "<title>題 &amp; 名</title><style>p{}</style>前"
        "<script>if (a<b) '<p>x</p>'</script><template><p>y</p><script>z</script></template>後"
        "<svg><title>図</title></svg><script src=x />w</script>末"
    )
    page = parse_html(html, BASE)
    assert page.title == "題 & 名"
    assert "".join(b.text for b in page.blocks) == "前後末"


def test_images():
    assert texts('<p>前<img alt="青い 空">後</p>') == ["前[画像: 青い 空]後"]
    assert texts('<img src="a.png">') == ["[画像]"]
    assert texts('a<img alt="">b') == ["ab"]
    assert texts('<a href="/x"><img alt="家"></a>') == ["[1][画像: 家]"]
    assert texts('<a href="/x"><img alt=""></a>') == ["[1][画像]"]


def test_base_href():
    page = parse_html('<base href="/other/"><a href="a">x</a>', BASE)
    assert page.links == ("https://example.com/other/a",)
    page = parse_html('<base href="file:///etc/"><a href="a">x</a>', BASE)
    assert page.links == ("https://example.com/dir/a",)


@pytest.mark.parametrize("html", ["", "<", "<p", "</p></a></pre>", "<!-- x", "<![if x]>", "&#xD800;", "<a href>"])
def test_broken_html_does_not_raise(html):
    parse_html(html, BASE)


def test_plain_text():
    page = parse_plain_text("<b>a</b>\r\n  b\x1b[0m\n", BASE)
    assert [b.text for b in page.blocks] == ["<b>a</b>\n  b[0m"]
    assert parse_plain_text(" \n", BASE).blocks == ()


# 文字コード


@pytest.mark.parametrize(
    ("body", "header", "expected"),
    [
        ("日本".encode(), None, "日本"),
        ("日本①".encode("cp932"), "Shift_JIS", "日本①"),
        ("日本".encode("euc_jp"), "euc-jp", "日本"),
        ("日本".encode(), "unknown-charset", "日本"),
        ("日本".encode(), "base64", "日本"),
        ("日本".encode("utf-8-sig"), "shift_jis", "日本"),
        ("日本".encode("utf-16"), None, "日本"),
        (b"a\xff", "utf-8", "a\ufffd"),
    ],
)
def test_decode_body(body, header, expected):
    assert decode_body(body, header) == expected


def test_decode_body_uses_meta():
    for meta in ('<meta charset="shift_jis">',
                 '<meta http-equiv="Content-Type" content="text/html; charset=Shift_JIS">'):  # fmt: skip
        html = meta + "日本"
        assert decode_body(html.encode("cp932")) == html
    assert decode_body('<meta charset="utf-16">日本'.encode()).endswith("日本")
