"""评测的查询范围、文档页、实际引用及明确数值陈述。"""

from __future__ import annotations

import re
from enum import StrEnum
from fractions import Fraction
from typing import NamedTuple

from cite_check import CITE_RE, strip_cite_note

Verdict = tuple[bool | None, str]
TYPES = ("numeric", "text", "refuse")

class State(StrEnum):
    FAILED = "failed"
    MISSING = "missing"
    REVIEW = "review"
    PASSED = "passed"
    NA = "not_applicable"

class Outcome(NamedTuple):
    state: State
    reason: str

def outcome(part: Verdict) -> Outcome:
    ok, reason = part
    if ok is not None:
        return Outcome(State.PASSED if ok else State.FAILED, reason)
    if reason in ("refusal", "not_applicable", "filtered_type", "filtered_id"):
        return Outcome(State.NA, reason)
    if reason in ("unmeasured", "unknown_type", "backend_error", "gold_out_of_scope") or (
        isinstance(reason, str) and reason.startswith(("missing_", "invalid_"))
    ):
        return Outcome(State.MISSING, reason)
    return Outcome(State.REVIEW, reason)

def status(part: Verdict) -> State:
    return outcome(part).state

def combine(*parts: Verdict) -> Verdict:
    ordered = [outcome(part) for part in parts]
    for state in State:
        for result in ordered:
            if result.state == state:
                return {State.PASSED: True, State.FAILED: False}.get(state), result.reason
    return None, "not_applicable"

def settlement(states) -> dict:
    totals = dict.fromkeys(State, 0)
    for state in states:
        totals[State(state)] += 1
    return {"input_total": sum(totals.values()), **totals}

def _name(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""

def _page(value: object) -> int | None:
    if isinstance(value, int):
        return value if type(value) is int and 0 < value < 10**9 else None
    text = _name(value)
    return int(text) if re.fullmatch(r"[1-9][0-9]{0,8}", text) else None

def _scope(item: dict) -> tuple[list[str], str]:
    explicit = "query_doc_id" in item or "query_doc_ids" in item
    primary = item.get("query_doc_id" if explicit else "doc_id")
    others = item.get("query_doc_ids", item.get("doc_ids"))
    if others is None or others == "":
        others = []
    if isinstance(others, str):
        others = others.split(",")
    if not isinstance(others, list) or any(not _name(v) for v in others):
        return [], "invalid_scope"
    docs = [_name(v) for v in [primary, *others] if _name(v)]
    return list(dict.fromkeys(docs)), "query" if explicit else "doc_id/doc_ids"

def case_metadata(item: dict, dataset_version: str, *, types=None, ids=None, require_question=True) -> dict:
    item = item if isinstance(item, dict) else {}
    kind, question = _name(item.get("type")), _name(item.get("question"))
    identifier = item.get("id")
    reason = None
    if kind not in TYPES:
        reason = "unknown_type" if kind else "missing_type"
    elif types is not None and kind not in types:
        reason = "filtered_type"
    elif ids and str(identifier) not in ids:
        reason = "filtered_id"
    elif require_question and not question:
        reason = "missing_question"
    docs, scope_source = _scope(item)
    source = next((key for key in ("gold_doc_id", "source_doc_id") if key in item), None)
    target = _name(item.get(source)) if source else ""
    legacy = len(docs) == 1 and scope_source != "query" and bool(_name(item.get("doc_id")))
    if not source and legacy and item.get("type") != "refuse":
        target, source = docs[0], "legacy_single_doc"
    targets = item.get("gold_targets")
    if "gold_targets" in item:
        source = "gold_targets"
        target = None
    else:
        targets = [{"doc_id": target, "page": item.get("source_page")}]
    targets = targets if isinstance(targets, list) else []
    return {
        "gold_targets": [
            {"doc_id": _name(t.get("doc_id")), "page": _page(t.get("page", t.get("source_page")))}
            if isinstance(t, dict) else {} for t in targets
        ],
        "id": identifier, "type": kind, "question": question, "input_reason": reason,
        "dataset_version": dataset_version, "doc_version": item.get("doc_version") or "unknown",
        "doc_id": docs[0] if docs else None, "doc_ids": docs,
        "scope_source": scope_source, "gold_source": source,
        "gold_doc_id": target or None, "source_page": _page(item.get("source_page")),
    }

def _hit_error(hit: dict) -> str | None:
    if not isinstance(hit, dict) or not _name(hit.get("doc_id")) or not _page(hit.get("page")):
        return "missing_hit_location"
    if "id" in hit and not _name(hit["id"]):
        return "invalid_hit"
    if "text" in hit and not isinstance(hit["text"], str):
        return "invalid_hit"
    return None

def document_hits(hits: list) -> list[dict]:
    rows = []
    for rank, raw in enumerate(hits, 1):
        hit = raw if isinstance(raw, dict) else {}
        row = {key: _name(hit[key]) for key in ("id", "doc_id") if key in hit}
        row.update(page=_page(hit.get("page")), doc_version=_name(hit.get("doc_version")) or "unknown")
        if "text" in hit:
            row["text"] = hit["text"] if isinstance(hit["text"], str) else None
        if error := _hit_error(row):
            row.update(invalid=error, rank=rank)
        rows.append(row)
    return rows

def location_pair(record: dict) -> tuple[str, int | None]:
    return _name(record.get("doc_id")), _page(record.get("page"))

def target_error(case: dict) -> Verdict | None:
    if case.get("input_reason"):
        return None, case["input_reason"]
    if case["type"] == "refuse":
        return None, "refusal"
    if not case["doc_ids"]:
        return None, "missing_scope"
    pairs = {location_pair(t) for t in case["gold_targets"]}
    if any(doc and doc not in case["doc_ids"] for doc, _ in pairs):
        return False, "gold_out_of_scope"
    if not pairs or any(not doc for doc, _ in pairs):
        return None, "missing_gold_doc"
    if any(not page for _, page in pairs):
        return None, "missing_gold_page"
    return None

def scope_error(case: dict, hits: list[dict] | None) -> Verdict | None:
    if not case["doc_ids"]:
        return None, "missing_scope"
    if hits is None:
        return None, "unmeasured"
    docs = {_name(hit.get("doc_id")) for hit in hits if isinstance(hit, dict)}
    if any(doc and doc not in case["doc_ids"] for doc in docs):
        return False, "out_of_scope"
    for hit in hits:
        if error := _hit_error(hit):
            return None, error
    return None

def evidence_hit(case: dict, hits: list[dict] | None) -> Verdict:
    if case.get("input_reason"):
        return None, case["input_reason"]
    errors = [e for e in (target_error(case), scope_error(case, hits)) if e]
    if case["type"] == "refuse":
        return None, "refusal"
    if errors:
        return combine(*errors)
    pairs = {location_pair(hit) for hit in hits or []}
    if any(not page for _, page in pairs):
        return None, "missing_hit_location"
    if all(location_pair(t) in pairs for t in case["gold_targets"]):
        return True, "matched"
    return False, "wrong_location" if hits else "no_evidence"

def resolve_citations(answer: str, hits: list[dict], trace=...) -> list[dict]:
    tags = trace is ...
    if tags:
        trace = [dict(tag=m.group(), id=m[1], page=m[2]) for m in CITE_RE.finditer(strip_cite_note(answer))]
    citations, partial = [], any(not h.get("id") or not h.get("doc_id") for h in hits)
    for raw in trace if isinstance(trace, list) else []:
        ref = raw if isinstance(raw, dict) else {}
        cid, (doc, page) = _name(ref.get("id")), location_pair(ref)
        matches = [(i, h) for i, h in enumerate(hits, 1)
                   if cid and (h.get("id") == cid or _name(h.get("id")).endswith("_" + cid))]
        rank, hit = matches[0] if len(matches) == 1 else (None, {})
        actual, number = location_pair(hit)
        error = "" if hit else "unknown"
        if len(matches) > 1:
            error = "ambiguous"
        elif partial and cid != hit.get("id"):
            error, rank, hit = "missing_candidates", None, {}
        elif page and number and page != number:
            error = "page_mismatch"
        elif doc and actual and doc != actual:
            error = "document_mismatch"
        elif not cid or not page or (not tags and not doc):
            error = "missing_citation_identity"
        elif partial:
            error, rank, hit = "missing_candidates", None, {}
        citations.append({
            "tag": ref.get("tag") if tags else None, "hit_rank": rank, "error": error,
            "claimed_id": cid, "claimed_doc_id": doc, "claimed_page": page,
            "id": hit.get("id"), "page": hit.get("page"), "doc_id": hit.get("doc_id"),
            "doc_version": hit.get("doc_version") or "unknown",
        })
    return citations

def valid_location(cite: dict, case: dict, incomplete: bool) -> Verdict:
    doc, page = location_pair(cite)
    if case["doc_ids"] and any(d and d not in case["doc_ids"] for d in (doc, cite.get("claimed_doc_id"))):
        return False, "out_of_scope"
    error = cite["error"]
    if not case["doc_ids"] and cite["id"] and cite["id"] != cite.get("claimed_id"):
        return None, "missing_scope"
    if error == "unknown" and incomplete:
        return None, "missing_candidates"
    if error:
        return (None if error.startswith("missing_") else False), error
    return (True, "matched") if doc and page else (None, "missing_hit_location")

def counts(rows: list[dict], key: str) -> dict:
    scored = [row[key] for row in rows if row[key] is not None]
    return {"passed": sum(scored), "scored": len(scored), "unscored": len(rows) - len(scored)}

_SCALE = {"百万": 10**6, "千万": 10**7, "亿": 10**8, "万": 10**4, "千": 1000, "百": 100}
_UNITS = {
    "%": ("ratio", Fraction(1, 100)), "‰": ("ratio", Fraction(1, 1000)), "个百分点": ("point", 1), "基点": ("point", Fraction(1, 100)),
    "吨": ("g", 10**6), "t": ("g", 10**6), "克": ("g", 1), "g": ("g", 1),
    "千克": ("g", 1000), "公斤": ("g", 1000), "kg": ("g", 1000), "mg": ("g", Fraction(1, 1000)),
    "千米": ("m", 1000), "公里": ("m", 1000), "米": ("m", 1), "km": ("m", 1000), "m": ("m", 1),
    "cm": ("m", Fraction(1, 100)), "mm": ("m", Fraction(1, 1000)),
    "千瓦时": ("Wh", 1000), "千瓦": ("W", 1000), "瓦": ("W", 1), "兆瓦": ("W", 10**6),
    "升": ("L", 1), "毫升": ("L", Fraction(1, 1000)), "mL": ("L", Fraction(1, 1000)), "L": ("L", 1),
}
for _base in ("W", "Wh"):
    for _prefix, _factor in {"m": Fraction(1, 1000), "": 1, "k": 1000, "M": 10**6, "G": 10**9}.items():
        _UNITS[_prefix + _base] = (_base, _factor)
_COUNT = r"人次|平方米|立方米|公里|元|件|台|个|人|户|份|辆|股|箱|套|家|次|本|项|张|只|笔|例|枚|批|册|支|名|条|所|座|台次"
_UNIT = r"(?:百万|千万|[百千万亿])?(?:" + "|".join(sorted(_UNITS, key=len, reverse=True)) + "|" + _COUNT + ")"
_AMOUNT = re.compile(r"([+-]?(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?)\s*(" + _UNIT + ")")
_NEGATIVE = r"(?:并不是|不是|并非|不为|非)"
_POSITIVE = r"(?:为|是|等于|达|[:：])?"
_PERIOD = r"(?:[上本下当同前后](?:季度|期|季|月|周|年度)|[去本今上]年|\d{4}年(?:度|[上下]半年|第?[一二三四1-4]季度)?|\d{4}Q[1-4])"
_BASIS = re.compile(r"(?:按)?(未|不|非)?\s*(?:包含|含|包括|计入)(税|运费|利息|手续费)(?:口径)?")
_HEDGE = re.compile(r"可能|大概|估计|猜测|或许|大约|预计|不确定|无法|错误|不实|有误|未证实|存疑|不可信|不能|不得|禁止|不宜|不应|否认|否定|辟谣|谣言|传闻|转述|未经|待核|据称|不成立|不属实|与事实不符|误传|质疑|假设|驳斥|虚假|并非事实|推翻|撤回")

def _amount(match: re.Match) -> tuple[Fraction, str]:
    number, unit = Fraction(match[1].replace(",", "").replace("，", "")), match[2]
    prefix = "" if unit in _UNITS else next((p for p in _SCALE if unit.startswith(p)), "")
    number, unit = number * _SCALE.get(prefix, 1), unit[len(prefix):]
    dimension, factor = _UNITS.get(unit, (unit, 1))
    return number * factor, dimension

def _tokens(text: str) -> str:
    body = re.sub(r"[\s*\x60]+", " ", CITE_RE.sub(" ", strip_cite_note(text))).replace("％", "%").strip()
    return re.sub(r"百分之\s*([+-]?\d+(?:\.\d+)?)", r"\1%", body)

def contains_quantity(text: str) -> bool:
    return _AMOUNT.search(_tokens(text)) is not None

def qualifiers(text: str) -> dict[str, bool]:
    return {key: not neg for neg, key in _BASIS.findall(_tokens(text))}

_TITLE = re.compile(rf"(?:以下为|本段为|根据|据|依据)?(?:{_PERIOD})?(?:经营|营业|运营|财务|业务|统计|报表|档案|数据|记录|年度|月度|归档|摘录|汇总)*"
                    r"(?:概况|概览|摘要|汇总|结果|结论|报告|说明|记录|数据|明细|附表|编号\s*\d+|答)(?:显示|记载|如下)?")
_NOTE = re.compile(r"(?:附件|附录)[\w-]+(?:图|表格)|(?:其余|其他)\w+见(?:附表|附录)")
_FIELD = re.compile(r"(?:([\w-]+?)\s*(?:为|是|[:：])\s*)?([^\W\d_]{1,20})")

_QUANTITY = re.compile(r"百分之\s*[+-]?\d+(?:\.\d+)?|" + _AMOUNT.pattern)

def _parts(head: str, item: dict):
    who, when, field = (_name(item.get(k)) for k in ("subject", "period", "metric"))
    period = rf"(?P<period>{re.escape(when)}|{_PERIOD})" if when else rf"(?P<period>{_PERIOD})"
    metric = re.escape(field) if field else r"金额|数量|比例|占比"
    link = r"\s*的?\s*"
    for name in filter(None, (re.escape(who), r"[\w-]+?")):
        entity = rf"(?P<subject>{name})"
        direct = rf"{entity}{link}{period}{link}(?P<metric>[\w-]+)"
        reverse = rf"{period}{link}{entity}{link}(?P<metric>{metric})"
        match = re.fullmatch(direct, head) or re.fullmatch(reverse, head)
        if match:
            actual = match["subject"]
            return None if who and who != actual and (who in head or actual in who) else match
    return None

def _parse(raw: str, item: dict, start: int) -> dict | None:
    body = re.sub(r"[*\x60]", " ", raw.replace("％", "%"))
    number = _QUANTITY.search(body)
    if number:
        if body[number.end():].strip() or len(number[0]) > 1000:
            return None
        value, dimension = _amount(_AMOUNT.fullmatch(_tokens(number[0])))
        prefix = body[:number.start()].rstrip()
        positive = not re.search(_NEGATIVE + "$", prefix)
        head = re.sub((_POSITIVE if positive else _NEGATIVE) + "$", "", prefix).strip()
        if not head or head[-1].isdigit() or re.search(r"是否|并非|没有|不是|并未|不为", head):
            return None
        span = number.span()
    else:
        match = _FIELD.fullmatch(body)
        if not match or re.search(r"并非|不是|是否|或|不为|以及|暂未", body):
            return None
        head, value = match.groups("")
        positive, dimension, span = True, "text", match.span(2)
    key = _parts(head, item)
    if not key and number:
        return None
    fields = key.groupdict() if key else dict(subject="", period="", metric=head)
    offset = start + body.index(head)
    spans = {k: [offset + key.start(k), offset + key.end(k)] for k in fields} if key else {}
    spans["value"] = [start + span[0], start + span[1]]
    return dict(**fields, value=str(value), dimension=dimension, polarity=positive, spans=spans)

def extract_assertion(item: dict, text: str, wanted: dict | None = None) -> tuple[dict | None, str]:
    """从原文取唯一可判断言，偏移沿用原字符串的字符下标。"""
    body = CITE_RE.sub(lambda m: " " * len(m[0]), strip_cite_note(text))
    if _HEDGE.search(body) or re.search(r"[?？]|是否|能否|有无|未必|并非事实", body):
        return None, "uncertain_claim"
    facts = []
    for sentence in re.finditer(r"[^。；;！!\n]+", body):
        local, basis = [], qualifiers(sentence[0])
        if len(set(_BASIS.findall(sentence[0]))) > len(basis):
            return None, "conflicting_basis"
        for part in re.finditer(r"(?:[^，,]|[,，](?=\d{3}(?:\D|$)))+", sentence[0]):
            raw = part[0].strip()
            if not raw or _BASIS.fullmatch(raw) or _TITLE.fullmatch(raw) or _NOTE.fullmatch(raw):
                continue
            title = _TITLE.match(raw)
            if title and not raw.startswith(_name(item.get("subject")) or " "):
                tail = raw[title.end():]
                if tail.startswith((":", "：")) or title[0].endswith(("显示", "记载", "如下")):
                    raw = tail.lstrip(":： ").strip()
            start = sentence.start() + part.start() + part[0].find(raw)
            correction = re.fullmatch(r"(?:而是|应为|更正为|实际为|是)\s*" + _AMOUNT.pattern, raw)
            if correction and len(local) == 1 and not local[0]["polarity"] and len(correction[1]) <= 1000:
                value, unit = _amount(correction)
                if (str(value), unit) == (local[0]["value"], local[0]["dimension"]):
                    return None, "contradictory_correction"
                local[0].update(value=str(value), dimension=unit, polarity=True)
                local[0]["span"][1] = start + len(raw)
                local[0]["spans"]["value"] = [start + correction.start(1), start + correction.end(2)]
                continue
            fact = _parse(raw, item, start)
            if not fact:
                return None, "unresolved_context"
            local.append(dict(fact, span=[start, start + len(raw)], basis=basis))
        if basis and len(local) != 1:
            return None, "unassigned_basis"
        facts.extend(local)
    if len(facts) > 1 and wanted and all(f["subject"] for f in facts):
        facts = [f for f in facts if f["period"] == wanted["period"] and
                 (f["subject"] in wanted["subject"] or wanted["subject"] in f["subject"])]
    return (facts[0], "extracted") if len(facts) == 1 else (None, "unresolved_claim")

def numeric_grade(item: dict, fact: dict | None, reason: str) -> Verdict:
    subject, period = _name(item.get("subject")), _name(item.get("period"))
    if not subject or not period:
        return None, "missing_subject_or_period"
    if item.get("gold") is None:
        return None, "missing_gold"
    gold = _tokens(str(item["gold"]))
    expected = _AMOUNT.fullmatch(gold + (_name(item.get("unit")) if re.fullmatch(r"[+-]?[\d,，.]+", gold) else ""))
    if not expected or len(expected[1]) > 1000:
        return None, "unsupported_gold_or_unit"
    if not fact:
        return (False if reason == "contradictory_correction" else None), reason
    value, dimension = _amount(expected)
    generic = {"元": "金额", "ratio": "比例|占比", "point": "比例|占比"}.get(dimension, "数量")
    if fact["dimension"] == "text" or not re.fullmatch(re.escape(_name(item.get("metric"))) or generic, fact["metric"]):
        return None, "unresolved_metric"
    if fact["subject"] != subject:
        return False, "wrong_subject"
    if fact["period"] != period:
        return False, "wrong_period"
    if not fact["polarity"]:
        return False, "negative_claim"
    same = (fact["value"], fact["dimension"]) == (str(value), dimension)
    return same, "matched" if same else "wrong_value_or_unit"

def strict_numeric(item: dict, answer: str, *, evidence: bool = False) -> Verdict:
    return numeric_grade(item, *extract_assertion(item, answer))

def compare_assertions(fact, source, reason: str) -> Verdict:
    if not fact or not fact["polarity"]:
        return None, "unclear_assertion"
    if not source or source["metric"] != fact["metric"]:
        return None, reason if not source else "unresolved_metric"
    if not fact["metric"] and source["value"] != fact["value"]:
        return None, "text_requires_review"
    same = all(fact[k] == source[k] for k in ("subject", "period", "polarity", "value", "dimension"))
    return same, "matching_assertion" if same else "conflicting_evidence"
