"""EPUB 正文顺序的唯一入口：按 spine，不按 manifest。

规范依据：EPUB 3.3 §5.7 —— `spine` 元素定义**默认阅读顺序**（default reading order）；
`manifest` 只是"包里有这些文件"的清单，顺序没有语义。

后果提醒：入库切块与阅读区都必须走这里。两边各自遍历 manifest 时，
页码（=第几个正文文档）会和原文视图错位，引用也会指到错误的章。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ebooklib import ITEM_DOCUMENT, epub

logger = logging.getLogger(__name__)

_NON_LINEAR = {"no", "false", "0"}


def _is_navigation(item: Any) -> bool:
    """EPUB3 的 nav 文档会出现在 spine 里，但它不是正文。"""
    properties = getattr(item, "properties", None) or []
    return "nav" in properties


def _spine_entries(book: Any) -> list[tuple[str, str]]:
    """把 ebooklib 的 spine 归一成 [(idref, linear)]，兼容 tuple / 裸字符串两种形态。"""
    entries: list[tuple[str, str]] = []
    for entry in getattr(book, "spine", None) or []:
        if isinstance(entry, (tuple, list)):
            idref = str(entry[0]) if entry else ""
            linear = str(entry[1]) if len(entry) > 1 else "yes"
        else:
            idref, linear = str(entry), "yes"
        if idref:
            entries.append((idref, linear))
    return entries


def ordered_documents(book: Any) -> list[Any]:
    """按 spine 顺序返回正文文档（跳过 linear="no" 与 nav）。"""
    ordered: list[Any] = []
    seen: set[int] = set()
    for idref, linear in _spine_entries(book):
        if str(linear).strip().lower() in _NON_LINEAR:
            continue
        item = book.get_item_with_id(idref)
        if item is None or item.get_type() != ITEM_DOCUMENT or _is_navigation(item):
            continue
        if id(item) in seen:
            continue
        seen.add(id(item))
        ordered.append(item)

    if ordered:
        return ordered

    # 少数文件没有可用 spine（损坏或非标准打包）。退回清单顺序，但留下痕迹，
    # 免得"顺序又错了"变成静默失败。
    logger.warning("EPUB 没有可用 spine，退回 manifest 顺序：%s", getattr(book, "file_name", "?"))
    return [item for item in book.get_items_of_type(ITEM_DOCUMENT) if not _is_navigation(item)]


def read_ordered_documents(path: str | Path) -> list[Any]:
    """读一个 EPUB 文件并按 spine 给出正文文档。"""
    book = epub.read_epub(str(path))
    return ordered_documents(book)