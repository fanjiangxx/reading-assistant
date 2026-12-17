"""中文 embedding 离线 A/B：只看 retrieval，不跑 Tutor/judge。

用法（容器内）：
  python eval/embed_ab.py --questions tutor_hard_questions.json --topk 5

对比：
  - 当前默认 MiniLM（无 query 前缀）
  - bge-small-zh-v1.5（无前缀）
  - bge-small-zh-v1.5（BGE 推荐的检索 query 前缀）

指标：金标页 hit@k、MRR；拒答题不计（没有 gold page）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from langchain_huggingface import HuggingFaceEmbeddings

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from eval.scoring import location_pair  # noqa: E402
from eval.selection import select_cases  # noqa: E402
from eval.tutor_evidence import gold_locations  # noqa: E402
from store import load_chunks  # noqa: E402

BGE_INSTR = "为这个句子生成表示以用于检索相关文章："

def _cosine_topk(doc_vecs, qvec, k):
    # 向量已归一化，点积即 cosine
    scores = [sum(a * b for a, b in zip(v, qvec, strict=False)) for v in doc_vecs]
    order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:k]
    return [(i, scores[i]) for i in order]


def _questions(filename):
    qpath = Path(__file__).with_name(filename)
    items = json.loads(qpath.read_text(encoding="utf-8"))
    items = [x for x in items if x.get("type") != "refuse"]

    if not select_cases(items) or any(
        not gold_locations(item.get("doc_id"), item.get("gold_pages")) for item in items
    ):
        raise SystemExit(1)
    return items


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--questions", default="tutor_hard_questions.json")
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--limit-docs", type=int, default=0, help="只取前 N 个 chunk，快速冒烟")
    args = ap.parse_args()

    items = _questions(args.questions)
    chunks = load_chunks()
    if args.limit_docs:
        chunks = chunks[: args.limit_docs]
    texts = [(c.get("text") or "")[:2000] for c in chunks]
    meta = [location_pair(c) for c in chunks]

    models = [
        ("minilm", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", ""),
        ("bge", "BAAI/bge-small-zh-v1.5", ""),
        ("bge_instr", "BAAI/bge-small-zh-v1.5", BGE_INSTR),
    ]
    results: dict[str, dict] = {}

    for name, model_name, prefix in models:
        print(f"\n=== {name} ({model_name}) ===", flush=True)
        emb = HuggingFaceEmbeddings(
            model_name=model_name,
            encode_kwargs={"normalize_embeddings": True},
            query_encode_kwargs={"normalize_embeddings": True},
        )
        doc_vecs = []
        for i in range(0, len(texts), 256):
            doc_vecs.extend(emb.embed_documents(texts[i : i + 256]))
            print(f"  docs {min(i + 256, len(texts))}/{len(texts)}", flush=True)

        per = {}
        for item in items:
            q = (prefix + item["question"]).strip()
            qv = emb.embed_query(q)
            top = _cosine_topk(doc_vecs, qv, args.topk)
            gold = gold_locations(item["doc_id"], item["gold_pages"])
            rank = next((pos for pos, (idx, _) in enumerate(top, 1) if meta[idx] in gold), 0)
            per[item["id"]] = {
                "rank": rank,
                "hit": rank > 0,
                "top_pages": [(meta[i][0][:18], meta[i][1]) for i, _ in top],
            }
            flag = "HIT" if rank else "miss"
            print(f"  {item['id']} {flag} rank={rank}", flush=True)
        results[name] = per
        del emb, doc_vecs

    ids = [x["id"] for x in items]
    print("\n| 题号 | " + " | ".join(n for n, _, _ in models) + " | gold |")
    print("|---|" + "---|" * (len(models) + 1))
    for qid in ids:
        cells = []
        for name, _, _ in models:
            r = results[name][qid]["rank"]
            cells.append(f"#{r}" if r else "❌")
        item = next(x for x in items if x["id"] == qid)
        print(f"| {qid} | " + " | ".join(cells) + f" | {item.get('gold_pages')} |")

    print("\n## 汇总")
    for name, _, _ in models:
        hits = sum(1 for qid in ids if results[name][qid]["hit"])
        mrr = sum(
            (1.0 / results[name][qid]["rank"]) if results[name][qid]["rank"] else 0.0
            for qid in ids
        ) / len(ids)
        print(f"- {name}: hit@{args.topk}={hits}/{len(ids)}，MRR={mrr:.3f}")


if __name__ == "__main__":
    main()