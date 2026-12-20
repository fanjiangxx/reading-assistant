"""Project one authorized, published snapshot. Never reopen it by file name."""

import re
from base64 import b64encode
from io import BytesIO, TextIOWrapper
from pathlib import Path
from typing import Literal

import pymupdf
from pydantic import BaseModel, ConfigDict, Field

import book_view
from job_state import Pending
from source_identity import digest
from table_layout import Grid, layouts


class LegacyLibrary(Pending):
    """A nonempty legacy input area has no publication cutover proof."""


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Selection(_Record):
    doc_id: str = Field(min_length=1, max_length=255, pattern=r"^[^/\\:\x00-\x1f]+$")
    part: Literal["text", "chunks", "locate", "toc", "section", "context", "pages", "page", "structure",
                  "inventory", "matches", "stamp", "proof"]
    version: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    chunk_id: str = Field(default="", max_length=300)
    section_id: str = Field(default="", max_length=32)
    neighbor: int = Field(default=1, ge=0, le=3)
    page: int = 1
    question: str = Field(default="", exclude=True, max_length=65536)
    count: int = Field(default=5, ge=1, le=200)
    dpi: int = Field(default=110, ge=60, le=200)


class _Chunk(_Record):
    id: str
    page: int
    text: str


class _Chunks(_Record):
    chunks: list[_Chunk] = Field(min_length=1)


class _Stamp(_Record):
    revision: int = Field(ge=0)


class _Row(_Chunk):
    doc_id: str
    page_span: dict | None = None
    page_origin: dict | None = None


class _Match(_Chunk):
    doc_id: str
    distance: float = Field(allow_inf_nan=False)


class _Inventory(_Stamp):
    rows: list[_Row] = Field(min_length=1)


class _Matches(_Stamp):
    rows: list[_Match]


class _Location(_Record):
    indexed_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    span_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    chunk_id: str
    page: int
    start: int = Field(ge=0)
    end: int
    preview: str
    char_count: int


class _Context(_Record):
    chunk_id: str
    page: int
    focus_text: str
    before: list[_Chunk]
    after: list[_Chunk]
    section_id: str


class _Title(_Record):
    section_id: str
    title: str
    page: int


class _Section(_Title):
    text: str
    prev_id: str | None
    next_id: str | None


class _Toc(_Record):
    sections: list[_Title] = Field(min_length=1)


class _Text(_Record):
    tables: list[Grid] = Field(default_factory=list, max_length=100)
    text: str
    char_count: int


class _Pages(_Record):
    kind: Literal["pdf", "office", "none"]
    pages: int = Field(ge=0)


class _Image(_Record):
    page: int
    png: str


class _Structure(_Record):
    page: int
    blocks: list[str]


class _Envelope(_Record):
    doc_id: str
    part: str
    version: str = Field(pattern=r"^[a-f0-9]{64}$")
    data: dict | None


_SCHEMA = dict(inventory=_Inventory, matches=_Matches, stamp=_Stamp, proof=_Stamp,
               text=_Text, toc=_Toc, section=_Section, chunks=_Chunks, locate=_Location,
               context=_Context, pages=_Pages, page=_Image, structure=_Structure)


def checked(selection, result):
    if result == {"absent": selection.doc_id}:
        return result
    obj = _Envelope.model_validate(result)
    if obj.doc_id != selection.doc_id or obj.part != selection.part:
        raise Pending
    if selection.version and obj.version != selection.version:
        raise Pending
    if obj.data is None:
        if selection.part not in {"page", "section", "context", "locate", "structure"}:
            raise Pending
        return result
    data = _SCHEMA[obj.part].model_validate(obj.data)
    if isinstance(data, (_Inventory, _Matches)):
        if any(row.doc_id != obj.doc_id or not row.id or not row.text for row in data.rows):
            raise Pending
        if len({row.id for row in data.rows}) != len(data.rows):
            raise Pending
        if isinstance(data, _Matches) and len(data.rows) > selection.count:
            raise Pending
    if isinstance(data, _Text) and len(data.text) != data.char_count:
        raise Pending
    if isinstance(data, (_Location, _Context)) and data.chunk_id != selection.chunk_id:
        raise Pending
    if isinstance(data, _Section) and data.section_id != selection.section_id:
        raise Pending
    if isinstance(data, (_Image, _Structure)) and data.page != selection.page:
        raise Pending
    if isinstance(data, _Structure) and data.blocks and Path(obj.doc_id).suffix.lower() not in {".docx", ".pptx"}:
        raise Pending
    if isinstance(data, _Pages) and (data.pages == 0) != (data.kind == "none"):
        raise Pending
    if isinstance(data, _Text):
        last = 0
        for table in data.tables:
            if not last <= table.start < table.end <= data.char_count:
                raise Pending
            last = table.start
            for row in table.rows:
                if not 1 <= len(row) <= 64:
                    raise Pending
                for cell in row:
                    if not last <= cell.end <= table.end:
                        raise Pending
                    last = cell.end
            if last != table.end:
                raise Pending
    return obj.model_dump()


def retrieval(reader, selection, version):
    name, part = selection.doc_id, selection.part
    data = dict(revision=reader.revision)
    if part == "inventory":
        fields = ("doc_id", "id", "page", "text", "page_origin", "page_span")
        data["rows"] = [{k: c[k] for k in fields if k in c} for c in reader.read(name).chunks]
    elif not selection.version:
        raise Pending
    elif part == "proof":
        reader.read(name)
    elif part == "matches":
        if not selection.question.strip():
            raise Pending
        data["rows"] = reader.search(selection.question, selection.count, {name})
    return dict(doc_id=name, version=version, part=part, data=data)


def _preview(doc, suffix, request):
    if suffix not in {".pdf", ".pptx", ".docx"}:
        return dict(kind="none", pages=0) if request.part == "pages" else None
    source = doc.source if suffix == ".pdf" else doc.preview
    if not source:
        raise Pending
    with pymupdf.open("pdf", stream=source) as pdf:
        if request.part == "pages":
            return dict(kind="pdf" if suffix == ".pdf" else "office", pages=pdf.page_count)
        if not 1 <= request.page <= pdf.page_count:
            return None
        page = pdf.load_page(request.page - 1)
        if page.rect.get_area() * (request.dpi / 72) ** 2 > 24_000_000:
            raise Pending
        png = page.get_pixmap(dpi=request.dpi).tobytes("png")
        return dict(page=request.page, png=b64encode(png).decode("ascii"))


def _units(doc, suffix):
    if suffix in book_view._TEXT_SUFFIXES:
        with TextIOWrapper(BytesIO(doc.source), encoding="utf-8-sig") as stream:
            return [(1, stream.read())]
    if suffix == ".epub":
        return book_view._epub_unit_texts(BytesIO(doc.source))
    data = doc.source if suffix == ".pdf" else doc.preview
    if not data:
        raise Pending
    ocr, captions = dict(doc.ocr), dict(doc.captions)
    units = []
    with pymupdf.open("pdf", stream=data) as pdf:
        for number, page in enumerate(pdf, 1):
            text = page.get_text() or ""
            if len(text.strip()) < 20:
                text = ocr.get(number, text)
            if number in captions:
                text += "\n【图表说明】" + captions[number]
            units.append((number, text))
    return units


def _office_locations(doc, suffix, selection):
    """A table/chart appended for retrieval is not part of the original page span."""
    from office_struct import published_blocks
    from page_coordinates import checked_position

    for chunk in doc.chunks:
        if chunk["id"] == selection.chunk_id and "page_span" in chunk and not checked_position(chunk):
            span = chunk["page_span"]
            length = span["end"] - span["start"]
            original = dict(chunk, text=chunk["text"][:length])
            if not checked_position(original) or not doc.preview:
                raise Pending
            blocks = published_blocks(doc.source, suffix, doc.preview, chunk["page"])
            extra = chunk["text"][length:]
            if not blocks or not extra:
                raise Pending
            for block in blocks:
                if not extra.startswith("\n" + block):
                    raise Pending
                extra = extra[len(block) + 1:]
                if not extra:
                    break
            if extra:
                raise Pending
            chunk = original
        yield chunk


def _project(doc, selection):
    part, name = selection.part, selection.doc_id
    suffix = Path(name).suffix.lower()
    if part in {"pages", "page"}:
        return _preview(doc, suffix, selection)
    if part == "structure":
        blocks = []
        if suffix in {".docx", ".pptx"}:
            from office_struct import published_blocks

            if not doc.preview:
                raise Pending
            blocks = published_blocks(doc.source, suffix, doc.preview, selection.page)
            if blocks is None:
                return None
        return dict(page=selection.page, blocks=blocks)
    if part == "chunks":
        return dict(chunks=[dict(id=c["id"], page=c["page"], text=c["text"]) for c in doc.chunks])
    if part == "context":
        return book_view.book_context(name, selection.chunk_id, selection.neighbor, chunks=doc.chunks)
    units = _units(doc, suffix)
    if not units or not any(text.strip() for _, text in units):
        raise Pending
    if part == "text":
        text = book_view._SECTION_SEP.join(text for _, text in units)
        tables = layouts(doc.source, suffix, units, text, book_view._SECTION_SEP)
        return dict(text=text, char_count=len(text), **({"tables": tables} if tables else {}))
    if part == "locate":
        chunks = _office_locations(doc, suffix, selection) if suffix in {".docx", ".pptx"} else doc.chunks
        result = book_view.published_location(name, units, chunks, selection.chunk_id)
        if suffix in {".docx", ".pptx"}:
            indexed = next(c["text"] for c in doc.chunks if c["id"] == selection.chunk_id)
            if len(indexed) > result["end"] - result["start"]:
                result["indexed_sha256"] = digest(indexed)
                result["span_sha256"] = digest(indexed[:result["end"] - result["start"]])
        return result
    if part == "toc":
        return book_view.book_toc(name, units=units)
    return book_view.book_section(name, selection.section_id, units=units)


def project(doc, selection, version):
    try:
        data = _project(doc, selection)
    except book_view.MissingTarget:
        data = None
    if data and "doc_id" in data:
        if data.pop("doc_id") != selection.doc_id or data.pop("ok") is not True:
            raise Pending
    return dict(doc_id=selection.doc_id, version=version, part=selection.part, data=data)


def validate_name(name, action):
    from doc_catalog import Conflict

    if not isinstance(name, str) or not 0 < len(name) <= 255 or name.strip() != name:
        raise Conflict
    if name in {".", ".."} or re.search(r"[/\\:\x00-\x1f]", name):
        raise Conflict
    if action == "put":
        suffix = Path(name).suffix.lower()
        if (suffix not in {".pdf", ".txt", ".md", ".markdown", ".epub", ".docx", ".pptx"}
                or len(name) > 180 + len(suffix) or name.startswith((".", "_"))
                or not re.fullmatch(r"[\w.\-]+", name)):
            raise Conflict
