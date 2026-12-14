"""在内存整页上进行词法位置对照。每个 doc_id 对应一个版本，不读取索引。"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from importlib.metadata import version
from math import fsum, log, sqrt

from bm25_store import BM25Okapi, tokenize
from eval.scoring import case_metadata, evidence_hit, location_pair, target_error
from rrf import rrf_fuse

K = 5
RRF_K = 60
MODES = ("bm25", "bigram", "rrf")
BM25_PARAMS = {"k1": 1.5, "b": 0.75, "epsilon": 0.25}


class _InputError(ValueError):
    """可公开的输入问题代码。"""


def _digest(value) -> str:
    raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _scope(doc_ids) -> list[str]:
    if not isinstance(doc_ids, (list, tuple)) or not doc_ids:
        raise _InputError("missing_scope")
    if any(not isinstance(d, str) or not d.strip() for d in doc_ids):
        raise _InputError("invalid_scope")
    return sorted({d.strip() for d in doc_ids})


def _visible(pages, scope: list[str]) -> list[dict]:
    versions, unique = {}, {}
    for source in pages:
        doc, number = location_pair(source if isinstance(source, dict) else {})
        if doc not in scope:
            continue
        text = source.get("text")
        if not number or not isinstance(text, str) or not text.strip():
            raise _InputError("invalid_page")
        revision = source.get("doc_version")
        if revision is None:
            revision = "unknown"
        if not isinstance(revision, str) or not revision.strip():
            raise _InputError("invalid_version")
        if versions.setdefault(doc, revision) != revision:
            raise _InputError("mixed_versions")
        if unique.setdefault((doc, number), text) != text:
            raise _InputError("conflicting_page")
    if set(versions) != set(scope):
        raise _InputError("missing_scope_document")
    return [
        {"doc_id": d, "doc_version": versions[d], "page": p, "id": _digest((d, versions[d], p)),
         "content_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "text": _normalize(text)}
        for (d, p), text in sorted(unique.items())
    ]


def _bigrams(text: str) -> Counter:
    return Counter(run[i:i + 2] for run in re.findall(r"[^\W_]+", text) for i in range(len(run) - 1))


def _cosines(texts: list[str], query: str) -> list[float]:
    counts = [_bigrams(text) for text in texts]
    df = Counter(term for row in counts for term in row)
    idf = {term: 1 + log((1 + len(texts)) / (1 + n)) for term, n in df.items()}

    def unit_vector(terms):
        weights = {t: count * idf[t] for t, count in terms.items() if t in idf}
        norm = sqrt(fsum(w * w for w in weights.values()))
        return {t: w / norm for t, w in weights.items()}

    q = unit_vector(_bigrams(query))
    return [fsum(q.get(t, 0) * w for t, w in unit_vector(row).items()) for row in counts]


def _top(pages, scores) -> list[dict]:
    ranked = sorted(((p, float(s)) for p, s in zip(pages, scores, strict=True) if s > 0),
                    key=lambda pair: -pair[1])
    return [
        {**{key: value for key, value in page.items() if key != "text"}, "rank": rank, "score": score}
        for rank, (page, score) in enumerate(ranked[:K], 1)
    ]


def rank_pages(pages: list[dict], query: str, doc_ids: list[str]) -> dict:
    """按显式书目评分。完全相同的重复页折叠，冲突整页或同书多版本报错。"""
    if not isinstance(query, str) or not query.strip():
        raise _InputError("missing_question")
    scope = _scope(doc_ids)
    visible = _visible(pages, scope)
    texts = [page["text"] for page in visible]
    query = _normalize(query)
    corpus = [tokenize(text) for text in texts]
    scores = BM25Okapi(corpus, **BM25_PARAMS).get_scores(tokenize(query)) if any(corpus) else [0] * len(corpus)
    bm25 = _top(visible, scores)
    bigram = _top(visible, _cosines(texts, query))
    fused = rrf_fuse([bm25, bigram], k=RRF_K, top_n=K)
    for rank, hit in enumerate(fused, 1):
        hit["rank"], hit["score"] = rank, hit.pop("rrf_score")
    return {
        "candidate_count": len(visible),
        "doc_versions": {page["doc_id"]: page["doc_version"] for page in visible},
        "rankings": dict(bm25=bm25, bigram=bigram, rrf=fused),
    }


PAIRS = (("bigram", "bm25"), ("rrf", "bm25"), ("rrf", "bigram"))


def _request_scope(item: dict) -> list[str]:
    explicit = "query_doc_id" in item or "query_doc_ids" in item
    primary = item.get("query_doc_id" if explicit else "doc_id")
    others = item.get("query_doc_ids", item.get("doc_ids", []))
    if not isinstance(others, (list, tuple)):
        raise _InputError("invalid_scope")
    return _scope(([primary] if primary is not None else []) + list(others))


def _version_issue(item: dict, targets: list[dict], versions: dict, present: set) -> str | None:
    requirements = [(location_pair(t)[0], t.get("doc_version")) for t in item.get("gold_targets") or []]
    top = item.get("doc_version")
    if top not in (None, "unknown"):
        docs = {t["doc_id"] for t in targets} or set(versions)
        owners = {location_pair({"doc_id": item[k]})[0] for k in ("gold_doc_id", "source_doc_id")
                  if item.get(k) is not None} or docs
        if len(owners) != 1 or not owners <= docs:
            return "ambiguous_version_scope"
        requirements.append((next(iter(owners)), top))

    expected = {}
    for doc, value in requirements:
        if value in (None, "unknown"):
            continue
        if not isinstance(value, str) or not value.strip():
            return "invalid_version_requirement"
        if expected.setdefault(doc, value) != value:
            return "conflicting_version_requirements"
    for doc, value in expected.items():
        if versions.get(doc) in (None, "unknown"):
            return "target_version_unverified"
        if versions[doc] != value:
            return "target_version_mismatch"
    if any(t["doc_id"] in expected and location_pair(t) not in present for t in targets):
        return "target_version_unverified"
    return None


def _label(item: dict, case: dict, versions: dict, present: set) -> tuple[str, str]:
    if case["input_reason"]:
        return "missing", case["input_reason"]
    negative = case["type"] == "refuse"
    if negative:
        if item.get("gold_targets") or item.get("source_page") is not None:
            return "missing", "conflicting_targets"
    elif error := target_error(case):
        return "missing", error[1]
    if issue := _version_issue(item, [] if negative else case["gold_targets"], versions, present):
        return "missing", issue
    return ("no_evidence", "explicit_refusal") if negative else ("target", "scorable")


def _measure(case: dict, hits: list[dict] | None, scored: bool) -> dict:
    top = hits[:K] if hits is not None else []
    targets = {location_pair(t) for t in case["gold_targets"]}
    first = next((i for i, hit in enumerate(top, 1) if location_pair(hit) in targets), None) if scored else None
    return {
        "hits": top if hits is not None else None,
        "returned": len(top) if hits is not None else None,
        "out_of_scope": sum(h["doc_id"] not in case["doc_ids"] for h in top),
        "first_rank": first,
        "hit_at_1": first == 1 if scored else None,
        "rr_at_5": (1 / first if first else 0) if scored else None,
        "hit_at_5": first is not None if scored else None,
        "all_at_5": evidence_hit(case, top)[0] if scored else None,
    }


def _evaluate_one(pages: list[dict], question, index: int, present: set) -> dict:
    item = question if isinstance(question, dict) else {}
    docs, rankings, versions, count = [], {}, {}, None
    try:
        docs = _request_scope(item)
        result = rank_pages(pages, item.get("question"), docs)
    except _InputError as exc:
        state, reason = "missing", str(exc)
    else:
        rankings, versions, count = result["rankings"], result["doc_versions"], result["candidate_count"]
        state, reason = "target", ""
    case = case_metadata({"type": "text", **item, "doc_ids": docs}, "unknown")
    case["doc_ids"] = docs
    if state == "target":
        state, reason = _label(item, case, versions, present)
    scored = state == "target"
    modes = {name: _measure(case, rankings.get(name), scored) for name in MODES}
    comparisons = {}
    if scored:
        for a, b in PAIRS:
            x, y = modes[a]["rr_at_5"], modes[b]["rr_at_5"]
            comparisons[f"{a}_vs_{b}"] = "win" if x > y else "loss" if x < y else "tie"
    return {
        "input_index": index, "case_sha256": _digest(question),
        "scope": ("single" if len(docs) == 1 else "multi") if docs else "unknown",
        "doc_ids": docs, "doc_versions": versions, "candidate_count": count,
        "gold_targets": case["gold_targets"] if case["type"] != "refuse" else [],
        "status": state, "reason": reason, "modes": modes, "comparisons": comparisons,
    }


def _summary(rows: list[dict]) -> dict:
    targets = [r for r in rows if r["status"] == "target"]
    negatives = [r for r in rows if r["status"] == "no_evidence"]
    missing = Counter(r["reason"] for r in rows if r["status"] == "missing")
    n = len(targets)
    modes = {}
    for mode in MODES:
        measured = [r["modes"][mode] for r in targets]
        modes[mode] = {
            "scored": n,
            "hit_at_1": sum(v["hit_at_1"] for v in measured) / n if n else None,
            "mrr_at_5": fsum(v["rr_at_5"] for v in measured) / n if n else None,
            "hit_at_5": sum(v["hit_at_5"] for v in measured) / n if n else None,
            "all_at_5": sum(v["all_at_5"] for v in measured) / n if n else None,
            "no_evidence_returns": sum(r["modes"][mode]["returned"] for r in negatives),
            "out_of_scope": sum(r["modes"][mode]["out_of_scope"] for r in rows),
        }
    comparisons = {}
    for a, b in PAIRS:
        key = f"{a}_vs_{b}"
        results = Counter(row["comparisons"][key] for row in targets)
        comparisons[key] = {label: results[label] for label in ("win", "tie", "loss")}
    return {
        "input_total": len(rows), "target_count": n, "no_evidence_count": len(negatives),
        "missing_count": missing.total(), "missing_reasons": dict(missing),
        "gold_out_of_scope": missing["gold_out_of_scope"],
        "candidates_le_5": sum(r["candidate_count"] <= K for r in targets),
        "modes": modes, "comparisons": comparisons,
    }


def evaluate(pages: list[dict], questions: list[dict]) -> dict:
    """用 question 和 doc_ids 排名，再用 gold_targets 计分。显式 type=refuse 单列返回数。"""
    config = {
        "protocol": "offline-pages-v1", "family": "lexical", "k": K, "rrf_k": RRF_K,
        "unicode": unicodedata.unidata_version, "normalization": "NFKC then casefold",
        "bm25": {"library": version("rank-bm25"), "tokenizer": "bm25_store.tokenize",
                 "variant": "BM25Okapi", **BM25_PARAMS},
        "bigram": "adjacent Unicode alphanumerics per run, count * (1 + ln((N+1)/(df+1))), scoped vocabulary, cosine",
        "ties": "doc_id then numeric page; RRF first occurrence in BM25 then bigram top 5",
        "cutoff": "positive only", "pairwise": "rr_at_5", "timing": "unmeasured",
    }
    fields = ("doc_id", "doc_version", "page", "text")
    corpus = [
        {key: p[key] for key in fields if key in p} if isinstance(p, dict) else {}
        for p in pages
    ]
    present = {location_pair(p) for p in corpus}
    rows = [_evaluate_one(corpus, item, i, present) for i, item in enumerate(questions, 1)]
    summary = {"overall": _summary(rows)}
    for group in ("single", "multi", "unknown"):
        summary[group] = _summary([row for row in rows if row["scope"] == group])
    return {
        "config": config, "config_sha256": _digest(config), "corpus_sha256": _digest(corpus),
        "dataset_sha256": _digest(questions), "rows": rows, "summary": summary,
        "unassigned_pages": sum(not location_pair(p)[0] for p in corpus),
        "models": {name: {"status": "unmeasured", "reason": "no_verified_local_weights"}
                   for name in ("vector", "rerank")},
    }
