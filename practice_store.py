"""Account-scoped practice cards. One conditional update commits a whole transition."""

import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from uuid import uuid4

import pymysql
from fastapi import HTTPException

from db import cursor

_TABLE = """
CREATE TABLE IF NOT EXISTS practice_cards_v1 (
    owner_id BIGINT NOT NULL,
    card_id CHAR(32) NOT NULL,
    source_key CHAR(64),
    created_event CHAR(64) NOT NULL,
    revision INTEGER NOT NULL,
    phase VARCHAR(20) NOT NULL,
    due_at VARCHAR(40),
    changed_at VARCHAR(40) NOT NULL,
    lease CHAR(32),
    expires BIGINT NOT NULL,
    payload MEDIUMTEXT NOT NULL,
    PRIMARY KEY (owner_id, card_id),
    UNIQUE (owner_id, source_key),
    UNIQUE (owner_id, created_event)
)
"""


def conflict():
    return HTTPException(409, "练习状态已变化，请刷新后继续。")


def _unavailable():
    return HTTPException(503, "暂时不能保存练习，请稍后再试。")


@contextmanager
def _sql():
    try:
        with cursor() as cur:
            if cur is None:
                raise _unavailable()
            yield cur
    except pymysql.err.IntegrityError:
        raise conflict() from None
    except (pymysql.MySQLError, OSError, ValueError, OverflowError):
        raise _unavailable() from None


@cache
def ensure_table():
    with _sql() as cur:
        cur.execute(_TABLE)


def _encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


@dataclass
class Card:
    uid: int
    id: str
    version: int
    data: dict
    lease: str | None = None

    def lock_model(self, timestamp: int):
        ticket = uuid4().hex
        with _sql() as cur:
            cur.execute(
                """UPDATE practice_cards_v1 SET lease=%s, expires=%s
                   WHERE owner_id=%s AND card_id=%s AND revision=%s AND expires<=%s""",
                (ticket, timestamp + 90, self.uid, self.id, self.version, timestamp),
            )
            if cur.rowcount != 1:
                raise conflict()
        self.lease = ticket

    def commit(self, changed_at: str):
        phase = self.data["status"]
        params = [phase, self.data["due_at"], changed_at, _encode(self.data),
                  self.uid, self.id, self.version]
        sql = """UPDATE practice_cards_v1 SET revision=revision+1, phase=%s, due_at=%s,
                 changed_at=%s, payload=%s, lease=NULL, expires=0"""
        if phase == "abandoned":
            sql += ", source_key=NULL"
        sql += " WHERE owner_id=%s AND card_id=%s AND revision=%s"
        if self.lease:
            sql += " AND lease=%s"
            params.append(self.lease)
        elif phase != "abandoned":
            sql += " AND expires<=%s"
            params.append(int(datetime.fromisoformat(changed_at).timestamp()))
        with _sql() as cur:
            cur.execute(sql, tuple(params))
            if cur.rowcount != 1:
                raise conflict()
        self.version += 1


def begin(uid: int, source_key: str, event: str, data: dict, timestamp: str) -> Card:
    ensure_table()
    with _sql() as cur:
        cur.execute(
            """SELECT card_id, revision, payload, created_event FROM practice_cards_v1
               WHERE owner_id=%s AND (created_event=%s OR source_key=%s)
               ORDER BY CASE WHEN created_event=%s THEN 0 ELSE 1 END LIMIT 1""",
            (uid, event, source_key, event),
        )
        if row := cur.fetchone():
            saved = json.loads(row[2])
            if row[3] == event and saved["creation"] != data["creation"]:
                raise conflict()
            return Card(uid, row[0], row[1], saved)
        pid = uuid4().hex
        cur.execute(
            """INSERT INTO practice_cards_v1
               (owner_id,card_id,source_key,created_event,revision,phase,changed_at,expires,payload)
               VALUES (%s,%s,%s,%s,0,'building',%s,0,%s)""",
            (uid, pid, source_key, event, timestamp, _encode(data)),
        )
        return Card(uid, pid, 0, data)


def get(uid: int, pid: str) -> Card:
    ensure_table()
    with _sql() as cur:
        cur.execute(
            """SELECT revision,payload FROM practice_cards_v1
               WHERE owner_id=%s AND card_id=%s AND revision>0""",
            (uid, pid),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "找不到这道练习。")
        return Card(uid, pid, row[0], json.loads(row[1]))


def overview(uid: int, timestamp: str) -> dict:
    ensure_table()
    query = """SELECT card_id,revision,phase,due_at FROM practice_cards_v1 WHERE owner_id=%s AND """
    result = {}
    with _sql() as cur:
        for name, clause, params in (
            ("active", "phase IN ('answering','feedback') ORDER BY changed_at DESC,card_id", (uid,)),
            ("due", "phase='scheduled' AND due_at<=%s ORDER BY due_at,card_id", (uid, timestamp)),
        ):
            cur.execute(query + clause + " LIMIT 1", params)
            row = cur.fetchone()
            result[name] = dict(zip(("id", "version", "status", "due_at"), row, strict=True)) if row else None
    return result
