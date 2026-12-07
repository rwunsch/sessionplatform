"""Paths the OS accepts however long they are.

Windows refuses a path of 260 characters or more (248 for a directory being
made) unless the machine has LongPathsEnabled, which is off by default and
off on the test VM (V97: a 341-character path fails with WinError 3). The
`\\\\?\\` prefix lifts the limit on every Windows, with or without that switch.

The prefix also turns off Windows' own path normalising: after it, '/' is not
a separator and '..' is a real name. So `windows_extended` normalises first,
and only adds the prefix to a path long enough to need it, so short paths stay
exactly as they were (in error messages, logs, and paths compared as text).

`native(path)` is the one call sites use: on POSIX it is `str(path)`; on
Windows it makes the path absolute and applies `windows_extended`.
"""

from __future__ import annotations

import ntpath
import os

__all__ = ["native", "windows_extended"]

_PREFIX = "\\\\?\\"
_UNC_PREFIX = "\\\\?\\UNC\\"
# CreateDirectoryW's limit is MAX_PATH minus room for an 8.3 file name; using it
# for every path means a directory and the files in it are treated the same.
_LIMIT = 248


def windows_extended(path: str) -> str:
    """PATH (an absolute Windows path) in the form Windows accepts at any length.

    A path shorter than the limit is returned normalised but unprefixed; a
    longer one gets `\\\\?\\` (or `\\\\?\\UNC\\` for `\\\\server\\share`). A path
    already in that form is returned unchanged. A relative or drive-relative
    path raises ValueError: the prefix cannot be applied to it safely.
    """
    if path.startswith(_PREFIX):
        return path
    drive, rest = ntpath.splitdrive(path)
    if not drive or not rest.startswith(("\\", "/")):
        raise ValueError(f"not an absolute Windows path: {path!r}")
    norm = ntpath.normpath(path)
    if len(norm) < _LIMIT:
        return norm
    if norm.startswith("\\\\"):
        return _UNC_PREFIX + norm[2:]
    return _PREFIX + norm


def native(path: str | os.PathLike[str]) -> str:
    """PATH as a string this OS's file calls accept, whatever its length."""
    s = os.fspath(path)
    if os.name != "nt":
        return s
    return windows_extended(os.path.abspath(s))
