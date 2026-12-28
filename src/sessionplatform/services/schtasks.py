"""Windows Task Scheduler (`schtasks`), the Windows backend.

Task Scheduler does not restart a task that exits, has no stdout/stderr
redirection and no per-task environment. So each job's task starts a
supervisor, `pythonw -m sessionplatform.services.supervise <job file>`, and
the supervisor is the KeepAlive: it starts the job's argv with its env, cwd
and output files, and restarts it as the spec says. The task only starts the
supervisor at logon, hidden, and restarts the supervisor itself should it
crash.

- `render_task_xml(spec, python, job_file)` gives the task (bytes, UTF-16,
  as `schtasks /Create /XML` reads it). Pure: it writes and starts nothing.
- `TaskScheduler` is the backend, with SystemdUser's surface. Every call goes
  through `schtasks()`, which runs the program named by the first set
  variable of SCHTASKS_VARS (SESSIONPLATFORM_SCHTASKS, then
  SESSIONKIT_SCHTASKS), else `schtasks`. Tasks are \\sessionkit\\<label>;
  job files are %LOCALAPPDATA%\\sessionkit\\services\\<label>.json, with
  the supervisor's .pid and .state and unload's .stop beside them.

State comes from two places: whether the task exists (`schtasks /Query`),
and the job's pid and last exit from the supervisor's files, mapped into
launchd's shapes. A task is "loaded" when it exists and has no stop file.

Run against the real schtasks on a Windows 11 VM (install, run, restart after a
forced end, unload, remove). Not checked: a real re-logon;
the /Query CSV is read by column position and its column
order is taken from an English Windows 10/11 only; the task's own Status and
Last Result columns are not read (they are the supervisor's, and localized).
"""

from __future__ import annotations

import contextlib
import csv
import getpass
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from sessionplatform import paths, procs
from sessionplatform.services.base import (
    PREFIX,
    Failed,
    Listed,
    Printed,
    Ran,
    Unreachable,
    first_set,
)
from sessionplatform.services.jobfile import read_job, side_file, write_job
from sessionplatform.services.spec import JobSpec, _check, is_absolute, plist_dict

SCHTASKS_VARS = ("SESSIONPLATFORM_SCHTASKS", "SESSIONKIT_SCHTASKS")
DEFAULT_SCHTASKS = "schtasks"
TIMEOUT_S = 30
#: How long unload waits for a supervisor to see its stop file before /End.
STOP_WAIT_S = 10.0
#: How long load waits for the supervisor to say it runs.
START_WAIT_S = 10.0

#: The Task Scheduler folder every kit task lives in: \sessionkit\<label>.
FOLDER = "\\sessionkit\\"
SUPERVISOR = "sessionplatform.services.supervise"
#: Normal, as under launchd and systemd. Task Scheduler's own default, 7, is below normal: on a
#: busy machine a voice capture then waits for its turn and falls behind. 4 to 6 are normal.
PRIORITY = "5"
_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
_PRINCIPAL = "Author"


def task_name(label: str) -> str:
    return FOLDER + label


def _sub(parent: ET.Element, tag: str, text: str | None = None) -> ET.Element:
    node = ET.SubElement(parent, tag)
    if text is not None:
        node.text = text
    return node


def render_task_xml(
    spec: JobSpec, python: str, job_file: str, user: str | None = None
) -> bytes:
    """The Task Scheduler task (schema 1.2) that supervises SPEC, as UTF-16
    bytes with a BOM. PYTHON is the interpreter the task starts (pythonw.exe
    for no console window) and JOB_FILE the job file the supervisor reads;
    both must be absolute. USER (DOMAIN\\name) is whose logon starts it and
    whose token it runs with; None names nobody, which Task Scheduler reads
    as "any user" for the trigger.

    The task: a LogonTrigger when the spec runs at load (none otherwise, so
    it starts only on /Run); InteractiveToken at LeastPrivilege; one
    instance (IgnoreNew); normal priority; no battery or time limit; hidden;
    and on a failure of the supervisor itself, a restart every minute, 999
    times. The job's own restarts are the supervisor's, not the task's."""
    _check(spec)
    for word, what in ((python, "python"), (job_file, "job file")):
        if not is_absolute(word):
            raise ValueError(f"{what} must be an absolute path: {word!r}")
    task = ET.Element("Task", {"version": "1.2", "xmlns": _NS})
    info = _sub(task, "RegistrationInfo")
    _sub(info, "Description", spec.description or spec.label)
    _sub(info, "URI", task_name(spec.label))
    if spec.run_at_load:
        logon = _sub(_sub(task, "Triggers"), "LogonTrigger")
        _sub(logon, "Enabled", "true")
        if user:
            _sub(logon, "UserId", user)
    principal = ET.SubElement(_sub(task, "Principals"), "Principal", {"id": _PRINCIPAL})
    if user:
        _sub(principal, "UserId", user)
    _sub(principal, "LogonType", "InteractiveToken")
    _sub(principal, "RunLevel", "LeastPrivilege")
    settings = _sub(task, "Settings")
    for tag, text in (
        ("MultipleInstancesPolicy", "IgnoreNew"),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("AllowHardTerminate", "true"),
        ("StartWhenAvailable", "false"),
        ("RunOnlyIfNetworkAvailable", "false"),
        ("AllowStartOnDemand", "true"),
        ("Enabled", "true"),
        ("Hidden", "true"),
        ("RunOnlyIfIdle", "false"),
        ("WakeToRun", "false"),
        ("ExecutionTimeLimit", "PT0S"),
        ("Priority", PRIORITY),
    ):
        _sub(settings, tag, text)
    restart = _sub(settings, "RestartOnFailure")
    _sub(restart, "Interval", "PT1M")
    _sub(restart, "Count", "999")
    action = _sub(ET.SubElement(task, "Actions", {"Context": _PRINCIPAL}), "Exec")
    _sub(action, "Command", python)
    _sub(action, "Arguments", subprocess.list2cmdline(["-m", SUPERVISOR, job_file]))
    ET.indent(task)
    text = '<?xml version="1.0" encoding="UTF-16"?>\n' + ET.tostring(task, encoding="unicode") + "\n"
    return text.encode("utf-16")


# `schtasks /Query /FO CSV /V` columns, by position. The header words and
# the Status/State words are localized (German "Bereit", French "Prêt"), so
# only positions are used, and only these two: the task's name, and the
# column count to tell a row from noise. The order is that of an English
# Windows 10/11 (HostName, TaskName, Next Run Time, Status, Logon Mode, Last
# Run Time, Last Result, Author, Task To Run, ...); that a localized Windows
# keeps the same order is UNVERIFIED on a real machine.
_COL_TASKNAME = 1
_MIN_COLUMNS = 4


def parse_query(text: str) -> dict[str, list[str]]:
    """`schtasks /Query /FO CSV /NH /V` as {label: row} for the tasks in
    \\sessionkit\\. A task with several triggers is several rows; the first
    is kept. Short rows and other folders are skipped."""
    rows: dict[str, list[str]] = {}
    for row in csv.reader(io.StringIO(text)):
        if len(row) < _MIN_COLUMNS:
            continue
        name = row[_COL_TASKNAME]
        if name.startswith(FOLDER):
            rows.setdefault(name[len(FOLDER):], row)
    return rows


def task_python(executable: str) -> str:
    """The interpreter a task starts: pythonw.exe beside EXECUTABLE (no
    console window), else EXECUTABLE itself."""
    pyw = os.path.join(os.path.dirname(executable), "pythonw.exe")
    return pyw if os.path.isfile(pyw) else executable


def current_user() -> str | None:
    """DOMAIN\\name of the user running this, as a task's UserId; None off
    Windows (only tests render a task there)."""
    if os.name != "nt":
        return None
    name = os.environ.get("USERNAME") or getpass.getuser()
    domain = os.environ.get("USERDOMAIN")
    return f"{domain}\\{name}" if domain else name


def _alive(pid: object) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        procs.probe(pid)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _signal_name(num: int) -> str | None:
    try:
        name = signal.strsignal(num)
    except (ValueError, AttributeError):
        return None
    # BSD libc (macOS) appends the number: "Terminated: 15".
    return re.sub(r": \d+$", "", name) if name else None


class TaskScheduler:
    """Windows Task Scheduler as a backend. JOB_DIR overrides the folder of
    job files; PYTHON the interpreter the task starts (default: pythonw.exe
    beside this one); USER the task's DOMAIN\\name (default: this user's);
    STOP_WAIT_S how long unload waits for the supervisor to stop;
    START_WAIT_S how long load waits for it to start (0: load does not look)."""

    name = "schtasks"
    file_word = "job file"

    def __init__(
        self,
        job_dir: Path | None = None,
        python: str | None = None,
        user: str | None = None,
        stop_wait_s: float = STOP_WAIT_S,
        start_wait_s: float = START_WAIT_S,
    ) -> None:
        self._job_dir = job_dir
        self._python = python
        self._user = user
        self.stop_wait_s = stop_wait_s
        self.start_wait_s = start_wait_s

    def domain(self) -> str:
        return f"Task Scheduler {FOLDER}"

    def program(self) -> str:
        return first_set(SCHTASKS_VARS, DEFAULT_SCHTASKS)

    def schtasks(self, *args: str) -> Ran:
        """Run schtasks with ARGS; stdout and stderr together. Its output is
        in the console's code page, so bytes this locale cannot decode are
        replaced, never an error."""
        try:
            done = subprocess.run(
                [self.program(), *args],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=TIMEOUT_S,
                check=False,
            )
        except FileNotFoundError:
            raise Unreachable(f"{self.program()} not found: Task Scheduler is Windows only") from None
        except subprocess.TimeoutExpired:
            raise Failed(f"schtasks {' '.join(args)} gave no answer in {TIMEOUT_S}s") from None
        except OSError as e:
            raise Failed(f"{self.program()}: {e}") from None
        return Ran(done.returncode, (done.stdout or "") + (done.stderr or ""), "schtasks")

    # Files.
    def job_dir(self, home: Path | None = None) -> Path:
        if self._job_dir is not None:
            return self._job_dir
        if home is None:
            local = os.environ.get("LOCALAPPDATA", "")
            if local and is_absolute(local):
                return Path(local) / "sessionkit" / "services"
        return (home or Path.home()) / "AppData" / "Local" / "sessionkit" / "services"

    def job_path(self, label: str, home: Path | None = None) -> Path:
        return self.job_dir(home) / f"{label}.json"

    def _side(self, label: str, kind: str, home: Path | None = None) -> Path:
        return side_file(self.job_path(label, home), kind)

    def _state(self, label: str, home: Path | None = None) -> dict:
        try:
            with open(paths.native(self._side(label, "state", home)), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _stopped(self, label: str, home: Path | None = None) -> bool:
        return os.path.exists(paths.native(self._side(label, "stop", home)))

    def job(self, label: str, home: Path | None = None) -> dict | None:
        try:
            return plist_dict(read_job(self.job_path(label, home)))
        except (OSError, ValueError):
            return None

    def job_labels(self, home: Path | None = None) -> list[str]:
        try:
            return sorted(p.name[: -len(".json")] for p in self.job_dir(home).glob(f"{PREFIX}*.json"))
        except OSError:
            return []

    # Reading.
    def listed(self, home: Path | None = None) -> dict[str, Listed]:
        """The kit's tasks (\\sessionkit\\*) that have no stop file: the pid
        from the pid file when that process lives, the status from the state
        file. One `schtasks /Query` for every task."""
        ran = self.schtasks("/Query", "/FO", "CSV", "/NH", "/V")
        if ran.rc != 0:
            raise Failed(ran.words)
        rows = {}
        for label in parse_query(ran.out):
            if self._stopped(label, home):
                continue
            rows[label] = Listed(self.pid(label, home), self._state(label, home).get("status"))
        return rows

    def printed(self, label: str, home: Path | None = None) -> Printed | None:
        """None when there is no such task; else the supervisor's word for
        its state (running, waiting, exited, stopped, or "not running"
        before the first start), its runs, and the last exit."""
        ran = self.schtasks("/Query", "/TN", task_name(label), "/FO", "CSV", "/NH", "/V")
        if ran.rc != 0:
            return None
        st = self._state(label, home)
        pid = self.pid(label, home)
        word = st.get("state")
        if pid is None and word in ("running", None):
            word = "stopped" if self._stopped(label, home) else ("not running" if not st else word)
        runs = st.get("runs") if st else None
        status = st.get("status")
        if not isinstance(status, int) or isinstance(status, bool):
            return Printed(pid=pid, state=word, runs=runs, never_exited=pid is not None)
        if status < 0:
            return Printed(pid=pid, state=word, runs=runs, signal=-status, signal_name=_signal_name(-status))
        return Printed(pid=pid, state=word, runs=runs, exit_code=status)

    def pid(self, label: str, home: Path | None = None) -> int | None:
        """The running job's pid from the supervisor's pid file, or None (no
        file, or that process has ended)."""
        try:
            with open(paths.native(self._side(label, "pid", home)), encoding="ascii") as f:
                pid = int(f.read().strip())
        except (OSError, ValueError):
            return None
        return pid if _alive(pid) else None

    # Installing, starting and stopping.
    def install(self, spec: JobSpec, home: Path | None = None, mode: int | None = None) -> Path:
        """Write SPEC's job file (atomically; MODE before it appears, where
        the OS has modes) and create its task, replacing one of that name
        (`schtasks /Create /XML /F`). Starts nothing: `load` does. Returns the
        job file's path. Raises Failed when the task is not created."""
        _check(spec)
        path = self.job_path(spec.label, home)
        write_job(spec, path, mode)
        python = self._python or task_python(sys.executable)
        user = self._user if self._user is not None else current_user()
        xml = render_task_xml(spec, python, os.path.abspath(path), user=user)
        fd, tmp = tempfile.mkstemp(prefix=f".{spec.label}.", suffix=".xml", dir=paths.native(path.parent))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(xml)
            ran = self.schtasks("/Create", "/TN", task_name(spec.label), "/XML", tmp, "/F")
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
        if ran.rc != 0:
            raise Failed(ran.words)
        return path

    def load(self, label: str, home: Path | None = None) -> Ran:
        """Start LABEL now: remove its stop file, then `schtasks /Run`. A task
        that runs at logon starts at the next logon too (its trigger).

        /Run answers SUCCESS once it has asked, whatever becomes of the
        program, so this waits for the supervisor's own word (its state file):
        without it the answer is rc 1, never a job called loaded that runs
        nowhere."""
        before = self._state(label, home)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(paths.native(self._side(label, "stop", home)))
        ran = self.schtasks("/Run", "/TN", task_name(label))
        if ran.rc != 0 or not self.start_wait_s:
            return ran
        end = time.monotonic() + self.start_wait_s
        while self._state(label, home) in ({}, before) and self._supervisor_gone(label, home) is not False:
            if time.monotonic() >= end:
                return Ran(1, f"the task was started, but its supervisor said nothing in {self.start_wait_s:g}s: "
                              f"try `python -m {SUPERVISOR} \"{self.job_path(label, home)}\"`", "schtasks")
            time.sleep(0.05)
        return ran

    def _supervisor_gone(self, label: str, home: Path | None) -> bool | None:
        """True when the state file says the supervisor has stopped or its
        process has ended; False when it still runs; None with no state file."""
        st = self._state(label, home)
        if not st:
            return None
        return st.get("state") in ("stopped", "exited") or not _alive(st.get("supervisor"))

    def unload(self, label: str, home: Path | None = None) -> Ran:
        """Stop LABEL and keep it from starting at the next logon: write its
        stop file, give the supervisor STOP_WAIT_S to end the job and exit,
        and `schtasks /End` only when it has not (or cannot be seen). /End
        ends the supervisor alone, so a job it started may outlive it then.
        The task and job file stay."""
        stop = self._side(label, "stop", home)
        os.makedirs(paths.native(stop.parent), exist_ok=True)
        with open(paths.native(stop), "w", encoding="utf-8"):
            pass
        end = time.monotonic() + self.stop_wait_s
        while True:
            gone = self._supervisor_gone(label, home)
            if gone:
                return Ran(0, "", "schtasks")
            if gone is None or time.monotonic() >= end:
                return self.schtasks("/End", "/TN", task_name(label))
            time.sleep(0.05)

    def restart(self, label: str, home: Path | None = None) -> Ran:
        """Stop LABEL as unload does, then start it as load does."""
        self.unload(label, home)
        return self.load(label, home)

    def remove(self, label: str, home: Path | None = None) -> Ran:
        """Unload LABEL, delete its task, and delete its job, pid, state and
        stop files. Quiet when there is no task or no file."""
        ran = self.unload(label, home)
        self.schtasks("/Delete", "/TN", task_name(label), "/F")
        for path in (self.job_path(label, home), *(self._side(label, k, home) for k in ("pid", "state", "stop"))):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(paths.native(path))
        return ran

    def log_hint(self, label: str) -> str | None:
        """The job's own log; the supervisor writes its words there too."""
        job = self.job(label) or {}
        return job.get("StandardErrorPath") or job.get("StandardOutPath")

    # The CLI's words.
    def unreachable_words(self, e: Exception) -> str:
        return f"Task Scheduler cannot be reached from this shell: {e}"

    def list_failed_words(self) -> str:
        return "schtasks /Query failed"

    def status_unreachable_words(self) -> str:
        return (
            "Task Scheduler cannot be reached from this shell: "
            "pid and last exit are from the first read."
        )

    def load_hint(self, label: str, path: Path) -> str:
        stop = side_file(path, "stop")
        return f'delete {stop} if it is there, then: schtasks /Run /TN "{task_name(label)}"'

    def restart_fallback(self, label: str) -> list[str]:
        return [
            "This shell cannot reach Task Scheduler. From the logged-on user's session, run:",
            f'  schtasks /Run /TN "{task_name(label)}"',
            "  (if the job is running, end its process: its supervisor starts it again)",
        ]
