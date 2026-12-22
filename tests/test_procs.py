"""`sessionplatform.procs.probe`: `os.kill(pid, 0)`'s contract, sending nothing.

On Windows `os.kill(pid, 0)` is not a probe: signal 0 is CTRL_C_EVENT, which
interrupts the whole console group (it killed a test runner during the port).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from sessionplatform import procs


def test_this_process_is_alive():
    procs.probe(os.getpid())  # must not raise


def test_an_exited_child_is_gone():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    pid = child.pid
    child.wait(timeout=30)
    with pytest.raises(ProcessLookupError):
        procs.probe(pid)


def test_a_pid_nothing_uses_is_gone():
    with pytest.raises(ProcessLookupError):
        procs.probe(2**22 + 12345)  # above Linux's pid_max and any Windows pid seen in practice


def test_probing_a_live_child_leaves_it_running():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        for _ in range(3):
            procs.probe(child.pid)
        time.sleep(0.5)
        assert child.poll() is None, "the probe disturbed the process"
    finally:
        child.kill()
        child.wait(timeout=30)


def test_probe_is_os_kill_zero_on_posix(monkeypatch):
    if os.name == "nt":
        pytest.skip("POSIX only")
    calls = []
    monkeypatch.setattr(procs.os, "kill", lambda pid, sig: calls.append((pid, sig)))
    procs.probe(4242)
    assert calls == [(4242, 0)]


SLEEPER = "import sys, time; print('up', flush=True); time.sleep(60)"


@pytest.fixture
def child():
    """A child python with awkward arguments: spaces, an empty one, quotes, non-ASCII."""
    argv = [sys.executable, "-c", SLEEPER, "--device", "Jabra Evolve2 65", "", 'say "hi"', "Mü\\"]
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, **procs.DETACHED)
    assert p.stdout.readline().strip() == b"up"
    yield p, argv
    p.kill()
    p.wait(timeout=30)
    p.stdout.close()


def _find(argv):
    return procs.without_launchers(p for p in procs.running() if p.argv[1:] == tuple(argv[1:]))


def test_running_gives_the_arguments_as_they_were_passed(child):
    _, argv = child
    if not (os.name == "nt" or os.path.exists("/proc/self/stat")):
        pytest.skip("ps joins the arguments")
    found = _find(argv)
    assert len(found) == 1, found  # a venv's launcher on Windows is not a second one
    assert abs(found[0].started - time.time()) < 60


def test_running_lists_this_process():
    me = [p for p in procs.running() if p.pid == os.getpid()]
    assert len(me) == 1 and me[0].ppid == os.getppid()


def test_ended_processes_are_not_running(child):
    p, _ = child
    p.kill()  # and not waited for: a zombie on POSIX
    for _ in range(100):
        if not any(q.pid == p.pid for q in procs.running()):
            break
        time.sleep(0.05)
    else:
        pytest.fail("still listed")


@pytest.mark.parametrize("hard", [False, True])
def test_end_ends_a_process(child, hard):
    p, _ = child
    assert procs.alive(p.pid)
    assert procs.end(p.pid, hard=hard)
    p.wait(timeout=30)
    assert not procs.alive(p.pid)


def test_ending_what_is_gone_is_false():
    assert procs.end(2**22 + 12345) is False


def test_a_launcher_is_dropped_and_its_child_kept():
    def mk(pid, ppid, *a):
        return procs.Proc(pid, ppid, a, None)

    launcher, real = mk(10, 1, "venv/python.exe", "-m", "x"), mk(11, 10, "python.exe", "-m", "x")
    other = mk(12, 10, "python.exe", "-m", "y")
    assert procs.without_launchers([launcher, real, other]) == [real, other]
    assert procs.without_launchers([launcher, other]) == [launcher, other]


def test_ps_output_is_read(monkeypatch):
    if os.name == "nt":
        pytest.skip("POSIX only")
    text = " 71 1 S 01:02 python -m ears\n 72 71 Z 00:01 (gone)\n 73 1 Ss 2-03:04:05 sh a b\n"
    monkeypatch.setattr(procs.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, text, ""))
    a, b = procs._ps()
    assert (a.pid, a.ppid, a.argv) == (71, 1, ("python", "-m", "ears"))
    assert (b.pid, b.argv) == (73, ("sh", "a", "b"))
    assert round(a.started - b.started) == 2 * 86400 + 3 * 3600 + 4 * 60 + 5 - 62
