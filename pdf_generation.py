"""Carry confirmed PDF page descriptions between private generations of one document."""

import json
import math
from collections import defaultdict
from contextvars import ContextVar
from dataclasses import dataclass

import pymupdf

import doc_catalog as ledger
from catalog_versions import Candidate, canonical
from job_state import Pending, digest
from publication_draft import ParseTarget


def page_proof(generation, source, policy, page, png, caption):
    return digest(canonical([generation, source, policy, page, digest(png), caption]))


def _check_owner(candidate):
    row = ledger.lookup(candidate.request.job_id, for_status=True)
    if not row or row.phase != "building" or candidate != Candidate(row.request, row.number, row.owner, row.generation):
        raise Pending


def _check_text(chunks, pages):
    from ingest_pdf import chunk_settings
    from page_coordinates import layout

    by_page = defaultdict(list)
    for chunk in chunks:
        by_page[chunk["page"]].append(chunk)
    for key, caption in pages.items():
        parts = by_page[int(key)]
        if not parts:
            raise ValueError("图注缺少对应页")
        target = "【图表说明】" + caption
        if any(target in part["text"] for part in parts):
            continue
        plan = layout(parts, {})
        text = plan.text
        if plan.legacy:
            mode, _, overlap = chunk_settings()
            if mode == "fixed":
                text = parts[0]["text"] + "".join(p["text"][overlap:] for p in parts[1:])
        if target not in text:
            raise ValueError("图注与页面内容不一致")


def _completed(data, source):
    pages, attempts, sig = data["pages"], data["attempts"], data["sig"]
    if (not isinstance(pages, dict) or type(attempts) is not int or attempts < len(pages)
            or not isinstance(sig, list) or len(sig) != 2 or not all(type(i) is int for i in sig)
            or sig[0] != len(source)):
        raise ValueError("图注记录不完整")
    confirmed = {}
    for key, value in pages.items():
        if not key.isascii() or not key.isdecimal() or key.startswith("0"):
            raise ValueError("图注页码无效")
        if value is None or (type(value) is float and math.isfinite(value) and value > 0):
            continue
        if not isinstance(value, str) or not value.strip():
            raise ValueError("图注状态无效")
        confirmed[key] = value
    proofs = data.get("proofs")
    if "proofs" in data and (not isinstance(proofs, dict) or proofs.keys() != confirmed.keys()):
        raise ValueError("图注状态与凭据不符")
    return confirmed


@dataclass(frozen=True)
class _Parent:
    candidate: ParseTarget
    entry: ledger.Receipt
    source: bytes
    record: dict
    pages: dict[str, str]

    def restore(self, version, doc, policy, render, cache):
        if self.record["source"] != version.source or self.record["policy"] != policy:
            raise ValueError("图注来源或策略不一致")
        proofs = self.record.get("proofs")
        images = {}
        for key, text in self.pages.items():
            if int(key) > len(doc):
                raise ValueError("缺少对应页面")
            png = render(doc[int(key) - 1])
            if proofs is not None and proofs[key] != page_proof(self.entry.generation, version.source, policy, key, png, text):
                raise ValueError("图注与页图不符")
            images[key] = digest(png)
            cache.proofs[key] = page_proof(self.candidate.generation, version.source, policy, key, png, text)
        if proofs is None:
            # Early private records bound the PDF and page but did not retain the rendered image hash.
            with pymupdf.open("pdf", stream=self.source) as prior:
                if any(digest(render(prior[int(key) - 1])) != sha for key, sha in images.items()):
                    raise ValueError("旧页图无法复核")
        cache.attempts = self.record["attempts"]
        cache.pages.update(self.pages)


_parent: ContextVar[_Parent | None] = ContextVar("caption_parent", default=None)


def restore_captions(candidate, version, doc, policy, render, cache):
    parent = _parent.get()
    if not parent or parent.candidate != candidate:
        return False
    if parent.pages:
        parent.restore(version, doc, policy, render, cache)
    return True


def _visible_parent(service, candidate, target):
    from vlm_caption import _policy, caption_enabled

    req = candidate.request
    _check_owner(candidate)
    view = service.view({req.doc_id})
    if not view.books:
        if req.operation == "put" and any(
            e.generation == req.base and e.request.doc_id == req.doc_id and e.request.operation == "delete"
            for e in ledger.snapshot().entries
        ):
            return None
        raise Pending
    entry, = view.books
    if entry.generation != req.base or entry.request.doc_id != req.doc_id or entry.request.operation == "delete":
        raise Pending
    if entry.request.input_sha != req.input_sha:
        if req.operation != "put":
            raise Pending
        return None
    if "captions" in json.loads(entry.manifest)["derivatives"] and not caption_enabled():
        raise ValueError("图注已关闭，保留原版本")
    old = view.read(req.doc_id)
    record = json.loads(old.derivatives["captions"]) if "captions" in old.derivatives else {}
    pages = _completed(record, old.source) if "captions" in old.derivatives else {}
    if pages:
        if "proofs" not in record and ("publication" in json.loads(entry.manifest)
                                       or digest(entry.manifest) not in service.legacy_manifests):
            raise ValueError("无法确认旧版来源")
        if old.parser != service.parser or record["policy"] != _policy():
            raise ValueError("图注策略或解析版本已变更")
        _check_text(old.chunks, pages)
    return _Parent(target, entry, old.source, record, pages)


def prepare_pdf(service, candidate, target, path):
    from copy import deepcopy

    from reindex import prepare_generation
    from vlm_caption import _policy, caption_enabled

    parent = _visible_parent(service, candidate, target)
    token = _parent.set(deepcopy(parent))
    try:
        chunks, artifacts = prepare_generation(target, path)
    finally:
        _parent.reset(token)
    if parent and parent.pages:
        _check_owner(candidate)
        if service.view({candidate.request.doc_id}).books != (parent.entry,):
            raise Pending
        if not caption_enabled() or parent.record["policy"] != _policy():
            raise ValueError("图注授权或策略已变化")
        if "captions" not in artifacts or json.loads(artifacts["captions"])["pages"] != parent.pages:
            raise ValueError("图注未完整保留")
        _check_text(chunks, parent.pages)
    return chunks, artifacts, parent
