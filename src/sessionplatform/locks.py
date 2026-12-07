"""Advisory whole-file locks with `fcntl.flock`'s contract, on POSIX and Windows.

Callers write `from sessionplatform import locks` and then `locks.flock(fd,
locks.LOCK_EX)` exactly as they would with `fcntl`:

- `LOCK_SH` / `LOCK_EX` take a shared / exclusive lock and block until granted;
- `| LOCK_NB` raises `BlockingIOError` instead of blocking;
- `LOCK_UN` releases;
- the lock goes away when the process dies.

On POSIX this module *is* `fcntl.flock` and its constants, re-exported.

On Windows it is `LockFileEx` over ONE byte at offset 0x7FFFFFFF_FFFFFFFE.
Windows byte-range locks are mandatory: a lock over a file's real bytes would
make every other reader and writer fail. A byte that no file ever reaches
gives the advisory behaviour flock callers expect, and the file stays
readable and writable by everyone while it is held.
"""

from __future__ import annotations

import os

__all__ = ["LOCK_EX", "LOCK_NB", "LOCK_SH", "LOCK_UN", "flock"]

if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8

    _LOCKFILE_FAIL_IMMEDIATELY = 0x1
    _LOCKFILE_EXCLUSIVE_LOCK = 0x2
    _ERROR_LOCK_VIOLATION = 33
    _ERROR_IO_PENDING = 997
    _OFFSET_LOW, _OFFSET_HIGH = 0xFFFFFFFE, 0x7FFFFFFF

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _LockFileEx = _kernel32.LockFileEx
    _LockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_OVERLAPPED),
    ]
    _LockFileEx.restype = wintypes.BOOL
    _UnlockFileEx = _kernel32.UnlockFileEx
    _UnlockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_OVERLAPPED),
    ]
    _UnlockFileEx.restype = wintypes.BOOL

    def _overlapped() -> _OVERLAPPED:
        return _OVERLAPPED(0, 0, _OFFSET_LOW, _OFFSET_HIGH, None)

    def flock(fd: int, operation: int) -> None:
        """`fcntl.flock(fd, operation)` for Windows; see the module docstring."""
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(fd))
        if operation & LOCK_UN:
            if not _UnlockFileEx(handle, 0, 1, 0, ctypes.byref(_overlapped())):
                raise ctypes.WinError(ctypes.get_last_error())
            return
        if not operation & (LOCK_SH | LOCK_EX):
            raise ValueError(f"flock: operation {operation!r} names no lock")
        flags = _LOCKFILE_EXCLUSIVE_LOCK if operation & LOCK_EX else 0
        if operation & LOCK_NB:
            flags |= _LOCKFILE_FAIL_IMMEDIATELY
        if not _LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(_overlapped())):
            err = ctypes.get_last_error()
            if err in (_ERROR_LOCK_VIOLATION, _ERROR_IO_PENDING):
                raise BlockingIOError(err, "the file is locked by another holder")
            raise ctypes.WinError(err)

else:
    from fcntl import LOCK_EX, LOCK_NB, LOCK_SH, LOCK_UN, flock
