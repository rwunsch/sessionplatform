"""Who this process runs as, from the operating system, never from the environment.

The family reads the account's name and home where an agent must not be able
to move the answer by setting an environment variable. On POSIX that is the
password database (`pwd`), not `$USER` or `$HOME`. On Windows it is the
process token's user name (`GetUserNameW`) and the profile folder the shell
records for that user (`SHGetKnownFolderPath(FOLDERID_Profile)`), not
`%USERNAME%` or `%USERPROFILE%`.

- `login_name()`: the account's name, or None when the system has none for it.
- `home_dir()`: the account's home directory.
- `is_superuser()`: uid 0 on POSIX; always False on Windows, which has no
  single superuser account (an elevated token is still the person's own).
"""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["home_dir", "is_superuser", "login_name"]

if os.name == "nt":
    import ctypes
    import uuid
    from ctypes import wintypes

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _GetUserNameW = _advapi32.GetUserNameW
    _GetUserNameW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _GetUserNameW.restype = wintypes.BOOL

    _shell32 = ctypes.WinDLL("shell32")
    _ole32 = ctypes.WinDLL("ole32")

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    def _guid(text: str) -> _GUID:
        u = uuid.UUID(text)
        g = _GUID(u.time_low, u.time_mid, u.time_hi_version)
        g.Data4[:] = u.bytes[8:]
        return g

    _FOLDERID_PROFILE = _guid("{5E6C858F-0E22-4760-9AFE-EA3317B67173}")
    _SHGetKnownFolderPath = _shell32.SHGetKnownFolderPath
    _SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(_GUID),
        wintypes.DWORD,
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    _SHGetKnownFolderPath.restype = ctypes.c_long
    _CoTaskMemFree = _ole32.CoTaskMemFree
    _CoTaskMemFree.argtypes = [ctypes.c_void_p]

    def login_name() -> str | None:
        size = wintypes.DWORD(257)
        buf = ctypes.create_unicode_buffer(size.value)
        if not _GetUserNameW(buf, ctypes.byref(size)):
            return None
        return buf.value or None

    def home_dir() -> Path:
        out = ctypes.c_wchar_p()
        hr = _SHGetKnownFolderPath(ctypes.byref(_FOLDERID_PROFILE), 0, None, ctypes.byref(out))
        try:
            if hr != 0:
                raise OSError(f"SHGetKnownFolderPath(FOLDERID_Profile) failed: 0x{hr & 0xFFFFFFFF:08X}")
            return Path(out.value)
        finally:
            _CoTaskMemFree(out)

    def is_superuser() -> bool:
        return False

else:
    import pwd

    def login_name() -> str | None:
        try:
            return pwd.getpwuid(os.getuid()).pw_name
        except KeyError:
            return None

    def home_dir() -> Path:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)

    def is_superuser() -> bool:
        return os.getuid() == 0
