"""No server or filesystem. Test both sides of COMMIT and DBUtils connection ownership."""

import pymysql
import pytest
from catalog_memory import catalog as catalog
from catalog_memory import prepare, request
from dbutils.pooled_db import PooledDB

import db
from job_state import Pending


def test_dbutils_pymysql_transaction_commands(monkeypatch):
    commands = []
    client = pymysql.connect(defer_connect=True, autocommit=True)
    monkeypatch.setattr(client, "_execute_command", lambda cmd, sql: commands.append(sql))
    monkeypatch.setattr(client, "_read_ok_packet", lambda: None)
    pool = PooledDB(lambda: client, failures=pymysql.Error, maxconnections=1, ping=0)
    monkeypatch.setattr(db, "_pool", pool)
    monkeypatch.setattr(db, "mode", lambda: "mysql")
    monkeypatch.setattr(db, "ensure", lambda: pytest.fail("must not execute migrations"))
    with db.transaction():
        assert pool._connections == 1
    assert pool._connections == 0
    assert commands[:2] == ["BEGIN", "COMMIT"]
    commands.clear()
    with pytest.raises(KeyboardInterrupt), db.transaction():
        raise KeyboardInterrupt
    assert pool._connections == 0
    assert commands[:2] == ["BEGIN", "ROLLBACK"]
    assert "COMMIT" not in commands
    pool.close()


def test_disabled_has_no_directory_fallback(monkeypatch):
    monkeypatch.setattr(db, "mode", lambda: "off")
    with pytest.raises(db.TransactionUnavailable), db.transaction():
        pytest.fail("no database")


@pytest.mark.parametrize("boundary", [
    "after UPDATE catalog_clock", "after INSERT INTO catalog_heads", "after UPDATE catalog_versions",
    "after UPDATE catalog_jobs", "commit", "committed",
])
def test_transaction_faults_and_commit_reconciliation(catalog, boundary):
    api, memory = catalog
    attempt = prepare(api, request(api), b"A")
    memory.commands.clear()
    fault = memory.interrupt_once(boundary, TimeoutError("sentinel"))
    if boundary == "committed":
        result = api.publish(attempt)
        assert api.receipt(attempt.request) == result
        assert api.snapshot().entries == (result,)
        assert api.status(attempt.request) == "ready"
        with pytest.raises(api.Conflict):
            api.fail(attempt)
    else:
        with pytest.raises(Pending) as pending:
            api.publish(attempt)
        assert "sentinel" not in str(pending.value)
        assert api.receipt(attempt.request) is None
        assert api.status(attempt.request) == "running"
        assert api.snapshot().revision == 0
        assert api.snapshot().entries == ()
    fault.assert_called_once()
    assert sum(s.startswith("UPDATE catalog_clock") for s in memory.commands) == 1
    assert not memory.in_transaction


@pytest.mark.parametrize("when", ["commit", "committed"])
def test_process_interrupt_is_not_a_failure_receipt(catalog, when):
    api, memory = catalog
    attempt = prepare(api, request(api), b"A")
    fault = memory.interrupt_once(when, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        api.publish(attempt)
    fault.assert_called_once()
    assert not memory.in_transaction
    assert (api.receipt(attempt.request) is not None) == (when == "committed")
    assert api.status(attempt.request) == ("ready" if when == "committed" else "running")


def test_lost_reply_then_unreadable_requires_reconciliation_without_republish(catalog):
    api, memory = catalog
    old = api.publish(prepare(api, request(api, "old", b"O"), b"O"))
    attempt = prepare(api, request(api, base=old.generation), b"A")
    events = []

    def disconnect(sql):
        if sql == "committed" or (events and sql.startswith("SELECT")):
            events.append(sql)
            raise TimeoutError("sentinel")

    memory.commands.clear()
    memory.boundary = disconnect
    with pytest.raises(Pending):
        api.publish(attempt)
    assert len(events) == 2
    for read in (lambda: api.receipt(attempt.request), api.snapshot, lambda: api.status(attempt.request)):
        with pytest.raises(Pending):
            read()
    assert len(events) == 5
    memory.boundary = lambda _: None
    receipt = api.receipt(attempt.request)
    assert receipt.revision == 2
    assert api.snapshot().live == (receipt,)
    assert api.publish(attempt) == receipt
    assert api.receipt(old.request) == old
    assert sum(s.startswith("UPDATE catalog_heads") for s in memory.commands) == 1


def test_empty_is_authoritative_only_with_revision_and_valid_join(catalog):
    api, memory = catalog
    assert api.snapshot().entries == ()
    assert api.status(request(api)) is None
    attempt = prepare(api, request(api), b"A")
    api.publish(attempt)
    memory.execute("UPDATE catalog_versions SET manifest='{}'")
    for read in (api.snapshot, lambda: api.receipt(attempt.request), lambda: api.publish(attempt)):
        with pytest.raises(Pending):
            read()
    memory.execute("UPDATE catalog_clock SET slot=2")
    with pytest.raises(Pending):
        api.snapshot()


def test_missing_after_lost_reply_remains_unknown(catalog, monkeypatch):
    from catalog_memory import Cursor

    api, memory = catalog
    attempt = prepare(api, request(api), b"A")
    fault = memory.interrupt_once("committed", TimeoutError())
    original = Cursor.fetchone

    def no_evidence(cur):
        return None if fault.called else original(cur)

    with monkeypatch.context() as patch:
        patch.setattr(Cursor, "fetchone", no_evidence)
        with pytest.raises(Pending):
            api.publish(attempt)
    fault.assert_called_once()
    assert api.receipt(attempt.request).generation == attempt.generation


@pytest.mark.parametrize("broken", ["UPDATE", "COMMIT"])
def test_pool_may_reconnect_but_does_not_replay_transaction(monkeypatch, broken):
    connections, commands = [], []

    def create():
        conn = pymysql.connect(defer_connect=True, autocommit=True)
        connections.append(conn)
        conn.server_status = 0

        def record(cmd, sql):
            text = sql.decode() if isinstance(sql, bytes) else sql
            commands.append(text)
            if text.startswith(broken):
                raise pymysql.OperationalError(2013, "lost")

        conn._execute_command = record
        conn._read_ok_packet = lambda: None
        return conn

    pool = PooledDB(create, maxconnections=1, ping=0, failures=pymysql.OperationalError)
    monkeypatch.setattr(db, "mode", lambda: "mysql")
    monkeypatch.setattr(db, "_pool", pool)
    error = db.CommitUnknown if broken == "COMMIT" else pymysql.OperationalError

    def run_transaction():
        with db.transaction() as cur:
            if broken == "UPDATE":
                cur.execute("UPDATE catalog_clock SET revision=%s WHERE slot=1", (3,))

    with pytest.raises(error):
        run_transaction()
    assert len(connections) == 2
    assert sum(sql.startswith(broken) for sql in commands) == 1
    assert pool._connections == 0
    pool.close()


def test_corrupt_current_baseline_blocks_replacement(catalog):
    api, memory = catalog
    old = api.publish(prepare(api, request(api, "seed", b"O"), b"O"))
    new = prepare(api, request(api, base=old.generation), b"A")
    memory.execute("UPDATE catalog_versions SET manifest='{}' WHERE generation=?", (old.generation,))
    with pytest.raises(Pending):
        api.publish(new)
    assert memory.execute("SELECT generation FROM catalog_heads").fetchone() == (old.generation,)
    assert api.status(new.request) == "running"


@pytest.mark.parametrize("point", ["after UPDATE catalog_heads", "after UPDATE catalog_jobs"])
def test_existing_directory_and_other_book_unchanged_before_commit(catalog, point):
    api, memory = catalog
    old = api.publish(prepare(api, request(api, "seed", b"O"), b"O"))
    side = api.publish(prepare(api, request(api, "side", b"B", name="other"), b"B"))
    original = api.snapshot()
    new = prepare(api, request(api, base=old.generation), b"A")
    fault = memory.interrupt_once(point, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        api.publish(new)
    fault.assert_called_once()
    assert api.snapshot() == original
    assert original.live == (old, side)
    assert api.receipt(new.request) is None
    assert api.status(new.request) == "running"


def test_incremental_migration_is_separate_and_does_not_reset(catalog):
    api, memory = catalog
    assert not any("catalog_" in stmt for stmt in db._DDL)
    old = api.publish(prepare(api, request(api), b"A"))
    for statement in db.CATALOG_DDL:
        memory.cursor().execute(statement)
    assert api.snapshot().live == (old,)
    assert api.snapshot().revision == 1
    assert api.receipt(old.request) == old
