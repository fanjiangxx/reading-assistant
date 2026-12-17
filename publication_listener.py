"""Single private listener owned by the publication worker."""

import asyncio
import hashlib
import hmac
import os
import socket
import ssl
import sys
from contextlib import contextmanager

from aiohttp import web

from publication_access import MAX_UPLOAD_BYTES
from publisher_app import handle, publisher_session, response_headers


@contextmanager
def _reserve(endpoint):
    if endpoint.tls.verify_mode != ssl.CERT_REQUIRED or not endpoint.peer:
        raise ValueError("发布端身份配置无效")
    if sys.platform == "win32" and endpoint.socket is None and endpoint.port is not None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", endpoint.port))
            yield sock
        return
    if sys.platform != "linux" or endpoint.port is not None or endpoint.socket is None:
        raise ValueError("当前系统不支持该发布通道")
    path = endpoint.socket
    directory = path.parent.stat()
    if directory.st_uid != os.geteuid() or directory.st_mode & 0o022:
        raise ValueError("发布目录权限无效")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.bind(str(path))
        path.chmod(0o660)
        yield sock


def _verified(request, fingerprint):
    transport = request.transport
    tls = transport.get_extra_info("ssl_object") if transport else None
    leaf = tls.getpeercert(binary_form=True) if tls else None
    return bool(leaf) and hmac.compare_digest(hashlib.sha256(leaf).hexdigest(), fingerprint)


def _application(session, fingerprint):
    async def receive(request):
        if not _verified(request, fingerprint) or request.headers.getall("Host", []) != ["publisher.internal"]:
            return web.Response(status=403)
        if not session.ready():
            return web.Response(status=503)
        async with asyncio.timeout(30):
            code, data = await handle(
                session.dispatch, request.headers.getall("X-Publication", []), request.query_string,
                "Content-Encoding" in request.headers, request.content.iter_chunked(65536),
            )
        return web.json_response(data, status=code, headers=response_headers(code))

    app = web.Application(client_max_size=MAX_UPLOAD_BYTES)
    app.router.add_post("/publication", receive)
    return app


async def serve(endpoint, resources, eligible, shutdown, started=None):
    with _reserve(endpoint) as sock, publisher_session(resources, eligible) as session:
        if not session.ready():
            raise RuntimeError("发布端未就绪")
        runner = web.AppRunner(_application(session, endpoint.peer), auto_decompress=False,
                               access_log=None, shutdown_timeout=5)
        try:
            await runner.setup()
            site = web.SockSite(runner, sock, ssl_context=endpoint.tls)
            await site.start()
            if started is not None:
                started(sock.getsockname())
            while not shutdown.is_set():
                if await asyncio.to_thread(session.stopped.wait, 0.25):
                    raise RuntimeError("发布扫描已停止")
        finally:
            await runner.cleanup()
