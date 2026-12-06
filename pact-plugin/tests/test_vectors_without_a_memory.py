"""
Location: pact-plugin/tests/test_vectors_without_a_memory.py
Summary: A vector row whose memory row is gone (a delete made where the
         vector table could not be opened) is removed by the embedding
         catch-up and is never a search hit, scoped or not; a live
         memory's vector is never removed.
Used by: pytest; a real store with the vector extension, no model.
"""

from __future__ import annotations

import struct

import pytest

from scripts import embedding_catchup, search
from scripts.config import store_scope
from scripts.database import db_connection, ensure_initialized, load_sqlite_vec
from scripts.embeddings import EMBEDDING_DIM

# The arms load the extension themselves (`load_sqlite_vec`), so they need
# both an SQLite that loads extensions and the `sqlite_vec` package.
pytest.importorskip("sqlite_vec", reason="needs the sqlite_vec package")
pytestmark = pytest.mark.skipif(
    not embedding_catchup.SQLITE_EXTENSIONS_ENABLED, reason="needs an SQLite that loads extensions"
)

STAMP = "2026-01-01T00:00:00+00:00"


def _blob(value: float) -> bytes:
    return struct.pack(f"{EMBEDDING_DIM}f", *([value] * EMBEDDING_DIM))


def _add_memory(conn, memory_id, project="p"):
    conn.execute(
        "INSERT INTO memories (id, context, project_id, created_at, updated_at) "
        "VALUES (?, 'some text', ?, ?, ?)",
        (memory_id, project, STAMP, STAMP),
    )


def _store(tmp_path, live, gone):
    """live: {id: value} memories with a vector; gone: {id: (project, value)}
    vectors with no memory row. All live rows are in project p."""
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        load_sqlite_vec(conn)
        for memory_id, value in live.items():
            _add_memory(conn, memory_id)
            conn.execute(
                "INSERT INTO vec_memories (memory_id, project_id, embedding) VALUES (?, 'p', ?)",
                (memory_id, _blob(value)),
            )
        for memory_id, (project, value) in gone.items():
            conn.execute(
                "INSERT INTO vec_memories (memory_id, project_id, embedding) VALUES (?, ?, ?)",
                (memory_id, project, _blob(value)),
            )
        conn.commit()
    return store


def _vectors(store):
    with db_connection(store) as conn:
        load_sqlite_vec(conn)
        return {
            row[0]: bytes(row[1])
            for row in conn.execute("SELECT memory_id, embedding FROM vec_memories")
        }


@pytest.fixture
def catchup(monkeypatch):
    """The catch-up with no RAM gate and a model that must not run."""
    monkeypatch.setattr(embedding_catchup, "get_available_ram_mb", lambda: -1)

    def model(text):
        raise AssertionError("the model ran")

    monkeypatch.setattr(embedding_catchup, "generate_embedding", model)
    return embedding_catchup


def test_the_catchup_removes_a_vector_whose_memory_is_gone(tmp_path, catchup):
    """Nothing is pending and no model runs. RED WHEN the vector of a deleted
    memory is still stored after a pass, or a live vector changed."""
    store = _store(tmp_path, {"live1": 0.9, "live2": 0.1}, {"gone": ("p", 0.5)})
    with store_scope(store):
        result = catchup.embed_pending_memories()
    assert result["failed"] is False, result
    assert _vectors(store) == {"live1": _blob(0.9), "live2": _blob(0.1)}


def test_one_pass_removes_no_more_than_its_limit(tmp_path, catchup):
    gone = {f"gone{index}": ("p", 0.5) for index in range(7)}
    store = _store(tmp_path, {"live": 0.9}, gone)
    with store_scope(store):
        catchup.embed_pending_memories(limit=5)
        after_one = set(_vectors(store))
        catchup.embed_pending_memories(limit=5)
    assert len(after_one - {"live"}) == 2 and "live" in after_one
    assert set(_vectors(store)) == {"live"}


def test_a_pass_for_one_project_leaves_another_projects_vectors(tmp_path, catchup):
    store = _store(tmp_path, {"live": 0.9}, {"mine": ("p", 0.5), "theirs": ("other", 0.5)})
    with store_scope(store):
        catchup.embed_pending_memories(project_id="p")
    assert set(_vectors(store)) == {"live", "theirs"}


def test_a_memory_saved_after_the_scan_keeps_its_vector(tmp_path, catchup, monkeypatch):
    """The scan saw a vector with no memory; the memory row lands before the
    removal. RED WHEN the removal trusts the scan and takes a live vector."""
    store = _store(tmp_path, {"live": 0.9}, {"late": ("p", 0.5)})
    scan = catchup._vectors_without_memory

    def scan_then_save(conn, *args):
        found = scan(conn, *args)
        with db_connection(store) as other:
            _add_memory(other, "late")
            other.commit()
        return found

    monkeypatch.setattr(catchup, "_vectors_without_memory", scan_then_save)
    with store_scope(store):
        catchup.embed_pending_memories()
    assert _vectors(store) == {"live": _blob(0.9), "late": _blob(0.5)}


def test_a_store_that_fails_its_integrity_check_is_not_written(tmp_path, catchup, monkeypatch):
    store = _store(tmp_path, {"live": 0.9}, {"gone": ("p", 0.5)})
    monkeypatch.setattr(catchup, "_store_integrity_fault", lambda: "damaged pages")
    with store_scope(store):
        catchup.embed_pending_memories()
    assert set(_vectors(store)) == {"live", "gone"}


@pytest.fixture
def searched(tmp_path, monkeypatch):
    """Two live memories and, nearest the query, a vector with no memory."""
    store = _store(tmp_path, {"live1": 0.9, "live2": 0.1}, {"gone": ("p", 0.5)})
    monkeypatch.setattr(search, "generate_embedding", lambda text: [0.5] * EMBEDDING_DIM)
    with store_scope(store):
        yield store


@pytest.mark.parametrize("project", [None, "p"])
def test_no_search_returns_an_id_with_no_memory(searched, project):
    """RED WHEN a search, with or without a project, names the deleted memory."""
    with db_connection() as conn:
        by_vector = [hit for hit, _ in search.vector_search(conn, "q", project, 10)]
        boosted = [hit for hit, _ in search.graph_boosted_search(conn, "q", None, project, 10)]
    by_meaning = search.semantic_search("q", project, 10)
    whole = [memory.id for memory in search.graph_enhanced_search("q", None, project, 10)]
    for hits in (by_vector, boosted, by_meaning, whole):
        assert sorted(hits) == ["live1", "live2"], (project, hits)


@pytest.mark.parametrize("project", [None, "p"])
def test_a_vector_with_no_memory_costs_no_result_slot(searched, project):
    """RED WHEN a search limited to one result returns none while a live
    memory matches."""
    with db_connection() as conn:
        by_vector = search.vector_search(conn, "q", project, 1)
    assert len(by_vector) == 1 and by_vector[0][0] in ("live1", "live2")
    assert len(search.semantic_search("q", project, 1)) == 1
    assert len(search.graph_enhanced_search("q", None, project, 1)) == 1
