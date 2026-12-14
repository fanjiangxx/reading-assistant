"""把 PDF / TXT / MD / EPUB 切成统一合同的块。import 本模块不会打开文件。"""

from __future__ import annotations

import logging
import os
import re
import zipfile
from pathlib import Path
from typing import TypedDict
from xml.etree import ElementTree as ET

import pymupdf
from bs4 import (
    BeautifulSoup,
    Comment,
    Declaration,
    Doctype,
    NavigableString,
    ProcessingInstruction,
)
from ebooklib import epub

from epub_order import ordered_documents
from pdf_preview import ensure_preview

_ROOT = Path(__file__).resolve().parent
logger = logging.getLogger(__name__)
_DATA_DIR = _ROOT / "data"
_TEXT_SUFFIXES = {".txt", ".md", ".markdown"}
_SUPPORTED_SUFFIXES = {".pdf", ".epub", ".docx", ".pptx"} | _TEXT_SUFFIXES
_DEFAULT_CHUNK_MODE = "fixed"
_DEFAULT_CHUNK_SIZE = 600
_DEFAULT_CHUNK_OVERLAP = 80


class Chunk(TypedDict, total=False):
    """一块内容：稳定 id、来源文件名、页码（从 1 起）、文本、元素类型。"""

    id: str
    doc_id: str
    page: int
    text: str
    kind: str


def chunk_settings() -> tuple[str, int, int]:
    """读 FINRAG_CHUNK_MODE / SIZE / OVERLAP；非法值回落到默认 fixed/600/80。"""
    mode = (os.environ.get("FINRAG_CHUNK_MODE") or _DEFAULT_CHUNK_MODE).strip().lower()
    if mode not in ("fixed", "recursive"):
        mode = _DEFAULT_CHUNK_MODE
    try:
        size = int((os.environ.get("FINRAG_CHUNK_SIZE") or str(_DEFAULT_CHUNK_SIZE)).strip())
    except ValueError:
        size = _DEFAULT_CHUNK_SIZE
    try:
        overlap = int(
            (os.environ.get("FINRAG_CHUNK_OVERLAP") or str(_DEFAULT_CHUNK_OVERLAP)).strip()
        )
    except ValueError:
        overlap = _DEFAULT_CHUNK_OVERLAP
    if size < 50:
        size = _DEFAULT_CHUNK_SIZE
    if overlap < 0 or overlap >= size:
        overlap = min(_DEFAULT_CHUNK_OVERLAP, max(0, size // 8))
    return mode, size, overlap


def split_text(text: str, size: int = 600, overlap: int = 80) -> list[str]:
    """按字符切段，相邻段重叠 overlap 个字符。空段丢掉。"""
    return [piece for _, _, piece in split_spans(text, size, overlap)]


def split_spans(text: str, size: int, overlap: int) -> list[tuple[int, int, str]]:
    pieces = []
    start = 0
    total = len(text)
    while start < total:
        end = start + size
        if end > total:
            end = total
        piece = text[start:end]
        if piece.strip():
            pieces.append((start, end, piece))
        if end >= total:
            break
        start = end - overlap
        if start < 0:
            start = 0
    return pieces


def split_pieces(
    text: str,
    *,
    mode: str | None = None,
    size: int | None = None,
    overlap: int | None = None,
) -> list[str]:
    """按配置切段。mode=fixed 用手写窗；recursive 用官方 RecursiveCharacterTextSplitter。"""
    cfg_mode, cfg_size, cfg_overlap = chunk_settings()
    use_mode = (mode or cfg_mode).strip().lower()
    use_size = cfg_size if size is None else int(size)
    use_overlap = cfg_overlap if overlap is None else int(overlap)
    if use_mode == "recursive":
        from langchain_text_splitters import RecursiveCharacterTextSplitter

        splitter = RecursiveCharacterTextSplitter(
            chunk_size=use_size,
            chunk_overlap=use_overlap,
        )
        return [p for p in splitter.split_text(text or "") if p.strip()]
    return split_text(text or "", size=use_size, overlap=use_overlap)


def _table_markdown(rows: list[list[str | None]]) -> str:
    """把 PyMuPDF 抽出的二维表转成 Markdown；保留行列，空单元格留空。"""

    def cell(v: str | None) -> str:
        s = "" if v is None else str(v)
        s = s.replace("\n", " ").replace("|", "\\|").strip()
        return s[:200]

    norm = [[cell(v) for v in row] for row in rows if row]
    width = max((len(r) for r in norm), default=0)
    if width < 2 or len(norm) < 2:
        return ""
    norm = [r + [""] * (width - len(r)) for r in norm]
    lines = [
        "| " + " | ".join(norm[0]) + " |",
        "|" + "---|" * width,
    ]
    lines += ["| " + " | ".join(r) + " |" for r in norm[1:]]
    return "\n".join(lines)


def _pdf_tables_enabled() -> bool:
    # 默认关：裸 TableFinder 的合并单元格/跨页表质量不稳，2026-12-08 试过
    # 单独成块与附加页文本，34 题从 31 掉到 30/29；先保留 opt-in，等表格评测与质量门。
    raw = (os.environ.get("FINRAG_PDF_TABLES") or "0").strip().lower()
    return raw in ("1", "true", "yes", "on")


def ingest_pdf(
    pdf_path: str | Path | None = None,
    doc_id: str | None = None,
    *,
    captions: bool = True,
) -> list[Chunk]:
    """打开一份 PDF，按页切块。路径必须由调用方给出（不内置任何示例书）。"""
    if not pdf_path:
        raise ValueError("必须提供 PDF 路径：这里不预设任何示例书")
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF 不存在: {path}")
    if path.suffix.lower() != ".pdf":
        raise ValueError(f"需要 .pdf 文件，收到: {path.suffix or '(无后缀)'} ({path})")
    if doc_id is None:
        doc_id = path.name
    doc = pymupdf.open(path)
    result: list[Chunk] = []
    n = 0
    use_tables = _pdf_tables_enabled()
    try:
        for page_idx, page in enumerate(doc):
            page_text = page.get_text()
            used_ocr = False
            if len(page_text.strip()) < 20:
                # 扫描件：没有文本层才 OCR，页面结果按文件签名缓存
                try:
                    from ocr import page_text as ocr_page_text

                    ocr_text = ocr_page_text(path, page_idx + 1)
                    if ocr_text.strip():
                        page_text = ocr_text
                        used_ocr = True
                except Exception:  # noqa: BLE001
                    logger.exception("OCR 失败，保留空页：%s p.%s", path, page_idx + 1)
            if captions:
                try:
                    from vlm_caption import page_caption

                    cap = page_caption(path, page_idx + 1, page_obj=page, text=page_text)
                    if cap:
                        page_text += "\n【图表说明】" + cap
                except Exception:  # noqa: BLE001
                    logger.exception("图表说明失败：%s p.%s", path, page_idx + 1)
            if use_tables:
                table_mds: list[str] = []
                try:
                    found = page.find_tables().tables
                except Exception:
                    found = []
                for table in found:
                    try:
                        md = _table_markdown(table.extract())
                    except Exception:
                        continue
                    if md:
                        table_mds.append(md)
                if table_mds:
                    # 表格不单独成 chunk：附在该页文本后，避免新候选挤掉正文页。
                    page_text += "\n\n【表格】\n" + "\n\n".join(table_mds)
            for piece in split_pieces(page_text):
                n = n + 1
                result.append(
                    {
                        "id": f"{doc_id}_{n:03d}",
                        "doc_id": doc_id,
                        "page": page_idx + 1,
                        "text": piece,
                        "kind": "ocr" if used_ocr else "text",
                    }
                )
    finally:
        doc.close()
    return result


def ingest_text(path: str | Path, doc_id: str | None = None) -> list[Chunk]:
    """读一份 TXT/MD，按字符切块。纯文本没有 PDF 页概念，page 固定为 1。"""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"文本不存在: {file_path}")
    suffix = file_path.suffix.lower()
    if suffix not in _TEXT_SUFFIXES:
        raise ValueError(f"需要 .txt/.md 文件，收到: {suffix or '(无后缀)'} ({file_path})")
    if doc_id is None:
        doc_id = file_path.name
    # utf-8-sig：兼容带 BOM 的 Windows 记事本文件
    text = file_path.read_text(encoding="utf-8-sig")
    pieces = split_pieces(text)
    result: list[Chunk] = []
    for n, piece in enumerate(pieces, start=1):
        result.append(
            {
                "id": f"{doc_id}_{n:03d}",
                "doc_id": doc_id,
                "page": 1,
                "text": piece,
            }
        )
    return result


_BLOCK_TAGS = frozenset(
    {
        "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt",
        "figcaption", "figure", "footer", "h1", "h2", "h3", "h4", "h5", "h6",
        "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section",
        "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
    }
)


def _html_to_text(html: str) -> str:
    """EPUB 章节 HTML → 纯文本。

    只有**块级元素**产生换行；行内元素（i/b/span/em…）必须粘在一起。
    早期用 `soup.get_text("\\n")` 给每个元素都加换行，会把
    `<i>无</i><i>职</i><i>转</i><i>生</i>` 拆成一字一行——
    既读不了，也把切块与 BM25 词频切碎。
    """
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()

    def walk(node) -> str:
        out: list[str] = []
        for child in getattr(node, "children", []):
            # 注释、DOCTYPE、XML 声明都不是正文（xml 声明是 NavigableString 子类，容易漏进正文）
            if isinstance(child, (Comment, Declaration, Doctype, ProcessingInstruction)):
                continue
            if isinstance(child, NavigableString):
                # 文本节点内部的换行/多空格只是排版，折叠成一个空格
                out.append(re.sub(r"\s+", " ", str(child)))
                continue
            name = getattr(child, "name", None)
            if name == "br":
                out.append("\n")
            elif name in _BLOCK_TAGS:
                out.append("\n")
                out.append(walk(child))
                out.append("\n")
            else:
                out.append(walk(child))
        return "".join(out)

    text = walk(soup)
    # 行内空白折叠（HTML 里多余的空格/换行不构成段落），块间保留一行
    lines = [" ".join(ln.split()) for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def ingest_epub(path: str | Path, doc_id: str | None = None) -> list[Chunk]:
    """读一份 EPUB：按文档项当「章」，page=章节序号（从 1 起），章内再按字符切块。"""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"EPUB 不存在: {file_path}")
    if file_path.suffix.lower() != ".epub":
        raise ValueError(f"需要 .epub 文件，收到: {file_path.suffix or '(无后缀)'}")
    if not zipfile.is_zipfile(file_path):
        raise ValueError(
            "不是合法 EPUB/ZIP（可能截断、改后缀或文件损坏）。"
            "请换源文件，或用 Calibre 另存为 EPUB 后再导入。"
        )
    if doc_id is None:
        doc_id = file_path.name
    try:
        book = epub.read_epub(str(file_path))
    except Exception as exc:
        msg = str(exc).strip() or type(exc).__name__
        if "Bad Zip" in msg or "zip" in msg.lower():
            raise ValueError(
                "不是合法 EPUB/ZIP（可能截断、改后缀或文件损坏）。"
                "请换源文件，或用 Calibre 另存为 EPUB 后再导入。"
            ) from exc
        raise
    result: list[Chunk] = []
    n = 0
    chapter = 0
    for item in ordered_documents(book):
        raw = item.get_content()
        if isinstance(raw, bytes):
            html = raw.decode("utf-8", errors="ignore")
        else:
            html = str(raw or "")
        text = _html_to_text(html)
        if not text.strip():
            continue
        chapter += 1
        for piece in split_pieces(text):
            n += 1
            result.append(
                {
                    "id": f"{doc_id}_{n:03d}",
                    "doc_id": doc_id,
                    "page": chapter,
                    "text": piece,
                }
            )
    if not result:
        raise ValueError(f"EPUB 未解析出正文: {file_path.name}")
    return result


def _chunks_from_sections(
    doc_id: str, sections: list[tuple[int, str]], *, label: str = "节"
) -> list[Chunk]:
    result: list[Chunk] = []
    n = 0
    for page, text in sections:
        for piece in split_pieces(text):
            n += 1
            result.append(
                {
                    "id": f"{doc_id}_{n:03d}",
                    "doc_id": doc_id,
                    "page": page,
                    "text": piece,
                    "kind": "text",
                }
            )
    return result


def _docx_table_text(tbl: ET.Element, w: str) -> str:
    """DOCX 表格 → 文本。

    2 列以上的规整表转 Markdown；单列/单行（公文表单常见）直接摊平，
    不能因为“不是二维表”就把里面的正文丢掉。
    """
    rows: list[list[str]] = []
    for tr in tbl.findall(f"{w}tr"):
        cells: list[str] = []
        for tc in tr.findall(f"{w}tc"):
            text = "".join(t.text or "" for t in tc.iter(f"{w}t")).strip()
            cells.append(text)
        if any(cells):
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    if width >= 2 and len(rows) >= 2:
        md = _table_markdown(rows)
        if md:
            return "【表格】\n" + md
    flat = [c for row in rows for c in row if c.strip()]
    return "\n".join(flat)


def _docx_blocks(el: ET.Element, w: str):
    """按文档顺序遍历块；内容控件（w:sdt）里的段落/表格也要进去。"""
    for child in list(el):
        tag = child.tag
        if tag == f"{w}p":
            yield ("p", child)
        elif tag == f"{w}tbl":
            yield ("tbl", child)
        elif tag == f"{w}sdt":
            content = child.find(f"{w}sdtContent")
            yield from _docx_blocks(content if content is not None else child, w)
        elif tag == f"{w}customXml":
            yield from _docx_blocks(child, w)


def docx_sections(path: str | Path) -> list[tuple[int, str]]:
    """DOCX → [(节号, 正文)]；入库与阅读视图共用同一份解析。"""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"DOCX 不存在: {file_path}")
    if file_path.suffix.lower() != ".docx":
        raise ValueError(f"需要 .docx 文件，收到: {file_path.suffix or '(无后缀)'}")
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(file_path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    body = root.find(f"{w}body")
    if body is None:
        raise ValueError(f"DOCX 未解析出正文: {file_path.name}")

    sections: list[tuple[int, str]] = []
    current: list[str] = []
    sec = 1

    def flush() -> None:
        nonlocal current
        text = "\n".join(x for x in current if x.strip())
        if text.strip():
            sections.append((sec, text))
        current = []

    for kind, node in _docx_blocks(body, w):
        if kind == "p":
            style = node.find(f".//{w}pStyle")
            style_val = (style.get(f"{w}val") or "") if style is not None else ""
            text = "".join(t.text or "" for t in node.iter(f"{w}t")).strip()
            if style_val.lower().startswith(("heading", "标题")) and current:
                flush()
                sec += 1
            if text:
                current.append(text)
        else:
            block = _docx_table_text(node, w)
            if block:
                current.append(block)
    flush()
    if not sections:
        raise ValueError(f"DOCX 未解析出正文: {file_path.name}")
    return sections


def ingest_docx(path: str | Path, doc_id: str | None = None) -> list[Chunk]:
    """DOCX：按标题切节，段落 + 表格 Markdown；page=节号（从 1 起）。"""
    sections = docx_sections(path)
    if doc_id is None:
        doc_id = Path(path).name
    return _chunks_from_sections(doc_id, sections, label="节")


def pptx_sections(path: str | Path) -> list[tuple[int, str]]:
    """PPTX → [(slide 号, 正文)]；入库与阅读视图共用同一份解析。"""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"PPTX 不存在: {file_path}")
    if file_path.suffix.lower() != ".pptx":
        raise ValueError(f"需要 .pptx 文件，收到: {file_path.suffix or '(无后缀)'}")
    a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    with zipfile.ZipFile(file_path) as zf:
        names = [
            n
            for n in zf.namelist()
            if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)
        ]
        names.sort(key=lambda x: int(re.search(r"(\d+)\.xml$", x).group(1)))
        sections: list[tuple[int, str]] = []
        for idx, name in enumerate(names, start=1):
            root = ET.fromstring(zf.read(name))
            parts: list[str] = []
            table_cell_texts: set[int] = set()
            for tbl in root.iter(f"{a}tbl"):
                rows: list[list[str]] = []
                for tr in tbl.findall(f"{a}tr"):
                    cells = []
                    for tc in tr.findall(f"{a}tc"):
                        cells.append(
                            "".join(t.text or "" for t in tc.iter(f"{a}t")).strip()
                        )
                        table_cell_texts.update(id(t) for t in tc.iter(f"{a}t"))
                    if any(cells):
                        rows.append(cells)
                md = _table_markdown(rows)
                if md:
                    parts.append("【表格】\n" + md)
            texts = [
                (t.text or "").strip()
                for t in root.iter(f"{a}t")
                if id(t) not in table_cell_texts and (t.text or "").strip()
            ]
            if texts:
                parts.insert(0, "\n".join(texts))
            if parts:
                sections.append((idx, "\n".join(parts)))
    if not sections:
        raise ValueError(f"PPTX 未解析出正文: {file_path.name}")
    return sections


def ingest_pptx(path: str | Path, doc_id: str | None = None) -> list[Chunk]:
    """PPTX：一页一张 slide，文本 + 表格 Markdown；page=slide 序号（从 1 起）。"""
    sections = pptx_sections(path)
    if doc_id is None:
        doc_id = Path(path).name
    return _chunks_from_sections(doc_id, sections, label="页")


def ingest_path(path: str | Path, doc_id: str | None = None) -> list[Chunk]:
    """按后缀分流：pdf / txt·md / epub / docx / pptx。

    DOCX/PPTX 优先用 LibreOffice 转 PDF 再按页解析：版面、表格、页号与原件一致，
    阅读视图与“原件页”也复用这份 PDF；没有 soffice 时退回 XML 解析。
    """
    file_path = Path(path)
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        return ingest_pdf(file_path, doc_id=doc_id)
    if suffix in _TEXT_SUFFIXES:
        return ingest_text(file_path, doc_id=doc_id)
    if suffix == ".epub":
        return ingest_epub(file_path, doc_id=doc_id)
    if suffix in (".docx", ".pptx"):
        # OOXML 一定是 zip。坏文件（下载中断、改后缀）会被 LibreOffice 当纯文本
        # 转成一页 PDF，于是“成功”入库成二十几个字的垃圾书，必须先拦下来。
        if not zipfile.is_zipfile(file_path):
            raise ValueError(
                f"{file_path.name} 不是有效的 {suffix[1:].upper()} 文件"
                "（可能已损坏或后缀名不对）"
            )
        name = doc_id or file_path.name
        preview = ensure_preview(file_path, name)
        if preview is not None:
            try:
                chunks = ingest_pdf(preview, doc_id=name, captions=False)
                try:
                    from office_struct import attach_office_structure

                    attach_office_structure(chunks, file_path, preview)
                except Exception:  # noqa: BLE001
                    logger.exception("Office 结构补强失败（不影响入库）：%s", file_path.name)
                return chunks
            except Exception:  # noqa: BLE001
                logger.exception("按 PDF 解析失败，退回 XML：%s", file_path.name)
        if suffix == ".docx":
            return ingest_docx(file_path, doc_id=doc_id)
        return ingest_pptx(file_path, doc_id=doc_id)
    raise ValueError(
        f"暂不支持的格式 {suffix or '(无后缀)'}，仅支持: {', '.join(sorted(_SUPPORTED_SUFFIXES))}"
    )


def list_data_files(data_dir: str | Path | None = None) -> list[Path]:
    """列出 data/（含 uploads 子目录）下可入库文件，按路径名排序。

    跳过 data/notes：那是 P4 主动笔记目录，不应进书库 / MCP list_docs / 重建索引。
    跳过 data/previews：Office 转出的 PDF 是原件页缓存，不是用户导入的书。
    """
    root = Path(data_dir) if data_dir else _DATA_DIR
    if not root.is_dir():
        return []
    files: list[Path] = []
    for p in root.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in _SUPPORTED_SUFFIXES:
            continue
        try:
            rel_parts = p.relative_to(root).parts
        except ValueError:
            rel_parts = p.parts
        if rel_parts and rel_parts[0].lower() in ("notes", "previews"):
            continue
        files.append(p)
    return sorted(files, key=lambda x: str(x).lower())
