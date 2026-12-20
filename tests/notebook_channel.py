"""Exercise the real notes router on a synthetic shelf without opening a listening socket."""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import notes_store
from routers.notes import router
from routers.security import require_user


def reader(request: Request):
    request.state.user = {"id": 91, "username": "小舟"}


def main():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_user] = reader
    with TemporaryDirectory() as temp, TestClient(app) as client:
        notes_store._ROOT = Path(temp)
        notes_store._NOTES_DIR = Path(temp) / "notes"
        for line in sys.stdin:
            data = json.loads(line)
            reply = client.request(data["method"], data["url"], content=data["body"].encode(),
                                   headers={"Content-Type": "application/json", "X-Note-Reader": "91"})
            print(json.dumps([reply.status_code, reply.json()]), flush=True)


if __name__ == "__main__":
    main()
