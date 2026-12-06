"""Arms for guards the repository-identity suite left unexercised.

Each class pins one guard that a deliberate mutation of production code could
remove while every other test stayed green:

- the location-divergence WARNING stays silent on an ordinary in-repo save
  (the envelope's `location_divergence` field is computed separately, so an
  envelope assertion cannot see the warning channel);
- the read-scope cache key includes the store's `-wal` sibling, so a commit
  that another connection left only in the WAL is still seen;
- a read of a store with no `-wal` opens it immutable and creates none, so
  repeated reads decide the scope once, while a checkpoint that empties the
  `-wal`, a commit and close that moves the main file's stamp, and a write
  landing during a read still make the next read decide again; a commit and
  close inside one timestamp tick that leaves the main file's size alone is
  NOT seen, the limit the key's docstring names and one arm here records;
- the test-data copies of the working-memory comment equal the shipped
  constants, so a copy cannot drift from the string it stands for.
- the shipped memory scripts and this change's own test modules carry no
  planning labels;
- a created test module that looks a literal up in source text keeps a
  checked `_KEPT_TEXT_PINS` table, with control rows for the reader that
  finds such lookups and for the check itself;
- prose in the created modules that names a test names one that exists.

The warning and read-scope arms run on a real repository and a real on-disk
store under tmp_path. The comment-copy, label, pin-table and prose-name arms
read the plugin's own files and build nothing.
"""

from __future__ import annotations

import ast
import functools
import logging
import os
import re
from pathlib import Path

import pytest
from fixtures.identity_git import assert_outside_repository, make_repo
from fixtures.pin_growth import size_rows
from scripts.database import db_connection, ensure_initialized, sqlite3
from scripts.memory_api import PACTMemory
from scripts.working_memory import (
    RETRIEVED_CONTEXT_COMMENT as SCRIPT_RETRIEVED_COMMENT,
)
from scripts.working_memory import (
    WORKING_MEMORY_COMMENT as SCRIPT_WORKING_MEMORY_COMMENT,
)
from shared.claude_md_manager import (
    RETRIEVED_CONTEXT_COMMENT as HOOK_RETRIEVED_COMMENT,
)
from shared.claude_md_manager import (
    WORKING_MEMORY_COMMENT as HOOK_WORKING_MEMORY_COMMENT,
)

from scripts import memory_api

REMOTE = "https://github.com/syn-labs/pact-plugin.git"
CANONICAL = "github.com/syn-labs/pact-plugin"
# The checkout folder name: the pre-change resolver's id for this repository,
# so it is the legacy bucket the read union looks for.
LEGACY = "PACT-prompt"
OTHER = "github.com/other-owner/other-repo"
STAMP = "2026-01-01T00:00:00+00:00"
PLUGIN_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def repo_env(tmp_path, monkeypatch):
    """A real repository with a canonical origin, entered as the process cwd.

    `CLAUDE_PROJECT_DIR` is removed (the suite's autouse redirect points it at
    tmp_path, which would make the identity a basename), so the git rung
    resolves the canonical id from the origin.
    """
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / LEGACY, remote=REMOTE)
    # The file the arms' contained row names exists, so that row places the
    # legacy bucket here (a row whose file is gone needs a later memory).
    (repo / "src").mkdir()
    (repo / "src" / "a.py").touch()
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    memory_api._LEGACY_SCOPE_CACHE.clear()
    yield repo, tmp_path / "store.db"
    memory_api._LEGACY_SCOPE_CACHE.clear()


def _insert_memory(conn, memory_id, project):
    conn.execute(
        "INSERT INTO memories "
        "(id, context, project_id, session_id, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (memory_id, f"context {memory_id}", project, "s", STAMP, STAMP),
    )


def _divergence_records(caplog):
    return [
        record for record in caplog.records
        if "location divergence" in record.getMessage()
    ]


class TestDivergenceWarningIsSilentInsideItsOwnRepository:
    """The warning compares IDS. Comparing the folder name with a canonical id
    differs on every in-repo save, so the warning would fire on all of them."""

    def test_an_in_repo_save_logs_no_divergence_warning(self, repo_env, caplog):
        """RED WHEN the comparison is `root.name == project_id` (or any other
        comparison of a folder name with the canonical id)."""
        _repo, store = repo_env
        memory = PACTMemory(session_id="s", db_path=store)
        assert memory.project_id == CANONICAL, (
            "the fixture did not resolve the canonical id, so the arm would "
            f"not exercise the id comparison: {memory.project_id!r}"
        )
        with caplog.at_level(logging.WARNING, logger=memory_api.logger.name):
            memory.save({"context": "an ordinary in-repo save"}, sync_to_claude=False)
        assert _divergence_records(caplog) == [], (
            "an in-repo save logged a location divergence: "
            f"{[r.getMessage() for r in _divergence_records(caplog)]}"
        )

    def test_a_save_filed_under_another_project_still_warns(self, repo_env, caplog):
        """POSITIVE CONTROL for the arm above: the warning is live and this
        capture sees it, so the silence above is a measurement, not a capture
        that never records anything."""
        _repo, store = repo_env
        memory = PACTMemory(session_id="s", db_path=store)
        with caplog.at_level(logging.WARNING, logger=memory_api.logger.name):
            memory.save(
                {"context": "filed elsewhere", "project_id": OTHER},
                sync_to_claude=False,
            )
        messages = [r.getMessage() for r in _divergence_records(caplog)]
        assert len(messages) == 1, messages
        assert OTHER in messages[0] and CANONICAL in messages[0], messages


class TestTheReadScopeCacheSeesAWalOnlyCommit:
    """The store runs in WAL mode. Another connection's commit can sit only in
    the `-wal` file, leaving the main file's mtime and size unchanged, so a
    cache keyed on the main file alone keeps serving a stale read scope. The
    cache lives for one detection pass, so the arm reads inside one."""

    @pytest.fixture(autouse=True)
    def _one_pass(self):
        with memory_api.detection_pass():
            yield

    def test_a_wal_only_commit_from_another_connection_is_read(self, repo_env):
        """RED WHEN `_store_stat_key` drops the `-wal` leg: the second read is
        served from the cache and the legacy row is silently missing.

        The legacy bucket is VERIFIED (an absolute file row under the repo
        root), so admission does not depend on session evidence."""
        repo, store = repo_env
        with db_connection(store) as conn:
            ensure_initialized(conn)
            _insert_memory(conn, "c1", CANONICAL)
            conn.commit()

        memory = PACTMemory(session_id="s", db_path=store)
        assert memory._read_project_scopes() == (CANONICAL,)
        # The scope is read directly, not through `list`: a first `list`
        # grows the main file after the key was taken, so the next read
        # would decide again whatever the `-wal` leg holds.
        keyed = memory_api._store_stat_key(str(store))

        other = sqlite3.connect(str(store))
        try:
            assert other.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            other.execute("PRAGMA wal_autocheckpoint=0")
            main_before = store.stat()
            _insert_memory(other, "l1", LEGACY)
            other.execute(
                "INSERT INTO files (id, path, project_id) VALUES (?, ?, ?)",
                ("f1", str(repo.resolve() / "src" / "a.py"), LEGACY),
            )
            other.commit()
            main_after = store.stat()
            # PRECONDITION, not the subject: the commit really is WAL-only, so
            # only the `-wal` leg of the key can notice it.
            assert (main_after.st_mtime_ns, main_after.st_size) == (
                main_before.st_mtime_ns,
                main_before.st_size,
            ), "the commit reached the main file; the arm would not isolate the WAL leg"
            assert keyed[0] == memory_api._store_stat_key(str(store))[0], (
                "the main leg moved after the scope read; the arm would not isolate the WAL leg"
            )

            assert memory._read_project_scopes() == (CANONICAL, LEGACY), (
                "a commit that landed only in the -wal file was not seen"
            )
        finally:
            other.close()


def _seed_canonical(store):
    with db_connection(store) as conn:
        ensure_initialized(conn)
        _insert_memory(conn, "c1", CANONICAL)
        conn.commit()


def _commit_verified_legacy_row(other, repo):
    """Commit a VERIFIED legacy row (an absolute file row under the repo root)
    through `other`, a separate connection whose autocheckpoint is off, so the
    commit sits only in the `-wal` file."""
    other.execute("PRAGMA wal_autocheckpoint=0")
    _insert_memory(other, "l1", LEGACY)
    other.execute(
        "INSERT INTO files (id, path, project_id) VALUES (?, ?, ?)",
        ("f1", str(repo.resolve() / "src" / "a.py"), LEGACY),
    )
    other.commit()


class TestTheReadScopeCacheServesTheSecondRead:
    """A read of a store with no `-wal` is immutable and creates no sidecar,
    so it leaves the key it is cached under unchanged and the second read is
    served from the cache. The key keeps the `-wal`'s own stamp when one
    exists, so the journal being deleted, recreated or emptied still moves
    the key. A read the store moved under is repeated with locking. The
    cache lives for one detection pass, so each arm reads inside one, as a
    command does."""

    @pytest.fixture(autouse=True)
    def _one_pass(self):
        with memory_api.detection_pass():
            yield

    def _count_decisions(self, monkeypatch):
        from scripts import database

        decisions = []
        real = database.project_bucket_counts

        def counting(connection):
            decisions.append(1)
            return real(connection)

        monkeypatch.setattr(database, "project_bucket_counts", counting)
        return decisions

    def test_repeated_reads_decide_the_scope_once(self, repo_env, monkeypatch):
        """Three reads of a store with no `-wal` decide the scope once and
        leave no `-wal` or `-shm` behind: the open is immutable, so the read
        does not change the key it is cached under. RED WHEN a read of a
        settled store opens with locking: SQLite then creates the sidecars,
        and the `-wal` appearing after the first stamp makes the second read
        decide again."""
        _repo, store = repo_env
        _seed_canonical(store)
        wal = Path(str(store) + "-wal")
        shm = Path(str(store) + "-shm")
        # PRECONDITION, not the subject: the store starts settled.
        assert not wal.exists() and not shm.exists(), "the seeded store has sidecars; the arm would not read a settled store"
        memory = PACTMemory(session_id="s", db_path=store)
        decisions = self._count_decisions(monkeypatch)
        scopes = [memory._read_project_scopes() for _ in range(3)]
        assert scopes == [(CANONICAL,)] * 3, scopes
        assert not wal.exists() and not shm.exists(), "a read of a settled store created a sidecar"
        assert len(decisions) == 1, f"3 reads decided the scope {len(decisions)} times"

    def test_a_read_after_a_truncating_checkpoint_decides_again(self, repo_env, monkeypatch):
        """A TRUNCATE checkpoint after a full backfill empties the `-wal`.
        The read after it must miss because the `-wal` leg moved, and return
        the backfilled rows. RED WHEN the `-wal` leg is dropped from the key:
        that read is served from the cache instead of deciding again.

        The TRUNCATE may also move the main file's mtime (measured on a CI
        Linux runner: 3 ms, size unchanged); whether it does is SQLite's and
        the filesystem's choice. The arm's subject is the `-wal` leg, so it
        holds the main leg constant: it restores the main file's mtime to its
        pre-truncate value and checks the size did not change. That is the
        isolation, not a faked state: the checkpoint and the stat key the
        production code reads are real, and only the main leg is pinned."""
        repo, store = repo_env
        _seed_canonical(store)
        memory = PACTMemory(session_id="s", db_path=store)
        decisions = self._count_decisions(monkeypatch)
        assert memory._read_project_scopes() == (CANONICAL,)
        other = sqlite3.connect(str(store))
        try:
            _commit_verified_legacy_row(other, repo)
            busy, frames, backfilled = other.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
            assert busy == 0 and frames == backfilled > 0, (busy, frames, backfilled)
            assert memory._read_project_scopes() == (CANONICAL, LEGACY)
            main_before = store.stat()
            assert other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
            wal = Path(str(store) + "-wal")
            # PRECONDITION, not the subject: the truncate emptied the `-wal`
            # and changed no row in the main file.
            assert wal.stat().st_size == 0
            assert store.stat().st_size == main_before.st_size, "the truncate resized the main file"
            # ISOLATION: hold the main leg at its pre-truncate stamp, so the
            # `-wal` leg is the only part of the key that can have moved.
            os.utime(store, ns=(store.stat().st_atime_ns, main_before.st_mtime_ns))
            main_after = store.stat()
            assert (main_after.st_mtime_ns, main_after.st_size) == (
                main_before.st_mtime_ns, main_before.st_size,
            ), "the main file's stamp could not be held; the arm would not isolate the -wal leg"
            seen = len(decisions)
            assert memory._read_project_scopes() == (CANONICAL, LEGACY), (
                "the read after the truncate lost the backfilled rows"
            )
            assert len(decisions) == seen + 1, "the read after the truncate was served from the cache"
        finally:
            other.close()

    def _commit_and_close(self, store, repo):
        """Another process's commit and close: the close checkpoints the
        commit into the main file and deletes the `-wal`."""
        other = sqlite3.connect(str(store))
        try:
            _commit_verified_legacy_row(other, repo)
        finally:
            other.close()
        # PRECONDITION, not the subject: no `-wal` is left behind.
        assert not Path(str(store) + "-wal").exists(), "the writer's close left the -wal"

    def test_a_commit_and_close_that_moves_the_main_stamp_is_read(self, repo_env, monkeypatch):
        """The read after another process's commit and close is decided
        again when the main file's stamp moved. RED WHEN the key leaves out
        the main file's leg: that read is served the scope from before the
        commit."""
        repo, store = repo_env
        _seed_canonical(store)
        memory = PACTMemory(session_id="s", db_path=store)
        decisions = self._count_decisions(monkeypatch)
        assert memory._read_project_scopes() == (CANONICAL,)
        main_before = store.stat()
        self._commit_and_close(store, repo)
        # Set, not observed: a commit inside one clock tick can leave the main
        # stamp where it was, so the move the subject needs is forced here.
        os.utime(store, ns=(store.stat().st_atime_ns, main_before.st_mtime_ns + 1_000_000))
        seen = len(decisions)
        assert memory._read_project_scopes() == (CANONICAL, LEGACY), (
            "the read after the writer's commit and close was served from the cache"
        )
        assert len(decisions) == seen + 1

    def test_the_one_tick_limit_is_named_in_the_key_docstring(self):
        """THE NAMED LIMIT of `_store_stat_key` is stated where a reader of the
        key finds it; the arm below shows it. RED WHEN the paragraph that
        names it is dropped while the limit stands."""
        doc = " ".join(memory_api._store_stat_key.__doc__.split())
        assert (
            "two scope reads in one command, with another process's commit and close "
            "between them, inside one timestamp tick and with no change in the main "
            "file's size"
        ) in doc, doc

    def test_a_commit_and_close_inside_one_tick_is_read(self, repo_env, monkeypatch):
        """The read after another process's commit and close inside one tick
        (the arm holds the main leg with `os.utime`) sees the new bucket, as
        it does when the stamp moves. Reported as an expected failure while
        the limit stands, and ONLY for the stale answer itself: a failed
        precondition fails the test, and so does the read once it sees the
        commit, which is the day to remove the expected failure. One
        precondition depends on the machine: the commit must leave the main
        file's size alone, which follows from SQLite's page layout. A runner
        where it does not fails here by that name, and that arm then becomes
        a skip with that reason."""
        repo, store = repo_env
        _seed_canonical(store)
        memory = PACTMemory(session_id="s", db_path=store)
        decisions = self._count_decisions(monkeypatch)
        assert memory._read_project_scopes() == (CANONICAL,)
        assert not Path(str(store) + "-wal").exists(), "the read created a -wal"
        main_before = store.stat()
        self._commit_and_close(store, repo)
        assert store.stat().st_size == main_before.st_size, "the commit resized the main file"
        os.utime(store, ns=(store.stat().st_atime_ns, main_before.st_mtime_ns))
        seen = len(decisions)
        answer = (memory._read_project_scopes(), len(decisions) - seen)
        if answer == ((CANONICAL,), 0):
            pytest.xfail(
                "KNOWN STALE READ, the limit _store_stat_key's docstring names: a commit "
                "and close inside one timestamp tick, with no change in the main file's "
                "size, is not seen by the next scope read of the same command."
            )
        assert answer == ((CANONICAL, LEGACY), 1), answer
        pytest.fail(
            "the one-tick limit no longer holds: remove this expected failure, and the "
            "docstring paragraph and its pin "
            "(test_the_one_tick_limit_is_named_in_the_key_docstring)."
        )

    def test_a_write_landing_during_the_read_is_not_served_from_the_cache(
        self, repo_env, monkeypatch
    ):
        """RED WHEN the cache entry is keyed by a stamp taken AFTER the read:
        a commit landing after the read counted the buckets is then filed
        under a key that already includes it, and the next read is served the
        scope decided without it. The writer's connection has read the store
        first, so a `-wal` exists and the read is a locking one, which
        `_stable_read_only` does not repeat."""
        from scripts import database

        repo, store = repo_env
        _seed_canonical(store)
        memory = PACTMemory(session_id="s", db_path=store)
        other = sqlite3.connect(str(store))
        try:
            other.execute("SELECT COUNT(*) FROM memories").fetchone()
            # PRECONDITION, not the subject: the read below is not immutable.
            assert Path(str(store) + "-wal").exists(), "no -wal; the read would be immutable and repeated"
            landed = []
            real = database.project_bucket_counts

            def counted_then_written(connection):
                buckets = real(connection)
                if not landed:
                    # The read has counted the buckets; the write lands
                    # before it finishes and stores its decision.
                    _commit_verified_legacy_row(other, repo)
                    landed.append(True)
                return buckets

            monkeypatch.setattr(database, "project_bucket_counts", counted_then_written)
            assert memory._read_project_scopes() == (CANONICAL,)
            assert landed, "the write was never injected; the arm measured nothing"
            assert memory._read_project_scopes() == (CANONICAL, LEGACY), (
                "a commit that landed during the read was served from the cache"
            )
        finally:
            other.close()

    def test_an_immutable_read_the_store_moved_under_is_repeated(
        self, repo_env, monkeypatch
    ):
        """A read of a settled store is immutable, and SQLite trusts an
        immutable file not to change. When a write lands during it, the read
        is repeated with locking, and the repeat's answer is the one returned
        and cached. RED WHEN `_stable_read_only` returns the first answer
        although the store's stamp moved."""
        from scripts import database

        repo, store = repo_env
        _seed_canonical(store)
        # PRECONDITION, not the subject: the first read is immutable.
        assert not Path(str(store) + "-wal").exists()
        memory = PACTMemory(session_id="s", db_path=store)
        other = sqlite3.connect(str(store))
        try:
            calls = []
            real = database.project_bucket_counts

            def counted_then_written(connection):
                buckets = real(connection)
                if not calls:
                    _commit_verified_legacy_row(other, repo)
                calls.append(1)
                return buckets

            monkeypatch.setattr(database, "project_bucket_counts", counted_then_written)
            assert memory._read_project_scopes() == (CANONICAL, LEGACY), (
                "the answer read before the write landed was returned"
            )
            assert len(calls) == 2, f"the read ran {len(calls)} times, not twice"
            assert memory._read_project_scopes() == (CANONICAL, LEGACY)
            assert len(calls) == 2, "the repeated answer was not served from the cache"
        finally:
            other.close()

    def test_a_read_that_raises_under_an_immutable_open_is_repeated(
        self, repo_env, monkeypatch
    ):
        """An immutable open reading a store being rewritten can raise
        "database disk image is malformed". That is the store moving (its
        stamp changes under the read), not the store being corrupt: the read
        is repeated with locking, and only the repeat's error would stand.
        RED WHEN the first error escapes, or the repeat is not run with
        locking."""
        from scripts import database

        _repo, store = repo_env
        _seed_canonical(store)
        assert not Path(str(store) + "-wal").exists()
        memory = PACTMemory(session_id="s", db_path=store)
        locked = []
        real = database.project_bucket_counts

        def malformed_once(connection):
            locked.append(memory_api._LOCKED_READS_ONLY.get())
            if len(locked) == 1:
                # The writer that tore this read also moved the store.
                moved = Path(store).stat().st_mtime_ns + 5_000_000_000
                os.utime(store, ns=(moved, moved))
                raise memory_api.sqlite3.DatabaseError("database disk image is malformed")
            return real(connection)

        monkeypatch.setattr(database, "project_bucket_counts", malformed_once)
        assert memory._read_project_scopes() == (CANONICAL,)
        assert locked == [False, True], locked


class TestCommentCopiesEqualTheShippedConstants:
    """`fixtures/pin_growth/size_rows.py` keeps the managed comments as LITERAL
    data, so the pin-growth fixture does not import production code. This arm
    is what stops that literal drifting from the string it stands for."""

    def test_the_pin_growth_fixture_carries_the_shipped_comments(self):
        """RED WHEN either production copy changes and the fixture does not."""
        assert size_rows.WM == SCRIPT_WORKING_MEMORY_COMMENT
        assert size_rows.WM == HOOK_WORKING_MEMORY_COMMENT
        assert size_rows.RC == SCRIPT_RETRIEVED_COMMENT
        assert size_rows.RC == HOOK_RETRIEVED_COMMENT


class TestIdentityFilesCarryNoPlanningLabels:
    """The files this change created, the LLM-loaded files it edits (but one,
    below) and the memory scripts and backlog resolver it edits carry no
    planning labels, each scanned whole.

    NOT SCANNED: `protocols/pact-protocols.md`. Its own vocabulary (phase
    names, agreement levels, the numbered systems) reads as labels on a
    hundred lines the change did not touch, and the one paragraph the change
    edits there is the byte-compared copy of the same paragraph in
    `protocols/pact-state-recovery.md`, which is scanned.

    The population is exactly CREATED, LLM_EDITED and SCRIPTS, listed by
    hand and read from no git history, so the scan means the same on a
    branch and after it merges: a file added later is outside it until
    someone lists it, and a listed file that no longer exists fails. Any other file
    the change edited keeps the references it already had, as the repository
    allows outside LLM-loaded files. A label such as an issue number, a
    review-finding id, a corpus-row id or a test-matrix tag points at a
    tracker or a document the reader of the file does not have, so it
    explains nothing and goes stale silently. The behavioural sentence beside
    it is what stays.
    """

    # The memory scripts and the backlog resolver this change edited.
    SCRIPTS = (
        "skills/pact-memory/scripts/cli.py",
        "skills/pact-memory/scripts/config.py",
        "skills/pact-memory/scripts/database.py",
        "skills/pact-memory/scripts/embedding_catchup.py",
        "skills/pact-memory/scripts/graph.py",
        "skills/pact-memory/scripts/memory_api.py",
        "skills/pact-memory/scripts/memory_init.py",
        "skills/pact-memory/scripts/search.py",
        "skills/pact-memory/scripts/working_memory.py",
        "hooks/shared/backlog.py",
    )
    # Every file this change created. Nothing in the tree marks a file as
    # created by this change, so no arm can tell that one is missing here: a
    # new module is listed by hand, and the list is checked against git's
    # added files when the change is reviewed.
    CREATED = (
        "skills/pact-memory/scripts/project_identity.py",
        "tests/fixtures/code_readers.py",
        "tests/fixtures/embedding_model_cache.py",
        "tests/fixtures/identity_git.py",
        "tests/fixtures/identity_routes.py",
        "tests/fixtures/python_resolve.py",
        "tests/fixtures/route_analyser.py",
        "tests/fixtures/sqlite_copy_probe.py",
        "tests/fixtures/zero_create_worker.py",
        "tests/test_admin_gitdir_fifo.py",
        "tests/test_ascii_digit_boundaries.py",
        "tests/test_backlog_git_dir_start.py",
        "tests/test_backlog_loop_safe_census.py",
        "tests/test_backlog_memory_dir_override_refusal.py",
        "tests/test_backlog_replay_once.py",
        "tests/test_backlog_shared_git_dir_roots.py",
        "tests/test_backlog_slug_from_remote.py",
        "tests/test_backlog_store_resolved_loop.py",
        "tests/test_bare_repo_marker.py",
        "tests/test_bare_repository_name.py",
        "tests/test_bucket_evidence_reused_folder.py",
        "tests/test_bucket_row_counts_raise_store_faults.py",
        "tests/test_canonical_host_labels.py",
        "tests/test_catchup_status_text.py",
        "tests/test_catchup_store_postponement.py",
        "tests/test_catchup_without_vector_table.py",
        "tests/test_cold_embedding_cache_check.py",
        "tests/test_config_reader_agreement.py",
        "tests/test_config_reader_differential.py",
        "tests/test_core_worktree_project_root.py",
        "tests/test_core_worktree_root.py",
        "tests/test_cwd_repo_home_landing.py",
        "tests/test_declined_identity_report.py",
        "tests/test_dubious_ownership_decline.py",
        "tests/test_dynamic_access_forms.py",
        "tests/test_earlier_canonical_bucket.py",
        "tests/test_git_ceiling_one_parser.py",
        "tests/test_git_config_bool.py",
        "tests/test_git_config_env.py",
        "tests/test_git_directory_rule.py",
        "tests/test_git_timeout_single_wait.py",
        "tests/test_gitfile_target_nul.py",
        "tests/test_healed_session_undated.py",
        "tests/test_hidden_bucket_on_stdout.py",
        "tests/test_home_landing_warning_text.py",
        "tests/test_hook_symlink_loop_sites.py",
        "tests/test_identity_cli_contracts.py",
        "tests/test_identity_command_disclosure.py",
        "tests/test_identity_hostile_repository.py",
        "tests/test_identity_notice_wording.py",
        "tests/test_identity_parser.py",
        "tests/test_identity_read_caches.py",
        "tests/test_identity_resolver.py",
        "tests/test_identity_rung_parity.py",
        "tests/test_identity_scanners.py",
        "tests/test_identity_suite_guards.py",
        "tests/test_identity_text_and_pin.py",
        "tests/test_inside_git_dir_pin_path.py",
        "tests/test_left_out_bucket_notices.py",
        "tests/test_legacy_bucket_session_census.py",
        "tests/test_legacy_gate_read_scope.py",
        "tests/test_legacy_ownership_matrix.py",
        "tests/test_legacy_scope_envelope_copy.py",
        "tests/test_loop_safe_identity_sites.py",
        "tests/test_main_root_ignores_unrelated_loop.py",
        "tests/test_marker_folder_sites.py",
        "tests/test_memory_cli_refusal_reporting.py",
        "tests/test_memory_cli_unreachable_store_folder.py",
        "tests/test_memory_module_boundaries.py",
        "tests/test_memory_scope_and_directory_inputs.py",
        "tests/test_memory_skill_identity_guidance.py",
        "tests/test_memory_skill_prose_agreement.py",
        "tests/test_no_test_nested_in_a_function.py",
        "tests/test_old_git_listing_main_entry.py",
        "tests/test_origin_config_regular_file.py",
        "tests/test_origin_config_symlink.py",
        "tests/test_partial_rekey_edges.py",
        "tests/test_pin_escaped_git_suffix.py",
        "tests/test_pin_over_origin_bucket.py",
        "tests/test_pre_change_name_dangling.py",
        "tests/test_project_identity_canonical.py",
        "tests/test_project_identity_name_provenance.py",
        "tests/test_project_identity_override.py",
        "tests/test_project_identity_rekey.py",
        "tests/test_project_identity_union.py",
        "tests/test_project_scope_record_loop.py",
        "tests/test_project_slug_nul_path.py",
        "tests/test_prune_ledger_append_integrity.py",
        "tests/test_prune_ledger_persistent_fault.py",
        "tests/test_prune_ledger_stale_fault_notice.py",
        "tests/test_prune_ledger_window_bound.py",
        "tests/test_prune_ledger_writer.py",
        "tests/test_quiet_read_in_a_pass.py",
        "tests/test_read_catchup_per_scope.py",
        "tests/test_read_creates_no_store_dir.py",
        "tests/test_rekey_dry_run_untouched.py",
        "tests/test_rekey_empty_to.py",
        "tests/test_rekey_refuses_unplaced_bucket.py",
        "tests/test_rekey_scope_disagreement.py",
        "tests/test_rekey_vector_count_bound.py",
        "tests/test_remote_url_edges.py",
        "tests/test_root_check_ownership_remedy.py",
        "tests/test_route_analyser.py",
        "tests/test_same_owner_checkout.py",
        "tests/test_save_scope_check_fail_soft.py",
        "tests/test_session_admitted_bucket_on_stdout.py",
        "tests/test_session_evidence_faults.py",
        "tests/test_session_evidence_listing.py",
        "tests/test_session_identity_detail.py",
        "tests/test_settled_store_reads_leave_no_sidecars.py",
        "tests/test_show_sessions_recorded_here.py",
        "tests/test_slashless_id_fold.py",
        "tests/test_ssh_login_colon.py",
        "tests/test_store_loop_safe_names.py",
        "tests/test_store_read_faults.py",
        "tests/test_store_read_purity_and_rekey_counts.py",
        "tests/test_store_read_scope_normalisation.py",
        "tests/test_store_rekey_contract.py",
        "tests/test_store_scope_edges.py",
        "tests/test_store_sqlite_copy_guard.py",
        "tests/test_store_work_git_values_runtime.py",
        "tests/test_stranded_vector_catchup.py",
        "tests/test_submodule_checkout_fail_closed.py",
        "tests/test_suppressed_census_per_pass.py",
        "tests/test_sync_one_detection_pass.py",
        "tests/test_unset_core_worktree_checkout.py",
        "tests/test_user_setting_and_listing_reads.py",
        "tests/test_vectors_without_a_memory.py",
        "tests/test_working_memory_section_spacing.py",
        "tests/test_wrap_up_push_remote_slug.py",
        "tests/test_write_invalidates_earlier_id_answers.py",
    )
    # The LLM-loaded files this change edited, where no planning reference
    # may stand anywhere in the file.
    LLM_EDITED = (
        "skills/pact-memory/SKILL.md",
        "agents/pact-secretary.md",
        "commands/prune-memory.md",
        "protocols/pact-state-recovery.md",
        "reference/config.md",
        "skills/pact-handoff-harvest/SKILL.md",
        "skills/pact-memory/references/memory-patterns.md",
    )
    # The edited LLM-loaded file the scan leaves out (see the class docstring).
    LLM_NOT_SCANNED = "protocols/pact-protocols.md"
    # Text in the LLM-loaded files that reads as a label and is not one,
    # each with its reason, removed before the scan.
    LLM_EXEMPT = {
        # The worked example of a memory's context: a fictional issue in an
        # imagined project, not a pointer into this repository's tracker.
        "skills/pact-memory/SKILL.md": (re.compile(r"issue " + "#" + r"234\b"),),
        # The five numbered PACT systems (the intelligence checkpoint, the
        # autonomy rules) are terms of the protocol the agent follows.
        # Only where the number stands before the system's own name, so
        # a label of the same shape anywhere else in the file is flagged.
        "agents/pact-secretary.md": (
            re.compile(r"\bS4(?= checkpoints\b| pattern check\b)|\bS1(?= Autonomy\b)"),
        ),
        "protocols/pact-state-recovery.md": (re.compile(r"\bS2(?= coordination state\b)"),),
        # The agent role whose findings a harvest reads, not a review lane.
        "skills/pact-handoff-harvest/SKILL.md": (re.compile(r"\b[Aa]n [a]uditor (?:carries|as having)\b"),),
        # A fictional pull request in an example memory, and a processor's name.
        "skills/pact-memory/references/memory-patterns.md": (
            re.compile(r"PR " + "#" + r"234\b"),
            re.compile(r"\bM1(?= Mac\b|\")"),
        ),
    }

    # A LABEL SCAN MATCHES THE SHAPES LISTED HERE AND NO OTHERS: a label in a
    # shape no row names (a new lane name, a reader's name, a number spelled
    # out) passes, and the row for it is added when one is found.
    LABELS = (
        # Three to five digits. A one- or two-digit number after `#` is not
        # read (a list position, or a task number in an example), and six
        # digits is a colour.
        (re.compile(r"#\d{3,5}\b"), "issue or PR number"),
        # A design surface tag in any case, with or without a separator.
        (re.compile(r"(?i)(?<![a-z])surface[ _-]?\d"), "design surface tag"),
        (re.compile(r"\bSEC-\d"), "security finding id"),
        (re.compile(r"\bPREPARE\b"), "planning phase name"),
        (re.compile(r"\bP0\b"), "test-matrix priority tag"),
        # One capital letter and one or two digits, which also catches the
        # first id of a range or a suffixed id. NOT after `%`, `+`, `-` or a
        # word character, and not before `:<digit>`, so a percent-escape, a
        # code point, an ISO timestamp and `UTF-8` never match.
        (re.compile(r"(?<![%+\w-])[A-Z]\d{1,2}(?![\w+])(?!:\d)"),
         "finding, corpus-row or design id"),
        # One capital letter, a hyphen and one or two digits. The same
        # boundaries as above, so `UTF-8` and an ISO timestamp never match.
        (re.compile(r"(?<![%+\w-])[A-Z]-\d{1,2}(?![\w+])"), "lettered finding id"),
        # The same id inside a camel-case name: after a lowercase letter that
        # is not a regex escape (`\b`), and before a capital, an underscore or
        # the end of the word. A version token inside a name (as in
        # `getV2Api`) is part of the name, not a label. That exemption reads
        # every V and a digit as a version, so a V-lettered id inside a name
        # is not flagged either: it is listed in NOT_FLAGGED.
        (re.compile(r"(?<=[a-z])(?<!\\[a-z])(?!V\d)[A-Z]-?\d{1,2}(?=[A-Z_]|\b)(?![+])"),
         "finding, corpus-row or design id"),
        # A review-finding id: two or three capitals, a hyphen and a number,
        # or one capital, a hyphen, a capital and a number; not a standard's
        # name (`UTF-8`, `UTF-16`, `UTF-32`, `SHA-1`, the ssh protocol's
        # version string `SSH-2.0`) and not a regex class range after `[`.
        (re.compile(r"(?<![%+\w\[-])(?!UTF-(?:8|16|32)\b|SHA-1\b|SSH-(?:2\.0)\b)(?:[A-Z]{2,3}-[A-Z]?|[A-Z]-[A-Z])\d{1,2}(?![\w+])"),
         "review finding id"),
        # The review bot's name, which marks a row as a review finding.
        (re.compile(r"\bBugbot\b"), "review tool name"),
        # Review-process labels: a remediation cycle, a bare cycle and a
        # review round, each followed by its number. The bare-cycle pattern
        # skips the remediation prefix so each label has one owning pattern.
        (re.compile(r"(?i)\bremediation cycle[- ]?\d"), "remediation cycle label"),
        (re.compile(r"(?i)(?<!remediation )\bcycle[- ]\d+\b"), "cycle label"),
        (re.compile(r"(?i)\bround[- ]\d+\b"), "review round label"),
        # A commit named in prose: seven to twelve hex digits holding both a
        # digit and a letter, after a word that introduces one. No reader of
        # a merged tree can open a branch commit.
        (re.compile(r"(?i)\b(?:at|commit|sha|the) (?=[0-9a-f]{0,11}\d)(?=[0-9a-f]{0,11}[a-f])[0-9a-f]{7,12}\b"),
         "commit id"),
        (re.compile(r"(?i)\bamendment[- ]?\d"), "plan amendment label"),
        # A numbered section of a plan or design document, and a decision
        # credited to the user: neither can be opened from the repository.
        # A section of a published standard is named with its RFC, on
        # either side, and is not one: an RFC number of one to five digits
        # before it, with or without a comma, or ` of RFC` after the whole
        # dotted number (a lookbehind has one width, so each is written out).
        (re.compile(
            "(?i)"
            + "".join(rf"(?<!RFC \d{{{digits}}}{comma} )" for digits in range(1, 6) for comma in ("", ","))
            + r"\bsections? \d+(?:\.\d+)*\b(?!\.?\d)(?! of RFC\b)"
        ), "plan section number"),
        (re.compile(r"(?i)\buser[- ]ruling\b"), "decision record"),
        # Who looked, and when: a review lane, a reviewer's role, a review
        # or audit event. None of them is the behaviour under test.
        (re.compile(r"(?i)\bcold[- ](?:review|probe|read)"), "review lane name"),
        (re.compile(r"(?i)\bauditor\b"), "review lane name"),
        (re.compile(r"(?i)\bthe review (?:proved|found|showed)\b|\breview findings:"), "review event"),
        # (Each `[a]` keeps this pattern's own source from reading as a label.)
        (re.compile(r"(?i)\b(?:closing [a]udit|[a]udit remediation|remediation [a]rms?)\b"), "review event"),
        # A named stretch of past work. (An agent's own current arc, as the
        # secretary's instructions use the word, is not one.)
        (re.compile(r"\bthis whole arc\b|\bthe [a-z]+-[a-z]+ arc\b"), "work-arc label"),
    )
    # The Unicode control-set names are terms, not labels. (`[C]` keeps this
    # pattern's own source text from reading as a label to the scan.)
    CONTROL_SET = re.compile(
        r"\bC0\b|\bC1(?= (?:controls?|block|characters)\b)|(?<=/)[C]1\b|\bC1(?=/DEL)"
    )

    @classmethod
    def _hits(cls, text):
        found = []
        for number, line in enumerate(text.splitlines(), start=1):
            scrubbed = cls.CONTROL_SET.sub("", line)
            starts = set()
            for pattern, kind in cls.LABELS:
                for match in pattern.finditer(scrubbed):
                    if match.start() not in starts:
                        starts.add(match.start())
                        found.append((number, kind, match.group(0)))
        return found

    @classmethod
    def _population(cls) -> tuple:
        return cls.SCRIPTS + cls.CREATED + cls.LLM_EDITED

    # Each planted label is ASSEMBLED, so this source file never contains the
    # label itself and the scan of this module stays meaningful.
    PLANTED = (
        ("# see " + "#" + "1699", "issue or PR number"),
        ("# see " + "#" + "12345", "issue or PR number"),
        ("# " + "SURFACE" + " 4: the candidate", "design surface tag"),
        ('"""' + "Sur" + "face 4 carries the size", "design surface tag"),
        ("store = tmp_path / " + "sur" + "face4.db", "design surface tag"),
        ("class Test" + "Review" + "B" + "6IncidentFlow:", "finding, corpus-row or design id"),
        ("class Test" + "Review" + "B" + "-2Seams:", "finding, corpus-row or design id"),
        ("def test_" + "row" + "A" + "13_case():", "finding, corpus-row or design id"),
        ('("' + "SEC" + "-1" + '")', "security finding id"),
        ("# the " + "PREP" + "ARE corpus", "planning phase name"),
        ("(" + "P" + "0 matrix)", "test-matrix priority tag"),
        ("# " + "U" + "45 row", "finding, corpus-row or design id"),
        ("# " + "A" + "0-" + "A" + "13: cases", "finding, corpus-row or design id"),
        ('"""' + "B" + "6-T: flow", "finding, corpus-row or design id"),
        ('"""' + "S" + "2-sec: surface", "finding, corpus-row or design id"),
        ("see " + "R" + "2-5 in merge", "finding, corpus-row or design id"),
        ('"""' + "A" + "4/" + "S" + "1: read", "finding, corpus-row or design id"),
        ("(" + "G" + "4/" + "G" + "5): seams", "finding, corpus-row or design id"),
        ("parses under " + "R" + "1.", "finding, corpus-row or design id"),
        ('"""' + "N" + "-7 (cascade half): the row", "lettered finding id"),
        ("# Remediation " + "cyc" + "le 3: update ordering", "remediation cycle label"),
        ("# fixed in " + "cyc" + "le 2 of the review", "cycle label"),
        ("# see verify " + "rou" + "nd 4 synthesis", "review round label"),
        ("# " + "C" + "B" + "-1: a bucket shared with another checkout", "review finding id"),
        ("# " + "C" + "S" + "-10 / " + "C" + "S" + "-11: the save refusal", "review finding id"),
        ('"""' + "N" + "-" + "S" + "5: a rival checkout", "review finding id"),
        ("# " + "SSH" + "-" + "2: the port finding", "review finding id"),
        ("# " + "SSH" + "-" + "2.5 of the list", "review finding id"),
        # Only the ssh version string `SSH-2.0` is a standard's name.
        ("# " + "SSH" + "-" + "1.0 of the list", "review finding id"),
        ("# " + "SSH" + "-" + "3.0: the banner finding", "review finding id"),
        ("# the " + "Bug" + "bot finding this closes", "review tool name"),
        ("MEASURED at " + "3ac1" + "d896: the list was empty", "commit id"),
        ('"""The ' + "693a" + "df3d shape: a held connection", "commit id"),
        ("# fixed in commit " + "0f3c9a1" + " on the branch", "commit id"),
        ("# Amend" + "ment 2: pre-change names", "plan amendment label"),
        ("# Sec" + "tion 10.2: elsewhere-only evidence", "plan section number"),
        ('"""Sec' + "tions 3 and 10.5: a text states", "plan section number"),
        ("names (sec" + "tion 7): a marked folder", "plan section number"),
        ("as sec" + "tion 3.2 of the plan has it", "plan section number"),
        ("the rule of sec" + "tion 3.", "plan section number"),
        ("RFC 3986 and the plan's sec" + "tion 4", "plan section number"),
        ("is judged (user ru" + "ling): its column", "decision record"),
        ("in the co" + "ld review's probe shape", "review lane name"),
        ('"""The co' + "ld probe: one bucket, two checkouts", "review lane name"),
        ('"""Co' + "ld-read 2: a checkout with no origin", "review lane name"),
        ('"""The aud' + "itor's rig end to end", "review lane name"),
        ("# Review find" + "ings: the arms that were missing", "review event"),
        ("the arms the review pro" + "ved were missing", "review event"),
        ("An arm per defect the closing au" + "dit found", "review event"),
        ('"""Remediation ar' + "ms for the hardening items", "review event"),
        ("Before the read-purity a" + "rc the same fault raised", "work-arc label"),
        ("the shape this whole a" + "rc exists to remove", "work-arc label"),
    )
    CLEAN = (
        "# Reject C0, DEL and C1 controls and lone surrogates",
        "# Characters that must not reach a rendered envelope raw: C0/DEL/C1 controls",
        '("https://host/owner/r%C3%A9po", "host/owner/r%C3%A9po")',
        "`utf-8-sig` drops an encoding BOM (U+FEFF)",
        'f"2026-01-0{i + 1}T00:00:00+00:00"',
        "an ISO-8601 stamp read as UTF-8 by sha256",
        "the 255-byte cap",
        "a sha-1 digest and the x-1 offset",
        "the hook's lifecycle 3 times over, then round(x, 2)",
        "a round-trip through the cycle-free graph",
        "_R1_GRAMMAR = re.compile(CANONICAL_ID_RE)",
        "SELECT r1.id FROM memories AS r1 JOIN files AS f2 ON f2.id = r1.id",
        "IPv4 and IPv6 hosts, a Utf8Decoder, an X509Store, sha256Hex, toBase64, int64",
        're.compile(r"\\bP0\\b|\\bC1\\b")',
        "the surface of the store, resurfaced 3 times",
        "DEL plus the full C1 block, and the non-line-breaking C1 characters",
        're.compile(r"O_[A-Z0-9_]+").fullmatch',
        "a SHA-1 digest of the UTF-8 text",
        "answered with an `SSH-2.0-` banner on port 22",
        "a UTF-16 file and a UTF-32 one",
        'the id "abcd1234", the prefix deadbeef and the row 0123456789ab',
        "at 12345678 rows the scan stops; the decade 1990s",
        "the Python audit hook, an audit of the store, a reviewer can read it",
        "the review of a pull request, a cold start, a cold cache",
        "the arc of a circle, an archive, a search",
        "every agent judging this arc reads the same baseline",
        "an amendment to the row, the 2 amended rows",
        "RFC 3986 section 3.2.2 and section 5 of RFC 2606",
        "section 3.2 of RFC 3986",
        "RFC 791 section 3",
        "RFC 3986, section 3.2",
        "RFC 2 section 1.1 and RFC 12345, sections 4.10",
        "the [core] section, 3 keys in a section, sections of 2 files",
        "an origin basenames by ruling; a ruling the user can change with a pin",
        'review tasks #3, #5, #7 and the colour "#708090"',
    )

    # ADVERSARIAL-ONLY, and so not flagged: an id whose letter is V inside a
    # camel-case name. The version exemption cannot tell it from a version
    # token, and naming a test after a V-lettered finding takes a deliberate
    # choice of that letter. Assembled, as PLANTED is.
    NOT_FLAGGED = ("class Test" + "Review" + "V" + "6IncidentFlow:",)

    @pytest.mark.parametrize("line", NOT_FLAGGED)
    def test_a_listed_adversarial_only_form_is_not_flagged(self, line):
        """The listing is true: each form in NOT_FLAGGED passes the scan, so
        a change that starts catching one fails here and the list is
        revisited."""
        assert self._hits(line) == []

    # Honest names that carry a version token inside a camel-case name.
    VERSION_NAMES = (
        "def getV2Api(): return api_v2",
        "class ApiV3Client: pass",
        "readV1Header(raw)",
        "parseV10Response",
        "toPy312(), fromPy39_layout",
        "self.useV2_store = True",
    )

    @pytest.mark.parametrize("line", VERSION_NAMES)
    def test_a_version_token_in_a_name_is_not_flagged(self, line):
        """NEGATIVE CONTROL: a version token inside a camel-case name (as in
        `getV2Api`, `parseV10Response`, `toPy312`) is part of the name, not a
        planning label."""
        assert self._hits(line) == []

    @pytest.mark.parametrize(("line", "kind"), PLANTED)
    def test_each_label_shape_is_flagged(self, line, kind):
        """POSITIVE CONTROL: every shape the scan claims to catch is caught."""
        assert [hit_kind for _n, hit_kind, _t in self._hits(line)][:1] == [kind]

    @pytest.mark.parametrize("line", CLEAN)
    def test_real_terms_are_not_flagged(self, line):
        """NEGATIVE CONTROL: control-set names, percent-escapes, code points,
        timestamps and encodings are not labels."""
        assert self._hits(line) == []

    def test_the_scan_population_is_whole(self):
        """Every listed file exists, so a renamed or deleted file cannot keep
        a row that scans nothing."""
        missing = [relpath for relpath in self._population() if not (PLUGIN_ROOT / relpath).is_file()]
        assert missing == [], f"listed but absent: {missing}"

    @pytest.mark.parametrize("relpath", SCRIPTS + CREATED + LLM_EDITED)
    def test_the_files_carry_no_planning_label(self, relpath):
        text = (PLUGIN_ROOT / relpath).read_text(encoding="utf-8")
        assert len(text) > 200, f"{relpath} read as empty; the scan would pass vacuously"
        for exempt in self.LLM_EXEMPT.get(relpath, ()):
            text = exempt.sub("", text)
        assert self._hits(text) == [], f"planning labels in {relpath}"

    def test_the_file_left_out_would_fail_the_scan(self):
        """The exclusion is needed: the file is flagged whole. RED WHEN it
        reads clean, and so belongs in LLM_EDITED."""
        text = (PLUGIN_ROOT / self.LLM_NOT_SCANNED).read_text(encoding="utf-8")
        assert self.LLM_NOT_SCANNED not in self.LLM_EDITED
        assert self._hits(text), self.LLM_NOT_SCANNED

    @pytest.mark.parametrize("relpath", sorted(LLM_EXEMPT))
    def test_each_exemption_removes_text_the_scan_flags(self, relpath):
        """Each exemption is needed: the file's text it removes is flagged
        without it, and the flagged matches are the whole of what is
        removed (a pattern with a capture group would hand `findall` a part
        of each match, and the part alone would be what is checked)."""
        text = (PLUGIN_ROOT / relpath).read_text(encoding="utf-8")
        for exempt in self.LLM_EXEMPT[relpath]:
            matched = exempt.findall(text)
            assert matched, (relpath, exempt.pattern)
            assert all(self._hits(found) for found in set(matched)), (relpath, matched)
            removed = len(text) - len(exempt.sub("", text))
            assert removed == sum(len(found) for found in matched), (relpath, exempt.pattern)


def test_every_created_test_module_lists_its_text_pins():
    """A created test module that looks a literal up in Python source or a
    docstring keeps a `_KEPT_TEXT_PINS` table and checks it with
    `kept_pin_mismatch`, so each pinned wording has a stated reason. RED WHEN
    a module pins such text and keeps no checked table."""
    from fixtures.code_readers import source_text_pins

    created = [
        PLUGIN_ROOT / relpath for relpath in TestIdentityFilesCarryNoPlanningLabels.CREATED
        if Path(relpath).name.startswith("test_") and relpath.endswith(".py")
    ]
    pinning, unchecked = 0, {}
    for path in created:
        source = path.read_text(encoding="utf-8")
        pins = source_text_pins(source)
        pinning += bool(pins)
        if pins and not _checks_its_pin_table(source):
            unchecked[path.name] = sorted(pins)
    assert pinning >= 10, pinning  # control: the detector finds the pinning modules
    assert unchecked == {}, unchecked


def _checks_its_pin_table(source: str) -> bool:
    """Whether a module assigns `_KEPT_TEXT_PINS` at its top level and a
    `test_` function of it passes that name to `kept_pin_mismatch`, read
    from the syntax tree, so neither a comment nor a string counts."""
    tree = ast.parse(source)
    assigned = any(
        isinstance(target, ast.Name) and target.id == "_KEPT_TEXT_PINS"
        for node in tree.body if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
    )
    checked = any(
        isinstance(call, ast.Call)
        and getattr(call.func, "id", getattr(call.func, "attr", None)) == "kept_pin_mismatch"
        and any(isinstance(arg, ast.Name) and arg.id == "_KEPT_TEXT_PINS" for arg in call.args)
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef) and function.name.startswith("test_")
        for call in ast.walk(function)
    )
    return assigned and checked


@pytest.mark.parametrize("source, checked", [
    ("_KEPT_TEXT_PINS = {}\ndef test_each_kept_text_pin_names_a_pin_here():\n    assert kept_pin_mismatch(m, _KEPT_TEXT_PINS) == {}\n", True),
    ("# _KEPT_TEXT_PINS = {}\n# kept_pin_mismatch(m, _KEPT_TEXT_PINS)\n", False),
    ('NOTE = "_KEPT_TEXT_PINS = {} and kept_pin_mismatch(m, _KEPT_TEXT_PINS)"\n', False),
    ("_KEPT_TEXT_PINS = {}\ndef helper():\n    kept_pin_mismatch(m, _KEPT_TEXT_PINS)\n", False),
    ("_KEPT_TEXT_PINS = {}\ndef test_each_kept_text_pin_names_a_pin_here():\n    kept_pin_mismatch(m, {})\n", False),
    ("def test_each_kept_text_pin_names_a_pin_here():\n    kept_pin_mismatch(m, _KEPT_TEXT_PINS)\n", False),
], ids=["checked", "comment only", "string only", "not in a test", "another table", "no table"])
def test_a_pin_table_counts_only_when_a_test_checks_it(source, checked):
    """RED WHEN the two names anywhere in the text count as a checked table."""
    assert _checks_its_pin_table(source) is checked


def test_a_default_and_a_decorator_read_the_enclosing_scopes_bindings():
    """`scopes` puts a nested function's parameter default and decorator,
    and a class's base, among the ENCLOSING scope's nodes, so a name in one
    resolves with the bindings Python evaluates it under. RED WHEN they sit
    in the inner scope and resolve through the inner function's bindings."""
    from fixtures.identity_git import resolve_constant, scopes

    source = (
        'KEY = "module"\n'
        "def outer():\n"
        '    KEY = "a-outer"\n'
        "    @mark(KEY)\n"
        "    def inner(key=KEY, *, other=KEY):\n"
        '        KEY = "z-inner"\n'
        "        return KEY\n"
        "    class Held(base(KEY)):\n"
        '        KEY = "z-class"\n'
    )
    found = {}
    for nodes, visible in scopes(ast.parse(source)):
        for node in nodes:
            if isinstance(node, ast.Name) and node.id == "KEY" and isinstance(node.ctx, ast.Load):
                found.setdefault(node.lineno, []).append(resolve_constant(node, visible))
    # A name bound more than once in a scope resolves to its smallest value,
    # so the enclosing function's binding sorts first here.
    assert found == {4: ["a-outer"], 5: ["a-outer", "a-outer"], 7: ["z-inner"], 8: ["a-outer"]}


# The exact-text pins this module keeps: a function here that reads Python
# source or a docstring and looks a literal up in it must be listed with why
# a behaviour check cannot stand in for it.
_KEPT_TEXT_PINS = {
    "TestTheReadScopeCacheServesTheSecondRead.test_the_one_tick_limit_is_named_in_the_key_docstring": (
        "`_store_stat_key`'s docstring names a limit; the anchor ties that paragraph to the expected "
        "failure beside it, which turns red the day the limit is fixed"
    ),
}


def test_each_kept_text_pin_names_a_pin_here():
    """Every function here that pins Python source or docstring text is in
    `_KEPT_TEXT_PINS` with a reason, and every function listed there still
    pins it."""
    import sys

    from fixtures.code_readers import kept_pin_mismatch

    assert kept_pin_mismatch(sys.modules[__name__], _KEPT_TEXT_PINS) == {"unlisted": [], "stale": []}


class TestSourceTextPinsAreFound:
    """`source_text_pins`, which the kept-pin tables are checked against,
    finds a literal looked up in Python source or docstring text by every
    form it names, and spares text read from any other file, code read as a
    tree, and a value the code returns."""

    PINS = {
        "a docstring": 'def t():\n    assert "x y" in f.__doc__\n',
        "inspect.getsource": 'def t():\n    assert "x" not in inspect.getsource(f)\n',
        "ast.get_docstring": 'def t():\n    assert "x" in ast.get_docstring(node)\n',
        "a .py file's text": 'def t():\n    assert "x" in (ROOT / "m.py").read_text()\n',
        "a module's __file__": 'def t():\n    assert "x" in Path(m.__file__).read_text()\n',
        "a module-level path": 'SRC = ROOT / "m.py"\n\ndef t():\n    assert "x" in SRC.read_text()\n',
        "a local bound from the text": 'def t():\n    doc = " ".join(f.__doc__.split())\n    assert "x" in doc\n',
        "a str lookup": 'def t():\n    assert f.__doc__.count("x") == 1\n',
        "a regex": 'def t():\n    assert re.search("x", f.__doc__)\n',
        "a value looked up": 'def t():\n    for k in ROWS:\n        assert k in f.__doc__\n',
        "a method": 'class T:\n    def t(self):\n        assert "x" in f.__doc__\n',
        "an open() read of a .py file": 'def t():\n    assert "x" in open("m.py").read()\n',
        "a module-level name bound to the text": 'TEXT = (ROOT / "m.py").read_text()\n\ndef t():\n    assert "x" in TEXT\n',
        "a compiled pattern's lookup": 'PAT = re.compile("x")\n\ndef t():\n    assert PAT.search((ROOT / "m.py").read_text())\n',
    }
    NOT_PINS = {
        "a Markdown file": 'def t():\n    assert "x" in (ROOT / "SKILL.md").read_text()\n',
        "code read as a tree": (
            'def t():\n    tree = ast.parse(Path(m.__file__).read_text())\n'
            '    assert "x" in {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}\n'
        ),
        "a returned value": 'def t():\n    assert "x" in run()\n',
        "a docstring compared whole with a computed value": 'def t():\n    assert f.__doc__ == build()\n',
        "an open() read of another file": 'def t():\n    assert "x" in open("SKILL.md").read()\n',
        "a compiled pattern given other text": 'PAT = re.compile("x")\n\ndef t():\n    assert PAT.search(run())\n',
    }

    @pytest.mark.parametrize("form", sorted(PINS))
    def test_a_pin_is_found(self, form):
        from fixtures.code_readers import source_text_pins

        assert list(source_text_pins(self.PINS[form])) in (["t"], ["T.t"]), form

    @pytest.mark.parametrize("form", sorted(NOT_PINS))
    def test_an_honest_read_is_not_a_pin(self, form):
        from fixtures.code_readers import source_text_pins

        assert source_text_pins(self.NOT_PINS[form]) == {}, form

    def test_a_table_is_checked_both_ways(self, tmp_path, monkeypatch):
        """An unlisted pin and a listed function that pins nothing are both
        reported; a listed data table is only checked to exist."""
        import importlib
        import sys

        from fixtures.code_readers import kept_pin_mismatch

        (tmp_path / "pinned_module.py").write_text(
            'def f():\n    """x y"""\n\n\ndef pins():\n    assert "x" in f.__doc__\n\n\n'
            'def honest():\n    assert f() is None\n\n\nTABLE = {"a": 1}\n',
            encoding="utf-8",
        )
        monkeypatch.syspath_prepend(str(tmp_path))
        # Recorded as absent, so teardown drops the module the import adds.
        monkeypatch.setitem(sys.modules, "pinned_module", None)
        del sys.modules["pinned_module"]
        module = importlib.import_module("pinned_module")
        assert kept_pin_mismatch(module, {"TABLE": "a judgement"}) == {"unlisted": ["pins"], "stale": []}
        assert kept_pin_mismatch(module, {"pins": "r", "honest": "r"}) == {"unlisted": [], "stale": ["honest"]}
        assert kept_pin_mismatch(module, {"pins": "r"}) == {"unlisted": [], "stale": []}
        with pytest.raises(AssertionError):
            kept_pin_mismatch(module, {"pins": ""})
        with pytest.raises(AssertionError):
            kept_pin_mismatch(module, {"gone": "r"})


@pytest.mark.parametrize(("body", "pinned"), [
    ("from pathlib import Path\n\n\ndef f():\n    assert 'x' in Path(__file__).read_text()\n", True),
    ("def f():\n    assert 'x' in open(__file__).read()\n", True),
    ("import inspect\nimport re as regex\n\n\ndef f():\n    assert regex.search('x', inspect.getsource(f))\n", True),
    ("from pathlib import Path\nROOT = Path(__file__).resolve().parent\n\n\n"
     "def f():\n    assert 'x' in (ROOT / 'doc.md').read_text()\n", False),
    ("from pathlib import Path\nimport m\n\n\n"
     "def f():\n    assert 'x' in (Path(m.__file__).parent / 'SKILL.md').read_text()\n", False),
    ("import m\n\n\ndef f():\n    assert 'x' in open(m.__file__).read()\n", True),
])
def test_source_text_pins_reads_the_own_file_and_an_re_alias(body, pinned):
    """Control rows for `source_text_pins`: a lookup in the module's own
    file read through a bare `__file__`, and an `re` call under an alias,
    are pins; a Markdown file under a folder derived from `__file__` is not.
    RED WHEN the bare `__file__` or the alias is missed again."""
    from fixtures.code_readers import source_text_pins

    assert bool(source_text_pins(body)) is pinned, source_text_pins(body)


# Created modules whose string literals are sample test modules, built for a
# scanner's own controls: a test named in one is no pointer to a test of the
# suite. One is left out whole; the other gives up the one name it uses.
_SAMPLE_MODULES = ("tests/test_no_test_nested_in_a_function.py",)
# (The name is assembled so this file does not name it in turn.)
_SAMPLE_NAMES = {"tests/test_store_sqlite_copy_guard.py": frozenset({"test_" + "x"})}


class TestTheCensusProseNamesTestsThatExist:
    """A comment or docstring in a Python file this change created that
    names a test or a test class names one that exists, so a rename cannot
    leave a pointer to nothing behind it.

    NOT COVERED: a name is looked up suite-wide, by its bare name. A pointer
    is satisfied by a function or class of that name in any file under
    tests/, not only in the module the prose means, so a rename is missed
    while another module defines the old name. A string literal is read as
    prose, so the modules whose strings are sample source are listed in
    `_SAMPLE_MODULES` and `_SAMPLE_NAMES` and their sample names are not
    read."""

    # Every created Python file: the same list the label scan reads.
    MODULES = tuple(
        relpath for relpath in TestIdentityFilesCarryNoPlanningLabels.CREATED
        if relpath.endswith(".py") and relpath not in _SAMPLE_MODULES
    )
    # A name that starts like a test function or a test class, and is not a
    # module file name (ending `.py`) or a prefix (ending `_`).
    NAME = re.compile(r"(?<![\w.])(test_\w*[^\W_]|Test[A-Z]\w*)(?![\w.]*\.py)\b")

    @classmethod
    def _names(cls, source: str) -> set:
        import io
        import tokenize

        prose = [
            token.string for token in tokenize.generate_tokens(io.StringIO(source).readline)
            if token.type in (tokenize.COMMENT, tokenize.STRING)
        ]
        return set(cls.NAME.findall("\n".join(prose)))

    @staticmethod
    @functools.lru_cache(maxsize=1)
    def _defined() -> frozenset:
        import ast

        names = {path.stem for path in (PLUGIN_ROOT / "tests").rglob("*.py")}
        for path in (PLUGIN_ROOT / "tests").rglob("*.py"):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError):
                continue
            names |= {
                node.name for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            }
        return frozenset(names)

    def test_every_named_test_exists(self):
        defined = self._defined()
        named = {
            relpath: self._names((PLUGIN_ROOT / relpath).read_text(encoding="utf-8"))
            for relpath in self.MODULES
        }
        assert sum(len(names) for names in named.values()) > 10, named  # control: the prose names tests
        dangling = {
            relpath: sorted(missing) for relpath, names in named.items()
            if (missing := names - defined - _SAMPLE_NAMES.get(relpath, frozenset()))
        }
        assert dangling == {}, f"prose names a test that does not exist: {dangling}"

    def test_each_sample_exemption_is_needed(self):
        """A module left out, and a name given up, would otherwise be reported:
        an exemption that no longer hides anything is removed."""
        defined = self._defined()
        for relpath in _SAMPLE_MODULES:
            assert self._names((PLUGIN_ROOT / relpath).read_text(encoding="utf-8")) - defined, relpath
        for relpath, sample in _SAMPLE_NAMES.items():
            assert relpath in self.MODULES, relpath
            named = self._names((PLUGIN_ROOT / relpath).read_text(encoding="utf-8"))
            assert sample <= named - defined, (relpath, sorted(sample - (named - defined)))

    def test_a_renamed_test_is_found(self):
        """Control: a comment naming a test that is not defined anywhere is
        found, and a module file name and a glob prefix are not names."""
        source = (
            "# see `test_" + "nothing_is_named_this` and Test" + "NoSuchClass\n"
            "# test_identity_rung_parity.py, test_identity_*.py, test_remediation_\n"
        )
        assert self._names(source) - self._defined() == {
            "test_" + "nothing_is_named_this", "Test" + "NoSuchClass",
        }
