"""
Location: pact-plugin/tests/test_bucket_row_counts_raise_store_faults.py
Summary: The rekey's bucket row counters read only a missing `files` table
as zero rows; a disk I/O or lock error is raised, so it can never let a
rekey skip the refusal that a count of file rows decides.
Used by: the test suite; no production code imports it.
"""

import pytest

from scripts import cli
from scripts import database
from scripts.database import db_connection, ensure_initialized, sqlite3


class _Raising:
    def __init__(self, message):
        self.message = message

    def execute(self, *args, **kwargs):
        raise sqlite3.OperationalError(self.message)

    def close(self):
        pass


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "store.db"
    with db_connection(path) as conn:
        ensure_initialized(conn)
    return path


@pytest.mark.parametrize("message", ["disk I/O error", "database is locked"])
def test_a_store_fault_is_raised_not_counted_as_zero(store, monkeypatch, message):
    """RED WHEN every OperationalError reads as zero rows."""
    monkeypatch.setattr(cli, "_read_only_connection", lambda path: _Raising(message))
    with pytest.raises(sqlite3.OperationalError):
        cli._bucket_file_rows(store, "widget")

    def raising(conn, bucket, roots, common):
        raise sqlite3.OperationalError(message)

    monkeypatch.setattr(database, "bucket_rows_here", raising)
    with pytest.raises(sqlite3.OperationalError):
        cli._bucket_rows_under(store, "widget", ["/r"])


def test_a_missing_files_table_counts_zero(store, monkeypatch):
    monkeypatch.setattr(cli, "_read_only_connection", lambda path: _Raising("no such table: files"))
    assert cli._bucket_file_rows(store, "widget") == 0

    def missing(conn, bucket, roots, common):
        raise sqlite3.OperationalError("no such table: files")

    monkeypatch.setattr(database, "bucket_rows_here", missing)
    assert cli._bucket_rows_under(store, "widget", ["/r"]) == 0
