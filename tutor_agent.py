"""Tutor Agent：Agentic RAG + 笔记 + 费曼/小测工具。

官方口径：langchain.agents.create_agent（底层仍是 LangGraph 循环）。
检索工具打到 retrieve / book_locate；笔记工具写 data/notes Markdown；
P5 quiz_or_feynman 为图上教学节点（对照书内要点出题/批改），不另起服务。
"""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import partial
from time import perf_counter
from typing import Any, Literal

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

import metrics
from answer_contract import FACT_RULE, REFUSAL_SENTENCE
from bm25_store import ensure_bm25
from book_view import book_locate, book_text
from cite_check import tool_label
from model_transport import ModelUnavailable, RequestModel, project_http
from notes_store import save_note as persist_note
from notes_store import scan_notes as list_saved_notes
from retrieve import retrieve
from routers.notes import NoteFeedback
from source_identity import passage_hit as _passage_hit
from store import load_chunks
from thinking_mode import current as thinking_mode
from thinking_mode import model_name
from tutor_budget import CallLog, TutorBudget, TutorFailure, TutorNoteFailure
from tutor_evidence import TutorEvidence, excerpt
from tutor_usage import TutorChatOpenAI as ChatOpenAI
from vector_store import ensure_indexed

logger = logging.getLogger(__name__)


def _step_limits() -> tuple[int, int]:
    """按环境配置返回每轮的模型与工具调用上限。"""
    raw = (os.getenv("FINRAG_TUTOR_MAX_ROUNDS") or "").strip()
    rounds = 12
    if raw:
        try:
            value = int(raw)
            if value > 0:
                rounds = value
            else:
                logger.warning("FINRAG_TUTOR_MAX_ROUNDS=%s 无效，用默认 12", raw)
        except ValueError:
            logger.warning("FINRAG_TUTOR_MAX_ROUNDS=%s 不是数字，用默认 12", raw)
    return rounds, max(rounds * 2, 32)
# Chroma PersistentClient 不宜在工具线程里并发二次初始化
_RETRIEVE_LOCK = threading.Lock()

_SYSTEM = f"""你是读书助手里的 Tutor。只能依据工具返回的原文作答，禁止臆造书中没有的内容。
{FACT_RULE}先按时间、主体、范围核实证据。先后生效的安排按所问日期作答并注明变更依据，同期冲突才并列提示。改写保留原时间、数字和单位，不自行换算。

书名与范围：
- 书名只能来自用户输入或检索到的原文；**不要根据检索结果猜测这是哪本书**，不要提及与本轮无关的书。
- 完全缺证时只需简短说明「{REFUSAL_SENTENCE}」。部分有依据时先回答能确认的事实，再点明缺少什么。某份材料未提及，不能推出事情没有发生。
- 用户要求对照多份资料时，逐份核对，分清旧安排、变更原因、生效时间与实际记录。分清本轮未选入的资料和已选但没找到依据的资料，无法判断时不要猜。

工作方式：
1. 先按用户原词用 search_book 检索；若命中不理想，再从命中段落的措辞里取「书内术语」改写后再搜一次（不要凭空换词）。
2. 需要看前后文时，用 open_passage 打开命中 chunk_id；优先打开章标题/要点段，避免只停在故事边角。
3. 问「有哪些方法 / 怎么做」类题时，先把书里列出的分类、清单或步骤找全，再逐条覆盖；不要只答其中一类。
4. 查到足够证据就回答。仅在有具体缺口和新线索时补查。没有新信息就停止，不重复搜索近义词。
5. 用户明确要求「记下来 / 存笔记」时再调用 save_note；可用 list_notes 查看已有笔记。
6. 用户要求「费曼 / 考考我 / 小测 / 让我讲一遍」时，先调用 quiz_or_feynman 拿书内要点，再按模式互动；批改必须对照该工具返回的要点与出处，禁止空口打分。
7. 综合证据用中文回答；证据不足就明确说无法从书中确认；把用户词映射到书中词时要说清「书中称作…」。
8. 调用工具时保持沉默：不要在工具调用前后输出「我先检索」「再查一处」这类过程话，工具调用之间不要输出正文；所有解释只放在最后一轮回答里。
9. Top K 是候选，不是必答清单；只引用真正支持结论的证据，不要为了展示检索结果罗列无关段落。
10. 术语用书里的原词：原文怎么写就怎么写（例如原文说「快慢两个指针」就照这个说法，不要改写成别的叫法）。
直接回答读者的问题，省略不影响结论的旁枝、结尾复述、搜索词、工具名称或执行日志。除非读者要求，避免固定的报告模板。
在每个有依据的结论紧邻处原样复制工具提供的 [chunk_id p.页码] 出处标签，勿添加字段名或自行拼接。不要另起一段统一列出来源。"""

_TEACH_SUFFIX = {
    "feynman": """
【本轮教学模式：费曼】
1. 对用户给出的主题调用 quiz_or_feynman(topic, mode="feynman")，必要时再 search_book / open_passage 补证据。
2. 不要先替用户长篇讲解；请他用自己的话讲清该主题（可给 1 句提示范围）。
3. 若用户本轮已经在讲解，对照工具要点逐条反馈：对的肯定、漏的补、错的纠正，并标 [chunk_id p.页码]。
4. 收尾可再追问一个加深理解的小问题。""",
    "quiz": """
【本轮教学模式：小测】
1. 对主题调用 quiz_or_feynman(topic, mode="quiz") 拿到要点后再出题。
2. 一次出 2～3 道简答题（不要一次甩很多）；等待用户作答。
3. 用户作答后对照要点批改，标出处；错题可给一句书内原意提示，勿整章剧透。""",
}


@dataclass
class TutorRun:
    """一次 Tutor 运行的可演示结果。"""

    answer: str
    hits: list[dict] = field(default_factory=list)
    steps: list[dict] = field(default_factory=list)
    notes_saved: list[dict] = field(default_factory=list)
    calls: CallLog | None = None
    finish_reason: str | None = None
    windows: list[dict] | None = None


def _llm(connection: RequestModel | None = None) -> ChatOpenAI:
    if connection:
        return ChatOpenAI(
            model=connection.name,
            **thinking_mode(connection, tutor=True).options(),
            api_key=connection.client.api_key,
            base_url=str(connection.client.base_url),
            client=connection.client.chat.completions,
            root_client=connection.client,
            use_responses_api=False,
            stream_usage=False,
            cache=False,
            max_retries=0,
        )
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    base_url = os.environ.get("DEEPSEEK_BASE_URL")
    model = model_name(tutor=True)
    if not api_key or not base_url or not model:
        raise ModelUnavailable("configuration")
    return ChatOpenAI(
        model=model, api_key=api_key, base_url=base_url, temperature=0.2,
        http_client=project_http(), **thinking_mode(tutor=True).options(),
    )


def _format_hits(hits: list[dict], limit: int) -> str:
    if not hits:
        return "检索无命中。请换个问法，或承认证据不足。"
    lines: list[str] = []
    for h in hits:
        text = excerpt(h, limit)
        lines.append(
            f"- id={h.get('id')} doc={h.get('doc_id')} page={h.get('page')}{tool_label(h)}\n  {text}"
        )
    return "\n".join(lines)


def _search_k() -> int:
    """search_book 的 top-k；默认 5，可用 FINRAG_TUTOR_SEARCH_K 覆盖（难度校准用）。"""
    raw = (os.environ.get("FINRAG_TUTOR_SEARCH_K") or "5").strip()
    try:
        k = int(raw)
    except ValueError:
        k = 5
    return max(1, min(10, k))


def _make_tools(
    doc_id: str | None,
    bucket: list[dict],
    saved: list[dict],
    doc_ids: list[str] | None = None,
    evidence: TutorEvidence | None = None,
    feedback: list[NoteFeedback] | None = None,
    owner_id: int | None = None,
):
    def attempt():
        record = NoteFeedback()
        if feedback is not None:
            feedback.append(record)
        return record

    trace = evidence or TutorEvidence()
    scope = (doc_id or "").strip() or None
    scopes = list(dict.fromkeys(d for d in (doc_ids or []) if d)) or ([scope] if scope else [])

    def search(query, k):
        with _RETRIEVE_LOCK:
            return trace.search(query, k, scopes, retrieve, load_chunks(), bucket)

    @tool
    def search_book(query: str) -> str:
        """在检索范围内搜索原文段落。优先用于回答事实题。"""
        q = (query or "").strip()
        if not q:
            return "query 不能为空。"
        hits = search(trace.first_search(q), _search_k())
        limit = 360
        return trace.track("search_book", _format_hits(hits, limit), hits, limit)

    @tool
    def open_passage(chunk_id: str) -> str:
        """打开某条检索命中（chunk_id）在全书连续正文中的位置，并带前后文。"""
        cid = (chunk_id or "").strip()
        if not cid:
            return "chunk_id 不能为空。"
        prior = trace.windows() if evidence is not None else bucket
        hit = _passage_hit(load_chunks(), cid, scopes, prior)
        if hit is None:
            return "未找到切块或无法唯一定位，未打开正文。请缩小检索范围。"
        name = str(hit.get("doc_id") or "")
        try:
            loc = book_locate(name, cid)
            book = book_text(name)
            full = book["text"]
            left, right = int(loc["start"]), int(loc["end"])
        except (KeyError, TypeError, ValueError):
            return "无法唯一定位这段原文，未打开正文。"
        except Exception:
            logger.exception("打开段落失败")
            return "暂时无法打开这段正文。"
        if (loc.get("doc_id", name) != name or book.get("doc_id", name) != name
                or loc.get("char_count", len(full)) != len(full)
                or loc.get("chunk_id", cid) != cid or loc.get("page") != hit.get("page")
                or not 0 <= left < right <= len(full) or full[left:right] != hit.get("text")):
            return "定位与原文不一致，未打开正文。请重新检索。"
        start = max(0, left - 280)
        end = min(len(full), right + 280)
        window = full[start:end]
        trace.record(bucket, [hit])
        result = (
            f"chunk_id={cid} doc={name} page={loc.get('page')} "
            f"offset={loc['start']}-{loc['end']}{tool_label(hit)}\n"
            f"—— 全书窗口 ——\n{window}"
        )
        return trace.track("open_passage", result, [hit], context_range=(start, end))

    @tool(response_format="content_and_artifact")
    def save_note(title: str, body: str) -> tuple[str, dict]:
        """把学习要点存成 Markdown 笔记（长期沉淀）。用户要求记下来时调用。"""
        note = attempt().save(persist_note, title, body, doc_id=scope, source="tutor", owner_id=owner_id)
        saved.append(note)
        return f"已保存笔记 id={note['id']} title={note['title']}", note

    @tool
    def list_notes() -> str:
        """列出最近保存的学习笔记。"""
        return attempt().list_titles(partial(list_saved_notes, owner_id=owner_id))

    @tool
    def quiz_or_feynman(topic: str, mode: str = "feynman") -> str:
        """准备费曼讲解或小测所需的书内要点清单（含出处）。用户要费曼/考考我/小测时必用。

        Args:
            topic: 要考察或让用户讲解的主题。
            mode: feynman=让用户用自己的话讲；quiz=出简答题。其它值按 feynman 处理。
        """
        theme = (topic or "").strip()
        if not theme:
            return "topic 不能为空。"
        kind = (mode or "feynman").strip().lower()
        if kind not in ("feynman", "quiz"):
            kind = "feynman"
        q = (theme or "").strip()
        hits = search(q, 6)
        if not hits:
            return (
                f"mode={kind} topic={theme}\n"
                "检索无命中。请换书内用语再试，或承认证据不足、暂不出题。"
            )
        lines = [
            f"mode={kind} topic={theme}",
            "请严格依据下列要点互动（费曼：请用户讲解后逐条批改；小测：据此出 2～3 道简答）：",
        ]
        limit = 280
        for i, h in enumerate(hits, 1):
            text = excerpt(h, limit)
            lines.append(f"{i}.{tool_label(h)} {text}")
        return trace.track("quiz_or_feynman", "\n".join(lines), hits, limit)

    return [search_book, open_passage, save_note, list_notes, quiz_or_feynman]


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            if isinstance(text := block.get("text"), str):
                parts.append(text)
    return "".join(parts)


def _normalize_teach_mode(mode: str | None) -> Literal["feynman", "quiz"] | None:
    raw = (mode or "").strip().lower()
    if raw in ("feynman", "费曼"):
        return "feynman"
    if raw in ("quiz", "小测", "test"):
        return "quiz"
    return None


def _short_text(value: Any, limit: int = 60) -> str:
    text = str(value or "").replace("\n", " ").strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _tool_call_label(name: str, args: dict) -> str:
    """把工具调用翻译成人话，别把 JSON 甩给用户。"""
    args = args or {}
    if name == "search_book":
        return "检索：" + _short_text(args.get("query"), 70)
    if name == "open_passage":
        return "打开原文：" + _short_text(args.get("chunk_id"), 40)
    if name == "save_note":
        return "保存笔记：" + _short_text(args.get("title"), 40)
    if name == "list_notes":
        return "查看已有笔记"
    if name == "quiz_or_feynman":
        mode = "小测" if str(args.get("mode") or "").lower() == "quiz" else "费曼"
        return f"准备{mode}要点：" + _short_text(args.get("topic"), 40)
    return name or "工具"


def _tool_result_label(name: str, content: Any) -> str:
    """工具结果只给一句人话；原文在右侧证据栏，不在聊天里刷屏。"""
    text = _message_text(content)
    if name == "search_book":
        n = text.count("- id=")
        return f"找到 {n} 个片段" if n else "没有找到片段"
    if name == "open_passage":
        m = re.search(r"page=([^\s]+)", text)
        return f"打开第 {m.group(1)} 页" if m else "未打开原文"
    if name == "save_note":
        return "已保存笔记"
    if name == "list_notes":
        return "已查看笔记列表"
    if name == "quiz_or_feynman":
        return "已整理要点"
    return _short_text(text, 50) or "完成"


def _note_events(events, feedback):
    try:
        yield from events
    except TutorFailure as exc:
        issues = [item for item in feedback if item.notice]
        if not issues and "save_note" not in exc.calls.results:
            raise
        issue = max(issues, default=None, key=lambda item: (item.status == "unconfirmed", bool(item.status)))
        raise TutorNoteFailure(exc, issue) from None


def stream_tutor(
    problem: str,
    *,
    doc_id: str | None = None,
    history: list[dict] | None = None,
    mode: str | None = None,
    doc_ids: list[str] | None = None,
    connection: RequestModel | None = None,
    candidate_hits: list[dict] | None = None,
    owner_id: int | None = None,
) -> Iterator[dict]:
    """流式跑一轮 Tutor：工具步骤、来源、答案 token 边跑边出。

    事件：
    - {"type":"step","step_type":"tool_call","name":...,"args":...}
    - {"type":"step","step_type":"tool_result","name":...,"preview":...}
    - {"type":"sources","hits":[...]}
    - {"type":"token","text":"..."}
    - {"type":"replace","text":"..."}  # 流式文本与最终答案不一致时纠正
    - {"type":"end","answer":...,"hits":...,"notes_saved":...}
    """
    text = (problem or "").strip()
    if not text:
        yield {"type": "end", "answer": "请先写一个问题。",
               "hits": [], "notes_saved": [], "calls": CallLog()}
        return

    teach = _normalize_teach_mode(mode)
    system_prompt = _SYSTEM + (_TEACH_SUFFIX.get(teach) or "")
    count = len({doc for doc in doc_ids or [] if doc}) or int(bool(doc_id))
    if count:
        system_prompt += f"\n本轮可查阅的资料共 {count} 份。"

    bucket: list[dict] = []
    saved: list[dict] = []
    budget = TutorBudget(text, *_step_limits())
    started = perf_counter()
    evidence = TutorEvidence(candidate_hits, searches=budget.calls.searches,
                             question=text if count and not (teach or history) else "")
    budget.evidence = evidence if count and not (teach or history) else None
    feedback = []
    tools = _make_tools(doc_id, bucket, saved, doc_ids=doc_ids, evidence=evidence, feedback=feedback,
                        owner_id=owner_id)
    chunks = load_chunks()
    ensure_indexed(chunks)
    ensure_bm25(chunks)
    graph = create_agent(
        _llm(connection) if connection else _llm(),
        budget.bind_tools(tools),
        system_prompt=system_prompt,
        middleware=budget.middleware(),
    )

    messages: list[Any] = []
    for turn in (history or [])[-6:]:
        role = (turn.get("role") or "").strip()
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        if role == "user":
            messages.append(HumanMessage(content=content))
        elif role == "assistant":
            messages.append(AIMessage(content=content))
    messages.append(HumanMessage(content=text))

    usage = metrics.usage_callback(custom=connection is not None, measurements=budget.calls.usage)
    config = {
        "run_name": "tutor",
        "tags": ["tutor", teach or "qa"],
        "metadata": {
            "doc_id": (doc_id or "").strip(),
            "mode": teach or "",
        },
        "callbacks": [budget.inputs, evidence, *usage],
    }

    answer_parts: list[str] = []
    final_text = ""
    sent_hits: list[dict] | None = None
    for item in _note_events(budget.events(graph, messages, config), feedback):
        kind = item.get("type")
        if kind == "updates":
            data = item.get("data") or {}
            if not isinstance(data, dict):
                continue
            for _node, value in data.items():
                if not isinstance(value, dict):
                    continue
                for msg in value.get("messages") or []:
                    if isinstance(msg, AIMessage):
                        tool_calls = getattr(msg, "tool_calls", None) or []
                        if tool_calls:
                            budget.calls.first_answer_ms = None
                            for tc in tool_calls:
                                args = tc.get("args") or {}
                                step = {
                                    "type": "step",
                                    "step_type": "tool_call",
                                    "name": tc.get("name"),
                                    "args": args,
                                    "label": _tool_call_label(tc.get("name") or "", args),
                                }
                                yield step
                        else:
                            txt = _message_text(msg.content).strip()
                            if txt:
                                final_text = txt
                    elif isinstance(msg, ToolMessage) and msg.status == "success":
                        name = getattr(msg, "name", None) or "tool"
                        if name == "save_note" and msg.artifact not in saved:
                            continue
                        label = _tool_result_label(name, msg.content)
                        step = {
                            "type": "step",
                            "step_type": "tool_result",
                            "name": name,
                            "preview": label,
                            "label": label,
                        }
                        yield step
        elif kind == "messages":
            token, meta = item.get("data")
            if (meta or {}).get("langgraph_node") != "model":
                continue
            reason = getattr(token, "additional_kwargs", {}).get("reasoning_content")
            if reason and thinking_mode(connection, tutor=True).public:
                yield {"type": "reasoning_delta", "text": reason}
            content = _message_text(getattr(token, "content", ""))
            if not content:
                continue
            if sent_hits != bucket:
                sent_hits = list(bucket)
                yield {"type": "sources", "hits": sent_hits}
            budget.calls.mark_answer(started, content)
            answer_parts.append(content)
            yield {"type": "token", "text": content}
    streamed = "".join(answer_parts).strip()
    final = final_text.strip() or streamed or "Tutor 没有产出可用回答。请换个问法再试。"
    if sent_hits != bucket:
        yield {"type": "sources", "hits": list(bucket)}
    budget.calls.mark_answer(started, final_text)
    if streamed and final != streamed:
        # 模型若仍吐了过程话，用最终那一轮纯文本纠正，避免答案被污染。
        yield {"type": "replace", "text": final}
    elif not streamed and final:
        yield {"type": "token", "text": final}
    yield {
        "type": "end",
        "answer": final,
        "hits": bucket,
        "windows": evidence.windows(),
        "notes_saved": saved,
        "calls": budget.calls,
        "finish_reason": budget.finish_reason,
    }


def run_tutor(
    problem: str,
    *,
    doc_id: str | None = None,
    history: list[dict] | None = None,
    mode: str | None = None,
) -> TutorRun:
    """同步跑完一轮 Tutor（评测/CLI 用）；内部复用 stream_tutor。"""
    answer = ""
    hits: list[dict] = []
    notes: list[dict] = []
    calls = None
    windows = finish_reason = None
    steps: list[dict] = []
    for ev in stream_tutor(problem, doc_id=doc_id, history=history, mode=mode, candidate_hits=hits):
        kind = ev.get("type")
        if kind == "step":
            item = {"type": ev.get("step_type"), "name": ev.get("name")}
            if ev.get("step_type") == "tool_call":
                item["args"] = ev.get("args") or {}
            else:
                item["preview"] = ev.get("preview") or ""
            steps.append(item)
        elif kind == "end":
            answer = ev.get("answer") or ""
            hits = hits or ev.get("hits") or []
            notes = ev.get("notes_saved") or []
            calls = ev.get("calls")
            windows, finish_reason = ev.get("windows"), ev.get("finish_reason")
    return TutorRun(
        answer=answer, hits=hits, steps=steps, notes_saved=notes, calls=calls, finish_reason=finish_reason, windows=windows
    )
