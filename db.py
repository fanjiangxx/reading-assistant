"""MySQL 薄层：连库、建表、探测状态。

设计约束：**调用方不被绑死**。连不上 MySQL 时自动降级为内存/目录扫描，
保证没装数据库的机器也能把 demo 跑起来（FINRAG_DB=off 可强制内存）。
"""

from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import contextmanager, suppress

logger = logging.getLogger(__name__)

# 三张表：用户 / 文档元数据 / 会话消息。够画外键和 JOIN，不做完整业务模型。
_DDL = (
    """
    CREATE TABLE IF NOT EXISTS users (
      id            BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
      username      VARCHAR(64)  NOT NULL UNIQUE,
      password_hash VARCHAR(255) NULL,
      created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS documents (
      id          BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
      doc_id      VARCHAR(255) NOT NULL UNIQUE,
      user_id     BIGINT UNSIGNED NOT NULL DEFAULT 1,
      filename    VARCHAR(255) NOT NULL,
      suffix      VARCHAR(16)  NOT NULL DEFAULT '',
      size_bytes  BIGINT       NOT NULL DEFAULT 0,
      chunk_count INT          NOT NULL DEFAULT 0,
      status      VARCHAR(16)  NOT NULL DEFAULT 'ready',
      created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
      KEY idx_user (user_id),
      CONSTRAINT fk_doc_user FOREIGN KEY (user_id) REFERENCES users(id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
      id         BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
      session_id VARCHAR(64) NOT NULL,
      role       ENUM('user','assistant') NOT NULL,
      content    TEXT NOT NULL,
      hits       JSON NULL,
      meta       JSON NULL,
      created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
      KEY idx_sess (session_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS session_meta (
      session_id VARCHAR(64)  NOT NULL PRIMARY KEY,
      doc_id     VARCHAR(255) NOT NULL DEFAULT '',
      title      VARCHAR(120) NOT NULL DEFAULT '',
      created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
      KEY idx_doc (doc_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
)

# 只供显式增量迁移。启用版本读写前先在事务外执行。
_CATALOG_ENGINE = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin"
CATALOG_DDL = (
    """
    CREATE TABLE IF NOT EXISTS catalog_clock (
        slot TINYINT PRIMARY KEY,
        revision BIGINT UNSIGNED NOT NULL
    )""" + _CATALOG_ENGINE,
    "INSERT INTO catalog_clock (slot, revision) VALUES (1, 0) ON DUPLICATE KEY UPDATE slot=slot",
    """
    CREATE TABLE IF NOT EXISTS catalog_jobs (
        job_id VARCHAR(64) PRIMARY KEY,
        actor_user_id BIGINT UNSIGNED NULL,
        doc_id VARCHAR(255) NOT NULL,
        base_generation CHAR(32),
        input_sha CHAR(64) NOT NULL,
        operation VARCHAR(8) NOT NULL,
        status VARCHAR(8) NOT NULL,
        attempt_no BIGINT UNSIGNED NOT NULL DEFAULT 0,
        lease_until BIGINT UNSIGNED,
        KEY idx_pending (status, lease_until)
    )""" + _CATALOG_ENGINE,
    """
    CREATE TABLE IF NOT EXISTS catalog_versions (
        generation CHAR(32) PRIMARY KEY,
        job_id VARCHAR(64) NOT NULL,
        attempt_no BIGINT UNSIGNED NOT NULL,
        owner_token CHAR(32) NOT NULL,
        phase VARCHAR(12) NOT NULL,
        manifest JSON,
        proof_sha CHAR(64),
        revision BIGINT UNSIGNED UNIQUE,
        UNIQUE (job_id, attempt_no),
        FOREIGN KEY (job_id) REFERENCES catalog_jobs(job_id)
    )""" + _CATALOG_ENGINE,
    """
    CREATE TABLE IF NOT EXISTS catalog_caption_budget (
        scope_sha CHAR(64) PRIMARY KEY,
        used_slots BIGINT UNSIGNED NOT NULL
    )""" + _CATALOG_ENGINE,
    """
    CREATE TABLE IF NOT EXISTS catalog_heads (
        doc_id VARCHAR(255) PRIMARY KEY,
        generation CHAR(32) NOT NULL UNIQUE,
        FOREIGN KEY (generation) REFERENCES catalog_versions(generation)
    )""" + _CATALOG_ENGINE,
)

_cached: bool | None = None
_reason = ""
_probe_lock = threading.Lock()
_retry_at = 0.0
_pool = None
_pool_lock = threading.Lock()


def _pool_max() -> int:
    """连接池上限；30 个并发浏览用户已够用，MySQL 默认 151 连接。"""
    try:
        return max(2, int(os.getenv("FINRAG_DB_POOL_MAX", "20") or "20"))
    except ValueError:
        return 20


def mode() -> str:
    """auto（默认）/ mysql / off。"""
    return (os.getenv("FINRAG_DB", "auto") or "auto").strip().lower()


def _cfg() -> dict:
    return {
        "host": os.getenv("DB_HOST", "127.0.0.1"),
        "port": int(os.getenv("DB_PORT", "3306") or "3306"),
        "user": os.getenv("DB_USER", "root"),
        "password": os.getenv("DB_PASSWORD", ""),
        "charset": "utf8mb4",
        "autocommit": True,
        "connect_timeout": 3,
    }


def _dbname() -> str:
    return os.getenv("DB_NAME", "finrag") or "finrag"


def ensure() -> bool:
    """Retry a failed first handshake only, never replay uncertain migrations."""
    if mode() == "off":
        return False
    with _probe_lock:
        if _cached is True or _reason == "failed" or time.monotonic() < _retry_at:
            return _cached is True
        return _bootstrap()


def _first_connection(cfg):
    import pymysql
    from pymysql.constants import CR

    if not 1 <= cfg["port"] <= 65535:
        raise ValueError("Invalid database port")
    try:
        return pymysql.connect(**cfg)
    except pymysql.OperationalError as exc:
        cause = getattr(exc, "original_exception", None)
        if exc.args[:1] == (CR.CR_CONN_HOST_ERROR,) and (
            cause is None or isinstance(cause, (ConnectionError, TimeoutError))
        ):
            return None
        raise


def personal_site() -> bool:
    return os.getenv("FINRAG_PERSONAL_SITE") == "1"


def legacy_owner() -> int | None:
    """Only the confirmed original personal account can inherit unassigned data."""
    return 1 if personal_site() else None


def _bootstrap() -> bool:
    global _cached, _reason, _retry_at
    cfg = _cfg()
    name = _dbname()
    try:
        conn = _first_connection(cfg)
    except Exception:
        _cached, _reason = False, "failed"
        logger.warning("数据库首连失败，请检查后重启")
        return False
    if conn is None:
        _cached, _reason = False, "unavailable"
        _retry_at = time.monotonic() + 30
        logger.warning("数据库暂不可用")
        return False
    import pymysql

    try:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"CREATE DATABASE IF NOT EXISTS `{name}` "
                    "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
        finally:
            conn.close()

        conn = pymysql.connect(database=name, **cfg)
        try:
            with conn.cursor() as cur:
                for ddl in _DDL:
                    cur.execute(ddl)
                # 老库迁移：hits/meta 是后加的列；已存在就跳过。
                for alter in (
                    "ALTER TABLE sessions ADD COLUMN hits JSON NULL",
                    "ALTER TABLE sessions ADD COLUMN meta JSON NULL",
                    "ALTER TABLE users ADD COLUMN password_hash VARCHAR(255) NULL",
                    *(
                        ["ALTER TABLE users ADD COLUMN credential_version BIGINT UNSIGNED NOT NULL DEFAULT 0"]
                        if personal_site() else []
                    ),
                ):
                    try:
                        cur.execute(alter)
                    except Exception as exc:  # noqa: BLE001
                        if "Duplicate column" not in str(exc):
                            raise
                # 2026-12-10：会话排序改自增 id，删掉 seq 与唯一键。
                # 唯一键 + SELECT MAX(seq)+1 是并发丢消息的根因，见 session_store.append。
                for alter in (
                    "ALTER TABLE sessions DROP INDEX uk_sess_seq",
                    "ALTER TABLE sessions DROP COLUMN seq",
                ):
                    try:
                        cur.execute(alter)
                    except Exception as exc:  # noqa: BLE001
                        if "check that column/key exists" not in str(exc):
                            raise
                if personal_site():
                    # Preserve the original local owner through username changes.
                    cur.execute("SELECT id FROM users LIMIT 1")
                    if not cur.fetchone():
                        cur.execute("INSERT IGNORE INTO users(id, username) VALUES (1, 'demo')")
                else:
                    cur.execute("INSERT IGNORE INTO users(id, username) VALUES (1, 'demo')")
        finally:
            conn.close()
    except Exception:
        _cached, _reason = False, "failed"
        logger.warning("数据库初始化未完成，请检查后重启")
        return False

    _cached, _reason = True, ""
    _retry_at = 0.0
    return True


def _connection_pool():
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                import pymysql
                from dbutils.pooled_db import PooledDB

                _pool = PooledDB(
                    creator=pymysql,
                    maxconnections=_pool_max(),
                    mincached=2,
                    maxcached=10,
                    blocking=True,
                    ping=1,
                    database=_dbname(),
                    **_cfg(),
                )
    return _pool


class TransactionUnavailable(RuntimeError):
    """权威库不可用，禁止降级写入。"""


class CommitUnknown(TransactionUnavailable):
    """提交回执未知，必须在主库核对。"""


def require_account(cur, uid, *, lock=False):
    if type(uid) is not int or uid < 1:
        raise PermissionError
    cur.execute("SELECT id FROM users WHERE id=%s" + (" FOR UPDATE" if lock else ""), (uid,))
    if cur.fetchone() != (uid,):
        raise PermissionError


def _actor_column(cur):
    cur.execute("""SELECT COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT
                   FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE()
                   AND TABLE_NAME='catalog_jobs' AND COLUMN_NAME='actor_user_id'""")
    return cur.fetchone()


def require_catalog_actors(cur):
    if _actor_column(cur) != ("bigint unsigned", "YES", None):
        raise TransactionUnavailable


def upgrade_catalog_actors(cur):
    """Explicit administrative DDL only, on a separate connection outside a transaction."""
    if _actor_column(cur) is None:
        cur.execute("ALTER TABLE catalog_jobs ADD COLUMN actor_user_id BIGINT UNSIGNED NULL")
    require_catalog_actors(cur)


@contextmanager
def transaction():
    """在显式迁移过的主库上执行，独占连接，禁止在事务内透明重连。"""
    if mode() == "off":
        raise TransactionUnavailable
    try:
        conn = _connection_pool().connection(shareable=False)
    except Exception as exc:
        raise TransactionUnavailable from exc
    try:
        conn.begin()
        with conn.cursor() as cur:
            yield cur
        try:
            conn.commit()
        except Exception as exc:
            raise CommitUnknown from exc
    except BaseException:
        with suppress(Exception):
            conn.rollback()
        raise
    finally:
        try:
            conn.close()
        except Exception:
            logger.warning("归还事务连接失败")


@contextmanager
def cursor():
    """yield 一个 cursor；数据库不可用时 yield None（调用方走降级分支）。

    P3 压测发现：每次 query 都 `pymysql.connect()` 约 20–60ms（Docker 网络 +
    认证），30 个浏览用户就能把 P95 拖到 1.7s。这里改为 DBUtils 的线程安全
    连接池：借出/归还，不再每请求握手。
    """
    if not ensure():
        yield None
        return
    try:
        conn = _connection_pool().connection()
    except Exception as exc:  # noqa: BLE001
        logger.exception("取数据库连接失败，本轮降级：%s", exc)
        yield None
        return
    try:
        with conn.cursor() as cur:
            yield cur
    finally:
        # PooledDB 的 close() 是归还池子，不是断开 TCP。
        conn.close()


def status() -> dict:
    """Last bootstrap result only. Never initialize the database from /version."""
    selected = mode()
    if selected == "off":
        state = "disabled"
    elif _cached is True:
        state = "ready"
    else:
        state = _reason or "unprobed"
    return {
        "backend": "mysql" if state == "ready" else "fallback",
        "mode": selected,
        "state": state,
        "reason": state if state in ("failed", "unavailable") else "",
    }
