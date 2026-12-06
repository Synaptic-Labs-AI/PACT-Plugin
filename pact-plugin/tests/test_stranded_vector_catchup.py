"""
Location: pact-plugin/tests/test_stranded_vector_catchup.py
Summary: The embedding catch-up repairs a vector left under another project id
         by moving its stored blob (no model run, no batch cap), and a memory
         with no text to embed does not hold up the memories behind it.
Used by: pytest; a real store with the vector extension, no model.
"""

from __future__ import annotations

import struct

import pytest

from scripts import embedding_catchup
from scripts.config import store_scope
from scripts.database import db_connection, ensure_initialized, load_sqlite_vec
from scripts.embeddings import EMBEDDING_DIM

pytestmark = pytest.mark.skipif(
    not embedding_catchup.SQLITE_EXTENSIONS_ENABLED, reason="needs the vector extension"
)


def _blob(seed: float) -> bytes:
    return struct.pack(f"{EMBEDDING_DIM}f", *([seed] * EMBEDDING_DIM))


def _store(tmp_path, memories, vectors):
    """memories: (id, context, project[, other columns]) rows; vectors: (id, project, blob) rows."""
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        load_sqlite_vec(conn)
        for index, (memory_id, context, project, *other) in enumerate(memories):
            stamp = f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}+00:00"
            columns = {
                "id": memory_id, "context": context, "project_id": project,
                "created_at": stamp, "updated_at": stamp, **(other[0] if other else {}),
            }
            conn.execute(
                f"INSERT INTO memories ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' * len(columns))})",
                list(columns.values()),
            )
        for memory_id, project, blob in vectors:
            conn.execute(
                "INSERT INTO vec_memories (memory_id, project_id, embedding) VALUES (?, ?, ?)",
                (memory_id, project, blob),
            )
        conn.commit()
    return store


def _vectors(store):
    with db_connection(store) as conn:
        load_sqlite_vec(conn)
        return {
            row[0]: (row[1], bytes(row[2]))
            for row in conn.execute("SELECT memory_id, project_id, embedding FROM vec_memories")
        }


@pytest.fixture
def no_ram_gate(monkeypatch):
    monkeypatch.setattr(embedding_catchup, "get_available_ram_mb", lambda: -1)


def test_stranded_vectors_move_by_their_blob_with_no_model_and_no_cap(tmp_path, monkeypatch, no_ram_gate):
    """25 memories filed under one id whose vectors stayed under another: one
    pass moves all 25 with the stored blob. RED WHEN the catch-up re-embeds
    them (the model runs) or stops at its batch size."""
    ids = [f"m{index:02d}" for index in range(25)]
    store = _store(
        tmp_path,
        [(memory_id, f"text {memory_id}", "new") for memory_id in ids],
        [(memory_id, "old", _blob(index + 1.0)) for index, memory_id in enumerate(ids)],
    )

    def model(text):
        raise AssertionError("the model ran for a memory whose vector is stored")

    monkeypatch.setattr(embedding_catchup, "generate_embedding", model)
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories(limit=20)
    assert result["failed"] is False, result
    assert _vectors(store) == {
        memory_id: ("new", _blob(index + 1.0)) for index, memory_id in enumerate(ids)
    }


def test_a_stranded_vector_outside_the_asked_project_stays(tmp_path, monkeypatch, no_ram_gate):
    """A catch-up for one project moves only that project's memories' vectors."""
    store = _store(
        tmp_path,
        [("a", "text a", "new"), ("b", "text b", "other")],
        [("a", "old", _blob(1.0)), ("b", "old", _blob(2.0))],
    )
    monkeypatch.setattr(embedding_catchup, "generate_embedding", lambda text: None)
    with store_scope(store):
        embedding_catchup.embed_pending_memories(project_id="new")
    assert _vectors(store) == {"a": ("new", _blob(1.0)), "b": ("old", _blob(2.0))}


def test_a_memory_with_no_text_does_not_block_the_ones_behind_it(tmp_path, monkeypatch, no_ram_gate):
    """The two oldest memories have nothing to embed. RED WHEN the catch-up
    stops at one and the later memory never gets its vector."""
    store = _store(tmp_path, [("empty", None, "p"), ("blank", "", "p"), ("later", "some text", "p")], [])
    monkeypatch.setattr(embedding_catchup, "generate_embedding", lambda text: [0.5] * EMBEDDING_DIM)
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories()
        pending = list(embedding_catchup.get_unembedded_memories())
    assert (result["processed"], result["failed"]) == (1, False), result
    assert set(_vectors(store)) == {"later"}
    assert pending == []


def test_a_store_without_the_migrated_columns_still_answers(tmp_path):
    """A read runs no migration, so the pending query names only the columns
    the store has. RED WHEN it names a column an older store lacks and the
    query fails."""
    store = _store(tmp_path, [("a", "text", "p"), ("empty", "", "p")], [])
    with db_connection(store) as conn:
        for column in ("reasoning_chains", "agreements_reached", "disagreements_resolved"):
            conn.execute(f"ALTER TABLE memories DROP COLUMN {column}")
        conn.commit()
    with store_scope(store):
        pending = embedding_catchup.get_unembedded_memories()
    assert (pending.reason, list(pending)) == (embedding_catchup.UnembeddedResult.ANSWERED, ["a"])


@pytest.mark.parametrize("stored", [
    {"lessons_learned": "{}"},
    {"lessons_learned": '""'},
    {"lessons_learned": "[null]"},
    {"lessons_learned": "[null, null]"},
    {"active_tasks": "[null]", "reasoning_chains": "{}"},
])
def test_a_list_column_that_yields_no_text_does_not_block_the_ones_behind_it(
    tmp_path, monkeypatch, no_ram_gate, stored
):
    """The oldest memory stores something in a list column that the embedder
    reads as no text at all. RED WHEN the catch-up stops at it and the later
    memory never gets its vector."""
    store = _store(tmp_path, [("odd", None, "p", stored), ("later", "some text", "p")], [])
    monkeypatch.setattr(embedding_catchup, "generate_embedding", lambda text: [0.5] * EMBEDDING_DIM)
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories()
    assert (result["processed"], result["failed"]) == (1, False), result
    assert set(_vectors(store)) == {"later"}


def test_more_text_less_memories_than_one_batch_do_not_starve_the_rest(
    tmp_path, monkeypatch, no_ram_gate
):
    """A full batch of memories with nothing to embed sits ahead of one with
    text. RED WHEN a pass only ever looks at that first batch."""
    odd = [(f"odd{index:02d}", None, "p", {"lessons_learned": "[null, null]"}) for index in range(5)]
    store = _store(tmp_path, odd + [("later", "some text", "p")], [])
    monkeypatch.setattr(embedding_catchup, "generate_embedding", lambda text: [0.5] * EMBEDDING_DIM)
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories(limit=5)
    assert (result["processed"], result["failed"]) == (1, False), result
    assert set(_vectors(store)) == {"later"}


def test_the_model_runs_at_most_limit_times_past_text_less_memories(tmp_path, monkeypatch, no_ram_gate):
    """40 pending memories, the 3 oldest with nothing to embed, and a limit of
    5. RED WHEN each wider batch embeds another batch of new memories, so the
    pass runs the model for more than `limit` memories."""
    rows = [(f"e{index}", None, "p", {"lessons_learned": "{}"}) for index in range(3)]
    rows += [(f"m{index:02d}", f"text {index}", "p") for index in range(40)]
    store = _store(tmp_path, rows, [])
    calls = []

    def model(text):
        calls.append(text)
        return [0.5] * EMBEDDING_DIM

    monkeypatch.setattr(embedding_catchup, "generate_embedding", model)
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories(limit=5)
    assert (result["processed"], result["failed"], len(calls)) == (5, False, 5), (result, len(calls))
    assert set(_vectors(store)) == {f"m{index:02d}" for index in range(5)}


def test_stranded_vectors_move_when_ram_is_low(tmp_path, monkeypatch):
    """The move runs no model, so the low-RAM gate (which exists for the
    model) does not postpone it. RED WHEN the pass returns at the gate with
    the vector still under the old id."""
    store = _store(tmp_path, [("a", "text a", "new")], [("a", "old", _blob(1.0))])

    def model(text):
        raise AssertionError("the model ran below the RAM floor")

    monkeypatch.setattr(embedding_catchup, "get_available_ram_mb", lambda: 1.0)
    monkeypatch.setattr(embedding_catchup, "generate_embedding", model)
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories()
    assert result["skipped_ram"] is True and result["processed"] == 0, result
    assert _vectors(store) == {"a": ("new", _blob(1.0))}


def test_a_store_with_no_vector_table_is_not_asked_for_its_vectors(tmp_path, monkeypatch, caplog):
    """The model-free housekeeping runs on every pass. With no vector table
    there is nothing to move or remove. RED WHEN either step queries the
    absent table (the error is swallowed, so it shows only as a debug line)."""
    import logging

    store = _store(tmp_path, [("a", "text a", "new")], [])
    with db_connection(store) as conn:
        load_sqlite_vec(conn)  # dropping a vec0 table needs its module
        conn.execute("DROP TABLE vec_memories")
        conn.commit()
    monkeypatch.setattr(embedding_catchup, "get_available_ram_mb", lambda: 1.0)
    with caplog.at_level(logging.DEBUG, logger=embedding_catchup.logger.name), store_scope(store):
        result = embedding_catchup.embed_pending_memories()
    assert result["skipped_ram"] is True, result  # control: the pass ran to the gate
    messages = [record.getMessage() for record in caplog.records]
    assert any("Skipping embedding catch-up" in message for message in messages), messages  # control: debug lines are captured
    assert not [message for message in messages if "vec_memories" in message], messages


def test_a_stranded_vector_in_a_store_that_fails_its_check_is_not_moved(tmp_path, monkeypatch, no_ram_gate):
    """The move is a write, so it is held to the integrity check as every
    other catch-up write is."""
    store = _store(tmp_path, [("a", "text a", "new")], [("a", "old", _blob(1.0))])
    monkeypatch.setattr(embedding_catchup, "_store_integrity_fault", lambda: "the store failed its check")
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories()
    assert result["failed"] is True and "failed its check" in result["error"], result
    assert _vectors(store) == {"a": ("old", _blob(1.0))}


def test_a_pending_query_that_fails_after_a_move_is_not_reported_as_no_work(
    tmp_path, monkeypatch, no_ram_gate
):
    """A stranded vector is moved, then the pending question is asked and
    cannot be answered. RED WHEN that empty answer is read as "nothing to
    do" and the result carries no reason."""
    store = _store(
        tmp_path,
        [("moved", "text a", "new"), ("pending", "text b", "new")],
        [("moved", "old", _blob(1.0))],
    )
    asked = []

    def pending(**kwargs):
        asked.append(kwargs)
        return embedding_catchup.UnembeddedResult(
            reason=embedding_catchup.UnembeddedResult.QUERY_FAILED
        )

    monkeypatch.setattr(embedding_catchup, "get_unembedded_memories", pending)
    monkeypatch.setattr(embedding_catchup, "generate_embedding", lambda text: [0.5] * EMBEDDING_DIM)
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories()
    assert len(asked) == 1, asked  # the move comes first, so the question is asked once
    assert result["unembedded_unknown"] == embedding_catchup.UnembeddedResult.QUERY_FAILED, result
    assert _vectors(store)["moved"][0] == "new"



def test_a_wider_query_that_fails_is_not_reported_as_no_work(tmp_path, monkeypatch, no_ram_gate):
    """A full batch of memories with nothing to embed, then the wider
    question behind them cannot be answered. RED WHEN that empty answer ends
    the pass with no reason, as if nothing were pending."""
    rows = [(f"e{index}", None, "p", {"lessons_learned": "{}"}) for index in range(3)]
    rows += [("behind", "text", "p")]
    store = _store(tmp_path, rows, [])
    real, asked = embedding_catchup.get_unembedded_memories, []

    def pending(**kwargs):
        asked.append(kwargs)
        if len(asked) == 1:
            return real(**kwargs)
        return embedding_catchup.UnembeddedResult(
            reason=embedding_catchup.UnembeddedResult.QUERY_FAILED
        )

    monkeypatch.setattr(embedding_catchup, "get_unembedded_memories", pending)
    monkeypatch.setattr(embedding_catchup, "generate_embedding", lambda text: [0.5] * EMBEDDING_DIM)
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories(limit=3)
    assert [call["limit"] for call in asked] == [3, 6], asked  # control: the wider question was asked
    assert result["unembedded_unknown"] == embedding_catchup.UnembeddedResult.QUERY_FAILED, result
    assert (result["processed"], result["failed"]) == (0, False), result

def test_a_failing_model_still_stops_the_pass_at_the_first_memory(tmp_path, monkeypatch, no_ram_gate):
    """A memory WITH text whose embedding fails is a fault, not a memory to
    step over. RED WHEN the pass goes on to run the model for the next one."""
    store = _store(tmp_path, [("a", "text a", "p"), ("b", "text b", "p")], [])
    asked = []
    monkeypatch.setattr(embedding_catchup, "generate_embedding", lambda text: asked.append(text))
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories()
    assert (result["processed"], result["failed"], len(asked)) == (0, True, 1), (result, asked)


@pytest.mark.parametrize("column", ["context", "goal"])
def test_a_whitespace_only_context_or_goal_is_not_text(tmp_path, monkeypatch, no_ram_gate, column):
    """RED WHEN a memory holding only spaces, tabs and line ends is listed as
    pending or handed to the model."""
    blank = {column: " \t\r\n "}
    store = _store(tmp_path, [("blank", None, "p", blank), ("later", "some text", "p")], [])
    asked = []

    def model(text):
        asked.append(text)
        return [0.5] * EMBEDDING_DIM

    monkeypatch.setattr(embedding_catchup, "generate_embedding", model)
    with store_scope(store):
        pending = list(embedding_catchup.get_unembedded_memories())
        embedding_catchup.embed_pending_memories()
    assert pending == ["later"]
    assert asked == ["Context: some text"]


def test_only_text_less_memories_report_a_clean_pass(tmp_path, monkeypatch, no_ram_gate):
    """Nothing but memories with no text is outstanding. RED WHEN the pass
    reports a failure or an unanswered question, which a caller would turn
    into a notice that can never clear."""
    store = _store(tmp_path, [("odd", None, "p", {"lessons_learned": "[null, null]"})], [])
    monkeypatch.setattr(embedding_catchup, "generate_embedding", lambda text: [0.5] * EMBEDDING_DIM)
    with store_scope(store):
        result = embedding_catchup.embed_pending_memories()
    assert result == {
        "processed": 0, "failed": False, "skipped_ram": False, "error": None,
        "unembedded_unknown": None,
    }
