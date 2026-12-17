"""Private instances for in-process rate and cache tests."""
import importlib.util
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import redis
from fastapi.testclient import TestClient
from limits import storage
from limits.storage import memory

import cache
import main
import rate_limit

MARK = "private-failure-marker"

def fresh(module):
    spec = importlib.util.spec_from_file_location("_local_" + module.__name__, module.__file__)
    target = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(target)
    return target


def make_store(monkeypatch):
    for key, value in {
        "FINRAG_RATE_PER_MIN": "3",
        "FINRAG_RATE_WINDOW": "10",
        "FINRAG_REDIS": "auto",
        "REDIS_URL": "redis://example.invalid/0?label=" + MARK,
    }.items():
        monkeypatch.setenv(key, value)
    c = fresh(cache)
    rate = fresh(rate_limit)
    rate.cache = c
    clock = SimpleNamespace(now=1000.0)
    clock.time = clock.monotonic = lambda: clock.now
    rate.time = c.time = clock
    monkeypatch.setattr(memory, "time", clock)
    monkeypatch.setattr(memory, "threading", SimpleNamespace(RLock=threading.RLock, Timer=Mock()))
    conn = Mock()
    conn.ping.return_value = True
    conn.get.return_value = '{"ok":true}'
    create = Mock(return_value=conn)
    monkeypatch.setattr(redis.Redis, "from_url", create)
    store = storage.MemoryStorage()
    hit = Mock(wraps=store.acquire_entry)
    store.acquire_entry = hit
    remote = Mock(return_value=store)
    monkeypatch.setattr(storage, "RedisStorage", remote)
    monkeypatch.setattr(main, "rate_limit", rate)
    monkeypatch.setattr(main, "cache", c)
    monkeypatch.setattr(
        main, "db_status", lambda: {"mode": "off", "backend": "fallback", "reason": MARK}
    )
    monkeypatch.setattr(
        main.auth, "status", lambda: {"enabled": True, "demo_user": MARK, "extra": MARK}
    )
    return SimpleNamespace(
        rate=rate, c=c, conn=conn, create=create, clock=clock, remote=remote, hit=hit, store=store
    )


def version():
    result = TestClient(main.app).get("/version")
    assert result.status_code == 200
    assert MARK not in result.text
    return result.json()


