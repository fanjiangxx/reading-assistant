"""Unsent versus admitted and the effect of an actor change on the same command."""

from catalog_memory import catalog as catalog
from publication_commands import command
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_publication_intent import counts, lookup, prepare
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel, headers, status
from test_publisher_lifespan import offline as offline


def test_lost_reply_preserves_number_owner_and_once_only_effect(offline, monkeypatch):
    key = command()
    packet = prepare(key)
    with channel(offline, monkeypatch) as pair:
        pair.fail = "after"
        response = pair.api.post("/upload", **packet)
        assert response.status_code == 503
        job = response.json()["job_id"]
        assert response.headers["Retry-After"] == "2"
        assert response.json()["ok"] is False
        assert response.json()["retryable"]
        assert "sent" not in response.json()
        assert counts(offline, pair) == (1, 1, 1, 1, 1, 0)
        pair.fail = ""
        assert status(pair.api, job).json()["job"]["status"] == "ready"
        assert lookup(pair.api, key).json()["job"]["job_id"] == job
        prior = offline.files.files.copy()
        foreign = {**packet["headers"], **headers(8)}
        blocked = pair.api.post("/upload", content=packet["content"], headers=foreign)
        assert blocked.status_code == 403
        assert "job_id" not in blocked.json()
        assert status(pair.api, job, 8).status_code == 403
        assert counts(offline, pair) == (2, 1, 1, 1, 1, 0)
        assert offline.files.files == prior
        assert not offline.db.recoverable()


def test_never_seen_document_is_not_a_stale_deletion(offline, monkeypatch):
    from test_publication_intent import book, remove

    with channel(offline, monkeypatch) as pair:
        assert pair.api.post("/upload", **prepare(command())).status_code == 200
        target = book(pair.api)
        key = {**command(), "X-Document-Version": target["version"]}
        assert remove(pair.api, key, "absent.txt").status_code == 404
        assert counts(offline, pair) == (2, 1, 1, 1, 1, 0)
        assert book(pair.api) == target
