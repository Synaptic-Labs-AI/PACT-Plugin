"""
Location: pact-plugin/tests/test_store_scope_edges.py
Summary: Edges of the legacy-scope reader and its store gate: the read-only
probe closes a connection it opened when its schema check fails, a save filed
under a payload-supplied id reports that bucket's own prior count, a
repository at the filesystem root contains its own rows, and the read-only
connection itself creates no store and refuses a write.
Used by: the test suite; no production code imports it.
"""

import pytest
from fixtures.identity_git import assert_outside_repository, make_repo
from scripts.database import (
    _contained_by_root,
    count_project_memories,
    db_connection,
    ensure_initialized,
)
from scripts.memory_api import PACTMemory

from scripts import memory_api

CREATED_AT = "2026-01-01T00:00:00+00:00"


def test_the_probe_closes_its_connection_when_the_schema_check_fails(tmp_path, monkeypatch):
    """A store that opens but cannot answer the schema check (a corrupt
    file) raises the store fault out of the probe; the connection it opened
    is closed, not left to the garbage collector."""
    store = tmp_path / "corrupt.db"
    store.write_bytes(b"not a database" * 100)
    opened = []
    real_open = memory_api._read_only_connection

    def tracking_open(path):
        connection = real_open(path)
        opened.append(connection)
        return connection

    monkeypatch.setattr(memory_api, "_read_only_connection", tracking_open)
    with pytest.raises(memory_api.StoreFaultError):
        with memory_api._legacy_probe_context(str(store), None):
            pass
    assert len(opened) == 1
    with pytest.raises(memory_api.sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")


def test_a_supplied_id_reports_its_own_buckets_prior_count(tmp_path, monkeypatch):
    """The save envelope's `legacy_scope.canonical_count` is the count the
    save FOUND in the bucket it filed under. For a payload-supplied id that
    differs from the instance's scope, that is the supplied bucket's count,
    not the instance's."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        for index in range(3):
            conn.execute(
                "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
                "VALUES (?, 'row', 'github.com/acme/other', 's', ?, ?)",
                (f"other-{index}", CREATED_AT, CREATED_AT),
            )
        conn.commit()
    monkeypatch.setattr(memory_api, "_ensure_ready", lambda: None)
    monkeypatch.setattr(PACTMemory, "_store_embedding", lambda self, *a, **k: None)
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory.project_id == "github.com/acme/widget"

    memory.save({"context": "elsewhere", "project_id": "github.com/acme/other"}, sync_to_claude=False)

    scope = memory.last_project_scope
    assert scope["project_id"] == "github.com/acme/other"
    assert scope["legacy_scope"]["canonical_count"] == 3
    with db_connection(store) as conn:
        assert count_project_memories(conn, "github.com/acme/other") == 4


def test_a_folder_name_save_reports_its_buckets_prior_count(tmp_path, monkeypatch):
    """A folder-name id has no legacy candidate, so the scope read returns
    before counting; the save still reports the count it found in its
    bucket, never None. RED WHEN the save leaves an early return's None."""
    assert_outside_repository(tmp_path)
    folder = tmp_path / "myproj"
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = tmp_path / "store.db"
    monkeypatch.setattr(memory_api, "_ensure_ready", lambda: None)
    monkeypatch.setattr(PACTMemory, "_store_embedding", lambda self, *a, **k: None)
    memory = PACTMemory(session_id="s", db_path=store)
    folder_id = memory.project_id
    assert folder_id and "/" not in folder_id, folder_id
    with db_connection(store) as conn:
        ensure_initialized(conn)
        for index in range(2):
            conn.execute(
                "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
                "VALUES (?, 'row', ?, 's', ?, ?)",
                (f"mine-{index}", folder_id, CREATED_AT, CREATED_AT),
            )
        conn.commit()

    counts = []
    for _ in range(2):
        memory.save({"context": "here"}, sync_to_claude=False)
        counts.append(memory.last_project_scope["legacy_scope"]["canonical_count"])

    assert counts == [2, 3]


def test_a_full_id_get_does_not_judge_the_read_scope(tmp_path, monkeypatch):
    """A full-id `get` never computes the read scope; a prefix still does.
    Only that is checked: the git calls and legacy warning a scope read
    would bring are not counted here. RED WHEN a full-id lookup computes
    the read scope."""
    assert_outside_repository(tmp_path)
    folder = tmp_path / "myproj"
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = tmp_path / "store.db"
    monkeypatch.setattr(memory_api, "_ensure_ready", lambda: None)
    monkeypatch.setattr(PACTMemory, "_store_embedding", lambda self, *a, **k: None)
    memory = PACTMemory(session_id="s", db_path=store)
    memory_id = memory.save({"context": "here"}, sync_to_claude=False)
    judged = []
    real = PACTMemory._read_project_scopes

    def counting(self, *args, **kwargs):
        judged.append(args)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(PACTMemory, "_read_project_scopes", counting)

    assert memory.get(memory_id) is not None
    assert judged == []
    assert memory.get(memory_id[:12]) is not None
    assert judged


def test_a_repeated_read_drops_the_earlier_id_answer_the_moved_read_cached(tmp_path):
    """A read the store moved under is repeated with locking; the earlier-id
    answer cached for that store is dropped first, as the scope and verdict
    caches are, so the repeat cannot serve the discarded attempt's answer.
    Another store's entry stays. RED WHEN the retry keeps the entry."""
    store = tmp_path / "moving.db"
    store.write_bytes(b"x")
    mine = ("earlier", str(store), "stamp", "/root", "scope")
    other = ("earlier", str(tmp_path / "other.db"), "stamp", "/root", "scope")
    seen = []

    def read():
        seen.append(mine in memory_api._EARLIER_CANONICAL)
        if len(seen) == 1:
            store.write_bytes(b"xy")
        return len(seen)

    memory_api._EARLIER_CANONICAL[mine] = {"old/id": None}
    memory_api._EARLIER_CANONICAL[other] = {"old/id": None}
    try:
        assert memory_api._stable_read_only(str(store), read) == 2
        assert seen == [True, False]
        assert other in memory_api._EARLIER_CANONICAL
    finally:
        memory_api._EARLIER_CANONICAL.pop(mine, None)
        memory_api._EARLIER_CANONICAL.pop(other, None)


def test_the_filesystem_root_contains_its_rows(tmp_path):
    """The filesystem root is its own prefix: a row in a plain folder under
    it is contained, and a row inside a checkout nested below it is not,
    because that checkout owns it. RED WHEN "/" gets a second separator
    (nothing is contained) or the nested-checkout walk is skipped."""
    assert_outside_repository(tmp_path)
    plain = tmp_path / "plain" / "a.py"
    plain.parent.mkdir()
    plain.write_text("", encoding="utf-8")
    nested = make_repo(tmp_path / "nested") / "a.py"
    assert _contained_by_root(str(plain), "/", {}, None) is True
    assert _contained_by_root("/a.py", "/", {}, None) is True
    assert _contained_by_root(str(nested), "/", {}, None) is False


@pytest.mark.requires_non_root
def test_a_git_marker_that_cannot_be_examined_is_refused_not_read_as_absent(tmp_path, monkeypatch):
    """A `.git` whose `lstat` fails for a reason other than absence (here the
    folder cannot be searched) is returned as the marker, so the resolver
    asks git about it and declines; it is never read as "no repository",
    which would key the checkout by its folder name. RED WHEN the marker
    walk maps that failure to absence."""
    import os

    from scripts.project_identity import find_git_marker

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj", remote="https://github.com/o/proj.git")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    os.chmod(repo, 0o644)
    try:
        assert find_git_marker(repo) == repo / ".git"
        detected = PACTMemory._detect_project_identity_with_legacy()
        assert detected.project_id is None, detected
        assert detected.decline_reason["reason"] == "broken_git_marker", detected
    finally:
        os.chmod(repo, 0o755)


class TestTheReadOnlyConnectionWritesNothing:
    """`_read_only_connection` alone, without the existence checks its callers
    make first: it never creates a store and never writes through one. The
    errors are the store module's own `sqlite3` (pysqlite3 where installed)."""

    def test_a_missing_store_raises_and_creates_no_file(self, tmp_path):
        folder = tmp_path / "stores"
        folder.mkdir()
        store = folder / "absent.db"
        with pytest.raises(memory_api.sqlite3.OperationalError):
            memory_api._read_only_connection(str(store)).close()
        assert list(folder.iterdir()) == []

    def test_a_write_through_it_is_refused_and_the_file_is_unchanged(self, tmp_path):
        store = tmp_path / "settled.db"
        setup = memory_api.sqlite3.connect(str(store))
        setup.execute("CREATE TABLE t (x)")
        setup.commit()
        setup.close()
        before = store.read_bytes()
        connection = memory_api._read_only_connection(str(store))
        try:
            with pytest.raises(memory_api.sqlite3.OperationalError, match="readonly"):
                connection.execute("INSERT INTO t VALUES (1)")
        finally:
            connection.close()
        assert store.read_bytes() == before
