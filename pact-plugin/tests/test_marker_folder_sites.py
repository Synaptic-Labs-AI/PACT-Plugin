"""
Location: pact-plugin/tests/test_marker_folder_sites.py
Summary: memory_api reads a `.git` marker's checkout folder through
`marker_folder`, which gives a bare repository's own directory (its marker)
rather than the directory above it. Each call site is pinned on a bare
repository: the session census places a session recorded in a bare
repository under the root as elsewhere, and the home check lands home for a
bare repository at HOME.
Used by: the test suite; no production code imports it.
"""

import subprocess

from fixtures.identity_git import assert_outside_repository, make_repo, seed_session_evidence
from scripts.database import db_connection, ensure_initialized, sqlite3

from scripts import memory_api


def test_a_session_in_a_bare_repository_under_the_root_is_elsewhere(tmp_path):
    """RED WHEN the census reads the folder above the bare repository's
    marker, which is the root itself, and counts the session as here."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj", remote="https://github.com/acme/proj.git")
    bare = repo / "inner.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    store = tmp_path / "m.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        conn.execute(
            "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
            "VALUES ('m1', 'c', 'proj', 's-bare', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        conn.commit()
    seed_session_evidence(tmp_path / "home" / ".claude", bare, "s-bare")
    conn = sqlite3.connect(str(store))
    try:
        counts = memory_api._legacy_session_census(conn, "proj", [str(repo.resolve())], (repo / ".git").resolve())
    finally:
        conn.close()
    assert counts["elsewhere"] == 1, counts


def test_a_bare_repository_at_home_lands_home(tmp_path, monkeypatch):
    """RED WHEN the home check reads the folder above a bare repository's
    marker: HOME's parent is not HOME."""
    home = tmp_path / "home"
    subprocess.run(["git", "init", "-q", "--bare", str(home)], check=True, capture_output=True)
    (home / "sub").mkdir()
    monkeypatch.setenv("HOME", str(home))
    assert memory_api._home_checkout(tmp_path / "elsewhere", home / "sub", None) == home
