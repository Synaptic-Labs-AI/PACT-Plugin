"""A bucket whose writing session may lie past the prune ledger's tail is not read.

The ledger is read from its end only (`memory_api._PRUNE_LEDGER_TAIL_BYTES`).
A named session found in no live record and in no ledger window, while some
ledger under the sessions root is longer than that window, may be recorded
at another folder in a line no read reaches. Catches such a session turning
a bucket that another of its sessions places here from not read (recorded
elsewhere) into read: `included_unverified`, or `verified` with a defaulted
rekey that would move the other folder's memories into this repository.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fixtures.identity_git import assert_outside_repository, make_repo, seed_session_evidence

from scripts import memory_api
from scripts.memory_api import PACTMemory
from shared.pact_context import PRUNE_LEDGER_NAME
from test_identity_resolver import REMOTE, _config_root, _fresh_scope_state, _seed


def _reap(context: Path) -> Path:
    """Record the session in its slug's prune ledger with the real writer,
    remove its folder as the reaper does, and return the ledger."""
    import session_end

    session_end._record_pruned_session(context.parent.parent, context.parent)
    shutil.rmtree(context.parent)
    return context.parent.parent / PRUNE_LEDGER_NAME


def _pad_past_the_tail(ledger: Path) -> None:
    filler = '{"session_id": "filler", "project_dir": "/nowhere", "started_at": "x"}\n'
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(filler * (memory_api._PRUNE_LEDGER_TAIL_BYTES // len(filler) + 10))


def _state(env: Path):
    _fresh_scope_state()
    memory = PACTMemory(session_id="s", db_path=env / "store.db")
    scopes = memory._read_project_scopes()
    return scopes, memory._legacy_scope_state


def _bucket(env: Path, monkeypatch, contained: bool, foreign_recorded: bool):
    """Bucket 'proj': one memory by a session recorded here, and one by a
    session that, when `foreign_recorded`, is recorded at another existing
    folder and then reaped into that folder's prune ledger. With
    `contained`, the here-memory's file row lies in the checkout."""
    assert_outside_repository(env)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    _fresh_scope_state()
    repo = make_repo(env / "proj", remote=REMOTE)
    monkeypatch.chdir(repo)
    store = env / "store.db"
    if contained:
        (repo / "own.py").write_text("x")
        _seed(store, "proj", session_id="here-session", memory_id="here0001", path=str(repo / "own.py"))
    else:
        _seed(store, "proj", session_id="here-session", memory_id="here0001", path="src/own.py")
    _seed(store, "proj", session_id="foreign-session", memory_id="foreign0001", path="src/foreign.py")
    seed_session_evidence(_config_root(env), repo, "here-session")
    other = env / "other"
    other.mkdir()
    if foreign_recorded:
        context = seed_session_evidence(
            _config_root(env), other, "foreign-session",
            started_at=datetime.now(timezone.utc).isoformat(),
        )
        return _reap(context)
    # No record of the foreign session anywhere; a different folder's
    # ledger is the one that grows past the tail.
    context = seed_session_evidence(
        _config_root(env), other, "unrelated-session",
        started_at=datetime.now(timezone.utc).isoformat(),
    )
    return _reap(context)


@pytest.mark.parametrize("contained", [False, True], ids=["session evidence", "file row"])
def test_a_session_past_the_tail_keeps_the_bucket_out(tmp_path, monkeypatch, contained):
    ledger = _bucket(tmp_path, monkeypatch, contained, foreign_recorded=True)
    scopes, before = _state(tmp_path)
    # control: inside the tail the foreign session keeps the bucket out
    assert before["unproven_reason"] == "recorded_elsewhere" and "proj" not in scopes, before
    _pad_past_the_tail(ledger)
    scopes, after = _state(tmp_path)
    assert after["sessions"]["elsewhere"] == 0, after  # control: the line is past the tail
    assert "proj" not in scopes, after
    assert (after["unproven"], after["verified"], after["included_unverified"]) == (True, False, False), after
    assert after["unproven_reason"] == "ledger_cut", after


@pytest.mark.parametrize("contained", [False, True], ids=["session evidence", "file row"])
def test_an_unfound_session_with_no_cut_ledger_reads_as_before(tmp_path, monkeypatch, contained):
    """Control: with every ledger read whole, a session found nowhere leaves
    its rows unattributed and the bucket is read as before, with its notice."""
    _bucket(tmp_path, monkeypatch, contained, foreign_recorded=False)
    scopes, state = _state(tmp_path)
    assert "proj" in scopes, state
    assert state["sessions"]["unattributed"] == 1, state
    assert state["verified" if contained else "included_unverified"], state


def test_rows_with_no_session_id_are_not_blocked_by_a_cut_ledger(tmp_path, monkeypatch):
    """Rows no session id names cannot lie in any ledger: a cut ledger
    leaves them unattributed and the bucket read with its notice."""
    _bucket(tmp_path, monkeypatch, contained=False, foreign_recorded=False)
    from scripts.database import db_connection

    with db_connection(tmp_path / "store.db") as conn:
        conn.execute("UPDATE memories SET session_id = NULL WHERE id = 'foreign0001'")
        conn.commit()
    for ledger in (_config_root(tmp_path)).rglob(PRUNE_LEDGER_NAME):
        _pad_past_the_tail(ledger)
    scopes, state = _state(tmp_path)
    assert "proj" in scopes and state["included_unverified"], state
    assert state["sessions"]["unattributed"] == 1, state


def test_an_unfound_session_with_a_cut_ledger_elsewhere_keeps_the_bucket_out(tmp_path, monkeypatch):
    """The session's own folder is unknown, so a cut ledger under any folder
    of the sessions root leaves it possibly recorded elsewhere."""
    ledger = _bucket(tmp_path, monkeypatch, contained=False, foreign_recorded=False)
    _pad_past_the_tail(ledger)
    scopes, state = _state(tmp_path)
    assert "proj" not in scopes and state["unproven_reason"] == "ledger_cut", state
