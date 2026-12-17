"""Immutable publication identities and verification of private generation readbacks."""

import json
import math
import re
from dataclasses import dataclass
from struct import pack

from job_state import digest, valid_id
from source_identity import identity


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _token(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{32}", value))


@dataclass(frozen=True)
class Request:
    job_id: str
    doc_id: str
    base: str | None
    input_sha: str
    operation: str = "put"

    def __post_init__(self):
        if not valid_id(self.job_id) or not re.fullmatch("[0-9a-f]{64}", self.input_sha):
            raise ValueError("任务身份无效")
        if not 0 < len(self.doc_id) <= 255 or self.doc_id != self.doc_id.strip():
            raise ValueError("文档身份无效")
        if self.doc_id in {".", ".."} or re.search(r"[/\\\x00-\x1f]", self.doc_id):
            raise ValueError("文档身份无效")
        if self.base is not None and not _token(self.base):
            raise ValueError("基线无效")
        if self.operation not in {"put", "rebuild", "delete"} or (self.operation != "put" and not self.base):
            raise ValueError("操作无效")


@dataclass(frozen=True)
class Candidate:
    request: Request
    number: int
    owner: str
    generation: str

    def __post_init__(self):
        if type(self.number) is not int or self.number < 1 or not _token(self.owner) or not _token(self.generation):
            raise ValueError("尝试身份无效")


@dataclass(frozen=True)
class Assets:
    """One private build or its independent readback. Vectors use the Chroma get layout."""

    source: bytes
    chunks: list[dict]
    vectors: dict
    derivatives: dict[str, bytes]
    parser: str
    embedding: str
    publication: str | None = None


def vector_id(generation: str, doc_id: str, logical_id: str) -> str:
    return generation + ":" + digest(canonical([doc_id, logical_id]))


def _chunk_map(attempt, chunks):
    lookup = {}
    for chunk in chunks:
        doc, page, logical, version = identity(chunk)
        if doc != attempt.request.doc_id or type(page) is not int or page < 1:
            raise ValueError
        if not isinstance(logical, str) or not logical or not version or not chunk["text"].strip():
            raise ValueError
        key = vector_id(attempt.generation, doc, logical)
        if key in lookup:
            raise ValueError
        lookup[key] = chunk
    if not lookup:
        raise ValueError
    return lookup


def _vector_proof(attempt, chunks, vectors):
    records = {}
    dim = None
    for key, meta, text, embedding in zip(
        vectors["ids"], vectors["metadatas"], vectors["documents"], vectors["embeddings"], strict=True
    ):
        chunk = chunks[key]
        if key in records or text != chunk["text"] or meta["generation"] != attempt.generation:
            raise ValueError
        if meta["doc_id"] != chunk["doc_id"] or type(meta["page"]) is not int or meta["page"] != chunk["page"]:
            raise ValueError
        if "logical_id" in meta and meta["logical_id"] != chunk["id"]:
            raise ValueError
        if dim is None:
            dim = len(embedding)
        if not dim or len(embedding) != dim or not all(map(math.isfinite, embedding)):
            raise ValueError
        records[key] = (meta, digest(pack(f"<{dim}f", *embedding)))
    if records.keys() != chunks.keys():
        raise ValueError
    return {"vectors": digest(canonical(records)), "dimension": dim}


def _fingerprint(attempt, assets: Assets) -> dict:
    source = digest(assets.source)
    if not assets.source or source != attempt.request.input_sha:
        raise ValueError
    if not assets.parser.strip() or not assets.embedding.strip() or "bm25" not in assets.derivatives:
        raise ValueError
    derived = {}
    for name, data in assets.derivatives.items():
        if not valid_id(name) or not isinstance(data, bytes) or not data:
            raise ValueError
        derived[name] = digest(data)
    chunks = _chunk_map(attempt, assets.chunks)
    return dict(
        source=source, size=len(assets.source), count=len(chunks), chunks=digest(canonical(assets.chunks)),
        derivatives=derived, parser=assets.parser, embedding=assets.embedding,
        **_vector_proof(attempt, chunks, assets.vectors),
    )


def verify(attempt: Candidate, expected: Assets | None, observed: Assets | None, query_ids) -> str:
    """Compare the build plan, full readback and a scoped query before acquiring SQL locks."""
    manifest = dict(generation=attempt.generation, doc_id=attempt.request.doc_id, operation=attempt.request.operation)
    if attempt.request.operation == "delete":
        if expected is not None or observed is not None or query_ids is not None:
            raise ValueError("删除标记不携带新内容")
        return canonical(manifest)
    try:
        if expected is None or observed is None:
            raise ValueError
        if (expected.chunks is observed.chunks or expected.vectors is observed.vectors
                or expected.derivatives is observed.derivatives):
            raise ValueError
        proof = _fingerprint(attempt, expected)
        if proof != _fingerprint(attempt, observed):
            raise ValueError
        if not query_ids or len(set(query_ids)) != len(query_ids) or not set(query_ids) <= set(observed.vectors["ids"]):
            raise ValueError
        if expected.publication:
            manifest["publication"] = binding(attempt)
            if expected.publication != canonical(manifest["publication"]):
                raise ValueError("发布凭据不一致")
        return canonical({**manifest, **proof})
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("候选版本核验未通过") from None


def binding(attempt: Candidate):
    return {"format": 2, "job": attempt.request.job_id, "attempt": attempt.number,
            "claim": digest(canonical([attempt.generation, attempt.owner]))}


def verify_published(entry, observed: Assets) -> None:
    from job_state import Pending

    proof = _fingerprint(entry, observed)
    proof.update(generation=entry.generation, doc_id=entry.request.doc_id, operation=entry.request.operation)
    manifest = json.loads(entry.manifest)
    if "publication" in manifest:
        issued = manifest["publication"]
        if issued["format"] != 2 or issued["job"] != entry.request.job_id:
            raise Pending
        proof["publication"] = issued
    if canonical(proof) != entry.manifest:
        raise Pending
