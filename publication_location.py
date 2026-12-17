from page_coordinates import checked_position
from source_identity import digest, unique_start

_SECTION_SEP = "\n\n"


class MissingTarget(KeyError):
    """The selected chapter or passage is absent in a decoded version."""


def published_location(name, units, chunks, cid):
    matches = [c for c in chunks if c["id"] == cid and c["doc_id"] == name]
    if not matches:
        raise MissingTarget(cid)
    if len(matches) != 1:
        raise KeyError(cid)
    hit, = matches
    base = 0
    loc = None
    for page, text in units:
        if page == hit["page"]:
            pos = checked_position(hit)
            if "page_span" in hit:
                if not pos or pos.version != digest(text) or text[pos.start:pos.end] != hit["text"]:
                    raise KeyError(cid)
                offset = pos.start
            else:
                offset = unique_start(text, hit["text"])
            if offset is None or loc is not None:
                raise KeyError(cid)
            start = base + offset
            loc = dict(chunk_id=cid, page=page, start=start, end=start + len(hit["text"]), text=hit["text"])
        base += len(text) + len(_SECTION_SEP)
    if loc is None:
        raise KeyError(cid)
    result = _location(name, loc, base - len(_SECTION_SEP))
    if name.lower().endswith(".pdf"):
        result["span_sha256"] = digest(loc["text"])
    return result


def _location(name, loc, char_count):
    preview = loc["text"]
    if len(preview) > 160:
        preview = preview[:160] + "…"
    return {
        "ok": True,
        "doc_id": name,
        "chunk_id": loc["chunk_id"],
        "page": loc["page"],
        "start": loc["start"],
        "end": loc["end"],
        "preview": preview,
        "char_count": char_count,
    }
