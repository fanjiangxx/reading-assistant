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

from dotenv import load_dotenv

load_dotenv(_ROOT / ".env", override=False)

from langchain_huggingface import HuggingFaceEmbeddings  # noqa: E402
from langchain_openai import ChatOpenAI  # noqa: E402

from tutor_agent import run_tutor  # noqa: E402

_REFUSE_MARKERS = (
    "拒答",
    "无法回答",
    "不能回答",
    "无法从",
    "无法根据",
    "没有足够",
    "知识库中",
    "书库中",
    "书库里",
    "书中没有",
    "未找到",
    "不包含",
    "无法确认",
    "无法依据",
    "不在我能检索",
)
_CITE_RE = re.compile(r"\[([^\]]+?)\s+p\.(\d+)\]")
_JSON_RE = re.compile(r"\{.*\}", re.S)
_NUM_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?")


def _numbers(text: str) -> list[float]:
    """抽答案里的数字；先去掉引用标签，避免把页码/年份当答案。"""
    s = _CITE_RE.sub(" ", text or "")
    s = re.sub(r"\[[^\]]*\]", " ", s)
    out: list[float] = []
    for m in _NUM_RE.findall(s):
        try:
            out.append(float(m.replace(",", "")))
        except ValueError:
            continue
    return out


def _numeric_match(gold: str, answer: str, rel: float = 0.01) -> bool | None:
    """数值题确定性判分：金标数字在答案里按相对误差命中；无金标数字返回 None。"""
    gs = _numbers(gold)
    if not gs:
        return None
    ans = _numbers(answer)
    for g in gs:
        for a in ans:
            if abs(a - g) <= max(abs(g) * rel, 0.01):
                return True
    return False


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
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _refused(answer: str) -> bool:
    return any(m in answer for m in _REFUSE_MARKERS)


def _tool_names(steps: list[dict]) -> list[str]:
    return [str(s.get("name") or "") for s in steps]


def _judge(
    question: str,
    answer: str,
    gold_answer: str,
    hits: list[dict],
    history: list[dict] | None = None,
    gold_pages: list[str] | None = None,
) -> dict:
    """让另一个模型只看语义：correct / faithful / complete + reason。

    用 deepseek-chat（与 Tutor 的 deepseek-flash 不同），temperature=0；
    失败时返回 {"error": ...}，调用方降级到规则+embedding，不阻塞评测。

    证据不能只取前 6 条并统一截 320 字：金标页的关键句可能在长页后段，
    截断会让 judge 误判“没有证据”。这里优先给金标页更多上下文。
    """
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

    gold = {str(p) for p in (gold_pages or [])}
    ordered = sorted(
        hits,
        key=lambda h: 0 if str(h.get("page")) in gold else 1,
    )
    evidence_parts = []
    for h in ordered[:6]:
        is_gold = str(h.get("page")) in gold
        limit = 1400 if is_gold else 320
        evidence_parts.append(
            f"[{h.get('id')} p.{h.get('page')}] {(h.get('text') or '')[:limit]}"
        )
    evidence = "\n\n".join(evidence_parts)
    system = (
        "你是严格的 RAG 评测员。只判断三件事，不要被措辞/长度影响：\n"
        "1) correct：答案是否回答了问题，且与参考答案的事实/结论一致；同义表达算对；\n"
        "2) faithful：答案中的事实是否被给定证据支持，不能根据常识补书里没有的内容；\n"
        "3) complete：是否覆盖参考答案的关键要点。\n"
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
        f"待评答案：\n{answer[:3000]}"
    )
    try:
        llm = ChatOpenAI(
            model=model,
            api_key=api_key,
            base_url=base_url,
            temperature=0,
            timeout=60,
            max_tokens=1500,
        )
        raw = llm.invoke(
            [{"role": "system", "content": system}, {"role": "user", "content": user}]
        ).content
        text = raw if isinstance(raw, str) else str(raw)
        match = _JSON_RE.search(text)
        if not match:
            return {"error": f"judge 非 JSON：{text[:200]}"}
        data = json.loads(match.group(0))
        for key in ("correct", "faithful", "complete"):
            data[key] = int(bool(data.get(key)))
        if data.get("verdict") not in ("pass", "review", "fail"):
            data["verdict"] = (
                "pass"
                if data["correct"] and data["faithful"]
                else ("review" if data["correct"] else "fail")
            )
        data["model"] = model
        return data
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
    if numeric_ok is True:
        return "pass"
    if numeric_ok is False:
        # 数字不在答案里，但 judge 认为语义答对：不硬判死，交人看
        if judge and "error" not in judge and judge.get("correct") and judge.get("faithful"):
            return "review"
        return "fail"
    s = sim if sim is not None else 0.0
    if judge and "error" not in judge:
        if judge.get("correct") and judge.get("faithful"):
            return "pass"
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


def main() -> None:
    parser = argparse.ArgumentParser(description="FinRAG Tutor 难题集评测")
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
    items = json.loads(qpath.read_text(encoding="utf-8"))
    want_ids = {x.strip() for x in args.ids.split(",") if x.strip()}
    if want_ids:
        items = [x for x in items if x.get("id") in want_ids]
    if args.limit and args.limit > 0:
        items = items[: args.limit]
    if not items:
        print("没有匹配的题。")
        return

    if not args.no_embed and items and all(
        x.get("type") == "numeric" for x in items
    ):
        args.no_embed = True
        print("全部是数值题：跳过 embedding，用确定性数字判分。")

    embeddings = None
    if not args.no_embed:
        model_name = (
            os.getenv("FINRAG_EMBEDDING_MODEL")
            or "BAAI/bge-small-zh-v1.5"
        ).strip()
        try:
            embeddings = HuggingFaceEmbeddings(
                model_name=model_name,
                model_kwargs={"local_files_only": True},
            )
        except Exception as exc:  # noqa: BLE001
            # 模型没缓存/离线不可用不应该让整轮评测崩：降级为无 sim。
            print(f"EMBED INIT WARN（继续无 sim）：{type(exc).__name__}: {exc}")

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
            try:
                run = run_tutor(
                    item["question"],
                    doc_id=item.get("doc_id"),
                    history=item.get("history") or None,
                )
                answer = run.answer or ""
                hits = run.hits or []
                steps = run.steps or []
            except Exception as exc:  # noqa: BLE001
                answer, hits, steps = "", [], []
                _safe_print(f"ERROR: {type(exc).__name__}: {exc}")

            tools = _tool_names(steps)
            required = item.get("requires_tools") or ["search_book"]
            tool_ok = all(t in tools for t in required)
            pages = {str(h.get("page")) for h in hits}
            gold_pages = [str(p) for p in (item.get("gold_pages") or [])]
            if item.get("type") == "refuse":
                evidence_ok = True
                refusal_ok = _refused(answer)
                claim = 0.0
                # 拒答题：拒答是硬门槛。
                gate_ok = tool_ok and refusal_ok
            else:
                evidence_ok = any(p in pages for p in gold_pages) if gold_pages else True
                # 文本题里「书中没有……」可能只是限定语，不是整句拒答；
                # 不拿词表当硬门槛，让 judge 判它是否真的拒答/答偏。
                refusal_ok = not _refused(answer)
                claim = _bigram_recall(item.get("gold_answer") or "", answer)
                gate_ok = tool_ok and evidence_ok

            sim = None
            if embeddings is not None:
                try:
                    vecs = embeddings.embed_documents(
                        [item.get("gold_answer") or "", answer]
                    )
                    sim = _cosine(vecs[0], vecs[1])
                except Exception as exc:  # noqa: BLE001
                    _safe_print(f"EMBED ERROR: {exc}")

            judge = None
            if not args.no_judge:
                judge = _judge(
                    item["question"],
                    answer,
                    item.get("gold_answer") or "",
                    hits,
                    history=item.get("history") or None,
                    gold_pages=[str(p) for p in (item.get("gold_pages") or [])],
                )
                if "error" in judge:
                    judge_errors += 1
                    _safe_print(f"JUDGE WARN: {judge['error'][:160]}")

            numeric_ok = None
            if item.get("type") == "numeric":
                numeric_ok = _numeric_match(
                    item.get("gold_answer") or "", answer or ""
                )
            verdict = _fused(
                gate_ok=gate_ok,
                claim=claim,
                sim=sim,
                judge=judge,
                numeric_ok=numeric_ok,
            )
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
                        "required_tools": required,
                        "tools": tools,
                        "pages": sorted(pages),
                        "gate_ok": gate_ok,
                        "tool_ok": tool_ok,
                        "evidence_ok": evidence_ok,
                        "refusal_ok": refusal_ok,
                        "claim_score": claim,
                        "numeric_ok": numeric_ok,
                        "sim": sim,
                        "judge": judge,
                        "verdict": verdict,
                        "answer": answer,
                        "hits": [
                            {
                                "id": h.get("id"),
                                "doc_id": h.get("doc_id"),
                                "page": h.get("page"),
                                "text": (h.get("text") or "")[:600],
                            }
                            for h in hits
                        ],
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