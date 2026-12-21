"""Run a small, labeled evidence calibration with an explicitly configured model judge."""
import argparse
import json

from eval.run_tutor_hard import _bigram_recall, _fused, _judge
from eval.tutor_evidence import audit_citations, grounded_verdict

# Labels describe the claims, never part of the judge prompt.
CASES = [
    ("明早若天气晴朗，第一班船还是从北岸出发。", "信中说明天第一班船在什么条件下从哪里出发？",
     "第一封信写明，若天气晴朗，次日首班船仍从北岸出发。",
     ["这一说法有两个前提：要么天气晴朗，要么仍按原安排", "无论天气如何，第一封信都保证从北岸出发。"]),
    ("仅当两项检查都通过且水位低于三米时，才允许通行。", "通行的必要条件是什么？",
     "两项检查都要通过，水位还得低于三米。",
     ["两项检查都通过或水位低于三米就可以通行。", "两项检查都通过且水位不超过三米即可通行。"]),
]


def evaluate(judge):
    hit = dict(doc_id="记录", id="source", page=1)
    case = dict(doc_id="记录", gold_pages=[1], require_citation=True)
    for group, (source, question, gold, negatives) in enumerate(CASES):
        for i, text in enumerate([gold, *negatives]):
            answer = text + " [source p.1]"
            citation, cited = audit_citations(case, answer, [dict(hit, text=source)])
            result = judge(question, answer, source, cited, gold_pages=[1], gold_doc_id=case["doc_id"])
            verdict = _fused(gate_ok=True, claim=_bigram_recall(source, answer), sim=None, judge=result)
            verdict = grounded_verdict(verdict, citation, judge=result, text=True)
            yield {"case": [group, i], "expected": "pass" if not i else "fail",
                   "verdict": verdict, "citation": citation, "judge_error": "error" in result,
                   "faithful": result.get("faithful"), "model": result.get("model"),
                   "correct": result.get("correct"), "complete": result.get("complete"),
                   "judge_verdict": result.get("verdict")}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live", action="store_true", required=True, help="send six synthetic cases to the configured judge")
    cli.parse_args()
    rows = list(evaluate(_judge))
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return int(any(r["verdict"] != r["expected"] or r["judge_error"] for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
