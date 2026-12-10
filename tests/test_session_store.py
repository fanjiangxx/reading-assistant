"""会话写入：单条 INSERT、并发冲突不再静默降级、错误语义。"""

import pytest
import pymysql

import session_store as ss


class FakeCursor:
    """记录 SQL；可指定 execute 时抛出的异常。"""

    def __init__(self, fail: Exception | None = None):
        self.queries: list[tuple[str, tuple]] = []
        self.fail = fail

    def execute(self, sql, params=None):
        self.queries.append((" ".join(str(sql).split()), tuple(params or ())))
        if self.fail is not None:
            raise self.fail

    def fetchone(self):
        return None

    def fetchall(self):
        return []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    ss._sessions.clear()
    ss._mem_meta.clear()
    monkeypatch.setattr(ss.cache, "delete", lambda *a, **k: None)
    monkeypatch.setattr(ss.cache, "bump", lambda *a, **k: None)
    yield
    ss._sessions.clear()
    ss._mem_meta.clear()


def _patch_cursor(monkeypatch, cur):
    from contextlib import contextmanager

    @contextmanager
    def fake_cursor():
        yield cur

    monkeypatch.setattr(ss, "cursor", fake_cursor)


def test_append_is_one_insert_without_seq(monkeypatch):
    cur = FakeCursor()
    _patch_cursor(monkeypatch, cur)
    ss.append("s1", "user", "你好")

    sql = " ".join(q for q, _ in cur.queries)
    assert "INSERT INTO sessions" in sql
    assert "MAX(seq)" not in sql
    assert "seq" not in sql.split("INSERT INTO sessions")[1].split("VALUES")[0]


def test_integrity_error_is_not_silently_swallowed(monkeypatch):
    cur = FakeCursor(pymysql.err.IntegrityError(1062, "Duplicate entry"))
    _patch_cursor(monkeypatch, cur)
    with pytest.raises(pymysql.err.IntegrityError):
        ss.append("s2", "user", "会失败")
    assert "s2" not in ss._sessions


def test_operational_error_falls_back_to_memory(monkeypatch):
    cur = FakeCursor(pymysql.err.OperationalError(2006, "server gone"))
    _patch_cursor(monkeypatch, cur)
    ss.append("s3", "user", "库断了")
    assert len(ss._sessions["s3"]) == 1


def test_session_exists_is_false_on_db_error(monkeypatch):
    cur = FakeCursor(pymysql.err.OperationalError(2006, "server gone"))
    _patch_cursor(monkeypatch, cur)
    assert ss.session_exists("s4") is False


def test_fetch_orders_by_auto_increment_id(monkeypatch):
    cur = FakeCursor()
    _patch_cursor(monkeypatch, cur)
    ss._fetch("s5", 6)
    assert "ORDER BY id DESC" in cur.queries[0][0]