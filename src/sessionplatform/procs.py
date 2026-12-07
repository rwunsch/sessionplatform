"""Is a process alive? `os.kill(pid, 0)`'s contract, sending nothing anywhere.

`probe(pid)` returns None when PID is a live process and raises like
`os.kill(pid, 0)` does on POSIX:

- `ProcessLookupError`: no such process (or it has exited);
- `PermissionError`: it exists, but belongs to someone this process may not
  signal (callers treat that as alive).

On POSIX it IS `os.kill(pid, 0)`. On Windows `os.kill(pid, 0)` must never be
used as a probe: signal 0 there is CTRL_C_EVENT, which interrupts every
process attached to the console. Windows asks the kernel instead:
`OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)`, then `GetExitCodeProcess`,
which reports STILL_ACTIVE for a running process.
"""

from __future__ import annotations

import os

__all__ = ["probe"]

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259
    _ERROR_ACCESS_DENIED = 5

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _OpenProcess = _kernel32.OpenProcess
    _OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _OpenProcess.restype = wintypes.HANDLE
    _GetExitCodeProcess = _kernel32.GetExitCodeProcess
    _GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _GetExitCodeProcess.restype = wintypes.BOOL
    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = [wintypes.HANDLE]
    _CloseHandle.restype = wintypes.BOOL

    def probe(pid: int) -> None:
        """`os.kill(pid, 0)` for Windows, without sending CTRL_C_EVENT."""
        if pid <= 0 or pid > 0xFFFFFFFF:
            raise ProcessLookupError(3, "No such process")
        handle = _OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            if err == _ERROR_ACCESS_DENIED:
                raise PermissionError(1, "Operation not permitted")
            raise ProcessLookupError(3, "No such process")
        try:
            code = wintypes.DWORD()
            if not _GetExitCodeProcess(handle, ctypes.byref(code)):
                raise ctypes.WinError(ctypes.get_last_error())
            if code.value != _STILL_ACTIVE:
                raise ProcessLookupError(3, "No such process")
        finally:
            _CloseHandle(handle)

else:

    def probe(pid: int) -> None:
        """`os.kill(pid, 0)`: raises ProcessLookupError or PermissionError."""
        os.kill(pid, 0)
