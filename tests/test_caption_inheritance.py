"""Real PDF -> chunks -> Chroma client -> published snapshot, synthetic media only."""

import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pymupdf
import pytest
from catalog_memory import catalog as catalog
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread

import ocr
import vlm_caption as vlm
from job_state import LEASE_SECONDS, Pending

pytest_plugins = ("caption_history",)
BOOK = "atlas.pdf"
WORD = "plumdiagram"


def paper(*labels):
    with pymupdf.open() as doc:
        for label in labels:
            page = doc.new_page(width=290, height=90)
            page.insert_text((12, 28), "Synthetic page with chart " + label)
            page.draw_rect((12, 40, 82, 55))
        return doc.tobytes()


@pytest.fixture
def ask(monkeypatch):
    monkeypatch.setenv("FINRAG_VLM_MODEL", "synthetic")
    monkeypatch.setenv("FINRAG_VLM_CAPTION", "1")
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", "1")
    monkeypatch.setattr(ocr, "ocr_enabled", lambda: False)
    monkeypatch.setattr(vlm, "looks_like_chart", lambda *a, **kw: True)
    monkeypatch.setattr(vlm, "_writer_lock", lambda *a: pytest.fail("shared cache"))
    sent = Mock(return_value=WORD)
    monkeypatch.setattr(vlm, "_ask_vlm", sent)
    return sent


def inspect_page(view, body, *, name=BOOK, page=1, word=WORD):
    assets = view.read(name)
    assert assets.source == body
    assert json.loads(assets.derivatives["captions"])["pages"] == {str(page): word}
    assert [c["page"] for c in assets.chunks if word in c["text"]] == [page]
    vectors = assets.vectors
    assert [m["page"] for m, text in zip(vectors["metadatas"], vectors["documents"], strict=True)
            if word in text] == [page]
    terms = json.loads(assets.derivatives["bm25"])
    assert [c["page"] for c, row in zip(assets.chunks, terms, strict=True) if word in row] == [page]
    hits = view.search(word, len(assets.chunks), {name})
    assert [(c["doc_id"], c["page"]) for c in hits if word in c["text"]] == [(name, page)]


@pytest.mark.parametrize("limit", [0, 1, 3])
def test_cold_rebuild_each_generation_owns_its_searchable_page(desk, ask, monkeypatch, limit):
    body = paper("alpha", "beta")
    desk.service.put(BOOK, body)
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", str(limit))
    views = [desk.new().view({BOOK})]
    for _ in range(2):
        desk.new().rebuild(BOOK)
        views.append(desk.new().view({BOOK}))
    assert [v.revision for v in views] == [1, 2, 3]
    writes = desk.index.embed.embed_documents.call_count
    for view in reversed(views):
        generation = view.books[0].generation
        desk.files.opens.clear()
        inspect_page(view, body)
        assert all(mode == "rb" and p.parent.name == generation for p, mode in desk.files.opens)
        assert desk.files.root / generation / ".captions" in desk.files.files
        assert any(WORD in text and meta["generation"] == generation for text, meta, _ in desk.index.rows.values())
    proofs = [json.loads(v.read(BOOK).derivatives["captions"])["proofs"]["1"] for v in views]
    assert len(set(proofs)) == 3
    assert desk.index.embed.embed_documents.call_count == writes
    assert desk.sql.execute("SELECT used_slots FROM catalog_caption_budget").fetchall() == [(1,)]
    ask.assert_called_once()


@pytest.mark.parametrize("change", ["parser", "policy", "disabled", "pixels", "render", "hidden"])
def test_unverifiable_inheritance_keeps_current(desk, ask, monkeypatch, change):
    body = paper("stable")
    head = desk.service.put(BOOK, body)
    service = desk.new()
    if change == "parser":
        service.parser = "different"
    elif change == "policy":
        monkeypatch.setenv("FINRAG_VLM_MODEL", "other")
    elif change == "disabled":
        monkeypatch.setenv("FINRAG_VLM_CAPTION", "0")
    elif change == "pixels":
        monkeypatch.setattr(vlm, "_render_png", lambda page: b"other")
    elif change == "render":
        monkeypatch.setattr(vlm, "_render_png", Mock(side_effect=OSError))
    else:
        monkeypatch.setattr(service, "view", Mock(side_effect=[desk.new().view({BOOK}), desk.new().view(set())]))
    with pytest.raises((desk.db.Conflict, Pending)):
        service.rebuild(BOOK)
    assert desk.db.snapshot().live == (head,)
    inspect_page(desk.new().view({BOOK}), body)
    ask.assert_called_once()


def test_no_reviving_deleted_or_other_books_and_no_budget_reset(desk, ask, monkeypatch):
    body = paper("origin")
    desk.service.put(BOOK, body)
    old = desk.new().view({BOOK})
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", "0")
    other = "sibling.pdf"
    desk.service.put(other, body)
    desk.service.rebuild(other)
    desk.service.remove(BOOK, "tombstone")
    with pytest.raises(FileNotFoundError):
        desk.service.rebuild(BOOK)
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", "1")
    desk.new().put(BOOK, body)
    for name in (BOOK, other):
        assets = desk.new().view({name}).read(name)
        assert "captions" not in assets.derivatives
        assert not any(WORD in row for row in assets.vectors["documents"])
    inspect_page(old, body)
    ask.assert_called_once()


def test_same_name_changed_source_and_page(desk, ask, monkeypatch):
    a, b = paper("one"), paper("cover", "two")
    desk.service.put(BOOK, a)
    old = desk.new().view({BOOK})
    ask.return_value = "orchard"
    monkeypatch.setattr(vlm, "looks_like_chart", lambda page, **kw: page.number == 1)
    desk.service.put(BOOK, b)
    desk.service.rebuild(BOOK)
    current = desk.new().view({BOOK})
    inspect_page(old, a)
    inspect_page(current, b, word="orchard", page=2)
    assert not any(WORD in c["text"] for c in current.read(BOOK).chunks)
    assert ask.call_count == 2


def test_only_completed_pages_are_reissued_as_independent_objects(desk, ask, monkeypatch):
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", "3")
    ask.side_effect = [TimeoutError(), WORD, "没有可读图表。"]
    body = paper("one", "two", "three")
    desk.service.put(BOOK, body)
    old = desk.new().view({BOOK})
    pages = json.loads(old.read(BOOK).derivatives["captions"])["pages"]
    assert isinstance(pages["1"], float)
    assert pages["3"] is None
    desk.service.rebuild(BOOK)
    inspect_page(desk.new().view({BOOK}), body, page=2)
    assert ask.call_count == 3
    assert desk.sql.execute("SELECT used_slots FROM catalog_caption_budget").fetchone() == (3,)


@pytest.mark.parametrize("part", [".captions", ".chunks", ".bm25", ".parts"])
def test_untrusted_old_derivative_cannot_be_replaced_by_an_empty_one(desk, ask, part):
    head = desk.service.put(BOOK, paper("old"))
    key = desk.files.root / head.generation / part
    desk.files.files[key] += b"!"
    with pytest.raises(Pending):
        desk.service.rebuild(BOOK)
    assert desk.db.snapshot().live == (head,)
    ask.assert_called_once()


def test_competing_rebuilds_and_late_worker_use_only_the_visible_parent(desk, ask, monkeypatch):
    body = paper("race")
    desk.service.put(BOOK, body)
    old = desk.new().view({BOOK})
    publish = desk.db.publish
    winners = []

    def race(candidate):
        monkeypatch.setattr(desk.db, "publish", publish)
        with ThreadPoolExecutor(max_workers=1) as actors:
            winners.append(actors.submit(desk.new().rebuild, BOOK).result(timeout=10))
        return publish(candidate)

    monkeypatch.setattr(desk.db, "publish", race)
    with pytest.raises(desk.db.Conflict):
        desk.service.rebuild(BOOK)
    assert desk.db.snapshot().live == tuple(winners)
    assert desk.db.snapshot().revision == 2
    inspect_page(old, body)
    inspect_page(desk.new().view({BOOK}), body)
    ask.assert_called_once()


def test_expired_during_render_then_recover_and_redeliver(desk, ask, monkeypatch):
    body = paper("lease")
    first = desk.service.put(BOOK, body)
    render = vlm._render_png
    hits = []

    def expire(page):
        hits.append(page.number)
        desk.sql.now += LEASE_SECONDS
        return render(page)

    with monkeypatch.context() as mp:
        mp.setattr(vlm, "_render_png", expire)
        with pytest.raises(Pending):
            desk.new().rebuild(BOOK)
    assert hits == [0]
    assert desk.db.snapshot().live == (first,)
    request, = desk.db.recoverable()
    assert desk.db.lookup(request.job_id).number == 1
    retry = desk.new().execute(request)
    assert desk.db.lookup(request.job_id).number == 2
    assert desk.new().execute(request) == retry
    assert retry.revision == 2
    inspect_page(desk.new().view({BOOK}), body)
    ask.assert_called_once()


def test_missing_prepared_caption_blocks_publication(desk, ask, monkeypatch):
    import reindex

    head = desk.service.put(BOOK, paper("old"))
    prepare = reindex.prepare_generation

    def omit(*args, **kwargs):
        chunks, derivatives = prepare(*args, **kwargs)
        return chunks, {"bm25": derivatives["bm25"]}

    monkeypatch.setattr(reindex, "prepare_generation", omit)
    with pytest.raises((desk.db.Conflict, Pending)):
        desk.service.rebuild(BOOK)
    assert desk.db.snapshot().live == (head,)
    ask.assert_called_once()


@pytest.mark.usefixtures("sealed_history")
@pytest.mark.parametrize("mutation", ["page", "source", "text", "signature", "attempts", "proof", "pending"])
def test_even_a_sealed_but_inconsistent_page_record_cannot_be_inherited(desk, ask, monkeypatch, mutation):
    import reindex

    prepare = reindex.prepare_generation

    def malformed(*args, **kwargs):
        chunks, derivatives = prepare(*args, **kwargs)
        data = json.loads(derivatives["captions"])
        if mutation == "page":
            data["pages"] = {"2": WORD}
        elif mutation == "source":
            data["source"]["name_sha256"] = "a" * 64
        elif mutation == "text":
            data["pages"]["1"] = "different"
        elif mutation == "pending":
            data["pages"]["1"] = 10.0
        elif mutation == "signature":
            data["sig"][0] += 1
        elif mutation == "proof":
            data["proofs"] = {"1": "0" * 64}
        else:
            data["attempts"] = 0
        derivatives["captions"] = json.dumps(data).encode()
        return chunks, derivatives

    with monkeypatch.context() as mp:
        mp.setattr(reindex, "prepare_generation", malformed)
        old = desk.service.put(BOOK, paper("one", "two"))
    with pytest.raises((desk.db.Conflict, Pending)):
        desk.new().rebuild(BOOK)
    assert desk.db.snapshot().live == (old,)
    ask.assert_called_once()


@pytest.mark.usefixtures("early_history")
def test_old_page_records_without_image_proof_must_match_the_actual_page(desk, ask, monkeypatch):
    import reindex

    body = paper("alpha", "beta")
    prepare = reindex.prepare_generation

    def legacy(*args, **kwargs):
        chunks, derivatives = prepare(*args, **kwargs)
        data = json.loads(derivatives["captions"])
        old = {key: data[key] for key in ("sig", "source", "policy", "pages", "attempts")}
        derivatives["captions"] = json.dumps(old).encode()
        return chunks, derivatives

    with monkeypatch.context() as mp:
        mp.setattr(reindex, "prepare_generation", legacy)
        desk.service.put(BOOK, body)
    old = desk.new().view({BOOK})
    desk.new().rebuild(BOOK)
    inspect_page(old, body)
    inspect_page(desk.new().view({BOOK}), body)
    ask.assert_called_once()


def test_revoked_while_rendering_never_materializes_a_copy(desk, ask, monkeypatch):
    head = desk.service.put(BOOK, paper("old"))
    service = desk.new()
    view = service.view
    render = vlm._render_png
    revoked = []

    def revoke(page):
        revoked.append(page.number)
        monkeypatch.setattr(service, "view", lambda scope: view(set()))
        return render(page)

    with monkeypatch.context() as mp:
        mp.setattr(vlm, "_render_png", revoke)
        with pytest.raises(Pending):
            service.rebuild(BOOK)
    assert revoked == [0]
    assert desk.db.snapshot().live == (head,)
    assert [p.parent.name for p in desk.files.files if p.name == ".captions"] == [head.generation]
    ask.assert_called_once()


def test_replay_partial_vectors_without_following_unpublished_object(desk, ask):
    body = paper("first", "second", "third")
    before = desk.service.put(BOOK, body)
    desk.index.fail = "partial"
    with pytest.raises(Pending):
        desk.new().rebuild(BOOK)
    assert desk.index.hits == ["partial"]
    assert desk.db.snapshot().live == (before,)
    desk.index.fail = None
    desk.sql.now += LEASE_SECONDS
    request, = desk.db.recoverable()
    stale = desk.db.lookup(request.job_id).generation
    desk.files.files[desk.files.root / stale / ".captions"] = b"unpublished"
    desk.files.opens.clear()
    after = desk.new().execute(request)
    assert after == desk.new().execute(request)
    assert after.revision == 2
    assert not any(p.parent.name == stale for p, _ in desk.files.opens)
    current = desk.new().view({BOOK})
    inspect_page(current, body)
    ask.assert_called_once()


@pytest.mark.parametrize("mode", ["fixed", "recursive"])
def test_long_caption_supports_sparse_retrieval_with_overlapping_chunks(desk, ask, monkeypatch, mode):
    from rank_bm25 import BM25Okapi

    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "12")
    monkeypatch.setenv("FINRAG_CHUNK_MODE", mode)
    ask.return_value = "".join(f"blue{n} " for n in range(32)) + WORD
    body = paper("first", "second", "third")
    first = desk.new().put(BOOK, body)
    second = desk.new().put(BOOK, body)
    third = desk.new().rebuild(BOOK)
    assert [first.revision, second.revision, third.revision] == [1, 2, 3]
    view = desk.new().view({BOOK})
    assets = view.read(BOOK)
    tokens = json.loads(assets.derivatives["bm25"])
    scores = BM25Okapi(tokens).get_scores([WORD])
    assert max(scores) > 0
    assert assets.chunks[scores.argmax()]["page"] == 1
    assert WORD in assets.chunks[scores.argmax()]["text"]
    assert any(WORD in hit["text"] for hit in view.search(WORD, len(tokens), {BOOK}))
    ask.assert_called_once()


def test_adding_a_second_visible_book_does_not_redirect_the_parent(desk, ask, monkeypatch):
    name = "other.pdf"
    body = paper("same")
    desk.service.put(BOOK, body)
    ask.return_value = "otherword"
    desk.service.put(name, body)
    render = vlm._render_png
    nested = []

    def interleave(page):
        monkeypatch.setattr(vlm, "_render_png", render)
        nested.append(desk.new().rebuild(name))
        return render(page)

    monkeypatch.setattr(vlm, "_render_png", interleave)
    last = desk.service.rebuild(BOOK)
    assert nested[0].revision == 3
    assert last.revision == 4
    both = desk.new().view({BOOK, name})
    inspect_page(both, body)
    inspect_page(both, body, name=name, word="otherword")
    assert ask.call_count == 2


def test_rebuild_cannot_borrow_from_an_older_retired_generation(desk, ask, monkeypatch):
    a = paper("original")
    desk.service.put(BOOK, a)
    old = desk.new().view({BOOK})
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", "0")
    desk.service.put(BOOK, paper("other"))
    desk.service.put(BOOK, a)
    desk.service.rebuild(BOOK)
    current = desk.new().view({BOOK}).read(BOOK)
    assert "captions" not in current.derivatives
    assert not any(WORD in c["text"] for c in current.chunks)
    inspect_page(old, a)
    ask.assert_called_once()
