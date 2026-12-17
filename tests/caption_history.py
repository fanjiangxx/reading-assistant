"""Build a single historical record in the isolated catalog before exercising current readers."""

import json

import pytest

import reindex
import vlm_caption as vlm
from catalog_service import _read
from catalog_versions import Assets
from job_state import digest


def _seed(desk, name, body, *, early=None):
    assert desk.sql.execute("PRAGMA database_list").fetchone()[2] == ""
    assert not desk.db.snapshot().entries
    service = desk.service
    req = service.submit("archive", name, body)
    attempt = desk.db.claim(req)
    path = service.objects.materialize(attempt, body)
    chunks, parts = reindex.prepare_generation(attempt, path)
    if early is not None:
        assert json.loads(parts["captions"]) == early
    service.objects.save_parts(attempt.generation, chunks, parts, service.parser)
    vectors = service.index.add(attempt, chunks)
    plan = Assets(body, chunks, vectors, parts, service.parser, service.index.signature)
    observed = _read(service.objects, service.index.reopen(), attempt)
    matches = service.index.query(vectors["embeddings"][0], 1, {attempt.generation: name})
    desk.db.seal(attempt, plan, observed, [row["physical"] for row in matches])
    entry = desk.db.publish(attempt)
    assert "publication" not in json.loads(entry.manifest)
    assert desk.db.receipt(req) == entry
    assert desk.db.snapshot().live == (entry,)
    return entry


@pytest.fixture
def sealed_history(desk, monkeypatch):
    monkeypatch.setattr(desk.service, "put", lambda name, body: _seed(desk, name, body))


@pytest.fixture
def early_history(desk, monkeypatch):
    save, create = vlm._save, desk.new
    expected = {}

    def witness(*args):
        save(*args)
        record = json.loads(vlm.private_target.get().artifacts["captions"])
        proofs = record.pop("proofs")
        if proofs:
            assert proofs.keys() == record["pages"].keys()
            expected.update(record)

    def archive(name, body):
        with monkeypatch.context() as mp:
            mp.setattr(vlm, "_save", witness)
            receipt = _seed(desk, name, body, early=expected)
        assert expected["pages"]
        issued = digest(receipt.manifest)

        def reopen():
            service = create()
            service.legacy_manifests = frozenset({issued})
            return service

        monkeypatch.setattr(desk, "new", reopen)
        return receipt

    monkeypatch.setattr(desk.service, "put", archive)
