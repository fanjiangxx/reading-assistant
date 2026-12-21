"""Resolve competing dated records inside an already scoped candidate pool."""
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from calendar_dates import dates, without_dates
from source_identity import key

_EVENT = re.compile(r"(?:首|末|早|晚|夜|中|午|白|第[一二三四五六七八九十\d]+)(?:班|场|轮|批|趟)")
_WORDS = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9]+")
_COMPARE = re.compile(r"对比|比较|前一[天日]|次日|昨天|上一|不同日期|截至|之前|之后|以前|以后|过去|近\d+天|至|[日号](?:起|开始|以来|到|后|前)|期间|月底|[~～—]")
_BACKGROUND = re.compile(r"旧|原定|原先|此前|当时|生效|施行|执行|有效|新规|通知|变更|调整|改为|[日号](?:起|开始)|至|期间")
_LABEL = re.compile(r"(?:[a-z0-9]+|[零〇一二三四五六七八九十百千]+)[\u4e00-\u9fff]")
_HISTORY = re.compile(r"旧|原先|变更|调整|不同|变化|更改")


@dataclass(frozen=True)
class Focus:
    year: int | None
    day: tuple[int, int]
    event: str
    prefix: str
    subject: str
    history: bool
    labels: frozenset[str]
    terms: frozenset[str]


def _terms(text):
    body = _EVENT.sub(" ", without_dates(text))
    return frozenset(w[i:i+2] for w in _WORDS.findall(body) for i in range(len(w) - 1))


def _subject(text, event):
    tail = text.partition(event)[2].lstrip()
    # A short noun following a shift qualifier can distinguish parallel services.
    noun = re.split(r"从|的|在|到|有|共|于|是|为|何|几|多少|几点|出发|实际|[^\u4e00-\u9fff]", tail)[0]
    return noun if 0 < len(noun) <= 4 else ""


def focus(query):
    text = unicodedata.normalize("NFKC", query).lower()
    events = set(_EVENT.findall(text))
    if len(events) != 1 or _COMPARE.search(text):
        return None
    found = list(dates(text))
    if len(found) != 1 or found[0][1] is None:
        return None
    year, day, _ = found[0]
    event = events.pop()
    before = without_dates(text.partition(event)[0]).strip()
    prefix = re.split(r"[，,。？?\s]|请问|查询|关于|查看", before)[-1].removesuffix("的")
    labels = frozenset(_LABEL.findall(_EVENT.sub(" ", without_dates(text))))
    return Focus(year, day, event, prefix, _subject(text, event), bool(_HISTORY.search(text)), labels, _terms(text))


def _signals(target, hit):
    """No inference across different dates, shifts or invisible passage tails."""
    text = unicodedata.normalize("NFKC", hit.get("text") or "").lower().strip()
    events = set(_EVENT.findall(text))
    days = {(y, md) for y, md, _ in dates(text)}
    if len(events) != 1 or len(days) > 1 or hit.get("ambiguous") or len(text) > 360:
        return "neutral", 0
    same = target.event in events
    background = _BACKGROUND.search(text)
    if target.labels:
        labels = set(_LABEL.findall(_EVENT.sub(" ", without_dates(text))))
        if not labels.issuperset(target.labels):
            # Never promote a substring match such as unit 13 for unit 3.
            wrong = any(a[-1] == b[-1] for a in target.labels - labels for b in labels)
            return ("conflict" if wrong and days and not background else "neutral"), 0
    if target.prefix and target.prefix not in text:
        return "neutral", 0
    if target.subject and target.subject not in text.partition(next(iter(events)))[2].lstrip()[:5]:
        return "neutral", 0
    if days and not background:
        year, day = next(iter(days))
        if not day or (target.year and year is None):
            return "neutral", 0
        if not same or target.day != day or (target.year and year != target.year):
            return "conflict", 0
    shared = len(target.terms.intersection(_terms(text)))
    if same and (shared or target.subject or target.prefix):
        if days and not background:
            return "exact", shared
        if target.history and shared and (target.subject or target.prefix):
            return "context", shared
    return "neutral", 0


def select(ranked, k, target, *, protected=None, trace=None):
    """Only replace a conflicting record when its own book has a stronger match."""
    result = ranked[:k]
    if not target or not result:
        return result
    labels = Counter(h.get("id") for h in ranked)
    signals = {key(h): _signals(target, h) for h in ranked if h.get("id") and labels[h["id"]] == 1}
    exact = [h for h in ranked if signals.get(key(h), ("",))[0] == "exact"]
    if not exact:
        return result
    docs = {h["doc_id"] for h in exact}
    slots = [i for i, h in enumerate(result) if h["doc_id"] in docs and key(h) != protected
             and signals.get(key(h), ("",))[0] == "conflict"]
    slots.reverse()
    present = {key(h) for h in result}
    added = 0
    for candidate in sorted(exact, key=lambda h: -signals[key(h)][1]):
        if key(candidate) in present:
            continue
        index = next((i for i in slots if result[i]["doc_id"] == candidate["doc_id"]), None)
        if index is None:
            continue
        result[index] = candidate
        slots.remove(index)
        present.add(key(candidate))
        added += 1

    # A second contradicted record can give way to background when the question asks about a change.
    for h in ranked[k:]:
        if not slots:
            break
        if signals.get(key(h), ("",))[0] == "context" and key(h) not in present:
            result[slots.pop(0)] = h
            present.add(key(h))
            added += 1
    if trace is not None:
        trace["dated_replacements"] = added
    return result


def initial_query(question, query):
    """Restore omitted qualifiers only for an abridged first search, never a new lead."""
    if not question or len(question) > 240 or not focus(question):
        return query
    terms = query.split()
    if terms and all(t in question for t in terms) and (_EVENT.search(query) or list(dates(query))):
        return question
    return query
