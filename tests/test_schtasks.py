"""The Windows Task Scheduler backend, against a fake schtasks.

Every call goes to tests/_fakeschtasks.py and job files live in tmp_path:
nothing here needs Windows, and nothing starts a supervisor. What the real
schtasks does with these calls is for the Windows VM to show.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from _fakeschtasks import FakeSchtasks
from _fakesystemctl import _write_program

from sessionplatform import services
from sessionplatform.services import JobSpec, jobfile, render_plist, schtasks
from sessionplatform.services.base import Failed, Listed, Printed, Unreachable

L = "dev.sessionkit."
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
USER = "PC\\u"


@pytest.fixture
def fake(tmp_path, monkeypatch) -> FakeSchtasks:
    f = FakeSchtasks(tmp_path)
    monkeypatch.setenv("SESSIONPLATFORM_SCHTASKS", str(f.program))
    return f


@pytest.fixture
def jobs(tmp_path) -> Path:
    d = tmp_path / "services"
    d.mkdir()
    return d


@pytest.fixture
def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def backend(jobs: Path, **kw) -> schtasks.TaskScheduler:
    kw.setdefault("user", USER)
    kw.setdefault("python", "C:\\Py\\pythonw.exe")
    kw.setdefault("stop_wait_s", 0.5)
    kw.setdefault("start_wait_s", 0)       # the fake runs no supervisor to wait for
    return schtasks.TaskScheduler(jobs, **kw)


def _spec(**kw) -> JobSpec:
    return JobSpec(label=f"{L}tools.pane-state", argv=("C:\\sk\\session.exe", "pane-state", "watch"),
                   keepalive=True, **kw)


def tn(label: str) -> str:
    return f"\\sessionkit\\{label}"


def write_state(jobs: Path, label: str, **state) -> None:
    jobfile.write_atomic(jobs / f"{label}.state", jobfile_json(state))


def jobfile_json(data: dict) -> bytes:
    import json

    return json.dumps(data).encode("utf-8")


# --- Picking the backend ------------------------------------------------------------


@pytest.mark.parametrize("var", ["SESSIONPLATFORM_SERVICE_MANAGER", "SESSIONKIT_SERVICE_MANAGER"])
def test_the_variable_picks_schtasks(monkeypatch, var):
    monkeypatch.setenv(var, "schtasks")
    assert isinstance(services.current(), services.TaskScheduler)


def test_windows_picks_schtasks(monkeypatch):
    monkeypatch.setattr(services.sys, "platform", "win32")
    assert isinstance(services.current(), services.TaskScheduler)


def test_an_unknown_manager_names_all_three(monkeypatch):
    monkeypatch.setenv("SESSIONPLATFORM_SERVICE_MANAGER", "upstart")
    # sessionkit's own test reads "give launchd or systemd": keep those words.
    with pytest.raises(services.NoManager, match="give launchd or systemd.*schtasks"):
        services.current()


# --- Calling schtasks ---------------------------------------------------------------


def test_the_program_is_the_variable_then_schtasks(fake, tmp_path, monkeypatch):
    assert schtasks.TaskScheduler().program() == str(fake.program)
    monkeypatch.delenv("SESSIONPLATFORM_SCHTASKS")
    monkeypatch.setenv("SESSIONKIT_SCHTASKS", "/x/kit")
    assert schtasks.TaskScheduler().program() == "/x/kit"
    monkeypatch.delenv("SESSIONKIT_SCHTASKS")
    assert schtasks.TaskScheduler().program() == "schtasks"


def test_a_missing_schtasks_is_unreachable(tmp_path, monkeypatch, jobs):
    monkeypatch.setenv("SESSIONPLATFORM_SCHTASKS", str(tmp_path / "no-schtasks"))
    with pytest.raises(Unreachable, match="not found"):
        backend(jobs).listed()


def test_a_failing_query_is_failed_with_its_words(tmp_path, monkeypatch, jobs):
    prog = _write_program(tmp_path, "schtasks",
                          f"#!{sys.executable}\nimport sys\nprint('ERROR: Access is denied.', file=sys.stderr)\nsys.exit(1)\n")
    monkeypatch.setenv("SESSIONPLATFORM_SCHTASKS", str(prog))
    with pytest.raises(Failed, match="Access is denied"):
        backend(jobs).listed()


def test_output_that_is_not_the_locales_text_does_not_break_a_read(tmp_path, monkeypatch, jobs):
    # schtasks writes the OEM code page; Python reads the ANSI one.
    prog = _write_program(tmp_path, "schtasks",
                          f"#!{sys.executable}\nimport sys\nsys.stdout.buffer.write(b'\\x81\\x8d\\xff\\xfe')\nsys.exit(0)\n")
    monkeypatch.setenv("SESSIONPLATFORM_SCHTASKS", str(prog))
    assert backend(jobs).listed() == {}


# --- Where the files are ------------------------------------------------------------


def test_the_job_dir_is_localappdata_or_under_home(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    b = schtasks.TaskScheduler()
    assert b.job_dir(tmp_path) == tmp_path / "AppData" / "Local" / "sessionkit" / "services"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    assert b.job_dir() == tmp_path / "lad" / "sessionkit" / "services"
    monkeypatch.setenv("LOCALAPPDATA", "relative")
    assert b.job_dir(tmp_path) == tmp_path / "AppData" / "Local" / "sessionkit" / "services"
    assert schtasks.TaskScheduler(tmp_path / "given").job_dir() == tmp_path / "given"


def test_the_task_runs_pythonw_beside_python_when_there_is_one(tmp_path):
    (tmp_path / "python.exe").write_bytes(b"")
    assert schtasks.task_python(str(tmp_path / "python.exe")) == str(tmp_path / "python.exe")
    (tmp_path / "pythonw.exe").write_bytes(b"")
    assert schtasks.task_python(str(tmp_path / "python.exe")) == str(tmp_path / "pythonw.exe")


def test_the_current_user_is_domain_and_name_on_windows(monkeypatch):
    monkeypatch.setattr(schtasks.os, "name", "nt")
    monkeypatch.setenv("USERDOMAIN", "AI-PILOT")
    monkeypatch.setenv("USERNAME", "robert")
    assert schtasks.current_user() == "AI-PILOT\\robert"
    monkeypatch.delenv("USERDOMAIN")
    assert schtasks.current_user() == "robert"


def test_job_files_on_disk(jobs):
    b = backend(jobs)
    jobfile.write_job(_spec(), jobs / f"{L}tools.pane-state.json")
    (jobs / "other.json").write_text("{}")
    (jobs / f"{L}bad.json").write_text("not json")
    assert b.job_labels() == [f"{L}bad", f"{L}tools.pane-state"]
    assert b.job_path(f"{L}x") == jobs / f"{L}x.json"
    assert b.job(f"{L}none") is None
    assert b.job(f"{L}bad") is None
    import plistlib

    assert b.job(f"{L}tools.pane-state") == plistlib.loads(render_plist(_spec()))


# --- Installing, starting and stopping ----------------------------------------------


def test_install_writes_the_job_file_and_creates_the_task(fake, jobs):
    b = backend(jobs)
    path = b.install(_spec())
    assert path == jobs / f"{L}tools.pane-state.json"
    assert jobfile.read_job(path) == _spec()
    (call,) = fake.calls()
    assert call[:3] == ["/Create", "/TN", tn(f"{L}tools.pane-state")]
    assert call[3] == "/XML" and call[5:] == ["/F"]
    assert not Path(call[4]).exists()  # the XML was a temporary file
    root = ET.fromstring(fake.load()["tasks"][tn(f"{L}tools.pane-state")]["xml"].encode("utf-16"))
    assert root.find("t:Actions/t:Exec/t:Command", NS).text == "C:\\Py\\pythonw.exe"
    assert root.find("t:Actions/t:Exec/t:Arguments", NS).text.endswith(str(path))
    assert root.find("t:Triggers/t:LogonTrigger/t:UserId", NS).text == USER


def test_a_failed_create_is_failed(fake, jobs):
    fake.state["rc"] = {"create": 1}
    fake.save()
    with pytest.raises(Failed, match="fake create failed"):
        backend(jobs).install(_spec())


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_install_can_write_a_private_job_file(fake, jobs):
    path = backend(jobs).install(_spec(), mode=0o600)
    assert path.stat().st_mode & 0o777 == 0o600


def test_install_makes_the_job_folder(fake, tmp_path):
    assert backend(tmp_path / "a" / "b").install(_spec()).exists()


def test_load_clears_the_stop_file_and_runs_the_task(fake, jobs):
    label = f"{L}x.t"
    fake.task(tn(label))
    (jobs / f"{label}.stop").write_text("")
    assert backend(jobs).load(label).rc == 0
    assert not (jobs / f"{label}.stop").exists()
    assert fake.calls() == [["/Run", "/TN", tn(label)]]


def test_unload_writes_the_stop_file_then_ends_the_task(fake, jobs):
    label = f"{L}x.t"
    fake.task(tn(label), status="Running")
    ran = backend(jobs).unload(label)
    assert ran.rc == 0 and ran.tool == "schtasks"
    assert (jobs / f"{label}.stop").exists()
    assert fake.calls() == [["/End", "/TN", tn(label)]]


def test_unload_does_not_end_a_supervisor_that_stopped_on_its_own(fake, jobs, dead_pid):
    label = f"{L}x.t"
    fake.task(tn(label))
    write_state(jobs, label, pid=None, state="stopped", supervisor=dead_pid)
    assert backend(jobs).unload(label).rc == 0
    assert fake.calls() == []


def test_unload_ends_a_supervisor_that_does_not_stop_in_time(fake, jobs):
    label = f"{L}x.t"
    fake.task(tn(label), status="Running")
    write_state(jobs, label, pid=None, state="running", supervisor=os.getpid())
    backend(jobs, stop_wait_s=0.1).unload(label)
    assert fake.calls() == [["/End", "/TN", tn(label)]]


def test_remove_unloads_deletes_the_task_and_every_file(fake, jobs):
    b = backend(jobs)
    label = f"{L}tools.pane-state"
    b.install(_spec())
    write_state(jobs, label, pid=None, state="exited", supervisor=0)
    (jobs / f"{label}.pid").write_text("1")
    b.remove(label)
    assert fake.calls()[-1] == ["/Delete", "/TN", tn(label), "/F"]
    assert tn(label) not in fake.load()["tasks"]
    assert sorted(p.name for p in jobs.iterdir()) == []


def test_remove_of_a_job_with_no_task_is_quiet(fake, jobs):
    backend(jobs).remove(f"{L}x.none")
    assert ["/Delete", "/TN", tn(f"{L}x.none"), "/F"] in fake.calls()


def test_restart_stops_then_starts_and_leaves_no_stop_file(fake, jobs):
    label = f"{L}x.t"
    fake.task(tn(label), status="Running")
    ran = backend(jobs).restart(label)
    assert ran.rc == 0
    assert fake.calls() == [["/End", "/TN", tn(label)], ["/Run", "/TN", tn(label)]]
    assert not (jobs / f"{label}.stop").exists()


# --- Reading state ------------------------------------------------------------------


def test_listed_is_the_kits_tasks_not_stopped_with_pid_and_status(fake, jobs, dead_pid):
    me = os.getpid()
    fake.task(tn(f"{L}x.run"), status="Running")
    fake.task(tn(f"{L}x.bad"))
    fake.task(tn(f"{L}x.off"))
    fake.task(tn(f"{L}x.stale"))
    fake.state["extra_rows"] = [
        ["PC", "\\Microsoft\\Windows\\Defrag\\ScheduledDefrag", "N/A", "Bereit"] + ["N/A"] * 24,
        # A task with two triggers is two rows; localized words do not matter.
        ["PC", tn(f"{L}x.bad"), "N/A", "Wird ausgeführt", "x", "x", "0"] + ["N/A"] * 21,
        ["too", "short"],
    ]
    fake.save()
    (jobs / f"{L}x.run.pid").write_text(f"{me}\n")
    write_state(jobs, f"{L}x.run", pid=me, status=None, runs=1, state="running", supervisor=me)
    write_state(jobs, f"{L}x.bad", pid=None, status=3, runs=4, state="waiting", supervisor=me)
    (jobs / f"{L}x.off.stop").write_text("")
    (jobs / f"{L}x.stale.pid").write_text(f"{dead_pid}\n")
    got = backend(jobs).listed()
    assert got == {
        f"{L}x.run": Listed(me, None),
        f"{L}x.bad": Listed(None, 3),
        f"{L}x.stale": Listed(None, None),
    }
    assert fake.calls() == [["/Query", "/FO", "CSV", "/NH", "/V"]]


def test_parse_query_reads_by_column_position():
    text = '"PC","\\sessionkit\\a","N/A","Prêt","x","x","267011"\r\n"PC","\\other\\b","N/A","Ready"\r\n'
    assert schtasks.parse_query(text) == {"a": ["PC", "\\sessionkit\\a", "N/A", "Prêt", "x", "x", "267011"]}


def test_printed_of_an_unknown_task_is_none(fake, jobs):
    assert backend(jobs).printed(f"{L}x.none") is None


def test_printed_reads_the_state_file(fake, jobs, dead_pid):
    me = os.getpid()
    b = backend(jobs)
    for name in ("run", "bad", "sig", "off"):
        fake.task(tn(f"{L}x.{name}"))
    (jobs / f"{L}x.run.pid").write_text(f"{me}\n")
    write_state(jobs, f"{L}x.run", pid=me, status=None, runs=2, state="running", supervisor=me)
    write_state(jobs, f"{L}x.bad", pid=None, status=3, runs=4, state="waiting", supervisor=me)
    write_state(jobs, f"{L}x.sig", pid=None, status=-15, runs=1, state="exited", supervisor=dead_pid)
    write_state(jobs, f"{L}x.off", pid=None, status=0, runs=1, state="stopped", supervisor=dead_pid)
    (jobs / f"{L}x.off.stop").write_text("")
    assert b.printed(f"{L}x.run") == Printed(pid=me, state="running", runs=2, never_exited=True)
    assert b.printed(f"{L}x.bad") == Printed(state="waiting", runs=4, exit_code=3)
    assert b.printed(f"{L}x.sig") == Printed(state="exited", runs=1, signal=15, signal_name="Terminated")
    assert b.printed(f"{L}x.off") == Printed(state="stopped", runs=1, exit_code=0)
    assert fake.calls()[0] == ["/Query", "/TN", tn(f"{L}x.run"), "/FO", "CSV", "/NH", "/V"]


def test_printed_of_a_task_never_started_says_so(fake, jobs):
    fake.task(tn(f"{L}x.new"))
    assert backend(jobs).printed(f"{L}x.new") == Printed(state="not running")


def test_pid_is_the_pid_file_when_that_process_lives(jobs, dead_pid):
    b = backend(jobs)
    (jobs / f"{L}x.run.pid").write_text(f"{os.getpid()}\n")
    (jobs / f"{L}x.dead.pid").write_text(f"{dead_pid}\n")
    (jobs / f"{L}x.junk.pid").write_text("x\n")
    assert b.pid(f"{L}x.run") == os.getpid()
    assert b.pid(f"{L}x.dead") is None
    assert b.pid(f"{L}x.junk") is None
    assert b.pid(f"{L}x.none") is None


# --- Words --------------------------------------------------------------------------


def test_the_backend_words_name_task_scheduler_never_the_others(jobs):
    b = backend(jobs)
    words = " ".join(
        [
            b.domain(),
            b.unreachable_words("x"),
            b.list_failed_words(),
            b.status_unreachable_words(),
            b.load_hint(f"{L}x.t", jobs / f"{L}x.t.json"),
            *b.restart_fallback(f"{L}x.t"),
        ]
    )
    for other in ("launchctl", "launchd", "systemctl", "systemd", "journalctl"):
        assert other not in words
    assert f'schtasks /Run /TN "{tn(f"{L}x.t")}"' in b.load_hint(f"{L}x.t", jobs / f"{L}x.t.json")
    assert str(jobs / f"{L}x.t.stop") in b.load_hint(f"{L}x.t", jobs / f"{L}x.t.json")
    assert b.log_hint(f"{L}x.t") is None
    assert b.file_word == "job file" and b.name == "schtasks"


# --- The backend and a real supervisor agree ------------------------------------


def test_the_backend_reads_and_stops_a_real_supervisor(fake, jobs, tmp_path):
    label = f"{L}x.real"
    pids = tmp_path / "pids"
    body = f"import os, time\nopen({str(pids)!r}, 'a').write(f'{{os.getpid()}}\\n')\ntime.sleep(30)"
    b = backend(jobs, stop_wait_s=5)
    path = b.install(JobSpec(label=label, argv=(getattr(sys, "_base_executable", None) or sys.executable, "-c", body),
                             keepalive=True, throttle=0))  # base python: see test_supervise JOB_PY
    sup = subprocess.Popen([sys.executable, "-m", "sessionplatform.services.supervise", str(path)],
                           start_new_session=True)
    try:
        end = time.monotonic() + 5
        while (b.pid(label) is None or not pids.exists()) and time.monotonic() < end:
            time.sleep(0.02)
        child = int(pids.read_text().split()[0])
        assert b.pid(label) == child
        assert b.listed() == {label: Listed(child, None)}
        assert b.printed(label) == Printed(pid=child, state="running", runs=1, never_exited=True)
        calls = len(fake.calls())
        assert b.unload(label).rc == 0
        assert sup.wait(timeout=5) == 0
        assert fake.calls()[calls:] == []  # it stopped on the stop file: no /End
        assert b.pid(label) is None and b.listed() == {}
        assert b.printed(label).state == "stopped"
    finally:
        if sup.poll() is None:  # a failed assert: let it stop its job, then make sure
            (jobs / f"{label}.stop").write_text("")
            with contextlib.suppress(subprocess.TimeoutExpired):
                sup.wait(timeout=5)
            sup.kill()
            sup.wait(timeout=5)
        for pid in (int(x) for x in pids.read_text().split()) if pids.exists() else ():
            with contextlib.suppress(OSError):  # gone: ProcessLookupError, or OSError 87 on Windows
                os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))  # no SIGKILL on Windows


def _says(b, label, **state):
    b._side(label, "state").write_text(json.dumps(state))


def test_load_is_not_a_success_when_no_supervisor_comes_up(fake, jobs):
    """Seen on Windows: /Run said SUCCESS, the supervisor could not be imported, nothing ran."""
    label = f"{L}x.t"
    b = backend(jobs, start_wait_s=0.2)
    b.install(JobSpec(label=label, argv=(sys.executable, "-V")))
    _says(b, label, state="stopped", supervisor=0)          # from the last run: no word of this one
    ran = b.load(label)
    assert ran.rc == 1 and "supervisor said nothing" in ran.words


def test_load_answers_when_the_supervisor_speaks_or_already_runs(fake, jobs, monkeypatch):
    label = f"{L}x.t"
    b = backend(jobs, start_wait_s=5)
    b.install(JobSpec(label=label, argv=(sys.executable, "-V")))
    run = b.schtasks

    def runs(*args):
        if args[0] == "/Run":
            _says(b, label, state="exited", supervisor=0)    # one that ended at once still spoke
        return run(*args)
    monkeypatch.setattr(b, "schtasks", runs)
    assert b.load(label).rc == 0
    _says(b, label, state="running", supervisor=os.getpid())
    monkeypatch.setattr(b, "schtasks", run)
    assert b.load(label).rc == 0


def test_log_hint_is_the_jobs_own_log(fake, jobs):
    b = backend(jobs)
    b.install(JobSpec(label=f"{L}x.t", argv=(sys.executable, "-V"), stderr=str(jobs / "t.log")))
    assert b.log_hint(f"{L}x.t") == str(jobs / "t.log")
