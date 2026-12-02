"""问答编排：先检索，再生成。评测与命令行共用这一层。

切片 4：若问句命中成本构成表临时规则（行名+同比/金额），走抽表/计算，不调用大模型心算。
多轮：可选 history；检索用「上一条用户问 + 本问」拼接，生成带最近对话。
"""

from __future__ import annotations

from collections.abc import Iterator

from cite_check import apply_cite_guard
from generate import generate
from retrieve import retrieve
from session_store import last_user_question
from table_calc import is_cost_table_question, cost_table_answer

# 检索无命中（或全被距离门槛丢掉）时的统一拒答文案；网页/CLI/评测同源。
REFUSE_NO_HIT = "知识库中没有足够证据，拒绝回答。"


def _with_cite_guard(answer: str, hits: list[dict], *, hit_ok: bool) -> dict:
    """答完后校验出处；返回 run_once 统一字段。"""
    fixed, report = apply_cite_guard(answer, hits)
    return {
        "hit_ok": hit_ok,
        "answer": fixed,
        "hits": hits,
        "cite_ok": bool(report["ok"]),
        "cite_count": int(report["cite_count"]),
        "unknown_cites": list(report["unknown_cites"]),
    }


def _retrieve_query(
    problem: str,
    history: list[dict] | None,
    passage: str | None = None,
) -> str:
    """有上轮用户问时拼进检索；有框选时再拼选段前缀，帮助命中同一段落附近。"""
    prev = last_user_question(history or [])
    parts: list[str] = []
    focus = (passage or "").strip()
    if focus:
        parts.append(focus[:400])
    if prev:
        parts.append(prev)
    parts.append(problem)
    return " ".join(parts)


def _iter_pieces(
    hits: list[dict],
    problem: str,
    history: list[dict] | None = None,
    passage: str | None = None,
) -> Iterator[tuple[str, str]]:
    """从已取到的 hits 流式吐出 (think_piece, answer_piece)；保证与 generate 同源。"""
    response = generate(hits, problem, history=history, passage=passage)
    for chunk in response:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        think_piece = delta.reasoning_content
        answer_piece = delta.content
        if think_piece:
            yield think_piece, ""
        if answer_piece:
            yield "", answer_piece


def _stream_fixed_answer(answer: str) -> Iterator[tuple[bool, str, str]]:
    """表格计算路径：没有模型思考流，整段回答一次交出。"""
    yield True, "", answer


def _stream(
    hits: list[dict],
    problem: str,
    history: list[dict] | None = None,
    passage: str | None = None,
) -> Iterator[tuple[bool, str, str]]:
    if not hits:
        yield False, "", ""
        return
    for think_piece, answer_piece in _iter_pieces(
        hits, problem, history=history, passage=passage
    ):
        if think_piece:
            yield True, think_piece, ""
        if answer_piece:
            yield True, "", answer_piece


def run_once(
    problem: str,
    history: list[dict] | None = None,
    doc_id: str | None = None,
    passage: str | None = None,
) -> dict:
    """一次问答：hit_ok / answer / hits 同源。

    评测归因用这个，不要先 ask 再另调一次 retrieve。
    成本构成表演示题走抽表/计算；其它题仍是 retrieve + generate。
    doc_id 非空则只检索该书（评测默认不传=全库）。
    passage 非空则框选段落参与检索拼接与生成提示。
    返回键：hit_ok、answer、hits、cite_ok、cite_count、unknown_cites。
    """
    if is_cost_table_question(problem):
        hits, answer = cost_table_answer(problem)
        return _with_cite_guard(answer, hits, hit_ok=True)

    hits = retrieve(
        _retrieve_query(problem, history, passage=passage),
        doc_id=doc_id,
    )
    if not hits:
        return {
            "hit_ok": False,
            "answer": REFUSE_NO_HIT,
            "hits": [],
            "cite_ok": True,
            "cite_count": 0,
            "unknown_cites": [],
        }
    parts: list[str] = []
    for _think, answer_piece in _iter_pieces(
        hits, problem, history=history, passage=passage
    ):
        if answer_piece:
            parts.append(answer_piece)
    return _with_cite_guard("".join(parts), hits, hit_ok=True)


def begin_ask(
    problem: str,
    history: list[dict] | None = None,
    doc_id: str | None = None,
    passage: str | None = None,
) -> tuple[list[dict], Iterator[tuple[bool, str, str]]]:
    """返回命中和同一轮的流。网页要用命中画原文，不要再取第二次。

    成本构成表题：hits 来自表格证据句，stream 直接吐抽表/计算回答。
    其它问题：仍 retrieve 一次，再 generate 流式。
    doc_id 非空则只检索该书；passage 为阅读区框选。
    """
    if is_cost_table_question(problem):
        hits, answer = cost_table_answer(problem)
        return hits, _stream_fixed_answer(answer)

    hits = retrieve(
        _retrieve_query(problem, history, passage=passage),
        doc_id=doc_id,
    )
    return hits, _stream(hits, problem, history=history, passage=passage)


def ask(
    problem: str,
    history: list[dict] | None = None,
    doc_id: str | None = None,
    passage: str | None = None,
) -> Iterator[tuple[bool, str, str]]:
    """流式问答。每一圈是 (hit_ok, think_piece, answer_piece)。

    hit_ok 为假时只交出一圈空片段，调用方应拒答且不再调模型。
    """
    _hits, stream = begin_ask(
        problem, history=history, doc_id=doc_id, passage=passage
    )
    yield from stream
