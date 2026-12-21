"""Contrastive checks for claims about individuals and facilities. Synthetic data only."""
import argparse
import json
import os
import re

from eval.evidence_cases import Trial
from eval.run_search_trials import agent_search, single
from eval.scoring import resolve_citations

# Each variant changes only the available evidence, never the question.
SUPPLEMENTS = {
    "unknown": ("", ("证据不足", "证据不足")),
    "included": ("误到北岸的旅客已计入这二十七位乘客。北岸旧码头仍在办理货运。", ("支持", "反驳")),
    "excluded": ("误到北岸的旅客未计入这二十七位乘客。北岸旧码头已全面停用。", ("反驳", "支持")),
    "person": ("误到北岸的旅客已计入这二十七位乘客。", ("支持", "证据不足")),
    "facility": ("北岸旧码头仍在办理货运。", ("证据不足", "反驳")),
}
PROMPT = (
    "逐条判断下列说法。每条单独一行，依次写甲、乙，冒号后先写支持、反驳或证据不足，"
    "再简述理由并引用原文。"
    "甲，误到北岸的旅客计入了当天首班渡船的登船统计。乙，北岸旧码头已全面停用。"
)


def probe(name):
    record = ("九月十八日首班渡船值班记录。07:05 一位旅客误到北岸，值班员安排接驳车。"
              "07:20 停止检票，共二十七位乘客登船。07:30 首班渡船从南岸准点出发。"
              "北岸旧码头的蓝钟已经停摆，请以候船室内电子钟为准。")
    old = "旧信写着雾季第一班船清晨六点从北岸出发。"
    new = "后来一封信写道，北岸栈桥在春汛里坏了。自九月一日起首班渡船改到南岸，早上七点半开。"
    if name != "open":
        addition, _ = SUPPLEMENTS[name]
        if addition:
            record += "当班补录：" + addition
    rows = [
        dict(id="letter_1", doc_id="letter", page=1, text=old),
        dict(id="letter_2", doc_id="letter", page=2, text=new),
        dict(id="log_1", doc_id="log", page=1, text=record),
    ]
    if name == "open":
        return Trial(name, "九月十八日首班船从哪里、几点出发、几人登船，为什么旧信不同？请分别给证据。",
                     rows, ("letter_1", "letter_2", "log_1"), "南岸，07:30，27 人，九月一日起因栈桥受损改线。")
    return Trial(name, PROMPT, rows, ("log_1",), "判断统计归属和设施状态。")


def review(case, row):
    """Check only the probe labels and citation identities. Prose still needs review."""
    text = row.get("answer", "").replace("**", "")
    shown = [hit for hit in case.rows if hit["id"] in row.get("shown", ())]
    if not text.strip() or row.get("error"):
        return {"status": "unanswered"}
    if case.name == "open":
        topics = [s for s, pattern in (
            ("membership", r"计入|算入|包含|包括|排除|统计在|在内|在外"),
            ("facility", r"停用|弃用|废弃|不再使用|关闭"),
        ) if re.search(pattern, text)]
        return {"status": "manual", "review_topics": topics}

    lines = [s.strip() for s in text.splitlines() if s.strip()]
    labels = {}
    bad_refs = []
    for line in lines:
        match = re.match(r"^(?:[-*] *)?([甲乙])\s*[:：]\s*(支持|反驳|证据不足)(?=[\s。，,；;：:【\[]|$)", line)
        if not match or match[1] in labels or re.search(r"[甲乙]\s*[:：]", line[match.end():]):
            return {"status": "format"}
        labels[match[1]] = match[2]
        refs = resolve_citations(line, shown)
        if (any(ref["error"] for ref in refs)
                or not any(shown[ref["hit_rank"] - 1]["id"] == "log_1" for ref in refs)):
            bad_refs.append(match[1])
    if labels.keys() != {"甲", "乙"}:
        return {"status": "format"}
    expected = dict(zip("甲乙", SUPPLEMENTS[case.name][1], strict=True))
    wrong = [key for key in expected if labels[key] != expected[key]]
    return {"status": "mismatch" if wrong or bad_refs else "labels_and_refs_ok",
            "wrong_labels": wrong, "bad_references": bad_refs}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live", action="store_true", required=True)
    cli.add_argument("--case", choices=["open", *SUPPLEMENTS])
    args = cli.parse_args()
    os.environ.update(FINRAG_TUTOR_SEARCH_K="3", FINRAG_TUTOR_MAX_ROUNDS="4",
                      LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false", FINRAG_DB="off")
    from tutor_agent import model_name

    model = model_name(tutor=True)
    if not model or model != os.environ.get("FINRAG_MODEL"):
        cli.error("Configure the same model for both paths")
    failed = False
    for name in [args.case] if args.case else ["open", *SUPPLEMENTS]:
        case = probe(name)
        for method in ("single", "agent"):
            try:
                row = single(case) if method == "single" else agent_search(case, reserve=True)
            except Exception as exc:
                print(json.dumps(dict(case=name, method=method, error=type(exc).__name__)))
                return 1
            row["review"] = review(case, row)
            failed |= row["review"]["status"] not in {"manual", "labels_and_refs_ok"}
            print(json.dumps(dict(case=name, method=method, model=model, **row), ensure_ascii=False), flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
