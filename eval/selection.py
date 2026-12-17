"""Select a nonempty set before starting an evaluation or opening its output."""


def select_cases(rows: list[dict], ids: str = "", limit: int = 0) -> list[dict]:
    requested = [part.strip() for part in ids.split(",")] if ids else []
    wanted = set(requested)
    if limit < 0 or "" in wanted or len(requested) != len(wanted):
        return []
    selected = []
    seen = set()
    for row in rows:
        key = str(row["id"]).strip() if isinstance(row, dict) and row.get("id") is not None else ""
        if wanted and key not in wanted:
            continue
        if not key or key in seen:
            return []
        selected.append(row)
        seen.add(key)
    if not wanted <= seen:
        return []
    return selected[:limit] if limit else selected
