"""Role-specific local transport. No settings means that the channel is disabled."""

import os
import re
import ssl
import sys
from pathlib import Path

from publication_port import Endpoint

_PREFIX = "FINRAG_PUBLICATION_"


def _address(config, role):
    mode = config.pop("TRANSPORT")
    if mode == "loopback" and sys.platform == "win32":
        raw = config.pop("PORT")
        if re.fullmatch(r"[0-9]{1,5}", raw) and int(role == "api") <= int(raw) <= 65535:
            return None, int(raw)
    elif mode == "unix" and sys.platform == "linux":
        path = Path(config.pop("SOCKET"))
        if path.is_absolute() and path.parent.resolve(strict=True) == path.parent and not path.is_symlink():
            return path, None
    raise ValueError


def _material(config, key):
    path = Path(config.pop(key))
    if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_file():
        raise ValueError
    return path


def configured_endpoint(role):
    config = {k[len(_PREFIX):]: v for k, v in os.environ.items() if k.startswith(_PREFIX)}
    if not config:
        return None
    try:
        if role not in {"api", "publisher"} or config.pop("ROLE") != role:
            raise ValueError
        path, port = _address(config, role)
        server = role == "publisher"
        peer = config.pop("CLIENT_SHA256") if server else None
        if server and not re.fullmatch("[0-9a-f]{64}", peer):
            raise ValueError
        ca, cert, key = (_material(config, k) for k in ("CA", "CERT", "KEY"))
        if config or len({ca, cert, key}) != 3:
            raise ValueError
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
        tls.verify_mode = ssl.CERT_REQUIRED
        tls.load_verify_locations(cafile=ca)
        tls.load_cert_chain(cert, key, password=lambda: b"")
        return Endpoint(path, tls, port, peer)
    except (KeyError, OSError, ValueError):
        raise ValueError("发布通道配置不完整或无效") from None
