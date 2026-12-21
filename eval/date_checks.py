"""Screen explicit calendar dates in answers against the supplied excerpts.

A difference requires review. Matching dates alone never establish entailment.
"""
import re
import unicodedata
from datetime import date

from cite_check import CITE_RE
from eval.scoring import resolve_citations

_DIGITS = "零一二三四五六七八九"
_NUMBERS = {str(i): i for i in range(1, 32)}
for _n in range(1, 32):
    _tens, _units = divmod(_n, 10)
    _cn = (("" if _tens == 1 else _DIGITS[_tens]) + "十" if _tens else "")
    _NUMBERS[_cn + (_DIGITS[_units] if _units else "")] = _n
    _NUMBERS[f"{_n:02}"] = _n
_DATE = re.compile(
    r"(?<![\d零〇一二三四五六七八九十])"
    r"(?:(?P<year>[\d零〇一二三四五六七八九]{4})\s*年\s*)?"
    r"(?P<month>[\d一二三四五六七八九十]{1,3})\s*月\s*"
    r"(?P<day>[\d一二三四五六七八九十]{1,3})\s*(?:日|[号號](?!线|線|车厢|車廂|楼|樓)|(?=当天|当日|[,，。；!?！？]|$))"
    r"|(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)"
)
_YEAR = str.maketrans(_DIGITS + "〇", "01234567890")


def dates(text):
    plain = CITE_RE.sub(" ", unicodedata.normalize("NFKC", text)).replace("**", "")
    for match in _DATE.finditer(plain):
        y, m, d = match.groups()[:3] if match["month"] else match.groups()[3:]
        year = int(y.translate(_YEAR)) if y else None
        month, day = _NUMBERS.get(m, 0), _NUMBERS.get(d, 0)
        try:
            date(2000 if year is None else year, month, day)
        except ValueError:
            yield None, None, match.group()
        else:
            yield year, (month, day), f"{year:04d}-{month:02d}-{day:02d}" if y else f"{month:02d}-{day:02d}"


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
