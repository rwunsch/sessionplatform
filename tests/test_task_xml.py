"""The Task Scheduler task a job installs, read back with ElementTree.

render_task_xml is pure: these tests only parse what it returns. Whether a
real `schtasks /Create /XML` takes it is for the Windows VM to say.
"""

from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET

import pytest

from sessionplatform.services import JobSpec, render_task_xml

L = "dev.sessionkit."
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
PYW = "C:\\Program Files\\Python314\\pythonw.exe"
JOB = "C:\\Users\\u\\AppData\\Local\\sessionkit\\services\\dev.sessionkit.voice.talk.json"
USER = "AI-PILOT\\u"


def _spec(**kw) -> JobSpec:
    return JobSpec(label=f"{L}voice.talk", argv=("C:\\sk\\talk.exe", "--serve"), keepalive=True, **kw)


def _root(spec: JobSpec | None = None, user: str | None = USER) -> ET.Element:
    data = render_task_xml(spec or _spec(), PYW, JOB, user=user)
    assert isinstance(data, bytes)
    return ET.fromstring(data)


def _text(root: ET.Element, path: str) -> str | None:
    node = root.find(path, NS)
    return None if node is None else node.text


def test_it_is_utf16_with_a_bom_and_says_so():
    data = render_task_xml(_spec(), PYW, JOB, user=USER)
    assert data[:2] == b"\xff\xfe"
    head = data.decode("utf-16")
    assert head.startswith('<?xml version="1.0" encoding="UTF-16"?>')


def test_the_task_is_version_1_2_in_task_schedulers_namespace():
    root = _root()
    assert root.tag == f"{{{NS['t']}}}Task"
    assert root.get("version") == "1.2"
    assert _text(root, "t:RegistrationInfo/t:URI") == f"\\sessionkit\\{L}voice.talk"


def test_the_description_is_the_specs_or_the_label():
    assert _text(_root(), "t:RegistrationInfo/t:Description") == f"{L}voice.talk"
    root = _root(_spec(description="Session Kit talk & more"))
    assert _text(root, "t:RegistrationInfo/t:Description") == "Session Kit talk & more"


def test_it_starts_at_logon_of_this_user():
    root = _root()
    triggers = root.findall("t:Triggers/*", NS)
    assert [t.tag for t in triggers] == [f"{{{NS['t']}}}LogonTrigger"]
    assert _text(root, "t:Triggers/t:LogonTrigger/t:UserId") == USER
    assert _text(root, "t:Triggers/t:LogonTrigger/t:Enabled") == "true"


def test_a_job_not_run_at_load_has_no_trigger():
    assert _root(_spec(run_at_load=False)).find("t:Triggers", NS) is None


def test_it_runs_as_the_logged_on_user_without_elevation():
    root = _root()
    p = "t:Principals/t:Principal"
    assert _text(root, f"{p}/t:LogonType") == "InteractiveToken"
    assert _text(root, f"{p}/t:RunLevel") == "LeastPrivilege"
    assert _text(root, f"{p}/t:UserId") == USER
    assert root.find(p, NS).get("id") == root.find("t:Actions", NS).get("Context")


def test_with_no_user_neither_trigger_nor_principal_names_one():
    root = _root(user=None)
    assert root.find("t:Triggers/t:LogonTrigger/t:UserId", NS) is None
    assert root.find("t:Principals/t:Principal/t:UserId", NS) is None


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("MultipleInstancesPolicy", "IgnoreNew"),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("ExecutionTimeLimit", "PT0S"),
        ("Priority", "5"),  # normal: the default, 7, starves a voice capture on a busy machine
        ("Hidden", "true"),
        ("AllowStartOnDemand", "true"),
        ("Enabled", "true"),
        ("RestartOnFailure/t:Interval", "PT1M"),
        ("RestartOnFailure/t:Count", "999"),
    ],
)
def test_settings(setting, value):
    assert _text(_root(), f"t:Settings/t:{setting}") == value


def test_the_action_runs_the_supervisor_on_the_job_file():
    root = _root()
    execs = root.findall("t:Actions/t:Exec", NS)
    assert len(execs) == 1
    assert _text(root, "t:Actions/t:Exec/t:Command") == PYW
    args = _text(root, "t:Actions/t:Exec/t:Arguments")
    assert args == subprocess.list2cmdline(["-m", "sessionplatform.services.supervise", JOB])


def test_a_job_file_with_spaces_and_quotes_is_quoted_for_windows():
    job = 'C:\\Users\\A B\\x"y\\j.json'
    root = ET.fromstring(render_task_xml(_spec(), PYW, job, user=USER))
    args = _text(root, "t:Actions/t:Exec/t:Arguments")
    assert args == '-m sessionplatform.services.supervise "C:\\Users\\A B\\x\\"y\\j.json"'


def test_it_refuses_what_a_manager_would_misread():
    with pytest.raises(ValueError):
        render_task_xml(JobSpec(label="has space", argv=("C:\\x.exe",)), PYW, JOB)
    with pytest.raises(ValueError, match="absolute"):
        render_task_xml(_spec(), "pythonw.exe", JOB)
    with pytest.raises(ValueError, match="absolute"):
        render_task_xml(_spec(), PYW, "jobs\\x.json")


def test_the_same_spec_gives_the_same_bytes():
    assert render_task_xml(_spec(), PYW, JOB, user=USER) == render_task_xml(_spec(), PYW, JOB, user=USER)
