"""T4 难度校准：把多次 run 的 summary 合成一张题×配置矩阵。

用法（容器内）：
  python eval/calibrate_t4.py --tags rrf_k5,vector_k5,bm25_k5,rrf_k1

每个 tag 取 eval/runs 下最新一份 `*_<tag>_summary.json`。
要求同一显式批次、题集与评分版本。加权分为 pass=1，review=0.5，fail=0。
只有跨配置有 pass 也有 fail 的题才算“有区分度”。
"""

from __future__ import annotations

import argparse
import glob
import json
from collections import Counter
from pathlib import Path

RUNS = Path(__file__).with_name("runs")


def _latest(tag: str) -> dict:
    files = sorted(glob.glob(str(RUNS / f"*_{tag}_summary.json")))
    if not files:
        raise SystemExit(f"找不到 tag={tag} 的 summary")
    return json.loads(Path(files[-1]).read_text(encoding="utf-8"))


def _score(v: str) -> float:
    return {"pass": 1.0, "review": 0.5, "fail": 0.0}.get(v, 0.0)


def _align(runs):
    version = expected = None
    aligned = {}
    for tag, run in runs.items():
        current = tuple(run.get(key) for key in ("batch", "dataset_version", "grading_version"))
        if not all(isinstance(value, str) and value.strip() for value in current):
            raise SystemExit("缺少批次、题集或评分版本，未作对照。")
        if version and current != version:
            raise SystemExit("批次、题集或评分版本不一致。")
        version = current
        rows = run.get("results") or []
        selected = run.get("case_ids") or []
        count = run.get("total")
        if run.get("tag") != tag or not rows or len(rows) != count or len(selected) != count:
            raise SystemExit("标签或选题数量不符。")
        indexed = {row.get("id"): row for row in rows}
        if not all(isinstance(key, str) and key.strip() for key in indexed):
            raise SystemExit("题号无效。")
        if len(indexed) != count or set(selected) != indexed.keys() or (expected and expected != indexed.keys()):
            raise SystemExit("题号重叠或不一致。")
        expected = indexed.keys()
        totals = Counter(row.get("verdict") for row in rows)
        if totals.keys() - {"pass", "review", "fail"} or any(
            totals[v] != run["verdicts"].get(v) for v in ("pass", "review", "fail")
        ):
            raise SystemExit("逐题结论与汇总不符。")
        aligned[tag] = indexed
    return aligned


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tags", default="rrf_k5,vector_k5,bm25_k5,rrf_k1")
    ap.add_argument("--out", default="t4_matrix")
    args = ap.parse_args()

    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    if not tags or len(tags) != len(set(tags)):
        raise SystemExit("缺少配置或配置重复。")
    runs = {t: _latest(t) for t in tags}
    aligned = _align(runs)
    ids = aligned[tags[0]]

    rows = []
    for qid in ids:
        cells = {}
        for t in tags:
            item = next(x for x in runs[t]["results"] if x["id"] == qid)
            cells[t] = item
        vals = [_score(cells[t]["verdict"]) for t in tags]
        distinct = len({cells[t]["verdict"] for t in tags})
        rows.append({"id": qid, "cells": cells, "mean": sum(vals) / len(vals), "distinct": distinct})

    lines = []
    head = "| 题号 | " + " | ".join(tags) + " | 跨配置加权分 |"
    sep = "|---|" + "---|" * (len(tags) + 1)
    lines += [head, sep]
    for r in rows:
        marks = []
        for t in tags:
            c = r["cells"][t]
            mark = {"pass": "✅", "review": "🟡", "fail": "❌"}[c["verdict"]]
            if not c["gate_ok"]:
                mark += "G"
            marks.append(mark)
        lines.append(f"| {r['id']} | " + " | ".join(marks) + f" | {r['mean']:.2f} |")

    lines.append("")
    lines.append("## 汇总")
    lines.append("")
    lines.append("| 配置 | pass | review | fail | 通过率 | 加权分 |")
    lines.append("|---|---|---|---|---|---|")
    for t in tags:
        v = runs[t]["verdicts"]
        p = sum(_score(x["verdict"]) for x in runs[t]["results"]) / len(runs[t]["results"])
        lines.append(f"| {t} | {v['pass']} | {v['review']} | {v['fail']} | {v['pass']/len(ids):.2f} | {p:.2f} |")

    floor = [r["id"] for r in rows if r["mean"] == 0]
    ceiling = [r["id"] for r in rows if r["mean"] == 1]
    disc = [r["id"] for r in rows if {"pass", "fail"} <= {c["verdict"] for c in r["cells"].values()}]
    lines += [
        "",
        f"- 有区分度（既通过又失败）：{len(disc)} 题 {disc or '无'}",
        f"- ceiling（全 pass）：{len(ceiling)} 题 {ceiling or '无'}",
        f"- floor（全 fail）：{len(floor)} 题 {floor or '无'}",
    ]
    text = "\n".join(lines)
    print(text)
    out = RUNS / f"{args.out}.md"
    out.write_text(text + "\n", encoding="utf-8")
    print(f"\n写出：{out}")


if __name__ == "__main__":
    main()