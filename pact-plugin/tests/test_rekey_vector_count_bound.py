"""
Location: pact-plugin/tests/test_rekey_vector_count_bound.py
Summary: A rekey that cannot open the vector table cannot tell which moved
         memories have a vector, so its pending count is an upper bound and
         the result says so.
Used by: pytest; a real store with the vector extension.
"""

from __future__ import annotations

import struct

import pytest

from scripts import database
from scripts.database import db_connection, ensure_initialized, load_sqlite_vec, rekey_project
from scripts.embeddings import EMBEDDING_DIM

pytestmark = pytest.mark.skipif(
    not database.SQLITE_EXTENSIONS_ENABLED, reason="needs the vector extension"
)
# An extension-capable SQLite without the sqlite-vec package cannot build the
# fixture's vector table either.
pytest.importorskip("sqlite_vec")


@pytest.fixture
def store(tmp_path):
    """Two memories under the old id; only one of them has a vector."""
    path = tmp_path / "store.db"
    with db_connection(path) as conn:
        ensure_initialized(conn)
        load_sqlite_vec(conn)
        for memory_id in ("with_vector", "without_vector"):
            conn.execute(
                "INSERT INTO memories (id, context, project_id, created_at, updated_at) "
                "VALUES (?, 'text', 'old', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
                (memory_id,),
            )
        conn.execute(
            "INSERT INTO vec_memories (memory_id, project_id, embedding) VALUES (?, ?, ?)",
            ("with_vector", "old", struct.pack(f"{EMBEDDING_DIM}f", *([1.0] * EMBEDDING_DIM))),
        )
        conn.commit()
    return path


def test_an_unopened_vector_table_marks_the_pending_count_as_a_bound(store, monkeypatch):
    """RED WHEN the result gives the number of moved memories as the number
    of vectors left behind with nothing saying it was not counted."""
    monkeypatch.setattr(database, "SQLITE_EXTENSIONS_ENABLED", False)
    with db_connection(store) as conn:
        counters = rekey_project(conn, "old", "github.com/own/project", dry_run=False)
    assert (counters["vectors_moved"], counters["vectors_pending"]) == (0, 2)
    assert counters["vectors_unread"] is True


def test_an_opened_vector_table_gives_an_exact_count(store):
    """The memory with no vector is not pending when the table was read."""
    with db_connection(store) as conn:
        counters = rekey_project(conn, "old", "github.com/own/project", dry_run=False)
    assert (counters["vectors_moved"], counters["vectors_pending"]) == (1, 0)
    assert counters["vectors_unread"] is False
