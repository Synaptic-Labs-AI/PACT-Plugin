"""Session evidence that cannot be read, or that names no place, places nothing."""

from __future__ import annotations

import json
import logging

from fixtures.identity_git import (
    assert_outside_repository,
    common_dir,
    make_repo,
    seed_session_evidence,
)
from scripts import memory_api
from scripts.memory_api import PACTMemory, SyncResult

PROJECT = "example.com/acme/widget"


def test_a_record_with_a_relative_project_dir_places_its_session_nowhere(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj")
    config = tmp_path / "home" / ".claude"
    monkeypatch.setattr("scripts.database.bucket_session_counts", lambda conn, bucket: [("s1", 3)])

    def census():
        here: set = set()
        counts = memory_api._legacy_session_census(
            None, "proj", [str(repo)], common_dir(repo), here_sessions=here
        )
        return counts, here

    monkeypatch.chdir(repo)
    context = seed_session_evidence(config, repo, "s1")
    assert census()[1] == {"s1"}  # control: an absolute record counts here
    record = json.loads(context.read_text(encoding="utf-8"))
    for relative in ("", "."):
        record["project_dir"] = relative
        context.write_text(json.dumps(record), encoding="utf-8")
        counts, here = census()
        assert here == set()
        assert counts["unattributed"] == 3


def test_unreadable_session_evidence_is_not_no_sessions(tmp_path, monkeypatch, caplog):
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir()
    memory = PACTMemory(session_id="s", project_id=PROJECT, db_path=store)
    memory.save({"context": "kept"})

    def unreadable(_root):
        raise OSError("the listing could not be read")

    monkeypatch.setattr(memory, "_legacy_gate_roots", unreadable)
    with caplog.at_level(logging.WARNING):
        assert memory._sessions_recorded_here("proj") is None
    # The shared read names the cause only; what was left undone is said by
    # the command that left it, which here is the sync below.
    assert any("Could not read which sessions were recorded at this checkout" in r.getMessage() for r in caplog.records)
    assert not any("Working Memory" in r.getMessage() for r in caplog.records)

    real_scopes = memory._read_project_scopes
    projected: list = []

    def scopes_with_an_unverified_bucket(*args, **kwargs):
        scope = real_scopes(*args, **kwargs)
        memory._legacy_scope_state = {
            "candidate": "proj", "included_unverified": True, "memory_count": 1,
        }
        return scope

    monkeypatch.setattr(memory, "_read_project_scopes", scopes_with_an_unverified_bucket)
    monkeypatch.setattr(
        memory_api, "project_memories_to_claude_md",
        lambda *args, **kwargs: projected.append(args) or SyncResult(SyncResult.WROTE),
    )
    with caplog.at_level(logging.WARNING):
        assert memory.sync(claude_md_root=tmp_path) == []
    assert any("the Working Memory section was left as it is" in r.getMessage() for r in caplog.records)
    assert projected == []
    assert memory.last_sync_status == SyncResult.FAILED
