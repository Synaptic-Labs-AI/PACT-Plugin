"""
Location: pact-plugin/tests/test_read_catchup_per_scope.py
Summary: A process's first memory call can be a read with an empty
catch-up scope (a `get` by full id); a later read with its own scope still
runs that scope's catch-up once, instead of taking the initialized fast
path and embedding nothing.
Used by: the test suite; no production code imports it.
"""

import pytest

from scripts import memory_init
from scripts.config import catchup_projects, catchup_projects_bound, read_only_scope


@pytest.fixture
def init(monkeypatch, tmp_path):
    monkeypatch.setenv("PACT_TEST_MEMORY_DIR", str(tmp_path))
    memory_init.reset_initialization()
    swept = []
    monkeypatch.setattr(memory_init, "check_and_install_dependencies", lambda: {})
    monkeypatch.setattr(memory_init, "maybe_migrate_embeddings", lambda: {"status": "ok", "message": None})
    monkeypatch.setattr(memory_init, "_read_can_catch_up", lambda: True)
    monkeypatch.setattr(
        memory_init, "maybe_embed_pending",
        lambda: swept.append(catchup_projects_bound()) or {"status": "ok", "message": None},
    )
    yield swept
    memory_init.reset_initialization()


def test_a_postponed_read_scope_is_not_probed_again(init, monkeypatch):
    """A read whose catch-up cannot run here (no usable vector table) records
    that outcome, so a later read of the same scope does not repeat the
    probe. RED WHEN every read probes again."""
    probes = []
    monkeypatch.setattr(memory_init, "_read_can_catch_up", lambda: probes.append(1) or False)
    for _ in range(3):
        with read_only_scope(), catchup_projects(("github.com/o/r",)):
            memory_init.ensure_memory_ready()
    assert len(probes) == 1, probes
    assert init == []


def test_a_scoped_read_after_an_empty_scope_still_catches_up(init):
    """RED WHEN the first, empty-scope read's initialization makes every later
    read take the fast path."""
    swept = init
    with read_only_scope(), catchup_projects(()):
        memory_init.ensure_memory_ready()
    with read_only_scope(), catchup_projects(("github.com/o/r",)):
        memory_init.ensure_memory_ready()
    with read_only_scope(), catchup_projects(("github.com/o/r",)):
        memory_init.ensure_memory_ready()
    assert swept == [(), ("github.com/o/r",)], swept


def test_a_none_scope_binds_the_empty_scope():
    """RED WHEN None raises TypeError or binds "unbound" (None), which would
    read as no limit on the catch-up."""
    with catchup_projects(None):
        assert catchup_projects_bound() == ()
    assert catchup_projects_bound() is None


@pytest.mark.parametrize("has_table", [True, False])
def test_a_vector_extension_that_will_not_load(monkeypatch, tmp_path, has_table):
    """sqlite-vec installed but failing to load: with a vector table the read
    runs its catch-up, whose query reports the failure, instead of reading as
    a postponement; with none it is postponed. RED WHEN a load failure always
    postpones."""
    pytest.importorskip("sqlite_vec")
    from scripts import database
    from scripts.database import sqlite3

    store = tmp_path / "memory.db"
    conn = sqlite3.connect(str(store))
    if has_table:
        conn.execute("CREATE TABLE vec_memories (memory_id TEXT)")
    conn.commit()
    conn.close()

    def refuse(_conn):
        raise sqlite3.OperationalError("not authorized")

    monkeypatch.setattr(database, "get_connection", lambda: sqlite3.connect(str(store)))
    monkeypatch.setattr(database, "load_sqlite_vec", refuse)
    assert memory_init._read_can_catch_up() is has_table


@pytest.mark.parametrize("scope, bound", [
    (["b", None, "a", "b", ""], ("a", "b")),
    (("a", "b"), ("a", "b")),
    (["b", "a"], ("a", "b")),
    ("a", ("a",)),
])
def test_a_scope_binds_its_normalised_ids_in_one_order(scope, bound):
    """RED WHEN a None element or another order or a repeat reaches the
    bound scope, which keys the read's catch-up record."""
    with catchup_projects(scope):
        assert catchup_projects_bound() == bound


def test_a_bytes_scope_is_refused():
    with pytest.raises(ValueError):
        with catchup_projects(b"abc"):
            pass


def _real_sweep(monkeypatch, tmp_path, session=None):
    """The real `maybe_embed_pending` with its markers under `tmp_path` and
    the embedding pass replaced by a recorder."""
    from scripts import embedding_catchup

    markers = tmp_path / "markers"
    markers.mkdir()
    monkeypatch.setattr(memory_init, "_MARKER_DIR", markers)
    monkeypatch.setattr(memory_init, "get_session_id_from_context_file", lambda: session)
    passes = []
    monkeypatch.setattr(
        embedding_catchup, "embed_pending_memories",
        lambda limit=20: passes.append(catchup_projects_bound()) or {"processed": 0},
    )
    return markers, passes


def test_a_skipped_read_catch_up_keeps_the_sweeps_real_outcome(init, monkeypatch):
    """A write's sweep could not look; a read in the same process then skips
    because the session's sweep already ran. RED WHEN that skip replaces the
    outcome a status reader is given."""
    failed = {"status": "error", "message": "could not look", "unembedded_unknown": "query_failed"}
    monkeypatch.setattr(memory_init, "maybe_embed_pending", lambda: failed)
    memory_init.ensure_memory_ready()
    assert memory_init.get_embedding_catchup_status() == failed
    monkeypatch.setattr(
        memory_init, "maybe_embed_pending",
        lambda: {"status": "skipped", "message": "Already attempted this session"},
    )
    with read_only_scope(), catchup_projects(("github.com/o/r",)):
        answered = memory_init.ensure_memory_ready()
    assert answered["embedding"]["status"] == "skipped"  # control: the read's catch-up ran
    assert memory_init.get_embedding_catchup_status() == failed


def test_a_read_catch_up_that_swept_replaces_the_older_outcome(init, monkeypatch):
    """Control for the arm above: a read whose catch-up did sweep is what a
    status reader sees next."""
    monkeypatch.setattr(memory_init, "maybe_embed_pending", lambda: {"status": "error", "message": "x"})
    memory_init.ensure_memory_ready()
    swept = {"status": "ok", "message": "Embedded 1 pending memories"}
    monkeypatch.setattr(memory_init, "maybe_embed_pending", lambda: swept)
    with read_only_scope(), catchup_projects(("github.com/o/r",)):
        memory_init.ensure_memory_ready()
    assert memory_init.get_embedding_catchup_status() == swept


def test_an_empty_scope_spends_no_marker_and_runs_no_pass(monkeypatch, tmp_path):
    """A read with an empty catch-up scope (a `get` by full id) embeds
    nothing. RED WHEN it still writes a read-attempt marker or starts the
    embedding pass."""
    markers, passes = _real_sweep(monkeypatch, tmp_path, session="s1")
    with read_only_scope(), catchup_projects(()):
        skipped = memory_init.maybe_embed_pending()
    assert skipped == {"status": "skipped", "message": None}
    assert (list(markers.iterdir()), passes) == ([], [])
    # Control: a scope with a project does both.
    with read_only_scope(), catchup_projects(("github.com/o/r",)):
        memory_init.maybe_embed_pending()
    assert len(list(markers.iterdir())) == 1 and passes == [("github.com/o/r",)]


def test_the_exit_hook_removes_its_own_markers_without_listing_the_directory(monkeypatch, tmp_path):
    """A process with no session id writes markers under its own token and
    removes them at exit by the names it recorded. RED WHEN the exit hook
    lists the marker directory (`/tmp` in production), or leaves one of its
    read-attempt markers behind."""
    import os
    from pathlib import Path

    markers, _ = _real_sweep(monkeypatch, tmp_path)
    memory_init.maybe_embed_pending()
    with read_only_scope(), catchup_projects(("github.com/o/other",)):
        (markers / memory_init._get_embedding_attempted_path().name).unlink()
        memory_init.maybe_embed_pending()
    memory_init.maybe_embed_pending()
    another = markers / "pact_embedding_attempted_another-session_read_0123456789abcdef"
    another.touch()
    assert len(list(markers.iterdir())) == 3  # control: the session marker and a read marker exist

    def refuse(*args, **kwargs):
        raise AssertionError("the exit hook listed the marker directory")

    with monkeypatch.context() as patch:
        for owner, name in ((os, "scandir"), (os, "listdir"), (Path, "glob"), (Path, "iterdir")):
            patch.setattr(owner, name, refuse)
        memory_init._remove_process_marker()
    assert list(markers.iterdir()) == [another]
