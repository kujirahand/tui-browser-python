import time

import pytest

from tui_browser.browser_core import (
    BlockKind,
    History,
    InvalidURLError,
    Navigation,
    Nest,
    Span,
    decode_body,
    is_same_page_link,
    link_number_from_input,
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
