"""The per-pass caches of the read scope hold one current answer per store."""

from __future__ import annotations

import ast
import inspect

from fixtures.identity_git import assert_outside_repository, make_repo
from scripts import memory_api
from scripts.memory_api import PACTMemory


def test_each_module_level_function_is_defined_once():
    tree = ast.parse(inspect.getsource(memory_api))
    names = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
    assert "_store_stamp" in names  # control: the scan sees the module's functions
    assert sorted({name for name in names if names.count(name) > 1}) == []


def test_a_write_drops_the_bucket_census_with_the_scope_cache():
    memory_api._BUCKET_CENSUS_CACHE[("store", None)] = {"bucket": 1}
    try:
        memory_api._invalidate_legacy_scope_cache()
        assert memory_api._BUCKET_CENSUS_CACHE == {}
    finally:
        memory_api._BUCKET_CENSUS_CACHE.clear()


def _repo_with_a_folder_bucket(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir()
    repo = make_repo(tmp_path / "proj")
    monkeypatch.chdir(repo)
    PACTMemory(session_id="old", db_path=store).save({"context": "before the origin"})
    from fixtures.identity_git import add_remote

    add_remote(repo, "https://example.com/acme/widget.git")
    return repo, store


def test_another_process_write_leaves_one_verdict_per_bucket(tmp_path, monkeypatch):
    _repo, store = _repo_with_a_folder_bucket(tmp_path, monkeypatch)

    def verdict_keys():
        return [key for key in memory_api._LEGACY_SCOPE_CACHE if key[:1] == ("verdict",)]

    with memory_api.detection_pass():
        memory = PACTMemory(session_id="new", db_path=store)
        memory.list()
        assert len(verdict_keys()) == 1  # control: the bucket was judged and kept
        other = memory_api.sqlite3.connect(str(store))
        try:
            other.execute("CREATE TABLE written_by_another_process(x)")
            other.commit()
        finally:
            other.close()
        memory.list()
        assert len(verdict_keys()) == 1


def test_the_earlier_id_scan_asks_for_paths_under_the_root_as_a_range(tmp_path, monkeypatch):
    _repo, store = _repo_with_a_folder_bucket(tmp_path, monkeypatch)
    memory = PACTMemory(session_id="new", db_path=store)
    memory.list()
    statements: list = []
    connection = memory_api.sqlite3.connect(str(store))
    try:
        connection.set_trace_callback(statements.append)
        memory._earlier_canonical_buckets("example.com/acme/widget", connection)
    finally:
        connection.close()
    scans = [s for s in statements if "FROM files" in s and "DISTINCT project_id" in s]
    assert len(scans) == 1  # control: the scan ran on this connection
    assert "substr(" not in scans[0]
    assert "path >= " in scans[0] and "path < " in scans[0]


def _canonical_checkout_with_a_folder_name_bucket(tmp_path, monkeypatch):
    from fixtures.identity_git import assert_outside_repository, make_repo

    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir()
    repo = make_repo(tmp_path / "proj", remote="https://example.com/acme/widget.git")
    monkeypatch.chdir(repo)
    return repo, store


def test_a_bucket_shared_with_another_checkout_lists_the_worktrees_once(tmp_path, monkeypatch):
    repo, store = _canonical_checkout_with_a_folder_name_bucket(tmp_path, monkeypatch)
    other = make_repo(tmp_path / "other" / "proj")
    (other / "theirs.txt").write_text("x", encoding="utf-8")
    PACTMemory(project_id="proj", db_path=store).save(
        {"context": "another checkout's row"}, files=[str(other / "theirs.txt")]
    )
    memory = PACTMemory(db_path=store)
    listed = []
    real = memory._legacy_gate_roots
    monkeypatch.setattr(memory, "_legacy_gate_roots", lambda root: listed.append(root) or real(root))
    assert memory._read_project_scopes() == ("example.com/acme/widget",)
    assert memory._legacy_verdict.state == "excluded"  # control: the placed-here split ran
    assert len(listed) == 1


def test_a_sync_of_a_bucket_read_on_session_evidence_lists_once(tmp_path, monkeypatch):
    from fixtures.identity_git import seed_session_evidence

    repo, store = _canonical_checkout_with_a_folder_name_bucket(tmp_path, monkeypatch)
    seed_session_evidence(tmp_path / "home" / ".claude", repo, "here-1")
    PACTMemory(session_id="here-1", project_id="proj", db_path=store).save({"context": "old"})
    memory = PACTMemory(db_path=store)
    calls = []
    real = memory.list
    monkeypatch.setattr(memory, "list", lambda *a, **k: calls.append(k) or real(*a, **k))
    (tmp_path / "CLAUDE.md").write_text("# T\n\n## Working Memory\n", encoding="utf-8")
    memory.sync(claude_md_root=tmp_path)
    assert (memory._legacy_scope_state or {}).get("included_unverified") is True  # control
    assert len(calls) == 1

