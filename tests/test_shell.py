"""sessionplatform.shell: which bash runs a generated script, and handing over to a program."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from sessionplatform import shell


def test_posix_bash_is_bash_on_path(monkeypatch):
    monkeypatch.setattr(shell, "WINDOWS", False)
    assert shell.bash({"PATH": ""}) == "bash"


def _make(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    return str(path)


def test_windows_prefers_claude_codes_own_setting(monkeypatch, tmp_path):
    monkeypatch.setattr(shell, "WINDOWS", True)
    mine = _make(tmp_path / "MyGit" / "bin" / "bash.exe")
    assert shell.bash({GIT: mine, "PATH": ""}) == mine


GIT = shell.GIT_BASH_ENV


def test_windows_finds_the_bash_of_the_git_on_path(monkeypatch, tmp_path):
    monkeypatch.setattr(shell, "WINDOWS", True)
    git = _make(tmp_path / "Git" / "cmd" / "git.exe")
    want = _make(tmp_path / "Git" / "bin" / "bash.exe")
    monkeypatch.setattr(shell.shutil, "which", lambda name, path=None: git if name == "git" else None)
    assert os.path.normcase(shell.bash({"PATH": "x"})) == os.path.normcase(want)


def test_windows_never_picks_wsls_bash_even_when_named(monkeypatch, tmp_path):
    monkeypatch.setattr(shell, "WINDOWS", True)
    wsl = _make(tmp_path / "Windows" / "System32" / "bash.exe")
    monkeypatch.setattr(shell.shutil, "which", lambda name, path=None: None)
    with pytest.raises(shell.NoBash) as err:
        shell.bash({GIT: wsl, "PATH": ""})
    assert GIT in str(err.value)


def test_windows_falls_back_to_program_files(monkeypatch, tmp_path):
    monkeypatch.setattr(shell, "WINDOWS", True)
    monkeypatch.setattr(shell.shutil, "which", lambda name, path=None: None)
    want = _make(tmp_path / "PF" / "Git" / "bin" / "bash.exe")
    assert os.path.normcase(shell.bash({"ProgramFiles": str(tmp_path / "PF"), "PATH": ""})) == os.path.normcase(want)


def test_windows_replace_process_runs_the_child_and_exits_with_its_code(monkeypatch):
    monkeypatch.setattr(shell, "WINDOWS", True)
    calls = []
    monkeypatch.setattr(shell.subprocess, "call", lambda argv, env=None: calls.append((argv, env)) or 7)
    with pytest.raises(SystemExit) as done:
        shell.replace_process(["prog", "-c", "line one\nline two"], {"A": "1"})
    assert done.value.code == 7
    assert calls == [(["prog", "-c", "line one\nline two"], {"A": "1"})]


def test_replace_process_hands_a_multiline_argument_over_whole():
    # A real child: the script argument must arrive in one piece (it did not with os.execv on Windows).
    code = ("import sys, subprocess\nfrom sessionplatform import shell\nshell.WINDOWS = True\n"
            "shell.replace_process([sys.executable, '-c', 'import sys; print(repr(sys.argv[1]))', 'a b\\nc'])\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == repr("a b\nc")


def test_posix_an_exec_stand_in_that_returns_runs_nothing_else(monkeypatch):
    monkeypatch.setattr(shell, "WINDOWS", False)
    monkeypatch.setattr(shell.os, "execvpe", lambda *a: None)
    monkeypatch.setattr(shell.subprocess, "call", lambda *a, **k: pytest.fail("ran the Windows way on POSIX"))
    assert shell.replace_process(["bash", "-c", "true"], {"A": "1"}) is None


def test_windows_finds_git_bash_from_a_mingw64_git_on_path(monkeypatch, tmp_path):
    monkeypatch.setattr(shell, "WINDOWS", True)
    git = _make(tmp_path / "Git" / "mingw64" / "bin" / "git.exe")
    want = _make(tmp_path / "Git" / "bin" / "bash.exe")
    monkeypatch.setattr(shell.shutil, "which", lambda name, path=None: git if name == "git" else None)
    assert os.path.normcase(shell.bash({"PATH": "x"})) == os.path.normcase(want)
