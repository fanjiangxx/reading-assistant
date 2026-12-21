"""Paired, synthetic retrieval experiments. Only --live calls a configured model."""
import argparse
import json
import os
from time import perf_counter
from unittest.mock import patch

from answer_contract import OutputLimitError
from eval.date_checks import fact_review
from eval.evidence_cases import attribution_trial, trials
from eval.evidence_ranking import K, coverage, lexical, scope, search_once
from eval.scoring import resolve_citations
from eval.tutor_calls import ToolReport
from tutor_budget import TutorBudget, TutorFailure, TutorOutputLimit, has_tool_markup
from tutor_evidence import TutorEvidence


def audit(case, answer, shown, steps):
    """Measure evidence coverage separately from factual correctness."""
    refs = resolve_citations(answer, shown)
    cited = [shown[r["hit_rank"] - 1] for r in refs if not r["error"]]
    ids = list(dict.fromkeys(h["id"] for h in cited))
    return dict(
        searches=steps,
        shown=[h["id"] for h in shown],
        cited=ids,
        first_coverage=coverage(case, steps[0] if steps else []),
        visible_coverage=coverage(case, [h["id"] for h in shown]),
        cited_coverage=coverage(case, ids),
        citation_errors=[r["error"] for r in refs if r["error"]],
        **fact_review(case.question, answer, cited),
    )


def output_error(answer, first):
    if not answer.strip() or first is None:
        return "empty"
    if has_tool_markup(answer):
        return "tool_markup"
    return None


def single(case, *, history=None):
    import metrics
    from gateway import chat, delta_text
    from generate import build_prompt

    metrics.reset()
    start = perf_counter()
    shown = search_once(case, lexical(case.rows))
    user, system = build_prompt(shown, case.question, history=history)
    first = None
    parts = []
    error = None
    try:
        for chunk in chat(user, system):
            if chunk.choices:
                text = delta_text(chunk.choices[0].delta)[1]
                if first is None and text.strip():
                    first = round((perf_counter() - start) * 1000, 1)
                parts.append(text)
    except OutputLimitError:
        error = "length"
    elapsed = round((perf_counter() - start) * 1000, 1)
    meta = metrics.snapshot()["llm"]
    answer = "".join(parts)
    error = error or output_error(answer, first)
    row = dict(first_ms=first if not error else None, elapsed_ms=elapsed, calls=meta["calls"],
               tokens=meta["total_tokens"] if meta["calls"] == meta["usage_reported"] == 1 else None,
               **audit(case, answer if not error else "", shown, [[h["id"] for h in shown]]))
    return dict(row, error=error, cited_coverage=None) if error else dict(row, answer=answer)


def agent_search(case, reserve=False, *, history=None):
    import tutor_agent as agent

    steps = []
    docs = scope(case.rows)
    tools = agent._make_tools
    trace = None

    def readonly(*args, **kwargs):
        return [tool for tool in tools(*args, **kwargs) if tool.name == "search_book"]

    class Trace(TutorEvidence):
        def __init__(self, *args, **kwargs):
            nonlocal trace
            super().__init__(*args, **kwargs)
            trace = self

        def track(self, name, result, hits, limit=None, **kwargs):
            steps.append([h["id"] for h in hits])
            return super().track(name, result, hits, limit, **kwargs)

    class Baseline(TutorBudget):
        def wrap_model_call(self, request, handler):
            self.evidence = None
            return super().wrap_model_call(request, handler)

    with patch.multiple(agent, load_chunks=lambda: case.rows, retrieve=lexical(case.rows),
                        ensure_indexed=lambda rows: None, ensure_bm25=lambda rows: None,
                        TutorEvidence=Trace, TutorBudget=TutorBudget if reserve else Baseline, _make_tools=readonly):
        start = perf_counter()
        try:
            event = next(e for e in agent.stream_tutor(case.question, doc_id=docs[0], doc_ids=docs, history=history)
                         if e["type"] == "end")
            stats = ToolReport(event["calls"]).fields()
            error = "length" if event.get("finish_reason") == "length" else None
            answer = event["answer"]
            error = error or output_error(answer, stats["first_answer_ms"])
        except (TutorFailure, TutorOutputLimit) as exc:
            stats = ToolReport(exc.calls).fields()
            error, answer = ("length" if isinstance(exc, TutorOutputLimit) else exc.status), ""
        elapsed = round((perf_counter() - start) * 1000, 1)
        shown = trace.windows() if trace else []
        shown = [dict(h, text=h.get("provided_text", h["text"])) for h in shown]
        row = dict(first_ms=stats["first_answer_ms"] if not error else None, elapsed_ms=elapsed,
                   calls=stats["model_calls"], tokens=stats["usage"]["total_tokens"],
                   reserved=bool(stats["final_context"]), final_context=stats["final_context"],
                   **audit(case, answer if not error else "", shown, steps))
        if error:
            return dict(row, error=error, cited_coverage=None)
        return dict(row, answer=answer)


def plan(repeats, reserve_only=False, *, attribution=False, budget_pair=False):
    pair = ("agent", "reserved") if budget_pair else ("single", "agent")
    for i in range(repeats):
        for n, case in enumerate([attribution_trial()] if attribution else trials()):
            order = pair if (n + i) % 2 == 0 else pair[::-1]
            for method in (("reserved",) if reserve_only else order):
                yield i + 1, case, method


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live", action="store_true", required=True)
    cli.add_argument("--repeats", type=int, choices=(1, 2, 3), default=1)
    cli.add_argument("--case", choices=[case.name for case in trials()] + ['attribution'])
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--reserve-only", action="store_true", help="use the final search answer policy")
    mode.add_argument("--budget-pair", action="store_true", help="compare baseline and final search answer policy")
    args = cli.parse_args()
    os.environ.update(FINRAG_TUTOR_SEARCH_K=str(K), FINRAG_TUTOR_MAX_ROUNDS="4",
                      LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false", FINRAG_DB="off")
    from tutor_agent import model_name

    model = model_name(tutor=True)
    if not model or model != os.environ.get("FINRAG_MODEL"):
        cli.error("Configure the same model for both paths")
    failed = False
    runs = plan(args.repeats, args.reserve_only, attribution=args.case == "attribution", budget_pair=args.budget_pair)
    for repeat, case, method in runs:
        if args.case and args.case != case.name:
            continue
        row = dict(case=case.name, repeat=repeat, mode=method, model=model, k=K, required=case.required)
        try:
            row.update(single(case) if method == "single" else agent_search(case, reserve=method == "reserved"))
        except Exception as exc:
            row["error"] = type(exc).__name__
        failed |= "error" in row
        print(json.dumps(row, ensure_ascii=False), flush=True)
        if row.get("error") not in (None, "tool_limit", "model_limit", "tool_markup", "length", "empty"):
            break
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
