"""Startup contract with no real listeners or identity files."""

import os
from contextlib import contextmanager
from threading import Event

import pytest
from catalog_memory import catalog as catalog
from fastapi.testclient import TestClient
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import headers, send

import main
import worker

PREFIX = "FINRAG_PUBLICATION_"


@pytest.mark.parametrize("partial", [
    {"ROLE": "api"}, {"ROLE": "publisher"}, {"TRANSPORT": "loopback"},
    {"ROLE": "api", "TRANSPORT": "loopback", "PORT": "0"},
    {"ROLE": "api", "HOST": "example.invalid"}, {"SOCKET": "relative"},
])
def test_partial_configuration_stops_before_open(authenticated, monkeypatch, partial):
    for key, value in partial.items():
        monkeypatch.setenv(PREFIX + key, value)
    with pytest.raises(ValueError, match="发布"):
        with TestClient(main.app, headers=headers()):
            pytest.fail("partial startup")
    assert not authenticated.db.publish.called


def test_worker_does_not_fall_back_to_legacy_on_partial_startup(authenticated, monkeypatch):
    monkeypatch.setenv(PREFIX + "ROLE", "publisher")
    monkeypatch.setattr(worker.job_queue.cache, "mode", lambda: "off")
    with pytest.raises(ValueError, match="发布"):
        worker.main()
    assert not authenticated.db.publish.called


def test_no_channel_is_not_a_ready_catalog(authenticated):
    assert not any(k.startswith(PREFIX) for k in os.environ)
    with TestClient(main.app, headers=headers()) as api:
        assert api.get("/health").status_code == 200
        assert api.get("/library").status_code == 503
        assert send(api).status_code == 503
    assert not authenticated.db.publish.called


def test_startup_failure_closes_resources_before_scanner(authenticated, monkeypatch):
    import publisher_app

    observed = []

    @contextmanager
    def incomplete():
        try:
            yield {"workspace": None}
        finally:
            observed.append("closed")

    monkeypatch.setattr(worker, "run_catalog", lambda *args: observed.append("unexpected"))
    with pytest.raises(ValueError, match="工作区"):
        with publisher_app.publisher_session(incomplete, lambda *_: True):
            pytest.fail("accepted incomplete media")
    assert observed == ["closed"]


def test_early_scanner_exit_is_not_ready(authenticated, monkeypatch):
    import publisher_app

    event = Event()
    d = authenticated

    @contextmanager
    def media():
        yield dict(root=d.files.root, client=d.index, collection="private", collection_id=str(d.index.id),
                   embeddings=d.index.embed, signature="fixture", dimension=2, parser="parser1",
                   workspace=d.files.root.with_name("drafts"), cold_reader=d.service._open_readback)
        event.set()

    monkeypatch.setattr(worker, "run_catalog", lambda *_: None)
    with publisher_app.publisher_session(media, lambda *_: True) as session:
        assert session.stopped.wait(2)
        assert not session.ready()
    assert event.is_set()
