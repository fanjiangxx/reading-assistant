"""Office 结构化补强：DOCX 复杂表格（合并单元格）+ PPTX 原生图表数据。

为什么不在 PDF 里硬抽：
- DOCX 的合并单元格（gridSpan / vMerge）在 PDF 文本层会摊平，列关系丢失；
- PPTX/Word 的原生图表在 XML 里有**精确的类目和数值**，比 OCR/猜图可靠。
做法是“只补不替换”：仍按 PDF 页切块，找到对应页后把结构文本追加到该页第一个 chunk，
chunk id 与页码都不变，引用不受影响。
"""

from __future__ import annotations

import logging
import os
import posixpath
import zipfile
from bisect import bisect_right
from collections import Counter
from heapq import merge
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET

import pymupdf

logger = logging.getLogger(__name__)

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_MAX_BLOCK = 2200
_MAX_TOTAL = 5000


def _text(el: ET.Element, tag: str) -> str:
    return "".join(t.text or "" for t in el.iter(tag)).strip()


def _clean_cell(text: str, limit: int = 60) -> str:
    s = (text or "").replace("\n", " ").replace("|", "\\|").strip()
    return s[:limit]


def _table_markdown(rows: list[list[str]]) -> str:
    width = max((len(r) for r in rows), default=0)
    if width < 2 or len(rows) < 2:
        return ""
    rows = [r + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines)[:_MAX_BLOCK]


def _docx_tables(path: Path | BytesIO) -> list[tuple[str, str]]:
    """返回 [(用于定位页面的原表文本, Markdown)]，只保留有合并/较宽的表。"""
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    result: list[tuple[str, str]] = []
    for tbl in root.iter(f"{_W}tbl"):
        rows: list[list[str]] = []
        cells = []
        has_merge = False
        for tr in tbl.findall(f"{_W}tr"):
            row: list[str] = []
            for tc in tr.findall(f"{_W}tc"):
                raw = _text(tc, f"{_W}t")
                if raw:
                    cells.append(raw)
                value = _clean_cell(raw)
                span = 1
                vmerge = None
                pr = tc.find(f"{_W}tcPr")
                if pr is not None:
                    gs = pr.find(f"{_W}gridSpan")
                    if gs is not None:
                        try:
                            span = max(1, int(gs.get(f"{_W}val") or 1))
                        except ValueError:
                            span = 1
                        has_merge = has_merge or span > 1
                    vm = pr.find(f"{_W}vMerge")
                    if vm is not None:
                        vmerge = vm.get(f"{_W}val") or "continue"
                        has_merge = True
                if vmerge == "continue" and rows and len(row) < len(rows[-1]):
                    value = rows[-1][len(row)]
                row.append(value)
                row.extend([""] * (span - 1))
            if any(row):
                rows.append(row)
        width = max((len(r) for r in rows), default=0)
        if width < 2 or len(rows) < 2:
            continue
        if not has_merge and width < 4:
            continue
        md = _table_markdown(rows)
        if not md:
            continue
        if any(len(t) >= 4 and not t.isdigit() for t in cells):
            result.append((" ".join(cells), md))
    return result


def _norm(text: str) -> str:
    return " ".join(text.split())


def _occurrences(text: str, key: str):
    pattern = f" {key} "
    start = text.find(pattern)
    while start >= 0:
        yield start, -(start + len(key)), key
        start = text.find(pattern, start + 1)


def _split_rival(key, pages, owner):
    words = key.split()
    if len(words) < 2:
        return False
    first = f" {words[0]} "
    tail = None
    for i, page in enumerate(pages):
        regions = (page,)
        if i == owner:
            left, _, right = page.partition(f" {key} ")
            regions = (left + " ", " " + right)
        if tail and any(tail in region for region in regions):
            return True
        tail = None
        if not any(first in region for region in regions):
            continue
        # The longest complete prefix leaves a suffix shared by every shorter split.
        low, high = 1, len(words)
        while high - low > 1:
            mid = (low + high) // 2
            prefix = " " + " ".join(words[:mid]) + " "
            if any(prefix in region for region in regions):
                low = mid
            else:
                high = mid
        tail = " " + " ".join(words[low:]) + " "
    return False


def _table_pages(keys, pages):
    parts = []
    ends = []
    offset = 0
    for number, page in enumerate(pages, 1):
        if part := _norm(page):
            parts.append(part)
            offset += len(part) + 1
            ends.append((offset, number))
    text = " " + " ".join(parts) + " "
    found = {}
    excluded = set()
    previous, right = None, 0
    # At a shared start the containing table must be considered first.
    for start, negative_end, key in merge(*(_occurrences(text, key) for key in keys if key)):
        end = -negative_end
        if end <= right:
            excluded.add(key)
            continue
        if start < right:
            excluded.update((previous, key))
        previous, right = key, end
        page = bisect_right(ends, start, key=lambda bound: bound[0])
        if key in found or end >= ends[page][0]:
            excluded.add(key)
        found[key] = page
    padded = [f" {part} " for part in parts]
    return {
        k: ends[i][1] for k, i in found.items()
        if k not in excluded and keys[k] == 1 and not _split_rival(k, padded, i)
    }


def _table_blocks(tables, pages):
    keys = Counter(_norm(anchor) for anchor, _ in tables)
    locations = _table_pages(keys, pages)
    blocks = {}
    for anchor, md in tables:
        if number := locations.get(_norm(anchor)):
            blocks.setdefault(number, []).append("【表格结构】\n" + md)
    return blocks


def _points(column) -> dict[int, str]:
    points = {}
    for raw, value in column:
        if not raw or not raw.isascii() or not raw.isdecimal():
            continue
        digits = raw.lstrip("0") or "0"
        if len(digits) > 10 or int(digits) > 0xFFFFFFFF:
            continue
        index = int(digits)
        points[index] = "" if index in points else value.strip()
    return points


def _render_chart(title, series):
    header = "【图表】" + (title + "：" if title else "")
    body = ""
    for name, categories, values in series:
        labels, numbers = _points(categories), _points(values)
        prefix = ("；" if body else "") + (name + "：" if name else "")
        for index, label in sorted(labels.items()):
            if not label:
                continue
            pair = f"{prefix}{label}={numbers.get(index, '')}"
            if len(header) + len(body) + len(pair) > _MAX_BLOCK:
                return header + body if body else ""
            body += pair
            prefix = "，"
    return header + body if body else ""


def _chart_text(chart_xml: bytes) -> str:
    root = ET.fromstring(chart_xml)
    title = ""
    t = root.find(f".//{_C}chart/{_C}title")
    if t is not None:
        title = _text(t, f"{_A}t") or (t.findtext(f".//{_C}v") or "").strip()
    series = []
    for ser in root.iter(f"{_C}ser"):
        name = (ser.findtext(f".//{_C}tx//{_C}v") or "").strip()
        columns = [
            [(p.get("idx"), p.findtext(f"{_C}v") or "") for p in ser.findall(f"./{_C}{tag}//{_C}pt")]
            for tag in ("cat", "val")
        ]
        series.append((name, *columns))
    return _render_chart(title, series)


def _slide_order(ids, refs):
    mapping = dict(refs)
    if len(refs) != len(mapping) or not all(key and mapping.get(key) for key in ids):
        return []
    order = [mapping[key] for key in ids]
    return order if len(order) == len(set(order)) else []


def _relations(zf, owner, kind):
    folder, name = posixpath.split(owner)
    rels = ET.fromstring(zf.read(f"{folder}/_rels/{name}.rels"))
    result = []
    for rel in rels.findall(f"{_REL}Relationship"):
        if rel.get("Type") != f"{_R}/{kind}" or rel.get("TargetMode", "Internal") != "Internal":
            continue
        target = posixpath.normpath(posixpath.join(folder, rel.get("Target") or "")).lstrip("/")
        if target.startswith("ppt/"):
            result.append((rel.get("Id"), target))
    return result


def _pptx_charts(source: Path | BytesIO):
    slides = []
    with zipfile.ZipFile(source) as zf:
        members = zf.namelist()
        if len(members) != len(set(members)):
            return []
        manifest = "ppt/presentation.xml"
        root = ET.fromstring(zf.read(manifest))
        ids = [s.get(f"{{{_R}}}id") for s in root.findall(f"{_P}sldIdLst/{_P}sldId")]
        for part in _slide_order(ids, _relations(zf, manifest, "slide")):
            slide = ET.fromstring(zf.read(part))
            labels = tuple(t for p in slide.iter(f"{_A}p") if (t := _text(p, f"{_A}t")))
            chart_ids = [c.get(f"{{{_R}}}id") for c in slide.iter(f"{_C}chart")]
            texts = []
            if chart_ids and slide.get("show", "1") in ("1", "true"):
                refs = _relations(zf, part, "chart")
                for name in _slide_order(chart_ids, refs):
                    if value := _chart_text(zf.read(name)):
                        texts.append(value)
            slides.append((labels, texts))
    return slides


def _ordered(text, labels):
    cursor = 0
    for label in labels:
        start = text.find(f" {label} ", cursor)
        if start < 0:
            return False
        cursor = start + 1 + len(label)
    return True


def _slide_blocks(slides, pages):
    if len(slides) != len(pages):
        return {}
    anchors = [tuple(_norm(t) for t in labels) for labels, _ in slides]
    signatures = [frozenset(Counter(" ".join(group).split()).items()) for group in anchors]
    sources = Counter(signatures)
    candidates = Counter()
    blocks = {}
    for i, page in enumerate(pages):
        text = " " + _norm(page) + " "
        owners = [
            j for j, labels in enumerate(anchors)
            if labels and all(labels) and _ordered(text, labels)
        ]
        candidates.update(owners)
        charts = slides[i][1]
        if owners == [i] and charts and sources[signatures[i]] == 1:
            blocks[i + 1] = charts
    return {n: texts for n, texts in blocks.items() if candidates[n - 1] == 1}


def _page_texts(pdf: Path) -> list[str]:
    with pymupdf.open(pdf) as doc:
        return [page.get_text() for page in doc]


def _match_blocks(source: Path | BytesIO, suffix: str, read_pages) -> dict[int, list[str]]:
    if suffix == ".pptx":
        slides = _pptx_charts(source)
        return _slide_blocks(slides, read_pages()) if slides else {}
    if suffix == ".docx":
        tables = _docx_tables(source)
        return _table_blocks(tables, read_pages()) if tables else {}
    return {}


def _page_blocks(source: Path, pdf: Path | None) -> dict[int, list[str]]:
    if pdf is None:
        return {}
    return _match_blocks(source, source.suffix.lower(), lambda: _page_texts(pdf))


def published_blocks(source: bytes, suffix: str, preview: bytes, page: int) -> list[str] | None:
    """Only use the two verified objects of this publication, without reopening paths."""
    with pymupdf.open("pdf", stream=preview) as pdf:
        if not 1 <= page <= pdf.page_count:
            return None
        blocks = _match_blocks(BytesIO(source), suffix, lambda: [p.get_text() for p in pdf])
        return blocks.get(page, [])


def structure_blocks(source: Path, pdf: Path | None, page: int) -> list[str]:
    """返回可与预览页对应的结构文本。"""
    try:
        return _page_blocks(source, pdf).get(int(page), [])
    except Exception:  # noqa: BLE001
        logger.exception("读取页面结构失败：%s p.%s", source.name, page)
        return []


def attach_office_structure(chunks: list[dict], source: Path, pdf: Path) -> int:
    """把已定位的结构文本追加到对应页的首个块。"""
    raw = (os.getenv("FINRAG_OFFICE_STRUCT") or "1").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return 0
    try:
        pages = _page_blocks(source, pdf)
        first = {}
        for chunk in chunks:
            first.setdefault(int(chunk.get("page") or 0), chunk)
        attached = total = 0
        for number, texts in pages.items():
            if number not in first:
                continue
            chunk = first[number]
            if source.suffix.lower() == ".pptx":
                texts = ["\n".join(texts)]
            for text in texts:
                if source.suffix.lower() == ".docx" and total >= _MAX_TOTAL:
                    return attached
                chunk["text"] = (chunk.get("text") or "") + "\n" + text
                attached += 1
                total += 1 + len(text)
        return attached
    except Exception:  # noqa: BLE001
        logger.exception("Office 结构补强失败：%s", source.name)
        return 0
