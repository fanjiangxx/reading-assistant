"""Screen explicit calendar dates in answers against the supplied excerpts.

A difference requires review. Matching dates alone never establish entailment.
"""
import re

from calendar_dates import dates
from cite_check import CITE_RE
from eval.scoring import resolve_citations


def unsupported_dates(answer, excerpts):
    """Check date membership, keeping year precision if claimed in the answer."""
    known = {(year, md) for text in excerpts for year, md, _ in dates(text) if md}
    return sorted({label for year, md, label in dates(answer)
                   if not any(md == other and (year is None or year == y) for y, other in known)})


def cited_date_gaps(answer, cited):
    if not CITE_RE.search(answer) or not cited:
        return []
    gaps = set(unsupported_dates(answer, [h.get("text") or "" for h in cited]))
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
            gaps.update(unsupported_dates(claim, sources))
    return sorted(gaps)
