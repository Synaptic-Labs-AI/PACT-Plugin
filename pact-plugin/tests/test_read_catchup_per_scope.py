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
