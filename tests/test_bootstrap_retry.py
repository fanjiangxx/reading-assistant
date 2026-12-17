"""Startup probe only. No live server, filesystem database or SQL side effects."""

import importlib.util
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import MagicMock

import pymysql
import pytest
from fastapi.testclient import TestClient

import db
import main

MARK = "test-unavailable-private"


@pytest.fixture
def probe(monkeypatch):
    spec = importlib.util.spec_from_file_location("_isolated_db", db.__file__)
    d = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(d)
    clock = SimpleNamespace(now=10.0)
    clock.monotonic = lambda: clock.now
    monkeypatch.setenv("FINRAG_DB", "mysql")
    d.time = clock
    d.logger = MagicMock()
    connection = MagicMock()
    server = MagicMock(return_value=connection)
    monkeypatch.setattr(pymysql, "connect", server)
    monkeypatch.setattr(main, "db_status", d.status)
    monkeypatch.setattr(main.cache, "status", dict)
    monkeypatch.setattr(main.rate_limit, "status", dict)
    return SimpleNamespace(db=d, clock=clock, connect=server, connection=connection)


def status():
    response = TestClient(main.app).get("/version")
    assert response.status_code == 200
    assert MARK not in response.text
    return response.json()["db"]


def test_first_connect_can_recover(probe):
    probe.connect.side_effect = pymysql.OperationalError(2003, MARK)
    assert not probe.db.ensure()
    probe.connect.side_effect = None
    probe.clock.now += 3600
    assert probe.db.ensure()
    assert probe.connect.call_count == 3


def test_status_is_not_bootstrap(probe, monkeypatch):
    assert status()["state"] == "unprobed"
    monkeypatch.setenv("FINRAG_DB", "off")
    assert not probe.db.ensure()
    assert status()["state"] == "disabled"
    probe.connect.assert_not_called()


def test_bounded_bootstrap(probe):
    probe.connect.side_effect = pymysql.OperationalError(2003, MARK)
    assert not probe.db.ensure()
    assert status()["reason"] == "unavailable"
    assert MARK not in str(probe.db.logger.mock_calls)
    probe.clock.now += 29
    assert not probe.db.ensure()
    assert probe.connect.call_count == 1
    probe.clock.now += 1
    probe.connect.side_effect = None
    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(lambda _: probe.db.ensure(), range(16)))
    assert status()["backend"] == "mysql"
    assert probe.connect.call_count == 3
    assert probe.connection.close.call_count == 2


def test_unfinished_schema_is_not_retried(probe):
    execute = probe.connection.cursor.return_value.__enter__.return_value.execute
    execute.side_effect = pymysql.OperationalError(2013, MARK)
    assert not probe.db.ensure()
    probe.clock.now += 3600
    assert not probe.db.ensure()
    assert probe.connect.call_count == 1
    assert execute.call_count == 1
    assert status()["reason"] == "failed"


def test_toggle_does_not_bypass_disabled(probe, monkeypatch):
    assert probe.db.ensure()
    monkeypatch.setenv("FINRAG_DB", "off")
    assert not probe.db.ensure()
    assert status()["state"] == "disabled"
    assert probe.connect.call_count == 2


def test_invalid_settings_do_not_masquerade_as_a_disconnection(probe, monkeypatch):
    monkeypatch.setenv("DB_PORT", "synthetic-invalid")
    with pytest.raises(ValueError, match="synthetic-invalid"):
        probe.db.ensure()
    probe.connect.assert_not_called()
