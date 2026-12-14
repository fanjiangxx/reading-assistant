"""Shared call evidence for the two Tutor evaluation runners."""

from dataclasses import dataclass

from tutor_budget import CallLog, TutorFailure, TutorOutputLimit


@dataclass(frozen=True)
class ToolReport:
    log: CallLog | None = None
    legacy_requests: list[str] | None = None
    finish_reason: str | None = None

    @property
    def tools(self) -> list[str] | None:
        return self.log.executions if self.log is not None else self.legacy_requests

    def fields(self) -> dict:
        log = self.log
        source = "requests" if self.legacy_requests else "unknown"
        return {
            "finish_reason": self.finish_reason,
            "tools": self.tools,
            "tools_source": "executions" if log is not None else source,
            "model_calls": log.model_calls if log is not None else None,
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
    try:
        run = runner(question, **kwargs)
    except TutorOutputLimit as exc:
        return "length", exc.partial, [], ToolReport(exc.calls, finish_reason="length")
    except TutorFailure as exc:
        return exc.status, "", [], ToolReport(exc.calls)
    except Exception:
        return "error", "", [], ToolReport()

    log = getattr(run, "calls", None)
    requests = None
    if log is None:
        requests = [
            step["name"] for step in getattr(run, "steps", None) or []
            if (step.get("step_type") or step.get("type")) == "tool_call" and step.get("name")
        ] or None
    reason = getattr(run, "finish_reason", None)
    status = "length" if reason == "length" else "ok"
    return status, run.answer or "", run.hits or [], ToolReport(log, requests, reason)
