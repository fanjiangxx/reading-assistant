"""One source for PDF text, image rendering and derived records."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import file_digest, sha256
from pathlib import Path

import pymupdf

logger = logging.getLogger(__name__)

# Files above the existing upload ceiling remain readable without derived records.
SNAPSHOT_LIMIT = 50 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class PdfVersion:
    path: Path
    signature: tuple[int, int]
    digest: str

    @property
    def source(self) -> dict[str, str]:
        return {"name_sha256": sha256(self.path.name.encode()).hexdigest(), "sha256": self.digest}

    def current(self) -> bool:
        try:
            stat = self.path.stat()
            if self.signature != (stat.st_size, stat.st_mtime_ns):
                return False
            with self.path.open("rb") as stream:
                return file_digest(stream, "sha256").hexdigest() == self.digest
        except OSError:
            return False


@contextmanager
def open_pdf(path: Path):
    stat = path.stat()
    version = None
    if stat.st_size > SNAPSHOT_LIMIT:
        doc = pymupdf.open(path)
    else:
        with path.open("rb") as stream:
            data = stream.read(stat.st_size + 1)
        if len(data) != stat.st_size:
            raise OSError("资料正在更新")
        version = PdfVersion(path, (len(data), stat.st_mtime_ns), sha256(data).hexdigest())
        doc = pymupdf.open("pdf", stream=data)
    try:
        yield version, doc
    finally:
        doc.close()


def _text(version, page, number: int) -> tuple[str, bool]:
    text = page.get_text() or ""
    if len(text.strip()) < 20:
        from ocr import snapshot_text

        try:
            found = snapshot_text(version, page, number)
            if found.strip():
                return found, True
        except Exception:
            logger.warning("扫描页识别暂不可用")
    return text, False


@contextmanager
def pdf_pages(path: Path, *, captions: bool, enhance: bool):
    from vlm_caption import document_captions

    with open_pdf(path) as (version, doc):
        texts = [_text(version, page, number) for number, page in enumerate(doc, 1)]
        notes = {}
        if captions and version is not None:
            try:
                notes = document_captions(version, doc, texts, enhance=enhance)
            except Exception:
                logger.warning("图表说明暂不可用")
        for number, caption in notes.items():
            text, used_ocr = texts[number - 1]
            texts[number - 1] = (text + "\n【图表说明】" + caption, used_ocr)
        yield zip(doc, texts, strict=True)
