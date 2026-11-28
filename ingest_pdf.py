"""把 PDF / TXT / MD / EPUB 切成统一合同的块。import 本模块不会打开文件。"""

from __future__ import annotations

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


class Chunk(TypedDict):
    """一块正文：稳定 id、来源文件名、页码（从 1 起）、文本。"""

    id: str
    doc_id: str
    page: int
    text: str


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
    try:
        for page_idx, page in enumerate(doc):
            page_text = page.get_text()
            for piece in split_text(page_text, size=600, overlap=80):
                n = n + 1
                result.append(
                    {
                        "id": f"{doc_id}_{n:03d}",
                        "doc_id": doc_id,
                        "page": page_idx + 1,
                        "text": piece,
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
    pieces = split_text(text, size=600, overlap=80)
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
    if doc_id is None:
        doc_id = file_path.name
    book = epub.read_epub(str(file_path))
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
        for piece in split_text(text, size=600, overlap=80):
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
    """列出 data/（含 uploads 子目录）下可入库文件，按路径名排序。"""
    root = Path(data_dir) if data_dir else _DATA_DIR
    if not root.is_dir():
        return []
    files = [
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in _SUPPORTED_SUFFIXES
    ]
    return sorted(files, key=lambda p: str(p).lower())
