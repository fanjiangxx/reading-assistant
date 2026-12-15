"""Exercise the shared pool and its transaction boundary without opening a server."""

import sqlite3
from unittest.mock import MagicMock, Mock, call

import dbutils.pooled_db
import pymysql
import pytest
from dbutils.pooled_db import PooledDB

import db


@pytest.fixture
def backend(monkeypatch):
    calls = []

    statements = []

    class Cursor(sqlite3.Cursor):
        def execute(self, sql, *args):
            statements.append((self.connection, sql))
            return super().execute(sql, *args)

    class Connection(sqlite3.Connection):
        lose = None

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            calls.append(self)
            self.execute("CREATE TABLE records (value INTEGER)")

        def cursor(self):
            return super().cursor(Cursor)

        def close(self):
            if self.in_transaction:
                calls.append("discard")
            super().close()

        def begin(self):
            self.execute("BEGIN")

        def commit(self):
            calls.append("commit")
            if self.lose == "before":
                raise OSError
            super().commit()
            if self.lose == "after":
                raise OSError

        def rollback(self):
            if self.in_transaction:
                calls.append("rollback")
            super().rollback()

    pool = PooledDB(
        sqlite3,
        database=":memory:",
        factory=Connection,
        isolation_level=None,
        mincached=1,
        maxconnections=1,
        blocking=False,
        failures=(sqlite3.OperationalError,),
    )
    monkeypatch.setenv("FINRAG_DB", "mysql")
    monkeypatch.setattr(db, "_pool", pool)
    monkeypatch.setattr(db, "_cached", True)
    try:
        yield calls[0], calls, statements
    finally:
        pool.close()


def read_back():
    with db.cursor() as cur:
        cur.execute("SELECT value FROM records ORDER BY value")
        return cur.fetchall()


def test_one_connection_and_return_to_legacy_reader(backend):
    conn, calls, statements = backend
    with db.transaction() as cur:
        assert conn.in_transaction
        cur.execute("INSERT INTO records VALUES (1)")
        cur.execute("INSERT INTO records VALUES (2)")
    assert statements == [
        (conn, "INSERT INTO records VALUES (1)"),
        (conn, "INSERT INTO records VALUES (2)"),
    ]
    assert not conn.in_transaction
    assert read_back() == [(1,), (2,)]
    assert calls == [conn, "commit"]


@pytest.mark.parametrize("abort", [KeyboardInterrupt, sqlite3.OperationalError])
def test_abort_returns_connection_without_replaying_statements(backend, abort):
    conn, calls, statements = backend

    def write():
        with db.transaction() as cur:
            cur.execute("INSERT INTO records VALUES (1)")
            if abort is KeyboardInterrupt:
                raise KeyboardInterrupt
            cur.execute("INSERT INTO missing VALUES (1)")

    with pytest.raises(abort):
        write()
    expected = [(conn, "INSERT INTO records VALUES (1)")]
    if abort is KeyboardInterrupt:
        assert calls == [conn, "rollback"]
    else:
        expected.append((conn, "INSERT INTO missing VALUES (1)"))
        assert len(calls) == 3
        assert calls[0] is conn
        assert calls[1] is not conn
        assert calls[2] == "discard"
    assert statements == expected
    assert read_back() == []


@pytest.mark.parametrize(("phase", "rows"), [("before", []), ("after", [(1,)])])
def test_unknown_commit_requires_readback(backend, phase, rows):
    conn, calls, statements = backend
    conn.lose = phase
    with pytest.raises(db.CommitUnknown) as error:
        with db.transaction() as cur:
            cur.execute("INSERT INTO records VALUES (1)")
    assert isinstance(error.value.__cause__, OSError)
    assert statements == [(conn, "INSERT INTO records VALUES (1)")]
    assert read_back() == rows
    assert calls == [conn, "commit"] + (["rollback"] if phase == "before" else [])


def test_disabled_keeps_legacy_fallback_and_never_borrows(monkeypatch):
    pool = Mock()
    monkeypatch.setenv("FINRAG_DB", "off")
    monkeypatch.setattr(db, "_cached", None)
    monkeypatch.setattr(db, "_reason", "")
    monkeypatch.setattr(db, "_pool", pool)
    with db.cursor() as cur:
        assert cur is None
    assert db.status()["backend"] == "fallback"
    with pytest.raises(db.TransactionUnavailable), db.transaction():
        pytest.fail("disabled")
    pool.connection.assert_not_called()


def test_unconfigured_lookup_keeps_original_fallback(monkeypatch):
    monkeypatch.delenv("FINRAG_DB", raising=False)
    monkeypatch.setattr(db, "_cached", None)
    monkeypatch.setattr(db, "_reason", "")
    connect = Mock(side_effect=OSError)
    monkeypatch.setattr(pymysql, "connect", connect)
    with db.cursor() as cur:
        assert cur is None
    assert db.mode() == "auto"
    assert db.status()["backend"] == "fallback"
    connect.assert_called_once()


def test_auto_borrow_failure_never_runs_business_or_creates_tables(monkeypatch):
    monkeypatch.delenv("FINRAG_DB", raising=False)
    pool = Mock()
    pool.connection.side_effect = OSError
    ensure = Mock()
    monkeypatch.setattr(db, "_pool", pool)
    monkeypatch.setattr(db, "ensure", ensure)
    with pytest.raises(db.TransactionUnavailable), db.transaction():
        pytest.fail("unavailable")
    pool.connection.assert_called_once_with(shareable=False)
    ensure.assert_not_called()


def test_cursor_and_transaction_share_one_lazy_pool(monkeypatch):
    monkeypatch.delenv("FINRAG_DB", raising=False)
    monkeypatch.setattr(db, "_cached", True)
    monkeypatch.setattr(db, "_pool", None)
    monkeypatch.setattr(db, "_cfg", dict)
    monkeypatch.setattr(db, "_dbname", lambda: "synthetic")
    monkeypatch.setattr(db, "_pool_max", lambda: 3)
    factory = MagicMock()
    monkeypatch.setattr(dbutils.pooled_db, "PooledDB", factory)
    with db.cursor() as cur:
        assert cur is not None
    with db.transaction() as tx:
        assert tx is not None
    factory.assert_called_once_with(
        creator=pymysql,
        maxconnections=3,
        mincached=2,
        maxcached=10,
        blocking=True,
        ping=1,
        database="synthetic",
    )
    borrow = factory.return_value.connection
    assert borrow.call_args_list == [call(), call(shareable=False)]
    borrow.return_value.begin.assert_called_once_with()
    borrow.return_value.commit.assert_called_once_with()
    assert borrow.return_value.close.call_count == 2
