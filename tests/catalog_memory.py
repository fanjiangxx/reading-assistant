"""Run the production SQL on an in-memory dialect adapter, without simulating locks."""

import re
import sqlite3
from unittest.mock import Mock

import pytest
from dbutils.pooled_db import PooledDB

import db


def dialect(sql):
    sql = " ".join(sql.split())
    if "FROM information_schema.COLUMNS" in sql:
        return """SELECT lower(type), CASE WHEN [notnull]=0 THEN 'YES' ELSE 'NO' END, dflt_value
                  FROM pragma_table_info('catalog_jobs') WHERE name='actor_user_id'"""
    sql = re.sub(r" ENGINE=InnoDB.*", "", sql)
    sql = re.sub(r", KEY idx_pending \([^)]+\)", "", sql)
    sql = re.sub(r" ON DUPLICATE KEY UPDATE .*", " ON CONFLICT DO NOTHING", sql)
    return sql.removesuffix(" FOR UPDATE").replace("%s", "?")


class Cursor(sqlite3.Cursor):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def execute(self, sql, args=()):
        statement = " ".join(sql.split())
        self.connection.commands.append(statement)
        self.connection.boundary(statement)
        result = super().execute(dialect(sql), args)
        self.connection.boundary("after " + statement)
        return result


class Memory(sqlite3.Connection):
    now = 1000

    def cursor(self):
        return super().cursor(factory=Cursor)

    def begin(self):
        self.execute("BEGIN")

    def commit(self):
        self.boundary("commit")
        super().commit()
        self.boundary("committed")

    def interrupt_once(self, prefix, fault):
        def hit(sql):
            if sql.startswith(prefix) and not triggered.called:
                triggered(sql)
                raise fault

        triggered = Mock()
        self.boundary = hit
        return triggered


@pytest.fixture
def catalog(monkeypatch):
    import doc_catalog

    memory = sqlite3.connect(":memory:", factory=Memory, isolation_level=None)
    memory.execute("PRAGMA foreign_keys=ON")
    memory.create_function("UNIX_TIMESTAMP", 0, lambda: memory.now)
    memory.commands = []
    memory.boundary = lambda sql: None
    memory.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
    memory.executemany("INSERT INTO users VALUES (?)", [(7,), (8,)])
    for statement in db.CATALOG_DDL:
        memory.cursor().execute(statement)
    pool = PooledDB(lambda: memory, maxconnections=1, ping=0, failures=sqlite3.Error)
    monkeypatch.setattr(db, "_pool", pool)
    monkeypatch.setattr(db, "mode", lambda: "mysql")
    monkeypatch.setattr(db, "ensure", lambda: pytest.fail("implicit migration"))
    try:
        yield doc_catalog, memory
    finally:
        assert pool._connections == 0
        pool.close()
        memory.close()


def request(api, job="first", body=b"A", base=None, name="alpha", action="put"):
    from job_state import digest

    return api.Request(job, name, base, digest(body), action)


def bundle(attempt, body):
    from catalog_versions import Assets, vector_id

    doc = attempt.request.doc_id
    gen = attempt.generation
    chunks = [
        dict(doc_id=doc, page=i + 1, id=str(i), text=str(i) + body.decode(), chunk_version="1")
        for i in range(3)
    ]
    vectors = dict(
        ids=[vector_id(gen, doc, c["id"]) for c in chunks],
        documents=[c["text"] for c in chunks],
        metadatas=[dict(doc_id=doc, page=c["page"], generation=gen) for c in chunks],
        embeddings=[[float(i), 0.5] for i in range(3)],
    )
    return Assets(body, chunks, vectors, {"bm25": body + b"index", "preview": body}, "parse1", "embed1")


def prepare(api, req, body):
    api.register(req)
    attempt = api.claim(req)
    if req.operation == "delete":
        api.seal(attempt)
    else:
        source = bundle(attempt, body)
        api.seal(attempt, source, bundle(attempt, body), source.vectors["ids"][:1])
    return attempt
