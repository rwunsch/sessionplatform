"""Windows Task Scheduler (`schtasks`), the Windows backend.

Task Scheduler does not restart a task that exits, has no stdout/stderr
redirection and no per-task environment. So each job's task starts a
supervisor, `python -m sessionplatform.services.supervise <job file>`, and
the supervisor is the KeepAlive: it starts the job's argv with its env, cwd
and output files, and restarts it as the spec says. The task only starts the
supervisor at logon, hidden, and restarts the supervisor itself should it
crash.

- `render_task_xml(spec, python, job_file)` gives the task (bytes, UTF-16,
  as `schtasks /Create /XML` reads it). Pure: it writes and starts nothing.
"""

from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET

from sessionplatform.services.spec import JobSpec, _check, is_absolute

#: The Task Scheduler folder every kit task lives in: \sessionkit\<label>.
FOLDER = "\\sessionkit\\"
SUPERVISOR = "sessionplatform.services.supervise"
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
    instance (IgnoreNew); no battery or time limit; hidden; and on a failure
    of the supervisor itself, a restart every minute, 999 times. The job's
    own restarts are the supervisor's, not the task's."""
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
        ("Priority", "7"),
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
