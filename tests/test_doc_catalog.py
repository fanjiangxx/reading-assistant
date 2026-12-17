"""Black-box directory and publication contract. Interleavings here are deterministic."""

import json
from dataclasses import replace

import pytest
from catalog_memory import bundle, prepare, request
from catalog_memory import catalog as catalog

from job_state import LEASE_SECONDS, digest


@pytest.mark.parametrize("seed", [False, True], ids=["first_insert", "same_baseline"])
def test_same_doc_only_one_wins(catalog, seed):
    api, memory = catalog
    old = api.publish(prepare(api, request(api, "old", b"O"), b"O")) if seed else None
    base = old.generation if old else None
    read = api.snapshot()
    first = prepare(api, request(api, "A", b"A", base), b"A")
    second = prepare(api, request(api, "B", b"B", base), b"B")
    assert api.snapshot() == read
    winner = api.publish(second)
    with pytest.raises(api.Conflict):
        api.publish(first)
    assert api.receipt(first.request) is None
    assert api.publish(second) == api.receipt(second.request) == winner
    assert api.register(second.request) == "ready"
    assert api.snapshot().entries == (winner,)
    assert winner.revision == read.revision + 1
    assert read.entries == ((old,) if seed else ())
    assert memory.execute("SELECT count(*) FROM catalog_versions WHERE phase='published'").fetchone() == (
        read.revision + 1,
    )


def test_readers_pin_all_components_and_keep_other_books(catalog):
    api, memory = catalog
    blobs = {}
    first = prepare(api, request(api, "seed", b"O"), b"O")
    blobs[first.generation] = bundle(first, b"O")
    old = api.publish(first)
    reading = api.snapshot()
    a = prepare(api, request(api, "a", b"A", old.generation), b"A")
    b = prepare(api, request(api, "b", b"B", name="beta"), b"B")
    blobs[a.generation], blobs[b.generation] = bundle(a, b"A"), bundle(b, b"B")
    side = api.publish(b)
    between = api.snapshot()
    current = api.publish(a)
    assert api.publish(first) == old == api.receipt(first.request)
    memory.commands.clear()
    latest = api.snapshot()
    assert len(memory.commands) == 1
    assert memory.commands[0].startswith("SELECT")
    assert reading.live == (old,)
    assert between.live == (old, side)
    assert latest.live == (current, side)
    assert [s.revision for s in (reading, between, latest)] == [1, 2, 3]
    for view, body in [(reading, b"O"), (between, b"O"), (latest, b"A")]:
        item = view.entries[0]
        proof = json.loads(item.manifest)
        assets = blobs[item.generation]
        assert proof["source"] == digest(assets.source) == digest(body)
        assert proof["derivatives"]["bm25"] == digest(body + b"index")
        assert proof["derivatives"]["preview"] == digest(body)
        assert assets.vectors["documents"] == [str(i) + body.decode() for i in range(3)]
        assert assets.chunks[1]["text"] == "1" + body.decode()


def test_identity_ownership_and_takeover(catalog):
    api, memory = catalog
    req = request(api)
    attempt = prepare(api, req, b"A")
    for change in [dict(doc_id="beta"), dict(input_sha=digest(b"B")), dict(base="f" * 32)]:
        other = replace(req, **change)
        for fn in [api.register, api.claim, api.receipt]:
            with pytest.raises(api.Conflict):
                fn(other)
        with pytest.raises(api.Conflict):
            api.publish(replace(attempt, request=other))
    with pytest.raises(api.Conflict):
        api.claim(req)
    for change in [dict(owner="f" * 32), dict(number=2), dict(generation="e" * 32)]:
        with pytest.raises(api.Conflict):
            api.publish(replace(attempt, **change))
    memory.now += LEASE_SECONDS
    with pytest.raises(api.Conflict):
        api.publish(attempt)
    next_try = api.claim(req)
    assert next_try.number == 2
    assert next_try.generation != attempt.generation
    assert memory.execute("SELECT phase FROM catalog_versions WHERE attempt_no=1").fetchone() == ("frozen",)
    expected = bundle(next_try, b"A")
    with pytest.raises(ValueError, match="核验未通过"):
        api.seal(next_try, expected, bundle(attempt, b"A"), expected.vectors["ids"])
    api.seal(next_try, expected, bundle(next_try, b"A"), expected.vectors["ids"])
    assert api.publish(next_try).revision == 1
    for fn in [api.publish, api.fail]:
        with pytest.raises(api.Conflict):
            fn(attempt)
    assert api.receipt(req).generation == next_try.generation


def test_expiry_at_final_write_rolls_back_every_projection(catalog):
    api, memory = catalog
    attempt = prepare(api, request(api), b"A")
    hit = []

    def pause(sql):
        if sql.startswith("after INSERT INTO catalog_heads"):
            hit.append(sql)
            memory.now += LEASE_SECONDS

    memory.boundary = pause
    with pytest.raises(api.Conflict):
        api.publish(attempt)
    assert len(hit) == 1
    assert api.snapshot().revision == 0
    assert api.snapshot().entries == ()
    assert api.status(attempt.request) == "running"
    assert api.receipt(attempt.request) is None


@pytest.mark.parametrize("damage", [
    "source", "empty", "middle", "duplicate", "extra", "partial", "wrong_page", "wrong_doc",
    "foreign", "bad_vector", "dimension", "nan", "text", "preview", "missing_index",
    "parse", "embedding", "not_visible", "foreign_match", "same_object",
])
def test_incomplete_or_unverified_cannot_publish(catalog, damage):
    api, memory = catalog
    old = api.publish(prepare(api, request(api, "old", b"O"), b"O"))
    req = request(api, base=old.generation)
    api.register(req)
    attempt = api.claim(req)
    expected, actual = bundle(attempt, b"A"), bundle(attempt, b"A")
    vectors = actual.vectors
    matches = vectors["ids"][:1]
    if damage == "source":
        actual = replace(actual, source=b"B")
    elif damage == "empty":
        actual.chunks.clear()
    elif damage == "middle":
        actual.chunks[1]["text"] = "changed"
        vectors["documents"][1] = "changed"
    elif damage == "duplicate":
        vectors["ids"][1] = vectors["ids"][0]
    elif damage == "extra":
        for values in vectors.values():
            values.append(values[0])
    elif damage == "partial":
        for values in vectors.values():
            values.pop()
    elif damage == "wrong_page":
        vectors["metadatas"][0]["page"] = 2
    elif damage == "wrong_doc":
        vectors["metadatas"][0]["doc_id"] = "other"
    elif damage == "foreign":
        vectors["metadatas"][0]["generation"] = old.generation
    elif damage == "bad_vector":
        vectors["embeddings"][1][1] = 0.625
    elif damage == "dimension":
        vectors["embeddings"][2].pop()
    elif damage == "nan":
        vectors["embeddings"][1][0] = float("nan")
    elif damage == "text":
        vectors["documents"][0] = "other"
    elif damage == "preview":
        actual.derivatives.pop("preview")
    elif damage == "missing_index":
        actual.derivatives.pop("bm25")
    elif damage == "parse":
        actual = replace(actual, parser="parse2")
    elif damage == "embedding":
        actual = replace(actual, embedding="embed2")
    elif damage == "not_visible":
        matches = []
    elif damage == "foreign_match":
        matches.append("outside")
    else:
        actual = expected
    before = len(memory.commands)
    with pytest.raises(ValueError, match="核验未通过"):
        api.seal(attempt, expected, actual, matches)
    assert len(memory.commands) == before
    with pytest.raises(api.Conflict):
        api.publish(attempt)
    api.fail(attempt)
    assert api.register(req) == "failed"
    assert api.receipt(req) is None
    assert api.snapshot().live == (old,)
    with pytest.raises(api.Conflict):
        api.claim(req)
    assert memory.execute("SELECT phase FROM catalog_versions WHERE job_id='first'").fetchone() == ("frozen",)


def test_sealed_manifest_and_out_of_order_vectors(catalog):
    api, _ = catalog
    req = request(api)
    assert api.register(req) == "queued"
    attempt = api.claim(req)
    expected, actual = bundle(attempt, b"A"), bundle(attempt, b"A")
    for values in actual.vectors.values():
        values.reverse()
    api.seal(attempt, expected, actual, actual.vectors["ids"])
    with pytest.raises(api.Conflict):
        api.seal(attempt, expected, actual, actual.vectors["ids"])
    actual.chunks.clear()
    proof = json.loads(api.publish(attempt).manifest)
    assert (proof["count"], proof["dimension"], proof["generation"]) == (3, 2, attempt.generation)
    assert proof["parser"] == "parse1"
    assert proof["embedding"] == "embed1"
    assert "0A" not in proof.values()


def test_delete_uses_exact_baseline_and_tombstone_prevents_aba(catalog):
    api, _ = catalog
    old = api.publish(prepare(api, request(api, "old", b"O"), b"O"))
    delayed = prepare(api, request(api, "delayed", b"B", old.generation), b"B")
    wrong = prepare(api, request(api, "wrong", b"X", old.generation, action="delete"), None)
    with pytest.raises(api.Conflict):
        api.publish(wrong)
    removal = prepare(api, request(api, "remove", b"O", old.generation, action="delete"), None)
    tombstone = api.publish(removal)
    snapshot = api.snapshot()
    assert snapshot.live == ()
    assert snapshot.entries == (tombstone,)
    assert api.receipt(old.request) == old
    stale = prepare(api, request(api), b"A")
    for candidate in (stale, delayed):
        with pytest.raises(api.Conflict):
            api.publish(candidate)
    new = prepare(api, request(api, "new", b"O", tombstone.generation), b"O")
    assert api.publish(new).revision == 3
    assert api.publish(removal) == tombstone
    assert api.snapshot().live[0].generation == new.generation != old.generation


def test_rebuild_reuses_the_exact_input_and_respects_tombstones(catalog):
    api, _ = catalog
    old = api.publish(prepare(api, request(api, "old", b"O"), b"O"))
    wrong = prepare(api, request(api, "wrong", b"X", old.generation, action="rebuild"), b"X")
    with pytest.raises(api.Conflict):
        api.publish(wrong)
    same = prepare(api, request(api, "same", b"O", old.generation, action="rebuild"), b"O")
    rebuilt = api.publish(same)
    assert api.snapshot().live == (rebuilt,)
    assert rebuilt.request.input_sha == old.request.input_sha
    assert rebuilt.generation != old.generation
    removal = request(api, "remove", b"O", rebuilt.generation, action="delete")
    removed = api.publish(prepare(api, removal, None))
    for operation in ("delete", "rebuild"):
        req = request(api, operation, b"O", removed.generation, action=operation)
        attempt = prepare(api, req, b"O")
        with pytest.raises(api.Conflict):
            api.publish(attempt)
    assert api.snapshot().live == ()
    assert api.receipt(rebuilt.request) == rebuilt


@pytest.mark.parametrize("mutation", ["doc", "id", "component", "metadata", "wrong_input"])
def test_build_cannot_attest_to_itself_or_another_input(catalog, mutation):
    api, _ = catalog
    req = request(api)
    api.register(req)
    attempt = api.claim(req)
    expected, observed = bundle(attempt, b"A"), bundle(attempt, b"A")
    if mutation == "doc":
        for assets in (expected, observed):
            assets.chunks[2]["doc_id"] = "other"
    elif mutation == "id":
        for assets in (expected, observed):
            assets.vectors["ids"][0] = "logical"
    elif mutation == "component":
        observed = replace(observed, chunks=expected.chunks)
    elif mutation == "metadata":
        observed.vectors["metadatas"][1]["chunk_version"] = "stale"
    else:
        expected, observed = bundle(attempt, b"B"), bundle(attempt, b"B")
    with pytest.raises(ValueError, match="核验未通过"):
        api.seal(attempt, expected, observed, observed.vectors["ids"])
    assert api.snapshot().revision == 0
