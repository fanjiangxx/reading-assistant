"""把检索命中拼进提示，交给模型流式生成。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from gateway import chat


def generate(
    hits: list[dict],
    problem: str,
    history: list[dict] | None = None,
    passage: str | None = None,
) -> Iterator[Any]:
    """返回模型流。证据行格式为 [id p.页码] 正文。

    history: 可选，元素含 role/content（user|assistant），用于多轮追问。
    passage: 可选，用户在阅读区框选的原文；作为提问焦点写入提示。
    """
    lines = []
    for hit in hits:
        lines.append(f"[{hit['id']} p.{hit['page']}] {hit['text']}")
    allowed = "、".join(f"[{hit['id']} p.{hit['page']}]" for hit in hits)

    history_block = ""
    if history:
        parts: list[str] = []
        for msg in history:
            role = msg.get("role")
            content = (msg.get("content") or "").strip()
            if not content:
                continue
            label = "用户" if role == "user" else "助手"
            parts.append(f"{label}：{content}")
        if parts:
            history_block = "最近对话：\n" + "\n".join(parts) + "\n\n"

    passage_block = ""
    focus = (passage or "").strip()
    if focus:
        # 过长选段截断，避免撑爆上下文；仍保留首尾便于对齐
        if len(focus) > 1200:
            focus = focus[:900] + "\n…\n" + focus[-200:]
        passage_block = f"用户框选段落：\n{focus}\n\n"

    user = (
        f"{history_block}"
        f"{passage_block}"
        f"问题：{problem}\n\n"
        f"证据：\n" + "\n".join(lines)
    )
    system = (
        "你是读书助手。你只能根据下面给出的证据回答，禁止使用证据以外的知识。"
        "若有「最近对话」，用它理解追问里的指代（如「那它」「营业收入呢」），"
        "但事实仍必须来自本轮证据。"
        "若有「用户框选段落」，那是提问焦点：优先结合证据解释或回答与该段相关的问题，"
        "不要抛开框选去扯无关章节；框选本身不是可标注的出处标签，出处仍只能用证据里的标签。"
        "每条用到的事实后面必须标注出处：原样复制证据行方括号里的标签，"
        "例如证据写成 [某文档.pdf_123 p.45] 就引用 [某文档.pdf_123 p.45]；"
        "禁止自造 [c012 p.50] 这类示例编号，也不要在标签里写解释。"
        "只引用真正支持本轮结论的证据；Top K 是候选，不是必答清单，"
        "不要为了凑数列出与问题无关的段落。"
        f"本轮允许使用的出处只能来自：{allowed}。"
        "若证据中已有与问题直接对应的数字、日期或专有表述，应据此回答并标注出处，"
        "不要因为表述不完整、单位需换算、或证据旁还有其它段落就整句拒答。"
        "仅当证据里完全找不到回答该问题所需的关键事实时，才整句明确拒答，例如："
        "「根据现有知识库证据无法回答。」"
        "拒答时不要编造数字、结论或出处。"
    )
    return chat(user, system)
