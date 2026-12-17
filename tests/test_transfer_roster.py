"""Two fixed legacy texts, a separate empty target, and the normal publication service."""

import time
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from catalog_memory import catalog as catalog
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_document_version import VERSION
from test_publication_intent import counts, intent, lookup, prepare, remove
from test_published_pages import contents, directory, read, submit
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel
from test_publisher_lifespan import offline as offline

import ingest_pdf
import reindex
from doc_catalog import Conflict
from job_state import Pending
from legacy_import import Approval
from publication_access import Membership
from published_book import LegacyLibrary

OLD = Path(__file__).resolve().parent / "roster"
NAMES = ("north.txt", "south.txt")


def sources():
    return {n: (OLD / n).read_bytes() for n in NAMES}


def test_nonempty_source_refuses_reads_and_writes(offline, monkeypatch):
    before = sources()
    monkeypatch.setattr(ingest_pdf, "_DATA_DIR", OLD)
    assert [p.name for p in ingest_pdf.list_data_files()] == list(NAMES)
    with channel(offline, monkeypatch) as c:
        r = c.api.post("/upload", **prepare(intent(), "new.txt", before[NAMES[0]]))
        codes = [c.api.get("/library?versions=1").status_code, r.status_code, read(c.api, name=NAMES[0]).status_code]
        print("MIXED", codes, counts(offline, c))
        assert codes == [503, 503, 503]
        assert "迁移" in r.json()["error"]
        assert counts(offline, c)[1:] == (0, 0, 0, 0, 0)
        assert sources() == before


@pytest.fixture
def batch(offline, monkeypatch):
    from legacy_transfer import Entry, fingerprint, transfer

    snapshot = sources()
    options = reindex.open_publications
    state = SimpleNamespace(banned=set(), uid=7, expiry=time.time() + 180, service=None)
    state.rows = tuple(Entry(i, Approval(7, n, sha256(b).hexdigest(), len(b), intent()["Idempotency-Key"]),
                             "absent") for i, (n, b) in enumerate(snapshot.items(), 1))
    state.approved = fingerprint(state.rows)
    state.payload = dict(enumerate(snapshot.values(), 1))

    def capture(**kw):
        state.service = options(**kw)
        return state.service

    def verify(uid, action):
        if action in state.banned:
            raise PermissionError
        return Membership(uid, action, state.expiry)

    def run(*start, manifest=None):
        return transfer(state.service, state.uid, verify=verify, approved=manifest or (lambda: state.rows),
                        pinned=state.approved, sources=state.payload, start=frozenset(start))

    state.run = run
    state.verify = verify
    monkeypatch.setattr(reindex, "open_publications", capture)
    yield state
    assert snapshot == sources()


def test_batch_requires_independent_target(offline, batch, monkeypatch):
    monkeypatch.setattr(ingest_pdf, "_DATA_DIR", OLD)
    with channel(offline, monkeypatch) as c:
        with pytest.raises(LegacyLibrary):
            batch.run(1, 2)
        assert counts(offline, c)[1:] == (0, 0, 0, 0, 0)


def test_separate_target_replay_and_real_routes(offline, batch, monkeypatch):
    with channel(offline, monkeypatch) as c:
        assert directory(c.api) == {}
        report = batch.run(1, 2)
        assert len(report) == 2
        assert all(r.current and r.outcome == "ready" for r in report)
        frozen = offline.files.files.copy()
        assert batch.run(1, 2) == batch.run() == report
        assert offline.files.files == frozen
        assert counts(offline, c) == (0, 2, 2, 2, 2, 0)
        print("TRANSFER", counts(offline, c), [r.outcome for r in report])
    with channel(offline, monkeypatch) as fresh:
        tokens = directory(fresh.api)
        assert set(tokens) == set(NAMES)
        for entry, r in zip(batch.rows, report, strict=True):
            record = entry.record
            row = lookup(fresh.api, {"Idempotency-Key": record.key}).json()["job"]
            assert row["job_id"] == r.job_id
            assert row["current"]
            assert contents(read(fresh.api, "text", record.name, tokens[record.name])) == sources()[record.name]
        submit(fresh.api, b"additional volume " * 24, "extra.txt")
        assert set(directory(fresh.api)) == {*NAMES, "extra.txt"}
        assert counts(offline, fresh)[1:] == (3, 3, 3, 3, 0)


@pytest.mark.parametrize("defect", [
    "incomplete", "missing", "changed", "duplicate", "new-key", "absent-key", "uid", "expired",
    "denied", "overwrite", "same-key", "no-books", "no-status", "extra", "wrong-owner",
])
def test_entire_manifest_before_any_write(offline, batch, monkeypatch, defect):
    from legacy_transfer import fingerprint

    a, b = batch.rows
    record = b.record
    if defect == "incomplete":
        batch.rows = (a,)
        batch.payload = {1: batch.payload[1]}
    elif defect == "missing":
        batch.payload = {1: batch.payload[1]}
    elif defect == "extra":
        batch.payload[3] = b"unknown"
    elif defect == "changed":
        batch.payload[2] = b"x" + batch.payload[2][1:]
    elif defect == "new-key":
        batch.rows = (a, replace(b, record=replace(record, key=intent()["Idempotency-Key"])))
    elif defect == "uid":
        batch.uid = 8
    elif defect == "expired":
        batch.expiry = 0
    elif defect in {"denied", "no-books", "no-status"}:
        batch.banned.add({"denied": "put", "no-books": "books", "no-status": "status"}[defect])
    else:
        change = {"duplicate": {"name": a.record.name.upper()}, "same-key": {"key": a.record.key},
                  "absent-key": {"key": ""}, "wrong-owner": {"owner": 8}, "overwrite": {}}
        b = replace(b, record=replace(record, **change[defect]))
        batch.rows = (a, replace(b, target="latest") if defect == "overwrite" else b)
        batch.approved = fingerprint(batch.rows)
    with channel(offline, monkeypatch) as c:
        with pytest.raises((Conflict, PermissionError)):
            batch.run(1, 2)
        assert counts(offline, c) == (0, 0, 0, 0, 0, 0)
        assert not offline.files.files


def test_same_bytes_already_owned_and_tombstone(offline, monkeypatch, batch):
    name = NAMES[1]
    with channel(offline, monkeypatch) as c:
        submit(c.api, sources()[name], name)
        with pytest.raises(Conflict):
            batch.run(1, 2)
        assert directory(c.api).keys() == {name}
        assert remove(c.api, {**intent(), VERSION: directory(c.api)[name]}, name).status_code == 200
        with pytest.raises(Conflict):
            batch.run(1, 2)
        assert counts(offline, c)[1:] == (2, 2, 2, 2, 0)


def test_unstarted_is_not_a_retry_instruction(offline, monkeypatch, batch):
    with channel(offline, monkeypatch) as c:
        with pytest.raises(Pending):
            batch.run()
        assert counts(offline, c) == (0, 0, 0, 0, 0, 0)


@pytest.mark.parametrize("stop", ["staged", "registered", "reply"])
def test_interrupt_on_second_line_and_resume(offline, monkeypatch, batch, stop):
    from threading import Event

    from legacy_recovery import Unconfirmed

    registered = offline.db.register_actor
    published = offline.db.publish
    calls = []

    def interrupt(uid, req, authorize):
        calls.append(req.job_id)
        if len(calls) == 2 and stop == "staged":
            raise Pending
        result = registered(uid, req, authorize)
        if len(calls) == 2 and stop == "registered":
            raise Pending
        return result

    def lose_reply(attempt):
        receipt = published(attempt)
        if len(calls) == 2 and stop == "reply":
            raise Pending
        return receipt

    with channel(offline, monkeypatch), monkeypatch.context() as mp:
        mp.setattr(offline.db, "register_actor", interrupt)
        mp.setattr(offline.db, "publish", lose_reply)
        with pytest.raises(Pending):
            batch.run(1, 2)
    assert len(calls) == 2
    frozen = offline.files.files.copy()
    done = Event()

    def commit(attempt):
        receipt = published(attempt)
        done.set()
        return receipt

    with monkeypatch.context() as mp:
        if stop == "registered":
            mp.setattr(offline.db, "publish", commit)
        with channel(offline, mp) as restarted:
            if stop == "staged":
                for commands in ((), (1, 2)):
                    with pytest.raises(Unconfirmed) as exc:
                        batch.run(*commands)
                    assert exc.value.held
                assert offline.files.files == frozen
                assert directory(restarted.api).keys() == {NAMES[0]}
                assert not offline.db.lookup(calls[1])
            else:
                if stop == "registered":
                    assert done.wait(5)
                result = batch.run()
                assert [r.job_id for r in result] == calls
                assert batch.run(1, 2) == result
                assert directory(restarted.api).keys() == set(NAMES)
                for name, data in sources().items():
                    assert contents(read(restarted.api, name=name)) == data
            expected = 1 if stop == "staged" else 2
            assert offline.db.snapshot().revision == published.call_count == expected
            assert offline.sql.execute("SELECT COUNT(*), SUM(attempt_no) FROM catalog_jobs").fetchone() == (
                expected, expected)
            print("RESUMED", stop, len(calls), expected, published.call_count)


def test_revoked_roster_at_registration_cannot_publish(offline, monkeypatch, batch):
    register = offline.db.register_actor

    def revoke(*args):
        batch.rows = ()
        return register(*args)

    with channel(offline, monkeypatch) as c:
        monkeypatch.setattr(offline.db, "register_actor", revoke)
        with pytest.raises(PermissionError):
            batch.run(1, 2)
        assert counts(offline, c) == (0, 0, 0, 0, 0, 0)
        assert len(offline.files.files) == 1


def test_race_against_deleted_version_before_admission(offline, monkeypatch, batch):
    with channel(offline, monkeypatch) as c:
        real = batch.service.admit
        name = NAMES[0]

        def race(*args, **kwargs):
            monkeypatch.setattr(batch.service, "admit", real)
            submit(c.api, sources()[name], name)
            reply = remove(c.api, {**intent(), VERSION: directory(c.api)[name]}, name)
            assert reply.status_code == 200
            return real(*args, **kwargs)

        monkeypatch.setattr(batch.service, "admit", race)
        with pytest.raises(Conflict):
            batch.run(1, 2)
        assert counts(offline, c)[1:] == (2, 2, 2, 2, 0)
        assert directory(c.api) == {}


def test_same_name_replacement_is_never_a_successful_recovery(offline, monkeypatch, batch):
    with channel(offline, monkeypatch) as c:
        batch.run(1, 2)
        current = directory(c.api)[NAMES[0]]
        replacement = b"a distinct later work " * 10
        submit(c.api, replacement, NAMES[0], current)
        with pytest.raises(Conflict):
            batch.run(1, 2)
        assert contents(read(c.api, name=NAMES[0])) == replacement
        assert counts(offline, c)[1:] == (3, 3, 3, 3, 0)


def test_cold_read_failure_never_reissues(offline, monkeypatch, batch):
    with channel(offline, monkeypatch) as c:
        report = batch.run(1, 2)
        book, = (p for p in offline.files.files if "final" in p.parts and p.name == NAMES[0])
        with monkeypatch.context() as mp:
            mp.setitem(offline.files.files, book, b"changed")
            with pytest.raises(Pending):
                batch.run()
            with pytest.raises(Pending):
                batch.run(1, 2)
        assert batch.run() == report
        assert counts(offline, c)[1:] == (2, 2, 2, 2, 0)


def test_release_does_not_allow_wrong_actor_type(offline, monkeypatch, batch):
    with channel(offline, monkeypatch) as c:
        alien = tuple(replace(row, record=replace(row.record, owner=7.0)) for row in batch.rows)
        snapshots = iter([batch.rows])

        def substitute():
            return next(snapshots, alien)

        with pytest.raises(PermissionError):
            batch.run(1, 2, manifest=substitute)
        assert counts(offline, c) == (0, 0, 0, 0, 0, 0)
