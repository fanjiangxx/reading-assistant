"""Offline paired metrics for one complete reader trial. No model calls."""
import argparse
import json
from math import isfinite
from pathlib import Path
from statistics import median

from answer_evidence import _claims, source_window
from eval.run_reader_trials import MODES, PARENTS, cases
from eval.scoring import resolve_citations


def _number(value):
    return type(value) in (float, int) and isfinite(value) and value >= 0


def _total(rows, key):
    values = [r.get(key) for r in rows]
    return sum(values) if all(type(v) is int and v >= 0 for v in values) else None


def _group(rows, modes, names):
    indexed = {}
    for row in rows:
        key = row["case"], row["mode"]
        if key in indexed or key[0] not in names or key[1] not in modes:
            raise ValueError(f"unexpected or duplicate row: {key}")
        indexed[key] = row
    if len(indexed) != len(modes) * len(names):
        raise ValueError("incomplete run")
    return indexed


def _ids(values, case):
    if (not isinstance(values, list) or not all(isinstance(v, str) for v in values)
            or not set(values) <= {r["id"] for r in case.rows}):
        raise ValueError(f"unknown or invalid source for {case.name}")
    return set(values)


def _check(row, case):
    if row.get("parent") != PARENTS.get(case.name):
        raise ValueError("incorrect conversation parent")
    if row.get("error"):
        return set()
    text = row.get("answer", "")
    if not text.strip() or not all(_number(row.get(key)) for key in ("first_ms", "elapsed_ms")):
        raise ValueError("missing answer or timing")
    if row["first_ms"] > row["elapsed_ms"]:
        raise ValueError("invalid timing")
    shown = _ids(row["shown"], case)
    hits = [h for h in case.rows if h["id"] in shown]
    refs = resolve_citations(text, hits)
    cited = {hits[r["hit_rank"] - 1]["id"] for r in refs if not r["error"]}
    if cited != _ids(row["cited"], case) or row["citation_errors"] != [r["error"] for r in refs if r["error"]]:
        raise ValueError("citation trace mismatch")
    # Markdown literals may match the raw label pattern without creating an evidence link.
    windows = [source_window(h, origin="eval", retrieved=True, provided=True) for h in hits]
    _claims(text, windows)
    return {s["id"] for s in windows if s["cited"]}


def _covered(case, ids):
    return set(case.required) <= _ids(ids, case)


def summarize(rows):
    suite = list(cases())
    indexed = _group(rows, MODES, {c.name for c in suite})
    models = {r["model"] for r in rows}
    if len(models) != 1 or not all(models):
        raise ValueError("use one model per run")
    linked = {}
    for case in suite:
        for mode in MODES:
            row = indexed[case.name, mode]
            parent = PARENTS.get(case.name)
            if parent and indexed[parent, mode].get("error") and not row.get("error"):
                raise ValueError("answer without successful parent")
            linked[case.name, mode] = _check(row, case)
    paired = [c.name for c in suite if all(not indexed[c.name, m].get("error") for m in MODES)]
    required = [c for c in suite if c.required]
    report = {"model": models.pop(), "questions": len(suite), "paired": len(paired),
              "with_required_sources": len(required)}
    for mode in MODES:
        data = [indexed[c.name, mode] for c in suite]
        ok = [row for row in data if not row.get("error")]
        matched = [indexed[name, mode] for name in paired]
        stats = {"answered": len(ok), "calls": _total(data, "calls"), "tokens": _total(data, "tokens"),
                 "citation_errors": sum(len(r["citation_errors"]) for r in ok)}
        for key in ("first_ms", "elapsed_ms"):
            stats["median_" + key] = round(median(r[key] for r in matched), 1) if matched else None
        if all(isinstance(r.get("searches"), list) for r in data):
            stats["searches"] = sum(len(r["searches"]) for r in data)
        else:
            stats["searches"] = None
        stats["cited_complete"] = sum(set(c.required) <= linked[c.name, mode] for c in required)
        stats["citation_disagreements"] = [
            r["case"] for r in ok if set(r["cited"]) != linked[r["case"], mode]
        ]
        for key, metric in (("shown", "shown_complete"), ("cited", "raw_cited_complete")):
            stats[metric] = sum(
                not indexed[c.name, mode].get("error") and _covered(c, indexed[c.name, mode][key])
                for c in required
            )
        report[mode] = stats
    return report


def ranking(rows):
    suite = list(cases())
    modes = ("bm25", "vector", "rrf", "rrf_rerank")
    indexed = _group(rows, modes, {c.name for c in suite})
    required = [c for c in suite if c.required]
    report = {"with_required_sources": len(required)}
    for mode in modes:
        complete = 0
        for case in suite:
            row = indexed[case.name, mode]
            if (row["k"] != 3 or row["align_dates"] is not True or len(row["found"]) > 3
                    or tuple(row["required"]) != case.required):
                raise ValueError("inconsistent retrieval setup")
            found = _ids(row["found"], case)
            if len(found) != len(row["found"]):
                raise ValueError("duplicate retrieval result")
            if set(case.required) <= found and case.required:
                complete += 1
        report[mode] = complete
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("answers", type=Path)
    parser.add_argument("--ranking", type=Path)
    args = parser.parse_args()

    def load(path):
        return [json.loads(line) for line in path.read_text("utf-8-sig").splitlines() if line.strip()]

    result = summarize(load(args.answers))
    if args.ranking:
        result["ranking"] = ranking(load(args.ranking))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
