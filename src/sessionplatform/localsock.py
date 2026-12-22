"""A local stream socket found by its path, on every OS.

macOS and Linux use a Unix socket at PATH, mode 0600, as before.

Python has no Unix sockets on Windows. There the server listens on a free
127.0.0.1 port, and PATH is a small JSON file naming that port and a token new
at each start. Any program on the machine can reach the port, so the client
sends the token as its first line and the server drops a connection that does
not. What keeps the token private is who may read PATH: its mode on POSIX, its
folder's ACL on Windows (a user's profile folder is closed to other users).

Readers keep finding a server by globbing for its file name, and a file left by
a server that died answers with an OSError, as a stale socket does.

`SESSIONPLATFORM_LOCALSOCK=tcp` (or `unix`) forces a kind: for tests.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import os
import secrets
import socket
import time
import sys
from collections.abc import Awaitable, Callable

from .paths import native

__all__ = ["connect", "kind", "start_server"]

HOST = "127.0.0.1"
TOKEN_TIMEOUT_S = 5.0   # how long a new connection may take to send its token
_TOKEN_CHARS = 64

Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


def kind() -> str:
    """``unix`` or ``tcp``: what this OS uses, unless the environment forces one."""
    forced = os.environ.get("SESSIONPLATFORM_LOCALSOCK")
    if forced in ("unix", "tcp"):
        return forced
    return "tcp" if sys.platform == "win32" else "unix"


def connect(path: str | os.PathLike[str], timeout: float | None = None) -> socket.socket:
    """A connected socket to the server at PATH, TIMEOUT left set on it. OSError when there is none."""
    if kind() == "unix":
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(timeout)
            s.connect(os.fspath(path))
        except BaseException:
            s.close()
            raise
        return s
    port, token = _read(path)
    s = socket.create_connection((HOST, port), timeout)
    try:
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # small audio frames, sent at once
        s.sendall(token.encode() + b"\n")
    except BaseException:
        s.close()
        raise
    return s


async def start_server(handler: Handler, path: str | os.PathLike[str], **kw) -> asyncio.Server:
    """Serve HANDLER at PATH, replacing a stale file. KW goes to asyncio (``limit``, ``backlog``).

    PATH's folder must exist. It is not removed when the server closes."""
    where = native(path)
    if kind() == "unix":
        with contextlib.suppress(FileNotFoundError):
            os.unlink(where)
        server = await asyncio.start_unix_server(handler, path=where, **kw)
        os.chmod(where, 0o600)
        return server
    token = secrets.token_hex(_TOKEN_CHARS // 2)

    async def guarded(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if not await _admitted(reader, token):
            writer.close()
            return
        writer.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        await handler(reader, writer)

    server = await asyncio.start_server(guarded, HOST, 0, **kw)
    try:
        _write(where, server.sockets[0].getsockname()[1], token)
    except BaseException:
        server.close()
        raise
    return server


async def _admitted(reader: asyncio.StreamReader, token: str) -> bool:
    """Is the first line TOKEN? Read no further than that line, compare it whole."""
    async def first_line() -> bytes:
        got = b""
        while len(got) <= _TOKEN_CHARS and not got.endswith(b"\n"):
            byte = await reader.read(1)
            if not byte:
                break
            got += byte
        return got

    try:
        got = await asyncio.wait_for(first_line(), TOKEN_TIMEOUT_S)
    except (TimeoutError, OSError):
        return False
    return hmac.compare_digest(got, token.encode() + b"\n")


def _replace(tmp: str, where: str) -> None:
    """os.replace; Windows refuses it while a client reads the old file, so there again for 1 s."""
    end = time.monotonic() + 1.0
    while True:
        try:
            return os.replace(tmp, where)
        except PermissionError:
            if os.name != "nt" or time.monotonic() >= end:
                raise
        time.sleep(0.01)


def _write(where: str, port: int, token: str) -> None:
    """The file, whole or not at all, and never readable by others on the way."""
    tmp = f"{where}.{os.getpid()}.tmp"
    with contextlib.suppress(FileNotFoundError):
        os.unlink(tmp)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"port": port, "token": token}, f)
        _replace(tmp, where)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _read(path: str | os.PathLike[str]) -> tuple[int, str]:
    with open(native(path), encoding="utf-8") as f:
        try:
            d = json.load(f)
            port, token = d["port"], d["token"]
            if type(port) is int and 0 < port < 65536 and type(token) is str:
                return port, token
        except (ValueError, KeyError, TypeError):
            pass
    raise ConnectionRefusedError(f"{os.fspath(path)} names no server")
