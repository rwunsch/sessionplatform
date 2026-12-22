"""private.mkdir: a folder that is its owner's alone, and stays open to that person."""
import os
import stat
import subprocess

import pytest

from sessionplatform import accounts, private

windows = pytest.mark.skipif(os.name != "nt", reason="Windows access lists")


def test_it_makes_one_level_as_os_mkdir_does(tmp_path):
    private.mkdir(tmp_path / "a")
    (tmp_path / "a" / "f").write_text("x")
    assert (tmp_path / "a" / "f").read_text() == "x"
    with pytest.raises(FileExistsError):
        private.mkdir(tmp_path / "a")
    with pytest.raises(FileNotFoundError):
        private.mkdir(tmp_path / "no" / "b")


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
@pytest.mark.parametrize("umask", [0o022, 0o277])
def test_it_is_0700_under_any_umask(tmp_path, umask):
    old = os.umask(umask)
    try:
        private.mkdir(tmp_path / "a")
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / "a").stat().st_mode) == 0o700


def test_make_is_path_mkdir_with_its_parents_and_exist_ok(tmp_path):
    with pytest.raises(FileNotFoundError):
        private.make(tmp_path / "x" / "y")
    private.make(tmp_path / "x" / "y" / "z", parents=True)
    assert (tmp_path / "x" / "y" / "z").is_dir()
    with pytest.raises(FileExistsError):
        private.make(tmp_path / "x" / "y" / "z", parents=True)
    private.make(tmp_path / "x" / "y" / "z", exist_ok=True)
    (tmp_path / "f").write_text("")
    with pytest.raises(FileExistsError):
        private.make(tmp_path / "f", exist_ok=True)


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_make_leaves_the_parents_and_what_is_there_alone(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    private.make(tmp_path / "p" / "q", parents=True)
    os.chmod(plain, 0o755)
    private.make(plain, exist_ok=True)
    mode = [stat.S_IMODE(d.stat().st_mode) for d in (tmp_path / "p" / "q", plain)]
    assert mode == [0o700, 0o755]
    (tmp_path / "ref" / "r").mkdir(parents=True)
    assert (tmp_path / "p").stat().st_mode == (tmp_path / "ref").stat().st_mode


@windows
def test_make_names_the_account_too(tmp_path):
    private.make(tmp_path / "p" / "q", parents=True)
    assert "\\" + accounts.login_name().lower() + ":" in _acl(tmp_path / "p" / "q").lower()


def _acl(path) -> str:
    return subprocess.run(["icacls", str(path)], capture_output=True, text=True, errors="replace", check=True).stdout


@windows
def test_the_account_itself_is_named_not_only_the_owner(tmp_path):
    """An elevated process's folder is owned by the Administrators: "the owner" shut the
    person's own ordinary processes out (seen on Windows 11, 2026-12-22)."""
    private.mkdir(tmp_path / "a")
    os.mkdir(tmp_path / "a" / "inside")
    me = "\\" + accounts.login_name().lower() + ":"
    for d in (tmp_path / "a", tmp_path / "a" / "inside"):
        assert me in _acl(d).lower(), _acl(d)
    assert "(I)" not in _acl(tmp_path / "a")          # nothing comes from the parent
    assert len([ln for ln in _acl(tmp_path / "a").splitlines() if ":(" in ln]) == 3


@windows
def test_a_path_past_260_characters(tmp_path):
    from sessionplatform import paths
    d = tmp_path
    while len(str(d)) < 280:
        d = d / ("x" * 40)
        private.mkdir(d)
    assert os.path.isdir(paths.native(d))
