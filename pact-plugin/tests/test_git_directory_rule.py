"""
Location: pact-plugin/tests/test_git_directory_rule.py
Summary: One rule decides whether a folder is a git directory
         (shared.git_helpers.is_git_directory), and the identity resolver and
         the store's common-dir reader both answer by it: a valid HEAD, and
         objects and refs that can be searched in the common dir.
Used by: pytest; real files, no git process, no network.
"""

from __future__ import annotations

import inspect
import os

import pytest

from scripts import database
from scripts import project_identity as pi
from shared import git_helpers


def _admin(tmp_path):
    """A hand-built worktree admin dir and the common dir it names."""
    common = tmp_path / "main" / ".git"
    admin = common / "worktrees" / "wt"
    (common / "objects").mkdir(parents=True)
    (common / "refs").mkdir()
    admin.mkdir(parents=True)
    (common / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (admin / "HEAD").write_text("ref: refs/heads/wt\n", encoding="utf-8")
    (admin / "commondir").write_text("../..\n", encoding="utf-8")
    return admin, common


def _answers(admin):
    return (
        git_helpers.is_git_directory(str(admin)),
        pi._is_git_directory(admin),
        database._followed_commondir(str(admin)) is not database.UNKNOWN_NAME,
    )


def test_a_worktree_admin_dir_is_a_git_directory_for_every_reader(tmp_path):
    admin, common = _admin(tmp_path)
    assert _answers(admin) == (True, True, True)
    assert git_helpers.is_git_directory(str(common)) is True


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches any directory")
def test_objects_that_cannot_be_searched_refuse_for_every_reader(tmp_path):
    """git checks objects and refs with access(X_OK). RED WHEN a reader takes
    a folder that merely exists."""
    admin, common = _admin(tmp_path)
    os.chmod(common / "objects", 0o600)
    try:
        assert _answers(admin) == (False, False, False)
    finally:
        os.chmod(common / "objects", 0o755)


def test_a_bad_head_or_missing_refs_refuses_for_every_reader(tmp_path):
    admin, common = _admin(tmp_path)
    (common / "refs").rmdir()
    assert _answers(admin) == (False, False, False)
    (common / "refs").mkdir()
    assert _answers(admin) == (True, True, True)
    (admin / "HEAD").write_text("junk\n", encoding="utf-8")
    assert _answers(admin) == (False, False, False)


def test_the_readers_hold_no_second_copy_of_the_rule():
    """Each reader's check is the shared function's answer. RED WHEN one of
    them tests objects or refs itself."""
    for function in (pi._is_git_directory, database._is_git_directory):
        body = inspect.getsource(function).split('"""')[2]
        assert "is_git_directory(" in body, function.__qualname__
        assert "objects" not in body and "refs" not in body, function.__qualname__


# The exact-text pins this module keeps: a function here that reads Python
# source or a docstring and looks a literal up in it must be listed with why
# a behaviour check cannot stand in for it.
_KEPT_TEXT_PINS = {
    "test_the_readers_hold_no_second_copy_of_the_rule": (
        "a second copy of the rule in a reader gives the same answers until the rule changes, so no run "
        "tells it from a call to the shared function; the reader's body is read for the call"
    ),
}

def test_each_kept_text_pin_names_a_pin_here():
    """Every function here that pins Python source or docstring text is in
    `_KEPT_TEXT_PINS` with a reason, and every function listed there still
    pins it."""
    import sys

    from fixtures.code_readers import kept_pin_mismatch

    assert kept_pin_mismatch(sys.modules[__name__], _KEPT_TEXT_PINS) == {"unlisted": [], "stale": []}
