"""Controlled Redis and moving windows. Every HTTP request is in process."""

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock
from uuid import uuid4

import pytest
import redis
from fastapi.testclient import TestClient
from limits import storage
from limits.storage import memory

import main
from routers import chat
from tests.storage_fixtures import MARK, make_store, version


@pytest.fixture
def setup(monkeypatch):
    return make_store(monkeypatch)


@pytest.mark.parametrize("mode", ["auto", "off"])
def test_separate_hits(setup, monkeypatch, mode):
    monkeypatch.setenv("FINRAG_REDIS", mode)
    assert setup.rate.check("synthetic")[0]
    assert (setup.remote.call_count, setup.hit.call_count) == ((1, 1) if mode == "auto" else (0, 0))
    setup.create.assert_not_called()


@pytest.mark.parametrize("mode", ["auto", "off"])
def test_cold_status_has_no_io(setup, monkeypatch, mode):
    monkeypatch.setenv("FINRAG_REDIS", mode)
    for _ in range(3):
        status = version()
        assert status["redis"]["state"] == ("disabled" if mode == "off" else "unprobed")
        assert status["rate_limit"]["state"] == "unprobed"
        assert status["rate_limit"]["mode"] == mode
        assert not status["rate_limit"]["enabled"]
    setup.create.assert_not_called()
    setup.remote.assert_not_called()


@pytest.mark.parametrize("mode", ["off", "auto"])
def test_limit_and_reset(setup, monkeypatch, mode):
    monkeypatch.setenv("FINRAG_REDIS", mode)
    check = setup.rate.check
    assert [check("u")[0] for _ in range(4)] == [True, True, True, False]
    assert check("v")[0]
    setup.clock.now += 4
    assert check("u") == (False, {"limit": 3, "window": 10, "retry_after": 6})
    setup.clock.now += 7
    assert check("u")[0]
    assert setup.hit.call_count == (7 if mode == "auto" else 0)
    observed = version()["rate_limit"]
    assert observed["backend"] == ("memory" if mode == "off" else "redis")
    assert observed["enabled"] is True
    assert observed["state"] == "ready"


def concurrent(work, n=12):
    barrier = threading.Barrier(n)

    def run(_):
        barrier.wait(timeout=10)
        return work()

    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(run, range(n)))


@pytest.mark.parametrize("mode", ["off", "auto"])
def test_concurrent_quota(setup, monkeypatch, mode):
    monkeypatch.setenv("FINRAG_REDIS", mode)
    assert sum(concurrent(lambda: setup.rate.check("u")[0])) == 3
    assert setup.hit.call_count == (12 if mode == "auto" else 0)
    assert setup.remote.call_count == (1 if mode == "auto" else 0)


def test_off_after_use_never_touches_stale_handles(setup, monkeypatch):
    assert setup.c.client() is setup.conn
    assert setup.rate.check("u")[0]
    monkeypatch.setenv("FINRAG_REDIS", " OFF ")
    assert setup.c.client() is None
    assert setup.c.get_json("u") is None
    assert setup.rate.check("u")[0]
    assert setup.rate.status()["backend"] == "memory"
    assert setup.c.status()["state"] == "disabled"
    setup.conn.get.assert_not_called()
    assert setup.hit.call_count == 1


@pytest.mark.parametrize("point", ["create", "hit"])
def test_backoff_and_recovery(setup, point, monkeypatch):
    target = setup.remote if point == "create" else setup.hit
    target.side_effect = redis.ConnectionError(MARK)
    warnings = Mock()
    monkeypatch.setattr(setup.rate, "logger", warnings)
    assert setup.c.client() is setup.conn
    for now in (1000, 1029):
        setup.clock.now = now
        result = concurrent(lambda: setup.rate.check("u"))
        assert all(ok and info["degraded"] for ok, info in result)
        assert target.call_count == 1
        status = version()
        assert status["rate_limit"]["state"] == "unavailable"
        assert status["rate_limit"]["reason"] == "unavailable"
        assert status["redis"]["backend"] == "redis"
    assert MARK not in str(warnings.mock_calls)
    target.side_effect = None
    setup.clock.now = 1030
    assert sum(concurrent(lambda: setup.rate.check("u")[0])) == 3
    assert setup.remote.call_count == 2
    assert setup.hit.call_count == (12 if point == "create" else 13)
    assert version()["rate_limit"]["state"] == "ready"


def test_rejection_survives_stats_error(setup):
    for _ in range(3):
        assert setup.rate.check("u")[0]
    stats = Mock(side_effect=redis.TimeoutError(MARK))
    setup.store.get_moving_window = stats
    for _ in range(2):
        ok, info = setup.rate.check("u")
        assert not ok
        assert info["retry_after"] == 10
    assert stats.call_count == 1
    assert setup.hit.call_count == 5
    assert version()["rate_limit"]["state"] == "degraded"


@pytest.mark.parametrize("method", ["ping", "get", "set", "delete", "incrby", "mget"])
def test_cache_failures_are_local_to_cache(setup, method, monkeypatch):
    target = getattr(setup.conn, method)
    target.side_effect = redis.ConnectionError(MARK)
    c = setup.c
    assert setup.rate.check("u")[0]
    log = Mock()
    monkeypatch.setattr(c, "logger", log)
    op = {
        "ping": c.client,
        "get": lambda: c.get_json("key"),
        "set": lambda: c.set_json("key", 1),
        "delete": lambda: c.delete("key"),
        "incrby": lambda: c.bump("counter"),
        "mget": lambda: c.stats(("counter",)),
    }[method]
    op()
    assert target.call_count == 1
    setup.clock.now += 29
    assert c.client() is None
    data = version()
    assert data["redis"]["reason"] == "unavailable"
    assert data["rate_limit"]["backend"] == "redis"
    assert MARK not in str(log.mock_calls)
    target.side_effect = None
    setup.clock.now += 1
    assert all(client is setup.conn for client in concurrent(c.client))
    assert setup.create.call_count == 2
    assert setup.conn.ping.call_count == 2
    assert version()["redis"]["state"] == "ready"
    assert setup.conn.ping.call_count == 2
    setup.conn.info.assert_not_called()
    setup.conn.dbsize.assert_not_called()


def test_observe_during_initialization_without_recursion(setup):
    seen = []

    def observed(*args, **kwargs):
        seen.append(setup.rate.status()["state"])
        return setup.store

    setup.remote.side_effect = observed
    assert setup.rate.check("u")[0]
    assert seen == ["unprobed"]
    assert setup.remote.call_count == 1
    setup.create.assert_not_called()


def test_no_transport_replay(setup):
    assert setup.rate.check("u")[0]
    assert setup.c.client() is setup.conn
    for factory in (setup.remote, setup.create):
        options = factory.call_args.kwargs
        assert options["socket_timeout"] == 1
        assert options["socket_connect_timeout"] == 1
        assert options["retry"].get_retries() == 0


@pytest.mark.parametrize("path", ["/ask", "/tutor"])
def test_route_charges_once_per_request(setup, monkeypatch, path):
    import stream_lifecycle as life

    monkeypatch.setenv("FINRAG_REDIS", "off")
    monkeypatch.setattr(life, "rate_limit", setup.rate)
    monkeypatch.setattr(main.auth, "user_from_request", lambda _: {"id": 1})
    fake = Mock(side_effect=lambda *a, **k: ([], iter([(True, "", "answer")]), {}))
    tutor = Mock(
        side_effect=lambda *a, **k: iter([{"type": "token", "text": "answer"}, {"type": "end"}])
    )
    monkeypatch.setattr(chat, "begin_ask", fake)
    monkeypatch.setattr(chat, "stream_tutor", tutor)
    client = TestClient(main.app)
    requests = [{"problem": "synthetic", "rid": uuid4().hex} for _ in range(5)]
    results = [client.get(path, params=params).text for params in requests]
    assert ["event: rate_limited" in text for text in results] == [False] * 3 + [True] * 2
    assert all(text.count("event: done") == 1 for text in results)
    assert "data: duplicate" in client.get(path, params=requests[0]).text
    assert "event: rate_limited" in client.get(path, params=requests[-1]).text
    assert all(params["rid"] not in life._RID_ACTIVE for params in requests)
    assert fake.call_count + tutor.call_count == 3
    assert setup.remote.call_count == setup.hit.call_count == 0


def test_reentrant_factory_is_not_a_second_probe(setup):
    nested = []

    def create(*args, **kwargs):
        if not nested:
            nested.append(None)
            nested[0] = setup.rate.check("nested")
        return setup.store

    setup.remote.side_effect = create
    assert setup.rate.check("u")[0]
    assert setup.remote.call_count == 1
    assert setup.hit.call_count == 1
    assert nested[0][1]["degraded"] is True


def test_reentrant_cache_does_not_ping_twice(setup):
    nested = []

    def ping():
        if not nested:
            nested.append(None)
            nested[0] = setup.c.client()
        return True

    setup.conn.ping.side_effect = ping
    assert setup.c.client() is setup.conn
    assert setup.create.call_count == 1
    assert nested == [None]


def test_local_initialization_is_not_proof(setup, monkeypatch):
    monkeypatch.setenv("FINRAG_REDIS", "off")
    fail = Mock(side_effect=ValueError("broken local clock"))
    with monkeypatch.context() as fault:
        fault.setattr(memory.MemoryStorage, "acquire_entry", fail)
        with pytest.raises(ValueError, match="broken local clock"):
            setup.rate.check("u")
    assert setup.rate.status()["state"] == "failed"
    assert setup.rate.check("u")[0]
    assert setup.rate.status()["state"] == "ready"
    setup.remote.assert_not_called()


def test_store_stats_recovers_independently(setup):
    check = setup.rate.check
    for _ in range(3):
        assert check("u")[0]
    original = setup.store.get_moving_window
    setup.store.get_moving_window = Mock(side_effect=redis.ConnectionError(MARK))
    assert not check("u")[0]
    setup.store.get_moving_window = original
    setup.clock.now += 31
    assert [check("u")[0] for _ in range(4)] == [True, True, True, False]
    assert setup.rate.status()["state"] == "ready"
    assert setup.hit.call_count == 8
    assert setup.remote.call_count == 1


@pytest.mark.parametrize("client", ["cache", "limiter"])
def test_late_failure_cannot_invalidate_replacement(setup, client):
    start = threading.Event()
    finish = threading.Event()

    def fail(*args, **kwargs):
        start.set()
        assert finish.wait(timeout=5)
        raise redis.ConnectionError(MARK)

    if client == "cache":
        target = setup.conn.get
        setup.create.side_effect = [setup.conn, Mock()]
        send = lambda: setup.c.get_json("entry")
        state = setup.c.status
    else:
        target = setup.hit
        setup.remote.side_effect = [setup.store, storage.MemoryStorage()]
        send = lambda: setup.rate.check("u")
        state = setup.rate.status
    send()
    target.side_effect = fail
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(send)
        try:
            assert start.wait(timeout=5)
            target.side_effect = redis.ConnectionError(MARK)
            send()
            assert state()["state"] == "unavailable"
            setup.clock.now += 31
            send()
            assert state()["state"] == "ready"
        finally:
            finish.set()
        future.result(timeout=5)
    assert state()["state"] == "ready"
    assert setup.create.call_count + setup.remote.call_count == 2


def test_off_retains_quota_across_mode_change(setup, monkeypatch):
    monkeypatch.setenv("FINRAG_REDIS", "off")
    for _ in range(3):
        assert setup.rate.check("u")[0]
    monkeypatch.setenv("FINRAG_REDIS", "auto")
    assert setup.rate.check("u")[0]
    monkeypatch.setenv("FINRAG_REDIS", "off")
    assert not setup.rate.check("u")[0]
    assert setup.hit.call_count == 1


def test_status_projects_only_stable_values(setup, monkeypatch):
    def malformed():
        return {
            "state": MARK,
            "backend": MARK,
            "reason": MARK,
            "mode": MARK,
            "url": MARK,
            "private": MARK,
        }

    monkeypatch.setattr(main, "db_status", malformed)
    monkeypatch.setattr(setup.c, "status", malformed)
    monkeypatch.setattr(setup.rate, "status", malformed)
    values = version()
    for name in ("rate_limit", "redis", "db"):
        assert values[name]["state"] == "unprobed"
        assert values[name]["backend"] == "unknown"
    assert values["redis"]["url"] == ""
    assert values["rate_limit"]["enabled"] is False


def test_fallback_does_not_charge_again_after_a_lost_receipt(setup):
    original = memory.MemoryStorage.acquire_entry.__get__(setup.store)

    def lost(*args, **kwargs):
        assert original(*args, **kwargs)
        raise redis.TimeoutError(MARK)

    setup.hit.side_effect = lost
    assert setup.rate.check("u")[1]["degraded"]
    assert setup.rate.check("u")[1]["degraded"]
    assert setup.hit.call_count == 1
    assert setup.remote.call_count == 1


def test_real_redis_storage_constructor_no_transport(setup, monkeypatch):
    from limits.storage.redis import RedisStorage

    monkeypatch.setattr(storage, "RedisStorage", RedisStorage)
    setup.conn.register_script.return_value.return_value = 1
    assert setup.rate.check("u")[0]
    assert setup.create.call_count == 1
    assert setup.create.call_args.kwargs["retry"].get_retries() == 0
    assert setup.conn.register_script.return_value.call_count == 1
    setup.conn.ping.assert_not_called()
