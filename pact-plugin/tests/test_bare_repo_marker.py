"""
Location: pact-plugin/tests/test_bare_repo_marker.py
Summary: git's discovery accepts a level that is itself a git directory (a
bare repository) after its `.git`, so the marker walk does too. A bare
repository git refuses (a config it cannot parse) then declines as a broken
marker instead of filing its sessions under the folder name.
Used by: the test suite; no production code imports it.
"""

import json
import subprocess

import pytest
from fixtures.identity_git import assert_outside_repository
from helpers import create_test_schema
from scripts.database import sqlite3


def _cli(argv, capfd):
    from scripts.cli import main

    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    captured = capfd.readouterr()
    stream = captured.out if exit_info.value.code == 0 else captured.err
    return exit_info.value.code, json.loads(stream)


@pytest.fixture
def bare(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    repo = tmp_path / "broken.git"
    subprocess.run(["git", "init", "-q", "--bare", str(repo)], check=True)
    conn = sqlite3.connect(str(tmp_path / "m.db"))
    create_test_schema(conn)
    conn.commit()
    conn.close()
    return repo


def test_the_marker_walk_finds_a_bare_level(bare):
    """RED WHEN the walk looks only for `level/.git`."""
    from scripts.project_identity import find_git_marker, marker_folder

    assert find_git_marker(bare) == bare
    assert find_git_marker(bare / "refs") == bare
    assert marker_folder(bare) == bare
    assert marker_folder(bare.parent / "x" / ".git") == bare.parent / "x"


@pytest.mark.parametrize("where", [".", "refs"])
def test_a_bare_repository_git_refuses_declines(bare, monkeypatch, capfd, tmp_path, where):
    """A bare repository whose config git cannot parse declines with
    broken_git_marker, from the repository and from inside it. RED WHEN it
    binds the folder name (`broken.git` or `refs`)."""
    (bare / "config").write_text("[[[ not a config\n", encoding="utf-8")
    monkeypatch.chdir(bare / where)
    code, envelope = _cli(["project-id", "show", "--db-path", str(tmp_path / "m.db")], capfd)
    assert code == 0, envelope
    result = envelope["result"]
    assert result["project_id"] is None, result
    assert result["decline_reason"]["reason"] == "broken_git_marker", result


def test_control_a_healthy_bare_repository_declines_with_no_working_tree(bare, monkeypatch, capfd, tmp_path):
    monkeypatch.chdir(bare)
    code, envelope = _cli(["project-id", "show", "--db-path", str(tmp_path / "m.db")], capfd)
    assert code == 0, envelope
    assert envelope["result"]["decline_reason"]["reason"] == "no_working_tree", envelope
