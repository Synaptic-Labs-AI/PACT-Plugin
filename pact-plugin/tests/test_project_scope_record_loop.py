"""
Location: pact-plugin/tests/test_project_scope_record_loop.py
Summary: A worktree-identity record is never trusted for a declared
directory that is a symlink loop. os.path.realpath returns a looped path
without raising, and a loop inside the recorded worktree then passed the
containment test; the record checks resolve loop-safely instead.
Used by: the test suite; no production code imports it.
"""

import os
import subprocess

from fixtures.identity_git import assert_outside_repository

from shared import project_scope


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_a_looped_declaration_inside_the_worktree_is_not_contained(tmp_path):
    """RED WHEN the record checks resolve with os.path.realpath."""
    assert_outside_repository(tmp_path)
    main = tmp_path / "main"
    main.mkdir()
    _git("init", "-q", cwd=main)
    _git("-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "--allow-empty", "-m", "x", cwd=main)
    worktree = main / ".worktrees" / "wt"
    _git("worktree", "add", "-q", str(worktree), "-b", "wt", cwd=main)
    sub = worktree / "sub"
    sub.mkdir()
    (sub / "loop-a").symlink_to(sub / "loop-b")
    (sub / "loop-b").symlink_to(sub / "loop-a")
    common = str((main / ".git").resolve())

    def record(declared):
        return {
            "declared": os.path.realpath(declared),
            "worktree": str(worktree.resolve()),
            "common_dir": common,
        }

    status, root = project_scope.record_resolution(sub, record(sub))
    assert status == project_scope.RECORD_CONTAINED, (status, root)  # control
    looped = sub / "loop-a"
    status, root = project_scope.record_resolution(looped, record(looped))
    assert status != project_scope.RECORD_CONTAINED and root is None, (status, root)
