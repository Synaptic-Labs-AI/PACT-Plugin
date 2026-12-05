"""
Location: pact-plugin/tests/test_write_invalidates_earlier_id_answers.py
Summary: An in-process write drops every answer a read holds about the store:
the read scopes, the earlier-id answers, the unplaced-origin answers, the
bucket census and the case-variant buckets. Each writing verb does it.
Used by: the test suite; no production code imports it.
"""

import pytest
from scripts import memory_api
from scripts.memory_api import PACTMemory

_HELD_ANSWERS = (
    "_LEGACY_SCOPE_CACHE", "_EARLIER_CANONICAL", "_UNPLACED_ORIGIN",
    "_BUCKET_CENSUS_CACHE", "_CASE_VARIANT_IDS",
)


@pytest.mark.parametrize("held", _HELD_ANSWERS)
def test_the_invalidation_drops_each_held_answer(monkeypatch, held):
    """RED WHEN the write invalidation leaves one of the held answers."""
    monkeypatch.setattr(memory_api, held, {("key",): "an answer from before the write"})
    memory_api._invalidate_legacy_scope_cache()
    assert getattr(memory_api, held) == {}


def test_every_cache_a_detection_pass_clears_is_dropped_by_a_write(monkeypatch):
    """The pass's end and a write drop the same answers, so one added to the
    pass is added here."""
    for held in _HELD_ANSWERS:
        monkeypatch.setattr(memory_api, held, {("key",): "held"})
    with memory_api.detection_pass():
        pass
    assert {held: getattr(memory_api, held) for held in _HELD_ANSWERS} == {
        held: {} for held in _HELD_ANSWERS
    }


@pytest.mark.parametrize("verb", ["save", "update", "delete"])
def test_each_writing_verb_drops_the_held_answers(tmp_path, monkeypatch, verb):
    memory = PACTMemory(
        session_id="s", project_id="example.com/acme/widget", db_path=tmp_path / "memory.db"
    )
    saved = memory.save({"context": "first"})
    for held in _HELD_ANSWERS:
        monkeypatch.setattr(memory_api, held, {("key",): "an answer from before the write"})
    if verb == "save":
        memory.save({"context": "second"})
    elif verb == "update":
        assert memory.update(saved, {"context": "changed"}) == saved
    else:
        assert memory.delete(saved) == saved
    assert {held: getattr(memory_api, held) for held in _HELD_ANSWERS} == {
        held: {} for held in _HELD_ANSWERS
    }
