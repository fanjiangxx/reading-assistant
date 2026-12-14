"""P1 上传 worker：从 Redis 队列取任务，做增量索引，写回任务状态。

独立进程/容器运行，和 API 共享 MySQL、Redis、data 与 chroma 卷。
单 worker（不做多副本）；崩溃后启动时 recover 未确认任务。
"""

from __future__ import annotations

import logging
import signal
import time
from pathlib import Path

import doc_store
import job_queue
from project_env import startup_environment

with startup_environment(__name__, override=True):
    from reindex import upsert_document

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("finrag.worker")

_ROOT = Path(__file__).resolve().parent
_DATA_ROOT = (_ROOT / "data").resolve()
_stop = False


def _handle_stop(signum, frame) -> None:  # noqa: ARG001
    global _stop
    _stop = True
    logger.info("收到停止信号 %s，处理完当前任务后退出", signum)


def _fail(job_id: str, error: str) -> None:
    job_queue.set_job(
        job_id,
        status="failed",
        error=error[:500],
        updated_at=int(time.time()),
    )
    logger.warning("上传任务失败 %s：%s", job_id, error)


def process(item: dict) -> None:
    job_id = str(item.get("job_id") or "")
    raw = str(item.get("_raw") or "")
    if not job_id or not raw:
        return
    path = Path(str(item.get("path") or "")).resolve()
    try:
        path.relative_to(_DATA_ROOT)
    except ValueError:
        _fail(job_id, "文件路径不在 data 目录内")
        job_queue.ack(raw)
        return

    job_queue.set_job(
        job_id,
        status="running",
        updated_at=int(time.time()),
    )
    logger.info("开始索引 %s（%s）", path.name, job_id)
    t0 = time.perf_counter()
    if not path.is_file():
        _fail(job_id, f"文件不存在：{path.name}")
        job_queue.ack(raw)
        return

    try:
        info = upsert_document(path)
        added = int(info.get("added_chunks") or 0)
        _ = doc_store.record(
            path.name,
            path.name,
            path.suffix.lower(),
            path.stat().st_size,
            added,
        )
        job_queue.set_job(
            job_id,
            status="ready",
            doc_id=info.get("doc_id") or path.name,
            filename=path.name,
            chunks=added,
            total_chunks=int(info.get("chunks") or 0),
            mode=str(info.get("mode") or "incremental"),
            updated_at=int(time.time()),
        )
        logger.info(
            "索引完成 %s（%s）用时=%.1fs 新增块=%s 全库块=%s",
            path.name,
            job_id,
            time.perf_counter() - t0,
            added,
            info.get("chunks"),
        )
    except Exception as exc:  # noqa: BLE001
        # 文件的生命周期由 upsert_document 负责：失败时它会把同名旧书还原，
        # 新书则删掉自己；这里再删会把刚还原的原件又删了。
        logger.exception("索引失败 %s", path.name)
        _fail(job_id, f"{type(exc).__name__}: {exc}")
    finally:
        job_queue.ack(raw)


def main() -> None:
    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    logger.info("FinRAG worker 启动，队列=%s", job_queue.QUEUE_KEY)
    job_queue.recover()
    while not _stop:
        item = job_queue.dequeue(timeout=5)
        if not item:
            time.sleep(0.2)
            continue
        process(item)
    logger.info("FinRAG worker 已退出")


if __name__ == "__main__":
    main()