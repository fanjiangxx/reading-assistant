"""问答编排：先检索，再生成。评测与命令行共用这一层。

切片 4：若问句命中成本构成表临时规则（行名+同比/金额），走抽表/计算，不调用大模型心算。
"""

from __future__ import annotations

from collections.abc import Iterator

from generate import generate
from retrieve import retrieve
from table_calc import is_cost_table_question, cost_table_answer

# 检索无命中（或全被距离门槛丢掉）时的统一拒答文案；网页/CLI/评测同源。
REFUSE_NO_HIT = "知识库中没有足够证据，拒绝回答。"


def _iter_pieces(hits: list[dict], problem: str) -> Iterator[tuple[str, str]]:
    """从已取到的 hits 流式吐出 (think_piece, answer_piece)；保证与 generate 同源。"""
    response = generate(hits, problem)
    for chunk in response:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        think_piece = delta.reasoning_content
        answer_piece = delta.content
        # if 变量: 会跳过 None 和空串 ''。is not None 时 '' 也会 yield 一次，入口白跑。
        if think_piece:
            yield think_piece, ""
        if answer_piece:
            yield "", answer_piece


def _stream_fixed_answer(answer: str) -> Iterator[tuple[bool, str, str]]:
    """表格计算路径：没有模型思考流，整段回答一次交出。"""
    yield True, "", answer


def _stream(hits: list[dict], problem: str) -> Iterator[tuple[bool, str, str]]:
    if not hits:
        yield False, "", ""
        return
    for think_piece, answer_piece in _iter_pieces(hits, problem):
        if think_piece:
            yield True, think_piece, ""
        if answer_piece:
            yield True, "", answer_piece


def run_once(problem: str) -> dict:
    """一次问答：hit_ok / answer / hits 同源。

    评测归因用这个，不要先 ask 再另调一次 retrieve。
    成本构成表演示题走抽表/计算；其它题仍是 retrieve + generate。
    返回键：hit_ok (bool)、answer (str)、hits (list)。
    """
    if is_cost_table_question(problem):
        hits, answer = cost_table_answer(problem)
        return {"hit_ok": True, "answer": answer, "hits": hits}

    hits = retrieve(problem)
    if not hits:
        return {"hit_ok": False, "answer": REFUSE_NO_HIT, "hits": []}
    parts: list[str] = []
    for _think, answer_piece in _iter_pieces(hits, problem):
        if answer_piece:
            parts.append(answer_piece)
    return {"hit_ok": True, "answer": "".join(parts), "hits": hits}


def begin_ask(problem: str) -> tuple[list[dict], Iterator[tuple[bool, str, str]]]:
    """返回命中和同一轮的流。网页要用命中画原文，不要再取第二次。

    成本构成表题：hits 来自表格证据句，stream 直接吐抽表/计算回答。
    其它问题：仍 retrieve 一次，再 generate 流式。
    """
    if is_cost_table_question(problem):
        hits, answer = cost_table_answer(problem)
        return hits, _stream_fixed_answer(answer)

    hits = retrieve(problem)
    return hits, _stream(hits, problem)


def ask(problem: str) -> Iterator[tuple[bool, str, str]]:
    """流式问答。每一圈是 (hit_ok, think_piece, answer_piece)。

    hit_ok 为假时只交出一圈空片段，调用方应拒答且不再调模型。
    """
    _hits, stream = begin_ask(problem)
    yield from stream
