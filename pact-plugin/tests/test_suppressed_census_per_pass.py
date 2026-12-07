"""
Location: pact-plugin/tests/test_suppressed_census_per_pass.py
Summary: The suppressed-bucket count reads the store's bucket census once per
detection pass while the store is unchanged, and again after a write or
outside a pass.
Used by: the test suite; no production code imports it.
"""

from scripts import memory_api
from scripts.memory_api import detection_pass
from scripts.database import db_connection, ensure_initialized


def test_one_census_per_pass_for_an_unchanged_store(tmp_path, monkeypatch):
    """RED WHEN every read in the pass recounts the store, or a write in the
    pass is not counted."""
    store = tmp_path / "m.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
    calls = []
    real = memory_api.read_project_bucket_census

    def counting(path):
        calls.append(path)
        return real(path)

    monkeypatch.setattr(memory_api, "read_project_bucket_census", counting)
    with detection_pass():
        assert memory_api._suppressed_bucket_rows(str(store), "sub") == 0
        assert memory_api._suppressed_bucket_rows(str(store), "sub") == 0
        assert len(calls) == 1, calls
        with db_connection(store) as conn:
            conn.execute(
                "INSERT INTO memories (id, project_id, context, created_at, updated_at)"
                " VALUES ('a' || hex(randomblob(15)), 'sub', 'c', datetime('now'), datetime('now'))"
            )
            conn.commit()
        assert memory_api._suppressed_bucket_rows(str(store), "sub") == 1
        assert len(calls) == 2, calls
    assert memory_api._BUCKET_CENSUS_CACHE == {}, "the pass ended and kept its census"
    memory_api._suppressed_bucket_rows(str(store), "sub")
    memory_api._suppressed_bucket_rows(str(store), "sub")
    assert len(calls) == 4, calls
