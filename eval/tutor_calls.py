"""Shared call evidence for the two Tutor evaluation runners."""

from dataclasses import dataclass
from time import perf_counter

from tutor_budget import CallLog, TutorFailure, TutorOutputLimit


@dataclass(frozen=True)
class ToolReport:
    log: CallLog | None = None
    legacy_requests: list[str] | None = None
    finish_reason: str | None = None
    elapsed_ms: float | None = None
    windows: list[dict] | None = None

    @property
    def tools(self) -> list[str] | None:
        return self.log.executions if self.log is not None else self.legacy_requests

    def fields(self) -> dict:
        log = self.log
        source = "requests" if self.legacy_requests else "unknown"
        return {
            "finish_reason": self.finish_reason,
            "elapsed_ms": self.elapsed_ms,
            **measurements(log),
            "tools": self.tools,
            "tools_source": "executions" if log is not None else source,
            "model_calls": log.model_calls if log is not None else None,
            "final_context": log.final_context if log is not None else None,
            "tool_requests": log.requests if log is not None else self.legacy_requests,
            "tool_executions": log.executions if log is not None else None,
            "tool_results": log.results if log is not None else None,
        }

    def summary(self) -> str:
        log = self.log
        if log is None:
            count = len(self.legacy_requests) if self.legacy_requests else "unknown"
            return f"models=unknown requests={count} tools=unknown results=unknown"
        return (
            f"models={log.model_calls} requests={len(log.requests)} "
            f"tools={len(log.executions)} results={len(log.results)}"
        )


def run_case(runner, question: str, **kwargs) -> tuple[str, str, list[dict], ToolReport]:
    started = perf_counter()

    def elapsed():
        return round((perf_counter() - started) * 1000, 1)

    try:
        run = runner(question, **kwargs)
    except TutorOutputLimit as exc:
        return "length", exc.partial, [], ToolReport(exc.calls, finish_reason="length", elapsed_ms=elapsed())
    except TutorFailure as exc:
        return exc.status, "", [], ToolReport(exc.calls, elapsed_ms=elapsed())
    except Exception:
        return "error", "", [], ToolReport(elapsed_ms=elapsed())

    log = getattr(run, "calls", None)
    requests = None
    if log is None:
        requests = [
            step["name"] for step in getattr(run, "steps", None) or []
            if (step.get("step_type") or step.get("type")) == "tool_call" and step.get("name")
        ] or None
    reason = getattr(run, "finish_reason", None)
    status = "length" if reason == "length" else "ok"
    return status, run.answer or "", run.hits or [], ToolReport(log, requests, reason, elapsed(), getattr(run, "windows", None))


def measurements(log: CallLog | None) -> dict:
    """Only publish totals when every model call returned a complete usage report."""
    if log is None:
        return {"searches": None, "usage": None, "first_answer_ms": None}
    reports = [r for r in log.usage if r is not None]
    complete = bool(log.model_calls) and len(reports) == len(log.usage) == log.model_calls
    counts = {key: sum(r[key] for r in reports) for key in ("input_tokens", "output_tokens")}
    return {
        "searches": log.searches,
        "first_answer_ms": log.first_answer_ms,
        "usage": {
            "complete": complete, "reported_calls": len(reports),
            "reported_tokens": counts,
            "total_tokens": sum(counts.values()) if complete else None,
        },
    }
