"""阅读视图：全书连续正文 + 切块字符偏移定位。

R3 合同：阅读面是一条连续正文流（不是脏 TOC 拼章、也不是检索切块拼接）。
检索切块只用于命中定位（start/end），不作为阅读单元。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from ebooklib import epub

import store
from active_corpus import binding as current_corpus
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
from page_coordinates import checked_origin, checked_position
from pdf_input import pdf_pages
from pdf_preview import preview_pdf
from publication_location import MissingTarget as MissingTarget
from publication_location import published_location as published_location
from source_identity import digest, unique_start
from store import resident_chunks as load_chunks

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


def _epub_unit_texts(path: Path | BytesIO) -> list[tuple[int, str]]:
    book = epub.read_epub(str(path) if isinstance(path, Path) else path)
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


class _PdfUnits(list[tuple[int, str]]):
    def __init__(self, pages):
        super().__init__()
        self.ocr_pages: set[int] = set()
        for number, (_, (text, used_ocr)) in enumerate(pages, 1):
            self.append((number, text))
            if used_ocr:
                self.ocr_pages.add(number)


def _pdf_unit_texts(path: Path, captions: bool = True) -> list[tuple[int, str]]:
    with pdf_pages(path, captions=captions, enhance=False) as pages:
        return _PdfUnits(pages)


def _text_unit_texts(path: Path) -> list[tuple[int, str]]:
    return [(1, path.read_text(encoding="utf-8-sig"))]


def _load_units(doc_id: str) -> list[tuple[int, str]]:
    if corpus := current_corpus():
        if Path(doc_id).suffix.lower() not in _TEXT_SUFFIXES:
            raise ValueError("此格式需要已发布的页坐标")
        return [(1, corpus.read(doc_id, "text")["text"])]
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
        "ocr_pages": units.ocr_pages if isinstance(units, _PdfUnits) else set(),
        "split": (mode, size, overlap),
    }


def book_text(doc_id: str) -> dict:
    if corpus := current_corpus():
        return corpus.read(doc_id, "text")
    stream = build_book_stream(doc_id)
    return {
        "ok": True,
        "doc_id": stream["doc_id"],
        "text": stream["text"],
        "char_count": stream["char_count"],
    }


def _stock_offset(stream, hit, page_text, left):
    text = hit["text"]
    if "page_span" in hit:
        position = checked_position(hit)
        if position and position.version == digest(page_text):
            return position.start
    elif "page_origin" in hit:
        origin = checked_origin(hit)
        if origin and origin["version"] == digest(page_text):
            same_page = [p for p in stream["locations"].values() if p["page"] == hit["page"]]
            if origin["ordinal"] < len(same_page):
                loc = same_page[origin["ordinal"]]
                if loc["chunk_id"] == hit["id"] and loc["text"] == text:
                    return loc["start"] - left
    else:
        return unique_start(page_text, text)
    return None


def _stock_location(stream, pages, hit, historical):
    cid = hit["id"]
    text = hit.get("text")
    spans = [(a, b) for a, b in pages.get(hit["page"], []) if text in stream["text"][a:b]]
    if len(spans) != 1:
        raise KeyError("无法唯一定位原页")
    left, right = spans[0]
    raw = stream["text"][left:right]
    offset = _stock_offset(stream, hit, raw, left)
    if offset is None or not raw.startswith(text, offset):
        raise KeyError("原页已变化或无法定位")
    if historical and (not checked_position(hit) or unique_start(raw, text) != offset):
        raise KeyError("无法独立核对旧版原文位置")
    loc = dict(chunk_id=cid, page=hit["page"], start=left + offset, end=left + offset + len(text), text=text)
    if ("page_span" in hit or "page_origin" in hit) and loc != stream["locations"].get(cid):
        raise KeyError("原页位置与当前切分不符")
    return loc


def _replay_page(stream, cid, rows, settings, bounds):
    mode, size, overlap = stream["split"]
    if (mode != "fixed" or settings["FINRAG_CHUNK_MODE"].lower() not in ("", mode)
            or settings["FINRAG_CHUNK_SIZE"] not in ("", str(size))
            or settings["FINRAG_CHUNK_OVERLAP"] not in ("", str(overlap))
            or settings["FINRAG_PDF_TABLES"] not in ("", "0", "false", "off", "no")):
        raise KeyError("无法重放旧版解析设置")

    page = rows[cid]["page"]
    native = stream["locations"]
    if len(bounds) != 1 or page in stream["ocr_pages"] or len(rows) != len(native):
        raise KeyError("缺少可核对的完整原页")
    left, right = bounds[0]
    covered = left
    for row, loc in zip(rows.values(), native.values(), strict=True):
        if (row.keys() != {"id", "doc_id", "page", "kind", "text"}
                or row["id"] != loc["chunk_id"] or row["page"] != loc["page"]
                or row["kind"] not in ("text", "ocr") or not isinstance(row["text"], str)):
            raise KeyError("旧版切块顺序或归属不符")
        if loc["page"] != page:
            continue
        if row["kind"] != "text" or loc["start"] > covered or row["text"] != loc["text"]:
            raise KeyError("旧版切块无法完整还原原页")
        covered = loc["end"]
    if covered != right or unique_start(stream["text"][left:right], rows[cid]["text"]) != native[cid]["start"] - left:
        raise KeyError("无法唯一核对旧版原文位置")
    return native[cid]


def _locate(stream, cid):
    pages = {}
    for number, left, right in stream["page_ranges"]:
        pages.setdefault(number, []).append((left, right))

    def current_page(number):
        spans = pages.get(number, [])
        if len(spans) != 1:
            return None
        left, right = spans[0]
        return stream["text"][left:right]

    def resolve(hit, historical=False):
        return _stock_location(stream, pages, hit, historical)

    def replay(rows, settings):
        return _replay_page(stream, cid, rows, settings, pages.get(rows[cid]["page"], []))

    loc = store.book_inventory(load_chunks(), stream["doc_id"], cid, current_page, resolve, replay)
    if loc is not None:
        return loc
    native = stream["locations"].get(cid)
    if native and stream["text"][native["start"]:native["end"]] == native["text"]:
        return native
    raise KeyError("没有可确认的原生切块")


def book_locate(doc_id: str, chunk_id: str) -> dict:
    """把检索切块落到全书连续正文的 [start, end)。"""
    name = (doc_id or "").strip()
    cid = (chunk_id or "").strip()
    if not name or not cid:
        raise ValueError("需要 doc_id 与 chunk_id")
    if corpus := current_corpus():
        return corpus.read(name, "locate", chunk_id=cid)
    stream = build_book_stream(name)
    loc = _locate(stream, cid)
    preview = loc["text"]
    if len(preview) > 160:
        preview = preview[:160] + "…"
    response = {
        "ok": True,
        "doc_id": name,
        "chunk_id": loc["chunk_id"],
        "page": loc["page"],
        "start": loc["start"],
        "end": loc["end"],
        "preview": preview,
        "char_count": stream["char_count"],
    }
    start, end = loc["start"], loc["end"]
    if Path(name).suffix.lower() == ".pdf" and 0 <= start < end <= len(stream["text"]):
        span = stream["text"][start:end]
        if span == loc["text"]:
            response["span_sha256"] = digest(span)
    return response


# --- 旧 R2 API（保留兼容；新 UI 不再依赖脏 TOC / 邻块碎片） ---


def load_sections(doc_id: str, *, units=None) -> list[dict]:
    if units is None:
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


def book_toc(doc_id: str, *, units=None) -> dict:
    sections = load_sections(doc_id, units=units)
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


def book_section(doc_id: str, section_id: str, *, units=None) -> dict:
    sid = (section_id or "").strip()
    sections = load_sections(doc_id, units=units)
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
    raise MissingTarget(f"没有章节/页 section_id={sid}")


def book_context(doc_id: str, chunk_id: str, neighbor: int = 1, *, chunks=None) -> dict:
    """旧接口：邻块碎片。R3 请用 book_locate + 全书阅读面。"""
    name = (doc_id or "").strip()
    cid = (chunk_id or "").strip()
    if not name or not cid:
        raise ValueError("需要 doc_id 与 chunk_id")
    if chunks is None:
        chunks = [c for c in store.load_chunks() if c.get("doc_id") == name]
    if not chunks:
        raise FileNotFoundError(f"书库中没有「{name}」的切块。")
    idx = next((i for i, c in enumerate(chunks) if c.get("id") == cid), None)
    if idx is None:
        raise MissingTarget(f"未找到切块 {cid}")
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
