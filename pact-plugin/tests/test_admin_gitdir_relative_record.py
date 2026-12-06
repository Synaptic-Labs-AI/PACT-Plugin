"""
Location: pact-plugin/tests/test_admin_gitdir_relative_record.py
Summary: Pins that the worktree-listing fallback (`<common-dir>/worktrees/*/
         gitdir`, used when `git worktree list -z` is unavailable) resolves a
         RELATIVE record against the admin dir holding it, the form git writes
         under `worktree.useRelativePaths`, and that a record padded with
         trailing whitespace is trimmed as git trims it.
Used by: pytest. Exercises hooks/shared/project_scope.py
         `_worktree_paths_from_admin_gitdirs` directly and through
         `_project_memory_root_cause`, and every reader of a padded admin
         record (database, project_scope, project_identity, memory_api), with
         a real repository and worktree under tmp_path (no remote).

The git here predates `worktree.useRelativePaths`, so the relative record is
written by the test in git's shape (the worktree's `.git` relative to the
admin dir). Reverting the resolution base to the main root turns both arms
red: the listing names a path that is not the worktree, and the classifier
fails verification (UNVERIFIED) on a legitimate worktree.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from shared import project_scope
from shared.project_scope import ROOT_CAUSE_OK, _project_memory_root_cause


def _git(*args, cwd):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    return subprocess.run(
        ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t",
         "-c", "init.defaultBranch=main", *args],
        cwd=str(cwd), env=env, capture_output=True, text=True,
        timeout=30, check=True,
    ).stdout


def _relative_record_layout(tmp_path: Path) -> tuple[Path, Path]:
    main = tmp_path / "main"
    main.mkdir()
    _git("init", "-q", ".", cwd=main)
    _git("commit", "-q", "--allow-empty", "-m", "seed", cwd=main)
    worktree = tmp_path / "trees" / "wt"
    _git("worktree", "add", "-q", str(worktree), "-b", "wt", cwd=main)
    admin = main / ".git" / "worktrees" / "wt"
    record = os.path.relpath(worktree / ".git", admin)
    assert not os.path.isabs(record)
    (admin / "gitdir").write_text(record + "\n", encoding="utf-8")
    return main, worktree


def _without_the_z_listing(monkeypatch):
    real_run_git = project_scope.run_git

    def run_git(args, **kwargs):
        if "worktree" in args and "-z" in args:
            return subprocess.CompletedProcess(args, 129, b"", b"unknown switch")
        return real_run_git(args, **kwargs)

    monkeypatch.setattr(project_scope, "run_git", run_git)


def test_the_fallback_lists_the_worktree_from_a_relative_record(tmp_path):
    main, worktree = _relative_record_layout(tmp_path)

    paths = project_scope._worktree_paths_from_admin_gitdirs(main)

    assert paths is not None
    assert worktree.resolve() in {Path(p).resolve() for p in paths}


def test_a_worktree_with_a_relative_record_is_known_main(tmp_path, monkeypatch):
    main, worktree = _relative_record_layout(tmp_path)
    _without_the_z_listing(monkeypatch)

    assert _project_memory_root_cause(worktree) == (main.resolve(), ROOT_CAUSE_OK)


# Padding git's prune check does not trim, so git lists the entry prunable.
BLANKS = b" \t\n\n"
# Padding its prune check does trim (CR and LF), so the entry is listed whole.
LINE_ENDS = b"\r\n\n"


def _padded_record_layout(tmp_path: Path, padding: bytes = BLANKS) -> tuple[Path, Path, Path]:
    main = tmp_path / "main"
    main.mkdir()
    _git("init", "-q", ".", cwd=main)
    _git("commit", "-q", "--allow-empty", "-m", "seed", cwd=main)
    worktree = tmp_path / "wt"
    _git("worktree", "add", "-q", str(worktree), "-b", "wt", cwd=main)
    admin = main / ".git" / "worktrees" / "wt"
    (admin / "gitdir").write_bytes(os.fsencode(str(worktree / ".git")) + padding)
    return main.resolve(), worktree.resolve(), admin.resolve()


def _store_admin_check(main, worktree, admin):
    from scripts.database import _worktree_admin_of

    return _worktree_admin_of(str(worktree), str(main / ".git"), "wt") is True


def _scope_listing_fallback(main, worktree, admin):
    paths = project_scope._worktree_paths_from_admin_gitdirs(main) or ()
    return worktree in {Path(p).resolve() for p in paths}


def _scope_checkout_of_git_dir(main, worktree, admin):
    return project_scope._checkout_of_git_dir(admin, admin, main / ".git") == (True, worktree)


def _identity_gate_roots(main, worktree, admin):
    from scripts import project_identity

    # The gate asks git for its listing, and drops an entry git calls
    # prunable before it reads the record.
    return worktree in project_identity.verified_worktree_roots(main, main / ".git")


def _api_moved_entry(main, worktree, admin):
    from scripts import memory_api, project_identity

    records = project_identity.worktree_records(["--git-dir", str(main / ".git")])
    return memory_api._entry_listed_as_moved(admin, records) is True


# {reader: (the padding its row runs on, the check)}. The identity gate reads
# the record only of an entry git does not call prunable, so its row pads
# with line ends; the moved-entry reader answers only for a prunable one.
READERS = {
    "database._worktree_admin_of": (BLANKS, _store_admin_check),
    "project_scope._worktree_paths_from_admin_gitdirs": (BLANKS, _scope_listing_fallback),
    "project_scope._checkout_of_git_dir": (BLANKS, _scope_checkout_of_git_dir),
    "project_identity.verified_worktree_roots": (LINE_ENDS, _identity_gate_roots),
    "memory_api._entry_listed_as_moved": (BLANKS, _api_moved_entry),
}


@pytest.mark.parametrize(("padding", "prunable"), [(BLANKS, True), (LINE_ENDS, False)], ids=["blanks", "line-ends"])
def test_git_lists_a_worktree_whose_record_has_trailing_whitespace(tmp_path, padding, prunable):
    """The control: git trims every trailing whitespace byte from an admin
    `gitdir` record (spaces, tabs and blank lines, not one newline), and
    still lists the worktree. Its prune check trims CR and LF only, so it
    lists an entry padded with a space or a tab as prunable and one padded
    with line ends whole. RED WHEN git answers another way for either
    padding, so the padding each reader's row runs on needs another look."""
    main, worktree, _admin = _padded_record_layout(tmp_path, padding)
    listed = _git("worktree", "list", "--porcelain", cwd=main)
    blocks = [block.splitlines() for block in listed.split("\n\n") if block.strip()]
    entry = next(block for block in blocks if block[0] == f"worktree {worktree}")
    assert any(line.startswith("prunable") for line in entry) is prunable, listed
    # Control: the main checkout's own entry is not prunable.
    first = next(block for block in blocks if block[0] == f"worktree {main}")
    assert not any(line.startswith("prunable") for line in first), listed


def test_the_gate_leaves_out_an_entry_git_calls_prunable(tmp_path):
    """A record padded with a space and a tab is one git calls prunable, so
    the identity gate does not take the worktree as a root, though its
    record still names it. RED WHEN the gate reads past git's `prunable`."""
    assert _identity_gate_roots(*_padded_record_layout(tmp_path, BLANKS)) is False


@pytest.mark.parametrize("reader", sorted(READERS))
def test_each_admin_record_reader_trims_as_git_does(reader, tmp_path):
    """Every reader of an admin `gitdir` record names the worktree from the
    padded record, each on git's own listing of that layout. The two that
    compare the whole path with the worktree's `.git` (database,
    project_identity) are RED WHEN they trim less (one newline, say). The
    three that take the record's parent (both project_scope readers,
    memory_api) drop the padded last part with it, so a shorter trim cannot
    change their answer; their rows pin that they still name the worktree."""
    padding, check = READERS[reader]
    assert check(*_padded_record_layout(tmp_path, padding)), reader
