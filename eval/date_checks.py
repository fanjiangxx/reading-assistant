"""Screen explicit calendar dates in answers against the supplied excerpts.

A difference requires review. Matching dates alone never establish entailment.
"""
import re

from calendar_dates import dates
from cite_check import CITE_RE
from eval.scoring import resolve_citations
from eval.time_checks import attribution_flags, times


def unsupported_dates(answer, excerpts):
    """Check date membership, keeping year precision if claimed in the answer."""
    known = {(year, md) for text in excerpts for year, md, _ in dates(text) if md}
    return sorted({label for year, md, label in dates(answer)
                   if not any(md == other and (year is None or year == y) for y, other in known)})


def _groups(answer, cited):
    # Bind a claim to its trailing citation group. Unattributed headings and
    # other standalone sentences retain only the answer-wide check.
    matches = list(CITE_RE.finditer(answer))
    start = 0
    for i, tag in enumerate(matches):
        if i + 1 < len(matches) and re.fullmatch(r"[\s、,，]*", answer[tag.end():matches[i + 1].start()]):
            continue
        first = CITE_RE.search(answer, start)
        group = answer[first.start():tag.end()]
        claim = re.split(r"[。！？；\n]", answer[start:first.start()].rstrip("。！？；，,!? \n\t\r　"))[-1]
        start = tag.end()
        refs = resolve_citations(group, cited)
        sources = [cited[r["hit_rank"] - 1].get("text") or "" for r in refs if not r["error"]]
        if sources:
            yield claim, sources


def _rule_candidate(label, sources):
    if not re.fullmatch(r"(?:\d{4}-)?\d{2}-\d{2}", label):
        return False
    for source in sources:
        found = list(dates(source))
        if len(found) != 1 or not found[0][1]:
            continue
        if not re.search(r"(?:日|号)(?:起|开始|生效)|自.{1,18}生效", source):
            continue
        if re.search(r"截至|截止|结束|失效|作废|有效期|至|仅限|暂行|暂停|取消|[天周月年日]内|为期", source):
            continue
        start = found[0][2]
        if len(start) == len(label) and start < label:
            return True
    return False


def fact_review(question, answer, cited):
    """Report review reasons, never treat a query condition as proof of an event."""
    fields = ("unsupported_dates", "question_dates", "rule_dates", "unsupported_times", "attribution_flags")
    flags = {field: set() for field in fields}
    if cited and CITE_RE.search(answer):
        # The same window can appear in several citation groups.
        cited = list({(h.get("id"), h.get("doc_id"), h.get("page"), h.get("text")): h for h in cited}.values())
        sources = [h.get("text") or "" for h in cited]
        asked = {label for _, md, label in dates(question) if md}
        pending = set(unsupported_dates(answer, sources))
        flags["unsupported_times"].update(times(answer).difference(*(times(s) for s in sources)))
        for claim, texts in _groups(answer, cited):
            for label in unsupported_dates(claim, texts):
                pending.discard(label)
                if label not in asked:
                    flags["unsupported_dates"].add(label)
                elif _rule_candidate(label, texts):
                    flags["rule_dates"].add(label)
                else:
                    flags["question_dates"].add(label)
            flags["unsupported_times"].update(times(claim).difference(*(times(t) for t in texts)))
            flags["attribution_flags"].update(attribution_flags(claim, texts))
        flags["unsupported_dates"].update(pending - asked)
        flags["question_dates"].update(pending & asked)
    return {name: sorted(values) for name, values in flags.items()}


def cited_date_gaps(answer, cited):
    return fact_review("", answer, cited)["unsupported_dates"]
