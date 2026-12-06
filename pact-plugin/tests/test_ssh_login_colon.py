"""
Location: pact-plugin/tests/test_ssh_login_colon.py
Summary: git hands an ssh url's whole `user:pass@host[:port]` to ssh as its
destination, with no `-p` (measured with a recording GIT_SSH_COMMAND, git
2.56.1). So the login is `user:pass` (a `~` path names its home, which no
id may hold), and with a port ssh looks up `host:port`, which reaches
nothing: no portable origin.
Used by: the test suite; no production code imports it.
"""

import pytest

from scripts import project_identity as pi


@pytest.mark.parametrize(
    "url, outcome, identifier",
    [
        ("ssh://alice:pw@host.example/~/r", "decline", None),
        ("ssh://u:@host.example/~/r", "decline", None),
        ("ssh://u:p@host.example:2222/o/r", "no_portable_origin", None),
        ("ssh://u:p@host.example/o/r", "canonical", "host.example/o/r"),
        # controls: a login with no ':' and an https login keep their ids
        ("ssh://alice@host.example/~/r", "canonical", "host.example/~alice/r"),
        ("ssh://u@host.example:2222/o/r", "canonical", "host.example:2222/o/r"),
        ("https://u:p@host.example/o/r", "canonical", "host.example/o/r"),
    ],
)
def test_an_ssh_login_with_a_colon_is_read_as_git_sends_it(url, outcome, identifier):
    """RED WHEN the login is cut at its first ':' (the home of `alice`) or a
    port after such a login is read as git's port."""
    assert pi.classify_remote_origin(url) == (outcome, identifier)


def test_the_decline_names_the_unholdable_home_login():
    detail = pi.unrepresentable_detail("ssh://alice:pw@host.example/~/r")
    assert detail == "its path is the login's home (~), and the login cannot be held in an id", detail
