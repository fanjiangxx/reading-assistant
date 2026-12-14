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
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pymupdf

logger = logging.getLogger(__name__)

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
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


def _docx_tables(path: Path) -> list[tuple[str, str]]:
    """返回 [(用于定位页面的关键文本, Markdown)]，只保留有合并/较宽的表。"""
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    result: list[tuple[str, str]] = []
    for tbl in root.iter(f"{_W}tbl"):
        rows: list[list[str]] = []
        has_merge = False
        for tr in tbl.findall(f"{_W}tr"):
            row: list[str] = []
            for tc in tr.findall(f"{_W}tc"):
                value = _clean_cell(_text(tc, f"{_W}t"))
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
        key = next(
            (c for r in rows for c in r if len(c) >= 4 and not c.isdigit()),
            "",
        )
        if key:
            result.append((key, md))
    return result


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _find_page(doc: pymupdf.Document, needle: str) -> int | None:
    want = _norm(needle)
    if not want:
        return None
    for i in range(doc.page_count):
        if want in _norm(doc.load_page(i).get_text()):
            return i + 1
    return None


def _append_to_page(chunks: list[dict], page: int, block: str) -> bool:
    for ch in chunks:
        if int(ch.get("page") or 0) == page:
            ch["text"] = (ch.get("text") or "") + block
            return True
    return False


def _attach_docx_tables(chunks: list[dict], source: Path, pdf: Path) -> int:
    tables = _docx_tables(source)
    if not tables:
        return 0
    doc = pymupdf.open(pdf)
    attached = 0
    total = 0
    try:
        for key, md in tables:
            if total >= _MAX_TOTAL:
                break
            page = _find_page(doc, key)
            if not page:
                continue
            block = "\n【表格结构】\n" + md
            if _append_to_page(chunks, page, block):
                attached += 1
                total += len(block)
    finally:
        doc.close()
    return attached


def _chart_text(chart_xml: bytes) -> str:
    root = ET.fromstring(chart_xml)
    title = ""
    t = root.find(f".//{_C}chart/{_C}title")
    if t is not None:
        title = "".join(x.text or "" for x in t.iter(f"{_A}t")).strip()
    if not title:
        v = t.find(f".//{_C}v") if t is not None else None
        title = (v.text or "").strip() if v is not None else ""
    parts: list[str] = []
    for ser in root.iter(f"{_C}ser"):
        name_el = ser.find(f".//{_C}tx//{_C}v")
        name = (name_el.text or "").strip() if name_el is not None else ""
        cats = [p.findtext(f"{_C}v") or "" for p in ser.findall(f".//{_C}cat//{_C}pt")]
        vals = [p.findtext(f"{_C}v") or "" for p in ser.findall(f".//{_C}val//{_C}pt")]
        pairs = [
            f"{c}={v}" for c, v in zip(cats, vals, strict=False) if (c or "").strip() or (v or "").strip()
        ]
        if pairs:
            parts.append((name + "：" if name else "") + "，".join(pairs))
    if not parts:
        return ""
    body = "；".join(parts)
    if title:
        return f"【图表】{title}：{body}"[:_MAX_BLOCK]
    return f"【图表】{body}"[:_MAX_BLOCK]


def _pptx_charts(source: Path) -> dict[int, list[str]]:
    """slide 号 → 图表文本（1 起）。"""
    result: dict[int, list[str]] = {}
    with zipfile.ZipFile(source) as zf:
        names = {
            n
            for n in zf.namelist()
            if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)
        }
        for name in sorted(names, key=lambda x: int(re.search(r"(\d+)\.xml$", x).group(1))):
            idx = int(re.search(r"(\d+)\.xml$", name).group(1))
            rels_name = f"ppt/slides/_rels/slide{idx}.xml.rels"
            if rels_name not in zf.namelist():
                continue
            rels = ET.fromstring(zf.read(rels_name))
            for rel in rels.findall(f"{_REL}Relationship"):
                target = rel.get("Target") or ""
                if "/chart" not in target.lower():
                    continue
                part = "ppt/" + target.replace("../", "")
                if part not in zf.namelist():
                    continue
                text = _chart_text(zf.read(part))
                if text:
                    result.setdefault(idx, []).append(text[:_MAX_BLOCK])
    return result


def _attach_pptx_charts(chunks: list[dict], source: Path) -> int:
    charts = _pptx_charts(source)
    attached = 0
    for slide, texts in charts.items():
        block = "\n" + "\n".join(texts)
        if _append_to_page(chunks, slide, block):
            attached += 1
    return attached


def structure_blocks(source: Path, pdf: Path | None, page: int) -> list[str]:
    """某一页的结构文本（DOCX 表格 / PPTX 图表），供「看原件 → 结构」展示。"""
    try:
        suffix = source.suffix.lower()
        if suffix == ".pptx":
            return _pptx_charts(source).get(int(page), [])
        if suffix == ".docx" and pdf is not None:
            blocks: list[str] = []
            doc = pymupdf.open(pdf)
            try:
                for key, md in _docx_tables(source):
                    if _find_page(doc, key) == int(page):
                        blocks.append("【表格结构】\n" + md)
            finally:
                doc.close()
            return blocks
    except Exception:  # noqa: BLE001
        logger.exception("读取页面结构失败：%s p.%s", source.name, page)
    return []


def attach_office_structure(chunks: list[dict], source: Path, pdf: Path) -> int:
    """把 DOCX 表格结构 / PPTX 图表数据追加到对应页的 chunk 文本里。"""
    raw = (os.getenv("FINRAG_OFFICE_STRUCT") or "1").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return 0
    try:
        suffix = source.suffix.lower()
        if suffix == ".docx":
            return _attach_docx_tables(chunks, source, pdf)
        if suffix == ".pptx":
            return _attach_pptx_charts(chunks, source)
    except Exception:  # noqa: BLE001
        logger.exception("Office 结构补强失败：%s", source.name)
    return 0