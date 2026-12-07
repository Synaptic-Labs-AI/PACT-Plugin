"""A held worktree listing is reused only while it matches the worktree records.

When the first legacy read uses the listing its construction held,
`_held_listing_current` re-reads each `<common>/worktrees/*/gitdir` record
and compares the worktrees they name with the listing; any difference, or a
record it cannot read, makes the caller list again. Catches a worktree added
inside the construction's detection pass after git listed them being missed
by the first read; relative admin records that never match git's printed
paths, so a held listing is never reused; and a FIFO record that blocks the
read or is skipped rather than read as not current.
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


def test_a_listing_of_relative_worktree_records_is_reused(tmp_path, monkeypatch):
    """git records a linked worktree's path relative to its admin folder under
    `worktree.useRelativePaths`. The held listing still names that worktree,
    so the first read reuses it and lists no worktrees itself. RED WHEN the
    relative record is compared raw with git's printed path, never matches,
    and every read lists again."""
    import subprocess

    from fixtures.identity_git import run_git

    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    _fresh_scope_state()
    main = make_repo(tmp_path / "proj", remote=REMOTE)
    run_git("-c", "worktree.useRelativePaths=true", "worktree", "add", "-q", str(tmp_path / "wt1"), "-b", "wt1", cwd=main)
    record = (main / ".git" / "worktrees" / "wt1" / "gitdir").read_text(encoding="utf-8").strip()
    assert not os.path.isabs(record), record  # control: git wrote a relative record
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "wt1"))
    store = tmp_path / "store.db"
    _seed(store, "proj")
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._detection_listings, "control: the construction held a worktree listing"
    real_run = subprocess.run
    lists: list = []

    def run(command, *args, **kwargs):
        if isinstance(command, (list, tuple)) and "worktree" in command and "list" in command:
            lists.append(tuple(command))
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    _fresh_scope_state()
    memory._read_project_scopes()
    roots = sorted(os.path.realpath(root) for root in memory._verdict_gate[0])
    assert roots == sorted(os.path.realpath(tmp_path / name) for name in ("proj", "wt1"))
    assert lists == [], lists


def test_a_fifo_admin_record_is_not_current_and_does_not_block(tmp_path):
    """A FIFO at `<common>/worktrees/<name>/gitdir` is never opened: the held
    listing reads as not current at once, so the caller lists again. The
    listing names only the main worktree, so a skipped record would leave
    both sides empty and read as current: the False comes from the unreadable
    record alone. RED WHEN the record is opened with a blocking open, which
    waits for a writer that never comes (the timeout turns that hang into a
    failure), or when an unreadable record is skipped rather than read as not
    current."""
    import threading

    from scripts.memory_api import _held_listing_current

    common = tmp_path / "common"
    admin = common / "worktrees" / "wt1"
    admin.mkdir(parents=True)
    fifo = admin / "gitdir"
    os.mkfifo(fifo)
    answer: list = []
    worker = threading.Thread(
        target=lambda: answer.append(_held_listing_current(str(common), [["worktree /main"]])),
        daemon=True,
    )
    worker.start()
    worker.join(timeout=5)
    try:
        assert not worker.is_alive(), "the read blocked on the FIFO"
        assert answer == [False], answer
    finally:
        if worker.is_alive():
            # Release the blocked reader: a writer that opens and closes gives it EOF.
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            worker.join(timeout=5)


def test_a_programming_error_is_not_read_as_a_stale_listing(tmp_path):
    """Only what the reads raise (OSError, RuntimeError, ValueError) reads as
    "not current"; a TypeError, here a listing that is not a sequence, is a
    programming error and propagates. RED WHEN the check catches every
    exception, so such a bug silently re-lists on every read."""
    import pytest

    from scripts.memory_api import _held_listing_current

    (tmp_path / "common" / "worktrees").mkdir(parents=True)
    with pytest.raises(TypeError):
        _held_listing_current(str(tmp_path / "common"), None)
