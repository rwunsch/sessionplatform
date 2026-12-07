"""launchd, macOS's service manager: state, and the one write a restart needs.

Moved from sessionkit's launchd.py; the parsers and their rules are unchanged.
Every call goes through `launchctl()`, which runs the program named by the
first set variable of LAUNCHCTL_VARS (SESSIONPLATFORM_LAUNCHCTL, then
SESSIONKIT_LAUNCHCTL), else /bin/launchctl. The tests point that at a fake.

- `listed()` parses `launchctl list`: `PID Status Label`. A `-` PID is
  loaded, not running. A negative Status is a signal (`-15` is SIGTERM).
- `printed(label)` parses `launchctl print gui/<uid>/<label>` for the long
  form. The man page says print "is NOT API", so a field it does not find is
  left out, never an error. A job last stopped by a signal has no `last exit
  code` line; it has `last terminating signal = Terminated: 15` instead.
- `plist(label)` reads ~/Library/LaunchAgents/<label>.plist with plistlib.
- `kickstart(label)` runs `launchctl kickstart -k gui/<uid>/<label>`.

launchctl's error 125 ("Domain does not support specified action") means
this shell cannot reach gui/<uid>, as from an ssh login or a background
session. It is raised as Unreachable.

`Launchd` is the backend `sessionplatform.services.current()` returns on macOS.
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
from pathlib import Path

from sessionplatform.services.base import (
    PREFIX,
    Failed,
    Listed,
    Printed,
    Ran,
    Unreachable,
    first_set,
)

__all__ = [
    "DEFAULT_LAUNCHCTL",
    "LAUNCHCTL_ENV",
    "LAUNCHCTL_VARS",
    "PREFIX",
    "TIMEOUT_S",
    "UNREACHABLE_RC",
    "Failed",
    "Launchd",
    "Listed",
    "Printed",
    "Ran",
    "Unreachable",
    "agents_dir",
    "domain",
    "kickstart",
    "launchctl",
    "listed",
    "parse_list",
    "parse_print",
    "plist",
    "plist_labels",
    "plist_path",
    "printed",
    "program",
    "target",
    "uid",
]

#: The kit's name for the seam, kept for callers that name it.
LAUNCHCTL_ENV = "SESSIONKIT_LAUNCHCTL"
LAUNCHCTL_VARS = ("SESSIONPLATFORM_LAUNCHCTL", LAUNCHCTL_ENV)
DEFAULT_LAUNCHCTL = "/bin/launchctl"
UNREACHABLE_RC = 125
# The same error, as a failed call words it ("...: 125: Domain does not
# support specified action"). Read only when the call failed: a print that
# succeeds can carry "125: " in its environment or arguments.
_UNREACHABLE = re.compile(r"\b125: ")
TIMEOUT_S = 20


def uid() -> int:
    # launchd exists only on macOS. Where os.getuid is missing (Windows) this
    # is reached only by tests driving a fake launchctl, so any uid will do.
    getuid = getattr(os, "getuid", None)
    return getuid() if getuid is not None else 0


def domain() -> str:
    return f"gui/{uid()}"


def target(label: str) -> str:
    return f"{domain()}/{label}"


def program() -> str:
    return first_set(LAUNCHCTL_VARS, DEFAULT_LAUNCHCTL)


def launchctl(*args: str) -> Ran:
    """Run launchctl with ARGS; stdout and stderr together. A launchctl that
    is not there (not macOS) is Unreachable, as is its error 125."""
    try:
        done = subprocess.run(
            [program(), *args],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
    except FileNotFoundError:
        raise Unreachable(f"{program()} not found: launchd is macOS only") from None
    except subprocess.TimeoutExpired:
        raise Failed(
            f"launchctl {' '.join(args)} gave no answer in {TIMEOUT_S}s"
        ) from None
    except OSError as e:
        raise Failed(f"{program()}: {e}") from None
    ran = Ran(done.returncode, (done.stdout or "") + (done.stderr or ""))
    if ran.rc == UNREACHABLE_RC or (ran.rc != 0 and _UNREACHABLE.search(ran.out)):
        raise Unreachable(ran.words)
    return ran


def _int(word: str) -> int | None:
    try:
        return int(word)
    except ValueError:
        return None


def parse_list(text: str) -> dict[str, Listed]:
    """`launchctl list` as {label: Listed}. The header and any line that is
    not three columns are skipped."""
    rows: dict[str, Listed] = {}
    for line in text.splitlines():
        parts = line.split(None, 2)
        if len(parts) != 3 or parts[0] == "PID":
            continue
        pid_word, status_word, label = parts
        if pid_word != "-" and _int(pid_word) is None:
            continue
        rows[label.strip()] = Listed(_int(pid_word), _int(status_word))
    return rows


def listed() -> dict[str, Listed]:
    """Every job launchd lists for this shell. Raises Unreachable or Failed."""
    ran = launchctl("list")
    if ran.rc != 0:
        raise Failed(ran.words)
    return parse_list(ran.out)


_PRINT_FIELDS = {
    "pid": re.compile(r"^\s*pid = (\d+)\s*$", re.MULTILINE),
    "state": re.compile(r"^\s*state = (\S.*?)\s*$", re.MULTILINE),
    "runs": re.compile(r"^\s*runs = (\d+)\s*$", re.MULTILINE),
}
_EXIT = re.compile(r"^\s*last exit code = (.+?)\s*$", re.MULTILINE)
_SIGNAL = re.compile(r"^\s*last terminating signal = (.+?):\s*(\d+)\s*$", re.MULTILINE)


def parse_print(text: str) -> Printed:
    """The three forms of the last exit: `last exit code = N`, `last exit
    code = (never exited)`, and `last terminating signal = <words>: N`. Any
    other form leaves the field out."""
    found: dict = {}
    for key, pattern in _PRINT_FIELDS.items():
        m = pattern.search(text)
        if m:
            found[key] = int(m.group(1)) if key in ("pid", "runs") else m.group(1)
    m = _EXIT.search(text)
    if m:
        value = m.group(1)
        if value == "(never exited)":
            found["never_exited"] = True
        elif _int(value) is not None:
            found["exit_code"] = int(value)
    m = _SIGNAL.search(text)
    if m:
        found["signal_name"] = m.group(1).strip()
        found["signal"] = int(m.group(2))
    return Printed(**found)


def printed(label: str) -> Printed | None:
    """`launchctl print gui/<uid>/<label>`, parsed; None when launchd has no
    such job loaded. Raises Unreachable."""
    ran = launchctl("print", target(label))
    if ran.rc != 0:
        return None
    return parse_print(ran.out)


def agents_dir(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Library" / "LaunchAgents"


def plist_path(label: str, home: Path | None = None) -> Path:
    return agents_dir(home) / f"{label}.plist"


def plist(label: str, home: Path | None = None) -> dict | None:
    """The job's plist on disk, or None when it is not there or not readable."""
    try:
        with plist_path(label, home).open("rb") as f:
            data = plistlib.load(f)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    return data if isinstance(data, dict) else None


def plist_labels(home: Path | None = None) -> list[str]:
    """The labels of every kit plist on disk: ~/Library/LaunchAgents/dev.sessionkit.*.plist."""
    try:
        return sorted(
            p.name[: -len(".plist")] for p in agents_dir(home).glob(f"{PREFIX}*.plist")
        )
    except OSError:
        return []


def kickstart(label: str) -> Ran:
    """`launchctl kickstart -k gui/<uid>/<label>`: stop the job if it runs and
    start it again. Writes no file. Raises Unreachable."""
    return launchctl("kickstart", "-k", target(label))


class Launchd:
    """launchd as a backend. Its words are the ones sessionkit printed before
    the seam, kept byte for byte."""

    name = "launchd"
    file_word = "plist"

    def domain(self) -> str:
        return domain()

    def listed(self, home: Path | None = None) -> dict[str, Listed]:
        return listed()

    def printed(self, label: str) -> Printed | None:
        return printed(label)

    def job_path(self, label: str, home: Path | None = None) -> Path:
        return plist_path(label, home)

    def job(self, label: str, home: Path | None = None) -> dict | None:
        return plist(label, home)

    def job_labels(self, home: Path | None = None) -> list[str]:
        return plist_labels(home)

    def restart(self, label: str) -> Ran:
        return kickstart(label)

    def log_hint(self, label: str) -> str | None:
        return None

    def unreachable_words(self, e: Exception) -> str:
        return f"launchd's {self.domain()} cannot be reached from this shell: {e}"

    def list_failed_words(self) -> str:
        return "launchctl list failed"

    def status_unreachable_words(self) -> str:
        return (
            f"launchd's {self.domain()} cannot be reached from this shell: "
            "pid and last exit are launchctl list's."
        )

    def load_hint(self, label: str, path: Path) -> str:
        return f"launchctl bootstrap {self.domain()} {path}"

    def restart_fallback(self, label: str) -> list[str]:
        return [
            "This shell cannot reach launchd. From Terminal.app, run:",
            f"  launchctl kickstart -k gui/$(id -u)/{label}",
        ]
