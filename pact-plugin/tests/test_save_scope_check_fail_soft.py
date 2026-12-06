"""
Location: pact-plugin/tests/test_save_scope_check_fail_soft.py
Summary: A save's legacy-bucket check only describes the save
(`legacy_scope`), so an exception it raises is recorded as `check_failed`
and the save still writes; a store fault still fails it.
Used by: the test suite; no production code imports it.
"""

import pytest
from fixtures.identity_git import assert_outside_repository, make_repo
from scripts.database import count_project_memories, db_connection, ensure_initialized, sqlite3
from scripts.memory_api import PACTMemory

from scripts import memory_api


@pytest.fixture
def memory(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.setattr(memory_api, "_ensure_ready", lambda: None)
    monkeypatch.setattr(PACTMemory, "_store_embedding", lambda self, *a, **k: None)
    return PACTMemory(session_id="s", db_path=store), store


def test_a_raising_check_does_not_fail_the_save(memory, monkeypatch):
    """RED WHEN an exception in the describing check fails the save."""
    pact, store = memory

    def boom(self, conn=None):
        raise RecursionError("evidence walk")

    monkeypatch.setattr(PACTMemory, "_read_project_scopes", boom)
    pact.save({"context": "kept"}, sync_to_claude=False)
    scope = pact.last_project_scope["legacy_scope"]
    assert scope["degraded"] == "check_failed", scope
    assert scope["canonical_count"] == 0, scope
    with db_connection(store) as conn:
        assert count_project_memories(conn, "github.com/acme/widget") == 1


def test_a_store_fault_still_fails_the_save(memory, monkeypatch):
    pact, store = memory

    def fault(self, conn=None):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(PACTMemory, "_read_project_scopes", fault)
    with pytest.raises(sqlite3.OperationalError):
        pact.save({"context": "lost"}, sync_to_claude=False)
