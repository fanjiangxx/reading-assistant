"""每个评测批次独占一个新解释器。只读独立语料，所有派生文件进入新目录。"""

from __future__ import annotations

import multiprocessing
import os
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_RUNS = _ROOT / "eval" / "runs"
_active = False


def separate_path(path: Path) -> Path:
    location = path.resolve()
    for reserved in (_ROOT / "data", _ROOT / "chroma_db"):
        if any(location.is_relative_to(p) or p.is_relative_to(location) for p in (reserved, reserved.resolve())):
            raise ValueError("评测目录必须与书库、缓存和向量库分开。")
    if location != path.absolute():
        raise ValueError("评测目录不能通过链接或上级路径访问。")
    return location


def results_dir() -> Path:
    runs = separate_path(_RUNS)
    runs.mkdir(exist_ok=True)
    return runs


def _raise(error: OSError) -> None:
    raise error


def _check_source(corpus: Path) -> Path:
    source = separate_path(corpus)
    if not source.is_dir() or _RUNS.is_relative_to(source) or source.is_relative_to(_RUNS):
        raise ValueError("请提供独立的评测语料目录。")
    for parent, dirs, files in source.walk(on_error=_raise):
        for name in dirs + files:
            path = parent / name
            if path.is_symlink() or path.is_junction():
                raise ValueError("评测语料不允许链接。")
    return source


def run_isolated(corpus: Path, task, *args):
    source = _check_source(corpus)
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        return pool.submit(_run, source, task, args).result()


def _run(source: Path, task, args):
    global _active
    if multiprocessing.parent_process() is None or _active:
        raise RuntimeError("评测需要独立进程。")
    import bm25_store
    import ingest_pdf
    import ocr
    import pdf_preview
    import store
    import table_calc
    import vector_store
    import vlm_caption

    if store._chunks is not None or vector_store._store is not None or bm25_store._chunks is not None:
        raise RuntimeError("拒绝复用已有索引。")
    source = _check_source(source)
    work = Path(tempfile.mkdtemp(prefix="index-", dir=results_dir()))
    previews = work / "previews"
    ingest_pdf._DATA_DIR = store._DATA_DIR = source
    store._CACHE_FILE = previews / "chunks_cache.json"
    table_calc._DATA_DIRS = (source, source / "uploads")
    pdf_preview._PREVIEW_DIR = previews
    ocr._CACHE_DIR = previews / "ocr"
    vlm_caption._CACHE_DIR = previews / "captions"
    vector_store._PERSIST_DIR = work / "chroma_db"
    os.environ["FINRAG_REBUILD_INDEX"] = "0"
    _active = True
    return task(*args)


def require_isolation() -> None:
    if not _active:
        raise ValueError("请用 --corpus 指定独立评测语料，不能使用共享书库。")
