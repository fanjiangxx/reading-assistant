# Retrieval / QA failure notes

Engineering notes from eval runs and demos. Not interview scripts.

Each item: **symptom / root cause / status / how to reproduce**.

Numbers below are from checked-in artifacts only.

---

## 1. Dense-only recall weak on this corpus; BM25 stronger

| | |
|----|------|
| **Symptom** | Same question set, `k=5`: gold page often missing from vector top‑k; BM25 usually includes it. |
| **Root cause** | **Retrieval.** Annual-report questions are keyword/number heavy; sparse match beats dense “nearby topic” pages. |
| **Status** | Default path is **RRF** (vector + BM25). Ablation 2026-11-27 (`eval/runs/retrieval_ablation_20261127_154200.json`): vector **11/32=34.4%**, bm25 **26/32=81.2%**, rrf **23/32=71.9%**. On this corpus BM25 alone is highest; RRF still far above dense-only. |
| **Reproduce** | `python eval/run_retrieval_ablation.py` → `summary.recall_pct`. |

---

## 2. q007 — gold page absent from dense top‑k

| | |
|----|------|
| **Symptom** | “KUKA 300kg+ domestic share”; gold `47.4%` on **p.36**. Dense top‑5 hits 17/18/20/37… (no 36) → numeric FAIL on baseline. |
| **Root cause** | **Retrieval.** p.37 also mentions KUKA but not the gold sentence. |
| **Status** | Attributed in `eval/runs/20261012_090119.jsonl`. After BM25/RRF (2026-11-27 ablation): vector still misses; **bm25 / rrf retrieve p.36**. Full QA set **18/34** not re-run for this change—keep recall stats and end-to-end score separate. |
| **Reproduce** | `q007` in `baseline_questions.json`; compare `vector_pages` / `bm25_pages` / `rrf_pages` in the ablation JSON. |

---

## 3. q017 — shareholder figure page miss + table chunk cut

| | |
|----|------|
| **Symptom** | “Fang Hongbo shares held”; gold on **p.67**. Dense hits 85/116/126…; model cannot find the figure. Hit text sometimes shows a **truncated** shareholder table. |
| **Root cause** | **Retrieval** primary; **chunking/tables** secondary (header and numbers split across chunks). |
| **Status** | Known limit; no general table-chunk rewrite yet. Ablation 2026-11-27: bm25 hits p.67; **rrf can still miss** (fusion ≠ always best). `table_calc` covers a narrow cost-YoY path only. |
| **Reproduce** | `q017`; ablation row `vector=false, bm25=true, rrf=false`. |

---

## 4. q062 — same-domain cross-company; distance gate insufficient

| | |
|----|------|
| **Symptom** | “Haier 2025 net profit” with only Midea docs in the store. Model usually refuses, but retrieval may still return `hit=True` (Midea chunks pass `FINRAG_MAX_DISTANCE`). |
| **Root cause** | **Retrieval threshold:** similar financial wording. Refusal relies more on **generation constraints** than on empty hits. |
| **Status** | Known limit. `q061` false FAIL from narrow refuse lexicon → widened `refuse_match` (2026-10-15), refuse 2/2. No hard company-name metadata filter yet. |
| **Reproduce** | Web or `python eval/run_baseline.py --ids q062` (API key required). |

---

## 5. Segment-level metric missing → refuse (multi-turn OK)

| | |
|----|------|
| **Symptom** | “Midea AC 2025 profit?” then “What about revenue?”. Follow-up resolves to AC revenue; store has group totals only → **refuse**, may cite group revenue page and say it is not segment revenue. |
| **Root cause** | **Evidence granularity** (group ≠ segment). Multi-turn uses in-memory `session_id` + prior user question in retrieve. |
| **Status** | Handled by refuse + citation; demoed 2026-11-27. No fake segment table. |
| **Reproduce** | Web: ask AC profit → ask “那营收呢?”; thread should keep both turns. |

---

## 6. First question after process start is slow

| | |
|----|------|
| **Symptom** | Right after `main.py` start, first ask takes long; later asks in the same process are usually faster. |
| **Root cause** | **Runtime load** of the local embedding model into RAM—not a full Chroma rebuild each ask (unless `FINRAG_REBUILD_INDEX=1` or `chroma_db/` deleted). |
| **Status** | Expected for local demo; document in README if needed. |
| **Reproduce** | Restart server → time first ask → time second ask. |
