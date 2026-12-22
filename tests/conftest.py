"""Suite-wide hooks: no test sees the caller's backend choice, real manager or watch kind."""

from __future__ import annotations

import pytest

_OVERRIDES = (
    "SESSIONPLATFORM_SERVICE_MANAGER",
    "SESSIONKIT_SERVICE_MANAGER",
    "SESSIONPLATFORM_LAUNCHCTL",
    "SESSIONKIT_LAUNCHCTL",
    "SESSIONPLATFORM_SYSTEMCTL",
    "SESSIONKIT_SYSTEMCTL",
    "SESSIONPLATFORM_SCHTASKS",
    "SESSIONKIT_SCHTASKS",
    "SESSIONPLATFORM_WATCH",
    "SESSIONPLATFORM_LOCALSOCK",
)


@pytest.fixture(autouse=True)
def _clean_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _OVERRIDES:
        monkeypatch.delenv(name, raising=False)
