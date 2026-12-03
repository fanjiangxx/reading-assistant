# Retrieval / QA failure notes（badcase 册 · 5g）

Engineering notes from eval runs and demos. Interview use: pick 2–3 cases and say **symptom → root class → what we changed / what we still don’t do**.

Each item: **Symptom / Root cause（五分类）/ Status / Reproduce**.

五分类口径：`检索` · `切块/表格` · `生成` · `判分` · `题坏` ·（附）`工程运行时`。

Numbers below point to checked-in artifacts under `eval/runs/` or vault `项目/FinRAG/进度.md`.

---

## 1. Dense-only recall weak on this corpus; BM25 stronger

| | |
|----|------|
| **Symptom** | Same question set, `k=5`: gold page often missing from vector top‑k; BM25 usually includes it. |
| **Root cause** | **检索。** Annual-report questions are keyword/number heavy; sparse match beats dense “nearby topic” pages. |
| **Status** | Default path is **RRF** (vector + BM25). User ablation 2026-12-02 (`retrieval_ablation_20261202_110935.json`): vector **11/32=34.4%**, bm25 **26/32=81.2%**, rrf **24/32=75.0%**, rrf_rerank **24/32=75.0%**. On this corpus BM25 alone is highest; RRF still far above dense-only. Older 11-27 row had rrf 23/32—same story. |
| **Reproduce** | `python eval/run_retrieval_ablation.py` → `summary.recall_pct`. |

---

## 2. q007 — gold page absent from dense top‑k

| | |
|----|------|
| **Symptom** | “KUKA 300kg+ domestic share”; gold `47.4%` on **p.36**. Dense top‑5 hits 17/18/20/37… (no 36) → numeric FAIL on baseline. |
| **Root cause** | **检索。** p.37 also mentions KUKA but not the gold sentence. |
| **Status** | Attributed in `eval/runs/20261012_090119.jsonl`. After BM25/RRF: vector still misses; **bm25 / rrf retrieve p.36**. Full QA set **18/34** not re-run for hybrid—keep recall stats and end-to-end score separate. |
| **Reproduce** | `q007` in `baseline_questions.json`; compare `vector_pages` / `bm25_pages` / `rrf_pages` in the ablation JSON. |

---

## 3. q017 — shareholder figure page miss + table chunk cut

| | |
|----|------|
| **Symptom** | “Fang Hongbo shares held”; gold on **p.67**. Dense hits 85/116/126…; model cannot find the figure. Hit text sometimes shows a **truncated** shareholder table. |
| **Root cause** | **检索** primary; **切块/表格** secondary (header and numbers split across chunks). |
| **Status** | Known limit; no general table-chunk rewrite yet. Ablation: bm25 hits p.67; **rrf can still miss** (fusion ≠ always best). `table_calc` covers a narrow cost-YoY path only. |
| **Reproduce** | `q017`; ablation row `vector=false, bm25=true, rrf=false` (see 11-27 / 12-02 JSON). |

---

## 4. q062 — same-domain cross-company; distance gate insufficient

| | |
|----|------|
| **Symptom** | “Haier 2025 net profit” with only Midea docs in the store. Model usually refuses, but retrieval may still return `hit=True` (Midea chunks pass `FINRAG_MAX_DISTANCE`). |
| **Root cause** | **检索** threshold (similar financial wording) + **生成** must refuse. Empty-hit gate alone is not enough. |
| **Status** | `q061` false FAIL from narrow refuse lexicon → widened `refuse_match` (2026-10-15). User recheck 2026-12-02: `run_baseline --types refuse` → **refuse 2/2**, cite_ok **2/2** (`20261202_121908.jsonl`). No hard company-name metadata filter yet. |
| **Reproduce** | `python eval/run_baseline.py --types refuse` or `--ids q062` (API key required). |

---

## 5. Segment-level metric missing → refuse (multi-turn OK)

| | |
|----|------|
| **Symptom** | “Midea AC 2025 profit?” then “What about revenue?”. Follow-up resolves to AC revenue; store has group totals only → **refuse**, may cite group revenue page and say it is not segment revenue. |
| **Root cause** | **切块/证据粒度**（集团合计 ≠ 分产品）。Multi-turn uses in-memory `session_id` + prior user question in retrieve. |
| **Status** | Handled by refuse + citation; demoed 2026-11-27. No fake segment table. |
| **Reproduce** | Web: ask AC profit → ask “那营收呢?”; thread should keep both turns. |

---

## 6. First question after process start is slow

| | |
|----|------|
| **Symptom** | Right after `main.py` start, first ask takes long; later asks in the same process are usually faster. |
| **Root cause** | **工程运行时**：local embedding (and optional CrossEncoder if `FINRAG_RERANK=1`) load into RAM—not a full Chroma rebuild each ask (unless `FINRAG_REBUILD_INDEX=1` or `chroma_db/` deleted). |
| **Status** | Expected for local demo; README notes first-load cost. Keep `FINRAG_RERANK` default **off**. |
| **Reproduce** | Restart server → time first ask → time second ask. |

---

## 7. Rerank adds no recall@5 gain on this set

| | |
|----|------|
| **Symptom** | After RRF pool + CrossEncoder (`mmarco-mMiniLMv2-L12-H384-v1`), gold-page recall@5 stays flat vs RRF alone. |
| **Root cause** | **检索。** On keyword-heavy filings, BM25/RRF already surface the gold page; local CE reorder does not add new pages into top‑5. |
| **Status** | Honest no-gain. User run `retrieval_ablation_20261202_110935.json`: **rrf 75.0% = rrf_rerank 75.0%**. Default `FINRAG_RERANK=0`. Still demoable as “we measured and kept the switch off”. |
| **Reproduce** | `python eval/run_retrieval_ablation.py --k 5` → compare `rrf` vs `rrf_rerank`. |

---

## 8. Hallucinated cite labels (pre–slice-5)

| | |
|----|------|
| **Symptom** | Model could emit `[some_id p.N]` that never appeared in this turn’s `hits` (prompt asked for cites but nothing verified). |
| **Root cause** | **生成** unconstrained by post-check; UI could still linkify looking strings. |
| **Status** | Slice 5 + Tutor 对齐（2026-12-02）：`cite_check.py` 用于 `/ask`、`run_once`、**`/tutor`**；假出处追加【引用校验】。Self-check: `python cite_check.py`。全量 cite_ok 34/34 on 20261202_191041. |
| **Reproduce** | `python cite_check.py`; or craft answer with fake id against real hits in a unit-style call to `apply_cite_guard`. |

---

## 9. Follow-up pronouns broke naive retrieval concat (pre–5f)

| | |
|----|------|
| **Symptom** | User asks “AC profit?” then “What about revenue?”. Old path glued both strings into one retrieve query; works sometimes but is not a real Query Rewrite and is hard to demo as such. |
| **Root cause** | **检索** used string concat only; generation already saw dialogue, retrieval did not get a standalone question. |
| **Status** | Slice 5f (2026-12-02): `query_rewrite.py` LLM rewrite before retrieve; `FINRAG_QUERY_REWRITE=0` → concat fallback. Smoke: `python eval/demo_query_rewrite.py`. |
| **Reproduce** | Web multi-turn without Tutor; or demo script above. |

---

## 10. Shorter chunks raise recall@5 but inflate index size

| | |
|----|------|
| **Symptom** | Same RRF k=5 gold-page set: `fixed@400/80` beats default `fixed@600/80`; recursive at 600 is only a small bump. |
| **Root cause** | **切块。** Smaller windows hit keyword/number pages more often; also ~48% more chunks (911→1352) → embed cost and fragmentation. |
| **Status** | Ablation 2026-12-02 (`chunk_ablation_20261202_124116.json`): fixed@600 **75.0%**, recursive@600 **78.1%**, fixed@400 **81.2%**. **Default kept fixed/600/80**；同日端到端在该默认下复跑得 **27/34**，未为刷分改切到 400。 |
| **Reproduce** | `python eval/run_chunk_ablation.py --k 5`. |

---

## 11. End-to-end score jumped after hybrid; remaining FAILs are mostly answer/grade

| | |
|----|------|
| **Symptom** | Same 34-question set: old **18/34** → **27/34** (RRF) → grade/expand → lock **29/34** → MD-strip regrade **30/34**. |
| **Root cause** | Gain mainly **检索** then **判分/扩窗**. Remaining FAIL: q010/q027/q029/q034 (page miss / near-miss). q035 was false FAIL on `**` bold (fixed in grader). |
| **Status** | Attribution: `eval/fail_triage_20261202.md`. Lock: `20261203_185537.jsonl` + `20261203_185537_regrade_md.json`. |
| **Reproduce** | `python eval/run_baseline.py`（全量）或 `--ids q010,q027,q029,q034` |

---

## Interview cheat-sheet (pick two)

1. **Dense weak → hybrid RRF** (case 1 + 2): show ablation percentages.  
2. **Refuse when evidence wrong company** (case 4): `refuse 2/2` + generation constraint.  
3. **Measured Rerank no-gain** (case 7): maturity signal, not a missing feature.  
4. **Cite check** (case 8): not prompt-only.  
5. **Query Rewrite for follow-ups** (case 9): rewrite ≠ string concat.  
6. **18→27→29→正式30/34** (case 11): hybrid + grade/expand + MD-strip regrade; `20261203_185537.jsonl` + `*_regrade_md.json`.

Also see vault `项目/FinRAG/面试口述-数字与演示.md`.
