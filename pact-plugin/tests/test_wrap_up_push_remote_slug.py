"""
Location: pact-plugin/tests/test_wrap_up_push_remote_slug.py
Summary: The wrap-up PR lookup reads a push remote's github.com repository
through the backlog's remote parser, so it shares that parser's refusals: a
git:// remote names no repository (GitHub serves nothing on that transport),
and the lookup declines. The parser refuses a value with surrounding
whitespace; wrap-up trims git's output before parsing, so a remote git prints
with its line ending still resolves. Runs against a real git repository whose
remotes are config only; nothing is fetched or pushed.
Used by: the test suite; no production code imports it.
"""

from __future__ import annotations

import subprocess

import pytest
from shared import backlog, wrap_up_record

SLUG = ("acme", "widget")


@pytest.fixture
def repo(tmp_path):
    """A fresh repository with one served and one git:// github.com remote."""
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("remote", "add", "served", "https://github.com/Acme/Widget.git")
    git("remote", "add", "unserved", "git://github.com/Acme/Widget.git")
    return str(tmp_path)


def test_a_git_protocol_push_remote_declines(repo):
    """RED WHEN the wrap-up lookup names a repository for a remote on a
    transport GitHub does not serve, apart from the parser's own rule."""
    assert backlog._slug_from_remote_url("git://github.com/Acme/Widget.git") is None
    assert wrap_up_record._remote_value(repo, "unserved", name_only=True) is None
    assert wrap_up_record._remote_value(repo, "git://github.com/Acme/Widget.git") is None


def test_control_a_served_push_remote_resolves(repo):
    assert wrap_up_record._remote_value(repo, "served", name_only=True) == SLUG
    assert wrap_up_record._remote_value(repo, "https://github.com/Acme/Widget.git") == SLUG


def test_git_output_is_trimmed_before_the_parser_sees_it(repo):
    """git prints a remote's url with a line ending, which the parser refuses
    as part of the value. RED WHEN wrap-up hands the parser that raw output."""
    raw = subprocess.run(
        ["git", "remote", "get-url", "served"], cwd=repo, check=True, capture_output=True, text=True,
    ).stdout
    assert raw.endswith("\n") and backlog._slug_from_remote_url(raw) is None
    assert wrap_up_record._git(repo, "remote", "get-url", "served") == raw.strip()
    assert wrap_up_record._remote_value(repo, "served", name_only=True) == SLUG


@pytest.mark.parametrize("value", [
    " https://github.com/Acme/Widget.git\n",
    "\thttps://github.com/Acme/Widget.git",
    "https://github.com/Acme/Widget.git ",
])
def test_the_parser_refuses_a_value_with_surrounding_whitespace(value):
    """The stored value is read as git reads it: the whitespace is part of it,
    and git reaches no repository with it. RED WHEN the parser repairs it."""
    assert backlog._slug_from_remote_url(value) is None
    assert backlog._slug_from_remote_url(value.strip()) == SLUG
