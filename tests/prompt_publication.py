"""A published-page input for the existing prompt transport fixture."""

from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import main
from publication_access import PublicationAccess
from source_identity import digest
from tests import test_answer_evidence as proof


@pytest.fixture
def selected_ask(desk, monkeypatch):
    def books(uid, *, reading):
        assert uid == 1
        rows = [row for row in desk.chunks if row["doc_id"] == reading.doc_id]
        assert rows
        text = "\n".join(row["text"] for row in rows)
        data = {
            "text": dict(text=text, char_count=len(text)),
            "inventory": dict(rows=rows, revision=1),
            "proof": dict(revision=1),
            "stamp": dict(revision=1),
        }
        return dict(doc_id=reading.doc_id, part=reading.part, version=digest(text), data=data[reading.part])

    def unexpected(*args, **kwargs):
        pytest.fail("unexpected publisher operation")

    def ask(params):
        page = desk.client.get("/book/text", params={"doc_id": params["doc_id"]})
        assert page.status_code == 200
        assert page.json()["doc_id"] == params["doc_id"]
        assert params["passage"] in page.json()["text"]
        fields = {"X-Document-Version": page.headers["X-Document-Version"]}
        return desk.client.get("/ask", params=params, headers=fields)

    port = PublicationAccess(status=unexpected, upload=unexpected, books=books, remove=unexpected)
    monkeypatch.setattr(main.app.state, "publications", port, raising=False)
    with closing(TestClient(main.app)) as client:
        proof.login(client, 1)
        monkeypatch.setattr(desk, "client", client)
        yield ask
