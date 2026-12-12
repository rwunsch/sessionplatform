"""`sessionplatform.watch`: wait for a change to one directory, on every OS.

Every change is made by a second process, as a mail delivery is: a watch
that only hears its own process's writes would pass a same-process test and
stay deaf in use. Each case runs for every kind this host has: its native
kind (kqueue on macOS, inotify on Linux) and `poll`, forced with
SESSIONPLATFORM_WATCH=poll. A kind this host does not have is skipped.
"""

from __future__ import annotations

import os
import select
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from sessionplatform import paths, watch

KINDS = ("kqueue", "inotify", "poll")


def _native_kind() -> str:
    """This host's own kind (conftest clears SESSIONPLATFORM_WATCH for every test)."""
    return watch.watch_kind()


@pytest.fixture(params=KINDS)
def kind(request, monkeypatch) -> str:
    """Each kind in turn; `poll` is forced, a native kind must be this host's."""
    name = request.param
    monkeypatch.delenv(watch.WATCH_VAR, raising=False)
    if name == "poll":
        monkeypatch.setenv(watch.WATCH_VAR, "poll")
    elif watch.watch_kind() != name:
        pytest.skip(f"{name} is not this host's watch ({watch.watch_kind()} is)")
    return name


# The child: wait DELAY seconds, then make the change OP to directory DIR.
_CHILD = textwrap.dedent(
    """
    import os, sys, time
    from sessionplatform import paths
    d, op, name, delay = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])
    time.sleep(delay)
    target = paths.native(os.path.join(d, name))
    if op == "create":
        with open(target, "wb") as fh:
            fh.write(b"x")
    elif op == "remove":
        os.remove(target)
    elif op == "rename-in":
        src = paths.native(os.path.join(os.path.dirname(d), name))
        os.replace(src, target)
    """
)


def _child(directory: Path, op: str, name: str = "arrival", delay: float = 0.2):
    return subprocess.Popen(
        [sys.executable, "-c", _CHILD, str(directory), op, name, str(delay)]
    )


def _woken_by(directory: Path, op: str, name: str = "arrival") -> float:
    """Arm a Waiter on DIRECTORY, have a child make OP, return wait(5)'s duration."""
    w = watch.Waiter(directory)
    try:
        proc = _child(directory, op, name)
        t0 = time.monotonic()
        w.wait(5)
        took = time.monotonic() - t0
        assert proc.wait(timeout=30) == 0
    finally:
        w.close()
    return took


def test_watch_kind_names_one_of_the_three():
    assert _native_kind() in KINDS


def test_the_native_kind_is_the_platforms_event_api():
    native = _native_kind()
    if hasattr(select, "kqueue"):
        assert native == "kqueue"
    elif sys.platform.startswith("linux"):
        assert native == "inotify"
    else:
        assert native == "poll"


def test_the_variable_forces_poll_anywhere(monkeypatch):
    monkeypatch.setenv(watch.WATCH_VAR, "poll")
    assert watch.watch_kind() == "poll"


def test_any_other_value_of_the_variable_is_the_native_kind(monkeypatch):
    native = _native_kind()
    for value in ("", "kqueue-please", "POLLING"):
        monkeypatch.setenv(watch.WATCH_VAR, value)
        assert watch.watch_kind() == native


def test_a_waiter_reports_its_kind(tmp_path, kind):
    w = watch.Waiter(tmp_path)
    try:
        assert w.kind == kind
    finally:
        w.close()


def test_a_file_created_by_another_process_wakes_the_wait(tmp_path, kind):
    took = _woken_by(tmp_path, "create")
    assert took < 1.0, f"{kind} woke after {took:.2f}s"
    assert (tmp_path / "arrival").exists()


def test_a_file_renamed_in_by_another_process_wakes_the_wait(tmp_path, kind):
    """The MDA's move: written elsewhere, renamed into the watched dir."""
    box = tmp_path / "new"
    box.mkdir()
    (tmp_path / "arrival").write_bytes(b"x")
    took = _woken_by(box, "rename-in")
    assert took < 1.0, f"{kind} woke after {took:.2f}s"


def test_a_file_removed_by_another_process_wakes_the_wait(tmp_path, kind):
    (tmp_path / "leaving").write_bytes(b"x")
    took = _woken_by(tmp_path, "remove", "leaving")
    assert took < 1.0, f"{kind} woke after {took:.2f}s"


def test_a_quiet_directory_waits_the_whole_time(tmp_path, kind):
    """A wake below needs a change: without one, wait(S) takes about S. Poll
    in particular does not return after its first interval."""
    w = watch.Waiter(tmp_path)
    try:
        t0 = time.monotonic()
        w.wait(1.2)
        took = time.monotonic() - t0
    finally:
        w.close()
    assert 1.1 <= took < 3.0, took


def test_wait_zero_returns_at_once(tmp_path, kind):
    w = watch.Waiter(tmp_path)
    try:
        t0 = time.monotonic()
        w.wait(0)
        w.wait(-1)
        assert time.monotonic() - t0 < 0.3
    finally:
        w.close()


def test_a_change_between_two_waits_is_not_lost(tmp_path, kind):
    """A file that lands while the caller is rescanning, not waiting, still
    ends the next wait at once."""
    w = watch.Waiter(tmp_path)
    try:
        proc = _child(tmp_path, "create", delay=0)
        assert proc.wait(timeout=30) == 0
        t0 = time.monotonic()
        w.wait(5)
        assert time.monotonic() - t0 < 1.0
    finally:
        w.close()


def test_a_missing_directory_is_an_oserror(tmp_path, kind):
    with pytest.raises(FileNotFoundError):
        watch.Waiter(tmp_path / "no-such-dir")


def test_close_twice_is_harmless(tmp_path, kind):
    w = watch.Waiter(tmp_path)
    w.close()
    w.close()


def test_a_directory_past_windows_260_limit_wakes_poll(tmp_path, monkeypatch):
    """Poll scans through `paths.native`, so a box deeper than MAX_PATH on
    Windows (LongPathsEnabled off) is watched like any other."""
    monkeypatch.setenv(watch.WATCH_VAR, "poll")
    deep = tmp_path
    while len(str(deep)) < 320:
        deep = deep / ("d" * 40)
    os.makedirs(paths.native(deep))
    took = _woken_by(deep, "create")
    assert took < 1.0, took


_NO_EVENT_API = textwrap.dedent(
    """
    import select, sys, tempfile, time
    vars(select).pop("kqueue", None)
    sys.platform = "win32"
    from sessionplatform import watch
    assert watch.watch_kind() == "poll", watch.watch_kind()
    d = tempfile.mkdtemp()
    w = watch.Waiter(d)
    assert w.kind == "poll"
    t0 = time.monotonic()
    w.wait(0.6)
    assert time.monotonic() - t0 >= 0.5
    w.close()
    """
)


def test_a_platform_with_no_event_api_polls(monkeypatch):
    """No kqueue and no inotify (as on Windows): the module imports, the
    kind is poll, and a Waiter works. Run in a fresh interpreter, so the
    import itself is under the simulated platform."""
    monkeypatch.delenv(watch.WATCH_VAR, raising=False)
    subprocess.run([sys.executable, "-c", _NO_EVENT_API], check=True, timeout=30)
