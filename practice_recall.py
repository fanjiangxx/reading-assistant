"""Keep the topic visible while reserving source values for after recall."""

import re
from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher
from unicodedata import normalize

from source_identity import unique_start


def _compact(value: str) -> str:
    return "".join(c for c in normalize("NFKC", value).casefold() if c.isalnum())


def _cells(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"[|｜\t]", line.strip(" |｜\t"))]


def units(text: str) -> list[str]:
    parts = re.split(r"(?<=[。！？!?])|(?<=\.)(?=\s|$)|[\r\n]+", text)
    return [p.strip() for p in parts if p.strip()]


def source_units(text: str) -> list[str]:
    return [
        unit for unit in units(text)
        if 4 <= len(unit) <= 220 and not unit.endswith(("，", ",", "；", ";", "：", ":", "…", "..."))
        and any(c.isalnum() for c in unit) and unique_start(text, unit) is not None
    ]


@dataclass(frozen=True)
class _Row:
    cells: list[str]
    explicit: bool
    numbers: int

    @property
    def width(self) -> int:
        return len(self.cells)

    @property
    def label(self) -> str:
        return self.cells[0] if self.cells else ""

    @property
    def layout(self) -> tuple[int, bool, bool] | None:
        if not (self.explicit or self.numbers >= 2) or not any(c.isalnum() for c in self.label):
            return None
        return self.width, self.explicit, bool(self.numbers)

    def could_be_header_for(self, data: "_Row") -> bool:
        return not self.numbers and self.width == data.width and self.explicit == data.explicit


_NUMBER = re.compile(r"[-+−]?\d+(?:[,，]\d{3})*(?:\.\d+)?[%％]?")


def _numeric_key(value: str) -> tuple[Decimal, bool]:
    value = normalize("NFKC", value).replace(",", "").replace("−", "-")
    return Decimal(value.removesuffix("%")), value.endswith("%")


def _row(line: str) -> _Row:
    cells = _cells(line)
    explicit = len(cells) > 1
    if not explicit:
        cells = line.split()
    numbers = sum(bool(re.fullmatch(r"[-+−]?\d[\d,.，]*[%％]?", c)) for c in cells[1:])
    return _Row(cells, explicit, numbers)


def row_mismatch(text: str, target: str, question: str) -> bool:
    """Only reject a unique, explicit reference to another row of the same table."""
    selected = _row(target)
    layout = selected.layout
    if not layout or selected.label in question:
        return False
    lines = [line.strip() for line in text.splitlines()]
    if target not in lines:
        return False
    start = lines.index(target)
    end = start + 1
    rows = [_row(line) for line in lines]
    while start and rows[start - 1].layout == layout:
        start -= 1
    while end < len(rows) and rows[end].layout == layout:
        end += 1
    labels = [row.label for row in rows[start:end]]
    matches = [label for label in labels if label in question]
    if len(matches) != 1 or sum(c.isalnum() for c in matches[0]) < 2:
        return False
    other = matches[0]
    # The first text row or preceding column headings can reuse a row name.
    if not selected.numbers and other == labels[0]:
        return False
    while start and rows[start - 1].could_be_header_for(selected):
        start -= 1
    return sum(other in line for line in lines[start:end]) == 1


def number_only(value: str) -> bool:
    return any(c.isdigit() for c in value) and not any(c.isalpha() for c in value)


def numeric_row(line: str) -> bool:
    row = _row(line)
    return row.numbers > 0 and row.layout is not None


def _separator(line: str) -> bool:
    return all(re.fullmatch(r":?-{3,}:?", c) for c in _cells(line))


def _block(text: str, target: str) -> list[_Row]:
    lines = [line.strip() for line in text.splitlines()]
    if target not in lines:
        return []
    rows = [_row(line) for line in lines]
    start = lines.index(target)
    stop = start + 1
    while start and rows[start - 1].numbers:
        start -= 1
    while stop < len(rows) and rows[stop].numbers:
        stop += 1
    head = start - 1
    if head >= 0 and _separator(lines[head]):
        if rows[head].width != rows[start].width:
            return []
        head -= 1
    if head < 0 or not rows[head].could_be_header_for(rows[start]):
        return []
    if (head and rows[head - 1].width > 1) or (stop < len(rows) and rows[stop].width > 1):
        return []
    return [rows[head], *rows[start:stop]]


@dataclass(frozen=True)
class TablePoint:
    label: str
    subjects: tuple[str, ...]
    values: dict[str, str]

    @classmethod
    def locate(cls, text: str, target: str, question: str):
        block = _block(text, target)
        if not block:
            return None
        header, *data = block
        if any(r.layout != data[0].layout or r.numbers != header.width - 1 for r in data):
            return None
        if any(not _NUMBER.fullmatch(cell) for row in data for cell in row.cells[1:]):
            return None
        names = tuple(row.label for row in data)
        for labels in (header.cells, names):
            keys = [_compact(label) for label in labels]
            if not all(keys) or len(set(keys)) != len(keys):
                return None
        selected = _row(target)
        if len(names) > 1 and [name for name in names if name in question] != [selected.label]:
            return None
        return cls(selected.label, names, dict(zip(header.cells[1:], selected.cells[1:], strict=True)))

    def columns(self, phrase: str) -> list[str]:
        pattern = "|".join(re.escape(name) for name in sorted(self.values, key=len, reverse=True))
        return list(dict.fromkeys(re.findall(pattern, phrase)))

    def rewrite(self, question: str, hint: str) -> tuple[str, str] | None:
        subjects = [s for s in self.subjects if s in question]
        columns = self.columns(question)
        if subjects != [self.label] or not 1 <= len(columns) <= 2:
            return None
        if not all(s.strip() and len(s) <= 91 for s in (question, hint)):
            return None
        if not all(re.fullmatch(r"[\w ，,。.%％、（()）“”‘’？?：:\-]+", s) for s in (question, hint)):
            return None
        labels = "和".join(f"“{name}”" for name in columns)
        each = "各" if len(columns) == 2 else ""
        return (f"“{self.label}”这一行，{labels}{each}是多少？",
                "先想想列名指的是哪个对象或条件？")

    def _assignments(self, explanation: str) -> dict[str, str] | None:
        pairs = {}
        for part in re.split(r"[，；;。\n]", explanation):
            names = self.columns(part)
            numbers = _NUMBER.findall(part)
            if not names or not numbers:
                continue
            if len(numbers) != 1 or len(names) != 1 or names[0] in pairs:
                return None
            pairs[names[0]] = numbers[0]
        return pairs

    def inconsistent(self, question: str, claim: str, kind: str) -> bool:
        columns = self.columns(question)
        mentioned = self.columns(claim)
        if columns and mentioned and not set(columns).intersection(mentioned):
            return True
        if not _NUMBER.search(claim):
            return False
        pairs = self._assignments(claim)
        if not pairs:
            return True
        bound = pairs.keys() & set(columns)
        differs = False
        for key in bound:
            expected, percent = _numeric_key(self.values[key])
            given, as_percent = _numeric_key(pairs[key])
            if percent != as_percent:
                return True
            differs |= expected != given
        return not differs if kind == "conflict" else differs or len(bound) != len(columns)

    def guidance(self, question: str, answer: str) -> str:
        columns = self.columns(question)
        if len(columns) == 1:
            pairs = self._assignments(answer)
            if pairs and columns[0] in pairs:
                number = _numeric_key(pairs[columns[0]])
                matches = [name for name, v in self.values.items() if _numeric_key(v) == number]
                if len(matches) == 1 and matches[0] != columns[0]:
                    columns.extend(matches)
        if not 1 <= len(columns) <= 2:
            return f"请在“{self.label}”这一行找到题目所问的列，把列名和数值配对再讲一次。"
        facts = "，".join(f"“{name}”对应 {self.values[name]}" for name in columns)
        step = ("再讲一次，把两个数各自描述的对象或条件说清楚，比较时说明用哪一个作参照。"
                if len(columns) == 2 else "请连着列名再讲一次，说明这个数描述谁。如果涉及比较，拿什么作参照？")
        return f"看“{self.label}”这一行，{facts}。{step}"


def evidence(material: dict, *, question: bool) -> dict[str, str]:
    """Only the current selection supplies text. IDs are local to this request."""
    text = material["text"]
    available = source_units(text)
    rows = {line for line in units(text) if _row(line).numbers >= 2}
    preferred = [line for line in available if line in rows] if rows else available
    targets = {material.get("criterion"), material.get("companion")}
    if not question:
        # Legacy cards may predate the preference for numeric rows.
        preferred = preferred + [line for line in available if line in targets and line not in preferred]
    return {f"E{i}": line for i, line in enumerate(preferred, 1) if question or line in targets}


@dataclass(frozen=True)
class Focus:
    topic: str
    values: list[str]
    named_value: bool = False
    headers: str = ""

    @classmethod
    def from_source(cls, text: str, criterion: str):
        cells = _cells(criterion)
        if len(cells) > 1:
            headings = _cells(text.strip().splitlines()[0])
            header = " ".join(headings) if len(headings) == len(cells) and headings != cells else ""
            return cls(cells[0], cells[1:], named_value=True, headers=header)
        clauses = re.split(r"[，,；;：:]", criterion.rstrip("。.!！"))
        # Keep a leading title intact when separating the subject from a value or location.
        title, close, rest = clauses[0].partition("》")
        if title.startswith("《") and close:
            if len(clauses) == 1:
                return cls(title + close, [rest])
            return cls(clauses[0], clauses[1:])
        head = re.split(r"(?<=.{2})[是为在]", clauses[0], maxsplit=1)
        if len(head) == 2:
            return cls(head[0].strip(), [head[1], *clauses[1:]], named_value=True)
        if len(clauses) == 1:
            return cls("", clauses)
        return cls(clauses[0].strip(), clauses[1:])

    def copies_value(self, prompt: str) -> bool:
        wording = _compact(prompt)
        labels = {_compact(self.topic), *map(_compact, self.headers.split())}
        for field in self.values:
            value = _compact(field)
            if not value:
                continue
            if value in wording:
                return True
            for pos, _, size in SequenceMatcher(None, value, wording, autojunk=False).get_matching_blocks():
                if size < 2:
                    continue
                phrase = value[pos:pos + size]
                if any(phrase in label for label in labels):
                    continue
                boundary = pos + size == len(value) or (pos == 0 and self.named_value)
                embedded = (pos > 0 or bool(self.topic)) and (size >= 3 or any(c.isnumeric() for c in phrase))
                if boundary or embedded:
                    return True
        return False

    def reframe(self, question: str, hint: str) -> tuple[str, str] | None:
        if self.copies_value(question):
            if not self.topic or len(_compact(self.topic)) > 8:
                return None
            question = (f"表中关于{self.topic}列出了哪些信息？" if self.headers
                        else f"{self.topic}，原文是怎样说明的？")
        elif not self.copies_value(hint):
            return question, hint
        hint = ("沿着对应的那一行，应该核对哪些列？" if self.headers
                else "先想想题目里的情境，要留意哪些具体条件？")
        if self.copies_value(question) or self.copies_value(hint):
            return None
        return question, hint


class Rejected(Exception):
    def __init__(self, reason: str, outcome: str = "unverified"):
        self.reason = reason
        self.outcome = outcome


def _open_question(value: str, text: str, criterion: str, field: str):
    if not re.fullmatch(r"[^。！!？?：:；;\n\r<>]{5,90}[？?]", value):
        raise Rejected(field + "_format")
    if re.search(r"\d|答案|是否|对吗|是不是|正确|错误|因为|因此|所以|胜过|优于|更好|更差", value):
        raise Rejected(field + "_leak")
    if not re.search(r"什么|哪|怎么|怎样|如何|为何|为什么|何时|何种|何处|多少|几", value):
        raise Rejected(field + "_format")
    clean = re.sub(r"\W", "", value)
    source = re.sub(r"\W", "", text)
    if (criterion.strip() in value or source in clean
            or any(clean[i:i + 9] in source for i in range(len(clean) - 8))):
        raise Rejected(field + "_leak")


def prompts_for(result: dict, text: str, target: str) -> tuple[str, str]:
    question, hint = result["question"], result["hint"]
    if row_mismatch(text, target, question) or row_mismatch(text, target, hint):
        raise Rejected("row_mismatch")
    point = TablePoint.locate(text, target, question) if numeric_row(target) else None
    focus = Focus.from_source(text, target)
    try:
        _open_question(question, text, result["criterion"], "question")
        _open_question(hint, text, result["criterion"], "hint")
    except Rejected:
        replacement = point.rewrite(question, hint) if point else None
        if not replacement:
            raise
    else:
        replacement = focus.reframe(question, hint)
        if not replacement:
            raise Rejected("question_leak" if focus.copies_value(question) else "hint_leak")
    if replacement != (question, hint):
        for field, value in zip(("question", "hint"), replacement, strict=True):
            _open_question(value, text, target, field)
            if focus.copies_value(value):
                raise Rejected(field + "_leak")
    return replacement
