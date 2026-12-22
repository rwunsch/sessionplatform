"""A folder that is its owner's alone, on POSIX and Windows.

`mkdir(path)` makes ONE level, as `os.mkdir` does (`FileExistsError` when
something is there, `FileNotFoundError` with no parent), and only the account
that made it can open it. On POSIX that is mode 0700 whatever the umask.

On Windows it is an access list that names the account itself, and SYSTEM and
the Administrators. `os.mkdir(path, 0o700)` is not enough there: it lets in
the folder's OWNER, and what an elevated process makes is owned by the
Administrators group, so the same person's ordinary processes were locked out
of a mail box they had made from an administrator's prompt. Everything made
inside inherits the list.

`make(path, parents=False, exist_ok=False)` is `Path(path).mkdir(mode=0o700,
...)` made that way: PARENTS makes missing parents plainly (the default mode),
as `Path.mkdir` does, and with EXIST_OK a folder already there is left as it is.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import paths

__all__ = ["make", "mkdir"]

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _SecurityAttributes(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    _OpenProcessToken = _advapi32.OpenProcessToken
    _OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _OpenProcessToken.restype = wintypes.BOOL
    _GetTokenInformation = _advapi32.GetTokenInformation
    _GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _GetTokenInformation.restype = wintypes.BOOL
    _ConvertSidToStringSidW = _advapi32.ConvertSidToStringSidW
    _ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    _ConvertSidToStringSidW.restype = wintypes.BOOL
    _ToDescriptor = _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    _ToDescriptor.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    _ToDescriptor.restype = wintypes.BOOL
    _CreateDirectoryW = _kernel32.CreateDirectoryW
    _CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_SecurityAttributes)]
    _CreateDirectoryW.restype = wintypes.BOOL
    _LocalFree = _kernel32.LocalFree
    _LocalFree.argtypes = [ctypes.c_void_p]
    _LocalFree.restype = ctypes.c_void_p
    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = [wintypes.HANDLE]

    _TOKEN_QUERY, _TOKEN_USER, _SDDL_REVISION_1 = 0x0008, 1, 1

    def _user_sid() -> str:
        """This process's account, as S-1-..."""
        token = wintypes.HANDLE()
        if not _OpenProcessToken(wintypes.HANDLE(-1), _TOKEN_QUERY, ctypes.byref(token)):   # -1: this process
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            size = wintypes.DWORD()
            _GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))
            buf = ctypes.create_string_buffer(size.value)
            if not _GetTokenInformation(token, _TOKEN_USER, buf, size, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]   # TOKEN_USER starts with the SID's address
            text = ctypes.c_void_p()
            if not _ConvertSidToStringSidW(sid, ctypes.byref(text)):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                return ctypes.wstring_at(text.value)
            finally:
                _LocalFree(text)
        finally:
            _CloseHandle(token)

    def mkdir(path: str | os.PathLike[str]) -> None:
        who = _user_sid()
        everything = "".join(f"(A;OICI;FA;;;{sid})" for sid in ("SY", "BA", who))
        descriptor = ctypes.c_void_p()
        if not _ToDescriptor(f"O:{who}D:P{everything}", _SDDL_REVISION_1, ctypes.byref(descriptor), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            sa = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
            if not _CreateDirectoryW(paths.native(path), ctypes.byref(sa)):
                code = ctypes.get_last_error()
                raise OSError(None, ctypes.FormatError(code).strip(), os.fspath(path), code)
        finally:
            _LocalFree(descriptor)

else:

    def mkdir(path: str | os.PathLike[str]) -> None:
        os.mkdir(path, 0o700)
        os.chmod(path, 0o700)           # mkdir's mode is masked by the umask


def make(path: str | os.PathLike[str], parents: bool = False, exist_ok: bool = False) -> None:
    try:
        mkdir(path)
    except FileNotFoundError:
        above = Path(path).parent
        if not parents or above == Path(path):
            raise
        above.mkdir(parents=True, exist_ok=True)
        make(path, exist_ok=exist_ok)
    except FileExistsError:
        if not exist_ok or not os.path.isdir(paths.native(path)):
            raise
