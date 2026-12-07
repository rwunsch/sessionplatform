"""`sessionplatform.paths.native`: a path the OS accepts however long it is.

On Windows a path of 260 characters or more fails unless the machine has
LongPathsEnabled (it is off on the test VM: V97). The `\\\\?\\` prefix lifts
the limit, but it also switches off Windows' own normalising ('/' and '..'
stop working), so `native()` normalises first and prefixes only long paths.
"""

from __future__ import annotations

import os
import tempfile

import pytest
from sessionplatform.paths import windows_extended

from sessionplatform import paths

LONG = "C:\\" + "\\".join(f"seg_{i:02d}_abcdefghij" for i in range(16)) + "\\msg.eml"


def test_a_short_windows_path_is_left_alone():
    assert windows_extended("C:\\Users\\me\\mail\\new\\1") == "C:\\Users\\me\\mail\\new\\1"


def test_a_long_windows_path_gets_the_prefix():
    assert len(LONG) > 260
    assert windows_extended(LONG) == "\\\\?\\" + LONG


def test_forward_slashes_and_dots_are_normalised_before_prefixing():
    messy = LONG.replace("\\", "/").replace("/seg_03", "/x/../seg_03")
    assert windows_extended(messy) == "\\\\?\\" + LONG


def test_an_already_prefixed_path_is_unchanged():
    assert windows_extended("\\\\?\\" + LONG) == "\\\\?\\" + LONG


def test_a_long_unc_path_gets_the_unc_form():
    unc = "\\\\server\\share\\" + "\\".join(f"seg_{i:02d}_abcdefghij" for i in range(16))
    assert windows_extended(unc) == "\\\\?\\UNC\\server\\share\\" + unc[len("\\\\server\\share\\"):]


def test_a_relative_path_is_refused():
    with pytest.raises(ValueError):
        windows_extended("relative\\" + "x" * 300)


@pytest.mark.skipif(os.name == "nt", reason="POSIX only")
def test_posix_paths_pass_through_unchanged(tmp_path):
    p = tmp_path / "a" / "b"
    assert paths.native(p) == str(p)
    assert paths.native("relative/x") == "relative/x"


@pytest.mark.skipif(os.name != "nt", reason="Windows only: the real 260-character limit")
def test_a_file_deeper_than_260_characters_can_be_made_read_and_listed():
    root = tempfile.mkdtemp()
    deep = os.path.join(root, *[f"seg_{i:02d}_abcdefghij" for i in range(16)])
    target = os.path.join(deep, "msg.eml")
    assert len(target) > 260
    os.makedirs(paths.native(deep))
    with open(paths.native(target), "w", encoding="utf-8") as f:
        f.write("x")
    with open(paths.native(target), encoding="utf-8") as f:
        assert f.read() == "x"
    assert os.listdir(paths.native(deep)) == ["msg.eml"]
