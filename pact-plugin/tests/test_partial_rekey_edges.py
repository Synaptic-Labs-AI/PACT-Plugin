"""
Location: pact-plugin/tests/test_partial_rekey_edges.py
Summary: A partial rekey (`memory_ids`) and the edges of the file rows it
touches. A staying row that the move copies reaches the target only through
its copy: a merged target row takes no edge from or to it. A staying row
with no copy keeps its edge to a row that merges into the target, re-pointed
onto the merged row, so that edge then joins the two buckets on purpose.
Used by: the test suite; no production code imports it.
"""

import pytest

from scripts import database as d

SRC, DST = "legacy", "github.com/o/r"


def _file(conn, path, project):
    file_id = d.generate_id()
    conn.execute(
        "INSERT INTO files (id, path, project_id, last_modified) VALUES (?, ?, ?, 'x')",
        (file_id, path, project),
    )
    return file_id


@pytest.fixture
def store(tmp_path):
    """A (moving) and B (staying) both link S; only A links E; the target
    already holds a row for E's path; S relates to E both ways."""
    conn = d.get_connection(tmp_path / "m.db")
    d.ensure_initialized(conn)
    a = d.create_memory(conn, {"context": "A", "project_id": SRC})
    b = d.create_memory(conn, {"context": "B", "project_id": SRC})
    s, e = _file(conn, "/p/s", SRC), _file(conn, "/p/e", SRC)
    _file(conn, "/p/e", DST)
    for memory_id, file_id in ((a, s), (b, s), (a, e)):
        conn.execute(
            "INSERT INTO memory_files (memory_id, file_id, relationship) VALUES (?, ?, 'r')",
            (memory_id, file_id),
        )
    conn.execute("INSERT INTO file_relations VALUES (?, ?, 'imports')", (s, e))
    conn.execute("INSERT INTO file_relations VALUES (?, ?, 'imported_by')", (e, s))
    conn.commit()
    yield conn, a
    conn.close()


def test_links_repointed_counts_merged_and_copied_links(store):
    """A's link to E moves onto the target's row for E (a merge) and its
    link to S moves onto S's copy: two links put on another row. RED WHEN
    either kind is left out of the count."""
    conn, a = store
    result = d.rekey_project(conn, SRC, DST, dry_run=False, memory_ids=[a])
    assert result["links_repointed"] == 2, result
    assert result["files_copied"] == 1 and result["files_conflicted"] == 1, result


def test_a_staying_row_with_no_copy_keeps_its_edge(store):
    """T is linked only by the staying memory B, so it gets no copy; its
    relation to E, which merges into the target's row, is re-pointed there
    and kept, as a row moved in place keeps its edges. RED WHEN that edge is
    dropped and lost for good."""
    conn, a = store
    b = conn.execute("SELECT id FROM memories WHERE context = 'B'").fetchone()[0]
    t = _file(conn, "/p/t", SRC)
    conn.execute(
        "INSERT INTO memory_files (memory_id, file_id, relationship) VALUES (?, ?, 'r')", (b, t),
    )
    e = conn.execute("SELECT id FROM files WHERE path = '/p/e' AND project_id = ?", (SRC,)).fetchone()[0]
    et = conn.execute("SELECT id FROM files WHERE path = '/p/e' AND project_id = ?", (DST,)).fetchone()[0]
    conn.execute("INSERT INTO file_relations VALUES (?, ?, 'calls')", (t, e))
    conn.commit()
    d.rekey_project(conn, SRC, DST, dry_run=False, memory_ids=[a])
    assert conn.execute(
        "SELECT COUNT(*) FROM file_relations WHERE source_file = ? AND target_file = ? AND relationship = 'calls'",
        (t, et),
    ).fetchone()[0] == 1


def _crossing(conn):
    bucket = dict(conn.execute("SELECT id, project_id FROM files").fetchall())
    return [
        (source, target, kind)
        for source, target, kind in conn.execute("SELECT * FROM file_relations").fetchall()
        if bucket.get(source) != bucket.get(target)
    ]


def test_no_staying_row_gains_an_edge_into_the_target(store):
    """RED WHEN a merged target row takes a staying row's relation."""
    conn, a = store
    result = d.rekey_project(conn, SRC, DST, dry_run=False, memory_ids=[a])
    assert _crossing(conn) == []
    # Both of the merged row's relations had a staying row at the other end,
    # so neither was re-pointed.
    assert result["relations_repointed"] == 0, result
    # Control: S's copy under the target carries both of S's relations, to
    # E's row under the target, so the edges moved with it rather than being
    # dropped while the old bucket's pair survived.
    copy = conn.execute("SELECT id FROM files WHERE path = '/p/s' AND project_id = ?", (DST,)).fetchone()[0]
    target_e = conn.execute("SELECT id FROM files WHERE path = '/p/e' AND project_id = ?", (DST,)).fetchone()[0]
    edges = set(tuple(row) for row in conn.execute(
        "SELECT source_file, target_file, relationship FROM file_relations WHERE ? IN (source_file, target_file)",
        (copy,),
    ).fetchall())
    assert edges == {(copy, target_e, "imports"), (target_e, copy, "imported_by")}, edges


def test_a_one_project_graph_read_does_not_cross_the_kept_edge(tmp_path, monkeypatch, capfd):
    """A real `project-id rekey --only-placed-here --apply` moves the memory
    placed in this checkout and keeps the staying row's edge to the moved
    file, so one relation now joins the two buckets on purpose. A graph read
    scoped to either one bucket sees nothing across it (relations, related
    files, stats); the union of both is the positive control that does. RED
    WHEN a scoped read stops checking the far end's project."""
    from fixtures.identity_git import assert_outside_repository, make_repo
    from memory_cli_envelope import cli_envelope
    from scripts import graph

    assert_outside_repository(tmp_path)
    legacy, canonical = "widget", "github.com/o/widget"
    repo = make_repo(tmp_path / "work" / legacy, remote="https://github.com/o/widget.git")
    other = make_repo(tmp_path / "else" / legacy)
    moved, staying = repo / "e.py", other / "t.py"
    moved.write_text("x\n")
    staying.write_text("x\n")
    store = tmp_path / "m.db"
    conn = d.get_connection(store)
    d.ensure_initialized(conn)
    a = d.create_memory(conn, {"context": "A", "project_id": legacy})
    b = d.create_memory(conn, {"context": "B", "project_id": legacy})
    e, t = _file(conn, str(moved), legacy), _file(conn, str(staying), legacy)
    for memory_id, file_id in ((a, e), (b, t)):
        conn.execute(
            "INSERT INTO memory_files (memory_id, file_id, relationship) VALUES (?, ?, 'r')",
            (memory_id, file_id),
        )
    conn.execute("INSERT INTO file_relations VALUES (?, ?, 'calls')", (t, e))
    conn.commit()
    conn.close()
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    code, envelope = cli_envelope([
        "project-id", "rekey", f"--from={legacy}", f"--to={canonical}",
        "--only-placed-here", "--apply", "--db-path", str(store),
    ], capfd)
    assert code == 0, envelope
    conn = d.get_connection(store)
    try:
        # Control: the move left exactly one relation joining the buckets.
        crossing = conn.execute(
            "SELECT s.project_id, t.project_id FROM file_relations fr "
            "JOIN files s ON s.id = fr.source_file JOIN files t ON t.id = fr.target_file"
        ).fetchall()
        assert [tuple(row) for row in crossing] == [(legacy, canonical)], crossing
        both = (legacy, canonical)
        for scope in (legacy, canonical, (legacy,), (canonical,)):
            assert graph.get_file_relations(conn, str(staying), scope) == [], scope
            assert graph.get_file_relations(conn, str(moved), scope) == [], scope
            assert graph.get_related_files(conn, str(staying), scope) == [], scope
            assert graph.get_related_files(conn, str(moved), scope) == [], scope
            assert graph.get_graph_stats(conn, scope)["file_relations"] == 0, scope
        assert [row["path"] for row in graph.get_file_relations(conn, str(staying), both)] == [str(moved)]
        assert graph.get_related_files(conn, str(staying), both) == [str(moved)]
        assert graph.get_graph_stats(conn, both)["file_relations"] == 1
    finally:
        conn.close()
