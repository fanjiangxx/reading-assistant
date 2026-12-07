"""切块消融（5b）：对比 fixed vs recursive、多档长度下的 RRF 金标页 recall@k。

对各配置：设 env → 清切块/BM25 缓存 → 重建 Chroma → 只跑 RRF 召回（不调 LLM）。
跑完恢复默认 fixed/600/80 并重建，避免演示库停在消融末档。

从 finrag_min_hand 目录运行：
  python eval/run_chunk_ablation.py
  python eval/run_chunk_ablation.py --k 5
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from dotenv import load_dotenv

load_dotenv(_ROOT / ".env", override=True)

# 默认三档：策略对照 + 一档更短长度（overlap 固定 80，一次只动主变量）
DEFAULT_CONFIGS: list[dict[str, str | int]] = [
    {"mode": "fixed", "size": 600, "overlap": 80, "label": "fixed@600/80"},
    {"mode": "recursive", "size": 600, "overlap": 80, "label": "recursive@600/80"},
    {"mode": "fixed", "size": 400, "overlap": 80, "label": "fixed@400/80"},
]


def gold_page_hit(
    hits: list[dict],
    source_page: int | None,
    doc_id: str | None = None,
) -> bool:
    if source_page is None:
        return False
    want_doc = (doc_id or "").strip() or None
    for h in hits:
        if int(h.get("page") or -1) != int(source_page):
            continue
        if want_doc and (h.get("doc_id") or "") != want_doc:
            continue
        return True
    return False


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
) -> dict:
    from retrieve import retrieve

    _apply_chunk_env(mode, size, overlap)
    n_chunks = _rebuild_indexes()

    hit = 0
    total = 0
    rows: list[dict] = []
    for item in items:
        sp = item.get("source_page")
        if sp is None:
            continue
        total += 1
        doc_id = (item.get("doc_id") or "").strip() or None
        hits = retrieve(item["question"], k=k, mode="rrf", doc_id=doc_id)
        ok = gold_page_hit(hits, sp, doc_id)
        if ok:
            hit += 1
        rows.append(
            {
                "id": item["id"],
                "source_page": sp,
                "doc_id": doc_id,
                "hit": ok,
                "pages": [h.get("page") for h in hits],
            }
        )

    pct = (100.0 * hit / total) if total else 0.0
    return {
        "label": label,
        "mode": mode,
        "size": size,
        "overlap": overlap,
        "n_chunks": n_chunks,
        "hit": hit,
        "total": total,
        "recall_pct": round(pct, 1),
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="切块消融：fixed/recursive × 长度档")
    parser.add_argument("--k", type=int, default=5, help="RRF top-k")
    parser.add_argument(
        "--types",
        default="numeric,text",
        help="题型；refuse 通常无 source_page，默认不含",
    )
    args = parser.parse_args()
    want_types = {x.strip() for x in args.types.split(",") if x.strip()}

    path = Path(__file__).with_name("baseline_questions.json")
    items = [
        it
        for it in json.loads(path.read_text(encoding="utf-8"))
        if it.get("type") in want_types and it.get("source_page") is not None
    ]

    print("=" * 60)
    print(f"切块消融 RRF recall@{args.k}（金标 source_page + doc_id）")
    print("=" * 60)

    summaries: list[dict] = []
    detail_rows: dict[str, list] = {}
    for cfg in DEFAULT_CONFIGS:
        mode = str(cfg["mode"])
        size = int(cfg["size"])
        overlap = int(cfg["overlap"])
        label = str(cfg["label"])
        print(f"\n→ {label} …")
        result = run_one_config(
            mode=mode,
            size=size,
            overlap=overlap,
            label=label,
            items=items,
            k=args.k,
        )
        summaries.append(
            {
                "label": result["label"],
                "mode": result["mode"],
                "size": result["size"],
                "overlap": result["overlap"],
                "n_chunks": result["n_chunks"],
                "hit": result["hit"],
                "total": result["total"],
                "recall_pct": result["recall_pct"],
            }
        )
        detail_rows[label] = result["rows"]
        print(
            f"  chunks={result['n_chunks']}  "
            f"{result['hit']}/{result['total']}  = {result['recall_pct']:.1f}%"
        )

    # 恢复默认，避免演示库停在末档
    print("\n→ restore default fixed@600/80 …")
    _apply_chunk_env("fixed", 600, 80)
    n_restored = _rebuild_indexes()
    print(f"  restored chunks={n_restored}")

    best = max(summaries, key=lambda s: (s["recall_pct"], -abs(s["size"] - 600)))
    baseline = next((s for s in summaries if s["label"] == "fixed@600/80"), summaries[0])
    print("-" * 60)
    if best["label"] == baseline["label"]:
        print(
            f"选定默认：{baseline['label']}（recall {baseline['recall_pct']}%）；"
            "其它档未明显更优 → 保持 FINRAG_CHUNK_* 默认。"
        )
    elif best["recall_pct"] > baseline["recall_pct"]:
        print(
            f"{best['label']} ({best['recall_pct']}%) > 基线 {baseline['label']} "
            f"({baseline['recall_pct']}%) → 记录增益；是否改默认另议（本刀默认仍不自动改）。"
        )
    else:
        print(
            f"基线 {baseline['label']} ({baseline['recall_pct']}%) 不差于最优对比档；"
            "保持默认 fixed/600/80。"
        )

    runs_dir = Path(__file__).with_name("runs")
    runs_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = {
        "k": args.k,
        "retrieve_mode": "rrf",
        "default_kept": "fixed@600/80",
        "summary": summaries,
        "rows_by_config": detail_rows,
        "chosen": {
            "label": baseline["label"],
            "reason": (
                "消融未证明其它档稳定更优，或更优但本刀不自动改默认；"
                "生产路径保持 fixed/600/80。"
                if best["recall_pct"] <= baseline["recall_pct"]
                else (
                    f"对照最优为 {best['label']}={best['recall_pct']}%，"
                    "但默认仍保持 fixed/600/80（需人工决定是否切换）。"
                )
            ),
        },
    }
    out_path = runs_dir / f"chunk_ablation_{stamp}.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"写入 {out_path}")


if __name__ == "__main__":
    main()
