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


def _looped_worktree(tmp_path):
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
    return main, worktree, sub / "loop-a"


def test_a_record_does_not_name_a_looped_declaration(tmp_path):
    """The record-names check alone: a record whose `declared` is the
    looped path as os.path.realpath spells it does not name that
    declaration. RED WHEN the check resolves with os.path.realpath."""
    _main, _worktree, looped = _looped_worktree(tmp_path)
    assert project_scope._record_names_declaration({"declared": os.path.realpath(looped)}, looped) is False


def test_the_containment_check_refuses_a_looped_declaration(tmp_path, monkeypatch):
    """The containment check alone, with the record-names check passed: a
    looped declaration inside the recorded worktree is not contained. RED
    WHEN the declared side resolves with os.path.realpath. (A looped
    recorded worktree cannot contain a loop-free declaration either way, so
    the worktree side has no separate arm.)"""
    main, worktree, looped = _looped_worktree(tmp_path)
    monkeypatch.setattr(project_scope, "_record_names_declaration", lambda identity, declared: True)
    record = {
        "declared": os.path.realpath(looped),
        "worktree": str(worktree.resolve()),
        "common_dir": str((main / ".git").resolve()),
    }
    status, root = project_scope.record_resolution(looped, record)
    assert status != project_scope.RECORD_CONTAINED and root is None, (status, root)
