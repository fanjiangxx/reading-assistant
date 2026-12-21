"""Compare the existing rankers on the same isolated synthetic rows. No user index."""
import argparse
import json
from functools import lru_cache
from unittest.mock import patch

from bm25_store import rank_local
from dated_retrieval import focus, select
from eval.evidence_cases import trials
from tutor_evidence import search_sources

K = 3


def scope(rows):
    return list(dict.fromkeys(row["doc_id"] for row in rows))


def lexical(rows, *, align_dates=True):
    def search(query, k, doc_ids):
        target = focus(query) if align_dates else None
        hits = rank_local([r for r in rows if r["doc_id"] in doc_ids], query, max(k, 12) if target else k)
        return select(hits, k, target)

    return search


def coverage(case, ids):
    if not case.required:
        return None
    return len(set(ids) & set(case.required)) / len(case.required)


def search_once(case, backend, query=None, *, k=K):
    return search_sources(query or case.question, k, scope(case.rows), backend, case.rows)[0]


def dense_search():
    import os

    from sentence_transformers import SentenceTransformer

    from vector_store import _DEFAULT_MODEL, _query_prefix

    name = os.getenv("FINRAG_EMBEDDING_MODEL") or _DEFAULT_MODEL
    model = SentenceTransformer(name, local_files_only=True)
    prefix = _query_prefix(name)

    @lru_cache(maxsize=128)
    def encode(text):
        return model.encode(text, normalize_embeddings=True, show_progress_bar=False)

    def dense(rows, query, k, doc_ids):
        vector = encode(prefix + query)
        candidates = [dict(r, score=float(encode(r["text"]) @ vector)) for r in rows if r["doc_id"] in doc_ids]
        return sorted(candidates, key=lambda r: r["score"], reverse=True)[:k]

    return dense


def compare(case, dense, *, k=K, align_dates=True):
    import retrieve

    def vector(query, k, doc_ids):
        return dense(case.rows, query, k, doc_ids)

    # Only substitute the persistence layer. Keep scoped top-k, fusion and re-ranking.
    with patch.multiple(retrieve, load_chunks=lambda: case.rows, ensure_indexed=lambda rows: None,
                        ensure_bm25=lambda rows: None, search=vector, search_bm25=lexical(case.rows, align_dates=False)):
        for mode in ("bm25", "vector", "rrf", "rrf_rerank"):
            def backend(query, k, doc_ids, method=mode):
                return retrieve.retrieve(query, k=k, doc_ids=doc_ids, mode=method, rerank=method == "rrf_rerank",
                                         align_dates=align_dates)

            hits = search_once(case, backend, k=k)
            ids = [h["id"] for h in hits]
            yield dict(case=case.name, mode=mode, k=k, found=ids, required=case.required,
                       align_dates=align_dates, coverage=coverage(case, ids))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--k", type=int, choices=range(1, 11), default=K)
    parser.add_argument("--baseline", action="store_true", help="disable date and event alignment")
    parser.add_argument("--reader", action="store_true", help="use the paired reader questions without history")
    args = parser.parse_args()
    if args.reader:
        from eval.run_reader_trials import cases
    else:
        cases = trials
    dense = dense_search()
    for case in cases():
        for row in compare(case, dense, k=args.k, align_dates=not args.baseline):
            print(json.dumps(row, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
