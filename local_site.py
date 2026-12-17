"""Provision and start a separate, single-reader Linux Compose site."""

import hashlib
import os
import secrets
import shutil
import ssl
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

BUS = Path("/channel")
KEYS = Path("/identity")
SOCKET = BUS / "books.sock"
MEDIA = Path("/catalog")
MODEL = Path("/models/bge-small-zh-v1.5")


def provision():
    """Initialize dedicated Docker volumes. Never overwrite an existing identity."""
    os.umask(0o077)
    db_key = Path("/database/password")
    if not db_key.exists():
        with db_key.open("x") as stream:
            stream.write(secrets.token_hex(32))
    client, server = Path("/api-keys"), Path("/worker-keys")
    for directory, name in [(client, "reader.internal"), (server, "publisher.internal")]:
        cert, key = directory / "site.crt", directory / "site.key"
        if not cert.exists() and not key.exists():
            subprocess.run([
                "openssl", "req", "-newkey", "rsa:2048", "-nodes", "-x509", "-days", "365",
                "-subj", "/CN=" + name, "-addext", "subjectAltName=DNS:" + name,
                "-keyout", str(key), "-out", str(cert),
            ], check=True, stderr=subprocess.PIPE)
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
    for local, remote in [(client, server), (server, client)]:
        peer = local / "peer.crt"
        if not peer.exists():
            shutil.copyfile(remote / "site.crt", peer)
        if peer.read_bytes() != (remote / "site.crt").read_bytes():
            raise RuntimeError("书库连接身份不一致")
    if not (client / "session").exists():
        with (client / "session").open("x") as stream:
            stream.write(secrets.token_hex(32))


def configure(role):
    peer = KEYS / "peer.crt"
    settings = dict(ROLE=role, TRANSPORT="unix", SOCKET=str(SOCKET), CA=str(peer),
                    CERT=str(KEYS / "site.crt"), KEY=str(KEYS / "site.key"))
    if role == "publisher":
        settings["CLIENT_SHA256"] = hashlib.sha256(ssl.PEM_cert_to_DER_cert(peer.read_text())).hexdigest()
    else:
        os.environ["FINRAG_JWT_SECRET"] = (KEYS / "session").read_text().strip()
    os.environ.update({"FINRAG_PUBLICATION_" + k: v for k, v in settings.items()})
    os.environ["DB_PASSWORD"] = Path("/database/password").read_text().strip()


def prepare_catalog():
    import db

    if os.environ.get("DB_HOST") != "mysql" or os.environ.get("DB_NAME") != "zhiye_local":
        raise RuntimeError("书库仅允许在专用站点初始化")
    with db.cursor() as cur:
        if cur is None:
            raise RuntimeError("站点数据库未就绪")
        for statement in db.CATALOG_DDL:
            cur.execute(statement)
        db.require_catalog_actors(cur)


def eligible(uid, action):
    import db

    if type(uid) is not int or uid < 1 or action not in {"books", "status", "put", "delete"}:
        return False
    with db.cursor() as cur:
        if cur is None:
            raise db.TransactionUnavailable
        cur.execute("SELECT username FROM users WHERE id=%s", (uid,))
        return cur.fetchone() == (os.environ["FINRAG_DEMO_USER"],)


def prepare_media():
    import chromadb
    from chromadb.config import Settings
    from langchain_huggingface import HuggingFaceEmbeddings

    from catalog_objects import PrivateObjects
    from catalog_vectors import GenerationIndex
    from vector_store import _query_prefix, _QueryPrefixEmbeddings

    root, drafts = MEDIA / "books", MEDIA / "drafts"
    for path in (root, drafts):
        path.mkdir(mode=0o700, exist_ok=True)
    client = chromadb.PersistentClient(path=str(MEDIA / "vectors"), settings=Settings(anonymized_telemetry=False))
    collection = client.get_or_create_collection(name="book_generations", embedding_function=None)
    prefix = _query_prefix(str(MODEL))
    base = HuggingFaceEmbeddings(model_name=str(MODEL), model_kwargs={"local_files_only": True, "device": "cpu"},
                                encode_kwargs={"normalize_embeddings": True},
                                query_encode_kwargs={"normalize_embeddings": True})
    embeddings = _QueryPrefixEmbeddings(base, prefix)
    with (MODEL / "model.safetensors").open("rb") as source:
        signature = hashlib.file_digest(source, "sha256").hexdigest() + prefix
    dimension = len(embeddings.embed_query("维度检查"))
    cid, name = str(collection.id), collection.name

    def reopen():
        return PrivateObjects(root), GenerationIndex(client, name, cid, embeddings, signature, dimension)

    @contextmanager
    def media():
        yield dict(root=root, workspace=drafts, client=client, collection=name, collection_id=cid,
                   embeddings=embeddings, signature=signature, dimension=dimension,
                   parser="local-v1", cold_reader=reopen)

    return media


def publish():
    import fcntl

    import worker

    with (BUS / "publisher.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if SOCKET.is_socket() and not SOCKET.is_symlink():
            SOCKET.unlink()  # Previous Unix socket, only after taking the single-publisher lock.
        prepare_catalog()
        worker.main(resources=prepare_media(), eligible=eligible)


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["init"]:
            provision()
        case ["publisher"]:
            configure("publisher")
            publish()
        case ["api"]:
            configure("api")
            os.execv(sys.executable, [sys.executable, "main.py"])
        case _:
            raise SystemExit("Expected init, publisher or api")
