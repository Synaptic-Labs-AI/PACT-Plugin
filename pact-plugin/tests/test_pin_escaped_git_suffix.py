"""
Location: pact-plugin/tests/test_pin_escaped_git_suffix.py
Summary: A github.com pin whose `.git` suffix is written with an escape
(`r%2Egit`) names no repository, as its https and scp remotes do (GitHub
drops only a literal `.git`), so the pin and the remote agree, in every
spelling the host fold makes github.com; a literal `.git` is still dropped,
and another host keeps its decoded `.git`. An ssh url is the one remote
that differs: git decodes its path before sending it. A pin on any other
host is kept as written.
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


@pytest.mark.parametrize("remote", [
    "https://github.com/o/r%2Egit", "https://github.com/o/r%2egit", "https://github.com/o/r.gi%74",
    "https://www.github.com/o/r%2Egit", "https://github.com:443/o/r%2Egit", "https://GitHub.com/o/r%2Egit",
    "git@github.com:o/r%2Egit",
])
def test_the_https_and_scp_remotes_of_an_escaped_suffix_decline(remote):
    """git sends an https or scp path as written, so GitHub is asked for a
    repository it does not serve. RED WHEN the remote takes github.com/o/r."""
    assert project_identity.classify_remote_origin(remote) == (project_identity.OUTCOME_DECLINE, None)


@pytest.mark.parametrize("remote", [
    "ssh://git@github.com/o/r%2Egit", "ssh://git@github.com:22/o/r%2Egit",
    "ssh://git@ssh.github.com:443/o/r%2Egit",
])
def test_an_ssh_url_remote_of_an_escaped_suffix_is_the_repository(remote):
    """git decodes an ssh url's path before it sends it, so GitHub is sent a
    literal suffix and drops it: the remote is github.com/o/r, while a pin of
    the same text, which nothing decodes, is refused (the pin arm above
    holds ssh.github.com:443/o/r%2Egit)."""
    assert project_identity.normalize_remote_url(remote) == "github.com/o/r"


@pytest.mark.parametrize("pin, remote, remote_id", [
    ("gitlab.com/o/r.git", "https://gitlab.com/o/r.git", "gitlab.com/o/r"),
    ("0xc0.0xa8.1.1/o/r", "https://0xc0.0xa8.1.1/o/r", "192.168.1.1/o/r"),
])
def test_a_pin_on_another_host_is_kept_as_written(pin, remote, remote_id):
    """Only a GitHub pin is folded. On any other host a pin is the id as
    written: a literal suffix or a numeric host spelling stays, so it is a
    different id from the one the remote gives, and a pin meant to match the
    remote is written as the id project-id show reports. RED WHEN a pin on
    another host is rewritten, or the remote stops folding."""
    assert pin_file_value(pin.encode()) == (pin, None)
    assert project_identity.normalize_remote_url(remote) == remote_id != pin


@pytest.mark.parametrize("value, expected", [
    ("github.com/o/r.git", "github.com/o/r"),
    ("gitlab.com/o/r%2Egit", "gitlab.com/o/r.git"),
    ("www.github.com/o/r.git", "github.com/o/r"),
])
def test_control_a_literal_suffix_and_another_host(value, expected):
    assert pin_file_value(value.encode()) == (expected, None)
