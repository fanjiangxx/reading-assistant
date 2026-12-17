"""Independent HTTP fixtures for legacy queue internals and the restricted catalog."""

import time

from fastapi import UploadFile

from publication_access import Grant, bind_publications
from routers import library, security


def queue_component(app):
    @app.post("/upload")
    async def upload(file: UploadFile):
        return await library.upload_book(file)

    @app.get("/upload/status")
    def status(job_id: str):
        return library.upload_status_api(job_id)


def authorize_desk(app, publisher, monkeypatch):
    from test_catalog_writes import NAME, SIDE

    account = {"id": 7, "username": "reader"}
    documents = frozenset({NAME, SIDE})
    permission = Grant(account["id"], time.time() + 180, documents, documents, documents)
    reservations = {}

    def reserve(uid, job, name, operation):
        if uid != account["id"] or job in reservations:
            return False
        reservations[job] = (uid, name)
        return True

    def owned(uid, job):
        owner, name = reservations.get(job, (None, None))
        return name if owner == uid else None

    monkeypatch.setattr(security.auth, "user_from_request", lambda request: account.copy())
    app.add_exception_handler(security.AuthenticationRequired, security.unauthenticated_response)
    app.state.publications = bind_publications(
        publisher, grant=lambda uid: permission, reserve=reserve, owned_document=owned,
    )
    return publisher
