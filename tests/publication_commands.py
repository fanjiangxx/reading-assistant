"""Public intent headers and mutually exclusive unavailable response contracts."""

from uuid import uuid4


def command():
    return {"Idempotency-Key": str(uuid4())}


def confirmed(api, name):
    response = api.get("/library?versions=1")
    assert response.status_code == 200
    listing = response.json()
    assert listing["publication_protocol"] == 1
    version, = (row["version"] for row in listing["books"] if row["name"] == name)
    assert version
    return {**command(), "X-Document-Version": version}


def pending(resp, job):
    assert resp.status_code == 503
    assert resp.headers["retry-after"]
    body = resp.json()
    assert body["job_id"] == job
    assert body["retryable"]
    assert "sent" not in body
    assert body["ok"] is False
    assert "ready" not in resp.text
    assert "private-control" not in resp.text


def unsent(response):
    assert response.status_code == 503
    assert response.json()["sent"] is False
    assert "job_id" not in response.json()
    assert "retry-after" not in response.headers
    assert not response.json()["ok"]
    assert "ready" not in response.text
    assert "private-control" not in response.text
