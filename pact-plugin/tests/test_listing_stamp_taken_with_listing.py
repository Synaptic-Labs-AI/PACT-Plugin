"""A held worktree listing is stamped when it is taken, not when the pass ends.

Catches a construction whose worktree listing is checked against a stamp of
the worktrees taken after its detection pass ended: a worktree added in the
pass after git listed them then matches that stamp, and the first legacy
read reuses the stale listing, so its gate misses the new worktree.
"""

from __future__ import annotations

import os

from fixtures.identity_git import assert_outside_repository, make_repo, make_worktree

from scripts.memory_api import PACTMemory
from test_identity_resolver import REMOTE, _fresh_scope_state, _seed


def test_a_worktree_added_inside_the_pass_after_the_listing_is_in_the_first_read(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    _fresh_scope_state()
    main = make_repo(tmp_path / "proj", remote=REMOTE)
    wt1 = make_worktree(main, tmp_path / "wt1")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(wt1))
    store = tmp_path / "store.db"
    _seed(store, "proj")
    real = PACTMemory._detect_project_identity_with_legacy

    def detect_then_add():
        detected = real()
        # Still inside the construction's detection pass, after its listing.
        make_worktree(main, tmp_path / "wt2")
        return detected

    monkeypatch.setattr(PACTMemory, "_detect_project_identity_with_legacy", staticmethod(detect_then_add))
    memory = PACTMemory(session_id="s", db_path=store)
    monkeypatch.undo()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(wt1))
    assert memory._detection_listings, "control: the construction held a worktree listing"
    _fresh_scope_state()
    memory._read_project_scopes()
    roots = sorted(os.path.realpath(root) for root in memory._verdict_gate[0])
    assert roots == sorted(os.path.realpath(tmp_path / name) for name in ("proj", "wt1", "wt2"))
