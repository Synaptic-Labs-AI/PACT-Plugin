"""
Location: pact-plugin/tests/test_read_creates_no_store_dir.py
Summary: A read of an absent derived store creates nothing: not the store
and not the directory it would sit in. Outside a read the directory is
still created, as production needs.
Used by: the test suite; no production code imports it.
"""

import pytest

from scripts import config, database
from scripts.config import read_only_scope


def test_a_read_creates_no_store_directory(tmp_path, monkeypatch):
    """RED WHEN get_db_path builds a derived store's directory in a read."""
    folder = tmp_path / "absent" / "memory"
    monkeypatch.setenv(config.MEMORY_DIR_ENV, str(folder))
    with read_only_scope(), pytest.raises(database.sqlite3.OperationalError):
        database.get_connection()
    assert not folder.parent.exists()


def test_control_a_write_still_creates_it(tmp_path, monkeypatch):
    folder = tmp_path / "absent" / "memory"
    monkeypatch.setenv(config.MEMORY_DIR_ENV, str(folder))
    database.get_db_path()
    assert folder.is_dir()
