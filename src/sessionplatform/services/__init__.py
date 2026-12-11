"""The family's background jobs, on either service manager.

`current()` picks the backend, in this order: SESSIONPLATFORM_SERVICE_MANAGER
or SESSIONKIT_SERVICE_MANAGER (`launchd`, `systemd` or `schtasks`), then the
platform: darwin is launchd, linux with systemd running (/run/systemd/system)
is systemd --user, win32 is Task Scheduler. Anything else raises NoManager.

A backend (launchd.Launchd, systemd.SystemdUser, schtasks.TaskScheduler)
answers, in launchd's shapes:

- `listed(home)` -> {label: Listed}: the jobs the manager has loaded.
- `printed(label)` -> Printed | None: the long form's fields.
- `job(label, home)` -> a plist-shaped dict | None: the job's file on disk.
- `job_path`, `job_labels`, `restart(label)` -> Ran.
- words for a CLI: `unreachable_words`, `list_failed_words`,
  `status_unreachable_words`, `load_hint`, `restart_fallback`, `log_hint`,
  `file_word`.

SystemdUser and TaskScheduler also install, load, unload, remove and give a
job's pid. All raise Unreachable and Failed. `spec` renders a JobSpec to a
plist or a unit; `render_task_xml` to the Windows task that starts its
supervisor (`supervise`, which nothing here imports: `python -m` runs it).
"""

from __future__ import annotations

import sys
from pathlib import Path

from sessionplatform.services.base import (
    PREFIX,
    Failed,
    Listed,
    NoManager,
    Printed,
    Ran,
    Unreachable,
    first_set,
)
from sessionplatform.services.launchd import Launchd
from sessionplatform.services.schtasks import TaskScheduler, render_task_xml
from sessionplatform.services.spec import JobSpec, render_plist, render_unit
from sessionplatform.services.systemd import SystemdUser

__all__ = [
    "MANAGER_VARS",
    "PREFIX",
    "SYSTEMD_RUNNING",
    "Backend",
    "Failed",
    "JobSpec",
    "Launchd",
    "Listed",
    "NoManager",
    "Printed",
    "Ran",
    "SystemdUser",
    "TaskScheduler",
    "Unreachable",
    "current",
    "render_plist",
    "render_task_xml",
    "render_unit",
]

MANAGER_VARS = ("SESSIONPLATFORM_SERVICE_MANAGER", "SESSIONKIT_SERVICE_MANAGER")
SYSTEMD_RUNNING = Path("/run/systemd/system")

Backend = Launchd | SystemdUser | TaskScheduler


def current() -> Backend:
    """The backend for this system. Raises NoManager when there is none."""
    chosen = first_set(MANAGER_VARS, "").strip().lower()
    if chosen == "launchd":
        return Launchd()
    if chosen == "systemd":
        return SystemdUser()
    if chosen == "schtasks":
        return TaskScheduler()
    if chosen:
        # "give launchd or systemd" is read by sessionkit's tests: keep it.
        raise NoManager(f"service manager {chosen!r}: give launchd or systemd (or schtasks on Windows)")
    if sys.platform == "darwin":
        return Launchd()
    if sys.platform.startswith("linux") and SYSTEMD_RUNNING.is_dir():
        return SystemdUser()
    if sys.platform == "win32":
        return TaskScheduler()
    raise NoManager(
        "no service manager: this needs launchd (macOS), systemd --user "
        f"(Linux with systemd running) or Task Scheduler (Windows); this is {sys.platform}"
    )
