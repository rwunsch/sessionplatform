"""`sessionplatform.maildir`: the info part of a Maildir name on every OS.

A Maildir name is `<unique>:2,<flags>`. NTFS forbids ':' in a file name, so on
Windows the separator is '!' (spike S2 measured it works there). Readers accept
both on every OS, so a mailbox copied between machines still reads; writers use
this OS's own.
"""

from __future__ import annotations

import os

import pytest
from sessionplatform.maildir import INFO_SEP, flags, split_info, with_info

from sessionplatform import maildir


def test_the_separator_is_this_oss_own():
    assert INFO_SEP == ("!" if os.name == "nt" else ":")


@pytest.mark.parametrize("sep", [":", "!"])
def test_either_separator_splits(sep):
    assert split_info(f"1.M1P2Q0.h{sep}2,S") == ("1.M1P2Q0.h", "2,S")


def test_a_name_without_info_has_none():
    assert split_info("1.M1P2Q0.h") == ("1.M1P2Q0.h", None)


def test_empty_flags_are_info_too():
    assert split_info("1.M1P2Q0.h:2,") == ("1.M1P2Q0.h", "2,")


def test_only_the_trailing_info_counts():
    assert split_info("a:2,b.host:2,RS") == ("a:2,b.host", "2,RS")
    assert split_info("a:2,b.host") == ("a:2,b.host", None)


def test_with_info_sorts_the_flags_and_uses_this_oss_separator():
    assert with_info("b", "SF") == "b" + INFO_SEP + "2,FS"
    assert with_info("b", "") == "b" + INFO_SEP + "2,"


@pytest.mark.parametrize("name, want", [("x:2,DS", "DS"), ("x!2,T", "T"), ("x:2,", ""), ("x", "")])
def test_flags_reads_either_separator(name, want):
    assert flags(name) == want


def test_a_name_with_info_written_here_is_a_legal_file_name(tmp_path):
    p = tmp_path / with_info("1.M1P2Q0.host", "RS")
    p.write_text("x", encoding="utf-8")
    assert [q.name for q in tmp_path.iterdir()] == [p.name]
    assert maildir.split_info(p.name) == ("1.M1P2Q0.host", "2,RS")
