"""按原文区间核对拒答中的独立事实和不确定范围。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from answer_contract import REFUSAL_SENTENCE
from cite_check import CITE_RE
from eval import scoring as sc

Span = tuple[int, int]

_INTENT = re.compile(
    r"不知道|不清楚|不确定|尚不(?:明确|确定)|"
    r"(?:无法|不能|难以|无从|没法|不足以)(?:(?:从|按|依据|根据|基于)[\w ]{1,16}?)?"
    r"(?:确定|判断|判定|断定|知道|清楚|确认|回答|作答|得知|获知|明确|得出|推断|给出|核实)"
)
_LIMIT = re.compile(
    r"(?:资料|材料|信息|证据|数据|记录|报告|文档|原文|书).{0,12}(?:不足|欠缺|缺少|缺失|没有|未|不包含|无(?!法|从))"
    r"|(?:没有|未能|未|缺乏|缺少|无).{0,6}(?:查到|找到|见|说明|记载|提及|披露|列明|提供|数据|依据|证据|信息|记录)"
)
_ABSENT_RECORD = re.compile(
    r"(?:未(?:能)?(?:找到|查到|见|载明|记载|披露|提供)|没有|缺乏|无)(?:相关|关于)?"
    r"(?:盈利|亏损)(?:的)?(?:记录|资料|情况|数据|证据|信息)"
)
_ASSERTION = re.compile(
    r"[-+]?\d+(?:\.\d+)?\s*(?:[%％]|[万亿千元人件台吨])|"
    r"是(?!否)|(?<!因)为|达到|属于|已(?:经|达|有|增|降|停|完成|确认)|实际|等于|增长(?!率)|减少|"
    r"(?<!关于)(?<!对于)(?:盈利|亏损)(?!情况|额|率|原因|数据)"
)
_BOUNDARY = re.compile(
    r"[，,](?!\d{3}(?:\D|$))|[。；;！!？?\n]|但是|然而|同时|以及|并且|但|却|仍|而|且|并|也|还|又"
)
_LEAD = re.compile(r"(?:随后|后|再)?(?:追问|询问|问及|提问)|[：:]")
_ASK = re.compile(r"是否|能否|有没有|有无|是不是")
_COMPARE = re.compile(
    r"(?:为|是|有|达(?:到)?|等于|超过|不?[高低大少小多]于(?:等于)?|不超过|至少|至多)?\s*"
)
_NOMINAL = re.compile(r"的(?:说法|消息|表述|陈述|描述|报道|结论|传闻)")
_TRUTH = re.compile(r"为真|属实|准确|正确|真实|可靠|符合(?:实情|事实|实际情况)")
_EVALUATION = re.compile(r"合理|合规|正确|可行|正常")
_LINK = re.compile(r"与|和|(?P<up>上升|增长|增加|上涨|升|增|涨)?(?:至|到|为)|"
                   r"(?P<down>下降|减少|降低|下跌|降|跌)(?:至|到|为)|变为")
_MODIFIER = re.compile(r"(?:暂时?|目前|因此|尚|故|所以|仍|\s)*")


@dataclass
class _Question:
    span: Span
    topic: Span
    ask: Span
    clear: bool
    proposition: Span | None = None
    nominal: Span | None = None
    truth: Span | None = None
    expression: Span | None = None
    direction: Span | None = None
    intent: Span | None = None


def _endpoint(match: re.Match):
    if len(match[0]) > 1000:
        return 0, None
    return sc._amount(sc._AMOUNT.fullmatch(sc._tokens(match[0])))


def _expressions(text: str):
    amounts = list(sc._QUANTITY.finditer(text))
    i = 0
    while i < len(amounts):
        first = amounts[i]
        i += 1
        relation = re.search(r"(介于|在|从|由)\s*$", text[:first.start()])
        if not relation:
            yield first.span(), None, True
            continue
        second = amounts[i] if i < len(amounts) else None
        link = _LINK.fullmatch(text[first.end():second.start()].strip()) if second else None
        if not link:
            yield (relation.start(), first.end()), None, False
            continue
        i += 1
        end = second.end()
        (a, u), (b, v) = _endpoint(first), _endpoint(second)
        clear = u is not None and u == v
        if relation[1] in ("介于", "在"):
            close = re.match(r"\s*之间", text[end:])
            clear &= close is not None and link[0] in ("与", "和", "到", "至") and a <= b
            end += close.end() if close else 0
        elif link["up"]:
            clear &= a < b
        elif link["down"]:
            clear &= a > b
        else:
            clear &= link[0] in ("到", "至", "变为")
        yield (relation.start(), end), (first.end(), second.start()), clear


def _topic(text: str, end: int) -> Span:
    edges = (m.end() for pattern in (_BOUNDARY, _INTENT, _LEAD, _ASK) for m in pattern.finditer(text, 0, end))
    start = max(edges, default=0)
    for link in re.finditer(r"[与和及]", text[start:end]):
        if _ASK.search(text, 0, start):
            return start + link.end(), end
    return start, end


def _amount_question(text: str, expression: Span, direction: Span | None, clear: bool):
    start, end = expression
    matches = list(_ASK.finditer(text, 0, start))
    direct = matches[-1] if matches else None
    if direct and _COMPARE.fullmatch(text[direct.end():start].strip()):
        topic = _topic(text, direct.start())
        if _ASSERTION.search(text, *topic) or sc._QUANTITY.search(text, *topic):
            topic = direct.start(), direct.start()
            clear = False
        return _Question((topic[0], end), topic, direct.span(), clear, expression=expression, direction=direction)
    nominal = _NOMINAL.match(text, end)
    ask = _ASK.match(text, nominal.end() if nominal else end)
    if not ask:
        return None
    truth = _TRUTH.match(text, ask.end())
    finish = truth.end() if truth else ask.end()
    predicate = re.search(r"(?:为|是|等于|达(?:到)?|不?[高低大少小多]于)?\s*$", text[:start])
    topic = _topic(text, predicate.start())
    if _ASSERTION.search(text, *topic) or sc._QUANTITY.search(text, *topic):
        topic = predicate.start(), predicate.start()
        clear = False
    return _Question(
        (topic[0], finish), topic, ask.span(), clear and bool(truth),
        proposition=(topic[0], end), nominal=nominal.span() if nominal else None,
        truth=(ask.start(), finish), expression=expression, direction=direction,
    )


def _other_question(text: str, ask: re.Match) -> _Question:
    topic = _topic(text, ask.start())
    subject = text[slice(*topic)]
    nominal = _NOMINAL.search(subject)
    truth = _TRUTH.match(text, ask.end())
    if sc._QUANTITY.search(subject) or (_ASSERTION.search(subject) and not (nominal and truth)):
        topic = ask.start(), ask.start()
    if _LIMIT.search(subject):
        topic = ask.start(), ask.start()
    if truth:
        end = truth.end()
    else:
        pred = re.match(r"盈利|亏损|开放|营业|到货|签收|停运|延期|合规|合理", text[ask.end():])
        end = ask.end() + (pred.end() if pred else 0)
    clear = end > ask.end() and not _EVALUATION.match(text, ask.end())
    return _Question((topic[0], end), topic, ask.span(), clear,
                     truth=(ask.start(), end) if truth else None)


def _bridge(gap: str) -> bool:
    """中间插入的限制语必须完整，且只说明证据不足。"""
    for fragment in re.split(r"[，,]", gap):
        part = fragment.strip()
        if _MODIFIER.fullmatch(part):
            continue
        if not re.fullmatch(
            r"(?:现有|相关|所给|给定)?(?:资料|记录|证据|信息|数据|材料)(?:不足|欠缺|缺失|不全|不充分)"
            r"|(?:未能?|没有|未)(?:查到|找到|见|提供)(?:相关|对应|明确)?(?:资料|记录|证据|信息|数据|材料)",
            part,
        ):
            return False
    return True


def _bind(text: str, question: _Question, intent: re.Match) -> None:
    start, end = question.span
    if intent.end() <= start:
        gap = text[intent.end():start]
    elif end <= intent.start():
        gap = text[end:intent.start()]
    else:
        return
    if _bridge(gap):
        question.intent = intent.span()


def _questions(text: str) -> list[_Question]:
    questions = []
    for expression, direction, clear in _expressions(text):
        question = _amount_question(text, expression, direction, clear)
        if question:
            questions.append(question)
    claimed = {q.ask for q in questions}
    questions.extend(_other_question(text, ask) for ask in _ASK.finditer(text) if ask.span() not in claimed)
    questions.sort(key=lambda q: q.span)
    intents = list(_INTENT.finditer(text))
    if len(questions) == len(intents):
        for q, intent in zip(questions, intents, strict=True):
            _bind(text, q, intent)
    return questions


def _remainder(text: str, questions: list[_Question]) -> str:
    chars = list(text)
    for q in questions:
        for start, end in (q.span, q.intent or (0, 0)):
            chars[start:end] = " " * (end - start)
    return "".join(chars)


def _independent_fact(text: str) -> bool:
    if sc._QUANTITY.search(text):
        return True
    return bool(_ASSERTION.search(_ABSENT_RECORD.sub(" ", text)))


def _context(fragment: str) -> bool:
    part = fragment.strip()
    if _MODIFIER.fullmatch(part) or _LIMIT.search(part) or _LEAD.fullmatch(part):
        return True
    return bool(re.match(r"^(?:据|根据|依照|从|按|参考|由于|关于|对于)", part))


def refusal_intent(answer: str) -> sc.Verdict:
    text = CITE_RE.sub(lambda m: " " * len(m[0]), answer)
    if text.strip() == REFUSAL_SENTENCE:
        return True, "refused"
    questions = _questions(text)
    remaining = _remainder(text, questions)
    if _independent_fact(remaining):
        return False, "assertion_in_refusal"
    if questions:
        resolved = all(
            q.clear and q.intent and text[slice(*q.topic)].strip() not in {"其", "该项", "它", "此项"}
            for q in questions
        )
        clear = all(_context(part) for part in _BOUNDARY.split(remaining))
    else:
        resolved = bool(_INTENT.search(text))
        clear = all(_INTENT.search(part) or _context(part) for part in _BOUNDARY.split(text))
    return (True, "refused") if resolved and clear else (None, "refusal_requires_review")
