"""切块消融。临时配置和索引重建串行执行，批次结束后按原环境恢复索引。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import RLock

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from eval.run_retrieval_ablation import rank_summary, ranked_result
from eval.scoring import case_metadata, status, target_error
from project_env import check_project_env, config_errors

# 默认三档：策略对照 + 一档更短长度（overlap 固定 80，一次只动主变量）
DEFAULT_CONFIGS: list[dict[str, str | int]] = [
    {"mode": "fixed", "size": 600, "overlap": 80, "label": "fixed@600/80"},
    {"mode": "recursive", "size": 600, "overlap": 80, "label": "recursive@600/80"},
    {"mode": "fixed", "size": 400, "overlap": 80, "label": "fixed@400/80"},
]


_CONFIG_LOCK = RLock()
_CHUNK_KEYS = ("FINRAG_CHUNK_MODE", "FINRAG_CHUNK_SIZE", "FINRAG_CHUNK_OVERLAP")


@contextmanager
def _isolated_environment():
    with _CONFIG_LOCK:
        previous = {key: os.environ.get(key) for key in _CHUNK_KEYS}
        try:
            yield
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def _apply_chunk_env(mode: str, size: int, overlap: int) -> None:
    os.environ["FINRAG_CHUNK_MODE"] = mode
    os.environ["FINRAG_CHUNK_SIZE"] = str(size)
    os.environ["FINRAG_CHUNK_OVERLAP"] = str(overlap)


def _rebuild_indexes() -> int:
    from bm25_store import ensure_bm25, reset_bm25
    from store import clear_chunks, load_chunks
    from vector_store import ensure_indexed

    clear_chunks()
    reset_bm25()
    chunks = load_chunks()
    ensure_indexed(chunks, rebuild=True)
    ensure_bm25(chunks, rebuild=True)
    return len(chunks)


def run_one_config(
    *,
    mode: str,
    size: int,
    overlap: int,
    label: str,
    items: list[dict],
    k: int,
    dataset_version: str = "unknown",
    types: set[str] | None = None,
) -> dict:
    if k < 1:
        raise ValueError("k 必须为正整数")
    cases = [case_metadata(item, dataset_version, types=types) for item in items]
    n_chunks = None
    with _isolated_environment():
        if any(target_error(case) is None for case in cases):
            _apply_chunk_env(mode, size, overlap)
            n_chunks = _rebuild_indexes()
        rows = []
        for index, case in enumerate(cases, 1):
            result = ranked_result(case, "rrf", k)
            state = status((result["hit"], result["reason"]))
            rows.append({**case, **result, "status": state, "input_index": index})
    return {
        "label": label, "mode": mode, "size": size, "overlap": overlap,
        "n_chunks": n_chunks, "rows": rows, **rank_summary(rows, "hit"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="切块消融，原始文档页 recall@k")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--types", default="numeric,text")
    parser.add_argument("--dataset", type=Path, default=Path(__file__).with_name("baseline_questions.json"))
    args = parser.parse_args()
    check_project_env()
    types = {t.strip() for t in args.types.split(",")}
    payload = args.dataset.read_bytes()
    version = hashlib.sha256(payload).hexdigest()
    items = json.loads(payload)
    summaries = []
    rows = {}
    if args.k < 1:
        parser.error("k 必须为正整数")
    rebuild = any(target_error(case_metadata(item, version, types=types)) is None for item in items)
    with _isolated_environment():
        try:
            for cfg in DEFAULT_CONFIGS:
                result = run_one_config(**cfg, items=items, k=args.k, dataset_version=version, types=types)
                rows[result["label"]] = result.pop("rows")
                summaries.append(result)
                print(f"原始文档页 recall@{args.k}", json.dumps(result))
        finally:
            if rebuild:
                print(f"恢复原配置，块数 {_rebuild_indexes()}")
    directory = Path(__file__).with_name("runs")
    directory.mkdir(exist_ok=True)
    out = {
        "k": args.k, "retrieve_mode": "rrf", "dataset_version": version,
        "summary": summaries, "rows_by_config": rows, "restored_previous_index": rebuild,
    }
    path = directory / f"chunk_ablation_{datetime.now():%Y%m%d_%H%M%S_%f}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"写入 {path}")


if __name__ == "__main__":
    with config_errors(__name__):
        main()
