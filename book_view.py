"""阅读视图：全书连续正文 + 切块字符偏移定位。

R3 合同：阅读面是一条连续正文流（不是脏 TOC 拼章、也不是检索切块拼接）。
检索切块只用于命中定位（start/end），不作为阅读单元。
"""

from __future__ import annotations

from pathlib import Path

import pymupdf
from ebooklib import epub

from epub_order import ordered_documents
from ingest_pdf import (
    _DATA_DIR,
    _TEXT_SUFFIXES,
    _html_to_text,
    chunk_settings,
    docx_sections,
    list_data_files,
    pptx_sections,
    split_spans,
)
from pdf_preview import preview_pdf
from source_identity import unique_start
from store import load_chunks

_SECTION_SEP = "\n\n"


def resolve_book_path(doc_id: str, data_dir: Path | None = None) -> Path | None:
    """按文件名（doc_id）在 data/ 下找书。"""
    name = (doc_id or "").strip()
    if not name:
        return None
    root = data_dir or _DATA_DIR
    for path in list_data_files(root):
        if path.name == name:
            return path
    return None


def _split_spans(text: str, mode: str, size: int, overlap: int) -> list[tuple[int, int, str]]:
    if mode == "recursive":
        from langchain_text_splitters import RecursiveCharacterTextSplitter

        splitter = RecursiveCharacterTextSplitter(
            chunk_size=size, chunk_overlap=overlap, add_start_index=True
        )
        return [
            (doc.metadata["start_index"], doc.metadata["start_index"] + len(doc.page_content), doc.page_content)
            for doc in splitter.create_documents([text])
            if doc.metadata["start_index"] >= 0
        ]
    return split_spans(text, size, overlap)


def _epub_unit_texts(path: Path) -> list[tuple[int, str]]:
    book = epub.read_epub(str(path))
    units: list[tuple[int, str]] = []
    n = 0
    for item in ordered_documents(book):
        raw = item.get_content()
        if isinstance(raw, bytes):
            html = raw.decode("utf-8", errors="ignore")
        else:
            html = str(raw or "")
        text = _html_to_text(html)
        if not text.strip():
            continue
        n += 1
        units.append((n, text))
    return units


def _pdf_unit_texts(path: Path, captions: bool = True) -> list[tuple[int, str]]:
    doc = pymupdf.open(path)
    units: list[tuple[int, str]] = []
    try:
        for i, page in enumerate(doc):
            text = page.get_text() or ""
            if len(text.strip()) < 20:
                # 扫描页：与入库共用 OCR 缓存，阅读区也能看到文字
                try:
                    from ocr import page_text as ocr_page_text

                    text = ocr_page_text(path, i + 1) or text
                except Exception:  # noqa: BLE001
                    pass
            if captions:
                try:
                    from vlm_caption import page_caption

                    cap = page_caption(path, i + 1, page_obj=page, text=text)
                    if cap:
                        text = (text or "") + "\n【图表说明】" + cap
                except Exception:  # noqa: BLE001
                    pass
            units.append((i + 1, text))
    finally:
        doc.close()
    return units


def _text_unit_texts(path: Path) -> list[tuple[int, str]]:
    return [(1, path.read_text(encoding="utf-8-sig"))]


def _load_units(doc_id: str) -> list[tuple[int, str]]:
    path = resolve_book_path(doc_id)
    if path is None:
        raise FileNotFoundError(f"书库中没有「{doc_id}」。")
    suffix = path.suffix.lower()
    if suffix == ".epub":
        units = _epub_unit_texts(path)
    elif suffix == ".pdf":
        units = _pdf_unit_texts(path)
    elif suffix in (".docx", ".pptx"):
        preview = preview_pdf(doc_id)
        if preview is not None:
            units = _pdf_unit_texts(preview, captions=False)
        elif suffix == ".docx":
            units = docx_sections(path)
        else:
            units = pptx_sections(path)
    elif suffix in _TEXT_SUFFIXES:
        units = _text_unit_texts(path)
    else:
        raise ValueError(f"暂不支持阅读格式: {suffix}")
    if not units:
        raise ValueError(f"未能解析出可读正文: {doc_id}")
    return units


def build_book_stream(doc_id: str) -> dict:
    """拼出全书连续正文，并按 ingest 同序给出每个切块的绝对字符偏移。"""
    name = (doc_id or "").strip()
    units = _load_units(name)
    parts: list[str] = []
    loc_by_id: dict[str, dict] = {}
    page_ranges = []
    n = 0
    base = 0
    mode, size, overlap = chunk_settings()
    for page, unit_text in units:
        if parts:
            parts.append(_SECTION_SEP)
            base += len(_SECTION_SEP)
        parts.append(unit_text)
        page_ranges.append((page, base, base + len(unit_text)))
        for local_start, local_end, piece in _split_spans(unit_text, mode, size, overlap):
            n += 1
            cid = f"{name}_{n:03d}"
            loc_by_id[cid] = {
                "chunk_id": cid,
                "page": page,
                "start": base + local_start,
                "end": base + local_end,
                "text": piece,
            }
        base += len(unit_text)
    text = "".join(parts)
    return {
        "doc_id": name,
        "text": text,
        "char_count": len(text),
        "chunk_count": n,
        "locations": loc_by_id,
        "page_ranges": page_ranges,
    }


def book_text(doc_id: str) -> dict:
    stream = build_book_stream(doc_id)
    return {
        "ok": True,
        "doc_id": stream["doc_id"],
        "text": stream["text"],
        "char_count": stream["char_count"],
    }


def book_locate(doc_id: str, chunk_id: str) -> dict:
    """把检索切块落到全书连续正文的 [start, end)。"""
    name = (doc_id or "").strip()
    cid = (chunk_id or "").strip()
    if not name or not cid:
        raise ValueError("需要 doc_id 与 chunk_id")
    stream = build_book_stream(name)
    loc = stream["locations"].get(cid)
    if loc is None:
        # 旧索引没有原生偏移，库存记录和正文落点都必须唯一。
        matches = [c for c in load_chunks() if c.get("doc_id") == name and c.get("id") == cid]
        if len(matches) != 1:
            raise KeyError(f"无法唯一定位切块 {cid}")
        hit, = matches
        needle = hit.get("text") or ""
        spans = [(a, b) for page, a, b in stream["page_ranges"]
                 if page == hit.get("page") and needle in stream["text"][a:b]]
        if len(spans) != 1:
            raise KeyError(f"切块 {cid} 无法唯一定位到原页")
        left, right = spans[0]
        offset = unique_start(stream["text"][left:right], needle)
        if offset is None:
            raise KeyError(f"切块 {cid} 无法落到全书正文")
        start = left + offset
        loc = {
            "chunk_id": cid,
            "page": hit.get("page"),
            "start": start,
            "end": start + len(needle),
            "text": needle,
        }
    preview = loc["text"]
    if len(preview) > 160:
        preview = preview[:160] + "…"
    return {
        "ok": True,
        "doc_id": name,
        "chunk_id": loc["chunk_id"],
        "page": loc["page"],
        "start": loc["start"],
        "end": loc["end"],
        "preview": preview,
        "char_count": stream["char_count"],
    }


# --- 旧 R2 API（保留兼容；新 UI 不再依赖脏 TOC / 邻块碎片） ---


def load_sections(doc_id: str) -> list[dict]:
    units = _load_units(doc_id)
    return [
        {
            "section_id": str(page),
            "title": f"第 {page} 段",
            "page": page,
            "text": text,
        }
        for page, text in units
    ]


def book_toc(doc_id: str) -> dict:
    sections = load_sections(doc_id)
    return {
        "ok": True,
        "doc_id": doc_id,
        "sections": [
            {
                "section_id": s["section_id"],
                "title": s["title"],
                "page": s["page"],
            }
            for s in sections
        ],
    }


def book_section(doc_id: str, section_id: str) -> dict:
    sid = (section_id or "").strip()
    sections = load_sections(doc_id)
    for i, s in enumerate(sections):
        if str(s["section_id"]) == sid:
            prev_id = sections[i - 1]["section_id"] if i > 0 else None
            next_id = sections[i + 1]["section_id"] if i + 1 < len(sections) else None
            return {
                "ok": True,
                "doc_id": doc_id,
                "section_id": s["section_id"],
                "title": s["title"],
                "page": s["page"],
                "text": s["text"],
                "prev_id": prev_id,
                "next_id": next_id,
            }
    raise KeyError(f"没有章节/页 section_id={sid}")


def book_context(doc_id: str, chunk_id: str, neighbor: int = 1) -> dict:
    """旧接口：邻块碎片。R3 请用 book_locate + 全书阅读面。"""
    name = (doc_id or "").strip()
    cid = (chunk_id or "").strip()
    if not name or not cid:
        raise ValueError("需要 doc_id 与 chunk_id")
    chunks = [c for c in load_chunks() if c.get("doc_id") == name]
    if not chunks:
        raise FileNotFoundError(f"书库中没有「{name}」的切块。")
    idx = next((i for i, c in enumerate(chunks) if c.get("id") == cid), None)
    if idx is None:
        raise KeyError(f"未找到切块 {cid}")
    lo = max(0, idx - max(0, neighbor))
    hi = min(len(chunks), idx + max(0, neighbor) + 1)
    before = [
        {"id": chunks[i]["id"], "page": chunks[i]["page"], "text": chunks[i]["text"]}
        for i in range(lo, idx)
    ]
    after = [
        {"id": chunks[i]["id"], "page": chunks[i]["page"], "text": chunks[i]["text"]}
        for i in range(idx + 1, hi)
    ]
    return {
        "ok": True,
        "doc_id": name,
        "chunk_id": cid,
        "page": chunks[idx].get("page"),
        "focus_text": chunks[idx].get("text") or "",
        "before": before,
        "after": after,
        "section_id": str(chunks[idx].get("page") or "1"),
    }
