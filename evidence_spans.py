"""Map Markdown blocks and citation-bearing prose back to the unrendered answer."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline, backtick, escape, image, link

from cite_check import CITE_RE

_BLOCKS = MarkdownIt("commonmark", {"html": False}).enable("table").disable("inline")
_INLINE = MarkdownIt("zero")
_LITERAL = {"`": backtick, "\\": escape, "[": link, "!": image}
_MATH = re.compile(r"\$\$.+?\$\$|\$(?!\s)[^$\n]+?(?<!\s)\$(?!\d)|\\\(.+?\\\)|\\\[.+?\\\]", re.S)
_PAIRS = dict(zip("「『“‘《〈«（(【\"", "」』”’》〉»）)】\"", strict=True))
_END = re.compile(
    r"(?:[。！？；!?;]|\.(?=\s|$|\0)|(?<=\0)[，,](?![ \t]*\0))"
    r"(?:[ \t]*[。！？；!?;.\0]|[、，,](?=[ \t]*\0)|(?<=\0)[，,]|[*_~]+(?=[ \t]*\0))*"
)
_LIST = re.compile(r"^(?:\s*>\s*)*\s*\d{1,9}[.)](?=\s)")


def _literal(state: StateInline, silent: bool) -> bool:
    if silent:
        return False
    start = state.pos
    char = state.src[start]
    math = _MATH.match(state.src, start) if char in "$\\" else None
    if math:
        state.pos = math.end()
    else:
        rule = _LITERAL.get(char)
        if not rule or not rule(state, True):
            return False
    state.env["spans"].append((start, state.pos, bool(math)))
    return True


_INLINE.inline.ruler.before("text", "literal", _literal)


def _visible(raw: str) -> str:
    # Only the matching view is masked. Source offsets always index the original.
    spans = []
    _INLINE.inline.parse(raw, _INLINE, {"spans": spans}, [])
    chars = list(raw)
    for start, end, math in spans:
        for i in range(start, end):
            if chars[i] not in "\r\n":
                chars[i] = "\ufffc" if math else " "
    return "".join(chars)


def _boundaries(text: str) -> Iterator[int]:
    view = list(CITE_RE.sub(lambda m: "\0" * len(m[0]), text))
    if marker := _LIST.match(text):
        view[marker.end() - 1] = " "
    stack = []
    for i, char in enumerate(view):
        if stack and stack[-1][0] == char:
            _, first = stack.pop()
            if not stack:
                terminal = view[i - 1] in "。！？!?."
                view[first:i + 1] = " " * (i + 1 - first)
                if terminal and text[i + 1:].lstrip().startswith(("[", "［")):
                    view[i] = "。"
        elif char in _PAIRS:
            stack.append((_PAIRS[char], i))
    for match in _END.finditer("".join(view)):
        yield match.end()
    yield len(text)


@dataclass(frozen=True)
class Span:
    start: int
    text: str
    visible: str
    row: bool

    def prose(self, pos: int) -> str:
        part = self.visible
        if self.row:
            left = part.rfind("|", 0, pos) + 1
            right = part.find("|", pos)
            part = part[left:right if right >= 0 else len(part)]
        return CITE_RE.sub(" ", part)


_SOURCE_TITLE = re.compile(r"(?:来源|出处|资料来源|参考资料|参考来源|引用|参考文献|sources?|references?)", re.I)


def _source_list(line: str) -> bool:
    if not CITE_RE.search(line):
        return False
    title = re.sub(r"[\s*_#>.,，、;；:：。/|\\-]", "", CITE_RE.sub("", line))
    return bool(_SOURCE_TITLE.fullmatch(title))


def _split(raw: str, base: int, row: bool) -> Iterator[Span]:
    visible = _visible(raw)
    for line in re.finditer(r"[^\r\n]+", raw):
        offset = line.start()
        view = visible[offset:line.end()]
        if not row and _source_list(view):
            continue
        previous = 0
        for end in ([len(view)] if row else _boundaries(view)):
            start = previous
            previous = end
            part = view[start:end]
            if not re.search(r"[^\W_]|\ufffc", _LIST.sub("", CITE_RE.sub("", part))):
                continue
            chunk = raw[offset + start:offset + end]
            start += len(chunk) - len(chunk.lstrip())
            text = chunk.strip()
            yield Span(base + offset + start, text, view[start:start + len(text)], row)


def claim_spans(answer: str) -> Iterator[Span]:
    lines = [0, *(m.end() for m in re.finditer(r"\r\n?|\n", answer)), len(answer)]
    seen = 0
    header = False
    for token in _BLOCKS.parse(answer):
        if token.type in ("thead_open", "thead_close"):
            header = token.type == "thead_open"
        if token.type not in ("tr_open", "inline") or not token.map:
            continue
        first, last = token.map
        if first < seen:
            continue
        seen = last
        raw = answer[lines[first]:lines[last]]
        if header and not CITE_RE.search(raw):
            continue
        yield from _split(raw, lines[first], token.type == "tr_open")
