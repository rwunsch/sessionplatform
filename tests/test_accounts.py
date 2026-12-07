"""`sessionplatform.accounts`: who this process runs as, never from the environment.

Callers use these where an agent could otherwise move the answer by setting
an environment variable ($HOME, $USER, %USERPROFILE%, %USERNAME%).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from sessionplatform import accounts


def test_login_name_is_a_nonempty_string():
    name = accounts.login_name()
    assert isinstance(name, str) and name


def test_home_dir_is_an_existing_absolute_directory():
    home = accounts.home_dir()
    assert isinstance(home, Path) and home.is_absolute() and home.is_dir()


def test_the_environment_cannot_move_the_answers(monkeypatch, tmp_path):
    name, home = accounts.login_name(), accounts.home_dir()
    for var in ("HOME", "USER", "LOGNAME", "USERNAME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH"):
        monkeypatch.setenv(var, str(tmp_path / "elsewhere"))
    assert accounts.login_name() == name
    assert accounts.home_dir() == home


@pytest.mark.skipif(os.name == "nt", reason="pwd exists only on POSIX")
def test_posix_answers_are_the_password_databases():
    import pwd

    entry = pwd.getpwuid(os.getuid())
    assert accounts.login_name() == entry.pw_name
    assert accounts.home_dir() == Path(entry.pw_dir)
    assert accounts.is_superuser() == (os.getuid() == 0)


@pytest.mark.skipif(os.name == "nt", reason="pwd exists only on POSIX")
def test_posix_login_name_is_none_without_a_password_entry(monkeypatch):
    import pwd

    def missing(uid):
        raise KeyError(uid)

    monkeypatch.setattr(pwd, "getpwuid", missing)
    assert accounts.login_name() is None


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_windows_has_no_superuser():
    assert accounts.is_superuser() is False
