"""
Location: pact-plugin/tests/test_pin_escaped_git_suffix.py
Summary: A github.com pin whose `.git` suffix is written with an escape
(`r%2Egit`) names no repository, as its https and scp remotes do (GitHub
drops only a literal `.git`), so the pin and the remote agree, in every
spelling the host fold makes github.com; a literal `.git` is still dropped,
and another host keeps its decoded `.git`.
Used by: the test suite; no production code imports it.
"""

import pytest

from scripts import project_identity
from scripts.database import pin_file_value


@pytest.mark.parametrize("value", [
    "github.com/o/r%2Egit", "github.com/o/r%2egit", "github.com/o/r.gi%74",
    # Every spelling the host fold makes github.com: judged after the fold.
    "www.github.com/o/r%2Egit", "github.com:443/o/r%2Egit", "github.com:22/o/r%2Egit",
    "GitHub.com/o/r%2Egit", "ssh.github.com:443/o/r%2Egit",
])
def test_an_escaped_git_suffix_names_no_repository(value):
    """RED WHEN the pin decodes the escape and drops the suffix."""
    assert pin_file_value(value.encode()) == (None, "not_canonical")
    assert project_identity.normalize_remote_url("https://github.com/o/r%2Egit") is None


@pytest.mark.parametrize("value, expected", [
    ("github.com/o/r.git", "github.com/o/r"),
    ("gitlab.com/o/r%2Egit", "gitlab.com/o/r.git"),
    ("www.github.com/o/r.git", "github.com/o/r"),
])
def test_control_a_literal_suffix_and_another_host(value, expected):
    assert pin_file_value(value.encode()) == (expected, None)
