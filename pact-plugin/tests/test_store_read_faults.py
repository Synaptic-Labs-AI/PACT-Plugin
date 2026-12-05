"""A store that holds rows is never read as an empty one.

A read meets three states that are not "no memories": an interrupted write
left beside the store, a parent directory this process cannot search, and a
vector table whose extension this process cannot load.
"""

from __future__ import annotations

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
