"""P3 Tutor Agent：Agentic RAG（检索作工具，模型决定何时再搜）。

官方口径：langchain.agents.create_agent（底层仍是 LangGraph 循环）。
工具打到现有 retrieve / book_locate；save_note / 费曼留给 P4/P5。
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

from bm25_store import ensure_bm25
from book_view import book_locate, book_text
from retrieve import retrieve
from store import load_chunks
from vector_store import ensure_indexed

# Chroma PersistentClient 不宜在工具线程里并发二次初始化
_RETRIEVE_LOCK = threading.Lock()

_SYSTEM = """你是读书助手里的 Tutor。只能依据工具返回的原文作答，禁止臆造书中没有的内容。
工作方式：
1. 先用 search_book 检索当前书（或全库）相关段落；
2. 需要看前后文时，用 open_passage 打开某条 chunk_id 在全书中的位置；
3. 综合证据用中文回答；证据不足就明确说无法从书中确认。
回答末尾用 [chunk_id p.页码] 标出处。"""


@dataclass
class TutorRun:
    """一次 Tutor 运行的可演示结果。"""

    answer: str
    hits: list[dict] = field(default_factory=list)
    steps: list[dict] = field(default_factory=list)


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


def _make_tools(doc_id: str | None, bucket: list[dict]):
    scope = (doc_id or "").strip() or None

    @tool
    def search_book(query: str) -> str:
        """在书库中检索与 query 相关的原文段落。优先用于回答事实题。"""
        q = (query or "").strip()
        if not q:
            return "query 不能为空。"
        with _RETRIEVE_LOCK:
            hits = retrieve(q, k=5, doc_id=scope)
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

    return [search_book, open_passage]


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


def run_tutor(
    problem: str,
    *,
    doc_id: str | None = None,
    history: list[dict] | None = None,
) -> TutorRun:
    """同步跑完一轮 Tutor；供 API 与日后评测共用。"""
    text = (problem or "").strip()
    if not text:
        return TutorRun(answer="请先写一个问题。", hits=[], steps=[])

    bucket: list[dict] = []
    steps: list[dict] = []
    tools = _make_tools(doc_id, bucket)
    # 主线程先把索引暖起来，避免首个 tool 在线程池里撞 Chroma 初始化。
    chunks = load_chunks()
    ensure_indexed(chunks)
    ensure_bm25(chunks)
    graph = create_agent(
        _llm(),
        tools,
        system_prompt=_SYSTEM,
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

    result = graph.invoke({"messages": messages})
    out_msgs = result.get("messages") or []

    for msg in out_msgs:
        if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
            for tc in msg.tool_calls or []:
                steps.append(
                    {
                        "type": "tool_call",
                        "name": tc.get("name"),
                        "args": tc.get("args") or {},
                    }
                )
        elif isinstance(msg, ToolMessage):
            preview = _message_text(msg.content)
            if len(preview) > 220:
                preview = preview[:220] + "…"
            steps.append(
                {
                    "type": "tool_result",
                    "name": getattr(msg, "name", None) or "tool",
                    "preview": preview,
                }
            )

    answer = ""
    for msg in reversed(out_msgs):
        if isinstance(msg, AIMessage) and not getattr(msg, "tool_calls", None):
            answer = _message_text(msg.content).strip()
            if answer:
                break
        if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
            # 最后一条可能同时带 tool_calls；继续往前找纯文本
            continue

    if not answer:
        answer = "Tutor 没有产出可用回答。请换个问法再试。"

    return TutorRun(answer=answer, hits=bucket, steps=steps)
