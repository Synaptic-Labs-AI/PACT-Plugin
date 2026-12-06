"""
Location: pact-plugin/tests/test_session_identity_detail.py
Summary: In a session, where CLAUDE_PROJECT_DIR names the repository, an id
taken from the origin is disclosed as `origin remote`, as it is outside a
session, so `project-id show` still carries the origin's identity_detail
(an ssh host alias, a port the id keeps) that points to the pin.
Used by: the test suite; no production code imports it.
"""

import json

import pytest
from fixtures.identity_git import assert_outside_repository, make_repo


@pytest.mark.parametrize("remote, detail", [
    ("git@gh_work:Owner/Repo.git", "SSH_ALIAS_DETAIL"),
    ("ssh://git@git.example.com:2222/Owner/Repo", "PORT_SPLIT_DETAIL"),
])
@pytest.mark.parametrize("cwd", ["repo", "outside"])
def test_a_declared_repository_shows_its_origins_detail(tmp_path, monkeypatch, capfd, remote, detail, cwd):
    """RED WHEN the declared rung labels an origin id `CLAUDE_PROJECT_DIR`,
    which hides the detail."""
    from scripts import project_identity
    from scripts.cli import main
    from scripts.database import db_connection, ensure_initialized

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "r", remote=remote)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(repo if cwd == "repo" else elsewhere)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
    with pytest.raises(SystemExit):
        main(["project-id", "show", "--db-path", str(store)])
    shown = json.loads(capfd.readouterr().out)["result"]
    assert shown["source"] == "origin remote", shown
    assert shown["identity_detail"] == getattr(project_identity, detail), shown


def test_control_a_declared_folder_name_keeps_its_rung(tmp_path, monkeypatch, capfd):
    """A declared folder with no remote is still named by its rung."""
    from scripts.cli import main
    from scripts.database import db_connection, ensure_initialized

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "plain")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
    with pytest.raises(SystemExit):
        main(["project-id", "show", "--db-path", str(store)])
    shown = json.loads(capfd.readouterr().out)["result"]
    assert shown["source"] == "CLAUDE_PROJECT_DIR", shown


def test_a_declared_origin_id_is_not_the_processs_git_root(tmp_path, monkeypatch):
    """The relabelled source must not make the declared root stand in for the
    process's own repository root, which the divergence check reuses. RED
    WHEN a declared `origin remote` seeds it."""
    from scripts.memory_api import PACTMemory

    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "r", remote="git@gh_work:Owner/Repo.git")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    memory = PACTMemory(session_id="s", db_path=tmp_path / "m.db")
    assert memory._project_id_source == "origin remote"
    assert memory._git_rung_root is None
