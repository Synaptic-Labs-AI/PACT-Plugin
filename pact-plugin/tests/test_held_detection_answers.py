"""A construction's held git answers serve its first legacy read only while
they still describe the repository, and are gone after it.

Catches a long-lived `PACTMemory` whose first legacy read, made after a
worktree was added or removed, uses the worktree listing its construction
took, so the read's gate misses the new worktree (or keeps a removed one);
and an instance that keeps the held answers for its whole life.
"""

from __future__ import annotations

import subprocess

from fixtures.identity_git import assert_outside_repository, make_repo, make_worktree

from scripts.memory_api import PACTMemory
from test_identity_resolver import REMOTE, _fresh_scope_state, _seed


def _construct_in_worktree(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    _fresh_scope_state()
    main = make_repo(tmp_path / "proj", remote=REMOTE)
    wt1 = make_worktree(main, tmp_path / "wt1")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(wt1))
    store = tmp_path / "store.db"
    _seed(store, "proj")
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._detection_listings, "control: the construction held a worktree listing"
    return main, store, memory


def _roots(memory):
    _fresh_scope_state()
    memory._read_project_scopes()
    return memory._legacy_scope_state["detail"]["roots"]


def _worktree_lists(monkeypatch):
    real_run = subprocess.run
    lists: list = []

    def run(command, *args, **kwargs):
        if isinstance(command, (list, tuple)) and "worktree" in command and "list" in command:
            lists.append(tuple(command))
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    return lists


def test_a_worktree_added_after_construction_is_in_the_first_read(tmp_path, monkeypatch):
    main, store, memory = _construct_in_worktree(tmp_path, monkeypatch)
    make_worktree(main, tmp_path / "wt2")
    _fresh_scope_state()
    fresh = PACTMemory(session_id="s", db_path=store)
    assert _roots(fresh) == 3  # control: main, wt1 and wt2
    assert _roots(memory) == 3


def test_an_unchanged_repository_reuses_the_held_listing(tmp_path, monkeypatch):
    """Control for the arm above: with no worktree change, the first read
    lists no worktrees itself."""
    _main, _store, memory = _construct_in_worktree(tmp_path, monkeypatch)
    lists = _worktree_lists(monkeypatch)
    assert _roots(memory) == 2
    assert lists == []


def test_no_held_answer_outlives_the_first_read(tmp_path, monkeypatch):
    _main, _store, memory = _construct_in_worktree(tmp_path, monkeypatch)
    _roots(memory)
    assert (memory._detection_common_dirs, memory._detection_listings) == ({}, {})
