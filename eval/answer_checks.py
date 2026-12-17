"""Declared answer conditions, separate from document-page matching."""

import re
from fractions import Fraction

from eval import scoring
from eval.tutor_evidence import evidence_ok

_NUMBER = re.compile(r"[+-]?(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?")


def location_status(item, hits):
    if item.get("type") == "refuse" or item.get("gold_pages") == []:
        return "exempt"
    if not isinstance(item.get("gold_pages"), list):
        return "unmeasured"
    return "matched" if evidence_ok(item, hits) else "miss"


def support_status(judge):
    if not judge or "error" in judge or "faithful" not in judge:
        return "unmeasured"
    return "judge_positive" if judge["faithful"] in (1, True) else "judge_negative"


_DENOMINATOR = re.compile(rf"(?:[/／]|每)\s*({scoring._UNIT})")
_FIELDS = ("subject", "period", "metric")


def _denominator(tail):
    if not tail:
        return ""
    if (tail[0], tail[-1]) in {("（", "）"), ("(", ")")}:
        tail = tail[1:-1].strip()
    match = _DENOMINATOR.fullmatch(tail)
    return match[1] if match else None


def _values(body):
    if scoring._HEDGE.search(body) or re.search(scoring._NEGATIVE, body):
        return None
    body = body.strip(" 。!！").removesuffix(".").strip()
    if _NUMBER.fullmatch(body) and len(body) <= 1000:
        return {("", "", ""): (Fraction(body.replace(",", "").replace("，", "")), "")}
    amounts = list(scoring._AMOUNT.finditer(body))
    if not amounts:
        return None
    values = {}
    start = 0
    for i, match in enumerate(amounts):
        if len(match[1]) > 1000:
            return None
        head = body[start:match.start()].strip()
        side = ""
        if i:
            if head in ("/", "／") and len(amounts) == 2:
                head, side = "", "divisor"
            elif head.startswith(("和", "与", "、", ",", "，")):
                head = head[1:].strip()
            else:
                return None
        label = re.sub(scoring._POSITIVE + "$", "", head).strip()
        if _NUMBER.search(label) or len(set(scoring._BASIS.findall(label))) != len(scoring.qualifiers(label)):
            return None
        value, unit = scoring._amount(match)
        start = match.end()
        denominator = _denominator(body[start:].strip()) if i == len(amounts) - 1 else ""
        key = unit, denominator, side
        if denominator is None or key in values:
            return None
        values[key] = value, label
    return values


def _scope_matches(label, item):
    fields = {k: item[k] for k in _FIELDS if item.get(k)}
    if not fields:
        return True
    parsed = scoring._parts(label, item)
    if parsed:
        return all(parsed[k] == value for k, value in fields.items())
    if "subject" not in fields and fields.get("period") and label.startswith(fields["period"]):
        metric = label[len(fields["period"]):].strip()
        return not re.search(scoring._PERIOD, metric) and ("metric" not in fields or metric == fields["metric"])
    return label == "".join(fields.values())


def _compatible_context(gold, answer, item, single, dimension):
    if any(item.get(k) and not scoring._name(item[k]) for k in _FIELDS):
        return False
    if gold:
        return gold == answer and _scope_matches(gold, item)
    if not single:
        return not answer and not any(item.get(k) for k in _FIELDS)
    if answer and any(item.get(k) for k in _FIELDS) and _scope_matches(answer, item):
        return True
    question = scoring._tokens(scoring._name(item.get("question"))).rstrip("？? ")
    query = re.fullmatch(rf"(.+?){scoring._POSITIVE}\s*多少\s*({scoring._UNIT})?", question)
    label = query[1].strip() if query else question
    if query and query[2]:
        requested = scoring._AMOUNT.fullmatch("1" + query[2])
        if scoring._amount(requested)[1] != dimension:
            return False
    if answer:
        return answer == label and _scope_matches(answer, item)
    return _scope_matches(label, item)


def numeric_match(gold, answer, rel=0.01, minimum=0.01, *, unit=None, item=None):
    gold, answer = (scoring._tokens(str(x if x is not None else "").replace("−", "-")) for x in (gold, answer))
    if unit:
        unit = scoring._tokens(str(unit))
        declared = re.match(scoring._UNIT, unit)
        if not declared or _denominator(unit[declared.end():].strip()) is None:
            return None
        if _NUMBER.fullmatch(gold):
            gold += unit
        else:
            amounts = list(scoring._AMOUNT.finditer(gold))
            if len(amounts) != 1 or gold[amounts[0].start(2):].strip(" 。.!！") != unit:
                return None
    expected, actual = _values(gold), _values(answer)
    if not expected or not actual:
        return None
    if expected.keys() != actual.keys():
        if ("", "", "") in expected or ("", "", "") in actual or len(actual) > len(expected):
            return None
        return False
    for key, (value, label) in expected.items():
        other, reply = actual[key]
        if not _compatible_context(label, reply, item or {}, len(expected) == 1, key[0]):
            return None
        if value == other:
            continue
        if value * other <= 0:
            return False
        floor = Fraction(str(minimum)) if key[0] in ("元", "") and not key[1] else 0
        if abs(value - other) > max(abs(value) * Fraction(str(rel)), floor):
            return False
    return True
