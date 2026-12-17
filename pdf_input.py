"""One source for PDF text, image rendering and derived records."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import file_digest, sha256
from pathlib import Path

import pymupdf

from catalog_versions import Candidate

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


@dataclass
class PrivateParse:
    candidate: Candidate
    path: Path
    artifacts: dict[str, bytes] = field(default_factory=dict)
    invalid: bool = False

    def check(self, version: PdfVersion):
        source = self.path
        expected = self.candidate.request.input_sha
        if "preview" in self.artifacts:
            source = source.with_suffix(".pdf")
            expected = sha256(self.artifacts["preview"]).hexdigest()
        if version is None or version.path != source or version.digest != expected or not version.current():
            self.invalid = True
            raise ValueError("原件版本无法确认")


private_target: ContextVar[PrivateParse | None] = ContextVar("private_target", default=None)


@contextmanager
def private_parse(candidate: Candidate, path: Path):
    if path.name != candidate.request.doc_id or path.parent.name != candidate.generation:
        raise ValueError("缺少私有版本目标")
    target = PrivateParse(candidate, path)
    token = private_target.set(target)
    try:
        yield target.artifacts
        if target.invalid:
            raise ValueError("解析版本核验失败")
    finally:
        private_target.reset(token)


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
            if private_target.get():
                raise
            logger.warning("扫描页识别暂不可用")
    return text, False


@contextmanager
def pdf_pages(path: Path, *, captions: bool, enhance: bool):
    from vlm_caption import document_captions

    target = private_target.get()
    with open_pdf(path) as (version, doc):
        if target:
            target.check(version)
        texts = [_text(version, page, number) for number, page in enumerate(doc, 1)]
        notes = {}
        if captions and version is not None:
            try:
                notes = document_captions(version, doc, texts, enhance=enhance)
            except Exception:
                if target:
                    raise
                logger.warning("图表说明暂不可用")
        for number, caption in notes.items():
            text, used_ocr = texts[number - 1]
            texts[number - 1] = (text + "\n【图表说明】" + caption, used_ocr)
        yield zip(doc, texts, strict=True)
        if target:
            target.check(version)
