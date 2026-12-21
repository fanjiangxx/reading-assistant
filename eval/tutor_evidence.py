"""Match any allowed Tutor page within the target document."""

from cite_check import CITE_RE
from eval.refusal import refusal_intent
from eval.scoring import location_pair, resolve_citations


def gold_locations(doc_id: str | None, pages: list[int | str] | None) -> set[tuple[str, int]]:
    targets = set()
    for page in pages or []:
        doc, number = location_pair({"doc_id": doc_id, "page": page})
        if doc and number is not None:
            targets.add((doc, number))
    return targets


def evidence_ok(item: dict, hits: list[dict]) -> bool:
    pages = item.get("gold_pages")
    if item.get("type") == "refuse" or not pages:
        return True
    targets = gold_locations(item.get("doc_id"), pages)
    return any(location_pair(hit) in targets for hit in hits)


def audit_citations(item: dict, answer: str, hits: list[dict], windows=None) -> tuple[str, list[dict]]:
    # Older page-only runs lack chunk identities. Preserve the location check,
    # without upgrading an unverifiable reference into a matched citation.
    if (windows is None and not item.get("require_citation") and item.get("type") == "text"
            and item.get("gold_pages") and hits and all(not h.get("id") and not h.get("ambiguous") for h in hits)):
        pages = {location_pair(h) for h in hits}
        doc = item.get("doc_id")
        refs = resolve_citations(answer, hits)
        targets = gold_locations(doc, item["gold_pages"])
        if doc and refs and all(name == doc for name, _ in pages) and all(
            ref["claimed_id"].startswith(doc + "_") and (doc, ref["claimed_page"]) in pages & targets
            for ref in refs
        ):
            return "unmeasured", []
    status, cited = _resolve(item, answer, hits)
    if windows is None or status not in {"matched", "unmeasured", "exempt"}:
        return status, cited
    shown = [dict(h, text=h.get("provided_text", h.get("text"))) for h in windows
             if h.get("provided", True) and (h.get("provided_text", h.get("text")) or "").strip()]
    visible, excerpts = _resolve(item, answer, shown)
    if visible == "unknown":
        return "not_shown", []
    if visible != status:
        return visible, []
    return visible, excerpts


def excerpt_check(item, cited, windows):
    """Mechanical check for explicit keywords, never a semantic support verdict."""
    if windows is None or not item.get("require_citation") or not (
        item.get("must_include") or item.get("must_include_any")
    ):
        return "unmeasured"
    text = " ".join(h.get("text") or "" for h in cited)
    return "matched" if keywords_ok(item, text) else "missing"


def judge_context(hits, doc_id, pages):
    gold = gold_locations(doc_id, pages)
    ordered = sorted(hits, key=lambda h: location_pair(h) not in gold)
    return [dict(h, text=(h.get("text") or "")[:1400 if location_pair(h) in gold else 320])
            for h in ordered[:6]]


def _resolve(item: dict, answer: str, hits: list[dict]) -> tuple[str, list[dict]]:
    """Resolve answer references independently of retrieval recall (one-book Tutor cases)."""
    exempt = item.get("type") == "refuse" or item.get("gold_pages") == []
    refs = resolve_citations(answer, hits)
    if not refs:
        if exempt:
            return "exempt", hits
        return ("missing" if item.get("require_citation") else "unmeasured"), hits
    ranks = set()
    for ref in refs:
        if ref["error"]:
            return ref["error"], []
        if hits[ref["hit_rank"] - 1].get("ambiguous"):
            return "ambiguous", []
        if item.get("doc_id") and ref["doc_id"] != item.get("doc_id"):
            return "wrong_document", []
        ranks.add(ref["hit_rank"])
    cited = [hit for rank, hit in enumerate(hits, 1) if rank in ranks]
    if exempt or not item.get("gold_pages"):
        return "unmeasured", cited
    return ("matched" if evidence_ok(item, cited) else "wrong_page"), cited


def grounded_verdict(verdict, citation, *, judge, text):
    if citation not in {"matched", "unmeasured", "exempt"}:
        return "fail"
    if verdict == "pass" and ((text and not judge) or (judge and "error" in judge)):
        return "review"
    return verdict


def refused(answer: str) -> bool:
    text = CITE_RE.sub("", answer).strip(" 。！!\n")
    return text in {"无法回答", "不能回答", "无法确认"} or refusal_intent(text)[0] is True


def judge_result(data: dict, model: str) -> dict:
    fields = ("correct", "faithful", "complete")
    if not isinstance(data, dict) or any(type(data.get(k)) not in (bool, int) or data[k] not in (0, 1) for k in fields):
        return {"error": "评审字段缺失或格式错误"}
    if "verdict" not in data:
        data["verdict"] = "pass" if all(data[k] for k in fields) else "review"
    if data["verdict"] not in ("pass", "review", "fail"):
        return {"error": "评审结论不可识别"}
    return dict(data, model=model)


def report_hits(hits, limit):
    return [{
        "id": h.get("id"), "doc_id": h.get("doc_id"), "page": h.get("page"),
        "text": (h.get("text") or "")[:limit], "ambiguous": bool(h.get("ambiguous")),
    } for h in hits]


def _norm(text: str) -> str:
    s = (text or "").replace("**", "").replace("`", "")
    s = s.replace(" ", "").replace("\u3000", "").replace("\n", "")
    return s


def keywords_ok(item: dict, answer: str) -> bool:
    a = _norm(CITE_RE.sub("", answer))
    required = item.get("must_include") or []
    alternatives = item.get("must_include_any") or []
    if not a.strip() or not (required or alternatives):
        return False
    if not all(_norm(k).strip() and _norm(k) in a for k in required):
        return False
    return all(any(_norm(k).strip() and _norm(k) in a for k in group) for group in alternatives)
