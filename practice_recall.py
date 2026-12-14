"""Keep the topic visible while reserving source values for after recall."""

import re
from dataclasses import dataclass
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


def _data_row(unit: str) -> bool:
    cells = _cells(unit)
    if len(cells) == 1:
        cells = unit.split()
    return sum(bool(re.fullmatch(r"[-+−]?\d[\d,.，]*[%％]?", c)) for c in cells[1:]) >= 2


def evidence(material: dict, *, question: bool) -> dict[str, str]:
    """Only the current selection supplies text. IDs are local to this request."""
    text = material["text"]
    available = source_units(text)
    rows = {line for line in units(text) if _data_row(line)}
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
