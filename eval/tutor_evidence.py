"""Match any allowed Tutor page within the target document."""

from eval.scoring import location_pair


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
