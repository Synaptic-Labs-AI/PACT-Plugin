"""
Location: pact-plugin/tests/test_write_invalidates_earlier_id_answers.py
Summary: An in-process write drops the earlier-id answers as well as the
read scopes.
Used by: the test suite; no production code imports it.
"""

from scripts import memory_api


def test_a_write_drops_the_earlier_id_answers(monkeypatch):
    """RED WHEN the write invalidation leaves _EARLIER_CANONICAL."""
    monkeypatch.setattr(memory_api, "_EARLIER_CANONICAL", {("earlier", "s", 1, "/r", "x"): {"old": None}})
    monkeypatch.setattr(memory_api, "_LEGACY_SCOPE_CACHE", {("s",): ((), {}, None)})
    memory_api._invalidate_legacy_scope_cache()
    assert memory_api._EARLIER_CANONICAL == {}
    assert memory_api._LEGACY_SCOPE_CACHE == {}
