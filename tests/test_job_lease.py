"""按领取尝试、实际发布和投递分别断言，时钟仅在执行边界推进。"""

import json

import pytest
from redis.exceptions import ResponseError, WatchError
from test_job_delivery import MARK, send, status
from test_job_delivery import api as api
from test_upload_ownership import BACKUP, DEST, upload
from test_upload_ownership import case as case
from upload_transport import Queue

import job_queue as queue
import worker
from job_state import LEASE_SECONDS, Delivery, Pending

Q, P = queue.QUEUE_KEY, queue.PROCESSING_KEY


@pytest.mark.parametrize("delta", [-1, 0, 1], ids=["in_time", "at_exec", "late"])
def test_publication_at_storage_time(api, case, monkeypatch, delta):
    q = case.queue
    q.now = 90100
    jid = send(api)
    item, = q.items
    raw = item["_raw"]
    key = queue.JOB_PREFIX + jid
    old = dict(doc_id=DEST.name, id="x", page=1, text="old")
    case.index.rows["x"] = old.copy()
    add = case.index.add_documents
    observed = []

    def at_exec():
        q.now += delta + 1
        observed.append(q.now)

    def staged(**kwargs):
        add(**kwargs)
        if observed:
            return
        assert q.jobs[key]["phase"] == "working"
        q.now += LEASE_SECONDS - 1
        observed.append(q.now)
        q.race = at_exec

    with monkeypatch.context() as mp:
        mp.setattr(case.index, "add_documents", staged)
        worker.process(item)
    assert observed == [90999, 91000 + delta]
    if delta >= 0:
        assert q.jobs[key]["phase"] == "working"
        assert case.files == {DEST: b"old", BACKUP: b"unrelated"}
        assert not case.files.publish
        assert not q.acks
        assert q.inflight == [raw]
        assert case.index.rows == {"x": old}
        assert status(api, jid).status_code == 503
        assert list(case.files.archive.values()) == [b"normal"]
        assert queue.recover() == 1
        worker.process(queue.dequeue())
    assert q.jobs[key]["attempt"] == ("2" if delta >= 0 else "1")
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert case.files == {DEST: b"normal", BACKUP: b"unrelated"}
    assert case.index.rows["x"]["text"] == "normal"
    assert len(case.files.publish) == 1
    assert q.acks == {raw: 1}
    assert not q.inflight


def test_takeover_uses_execution_clock_and_fences_late_owner(api, case):
    q = case.queue
    jid = send(api)
    item, = q.items
    delivery = Delivery.identify(item)
    first = queue.claim(delivery)
    q.now += LEASE_SECONDS - 1
    with pytest.raises(Pending):
        queue.claim(delivery)
    q.race = lambda: setattr(q, "now", q.now + 1)
    second = queue.claim(delivery)
    assert second.number == 2
    assert second.owner != first.owner
    with pytest.raises(Pending):
        queue.set_job(first, phase="publishing")
    assert q.jobs[queue.JOB_PREFIX + jid]["phase"] == "working"
    assert not case.files.publish
    assert not q.acks


def test_concurrent_takeover_prevents_old_publication(api, case, monkeypatch):
    q = case.queue
    jid = send(api)
    item, = q.items
    add = case.index.add_documents
    owners = []

    def transfer():
        q.now += LEASE_SECONDS
        owners.append(queue.claim(Delivery.identify(item)))

    def stage(**kw):
        add(**kw)
        q.race = transfer

    monkeypatch.setattr(case.index, "add_documents", stage)
    worker.process(item)
    second, = owners
    assert second.number == 2
    assert q.jobs[queue.JOB_PREFIX + jid]["owner"] == second.owner
    assert not case.files.publish
    assert not q.acks
    assert case.files == {DEST: b"old", BACKUP: b"unrelated"}
    assert not case.index.rows


@pytest.mark.parametrize("raw", [
    [json.dumps({"n": i}) for i in range(3)], [b"a", b"b", b"c"],
])
def test_recover_fifo_with_pending_messages(raw):
    q = Queue(reserve=False)
    for msg in raw:
        q.lpush(Q, msg)
    for msg in raw[:2]:
        assert q.blmove(Q, P, 1, src="RIGHT", dest="LEFT") == msg
    assert q.inflight == raw[1::-1]
    for msg in raw[:2]:
        assert q.lmove(P, Q, src="RIGHT", dest="LEFT") == msg
    assert [q.blmove(Q, P, 1, src="RIGHT", dest="LEFT") for _ in raw] == [raw[2], *raw[:2]]


@pytest.mark.parametrize("key", [P, Q])
@pytest.mark.parametrize("command", ["lmove", "blmove"])
def test_moves_invalidate_both_watches(key, command):
    q = Queue(reserve=False)
    q.pending.append("msg")
    if command == "lmove":
        q.blmove(Q, P, 1, src="RIGHT", dest="LEFT")
    with q.pipeline() as pipe:
        pipe.watch(key)
        pipe.multi()
        pipe.hset("marker", mapping={"x": 1})
        if command == "lmove":
            q.lmove(P, Q, src="RIGHT", dest="LEFT")
        else:
            q.blmove(Q, P, 1, src="RIGHT", dest="LEFT")
        with pytest.raises(WatchError):
            pipe.execute()
    assert not q.jobs


@pytest.mark.parametrize("bad", ["marker", "dispatching"])
def test_partial_admission_does_not_dispatch(api, case, bad):
    q = case.queue
    q.faults[bad] = ResponseError(MARK)
    response = upload(b"test")
    assert response.status_code == 503
    job_id = json.loads(response.body)["job_id"]
    surviving = queue.JOB_PREFIX if bad == "marker" else queue._ADMISSION
    assert set(q.jobs) == {surviving + job_id}
    assert q.calls["marker"] == q.calls["dispatching"] == 1
    assert not q.calls["push"]
    assert status(api, job_id).status_code == 503
    assert not case.seen
    assert not q.acks


def test_exec_reports_runtime_errors_without_rollback():
    q = Queue(reserve=False)
    with q.pipeline() as pipe:
        pipe.watch("before", "bad", "after")
        pipe.multi()
        pipe.hset("before", mapping={"x": 1})
        pipe.hset("bad", mapping={"status": "fault"})
        pipe.hset("after", mapping={"x": 2})
        q.faults["fault"] = ResponseError(MARK)
        result = pipe.execute(raise_on_error=False)
    assert result[0] == result[2] == 1
    assert isinstance(result[1], ResponseError)
    assert q.jobs == {"before": {"x": "1"}, "after": {"x": "2"}}


@pytest.mark.parametrize("mutation", ["expire", "persist", "expired", "rewatch"])
def test_hash_versions_watch_changes_until_exec(mutation):
    q = Queue(reserve=False)
    q.hset("before", {"x": 1})
    if mutation in {"persist", "expired"}:
        q.expire("before", 1)
    with q.pipeline() as pipe:
        pipe.watch("before")
        if mutation == "expire":
            q.expire("before", 1)
        elif mutation == "persist":
            q.persist("before")
        elif mutation == "expired":
            q.now += 1
        else:
            q.hset("before", {"x": 2})
            pipe.watch("before")
        pipe.multi()
        pipe.hset("after", {"x": 1})
        with pytest.raises(WatchError):
            pipe.execute()
    assert "after" not in q.jobs


def test_wrong_type_does_not_consume_move_or_watch_unrelated_queue():
    q = Queue(reserve=False)
    q.pending.append("preserve")
    q.jobs[P] = {"not": "list"}
    with pytest.raises(ResponseError):
        q.blmove(Q, P, 1, "RIGHT", "LEFT")
    assert q.pending == ["preserve"]
    assert not q.versions


def test_runtime_wrong_type_still_runs_sibling():
    q = Queue(reserve=False)
    q.pending.append("item")
    with q.pipeline() as pipe:
        pipe.watch(Q)
        pipe.multi()
        pipe.hset(Q, {"x": 1})
        pipe.hset("sibling", {"y": 2})
        with pytest.raises(ResponseError):
            pipe.execute()
    assert q.jobs == {"sibling": {"y": "2"}}
    assert q.pending == ["item"]


@pytest.mark.parametrize("key", ["owner", "attempt", "binding", "doc_id", "filename", "lease_until",
                                 "phase", "status", "admission", "processing"])
def test_storage_refuses_changed_snapshot(api, case, key):
    jid = send(api)
    q = case.queue
    delivery = Delivery.identify(q.items[0])
    first = queue.claim(delivery)
    job, marker = queue.JOB_PREFIX + jid, queue._ADMISSION + jid
    snapshot = q.jobs[job].copy()
    if key == "admission":
        q.jobs[marker]["binding"] = "b" * 64
    elif key == "processing":
        q.inflight[:] = ["different"]
    else:
        q.jobs[job][key] += "1"
    before = q.jobs[job].copy()
    with q.pipeline() as pipe:
        pipe.watch(job, marker, P)
        with pytest.raises(Pending):
            queue.transition(pipe, (job, marker, P), delivery, snapshot, publishing=first)
    assert q.calls["publish"] == 1
    assert q.jobs[job] == before
    assert not q.acks
    assert not case.files.publish


def test_second_owner_finishes_once_despite_late_first_owner(api, case, monkeypatch):
    q = case.queue
    jid = send(api)
    item, = q.items
    first = queue.claim(Delivery.identify(item))
    q.now += LEASE_SECONDS
    add = case.index.add_documents
    blocked = []

    def late(**kw):
        add(**kw)
        row = q.jobs[queue.JOB_PREFIX + jid]
        assert row["owner"] != first.owner
        assert row["attempt"] == "2"
        with pytest.raises(Pending):
            queue.set_job(first, phase="publishing")
        with pytest.raises(Pending):
            queue.set_job(first, status="failed")
        blocked.append(first.number)

    monkeypatch.setattr(case.index, "add_documents", late)
    worker.process(item)
    worker.process(item)
    assert blocked == [1]
    assert q.acks == {item["_raw"]: 1}
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert len(case.files.publish) == 1
    assert case.files == {DEST: b"normal", BACKUP: b"unrelated"}
    assert case.index.rows["x"]["text"] == "normal"
