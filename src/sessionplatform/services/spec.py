"""A job in neither manager's words, and the two files it renders to.

`JobSpec` is what a package's install knows about one background job.
`render_plist(spec)` gives a launchd agent plist (bytes), in the shape the
family's installs write today: Label, ProgramArguments, EnvironmentVariables,
WorkingDirectory, RunAtLoad, KeepAlive, ThrottleInterval, StandardOutPath,
StandardErrorPath. `render_unit(spec)` gives the systemd user unit (text).
Both are pure: they write nothing, load nothing and start nothing.
"""

from __future__ import annotations

import ntpath
import plistlib
import re
from dataclasses import dataclass, field

KEEPALIVES = (False, True, "on-failure")


@dataclass(frozen=True)
class JobSpec:
    """What a package's install knows about one job, in neither manager's words.

    KEEPALIVE: False (run once, on demand), True (restart always, launchd's
    KeepAlive true), or "on-failure" (launchd's KeepAlive {SuccessfulExit:
    false}). THROTTLE is seconds between restarts (launchd's ThrottleInterval,
    systemd's RestartSec). RUN_AT_LOAD starts it at login (launchd's RunAtLoad,
    systemd's WantedBy=default.target)."""

    label: str
    argv: tuple[str, ...]
    env: dict[str, str] = field(default_factory=dict)
    workdir: str | None = None
    keepalive: bool | str = False
    throttle: int | None = None
    stdout: str | None = None
    stderr: str | None = None
    description: str | None = None
    run_at_load: bool = True
    #: On stop or restart, kill only the main process and leave its children
    #: (launchd's AbandonProcessGroup, systemd's KillMode=process).
    abandon_group: bool = False


def is_absolute(path: str) -> bool:
    """PATH is absolute on POSIX ("/...") or on Windows: a drive or UNC root
    followed by a separator ("C:\\...", "c:/...", "\\\\server\\share\\...").
    A drive-relative ("C:x") or root-relative ("\\x") Windows path is not:
    what it names depends on the current drive. (ntpath.isabs is not used
    alone because its answer for "\\x" changed in Python 3.13.)"""
    if path.startswith("/"):
        return True
    drive, rest = ntpath.splitdrive(path)
    return bool(drive) and rest.startswith(("\\", "/"))


def _check(spec: JobSpec) -> None:
    if not spec.argv or not is_absolute(spec.argv[0]):
        raise ValueError("argv[0] must be an absolute path")
    for word in (spec.label, *spec.env):
        if not word or any(c.isspace() for c in word) or "/" in word:
            raise ValueError(f"not a plain word: {word!r}")
    if not (spec.keepalive is True or spec.keepalive is False or spec.keepalive == "on-failure"):
        raise ValueError("keepalive is False, True or 'on-failure'")


def plist_dict(spec: JobSpec) -> dict:
    """SPEC as the plist keys launchd reads: what `render_plist` writes, and
    what a backend's `job(label)` answers."""
    _check(spec)
    data: dict = {"Label": spec.label, "ProgramArguments": list(spec.argv)}
    if spec.env:
        data["EnvironmentVariables"] = dict(spec.env)
    if spec.workdir:
        data["WorkingDirectory"] = spec.workdir
    data["RunAtLoad"] = spec.run_at_load
    if spec.keepalive is True:
        data["KeepAlive"] = True
    elif spec.keepalive == "on-failure":
        data["KeepAlive"] = {"SuccessfulExit": False}
    if spec.abandon_group:
        data["AbandonProcessGroup"] = True
    if spec.throttle is not None:
        data["ThrottleInterval"] = int(spec.throttle)
    if spec.stdout:
        data["StandardOutPath"] = spec.stdout
    if spec.stderr:
        data["StandardErrorPath"] = spec.stderr
    return data


def render_plist(spec: JobSpec) -> bytes:
    """A launchd agent plist for SPEC, as plistlib writes it (keys sorted, so
    the same spec always gives the same bytes)."""
    return plistlib.dumps(plist_dict(spec))


_PLAIN = re.compile(r"^[A-Za-z0-9_@%+=:,./-]+$")


def _quote(word: str, dollar: bool = True) -> str:
    """One word for ExecStart= (DOLLAR) or Environment=: `%` doubled so systemd
    expands no specifier, `$` doubled in ExecStart= so it expands no variable,
    and quoted when it holds anything but plain characters."""
    word = word.replace("%", "%%")
    if dollar:
        word = word.replace("$", "$$")
    if word and _PLAIN.match(word):
        return word
    return '"' + word.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_unit(spec: JobSpec) -> str:
    """A systemd user unit for SPEC, as text. The first word of argv must be
    an absolute path."""
    _check(spec)
    restart = "always" if spec.keepalive is True else (
        "on-failure" if spec.keepalive == "on-failure" else "no"
    )
    lines = [
        "[Unit]",
        f"Description={spec.description or spec.label}",
        "",
        "[Service]",
        "Type=simple",
        "ExecStart=" + " ".join(_quote(w) for w in spec.argv),
    ]
    if spec.workdir:
        lines.append(f"WorkingDirectory={spec.workdir}")
    for key in sorted(spec.env):
        lines.append("Environment=" + _quote(f"{key}={spec.env[key]}", dollar=False))
    lines.append(f"Restart={restart}")
    # A job that catches SIGTERM to close down exits 128+15. Counted as a failure, the stopped
    # unit stays listed as failed, and a replace that waits for it to go gives up.
    lines.append("SuccessExitStatus=143")
    if spec.abandon_group:
        lines.append("KillMode=process")
    if spec.throttle is not None:
        lines.append(f"RestartSec={int(spec.throttle)}")
    if spec.stdout:
        lines.append(f"StandardOutput=append:{spec.stdout.replace('%', '%%')}")
    if spec.stderr:
        lines.append(f"StandardError=append:{spec.stderr.replace('%', '%%')}")
    if spec.run_at_load:
        lines += ["", "[Install]", "WantedBy=default.target"]
    return "\n".join(lines) + "\n"
