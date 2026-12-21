"""Opt-in online generation smoke check with fixed evidence, no user documents."""
import re

from eval.date_checks import unsupported_dates


def cases():
    old = "第一封信（八月）。首班渡船清晨六点从北岸出发。"
    new = "第二封信。北岸的栈桥在春汛里坏了。自九月一日起，首班渡船改到南岸，早上七点半开。别照旧信上的时间赶路。"
    log = "九月十八日 07:20 停止检票，二十七人登船。07:30 从南岸出发。"
    yield "change", "九月十八日首班船从哪里出发、几点开、多少人，为什么和旧信不同？请分别给出依据。", [old, new, log], None
    yield "rewrite", "翻译成文言文。", [new], new[5:]
    yield "conflict", "九月十八日当天首班船几点开？能确定吗？", [
        "当天值班日志：九月十八日首班渡船实际07:30从南岸开出。",
        "现场记录：九月十八日同一班首班渡船实际08:00从南岸开出。",
    ], None


def screen(case, answer):
    """Lexical tripwires only. Review the actual answers and citations separately."""
    texts = next(row[2] for row in cases() if row[0] == case)
    if unsupported_dates(answer, texts):
        return False
    half = r"七[点點时時]半|0?7[:：]30"
    required = {
        "change": [half, "南岸", "二十七|27", "春汛", "九月一|9月1"],
        "rewrite": [half, "南岸", "春汛", "九月|9月"],
        "conflict": [half, "08:00|8：00|八[点时]", "无法确定|不能确定|不一致|冲突|矛盾|不能确认"],
    }
    if case == "change" and "这两处说法不一致，建议核对原文" in answer:
        return False
    return all(re.search(pattern, answer) for pattern in required[case])


def main():
    from gateway import chat_once
    from generate import build_prompt

    passed = True
    for name, question, texts, passage in cases():
        hits = [dict(id=f"book_{i}", page=i+1, text=t, doc_id=f"book_{i}.pdf", score=1.0)
                for i, t in enumerate(texts)]
        user, system = build_prompt(hits, question, passage=passage)
        answer = chat_once(user, system)
        ok = screen(name, answer)
        print(name, ok, answer)
        passed &= ok
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
