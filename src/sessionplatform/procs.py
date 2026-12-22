"""Processes: is one alive, which are running, end one, start one that outlives us.

`probe(pid)` asks whether a process is alive, by `os.kill(pid, 0)`'s contract,
sending nothing anywhere.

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

`running()` is `ps -axww -o pid,ppid,args` with each process's start time: from
/proc on Linux, `ps` on other POSIX systems, and the kernel on Windows. It lists
only what this user may read. `argv` is the real argument list on Linux and
Windows; `ps` gives one string, so elsewhere it is that string split on spaces.

`without_launchers()` drops a process that only started another one in the list.
A Windows venv's python.exe is such a launcher: it runs the base python as a
child with the same arguments, so every script would be found twice.

`end(pid)` asks a process to stop (SIGTERM), `end(pid, hard=True)` kills it.
Windows has no SIGTERM for another process: there both end it at once, so ask
in some other way first (a stop file).

`DETACHED` are the `subprocess.Popen` arguments for a child that is not
interrupted with us and shows no console window.
"""

from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Iterable
from typing import Any, NamedTuple

__all__ = ["DETACHED", "Proc", "alive", "end", "probe", "running", "without_launchers"]


class Proc(NamedTuple):
    """One running process. `started` is epoch seconds, or None when unknown."""

    pid: int
    ppid: int
    argv: tuple[str, ...]
    started: float | None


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
    _GetProcessTimes = _kernel32.GetProcessTimes
    _GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    _GetProcessTimes.restype = wintypes.BOOL
    _LocalFree = _kernel32.LocalFree
    _LocalFree.argtypes = [ctypes.c_void_p]
    _LocalFree.restype = ctypes.c_void_p

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class _UNICODE_STRING(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", ctypes.c_void_p),
        ]

    _TH32CS_SNAPPROCESS = 0x2
    _INVALID_HANDLE = ctypes.c_void_p(-1).value
    _Snapshot = _kernel32.CreateToolhelp32Snapshot
    _Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _Snapshot.restype = wintypes.HANDLE
    _First = _kernel32.Process32FirstW
    _Next = _kernel32.Process32NextW
    for _f in (_First, _Next):
        _f.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        _f.restype = wintypes.BOOL
    _PROCESS_COMMAND_LINE = 60  # ProcessCommandLineInformation, Windows 8.1 and later
    _Query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
    _Query.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    ]
    _Query.restype = wintypes.LONG
    _ToArgv = ctypes.WinDLL("shell32", use_last_error=True).CommandLineToArgvW
    _ToArgv.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    _ToArgv.restype = ctypes.c_void_p
    #: 1601-01-01 to 1970-01-01, in seconds (a FILETIME counts from the first)
    _FILETIME_EPOCH = 11644473600

    DETACHED: dict[str, Any] = {
        "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    }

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

    def _pids() -> list[tuple[int, int]]:
        """Every process as (pid, parent pid)."""
        snap = _Snapshot(_TH32CS_SNAPPROCESS, 0)
        if snap in (None, _INVALID_HANDLE):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            out = []
            more = _First(snap, ctypes.byref(entry))
            while more:
                out.append((entry.th32ProcessID, entry.th32ParentProcessID))
                more = _Next(snap, ctypes.byref(entry))
            return out
        finally:
            _CloseHandle(snap)

    def _command_line(handle: int) -> str:
        need = wintypes.ULONG(0)
        _Query(handle, _PROCESS_COMMAND_LINE, None, 0, ctypes.byref(need))
        if not need.value:
            return ""
        buf = ctypes.create_string_buffer(need.value)
        if _Query(handle, _PROCESS_COMMAND_LINE, buf, need.value, ctypes.byref(need)) < 0:
            return ""
        text = _UNICODE_STRING.from_buffer(buf)
        # Length is in bytes; Buffer points into buf, after the structure
        return ctypes.wstring_at(text.Buffer, text.Length // 2) if text.Buffer else ""

    def _split(line: str) -> tuple[str, ...]:
        """The arguments as the program itself was given them."""
        if not line.strip():
            return ()
        n = ctypes.c_int(0)
        got = _ToArgv(line, ctypes.byref(n))
        if not got:
            return tuple(line.split())
        try:
            return tuple(ctypes.cast(got, ctypes.POINTER(wintypes.LPWSTR))[: n.value])
        finally:
            _LocalFree(got)

    def _started(handle: int) -> float | None:
        made, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not _GetProcessTimes(handle, *(ctypes.byref(t) for t in (made, ended, kernel, user))):
            return None
        ticks = (made.dwHighDateTime << 32) | made.dwLowDateTime
        return ticks / 1e7 - _FILETIME_EPOCH

    def running() -> list[Proc]:
        """The processes this user may read, with their arguments."""
        out = []
        for pid, ppid in _pids():
            handle = _OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid) if pid else None
            if not handle:
                continue
            try:
                argv = _split(_command_line(handle))
                if argv:
                    out.append(Proc(pid, ppid, argv, _started(handle)))
            finally:
                _CloseHandle(handle)
        return out

else:
    DETACHED = {"start_new_session": True}

    def probe(pid: int) -> None:
        """`os.kill(pid, 0)`: raises ProcessLookupError or PermissionError."""
        os.kill(pid, 0)

    def _linux() -> list[Proc]:
        with open("/proc/stat", encoding="ascii") as f:
            boot = next(int(x.split()[1]) for x in f if x.startswith("btime "))
        tick = os.sysconf("SC_CLK_TCK")
        out = []
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/cmdline", "rb") as f:
                    raw = f.read()
                with open(f"/proc/{name}/stat", "rb") as f:
                    # the name, field 2, is in brackets and may hold spaces or brackets
                    rest = f.read().rpartition(b")")[2].split()
            except OSError:  # it ended while we looked, or it is not ours to read
                continue
            if raw and len(rest) > 19 and rest[0] != b"Z":
                argv = tuple(os.fsdecode(a) for a in raw.removesuffix(b"\0").split(b"\0"))
                out.append(Proc(int(name), int(rest[1]), argv, boot + int(rest[19]) / tick))
        return out

    def _elapsed(text: str) -> int:
        """`ps`'s etime, [[dd-]hh:]mm:ss, in seconds."""
        days, _, clock = text.rpartition("-")
        total = 0
        for part in clock.split(":"):
            total = total * 60 + int(part)
        return int(days or 0) * 86400 + total

    def _ps() -> list[Proc]:
        import time

        got = subprocess.run(
            ["ps", "-axww", "-o", "pid=,ppid=,stat=,etime=,args="],
            capture_output=True, text=True, errors="replace", timeout=10, check=False,
        ).stdout
        now, out = time.time(), []
        for line in got.splitlines():
            part = line.split(None, 4)
            if len(part) < 5 or part[2].startswith("Z"):
                continue
            try:
                out.append(
                    Proc(int(part[0]), int(part[1]), tuple(part[4].split()),
                         now - _elapsed(part[3]))
                )
            except ValueError:
                continue
        return out

    def running() -> list[Proc]:
        """The running processes, with their arguments (a zombie has ended)."""
        return _linux() if os.path.exists("/proc/self/stat") else _ps()


def without_launchers(found: Iterable[Proc]) -> list[Proc]:
    """FOUND without each process whose child is in FOUND too, with the same arguments
    (the program's own name aside: a launcher and what it runs differ there)."""
    found = list(found)
    started = {(p.ppid, p.argv[1:]) for p in found}
    return [p for p in found if (p.pid, p.argv[1:]) not in started]


def alive(pid: int) -> bool:
    """Is PID a live process, whoever owns it?"""
    try:
        probe(pid)
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True


def end(pid: int, *, hard: bool = False) -> bool:
    """Ask PID to stop (SIGTERM), or HARD: kill it. False when it could not be signalled.
    On Windows both end it at once."""
    try:
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM) if hard else signal.SIGTERM)
    except OSError:  # gone already, or not ours
        return False
    return True
