"""Normalize explicit calendar dates without inferring missing years."""
import re
import unicodedata
from datetime import date

from cite_check import CITE_RE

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


def without_dates(text):
    """Remove full dates only, retaining identifiers such as numbered equipment."""
    return _DATE.sub(" ", text)
