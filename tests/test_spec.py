"""JobSpec and its two renderings: the systemd unit (golden) and the launchd
plist, held equal to the dicts the family's installs write today."""

from __future__ import annotations

import plistlib

import pytest

from sessionplatform.services import systemd
from sessionplatform.services.spec import JobSpec, render_plist, render_unit

L = "dev.sessionkit."

GOLDEN = """[Unit]
Description=Session Kit talk server

[Service]
Type=simple
ExecStart=/opt/sk/bin/talk --name "two words" 100%% "$$HOME"
WorkingDirectory=/home/u/.sessionkit/voice
Environment=A=1
Environment="B=has space"
Environment="C=50%% $HOME"
Restart=on-failure
SuccessExitStatus=143
RestartSec=10
StandardOutput=append:/home/u/.sessionkit/voice/log/talk.out
StandardError=append:/home/u/.sessionkit/voice/log/talk.err

[Install]
WantedBy=default.target
"""

TALK = JobSpec(
    label=f"{L}voice.talk",
    argv=("/opt/sk/bin/talk", "--name", "two words", "100%", "$HOME"),
    env={"B": "has space", "A": "1", "C": "50% $HOME"},
    workdir="/home/u/.sessionkit/voice",
    keepalive="on-failure",
    throttle=10,
    stdout="/home/u/.sessionkit/voice/log/talk.out",
    stderr="/home/u/.sessionkit/voice/log/talk.err",
    description="Session Kit talk server",
)


def test_render_unit_golden():
    assert render_unit(TALK) == GOLDEN


def test_render_unit_then_read_round_trips():
    spec = JobSpec(
        label=f"{L}voice.talk",
        argv=("/opt/sk/bin/talk", "two words", "100%", "$HOME"),
        env={"C": "50% $HOME", "B": "has space"},
        keepalive=True,
        stdout="/tmp/o.log",
    )
    back = systemd.parse_unit(render_unit(spec))
    assert back["ProgramArguments"] == list(spec.argv)
    assert back["EnvironmentVariables"] == spec.env
    assert back["KeepAlive"] is True and back["StandardOutPath"] == "/tmp/o.log"
    assert "StandardErrorPath" not in back


def test_a_stop_by_sigterm_is_a_clean_exit():
    """A Python job that catches SIGTERM to close down exits 128+15. Without this line systemd
    marks the stopped unit failed and still lists it, so a replace waiting for it to go fails."""
    for keep in (True, "on-failure", False):
        spec = JobSpec(label=f"{L}x.t", argv=("/bin/true",), keepalive=keep)
        assert "\nSuccessExitStatus=143\n" in render_unit(spec)


def test_a_job_not_run_at_load_has_no_install_section():
    spec = JobSpec(label=f"{L}x.t", argv=("/bin/true",), run_at_load=False)
    assert "[Install]" not in render_unit(spec)
    assert plistlib.loads(render_plist(spec))["RunAtLoad"] is False


# The family's daemons today (sessionmail _pull_agent.render, sessiontools
# pane_state_agent.plist, sessionphone service.job): this dict shape, written
# with plistlib.dumps. render_plist must give the same bytes from a JobSpec.
def test_render_plist_matches_the_familys_daemon_plists_byte_for_byte():
    today = plistlib.dumps(
        {
            "Label": f"{L}tools.pane-state",
            "ProgramArguments": ["/u/bin/session", "pane-state", "watch"],
            "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/bin"},
            "WorkingDirectory": "/u/.sessionkit/tools",
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 30,
            "StandardOutPath": "/u/log/pane.log",
            "StandardErrorPath": "/u/log/pane.log",
        }
    )
    spec = JobSpec(
        label=f"{L}tools.pane-state",
        argv=("/u/bin/session", "pane-state", "watch"),
        env={"PATH": "/opt/homebrew/bin:/usr/bin"},
        workdir="/u/.sessionkit/tools",
        keepalive=True,
        throttle=30,
        stdout="/u/log/pane.log",
        stderr="/u/log/pane.log",
    )
    assert render_plist(spec) == today


def test_render_plist_on_failure_and_on_demand():
    on_failure = plistlib.loads(render_plist(TALK))
    assert on_failure["KeepAlive"] == {"SuccessfulExit": False}
    assert on_failure["ProgramArguments"][-1] == "$HOME"  # launchd expands nothing
    on_demand = plistlib.loads(render_plist(JobSpec(label=f"{L}x.t", argv=("/bin/true",))))
    assert "KeepAlive" not in on_demand and "EnvironmentVariables" not in on_demand


@pytest.mark.parametrize(
    "bad",
    [
        {"argv": ("talk",)},
        {"argv": ()},
        {"label": "has space"},
        {"keepalive": "sometimes"},
        {"keepalive": 1},
        {"env": {"A B": "1"}},
    ],
)
@pytest.mark.parametrize("render", [render_unit, render_plist])
def test_both_renderers_refuse_what_a_manager_would_misread(bad, render):
    fields = {"label": f"{L}voice.talk", "argv": ("/bin/true",), **bad}
    with pytest.raises(ValueError):
        render(JobSpec(**fields))


def test_abandon_group_is_launchds_abandon_and_systemds_kill_mode_process():
    s = JobSpec(label="dev.sessionkit.voice.ears-keeper", argv=("/bin/keeper",), abandon_group=True)
    assert plistlib.loads(render_plist(s))["AbandonProcessGroup"] is True
    assert "KillMode=process\n" in render_unit(s)


def test_by_default_neither_file_says_how_to_kill():
    s = JobSpec(label="dev.sessionkit.x", argv=("/bin/x",))
    assert "AbandonProcessGroup" not in plistlib.loads(render_plist(s))
    assert "KillMode" not in render_unit(s)


@pytest.mark.parametrize(
    "argv0",
    ["C:\\Program Files\\Python\\python.exe", "c:/py/python.exe", "\\\\server\\share\\x.exe"],
)
def test_a_windows_absolute_argv0_is_accepted(argv0):
    spec = JobSpec(label=f"{L}x.t", argv=(argv0, "-m", "x"))
    assert render_unit(spec).count("ExecStart=") == 1
    assert plistlib.loads(render_plist(spec))["ProgramArguments"][0] == argv0


@pytest.mark.parametrize("argv0", ["C:python.exe", "python.exe", "bin\\python.exe", "\\python.exe"])
def test_a_relative_or_drive_relative_windows_argv0_is_refused(argv0):
    with pytest.raises(ValueError, match="absolute"):
        render_unit(JobSpec(label=f"{L}x.t", argv=(argv0,)))
