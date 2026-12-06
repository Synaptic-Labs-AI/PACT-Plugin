"""
Location: pact-plugin/tests/test_show_sessions_recorded_here.py
Summary: `project-id show` names the sessions whose rows of an
`included_unverified` legacy bucket `sync` projects, so the secretary's
calibration count can take that bucket's records from the same sessions;
[] for a bucket in any other state.
Used by: the test suite; no production code imports it.
"""

import json
from types import SimpleNamespace

import pytest
from fixtures.identity_git import assert_outside_repository, make_repo, seed_session_evidence
from scripts.database import db_connection, ensure_initialized

from scripts import cli, memory_api


def _memory(state, here):
    return SimpleNamespace(
        _legacy_scope_state=state,
        _sessions_recorded_here=lambda bucket: set(here) if bucket == "legacy" else set(),
    )


def test_an_unverified_bucket_names_its_sessions_recorded_here():
    """RED WHEN show leaves the list empty for an included_unverified bucket."""
    memory = _memory({"candidate": "legacy", "included_unverified": True}, {"s2", "s1"})
    assert cli._unverified_sessions_here(memory) == ["s1", "s2"]


def test_a_real_show_run_names_an_unverified_bucket_s_sessions(tmp_path, monkeypatch, capfd):
    """The key on a real `project-id show` envelope, for a legacy bucket read
    on one session recorded at this checkout and one row with no session.
    RED WHEN show drops the key or fills it from another state."""
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    for name in ("_LEGACY_SCOPE_CACHE", "_EXCLUSION_WARNED", "_UNPROVEN_WARNED"):
        getattr(memory_api, name).clear()
    repo = make_repo(tmp_path / "proj", remote="https://github.com/o/proj.git")
    monkeypatch.chdir(repo)
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        for memory_id, session_id in (("m1", "here-1"), ("m2", None)):
            conn.execute(
                "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
                "VALUES (?, 'legacy memory', 'proj', ?, '2026-01-01T00:00:00+00:00', "
                "'2026-01-01T00:00:00+00:00')",
                (memory_id, session_id),
            )
        conn.commit()
    seed_session_evidence(tmp_path / "home" / ".claude", repo, "here-1")
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["project-id", "show", "--db-path", str(store)])
    envelope = json.loads(capfd.readouterr().out)
    assert exit_info.value.code == 0, envelope
    shown = envelope["result"]
    # control: the bucket is in the state the key reports on
    assert shown["legacy_scope"]["included_unverified"], shown["legacy_scope"]
    assert shown["sessions_recorded_here"] == ["here-1"], shown


def test_any_other_state_names_none():
    for state in ({"candidate": "legacy", "included_unverified": False, "verified": True}, None, {}):
        assert cli._unverified_sessions_here(_memory(state, {"s1"})) == []
