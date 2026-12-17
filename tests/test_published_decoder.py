"""Published content must survive codec errors without losing version or scope."""

import hashlib

import pymupdf
import pytest
from catalog_memory import catalog as catalog
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_document_version import VERSION
from test_published_pages import directory, read, submit
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel
from test_publisher_lifespan import offline as offline

import published_book


def edition(number):
    with pymupdf.open() as doc:
        for page in (1, 2):
            doc.new_page().insert_text((40, 80), f"Edition {number} page {page} at morning tide. Observations from the cliffs.")
        body = doc.tobytes(no_new_id=True)
    with pymupdf.open("pdf", stream=body) as pdf:
        return body, "\n\n".join(p.get_text() for p in pdf), pdf[1].get_pixmap(dpi=110).tobytes("png"), pdf[0].get_text()


def broken(error, calls):
    def fail(*args, **kwargs):
        calls.append(error.__name__)
        raise error("synthetic-private-detail")

    return fail


def verify_failure(fetch, error, monkeypatch, caplog):
    calls = []
    with monkeypatch.context() as mp:
        mp.setattr(pymupdf, "open", broken(error, calls))
        for part in ("text", "locate", "section", "page"):
            response = fetch(part)
            ref = response.headers["X-Error-Id"]
            assert len(ref) == 32
            assert any(ref in rec.message and part in rec.message and not rec.exc_info for rec in caplog.records)
            assert response.status_code == 503
            assert response.json() == {"ok": False, "error": "暂时无法读取这份资料，请稍后重试。"}
            assert "synthetic-private-detail" not in response.text + caplog.text
    assert calls == [error.__name__] * 4


@pytest.mark.parametrize("error", [KeyError, FileNotFoundError, RuntimeError])
def test_two_versions_and_codec_failures(offline, monkeypatch, caplog, error):
    name = "cliffs.pdf"
    with channel(offline, monkeypatch) as c:
        api = c.api
        current = None
        for number in (1, 2):
            body, text, image, page_one = edition(number)
            submit(api, body, name, current)
            old, current = current, directory(api)[name]
            if old:
                assert read(api, "page", name, old, page=2).status_code == 409
            chunks = api.get("/book", params={"doc_id": name}, headers={VERSION: current}).json()["chunks"]
            chunk = chunks[-1]
            assert chunk["page"] == 2
            opts = dict(chunk_id=chunk["id"], page=2, section_id="1")

            def fetch(part, token=current, options=opts):
                return read(api, part, name, token, **options)

            start = offline.files.files.copy()
            billed = offline.index.embed.embed_documents.call_count
            for state in ("before", "after"):
                replies = [fetch(part) for part in ("text", "locate", "section", "page")]
                assert all(r.status_code == 200 and r.headers[VERSION] == current for r in replies)
                assert replies[0].json()["text"] == text
                loc = replies[1].json()
                assert text[loc["start"]:loc["end"]] == chunk["text"]
                assert replies[2].json()["text"] == page_one
                assert replies[3].content == image
                assert read(api, "locate", name, current, chunk_id="absent").status_code == 404
                assert read(api, "section", name, current, section_id="3").status_code == 404
                if state == "before":
                    verify_failure(fetch, error, monkeypatch, caplog)
            assert start == offline.files.files
            assert billed == offline.index.embed.embed_documents.call_count
            print("EXACT", number, error.__name__, hashlib.sha256(body).hexdigest(), current)


def test_malformed_chunk_does_not_establish_absence(offline, monkeypatch):
    with channel(offline, monkeypatch) as c:
        body, _, _, _ = edition(1)
        submit(c.api, body, "head.pdf")
        with monkeypatch.context() as mp:
            seen = []
            mp.setattr(published_book.book_view, "published_location", broken(KeyError, seen))
            reply = read(c.api, "locate", "head.pdf", chunk_id="head.pdf_001")
            assert seen == ["KeyError"]
            assert reply.status_code == 503
