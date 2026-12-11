"""systemd's user manager (`systemctl --user`), the Linux backend.

Every call goes through `SystemdUser.systemctl()`, which runs the program
named by the first set variable of SYSTEMCTL_VARS (SESSIONPLATFORM_SYSTEMCTL,
then SESSIONKIT_SYSTEMCTL), else `systemctl`, always with --user. Unit files
live in ~/.config/systemd/user (or the folder given to SystemdUser), one per
job: <label>.service.

State is read with `systemctl --user show` and mapped into launchd's shapes:
a unit is "loaded" when it runs, has failed, or is enabled or static, and a
process killed by a signal is a negative status. `parse_unit` reads a unit
file into the plist keys a caller reads: Restart=always is KeepAlive true,
Restart=on-failure is KeepAlive {SuccessfulExit: false}, `append:` outputs
are StandardOutPath/StandardErrorPath, Environment= is EnvironmentVariables.
"""

from __future__ import annotations

import os
import re
import signal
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
from sessionplatform.services.spec import JobSpec, render_unit

SYSTEMCTL_VARS = ("SESSIONPLATFORM_SYSTEMCTL", "SESSIONKIT_SYSTEMCTL")
DEFAULT_SYSTEMCTL = "systemctl"

_SHOW_PROPS = (
    "Id",
    "LoadState",
    "ActiveState",
    "SubState",
    "MainPID",
    "ExecMainCode",
    "ExecMainStatus",
    "UnitFileState",
    "Restart",
)
# systemd's ExecMainCode is the waitid() si_code: 1 exited, 2 killed, 3 dumped.
_CLD_KILLED, _CLD_DUMPED = 2, 3
_RUNNING = ("active", "activating", "reloading", "deactivating")
# A unit file state that means the user asked for the job: the "loaded" of launchd.
_WANTED = ("enabled", "enabled-runtime", "linked", "linked-runtime", "static", "alias")
# systemctl's words when the user manager cannot be reached (no user bus).
_NO_BUS = re.compile(r"Failed to connect to bus|No medium found|\$DBUS_SESSION_BUS_ADDRESS")
TIMEOUT_S = 20


def _umask() -> int:
    current = os.umask(0)
    os.umask(current)
    return current


def unit_name(label: str) -> str:
    return f"{label}.service"


def parse_show(text: str) -> list[dict[str, str]]:
    """`systemctl show` output: one dict per unit, blocks split by a blank line."""
    blocks, cur = [], {}
    for line in text.splitlines():
        if not line.strip():
            if cur:
                blocks.append(cur)
                cur = {}
            continue
        key, sep, value = line.partition("=")
        if sep:
            cur[key] = value
    if cur:
        blocks.append(cur)
    return blocks


def _num(value: str | None) -> int:
    try:
        return int(value or 0)
    except ValueError:
        return 0


def _status(props: dict[str, str]) -> int:
    """launchd's Status from systemd's: the exit code, or minus the signal."""
    code, status = _num(props.get("ExecMainCode")), _num(props.get("ExecMainStatus"))
    return -status if code in (_CLD_KILLED, _CLD_DUMPED) else status


def to_listed(props: dict[str, str]) -> Listed | None:
    """One unit as a `launchctl list` row, or None when it is not "loaded": not
    running, not failed, and not enabled."""
    if props.get("LoadState") in (None, "", "not-found"):
        return None
    active = props.get("ActiveState", "")
    pid = _num(props.get("MainPID"))
    if active in _RUNNING and pid > 0:
        return Listed(pid, _status(props))
    if active == "failed" or props.get("UnitFileState", "") in _WANTED:
        return Listed(None, _status(props))
    return None


def to_printed(props: dict[str, str]) -> Printed:
    pid = _num(props.get("MainPID")) or None
    active, sub = props.get("ActiveState"), props.get("SubState")
    state = f"{active} ({sub})" if active and sub else (active or None)
    code, status = _num(props.get("ExecMainCode")), _num(props.get("ExecMainStatus"))
    if code in (_CLD_KILLED, _CLD_DUMPED):
        try:
            name = signal.strsignal(status)
        except ValueError:
            name = None
        if name:
            # BSD libc (macOS) appends the number: "Terminated: 15".
            name = re.sub(r": \d+$", "", name)
        return Printed(pid=pid, state=state, signal=status, signal_name=name)
    if code == 0:
        return Printed(pid=pid, state=state, never_exited=True)
    return Printed(pid=pid, state=state, exit_code=status)


def _unquote_words(value: str) -> list[str]:
    """A unit file's word list: whitespace-split, double or single quotes
    group, a backslash escapes. Close to systemd's own rules, not all of them."""
    words, cur, quote, i, any_ = [], [], None, 0, False
    while i < len(value):
        c = value[i]
        if c == "\\" and i + 1 < len(value):
            cur.append(value[i + 1])
            any_ = True
            i += 2
            continue
        if quote:
            if c == quote:
                quote = None
            else:
                cur.append(c)
        elif c in "\"'":
            quote, any_ = c, True
        elif c.isspace():
            if cur or any_:
                words.append("".join(cur))
            cur, any_ = [], False
        else:
            cur.append(c)
        i += 1
    if cur or any_:
        words.append("".join(cur))
    return words


def parse_unit(text: str) -> dict:
    """A unit file read into the plist keys the kit reads: KeepAlive from
    Restart= (always: True; on-failure/on-abnormal: {"SuccessfulExit": False},
    as launchd words "restart unless it exited 0"), StandardOutPath and
    StandardErrorPath from `append:`/`file:`/`truncate:` outputs,
    EnvironmentVariables from Environment=, ProgramArguments from ExecStart=."""
    section, out, env = None, {}, {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        key, sep, value = line.partition("=")
        if not sep or section != "Service":
            continue
        key, value = key.strip(), value.strip()
        if key == "Restart":
            if value == "always":
                out["KeepAlive"] = True
            elif value in ("on-failure", "on-abnormal", "on-abort", "on-watchdog"):
                out["KeepAlive"] = {"SuccessfulExit": False}
            else:
                out.pop("KeepAlive", None)
        elif key == "KillMode":
            if value == "process":
                out["AbandonProcessGroup"] = True
        elif key in ("StandardOutput", "StandardError"):
            for kind in ("append:", "file:", "truncate:"):
                if value.startswith(kind):
                    plist_key = "StandardOutPath" if key == "StandardOutput" else "StandardErrorPath"
                    out[plist_key] = value[len(kind):].replace("%%", "%")
        elif key == "Environment":
            if not value:
                env.clear()
            for word in _unquote_words(value):
                k, eq, v = word.partition("=")
                if eq:
                    env[k] = v.replace("%%", "%")
        elif key == "ExecStart" and value:
            out["ProgramArguments"] = [
                w.replace("%%", "%").replace("$$", "$") for w in _unquote_words(value.lstrip("-@:+!"))
            ]
        elif key == "WorkingDirectory":
            out["WorkingDirectory"] = value
    if env:
        out["EnvironmentVariables"] = env
    return out


class SystemdUser:
    """systemd's user manager as a backend. UNIT_DIR overrides the folder of
    unit files (default ~/.config/systemd/user under HOME)."""

    name = "systemd"
    file_word = "unit"

    def __init__(self, unit_dir: Path | None = None) -> None:
        self._unit_dir = unit_dir

    def domain(self) -> str:
        return "systemd --user"

    def program(self) -> str:
        return first_set(SYSTEMCTL_VARS, DEFAULT_SYSTEMCTL)

    def systemctl(self, *args: str) -> Ran:
        try:
            done = subprocess.run(
                [self.program(), "--user", *args],
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                check=False,
            )
        except FileNotFoundError:
            raise Unreachable(f"{self.program()} not found: systemd is not here") from None
        except subprocess.TimeoutExpired:
            raise Failed(f"systemctl --user {' '.join(args)} gave no answer in {TIMEOUT_S}s") from None
        except OSError as e:
            raise Failed(f"{self.program()}: {e}") from None
        ran = Ran(done.returncode, (done.stdout or "") + (done.stderr or ""), "systemctl")
        if ran.rc != 0 and _NO_BUS.search(ran.out):
            raise Unreachable(ran.out.strip())
        return ran

    def unit_dir(self, home: Path | None = None) -> Path:
        if self._unit_dir is not None:
            return self._unit_dir
        if home is None:
            xdg = os.environ.get("XDG_CONFIG_HOME", "")
            if xdg and Path(xdg).is_absolute():
                return Path(xdg) / "systemd" / "user"
        return (home or Path.home()) / ".config" / "systemd" / "user"

    def _show(self, labels: list[str]) -> dict[str, dict[str, str]]:
        if not labels:
            return {}
        ran = self.systemctl(
            "show", "-p", ",".join(_SHOW_PROPS), "--", *[unit_name(l) for l in labels]
        )
        if ran.rc != 0:
            raise Failed(ran.words)
        found = {}
        for props in parse_show(ran.out):
            unit = props.get("Id", "")
            if unit.endswith(".service"):
                found[unit[: -len(".service")]] = props
        return found

    def _loaded_labels(self) -> list[str]:
        ran = self.systemctl(
            "list-units", "--all", "--plain", "--no-legend", "--full",
            "--type=service", f"{PREFIX}*",
        )
        if ran.rc != 0:
            raise Failed(ran.words)
        labels = []
        for line in ran.out.splitlines():
            parts = line.split()
            if parts and parts[0].endswith(".service"):
                labels.append(parts[0][: -len(".service")])
        return labels

    def listed(self, home: Path | None = None) -> dict[str, Listed]:
        """The kit's units the user manager has: those it lists, and those
        with a file on disk, each read with one `systemctl --user show`.
        Only units under dev.sessionkit. are asked about."""
        labels = sorted(set(self._loaded_labels()) | set(self.job_labels(home)))
        rows = {}
        for label, props in self._show(labels).items():
            row = to_listed(props)
            if row is not None:
                rows[label] = row
        return rows

    def printed(self, label: str) -> Printed | None:
        props = self._show([label]).get(label)
        if not props or props.get("LoadState") == "not-found":
            return None
        return to_printed(props)

    def job_path(self, label: str, home: Path | None = None) -> Path:
        return self.unit_dir(home) / unit_name(label)

    def job(self, label: str, home: Path | None = None) -> dict | None:
        try:
            text = self.job_path(label, home).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        return parse_unit(text)

    def job_labels(self, home: Path | None = None) -> list[str]:
        try:
            return sorted(
                p.name[: -len(".service")]
                for p in self.unit_dir(home).glob(f"{PREFIX}*.service")
            )
        except OSError:
            return []

    def restart(self, label: str) -> Ran:
        return self.systemctl("restart", unit_name(label))

    # Installing, starting and stopping: what a package's `install`/`on`/`off` does.
    def install(self, spec: JobSpec, home: Path | None = None, mode: int | None = None) -> Path:
        """Write SPEC's unit file (atomically) and reload the user manager.
        MODE (e.g. 0o600 for a unit whose environment names a key) is set
        before the file appears, so it is never readable by others. Starts
        nothing: `load` does. Returns the file's path."""
        path = self.job_path(spec.label, home)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(tmp, flags, 0o600 if mode is None else mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(render_unit(spec))
        if mode is not None:
            os.chmod(tmp, mode)
        else:
            os.chmod(tmp, 0o666 & ~_umask())
        os.replace(tmp, path)
        self.systemctl("daemon-reload")
        return path

    def load(self, label: str, home: Path | None = None) -> Ran:
        """Start LABEL now; a unit that runs at login is also enabled for the
        next login (`enable --now`), one with no [Install] is only started."""
        try:
            text = self.job_path(label, home).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = "[Install]"
        if "[Install]" in text:
            return self.systemctl("enable", "--now", unit_name(label))
        return self.systemctl("start", unit_name(label))

    def unload(self, label: str) -> Ran:
        """Stop LABEL and keep it from starting at the next login. The file stays."""
        return self.systemctl("disable", "--now", unit_name(label))

    def remove(self, label: str, home: Path | None = None) -> Ran:
        """Unload LABEL, delete its unit file, and reload. Quiet when there is no file."""
        ran = self.unload(label)
        try:
            self.job_path(label, home).unlink()
        except FileNotFoundError:
            pass
        self.systemctl("daemon-reload")
        return ran

    def pid(self, label: str) -> int | None:
        """The running job's main pid, or None (not running, or unknown)."""
        got = self.printed(label)
        return got.pid if got is not None else None

    def log_hint(self, label: str) -> str | None:
        return f"journalctl --user -u {unit_name(label)}"

    # The CLI's words.
    def unreachable_words(self, e: Exception) -> str:
        return f"systemd --user cannot be reached from this shell: {e}"

    def list_failed_words(self) -> str:
        return "systemctl --user list-units failed"

    def status_unreachable_words(self) -> str:
        return (
            "systemd --user cannot be reached from this shell: "
            "pid and last exit are from the first read."
        )

    def load_hint(self, label: str, path: Path) -> str:
        return f"systemctl --user enable --now {unit_name(label)}"

    def restart_fallback(self, label: str) -> list[str]:
        return [
            "This shell cannot reach the systemd user manager. From a login shell, run:",
            f"  systemctl --user restart {unit_name(label)}",
        ]
