"""任务归属、封存、交付与重连故障。"""

import hashlib
import json
import logging
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_job_delivery import MARK, send, status
from test_job_delivery import api as api
from test_upload_ownership import BACKUP, DEST
from test_upload_ownership import case as case

import job_queue as queue
import reindex
import worker


def test_interrupt_leaves_sealed_input_and_reclaims_only_after_expiry(api, case, monkeypatch):
    q = case.queue
    jid = send(api)
    item, = q.items
    original = reindex.ingest_path
    stop = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(reindex, "ingest_path", stop)
    with pytest.raises(KeyboardInterrupt):
        worker.process(item)
    stop.assert_called_once()
    assert not q.acks
    assert case.files == {DEST: b"old", BACKUP: b"unrelated"}
    assert len(case.files.deleted) == 1
    assert list(case.files.archive.values()) == [b"normal"]
    monkeypatch.setattr(reindex, "ingest_path", original)
    worker.process(item)
    assert not case.seen
    q.now += 86400
    worker.process(item)
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert case.seen == [b"normal"]
    assert case.files == {DEST: b"normal", BACKUP: b"unrelated"}
    assert len(case.files.publish) == 1
    row = q.jobs[queue.JOB_PREFIX + jid]
    journal = DEST.parent.parent / "previews" / "jobs" / row["binding"]
    receipt = journal / f'2-{row["owner"]}.result'
    assert set(case.files.archive) == {journal / "input", receipt}
    assert case.files.archive[journal / "input"] == b"normal"
    checksum, body = case.files.archive[receipt].split(b"\n")
    assert checksum.decode() == hashlib.sha256(body).hexdigest()
    assert json.loads(body) == {
        "key": [row["binding"], row["owner"], 2],
        "fields": {"status": "ready", "chunks": 1, "total_chunks": 1, "mode": "incremental"},
    }
    assert q.acks[item["_raw"]] == 1


def test_corrupt_seal_cannot_authorize_same_name(api, case, monkeypatch):
    jid = send(api)
    item, = case.queue.items
    with monkeypatch.context() as mp:
        mp.setattr(reindex, "ingest_path", Mock(side_effect=KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            worker.process(item)
    seal, = case.files.archive
    case.files.archive[seal] = b"changed"
    case.files[DEST] = b"normal"
    case.queue.now += 86400
    worker.process(item)
    assert status(api, jid).status_code == 503
    assert not case.queue.acks
    assert not case.files.publish
    assert case.files.archive == {seal: b"changed"}


@pytest.mark.parametrize("state", ["failed", "ready"])
def test_unconfirmed_result_replay_uses_receipt(api, case, state):
    q = case.queue
    payload = b"normal" if state == "ready" else b"broken"
    jid = send(api, payload)
    item, = q.items
    q.faults[state] = TimeoutError(MARK)
    worker.process(item)
    assert q.calls[state] == 1
    assert not q.acks
    assert len(case.files.archive) == 2
    assert payload in case.files.archive.values()
    assert status(api, jid).status_code == 503
    q.faults.clear()
    worker.process(item)
    worker.process(item)
    assert case.seen == [payload]
    assert q.acks[item["_raw"]] == 1
    assert status(api, jid).json()["job"]["status"] == state
    assert len(case.files.publish) == int(state == "ready")


def test_committed_reply_loss_and_late_metadata_stat(api, case, monkeypatch):
    jid = send(api)
    stat = Path.stat
    failed = Mock(side_effect=OSError(MARK))

    def fail_after_publish(p, *args, **kwargs):
        if p == DEST and case.files.publish:
            return failed()
        return stat(p, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fail_after_publish)
    case.queue.faults["ready-reply"] = TimeoutError(MARK)
    item, = case.queue.items
    worker.process(item)
    failed.assert_called_once()
    assert case.queue.calls["ready-reply"] == 1
    assert case.queue.calls["failed"] == 0
    case.queue.faults.clear()
    worker.process(item)
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert case.queue.acks[item["_raw"]] == 1
    assert len(case.files.publish) == 1


def test_terminal_wrong_receipt_never_acks_redelivery(api, case):
    q = case.queue
    send(api)
    item, = q.items
    worker.process(item)
    forged = dict(item, path="another")
    q.inflight.append(item["_raw"])
    worker.process(forged)
    assert q.acks[item["_raw"]] == 1
    assert q.inflight == [item["_raw"]]
    assert len(case.files.publish) == 1


@pytest.mark.parametrize("raw", ["", b"\xff", "not-json", "[]", "{}", '{"job_id":"id"}'])
def test_malformed_payload_only_acknowledged_after_quarantine(api, case, raw, caplog):
    q = case.queue
    q.pending.append(raw)
    q.faults["isolated"] = TimeoutError(MARK)
    queue.dequeue()
    assert not q.acks
    assert q.inflight == [raw]
    q.faults.clear()
    assert queue.recover() == 1
    queue.dequeue()
    assert q.calls["isolated"] == 2
    value, = q.jobs.values()
    fingerprint = hashlib.sha256(raw if isinstance(raw, bytes) else raw.encode()).hexdigest()
    assert value == {"status": "isolated", "digest": fingerprint}
    assert q.acks[raw] == 1
    assert MARK not in caplog.text
    assert "not-json" not in str(q.jobs)


def test_off_disables_blocking_dequeue_recovery_and_reconnect(api, case, monkeypatch):
    monkeypatch.setenv("FINRAG_REDIS", "off")
    client = Mock(side_effect=AssertionError("unexpected connect"))
    monkeypatch.setattr("redis.Redis.from_url", client)
    assert queue.dequeue() is None
    assert not queue.recover()
    assert not case.queue.calls
    monkeypatch.setattr(queue, "_blocking_conn", None)
    assert queue.dequeue() is None
    client.assert_not_called()


def test_failed_startup_recovery_before_next_dispatch(api, case, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    q = case.queue
    jid = send(api)
    q.faults["recover"] = TimeoutError(MARK)
    monkeypatch.setattr(worker, "_stop", False)
    monkeypatch.setattr(worker.signal, "signal", Mock())

    attempts = []
    def reconnect(*a):
        attempts.append(1)
        if len(attempts) > 1:
            pytest.fail("recovery did not complete")
        assert not q.calls["block"]
        q.faults.clear()

    def finish(*a, **kw):
        worker._handle_stop(None, None)
        assert q.calls["recover"] >= 2
        return original(*a, **kw)

    original = q.blmove
    monkeypatch.setattr(worker.time, "sleep", reconnect)
    monkeypatch.setattr(q, "blmove", finish)
    worker.main()
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert len(case.files.publish) == 1
    assert MARK not in caplog.text


def test_expired_owner_cannot_publish_or_overwrite_an_attempt(api, case, monkeypatch):
    q = case.queue
    jid = send(api)
    item, = q.items
    add = case.index.add_documents
    clock = []

    def expire(**kw):
        add(**kw)
        clock.append(q.now)
        q.now += 86400

    with monkeypatch.context() as mp:
        mp.setattr(case.index, "add_documents", expire)
        worker.process(item)
    assert len(clock) == 1
    assert not case.files.publish
    assert not q.acks
    assert status(api, jid).status_code == 503
    assert case.files == {DEST: b"old", BACKUP: b"unrelated"}
    assert list(case.files.archive.values()) == [b"normal"]
    worker.process(item)
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert q.jobs[queue.JOB_PREFIX + jid]["attempt"] == "2"
    assert len(case.files.publish) == 1
    assert q.acks == {item["_raw"]: 1}


def test_lost_claim_reply_and_watched_state_race(api, case):
    q = case.queue
    jid = send(api)
    key = queue.JOB_PREFIX + jid
    item, = q.items
    q.race = lambda: q.versions.update([key])
    worker.process(item)
    assert q.race is None
    assert q.jobs[key]["status"] == "queued"
    assert not case.seen
    q.faults["running-reply"] = TimeoutError(MARK)
    worker.process(item)
    assert q.calls["running-reply"] == 1
    assert not case.seen
    assert not q.acks
    assert not case.files.archive
    q.faults.clear()
    worker.process(item)
    assert not case.seen
    q.now += 86400
    worker.process(item)
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert case.seen == [b"normal"]
    assert len(case.files.publish) == 1


@pytest.mark.parametrize("fault", [KeyboardInterrupt, OSError])
def test_publication_without_receipt_never_inferred_from_destination(api, case, monkeypatch, fault):
    q = case.queue
    jid = send(api)
    item, = q.items
    actual = worker.index_upload

    def interrupt(stage):
        actual(stage)
        raise fault(MARK)

    with monkeypatch.context() as mp:
        mp.setattr(worker, "index_upload", interrupt)
        if fault is KeyboardInterrupt:
            with pytest.raises(KeyboardInterrupt):
                worker.process(item)
        else:
            worker.process(item)
    assert len(case.files.publish) == 1
    assert list(case.files.archive.values()) == [b"normal"]
    for _ in range(2):
        q.now += 86400
        assert queue.recover() == 1
        worker.process(queue.dequeue())
        assert status(api, jid).status_code == 503
    assert case.seen == [b"normal"]
    assert not q.acks
    assert q.inflight == [item["_raw"]]


def test_corrupt_outcome_blocks_republish_and_ack(api, case):
    q = case.queue
    jid = send(api)
    item, = q.items
    q.faults["ready"] = TimeoutError
    worker.process(item)
    assert q.calls["ready"] == 1
    q.faults.clear()
    receipt, = [p for p in case.files.archive if p.suffix == ".result"]
    case.files.archive[receipt] += b"extra"
    case.files[DEST] = b"another"
    q.now += 86400
    worker.process(item)
    assert not q.acks
    assert status(api, jid).status_code == 503
    assert case.seen == [b"normal"]
    assert len(case.files.publish) == 1
    assert case.files == {DEST: b"another", BACKUP: b"unrelated"}


def test_ack_reply_loss_checks_delivery_without_reissuing_command(api, case, monkeypatch):
    q = case.queue
    send(api)
    item, = q.items
    q.faults["ack-reply"] = TimeoutError
    verified = []
    lookup = q.lpos

    def locate(key, raw):
        if q.calls["ack-reply"]:
            verified.append(raw)
        return lookup(key, raw)

    monkeypatch.setattr(q, "lpos", locate)
    worker.process(item)
    assert q.calls["ack"] == q.calls["ack-reply"] == 1
    assert verified == [item["_raw"]]
    assert len(case.files.publish) == 1


def test_zero_removed_not_confirmed_and_recoverable(api, case, monkeypatch, caplog):
    q = case.queue
    send(api)
    item, = q.items
    zero = Mock(return_value=0)
    with monkeypatch.context() as mp:
        mp.setattr(q, "lrem", zero)
        worker.process(item)
    zero.assert_called_once()
    assert "未确认" in caplog.text
    assert not q.acks
    assert queue.recover() == 1
    worker.process(queue.dequeue())
    assert q.acks[item["_raw"]] == 1
    assert len(case.files.publish) == 1


@pytest.mark.parametrize("loss", ["before", "silent"])
def test_no_publication_until_fence_acknowledged(api, case, monkeypatch, loss):
    q = case.queue
    jid = send(api)
    item, = q.items
    write = q.hset
    interrupted = []

    def no_fence(key, mapping):
        if mapping.get("phase") == "publishing":
            interrupted.append(key)
            if loss == "before":
                raise TimeoutError
            return None
        return write(key, mapping)

    with monkeypatch.context() as mp:
        mp.setattr(q, "hset", no_fence)
        worker.process(item)
    assert interrupted == [queue.JOB_PREFIX + jid]
    assert not case.files.publish
    assert not q.acks
    assert status(api, jid).status_code == 503
    assert case.files == {DEST: b"old", BACKUP: b"unrelated"}
    assert list(case.files.archive.values()) == [b"normal"]
    q.now += 86400
    worker.process(item)
    assert len(case.files.publish) == 1
    assert q.acks == {item["_raw"]: 1}
    assert status(api, jid).json()["job"]["status"] == "ready"


def test_blocking_disconnect_off_prevents_reconnect(api, case, monkeypatch):
    q = case.queue
    q.faults["block"] = TimeoutError
    monkeypatch.setattr(worker, "_stop", False)
    monkeypatch.setattr(worker.signal, "signal", Mock())
    reconnect = Mock(side_effect=AssertionError("disabled"))
    monkeypatch.setattr("redis.Redis.from_url", reconnect)

    def disable(*a):
        monkeypatch.setenv("FINRAG_REDIS", "off")
        if q.calls["block"] > 1:
            pytest.fail("blocked twice")

    monkeypatch.setattr(worker.time, "sleep", disable)
    worker.main()
    assert q.calls["block"] == q.calls["recover"] == 1
    reconnect.assert_not_called()
