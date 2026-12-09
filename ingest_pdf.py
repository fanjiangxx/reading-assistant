"""把 PDF / TXT / MD / EPUB 切成统一合同的块。import 本模块不会打开文件。"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path
from typing import TypedDict

import pymupdf
from bs4 import BeautifulSoup
from ebooklib import ITEM_DOCUMENT, epub

_ROOT = Path(__file__).resolve().parent
_DATA_DIR = _ROOT / "data"
_DEFAULT_PDF = _DATA_DIR / "2025年美的财务报告.pdf"
_TEXT_SUFFIXES = {".txt", ".md", ".markdown"}
_SUPPORTED_SUFFIXES = {".pdf", ".epub"} | _TEXT_SUFFIXES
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
    pieces: list[str] = []
    start = 0
    total = len(text)
    while start < total:
        end = start + size
        if end > total:
            end = total
        piece = text[start:end]
        if piece.strip():
            pieces.append(piece)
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


def ingest_pdf(pdf_path: str | Path | None = None, doc_id: str | None = None) -> list[Chunk]:
    """打开一份 PDF，按页切块。默认读项目 data/ 下的美的年报。"""
    path = Path(pdf_path) if pdf_path else _DEFAULT_PDF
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
                        "kind": "text",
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


def _html_to_text(html: str) -> str:
    """EPUB 章节 HTML → 纯文本。"""
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    text = soup.get_text("\n")
    lines = [ln.strip() for ln in text.splitlines()]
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
    for item in book.get_items_of_type(ITEM_DOCUMENT):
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


def ingest_path(path: str | Path, doc_id: str | None = None) -> list[Chunk]:
    """按后缀分流：pdf / txt·md / epub。"""
    file_path = Path(path)
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        return ingest_pdf(file_path, doc_id=doc_id)
    if suffix in _TEXT_SUFFIXES:
        return ingest_text(file_path, doc_id=doc_id)
    if suffix == ".epub":
        return ingest_epub(file_path, doc_id=doc_id)
    raise ValueError(
        f"暂不支持的格式 {suffix or '(无后缀)'}，仅支持: {', '.join(sorted(_SUPPORTED_SUFFIXES))}"
    )


def list_data_files(data_dir: str | Path | None = None) -> list[Path]:
    """列出 data/（含 uploads 子目录）下可入库文件，按路径名排序。

    跳过 data/notes：那是 P4 主动笔记目录，不应进书库 / MCP list_docs / 重建索引。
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
        if rel_parts and rel_parts[0].lower() == "notes":
            continue
        files.append(p)
    return sorted(files, key=lambda x: str(x).lower())
