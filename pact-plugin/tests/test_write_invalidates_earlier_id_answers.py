"""
Location: pact-plugin/tests/test_write_invalidates_earlier_id_answers.py
Summary: An in-process write drops every answer a read holds about the store:
the read scopes, the earlier-id answers, the unplaced-origin answers, the
bucket census and the case-variant buckets. Each writing verb does it, and a
read repeated because the store moved under it drops that store's part.
Used by: the test suite; no production code imports it.
"""

import pytest
from scripts import memory_api
from scripts.memory_api import PACTMemory

# The module names of the tables production keeps in its one list
# (`_held_answers`). The write invalidation, the detection pass's end and a
# repeated read each iterate that list; the arms below seed each table by
# name and check each of the three drops it, so a drop that went back to a
# list of its own, and missed a table, fails for that table.
_HELD_ANSWERS = sorted(
    name for name, value in vars(memory_api).items()
    if any(value is table for table in memory_api._held_answers())
)


def test_the_held_answers_are_the_module_s_read_caches():
    """Control: the list holds real module tables, the five a read fills.
    RED WHEN the list is emptied or holds something that is no table."""
    assert len(memory_api._held_answers()) >= 5
    assert len(_HELD_ANSWERS) == len(memory_api._held_answers())  # each table has one module name
    assert all(isinstance(table, dict) for table in memory_api._held_answers())
    assert {"_LEGACY_SCOPE_CACHE", "_CASE_VARIANT_IDS"} <= set(_HELD_ANSWERS)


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


_STORE, _OTHER_STORE = "/stores/this.db", "/stores/other.db"
# Each way a held table keys an answer by its store, and the keys a drop for
# one store must leave: another store's, and the one that names no store.
_KEYS_OF_THE_STORE = [(_STORE, 1), ("verdict", _STORE, 1), ("earlier", _STORE, 1)]
_KEYS_KEPT = [(_OTHER_STORE, 1), ("verdict", _OTHER_STORE, 1), ("recorded_dirs",)]


@pytest.mark.parametrize("held", _HELD_ANSWERS)
def test_a_read_repeated_for_a_moved_store_drops_each_held_answer_of_that_store(monkeypatch, held):
    """The store's stamp differs before and after the first attempt, so the
    read is repeated; what the first attempt held about that store must not
    answer the repeat. RED WHEN the repeat leaves one table's answers of the
    moved store, or drops another store's."""
    table = dict.fromkeys(_KEYS_OF_THE_STORE + _KEYS_KEPT, "an answer of the moved read")
    monkeypatch.setattr(memory_api, held, table)
    stamps = iter([(1, 1, 1, False), (2, 2, 2, False)])
    monkeypatch.setattr(memory_api, "_store_stamp", lambda store: next(stamps))
    seen = []

    def read():
        seen.append(sorted(getattr(memory_api, held), key=str))
        return len(seen)

    assert memory_api._stable_read_only(_STORE, read) == 2  # control: the read was repeated
    assert len(seen[0]) == len(_KEYS_OF_THE_STORE + _KEYS_KEPT)  # control: the first attempt saw them all
    assert seen[1] == sorted(_KEYS_KEPT, key=str)
