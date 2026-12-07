"""What every backend shares: the errors, the result shapes, the label prefix.

Both backends answer in launchd's shapes, so a caller reads one form:
`Listed` is a `launchctl list` row, `Printed` the fields of `launchctl print`
the kit reads, `Ran` a finished manager call.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass

#: Every Session Kit job's label starts with this: dev.sessionkit.<package>.<name>.
PREFIX = "dev.sessionkit."


class Unreachable(Exception):
    """The service manager cannot be reached from this shell."""


class Failed(Exception):
    """A manager call failed for another reason; its words are the message."""


class NoManager(Unreachable):
    """This system has no service manager the kit can use."""


@dataclass(frozen=True)
class Listed:
    """One job as `launchctl list` shows it: the pid (None when not running)
    and the last Status (None when unknown). A negative Status is a signal."""

    pid: int | None
    status: int | None


@dataclass(frozen=True)
class Printed:
    """The fields of a job's long form. Each is None when the manager did not
    say it."""

    pid: int | None = None
    state: str | None = None
    runs: int | None = None
    exit_code: int | None = None
    never_exited: bool = False
    signal: int | None = None
    signal_name: str | None = None


@dataclass(frozen=True)
class Ran:
    """A finished manager call: its exit code and its stdout and stderr together."""

    rc: int
    out: str
    tool: str = "launchctl"

    @property
    def words(self) -> str:
        return self.out.strip() or f"{self.tool} exited {self.rc}"


def first_set(names: Iterable[str], default: str) -> str:
    """The value of the first environment variable in NAMES that is set and
    not empty, else DEFAULT. This is how each manager program is swapped for a
    fake in tests."""
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return default
