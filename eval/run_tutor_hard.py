"""Tutor 难题集：规则守门 + 语义相似 + LLM 判官 + 分歧复核。

为什么不是单一判分：
- 规则（证据页/工具/拒答）便宜、可复现，但中文同义词会误伤；
- embedding 相似度能容忍改写，但“主题像”不等于“答对”；
- LLM judge 能看语义，但有偏好/漂移/成本；
- 所以先用规则做硬门槛，再用 embedding/字符覆盖率做软信号，最后让
  LLM judge 只在语义层给意见；judge 与规则冲突时进 review，不硬判。

用法（容器内推荐）：
  docker compose cp eval/tutor_hard_questions.json api:/app/eval/
  docker compose cp eval/run_tutor_hard.py api:/app/eval/
  docker compose exec -T -e LANGSMITH_TRACING=false api python eval/run_tutor_hard.py --limit 3

  # 不调 LLM judge，只跑规则 + embedding：
  ... python eval/run_tutor_hard.py --no-judge

输出 eval/runs/tutor_hard_<时间戳>.jsonl + _summary.json。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from project_env import startup_environment

with startup_environment(__name__, override=False):
    from langchain_huggingface import HuggingFaceEmbeddings
    from langchain_openai import ChatOpenAI

    from eval import tutor_evidence
    from eval.answer_checks import location_status, support_status
    from eval.answer_checks import numeric_match as _numeric_match
    from eval.date_checks import fact_review
    from eval.selection import select_cases
    from eval.tutor_calls import run_case
    from tutor_agent import run_tutor

_CITE_RE = re.compile(r"\[([^\]]+?)\s+p\.(\d+)\]")
_JSON_RE = re.compile(r"\{.*\}", re.S)


def _norm(text: str) -> str:
    s = (text or "").replace("**", "").replace("`", "")
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "", s)
    return s.strip()


def _bigram_recall(gold: str, answer: str) -> float:
    g = _norm(gold)
    a = _norm(answer)
    if len(g) < 2 or not a:
        return 0.0
    grams = {g[i : i + 2] for i in range(len(g) - 1)}
    return sum(1 for x in grams if x in a) / max(1, len(grams))


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _refused(answer: str) -> bool:
    return tutor_evidence.refused(answer)


def _judge(
    question: str,
    answer: str,
    gold_answer: str,
    hits: list[dict],
    history: list[dict] | None = None,
    gold_pages: list[int | str] | None = None,
    gold_doc_id: str | None = None,
) -> dict:
    """让另一个模型只看语义：correct / faithful / complete + reason。

    用 deepseek-chat（与 Tutor 的 deepseek-flash 不同），temperature=0；
    失败时返回 {"error": ...}，调用方降级到规则+embedding，不阻塞评测。

    证据不能只取前 6 条并统一截 320 字：金标页的关键句可能在长页后段，
    截断会让 judge 误判“没有证据”。这里优先给金标页更多上下文。
    """
    if len(answer) > 3000:
        return {"error": "回答超过评审长度上限"}
    api_key = os.getenv("DEEPSEEK_API_KEY")
    base_url = os.getenv("DEEPSEEK_BASE_URL")
    model = (os.getenv("FINRAG_JUDGE_MODEL") or "deepseek-chat").strip()
    if not api_key or not base_url:
        return {"error": "缺少 DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL"}

    history_text = ""
    if history:
        lines = []
        for turn in history[-6:]:
            role = "用户" if (turn.get("role") or "") == "user" else "助手"
            content = (turn.get("content") or "").strip()
            if content:
                lines.append(f"{role}：{content}")
        if lines:
            history_text = "对话历史：\n" + "\n".join(lines) + "\n\n"

    evidence = "\n\n".join(
        f"[{h.get('id')} p.{h.get('page')}] {h['text']}"
        for h in tutor_evidence.judge_context(hits, gold_doc_id, gold_pages)
    )
    system = (
        "你是严格的 RAG 评测员。只判断三件事，不要被措辞/长度影响：\n"
        "1) correct：答案是否回答了问题，且与参考答案的事实/结论一致；同义表达算对；\n"
        "2) faithful：答案中的事实是否被给定证据支持，不能根据常识补书里没有的内容；\n"
        "3) complete：是否覆盖参考答案的关键要点。\n"
        "逐条核对条件、否定、时间范围和逻辑关系。删去前提、把条件改为二选一、无依据加强断言均不忠实。"
        "只输出 JSON："
        '{"correct":0或1,"faithful":0或1,"complete":0或1,'
        '"verdict":"pass|review|fail","reason":"不超过80字"}。\n'
        "若答案明确拒答且问题本身超出书库，correct=1；若问题可答却拒答，correct=0。"
    )
    user = (
        f"{history_text}"
        f"问题：{question}\n\n"
        f"参考答案：{gold_answer}\n\n"
        f"证据：\n{evidence or '(无)'}\n\n"
        f"待评答案：\n{answer}"
    )
    try:
        llm = ChatOpenAI(
            model=model,
            api_key=api_key,
            base_url=base_url,
            temperature=0,
            timeout=60,
            max_tokens=2500,
        )
        raw = llm.invoke(
            [{"role": "system", "content": system}, {"role": "user", "content": user}]
        ).content
        text = raw if isinstance(raw, str) else str(raw)
        match = _JSON_RE.search(text)
        if not match:
            return {"error": f"judge 非 JSON：{text[:200]}"}
        return tutor_evidence.judge_result(json.loads(match.group(0)), model)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def _fused(
    *,
    gate_ok: bool,
    claim: float,
    sim: float | None,
    judge: dict | None,
    numeric_ok: bool | None = None,
) -> str:
    """融合判决：规则是硬门槛；数值题优先用确定性数字匹配；judge 只补语义。"""
    if not gate_ok:
        return "fail"
    if judge and "error" not in judge and (judge.get("verdict") == "review" or (
        judge.get("correct") and judge.get("faithful") and judge.get("complete") == 0
    )):
        return "review"
    if numeric_ok is True:
        if judge and "error" not in judge and (
            not judge.get("correct") or not judge.get("faithful") or judge.get("verdict") == "fail"
        ):
            return "review"
        return "pass"
    if numeric_ok is False:
        # 数字不在答案里，但 judge 认为语义答对：不硬判死，交人看
        if judge and "error" not in judge and judge.get("correct") and judge.get("faithful"):
            return "review"
        return "fail"
    s = sim if sim is not None else 0.0
    if judge and "error" not in judge:
        if judge.get("correct") and judge.get("faithful"):
            return "review" if judge.get("verdict") == "fail" else "pass"
        if judge.get("correct") and not judge.get("faithful"):
            return "review"
        # judge 说不对，但两个独立软信号都很强：不直接判死，交给人看
        if claim >= 0.65 and s >= 0.55:
            return "review"
        return "fail"
    # 没有 judge：用两个廉价信号；仍不确定进 review
    if claim >= 0.60 and s >= 0.55:
        return "pass"
    if claim >= 0.40 or s >= 0.45:
        return "review"
    return "fail"


def _embeddings():
    model_name = (os.getenv("FINRAG_EMBEDDING_MODEL") or "BAAI/bge-small-zh-v1.5").strip()
    try:
        return HuggingFaceEmbeddings(model_name=model_name, model_kwargs={"local_files_only": True})
    except Exception as exc:
        print(f"EMBED INIT WARN（继续无 sim）：{type(exc).__name__}")
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description="FinRAG Tutor 难题集评测")
    parser.add_argument("--batch", default="", help="同批对照标识，留空不参与跨配置对照")
    parser.add_argument("--ids", default="", help="逗号分隔题号")
    parser.add_argument("--limit", type=int, default=0, help="最多跑几题")
    parser.add_argument("--no-judge", action="store_true", help="不调 LLM judge")
    parser.add_argument("--no-embed", action="store_true", help="不算 embedding 相似度")
    parser.add_argument(
        "--questions",
        default="tutor_hard_questions.json",
        help="题集文件名（相对 eval/，默认 tutor_hard_questions.json）",
    )
    parser.add_argument(
        "--mode",
        default="",
        help="覆盖 FINRAG_RETRIEVE_MODE：rrf|vector|bm25（难度校准用）",
    )
    parser.add_argument(
        "--k",
        type=int,
        default=0,
        help="覆盖 search_book 的 top-k（难度校准用；0=默认 5）",
    )
    parser.add_argument(
        "--tag",
        default="",
        help="文件名后缀，便于区分难度校准配置，如 bm25_k5",
    )
    args = parser.parse_args()
    if args.mode:
        os.environ["FINRAG_RETRIEVE_MODE"] = args.mode
    if args.k and args.k > 0:
        os.environ["FINRAG_TUTOR_SEARCH_K"] = str(args.k)

    qpath = Path(__file__).with_name(args.questions)
    raw = qpath.read_text(encoding="utf-8")
    items = json.loads(raw)
    items = select_cases(items, args.ids, args.limit)
    if not items:
        print("未评测：题目为空、编号重复或选择不完整。")
        raise SystemExit(1)

    if not args.no_embed and items and all(
        x.get("type") == "numeric" for x in items
    ):
        args.no_embed = True
        print("全部是数值题：跳过 embedding，用确定性数字判分。")

    embeddings = None
    need_model = not args.no_embed

    runs_dir = Path(__file__).with_name("runs")
    runs_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    profile = (
        (os.environ.get("FINRAG_RETRIEVE_MODE") or "rrf").strip().lower()
        + "_k"
        + (os.environ.get("FINRAG_TUTOR_SEARCH_K") or "5").strip()
    )
    suffix = f"_{args.tag}" if args.tag else ""
    jsonl_path = runs_dir / f"tutor_hard_{stamp}{suffix}.jsonl"
    summary_path = runs_dir / f"tutor_hard_{stamp}{suffix}_summary.json"

    counts = {"pass": 0, "review": 0, "fail": 0}
    by_category: dict[str, dict[str, int]] = {}
    judge_errors = 0
    results: list[dict] = []

    with jsonl_path.open("w", encoding="utf-8") as out:
        for item in items:
            _safe_print("=" * 72)
            _safe_print(f"{item['id']} [{item['category']}] {item['category']}")
            _safe_print(item["question"])
            status, answer, hits, calls = run_case(
                run_tutor,
                item["question"],
                doc_id=item.get("doc_id"),
                history=item.get("history") or None,
            )
            _safe_print(f"status={status} {calls.summary()}")
            required = item.get("requires_tools") or ["search_book"]
            tool_ok = status == "ok" and all(t in (calls.tools or []) for t in required)
            pages = {str(h.get("page")) for h in hits}
            gold_pages = [str(p) for p in (item.get("gold_pages") or [])]
            location = location_status(item, hits) if status == "ok" else "unmeasured"
            evidence_ok = location in {"exempt", "matched"}
            citation, cited = tutor_evidence.audit_citations(item, answer, hits, calls.windows) if status == "ok" else ("unmeasured", [])
            if item.get("type") == "refuse":
                refusal_ok = _refused(answer)
                claim = 0.0
                gate_ok = tool_ok and refusal_ok
            else:
                refusal_ok = not _refused(answer)
                claim = _bigram_recall(item.get("gold_answer") or "", answer)
                gate_ok = tool_ok and evidence_ok and bool(answer.strip())

            sim = None
            if status == "ok" and need_model:
                embeddings = _embeddings()
                need_model = False
            if status == "ok" and embeddings is not None:
                try:
                    vecs = embeddings.embed_documents(
                        [item.get("gold_answer") or "", answer]
                    )
                    sim = _cosine(vecs[0], vecs[1])
                except Exception as exc:  # noqa: BLE001
                    _safe_print(f"EMBED ERROR: {exc}")

            judge = None
            if not args.no_judge and status == "ok":
                judge = _judge(
                    item["question"],
                    answer,
                    item.get("gold_answer") or "",
                    cited,
                    history=item.get("history") or None,
                    gold_pages=item.get("gold_pages"),
                    gold_doc_id=item.get("doc_id"),
                )
                if "error" in judge:
                    judge_errors += 1
                    _safe_print(f"JUDGE WARN: {judge['error'][:160]}")

            numeric_ok = None
            if item.get("type") == "numeric":
                numeric_ok = _numeric_match(
                    item.get("gold_answer") or "", answer or "", unit=item.get("unit"), item=item
                )
            verdict = _fused(
                gate_ok=gate_ok,
                claim=claim,
                sim=sim,
                judge=judge,
                numeric_ok=numeric_ok,
            )
            if gate_ok and item.get("type") != "refuse" and (
                not (item.get("gold_answer") or "").strip()
                or (item.get("type") == "numeric" and numeric_ok is None)
            ):
                verdict = "review"
            if location == "unmeasured" and tool_ok and answer.strip():
                verdict = "review"
            verdict = tutor_evidence.grounded_verdict(
                verdict, citation, judge=judge, text=item.get("type") not in {"numeric", "refuse"})
            review = fact_review(item["question"], answer, cited)
            excerpt = tutor_evidence.excerpt_check(item, cited, calls.windows)
            if verdict == "pass" and (any(review.values()) or excerpt == "missing" or len(cited) > 6 or item.get("type") not in {"text", "numeric", "refuse"}):
                verdict = "review"
            counts[verdict] += 1
            bucket = by_category.setdefault(
                item["category"], {"pass": 0, "review": 0, "fail": 0}
            )
            bucket[verdict] += 1

            _safe_print(
                f"verdict={verdict} gate={gate_ok} tool={tool_ok} "
                f"evidence={evidence_ok} refuse={refusal_ok} "
                f"numeric={numeric_ok} "
                f"claim={claim:.3f} sim={sim if sim is None else round(sim, 3)}"
            )
            if judge and "error" not in judge:
                _safe_print(
                    f"judge correct={judge.get('correct')} "
                    f"faithful={judge.get('faithful')} "
                    f"complete={judge.get('complete')} "
                    f"reason={judge.get('reason', '')[:120]}"
                )
            _safe_print(f"pages={sorted(pages)} gold={gold_pages}")
            _safe_print("--- answer ---")
            _safe_print(answer[:1500] if answer else "(空)")

            out.write(
                json.dumps(
                    {
                        "id": item["id"],
                        "profile": profile,
                        "category": item["category"],
                        "type": item["type"],
                        "doc_id": item.get("doc_id"),
                        "question": item["question"],
                        "history": item.get("history") or [],
                        "gold_answer": item.get("gold_answer"),
                        "gold_pages": gold_pages,
                        "require_citation": bool(item.get("require_citation")),
                        "required_tools": required,
                        "run_status": status,
                        **calls.fields(),
                        "pages": sorted(pages),
                        "gate_ok": gate_ok,
                        "tool_ok": tool_ok,
                        "evidence_ok": evidence_ok,
                        "location_status": location,
                        "citation_status": citation,
                        "excerpt_keywords": excerpt,
                        **review,
                        "judge_evidence": tutor_evidence.report_hits(tutor_evidence.judge_context(
                            cited, item.get("doc_id"), item.get("gold_pages")), 1400) if judge is not None else [],
                        "support_status": support_status(judge),
                        "refusal_ok": refusal_ok,
                        "claim_score": claim,
                        "numeric_ok": numeric_ok,
                        "sim": sim,
                        "judge": judge,
                        "verdict": verdict,
                        "answer": answer,
                        "hits": tutor_evidence.report_hits(hits, 1400),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            out.flush()
            results.append(
                {
                    "id": item["id"],
                    "category": item["category"],
                    "type": item["type"],
                    "verdict": verdict,
                    "gate_ok": gate_ok,
                    "tool_ok": tool_ok,
                    "evidence_ok": evidence_ok,
                    "claim": round(claim, 3),
                    "numeric_ok": numeric_ok,
                    "sim": None if sim is None else round(sim, 3),
                }
            )

    summary = {
        "total": len(items),
        "batch": args.batch.strip(),
        "tag": args.tag,
        "case_ids": [item["id"] for item in items],
        "dataset_version": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "grading_version": f"tutor-6:judge={not args.no_judge}:embed={not args.no_embed}",
        "profile": profile,
        "verdicts": counts,
        "by_category": by_category,
        "judge_errors": judge_errors,
        "results": results,
        "jsonl": str(jsonl_path),
    }
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _safe_print("=" * 72)
    _safe_print(
        f"合计 pass={counts['pass']} review={counts['review']} "
        f"fail={counts['fail']} / {len(items)}；judge_errors={judge_errors}"
    )
    for cat, c in sorted(by_category.items()):
        _safe_print(f"  {cat}: pass={c['pass']} review={c['review']} fail={c['fail']}")
    _safe_print(f"jsonl: {jsonl_path}")
    _safe_print(f"summary: {summary_path}")


def _safe_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        sys.stdout.buffer.write((text + "\n").encode(enc, errors="replace"))


if __name__ == "__main__":
    main()
