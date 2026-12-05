"""A store that holds rows is never read as an empty one.

A read meets three states that are not "no memories": an interrupted write
left beside the store, a parent directory this process cannot search, and a
vector table whose extension this process cannot load. The same remedies are
given on the standard-library sqlite driver, which names extended result
codes, and the counts a read takes do not outlive the read or the instance
state they describe.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys

import pytest
from scripts import memory_api
from scripts.memory_api import PACTMemory, StoreFaultError

PROJECT = "example.com/acme/widget"

_INTERRUPTED_WRITER = """
import os, sys
try:
    import pysqlite3 as sqlite3
except ImportError:
    import sqlite3
connection = sqlite3.connect(sys.argv[1], isolation_level=None)
connection.execute("PRAGMA journal_mode=DELETE")
connection.execute("PRAGMA cache_size=1")
connection.execute("BEGIN IMMEDIATE")
connection.execute("CREATE TABLE filler(x)")
for _ in range(400):
    connection.execute("INSERT INTO filler VALUES (randomblob(4000))")
os._exit(0)
"""


def _memory(store):
    return PACTMemory(session_id="s", project_id=PROJECT, db_path=store)


def test_an_interrupted_write_is_a_fault_that_a_save_recovers(tmp_path):
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir()
    _memory(store).save({"context": "kept"})
    subprocess.run([sys.executable, "-c", _INTERRUPTED_WRITER, str(store)], check=True)
    journal = str(store) + "-journal"
    assert os.path.exists(journal)  # control: the writer left its journal

    with pytest.raises(StoreFaultError) as raised:
        _memory(store).list()
    assert journal in str(raised.value)
    assert os.path.exists(journal)  # the read changed nothing

    _memory(store).save({"context": "after"})
    assert not os.path.exists(journal)
    assert sorted(m.context for m in _memory(store).list()) == ["after", "kept"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches any directory")
def test_a_directory_that_cannot_be_searched_is_a_fault(tmp_path):
    store = tmp_path / "locked" / "memory.db"
    store.parent.mkdir()
    _memory(store).save({"context": "kept"})
    assert len(_memory(store).list()) == 1  # control
    store.parent.chmod(0)
    try:
        with pytest.raises(StoreFaultError) as raised:
            _memory(store).list()
    finally:
        store.parent.chmod(0o700)
    assert "traverse its parent directory" in str(raised.value)


def test_delete_removes_the_memory_when_the_vector_module_is_absent(tmp_path):
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir()
    memory = _memory(store)
    saved = memory.save({"context": "to delete"})
    connection = memory_api.sqlite3.connect(str(store))
    try:
        connection.execute("PRAGMA writable_schema=ON")
        connection.execute("DELETE FROM sqlite_master WHERE name = 'vec_memories'")
        connection.execute(
            "INSERT INTO sqlite_master(type, name, tbl_name, rootpage, sql) VALUES "
            "('table', 'vec_memories', 'vec_memories', 0, "
            "'CREATE VIRTUAL TABLE vec_memories USING module_this_process_lacks(memory_id)')"
        )
        connection.commit()
    finally:
        connection.close()
    probe = memory_api.sqlite3.connect(str(store))
    try:
        with pytest.raises(memory_api.sqlite3.OperationalError, match="no such module"):
            probe.execute("DELETE FROM vec_memories WHERE memory_id = 'x'")  # control
    finally:
        probe.close()

    assert _memory(store).delete(saved) == saved
    assert _memory(store).get(saved) is None


_STDLIB_DRIVER_READ = """
import sys
sys.modules["pysqlite3"] = None  # the driver import falls back to the standard library
from scripts import memory_api
from scripts.memory_api import PACTMemory, StoreFaultError
print("DRIVER", memory_api.sqlite3.__name__)
try:
    PACTMemory(session_id="s", project_id=sys.argv[2], db_path=sys.argv[1]).list()
except StoreFaultError as exc:
    print("FAULT", exc)
except Exception as exc:
    print("OTHER", type(exc).__name__, getattr(exc, "sqlite_errorname", None), exc)
else:
    print("ANSWERED")
"""


def test_an_interrupted_write_is_named_on_the_standard_library_driver(tmp_path):
    """The standard-library driver is the module's own fallback, so it is a
    supported driver for the read faults. It names the hot journal
    SQLITE_READONLY_ROLLBACK, and the read still gives the journal's remedy."""
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir()
    _memory(store).save({"context": "kept"})
    subprocess.run([sys.executable, "-c", _INTERRUPTED_WRITER, str(store)], check=True)
    journal = str(store) + "-journal"
    assert os.path.exists(journal)  # control: the writer left its journal

    done = subprocess.run(
        [sys.executable, "-c", _STDLIB_DRIVER_READ, str(store), PROJECT],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)},
        capture_output=True, text=True, timeout=120,
    )
    lines = done.stdout.splitlines()
    assert lines[0] == "DRIVER sqlite3", (done.stdout, done.stderr)  # control: not pysqlite3
    assert lines[1].startswith("FAULT ") and journal in lines[1], (done.stdout, done.stderr)
    assert "a `save`" in lines[1], lines[1]


def _named(errorname):
    error = memory_api.sqlite3.OperationalError("the driver's own text")
    error.sqlite_errorname = errorname
    return error


@pytest.mark.parametrize("errorname, check", [
    ("SQLITE_CANTOPEN", "traverse its parent directory"),
    ("SQLITE_CANTOPEN_ISDIR", "traverse its parent directory"),
    ("SQLITE_NOTADB", "is a PACT memory store"),
    ("SQLITE_CORRUPT", "is a PACT memory store"),
    ("SQLITE_CORRUPT_INDEX", "is a PACT memory store"),
])
def test_an_extended_result_code_keeps_its_remedy(tmp_path, errorname, check):
    store = tmp_path / "memory.db"
    store.write_bytes(b"")
    assert check in memory_api.present_store_fault(_named(errorname), str(store))
    with pytest.raises(StoreFaultError, match=check):
        memory_api._read_only_store_unavailable(_named(errorname), str(store))


def test_an_unrelated_result_code_gets_no_store_remedy(tmp_path):
    store = tmp_path / "memory.db"
    store.write_bytes(b"")
    assert memory_api.present_store_fault(_named("SQLITE_BUSY"), str(store)) is None


@pytest.mark.parametrize("errorname", ["SQLITE_READONLY", "SQLITE_READONLY_ROLLBACK"])
def test_a_named_read_only_refusal_beside_a_journal_is_the_journal_fault(tmp_path, errorname):
    store = tmp_path / "memory.db"
    store.write_bytes(b"")
    # No journal: the store has no schema yet, which is the degraded answer.
    assert memory_api._read_only_store_unavailable(_named(errorname), str(store)) is True
    journal = tmp_path / "memory.db-journal"
    journal.write_bytes(b"")
    with pytest.raises(StoreFaultError) as raised:
        memory_api._read_only_store_unavailable(_named(errorname), str(store))
    assert str(journal) in str(raised.value)


def test_a_read_the_store_moved_under_drops_the_counts_it_took(tmp_path, monkeypatch):
    """The repeat counts again: a census or case-variant answer the discarded
    attempt cached is gone before the locked repeat runs."""
    store = tmp_path / "memory.db"
    store.write_bytes(b"first")
    monkeypatch.setattr(memory_api, "_BUCKET_CENSUS_CACHE", {("other.db", None): {"kept": 1}})
    monkeypatch.setattr(memory_api, "_CASE_VARIANT_IDS", {})
    seen = []

    def read():
        seen.append((
            [key for key in memory_api._BUCKET_CENSUS_CACHE if key[0] == str(store)],
            [key for key in memory_api._CASE_VARIANT_IDS if key[0] == str(store)],
        ))
        if len(seen) == 1:
            memory_api._BUCKET_CENSUS_CACHE[(str(store), "stamp")] = {"torn": 1}
            memory_api._CASE_VARIANT_IDS[(str(store), "stamp", PROJECT)] = {"torn": 1}
            store.write_bytes(b"the store moved under the read")
        return len(seen)

    assert memory_api._stable_read_only(str(store), read) == 2  # control: it repeated
    assert seen == [([], []), ([], [])]
    assert memory_api._BUCKET_CENSUS_CACHE == {("other.db", None): {"kept": 1}}


def test_a_preview_of_the_only_case_variant_leaves_its_notice_owed(monkeypatch, caplog):
    monkeypatch.setattr(memory_api, "_CASE_VARIANT_WARNED", set())
    target = "example.com/acme/widget"
    token = memory_api._REKEY_PREVIEW.set(("Widget", target))
    try:
        memory_api._warn_case_variant("/s/memory.db", "widget", ["Widget"], target)
    finally:
        memory_api._REKEY_PREVIEW.reset(token)
    assert "preview the move with" not in caplog.text  # control: the preview printed no command
    caplog.clear()
    memory_api._warn_case_variant("/s/memory.db", "widget", ["Widget"], target)
    assert "preview the move with" in caplog.text
    caplog.clear()
    memory_api._warn_case_variant("/s/memory.db", "widget", ["Widget"], target)
    assert caplog.text == ""  # once per process after it was printed


def test_an_update_that_moves_a_row_reads_the_scope_quietly(tmp_path, monkeypatch):
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir()
    memory = _memory(store)
    saved = memory.save({"context": "to move"})
    quiet = []
    real = PACTMemory._read_project_scopes

    def scopes(self, conn=None):
        quiet.append(memory_api._LEGACY_NOTICES_QUIET.get())
        return real(self, conn)

    monkeypatch.setattr(PACTMemory, "_read_project_scopes", scopes)
    memory.update(saved, {"project_id": "example.com/acme/other"})
    assert quiet and all(quiet), quiet


def test_status_on_a_store_without_a_schema_reports_no_earlier_scope_record(tmp_path):
    store = tmp_path / "memory.db"
    store.write_bytes(b"")
    memory = _memory(store)
    memory._legacy_scope_state = {"candidate": "left by an earlier read"}
    assert memory.get_status()["legacy_scope"] is None
    assert store.read_bytes() == b""  # the status wrote nothing


def _two_spellings(tmp_path):
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir()
    _memory(store).save({"context": "this spelling"})
    PACTMemory(
        session_id="s", project_id="example.com/ACME/widget", db_path=store
    ).save({"context": "the other spelling"})
    return store


def test_the_case_variant_scan_runs_once_in_a_detection_pass(tmp_path, monkeypatch):
    store = _two_spellings(tmp_path)
    memory = _memory(store)
    opened = []
    real = memory_api._legacy_probe_context

    def probe(path, conn):
        opened.append(path)
        return real(path, conn)

    monkeypatch.setattr(memory_api, "_legacy_probe_context", probe)
    variant = {"example.com/ACME/widget": 1}
    assert memory._case_variant_ids(PROJECT, set()) == variant
    assert memory._case_variant_ids(PROJECT, set()) == variant
    assert len(opened) == 2  # control: outside a pass every call scans
    del opened[:]
    with memory_api.detection_pass():
        assert memory._case_variant_ids(PROJECT, set()) == variant
        # A bucket another notice names is left out of the held answer too.
        assert memory._case_variant_ids(PROJECT, {"example.com/ACME/widget"}) == {}
        assert memory._case_variant_ids(PROJECT, set()) == variant
        assert len(opened) == 1
        # A write in the pass is seen: the held answer is dropped.
        PACTMemory(
            session_id="s", project_id="example.com/ACME/widget", db_path=store
        ).save({"context": "one more"})
        assert memory._case_variant_ids(PROJECT, set()) == {"example.com/ACME/widget": 2}
    assert memory_api._CASE_VARIANT_IDS == {}  # the pass ended and kept nothing


def test_the_case_variant_scan_raises_a_store_fault_and_swallows_no_remedy(
    tmp_path, monkeypatch
):
    store = _two_spellings(tmp_path)
    memory = _memory(store)

    def failing(error):
        @contextlib.contextmanager
        def probe(path, conn):
            raise error
            yield  # pragma: no cover
        return probe

    monkeypatch.setattr(
        memory_api, "_legacy_probe_context", failing(StoreFaultError("the remedy"))
    )
    with pytest.raises(StoreFaultError, match="the remedy"):
        memory._case_variant_ids(PROJECT, set())
    # Control: a failure with no remedy still answers "none found".
    monkeypatch.setattr(
        memory_api, "_legacy_probe_context",
        failing(memory_api.sqlite3.OperationalError("locked")),
    )
    assert memory._case_variant_ids(PROJECT, set()) == {}


@pytest.mark.parametrize("source, owned_by_url", [
    ("origin remote", True), ("supplied", False), ("user setting", False),
])
def test_an_id_the_user_chose_claims_no_clone_by_its_origin_url(tmp_path, source, owned_by_url):
    """A sibling clone is the same owner by url only when this session's id
    came from that url."""
    common = tmp_path / "repo" / ".git"
    common.mkdir(parents=True)
    url = "https://example.com/acme/widget.git"
    (common / "config").write_text(f'[remote "origin"]\n\turl = {url}\n', encoding="utf-8")
    memory = _memory(tmp_path / "memory.db")
    memory._project_id_source = source
    assert memory._own_identity(common) == ((PROJECT, url) if owned_by_url else None)
