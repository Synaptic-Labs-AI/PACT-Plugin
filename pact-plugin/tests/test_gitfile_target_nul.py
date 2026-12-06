"""
Location: pact-plugin/tests/test_gitfile_target_nul.py
Summary: A `.git` file's path ends at a NUL, as git's C string reading of
it does, so a NUL and what follows it never reach the git dir path.
Used by: the test suite; no production code imports it.
"""

import pytest

from shared.git_helpers import gitfile_target


@pytest.mark.parametrize(
    "text, expected",
    [
        ("gitdir: /a/b\n", "/a/b"),  # control
        ("gitdir: /a/b\0/c\n", "/a/b"),
        ("gitdir: \0/c\n", None),
    ],
)
def test_the_path_ends_at_a_nul(text, expected):
    """RED WHEN the path keeps an embedded NUL."""
    assert gitfile_target(text) == expected
