"""Publisher trust boundary, exercised through real private parsing and synthetic transports."""

import json
import time
from unittest.mock import Mock

import pymupdf
import pytest
from catalog_memory import catalog as catalog
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread

import ocr
import reindex
import vlm_caption as vlm
from job_state import LEASE_SECONDS, Pending

A, B = "primary.pdf", "sibling.txt"
WORD = "meridian"


@pytest.fixture
def chart(monkeypatch):
    with pymupdf.open() as doc:
        for number in range(3):
            page = doc.new_page(width=200, height=100)
            page.insert_text((10, 32), f"Diagram and native text {number}")
        body = doc.tobytes()
    call = Mock(return_value=WORD)
    monkeypatch.setenv("FINRAG_VLM_CAPTION", "1")
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", "1")
    monkeypatch.setattr(ocr, "ocr_enabled", lambda: False)
    monkeypatch.setattr(vlm, "_ask_vlm", call)
    monkeypatch.setattr(vlm, "looks_like_chart", lambda page, **kw: page.number == 1)
    return body, call


def five(view):
    from rank_bm25 import BM25Okapi

    item = view.read(A)
    record = json.loads(item.derivatives["captions"])
    assert record["pages"] == {"2": WORD}
    assert set(record["proofs"]) == {"2"}
    assert record["attempts"] == 1
    assert [c["page"] for c in item.chunks if WORD in c["text"]] == [2]
    assert [WORD in t for t in item.vectors["documents"]] == [False, True, False]
    scores = BM25Okapi(json.loads(item.derivatives["bm25"])).get_scores([WORD])
    assert scores[1] > max(scores[0], scores[2])
    assert [r["page"] for r in view.search(WORD, 10, {A}) if WORD in r["text"]] == [2]


def corrupt(kind, chunks, artifacts):
    record = json.loads(artifacts["captions"])
    if kind == "sparse":
        terms = json.loads(artifacts["bm25"])
        terms[1].remove(WORD)
        artifacts["bm25"] = json.dumps(terms).encode()
    elif kind == "order":
        chunks.reverse()
    elif kind == "missing":
        record.pop("proofs")
    elif kind == "proof":
        record["proofs"]["2"] = "0" * 64
    elif kind == "used":
        record["attempts"] = 0
    elif kind == "inflated":
        record["attempts"] += 1
    elif kind == "source":
        record["source"]["sha256"] = "a" * 64
    elif kind == "policy":
        record["policy"] = "other"
    elif kind == "omit":
        artifacts.pop("captions")
        return
    artifacts["captions"] = json.dumps(record, ensure_ascii=False).encode()


@pytest.mark.parametrize("first", [False, True])
@pytest.mark.parametrize("kind", ["sparse", "order", "missing", "proof", "used", "inflated", "source", "policy", "omit"])
def test_parser_cannot_issue_its_own_evidence(desk, monkeypatch, chart, first, kind):
    body, call = chart
    if not first:
        desk.service.put(A, body)
    prior = desk.new().view({A})
    native = reindex.prepare_generation
    hits = []

    def damaged(candidate, path):
        chunks, artifacts = native(candidate, path)
        corrupt(kind, chunks, artifacts)
        hits.append(kind)
        return chunks, artifacts

    with monkeypatch.context() as mp:
        mp.setattr(reindex, "prepare_generation", damaged)
        action = desk.service.put if first else desk.service.rebuild
        args = (A, body) if first else (A,)
        with pytest.raises((Pending, desk.db.Conflict)):
            action(*args)
    assert hits == [kind]
    assert desk.db.snapshot().revision == prior.revision
    assert len(desk.index.rows) == (0 if first else 3)
    if not first:
        five(prior)
        assert desk.new().rebuild(A).revision == 2
        five(desk.new().view({A}))
    call.assert_called_once()
    assert desk.sql.execute("SELECT used_slots FROM catalog_caption_budget").fetchall() == [(1,)]


def test_forged_charge_and_pixels_not_accepted_before_return(desk, monkeypatch, chart):
    body, call = chart
    native = vlm._save

    def change(path, sig, policy, cache):
        if cache.proofs:
            cache.attempts = 8
            cache.proofs["2"] = "a" * 64
        native(path, sig, policy, cache)

    monkeypatch.setattr(vlm, "_save", change)
    with pytest.raises((Pending, desk.db.Conflict)):
        desk.service.put(A, body)
    call.assert_called_once()
    assert desk.db.snapshot().revision == 0


@pytest.mark.parametrize("timing", ["parsed", "writing", "sealed"])
def test_draft_has_no_live_path_or_alias(desk, monkeypatch, timing):
    paths, drafts = [], []
    native = reindex.prepare_generation
    save, seal = desk.service.objects.save_parts, desk.db.seal

    def parse(candidate, path):
        chunks, artifacts = native(candidate, path)
        paths.append(path)
        drafts.append((chunks, artifacts))
        if timing == "parsed":
            desk.files.files[path] = b"changed"
        return chunks, artifacts

    def exchange():
        desk.files.files[paths[0]] = b"changed"
        drafts[0][0][0]["text"] = "changed"
        drafts[0][1]["bm25"] = b"changed"

    def writing(*args):
        if timing == "writing":
            exchange()
        save(*args)

    def sealed(*args):
        seal(*args)
        if timing == "sealed":
            exchange()

    monkeypatch.setattr(reindex, "prepare_generation", parse)
    monkeypatch.setattr(desk.service.objects, "save_parts", writing)
    monkeypatch.setattr(desk.db, "seal", sealed)
    if timing == "parsed":
        with pytest.raises((Pending, desk.db.Conflict)):
            desk.service.put(B, b"retained")
        assert desk.db.snapshot().revision == 0
        return
    version = desk.service.put(B, b"retained")
    final = desk.files.root / version.generation / B
    assert paths[0] != final
    assert desk.files.identities[paths[0]] != desk.files.identities[final]
    assert desk.files.files[paths[0]] == b"changed"
    item = desk.new().view({B}).read(B)
    assert item.source == b"retained"
    assert item.chunks[0]["text"] == "retained"
    assert json.loads(item.derivatives["bm25"]) == [["retained"]]


def test_post_seal_vector_loss_is_not_a_publishable_receipt(desk, monkeypatch):
    first = desk.service.put(B, b"before")
    seal = desk.db.seal
    faults = []

    def missing(candidate, *args):
        seal(candidate, *args)
        key = next(k for k, row in desk.index.rows.items() if row[1]["generation"] == candidate.generation)
        faults.append(desk.index.rows.pop(key))

    with monkeypatch.context() as mp:
        mp.setattr(desk.db, "seal", missing)
        with pytest.raises(Pending):
            desk.service.put(B, b"later")
    assert len(faults) == 1
    assert desk.db.snapshot().live == (first,)
    desk.sql.now += LEASE_SECONDS
    request, = desk.db.recoverable()
    winner = desk.new().execute(request)
    assert desk.new().execute(request) == winner
    assert winner.revision == 2


def reader(service, allowed):
    return service.reader("reader", set(allowed), current=lambda subject: set(allowed) if subject == "reader" else set(),
                          expires_at=time.time() + 60, job_access=lambda subject, job: subject == "reader")


def test_scoped_reader_has_only_committed_content_and_current_authority(desk, monkeypatch):
    rights = {B}
    first = desk.service.put(B, b"first")
    accepted = desk.service.submit("queued", "held.txt", b"draft")
    held = reader(desk.new(), rights)
    assert held.documents == (B,)
    assert not any(hasattr(held, name) for name in ("_objects", "_index", "books", "submit", "execute", "get"))
    page = held.read(B)
    assert page.source == b"first"
    assert not hasattr(page, "vectors")
    assert first.generation not in repr(page)
    with pytest.raises(PermissionError):
        held.read(accepted.doc_id)
    desk.service.put(B, b"second")
    assert held.read(B).source == b"first"
    assert reader(desk.new(), rights).read(B).source == b"second"
    rights.clear()
    desk.index.calls.clear()
    with pytest.raises(PermissionError):
        held.read(B)
    assert held.search("first", 2, {B}) == []
    assert not desk.index.calls
    rights.add(B)
    future = time.time() + 61
    monkeypatch.setattr(time, "time", lambda: future)
    with pytest.raises(PermissionError):
        held.read(B)


def test_job_availability_is_not_the_historical_commit(desk, monkeypatch):
    req = desk.service.submit("available", B, b"first")
    first = desk.service.execute(req)
    latest = reader(desk.new(), {B})
    assert latest.status(req.job_id)["availability"] == "available"
    with monkeypatch.context() as mp:
        mp.setattr(desk.index, "rows", {})
        with pytest.raises(Pending):
            latest.status(req.job_id)
        assert desk.db.lookup(req.job_id).status == "ready"
        assert desk.service.execute(req) == first
    assert desk.db.snapshot().revision == 1
    assert latest.status(req.job_id)["availability"] == "available"
    desk.service.put(B, b"later")
    assert latest.status(req.job_id)["availability"] == "superseded"
    desk.service.remove(B, "removed")
    assert latest.status(req.job_id)["availability"] == "deleted"
    assert reader(desk.new(), {B}).documents == ()
    assert latest.read(B).source == b"first"
    desk.service.put(B, b"new")
    assert latest.status(req.job_id)["availability"] == "superseded"
    with pytest.raises(PermissionError):
        reader(desk.new(), set()).status(req.job_id)


@pytest.mark.parametrize("remaining", [0, 1])
def test_scope_requires_every_selected_generation_even_if_not_hit(desk, monkeypatch, remaining):
    other = "aside.txt"
    desk.service.put(B, b"valid")
    missing = desk.service.put(other, b"O" * 120)
    current = desk.new().view({B, other})
    desk.index.fail = "empty"
    assert current.search("x", 3, {B, other}) == []
    keep = [k for k, row in desk.index.rows.items() if row[1]["generation"] == missing.generation][:remaining]
    rows = {k: row for k, row in desk.index.rows.items() if k in keep or row[1]["generation"] != missing.generation}
    monkeypatch.setattr(desk.index, "rows", rows)
    with pytest.raises(Pending):
        current.search("x", 3, {other})
    desk.index.fail = None
    with pytest.raises(Pending):
        current.search("x", 1, {B, other})
    assert current.search("x", 1, {B})[0]["text"] == "valid"
    desk.index.calls.clear()
    assert current.search("x", 3, set()) == []
    assert not desk.index.calls


def test_reader_never_gains_a_book_not_permitted_at_open(desk):
    req = desk.service.put(B, b"first").request
    granted = set()
    session = desk.service.reader("s", {B}, current=lambda _: granted, expires_at=time.time() + 60,
                                  job_access=lambda *_: True)
    granted.add(B)
    assert not session.documents
    with pytest.raises(PermissionError):
        session.status(req.job_id)
    denied = desk.service.reader("s", {B}, current=lambda _: granted, expires_at=time.time() + 60)
    with pytest.raises(PermissionError):
        denied.status(req.job_id)


def test_cold_read_after_seal_does_not_trust_wrong_query_body(desk, monkeypatch):
    original = desk.index._query
    proofs = []

    def mixed(*args, **kwargs):
        result = original(*args, **kwargs)
        proofs.append(True)
        if len(proofs) == 2:
            result["documents"][0][0] = "unrelated"
        return result

    monkeypatch.setattr(desk.index, "_query", mixed)
    with pytest.raises(Pending):
        desk.service.put(B, b"kept")
    assert len(proofs) == 2
    assert desk.db.snapshot().revision == 0


def test_returned_and_stored_metadata_cannot_jointly_redirect_a_chunk(desk, monkeypatch):
    add = desk.service.index.add

    def mislabeled(attempt, chunks):
        vectors = add(attempt, chunks)
        vectors["metadatas"][1]["logical_id"] = "inconsistent"
        desk.index.rows[vectors["ids"][1]][1]["logical_id"] = "inconsistent"
        return vectors

    monkeypatch.setattr(desk.service.index, "add", mislabeled)
    with pytest.raises((Pending, desk.db.Conflict)):
        desk.service.put(B, b"B" * 120)
    assert desk.db.snapshot().revision == 0


def test_job_pending_after_commit_preserves_identity_and_no_reissue(desk, monkeypatch):
    req = desk.service.submit("stable", B, b"appended")
    publish = desk.db.publish
    commits = []

    def lost(attempt):
        commits.append(publish(attempt))
        raise TimeoutError

    monkeypatch.setattr(desk.db, "publish", lost)
    with pytest.raises(Pending):
        desk.service.execute(req)
    assert desk.new().execute(req) == commits[0]
    assert len(commits) == 1
    assert reader(desk.new(), {B}).status(req.job_id)["availability"] == "available"
    assert desk.index.embed.embed_documents.call_count == 1


def test_cold_reader_failure_preserves_prior_head_and_does_not_expose_private_input(desk):
    first = desk.service.put(B, b"published")
    service = desk.new()
    opening = Mock(side_effect=TimeoutError)
    service._cold_reader = opening
    empty = reader(service, set())
    assert empty.search("x", 3, {B}) == []
    opening.assert_not_called()
    with pytest.raises(Pending):
        service.put(B, b"candidate")
    opening.assert_called_once()
    assert desk.db.snapshot().live == (first,)
    assert reader(desk.new(), {B}).read(B).source == b"published"


def test_document_source_identity_is_independent_of_the_parser_copy(desk, chart, monkeypatch):
    body, call = chart
    prepare = reindex.prepare_generation
    seen = []

    def draft(target, path):
        seen.append(path)
        assert not hasattr(target, "owner")
        assert not hasattr(target, "index")
        chunks, artifacts = prepare(target, path)
        assert not (desk.files.root / target.generation / A).exists()
        return chunks, artifacts

    monkeypatch.setattr(reindex, "prepare_generation", draft)
    version = desk.service.put(A, body)
    assert len(seen) == 1
    assert desk.files.root / version.generation not in seen[0].parents
    assert json.loads(version.manifest)["publication"]["job"] == version.request.job_id
    five(desk.new().view({A}))
    call.assert_called_once()


def test_unverified_page_cannot_consume_a_request(desk, chart, monkeypatch):
    body, call = chart
    monkeypatch.setattr(vlm, "_render_png", lambda page: b"inconsistent")
    with pytest.raises((Pending, desk.db.Conflict)):
        desk.service.put(A, body)
    assert desk.db.snapshot().revision == 0
    assert not desk.sql.execute("SELECT used_slots FROM catalog_caption_budget").fetchall()
    call.assert_not_called()
