"""P1 上传 worker：从 Redis 队列取任务，做增量索引，写回任务状态。

独立进程/容器运行，和 API 共享 MySQL、Redis、data 与 chroma 卷。
单 worker（不做多副本）；崩溃后启动时 recover 未确认任务。
"""

from __future__ import annotations

import logging
import signal
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Event

import doc_store
import job_queue
from job_state import FAILED_MESSAGE, TERMINAL, Attempt, Delivery, Pending
from project_env import startup_environment
from upload_stage import UploadStage

with startup_environment(__name__, override=True):
    from reindex import index_upload, upsert_document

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


def _register(path: Path, added: int) -> None:
    try:
        doc_store.record(path.name, path.name, path.suffix.lower(), path.stat().st_size, added)
    except Exception:
        logger.warning("资料已索引，附加登记未完成")


def _run(item: dict, attempt: Attempt) -> dict:
    path = Path(item["path"])

    published = False

    @contextmanager
    def publication():
        nonlocal published
        job_queue.set_job(attempt, phase="publishing")
        yield
        published = True

    try:
        if attempt.delivery.legacy:
            job_queue.set_job(attempt, phase="publishing")
            info = upsert_document(path)
        else:
            stage = UploadStage.resume(_DATA_ROOT, item)
            info = index_upload(stage.prepare(attempt, publication()))
    except Pending:
        raise
    except Exception:
        if published:
            raise Pending from None
        return {"status": "failed", "error": FAILED_MESSAGE}
    added = int(info.get("added_chunks") or 0)
    return dict(status="ready", chunks=added, total_chunks=int(info.get("chunks") or 0),
                mode=info.get("mode") or "incremental")


def _settle(item: dict, delivery: Delivery, row: dict) -> None:
    if row["status"] in TERMINAL:
        return
    if row["status"] == "running":
        prior = Attempt.from_row(delivery, row)
        outcome = prior.outcome(_DATA_ROOT)
        if outcome is not None:
            job_queue.set_job(prior, **outcome)
            return
    attempt = job_queue.claim(delivery)
    try:
        outcome = _run(item, attempt)
    except Pending:
        job_queue.set_job(attempt, phase="retry")
        raise
    attempt.record(_DATA_ROOT, outcome)
    if outcome["status"] == "failed":
        job_queue.set_job(attempt, phase="settling")
    else:
        _register(Path(item["path"]), outcome["chunks"])
    job_queue.set_job(attempt, **outcome)


def process(item: dict) -> None:
    try:
        delivery = Delivery.identify(item)
        path = Path(item["path"])
        if (not path.is_absolute() or path.resolve() != path
                or not path.is_relative_to(_DATA_ROOT)
                or path.is_relative_to(_DATA_ROOT / "previews")
                or path.is_relative_to(_DATA_ROOT / "notes")
                or path.name != delivery.name):
            raise Pending
        _settle(item, delivery, job_queue.current(delivery))
        if not job_queue.ack(delivery):
            raise Pending
    except Exception:
        logger.warning("上传任务尚未确认，保留待核对")


def _scan_catalog(service, stopping) -> None:
    import doc_catalog

    try:
        for req in doc_catalog.recoverable():
            if stopping():
                break
            try:
                service.execute(req)
            except (Pending, doc_catalog.Conflict):
                continue
    except Pending:
        logger.warning("任务账本暂不可读")


def run_catalog(service, shutdown: Event | None = None) -> None:
    """An explicit lifecycle keeps scanning even when notification transport is disabled."""
    import doc_catalog

    def stopping():
        return shutdown.is_set() if shutdown is not None else _stop

    next_recovery = 0
    while not stopping():
        if job_queue.cache.mode() == "off":
            _scan_catalog(service, stopping)
            if shutdown is None or shutdown.wait(30):
                return
            next_recovery = 0
            continue
        if time.monotonic() >= next_recovery:
            _scan_catalog(service, stopping)
            if stopping() or job_queue.cache.mode() == "off":
                continue
            try:
                job_queue.recover_notices()
            except Pending:
                logger.warning("通知暂不可读，按任务账本核对")
            next_recovery = time.monotonic() + 30
        if stopping() or job_queue.cache.mode() == "off":
            continue
        try:
            raw = job_queue.take_notice()
        except Pending:
            if shutdown is None:
                time.sleep(1)
            else:
                shutdown.wait(1)
            continue
        if raw is not None:
            try:
                job = job_queue.resolve_notice(raw)
                if job.status not in TERMINAL:
                    try:
                        service.execute(job.request)
                    except doc_catalog.Conflict:
                        pass
                job_queue.confirm_notice(raw)
            except Pending:
                logger.warning("版本任务尚未确认，保留待核对")


def main(publications=None, *, resources=None, eligible=None, shutdown=None, started=None) -> None:
    from publication_runtime import configured_endpoint

    endpoint = configured_endpoint("publisher")
    if endpoint is not None:
        import asyncio

        from publication_listener import serve

        if publications is not None or not callable(resources) or not callable(eligible):
            raise ValueError("发布端缺少受信资源或权限策略")
        stop = shutdown or Event()
        if shutdown is None:
            signal.signal(signal.SIGTERM, lambda *_: stop.set())
            signal.signal(signal.SIGINT, lambda *_: stop.set())
        asyncio.run(serve(endpoint, resources, eligible, stop, started))
        return
    if any(arg is not None for arg in (resources, eligible, shutdown, started)):
        raise ValueError("发布通道未配置")
    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    if publications is not None:
        run_catalog(publications)
        return
    next_recovery = 0
    while not _stop and job_queue.cache.mode() != "off":
        if time.monotonic() >= next_recovery:
            if job_queue.recover() is None:
                time.sleep(1)
                continue
            next_recovery = time.monotonic() + 30
        try:
            item = job_queue.dequeue(timeout=5)
        except Pending:
            next_recovery = 0
            time.sleep(1)
            continue
        if item:
            process(item)
    logger.info("上传任务处理已停止")


if __name__ == "__main__":
    main()
