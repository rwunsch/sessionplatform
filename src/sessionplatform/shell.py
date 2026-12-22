"""The shell a generated script runs in, and handing this process over to a program.

`bash()` is the bash to run a generated bash script with. On POSIX it is
"bash", looked up on PATH as before. On Windows it is Git Bash, the same bash
Claude Code for Windows runs its hooks in, found in this order:

1. ``$CLAUDE_CODE_GIT_BASH_PATH``, Claude Code's own setting, when it names a file;
2. ``bin\\bash.exe`` of the Git that ``git`` on PATH belongs to
   (``<Git>\\cmd\\git.exe`` -> ``<Git>\\bin\\bash.exe``);
3. ``bin\\bash.exe`` under ``%ProgramFiles%\\Git`` and ``%LocalAppData%\\Programs\\Git``.

It is never ``C:\\Windows\\System32\\bash.exe``, the first ``bash`` on PATH on
many machines: that one is WSL's, another machine that cannot see the Windows
paths a script ``cd``s to. With none found, `bash()` raises `NoBash`.

`replace_process(argv, env)` hands this process over to ARGV. On POSIX it is
``os.execvpe``: it does not return. Windows has no exec: ``os.execv`` there
starts a new process and ends this one at once, so the caller's console gets
its prompt back while the program still runs, and a multi-line argument is not
quoted for the child. There the program runs as a child with this console;
Ctrl+C reaches it, not us; and its exit code becomes ours (``SystemExit``).
Call it from the main thread: Windows' way sets a signal handler, which Python
allows only there (``ValueError`` elsewhere).
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path, PureWindowsPath

#: True on native Windows (a module constant so a test can play Windows).
WINDOWS = os.name == "nt"

#: Claude Code's own setting for its Git Bash.
GIT_BASH_ENV = "CLAUDE_CODE_GIT_BASH_PATH"


class NoBash(RuntimeError):
    """No usable bash on this machine."""


def _is_wsl_launcher(path: str) -> bool:
    p = PureWindowsPath(path)
    return p.name.lower() == "bash.exe" and p.parent.name.lower() in ("system32", "sysnative")


def _candidates(environ: Mapping[str, str]) -> list[str]:
    out: list[str] = []
    given = environ.get(GIT_BASH_ENV, "").strip().strip('"')
    if given:
        out.append(given)
    git = shutil.which("git", path=environ.get("PATH"))
    if git:
        here = Path(git).parent
        # <Git>\cmd\git.exe or <Git>\bin\git.exe -> <Git>; <Git>\mingw64\bin\git.exe -> <Git>
        for root in (here.parent, here.parent.parent):
            out.append(str(root / "bin" / "bash.exe"))
    for base in (environ.get("ProgramFiles"), environ.get("ProgramW6432"),
                 environ.get("LOCALAPPDATA") and str(Path(environ["LOCALAPPDATA"]) / "Programs")):
        if base:
            out.append(str(Path(base) / "Git" / "bin" / "bash.exe"))
    return out


def bash(environ: Mapping[str, str] | None = None) -> str:
    """The bash for a generated script: "bash" on POSIX, Git Bash's path on Windows."""
    if not WINDOWS:
        return "bash"
    env = os.environ if environ is None else environ
    tried = []
    for path in _candidates(env):
        if path in tried:
            continue
        tried.append(path)
        if not _is_wsl_launcher(path) and Path(path).is_file():
            return path
    raise NoBash("no Git Bash found (tried: " + "; ".join(tried or ["nothing"])
                 + f"); install Git for Windows or set {GIT_BASH_ENV}")


def replace_process(argv: Sequence[str], env: Mapping[str, str] | None = None) -> None:
    """Hand this process over to ARGV: exec on POSIX; on Windows run it and exit with its code."""
    if not WINDOWS:
        if env is None:
            os.execvp(argv[0], list(argv))
        else:
            os.execvpe(argv[0], list(argv), dict(env))
        return   # only a stand-in exec returns; never fall through to the Windows way
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)   # Ctrl+C is the child's to handle
    try:
        code = subprocess.call(list(argv), env=None if env is None else dict(env))
    finally:
        signal.signal(signal.SIGINT, previous)
    sys.stdout.flush()
    sys.stderr.flush()
    raise SystemExit(code)
