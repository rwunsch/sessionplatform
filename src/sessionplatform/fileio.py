"""Reads and writes at an offset with `os.pread`/`os.pwrite`'s contract, on POSIX and Windows.

Callers write `from sessionplatform import fileio` and then `fileio.pread(fd, n,
offset)` exactly as they would with `os`. On POSIX these *are* `os.pread` and
`os.pwrite`.

Windows has neither, so there it is a seek, a read or write, and a seek back.
Two differences follow:

- it is not atomic against another user of the SAME descriptor (another process,
  or another `os.open` of the file, has its own position and is not affected);
- the bytes are the file's own: a descriptor opened in Windows' text mode is
  switched to binary for the call, so no newline is translated.
"""

from __future__ import annotations

import os

__all__ = ["BINARY", "NOFOLLOW", "NONBLOCK", "pread", "pwrite"]

#: `os.open` flags for code that runs on both. NOFOLLOW and NONBLOCK are
#: os.O_NOFOLLOW and os.O_NONBLOCK on POSIX and 0 on Windows, which has
#: neither (there a symlink needs a privilege to make, and there are no FIFOs
#: to block on). BINARY is os.O_BINARY on Windows and 0 on POSIX: without it
#: os.open is in text mode there, and every 0x0A written becomes 0x0D 0x0A.
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
NONBLOCK = getattr(os, "O_NONBLOCK", 0)
BINARY = getattr(os, "O_BINARY", 0)

if os.name == "nt":
    import msvcrt
    from collections.abc import Callable
    from typing import TypeVar

    _T = TypeVar("_T")

    def _at(fd: int, offset: int, call: Callable[[], _T]) -> _T:
        if offset < 0:
            raise OSError(22, "Invalid argument")
        mode = msvcrt.setmode(fd, os.O_BINARY)
        try:
            before = os.lseek(fd, 0, os.SEEK_CUR)
            os.lseek(fd, offset, os.SEEK_SET)
            try:
                return call()
            finally:
                os.lseek(fd, before, os.SEEK_SET)
        finally:
            msvcrt.setmode(fd, mode)

    def pread(fd: int, n: int, offset: int) -> bytes:
        """`os.pread(fd, n, offset)` for Windows; see the module docstring."""
        return _at(fd, offset, lambda: os.read(fd, n))

    def pwrite(fd: int, data: bytes, offset: int) -> int:
        """`os.pwrite(fd, data, offset)` for Windows; see the module docstring."""
        return _at(fd, offset, lambda: os.write(fd, data))

else:
    from os import pread, pwrite
