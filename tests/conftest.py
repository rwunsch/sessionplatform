"""Suite-wide hooks: no test sees the caller's backend choice or real manager."""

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
)


@pytest.fixture(autouse=True)
def _clean_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _OVERRIDES:
        monkeypatch.delenv(name, raising=False)
