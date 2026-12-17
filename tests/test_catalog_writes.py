"""The API and maintenance paths must publish one whole immutable version at a time."""

import json

import pytest
from catalog_memory import catalog as catalog
from publication_commands import command, confirmed
from publication_transport import desk as desk
from publication_transport import run_one, send, upload
from publication_transport import shared_thread as shared_thread

import job_queue
from job_state import LEASE_SECONDS, Pending

NAME = "unit.txt"
SIDE = "other.txt"
OLD = b"O" * 120
NEW = b"A" * 120


def check(view, value, name=NAME):
    content = view.read(name)
    assert content.source == value
    assert [c["text"] for c in content.chunks] == [value[:60].decode(), value[60:].decode()]
    assert content.vectors["documents"] == [c["text"] for c in content.chunks]
    assert json.loads(content.derivatives["bm25"]) == [[s.lower()] for s in content.vectors["documents"]]
    assert all(float(v[0]) == value[0] for v in content.vectors["embeddings"])


def test_real_upload_worker_views_and_maintenance(desk, monkeypatch):
    job = send(desk, OLD)
    assert not desk.db.snapshot().entries
    run_one(desk, monkeypatch)
    assert desk.api.get("/upload/status", params={"job_id": job}).json()["job"]["status"] == "ready"
    assert list(desk.q.acks.values()) == [1]
    old = desk.new().view({NAME})
    check(old, OLD)
    side = desk.service.put(SIDE, b"S" * 120)
    before = dict(desk.files.files)
    desk.service.put(NAME, NEW)
    view = desk.new().view({NAME, SIDE})
    assert view.revision == 3
    check(view, NEW)
    check(old, OLD)
    assert before.items() <= desk.files.files.items()
    assert desk.db.receipt(side.request) == side
    rebuilt = desk.service.rebuild(NAME)
    assert rebuilt.request.operation == "rebuild"
    deletion = confirmed(desk.api, NAME)
    response = desk.api.post("/library/delete", params={"doc_id": NAME}, headers=deletion)
    assert response.status_code == 200
    assert response.json()["removed_file"] is False
    assert [r.request.doc_id for r in desk.new().view({NAME, SIDE}).books] == [SIDE]
    assert [r["name"] for r in desk.api.get("/library").json()["books"]] == [SIDE]
    check(old, OLD)
    check(view, NEW)
    check(desk.new().view({SIDE}), b"S" * 120, SIDE)
    replay = desk.api.delete("/library", params={"doc_id": NAME}, headers=deletion)
    assert replay.status_code == 200
    assert replay.json() == response.json()
    stale = {**deletion, **command()}
    assert desk.api.delete("/library", params={"doc_id": NAME}, headers=stale).status_code == 409
    assert desk.db.snapshot().revision == 5
    desk.service.put(NAME, OLD)
    assert desk.db.snapshot().revision == 6
    assert before.items() <= desk.files.files.items()


@pytest.mark.parametrize("fault", ["partial", "lost", "empty", "values"])
def test_private_failure_never_changes_live_members(desk, fault):
    old = desk.service.put(NAME, OLD)
    view = desk.service.view({NAME})
    rows = dict(desk.index.rows)
    files = dict(desk.files.files)
    desk.index.fail = fault
    with pytest.raises((Pending, desk.db.Conflict)):
        desk.service.put(NAME, NEW)
    assert desk.index.hits == [fault]
    assert desk.db.snapshot().live == (old,)
    assert files.items() <= desk.files.files.items()
    assert all(desk.index.rows[k] == row for k, row in rows.items())
    desk.index.fail = None
    check(view, OLD)
    check(desk.new().view({NAME}), OLD)


def test_scope_is_applied_before_vector_ranking_and_cold_read_has_no_mutation(desk):
    previous = desk.service.put(NAME, OLD)
    desk.service.put(SIDE, b"S" * 120)
    chosen = desk.service.put(NAME, NEW)
    cold = desk.new().view({NAME})
    desk.index.calls.clear()
    desk.files.opens.clear()
    assert cold.search("other", 1, {SIDE}) == []
    assert cold.search("q", 1, set()) == []
    assert not desk.index.calls
    with pytest.raises(PermissionError):
        cold.read(SIDE)
    results = cold.search("q", 1, {SIDE, NAME})
    assert results[0]["text"] == NEW[:60].decode()
    assert results[0]["id"] == cold.read(NAME).chunks[0]["id"]
    calls = [args for name, args in desk.index.calls if name == "query"]
    assert calls == [{"generation": {"$in": [chosen.generation]}}]
    assert previous.generation not in str(calls)
    assert all(method != "add" for method, _ in desk.index.calls)
    assert all(mode == "rb" for _, mode in desk.files.opens)
    assert desk.index.embed.embed_documents.call_count == 3


def test_no_redis_sync_and_mismatched_record(desk, monkeypatch):
    monkeypatch.setattr(job_queue.cache, "mode", lambda: "off")
    response = upload(desk, OLD)
    assert response.status_code == 200
    result = response.json()
    assert result["job_id"]
    assert result["status"] == "ready"
    assert not desk.q.pending
    with pytest.raises(desk.db.Conflict):
        desk.service.submit(result["job_id"], NAME, NEW)
    assert desk.db.snapshot().revision == 1
    assert desk.index.embed.embed_documents.call_count == 1


def test_competing_owners_cannot_compensate_the_winner(desk, monkeypatch):
    first = desk.service.submit("first", NAME, OLD)
    rival = desk.service.submit("rival", NAME, NEW)
    publish = desk.db.publish
    trace = []

    def overlap(candidate):
        if candidate.request == first:
            trace.append(desk.new().execute(rival))
        return publish(candidate)

    monkeypatch.setattr(desk.db, "publish", overlap)
    with pytest.raises(desk.db.Conflict):
        desk.service.execute(first)
    assert len(trace) == 1
    assert desk.db.status(first) == "failed"
    assert desk.db.snapshot().live == tuple(trace)
    check(desk.new().view({NAME}), NEW)


def test_late_owner_loses_without_reusing_staged_paths(desk, monkeypatch):
    req = desk.service.submit("first", NAME, NEW)
    publish = desk.db.publish
    seen = []

    def overlap(candidate):
        seen.append(candidate)
        if len(seen) == 1:
            desk.sql.now += LEASE_SECONDS
            desk.new().execute(req)
        return publish(candidate)

    monkeypatch.setattr(desk.db, "publish", overlap)
    desk.service.execute(req)
    assert len(seen) == 2
    assert seen[0].generation != seen[1].generation
    assert desk.db.receipt(req).generation == seen[1].generation
    assert desk.db.snapshot().revision == 1
    check(desk.new().view({NAME}), NEW)


def test_abrupt_interrupt_around_commit(desk, monkeypatch):
    desk.service.put(NAME, OLD)
    original = desk.service.view({NAME})
    req = desk.service.submit("new", NAME, NEW)
    publish = desk.db.publish
    hits = []

    def interrupt(candidate):
        hits.append(candidate)
        desk.sql.interrupt_once("committed" if len(hits) == 2 else "commit", KeyboardInterrupt())
        return publish(candidate)

    monkeypatch.setattr(desk.db, "publish", interrupt)
    with pytest.raises(KeyboardInterrupt):
        desk.service.execute(req)
    check(desk.new().view({NAME}), OLD)
    desk.sql.now += LEASE_SECONDS
    with pytest.raises(KeyboardInterrupt):
        desk.new().execute(req)
    assert len(hits) == 2
    assert desk.new().execute(req).revision == 2
    check(original, OLD)
    check(desk.new().view({NAME}), NEW)
    assert len(hits) == 2


def test_foreign_source_on_final_readback_is_never_replaced(desk, monkeypatch):
    desk.service.put(NAME, OLD)
    saved = []
    add = desk.index._add

    def swap(*a, **kw):
        add(*a, **kw)
        path = next(path for path, data in desk.files.files.items() if path.name == NAME and data == NEW)
        desk.files.files[path] = b"foreign"
        saved.append(path)

    monkeypatch.setattr(desk.index, "_add", swap)
    with pytest.raises((Pending, desk.db.Conflict)):
        desk.service.put(NAME, NEW)
    assert len(saved) == 1
    assert desk.files.files[saved[0]] == b"foreign"
    check(desk.service.view({NAME}), OLD)


def test_lost_enqueue_reply_then_total_notification_loss(desk, monkeypatch):
    desk.q.lost = True
    response = upload(desk, NEW)
    assert response.status_code == 503
    job = response.json()["job_id"]
    assert response.json()["retryable"]
    assert desk.db.lookup(job).status == "queued"
    assert not desk.index.calls
    raw, = desk.q.pending
    desk.q.pending.clear()
    run_one(desk, monkeypatch)
    assert desk.db.lookup(job).status == "ready"
    assert desk.q.acks[raw] == 0
    desk.q.pending.append(raw)
    run_one(desk, monkeypatch)
    assert desk.q.acks[raw] == 1
    assert desk.db.snapshot().revision == 1
    assert desk.index.embed.embed_documents.call_count == 1
    check(desk.new().view({NAME}), NEW)


def test_ack_lost_and_no_redis_authority(desk, monkeypatch):
    job = send(desk, NEW)
    raw, = desk.q.pending
    desk.q.faults["ack-reply"] = TimeoutError("sensitive")
    run_one(desk, monkeypatch)
    assert desk.db.lookup(job).status == "ready"
    assert desk.q.acks[raw] == 1
    assert not desk.q.inflight
    assert not desk.q.jobs
    desk.q.faults.clear()
    run_one(desk, monkeypatch)
    assert desk.q.acks[raw] == 1
    assert desk.index.embed.embed_documents.call_count == 1


def test_unreadable_authority_keeps_delivery_until_known(desk, monkeypatch, caplog):
    job = send(desk, OLD)
    raw, = desk.q.pending
    faults = []

    def outage(sql):
        if sql.startswith("SELECT"):
            faults.append(sql)
            raise TimeoutError("sensitive")

    desk.sql.boundary = outage
    run_one(desk, monkeypatch)
    assert len(faults) == 2
    response = desk.api.get("/upload/status", params={"job_id": job})
    assert response.status_code == 503
    assert response.json()["job_id"] == job
    assert "sensitive" not in response.text + caplog.text
    assert not desk.index.calls
    assert desk.q.inflight == [raw]
    assert desk.q.acks[raw] == 0
    desk.sql.boundary = lambda _: None
    run_one(desk, monkeypatch)
    assert desk.q.acks[raw] == 1
    check(desk.new().view({NAME}), OLD)


def test_three_jobs_fail_fail_ready_and_confirm_separately(desk, monkeypatch):
    jobs = [send(desk, data) for data in (b"   ", b"\xff", NEW)]
    for _ in jobs:
        run_one(desk, monkeypatch)
    assert [desk.db.lookup(job).status for job in jobs] == ["failed", "failed", "ready"]
    assert [desk.q.acks[item["_raw"]] for item in desk.q.items] == [1, 1, 1]
    assert desk.db.snapshot().revision == 1
    assert not desk.q.pending
    assert not desk.q.inflight
    check(desk.new().view({NAME}), NEW)


def test_expired_attempt_without_notifications_recovers(desk, monkeypatch):
    job = send(desk, NEW)
    req = desk.db.lookup(job).request
    attempt = desk.db.claim(req)
    reply = desk.api.get("/upload/status", params={"job_id": job})
    assert reply.status_code == 200
    assert reply.json()["job"]["status"] == "running"
    assert attempt.owner not in reply.text
    desk.q.pending.clear()
    run_one(desk, monkeypatch)
    assert not desk.index.calls
    desk.sql.now += LEASE_SECONDS
    assert desk.api.get("/upload/status", params={"job_id": job}).status_code == 503
    run_one(desk, monkeypatch)
    assert desk.db.lookup(job).status == "ready"
    assert desk.db.lookup(job).number == 2
    with pytest.raises(desk.db.Conflict):
        desk.db.fail(attempt)
    assert desk.db.snapshot().revision == 1


def test_foreign_notice_is_not_a_receipt(desk, monkeypatch):
    job = send(desk, NEW)
    raw, = desk.q.pending
    forged = json.dumps(dict(job_id=job, binding="f" * 64))
    desk.q.pending[:] = [forged]
    run_one(desk, monkeypatch)
    assert desk.db.lookup(job).status == "ready"
    assert desk.q.acks[raw] == desk.q.acks[forged] == 0
    assert desk.q.inflight == [forged]
    assert desk.db.snapshot().revision == 1


def test_tamper_after_seal_blocks_final_publication(desk, monkeypatch):
    old = desk.service.put(NAME, OLD)
    original = desk.db.seal
    changed = []

    def exchange(candidate, *args):
        original(candidate, *args)
        path = desk.files.root / candidate.generation / NAME
        desk.files.files[path] = b"foreign"
        changed.append(path)

    monkeypatch.setattr(desk.db, "seal", exchange)
    with pytest.raises(Pending):
        desk.service.put(NAME, NEW)
    assert desk.db.snapshot().live == (old,)
    assert len(changed) == 1
    assert desk.files.files[changed[0]] == b"foreign"
    check(desk.new().view({NAME}), OLD)


def test_wrong_collection_or_corrupt_cold_vector_fails_closed(desk):
    from catalog_vectors import GenerationIndex

    desk.service.put(NAME, NEW)
    with pytest.raises(Pending):
        GenerationIndex(desk.index, "private", "wrong", desk.index.embed, "fixture", 2)
    desk.index.fail = "values"
    desk.index.calls.clear()
    with pytest.raises(Pending):
        desk.new().view({NAME}).read(NAME)
    assert [call[0] for call in desk.index.calls] == ["get"]


def test_committed_with_ack_and_followup_read_lost(desk, monkeypatch):
    job = send(desk, NEW)
    raw, = desk.q.pending
    publish = desk.db.publish
    losses = []

    def outage(sql):
        if sql == "committed" or (losses and sql.startswith("SELECT")):
            losses.append(sql)
            raise TimeoutError("lost")

    def before(candidate):
        desk.sql.boundary = outage
        return publish(candidate)

    monkeypatch.setattr(desk.db, "publish", before)
    run_one(desk, monkeypatch)
    assert len(losses) >= 3
    assert desk.q.acks[raw] == 0
    assert desk.q.inflight == [raw]
    desk.sql.boundary = lambda _: None
    run_one(desk, monkeypatch)
    assert desk.q.acks[raw] == 1
    assert desk.db.lookup(job).status == "ready"
    assert desk.index.embed.embed_documents.call_count == 1
    assert desk.db.snapshot().revision == 1
    check(desk.new().view({NAME}), NEW)


def test_same_doc_retries_partial_generation_after_timeout(desk, monkeypatch):
    desk.service.put(NAME, OLD)
    job = send(desk, NEW, headers=confirmed(desk.api, NAME))
    raw, = desk.q.pending
    desk.index.fail = "partial"
    run_one(desk, monkeypatch)
    assert desk.index.hits == ["partial"]
    assert desk.q.acks[raw] == 0
    frozen = desk.db.lookup(job).generation
    desk.index.fail = None
    check(desk.new().view({NAME}), OLD)
    desk.sql.now += LEASE_SECONDS
    run_one(desk, monkeypatch)
    assert desk.db.lookup(job).generation != frozen
    assert desk.q.acks[raw] == 1
    check(desk.new().view({NAME}), NEW)
    assert any(row[1]["generation"] == frozen for row in desk.index.rows.values())
