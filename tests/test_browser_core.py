import time
from dataclasses import replace

import pytest

from tui_browser.browser_core import (
    BlockKind,
    Form,
    FormField,
    History,
    InvalidURLError,
    Navigation,
    Nest,
    Span,
    build_form_request,
    decode_body,
    form_data,
    format_field_text,
    is_same_page_link,
    link_number_from_input,
    meta_refresh_url,
    normalize_url,
    parse_html,
    parse_plain_text,
    remove_control_chars,
    resolve_link,
    search_url,
    url_from_input,
)

BASE = "https://example.com/dir/page.html"


def texts(html: str) -> list[str]:
    return [block.text for block in parse_html(html, BASE).blocks]


# meta refresh


def refresh(content: str, attr: str = "http-equiv") -> str:
    return f'<meta {attr}="refresh" content="{content}">'


@pytest.mark.parametrize(
    "content",
    [
        "0;url=/next",
        "0; URL=/next",
        "0 ; Url = /next",
        "0;url='/next'",
        "0;url=&quot;/next&quot;",
        "0;'/next'",
        "0;/next",
        "  0.0 ;  url=/next  ",
    ],
)
def test_meta_refresh_url_accepts_variants(content):
    assert meta_refresh_url(refresh(content), BASE) == "https://example.com/next"


def test_meta_refresh_url_resolves_relative_and_absolute():
    assert meta_refresh_url(refresh("0;url=other.html"), BASE) == "https://example.com/dir/other.html"
    assert meta_refresh_url(refresh("0;url=https://other.example/x"), BASE) == "https://other.example/x"


def test_meta_refresh_url_http_equiv_is_case_insensitive():
    html = '<META HTTP-EQUIV="REFRESH" CONTENT="0;URL=/next">'
    assert meta_refresh_url(html, BASE) == "https://example.com/next"


def test_meta_refresh_url_inside_noscript():
    html = (
        "<html><head></head><body>"
        '<script>window.parent.location.replace("https://a.example/");</script>'
        "<noscript><META http-equiv='refresh' content=\"0;URL=https://ja.wikipedia.org/wiki/X\"></noscript>"
        "</body></html>"
    )
    assert meta_refresh_url(html, BASE) == "https://ja.wikipedia.org/wiki/X"


def test_meta_refresh_url_returns_none_when_unusable():
    assert meta_refresh_url("<p>no meta</p>", BASE) is None
    assert meta_refresh_url(refresh("0"), BASE) is None  # url-partなし
    assert meta_refresh_url(refresh("0;"), BASE) is None
    assert meta_refresh_url(refresh("0;url="), BASE) is None
    assert meta_refresh_url(refresh("soon;url=/next"), BASE) is None  # delayを解釈できない
    assert meta_refresh_url(refresh("5;url=/next"), BASE) is None  # 遅延あり
    assert meta_refresh_url(refresh("0;url=javascript:alert(1)"), BASE) is None
    assert meta_refresh_url('<meta name="refresh" content="0;url=/next">', BASE) is None
    assert meta_refresh_url('<meta http-equiv="content-type" content="0;url=/next">', BASE) is None


def test_meta_refresh_url_ignores_self_reference():
    assert meta_refresh_url(refresh(f"0;url={BASE}"), BASE) is None
    assert meta_refresh_url(refresh("0;url=#top"), BASE) is None
    assert meta_refresh_url(refresh("0;url=page.html"), BASE) is None


def test_meta_refresh_url_ignores_template():
    inner = refresh("0;url=/next")
    assert meta_refresh_url(f"<template>{inner}</template>", BASE) is None
    assert meta_refresh_url(f"<template><template>{inner}</template>{inner}</template>", BASE) is None
    # templateの後ろにある通常のrefreshは拾える
    html = f"<template>{inner}</template>" + refresh("0;url=/after")
    assert meta_refresh_url(html, BASE) == "https://example.com/after"


@pytest.mark.parametrize(
    ("target", "base"),
    [
        ("https://example.com:443/#top", "https://example.com/"),
        ("http://example.com:80/", "http://example.com/"),
        ("https://example.com/", "https://example.com:443/"),
        ("https://[::1]:443/", "https://[::1]/"),
    ],
)
def test_meta_refresh_url_ignores_default_port_self_reference(target, base):
    assert meta_refresh_url(refresh(f"0;url={target}"), base) is None


def test_meta_refresh_url_keeps_non_default_port():
    assert meta_refresh_url(refresh("0;url=https://example.com:8443/"), "https://example.com/") == (
        "https://example.com:8443/"
    )
    assert meta_refresh_url(refresh("0;url=http://example.com:443/"), "http://example.com/") == (
        "http://example.com:443/"
    )


def test_meta_refresh_url_underflowing_delay_is_not_zero():
    assert meta_refresh_url(refresh("0." + "0" * 330 + "1;url=/next"), BASE) is None
    assert meta_refresh_url(refresh(".0;url=/next"), BASE) == "https://example.com/next"
    assert meta_refresh_url(refresh("0.5;url=/next"), BASE) is None


def test_meta_refresh_url_skips_invalid_and_uses_first_valid():
    html = refresh("0;url=javascript:x") + refresh("5;url=/slow") + refresh("0;url=/first") + refresh("0;url=/second")
    assert meta_refresh_url(html, BASE) == "https://example.com/first"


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
    ("text", "query"),
    [
        ("python チュートリアル", "python+%E3%83%81%E3%83%A5%E3%83%BC%E3%83%88%E3%83%AA%E3%82%A2%E3%83%AB"),
        ("python tutorial", "python+tutorial"),
        ("プログラミング", "%E3%83%97%E3%83%AD%E3%82%B0%E3%83%A9%E3%83%9F%E3%83%B3%E3%82%B0"),
        ("python", "python"),
        ("c++ 入門", "c%2B%2B+%E5%85%A5%E9%96%80"),
    ],
)  # fmt: skip
def test_non_url_input_is_searched(text, query):
    assert url_from_input(text) == f"https://lite.duckduckgo.com/lite/?q={query}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("example.com/a?b=c", "https://example.com/a?b=c"),
        ("localhost:8000", "https://localhost:8000/"),
        ("localhost", "https://localhost/"),
        ("[::1]", "https://[::1]/"),
        ("[::1]:80", "https://[::1]:80/"),
        ("example.com", "https://example.com/"),
        ("example.com/日本", "https://example.com/%E6%97%A5%E6%9C%AC"),
        ("日本語.jp", "https://xn--wgv71a119e.jp/"),
        ("example。com", "https://example.com/"),
        ("example.com/a b", "https://example.com/a%20b"),
        ("example.com/?q=hello world", "https://example.com/?q=hello%20world"),
        ("localhost/my file", "https://localhost/my%20file"),
        ("a/b/c", "https://a/b/c"),
        ("intranet/private", "https://intranet/private"),
    ],
)
def test_url_like_input_is_not_searched(text, expected):
    assert url_from_input(text) == expected


def test_search_url():
    assert search_url(" a b&c ") == "https://lite.duckduckgo.com/lite/?q=a+b%26c"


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
        Span("詳しくは"), Span("[01]説明", 1), Span("を 読む。"), Span("[02]次", 2),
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
    assert texts(html) == ["メール JS 印 [01]可"]
    assert texts('a<a href="/x"> b</a>') == ["a [01]b"]
    assert texts('<a href="/x">一<a href="/y">二') == ["[01]一[02]二"]
    assert texts('<a href="/x" aria-label="検索"></a>') == ["[01]検索"]


def test_link_containing_blocks_has_one_number():
    page = parse_html('<a href="/x"><h2>題</h2><p>文</p></a>後', BASE)
    assert [b.spans for b in page.blocks] == [(Span("[01]題", 1),), (Span("文", 1),), (Span("後"),)]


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
    assert texts('<a href="/x"><img alt="家"></a>') == ["[01][画像: 家]"]
    assert texts('<a href="/x"><img alt=""></a>') == ["[01][画像]"]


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


# 本文の抽出


def main_texts(html: str) -> list[str] | None:
    main = parse_html(html, BASE).main
    return None if main is None else [block.text for block in main.blocks]


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ("<article>記事</article><div role=main>役割</div><main>主</main>外", ["主"]),
        ("<article>記事</article><div role=main>役割</div>外", ["役割"]),
        ("外<article>一<article>内</article></article><article>二</article>", ["一", "内", "二"]),
        ("<aside><article>関連</article></aside><article>記事</article>", ["記事"]),
        ("<body><nav>メニュー</nav><p>本文</p><footer>下</footer></body>", ["本文"]),
        ("<main></main><article>記事</article>", ["記事"]),  # 空のmainは飛ばす
        ("<nav>メニューだけ</nav>", None),
        ("", None),
    ],
)
def test_main_content_priority(html, expected):
    assert main_texts(html) == expected


def test_non_content_is_removed_but_header_headings_stay():
    html = (
        "<main><nav>N</nav><header><p>日付</p><div><h1>題名</h1></div><nav><h2>目次</h2></nav></header>"
        "<p>本文</p><section><header><h2>節</h2>著者</header>文</section>"
        "<aside><h2>広告</h2></aside><footer>F</footer></main>"
    )
    page = parse_html(html, BASE)
    assert [b.text for b in page.main.blocks] == ["題名", "本文", "節", "文"]
    assert {"N", "日付", "目次", "広告", "F"} <= {b.text for b in page.blocks}


def test_links_are_renumbered_in_each_view():
    page = parse_html('<nav><a href="/m">M</a></nav><main><a href="/x">X</a></main>', BASE)
    assert [b.text for b in page.blocks] == ["[01]M", "[02]X"]
    assert [b.text for b in page.main.blocks] == ["[01]X"]
    assert page.main.links == ("https://example.com/x",)


def test_anchors():
    html = (
        '<nav id="menu">M</nav><main><p>一<p id="二">二<a name="old"></a><h2><span id="s">三</span></h2>'
        '<table><tr id="row"><td>a<td>b</table><div id="end"></div></main>'
    )
    page = parse_html(html, BASE)
    assert dict(page.main.anchors) == {"二": 1, "old": 1, "s": 2, "row": 3, "end": 3}
    assert page.main.find_anchor("%E4%BA%8C") == 1
    assert page.main.find_anchor("menu") is None
    assert page.find_anchor("menu") == 0
    assert page.find_anchor("top") == 0


# 文章の構造


def test_heading_levels():
    page = parse_html("".join(f"<h{n}>x</h{n}>" for n in range(1, 7)), BASE)
    assert [b.level for b in page.blocks] == [1, 2, 3, 4, 5, 6]


def test_nested_lists_and_quotes():
    html = (
        "<ul><li>a<ol start=3><li>b<li value=7>c<li>d</ol><li><p>e<p>f</ul>"
        "<blockquote>q<ul><li>g</ul></blockquote>後"
    )
    L, Q = Nest.LIST, Nest.QUOTE
    item, text = BlockKind.LIST_ITEM, BlockKind.TEXT
    assert [(b.text, b.kind, b.number, b.nest) for b in parse_html(html, BASE).blocks] == [
        ("a", item, None, (L,)),
        ("b", item, 3, (L, L)),
        ("c", item, 7, (L, L)),
        ("d", item, 8, (L, L)),
        ("e", item, None, (L,)),
        ("f", text, None, (L,)),
        ("q", text, None, (Q,)),
        ("g", item, None, (Q, L)),
        ("後", text, None, ()),
    ]


def test_pre_with_markup_stays_one_block():
    html = "<pre><div>a  <b>b</b></div><div>  c</div>\n\n<a href=/x>d</a></pre>"
    [block] = parse_html(html, BASE).blocks
    assert block.text == "a  b\n  c\n\n\n[01]d"


def test_misnested_tags_keep_structure():
    # 装飾の</b>で、中のdivやmainまで閉じない
    assert main_texts("<main><b><div>一</b>二</div>三</main>外") == ["一二", "三"]
    assert texts("<a href=/x><h2>題</a></h2>文") == ["[01]題", "文"]


# 表


def table_of(html: str):
    [block] = [b for b in parse_html(html, BASE).blocks if b.table]
    return block.table


def test_table_cells_and_header():
    table = table_of(
        "<table><thead><tr><th>名<th>値<tbody><tr><td><p>a</p><p>b</p><td><a href=/x>c</a><br>d</table>"
    )
    assert table.header_rows == 1
    assert [[c.text for c in row] for row in table.rows] == [["名", "値"], ["a b", "[01]c d"]]


def test_table_spans():
    table = table_of(
        "<table><tr><td rowspan=2>a<td colspan=2>b<tr><td>c<td>d<tr><td>e<td>f<td>g</table>"
    )
    assert table.header_rows == 0
    assert [[(c.column, c.text, c.colspan, c.repeated) for c in row] for row in table.rows] == [
        [(0, "a", 1, False), (1, "b", 2, False)],
        [(0, "a", 1, True), (1, "c", 1, False), (2, "d", 1, False)],
        [(0, "e", 1, False), (1, "f", 1, False), (2, "g", 1, False)],
    ]


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ("<table role=presentation><tr><td>a<td>b</table>", ["a", "b"]),
        ("<table><tr><td>a<tr><td>b</table>", ["a", "b"]),
        ("<table><tr><td>1<td><pre>x\n  y</pre></table>", ["1", "x\n  y"]),
    ],
)
def test_layout_table_becomes_text(html, expected):
    page = parse_html(html, BASE)
    assert [b.text for b in page.blocks] == expected
    assert all(b.table is None for b in page.blocks)


def test_nested_table_keeps_only_inner_data_table():
    page = parse_html("<table><tr><td>左<td><table><tr><th>k<th>v<tr><td>1<td>2</table></table>", BASE)
    assert [b.kind for b in page.blocks] == [BlockKind.TEXT, BlockKind.TABLE]
    assert page.blocks[1].text == "k v\n1 2"


def test_rowspan_does_not_multiply_cells_without_limit():
    # 200列のrowspanが2万行続くと、そのままでは400万個のセルになる
    html = "<table><tr>" + "<td rowspan=0>b" * 200 + "<tr><td>a" * 20_000 + "</table>"
    table = table_of(html)
    assert len(table.rows) == 20_001
    assert sum(len(row) for row in table.rows) < 100_000


@pytest.mark.parametrize(
    "html",
    [
        "<div>" * 50_000 + "x" + "</div>" * 50_000,
        "<ul><li>" * 5_000 + "x",
        "<table><tr><td>" * 5_000 + "x",
        "<table>" + "<tr><td rowspan=99999 colspan=99999>x" * 2_000,
        "<table><tr><td>a<td rowspan=0>b<td colspan=-1>c<tr><td>d</table>x",
        "<pre>" + "<span>x</span>\n" * 50_000,
        "<tr><td>x</td></tr></table>",
    ],
)
def test_extreme_html_finishes(html):
    assert "x" in "".join(block.text for block in parse_html(html, BASE).blocks)


@pytest.mark.parametrize("piece", ["<!--", "<a ", '<a b="'])
def test_unclosed_markup_finishes_quickly(piece):
    # 古いPython(3.13.3など)のhtml.parserでは、長さの2乗以上の時間がかかる
    html = piece * (100_000 // len(piece))
    start = time.perf_counter()
    parse_html(html, BASE)
    assert time.perf_counter() - start < 5


# 画像


def test_images_keep_url_and_link():
    html = '<p>前<a href="/x"><img src="a.png" alt="家">後</a><img src="a.png"><img alt="" src="b.png"></p>'
    [block] = parse_html(html, BASE).blocks
    a = "https://example.com/dir/a.png"
    assert block.spans == (
        Span("前"),
        Span("[01][画像: 家]", 1, a),
        Span("後", 1),
        Span("[画像]", None, a),
    )
    assert block.images == (a, a)


def test_repeated_images_are_all_kept():
    html = '<p><img src="/a"><img src="/b"><img src="/a"><img src="/a"></p>'
    [block] = parse_html(html, BASE).blocks
    assert [url[-1] for url in block.images] == ["a", "b", "a", "a"]


@pytest.mark.parametrize(
    ("attrs", "expected"),
    [
        ('src="data:image/gif;base64,R0" data-src="/real.png"', ("https://example.com/real.png",)),
        ('src="data:image/gif;base64,R0"', ()),
        ('src="file:///etc/passwd"', ()),
        ('src=""', ()),
        ("", ()),
    ],
)
def test_image_url(attrs, expected):
    [block] = parse_html(f"<img {attrs}>", BASE).blocks
    assert block.text == "[画像]"
    assert block.images == expected


def test_images_in_table():
    html = '<table><tr><td rowspan=2><img src="/a.png"><td>x<tr><td><img src="/b.png"></table>'
    [block] = parse_html(html, BASE).blocks
    assert block.images == ("https://example.com/a.png", "https://example.com/b.png")


# フォーム


def form_of(html: str, url: str = BASE) -> tuple:
    page = parse_html(html, url)
    [form] = page.forms
    return page, form


def test_form_fields_are_parsed():
    html = (
        '<form action="/search" method="POST"><p>名前 <input name="q" value="猫">'
        '<input type="Password" name="pw" value="abc"><input type="hidden" name="t" value="1">'
        '<input type="checkbox" name="c" checked><input type="radio" name="r" value="a">'
        '<textarea name="m">\n一行目\n二行目</textarea>'
        '<button>送る</button><button type="reset">戻す</button>'
        '<input type="submit" value="検索"><input type="file" name="f"></p></form>'
    )
    page, form = form_of(html)
    assert form.action == "https://example.com/search"
    assert form.method == "post"
    assert form.enctype == "application/x-www-form-urlencoded"
    assert form.fields == (
        FormField("q", "text", "猫"),
        FormField("pw", "password", "abc"),
        FormField("t", "hidden", "1"),
        FormField("c", "checkbox", "on", checked=True),
        FormField("r", "radio", "a"),
        FormField("m", "textarea", "一行目\n二行目"),
        FormField("", "submit", "", label="送る"),
        FormField("", "reset", "", label="戻す"),
        FormField("", "submit", "検索", label="検索"),
        FormField("f", "file", ""),
    )
    [block] = page.blocks
    forms = [span for span in block.spans if span.form is not None]
    # hiddenは表示しないので、番号も付かない
    assert [span.form for span in forms] == list(range(1, 10))
    assert [span.text for span in forms] == [
        "[F1]q: 猫",
        "[F2]pw: ●●●",
        "[F3][x] c",
        "[F4](○) r",
        "[F5]m: 一行目↵二行目",  # 改行は1行で表示する
        "[F6][送る]",
        "[F7][戻す]",
        "[F8][検索]",
        "[F9]f: (ファイルは未対応)",
    ]
    assert block.text.startswith("名前 [F1]q: 猫 [F2]")
    assert page.form_location(1) == (0, 0)
    assert page.form_location(3) == (0, 3)  # hiddenを飛ばす
    assert page.form_location(10) is None
    assert page.form_location(0) is None


@pytest.mark.parametrize(
    ("attrs", "action", "method"),
    [
        ("", "https://example.com/dir/page.html?x=1", "get"),
        ('action=" " method="put"', "https://example.com/dir/page.html?x=1", "get"),
        ('action="next#top" method="get"', "https://example.com/dir/next#top", "get"),
        ('action="javascript:void(0)"', "", "get"),
    ],
)
def test_form_action_and_method(attrs, action, method):
    _, form = form_of(f"<form {attrs}><input name=a></form>", BASE + "?x=1#frag")
    assert (form.action, form.method) == (action, method)


def test_select_defaults():
    html = (
        "<form><select name=a><option>  一  </option><option value=2>二</select>"
        "<select name=b><option value=1>一<option value=2 selected>二<option value=3>三</select>"
        "<select name=c multiple><option selected>x<option>y<option selected>z</select>"
        "<select name=d></select></form>"
    )
    page, form = form_of(html)
    a, b, c, d = form.fields
    assert (a.value, a.options) == ("一", (("一", "一"), ("2", "二")))
    assert b.value == "2"
    assert c.multiple and c.selected == ("x", "z")
    assert [format_field_text(field, i + 1) for i, field in enumerate(form.fields)] == [
        "[F1]a: 一",
        "[F2]b: 二",
        "[F3]c: x,z",
        "[F4]d: ____",
    ]
    assert page.blocks[0].text == "[F1]a: 一 [F2]b: 二 [F3]c: x,z [F4]d: ____"


def test_controls_outside_form_are_plain():
    page = parse_html("<p>前<button>押す</button><select><option>甲</select>後</p>", BASE)
    assert page.forms == ()
    assert page.blocks[0].text == "前押す 甲後"
    assert all(span.form is None for span in page.blocks[0].spans)


def test_nested_form_belongs_to_outer():
    html = (
        '<form action="/a"><input name=x><form action="/b"><input name=y></form>'
        "<input name=z></form><form action=/c><input name=w></form>"
    )
    page = parse_html(html, BASE)
    assert [form.action for form in page.forms] == ["https://example.com/a", "https://example.com/c"]
    # 内側の<form>は無視され、最初の</form>で外側のformが閉じる。zはどのformにも属さない
    assert [field.name for field in page.forms[0].fields] == ["x", "y"]
    assert [field.name for form in page.forms for field in form.fields] == ["x", "y", "w"]


def test_main_view_has_its_own_forms():
    html = (
        '<nav><form action="/s"><input name=q></form></nav>'
        '<main><p>本文</p><form action="/c" method=post><input name=body></form></main>'
    )
    page = parse_html(html, BASE)
    assert [form.action for form in page.forms] == ["https://example.com/s", "https://example.com/c"]
    assert [form.action for form in page.main.forms] == ["https://example.com/c"]
    assert page.main.blocks[1].text == "[F1]body: ____"
    assert page.form_location(2) == (1, 0)
    assert page.main.form_location(1) == (0, 0)
    # 表示の範囲が変わっても、同じ欄は同じキーになる
    assert page.form_field_key(1, 0) == page.main.form_field_key(0, 0)


def test_form_around_main_is_kept():
    html = '<form action="/all" method=post><nav>メニュー</nav><main><input name=q></main></form>'
    page = parse_html(html, BASE)
    assert page.main.forms == (
        Form("https://example.com/all", "post", fields=(FormField("q"),)),
    )
    assert page.main.blocks[0].spans == (Span("[F1]q: ____", form=1),)


def test_form_field_key_uses_positions():
    page = parse_html("<form><input name=a><input name=b><input name=a></form>", BASE)
    assert page.form_ids == (0,)
    assert page.form_field_key(0, 2) == (0, 2)
    assert page.form_field_key(0, 1) == (0, 1)


def test_same_forms_have_separate_keys():
    # action、method、nameが同じでも、別のformの欄は別のキーになる
    html = (
        '<main><form action="/a" method=post><input name=q></form>'
        '<form action="/a" method=post><input type=password name=q></form></main>'
    )
    page = parse_html(html, BASE)
    main = page.main
    assert main.form_ids == (0, 1)
    assert main.form_field_key(0, 0) != main.form_field_key(1, 0)
    assert main.form_field_key(1, 0) == page.form_field_key(1, 0)
    assert main.forms[1].fields[0].type == "password"


def test_main_form_includes_fields_outside_main():
    html = (
        '<form action="/p" method=post><input type=hidden name=csrf value=tok>'
        "<nav><input name=menu value=m></nav><main><p>本文</p><input name=q>"
        '<input type=checkbox name=c checked></main><input type=hidden name=after value=1></form>'
    )
    page = parse_html(html, BASE)
    main = page.main
    assert main.forms == page.forms
    assert main.form_ids == (0,)
    # 番号は本文の中だけに付くが、欄の位置はページ全体のformの中を指す
    assert main.field_locations == ((0, 2), (0, 3))
    assert main.form_field_key(0, 2) == page.form_field_key(*page.form_location(2))
    _, _, body = build_form_request(BASE, main.forms[0], {2: "猫"})
    assert body == b"csrf=tok&menu=m&q=%E7%8C%AB&c=on&after=1"


def test_main_forms_are_matched_in_order():
    # 本文の外に、action、methodが同じで欄の違うformがあっても、正しいformに対応付ける
    html = (
        '<nav><form action="/s"><input name=other></form></nav>'
        '<main><form action="/s"><input name=q></form></main>'
    )
    page = parse_html(html, BASE)
    assert page.main.form_ids == (1,)
    assert page.main.forms[0] == page.forms[1]


def test_main_forms_are_matched_by_element():
    # 本文の外に、action、method、欄名が同じでhiddenの値だけが違うformがあっても、
    # 本文のformのhiddenを送る
    html = (
        '<nav><form action="/s" method=post><input type=hidden name=t value=nav>'
        "<input name=q></form></nav>"
        '<main><p>本文</p><form action="/s" method=post><input type=hidden name=t value=main>'
        "<input name=q></form></main>"
    )
    page = parse_html(html, BASE)
    main = page.main
    assert main.form_ids == (1,)
    assert main.field_locations == ((0, 1),)
    _, _, body = build_form_request(BASE, main.forms[0], {1: "猫"})
    assert body == b"t=main&q=%E7%8C%AB"


def test_main_fields_are_matched_by_element():
    # 同じformの中で、本文の前と本文の中に同じ属性の欄があっても、本文の中の欄に対応付ける
    html = (
        '<form action="/s"><nav><input name=q></nav>'
        "<main><p>本文</p><input name=q></main></form>"
    )
    page = parse_html(html, BASE)
    main = page.main
    assert main.form_ids == (0,)
    assert main.field_locations == ((0, 1),)
    assert main.form_field_key(*main.form_location(1)) == page.form_field_key(*page.form_location(2))
    url, _, _ = build_form_request(BASE, main.forms[0], {1: "x"})
    assert url == "https://example.com/s?q=&q=x"


def test_number_of_form_fields_is_limited():
    page = parse_html("<form>" + "<input name=a>" * 600 + "</form>", BASE)
    assert len(page.forms[0].fields) == 500
    assert len(page.field_locations) == 500
    assert page.forms[0].incomplete


def test_number_of_options_is_limited():
    page = parse_html("<form><select name=s>" + "<option>x" * 1100 + "</select></form>", BASE)
    assert len(page.forms[0].fields[0].options) == 1000
    assert page.forms[0].incomplete
    assert not parse_html("<form><input name=a></form>", BASE).forms[0].incomplete


def test_form_fields_in_table():
    page = parse_html("<form><table><tr><th>名前<td><input name=n></table></form>", BASE)
    [block] = page.blocks
    assert block.table.rows[0][1].spans == (Span("[F1]n: ____", form=1),)


@pytest.mark.parametrize(
    ("field", "value", "checked", "expected"),
    [
        (FormField("q"), None, None, "[F3]q: ____"),
        (FormField("q", value="a"), "b", None, "[F3]q: b"),
        (FormField("", "search"), None, None, "[F3]search: ____"),
        (FormField("p", "password", "secret"), None, None, "[F3]p: ●●●●●●"),
        (FormField("p", "password", "secret"), "", None, "[F3]p: ____"),
        (FormField("c", "checkbox"), None, True, "[F3][x] c"),
        (FormField("c", "checkbox", checked=True), None, False, "[F3][ ] c"),
        (FormField("r", "radio"), None, True, "[F3](●) r"),
        (FormField("s", "select", "1", options=(("1", "一"), ("2", "二"))), "2", None, "[F3]s: 二"),
        (FormField("", "submit"), None, None, "[F3][送信]"),
        (FormField("", "submit", "行く"), None, None, "[F3][行く]"),
        (FormField("", "button"), None, None, "[F3][button]"),
        (FormField("q", value="a\x1b[31mb"), None, None, "[F3]q: a[31mb"),
        (FormField("h", "hidden", "x"), None, None, ""),
    ],
)
def test_format_field_text(field, value, checked, expected):
    assert format_field_text(field, 3, value, checked) == expected


def test_form_data_follows_successful_controls():
    html = (
        "<form><input name=a value=1><input name=b value=2 disabled><input value=3>"
        "<input type=checkbox name=c value=on1><input type=checkbox name=d checked>"
        "<input type=radio name=r value=x><input type=radio name=r value=y checked>"
        "<input type=hidden name=h value=hv><input type=submit name=s value=s1>"
        "<button name=s value=s2>二</button><input type=reset name=z><input type=file name=f>"
        "<input type=button name=bt value=b><textarea name=t>本文</textarea>"
        "<select name=sel><option disabled>no<option>yes</select></form>"
    )
    _, form = form_of(html)
    assert form_data(form) == [
        ("a", "1"), ("d", "on"), ("r", "y"), ("h", "hv"), ("t", "本文"), ("sel", "yes"),
    ]  # fmt: skip
    data = form_data(form, {0: "上書き", 3: True, 4: False, 5: True, 6: False}, submitter=9)
    assert data == [
        ("a", "上書き"), ("c", "on1"), ("r", "x"), ("h", "hv"), ("s", "s2"), ("t", "本文"),
        ("sel", "yes"),
    ]  # fmt: skip


def test_form_data_select():
    html = (
        "<form><select name=a><option>1<option selected>2</select>"
        "<select name=m multiple><option selected>x<option selected disabled>y<option>z</select>"
        "<select name=e multiple><option>p</select></form>"
    )
    _, form = form_of(html)
    assert form_data(form) == [("a", "2"), ("m", "x")]
    assert form_data(form, {0: "1", 1: ("y", "z")}) == [("a", "1"), ("m", "z")]


def test_build_form_request_get_replaces_query():
    html = '<form action="/find?old=1#x"><input name=q value="猫 &amp; 犬"><input name=n value=a+b></form>'
    _, form = form_of(html)
    url, method, body = build_form_request(BASE, form)
    assert url == "https://example.com/find?q=%E7%8C%AB+%26+%E7%8A%AC&n=a%2Bb"
    assert (method, body) == ("GET", None)


def test_build_form_request_post_encodes_body():
    html = '<form action="/post#x" method=post enctype="multipart/form-data"><input name=q></form>'
    _, form = form_of(html)
    assert form.enctype == "multipart/form-data"
    url, method, body = build_form_request(BASE, form, {0: "あ い&="})
    assert url == "https://example.com/post"
    assert method == "POST"
    assert body == b"q=%E3%81%82+%E3%81%84%26%3D"


def test_build_form_request_rejects_invalid_action():
    _, form = form_of('<form action="javascript:go()"><input name=q></form>')
    with pytest.raises(InvalidURLError):
        build_form_request(BASE, form)


def test_password_form_is_not_sent_by_get():
    _, form = form_of("<form action=/login><input name=u><input type=password name=p></form>")
    with pytest.raises(InvalidURLError, match="GET"):
        build_form_request(BASE, form, {1: "secret"})
    # 送信されないパスワードの欄(nameがない、disabled)なら送信できる
    for attrs in ("", "name=p disabled"):
        _, form = form_of(f"<form action=/login><input name=u><input type=password {attrs}></form>")
        assert build_form_request(BASE, form)[1] == "GET"


def test_password_form_is_not_sent_from_https_to_http():
    html = '<form action="http://example.com/login" method=post><input type=password name=p></form>'
    _, form = form_of(html)
    with pytest.raises(InvalidURLError, match="http"):
        build_form_request(BASE, form)
    # httpのページからなら送信できる
    http_page = "http://example.com/dir/page.html"
    _, form = form_of(html, http_page)
    assert build_form_request(http_page, form)[:2] == ("http://example.com/login", "POST")


def test_only_last_checked_radio_is_checked():
    html = (
        "<form><input type=radio name=r value=a checked><input type=radio name=r value=b checked>"
        "<input type=radio name=o value=c checked></form>"
    )
    page, form = form_of(html)
    assert [field.checked for field in form.fields] == [False, True, True]
    assert form_data(form) == [("r", "b"), ("o", "c")]
    assert page.blocks[0].text == "[F1](○) r [F2](●) r [F3](●) o"


def test_radio_outside_main_unchecks_main_radio():
    html = (
        "<form><main><p>本文</p><input type=radio name=r value=a checked></main>"
        "<input type=radio name=r value=b checked></form>"
    )
    page = parse_html(html, BASE)
    assert page.main.forms == page.forms
    assert page.main.blocks[1].text == "[F1](○) r"


def test_disabled_fieldset():
    html = (
        "<form><fieldset disabled><legend><input name=a></legend><legend><input name=b></legend>"
        "<input name=c><textarea name=d></textarea><select name=e><option>1</select>"
        "<button name=f>押す</button></fieldset><input name=g>"
        "<fieldset disabled><fieldset><legend><input name=h></legend></fieldset></fieldset></form>"
    )
    _, form = form_of(html)
    disabled = {field.name: field.disabled for field in form.fields}
    # 最初のlegendの中だけはdisabledにならない。入れ子のfieldsetの中は外側に従う
    assert disabled == {
        "a": False, "b": True, "c": True, "d": True, "e": True, "f": True, "g": False, "h": True,
    }  # fmt: skip
    assert form_data(form) == [("a", ""), ("g", "")]


def test_disabled_fieldset_around_main():
    html = "<form><fieldset disabled><main><p>本文</p><input name=q></main></fieldset></form>"
    page = parse_html(html, BASE)
    assert page.main.forms[0].fields[0].disabled
    assert page.main.form_ids == (0,)


def test_disabled_optgroup():
    _, form = form_of(
        "<form><select name=s><optgroup label=g disabled><option>1<option>2</optgroup>"
        "<optgroup label=h><option>3</optgroup></select></form>"
    )
    [field] = form.fields
    assert field.disabled_options == (0, 1)
    assert field.selected_options == (2,)
    assert form_data(form) == [("s", "3")]


@pytest.mark.parametrize(
    ("select", "selected_options", "data"),
    [
        # 一覧で表示するselectは、selectedがなければ何も選ばれない
        ("<select name=s size=3><option>1<option>2</select>", (), []),
        ("<select name=s size=3><option>1<option selected>2</select>", (1,), [("s", "2")]),
        ("<select name=s size=1><option>1<option>2</select>", (0,), [("s", "1")]),
        # すべてdisabledなら、何も選ばれない
        ("<select name=s><option disabled>1<option disabled>2</select>", (), []),
        # 同じ値のoptionは、位置で区別する
        ("<select name=s><option value=x>甲<option value=x selected>乙</select>", (1,), [("s", "x")]),
        ("<select name=s><option selected>1<option selected>2</select>", (1,), [("s", "2")]),
    ],
)
def test_select_selection(select, selected_options, data):
    _, form = form_of(f"<form>{select}</form>")
    [field] = form.fields
    assert field.selected_options == selected_options
    assert form_data(form) == data


def test_select_label_follows_position():
    _, form = form_of("<form><select name=s><option value=x>甲<option value=x selected>乙</select></form>")
    assert format_field_text(form.fields[0], 1) == "[F1]s: 乙"


def test_select_overrides_by_position_and_value():
    _, form = form_of(
        "<form><select name=s><option value=x>甲<option value=x>乙<option disabled>z"
        "<option>w</select></form>"
    )
    [field] = form.fields
    assert format_field_text(field, 1) == "[F1]s: 甲"
    assert format_field_text(field, 1, value=1) == "[F1]s: 乙"
    assert form_data(form, {0: 1}) == [("s", "x")]
    assert form_data(form, {0: 2}) == []  # disabledな位置は送らない
    assert form_data(form, {0: "w"}) == [("s", "w")]
    assert form_data(form, {0: "none"}) == []
    assert form_data(form, {0: (3,)}) == [("s", "w")]


def test_select_multiple_overrides():
    _, form = form_of(
        "<form><select name=m multiple><option selected>a<option disabled selected>b"
        "<option>c</select></form>"
    )
    assert form.fields[0].selected_options == (0, 1)
    assert form_data(form) == [("m", "a")]
    assert form_data(form, {0: (2, 0)}) == [("m", "a"), ("m", "c")]
    assert form_data(form, {0: ("c", "b")}) == [("m", "c")]


def test_submitter_formaction_and_formmethod():
    html = (
        '<form action="/a"><input name=q value=1>'
        '<button name=b value=x formaction="/b" formmethod=post formenctype="text/plain">B</button>'
        '<input type=submit formmethod=dialog><input type=submit formaction="javascript:x()">'
        "</form>"
    )
    _, form = form_of(html)
    b, plain, js = form.fields[1:]
    assert (b.submit_action, b.submit_method, b.submit_enctype) == (
        "https://example.com/b", "post", "text/plain",
    )  # fmt: skip
    assert (plain.submit_action, plain.submit_method) == (None, "get")
    assert js.submit_action == ""
    assert build_form_request(BASE, form, submitter=1) == (
        "https://example.com/b", "POST", b"q=1&b=x",
    )  # fmt: skip
    assert build_form_request(BASE, form, submitter=2)[:2] == ("https://example.com/a?q=1", "GET")
    assert build_form_request(BASE, form)[:2] == ("https://example.com/a?q=1", "GET")


def test_invalid_formaction_is_not_sent_to_form_action():
    # 正しくないformactionのボタンで、フォームの既定の送信先へ送ってしまわない
    _, form = form_of('<form action="/a"><input type=submit formaction="javascript:x()"></form>')
    with pytest.raises(InvalidURLError, match="formaction"):
        build_form_request(BASE, form, submitter=0)


def test_field_name_and_option_value_are_kept_raw():
    html = '<form><select name="a&#10;b"><option value="x&#10;y">項目</option></select></form>'
    _, form = form_of(html)
    assert form.fields[0].name == "a\nb"
    assert form.fields[0].options == (("x\ny", "項目"),)
    assert format_field_text(form.fields[0], 1) == "[F1]a b: 項目"  # 表示は1行のまま
    url, _, _ = build_form_request(BASE, form)
    assert url.endswith("?a%0D%0Ab=x%0D%0Ay")


def test_password_check_uses_submitter_method():
    html = '<form action="/a"><input type=password name=p><button formmethod=post>B</button></form>'
    _, form = form_of(html)
    with pytest.raises(InvalidURLError):
        build_form_request(BASE, form)
    assert build_form_request(BASE, form, {0: "s"}, submitter=1)[1:] == ("POST", b"p=s")


def test_newlines_are_sent_as_crlf():
    html = "<form method=post><textarea name=t>\n1\n2\r3\r\n4\t5</textarea><input name=v></form>"
    _, form = form_of(html)
    assert form.fields[0].value == "1\n2\r3\r\n4\t5"  # 改行とタブはそのまま持つ
    _, _, body = build_form_request(BASE, form, {1: "a\nb"})
    assert body == b"t=1%0D%0A2%0D%0A3%0D%0A4%095&v=a%0D%0Ab"
    url, _, _ = build_form_request(BASE, replace(form, method="get"), {1: "a\rb"})
    assert url.endswith("?t=1%0D%0A2%0D%0A3%0D%0A4%095&v=a%0D%0Ab")


def test_input_value_is_kept_raw():
    html = '<form><input name=a value=" x&#10;y "><input type=submit value="a&#10;b"></form>'
    _, form = form_of(html)
    assert form.fields[0].value == " x\ny "
    assert form.fields[1].value == "a\nb"
    assert format_field_text(form.fields[0], 1) == "[F1]a:  x↵y "
    assert format_field_text(form.fields[1], 2) == "[F2][ab]"


def test_button_label_includes_image_alt():
    _, form = form_of('<form><button><img src=a.png alt="検索"> する</button></form>')
    assert form.fields[0].label == "検索 する"
