"""EPUB 阅读顺序必须跟 spine 走，而不是 manifest（规范：EPUB 3.3 §5.7）。

这两个断言锁住的是同一件事：**页码的含义**。EPUB 没有印刷页码，
我们把"第几个正文文档"当页码；顺序一错，引用、跳转、原文视图会一起错。
"""

from __future__ import annotations

from pathlib import Path

import pytest

ebooklib = pytest.importorskip("ebooklib")
epub = pytest.importorskip("ebooklib.epub")

import book_view  # noqa: E402
from ingest_pdf import ingest_epub  # noqa: E402


def _make_epub(tmp_path: Path) -> Path:
    """造一本 manifest 顺序与 spine 顺序**故意相反**的书。"""
    book = epub.EpubBook()
    book.set_identifier("urn:uuid:finrag-order-test")
    book.set_title("顺序测试")
    book.set_language("zh")

    first = epub.EpubHtml(uid="c1", file_name="c1.xhtml", title="第一章", lang="zh")
    first.content = "<html><body><p>第一章正文：这是开头。</p></body></html>"
    second = epub.EpubHtml(uid="c2", file_name="c2.xhtml", title="第二章", lang="zh")
    second.content = "<html><body><p>第二章正文：这是结尾。</p></body></html>"

    # 先放 c2，让 manifest 顺序变成 [c2, c1]
    book.add_item(second)
    book.add_item(first)
    # spine 才是阅读顺序
    book.spine = ["c1", "c2"]
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    path = tmp_path / "order.epub"
    epub.write_epub(str(path), book)
    return path


def _page_text(chunks: list[dict], page: int) -> str:
    return "".join(c["text"] for c in chunks if c["page"] == page)


def test_fixture_manifest_order_differs_from_spine(tmp_path: Path) -> None:
    """先证明这个 fixture 真能区分两种顺序，否则后面的测试是空转。"""
    path = _make_epub(tmp_path)
    book = epub.read_epub(str(path))
    names = [item.get_name() for item in book.get_items_of_type(ebooklib.ITEM_DOCUMENT)]
    assert names, "fixture 里没有正文文档"
    assert names[0].endswith("c2.xhtml"), f"manifest 顺序没被构造成 c2 在前：{names}"


def test_epub_pages_follow_spine(tmp_path: Path) -> None:
    path = _make_epub(tmp_path)
    chunks = ingest_epub(path, doc_id="order.epub")

    assert "第一章" in _page_text(chunks, 1), f"第 1 页不是第一章：{_page_text(chunks, 1)!r}"
    assert "第二章" in _page_text(chunks, 2), f"第 2 页不是第二章：{_page_text(chunks, 2)!r}"


def test_reader_view_matches_index_order(tmp_path: Path) -> None:
    """阅读区和入库必须同源，否则原文视图和页码会错位。"""
    path = _make_epub(tmp_path)
    chunks = ingest_epub(path, doc_id="order.epub")
    view_order = [text for _, text in book_view._epub_unit_texts(path)]
    pages = sorted({c["page"] for c in chunks})

    assert len(view_order) == len(pages) == 2, (
        f"阅读区单元数 {len(view_order)} 与入库页数 {len(pages)} 不一致"
    )
    for position, page in enumerate(pages):
        head = _page_text(chunks, page)[:6]
        assert head in view_order[position], (
            f"第 {page} 页开头 {head!r} 不在阅读区第 {position + 1} 个单元里"
        )