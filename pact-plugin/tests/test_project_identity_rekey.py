"""The one-shot rekey: atomicity, collisions, vectors and CLI.

The rekey is the ONLY row-rewriting surface. Its dangerous states are a
PARTIAL move (k rows moved, N-k left) and a committed move whose auxiliary
rows (files, links, relations, vectors) did not follow.

Each arm names the defect it would catch.

Pinned in other modules: a store with no schema (`schema_absent`) and an
error that ends the transaction mid-move, in tests/test_store_rekey_contract.py;
the upper-bound vector count, in tests/test_rekey_vector_count_bound.py; the
sentence the CLI prints for vectors left behind, in
tests/test_memory_cli_refusal_reporting.py; the edges of a partial move, in
tests/test_partial_rekey_edges.py.
"""

from __future__ import annotations

import json
import shlex
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest
from fixtures.identity_git import (
    assert_outside_repository,
    make_repo,
    seed_session_evidence,
)
from scripts.database import (
    db_connection,
    ensure_initialized,
    rekey_project,
)
from scripts.database import (
    sqlite3 as db_sqlite3,
)
from scripts.memory_api import PACTMemory

from scripts import cli
from scripts import database as db

CANONICAL = "github.com/syn-labs/pact-plugin"
LEGACY = "PACT-prompt"


# ---------------------------------------------------------------------------
# Fixtures and seeding
# ---------------------------------------------------------------------------

@pytest.fixture
def rekey_env(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    repo = make_repo(
        tmp_path / LEGACY, remote="https://github.com/syn-labs/pact-plugin.git"
    )
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    yield SimpleNamespace(repo=repo, store=tmp_path / "rekey.db", tmp_path=tmp_path)


def _seed(env, memories, files=(), links=(), relations=()):
    with db_connection(env.store) as conn:
        ensure_initialized(conn)
        for memory_id, project in memories:
            conn.execute(
                "INSERT INTO memories "
                "(id, context, project_id, session_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    memory_id,
                    f"context {memory_id}",
                    project,
                    "s",
                    "2026-01-01T00:00:00+00:00",
                    "2026-01-01T00:00:00+00:00",
                ),
            )
        for file_id, path, project in files:
            conn.execute(
                "INSERT INTO files (id, path, project_id) VALUES (?, ?, ?)",
                (file_id, path, project),
            )
        for memory_id, file_id in links:
            conn.execute(
                "INSERT INTO memory_files (memory_id, file_id) VALUES (?, ?)",
                (memory_id, file_id),
            )
        for source, target in relations:
            conn.execute(
                "INSERT INTO file_relations (source_file, target_file, relationship) "
                "VALUES (?, ?, 'imports')",
                (source, target),
            )
        conn.commit()


def _rows(store):
    """A comparable snapshot of the row sets the rekey touches. Vectors are
    compared by the vector arms, which need the extension loaded."""
    with db_connection(store) as conn:
        ensure_initialized(conn)
        return {
            "memories": sorted(
                (row["id"], row["project_id"])
                for row in conn.execute("SELECT id, project_id FROM memories")
            ),
            "files": sorted(
                (row["id"], row["path"], row["project_id"])
                for row in conn.execute("SELECT id, path, project_id FROM files")
            ),
            "links": sorted(
                (row["memory_id"], row["file_id"])
                for row in conn.execute("SELECT memory_id, file_id FROM memory_files")
            ),
            "relations": sorted(
                (row["source_file"], row["target_file"], row["relationship"])
                for row in conn.execute(
                    "SELECT source_file, target_file, relationship FROM file_relations"
                )
            ),
        }


# ---------------------------------------------------------------------------
# Dry-run, apply, no-op
# ---------------------------------------------------------------------------

class TestRekeyLifecycle:
    def test_dry_run_changes_no_row_and_reports_the_apply_counters(self, rekey_env):
        """Catches a dry run that either writes or estimates differently from
        the apply it claims to preview."""
        _seed(
            rekey_env,
            [("m1", LEGACY), ("m2", LEGACY)],
            # f1 merges into the target's row of its path, which re-points
            # its relation: work the dry run does and must roll back.
            files=[
                ("f1", "src/a.py", LEGACY),
                ("f2", "src/a.py", CANONICAL),
                ("f3", "src/b.py", LEGACY),
            ],
            relations=[("f1", "f3")],
        )
        before = _rows(rekey_env.store)
        with db_connection(rekey_env.store) as conn:
            planned = rekey_project(conn, LEGACY, CANONICAL, dry_run=True)
        assert _rows(rekey_env.store) == before, "the dry run wrote rows"
        assert planned["memories"] == 2
        assert planned["dry_run"] is True

        with db_connection(rekey_env.store) as conn:
            applied = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
        assert {k: v for k, v in applied.items() if k != "dry_run"} == {
            k: v for k, v in planned.items() if k != "dry_run"
        }, "the dry-run counters differ from the apply"

    def test_apply_moves_the_whole_partition_and_a_second_apply_is_a_noop(
        self, rekey_env
    ):
        """Catches a partially-moving rekey and a non-idempotent one."""
        _seed(
            rekey_env,
            [("m1", LEGACY), ("m2", LEGACY)],
            files=[("f1", "src/a.py", LEGACY)],
        )
        with db_connection(rekey_env.store) as conn:
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
        assert counters["memories"] == 2
        with db_connection(rekey_env.store) as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM memories WHERE project_id = ?", (LEGACY,)
            ).fetchone()[0] == 0
            assert conn.execute(
                "SELECT COUNT(*) FROM memories WHERE project_id = ?", (CANONICAL,)
            ).fetchone()[0] == 2

        with db_connection(rekey_env.store) as conn:
            second = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
        assert second["memories"] == 0
        assert second["files_in_place"] == 0
        assert second["files_conflicted"] == 0

    def test_rekeying_into_a_populated_target_is_not_an_error(self, rekey_env):
        """Both buckets populated is a NORMAL state, not a conflict.

        The union serves a store holding canonical rows beside a legacy bucket
        every day; the rekey must sum them, not refuse. RED WHEN the target's
        existing rows make the command error or discard either side.
        """
        _seed(
            rekey_env,
            [("l1", LEGACY), ("l2", LEGACY), ("c1", CANONICAL)],
        )
        with db_connection(rekey_env.store) as conn:
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
        assert counters["memories"] == 2
        with db_connection(rekey_env.store) as conn:
            canonical = conn.execute(
                "SELECT COUNT(*) FROM memories WHERE project_id = ?", (CANONICAL,)
            ).fetchone()[0]
            legacy = conn.execute(
                "SELECT COUNT(*) FROM memories WHERE project_id = ?", (LEGACY,)
            ).fetchone()[0]
        assert (legacy, canonical) == (0, 3), (
            f"the merge lost or refused rows: legacy={legacy}, canonical={canonical}"
        )

    def test_the_store_refuses_a_basename_target_without_the_cli(self, rekey_env):
        """The store's own refusal, reached without the CLI's check in front
        of it. RED WHEN `rekey_project` accepts a non-canonical target: the
        CLI refuses one first, so no CLI arm can see the store accept it."""
        _seed(rekey_env, [("m1", LEGACY)])
        with db_connection(rekey_env.store) as conn:
            with pytest.raises(ValueError, match="canonical"):
                rekey_project(conn, LEGACY, "just-a-folder", dry_run=False)
        with db_connection(rekey_env.store) as conn:
            assert conn.execute(
                "SELECT project_id FROM memories WHERE id = 'm1'"
            ).fetchone()[0] == LEGACY

    def test_from_equals_to_moves_nothing_and_reports_the_bucket(self, rekey_env):
        """A no-op moves nothing; its `memories` is the bucket's row count,
        so a bucket that holds rows does not read as empty."""
        _seed(rekey_env, [("m1", LEGACY)])
        before = _rows(rekey_env.store)
        with db_connection(rekey_env.store) as conn:
            counters = rekey_project(conn, LEGACY, LEGACY, dry_run=False)
        assert counters["memories"] == 1
        assert _rows(rekey_env.store) == before

    def test_null_project_rows_are_never_moved_and_are_reported(self, rekey_env):
        """Catches a rekey that sweeps the NULL bucket into a project, and a
        report that sums NULL memories and NULL files into one number."""
        _seed(
            rekey_env,
            [("m1", LEGACY), ("n1", None), ("n2", None)],
            files=[("f-null", "src/x.py", None)],
        )
        with db_connection(rekey_env.store) as conn:
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
            # Unequal counts, so a counter read from the other table differs.
            assert counters["null_project_memories"] == 2
            assert counters["null_project_files"] == 1
            assert conn.execute(
                "SELECT project_id FROM memories WHERE id = 'n1'"
            ).fetchone()[0] is None


# ---------------------------------------------------------------------------
# One transaction, never a partial move
# ---------------------------------------------------------------------------

class TestRekeyAtomicity:
    def test_a_connection_with_an_open_transaction_is_refused(self, rekey_env):
        """The rekey owns its transaction. RED WHEN it runs inside a caller's
        open transaction, whose commit or rollback would then decide the
        move, or it ends that transaction itself."""
        _seed(rekey_env, [("m1", LEGACY)])
        before = _rows(rekey_env.store)
        with db_connection(rekey_env.store) as conn:
            conn.execute("UPDATE memories SET context = 'pending' WHERE id = 'm1'")
            assert conn.in_transaction
            with pytest.raises(ValueError, match="open transaction"):
                rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
            assert conn.in_transaction, "the refusal ended the caller's transaction"
            conn.rollback()
        assert _rows(rekey_env.store) == before

    def test_a_failure_mid_move_leaves_the_old_partition_intact(self, rekey_env):
        """THE EITHER/OR ARM. A trigger aborts the files UPDATE after the
        memories UPDATE has run; the transaction must roll BOTH back.

        A test that only asserts 'an exception was raised' passes while the
        memories update stays committed — the partial move this guards.
        """
        _seed(
            rekey_env,
            [("m1", LEGACY), ("m2", LEGACY)],
            files=[("f1", "src/a.py", LEGACY)],
        )
        with db_connection(rekey_env.store) as conn:
            conn.execute(
                "CREATE TRIGGER abort_file_update BEFORE UPDATE ON files "
                "BEGIN SELECT RAISE(ABORT, 'injected-mid-rekey'); END"
            )
            conn.commit()

        # ROW IDS, NOT ONLY COUNTS: a move that swapped which rows moved, or
        # duplicated an id across buckets, keeps the counts and would pass a
        # count-only arm. The snapshot is taken AFTER the trigger exists so
        # the comparison is of the data the failed rekey touched.
        before = _rows(rekey_env.store)
        with db_connection(rekey_env.store) as conn, pytest.raises(
            db_sqlite3.IntegrityError, match="injected-mid-rekey"
        ):
            rekey_project(conn, LEGACY, CANONICAL, dry_run=False)

        assert _rows(rekey_env.store) == before, (
            "partial move: the row-id snapshot changed across a rolled-back "
            "apply; the crash must leave the old partition's rows as they were "
            "OR the new one complete"
        )

    @pytest.mark.parametrize("event", ["INSERT", "UPDATE"], ids=["copy", "in-place"])
    def test_a_failure_mid_subset_move_leaves_the_bucket_intact(self, rekey_env, event):
        """The same either/or for a subset move (`memory_ids`, which
        --only-placed-here runs): the shared file row is copied and the moved
        memory's own row updated after the memories UPDATE, and a fault in
        either rolls the whole move back. One fault per arm, so the later
        statement's fault is reached with the earlier one's work done."""
        _seed(
            rekey_env,
            [("m1", LEGACY), ("m2", LEGACY)],
            files=[("f-own", "src/a.py", LEGACY), ("f-shared", "src/s.py", LEGACY)],
            links=[("m1", "f-own"), ("m1", "f-shared"), ("m2", "f-shared")],
        )
        with db_connection(rekey_env.store) as conn:
            conn.execute(
                f"CREATE TRIGGER abort_file_{event.lower()} BEFORE {event} ON files "
                "BEGIN SELECT RAISE(ABORT, 'injected-mid-subset'); END"
            )
            conn.commit()
        before = _rows(rekey_env.store)
        with db_connection(rekey_env.store) as conn, pytest.raises(
            db_sqlite3.IntegrityError, match="injected-mid-subset"
        ):
            rekey_project(conn, LEGACY, CANONICAL, dry_run=False, memory_ids=["m1"])
        assert _rows(rekey_env.store) == before, "a subset move committed part of itself"

    def test_a_failure_in_apply_can_be_retried_to_a_complete_move(self, rekey_env):
        """The other half of the either/or: after removing the fault the same
        call completes, so the failed run left no poisoned state."""
        _seed(
            rekey_env,
            [("m1", LEGACY)],
            files=[("f1", "src/a.py", LEGACY)],
        )
        with db_connection(rekey_env.store) as conn:
            conn.execute(
                "CREATE TRIGGER abort_file_update BEFORE UPDATE ON files "
                "BEGIN SELECT RAISE(ABORT, 'injected-before-retry'); END"
            )
            conn.commit()
        with db_connection(rekey_env.store) as conn, pytest.raises(
            db_sqlite3.IntegrityError, match="injected-before-retry"
        ):
            rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
        with db_connection(rekey_env.store) as conn:
            conn.execute("DROP TRIGGER abort_file_update")
            conn.commit()
        with db_connection(rekey_env.store) as conn:
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
            assert counters["memories"] == 1
            # The move itself, not only its report: both rows are in the target.
            assert conn.execute("SELECT project_id FROM memories WHERE id = 'm1'").fetchone()[0] == CANONICAL
            assert conn.execute("SELECT project_id FROM files WHERE id = 'f1'").fetchone()[0] == CANONICAL


# ---------------------------------------------------------------------------
# The UNIQUE(path, project_id) collision
# ---------------------------------------------------------------------------

class TestFilesCollision:
    def test_a_path_on_both_sides_is_merged_and_links_are_repointed(self, rekey_env):
        """Catches the naive UPDATE that violates UNIQUE(path, project_id), and
        a merge that deletes the old row before moving its links."""
        _seed(
            rekey_env,
            [("m1", LEGACY)],
            files=[
                ("f-old", "src/x.py", LEGACY),
                ("f-new", "src/x.py", CANONICAL),
                ("f-other", "src/other.py", CANONICAL),
            ],
            links=[("m1", "f-old")],
            relations=[("f-old", "f-other")],
        )
        with db_connection(rekey_env.store) as conn:
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
            assert counters["files_conflicted"] == 1
            assert conn.execute(
                "SELECT COUNT(*) FROM files WHERE path = 'src/x.py'"
            ).fetchone()[0] == 1
            assert conn.execute(
                "SELECT file_id FROM memory_files WHERE memory_id = 'm1'"
            ).fetchone()[0] == "f-new"
            assert conn.execute(
                "SELECT target_file FROM file_relations WHERE source_file = 'f-new'"
            ).fetchone()[0] == "f-other"
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    def test_an_orphan_link_or_relation_does_not_block_the_merge(self, rekey_env):
        """An older store can hold a link whose memory is gone and a relation
        whose other file is gone. The merge drops them with the old row
        instead of copying them, so the move runs. RED WHEN copying an orphan
        fails the move with an IntegrityError."""
        _seed(
            rekey_env,
            [("m1", LEGACY)],
            files=[
                ("f-old", "src/x.py", LEGACY),
                ("f-new", "src/x.py", CANONICAL),
                ("f-other", "src/other.py", CANONICAL),
            ],
            links=[("m1", "f-old")],
            relations=[("f-old", "f-other")],
        )
        raw = db_sqlite3.connect(str(rekey_env.store))
        raw.execute("PRAGMA foreign_keys = OFF")
        raw.execute("INSERT INTO memory_files (memory_id, file_id) VALUES ('ghost', 'f-old')")
        raw.execute(
            "INSERT INTO file_relations (source_file, target_file, relationship) "
            "VALUES ('f-old', 'f-gone', 'imports'), ('f-gone2', 'f-old', 'imports')"
        )
        raw.commit()
        raw.close()
        with db_connection(rekey_env.store) as conn:
            plan = rekey_project(conn, LEGACY, CANONICAL, dry_run=True)
            assert plan["memories"] == 1, plan
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
            assert counters["memories"] == 1, counters
            assert conn.execute(
                "SELECT file_id FROM memory_files WHERE memory_id = 'm1'"
            ).fetchone()[0] == "f-new"
            assert conn.execute(
                "SELECT COUNT(*) FROM memory_files WHERE memory_id = 'ghost'"
            ).fetchone()[0] == 0
            assert conn.execute(
                "SELECT COUNT(*) FROM file_relations WHERE 'f-old' IN (source_file, target_file) "
                "OR target_file = 'f-gone' OR source_file = 'f-gone2'"
            ).fetchone()[0] == 0
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


# ---------------------------------------------------------------------------
# Vectors follow the rekey, or are reported pending
# ---------------------------------------------------------------------------

def _vec_store(env):
    """A store with a REAL vec0 table (dimension 3, no embedding model needed),
    or a skip where the sqlite-vec extension is not installed. The code under
    test is the rekey's delete+insert, not schema sizing.
    """
    pytest.importorskip("sqlite_vec", reason="the sqlite-vec extension is not installed here")
    conn = db_sqlite3.connect(str(env.store))
    conn.row_factory = db_sqlite3.Row
    # As the store's own connections run: a move that breaks a reference fails.
    conn.execute("PRAGMA foreign_keys = ON")
    from helpers import create_test_schema
    from test_store_rekey_contract import TEST_VEC_DDL  # compared with production's table there

    create_test_schema(conn)
    conn.enable_load_extension(True)
    import sqlite_vec

    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    conn.execute(TEST_VEC_DDL)
    conn.execute(
        "INSERT INTO memories "
        "(id, context, project_id, session_id, created_at, updated_at) "
        "VALUES ('m1', 'ctx', ?, 's', '2026-01-01T00:00:00+00:00', "
        "'2026-01-01T00:00:00+00:00')",
        (LEGACY,),
    )
    blob = struct.pack("3f", 0.1, 0.2, 0.3)
    conn.execute(
        "INSERT INTO vec_memories (memory_id, project_id, embedding) VALUES (?, ?, ?)",
        ("m1", LEGACY, blob),
    )
    conn.commit()
    return conn, blob


class TestVectorMove:
    def test_the_embedding_blob_moves_to_the_target_partition(
        self, rekey_env
    ):
        """Catches a rekey that drops vectors (semantic search silently loses
        the memory) or re-embeds them (wasted work and possible drift)."""
        conn, blob = _vec_store(rekey_env)
        try:
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
            row = conn.execute(
                "SELECT project_id, embedding FROM vec_memories WHERE memory_id = 'm1'"
            ).fetchone()
            assert counters["vectors_moved"] == 1
            assert row["project_id"] == CANONICAL
            assert bytes(row["embedding"]) == blob
        finally:
            conn.close()

    def test_a_dry_run_counts_the_vector_move_and_rolls_it_back(
        self, rekey_env
    ):
        """A dry run moves the vector inside its savepoint, so it reports the
        apply's `vectors_moved`, then rolls the move back. Catches a dry run
        that leaves the vector under the target partition, and one that skips
        the vector work and under-reports what an apply would move."""
        conn, blob = _vec_store(rekey_env)
        try:
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=True)
            row = conn.execute(
                "SELECT project_id, embedding FROM vec_memories WHERE memory_id = 'm1'"
            ).fetchone()
            assert counters["vectors_moved"] == 1
            assert counters["vectors_pending"] == 0
            assert row["project_id"] == LEGACY
            assert bytes(row["embedding"]) == blob
        finally:
            conn.close()

    def test_a_memory_without_a_vector_row_is_skipped_not_pending(
        self, rekey_env
    ):
        """A MISSING vector is a skip, never a pending repair.

        The catch-up repairs a row that exists but could not be moved; it
        cannot repair one that never existed. Counting a skip as pending
        reports a permanent backlog. RED WHEN the `vector is None` branch
        increments `vectors_pending` (or fails the move).
        """
        conn, _blob = _vec_store(rekey_env)
        # A second memory under the same bucket with NO vec row.
        conn.execute(
            "INSERT INTO memories "
            "(id, context, project_id, session_id, created_at, updated_at) "
            "VALUES ('m2', 'ctx2', ?, 's', "
            "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
            (LEGACY,),
        )
        conn.commit()
        try:
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
            assert counters["memories"] == 2
            assert counters["vectors_moved"] == 1
            assert counters["vectors_pending"] == 0, (
                "a memory with no vector row was reported as a pending repair"
            )
        finally:
            conn.close()

    def test_an_unopenable_vector_table_reports_pending_not_success(
        self, rekey_env, monkeypatch
    ):
        """Catches a silent claim that vectors followed when the extension
        could not be loaded; catch-up repairs pending rows."""
        conn, _ = _vec_store(rekey_env)
        monkeypatch.setattr(db, "SQLITE_EXTENSIONS_ENABLED", False)
        try:
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
            assert counters["vectors_moved"] == 0
            assert counters["vectors_pending"] == 1
            # The count is an upper bound, and the CLI's sentence says so.
            assert counters["vectors_unread"] is True
            assert cli._vectors_left_behind(
                counters["vectors_pending"], counters["vectors_unread"]
            ).startswith("Up to 1 moved memory kept its search vector")
            assert conn.execute(
                "SELECT project_id FROM vec_memories WHERE memory_id = 'm1'"
            ).fetchone()[0] == LEGACY
        finally:
            conn.close()

    def test_one_vector_whose_move_fails_is_pending_and_keeps_its_place(
        self, rekey_env
    ):
        """Two memories with vectors; writing m1's vector under the target
        fails while the transaction stays open. The move goes on: m1's vector
        is restored under the old id and counted pending, m2's moves. RED
        WHEN one failed vector ends the whole move, is left deleted, or is
        counted as moved."""
        conn, blob = _vec_store(rekey_env)
        other = struct.pack("3f", 0.4, 0.5, 0.6)
        conn.execute(
            "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
            "VALUES ('m2', 'ctx', ?, 's', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
            (LEGACY,),
        )
        conn.execute(
            "INSERT INTO vec_memories (memory_id, project_id, embedding) VALUES (?, ?, ?)",
            ("m2", LEGACY, other),
        )
        conn.commit()

        class FailsOneVectorInsert:
            def __init__(self, conn):
                self._conn = conn

            def __getattr__(self, name):
                return getattr(self._conn, name)

            def execute(self, sql, *args):
                if sql.startswith("INSERT INTO vec_memories") and args[0][0] == "m1":
                    raise db_sqlite3.OperationalError("injected vector failure")
                return self._conn.execute(sql, *args)

        try:
            counters = rekey_project(
                FailsOneVectorInsert(conn), LEGACY, CANONICAL, dry_run=False
            )
            assert (
                counters["memories"], counters["vectors_moved"],
                counters["vectors_pending"], counters["vectors_unread"],
            ) == (2, 1, 1, False), counters
            rows = {
                row["memory_id"]: (row["project_id"], bytes(row["embedding"]))
                for row in conn.execute("SELECT memory_id, project_id, embedding FROM vec_memories")
            }
            assert rows == {"m1": (LEGACY, blob), "m2": (CANONICAL, other)}, rows
            assert [row[0] for row in conn.execute("SELECT project_id FROM memories")] == [
                CANONICAL, CANONICAL,
            ]
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# CLI: show, candidates, dry-run, apply, exit codes
# ---------------------------------------------------------------------------

def _cli(argv, capfd):
    with pytest.raises(SystemExit) as excinfo:
        cli.main(argv)
    captured = capfd.readouterr()
    # Success envelopes go to stdout; error envelopes go to stderr (the
    # envelope discipline keeps diagnostics off the channel a caller parses).
    text = captured.out.strip() or captured.err.strip()
    payload = json.loads(text) if text else None
    return excinfo.value.code, payload


class TestCliSurface:
    def test_show_reports_identity_shape_source_scope_and_counts(
        self, rekey_env, capfd
    ):
        """Catches a show that reports only the canonical count or omits the
        provenance fields a mis-scope diagnosis needs."""
        _seed(
            rekey_env,
            [("l1", LEGACY), ("c1", CANONICAL)],
        )
        # The legacy row is this checkout's own: a recorded session of it
        # wrote it, which is what admits an unverified bucket to the scope.
        # The config root is conftest's per-test sandbox (`tmp_path/home/
        # .claude`); naming it makes the helper refuse to write anywhere else.
        seed_session_evidence(
            rekey_env.tmp_path / "home" / ".claude", rekey_env.repo, "s"
        )
        code, payload = _cli(
            ["project-id", "show", "--db-path", str(rekey_env.store)], capfd
        )
        assert code == 0
        result = payload["result"]
        assert result["project_id"] == CANONICAL
        assert result["id_shape"] == "canonical"
        assert result["source"] == "origin remote"
        assert result["read_scope"] == [CANONICAL, LEGACY]
        # The disclosure shape must carry BOTH ambiguity and exclusion: the
        # operator deciding whether to move a bucket needs to see that the
        # gate did not merge two case-variant ids and that nothing was silently
        # excluded.
        assert {"ambiguous", "excluded", "included", "verified"} <= set(
            result["legacy_scope"]
        )
        assert result["legacy_scope"]["ambiguous"] == []
        assert result["legacy_scope"]["excluded"] is False
        counts = {item["id"]: item["memory_count"] for item in result["candidates"]}
        assert counts == {CANONICAL: 1, LEGACY: 1}

    def test_candidates_lists_every_bucket_with_the_literal_command(
        self, rekey_env, capfd
    ):
        """Catches a candidates list that omits a bucket, prints a command
        for a bucket that is not this checkout's, or prints one that cannot
        be run as written against the store it was read from."""
        _seed(rekey_env, [("l1", LEGACY), ("f1", "foreign")])
        code, payload = _cli(
            [
                "project-id",
                "rekey",
                "--candidates",
                "--db-path",
                str(rekey_env.store),
            ],
            capfd,
        )
        assert code == 0
        candidates = {item["id"]: item for item in payload["result"]["candidates"]}
        assert set(candidates) == {LEGACY, "foreign"}
        # A command only for this checkout's own candidate; another bucket
        # gets none, because a printed command is read as advice to run it.
        assert candidates[LEGACY]["relation"] == "legacy_candidate"
        assert candidates["foreign"]["relation"] == "other"
        assert candidates["foreign"]["rekey"] is None
        # THE RUNNABLE FORM, against the store the candidates were read from,
        # naming its target.
        argv = shlex.split(candidates[LEGACY]["rekey"])
        assert argv[0] == "python3", argv
        assert argv[1].endswith("cli.py") and Path(argv[1]).is_absolute(), argv
        assert argv[2:6] == [
            "project-id", "rekey", f"--from={LEGACY}", f"--to={CANONICAL}",
        ], argv
        assert f"--db-path={rekey_env.store}" in argv, argv

    def test_rekey_dry_run_then_apply_then_noop(self, rekey_env, capfd):
        """Catches a dry run that moves the row, an apply that leaves it, and
        a second apply that reports a move again."""
        _seed(rekey_env, [("l1", LEGACY)])
        # A recorded session of this checkout wrote the row, which admits the
        # bucket to reads; a bucket read on session evidence alone moves only
        # with an explicit --to.
        seed_session_evidence(
            rekey_env.tmp_path / "home" / ".claude", rekey_env.repo, "s"
        )
        code, payload = _cli(
            [
                "project-id",
                "rekey",
                "--from",
                LEGACY,
                "--to",
                CANONICAL,
                "--db-path",
                str(rekey_env.store),
            ],
            capfd,
        )
        assert code == 0 and payload["result"]["dry_run"] is True
        assert payload["result"]["memories"] == 1
        with db_connection(rekey_env.store) as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM memories WHERE project_id = ?", (LEGACY,)
            ).fetchone()[0] == 1

        code, payload = _cli(
            [
                "project-id",
                "rekey",
                "--from",
                LEGACY,
                "--to",
                CANONICAL,
                "--apply",
                "--db-path",
                str(rekey_env.store),
            ],
            capfd,
        )
        assert code == 0 and payload["result"]["memories"] == 1
        with db_connection(rekey_env.store) as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM memories WHERE project_id = ?", (LEGACY,)
            ).fetchone()[0] == 0

        code, payload = _cli(
            [
                "project-id",
                "rekey",
                "--from",
                LEGACY,
                "--to",
                CANONICAL,
                "--apply",
                "--db-path",
                str(rekey_env.store),
            ],
            capfd,
        )
        assert code == 0 and payload["result"]["memories"] == 0

    @pytest.mark.parametrize("before_action", [True, False])
    def test_db_path_before_or_after_the_action_names_the_store(
        self, rekey_env, capfd, monkeypatch, before_action
    ):
        """RED WHEN the action's own --db-path default overwrites the value
        given before the action, so the command reads the default store."""
        default_dir = rekey_env.tmp_path / "default-store"
        monkeypatch.setenv("PACT_TEST_MEMORY_DIR", str(default_dir))
        _seed(rekey_env, [("l1", LEGACY)])
        seed_session_evidence(
            rekey_env.tmp_path / "home" / ".claude", rekey_env.repo, "s"
        )
        store = ["--db-path", str(rekey_env.store)]

        def argv(action, *rest):
            if before_action:
                return ["project-id", *store, action, *rest]
            return ["project-id", action, *rest, *store]

        code, payload = _cli(argv("show"), capfd)
        assert code == 0 and not payload["result"].get("store_absent"), payload
        assert LEGACY in [c["id"] for c in payload["result"]["candidates"]], payload
        rekey = ("--from", LEGACY, "--to", CANONICAL)
        code, payload = _cli(argv("rekey", *rekey), capfd)
        assert code == 0 and payload["result"]["dry_run"] is True, payload
        assert payload["result"]["memories"] == 1, payload
        code, payload = _cli(argv("rekey", *rekey, "--apply"), capfd)
        assert code == 0 and payload["result"]["memories"] == 1, payload
        with db_connection(rekey_env.store) as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM memories WHERE project_id = ?", (CANONICAL,)
            ).fetchone()[0] == 1
        assert not default_dir.exists()

    def test_a_non_canonical_target_is_bad_input(self, rekey_env, capfd):
        """Catches a rekey that moves rows into a basename bucket."""
        _seed(rekey_env, [("l1", LEGACY)])
        code, payload = _cli(
            [
                "project-id",
                "rekey",
                "--from",
                LEGACY,
                "--to",
                "just-a-folder",
                "--apply",
                "--db-path",
                str(rekey_env.store),
            ],
            capfd,
        )
        assert code == 2
        assert payload["ok"] is False
        assert payload["error"] == "INVALID_INPUT", payload
        assert "--to is not a canonical id" in payload["message"], payload
        with db_connection(rekey_env.store) as conn:
            assert conn.execute(
                "SELECT project_id FROM memories WHERE id = 'l1'"
            ).fetchone()[0] == LEGACY, "the refused rekey moved the row"

    def test_no_canonical_target_refuses_with_exit_1(self, rekey_env, capfd, monkeypatch):
        """A detected BASENAME is the bucket to leave, never a target."""
        _seed(rekey_env, [("l1", LEGACY)])
        umbrella = rekey_env.tmp_path / "umbrella"
        umbrella.mkdir()
        monkeypatch.chdir(umbrella)
        code, payload = _cli(
            [
                "project-id",
                "rekey",
                "--from",
                LEGACY,
                "--db-path",
                str(rekey_env.store),
            ],
            capfd,
        )
        assert code == 1
        assert payload["ok"] is False
        assert payload["error"] == "PROJECT_IDENTITY_UNRESOLVED", payload
        with db_connection(rekey_env.store) as conn:
            assert conn.execute(
                "SELECT project_id FROM memories WHERE id = 'l1'"
            ).fetchone()[0] == LEGACY, "the refused rekey moved the row"

    def test_dry_run_and_apply_are_mutually_exclusive(self, rekey_env, capfd):
        """Catches the two flags given together being read as one of them:
        the command is bad input and the row stays where it was."""
        _seed(rekey_env, [("l1", LEGACY)])
        code, payload = _cli(
            [
                "project-id",
                "rekey",
                "--from",
                LEGACY,
                "--dry-run",
                "--apply",
                "--db-path",
                str(rekey_env.store),
            ],
            capfd,
        )
        assert code == 2
        assert payload["error"] == "INVALID_INPUT", payload
        assert "mutually exclusive" in payload["message"], payload
        with db_connection(rekey_env.store) as conn:
            assert conn.execute(
                "SELECT project_id FROM memories WHERE id = 'l1'"
            ).fetchone()[0] == LEGACY, "the refused rekey moved the row"

# ---------------------------------------------------------------------------
# The reported incident flow, end to end
# ---------------------------------------------------------------------------

class TestOldFolderNameRowsReachableAfterRekey:
    def test_show_candidates_then_rekey_makes_the_old_name_rows_reachable(
        self, tmp_path, monkeypatch, capfd
    ):
        """The reported incident as an end-to-end flow.

        Rows live under the OLD folder name (`PACT-prompt`) while the current
        checkout is `PACT-Plugin`, so the derived read union cannot reach
        them. `project-id show` must name the bucket, `rekey --apply` must
        move it, and the canonical read must then return the rows, with none
        left under the old name.

        RED WHEN: `show` omits the bucket, the rekey is a no-op, or rows are
        still filed under the old name after it.
        """
        assert_outside_repository(tmp_path)
        repo = make_repo(
            tmp_path / "PACT-Plugin",
            remote="https://github.com/syn-labs/pact-plugin.git",
        )
        monkeypatch.chdir(repo)
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
        env = SimpleNamespace(
            repo=repo, store=tmp_path / "incident.db", tmp_path=tmp_path
        )
        _seed(env, [("old1", "PACT-prompt"), ("old2", "PACT-prompt")])

        memory = PACTMemory(session_id="s", db_path=env.store)
        assert memory.list(limit=10) == [], (
            "the pre-rekey read reached the old-name bucket; this fixture is "
            "not the incident shape"
        )

        code, payload = _cli(
            ["project-id", "show", "--db-path", str(env.store)], capfd
        )
        assert code == 0
        candidates = {item["id"]: item for item in payload["result"]["candidates"]}
        assert "PACT-prompt" in candidates, (
            f"show --candidates did not name the old bucket: {candidates}"
        )
        assert candidates["PACT-prompt"]["memory_count"] == 2

        # The bucket is NOT this checkout's own folder name and nothing places
        # it here, so the operator names the target and confirms the rows are
        # this repository's with --from-another-repository.
        code, payload = _cli(
            [
                "project-id",
                "rekey",
                "--from",
                "PACT-prompt",
                "--to",
                CANONICAL,
                "--from-another-repository",
                "--apply",
                "--db-path",
                str(env.store),
            ],
            capfd,
        )
        assert code == 0
        assert payload["result"]["memories"] == 2

        memory = PACTMemory(session_id="s", db_path=env.store)
        assert sorted(item.id for item in memory.list(limit=10)) == [
            "old1",
            "old2",
        ], "the canonical read did not return the moved rows"
        with db_connection(env.store) as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM memories WHERE project_id = 'PACT-prompt'"
            ).fetchone()[0] == 0, "rows are still filed under the old name"

    def test_the_read_scope_drops_a_legacy_bucket_once_its_rows_moved(
        self, rekey_env, capfd
    ):
        """A bucket this checkout's own sessions wrote is read beside the
        canonical id until the rekey empties it. RED WHEN the scope before
        the move lacks the bucket (the fixture is then no read union), or the
        scope after it still names the bucket."""
        _seed(rekey_env, [("l1", LEGACY)])
        seed_session_evidence(
            rekey_env.tmp_path / "home" / ".claude", rekey_env.repo, "s"
        )

        def scope():
            return PACTMemory(session_id="s", db_path=rekey_env.store)._read_project_scopes()

        assert scope() == (CANONICAL, LEGACY)
        code, payload = _cli(
            ["project-id", "rekey", "--from", LEGACY, "--to", CANONICAL, "--apply",
             "--db-path", str(rekey_env.store)],
            capfd,
        )
        assert code == 0 and payload["result"]["memories"] == 1, payload
        assert scope() == (CANONICAL,)


# ---------------------------------------------------------------------------
# What the link and relation counters count
# ---------------------------------------------------------------------------

class TestRekeyCounterMeaning:
    """`links_repointed` and `relations_repointed` have documented meanings.

    A counter nobody asserts is free to drift, and a drifted counter is worse
    than an absent one: it reports a move that did not happen, or hides one
    that did. The arms of this class are the specification of both counters:
    a kept edge, a dropped orphan and an incident edge each have one.
    """

    def test_links_repointed_counts_every_examined_memory_link(self, rekey_env):
        """Two memories linked to a retiring file row whose path already
        exists under the target; one of them is linked to the target's row
        too, with the same relationship.

        `links_repointed` counts the links on file rows MERGED into an
        existing target row, so both links are counted although only one
        link row is written (the other pair is already there, and nothing is
        lost). RED WHEN the counter reports the link rows written (1) or one
        per merged file row (1), a same-relationship pair is counted as a
        conflict, or the links do not follow.
        """
        _seed(
            rekey_env,
            [("m1", LEGACY), ("m2", LEGACY)],
            files=[
                ("f-old", "src/x.py", LEGACY),
                ("f-new", "src/x.py", CANONICAL),
            ],
            links=[("m1", "f-old"), ("m2", "f-old"), ("m1", "f-new")],
        )
        with db_connection(rekey_env.store) as conn:
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
            assert counters["links_repointed"] == 2, counters
            assert counters["links_conflicted"] == 0, counters
            linked = sorted(
                tuple(row)
                for row in conn.execute("SELECT memory_id, file_id FROM memory_files")
            )
        assert linked == [("m1", "f-new"), ("m2", "f-new")], (
            "the counter claimed two repointed links but the rows did not "
            f"follow: {linked!r}"
        )

    def test_links_conflicted_counts_a_dropped_relationship(self, rekey_env):
        """The documented loss: the target already names the pair, differently.

        `memory_files` is keyed by `(memory_id, file_id)`, so the target's row
        wins and the retiring link's RELATIONSHIP is dropped. `INSERT OR
        IGNORE` used to hide that; `links_conflicted` makes it visible while
        `links_repointed` still counts the link, because it sat on a merged
        row. RED WHEN the conflict count stays 0 or the target's relationship
        is overwritten.
        """
        _seed(
            rekey_env,
            [("m1", LEGACY)],
            files=[
                ("f-old", "src/x.py", LEGACY),
                ("f-new", "src/x.py", CANONICAL),
            ],
            links=[("m1", "f-old")],  # default relationship: 'modified'
        )
        with db_connection(rekey_env.store) as conn:
            # The target already names the same pair with a DIFFERENT type.
            conn.execute(
                "INSERT INTO memory_files (memory_id, file_id, relationship) "
                "VALUES ('m1', 'f-new', 'created')"
            )
            conn.commit()
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
            assert counters["links_repointed"] == 1, counters
            assert counters["links_conflicted"] == 1, counters
            rows = [
                tuple(row)
                for row in conn.execute(
                    "SELECT file_id, relationship FROM memory_files "
                    "WHERE memory_id = 'm1'"
                )
            ]
        assert rows == [("f-new", "created")], (
            "the target's relationship did not win, or the dropped link "
            f"survived: {rows!r}"
        )

    def test_relations_repointed_counts_only_edges_that_existed_and_survive(self, rekey_env):
        """Merging f-old into f-new repoints its one live relation; two orphan
        relations (their other file gone) are dropped and not counted. RED
        WHEN relations_repointed counts the dropped orphans."""
        _seed(
            rekey_env,
            [("m1", LEGACY)],
            files=[
                ("f-old", "src/x.py", LEGACY),
                ("f-new", "src/x.py", CANONICAL),
                ("f-other", "src/other.py", CANONICAL),
            ],
            links=[("m1", "f-old")],
            relations=[("f-old", "f-other")],
        )
        raw = db_sqlite3.connect(str(rekey_env.store))
        raw.execute("PRAGMA foreign_keys = OFF")
        raw.execute(
            "INSERT INTO file_relations (source_file, target_file, relationship) "
            "VALUES ('f-old', 'f-gone', 'imports'), ('f-gone2', 'f-old', 'imports')"
        )
        raw.commit()
        raw.close()
        with db_connection(rekey_env.store) as conn:
            plan = rekey_project(conn, LEGACY, CANONICAL, dry_run=True)
            assert plan["relations_repointed"] == 1, plan
            applied = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
            assert applied["relations_repointed"] == 1, applied
            assert conn.execute("SELECT COUNT(*) FROM file_relations").fetchone()[0] == 1

    def test_relations_repointed_counts_incident_edges_not_insert_rowcounts(
        self, rekey_env
    ):
        """The documented case: two edges COLLAPSE into one row and report 2.

        `f-old` and `f-new` each carry an edge to the other. Re-pointing both
        ends onto `f-new` yields ONE self-loop row, but TWO edges moved, and
        the counter must report the edges. Summing the two INSERT rowcounts
        would report 1 (the second INSERT is `INSERT OR IGNORE` onto the row
        the first made), which is the drift this arm exists to catch.
        """
        _seed(
            rekey_env,
            [("m1", LEGACY)],
            files=[
                ("f-old", "src/x.py", LEGACY),
                ("f-new", "src/x.py", CANONICAL),
            ],
            relations=[("f-old", "f-new"), ("f-new", "f-old")],
        )
        with db_connection(rekey_env.store) as conn:
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False)
            assert counters["relations_repointed"] == 2, counters
            rows = [
                tuple(row)
                for row in conn.execute(
                    "SELECT source_file, target_file, relationship "
                    "FROM file_relations"
                )
            ]
        assert rows == [("f-new", "f-new", "imports")], (
            "the two edges did not collapse to the single documented self-"
            f"loop: {rows!r}"
        )


# ---------------------------------------------------------------------------
# A subset move (`memory_ids`, the CLI's --only-placed-here)
# ---------------------------------------------------------------------------

class TestSubsetMove:
    def test_the_cli_flag_moves_only_the_memories_placed_here(self, rekey_env, capfd):
        """`project-id rekey --only-placed-here --apply` through the CLI: the
        memory whose file is in this checkout moves; the one whose file is in
        another checkout of the same folder name stays. RED WHEN the flag
        moves the whole bucket, or nothing."""
        other = make_repo(rekey_env.tmp_path / "else" / LEGACY)
        here, there = rekey_env.repo / "e.py", other / "t.py"
        here.write_text("x\n")
        there.write_text("x\n")
        _seed(
            rekey_env,
            [("m-here", LEGACY), ("m-there", LEGACY)],
            files=[("f-here", str(here), LEGACY), ("f-there", str(there), LEGACY)],
            links=[("m-here", "f-here"), ("m-there", "f-there")],
        )
        code, payload = _cli(
            ["project-id", "rekey", f"--from={LEGACY}", f"--to={CANONICAL}",
             "--only-placed-here", "--apply", "--db-path", str(rekey_env.store)],
            capfd,
        )
        assert code == 0 and payload["result"]["memories"] == 1, payload
        with db_connection(rekey_env.store) as conn:
            assert dict(conn.execute("SELECT id, project_id FROM memories").fetchall()) == {
                "m-here": CANONICAL, "m-there": LEGACY,
            }

    def test_a_partial_move_does_not_count_the_edges_its_copy_creates(self, rekey_env):
        """m1 moves; f-merge (its own row) merges into the target's row of that
        path, and f-shared, also linked by the staying m2, is copied. The copy
        adds an edge copy -> f-merge that did not exist before the move, and
        the original f-shared -> f-merge has a staying row at one end, so it
        is dropped rather than re-pointed: relations_repointed is 0. RED WHEN
        the copy's new edge, or the dropped staying edge, is counted."""
        _seed(
            rekey_env,
            [("m1", LEGACY), ("m2", LEGACY)],
            files=[
                ("f-merge", "src/m.py", LEGACY),
                ("f-target", "src/m.py", CANONICAL),
                ("f-shared", "src/s.py", LEGACY),
            ],
            links=[("m1", "f-merge"), ("m1", "f-shared"), ("m2", "f-shared")],
            relations=[("f-shared", "f-merge")],
        )
        with db_connection(rekey_env.store) as conn:
            applied = rekey_project(conn, LEGACY, CANONICAL, dry_run=False, memory_ids=["m1"])
            assert applied["files_copied"] == 1, applied
            assert applied["relations_repointed"] == 0, applied
            # The edges themselves: the staying row's edge is gone, and the one
            # edge left runs from the copy, in the target bucket, to the row
            # f-merge merged into.
            edges = conn.execute(
                "SELECT r.source_file, r.target_file, s.project_id FROM file_relations r "
                "JOIN files s ON s.id = r.source_file"
            ).fetchall()
            assert [(target, project) for _source, target, project in edges] == [
                ("f-target", CANONICAL)
            ], edges
            assert all(source != "f-shared" for source, _target, _project in edges), edges

    def test_an_orphan_link_is_no_memory_that_stays_in_a_partial_move(self, rekey_env):
        """A file row linked by the moved memory and by an orphan link (its
        memory gone) belongs to the moved memory alone: it moves, nothing is
        copied, and the legacy bucket keeps no file row. RED WHEN the orphan
        counts as a staying memory, copying the row and leaving the legacy
        bucket holding it."""
        _seed(
            rekey_env,
            [("m1", LEGACY)],
            files=[("f-old", "src/x.py", LEGACY)],
            links=[("m1", "f-old")],
        )
        raw = db_sqlite3.connect(str(rekey_env.store))
        raw.execute("PRAGMA foreign_keys = OFF")
        raw.execute("INSERT INTO memory_files (memory_id, file_id) VALUES ('ghost', 'f-old')")
        raw.commit()
        raw.close()
        with db_connection(rekey_env.store) as conn:
            applied = rekey_project(conn, LEGACY, CANONICAL, dry_run=False, memory_ids=["m1"])
            assert (applied["files_copied"], applied["files_in_place"]) == (0, 1), applied
            assert conn.execute(
                "SELECT COUNT(*) FROM files WHERE project_id = ?", (LEGACY,)
            ).fetchone()[0] == 0
            assert conn.execute(
                "SELECT project_id FROM files WHERE id = 'f-old'"
            ).fetchone()[0] == CANONICAL

    def test_a_shared_file_row_is_copied_for_the_moved_memory_only(self, rekey_env):
        """m1 moves, m2 stays, and both link one file row that also has a file
        relation to a row that stays. The moved memory links a copy under the
        target, which takes no relation to the staying row; the staying memory
        keeps the original row and its relation; the dry run reports
        the copy apart from moved rows; a re-run copies nothing again. RED
        WHEN the staying memory loses its row or relation, the moved memory
        keeps the source row, or a re-run duplicates the copy."""
        _seed(
            rekey_env,
            [("m1", LEGACY), ("m2", LEGACY)],
            files=[("f-shared", "src/x.py", LEGACY), ("f-other", "src/y.py", LEGACY)],
            links=[("m1", "f-shared"), ("m2", "f-shared"), ("m2", "f-other")],
            relations=[("f-shared", "f-other")],
        )
        with db_connection(rekey_env.store) as conn:
            plan = rekey_project(conn, LEGACY, CANONICAL, dry_run=True, memory_ids=["m1"])
            assert (plan["memories"], plan["files_copied"], plan["files_in_place"], plan["files_conflicted"]) == (
                1, 1, 0, 0), plan
            assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 2
            applied = rekey_project(conn, LEGACY, CANONICAL, dry_run=False, memory_ids=["m1"])
            assert applied["files_copied"] == 1, applied
            links = dict(conn.execute(
                "SELECT mf.memory_id || ':' || f.path, f.project_id FROM memory_files mf "
                "JOIN files f ON f.id = mf.file_id"
            ).fetchall())
            assert links == {
                "m1:src/x.py": CANONICAL, "m2:src/x.py": LEGACY, "m2:src/y.py": LEGACY,
            }, links
            copy_id = conn.execute(
                "SELECT id FROM files WHERE path = 'src/x.py' AND project_id = ?", (CANONICAL,)
            ).fetchone()[0]
            assert sorted(tuple(row) for row in conn.execute(
                "SELECT source_file, target_file FROM file_relations"
            ).fetchall()) == [("f-shared", "f-other")]
            assert copy_id not in {row[0] for row in conn.execute("SELECT source_file FROM file_relations")}
            assert dict(conn.execute("SELECT id, project_id FROM memories").fetchall()) == {
                "m1": CANONICAL, "m2": LEGACY,
            }
            again = rekey_project(conn, LEGACY, CANONICAL, dry_run=False, memory_ids=["m1"])
            assert (again["memories"], again["files_copied"]) == (0, 0), again
            assert conn.execute("SELECT COUNT(*) FROM files WHERE path = 'src/x.py'").fetchone()[0] == 2
            assert conn.execute("SELECT COUNT(*) FROM file_relations").fetchone()[0] == 1
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    def test_a_copied_row_takes_a_self_relation_as_its_own(self, rekey_env):
        """A shared row related to itself, with an incoming edge from a row
        that stays: the copy is related to itself, takes no edge from the
        staying row, and no edge joins the copy and the original. RED WHEN the
        self-relation f->f also becomes copy->f and f->copy, or the staying
        row gains an edge to the copy."""
        _seed(
            rekey_env,
            [("m1", LEGACY), ("m2", LEGACY)],
            files=[("f-shared", "src/x.py", LEGACY), ("f-other", "src/y.py", LEGACY)],
            links=[("m1", "f-shared"), ("m2", "f-shared"), ("m2", "f-other")],
            relations=[("f-shared", "f-shared"), ("f-other", "f-shared")],
        )
        with db_connection(rekey_env.store) as conn:
            applied = rekey_project(conn, LEGACY, CANONICAL, dry_run=False, memory_ids=["m1"])
            assert applied["files_copied"] == 1, applied
            copy_id = conn.execute(
                "SELECT id FROM files WHERE path = 'src/x.py' AND project_id = ?", (CANONICAL,)
            ).fetchone()[0]
            assert sorted(tuple(row) for row in conn.execute(
                "SELECT source_file, target_file FROM file_relations"
            ).fetchall()) == sorted([
                ("f-shared", "f-shared"), (copy_id, copy_id), ("f-other", "f-shared"),
            ])
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    def test_a_copy_takes_only_relations_whose_other_end_reaches_the_target(self, rekey_env):
        """X stays (only m2 links it) with X->S; S and T are shared (m1 and m2
        link both) with S->T; Y moves whole (only m1 links it) with Y->S. The
        copies S' and T' take S'->T' and Y->S' (Y keeps its id as it moves),
        and X gains no edge into the target bucket; the originals keep every
        edge they had. RED WHEN a row outside the target bucket gains an edge
        to a copy, or an edge between two rows that reach the target is not
        copied."""
        _seed(
            rekey_env,
            [("m1", LEGACY), ("m2", LEGACY)],
            files=[
                ("f-s", "src/s.py", LEGACY), ("f-t", "src/t.py", LEGACY),
                ("f-x", "src/x.py", LEGACY), ("f-y", "src/y.py", LEGACY),
            ],
            links=[
                ("m1", "f-s"), ("m2", "f-s"), ("m1", "f-t"), ("m2", "f-t"),
                ("m2", "f-x"), ("m1", "f-y"),
            ],
            relations=[("f-x", "f-s"), ("f-s", "f-t"), ("f-y", "f-s")],
        )
        with db_connection(rekey_env.store) as conn:
            applied = rekey_project(conn, LEGACY, CANONICAL, dry_run=False, memory_ids=["m1"])
            assert (applied["files_copied"], applied["files_in_place"]) == (2, 1), applied
            ids = dict(conn.execute(
                "SELECT path, id FROM files WHERE project_id = ?", (CANONICAL,)
            ).fetchall())
            assert ids["src/y.py"] == "f-y"
            s_copy, t_copy = ids["src/s.py"], ids["src/t.py"]
            assert sorted(tuple(row) for row in conn.execute(
                "SELECT source_file, target_file FROM file_relations"
            ).fetchall()) == sorted([
                ("f-x", "f-s"), ("f-s", "f-t"), ("f-y", "f-s"),
                (s_copy, t_copy), ("f-y", s_copy),
            ])
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    def test_an_edge_kept_by_a_row_that_moves_whole_surfaces_from_neither_bucket(self, rekey_env):
        """Y moves whole (only m1 links it) and keeps its edges to X, which
        stays (only m2 links it), so Y->X and X->Y now join two buckets. The
        edges are kept, and no graph read from either bucket returns the other
        bucket's row through them. RED WHEN a scoped read follows such an edge
        out of its scope, or the rekey deletes the edges."""
        from scripts.graph import (
            get_file_context, get_file_relations, get_graph_stats, get_related_files,
        )

        _seed(
            rekey_env,
            [("m1", LEGACY), ("m2", LEGACY)],
            files=[("f-x", "src/x.py", LEGACY), ("f-y", "src/y.py", LEGACY)],
            links=[("m1", "f-y"), ("m2", "f-x")],
            relations=[("f-y", "f-x"), ("f-x", "f-y")],
        )
        with db_connection(rekey_env.store) as conn:
            rekey_project(conn, LEGACY, CANONICAL, dry_run=False, memory_ids=["m1"])
            assert dict(conn.execute("SELECT id, project_id FROM files").fetchall()) == {
                "f-x": LEGACY, "f-y": CANONICAL,
            }
            assert conn.execute("SELECT COUNT(*) FROM file_relations").fetchone()[0] == 2
            for path, scope in (("src/y.py", CANONICAL), ("src/x.py", LEGACY)):
                assert get_file_relations(conn, path, scope) == [], (path, scope)
                assert get_related_files(conn, path, scope) == [], (path, scope)
                assert get_file_context(conn, path, scope)["direct_relations"] == [], (path, scope)
                assert get_graph_stats(conn, scope)["file_relations"] == 0, scope

    def test_a_row_saved_just_before_the_apply_lock_is_counted_with_the_move(self, rekey_env):
        """Another writer saves a memory into `from` after the rekey checks the
        store and before it takes the write lock. The row moves, so the
        result must not call the bucket empty. RED WHEN `from_bucket_empty`
        is read before BEGIN IMMEDIATE."""
        _seed(rekey_env, [("m-other", "elsewhere")])

        class SavesJustBeforeTheLock:
            def __init__(self, conn):
                self._conn = conn

            def __getattr__(self, name):
                return getattr(self._conn, name)

            def execute(self, sql, *args):
                if sql == "BEGIN IMMEDIATE":
                    _seed(rekey_env, [("m-late", LEGACY)])
                return self._conn.execute(sql, *args)

        with db_connection(rekey_env.store) as conn:
            counters = rekey_project(SavesJustBeforeTheLock(conn), LEGACY, CANONICAL, dry_run=False)
            assert (counters["memories"], counters["from_bucket_empty"]) == (1, False), counters
            assert conn.execute("SELECT project_id FROM memories WHERE id = 'm-late'").fetchone()[0] == CANONICAL

    def test_a_subset_move_moves_only_its_memories_vectors(self, rekey_env):
        """With the vector extension loaded, only the moved memory's vector
        changes partition, with the same blob; the staying memory's vector
        stays. RED WHEN the subset move moves every vector of the bucket, or
        none."""
        conn, blob = _vec_store(rekey_env)
        try:
            conn.execute(
                "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
                "VALUES ('m2', 'ctx', ?, 's', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
                (LEGACY,),
            )
            other = struct.pack("3f", 0.4, 0.5, 0.6)
            conn.execute(
                "INSERT INTO vec_memories (memory_id, project_id, embedding) VALUES (?, ?, ?)",
                ("m2", LEGACY, other),
            )
            conn.commit()
            counters = rekey_project(conn, LEGACY, CANONICAL, dry_run=False, memory_ids=["m1"])
            assert (counters["memories"], counters["vectors_moved"], counters["vectors_pending"]) == (1, 1, 0)
            rows = {
                row["memory_id"]: (row["project_id"], bytes(row["embedding"]))
                for row in conn.execute("SELECT memory_id, project_id, embedding FROM vec_memories")
            }
            assert rows == {"m1": (CANONICAL, blob), "m2": (LEGACY, other)}, rows
        finally:
            conn.close()
