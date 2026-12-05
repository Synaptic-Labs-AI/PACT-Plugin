"""
Location: pact-plugin/tests/test_old_git_listing_main_entry.py
Summary: The listing fallback for a git without `worktree list -z` names
the main worktree where git lists it: the folder of a git dir named `.git`,
and a `--separate-git-dir` repository's git dir itself.
Used by: the test suite; no production code imports it.
"""

import subprocess

import pytest
from fixtures.identity_git import assert_outside_repository

from shared import project_scope


def _git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True)


@pytest.mark.parametrize("separate", [False, True])
def test_the_fallback_lists_the_main_worktree_where_git_does(tmp_path, separate):
    """RED WHEN the fallback always lists the git dir's parent."""
    assert_outside_repository(tmp_path)
    checkout = tmp_path / "work"
    store = tmp_path / "store.git"
    if separate:
        _git("init", "-q", f"--separate-git-dir={store}", str(checkout))
    else:
        _git("init", "-q", str(checkout))
    listed = subprocess.run(
        ["git", "-C", str(checkout), "worktree", "list", "--porcelain"],
        check=True, capture_output=True, text=True,
    ).stdout.splitlines()[0][len("worktree "):]
    paths = project_scope._worktree_paths_from_admin_gitdirs(checkout)
    assert paths[0] == listed, (paths, listed)
