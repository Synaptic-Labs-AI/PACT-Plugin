"""
Location: pact-plugin/tests/test_catchup_without_vector_table.py
Summary: A catch-up on a store whose vector table cannot be created reports
`vector_table_missing` and runs no embedding, instead of running the model
for every memory and failing on the first insert.
Used by: the test suite; no production code imports it.
"""

from scripts import database, embedding_catchup
from scripts.config import store_scope
from scripts.database import db_connection, ensure_initialized

STAMP = "2026-01-01T00:00:00+00:00"


def _store(tmp_path):
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        conn.execute("DROP TABLE IF EXISTS vec_memories")
        conn.execute(
            "INSERT INTO memories (id, context, project_id, created_at, updated_at) "
            "VALUES ('a', 'c', 'p', ?, ?)",
            (STAMP, STAMP),
        )
        conn.commit()
    return store


def test_no_model_runs_when_the_vector_table_cannot_be_made(tmp_path, monkeypatch):
    """RED WHEN the sweep embeds with no vector table it can create."""
    store = _store(tmp_path)
    monkeypatch.setattr(database, "_init_vector_table", lambda conn: False)
    monkeypatch.setattr(embedding_catchup, "SQLITE_EXTENSIONS_ENABLED", True)
    monkeypatch.setattr(embedding_catchup, "get_available_ram_mb", lambda: -1)
    monkeypatch.setattr(embedding_catchup, "_store_integrity_fault", lambda: None)
    embedded = []
    monkeypatch.setattr(embedding_catchup, "embed_single_memory", lambda mid: embedded.append(mid) or False)
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories()
    assert embedded == []
    assert result["unembedded_unknown"] == embedding_catchup.UnembeddedResult.NO_VECTOR_TABLE, result
    assert result["failed"] is False, result


def test_control_a_vector_table_that_can_be_made_lets_the_sweep_embed(tmp_path, monkeypatch):
    store = _store(tmp_path)

    def create(conn):
        conn.execute("CREATE TABLE vec_memories (memory_id TEXT, project_id TEXT)")
        return True

    monkeypatch.setattr(database, "_init_vector_table", create)
    monkeypatch.setattr(embedding_catchup, "SQLITE_EXTENSIONS_ENABLED", True)
    monkeypatch.setattr(embedding_catchup, "get_available_ram_mb", lambda: -1)
    monkeypatch.setattr(embedding_catchup, "_store_integrity_fault", lambda: None)
    embedded = []
    monkeypatch.setattr(embedding_catchup, "embed_single_memory", lambda mid: embedded.append(mid) or True)
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories()
    assert embedded == ["a"], result
    assert result["unembedded_unknown"] is None, result
