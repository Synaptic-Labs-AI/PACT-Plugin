"""The per-pass caches of the read scope hold one current answer per store."""

from __future__ import annotations

import ast
import inspect

from fixtures.identity_git import add_remote, assert_outside_repository, make_repo, seed_session_evidence
from scripts import memory_api
from scripts.memory_api import PACTMemory


def _defined_twice(body) -> list:
    """The function names a module or class body binds more than once. A
    property's setter and deleter rebind its name on purpose and are not
    counted."""
    names = [
        node.name for node in body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not any(
            isinstance(decorator, ast.Attribute) and decorator.attr in ("setter", "deleter")
            for decorator in node.decorator_list
        )
    ]
    return sorted({name for name in names if names.count(name) > 1})


def test_each_function_and_method_is_defined_once():
    """A later definition of a name hides the earlier one with no error.
    Read: the module's own functions and the methods of each class at module
    level. NOT READ: a definition under an `if`, `try` or `with`, and one
    nested in a function or in a class inside a class."""
    tree = ast.parse(inspect.getsource(memory_api))
    scopes = {"the module": tree.body}
    scopes.update({node.name: node.body for node in tree.body if isinstance(node, ast.ClassDef)})
    # control: the scan sees the module's functions and the class's methods
    assert any(getattr(node, "name", None) == "_store_stamp" for node in tree.body)
    assert any(getattr(node, "name", None) == "save" for node in scopes["PACTMemory"])
    assert {scope: twice for scope, body in scopes.items() if (twice := _defined_twice(body))} == {}


def test_the_scan_reads_a_method_and_passes_a_property_setter():
    """Control for `_defined_twice`."""
    body = ast.parse(
        "class A:\n"
        "    def a(self): pass\n"
        "    async def a(self): pass\n"
        "    @property\n"
        "    def b(self): pass\n"
        "    @b.setter\n"
        "    def b(self, value): pass\n"
    ).body[0].body
    assert _defined_twice(body) == ["a"]


def _repo_with_a_folder_bucket(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir()
    repo = make_repo(tmp_path / "proj")
    monkeypatch.chdir(repo)
    PACTMemory(session_id="old", db_path=store).save({"context": "before the origin"})
    add_remote(repo, "https://example.com/acme/widget.git")
    return repo, store


def test_a_write_drops_the_bucket_census_with_the_scope_cache(tmp_path, monkeypatch):
    """RED WHEN a save leaves a held bucket census in place."""
    _repo, store = _repo_with_a_folder_bucket(tmp_path, monkeypatch)
    memory = PACTMemory(session_id="new", db_path=store)
    held = ("another store", None)
    memory_api._BUCKET_CENSUS_CACHE[held] = {"bucket": 1}
    try:
        memory.save({"context": "a write"})
        assert held not in memory_api._BUCKET_CENSUS_CACHE
    finally:
        memory_api._BUCKET_CENSUS_CACHE.pop(held, None)


def test_another_process_write_leaves_one_verdict_per_bucket(tmp_path, monkeypatch):
    _repo, store = _repo_with_a_folder_bucket(tmp_path, monkeypatch)

    def verdict_keys():
        # This store's verdicts only: the cache is process-wide, and a key
        # another test left for its own store is not this test's to count.
        return [
            key for key in memory_api._LEGACY_SCOPE_CACHE
            if key[:2] == ("verdict", str(store))
        ]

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

