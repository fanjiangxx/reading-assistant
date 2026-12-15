"""MySQL 薄层：连库、建表、探测状态。

设计约束：**调用方不被绑死**。连不上 MySQL 时自动降级为内存/目录扫描，
保证没装数据库的机器也能把 demo 跑起来（FINRAG_DB=off 可强制内存）。
"""

from __future__ import annotations

import logging
import os
import threading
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

_cached: bool | None = None
_reason = ""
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
    """探测一次并建表；结果在进程内缓存。失败只记 warning，不抛异常。"""
    global _cached, _reason
    if _cached is not None:
        return _cached
    if mode() == "off":
        _cached, _reason = False, "FINRAG_DB=off（强制内存）"
        return False
    try:
        import pymysql  # 延迟导入：没装也能降级跑
    except Exception as exc:  # noqa: BLE001
        _cached, _reason = False, f"未安装 pymysql：{exc}"
        logger.warning("MySQL 驱动缺失，降级内存/目录扫描：%s", _reason)
        return False

    cfg = _cfg()
    name = _dbname()
    try:
        # 先连服务器（不指定库）建库，再连库建表，避免「先手动 createdb」的前置步骤。
        conn = pymysql.connect(**cfg)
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
                cur.execute(
                    "INSERT IGNORE INTO users(id, username) VALUES (1, 'demo')"
                )
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        _cached = False
        _reason = f"{type(exc).__name__}: {exc}"[:200]
        logger.warning("MySQL 不可用，降级内存/目录扫描：%s", _reason)
        return False

    _cached, _reason = True, ""
    logger.info("MySQL 已连接：%s:%s/%s", cfg["host"], cfg["port"], name)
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
    """给 /version 用：一眼看出现在用的是谁。"""
    ok = ensure()
    return {
        "backend": "mysql" if ok else "fallback",
        "mode": mode(),
        "reason": _reason,
    }
