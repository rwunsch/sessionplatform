"""The supervisor a Windows task starts: launchd's KeepAlive, done by hand.

    python -m sessionplatform.services.supervise <job file>

Task Scheduler restarts nothing that exits cleanly, redirects no output and
sets no environment, so the task starts this instead of the job. It reads
the job file (a JobSpec as JSON, see `write_job`) and:

- starts argv with env merged over its own (case-blind on Windows), cwd =
  workdir, stdin empty, stdout and stderr appended to their files (opened
  through `paths.native`, so a long path works); output with no file is
  dropped;
- writes `<label>.pid` (the child's pid, while it runs) and `<label>.state`
  (JSON: pid, started, status, runs, state, supervisor) beside the job file,
  each atomically;
- when the child exits: keepalive True starts it again, "on-failure" only
  after a non-zero exit, False stops. It waits `throttle` seconds first
  (10 when the spec gives none, as launchd);
- stops when `<label>.stop` appears beside the job file (`unload` writes it,
  only `load` removes it, so a stopped job also stays off at the next logon),
  or on SIGTERM where there is one. Stopping ends the child and its process
  tree, or with abandon_group only the child, as launchd's
  AbandonProcessGroup and systemd's KillMode=process leave the children;
- logs a start that fails, and any error in its own loop, as one line in
  the stderr file, never silently. A start that fails is retried as a failed
  run would be; an error in the loop ends the supervisor with exit 1, which
  the task's RestartOnFailure answers.

Status is the child's exit code; on POSIX a negative one is a signal, as
launchd's. On Windows exit codes are unsigned, so never negative.

Not done here: no restart limit (launchd has none either), no log rotation,
no wait for a child's children when abandon_group leaves them.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from sessionplatform import paths
from sessionplatform.services.jobfile import (
    read_job,
    side_file,
    write_atomic,
    write_job,
)
from sessionplatform.services.spec import JobSpec

__all__ = ["Supervisor", "main", "merge_env", "read_job", "side_file", "throttle_s", "write_job"]

#: launchd's ThrottleInterval when the plist names none.
DEFAULT_THROTTLE_S = 10
#: How long a stopped child has to exit after it is asked, before it is killed.
GRACE_S = 5.0
#: How often a running child and the stop file are looked at.
TICK_S = 0.1
# A child of a supervisor started by pythonw.exe has no console; a console
# program would open a visible window without this flag.
_CREATE_NO_WINDOW = 0x08000000


def merge_env(base: dict[str, str], extra: dict[str, str], fold_case: bool) -> dict[str, str]:
    """EXTRA over BASE. With FOLD_CASE (Windows, where names are case-blind)
    a name in EXTRA replaces BASE's in any case, so the child never gets both
    PATH and Path."""
    if fold_case:
        names = {k.upper() for k in extra}
        base = {k: v for k, v in base.items() if k.upper() not in names}
    return {**base, **extra}


def throttle_s(spec: JobSpec) -> float:
    return DEFAULT_THROTTLE_S if spec.throttle is None else max(0.0, float(spec.throttle))


def _restarts(spec: JobSpec, status: int | None) -> bool:
    if spec.keepalive is True:
        return True
    if spec.keepalive == "on-failure":
        return status != 0
    return False


class Supervisor:
    """One job's supervisor. `run()` returns the supervisor's exit code."""

    def __init__(self, job_file: Path, spec: JobSpec, tick: float = TICK_S, grace: float = GRACE_S) -> None:
        self.job_file = job_file
        self.spec = spec
        self.tick = tick
        self.grace = grace
        self.stopping = False
        self.runs = 0
        self.status: int | None = None
        self.started: float | None = None

    # Files.
    def _stop_asked(self) -> bool:
        return self.stopping or os.path.exists(paths.native(side_file(self.job_file, "stop")))

    def _save(self, state: str, pid: int | None) -> None:
        data = {"pid": pid, "started": self.started, "status": self.status, "runs": self.runs,
                "state": state, "supervisor": os.getpid()}
        write_atomic(side_file(self.job_file, "state"), (json.dumps(data) + "\n").encode("utf-8"))
        pid_file = side_file(self.job_file, "pid")
        if pid is None:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(paths.native(pid_file))
        else:
            write_atomic(pid_file, f"{pid}\n".encode("ascii"))

    def log(self, words: str) -> None:
        """One line to the job's stderr file, else to this process's stderr
        (None under pythonw.exe, when the line is lost)."""
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} supervise {self.spec.label}: {words}\n"
        try:
            if self.spec.stderr:
                os.makedirs(paths.native(Path(self.spec.stderr).parent), exist_ok=True)
                with open(paths.native(self.spec.stderr), "a", encoding="utf-8") as f:
                    f.write(line)
            elif sys.stderr is not None:
                sys.stderr.write(line)
                sys.stderr.flush()
        except OSError:
            pass

    # The child.
    def _open_output(self) -> tuple:
        """The child's stdout and stderr handles, appending. One path for both
        is opened once and shared, so the two never write over each other
        (on Windows a handle opened for append by one process does not
        append for another: the file position is the handle's)."""
        opened: dict[str, object] = {}

        def one(path: str | None):
            if not path:
                return subprocess.DEVNULL
            if path not in opened:
                os.makedirs(paths.native(Path(path).parent), exist_ok=True)
                opened[path] = open(paths.native(path), "ab")  # noqa: SIM115 (closed by the caller)
            return opened[path]

        return one(self.spec.stdout), one(self.spec.stderr), list(opened.values())

    def _start(self) -> subprocess.Popen | None:
        spec = self.spec
        env = merge_env(dict(os.environ), dict(spec.env), fold_case=os.name == "nt")
        out, err, handles = self._open_output()
        kw: dict = {}
        if os.name == "nt":
            kw["creationflags"] = _CREATE_NO_WINDOW
        else:
            kw["start_new_session"] = True  # its own group, so stop can end its tree
        try:
            return subprocess.Popen(
                list(spec.argv), env=env, cwd=spec.workdir or None,
                stdin=subprocess.DEVNULL, stdout=out, stderr=err, **kw,
            )
        except OSError as e:
            self.log(f"cannot start {spec.argv[0]}: {e}")
            return None
        finally:
            for h in handles:
                h.close()

    def _end(self, child: subprocess.Popen) -> None:
        """Stop CHILD: its whole tree, or only it with abandon_group. Asked
        first (SIGTERM on POSIX), killed after GRACE."""
        tree = not self.spec.abandon_group
        if os.name == "nt":
            if tree:
                # taskkill /T walks the tree by parent pid; Windows has no
                # process groups to signal. Unverified on a real VM.
                subprocess.run(
                    ["taskkill", "/PID", str(child.pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=_CREATE_NO_WINDOW, check=False, timeout=30,
                )
            with contextlib.suppress(OSError):
                child.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                child.wait(timeout=self.grace)
            return
        self._signal(child, signal.SIGTERM, tree)
        try:
            child.wait(timeout=self.grace)
        except subprocess.TimeoutExpired:
            self._signal(child, signal.SIGKILL, tree)
            child.wait(timeout=self.grace)
        if tree:
            # The job may have exited at once and left its group behind.
            self._signal(child, signal.SIGKILL, tree)

    @staticmethod
    def _signal(child: subprocess.Popen, sig: int, tree: bool) -> None:
        try:
            if tree:
                os.killpg(child.pid, sig)
            else:
                child.send_signal(sig)
        except (ProcessLookupError, PermissionError):
            pass

    def _wait(self, child: subprocess.Popen) -> int | None:
        """Wait for CHILD's exit; None when a stop came first (CHILD ended)."""
        while True:
            try:
                return child.wait(timeout=self.tick)
            except subprocess.TimeoutExpired:
                pass
            if self._stop_asked():
                self._end(child)
                return None

    def _pause(self, seconds: float) -> None:
        """Sleep SECONDS, waking for a stop."""
        end = time.monotonic() + seconds
        while not self._stop_asked():
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(self.tick, left))

    def run(self) -> int:
        try:
            while True:
                if self._stop_asked():
                    self._save("stopped", None)
                    return 0
                child = self._start()
                if child is None:
                    self.status = None
                    self._save("exited", None)
                    if not _restarts(self.spec, None):
                        return 0
                else:
                    self.runs += 1
                    self.started = time.time()
                    self._save("running", child.pid)
                    status = self._wait(child)
                    if status is None:
                        self.status = child.returncode
                        self._save("stopped", None)
                        return 0
                    self.status = status
                    if not _restarts(self.spec, status):
                        self._save("exited", None)
                        return 0
                    self._save("waiting", None)
                self._pause(throttle_s(self.spec))
        except Exception as e:  # noqa: BLE001 (the one line is the point)
            self.log(f"supervisor failed: {type(e).__name__}: {e}")
            return 1


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        if sys.stderr is not None:
            sys.stderr.write("usage: python -m sessionplatform.services.supervise <job file>\n")
        return 2
    job_file = Path(args[0])
    try:
        spec = read_job(job_file)
    except (OSError, ValueError) as e:
        if sys.stderr is not None:
            sys.stderr.write(f"supervise: {job_file}: {e}\n")
        return 2
    sup = Supervisor(job_file, spec)
    if hasattr(signal, "SIGTERM") and os.name != "nt":
        def _term(signum, frame):
            sup.stopping = True
        signal.signal(signal.SIGTERM, _term)
    return sup.run()


if __name__ == "__main__":
    sys.exit(main())
