"""Executed only via stdin inside a private rehearsal container."""
from hashlib import sha256
from time import monotonic, sleep
from uuid import uuid4


def upload_book(call, name, answer):
    import pymupdf

    assert not call("GET", "/library").json()["books"]
    with pymupdf.open() as doc:
        for text in ["A traveller visits the shore. The weather is sunny.", answer + " It marks the bay."]:
            doc.new_page().insert_text((50, 80), text)
        payload = doc.tobytes()
    result = call("POST", "/upload", headers={"Idempotency-Key": str(uuid4())},
                  files={"file": (name, payload, "application/pdf")})
    job = result.json()
    deadline = monotonic() + 90
    while job["status"] in {"queued", "running"} and monotonic() < deadline:
        sleep(0.5)
        job = call("GET", "/upload/status", params={"job_id": job["job_id"]}).json()["job"]
    if job["status"] != "ready":
        raise RuntimeError("Upload did not finish: " + job["status"])


def check_records(call, name, sid, version, hit, uid, question, answer):
    params = dict(doc_id=name, session_id=sid)
    messages = call("GET", "/sessions/messages", params=params).json()["messages"]
    user, assistant = messages
    assert user["role"] == "user"
    assert user["content"] == question
    assert assistant["role"] == "assistant"
    assert assistant["content"] == answer
    assert user["meta"]["question_id"] == assistant["meta"]["question_id"]
    source, = assistant["hits"]
    assert source["id"] == hit["id"]

    def read(part, **extra):
        return call("GET", "/book/" + part, params=dict(doc_id=name, **extra),
                    headers={"X-Document-Version": version})

    page = read("page", page=2).content
    assert page.startswith(b"\x89PNG")
    pos = read("locate", chunk_id=source["id"]).json()
    text = read("text").json()["text"][pos["start"]:pos["end"]]
    assert pos["page"] == 2
    assert text == hit["text"]
    assert answer in text
    assert sha256(text.encode()).hexdigest() == pos["span_sha256"]
    note, = call("GET", "/notes").json()["notes"]
    detail = call("GET", "/notes/" + note["id"]).json()["note"]
    assert detail["body"] == answer
    assert detail["doc_id"] == name
    return dict(owner=uid, session=sid, version=version, note=note["id"],
                question=user["meta"]["question_id"], chunk=source["id"],
                span=pos["span_sha256"], page=sha256(page).hexdigest())


def exercise(password, previous):
    import local_site
    local_site.configure("api")

    from fastapi import Depends, Request
    from fastapi.testclient import TestClient

    import active_corpus
    import auth
    import db
    import main
    import session_store
    from routers.security import AUTHENTICATED

    name = "rehearsal.pdf"
    question = "Where is the silver beacon?"
    answer = "The silver beacon is on Cedar Island."

    # This route exists only in this process, never on the serving application.
    @main.app.get("/fixture-lookup", dependencies=[*AUTHENTICATED, Depends(active_corpus.request_corpus)])
    def lookup(request: Request):
        corpus = active_corpus.binding()
        corpus.open([name])
        rows = corpus.dense(question, 2, [name], name, 100)
        hit = next(row for row in rows if answer in row["text"])
        return dict(id=hit["id"], page=hit["page"], text=hit["text"])

    with TestClient(main.app) as api:
        def call(method, path, **kwargs):
            res = api.request(method, path, **kwargs)
            if res.status_code != 200 and not (path == "/upload" and res.status_code == 202):
                raise RuntimeError(f"{path} returned {res.status_code}")
            return res

        call("POST", "/auth/login", json=dict(username="demo", password=password))
        api.headers[auth.ACCOUNT_HEADER] = "demo"
        uid = call("GET", "/auth/me").json()["user"]["id"]
        assert uid == 1
        if not previous:
            upload_book(call, name, answer)

        book, = call("GET", "/library?versions=1").json()["books"]
        assert book["name"] == name
        version = book["version"]
        hit = call("GET", "/fixture-lookup").json()
        assert hit["page"] == 2
        if not previous:
            sid = call("POST", "/sessions/new", params=dict(doc_id=name)).json()["session_id"]
            parent = session_store.append(sid, "user", question, name, owner_id=uid, history=[])
            session_store.append(sid, "assistant", answer, name, [hit], owner_id=uid, parent=parent)
            call("POST", "/notes", json=dict(title="Field notes", body=answer, doc_id=name))
        else:
            sid = previous["session"]

        records = check_records(call, name, sid, version, hit, uid, question, answer)
        with db.cursor() as cur:
            cur.execute("SET GLOBAL innodb_fast_shutdown = 0")
        return records
