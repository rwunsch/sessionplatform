"""The info part of a Maildir file name, on every OS.

A Maildir name is `<unique><sep>2,<flags>`, flags sorted (D draft, F flagged,
P passed, R replied, S seen, T trashed). The usual separator is ':', which NTFS
forbids in a file name, so on Windows it is '!' (the choice other Windows
Maildir tools make; spike S2 measured it works on NTFS).

Readers accept either separator on every OS, so a mailbox copied between
machines still reads. Writers use `INFO_SEP`, this OS's own.
"""

from __future__ import annotations

import os
import re

__all__ = ["INFO_SEP", "flags", "split_info", "with_info"]

INFO_SEP = "!" if os.name == "nt" else ":"

_INFO = re.compile(r"[:!](2,[A-Za-z]*)$")


def split_info(name: str) -> tuple[str, str | None]:
    """("unique", "2,FLAGS") for NAME with either separator; (NAME, None) with no info."""
    m = _INFO.search(name)
    if m is None:
        return name, None
    return name[: m.start()], m.group(1)


def flags(name: str) -> str:
    """NAME's flags ("" when it has no info)."""
    info = split_info(name)[1]
    return "" if info is None else info[2:]


def with_info(base: str, flag_chars: str) -> str:
    """BASE with info carrying FLAG_CHARS, sorted, in this OS's separator."""
    return f"{base}{INFO_SEP}2,{''.join(sorted(flag_chars))}"
