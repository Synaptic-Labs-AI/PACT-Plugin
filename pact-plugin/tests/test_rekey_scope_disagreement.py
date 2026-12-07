"""
Location: pact-plugin/tests/test_rekey_scope_disagreement.py
Summary: `project-id rekey --apply` is a write, so a CLAUDE_PROJECT_DIR /
session-record disagreement refuses it (`SCOPE_DISAGREEMENT`, exit 1), as
it refuses `save`; the dry run and a no-op apply still run.
Used by: the test suite; no production code imports it.
"""

import pytest
from fixtures.identity_git import assert_outside_repository, make_repo
from memory_cli_envelope import cli_envelope as _cli
from helpers import create_test_schema

from scripts.database import sqlite3

CANONICAL = "github.com/acme/widget"
STAMP = "2026-01-01T00:00:00+00:00"


@pytest.fixture
def disagreeing(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    repo = make_repo(tmp_path / "widget", remote="https://github.com/acme/widget.git")
    store = tmp_path / "m.db"
    conn = sqlite3.connect(str(store))
    create_test_schema(conn)
    conn.execute(
        "INSERT INTO memories (id, context, project_id, created_at, updated_at) "
        "VALUES ('m1', 'c', 'foo', ?, ?)",
        (STAMP, STAMP),
    )
    conn.commit()
    conn.close()
    monkeypatch.chdir(repo)
    monkeypatch.setattr(
        "scripts.pact_session.env_record_project_dir_disagreement",
        lambda: (str(repo), str(tmp_path / "gadget")),
    )
    return store


def _argv(store, *extra):
    return [
        "project-id", "rekey", "--from=foo", f"--to={CANONICAL}",
        "--from-another-repository", "--db-path", str(store), *extra,
    ]


def test_an_apply_is_refused_on_a_disagreement(disagreeing, capfd):
    """RED WHEN the applied rekey ignores the disagreement save honours."""
    code, envelope = _cli(_argv(disagreeing, "--apply"), capfd)
    assert code == 1 and envelope["error"] == "SCOPE_DISAGREEMENT", envelope
    conn = sqlite3.connect(str(disagreeing))
    assert conn.execute("SELECT project_id FROM memories").fetchone()[0] == "foo"
    conn.close()


def test_the_dry_run_still_plans(disagreeing, capfd):
    code, envelope = _cli(_argv(disagreeing), capfd)
    assert code == 0 and envelope["result"]["dry_run"] is True, envelope


def test_a_no_op_apply_still_runs(disagreeing, capfd):
    """An --apply that moves nothing (--from equals --to) writes nothing, so
    the disagreement does not refuse it. RED WHEN every --apply is refused."""
    argv = ["project-id", "rekey", f"--from={CANONICAL}", f"--to={CANONICAL}", "--apply",
            "--db-path", str(disagreeing)]
    code, envelope = _cli(argv, capfd)
    assert code == 0 and envelope["result"]["noop"] is True, envelope
