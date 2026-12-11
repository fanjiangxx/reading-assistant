"""Tutor Agent：Agentic RAG + 笔记 + 费曼/小测工具。

官方口径：langchain.agents.create_agent（底层仍是 LangGraph 循环）。
检索工具打到 retrieve / book_locate；笔记工具写 data/notes Markdown；
P5 quiz_or_feynman 为图上教学节点（对照书内要点出题/批改），不另起服务。
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal

from langchain.agents import create_agent

try:  # 官方限流中间件（langchain>=1.3）。缺失时降级为"不设上限但记日志"。
    from langchain.agents.middleware import (
        ModelCallLimitMiddleware,
        ToolCallLimitMiddleware,
    )
except Exception:  # noqa: BLE001
    ModelCallLimitMiddleware = None  # type: ignore[assignment]
    ToolCallLimitMiddleware = None  # type: ignore[assignment]


logger = __import__("logging").getLogger(__name__)


def _step_limits() -> tuple[int, int]:
    """一轮问答的预算：模型调用次数、工具调用次数。

    依据实测分布：20 题工具调用 p50=14、p75=16、max=36；跑飞的一次是 144 步。
    默认 12 轮 / 32 次工具（= 常模 2 倍），既能拦住跑飞，又不误杀 36 这种长尾。
    环境变量 FINRAG_TUTOR_MAX_ROUNDS 可覆盖轮数；<=0 或非数字时用默认并告警。
    """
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
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

from bm25_store import ensure_bm25
import metrics
from book_view import book_locate, book_text
from notes_store import list_notes as list_saved_notes
from notes_store import save_note as persist_note
from retrieve import retrieve
from store import load_chunks
from vector_store import ensure_indexed

# Chroma PersistentClient 不宜在工具线程里并发二次初始化
_RETRIEVE_LOCK = threading.Lock()

def _expand_query(query: str) -> str:
    """保留入口：现在不做任何"某本书专属"的同义词扩展。

    之前这里有一张手写的口语→书内用语映射表，对手上那本书有效，换一本书就变成噪声，
    还会把别的书的词带进检索。通用做法是让模型从命中段落里取书内术语再搜一次（见 _SYSTEM 第 1 条）。
    """
    return (query or "").strip()


_SYSTEM = """你是读书助手里的 Tutor。只能依据工具返回的原文作答，禁止臆造书中没有的内容。

书名与范围：
- 书名只能来自用户输入或检索到的原文；**不要根据检索结果猜测这是哪本书**，不要提及与本轮无关的书。
- 检索无结果时，先用一句话明确拒答，照写「无法从书中确认这个问题，这本书里没有找到相关内容」，再列出你搜过的词；不要只写"没找到"或"查不到"。

工作方式：
1. 先按用户原词用 search_book 检索；若命中不理想，再从命中段落的措辞里取「书内术语」改写后再搜一次（不要凭空换词）。
2. 需要看前后文时，用 open_passage 打开命中 chunk_id；优先打开章标题/要点段，避免只停在故事边角。
3. 问「有哪些方法 / 怎么做」类题时，先把书里列出的分类、清单或步骤找全，再逐条覆盖；不要只答其中一类。
4. 不要连续发几乎相同的 search_book；每轮换一个有信息增量的 query，通常 3～6 次检索足够。
5. 用户明确要求「记下来 / 存笔记」时再调用 save_note；可用 list_notes 查看已有笔记。
6. 用户要求「费曼 / 考考我 / 小测 / 让我讲一遍」时，先调用 quiz_or_feynman 拿书内要点，再按模式互动；批改必须对照该工具返回的要点与出处，禁止空口打分。
7. 综合证据用中文回答；证据不足就明确说无法从书中确认；把用户词映射到书中词时要说清「书中称作…」。
8. 调用工具时保持沉默：不要在工具调用前后输出「我先检索」「再查一处」这类过程话，工具调用之间不要输出正文；所有解释只放在最后一轮回答里。
9. Top K 是候选，不是必答清单；只引用真正支持结论的证据，不要为了展示检索结果罗列无关段落。
10. 术语用书里的原词：原文怎么写就怎么写（例如原文说「快慢两个指针」就照这个说法，不要改写成别的叫法）。
回答末尾用 [chunk_id p.页码] 标出处。"""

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


def _llm() -> ChatOpenAI:
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    base_url = os.environ.get("DEEPSEEK_BASE_URL")
    model = (
        os.environ.get("FINRAG_TUTOR_MODEL")
        or os.environ.get("FINRAG_MODEL")
        or ""
    ).strip()
    if not api_key:
        raise RuntimeError("缺少环境变量 DEEPSEEK_API_KEY")
    if not base_url:
        raise RuntimeError("缺少环境变量 DEEPSEEK_BASE_URL")
    if not model:
        raise RuntimeError("缺少 FINRAG_TUTOR_MODEL 或 FINRAG_MODEL")
    # Tutor 走工具调用：不用思考链扩展，避免部分模型不支持 tools。
    return ChatOpenAI(
        model=model,
        api_key=api_key,
        base_url=base_url,
        temperature=0.2,
    )


def _format_hits(hits: list[dict]) -> str:
    if not hits:
        return "检索无命中。请换个问法，或承认证据不足。"
    lines: list[str] = []
    for h in hits:
        text = (h.get("text") or "").replace("\n", " ").strip()
        if len(text) > 360:
            text = text[:360] + "…"
        lines.append(
            f"- id={h.get('id')} doc={h.get('doc_id')} page={h.get('page')}\n  {text}"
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


def _remember_hits(bucket: list[dict], hits: list[dict]) -> None:
    for h in hits:
        if not any(x.get("id") == h.get("id") for x in bucket):
            bucket.append(
                {
                    "id": h.get("id"),
                    "doc_id": h.get("doc_id"),
                    "page": h.get("page"),
                    "text": h.get("text") or "",
                }
            )


def _make_tools(
    doc_id: str | None,
    bucket: list[dict],
    saved: list[dict],
    doc_ids: list[str] | None = None,
):
    scope = (doc_id or "").strip() or None
    scopes = [d for d in (doc_ids or []) if d] or ([scope] if scope else [])

    @tool
    def search_book(query: str) -> str:
        """在检索范围内搜索原文段落。优先用于回答事实题。"""
        q = _expand_query(query)
        if not q:
            return "query 不能为空。"
        with _RETRIEVE_LOCK:
            hits = retrieve(q, k=_search_k(), doc_ids=scopes or None)
        _remember_hits(bucket, hits)
        return _format_hits(hits)

    @tool
    def open_passage(chunk_id: str) -> str:
        """打开某条检索命中（chunk_id）在全书连续正文中的位置，并带前后文。"""
        cid = (chunk_id or "").strip()
        if not cid:
            return "chunk_id 不能为空。"
        chunks = load_chunks()
        hit = next((c for c in chunks if c.get("id") == cid), None)
        if hit is None:
            return f"未找到切块 {cid}。"
        name = str(hit.get("doc_id") or "")
        try:
            loc = book_locate(name, cid)
            full = book_text(name)["text"]
        except Exception as exc:
            return f"打开失败：{exc}"
        start = max(0, int(loc["start"]) - 280)
        end = min(len(full), int(loc["end"]) + 280)
        window = full[start:end]
        if not any(x.get("id") == cid for x in bucket):
            bucket.append(
                {
                    "id": cid,
                    "doc_id": name,
                    "page": loc.get("page") or hit.get("page"),
                    "text": hit.get("text") or "",
                }
            )
        return (
            f"chunk_id={cid} doc={name} page={loc.get('page')} "
            f"offset={loc['start']}-{loc['end']}\n"
            f"—— 全书窗口 ——\n{window}"
        )

    @tool
    def save_note(title: str, body: str) -> str:
        """把学习要点存成 Markdown 笔记（长期沉淀）。用户要求记下来时调用。"""
        try:
            note = persist_note(
                title,
                body,
                doc_id=scope,
                source="tutor",
            )
        except ValueError as exc:
            return f"保存失败：{exc}"
        saved.append(note)
        return (
            f"已保存笔记 id={note['id']} path={note['path']} title={note['title']}"
        )

    @tool
    def list_notes() -> str:
        """列出最近保存的学习笔记。"""
        notes = list_saved_notes(limit=20)
        if not notes:
            return "还没有笔记。"
        lines = [
            f"- {n['id']} · {n['title']} · {n.get('created') or ''}"
            for n in notes
        ]
        return "\n".join(lines)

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
        q = _expand_query(theme)
        with _RETRIEVE_LOCK:
            hits = retrieve(q, k=6, doc_ids=scopes or None)
        _remember_hits(bucket, hits)
        if not hits:
            return (
                f"mode={kind} topic={theme}\n"
                "检索无命中。请换书内用语再试，或承认证据不足、暂不出题。"
            )
        lines = [
            f"mode={kind} topic={theme}",
            "请严格依据下列要点互动（费曼：请用户讲解后逐条批改；小测：据此出 2～3 道简答）：",
        ]
        for i, h in enumerate(hits, 1):
            text = (h.get("text") or "").replace("\n", " ").strip()
            if len(text) > 280:
                text = text[:280] + "…"
            lines.append(
                f"{i}. [{h.get('id')} p.{h.get('page')}] {text}"
            )
        return "\n".join(lines)

    return [search_book, open_passage, save_note, list_notes, quiz_or_feynman]


def _message_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            elif hasattr(block, "get"):
                parts.append(str(block.get("text") or ""))
        return "".join(parts)
    return str(content)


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
        return f"打开第 {m.group(1)} 页" if m else "打开原文"
    if name == "save_note":
        return "已保存笔记"
    if name == "list_notes":
        return "已查看笔记列表"
    if name == "quiz_or_feynman":
        return "已整理要点"
    return _short_text(text, 50) or "完成"


def stream_tutor(
    problem: str,
    *,
    doc_id: str | None = None,
    history: list[dict] | None = None,
    mode: str | None = None,
    doc_ids: list[str] | None = None,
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
        yield {
            "type": "end",
            "answer": "请先写一个问题。",
            "hits": [],
            "notes_saved": [],
        }
        return

    teach = _normalize_teach_mode(mode)
    system_prompt = _SYSTEM + (_TEACH_SUFFIX.get(teach) or "")

    bucket: list[dict] = []
    steps: list[dict] = []
    saved: list[dict] = []
    tools = _make_tools(doc_id, bucket, saved, doc_ids=doc_ids)
    # 主线程先把索引暖起来，避免首个 tool 在线程池里撞 Chroma 初始化。
    chunks = load_chunks()
    ensure_indexed(chunks)
    ensure_bm25(chunks)
    max_rounds, max_tools = _step_limits()
    middleware = []
    if ModelCallLimitMiddleware is not None:
        middleware.append(ModelCallLimitMiddleware(run_limit=max_rounds))
    if ToolCallLimitMiddleware is not None:
        middleware.append(
            ToolCallLimitMiddleware(run_limit=max_tools, exit_behavior="continue")
        )
    else:
        logger.warning("未安装限流中间件，Tutor 本轮无步数上限")
    graph = create_agent(
        _llm(),
        tools,
        system_prompt=system_prompt,
        middleware=middleware or None,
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

    config = {
        "run_name": "tutor",
        "tags": ["tutor", teach or "qa"],
        "metadata": {
            "doc_id": (doc_id or "").strip(),
            "mode": teach or "",
        },
        # 记 token 用量：Tutor 不经过 gateway.chat，用回调记账
        "callbacks": metrics.usage_callback(),
    }

    answer_parts: list[str] = []
    final_text = ""
    sources_sent = False
    # messages：token；updates：模型/tool 节点的完整消息（工具调用和执行结果）
    for item in graph.stream(
        {"messages": messages},
        config,
        stream_mode=["messages", "updates"],
        version="v2",
    ):
        kind = item.get("type")
        if kind == "updates":
            data = item.get("data") or {}
            if not isinstance(data, dict):
                continue
            for node, value in data.items():
                if not isinstance(value, dict):
                    continue
                for msg in value.get("messages") or []:
                    if isinstance(msg, AIMessage):
                        tool_calls = getattr(msg, "tool_calls", None) or []
                        if tool_calls:
                            for tc in tool_calls:
                                args = tc.get("args") or {}
                                step = {
                                    "type": "step",
                                    "step_type": "tool_call",
                                    "name": tc.get("name"),
                                    "args": args,
                                    "label": _tool_call_label(
                                        tc.get("name") or "", args
                                    ),
                                }
                                steps.append(step)
                                yield step
                        else:
                            txt = _message_text(msg.content).strip()
                            if txt:
                                final_text = txt
                    elif isinstance(msg, ToolMessage):
                        name = getattr(msg, "name", None) or "tool"
                        label = _tool_result_label(name, msg.content)
                        step = {
                            "type": "step",
                            "step_type": "tool_result",
                            "name": name,
                            "preview": label,
                            "label": label,
                        }
                        steps.append(step)
                        yield step
        elif kind == "messages":
            token, meta = item.get("data")
            if (meta or {}).get("langgraph_node") != "model":
                continue
            if getattr(token, "tool_call_chunks", None):
                continue
            content = _message_text(getattr(token, "content", ""))
            if not content:
                continue
            if not sources_sent:
                sources_sent = True
                yield {"type": "sources", "hits": list(bucket)}
            answer_parts.append(content)
            yield {"type": "token", "text": content}

    streamed = "".join(answer_parts).strip()
    final = final_text.strip() or streamed or "Tutor 没有产出可用回答。请换个问法再试。"
    if not sources_sent:
        yield {"type": "sources", "hits": list(bucket)}
    if streamed and final != streamed:
        # 模型若仍吐了过程话，用最终那一轮纯文本纠正，避免答案被污染。
        yield {"type": "replace", "text": final}
    elif not streamed and final:
        yield {"type": "token", "text": final}
    yield {
        "type": "end",
        "answer": final,
        "hits": bucket,
        "notes_saved": saved,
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
    steps: list[dict] = []
    for ev in stream_tutor(
        problem, doc_id=doc_id, history=history, mode=mode
    ):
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
            hits = ev.get("hits") or []
            notes = ev.get("notes_saved") or []
    return TutorRun(answer=answer, hits=hits, steps=steps, notes_saved=notes)
