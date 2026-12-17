"""Append-only private files. The root is provisioned separately from the legacy library."""

import json
import os
from pathlib import Path

from catalog_versions import Candidate, Request, canonical
from job_state import Pending, digest


def _write(path: Path, data: bytes):
    with path.open("xb") as stream:
        if stream.write(data) != len(data):
            raise OSError
        stream.flush()
        os.fsync(stream.fileno())


def _read(path: Path) -> bytes:
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise Pending
    return path.read_bytes()


class PrivateObjects:
    def __init__(self, root: Path):
        legacy = Path(__file__).resolve().parent / "data"
        if not root.is_absolute() or root.resolve() != root or not root.is_dir() or root.is_relative_to(legacy):
            raise ValueError("需要独立的版本目录")
        self.root = root

    def _path(self, name):
        if self.root.resolve() != self.root or Path(name).name != name or name in {"", ".", ".."}:
            raise Pending
        path = self.root / name
        if path.resolve() != path:
            raise Pending
        return path

    def _input(self, req: Request):
        return self._path("input-" + digest(req.job_id))

    def store_input(self, req: Request, body: bytes):
        if not body or digest(body) != req.input_sha:
            raise ValueError("输入摘要不符")
        try:
            _write(self._input(req), body)
        except FileExistsError:
            if _read(self._input(req)) != body:
                raise ValueError("已有不同输入") from None
        if self.input(req) != body:
            raise Pending

    def input(self, req: Request) -> bytes:
        body = _read(self._input(req))
        if digest(body) != req.input_sha:
            raise Pending
        return body

    def materialize(self, candidate: Candidate, body: bytes) -> Path:
        req = candidate.request
        if digest(body) != req.input_sha or ":" in req.doc_id or req.doc_id.startswith("."):
            raise ValueError("原件不匹配")
        folder = self._path(candidate.generation)
        folder.mkdir(mode=0o700)
        source = folder / req.doc_id
        _write(source, body)
        if _read(source) != body:
            raise Pending
        return source

    def working_copy(self, candidate, body, workspace):
        if workspace is None:
            workspace = self._path(".drafts")
            workspace.mkdir(mode=0o700, exist_ok=True)
        elif workspace.is_relative_to(self.root) or self.root.is_relative_to(workspace):
            raise ValueError("工作区与发布区必须分开")
        return PrivateObjects(workspace).materialize(candidate, body)

    def install(self, candidate, body, draft, chunks, artifacts, parser):
        if _read(draft) != body:
            raise Pending
        preview = artifacts.get("preview")
        if preview is not None:
            if draft.suffix.lower() not in {".docx", ".pptx"} or _read(draft.with_suffix(".pdf")) != preview:
                raise Pending
        final = self.materialize(candidate, body)
        if preview is not None:
            _write(final.with_suffix(".pdf"), preview)
        self.save_parts(candidate.generation, chunks, artifacts, parser)

    def save_parts(self, generation, chunks, derivatives, parser):
        folder = self._path(generation)
        _write(folder / ".chunks", canonical(chunks).encode())
        for name, data in derivatives.items():
            if name != "preview":
                _write(folder / ("." + name), data)
        _write(folder / ".parts", canonical([parser, sorted(derivatives)]).encode())

    def _source_bytes(self, version):
        return _read(self._path(version.generation) / version.request.doc_id)

    def source(self, version):
        body = self._source_bytes(version)
        if digest(body) != version.request.input_sha:
            raise Pending
        return body

    def read_parts(self, version):
        folder = self._path(version.generation)
        chunks = json.loads(_read(folder / ".chunks"))
        parser, names = json.loads(_read(folder / ".parts"))
        if not set(names) <= {"bm25", "captions", "ocr", "preview"}:
            raise Pending
        artifacts = {
            name: _read((folder / version.request.doc_id).with_suffix(".pdf") if name == "preview" else folder / ("." + name))
            for name in names
        }
        return chunks, artifacts, parser
