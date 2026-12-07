"""检索消融：同一题集上对比 vector / bm25 / rrf / rrf_rerank 的「金标页是否进 top-k」。

不调大模型，只比召回，用来快速证明融合/精排有没有用。

从 finrag_min_hand 目录运行：
  python eval/run_retrieval_ablation.py
  python eval/run_retrieval_ablation.py --k 5
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from dotenv import load_dotenv

from retrieve import retrieve

load_dotenv(_ROOT / ".env", override=True)

MODES = ("vector", "bm25", "rrf", "rrf_rerank")


def gold_page_hit(hits: list[dict], source_page: int | None) -> bool:
    if source_page is None:
        return False
    return any(int(h.get("page") or -1) == int(source_page) for h in hits)


def main() -> None:
    parser = argparse.ArgumentParser(description="检索消融：vector vs bm25 vs rrf")
    parser.add_argument("--k", type=int, default=5, help="每路最终保留条数")
    parser.add_argument(
        "--types",
        default="numeric,text",
        help="题型；refuse 通常无稳定 source_page，默认不含",
    )
    args = parser.parse_args()
    want_types = {x.strip() for x in args.types.split(",") if x.strip()}

    path = Path(__file__).with_name("baseline_questions.json")
    items = json.loads(path.read_text(encoding="utf-8"))

    stats = {m: {"hit": 0, "total": 0} for m in MODES}
    rows: list[dict] = []

    for item in items:
        if item.get("type") not in want_types:
            continue
        sp = item.get("source_page")
        if sp is None:
            continue
        q = item["question"]
        row = {"id": item["id"], "source_page": sp}
        for mode in MODES:
            hits = retrieve(q, k=args.k, mode=mode)
            ok = gold_page_hit(hits, sp)
            stats[mode]["total"] += 1
            if ok:
                stats[mode]["hit"] += 1
            row[mode] = ok
            row[f"{mode}_pages"] = [h.get("page") for h in hits]
        rows.append(row)

    print("=" * 60)
    print(f"检索消融 recall@{args.k}（金标 source_page 是否出现在命中里）")
    print("=" * 60)
    summary = {}
    for mode in MODES:
        t = stats[mode]["total"]
        h = stats[mode]["hit"]
        pct = (100.0 * h / t) if t else 0.0
        summary[mode] = {"hit": h, "total": t, "recall_pct": round(pct, 1)}
        print(f"  {mode:12s}  {h}/{t}  = {pct:.1f}%")

    # 相对更优单路
    best_single = max(summary["vector"]["recall_pct"], summary["bm25"]["recall_pct"])
    rrf_pct = summary["rrf"]["recall_pct"]
    rr_pct = summary["rrf_rerank"]["recall_pct"]
    print("-" * 60)
    if rrf_pct >= best_single:
        print(f"RRF ({rrf_pct}%) ≥ 更优单路 ({best_single}%) → 融合未拖后腿，可写进简历。")
    else:
        print(
            f"RRF ({rrf_pct}%) < 更优单路 ({best_single}%) → 如实记录；"
            "检查切块/k/题型后再调，负结果也可讲。"
        )
    if rr_pct > rrf_pct:
        print(
            f"RRF+Rerank ({rr_pct}%) > RRF ({rrf_pct}%) → 精排有增益，可考虑 FINRAG_RERANK=1。"
        )
    elif rr_pct == rrf_pct:
        print(
            f"RRF+Rerank ({rr_pct}%) = RRF ({rrf_pct}%) → 本集无增益；默认保持精排关闭。"
        )
    else:
        print(
            f"RRF+Rerank ({rr_pct}%) < RRF ({rrf_pct}%) → 诚实记负结果；默认保持精排关闭。"
        )

    runs_dir = Path(__file__).with_name("runs")
    runs_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = {
        "k": args.k,
        "summary": summary,
        "rows": rows,
    }
    out_path = runs_dir / f"retrieval_ablation_{stamp}.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"写入 {out_path}")


if __name__ == "__main__":
    main()
