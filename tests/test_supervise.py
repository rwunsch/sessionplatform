"""The supervisor a Task Scheduler task starts, run for real on tiny Python jobs.

Each test writes a job file, starts `python -m sessionplatform.services.supervise
<job file>` as a process, and reads what it leaves: the job's output files,
the pid and state files, and files the child writes. Every child appends its
pid to `pids`, and the fixture kills those and the supervisor at the end, so
no test leaves a process behind.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from sessionplatform import procs
from sessionplatform.services import JobSpec, supervise

L = "dev.sessionkit."
PY = sys.executable
#: The python a test JOB runs on. In a Windows venv, python.exe is a launcher that starts the
#: real interpreter as its child, so a job's own os.getpid() is not the pid the supervisor
#: started (V130); the jobs here need only the standard library, so they run on the base one.
JOB_PY = getattr(sys, "_base_executable", None) or sys.executable


def wait_for(cond, timeout: float = 5.0, what: str = "condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = cond()
        if got:
            return got
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def hard_kill(pid: int) -> None:
    """Kill PID now. Windows has no SIGKILL; there os.kill with SIGTERM is TerminateProcess,
    and a pid already gone is OSError 87, not ProcessLookupError."""
    try:
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    except OSError:
        pass


def alive(pid: int) -> bool:
    # procs.probe, never os.kill(pid, 0): on Windows signal 0 is CTRL_C_EVENT, not a probe.
    try:
        procs.probe(pid)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if os.name == "nt":  # no zombies there
        return True
    # A zombie is not alive for these tests: reap it if it is ours.
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
        return done == 0
    except ChildProcessError:
        pass
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split(") ", 1)[1][0] != "Z"
    except OSError:
        return True


class Run:
    """One supervised job in a tmp folder."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.job_file = tmp / "services" / f"{L}t.json"
        self.pids = tmp / "pids"
        self.proc: subprocess.Popen | None = None

    def child(self, body: str) -> tuple[str, ...]:
        """argv for a Python child that records its pid, then runs BODY."""
        head = f"import os, sys, time\nopen({str(self.pids)!r}, 'a').write(f'{{os.getpid()}}\\n')\n"
        return (JOB_PY, "-c", head + body)

    def start(self, **kw) -> subprocess.Popen:
        kw.setdefault("label", f"{L}t")
        kw.setdefault("throttle", 0)
        supervise.write_job(JobSpec(**kw), self.job_file)
        self.proc = subprocess.Popen(
            [PY, "-m", "sessionplatform.services.supervise", str(self.job_file)],
            start_new_session=True,
        )
        return self.proc

    def side(self, kind: str) -> Path:
        return supervise.side_file(self.job_file, kind)

    def state(self) -> dict:
        try:
            return json.loads(self.side("state").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def child_pids(self) -> list[int]:
        try:
            return [int(x) for x in self.pids.read_text().split()]
        except OSError:
            return []

    def stop(self) -> None:
        self.side("stop").write_text("", encoding="utf-8")

    def wait(self, timeout: float = 5.0) -> int:
        assert self.proc is not None
        return self.proc.wait(timeout=timeout)

    def cleanup(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            # Let the supervisor end its job's tree first: a child that has
            # not yet written its pid would escape the kills below.
            self.side("stop").parent.mkdir(parents=True, exist_ok=True)
            self.stop()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            self.proc.kill()
            self.proc.wait(timeout=5)
        for pid in self.child_pids():
            try:
                hard_kill(pid)
            except (ProcessLookupError, PermissionError):
                pass


@pytest.fixture
def run(tmp_path):
    r = Run(tmp_path)
    yield r
    r.cleanup()


# --- The job file ---------------------------------------------------------------


def test_the_job_file_round_trips_every_field(tmp_path):
    spec = JobSpec(
        label=f"{L}voice.talk",
        argv=("C:\\sk\\talk.exe", "two words", '"q"'),
        env={"A": "1", "B": "has space"},
        workdir="C:\\sk",
        keepalive="on-failure",
        throttle=7,
        stdout="C:\\sk\\o.log",
        stderr="C:\\sk\\e.log",
        description="talk",
        run_at_load=False,
        abandon_group=True,
    )
    path = tmp_path / "a" / f"{L}voice.talk.json"
    supervise.write_job(spec, path)
    assert supervise.read_job(path) == spec
    assert json.loads(path.read_text(encoding="utf-8"))["argv"] == list(spec.argv)


def test_reading_a_job_file_checks_it_like_a_renderer(tmp_path):
    path = tmp_path / "j.json"
    path.write_text(json.dumps({"label": f"{L}t", "argv": ["relative.exe"]}), encoding="utf-8")
    with pytest.raises(ValueError, match="absolute"):
        supervise.read_job(path)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_a_job_file_can_be_private_from_the_start(tmp_path):
    path = tmp_path / "j.json"
    supervise.write_job(JobSpec(label=f"{L}t", argv=("/bin/true",)), path, mode=0o600)
    assert path.stat().st_mode & 0o777 == 0o600


def test_the_side_files_sit_beside_the_job_file():
    job = Path("/x/services") / f"{L}voice.talk.json"
    assert supervise.side_file(job, "pid") == Path("/x/services") / f"{L}voice.talk.pid"
    assert supervise.side_file(job, "state").name == f"{L}voice.talk.state"
    assert supervise.side_file(job, "stop").name == f"{L}voice.talk.stop"


def test_env_is_merged_over_the_supervisors_and_folded_on_windows():
    base = {"PATH": "a", "HOME": "h"}
    assert supervise.merge_env(base, {"X": "1"}, fold_case=False) == {"PATH": "a", "HOME": "h", "X": "1"}
    # Windows names are case-blind: "Path" must replace PATH, not sit beside it.
    assert supervise.merge_env(base, {"Path": "b"}, fold_case=True) == {"HOME": "h", "Path": "b"}
    assert supervise.merge_env(base, {"Path": "b"}, fold_case=False) == {"PATH": "a", "HOME": "h", "Path": "b"}


def test_the_default_throttle_is_launchds_ten_seconds():
    assert supervise.throttle_s(JobSpec(label=f"{L}t", argv=("/bin/true",))) == 10
    assert supervise.throttle_s(JobSpec(label=f"{L}t", argv=("/bin/true",), throttle=0)) == 0


# --- Running a job --------------------------------------------------------------


def test_a_job_that_is_not_kept_alive_runs_once(run, tmp_path):
    out = tmp_path / "log" / "out.log"
    run.start(argv=run.child("print('hello')"), stdout=str(out))
    assert run.wait() == 0
    assert out.read_text() == "hello\n"
    st = run.state()
    assert st["runs"] == 1 and st["status"] == 0 and st["state"] == "exited"
    assert st["pid"] is None
    assert not run.side("pid").exists()


def test_keepalive_true_restarts_after_a_clean_exit_until_stopped(run):
    run.start(argv=run.child("sys.exit(0)"), keepalive=True)
    wait_for(lambda: len(run.child_pids()) >= 3, what="three runs")
    run.stop()
    assert run.wait() == 0
    st = run.state()
    assert st["state"] == "stopped" and st["runs"] >= 3 and st["status"] == 0


def test_on_failure_restarts_a_failed_run_and_stops_after_a_clean_one(run):
    body = f"n = len(open({str(run.pids)!r}).read().split())\nsys.exit(3 if n < 3 else 0)"
    run.start(argv=run.child(body), keepalive="on-failure")
    assert run.wait() == 0
    assert len(run.child_pids()) == 3
    st = run.state()
    assert st["runs"] == 3 and st["status"] == 0 and st["state"] == "exited"


def test_on_failure_does_not_restart_a_clean_exit(run):
    run.start(argv=run.child("sys.exit(0)"), keepalive="on-failure")
    assert run.wait() == 0
    assert len(run.child_pids()) == 1


def test_the_throttle_is_the_wait_before_a_restart(run, tmp_path):
    times = tmp_path / "times"
    body = f"open({str(times)!r}, 'a').write(f'{{time.time()}}\\n')"
    run.start(argv=run.child(body), keepalive=True, throttle=0.3)
    wait_for(lambda: len(run.child_pids()) >= 2, what="two runs")
    run.stop()
    run.wait()
    t = [float(x) for x in times.read_text().split()]
    assert t[1] - t[0] >= 0.3


def test_the_pid_file_names_the_running_child(run):
    run.start(argv=run.child("time.sleep(30)"), keepalive=True)
    child = wait_for(lambda: run.child_pids(), what="the child")[0]
    pid = wait_for(lambda: run.side("pid").exists() and run.side("pid").read_text().strip(), what="pid file")
    assert int(pid) == child
    st = run.state()
    assert st["pid"] == child and st["state"] == "running"
    if os.name == "nt" and sys.prefix != sys.base_prefix:
        # A Windows venv's python.exe is a launcher: the supervisor is its child (V130).
        assert st["supervisor"] != child and alive(st["supervisor"])
    else:
        assert st["supervisor"] == run.proc.pid
    assert st["started"] <= time.time()


def test_the_stop_file_ends_a_running_child_and_the_supervisor(run):
    run.start(argv=run.child("time.sleep(30)"), keepalive=True)
    child = wait_for(lambda: run.child_pids(), what="the child")[0]
    wait_for(lambda: run.side("pid").exists(), what="pid file")
    run.stop()
    assert run.wait() == 0
    wait_for(lambda: not alive(child), what="the child to end")
    assert not run.side("pid").exists()
    assert run.state()["state"] == "stopped"
    assert run.side("stop").exists()  # only load clears it: unload means "not at the next logon either"


def test_a_stop_file_already_there_starts_nothing(run):
    run.side("stop").parent.mkdir(parents=True, exist_ok=True)
    run.stop()
    run.start(argv=run.child("print('ran')"), keepalive=True)
    assert run.wait() == 0
    assert run.child_pids() == []
    assert run.state()["state"] == "stopped"


@pytest.mark.skipif(sys.platform == "win32", reason="process groups")
def test_stop_ends_the_jobs_children_too(run, tmp_path):
    grand = tmp_path / "grand"
    body = (
        "import subprocess\n"
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"open({str(run.pids)!r}, 'a').write(f'{{p.pid}}\\n')\n"
        f"open({str(grand)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(30)\n"
    )
    run.start(argv=run.child(body), keepalive=True)
    g = int(wait_for(lambda: grand.exists() and grand.read_text(), what="grandchild"))
    run.stop()
    run.wait()
    wait_for(lambda: not alive(g), what="the grandchild to end")


@pytest.mark.skipif(sys.platform == "win32", reason="process groups")
def test_abandon_group_ends_only_the_job_and_leaves_its_children(run, tmp_path):
    grand = tmp_path / "grand"
    body = (
        "import subprocess\n"
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"open({str(run.pids)!r}, 'a').write(f'{{p.pid}}\\n')\n"
        f"open({str(grand)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(30)\n"
    )
    run.start(argv=run.child(body), keepalive=True, abandon_group=True)
    g = int(wait_for(lambda: grand.exists() and grand.read_text(), what="grandchild"))
    child = run.child_pids()[0]
    run.stop()
    run.wait()
    wait_for(lambda: not alive(child), what="the job to end")
    assert alive(g)


def test_output_is_appended_across_runs_with_env_and_workdir(run, tmp_path):
    out, err = tmp_path / "o.log", tmp_path / "e.log"
    out.write_text("before\n")
    work = tmp_path / "work"
    work.mkdir()
    body = (
        "print(os.environ['SK_X'], os.getcwd(), 'PATH' in os.environ, flush=True)\n"
        "print('oops', file=sys.stderr)\n"
        f"n = len(open({str(run.pids)!r}).read().split())\nsys.exit(1 if n < 2 else 0)"
    )
    run.start(argv=run.child(body), keepalive="on-failure", env={"SK_X": "x 1"},
              workdir=str(work), stdout=str(out), stderr=str(err))
    assert run.wait() == 0
    line = f"x 1 {work} True\n"
    assert out.read_text() == "before\n" + line + line
    assert err.read_text() == "oops\noops\n"


def test_stdout_and_stderr_to_one_file_share_it(run, tmp_path):
    log = tmp_path / "both.log"
    body = "print('a', flush=True)\nprint('b', file=sys.stderr, flush=True)\nprint('c', flush=True)"
    run.start(argv=run.child(body), stdout=str(log), stderr=str(log))
    run.wait()
    assert log.read_text() == "a\nb\nc\n"


def test_a_job_that_cannot_start_is_logged_to_its_stderr_file(run, tmp_path):
    err = tmp_path / "e.log"
    missing = str(tmp_path / "no-such-program")
    run.start(argv=(missing,), stderr=str(err))
    assert run.wait() == 0
    words = err.read_text()
    assert words.count("\n") == 1 and "supervise" in words and missing in words
    st = run.state()
    assert st["runs"] == 0 and st["state"] == "exited"


def test_a_job_that_cannot_start_is_retried_when_kept_alive(run, tmp_path):
    err = tmp_path / "e.log"
    run.start(argv=(str(tmp_path / "nope"),), keepalive=True, stderr=str(err))
    wait_for(lambda: err.exists() and err.read_text().count("\n") >= 2, what="two tries")
    run.stop()
    assert run.wait() == 0


def test_a_bad_command_line_is_a_usage_error(tmp_path):
    done = subprocess.run([PY, "-m", "sessionplatform.services.supervise"], capture_output=True, text=True,
                          timeout=10, check=False)
    assert done.returncode == 2 and "usage" in done.stderr
    done = subprocess.run([PY, "-m", "sessionplatform.services.supervise", str(tmp_path / "none.json")],
                          capture_output=True, text=True, timeout=10, check=False)
    assert done.returncode == 2 and "none.json" in done.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_sigterm_to_the_supervisor_stops_the_job_first(run):
    run.start(argv=run.child("time.sleep(30)"), keepalive=True)
    child = wait_for(lambda: run.child_pids(), what="the child")[0]
    wait_for(lambda: run.side("pid").exists(), what="pid file")
    run.proc.send_signal(signal.SIGTERM)
    assert run.wait() == 0
    wait_for(lambda: not alive(child), what="the child to end")
    assert run.state()["state"] == "stopped"
