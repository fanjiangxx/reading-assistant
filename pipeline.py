"""问答编排：先检索，再生成。评测与命令行共用这一层。

切片 4：若问句命中成本构成表临时规则（行名+同比/金额），走抽表/计算，不调用大模型心算。
多轮：可选 history；检索经 Query Rewrite（失败则拼接回退）；生成仍用用户原文 + 最近对话。
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import closing
from typing import TYPE_CHECKING

import expand_hits
from active_corpus import binding
from active_corpus import current as current_corpus
from answer_contract import REFUSAL_SENTENCE
from cite_check import apply_cite_guard
from expand_hits import expand_hits_prev_page, expand_hits_same_page
from generate import generate
from query_rewrite import rewrite_for_retrieve
from retrieve import near_miss_hits, retrieve
from table_calc import cost_table_answer, is_cost_table_question

if TYPE_CHECKING:
    from model_transport import RequestModel

# 检索无命中（或全被距离门槛丢掉）时的统一拒答文案；网页/CLI/评测同源。
REFUSE_NO_HIT = REFUSAL_SENTENCE

logger = logging.getLogger(__name__)


def _try_table_answer(
    problem: str, doc_id: str | None, doc_ids: list[str] | None, passage: str | None
) -> tuple[list[dict], str] | None:
    """Only an unbound, single-document question may consult a local PDF."""
    if binding() or (passage or "").strip():
        return None
    if doc_ids:
        names = set(doc_ids)
        if len(names) != 1 or (doc_id and doc_id not in names):
            return None
        doc_id = names.pop()
    try:
        if not is_cost_table_question(problem, doc_id=doc_id):
            return None
        return cost_table_answer(problem, doc_id)
    except ValueError:
        return None
    except Exception:
        logger.warning("成本表不可用，回退检索")
        return None


def _with_cite_guard(
    answer: str,
    hits: list[dict],
    *,
    hit_ok: bool,
    retrieve_query: str = "",
    rewrite_method: str = "",
) -> dict:
    """答完后校验出处；返回 run_once 统一字段。"""
    fixed, report = apply_cite_guard(answer, hits)
    return {
        "hit_ok": hit_ok,
        "answer": fixed,
        "hits": hits,
        "cite_ok": bool(report["ok"]),
        "cite_count": int(report["cite_count"]),
        "unknown_cites": list(report["unknown_cites"]),
        "page_mismatches": list(report.get("page_mismatches") or []),
        "retrieve_query": retrieve_query,
        "rewrite_method": rewrite_method,
    }


def _iter_pieces(
    hits: list[dict],
    problem: str,
    history: list[dict] | None = None,
    passage: str | None = None,
    connection: RequestModel | None = None,
) -> Iterator[tuple[str, str]]:
    """从已取到的 hits 流式吐出 (think_piece, answer_piece)；保证与 generate 同源。"""
    response = generate(hits, problem, history=history, passage=passage, connection=connection)
    yield from response_pieces(response)


def response_pieces(response) -> Iterator[tuple[str, str]]:
    from gateway import delta_text

    with closing(response):
        for chunk in response:
            if not chunk.choices:
                continue
            think_piece, answer_piece = delta_text(chunk.choices[0].delta)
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
    connection: RequestModel | None = None,
) -> Iterator[tuple[bool, str, str]]:
    if not hits:
        yield False, "", ""
        return
    if corpus := current_corpus():
        corpus.verify()
    pieces = _iter_pieces(
        hits, problem, history=history, passage=passage, connection=connection
    )
    with closing(pieces):
        for think_piece, answer_piece in pieces:
            yield True, think_piece, answer_piece


def run_once(
    problem: str,
    history: list[dict] | None = None,
    doc_id: str | None = None,
    passage: str | None = None,
    doc_ids: list[str] | None = None,
) -> dict:
    """一次问答：hit_ok / answer / hits 同源。

    评测归因用这个，不要先 ask 再另调一次 retrieve。
    成本构成表演示题走抽表/计算；其它题仍是 retrieve + generate。
    doc_ids 优先，其次为单书 doc_id，不传则检索全库。
    passage 非空则框选段落参与检索拼接与生成提示。
    返回键：hit_ok、answer、hits、cite_ok、cite_count、unknown_cites、
    retrieve_query、rewrite_method。
    """
    table = _try_table_answer(problem, doc_id, doc_ids, passage)
    if table is not None:
        hits, answer = table
        return _with_cite_guard(
            answer, hits, hit_ok=True, retrieve_query=problem, rewrite_method="table"
        )

    chunks = expand_hits.load_chunks() if history and binding() else None
    retrieve_query, method = rewrite_for_retrieve(
        problem, history=history, passage=passage
    )
    hits = expand_hits_prev_page(
        expand_hits_same_page(retrieve(retrieve_query, doc_id=doc_id, doc_ids=doc_ids), chunks=chunks),
        retrieve_query,
    )
    if not hits:
        return {
            "hit_ok": False,
            "answer": REFUSE_NO_HIT,
            "hits": [],
            "cite_ok": True,
            "cite_count": 0,
            "unknown_cites": [],
            "retrieve_query": retrieve_query,
            "rewrite_method": method,
        }
    parts: list[str] = []
    for _think, answer_piece in _iter_pieces(
        hits, problem, history=history, passage=passage
    ):
        if answer_piece:
            parts.append(answer_piece)
    return _with_cite_guard(
        "".join(parts),
        hits,
        hit_ok=True,
        retrieve_query=retrieve_query,
        rewrite_method=method,
    )


def begin_ask(
    problem: str,
    history: list[dict] | None = None,
    doc_id: str | None = None,
    passage: str | None = None,
    doc_ids: list[str] | None = None,
    connection: RequestModel | None = None,
) -> tuple[list[dict], Iterator[tuple[bool, str, str]], dict]:
    """返回命中、同一轮的流、检索元信息。网页要用命中画原文，不要再取第二次。

    成本构成表题：hits 来自表格证据句，stream 直接吐抽表/计算回答。
    其它问题：Query Rewrite（或回退）后 retrieve 一次，再 generate 流式。
    doc_ids 非空表示"范围 = 这几本"（本书 + @ 进来的书），优先于 doc_id。
    第三项 meta：retrieve_query / rewrite_method / near_miss。
    """
    table = _try_table_answer(problem, doc_id, doc_ids, passage)
    if table is not None:
        hits, answer = table
        meta = {"retrieve_query": problem, "rewrite_method": "table"}
        return hits, _stream_fixed_answer(answer), meta

    chunks = expand_hits.load_chunks() if history and binding() else None
    retrieve_query, method = rewrite_for_retrieve(
        problem, history=history, passage=passage, connection=connection
    )
    meta = {"retrieve_query": retrieve_query, "rewrite_method": method}
    meta["retrieved"] = retrieve(retrieve_query, doc_id=doc_id, doc_ids=doc_ids)
    hits = expand_hits_prev_page(
        expand_hits_same_page(meta["retrieved"], chunks=chunks),
        retrieve_query,
    )
    if not hits:
        # 拒答时附带"范围里最接近的段落"，让用户有个换词/换书的抓手。
        meta["near_miss"] = near_miss_hits(
            retrieve_query, doc_id=doc_id, doc_ids=doc_ids
        )
    if corpus := current_corpus():
        corpus.verify()
    return hits, _stream(hits, problem, history=history, passage=passage, connection=connection), meta


def ask(
    problem: str,
    history: list[dict] | None = None,
    doc_id: str | None = None,
    passage: str | None = None,
    doc_ids: list[str] | None = None,
) -> Iterator[tuple[bool, str, str]]:
    """流式问答。每一圈是 (hit_ok, think_piece, answer_piece)。

    hit_ok 为假时只交出一圈空片段，调用方应拒答且不再调模型。
    """
    _hits, stream, _meta = begin_ask(
        problem, history=history, doc_id=doc_id, passage=passage, doc_ids=doc_ids
    )
    yield from stream
