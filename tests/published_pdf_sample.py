"""Bind the selected synthetic source to a private version before measuring GETs."""

from contextlib import contextmanager
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock

import pymupdf
from publication_sample import final_source, published_library
from test_published_pages import directory, submit

import pdf_input
import vlm_caption as captions

DECODE = pymupdf.open


class Pages(list):
    def __init__(self, state):
        super().__init__([state.page] * state.page_count)
        self.page_count = len(self)
        for page in self:
            page.get_pixmap = lambda **kwargs: SimpleNamespace(tobytes=lambda fmt: b"synthetic-image")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        pass


def _captured_notes(path, body):
    with pdf_input.open_pdf(path) as (version, doc):
        assert version.digest == sha256(body).hexdigest()
        return captions.document_captions(version, doc, None, enhance=False)


@contextmanager
def published_pdf(state, path):
    body = state.blob
    notes = _captured_notes(path, body)
    native = getattr(state, "native_pdf", False)
    name = path.name
    with published_library() as (medium, pair, mp):
        mp.setenv("FINRAG_CHUNK_SIZE", "600")
        mp.setenv("FINRAG_CHUNK_OVERLAP", "80")
        decode = DECODE if native else lambda *args, **kw: Pages(state)
        with mp.context() as build:
            build.setattr(pymupdf, "open", decode)
            build.setattr(captions, "looks_like_chart", lambda page, **kw: getattr(page, "number", 0) + 1 in notes)
            if not native:
                build.setattr(captions, "_render_png", lambda page: b"synthetic-image")
            describe = Mock(side_effect=iter(notes.values()))
            build.setattr(captions, "_ask_vlm", describe)
            receipt = submit(pair.api, body, name)
        name = receipt["doc_id"]
        version = directory(pair.api)[name]
        assert medium.db.publish.call_count == 1
        assert describe.call_count == len(notes)
        assert final_source(medium, name) == body
        if not native:
            mp.setattr(pymupdf, "open", decode)
        before = medium.files.files.copy()
        embeds = medium.index.embed.embed_documents.call_count
        calls = (len(state.calls), len(getattr(state, "ocr", [])), len(getattr(state, "sent", [])))
        unexpected = Mock(side_effect=AssertionError("new caption from a GET"))
        mp.setattr(captions, "_ask_vlm", unexpected)

        def get(action):
            offset = len(pair.calls)
            url = "/book" if action == "chunks" else "/book/" + action
            params = dict(doc_id=name, chunk_id=name + "_001")
            result = pair.api.get(url, params=params, headers={"X-Document-Version": version})
            assert [c["action"] for c in pair.calls[offset:]] == ["books"]
            if result.status_code == 200:
                assert result.headers["X-Document-Version"] == version
            return result

        yield get
        assert calls == (len(state.calls), len(getattr(state, "ocr", [])), len(getattr(state, "sent", [])))
        assert medium.files.files == before
        assert medium.db.publish.call_count == 1
        assert medium.index.embed.embed_documents.call_count == embeds
        unexpected.assert_not_called()
