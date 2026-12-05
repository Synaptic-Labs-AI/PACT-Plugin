"""
Location: pact-plugin/tests/test_read_creates_no_store_dir.py
Summary: Inside the read-only scope, opening an absent derived store
creates nothing: not the store and not the directory it would sit in.
Outside that scope the directory is still created, as production needs.
This is the scope's rule, not a read verb's: a verb's first use of an
absent derived store runs outside the scope and creates the store with its
schema (test_project_identity_union.py and
test_store_read_purity_and_rekey_counts.py pin that).
Used by: the test suite; no production code imports it.
"""

import pytest

from scripts import config, database
from scripts.config import read_only_scope


def test_a_read_creates_no_store_directory(tmp_path, monkeypatch):
    """RED WHEN get_db_path builds a derived store's directory inside the
    read-only scope."""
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
