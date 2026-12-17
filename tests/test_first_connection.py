"""Offline bootstrap decisions before any SQL is sent."""

import importlib.util
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pymysql
import pytest

import db


@pytest.fixture
def attempt(monkeypatch):
    spec = importlib.util.spec_from_file_location("_test_db", db.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    clock = SimpleNamespace(now=0)
    module.time = SimpleNamespace(monotonic=lambda: clock.now)
    module.logger = MagicMock()
    server = MagicMock()
    monkeypatch.setattr(pymysql, "connect", server)
    monkeypatch.setenv("FINRAG_DB", "mysql")
    monkeypatch.setenv("DB_PORT", "3306")
    return module, server, clock


def attempts(attempt):
    module, server, clock = attempt
    counts = []
    for clock.now in (0, 29, 30, 3600):
        assert module.ensure() is False
        counts.append(server.call_count)
        assert "private-test" not in str(module.status())
    assert "private-test" not in str(module.logger.mock_calls)
    return counts


@pytest.mark.parametrize(
    "error",
    [
        pymysql.OperationalError(1045, "private-test"),
        ValueError("private-test"),
        OverflowError("private-test"),
        RuntimeError("private-test"),
        pymysql.OperationalError(9999, "private-test"),
        pymysql.OperationalError(),
        pymysql.InternalError(2003, "private-test"),
    ],
)
def test_non_transient_failure_stays_terminal(attempt, error):
    module, server, _ = attempt
    server.side_effect = error
    assert attempts(attempt) == [1, 1, 1, 1]
    assert module.status()["reason"] == "failed"


@pytest.mark.parametrize("port", ["70000", "-1", "0"])
def test_port_range_rejected_before_driver(attempt, monkeypatch, port):
    module, server, _ = attempt
    server.side_effect = OverflowError("private-test")
    monkeypatch.setenv("DB_PORT", port)
    assert attempts(attempt) == [0, 0, 0, 0]
    assert module.status()["reason"] == "failed"


def test_driver_missing_is_not_availability(attempt, monkeypatch):
    module, _, _ = attempt
    monkeypatch.setitem(sys.modules, "pymysql", None)
    assert attempts(attempt) == [0, 0, 0, 0]
    assert module.status()["reason"] == "failed"


def test_denied_before_server_becomes_available(attempt):
    module, server, clock = attempt
    server.side_effect = pymysql.OperationalError(1045, "private-test")
    assert not module.ensure()
    server.side_effect = None
    clock.now += 30
    assert not module.ensure()
    assert server.call_count == 1
    server.return_value.cursor.assert_not_called()


@pytest.mark.parametrize("cause", [PermissionError(), OSError(), ValueError()])
def test_unrecognized_wrapped_cause(attempt, cause):
    _, server, _ = attempt
    error = pymysql.OperationalError(2003, "private-test")
    error.original_exception = cause
    server.side_effect = error
    assert attempts(attempt) == [1, 1, 1, 1]


@pytest.mark.parametrize("cause", [None, ConnectionRefusedError(), TimeoutError()])
def test_first_connect_retry_window(attempt, cause):
    module, server, _ = attempt
    error = pymysql.OperationalError(2003, "private-test")
    if cause:
        error.original_exception = cause
    server.side_effect = error
    assert attempts(attempt) == [1, 1, 2, 3]
    assert module.status()["reason"] == "unavailable"
