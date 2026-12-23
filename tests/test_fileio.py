"""`fileio.pread`/`pwrite`: `os`'s contract on every host."""

import os

import pytest

from sessionplatform import fileio


@pytest.fixture
def fd(tmp_path):
    fd = os.open(tmp_path / "f", os.O_RDWR | os.O_CREAT, 0o600)  # as callers do: no O_BINARY
    yield fd
    os.close(fd)


def test_a_write_lands_at_its_offset_and_reads_back(fd):
    assert fileio.pwrite(fd, b"0000001\n", 0) == 8
    assert fileio.pwrite(fd, b"9", 6) == 1
    assert fileio.pread(fd, 100, 0) == b"0000009\n"
    assert fileio.pread(fd, 3, 5) == b"09\n"


def test_the_descriptors_position_does_not_move(fd):
    fileio.pwrite(fd, b"abcdef", 0)
    os.lseek(fd, 2, os.SEEK_SET)
    fileio.pread(fd, 3, 0)
    fileio.pwrite(fd, b"X", 5)
    assert os.lseek(fd, 0, os.SEEK_CUR) == 2


def test_past_the_end_reads_nothing(fd):
    assert fileio.pread(fd, 8, 0) == b""
    fileio.pwrite(fd, b"ab", 0)
    assert fileio.pread(fd, 8, 50) == b""


def test_newlines_are_the_files_own_bytes(fd, tmp_path):
    fileio.pwrite(fd, b"a\nb\r\n", 0)
    assert (tmp_path / "f").read_bytes() == b"a\nb\r\n"
    assert fileio.pread(fd, 100, 0) == b"a\nb\r\n"


def test_a_negative_offset_is_refused(fd):
    with pytest.raises(OSError):
        fileio.pread(fd, 1, -1)


def test_open_flags_are_the_os_own_or_zero():
    assert fileio.NOFOLLOW == getattr(os, "O_NOFOLLOW", 0)
    assert fileio.NONBLOCK == getattr(os, "O_NONBLOCK", 0)
    assert fileio.BINARY == getattr(os, "O_BINARY", 0)


def test_a_binary_write_through_os_open_keeps_every_byte(tmp_path):
    data = bytes(range(256)) + b"\n\r\n"
    p = tmp_path / "f"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | fileio.BINARY, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    assert p.read_bytes() == data
