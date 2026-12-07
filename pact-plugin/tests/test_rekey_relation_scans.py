"""rekey_project's per-file relation statements stay index lookups, and the
rows a move leaves are the rows it left before they did.

Catches a relation statement that scans the whole relation table, or drives
a subquery over every file row, once per moved file: a move of a few
thousand file rows then holds the store's write lock for seconds.
"""

from __future__ import annotations

import pytest

from scripts.config import read_only_scope
from scripts.database import db_connection, ensure_initialized, rekey_project, sqlite3

TS = "2026-01-01T00:00:00+00:00"
TARGET = "github.com/o/new"


def _store(path):
    """Bucket 'old' with files a, b, c; the target bucket already holds a and
    b (they merge) and x (it does not). Relations cover a chain, a self edge,
    orphans at either end, a pre-existing target edge and an edge into a
    moved row from a row that stays."""
    with db_connection(path) as conn:
        ensure_initialized(conn)
        files = [
            ("old-a", "/r/a.py", "old"), ("old-b", "/r/b.py", "old"), ("old-c", "/r/c.py", "old"),
            ("new-a", "/r/a.py", TARGET), ("new-b", "/r/b.py", TARGET), ("new-x", "/r/x.py", TARGET),
        ]
        conn.executemany("INSERT INTO files (id, path, project_id) VALUES (?, ?, ?)", files)
        memories = [("m1", "old"), ("m2", "old"), ("m3", TARGET)]
        conn.executemany(
            "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
            "VALUES (?, 'c', ?, 's', ?, ?)",
            [(mid, bucket, TS, TS) for mid, bucket in memories],
        )
        conn.executemany(
            "INSERT INTO memory_files (memory_id, file_id) VALUES (?, ?)",
            [("m1", "old-a"), ("m1", "old-b"), ("m2", "old-b"), ("m2", "old-c"), ("m3", "new-a")],
        )
        # The orphan edges name a file row that does not exist, as an older
        # store can hold; the key check is off only while they are written.
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.executemany(
            "INSERT INTO file_relations (source_file, target_file, relationship) VALUES (?, ?, ?)",
            [
                ("old-a", "old-b", "imports"), ("old-b", "old-c", "imports"),
                ("old-c", "old-a", "tests"), ("old-a", "old-a", "self"),
                ("old-a", "ghost", "imports"), ("ghost", "old-b", "imports"),
                ("new-a", "new-b", "imports"), ("new-x", "old-a", "imports"),
            ],
        )
        conn.commit()


def _relations(path):
    """Every relation, each end named (path, bucket), or its raw id when no
    file row has it."""
    conn = sqlite3.connect(path)
    try:
        where = {fid: (p, b) for fid, p, b in conn.execute("SELECT id, path, project_id FROM files")}
        return sorted(
            (repr(where.get(s, s)), repr(where.get(t, t)), r)
            for s, t, r in conn.execute("SELECT source_file, target_file, relationship FROM file_relations")
        )
    finally:
        conn.close()


def _move(path, memory_ids, statements=None):
    conn = sqlite3.connect(path)
    conn.isolation_level = None
    if statements is not None:
        conn.set_trace_callback(statements.append)
    try:
        return rekey_project(conn, "old", TARGET, dry_run=False, memory_ids=memory_ids)
    finally:
        conn.close()


_A, _B, _C, _X = (repr((f"/r/{n}.py", TARGET)) for n in "abcx")
_OLD_B, _OLD_C = (repr((f"/r/{n}.py", "old")) for n in "bc")

# The rows each move left before its relation statements were rewritten,
# recorded from that code on this fixture. A whole move drops both orphan
# edges; moving m1 alone leaves b and c (m2 still links them) and the orphan
# edge into b with them.
RELATIONS_AFTER = {
    None: [
        (_A, _A, "self"), (_A, _B, "imports"), (_B, _C, "imports"),
        (_C, _A, "tests"), (_X, _A, "imports"),
    ],
    ("m1",): [
        ("'ghost'", _OLD_B, "imports"), (_A, _A, "self"), (_A, _B, "imports"),
        (_OLD_B, _OLD_C, "imports"), (_OLD_C, _A, "tests"), (_X, _A, "imports"),
    ],
}


@pytest.mark.parametrize("memory_ids", [None, ["m1"]], ids=["whole bucket", "one memory"])
def test_no_per_file_relation_statement_scans_or_drives_every_file(tmp_path, memory_ids):
    store = tmp_path / "store.db"
    _store(store)
    statements: list = []
    _move(store, memory_ids, statements)
    checked = [s for s in statements if "file_relations" in s and " WHERE " in s.upper()]
    assert checked, statements  # control: the move ran its per-file relation statements
    conn = sqlite3.connect(store)
    try:
        offenders = {}
        for sql in checked:
            detail = [row[-1] for row in conn.execute("EXPLAIN QUERY PLAN " + sql)]
            if any("SCAN file_relations" in d or "FOR IN-OPERATOR" in d for d in detail):
                offenders[sql] = detail
    finally:
        conn.close()
    assert offenders == {}, offenders


def test_a_store_made_before_the_target_index_gains_it(tmp_path):
    store = tmp_path / "store.db"
    _store(store)
    with db_connection(store) as conn:
        conn.execute("DROP INDEX idx_file_relations_target")
        conn.commit()
        assert conn.execute(  # control: the store now lacks it
            "SELECT 1 FROM sqlite_master WHERE name = 'idx_file_relations_target'"
        ).fetchone() is None
        ensure_initialized(conn)
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'idx_file_relations_target'"
        ).fetchone() is not None


def _drop_target_index(path):
    conn = sqlite3.connect(path)
    try:
        conn.execute("DROP INDEX idx_file_relations_target")
        conn.commit()
    finally:
        conn.close()


def _has_target_index(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'idx_file_relations_target'"
        ).fetchone() is not None
    finally:
        conn.close()


def test_a_move_on_a_store_without_the_target_index_creates_it_first(tmp_path):
    """A store made before the index, never written since, is moved with the
    index in place: it is created before the first relation statement."""
    store = tmp_path / "store.db"
    _store(store)
    _drop_target_index(store)
    assert not _has_target_index(store)  # control: the store lacks it
    statements: list = []
    _move(store, None, statements)
    created = next(
        i for i, s in enumerate(statements) if "idx_file_relations_target" in s
    )
    first_relation = next(i for i, s in enumerate(statements) if "file_relations" in s
                          and "idx_file_relations_target" not in s
                          and "sqlite_master" not in s)
    assert created < first_relation, statements
    assert _has_target_index(store)


def test_a_dry_run_and_a_read_leave_a_store_without_the_index_unchanged(tmp_path):
    store = tmp_path / "store.db"
    _store(store)
    _drop_target_index(store)
    conn = sqlite3.connect(store)
    conn.isolation_level = None
    try:
        rekey_project(conn, "old", TARGET, dry_run=True)
    finally:
        conn.close()
    assert not _has_target_index(store)
    with read_only_scope(), db_connection(store) as conn:
        ensure_initialized(conn)
    assert not _has_target_index(store)


def test_a_store_without_file_relations_is_initialised_without_the_index(tmp_path):
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        conn.execute("DROP TABLE file_relations")
        conn.commit()
        ensure_initialized(conn)  # control: raised before the index was guarded
    assert not _has_target_index(store)


@pytest.mark.parametrize("memory_ids", [None, ("m1",)], ids=["whole bucket", "one memory"])
def test_the_relation_rows_a_move_leaves_are_unchanged(tmp_path, memory_ids):
    store = tmp_path / "store.db"
    _store(store)
    _move(store, list(memory_ids) if memory_ids else None)
    assert _relations(store) == sorted(RELATIONS_AFTER[memory_ids])
