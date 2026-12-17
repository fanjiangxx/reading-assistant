"""Synthetic storage and transport for real parsing, Chroma validation, ASGI and worker paths."""

import io
import os
import sqlite3
import stat
from copy import deepcopy
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from chromadb.api.models.Collection import Collection
from fastapi import FastAPI
from fastapi.testclient import TestClient
from publication_commands import command
from upload_transport import Queue

import job_queue
import worker
from routers import library


class Medium:
    def __init__(self, mp):
        self.root = Path.cwd() / "synthetic-only"
        self.dirs = {self.root}
        self.files = {}
        self.opens = []
        self.identities = {}
        original_stat, original_open = Path.stat, Path.open

        def info(p, **kwargs):
            if not p.is_relative_to(self.root):
                return original_stat(p, **kwargs)
            if p not in self.files and p not in self.dirs:
                raise FileNotFoundError
            return SimpleNamespace(st_mode=stat.S_IFDIR if p in self.dirs else stat.S_IFREG,
                                   st_dev=1, st_nlink=1, st_ino=self.identities.get(p, 1),
                                   st_size=len(self.files.get(p, b"")), st_mtime_ns=1)

        def open_object(p, mode="r", *args, **kw):
            if not p.is_relative_to(self.root):
                return original_open(p, mode, *args, **kw)
            self.opens.append((p, mode))
            if mode == "xb":
                if p in self.files:
                    raise FileExistsError
                assert p.parent in self.dirs

                class Out(io.BytesIO):
                    def fileno(self):
                        return -3

                    def close(stream):
                        if not stream.closed:
                            self.files[p] = stream.getvalue()
                            self.identities[p] = len(self.files)
                        super().close()

                return Out()
            assert mode in {"r", "rb"}
            if p not in self.files:
                raise FileNotFoundError
            data = self.files[p]
            return io.BytesIO(data) if mode == "rb" else io.StringIO(data.decode("utf-8-sig"))

        def mkdir(path, **kwargs):
            assert self.root in path.parents
            if path in self.dirs and not kwargs.get("exist_ok"):
                raise FileExistsError
            self.dirs.add(path)

        is_file, is_dir, exists = Path.is_file, Path.is_dir, Path.exists
        mp.setattr(Path, "is_file", lambda p: p in self.files if p.is_relative_to(self.root) else is_file(p))
        mp.setattr(Path, "is_dir", lambda p: p in self.dirs if p.is_relative_to(self.root) else is_dir(p))
        mp.setattr(Path, "exists", lambda p: p.is_dir() or p.is_file() if p.is_relative_to(self.root) else exists(p))
        mp.setattr(Path, "open", open_object)
        mp.setattr(Path, "mkdir", mkdir)
        mp.setattr(Path, "stat", info)
        mp.setattr(os, "fsync", lambda fd: None if fd == -3 else pytest.fail("foreign file"))
        mp.setenv("FINRAG_CHUNK_SIZE", "60")
        mp.setenv("FINRAG_CHUNK_OVERLAP", "0")


class VectorTransport:
    def __init__(self):
        self.id = uuid4()
        self.rows = {}
        self.calls = []
        self.fail = None
        self.hits = []
        self.embed = Mock()
        self.embed.embed_documents.side_effect = lambda texts: [[float(ord(s[0])), 0.5] for s in texts]
        self.embed.embed_query.return_value = [1.0, 0.5]

    def get_collection(self, name, embedding_function):
        assert embedding_function is None
        model = SimpleNamespace(id=self.id, tenant="isolated", database="new", name=name,
                                serialized_schema=None, configuration_json={}, metadata=None)
        return Collection(self, model, embedding_function=None)

    def get_max_batch_size(self):
        return 2

    def _add(self, ids, documents, metadatas, embeddings, **kw):
        assert kw["collection_id"] == self.id
        self.calls.append(("add", ids))
        for key, text, meta, vec in zip(ids, documents, metadatas, embeddings, strict=True):
            assert key not in self.rows
            self.rows[key] = (text, meta.copy(), list(vec))
            if self.fail == "partial":
                self.hits.append("partial")
                raise TimeoutError
        if self.fail == "lost":
            self.hits.append("lost")
            raise TimeoutError

    def _find(self, method, where, limit=None):
        self.calls.append((method, deepcopy(where)))
        scopes = where["generation"]
        allowed = scopes["$in"] if isinstance(scopes, dict) else [scopes]
        keys = [k for k, row in self.rows.items() if row[1]["generation"] in allowed][:limit]
        result = dict(ids=keys, documents=[], metadatas=[], embeddings=[], distances=[])
        for key in keys:
            text, meta, vec = self.rows[key]
            result["documents"].append(text)
            result["metadatas"].append(meta.copy())
            result["embeddings"].append(vec.copy())
            result["distances"].append(0.125)
        return result

    def _get(self, where, **kw):
        data = self._find("get", where)
        if data["ids"] and self.fail == "values":
            self.hits.append("values")
            data["embeddings"][0][0] += 1
        return data

    def _query(self, where, n_results, **kw):
        data = self._find("query", where, n_results)
        if self.fail == "empty":
            self.hits.append("empty")
            return {k: [[]] for k in data}
        return {k: [v] for k, v in data.items()}


class Notices(Queue):
    def _list(self, key):
        return {job_queue.NOTICES: self.pending, job_queue.IN_PROGRESS: self.inflight}[key]


@pytest.fixture
def shared_thread(monkeypatch):
    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, check_same_thread=False))


@pytest.fixture
def desk(shared_thread, catalog, monkeypatch):
    from reindex import open_publications

    vectors = VectorTransport()
    medium = Medium(monkeypatch)

    def create():
        return open_publications(medium.root, vectors, collection="private", collection_id=str(vectors.id),
                                 embeddings=vectors.embed, signature="fixture", dimension=2, parser="parser1")

    queue = Notices(reserve=False)
    monkeypatch.setattr(job_queue.cache, "client", lambda: queue)
    monkeypatch.setattr(job_queue.cache, "mode", lambda: "auto")
    monkeypatch.setattr(job_queue, "_blocking_conn", queue)
    monkeypatch.setattr(worker, "_stop", False)
    monkeypatch.setattr(worker.signal, "signal", lambda *args: None)
    app = FastAPI()
    app.include_router(library.router)
    from publication_assembly import authorize_desk
    service = authorize_desk(app, create(), monkeypatch)
    return SimpleNamespace(api=TestClient(app), service=service, new=create, files=medium, index=vectors, q=queue,
                           db=catalog[0], sql=catalog[1])


def upload(desk, data, name="unit.txt", *, headers=None):
    fields = command() if headers is None else headers
    return desk.api.post("/upload", headers=fields, files={"file": (name, data, "text/plain")})


def send(desk, data, name="unit.txt", *, headers=None):
    response = upload(desk, data, name, headers=headers)
    assert response.status_code == 202
    return response.json()["job_id"]


def run_one(desk, monkeypatch):
    move = desk.q.blmove

    def stop(*args, **kw):
        worker._stop = True
        return move(*args, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(desk.q, "blmove", stop)
        mp.setattr(worker, "_stop", False)
        worker.main(desk.new())
    assert worker._stop is False
