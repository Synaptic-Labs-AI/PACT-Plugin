"""
Location: pact-plugin/tests/test_catchup_status_text.py
Summary: A catch-up that finds no vector table it can use says so, rather
than claiming it could not query the table.
Used by: the test suite; no production code imports it.
"""

from scripts import embedding_catchup, memory_init


def _status(monkeypatch, tmp_path, unknown):
    monkeypatch.setattr(memory_init, "_get_embedding_attempted_path", lambda: tmp_path / "marker")
    monkeypatch.setattr(
        embedding_catchup, "embed_pending_memories",
        lambda limit=20: {"processed": 0, "failed": False, "unembedded_unknown": unknown},
    )
    return memory_init.maybe_embed_pending()


def test_a_missing_vector_table_is_named(tmp_path, monkeypatch):
    """RED WHEN the status says the table could not be queried."""
    result = _status(monkeypatch, tmp_path, embedding_catchup.UnembeddedResult.NO_VECTOR_TABLE)
    assert result["status"] == "degraded", result
    assert "no vector table" in result["message"], result
    assert "could not query" not in result["message"], result


def test_control_a_failed_query_still_says_unknown(tmp_path, monkeypatch):
    result = _status(monkeypatch, tmp_path, embedding_catchup.UnembeddedResult.QUERY_FAILED)
    assert result["status"] == "error" and "UNKNOWN" in result["message"], result
