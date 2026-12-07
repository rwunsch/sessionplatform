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
