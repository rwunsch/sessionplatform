"""The job file: a JobSpec as JSON, and the files that sit beside it.

The Windows backend writes `<label>.json` for each job; the supervisor reads
it. Beside it the supervisor keeps `<label>.pid` and `<label>.state`, and
`unload` writes `<label>.stop`. This module only reads and writes them; it
starts nothing. It is apart from `supervise` so that importing the backend
never imports the module `python -m` runs.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path

from sessionplatform import paths
from sessionplatform.services.spec import JobSpec, _check

__all__ = ["read_job", "side_file", "write_atomic", "write_job"]

_FIELDS = (
    "label", "argv", "env", "workdir", "keepalive", "throttle", "stdout",
    "stderr", "description", "run_at_load", "abandon_group",
)


def side_file(job_file: Path, kind: str) -> Path:
    """The file of KIND (pid, state, stop) that sits beside JOB_FILE:
    <label>.json -> <label>.<kind>."""
    stem = job_file.name.removesuffix(".json")
    return job_file.with_name(f"{stem}.{kind}")


def write_atomic(path: Path, data: bytes, mode: int | None = None) -> None:
    """Write DATA to PATH through a temporary file and a rename, so a reader
    sees the old file or the new one. MODE is set before the file appears
    (POSIX; on Windows a mode means only read-only, so it is not applied)."""
    os.makedirs(paths.native(path.parent), exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(paths.native(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0),
                 0o600 if mode is None else mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    if os.name != "nt":
        if mode is not None:
            os.chmod(tmp, mode)
        else:
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(tmp, 0o666 & ~umask)
    # On Windows a rename onto a file another process has open fails with a
    # sharing violation for a moment; a reader of the state file holds it
    # only briefly, so try again a few times.
    for attempt in range(20):
        try:
            os.replace(paths.native(tmp), paths.native(path))
            return
        except PermissionError:
            if os.name != "nt" or attempt == 19:
                with contextlib.suppress(OSError):
                    os.unlink(paths.native(tmp))
                raise
            time.sleep(0.05)


def write_job(spec: JobSpec, path: Path, mode: int | None = None) -> None:
    """Write SPEC to the job file PATH as JSON (UTF-8), atomically. MODE as
    for a unit file: 0o600 for a job whose env names a key."""
    _check(spec)
    data = {name: getattr(spec, name) for name in _FIELDS}
    data["argv"] = list(spec.argv)
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    write_atomic(path, text.encode("utf-8"), mode)


def read_job(path: Path) -> JobSpec:
    """The JobSpec in the job file PATH. Raises OSError when it cannot be
    read and ValueError when it is not a job (checked as the renderers check)."""
    with open(paths.native(path), encoding="utf-8") as f:
        data = json.load(f)
    known = {k: v for k, v in data.items() if k in _FIELDS} if isinstance(data, dict) else {}
    known["argv"] = tuple(known.get("argv") or ())
    try:
        spec = JobSpec(**known)
    except TypeError as e:
        raise ValueError(f"{path}: not a job file: {e}") from None
    _check(spec)
    return spec
