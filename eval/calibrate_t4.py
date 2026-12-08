"""T4 难度校准：把多次 run 的 summary 合成一张题×配置矩阵。

用法（容器内）：
  python eval/calibrate_t4.py --tags rrf_k5,vector_k5,bm25_k5,rrf_k1

每个 tag 取 eval/runs 下最新一份 `*_<tag>_summary.json`。
判定口径：pass=1，review=0.5，fail=0；p 是 20 题均值。
区分度 D = max(p) - min(p)；只有跨配置有 pass 也有 fail 的题才算“有区分度”。
"""

from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path

RUNS = Path(__file__).with_name("runs")


def _latest(tag: str) -> dict:
    files = sorted(glob.glob(str(RUNS / f"*_{tag}_summary.json")))
    if not files:
        raise SystemExit(f"找不到 tag={tag} 的 summary")
    return json.loads(Path(files[-1]).read_text(encoding="utf-8"))


def _score(v: str) -> float:
    return {"pass": 1.0, "review": 0.5, "fail": 0.0}.get(v, 0.0)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tags", default="rrf_k5,vector_k5,bm25_k5,rrf_k1")
    ap.add_argument("--out", default="t4_matrix")
    args = ap.parse_args()

    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    runs = {t: _latest(t) for t in tags}
    ids = [r["id"] for r in runs[tags[0]]["results"]]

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
    head = "| 题号 | " + " | ".join(tags) + " | 跨配置 |"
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
    lines.append("| 配置 | pass | review | fail | 通过率 p |")
    lines.append("|---|---|---|---|---|")
    for t in tags:
        v = runs[t]["verdicts"]
        p = sum(_score(x["verdict"]) for x in runs[t]["results"]) / len(runs[t]["results"])
        lines.append(f"| {t} | {v['pass']} | {v['review']} | {v['fail']} | {p:.2f} |")

    floor = [r["id"] for r in rows if r["mean"] == 0]
    ceiling = [r["id"] for r in rows if r["mean"] == 1]
    disc = [r["id"] for r in rows if 0 < r["mean"] < 1]
    lines += [
        "",
        f"- 有区分度（0<p<1）：{len(disc)} 题 {disc or '无'}",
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