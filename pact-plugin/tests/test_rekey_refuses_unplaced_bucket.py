"""
Location: pact-plugin/tests/test_rekey_refuses_unplaced_bucket.py
Summary: `project-id rekey` into this checkout's own id refuses a
folder-name bucket that `project-id show` marks as not movable here
(relation `other`, no rekey command), on the dry run and on `--apply`,
unless `--from-another-repository` is given.
Used by: the test suite; no production code imports it.
"""

import json
import pytest
from fixtures.identity_git import assert_outside_repository, make_repo
from helpers import create_test_schema

from scripts.database import sqlite3

CANONICAL = "github.com/acme/widget"
STAMP = "2026-01-01T00:00:00+00:00"


def _cli(argv, capfd):
    from scripts.cli import main

    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    captured = capfd.readouterr()
    stream = captured.out if exit_info.value.code == 0 else captured.err
    return exit_info.value.code, json.loads(stream)


@pytest.fixture
def widget(tmp_path, monkeypatch):
    """A checkout of acme/widget and a store holding one memory of an
    unrelated folder-name bucket `foo`."""
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    store = tmp_path / "m.db"
    conn = sqlite3.connect(str(store))
    create_test_schema(conn)
    conn.execute(
        "INSERT INTO memories (id, context, project_id, created_at, updated_at) "
        "VALUES ('m1', 'foo ctx', 'foo', ?, ?)",
        (STAMP, STAMP),
    )
    conn.commit()
    conn.close()
    monkeypatch.chdir(repo)
    return store


def _bucket(store):
    conn = sqlite3.connect(str(store))
    try:
        return conn.execute("SELECT project_id FROM memories WHERE id = 'm1'").fetchone()[0]
    finally:
        conn.close()


def test_show_marks_the_bucket_not_movable_here(widget, capfd):
    """Control: show's own decision for the bucket."""
    code, envelope = _cli(["project-id", "show", "--db-path", str(widget)], capfd)
    assert code == 0, envelope
    rows = {row["id"]: row for row in envelope["result"]["candidates"]}
    assert rows["foo"]["relation"] == "other" and rows["foo"]["rekey"] is None, rows


@pytest.mark.parametrize("apply", [False, True])
def test_the_rekey_refuses_it_without_the_flag(widget, capfd, apply):
    """RED WHEN a bucket show marks `other` moves with bare --apply."""
    argv = ["project-id", "rekey", "--from=foo", f"--to={CANONICAL}", "--db-path", str(widget)]
    code, envelope = _cli(argv + (["--apply"] if apply else []), capfd)
    assert code == 1 and envelope["error"] == "REKEY_REFUSED", envelope
    assert "--from-another-repository" in envelope["message"], envelope
    # One "so" per sentence: the reason clause does not repeat the template's.
    assert "repository: nothing places it here" in envelope["message"], envelope
    assert ", so nothing places" not in envelope["message"], envelope
    assert _bucket(widget) == "foo"


def test_the_flag_still_moves_it(widget, capfd):
    argv = [
        "project-id", "rekey", "--from=foo", f"--to={CANONICAL}", "--db-path", str(widget),
        "--from-another-repository", "--apply",
    ]
    code, envelope = _cli(argv, capfd)
    assert code == 0, envelope
    assert _bucket(widget) == CANONICAL
