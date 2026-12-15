"""Exercise db.transaction with independent, in-memory SQL connections."""

import re
import sqlite3
from collections import defaultdict
from datetime import datetime
from threading import Event, Lock
from uuid import uuid4

import pymysql
import pytest
from fastapi.testclient import TestClient

import db
import main
import session_store
import stream_lifecycle as life
from routers import chat, sessions


class Medium:
    def __init__(self):
        self.uri = f"file:e1_{uuid4().hex}?mode=memory&cache=shared"
        self.reader = self.connect()
        self.reader.executescript("""
            CREATE TABLE session_meta(session_id TEXT PRIMARY KEY, doc_id TEXT, title TEXT,
                updated_at TEXT);
            CREATE TABLE sessions(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,
                role TEXT, content TEXT, hits TEXT, meta TEXT);
        """)
        self.log = []
        self.fail = ""
        self.lose = ""
        self.offline = False
        self.locks = defaultdict(Lock)
        self.before = lambda *_: None
        self.commits = []
        self.cache = {}
        self.sent = []
        self.histories = []
        self.connections = []
        self.started, self.release = Event(), Event()

    def connect(self):
        sql = sqlite3.connect(
            self.uri, uri=True, isolation_level=None, check_same_thread=False
        )
        sql.execute("PRAGMA case_sensitive_like=ON")
        return sql

    def connection(self, shareable=True):
        if self.offline:
            raise pymysql.err.OperationalError(2006, "disconnected")
        conn = Connection(self, len(self.connections))
        self.connections.append(conn)
        return conn

    def seed(self, sid, doc="A", title="初题"):
        self.reader.execute(
            "INSERT INTO session_meta VALUES (?, ?, ?, NULL)", (sid, doc, title)
        )
        self.reader.execute(
            "INSERT INTO sessions(session_id,role,content) VALUES (?, 'user', ?)",
            (sid, title),
        )

    def rows(self, sid):
        return self.reader.execute(
            "SELECT role,content FROM sessions WHERE session_id=? ORDER BY id", (sid,)
        ).fetchall()

    def assert_removed(self, sid):
        assert not self.rows(sid)
        assert not self.header(sid)

    def header(self, sid):
        return self.reader.execute(
            "SELECT doc_id,title FROM session_meta WHERE session_id=?", (sid,)
        ).fetchone()


class Connection:
    def __init__(self, medium, number):
        self.m = medium
        self.number = number
        self.conn = medium.connect()
        self.held = {}
        self.wrote = False

    def begin(self):
        self.conn.execute("BEGIN")

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.result = None

    def commit(self):
        loss = self.m.lose if self.wrote else ""
        if loss != "before":
            self.conn.commit()
        self.m.commits.append((self.number, loss or "ack"))
        if loss:
            raise pymysql.err.OperationalError(2013, "ack missing")

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()
        for lock in self.held.values():
            lock.release()

    def execute(self, statement, args=()):
        sql = " ".join(statement.split())
        self.m.log.append((self.number, self.conn.in_transaction, sql))
        self.m.before(self.number, sql, args)
        if self.m.offline or self.m.fail and self.m.fail in sql:
            raise pymysql.err.OperationalError(2013, "no reply")
        if "FOR UPDATE" in sql and "session_meta" in sql and "session_id =" in sql:
            sid = args[0]
            if sid not in self.held:
                assert self.conn.in_transaction
                lock = self.m.locks[sid]
                assert lock.acquire(timeout=5)
                self.held[sid] = lock
        sql = sql.replace(" FOR UPDATE", "").replace("%s", "?")
        sql = sql.replace(" AS BINARY", " AS TEXT")
        if "ON DUPLICATE KEY" in sql:
            sql = sql.split(" ON DUPLICATE KEY")[0].replace(
                "INSERT INTO", "INSERT OR IGNORE INTO"
            )
        sql = re.sub(r"\bIF\(", "iif(", sql)
        self.wrote |= sql.startswith(("INSERT", "DELETE", "UPDATE"))
        self.result = self.conn.execute(sql, args)
        self.lastrowid = self.result.lastrowid
        self.rowcount = self.result.rowcount
        return self.rowcount

    def fetchone(self):
        return self.result.fetchone()

    def fetchall(self):
        rows = self.result.fetchall()
        if [col[0] for col in self.result.description] == [
            "session_id",
            "title",
            "updated_at",
            "COUNT(s.id)",
        ]:
            return [
                (sid, title, datetime.fromisoformat(t) if t else t, n)
                for sid, title, t, n in rows
            ]
        return rows


@pytest.fixture
def medium(monkeypatch):
    m = Medium()
    monkeypatch.setenv("FINRAG_DB", "mysql")
    monkeypatch.setattr(db, "_connection_pool", lambda: m)
    monkeypatch.setattr(db, "ensure", lambda: True)
    monkeypatch.setattr(session_store, "_sessions", {})
    monkeypatch.setattr(session_store, "_mem_meta", {})
    monkeypatch.setattr(session_store, "_titles", {}, raising=False)
    monkeypatch.setattr(session_store, "_retired_legacy", set(), raising=False)
    monkeypatch.setattr(session_store.cache, "get_json", m.cache.get)
    monkeypatch.setattr(
        session_store.cache, "set_json", lambda k, v, ttl: m.cache.update({k: v})
    )
    monkeypatch.setattr(session_store.cache, "delete", lambda k: m.cache.pop(k, None))
    for name in ("_LIVE", "_RID_DONE", "_RID_RESULT"):
        monkeypatch.setattr(life, name, {})
    monkeypatch.setattr(life, "_RID_ACTIVE", set())
    monkeypatch.setattr(life, "_STOPPED", set())
    monkeypatch.setattr(life.rate_limit, "check", lambda _: (True, {}))
    monkeypatch.setattr(chat, "langsmith_tracing_on", lambda: False)
    monkeypatch.setattr(
        main.auth, "user_from_request", lambda r: {"id": int(r.headers.get("actor", 7))}
    )
    monkeypatch.setattr(sessions, "load_chunks", lambda: [])
    m.client = TestClient(main.app)
    yield m
    m.release.set()
    m.client.close()
    m.reader.close()
