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
from helpers import CHILD_PYTHON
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
    subprocess.run([CHILD_PYTHON, "-c", _INTERRUPTED_WRITER, str(store)], check=True)
    journal = str(store) + "-journal"
    assert os.path.exists(journal)  # control: the writer left its journal

    with pytest.raises(StoreFaultError) as raised:
        _memory(store).list()
    assert journal in str(raised.value)
    assert os.path.exists(journal)  # the read changed nothing

    _memory(store).save({"context": "after"})
    assert not os.path.exists(journal)
    assert sorted(m.context for m in _memory(store).list()) == ["after", "kept"]


@pytest.mark.requires_non_root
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


@pytest.mark.requires_non_root
def test_an_unsearchable_directory_is_a_fault_where_path_exists_answers_false(tmp_path, monkeypatch):
    """Python 3.14 made Path.exists answer False for a path whose parent
    cannot be searched, where 3.12 and 3.13 raise PermissionError. The
    store's presence is judged by the OS error, so the remedy is the same on
    every version. RED WHEN the check trusts Path.exists and the store reads
    as absent."""
    from pathlib import Path

    from scripts.database import db_connection, ensure_initialized

    store = tmp_path / "locked" / "memory.db"
    store.parent.mkdir()
    with db_connection(store) as conn:
        ensure_initialized(conn)
    monkeypatch.setattr(Path, "exists", lambda self, *args, **kwargs: False)
    store.parent.chmod(0)
    try:
        with pytest.raises(StoreFaultError) as raised:
            memory_api._store_present(store)
    finally:
        store.parent.chmod(0o700)
    assert "traverse its parent directory" in str(raised.value)
    assert memory_api._store_present(store) is True  # control: searchable again
    assert memory_api._store_present(tmp_path / "absent" / "memory.db") is False


def test_a_store_under_a_regular_file_has_no_schema_and_is_no_fault(tmp_path):
    """A store path whose parent is a regular file names no store (ENOTDIR),
    as `Path.exists` answered before presence was judged by the OS error:
    the schema check answers False and raises nothing. RED WHEN ENOTDIR is
    read as a fault and the check raises StoreFaultError."""
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x")
    assert memory_api._store_schema_present(str(blocker / "memory.db")) is False


def test_a_store_path_through_a_symlink_loop_is_absent(tmp_path):
    """A store path whose parent is a symlink loop names no store (ELOOP), as
    `Path.exists` answered: absent, not a fault. RED WHEN ELOOP is read as a
    fault and the presence check raises StoreFaultError."""
    (tmp_path / "a").symlink_to(tmp_path / "b")
    (tmp_path / "b").symlink_to(tmp_path / "a")
    assert memory_api._store_present(str(tmp_path / "a" / "memory.db")) is False


def test_a_store_path_with_an_embedded_nul_is_absent(tmp_path):
    """A path holding a NUL byte names no file, as `Path.exists` answered:
    absent, not an error. RED WHEN the ValueError the OS call raises escapes
    the presence check."""
    assert memory_api._store_present(str(tmp_path / "with\0nul.db")) is False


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
    subprocess.run([CHILD_PYTHON, "-c", _INTERRUPTED_WRITER, str(store)], check=True)
    journal = str(store) + "-journal"
    assert os.path.exists(journal)  # control: the writer left its journal

    done = subprocess.run(
        [CHILD_PYTHON, "-c", _STDLIB_DRIVER_READ, str(store), PROJECT],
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


@pytest.mark.parametrize("folds", [True, False], ids=["case-folding-filesystem", "case-sensitive-filesystem"])
def test_a_folder_name_session_is_never_shown_its_own_bucket_as_hidden(tmp_path, monkeypatch, caplog, folds):
    """A checkout made with `git init --separate-git-dir` and no origin, whose
    id (`MyProj`, the git dir's name) and pre-change name (`myproj`, the git
    dir's parent) differ only by letter case, built and detected for real. RED WHEN its own
    bucket is its legacy candidate or its case variant: reported as hidden,
    offered a move onto itself, or its own row's update refused."""
    from fixtures.identity_git import assert_outside_repository, make_separate_git_dir_repo

    assert_outside_repository(tmp_path)
    work = make_separate_git_dir_repo(tmp_path / "work", tmp_path / "gitdirs" / "myproj" / "MyProj")
    monkeypatch.chdir(work)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.setattr(memory_api.project_identity, "filesystem_case_insensitive", lambda root: folds)
    for registry in memory_api._notice_registries():
        registry.clear()  # a notice printed by an earlier test is owed again here
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir()
    memory = PACTMemory(session_id="s", db_path=store)
    # Control: the layout gives the two names, and the legacy name is judged.
    assert (memory.project_id, memory._legacy_project_basename) == ("MyProj", "myproj")
    assert memory._folder_name_gated()
    saved = memory.save({"context": "this session's own row"})
    caplog.clear()
    assert [row.id for row in memory.list()] == [saved]
    assert memory._read_project_scopes() == ("MyProj",)
    state = memory._legacy_scope_state or {}
    assert memory_api.hidden_legacy_buckets(state) == []
    assert state.get("candidate") is None and not state.get("case_variant"), state
    assert "rekey" not in caplog.text and "NOT in this read scope" not in caplog.text, caplog.text
    assert memory.update(saved, {"project_id": "example.com/acme/other"}) == saved


def test_a_journal_seen_at_the_stamp_locks_the_read_when_it_is_gone_at_the_open(tmp_path, monkeypatch):
    """A writer that closes between the stamp and the open removes the
    journal. RED WHEN that read opens immutable: it has no repeat to cover a
    store that moves under it."""
    store = tmp_path / "memory.db"
    memory_api.sqlite3.connect(str(store)).close()
    opened = []
    real_connect = memory_api.sqlite3.connect

    def connect(database, **kwargs):
        opened.append(database)
        return real_connect(database, **kwargs)

    monkeypatch.setattr(memory_api.sqlite3, "connect", connect)

    def read():
        memory_api._read_only_connection(str(store)).close()

    for at_stamp, immutable in ((True, False), (False, True)):
        answers = iter([at_stamp])
        monkeypatch.setattr(memory_api, "_journal_present", lambda path: next(answers, False))
        opened.clear()
        memory_api._stable_read_only(str(store), read)
        # The second row is the control: with no journal at the stamp the
        # open is immutable, so the first row's answer is this branch's.
        assert ["immutable=1" in uri for uri in opened] == [immutable], (at_stamp, opened)
    assert memory_api._LOCKED_READS_ONLY.get() is False


def _scope_reads(monkeypatch) -> list:
    """Record, for each read-scope computation, whether notices were quiet."""
    quiet = []
    real = PACTMemory._read_project_scopes

    def scopes(self, conn=None):
        quiet.append(memory_api._LEGACY_NOTICES_QUIET.get())
        return real(self, conn)

    monkeypatch.setattr(PACTMemory, "_read_project_scopes", scopes)
    return quiet


def test_a_prefix_too_short_to_resolve_is_refused_before_the_scope_is_judged(tmp_path, monkeypatch):
    """RED WHEN `get` judges the read scope (and prints its bucket notices)
    for a prefix it then refuses as too short."""
    from scripts.database import PrefixTooShortError

    memory = _memory(tmp_path / "memory.db")
    saved = memory.save({"context": "a row"})
    reads = _scope_reads(monkeypatch)
    with pytest.raises(PrefixTooShortError):
        memory.get(saved[:3])
    assert reads == []
    assert memory.get(saved[:8]).id == saved and reads  # control: a usable prefix judges it


@pytest.mark.parametrize("verb", ["update", "delete"])
def test_a_write_verb_resolves_a_prefix_with_the_read_notices_quiet(tmp_path, monkeypatch, verb):
    """RED WHEN `update` or `delete` by prefix computes the read scope with
    the read notices on."""
    memory = _memory(tmp_path / "memory.db")
    saved = memory.save({"context": "a row"})
    reads = _scope_reads(monkeypatch)
    if verb == "update":
        assert memory.update(saved[:8], {"context": "changed"}) == saved
    else:
        assert memory.delete(saved[:8]) == saved
    assert reads and all(reads), reads
