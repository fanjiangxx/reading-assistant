"""HTML → 纯文本：只有块级元素换行，行内元素必须粘连。

回归的是《无职转生》标题页那种写法：`<i>无</i><i>职</i>…`。
把它拆成一字一行，既读不了，也会把切块和 BM25 词频切碎。
"""

from __future__ import annotations

from ingest_pdf import _html_to_text


def test_inline_tags_do_not_break_lines() -> None:
    html = "<p><i>无</i><i>职</i><i>转</i><i>生</i></p>"
    assert _html_to_text(html) == "无职转生"


def test_bold_inside_sentence_stays_one_line() -> None:
    html = "<p><i>～到了<b>异世界</b>就拿出<b>真本事</b>～</i></p>"
    assert _html_to_text(html) == "～到了异世界就拿出真本事～"


def test_block_paragraphs_become_separate_lines() -> None:
    html = "<div><p>第一段</p><p>第二段</p></div>"
    assert _html_to_text(html) == "第一段\n第二段"


def test_nested_blocks_do_not_duplicate_text() -> None:
    html = "<div class='a'><div class='b'><p>只应出现一次</p></div></div>"
    out = _html_to_text(html)
    assert out == "只应出现一次"
    assert out.count("只应出现一次") == 1


def test_br_forces_newline() -> None:
    assert _html_to_text("<p>上<br/>下</p>") == "上\n下"


def test_script_and_style_are_removed() -> None:
    html = "<html><head><style>p{color:red}</style></head><body><p>正文</p><script>x=1</script></body></html>"
    assert _html_to_text(html) == "正文"


def test_whitespace_inside_a_line_is_collapsed() -> None:
    assert _html_to_text("<p>甲\n   乙</p>") == "甲 乙"


def test_xml_declaration_and_comments_are_not_text() -> None:
    html = "<?xml version='1.0' encoding='utf-8'?><html><body><!-- 注 --><p>正文</p></body></html>"
    assert _html_to_text(html) == "正文"