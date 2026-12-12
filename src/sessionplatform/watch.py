"""Wait for a change to one directory's listing, on every OS.

`Waiter(path).wait(seconds)` returns when a name is added to, removed from or
renamed within PATH (made by any process), or when SECONDS run out, whichever
is first. It says nothing about WHAT changed: the caller lists the directory
itself either way, and the change only decides how soon. `close()` lets go.

Three kinds, picked by `watch_kind()`:

- `kqueue` (macOS, BSD): `select.kqueue`, NOTE_WRITE on the directory.
- `inotify` (Linux): libc's inotify through ctypes, create / delete / move.
- `poll` (everywhere else, Windows included): every `POLL_INTERVAL` seconds
  (or less, to end on time) the directory's `os.scandir` name set is
  compared with the set seen when the last wait ended. A change shows within
  POLL_INTERVAL. A file written to in place, keeping its name, is NOT a
  change here; the event kinds do not report it either.

`SESSIONPLATFORM_WATCH=poll` forces `poll` on any OS (tests; a file system
whose events do not reach this machine). Any other value is ignored: the
native kind cannot be forced onto a platform without it.

Everything is in this process (a descriptor, or nothing at all for poll):
there is no child process to orphan. Nothing here reads, moves or claims a
file. Poll opens PATH through `paths.native`, so a directory past Windows'
260-character limit is watched like any other. On Windows nothing from
inotify or kqueue is imported or loaded: the inotify lookup only runs on
Linux, and kqueue is only touched where `select` has it.

A directory removed while watched: the event kinds return from `wait`, and
poll raises the OSError of its scan; either way the caller's next listing
fails the same way.
"""

from __future__ import annotations

import os
import select
import sys
import time
from pathlib import Path
from typing import Literal

from sessionplatform import paths

__all__ = ["POLL_INTERVAL", "WATCH_VAR", "Waiter", "watch_kind"]

Kind = Literal["kqueue", "inotify", "poll"]

#: Seconds between two scans of the poll kind.
POLL_INTERVAL = 0.5
#: Set to "poll" to force the poll kind on any OS.
WATCH_VAR = "SESSIONPLATFORM_WATCH"

_INOTIFY: object | None = None
#: <sys/inotify.h>: what changes a directory's listing (kqueue's NOTE_WRITE on
#: a directory fires for the same four).
_IN_CREATE, _IN_DELETE = 0x100, 0x200
_IN_MOVED_FROM, _IN_MOVED_TO = 0x40, 0x80
_IN_ONLYDIR = 0x01000000
_IN_MASK = _IN_CREATE | _IN_DELETE | _IN_MOVED_FROM | _IN_MOVED_TO | _IN_ONLYDIR
# Linux values as defaults, so the module imports where os lacks them (Windows).
_IN_NONBLOCK = getattr(os, "O_NONBLOCK", 0o4000)
_IN_CLOEXEC = getattr(os, "O_CLOEXEC", 0o2000000)


def _inotify_lib():
    """libc's inotify calls through ctypes (Linux), or None where there are
    none. Looked up once, on first use; never on a platform other than Linux."""
    global _INOTIFY
    if _INOTIFY is None:
        _INOTIFY = False
        if sys.platform.startswith("linux"):
            try:
                import ctypes
                import ctypes.util

                libc = ctypes.CDLL(
                    ctypes.util.find_library("c") or "libc.so.6", use_errno=True
                )
                libc.inotify_init1.argtypes = [ctypes.c_int]
                libc.inotify_init1.restype = ctypes.c_int
                libc.inotify_add_watch.argtypes = [
                    ctypes.c_int,
                    ctypes.c_char_p,
                    ctypes.c_uint32,
                ]
                libc.inotify_add_watch.restype = ctypes.c_int
                _INOTIFY = libc
            except (OSError, AttributeError):
                _INOTIFY = False
    return _INOTIFY or None


def _ctypes_errno() -> int:
    import ctypes

    return ctypes.get_errno()


def watch_kind() -> Kind:
    """'kqueue' (macOS, BSD), 'inotify' (Linux), else 'poll'; 'poll' anywhere
    when SESSIONPLATFORM_WATCH is 'poll'."""
    if os.environ.get(WATCH_VAR) == "poll":
        return "poll"
    if hasattr(select, "kqueue"):
        return "kqueue"
    if _inotify_lib() is not None:
        return "inotify"
    return "poll"


class Waiter:
    """A watch on one directory. `wait(seconds)` returns on a change to its
    listing or when SECONDS run out; `close()` releases it (twice is fine).
    A missing directory raises FileNotFoundError when the Waiter is made."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.kind: Kind = watch_kind()
        self._path = paths.native(Path(path))
        self._fd: int | None = None
        self._kq = None
        if self.kind == "poll":
            self._seen = self._names()
        elif self.kind == "kqueue":
            # O_EVTONLY (macOS): a watch-only descriptor that does not pin the
            # volume. The kqueue holds it for the life of the wait.
            self._fd = os.open(self._path, os.O_RDONLY | getattr(os, "O_EVTONLY", 0))
            try:
                self._kq = select.kqueue()
                self._kq.control(
                    [
                        select.kevent(
                            self._fd,
                            filter=select.KQ_FILTER_VNODE,
                            flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                            fflags=select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND,
                        )
                    ],
                    0,
                    0,
                )
            except BaseException:
                self.close()
                raise
        else:
            libc = _inotify_lib()
            fd = libc.inotify_init1(_IN_NONBLOCK | _IN_CLOEXEC)
            if fd < 0:
                err = _ctypes_errno()
                raise OSError(err, os.strerror(err), self._path)
            if libc.inotify_add_watch(fd, os.fsencode(self._path), _IN_MASK) < 0:
                err = _ctypes_errno()
                os.close(fd)
                raise OSError(err, os.strerror(err), self._path)
            self._fd = fd

    def _names(self) -> frozenset[str]:
        with os.scandir(self._path) as entries:
            return frozenset(e.name for e in entries)

    def wait(self, seconds: float) -> None:
        """Return on a change, or after SECONDS (at once when SECONDS <= 0
        and nothing changed). A change since the last wait ended counts."""
        seconds = max(0.0, seconds)
        if self.kind == "poll":
            self._poll(seconds)
        elif self.kind == "kqueue":
            self._kq.control(None, 1, seconds)
        else:
            ready, _, _ = select.select([self._fd], [], [], seconds)
            if ready:
                # Drain every queued event: the caller lists the directory itself.
                try:
                    while os.read(self._fd, 65536):
                        pass
                except BlockingIOError:
                    pass

    def _poll(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while True:
            names = self._names()
            if names != self._seen:
                self._seen = names
                return
            left = deadline - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, POLL_INTERVAL))

    def close(self) -> None:
        kq, self._kq = self._kq, None
        if kq is not None:
            kq.close()
        fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)
