"""localsock: a socket found by its path, on every OS. The tcp kind runs everywhere."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import threading

import pytest

from sessionplatform import localsock

KINDS = ["tcp"] + (["unix"] if hasattr(socket, "AF_UNIX") and sys.platform != "win32" else [])


@pytest.fixture(params=KINDS)
def kind(request, monkeypatch):
    monkeypatch.setenv("SESSIONPLATFORM_LOCALSOCK", request.param)
    return request.param


class Echo:
    """An echo server on its own loop, in a thread, so blocking clients can call it."""

    def __init__(self, path, **kw):
        self.path, self.kw, self.served = path, kw, 0

    async def _one(self, reader, writer):
        self.served += 1
        while line := await reader.readline():
            writer.write(line)
            await writer.drain()
        writer.close()

    def __enter__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.server = self.run(localsock.start_server(self._one, self.path, **self.kw))
        return self

    def run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(5)

    def __exit__(self, *exc):
        async def stop():
            self.server.close()
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        self.run(stop())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


def recv_line(s):
    buf = b""
    while not buf.endswith(b"\n"):
        got = s.recv(4096)
        if not got:
            break
        buf += got
    return buf


def test_a_client_finds_the_server_by_its_path(tmp_path, kind):
    path = tmp_path / "call-ears.sock"
    with Echo(path) as e:
        assert path.exists()
        with localsock.connect(path, timeout=2) as s:
            s.sendall(b'{"probe": true}\n')
            assert recv_line(s) == b'{"probe": true}\n'
        assert e.served == 1


def test_binary_data_passes_unchanged(tmp_path, kind):
    data = bytes(b for b in range(256) if b != 10) * 200 + b"\n"
    with Echo(tmp_path / "s.sock", limit=2**20), localsock.connect(tmp_path / "s.sock", 2) as s:
        s.sendall(data)
        assert recv_line(s) == data


def test_a_stale_file_is_replaced(tmp_path, kind):
    path = tmp_path / "s.sock"
    path.write_text("left by a bot that died")
    with Echo(path), localsock.connect(path, 2) as s:
        s.sendall(b"x\n")
        assert recv_line(s) == b"x\n"


def test_no_server_is_an_oserror(tmp_path, kind):
    with pytest.raises(OSError):
        localsock.connect(tmp_path / "absent.sock", 1)


@pytest.mark.parametrize("junk", ["", "not json", "[]", '{"port": "x", "token": "y"}',
                                  '{"port": 99999, "token": "y"}', '{"port": 80}'])
def test_a_file_that_names_no_server_is_an_oserror(tmp_path, monkeypatch, junk):
    monkeypatch.setenv("SESSIONPLATFORM_LOCALSOCK", "tcp")
    (tmp_path / "s.sock").write_text(junk)
    with pytest.raises(OSError):
        localsock.connect(tmp_path / "s.sock", 1)


def test_a_dead_server_is_an_oserror(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSIONPLATFORM_LOCALSOCK", "tcp")
    path = tmp_path / "s.sock"
    with Echo(path):
        left = path.read_text()
    path.write_text(left)
    with pytest.raises(OSError):
        localsock.connect(path, 5)


@pytest.mark.parametrize("first", [b"wrong\n", b"\n", b'{"probe": true}\n', b"x" * 5000])
def test_without_the_token_the_handler_never_runs(tmp_path, monkeypatch, first):
    monkeypatch.setenv("SESSIONPLATFORM_LOCALSOCK", "tcp")
    path = tmp_path / "s.sock"
    with Echo(path) as e:
        port = json.loads(path.read_text())["port"]
        with socket.create_connection(("127.0.0.1", port), 2) as s:
            s.sendall(first)
            try:
                assert s.recv(100) == b""
            except ConnectionError:
                pass    # closed with our bytes unread: a reset, on some hosts
        assert e.served == 0


def test_a_silent_stranger_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSIONPLATFORM_LOCALSOCK", "tcp")
    monkeypatch.setattr(localsock, "TOKEN_TIMEOUT_S", 0.2)
    path = tmp_path / "s.sock"
    with Echo(path) as e:
        port = json.loads(path.read_text())["port"]
        with socket.create_connection(("127.0.0.1", port), 5) as s:
            assert s.recv(100) == b""
        assert e.served == 0


def test_tcp_listens_on_loopback_only(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSIONPLATFORM_LOCALSOCK", "tcp")
    with Echo(tmp_path / "s.sock") as e:
        assert [s.getsockname()[0] for s in e.server.sockets] == ["127.0.0.1"]


def test_each_start_has_a_new_token(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSIONPLATFORM_LOCALSOCK", "tcp")
    path = tmp_path / "s.sock"
    tokens = set()
    for _ in range(2):
        with Echo(path):
            tokens.add(json.loads(path.read_text())["token"])
    assert len(tokens) == 2


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes; Windows has the profile folder's ACL")
def test_only_the_owner_can_read_it(tmp_path, kind):
    path = tmp_path / "s.sock"
    old = os.umask(0)
    try:
        with Echo(path):
            assert path.stat().st_mode & 0o777 == 0o600
    finally:
        os.umask(old)


def test_a_path_too_long_for_a_unix_socket_works_over_tcp(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSIONPLATFORM_LOCALSOCK", "tcp")
    from sessionplatform.paths import native
    deep = tmp_path / ("d" * 100) / ("e" * 100) / ("f" * 60)
    os.makedirs(native(deep))
    with Echo(deep / "s.sock"), localsock.connect(deep / "s.sock", 2) as s:
        s.sendall(b"x\n")
        assert recv_line(s) == b"x\n"


def test_the_kind_follows_the_os(monkeypatch):
    monkeypatch.delenv("SESSIONPLATFORM_LOCALSOCK", raising=False)
    assert localsock.kind() == ("tcp" if sys.platform == "win32" else "unix")


def test_a_server_starts_over_a_port_file_a_client_has_open(tmp_path, monkeypatch):
    """Windows refuses to unlink or replace a file that is open: the new server waits for the reader."""
    monkeypatch.setenv("SESSIONPLATFORM_LOCALSOCK", "tcp")
    path = tmp_path / "s.sock"
    path.write_text('{"port": 1, "token": "old"}')
    reader = open(path)
    threading.Timer(0.2, reader.close).start()

    async def main():
        server = await localsock.start_server(lambda r, w: None, path)
        server.close()
    asyncio.run(main())
    assert '"old"' not in path.read_text()
