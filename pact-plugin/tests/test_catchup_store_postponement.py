"""
Location: pact-plugin/tests/test_catchup_store_postponement.py
Summary: The embedding catch-up's store handling. A read's postponed
migration and catch-up run on the store that read postponed them, never on
another store a later call binds; and a store the integrity check cannot open
is reported as unchecked, not as corrupt.
Used by: pytest; drives scripts.memory_init.ensure_memory_ready and
scripts.embedding_catchup._store_integrity_fault.
"""

from __future__ import annotations

import pytest

from scripts import embedding_catchup, memory_init
from scripts.config import read_only_scope, resolve_db_path, store_scope


def _postponing_reads(monkeypatch):
    """Fresh initialization state; the migration and catch-up record the
    store they run on; a read always postpones the catch-up."""
    for name, value in (("_initialized", False), ("_migration_deferred", set()),
                        ("_catchup_deferred", set()), ("_last_catchup_result", None)):
        monkeypatch.setattr(memory_init, name, value)
    monkeypatch.setattr(memory_init, "check_and_install_dependencies", lambda: {})
    monkeypatch.setattr(memory_init, "_read_can_catch_up", lambda: False)
    ran = []

    def recorder(kind):
        def run():
            ran.append((kind, resolve_db_path()))
            return {"status": "ok", "message": None}
        return run

    monkeypatch.setattr(memory_init, "maybe_migrate_embeddings", recorder("migration"))
    monkeypatch.setattr(memory_init, "maybe_embed_pending", recorder("catch-up"))
    return ran


def test_a_postponed_migration_runs_on_its_own_store_not_the_next_one(tmp_path, monkeypatch):
    """A read on one store postpones its migration and catch-up; a later
    write-capable call on ANOTHER store does not run them, and the next one
    on the first store does. RED WHEN the postponement is kept per process
    rather than per store."""
    ran = _postponing_reads(monkeypatch)
    first, second = tmp_path / "first.db", tmp_path / "second.db"
    with store_scope(first), read_only_scope():
        memory_init.ensure_memory_ready()
    assert ran == []
    with store_scope(second):
        memory_init.ensure_memory_ready()
    assert ran == [], "the first store's postponed work ran on the second store"
    with store_scope(first):
        memory_init.ensure_memory_ready()
    assert ran == [("migration", first), ("catch-up", first)]


def test_a_store_that_will_not_open_is_unchecked_not_corrupt(tmp_path):
    """An open that fails (here a store whose folder is missing) gives no
    verdict on the store's pages, so the reason says the check could not run.
    RED WHEN an OperationalError is reported as a failed integrity check."""
    with store_scope(tmp_path / "gone" / "store.db"):
        fault = embedding_catchup._store_integrity_fault()
    assert fault is not None and "could not be checked" in fault, fault
    assert "failed its integrity check" not in fault, fault


def test_control_a_file_that_is_not_a_database_still_fails_the_check(tmp_path):
    store = tmp_path / "store.db"
    store.write_bytes(b"not a database" * 512)
    with store_scope(store):
        fault = embedding_catchup._store_integrity_fault()
    assert fault is not None and "failed its integrity check" in fault, fault


def test_the_integrity_check_runs_once_per_store_after_a_pass(tmp_path, monkeypatch):
    """A passing `quick_check` is kept for the process, so a second catch-up
    on the same store does not scan it again; a failed or unanswered check
    is not kept. RED WHEN every catch-up with pending work rescans the
    store."""
    from scripts import database
    from scripts.database import db_connection, ensure_initialized

    monkeypatch.setattr(embedding_catchup, "_INTEGRITY_PASSED", set())
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
    opened = []
    real_connect = database.sqlite3.connect

    def counting(target, *args, **kwargs):
        if str(target).endswith("?mode=ro"):
            opened.append(target)
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(database.sqlite3, "connect", counting)
    with store_scope(store):
        assert embedding_catchup._store_integrity_fault() is None
        assert embedding_catchup._store_integrity_fault() is None
    assert len(opened) == 1, opened
    other = tmp_path / "other.db"
    with db_connection(other) as conn:
        ensure_initialized(conn)
    with store_scope(other):
        assert embedding_catchup._store_integrity_fault() is None
    assert len(opened) == 2, opened
    with store_scope(tmp_path / "gone" / "store.db"):
        assert embedding_catchup._store_integrity_fault() is not None
        assert embedding_catchup._store_integrity_fault() is not None
    assert len(opened) == 4, opened


def test_a_postponed_catch_up_is_what_a_status_reader_sees(tmp_path, monkeypatch):
    """After a read postpones the catch-up, the status accessor reports the
    postponement, not an older outcome. RED WHEN it still returns the last
    sweep's result (or None) after the deferral."""
    _postponing_reads(monkeypatch)
    memory_init._last_catchup_result = {"status": "ok", "message": "an earlier sweep"}
    with store_scope(tmp_path / "m.db"), read_only_scope():
        memory_init.ensure_memory_ready()
    assert memory_init.get_embedding_catchup_status() == {"status": "deferred", "message": None}


@pytest.mark.parametrize("earlier, swept, kept", [
    ({"status": "ok", "message": "an earlier sweep"}, {"status": "skipped", "message": None}, "earlier"),
    ({"status": "degraded", "message": "could not look"}, {"status": "skipped", "message": None}, "earlier"),
    ({"status": "ok", "message": "an earlier sweep"}, {"status": "ok", "message": "this sweep"}, "swept"),
    ({"status": "deferred", "message": None}, {"status": "skipped", "message": None}, "swept"),
    (None, {"status": "skipped", "message": None}, "swept"),
], ids=["a skip after an outcome", "a skip after a sweep that could not look", "an outcome after an outcome",
        "a skip after a postponement", "a skip after nothing"])
def test_a_postponed_sweep_that_skips_keeps_an_earlier_outcome(tmp_path, monkeypatch, earlier, swept, kept):
    """The store-wide sweep a read left due runs on the next call outside a
    read. When it skips, a status reader keeps what an earlier sweep found;
    a postponement, or no outcome at all, is replaced by the skip, and a
    sweep that looked always replaces. The call itself returns its own
    result. RED WHEN the postponed sweep's skip overwrites an earlier
    outcome, or a postponement outlives the sweep that took it up."""
    _postponing_reads(monkeypatch)
    store = tmp_path / "m.db"
    monkeypatch.setattr(memory_init, "_initialized", True)
    monkeypatch.setattr(memory_init, "_last_catchup_result", earlier)
    monkeypatch.setattr(memory_init, "maybe_embed_pending", lambda: swept)
    with store_scope(store):
        memory_init._catchup_deferred.add(memory_init._store_key())
        ran = memory_init.ensure_memory_ready()
    assert ran == {"already_initialized": True, "embedding": swept}
    assert memory_init.get_embedding_catchup_status() == (earlier if kept == "earlier" else swept)
    assert not store_key_deferred(store)  # control: the postponed sweep was taken up


def test_a_postponed_catch_up_runs_with_no_migration_postponed(tmp_path, monkeypatch):
    """A read's scoped catch-up leaves the store-wide sweep due after the
    first initialization, with no migration postponed; the next call outside
    a read runs that sweep. RED WHEN it runs only beside a postponed
    migration."""
    from scripts.config import catchup_projects

    ran = _postponing_reads(monkeypatch)
    store = tmp_path / "m.db"
    with store_scope(store):
        memory_init.ensure_memory_ready()
    assert ran == [("migration", store), ("catch-up", store)]
    with store_scope(store), read_only_scope(), catchup_projects(("github.com/o/r",)):
        memory_init.ensure_memory_ready()
    assert store_key_deferred(store)
    with store_scope(store):
        memory_init.ensure_memory_ready()
    assert ran[2:] == [("catch-up", store)], ran


def store_key_deferred(store):
    with store_scope(store):
        return memory_init._store_key() in memory_init._catchup_deferred


def test_the_integrity_checks_sidecars_are_private(tmp_path, monkeypatch):
    """The check's read-only open of a WAL store whose sidecars are gone
    creates them, with the store file's mode (measured); they get 0600, as
    every other WAL open makes them. RED WHEN the check leaves them as SQLite
    made them."""
    import contextlib
    import os
    import stat

    from scripts.database import db_connection, ensure_initialized, sqlite3

    monkeypatch.setattr(embedding_catchup, "_INTEGRITY_PASSED", set())
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
    for suffix in ("-wal", "-shm"):
        (tmp_path / f"store.db{suffix}").unlink(missing_ok=True)
    # Closed before the sidecars are unlinked, not left to the collector.
    with contextlib.closing(sqlite3.connect(str(store))) as plain:
        assert plain.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    for suffix in ("-wal", "-shm"):
        (tmp_path / f"store.db{suffix}").unlink(missing_ok=True)
    os.chmod(store, 0o640)
    old = os.umask(0o022)
    try:
        with store_scope(store):
            assert embedding_catchup._store_integrity_fault() is None
    finally:
        os.umask(old)
    made = [p for p in tmp_path.iterdir() if p.name in ("store.db-wal", "store.db-shm")]
    assert made, "precondition: the read-only open created a sidecar"
    for sidecar in made:
        assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600, sidecar
