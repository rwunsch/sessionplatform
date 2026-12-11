"""The systemd --user backend: reads, restart, unit files, and picking a backend.

Every call goes to a fake systemctl (tests/_fakesystemctl.py) and unit files
live in tmp_path: nothing reads or writes the real user manager.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from _fakesystemctl import FakeSystemctl, _write_program

from sessionplatform import services
from sessionplatform.services import systemd
from sessionplatform.services.base import Failed, Listed, Printed, Unreachable

L = "dev.sessionkit."

DAEMON = """[Unit]
Description=talk

[Service]
ExecStart=/usr/bin/talk --serve
Environment="DC_HOME=/x/alpha" OTHER=1
Restart=on-failure
StandardOutput=append:/tmp/talk.log
StandardError=append:/tmp/talk.err
"""


@pytest.fixture
def fake(tmp_path, monkeypatch) -> FakeSystemctl:
    f = FakeSystemctl(tmp_path)
    monkeypatch.setenv("SESSIONPLATFORM_SYSTEMCTL", str(f.program))
    return f


@pytest.fixture
def units(tmp_path) -> Path:
    d = tmp_path / "units"
    d.mkdir()
    return d


def write(units: Path, label: str, text: str) -> Path:
    path = units / f"{label}.service"
    path.write_text(text, encoding="utf-8")
    return path


# --- Picking a backend --------------------------------------------------------


def test_current_picks_by_the_variable_then_the_platform(monkeypatch):
    monkeypatch.setenv("SESSIONPLATFORM_SERVICE_MANAGER", "systemd")
    assert isinstance(services.current(), services.SystemdUser)
    monkeypatch.setenv("SESSIONPLATFORM_SERVICE_MANAGER", "launchd")
    assert isinstance(services.current(), services.Launchd)
    monkeypatch.delenv("SESSIONPLATFORM_SERVICE_MANAGER")
    monkeypatch.setattr(services.sys, "platform", "darwin")
    assert isinstance(services.current(), services.Launchd)
    monkeypatch.setattr(services.sys, "platform", "linux")
    monkeypatch.setattr(services, "SYSTEMD_RUNNING", Path("/no/such/dir"))
    with pytest.raises(services.NoManager, match="no service manager"):
        services.current()


def test_the_kits_variable_still_picks(monkeypatch):
    monkeypatch.setenv("SESSIONKIT_SERVICE_MANAGER", "systemd")
    assert isinstance(services.current(), services.SystemdUser)
    monkeypatch.setenv("SESSIONKIT_SERVICE_MANAGER", "upstart")
    with pytest.raises(services.NoManager, match="give launchd or systemd"):
        services.current()


def test_no_manager_is_unreachable_so_one_except_catches_both():
    assert issubclass(services.NoManager, Unreachable)


# --- Reading systemd ---------------------------------------------------------


def test_running_failed_enabled_and_disabled_units(fake, units):
    for name in ("run", "bad", "idle", "off"):
        write(units, f"{L}x.{name}", "[Service]\nExecStart=/bin/t\n")
    fake.unit(f"{L}x.run", ActiveState="active", SubState="running", MainPID="42")
    fake.unit(f"{L}x.bad", ActiveState="failed", ExecMainCode="1", ExecMainStatus="3")
    fake.unit(f"{L}x.idle")  # enabled, inactive: loaded, not running
    fake.unit(f"{L}x.off", UnitFileState="disabled")  # not loaded
    got = systemd.SystemdUser(units).listed()
    assert got == {
        f"{L}x.run": Listed(42, 0),
        f"{L}x.bad": Listed(None, 3),
        f"{L}x.idle": Listed(None, 0),
    }
    shows = [c for c in fake.calls() if c[1] == "show"]
    assert len(shows) == 1  # one call for every unit
    assert all(u.startswith(L) for u in shows[0][shows[0].index("--") + 1 :])


def test_a_signal_is_a_negative_status_and_named_in_print(fake, units):
    fake.unit(f"{L}x.t", ActiveState="failed", ExecMainCode="2", ExecMainStatus="15")
    b = systemd.SystemdUser(units)
    assert b.listed() == {f"{L}x.t": Listed(None, -15)}
    assert b.printed(f"{L}x.t") == Printed(
        state="failed (dead)", signal=15, signal_name="Terminated"
    )


def test_print_of_an_unknown_unit_is_none(fake, units):
    assert systemd.SystemdUser(units).printed(f"{L}x.none") is None


def test_restart_runs_systemctl_user_restart(fake, units):
    ran = systemd.SystemdUser(units).restart(f"{L}x.t")
    assert ran.rc == 0
    assert fake.calls() == [["--user", "restart", f"{L}x.t.service"]]


def test_a_failed_restart_is_worded_as_systemctl(fake, units):
    fake.state["restart_rc"] = 5
    fake.save()
    assert systemd.SystemdUser(units).restart(f"{L}x.t").words == "systemctl exited 5"


def test_no_user_bus_is_unreachable(fake, units):
    fake.state["nobus"] = True
    fake.save()
    with pytest.raises(Unreachable, match="Failed to connect to bus"):
        systemd.SystemdUser(units).listed()


def test_a_missing_systemctl_is_unreachable(tmp_path, monkeypatch, units):
    monkeypatch.setenv("SESSIONPLATFORM_SYSTEMCTL", str(tmp_path / "no-systemctl"))
    with pytest.raises(Unreachable, match="not found"):
        systemd.SystemdUser(units).listed()


def test_the_kits_systemctl_variable_still_works(tmp_path, monkeypatch, units):
    f = FakeSystemctl(tmp_path)
    monkeypatch.setenv("SESSIONKIT_SYSTEMCTL", str(f.program))
    systemd.SystemdUser(units).restart(f"{L}x.t")
    assert f.calls() == [["--user", "restart", f"{L}x.t.service"]]


def test_list_units_failing_otherwise_is_failed(tmp_path, monkeypatch, units):
    prog = _write_program(
        tmp_path, "systemctl", f"#!{sys.executable}\nimport sys\nprint('boom', file=sys.stderr)\nsys.exit(4)\n"
    )
    monkeypatch.setenv("SESSIONPLATFORM_SYSTEMCTL", str(prog))
    with pytest.raises(Failed, match="boom"):
        systemd.SystemdUser(units).listed()


def test_unit_files_on_disk(units):
    write(units, f"{L}x.t", DAEMON)
    (units / "other.service").write_text("[Service]\n")
    b = systemd.SystemdUser(units)
    assert b.job_labels() == [f"{L}x.t"]
    assert b.job_path(f"{L}x.t") == units / f"{L}x.t.service"
    assert b.job(f"{L}x.none") is None
    assert b.job(f"{L}x.t")["StandardOutPath"] == "/tmp/talk.log"


def test_the_default_unit_dir_is_under_home(tmp_path):
    assert systemd.SystemdUser().unit_dir(tmp_path) == tmp_path / ".config/systemd/user"


def test_restart_maps_to_keepalive():
    on_failure = systemd.parse_unit(DAEMON)
    assert on_failure["KeepAlive"] == {"SuccessfulExit": False}
    assert systemd.parse_unit("[Service]\nRestart=always\n")["KeepAlive"] is True
    assert "KeepAlive" not in systemd.parse_unit("[Service]\nRestart=no\n")
    assert on_failure["EnvironmentVariables"] == {"DC_HOME": "/x/alpha", "OTHER": "1"}
    assert on_failure["StandardErrorPath"] == "/tmp/talk.err"


def test_the_backend_words_name_systemctl_never_launchctl():
    b = systemd.SystemdUser()
    words = " ".join(
        [
            b.unreachable_words("x"),
            b.list_failed_words(),
            b.status_unreachable_words(),
            b.load_hint(f"{L}x.t", Path("/u")),
            *b.restart_fallback(f"{L}x.t"),
            b.log_hint(f"{L}x.t"),
        ]
    )
    assert "launchctl" not in words and "launchd" not in words
    assert b.load_hint(f"{L}x.t", Path("/u")) == f"systemctl --user enable --now {L}x.t.service"
    assert b.log_hint(f"{L}x.t") == f"journalctl --user -u {L}x.t.service"
    assert b.file_word == "unit"


# --- Installing, starting and stopping a job ----------------------------------------


def _spec(**kw):
    from sessionplatform.services import JobSpec

    return JobSpec(label=f"{L}tools.pane-state", argv=("/usr/bin/session", "pane-state", "watch"),
                   keepalive=True, **kw)


def test_install_writes_the_rendered_unit_and_reloads(fake, units):
    from sessionplatform.services import render_unit

    b = systemd.SystemdUser(units)
    path = b.install(_spec())
    assert path == units / f"{L}tools.pane-state.service"
    assert path.read_text(encoding="utf-8") == render_unit(_spec())
    assert fake.calls() == [["--user", "daemon-reload"]]


def test_install_makes_the_unit_folder(fake, tmp_path):
    b = systemd.SystemdUser(tmp_path / "a" / "b")
    assert b.install(_spec()).exists()


def test_load_enables_and_starts_a_job_that_runs_at_login(fake, units):
    assert systemd.SystemdUser(units).load(f"{L}x.t").rc == 0
    assert fake.calls() == [["--user", "enable", "--now", f"{L}x.t.service"]]


def test_load_only_starts_a_job_with_no_install_section(fake, units):
    b = systemd.SystemdUser(units)
    b.install(_spec(run_at_load=False))
    b.load(f"{L}tools.pane-state")
    assert fake.calls()[-1] == ["--user", "start", f"{L}tools.pane-state.service"]


def test_unload_disables_and_stops(fake, units):
    assert systemd.SystemdUser(units).unload(f"{L}x.t").rc == 0
    assert fake.calls() == [["--user", "disable", "--now", f"{L}x.t.service"]]


def test_remove_unloads_deletes_the_file_and_reloads(fake, units):
    b = systemd.SystemdUser(units)
    path = b.install(_spec())
    b.remove(f"{L}tools.pane-state")
    assert not path.exists()
    assert fake.calls()[-2:] == [
        ["--user", "disable", "--now", f"{L}tools.pane-state.service"],
        ["--user", "daemon-reload"],
    ]


def test_remove_of_a_job_with_no_file_is_quiet(fake, units):
    systemd.SystemdUser(units).remove(f"{L}x.none")
    assert ["--user", "daemon-reload"] in fake.calls()


def test_a_failed_enable_is_a_ran_with_its_words(fake, units):
    fake.state["enable_rc"] = 1
    fake.save()
    ran = systemd.SystemdUser(units).load(f"{L}x.t")
    assert ran.rc == 1 and ran.words == "systemctl exited 1"


def test_pid_reads_main_pid_of_a_running_unit(fake, units):
    fake.unit(f"{L}x.t", ActiveState="active", SubState="running", MainPID="4242")
    fake.unit(f"{L}x.dead")
    b = systemd.SystemdUser(units)
    assert b.pid(f"{L}x.t") == 4242
    assert b.pid(f"{L}x.dead") is None
    assert b.pid(f"{L}x.none") is None


def test_xdg_config_home_moves_the_unit_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert systemd.SystemdUser().unit_dir() == tmp_path / "cfg" / "systemd" / "user"


def test_a_relative_xdg_config_home_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", "rel/cfg")
    assert systemd.SystemdUser().unit_dir(tmp_path) == tmp_path / ".config/systemd/user"


def test_parse_unit_reads_kill_mode_process_as_abandon(units):
    from sessionplatform.services import JobSpec, render_unit

    text = render_unit(JobSpec(label=f"{L}k", argv=("/bin/k",), abandon_group=True))
    assert systemd.parse_unit(text).get("AbandonProcessGroup") is True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_install_can_write_a_private_unit(fake, units):
    path = systemd.SystemdUser(units).install(_spec(), mode=0o600)
    assert path.stat().st_mode & 0o777 == 0o600
