"""One build: pin extraction output, audit the returned draft, then detach it."""

import json
from contextvars import ContextVar
from dataclasses import dataclass, field

from catalog_versions import Candidate, Request, canonical
from job_state import Pending, digest


@dataclass(frozen=True, slots=True)
class ParseTarget:
    request: Request
    generation: str


@dataclass
class _Journal:
    owner: Candidate
    target: ParseTarget
    body: bytes
    blocks: str | None = None
    auxiliary: dict[str, bytes] = field(default_factory=dict)
    pages: dict = field(default_factory=dict)
    policy: str | None = None
    billed: dict = field(default_factory=dict)


_active: ContextVar[_Journal | None] = ContextVar("publication_record", default=None)


def _journal(target):
    record = _active.get()
    if record is not None and target is not record.target:
        raise Pending
    return record


def reserve(target, policy, limit, number, png, *, refund=False):
    from doc_catalog import caption_slot

    record = _journal(target)
    if record is None:
        return caption_slot(target, policy, limit, refund=refund)
    if not refund:
        import pymupdf

        from vlm_caption import RENDER_DPI

        with pymupdf.open("pdf", stream=record.body) as pdf:
            if not 1 <= number <= len(pdf) or pdf[number - 1].get_pixmap(dpi=RENDER_DPI).tobytes("png") != png:
                raise ValueError("送审图片与原件不符")
    if record.policy not in (None, policy):
        raise ValueError("图注策略变更")
    record.policy = policy
    return caption_slot(record.owner, policy, limit, refund=refund)


def charged(target, page, png, result):
    record = _journal(target)
    if record is not None:
        if page in record.billed:
            raise ValueError("图注请求重复")
        record.billed[page] = digest(png)
        record.pages[page] = result


def extracted(target, chunks, artifacts):
    record = _journal(target)
    if record is not None:
        if record.blocks is not None:
            raise ValueError("重复的解析结果")
        record.blocks = canonical(chunks)
        record.auxiliary = {k: v for k, v in artifacts.items() if k != "captions"}


def _verify_captions(record, body, path, parent, chunks, artifacts):
    import pymupdf

    import vlm_caption as vlm
    from pdf_generation import _check_text, page_proof

    policy = record.policy
    pages = record.pages
    attempts = len(record.billed)
    if parent and parent.pages:
        if record.billed:
            raise ValueError("继承图注时重复计费")
        pages = parent.pages
        attempts = parent.record["attempts"]
        policy = parent.record["policy"]
    if not pages and "captions" not in artifacts:
        return
    if not policy or not vlm.caption_enabled() or policy != vlm._policy():
        raise ValueError("图注策略不一致")
    req = record.owner.request
    source = {"name_sha256": digest(req.doc_id), "sha256": digest(body)}
    proofs, texts = {}, {}
    with pymupdf.open("pdf", stream=body) as pdf:
        for key, value in pages.items():
            if not 1 <= int(key) <= len(pdf):
                raise ValueError("图注缺页")
            png = pdf[int(key) - 1].get_pixmap(dpi=vlm.RENDER_DPI).tobytes("png")
            if key in record.billed and digest(png) != record.billed[key]:
                raise ValueError("请求与原件页图不一致")
            if isinstance(value, str):
                texts[key] = value
                proofs[key] = page_proof(record.owner.generation, source, policy, key, png, value)
    expected = dict(sig=[len(body), path.stat().st_mtime_ns], policy=policy, source=source, pages=pages,
                    attempts=attempts, proofs=proofs)
    if "captions" not in artifacts or canonical(json.loads(artifacts["captions"])) != canonical(expected):
        raise ValueError("图注草稿与实际记录不符")
    _check_text(chunks, texts)


def prepare(service, candidate, path, body):
    from bm25_store import tokenize
    from reindex import prepare_generation

    target = ParseTarget(candidate.request, candidate.generation)
    record = _Journal(candidate, target, body)
    token = _active.set(record)
    parent = None
    try:
        if target.request.base and path.suffix.lower() == ".pdf":
            from pdf_generation import prepare_pdf

            chunks, derived, parent = prepare_pdf(service, candidate, target, path)
        else:
            chunks, derived = prepare_generation(target, path)
    finally:
        _active.reset(token)
    artifacts = dict(derived)
    if record.blocks is None or record.blocks != canonical(chunks):
        raise ValueError("有序切块不一致")
    chunks = json.loads(record.blocks)
    if any(type(value) is not bytes for value in artifacts.values()):
        raise ValueError("派生物类型无效")
    if {k: v for k, v in artifacts.items() if k not in {"bm25", "captions"}} != record.auxiliary:
        raise ValueError("附属记录不一致")
    if artifacts.get("bm25") != canonical([tokenize(c["text"]) for c in chunks]).encode():
        raise ValueError("索引词项不一致")
    _verify_captions(record, body, path, parent, chunks, artifacts)
    return chunks, artifacts
