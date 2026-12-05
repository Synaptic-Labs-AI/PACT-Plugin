"""A session whose identity declined can say so, with the bucket no read sees."""

from __future__ import annotations

from fixtures.identity_git import add_remote, assert_outside_repository, make_repo
from scripts.memory_api import PACTMemory, StoreFaultError


def test_the_report_names_the_decline_and_the_hidden_folder_bucket(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir()
    repo = make_repo(tmp_path / "proj")
    monkeypatch.chdir(repo)
    resolved = PACTMemory(session_id="old", db_path=store)
    resolved.save({"context": "one"})
    resolved.save({"context": "two"})
    assert resolved.identity_decline_report() is None  # control: an id resolved

    add_remote(repo, "https://example.com/")
    declined = PACTMemory(session_id="new", db_path=store)
    assert declined.list() == []
    report = declined.identity_decline_report()
    assert report["decline_reason"]["reason"] == "origin_unrepresentable"
    assert report["folder_bucket"] == "proj"
    assert report["memory_count"] == 2
    report["decline_reason"]["reason"] = "changed by the caller"
    assert declined.identity_decline_report()["decline_reason"]["reason"] == "origin_unrepresentable"
    rows = declined.get_status()["project_candidates"]
    assert [(row["id"], row["memory_count"], row["relation"]) for row in rows] == [
        ("proj", 2, "legacy_candidate")
    ]


def test_a_store_that_cannot_be_read_is_a_fault_not_an_empty_bucket(tmp_path, monkeypatch):
    import pytest

    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir()
    repo = make_repo(tmp_path / "proj")
    monkeypatch.chdir(repo)
    PACTMemory(db_path=store).save({"context": "one"})
    add_remote(repo, "https://example.com/")
    assert PACTMemory(db_path=store).identity_decline_report()["memory_count"] == 1  # control
    for sibling in (store, store.with_name(store.name + "-wal"), store.with_name(store.name + "-shm")):
        if sibling.exists():
            sibling.unlink()
    store.write_bytes(b"not a database " * 400)
    with pytest.raises(StoreFaultError):
        PACTMemory(db_path=store).identity_decline_report()
