"""
Location: pact-plugin/tests/test_quiet_read_in_a_pass.py
Summary: A read under legacy_notices_quiet (a rekey preview) inside one
detection pass leaves the next read in that pass free to disclose the old
folder-name bucket: the quiet read's answer is not cached.
Used by: the test suite; no production code imports it.
"""

import logging

import pytest
from fixtures.identity_git import assert_outside_repository, make_repo
from scripts.database import db_connection, ensure_initialized
from scripts.memory_api import PACTMemory

from scripts import memory_api

STAMP = "2026-01-01T00:00:00+00:00"


@pytest.fixture
def unproven(tmp_path, monkeypatch):
    """A checkout `widget` of github.com/acme/widget whose store holds one
    `widget` memory with no file row and no session: an unproven bucket."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        conn.execute(
            "INSERT INTO memories (id, context, project_id, created_at, updated_at) "
            "VALUES ('m1', 'c', 'widget', ?, ?)",
            (STAMP, STAMP),
        )
        conn.commit()
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    memory_api._LEGACY_SCOPE_CACHE.clear()
    return store


def _bucket_notices(caplog):
    return [r for r in caplog.records if "'widget'" in r.getMessage()]


def test_a_quiet_read_in_a_pass_does_not_silence_the_next_read(unproven, caplog):
    """RED WHEN the quiet read's answer is cached in the pass, so the next
    read is served from it and never discloses the bucket."""
    memory = PACTMemory(session_id="s", db_path=unproven)
    with caplog.at_level(logging.WARNING):
        with memory_api.detection_pass():
            with memory_api.legacy_notices_quiet():
                memory._read_project_scopes()
            assert not _bucket_notices(caplog)
            memory._read_project_scopes()
    assert memory._legacy_scope_state["unproven"], memory._legacy_scope_state
    assert _bucket_notices(caplog), caplog.text


def test_the_ambiguous_case_fold_warning_is_once_and_respects_quiet(caplog, monkeypatch):
    """RED WHEN the ambiguous-fold warning prints on every match, or under
    legacy_notices_quiet."""
    monkeypatch.setattr(memory_api, "_CASE_VARIANT_WARNED", set())
    buckets = {"Widget": 1, "WIDGET": 1}

    def warned():
        return [r for r in caplog.records if "matches 2 stored buckets by case" in r.getMessage()]

    with caplog.at_level(logging.WARNING):
        with memory_api.legacy_notices_quiet():
            assert memory_api._match_legacy_candidate("widget", buckets, allow_fold=True) == (
                None, ["WIDGET", "Widget"],
            )
        assert not warned()
        memory_api._match_legacy_candidate("widget", buckets, allow_fold=True)
        memory_api._match_legacy_candidate("widget", buckets, allow_fold=True)
    assert len(warned()) == 1, caplog.text


def test_control_a_loud_read_in_a_pass_is_still_cached(unproven, monkeypatch):
    """The cache still serves an unchanged store within a pass after a read
    that disclosed: the second read decides nothing again."""
    from scripts import database

    decisions = []
    real = database.project_bucket_counts

    def counting(connection):
        decisions.append(1)
        return real(connection)

    monkeypatch.setattr(database, "project_bucket_counts", counting)
    memory = PACTMemory(session_id="s", db_path=unproven)
    with memory_api.detection_pass():
        first = memory._read_project_scopes()
        decided = len(decisions)
        assert decided and memory_api._LEGACY_SCOPE_CACHE  # control: the first read decided
        assert memory._read_project_scopes() == first
        assert len(decisions) == decided, "the second read decided again"
