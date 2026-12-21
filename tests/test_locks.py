"""`sessionplatform.locks`: one flock contract on POSIX and Windows.

Every contended case runs in a second process, because flock-style locks are
per open file description (POSIX) or per handle (Windows), and a test that
contends with itself proves nothing.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from sessionplatform import locks

# The child: open PATH, take OP (an int, 0 = no lock), report via exit code.
#   0 = got it (or read the expected bytes), 11 = BlockingIOError,
#   3 = read something else. MODE "die" exits holding the lock.
_CHILD = textwrap.dedent(
    """
    import os, sys
    from sessionplatform import locks
    path, op, mode = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    fd = os.open(path, os.O_RDONLY if mode == "read" else os.O_RDWR)
    if mode == "read":
        sys.exit(0 if os.read(fd, 100) == b"0123456789" else 3)
    try:
        locks.flock(fd, op)
    except BlockingIOError:
        sys.exit(11)
    if mode == "die":
        os._exit(0)
    sys.exit(0)
    """
)


def _child(path: Path, op: int, mode: str = "rw") -> int:
    return subprocess.run(
        [sys.executable, "-c", _CHILD, str(path), str(op), mode], check=False, timeout=30
    ).returncode


@pytest.fixture
def target(tmp_path: Path):
    path = tmp_path / "lockfile"
    path.write_bytes(b"")
    fd = os.open(path, os.O_RDWR)
    yield path, fd
    try:
        locks.flock(fd, locks.LOCK_UN)
    except OSError:
        pass
    os.close(fd)


def test_exclusive_excludes_exclusive_nonblocking(target):
    path, fd = target
    locks.flock(fd, locks.LOCK_EX)
    assert _child(path, locks.LOCK_EX | locks.LOCK_NB) == 11


def test_exclusive_excludes_shared(target):
    path, fd = target
    locks.flock(fd, locks.LOCK_EX)
    assert _child(path, locks.LOCK_SH | locks.LOCK_NB) == 11


def test_shared_and_shared_coexist(target):
    path, fd = target
    locks.flock(fd, locks.LOCK_SH)
    assert _child(path, locks.LOCK_SH | locks.LOCK_NB) == 0


def test_unlock_lets_the_other_in(target):
    path, fd = target
    locks.flock(fd, locks.LOCK_EX)
    locks.flock(fd, locks.LOCK_UN)
    assert _child(path, locks.LOCK_EX | locks.LOCK_NB) == 0


def test_nonblocking_in_the_same_process_raises_blockingioerror(target):
    path, fd = target
    other = os.open(path, os.O_RDWR)
    try:
        locks.flock(fd, locks.LOCK_EX)
        with pytest.raises(BlockingIOError):
            locks.flock(other, locks.LOCK_EX | locks.LOCK_NB)
    finally:
        os.close(other)


def test_lock_dies_with_the_process(target):
    path, fd = target
    assert _child(path, locks.LOCK_EX, "die") == 0
    locks.flock(fd, locks.LOCK_EX | locks.LOCK_NB)  # must not raise


def test_locked_file_stays_readable_and_writable(target):
    # Windows byte-range locks are mandatory: a lock over real bytes would
    # block every other reader. The lock must sit beyond any real byte.
    path, fd = target
    locks.flock(fd, locks.LOCK_EX)
    os.write(fd, b"0123456789")
    os.lseek(fd, 0, os.SEEK_SET)
    assert os.read(fd, 100) == b"0123456789"
    assert _child(path, 0, "read") == 0


def test_blocking_exclusive_waits_then_gets_it(target):
    path, fd = target
    locks.flock(fd, locks.LOCK_EX)
    proc = subprocess.Popen([sys.executable, "-c", _CHILD, str(path), str(locks.LOCK_EX), "rw"])
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            proc.wait(timeout=0.5)
        locks.flock(fd, locks.LOCK_UN)
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()


@pytest.mark.skipif(os.name == "nt", reason="fcntl exists only on POSIX")
def test_constants_and_function_are_fcntls_on_posix():
    import fcntl

    assert (locks.LOCK_SH, locks.LOCK_EX, locks.LOCK_NB, locks.LOCK_UN) == (
        fcntl.LOCK_SH,
        fcntl.LOCK_EX,
        fcntl.LOCK_NB,
        fcntl.LOCK_UN,
    )
    assert locks.flock is fcntl.flock


def test_a_file_object_locks_like_its_descriptor(tmp_path):
    path = tmp_path / "f"
    with open(path, "w") as one, open(path) as two:
        locks.flock(one, locks.LOCK_EX)
        with pytest.raises(BlockingIOError):
            locks.flock(two, locks.LOCK_EX | locks.LOCK_NB)


def test_open_dir_locks_a_folder_and_leaves_nothing_in_it(tmp_path):
    folder = tmp_path / "d"
    folder.mkdir()
    one, two = locks.open_dir(folder), locks.open_dir(tmp_path / "d" / ".." / "d")
    try:
        locks.flock(one, locks.LOCK_EX)
        with pytest.raises(BlockingIOError):
            locks.flock(two, locks.LOCK_SH | locks.LOCK_NB)
        assert list(folder.iterdir()) == []
        folder.rename(tmp_path / "moved")       # a held lock never stops the move
    finally:
        os.close(one)
        os.close(two)


def test_open_dir_refuses_what_is_no_folder(tmp_path):
    (tmp_path / "file").write_text("")
    with pytest.raises(FileNotFoundError):
        locks.open_dir(tmp_path / "none")
    with pytest.raises(NotADirectoryError):
        locks.open_dir(tmp_path / "file")
