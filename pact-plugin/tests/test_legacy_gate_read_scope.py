"""The legacy gate: the memory store's read scope, its session evidence and
the prune ledger.

The file also holds the rules those arms lean on: the pre-change folder name
of each checkout shape, how `core.bare` is read from a config file and by
git, how a session start and a file row are dated against the clone, how a
bucket filed under another spelling of this checkout's id folds onto it in a
rekey, and the CLI's refusal envelopes for a legacy-bucket write and for an
id a rule rejects.

Each arm states, in its name or its docstring, the behaviour whose loss it
catches.

ONE MODULE ON PURPOSE: the arms share the store-seeding, evidence and
git-environment helpers defined below the imports, and a split would give
those helpers a second home. Each subsystem starts at the `# ---` heading
quoted here:

- the read scope: "The first read on an absent DERIVED store";
- the session record and its window: "The session record is read bounded,
  regular files only";
- the prune ledger: "A held ledger lock costs the line, never a hung hook";
- how the store is opened: "A hot rollback journal blocks the immutable open";
- bucket ownership (shared buckets, foreign rows, the session census): "A
  bucket shared with another checkout is not admitted whole";
- pre-change names and `core.bare`: "Pre-change names, the gated sources,
  the census subfolder rule" and "A separate-git-dir checkout's old bucket";
- the CLI's refusal envelopes: "The scope docstring and the legacy-write
  refusal envelope" and "No refusal echoes a caller id a rule rejects, and
  no ';' reaches the store";
- the rekey of a bucket read on session evidence: "A bucket read on session
  evidence alone needs an explicit --to";
- which sessions are judged and how one is dated: "A folder-name id's own
  bucket is not judged; the legacy rule stays" and "A resume or heal
  rewrites started_at; the session is dated by its first start".
"""

from __future__ import annotations

import fcntl
from helpers import CHILD_PYTHON
import json
import logging
import os
import stat
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from fixtures.identity_git import (
    assert_outside_repository,
    make_repo,
    make_worktree,
    run_git,
    seed_session_evidence,
)
# The store's own SQLite (tests/test_store_sqlite_copy_guard.py).
from scripts.database import db_connection, ensure_initialized, sqlite3
from scripts.memory_api import PACTMemory
from shared import pact_context

import session_end
from scripts import memory_api

NAME = "widget"


def _git_env() -> dict:
    """The environment a fixture runs git under: no inherited `GIT_` variable
    and no user or system configuration, so a developer's settings and
    templates stay out of the repository it builds."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    return env


def _seed(store: Path, bucket: str, files=(), session_id: str = "s") -> None:
    """One memory in `bucket` written by `session_id`, plus file rows."""
    with db_connection(store) as conn:
        ensure_initialized(conn)
        conn.execute(
            "INSERT INTO memories "
            "(id, context, project_id, session_id, created_at, updated_at) "
            "VALUES (?, 'ctx', ?, ?, '2026-01-01T00:00:00+00:00', "
            "'2026-01-01T00:00:00+00:00')",
            (f"m-{session_id}-{len(files)}", bucket, session_id),
        )
        for index, path in enumerate(files):
            conn.execute(
                "INSERT INTO files (id, path, project_id) VALUES (?, ?, ?)",
                (f"f{index}", str(path), bucket),
            )
        conn.commit()


@pytest.fixture
def scopes_clean():
    memory_api._LEGACY_SCOPE_CACHE.clear()
    memory_api._EXCLUSION_WARNED.clear()
    yield
    memory_api._LEGACY_SCOPE_CACHE.clear()
    memory_api._EXCLUSION_WARNED.clear()


# ---------------------------------------------------------------------------
# The first read on an absent DERIVED store
# ---------------------------------------------------------------------------


def test_first_read_on_absent_derived_store_answers_empty_with_schema(
    tmp_path, monkeypatch
):
    """The catch-up is skipped (as when its session marker is spent), so only
    the read path itself can create the schema. Before the fix the store was
    left with no tables and the read failed."""
    assert_outside_repository(tmp_path)
    root = tmp_path / "derived"
    monkeypatch.setenv("PACT_TEST_MEMORY_DIR", str(root))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(memory_api, "_ensure_ready", lambda: None)
    memory = PACTMemory(session_id="s", project_id="github.com/acme/widget")
    assert memory.list(limit=5) == []
    store = root / "memory.db"
    with closing(sqlite3.connect(str(store))) as conn, conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert "memories" in tables, sorted(tables)


# ---------------------------------------------------------------------------
# A folder-name id's own bucket is read without judgement
# ---------------------------------------------------------------------------


@pytest.fixture
def basename_env(tmp_path, monkeypatch, scopes_clean):
    """A repository with no origin, so its id is its folder name, and a
    same-named project folder elsewhere (non-git, marked by `.claude`)."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "mine" / NAME)
    other = tmp_path / "theirs" / NAME
    (other / ".claude").mkdir(parents=True)
    (other / "src.py").write_text("x\n")
    (repo / "src.py").write_text("x\n")
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    return repo, other, tmp_path / "store.db"


def _evidence(store: Path, bucket: str, roots) -> dict:
    """`bucket_evidence` for `bucket` against `roots`."""
    from scripts.database import bucket_evidence

    with closing(sqlite3.connect(str(store))) as conn, conn:
        conn.row_factory = sqlite3.Row
        return bucket_evidence(
            conn, bucket, [str(Path(root).resolve()) for root in roots],
            recorded_dirs=memory_api._recorded_project_dirs,
        )


def _basename_memory(store: Path) -> PACTMemory:
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._project_id_shape == "basename", memory._project_id
    assert memory._project_id == NAME
    return memory


def _verdicts(monkeypatch) -> list:
    """The buckets `_bucket_verdict` judges from here on."""
    judged = []
    real = PACTMemory._bucket_verdict

    def spy(self, connection, store, candidate, *args, **kwargs):
        judged.append(candidate)
        return real(self, connection, store, candidate, *args, **kwargs)

    monkeypatch.setattr(PACTMemory, "_bucket_verdict", spy)
    return judged


def test_folder_name_read_keeps_a_bucket_placed_here(basename_env, monkeypatch):
    """A folder-name id's own bucket is read without judgement: with a row
    under this repository, no verdict is taken and the bucket is the scope."""
    repo, other, store = basename_env
    _seed(store, NAME, files=[repo / "src.py"])
    memory = _basename_memory(store)
    judged = _verdicts(monkeypatch)
    assert memory._read_project_scopes() == (NAME,)
    assert judged == [] and memory._legacy_scope_state is None, (judged, memory._legacy_scope_state)


def test_folder_name_read_keeps_a_bucket_whose_paths_are_gone(basename_env, monkeypatch):
    """A moved no-origin repository keeps its own bucket: its rows name paths
    that no longer exist, and the own bucket is read without judgement."""
    repo, other, store = basename_env
    _seed(store, NAME, files=[other.parent / "moved-away" / "src.py"])
    memory = _basename_memory(store)
    judged = _verdicts(monkeypatch)
    assert memory._read_project_scopes() == (NAME,)
    assert judged == [] and memory._legacy_scope_state is None, (judged, memory._legacy_scope_state)


def test_folder_name_save_into_its_own_bucket_is_not_refused(basename_env):
    """A folder-name id writes into its own bucket without judgement."""
    repo, other, store = basename_env
    _seed(store, NAME, files=[repo / "src.py"])
    assert _basename_memory(store)._project_id_for_write() == NAME


# ---------------------------------------------------------------------------
# A removed linked worktree of this repository is not "elsewhere"
# ---------------------------------------------------------------------------


def test_removed_worktree_session_is_unattributed_after_removal(
    tmp_path, monkeypatch
):
    """Present: the worktree's session counts here. Removed: it places the
    rows nowhere (never elsewhere), and the reaper's line for it is None, so
    a later sweep cannot record it elsewhere: no in/out/in."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / NAME)
    worktree = make_worktree(repo, tmp_path / "wt")
    config = tmp_path / "home" / ".claude"
    context = seed_session_evidence(config, worktree, "wts")
    store = tmp_path / "store.db"
    _seed(store, NAME, session_id="wts")
    roots = [str(repo.resolve()), str(worktree.resolve())]
    common = (repo / ".git").resolve()

    def census():
        with closing(sqlite3.connect(str(store))) as conn, conn:
            return memory_api._legacy_session_census(conn, NAME, roots, common)

    assert census()["here"] == 1
    run_git("worktree", "remove", "--force", str(worktree), cwd=repo)
    removed = census()
    assert removed["elsewhere"] == 0 and removed["unattributed"] == 1, removed
    # And the reaper, when it sweeps the folder, writes no ledger line for a
    # session whose directory is gone, so nothing moves it elsewhere later.
    assert session_end._pruned_session_line(context.parent) is None


def test_an_existing_directory_outside_the_roots_is_still_elsewhere(tmp_path):
    """Control: the vanished-directory rule does not blunt the foreign arm."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / NAME)
    other = make_repo(tmp_path / "other" / NAME)
    config = tmp_path / "home" / ".claude"
    seed_session_evidence(config, other, "far")
    store = tmp_path / "store.db"
    _seed(store, NAME, session_id="far")
    with closing(sqlite3.connect(str(store))) as conn, conn:
        counts = memory_api._legacy_session_census(
            conn, NAME, [str(repo.resolve())], (repo / ".git").resolve()
        )
    assert counts["elsewhere"] == 1, counts


# ---------------------------------------------------------------------------
# The session record is read bounded, regular files only
# ---------------------------------------------------------------------------


def test_session_record_read_refuses_a_fifo_without_blocking(tmp_path):

    os.mkfifo(tmp_path / "pact-session-context.json")
    # Read on a daemon thread with a bounded wait, so a read that blocks on
    # the FIFO fails here instead of hanging the run.
    answers = []
    worker = threading.Thread(
        target=lambda: answers.append(pact_context.read_session_record(tmp_path)), daemon=True
    )
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "the session record FIFO was opened and blocked"
    assert answers == [None]


def test_session_record_read_refuses_an_oversized_file(tmp_path):
    """A record that is valid JSON, padded with trailing whitespace past the
    size cap, is refused. The padding keeps it valid JSON, so only the cap
    can refuse it: the bytes a capped read takes still parse. RED WHEN the
    cap is dropped."""
    record = json.dumps({"session_id": "s"})
    path = tmp_path / "pact-session-context.json"
    # control: the same record under the cap is read
    path.write_text(record + " " * 10)
    assert pact_context.read_session_record(tmp_path) == {"session_id": "s"}
    path.write_text(record + " " * pact_context.SESSION_CONTEXT_MAX_BYTES)
    assert pact_context.read_session_record(tmp_path) is None


def test_session_record_read_refuses_a_symlink_and_reads_a_regular_file(tmp_path):
    real = tmp_path / "real.json"
    real.write_text(json.dumps({"session_id": "s"}))
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / "pact-session-context.json").symlink_to(real)
    assert pact_context.read_session_record(linked) is None
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "pact-session-context.json").write_text(json.dumps({"session_id": "s"}))
    assert pact_context.read_session_record(plain) == {"session_id": "s"}


# ---------------------------------------------------------------------------
# A window that starts on a line boundary keeps its first line
# ---------------------------------------------------------------------------


def _lines(count: int) -> bytes:
    return b"".join(
        json.dumps({"session_id": f"s{index}"}).encode() + b"\n"
        for index in range(count)
    )


def test_ledger_reader_keeps_a_whole_first_line_on_a_boundary(tmp_path, monkeypatch):
    data = _lines(4)
    line = len(data) // 4
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_bytes(data)
    monkeypatch.setattr(memory_api, "_PRUNE_LEDGER_TAIL_BYTES", 2 * line)
    ids = [r["session_id"] for r in memory_api._pruned_session_records(ledger)]
    assert ids == ["s2", "s3"]


def test_ledger_reader_drops_a_partial_first_line(tmp_path, monkeypatch):
    """Control: a window starting mid-line still drops the partial line."""
    data = _lines(4)
    line = len(data) // 4
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_bytes(data)
    monkeypatch.setattr(memory_api, "_PRUNE_LEDGER_TAIL_BYTES", 2 * line + 3)
    ids = [r["session_id"] for r in memory_api._pruned_session_records(ledger)]
    assert ids == ["s2", "s3"]


def test_ledger_compaction_keeps_a_whole_first_line_on_a_boundary(
    tmp_path, monkeypatch
):
    data = _lines(4)
    line = len(data) // 4
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_bytes(data)
    monkeypatch.setattr(session_end, "_PRUNE_LEDGER_KEEP_BYTES", 2 * line)
    fd = os.open(ledger, os.O_RDWR)
    try:
        session_end._compact_ledger(ledger, fd, len(data))
    finally:
        os.close(fd)
    assert ledger.read_bytes() == data[2 * line:]


@pytest.mark.parametrize("dir_fsync_fails", [False, True])
def test_ledger_compaction_flushes_its_folder_after_the_rename(tmp_path, monkeypatch, dir_fsync_fails):
    """Before any line is dropped, the cut marker is made and its folder
    fsynced, so a crash after the drop cannot leave a cut ledger with no
    marker; after the cut-back file is renamed over the ledger, the folder is
    fsynced again, so the rename survives a crash. A folder fsync that fails
    leaves the marker and the trim done. RED WHEN the marker's folder flush
    is dropped or comes after the rename, the folder is not fsynced after the
    rename, or a failed flush breaks the trim."""
    data = _lines(4)
    line = len(data) // 4
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_bytes(data)
    monkeypatch.setattr(session_end, "_PRUNE_LEDGER_KEEP_BYTES", 2 * line)
    real_fsync = os.fsync
    synced = []

    def fsync(fd):
        is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
        synced.append("dir" if is_dir else "file")
        if is_dir and dir_fsync_fails:
            raise OSError(5, "Input/output error")
        return real_fsync(fd)

    real_replace = os.replace

    def replace(source, target, *args, **kwargs):
        synced.append("replace")
        return real_replace(source, target, *args, **kwargs)

    monkeypatch.setattr(session_end.os, "fsync", fsync)
    monkeypatch.setattr(session_end.os, "replace", replace)
    fd = os.open(ledger, os.O_RDWR)
    try:
        session_end._compact_ledger(ledger, fd, len(data))
    finally:
        os.close(fd)
    assert synced == ["dir", "file", "replace", "dir"], synced
    assert (tmp_path / session_end.PRUNE_LEDGER_CUT_NAME).exists()
    assert ledger.read_bytes() == data[2 * line:]


def test_ledger_compaction_keeps_no_partial_line_when_the_window_has_no_newline(
    tmp_path, monkeypatch
):
    """The window lies inside one line (no newline in it): it keeps nothing.
    RED WHEN a find() of -1 keeps the whole window, a partial line."""
    data = _lines(2) + b"y" * 50
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_bytes(data)
    monkeypatch.setattr(session_end, "_PRUNE_LEDGER_KEEP_BYTES", 20)
    fd = os.open(ledger, os.O_RDWR)
    try:
        session_end._compact_ledger(ledger, fd, len(data))
    finally:
        os.close(fd)
    assert ledger.read_bytes() == b""


# ---------------------------------------------------------------------------
# A held ledger lock costs the line, never a hung hook
# ---------------------------------------------------------------------------


def test_held_ledger_lock_skips_the_line_within_the_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(session_end, "_LEDGER_LOCK_ATTEMPTS", 3)
    monkeypatch.setattr(session_end, "_LEDGER_LOCK_PAUSE_SECONDS", 0.01)
    ledger = tmp_path / pact_context.PRUNE_LEDGER_NAME
    ledger.write_bytes(b"")
    holder = os.open(ledger, os.O_RDWR)
    fcntl.flock(holder, fcntl.LOCK_EX)
    # In a thread, so an unbounded lock fails this test instead of hanging it.
    answers = []
    append = threading.Thread(
        target=lambda: answers.append(session_end._append_ledger_line(tmp_path, '{"session_id": "x"}\n')),
    )
    try:
        append.start()
        append.join(5)
        assert not append.is_alive(), "the ledger append waited on the lock"
    finally:
        os.close(holder)
        append.join()
    # False: the line was skipped, so the caller keeps the folder.
    assert answers == [False], answers
    assert ledger.read_bytes() == b""
    assert session_end._append_ledger_line(tmp_path, '{"session_id": "x"}\n') is True
    assert ledger.read_bytes() == b'{"session_id": "x"}\n'


def test_a_symlink_planted_after_the_lstat_is_refused_as_unopened(tmp_path, monkeypatch):
    """A ledger swapped for a symlink between the lstat and the open is
    refused by O_NOFOLLOW, and the append answers False (not opened), so the
    caller tries its remaining lines without waiting. RED WHEN the refused
    open is swallowed and answered True, or the symlink's target is written."""
    ledger = tmp_path / session_end.PRUNE_LEDGER_NAME
    ledger.write_bytes(b"")
    target = tmp_path / "elsewhere"
    target.write_bytes(b"")
    real_lstat = os.lstat
    swapped = []

    def lstat_then_swap(path, *args, **kwargs):
        result = real_lstat(path, *args, **kwargs)
        if Path(path) == ledger and not swapped:
            swapped.append(1)
            ledger.unlink()
            ledger.symlink_to(target)
        return result

    monkeypatch.setattr(session_end.os, "lstat", lstat_then_swap)
    assert session_end._append_ledger_line(tmp_path, '{"session_id": "x"}\n') is False
    assert swapped == [1]
    assert target.read_bytes() == b""


def test_a_failure_before_the_lock_answers_unopened(tmp_path, monkeypatch):
    """A ledger that cannot even be looked at (an lstat error other than
    not-found) was never opened or locked, so the append answers False.
    RED WHEN the catch-all answers True for it."""
    real_lstat = os.lstat
    ledger = tmp_path / session_end.PRUNE_LEDGER_NAME

    def refused(path, *args, **kwargs):
        if Path(path) == ledger:
            raise PermissionError(13, "Permission denied")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(session_end.os, "lstat", refused)
    assert session_end._append_ledger_line(tmp_path, '{"session_id": "x"}\n') is False
    assert not ledger.exists()


def test_an_append_that_fails_partway_leaves_no_partial_line(tmp_path, monkeypatch):
    """RED WHEN a short write followed by ENOSPC leaves the partial line for
    the next append to join onto."""
    ledger = tmp_path / session_end.PRUNE_LEDGER_NAME
    ledger.write_bytes(b'{"session_id": "a"}\n')
    real_write = os.write
    calls = []

    def short_then_full(fd, data):
        calls.append(len(data))
        if len(calls) == 1:
            return real_write(fd, data[:5])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(session_end.os, "write", short_then_full)
    # The line was not written, so the append answers False and the reaper
    # keeps that folder for a later sweep.
    assert session_end._append_ledger_line(tmp_path, '{"session_id": "b"}\n') is False
    monkeypatch.setattr(session_end.os, "write", real_write)
    assert len(calls) == 2
    assert ledger.read_bytes() == b'{"session_id": "a"}\n'
    session_end._append_ledger_line(tmp_path, '{"session_id": "c"}\n')
    assert ledger.read_bytes() == b'{"session_id": "a"}\n{"session_id": "c"}\n'


# ---------------------------------------------------------------------------
# A hot rollback journal blocks the immutable open
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
def test_a_journal_beside_the_store_blocks_the_immutable_open(
    tmp_path, monkeypatch, suffix
):
    store = tmp_path / "store.db"
    with closing(sqlite3.connect(str(store))) as conn, conn:
        conn.execute("CREATE TABLE t (x)")
    opened = []
    real_connect = sqlite3.connect

    def spy(database, *args, **kwargs):
        opened.append(database)
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(memory_api.sqlite3, "connect", spy)
    memory_api._read_only_connection(str(store)).close()
    assert "immutable=1" in opened[-1]
    stamp_without = memory_api._store_stamp(str(store))
    Path(str(store) + suffix).write_bytes(b"")
    memory_api._read_only_connection(str(store)).close()
    assert "immutable=1" not in opened[-1]
    assert memory_api._store_stamp(str(store)) != stamp_without


# ---------------------------------------------------------------------------
# A bucket shared with another checkout is not admitted whole
# ---------------------------------------------------------------------------

ORIGIN = "https://github.com/Acme/Widget.git"
CANONICAL = "github.com/acme/widget"


@pytest.fixture
def shared_bucket(tmp_path, monkeypatch, scopes_clean):
    """Two checkouts, one bucket: `widget` has an origin, `other/widget` has none, and
    the `widget` folder-name bucket holds one row from each."""
    assert_outside_repository(tmp_path)
    mine = make_repo(tmp_path / NAME, remote=ORIGIN)
    theirs = make_repo(tmp_path / "other" / NAME)
    for repo in (mine, theirs):
        (repo / "src.py").write_text("x\n")
    store = tmp_path / "store.db"
    _seed(store, NAME, files=[theirs / "src.py", mine / "src.py"])
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    memory_api._UNPROVEN_WARNED.clear()
    yield mine, theirs, store
    memory_api._UNPROVEN_WARNED.clear()


def test_a_bucket_with_a_foreign_row_is_not_read_whole(shared_bucket, monkeypatch, caplog):
    mine, theirs, store = shared_bucket
    monkeypatch.chdir(mine)
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._project_id == CANONICAL
    with caplog.at_level(logging.WARNING):
        assert memory._read_project_scopes() == (CANONICAL,)
    state = memory._legacy_scope_state
    assert state["unproven"] and not state["verified"], state
    assert state["unproven_reason"] == "foreign_rows"
    assert state["detail"]["foreign_rows"] == 1
    assert state["detail"]["contained_rows"] == 1
    assert "1 of its file rows lies in another checkout" in caplog.text


def test_a_defaulted_rekey_refuses_the_shared_bucket(shared_bucket, monkeypatch, capfd):
    from scripts.cli import main

    mine, theirs, store = shared_bucket
    monkeypatch.chdir(mine)
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", f"--from={NAME}", "--db-path", str(store)])
    envelope = json.loads(capfd.readouterr().err)
    assert exit_info.value.code == 1, envelope
    assert envelope["error"] == "REKEY_REFUSED"
    assert "1 of its file rows lies in another checkout" in envelope["message"]
    # An explicit --to into this checkout's id is refused too, dry run
    # included: the move would take the other checkout's rows with it.
    memory_api._LEGACY_SCOPE_CACHE.clear()
    with pytest.raises(SystemExit) as exit_info:
        main([
            "project-id", "rekey", f"--from={NAME}", f"--to={CANONICAL}",
            "--db-path", str(store),
        ])
    envelope = json.loads(capfd.readouterr().err)
    assert exit_info.value.code == 1 and envelope["error"] == "REKEY_REFUSED", envelope
    assert "holds rows placed in another checkout too" in envelope["message"], envelope
    memory_api._LEGACY_SCOPE_CACHE.clear()
    with pytest.raises(SystemExit) as exit_info:
        main([
            "project-id", "rekey", f"--from={NAME}", f"--to={CANONICAL}",
            "--from-another-repository", "--db-path", str(store),
        ])
    assert exit_info.value.code == 0, capfd.readouterr()


def test_a_foreign_row_whose_path_is_gone_is_no_evidence(shared_bucket, monkeypatch):
    """Control: the vanished row leaves the bucket verified and read."""
    mine, theirs, store = shared_bucket
    (theirs / "src.py").unlink()
    monkeypatch.chdir(mine)
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._read_project_scopes() == (CANONICAL, NAME)
    assert memory._legacy_scope_state["verified"] is True


# ---------------------------------------------------------------------------
# The folder-name save refusal is a refusal with a usable remedy
# ---------------------------------------------------------------------------


def test_the_gate_calls_a_shared_bucket_unverified(shared_bucket):
    """The gate itself: a row here plus an existing row in another checkout is
    not `verified`."""
    from scripts.database import bucket_evidence

    mine, theirs, store = shared_bucket
    with closing(sqlite3.connect(str(store))) as conn, conn:
        conn.row_factory = sqlite3.Row
        detail = bucket_evidence(conn, NAME, [str(mine.resolve())])
    assert detail["foreign_rows"] == 1 and detail["contained_rows"] == 1, detail
    verdict = memory_api.decide_bucket(detail, None)
    assert verdict.state == "unproven" and not verdict.read, verdict


def test_session_evidence_does_not_admit_a_shared_bucket(
    shared_bucket, monkeypatch, tmp_path
):
    """Admission: a session recorded here would admit an unverified bucket,
    but a foreign file row still keeps it out."""
    mine, theirs, store = shared_bucket
    seed_session_evidence(tmp_path / "home" / ".claude", mine, "s")
    monkeypatch.chdir(mine)
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._read_project_scopes() == (CANONICAL,)
    assert memory._legacy_scope_state["unproven_reason"] == "foreign_rows"
    # The census is skipped once a foreign file row decides.
    assert memory._legacy_scope_state["sessions"] is None


# ---------------------------------------------------------------------------
# Ownership rule: the two foreign-row rules and the census enclosing folder
# (the matrix and its structural arms live in test_legacy_ownership_matrix.py)
# ---------------------------------------------------------------------------

def test_an_enclosing_checkout_is_not_a_rival(tmp_path, monkeypatch, scopes_clean):
    """Rule (a): a `.git` above both the row and the root (`$HOME` dotfiles)
    is this repository's surroundings, so its rows are neutral. The
    enclosing repository is named `home-repo`, unlike the bucket: one named
    like the bucket is a rival instead, which
    test_an_enclosing_checkout_named_like_the_bucket_is_a_rival pins."""
    assert_outside_repository(tmp_path)
    home = make_repo(tmp_path / "home-repo")
    root = make_repo(home / "code" / NAME, remote=ORIGIN)
    (home / "notes").mkdir()
    (home / "notes" / "n.md").write_text("x\n")
    (root / "src.py").write_text("x\n")
    store = tmp_path / "store.db"
    _seed(store, NAME, files=[home / "notes" / "n.md", root / "src.py"])
    monkeypatch.chdir(root)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._read_project_scopes() == (CANONICAL, NAME)
    assert memory._legacy_scope_state["detail"]["neutral_outside"] == 1


def test_an_enclosing_checkout_named_like_the_bucket_is_a_rival(tmp_path, monkeypatch, scopes_clean):
    """The enclosing repository of the arm above, named like the bucket: its
    row outside the root counts as a rival's, so the bucket is not read.
    RED WHEN every enclosing checkout is taken as neutral surroundings."""
    assert_outside_repository(tmp_path)
    home = make_repo(tmp_path / NAME)
    root = make_repo(home / "code" / NAME, remote=ORIGIN)
    (home / "notes").mkdir()
    (home / "notes" / "n.md").write_text("x\n")
    (root / "src.py").write_text("x\n")
    store = tmp_path / "store.db"
    _seed(store, NAME, files=[home / "notes" / "n.md", root / "src.py"])
    monkeypatch.chdir(root)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._read_project_scopes() == (CANONICAL,)
    assert memory._legacy_scope_state["detail"]["foreign_rows"] == 1, memory._legacy_scope_state


def test_an_unmarked_folder_named_like_the_bucket_is_neutral(basename_env):
    """Rule (b) needs a marker: a bare `~/.config/<B>`-like folder is neutral."""
    repo, other, store = basename_env
    (other / ".claude").rmdir()
    _seed(store, NAME, files=[other / "src.py"])
    evidence = _evidence(store, NAME, [repo])
    assert evidence["foreign_rows"] == 0 and evidence["neutral_outside"] == 1, evidence


def test_a_file_named_like_the_bucket_is_never_a_rival_folder(basename_env):
    """A tracked FILE named like the bucket, even in a marked folder, is
    neutral: rule (b) needs a folder named like the bucket that holds the
    marker, and a file holds none. That the walk takes strict ancestors only
    is pinned by test_a_tracked_directory_named_like_the_bucket_is_not_its_own_rival."""
    repo, other, store = basename_env
    notes = other.parent / "notes"
    (notes / ".claude").mkdir(parents=True)
    (notes / NAME).write_text("x\n")
    _seed(store, NAME, files=[notes / NAME])
    assert _evidence(store, NAME, [repo])["foreign_rows"] == 0


def test_a_session_folder_enclosing_the_root_is_neutral(tmp_path):
    """Census: a session launched in a folder that encloses the root (`$HOME`)
    is not `elsewhere`."""
    assert_outside_repository(tmp_path)
    root = make_repo(tmp_path / "outer" / NAME)
    seed_session_evidence(tmp_path / "home" / ".claude", tmp_path / "outer", "up")
    store = tmp_path / "store.db"
    _seed(store, NAME, session_id="up")
    with closing(sqlite3.connect(str(store))) as conn, conn:
        counts = memory_api._legacy_session_census(
            conn, NAME, [str(root.resolve())], (root / ".git").resolve()
        )
    assert counts["elsewhere"] == 0 and counts["unattributed"] == 1, counts


# ---------------------------------------------------------------------------
# Pre-change names, the gated sources, the census subfolder rule
# and the re-decide on a moved store
# ---------------------------------------------------------------------------


def test_the_pre_change_name_follows_the_old_resolver(tmp_path):
    """A checkout's name, a linked worktree's main name, a separate git dir's
    parent name, a submodule's none, and an unreadable `.git` file unknown."""
    import subprocess

    from scripts.database import UNKNOWN_NAME, pre_change_name

    assert_outside_repository(tmp_path)
    main = make_repo(tmp_path / "proj")
    worktree = make_worktree(main, tmp_path / "proj-feat")
    plain = tmp_path / "plain" / "folder"
    plain.mkdir(parents=True)
    (tmp_path / "gitdirs").mkdir()
    sep = tmp_path / "sep"
    subprocess.run(
        ["git", "init", "-q", "--separate-git-dir", str(tmp_path / "gitdirs" / "store"), str(sep)],
        check=True, env=_git_env(),
    )
    broken = tmp_path / "broken"
    broken.mkdir()
    os.mkfifo(broken / ".git")
    assert pre_change_name(str(main)) == "proj"
    assert pre_change_name(str(worktree.resolve())) == "proj"
    assert pre_change_name(str(plain)) == "folder"
    assert pre_change_name(str(sep)) == "gitdirs"
    # Read on a daemon thread with a bounded wait, so a read that blocks on
    # the FIFO fails here instead of hanging the run.
    answers = []
    worker = threading.Thread(
        target=lambda: answers.append(pre_change_name(str(broken))), daemon=True
    )
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "the `.git` FIFO was opened and blocked"
    assert len(answers) == 1 and answers[0] is UNKNOWN_NAME, answers
    source = make_repo(tmp_path / "subsrc")
    run_git(
        "-c", "protocol.file.allow=always", "submodule", "add", "-q", "-f",
        str(source), "vendor/lib", cwd=main,
    )
    assert pre_change_name(str(main / "vendor" / "lib")) is None


@pytest.mark.parametrize(
    "source, landing, gated",
    [
        ("git root", False, True),
        ("cwd", False, True),
        ("user setting", False, False),
        ("supplied", False, False),
        ("cwd", True, False),
    ],
)
def test_only_user_chosen_sources_are_ungated(source, landing, gated):
    memory = PACTMemory.__new__(PACTMemory)
    memory._project_id_source = source
    memory._project_home_landing = landing
    assert memory._folder_name_gated() is gated


def test_a_non_git_roots_own_subfolder_session_is_a_subfolder(tmp_path):
    """Census: a non-git project folder never makes its own subfolders
    "elsewhere"; a separate checkout nested inside it still is."""
    assert_outside_repository(tmp_path)
    root = tmp_path / NAME
    (root / "sub").mkdir(parents=True)
    nested = make_repo(root / "vendor" / "other")
    config = tmp_path / "home" / ".claude"
    seed_session_evidence(config, root / "sub", "sub-session")
    seed_session_evidence(config, nested, "nested-session")
    store = tmp_path / "store.db"
    _seed(store, NAME, session_id="sub-session")
    _seed(store, NAME, files=["rel.py"], session_id="nested-session")
    with closing(sqlite3.connect(str(store))) as conn, conn:
        counts = memory_api._legacy_session_census(conn, NAME, [str(root.resolve())], None)
    assert counts["subfolder"] == 1 and counts["elsewhere"] == 1, counts


def test_a_tracked_directory_named_like_the_bucket_is_not_its_own_rival(basename_env):
    """Rule (b) starts at the row's parent: a row that IS a marked directory
    named like the bucket does not make itself a rival folder."""
    repo, other, store = basename_env
    tracked = other.parent / "tracked" / NAME
    (tracked / ".claude").mkdir(parents=True)
    _seed(store, NAME, files=[tracked])
    assert _evidence(store, NAME, [repo])["foreign_rows"] == 0


# ---------------------------------------------------------------------------
# A separate-git-dir checkout's old bucket
# ---------------------------------------------------------------------------


@pytest.fixture
def separate_git_dir(tmp_path, monkeypatch, scopes_clean):
    """`git init --separate-git-dir=store/proj.git work/proj`, no
    remote. The old resolver named it `store`; the new id is `proj`, the git
    dir's own name without its `.git`."""
    import subprocess

    assert_outside_repository(tmp_path)
    (tmp_path / "store").mkdir()
    (tmp_path / "work").mkdir()
    work = tmp_path / "work" / "proj"
    subprocess.run(
        ["git", "init", "-q", "--separate-git-dir", str(tmp_path / "store" / "proj.git"), str(work)],
        check=True, env=_git_env(),
    )
    db = tmp_path / "memory.db"
    _seed(db, "store", session_id="unrecorded")
    monkeypatch.chdir(work)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    memory_api._UNPROVEN_WARNED.clear()
    return work, db


def test_a_separate_git_dir_checkout_discloses_its_old_bucket(separate_git_dir, caplog):
    work, db = separate_git_dir
    memory = PACTMemory(session_id="s", db_path=db)
    assert memory._project_id == "proj" and memory._legacy_project_basename == "store"
    with caplog.at_level(logging.WARNING):
        assert memory._read_project_scopes() == ("proj",)
    state = memory._legacy_scope_state
    assert state is not None and state["candidate"] == "store", state
    assert state["unproven"] and state["unproven_reason"] == "no_session", state
    assert state["memory_count"] == 1
    assert "--from=store" in caplog.text and "--to=proj" in caplog.text


def test_a_separate_git_dir_checkout_can_move_its_old_bucket(separate_git_dir, capfd):
    from scripts.cli import main

    work, db = separate_git_dir
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", "--from=store", "--db-path", str(db)])
    refused = json.loads(capfd.readouterr().err)
    # Its own folder-name id is a target only when named explicitly.
    assert exit_info.value.code == 1 and refused["error"] == "PROJECT_IDENTITY_UNRESOLVED", refused
    memory_api._LEGACY_SCOPE_CACHE.clear()
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", "--from=store", "--to=proj", "--apply", "--db-path", str(db)])
    captured = capfd.readouterr()
    assert exit_info.value.code == 0, captured.err
    moved = json.loads(captured.out)
    assert moved["result"]["memories"] == 1
    with closing(sqlite3.connect(str(db))) as conn, conn:
        assert conn.execute(
            "SELECT project_id FROM memories"
        ).fetchall() == [("proj",)]


def test_another_folder_name_target_is_still_refused(separate_git_dir, capfd):
    """Control: only the session's own folder-name id is a target."""
    from scripts.cli import main

    work, db = separate_git_dir
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", "--from=store", "--to=other", "--apply", "--db-path", str(db)])
    assert exit_info.value.code == 2, capfd.readouterr()


@pytest.mark.parametrize("origin", [None, "codecommit::us-east-1://myrepo", "   "])
def test_a_separate_git_dir_repository_is_one_bucket_from_every_checkout(
    tmp_path, monkeypatch, scopes_clean, origin
):
    """`git init --separate-git-dir=e2e/store work` with a linked worktree
    `wt`, no remote: git names no main checkout for the store, so the id is
    the git dir's own name, `store`, from both checkouts, and the old
    `e2e` bucket is one legacy candidate with one target. A save from one
    checkout is read from the other. RED WHEN each checkout keys its own
    folder name (`work`, `wt`), splitting the repository's memory."""
    import subprocess

    assert_outside_repository(tmp_path)
    (tmp_path / "e2e").mkdir()
    work, wt = tmp_path / "work", tmp_path / "wt"
    env = _git_env()
    git = ["git", "-c", "user.email=t@e.invalid", "-c", "user.name=t", "-c", "init.defaultBranch=main"]
    subprocess.run([*git, "init", "-q", "--separate-git-dir", str(tmp_path / "e2e" / "store"), str(work)], check=True, env=env)
    (work / "a").write_text("a\n")
    subprocess.run([*git, "-C", str(work), "add", "a"], check=True, env=env)
    subprocess.run([*git, "-C", str(work), "commit", "-qm", "a"], check=True, env=env)
    subprocess.run([*git, "-C", str(work), "worktree", "add", "-q", str(wt)], check=True, env=env)
    if origin is not None:
        # A remote-helper or whitespace-only origin is no portable origin
        # either, so it files under the same shared folder-name id.
        subprocess.run([*git, "-C", str(work), "config", "remote.origin.url", origin], check=True, env=env)
    db = tmp_path / "memory.db"
    _seed(db, "e2e", session_id="unrecorded")
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)

    seen = {}
    for checkout in (work, wt):
        monkeypatch.chdir(checkout)
        memory_api._UNPROVEN_WARNED.clear()
        memory_api._LEGACY_SCOPE_CACHE.clear()
        memory = PACTMemory(session_id="s-" + checkout.name, db_path=db)
        memory._read_project_scopes()
        seen[checkout.name] = (
            memory._project_id,
            memory._legacy_project_basename,
            (memory._legacy_scope_state or {}).get("candidate"),
        )
    assert seen == {"work": ("store", "e2e", "e2e"), "wt": ("store", "e2e", "e2e")}, seen

    monkeypatch.chdir(work)
    saved = PACTMemory(session_id="s-work", db_path=db).save({"context": "from work"})
    monkeypatch.chdir(wt)
    assert saved in [m.id for m in PACTMemory(session_id="s-wt", db_path=db).list()]


@pytest.mark.parametrize(
    "answer, expected",
    [
        ("timeout", None),
        ("exit128", None),
        ("bad-boolean", None),
        ("unset", False),
        ("false", False),
        ("true", True),
    ],
)
def test_core_bare_is_an_answer_only_when_git_gives_one(tmp_path, monkeypatch, answer, expected):
    """Exit 0 with a boolean and exit 1 (unset) are answers; a timeout, any
    other exit or a value git refuses is no answer, and the folder-name id
    declines (`origin_unreadable`, the core.bare cause) rather than fall back
    to a name. RED WHEN an unanswered core.bare reads as not bare."""
    import subprocess as sp

    from scripts import project_identity as pi

    def fake_run(argv, **kwargs):
        if answer == "timeout":
            raise sp.TimeoutExpired(argv, 5)
        code, out = {
            "exit128": (128, b""), "bad-boolean": (0, b"maybe\n"),
            "unset": (1, b""), "false": (0, b"false\n"), "true": (0, b"true\n"),
        }[answer]
        return sp.CompletedProcess(argv, code, out, b"")

    monkeypatch.setattr(pi.subprocess, "run", fake_run)
    # A dot-led git dir: a bare one is named for the folder holding it, any
    # other git dir by its own name, so the two answers differ.
    common = tmp_path / "holder" / (".store-" + answer)
    common.mkdir(parents=True)
    assert pi._git_dir_is_bare(common) is expected
    root = tmp_path / "work"
    if expected is None:
        assert pi.repository_folder_name(root, common) is None
        declined = pi._folder_name_identity(root, common, None, None)
        assert declined.project_id is None
        assert declined.decline_reason["reason"] == "origin_unreadable"
        assert declined.detail == pi.BARE_UNREAD_DETAIL
    else:
        # A bare directory is named by `database.bare_repository_name` (its
        # holding folder, for a dot-led name), another git dir by its own name.
        expected_name = "holder" if expected else common.name
        assert pi.repository_folder_name(root, common) == expected_name


@pytest.mark.parametrize("override_path", [None, "/r/.git/pact-project-id"])
def test_a_core_bare_decline_does_not_blame_the_origin(caplog, override_path):
    """The warning a core.bare decline prints opens with that cause, not with
    the origin_unreadable sentence about the origin remote, and its remedy is
    the core.bare read or the pin. RED WHEN it says the origin could not be
    read."""
    from scripts import project_identity as pi

    record = {"reason": "origin_unreadable", "source": "cwd", "override_path": override_path}
    with caplog.at_level(logging.WARNING):
        memory_api._warn_declined(record, root="/r", cause_detail=pi.BARE_UNREAD_DETAIL)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert text.startswith(pi.BARE_UNREAD_DETAIL + ", so no project id was derived."), text
    assert "origin remote" not in text, text
    assert text.split(". ")[0].count(" so ") == 1, text  # one "so" clause in the cause sentence
    assert "`git config --local --get core.bare`" in text, text
    assert "remote.origin.url" not in text, text
    if override_path is not None:
        assert override_path in text, text
    instance = PACTMemory.__new__(PACTMemory)
    instance._decline_reason = record
    instance._override_ignored = None
    instance._decline_detail = pi.BARE_UNREAD_DETAIL
    refusal = instance._unresolved_identity_message("save refused")
    assert pi.BARE_UNREAD_DETAIL in refusal and "origin remote" not in refusal, refusal


@pytest.mark.parametrize("checkout", ["work", "wt"])
def test_a_core_bare_decline_names_the_core_bare_read_from_every_checkout(
    tmp_path, monkeypatch, scopes_clean, caplog, checkout
):
    """From the main checkout and from a linked worktree of a separate-git-dir
    repository, a core.bare decline's remedy names `git config --local --get
    core.bare` first; a pin, where one is named, follows as the alternative.
    RED WHEN a named override path replaces the core.bare remedy."""
    import subprocess

    from scripts import project_identity as pi

    assert_outside_repository(tmp_path)
    (tmp_path / "e2e").mkdir()
    work, wt = tmp_path / "work", tmp_path / "wt"
    env = _git_env()
    git = ["git", "-c", "user.email=t@e.invalid", "-c", "user.name=t", "-c", "init.defaultBranch=main"]
    subprocess.run([*git, "init", "-q", "--separate-git-dir", str(tmp_path / "e2e" / "store"), str(work)], check=True, env=env)
    subprocess.run([*git, "-C", str(work), "commit", "-q", "--allow-empty", "-m", "a"], check=True, env=env)
    subprocess.run([*git, "-C", str(work), "worktree", "add", "-q", str(wt)], check=True, env=env)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.setattr(pi, "_git_dir_is_bare", lambda common_dir: None)
    monkeypatch.chdir(tmp_path / checkout)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=tmp_path / "m.db")
    assert memory.project_id is None
    assert memory._decline_detail == pi.BARE_UNREAD_DETAIL, memory._decline_detail
    text = " ".join(r.getMessage() for r in caplog.records if pi.BARE_UNREAD_DETAIL in r.getMessage())
    assert "`git config --local --get core.bare`" in text, text
    pin = (memory._decline_reason or {}).get("override_path")
    # The main checkout's decline names no pin; the linked worktree's names
    # one, after the core.bare read.
    assert (pin is not None) is (checkout == "wt"), pin
    if pin is not None:
        assert text.index("core.bare` run here") < text.index(str(pin)), text


@pytest.mark.parametrize("bare", [True, False])
def test_core_bare_from_the_config_file_matches_git(tmp_path, bare):
    """`database.core_bare_answer` reads the config file to the answer git
    gives, on a real repository of each kind."""
    import subprocess

    from scripts.database import core_bare_answer

    repo = tmp_path / "r"
    subprocess.run(["git", "init", "-q", *(["--bare"] if bare else []), str(repo)], check=True, env=_git_env())
    common = repo if bare else repo / ".git"
    assert core_bare_answer(str(common)) is bare
    (common / "config").write_text("[core]\n\tbare = maybe\n")
    assert core_bare_answer(str(common)) is None


# The git whose answers the rows of the config-reader test hold: the only
# git they were read on.
_ROWS_READ_BY_GIT = "2.56.1"


def _git_version_of(shown: str) -> str:
    """The version in what `git --version` prints: its third word, since a
    vendor build adds words after it (`git version 2.39.5 (Apple
    Git-154)`)."""
    return shown.split()[2]


@pytest.mark.parametrize(("shown", "version"), [
    ("git version 2.56.1\n", "2.56.1"),
    ("git version 2.39.5 (Apple Git-154)\n", "2.39.5"),
    ("git version 2.47.1.windows.2\n", "2.47.1.windows.2"),
])
def test_the_git_version_is_the_third_word(shown, version):
    """RED WHEN a vendor's trailing words are taken for the version."""
    assert _git_version_of(shown) == version


def _installed_git_version() -> str:
    import subprocess

    return _git_version_of(subprocess.run(
        ["git", "--version"], capture_output=True, text=True, check=True, env=_git_env()
    ).stdout)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[core]\n\tbare = true\n", True),
        ("[Core]\n\tbare = true\n", True),
        ("[CORE]\n\tBARE = yes\n", True),
        ("[Core]\n\tBARE = no ; c\n", False),
        ("[core]\n\tbare\n", True),
        ("[core]\n\tbare =\n", False),
        ("[ core ]\n\tbare = true\n", None),
        ('[core]\n\tbare = "true "\n', None),
        ("[core]\n=true\n", None),
        ("\ufeff[core]\n\tbare = true\n", True),
        ("[core]\n\tbare = tr\\\nue\n", True),
        ("[core]\n\tbare = true\x00\n", True),
        ('[core "x"]\n\tbare = true\n', False),
        ('[core  "x"]\n\tbare = true\n[core]\n\tbare = false\n', False),
        ('[core\t"x"]\n\tbare = true\n', False),
        ('[core\v"x"]\n\tbare = true\n', None),
        ('[core\f"x"]\n\tbare = true\n', None),
        ('[core\r"x"]\n\tbare = true\n[core]\n\tbare = false\n', False),
        ('[core "a]b"]\n\tbare = true\n', False),
        ('[core "a]b"]\n\tbare = true\n[core]\n\tbare = yes\n', True),
        ("[core]\n\tbare = maybe\n", None),
        ("[core]\n\trepositoryformatversion = 0\n", False),
    ],
    ids=["true", "Core", "CORE", "no-comment", "valueless", "empty", "spaced-header",
         "quoted-space", "empty-key", "bom", "continued", "nul", "subsection",
         "subsection-two-spaces", "subsection-tab", "subsection-vt", "subsection-ff",
         "subsection-cr", "subsection-bracket",
         "subsection-bracket-then-core", "bad-boolean", "unset"],
)
def test_the_config_file_reader_agrees_with_the_identity(tmp_path, text, expected):
    """For each config, the file reader gives the answer the identity takes
    from `git config --bool`: a valueless key is true, an empty one false, a
    continued line is joined, a BOM is skipped, a section name matches in any
    case, and a file or value git refuses is None in both. Every row states
    the answer, so two readers wrong the same way fail; the expected answers
    pin git's own reading too. They were taken from git version
    `_ROWS_READ_BY_GIT`, the only git they were read on. A row with another
    answer fails on any git, and the failure names both versions: on another
    git that is a difference to rule on, not one to skip. RED WHEN a reader
    gives another answer."""
    from scripts import project_identity as pi
    from scripts.database import core_bare_answer

    common = tmp_path / "store"
    for sub in ("objects", "refs"):
        (common / sub).mkdir(parents=True)
    (common / "HEAD").write_text("ref: refs/heads/main\n")
    (common / "config").write_bytes(text.encode("utf-8"))
    answer = pi._git_dir_is_bare(common)
    assert core_bare_answer(str(common)) is answer
    assert answer is expected, (
        f"git {_installed_git_version()} reads {text!r} as {answer}; the row holds "
        f"git {_ROWS_READ_BY_GIT}'s answer, {expected}"
    )


def test_a_bare_repositorys_worktree_is_a_rival_under_each_name_it_has_filed_under(
    tmp_path, monkeypatch, scopes_clean
):
    """A bare repository's linked worktree is a rival under the bare
    directory's name with its `.git` removed (the name it files under now),
    under the name of the folder holding the bare directory (the name before
    this change) and under its own folder's name; never under the bare
    directory's name as spelled, `.git` included. RED WHEN the rival check
    drops any of the three, or credits the worktree with the unstripped
    name."""
    import subprocess

    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    env = _git_env()
    git = ["git", "-c", "user.email=t@e.invalid", "-c", "user.name=t", "-c", "init.defaultBranch=main"]
    seed = tmp_path / "seed"
    subprocess.run([*git, "init", "-q", str(seed)], check=True, env=env)
    (seed / "a").write_text("a\n")
    subprocess.run([*git, "-C", str(seed), "add", "a"], check=True, env=env)
    subprocess.run([*git, "-C", str(seed), "commit", "-qm", "a"], check=True, env=env)
    (tmp_path / "hubs").mkdir()
    hub = tmp_path / "hubs" / "hub.git"
    subprocess.run([*git, "clone", "-q", "--bare", str(seed), str(hub)], check=True, env=env)
    wt = tmp_path / "trees" / "lane"
    subprocess.run([*git, "--git-dir", str(hub), "worktree", "add", "-q", str(wt)], check=True, env=env)
    (wt / "f.py").write_text("x\n")
    mine = make_repo(tmp_path / "mine", remote=ORIGIN)
    foreign = {}
    for name in ("hub", "hubs", "lane", "hub.git"):
        store = tmp_path / f"store-{name}.db"
        _seed(store, name, files=[wt / "f.py"])
        foreign[name] = _evidence(store, name, [mine])["foreign_checkout_rows"]
    assert foreign == {"hub": 1, "hubs": 1, "lane": 1, "hub.git": 0}


def test_a_linked_worktree_is_a_rival_under_its_own_folder_name(
    tmp_path, monkeypatch, scopes_clean
):
    """A linked worktree's folder name is a bucket the pre-change resolver
    gave it whenever git did not answer (the declared project dir's name, or
    the cwd walk's nearest marker), so a row in it is evidence against that
    bucket as well as against its main checkout's name. RED WHEN the rival
    check keeps only the names git would give it."""
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    other = make_repo(tmp_path / "other")
    wt = make_worktree(other, tmp_path / "trees" / "lane")
    (wt / "f.py").write_text("x\n")
    mine = make_repo(tmp_path / "mine", remote=ORIGIN)
    for bucket in ("lane", "other"):
        store = tmp_path / f"{bucket}.db"
        _seed(store, bucket, files=[wt / "f.py"])
        assert _evidence(store, bucket, [mine])["foreign_checkout_rows"] == 1, bucket


def test_only_the_old_bucket_moves_into_the_own_folder_name_id(separate_git_dir, capfd):
    """Control: a bucket that is not this session's legacy candidate cannot
    be moved into its folder-name id."""
    from scripts.cli import main

    work, db = separate_git_dir
    _seed(db, "unrelated", session_id="u2")
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", "--from=unrelated", "--to=proj", "--apply", "--db-path", str(db)])
    assert exit_info.value.code == 2, capfd.readouterr()


# ---------------------------------------------------------------------------
# The scope docstring and the legacy-write refusal envelope
# ---------------------------------------------------------------------------


def test_the_scope_docstring_claims_no_wal_creation(canonical_session):
    """The scope read's docstring says a read-only open is immutable and no
    longer that it creates a -wal; the read itself leaves none beside a
    settled store, so the wording and the behaviour are checked together."""
    doc = PACTMemory._read_project_scopes.__doc__
    assert "create it before stamping" not in doc
    assert "a read-only open is immutable" in doc
    _repo, store = canonical_session
    _seed(store, CANONICAL)
    assert not (store.parent / (store.name + "-wal")).exists()  # control: a settled store
    PACTMemory(session_id="s", db_path=store)._read_project_scopes()
    assert sorted(path.name for path in store.parent.glob(store.name + "*")) == [store.name]


@pytest.fixture
def canonical_session(tmp_path, monkeypatch, scopes_clean):
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / NAME, remote=ORIGIN)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    return repo, tmp_path / "store.db"


def _cli_exit(argv, capfd):
    """Run the CLI in-process to its exit: (exit code, captured streams)."""
    from scripts.cli import main

    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    return exit_info.value.code, capfd.readouterr()


def _cli_err(argv, capfd):
    """(exit code, the envelope on stderr)."""
    code, streams = _cli_exit(argv, capfd)
    return code, json.loads(streams.err)


def _rekey_cli(argv, capfd):
    """(exit code, the envelope on stdout, or the one on stderr when stdout
    is empty)."""
    code, streams = _cli_exit(argv, capfd)
    return code, json.loads(streams.out or streams.err)


def test_a_legacy_bucket_save_is_refused_with_its_own_envelope(canonical_session, capfd):
    repo, store = canonical_session
    _seed(store, CANONICAL)
    code, envelope = _cli_err(
        ["save", json.dumps({"context": "c", "project_id": "folder"}), "--db-path", str(store)],
        capfd,
    )
    assert code == 1, envelope
    assert envelope["error"] == "LEGACY_BUCKET_WRITE_REFUSED", envelope
    assert "allowed_fields" not in envelope and "Note:" not in envelope["message"]
    assert "does not write into a folder-name bucket" in envelope["message"]


def test_a_legacy_bucket_update_is_refused_with_its_own_envelope(canonical_session, capfd):
    repo, store = canonical_session
    _seed(store, CANONICAL)
    row_id = "a" * 32
    with closing(sqlite3.connect(str(store))) as conn, conn:
        conn.execute("UPDATE memories SET id = ?", (row_id,))
    code, envelope = _cli_err(
        ["update", row_id, json.dumps({"project_id": "folder"}), "--db-path", str(store)],
        capfd,
    )
    assert code == 1, envelope
    assert envelope["error"] == "LEGACY_BUCKET_WRITE_REFUSED", envelope
    assert "allowed_fields" not in envelope and "Note:" not in envelope["message"]


@pytest.fixture
def declined_session(tmp_path, monkeypatch, scopes_clean):
    """A checkout whose origin no id can represent: detection declines."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / NAME, remote="https://-bad.example/acme/x.git")
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    return repo, tmp_path / "store.db"


def test_a_declined_session_save_into_a_folder_name_bucket_is_refused(declined_session, capfd):
    """RED WHEN only a canonical detection guards folder-name buckets: a
    declined checkout becomes a repository session once its origin is fixed,
    and its rows here would be that session's evidence."""
    _repo, store = declined_session
    _seed(store, CANONICAL)
    code, envelope = _cli_err(
        ["save", json.dumps({"context": "c", "project_id": "folder"}), "--db-path", str(store)],
        capfd,
    )
    assert code == 1, envelope
    assert envelope["error"] == "LEGACY_BUCKET_WRITE_REFUSED", envelope
    assert "does not write into a folder-name bucket" in envelope["message"]
    assert "identity declined (origin_unrepresentable)" in envelope["message"]
    assert "None" not in envelope["message"]


@pytest.mark.parametrize("change", [{"project_id": "elsewhere"}, {"session_id": "other"}])
def test_a_declined_session_update_into_a_folder_name_bucket_is_refused(
    declined_session, capfd, change
):
    """The row sits in the folder-name bucket `folder`. A move to another
    folder name, and a new session id, are refused; the row's own values
    handed back change nothing and are not (pinned in
    tests/test_identity_cli_contracts.py)."""
    _repo, store = declined_session
    _seed(store, "folder")
    row_id = "a" * 32
    with closing(sqlite3.connect(str(store))) as conn, conn:
        conn.execute("UPDATE memories SET id = ?", (row_id,))
    code, envelope = _cli_err(
        ["update", row_id, json.dumps(change), "--db-path", str(store)], capfd
    )
    assert code == 1, envelope
    assert envelope["error"] == "LEGACY_BUCKET_WRITE_REFUSED", envelope


def test_a_stale_declaration_in_a_plain_folder_may_save_its_folder_name(
    tmp_path, monkeypatch, scopes_clean, capfd
):
    """CLAUDE_PROJECT_DIR names a deleted directory and the session sits in a
    plain (non-git) folder: no repository declined, so a save into that
    folder's own name is not refused. RED WHEN every named decline, a gone
    declaration included, guards folder-name buckets."""
    from scripts.cli import main

    assert_outside_repository(tmp_path)
    plain = tmp_path / "plainfolder"
    plain.mkdir()
    monkeypatch.chdir(plain)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "gone"))
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
    with pytest.raises(SystemExit) as exit_info:
        main(["save", "--no-sync", json.dumps({"context": "c", "project_id": "plainfolder"}),
              "--db-path", str(store)])
    assert exit_info.value.code in (0, None), capfd.readouterr()
    with closing(sqlite3.connect(str(store))) as conn, conn:
        assert conn.execute("SELECT project_id FROM memories").fetchall() == [("plainfolder",)]


@pytest.mark.parametrize("reason, guarded", [
    (None, False),  # the final unnamed decline: a deleted or nameless cwd
    ("declaration_unresolved", False),  # a declared directory that is gone
    ("origin_unrepresentable", True),  # a live repository that declined
])
def test_only_a_live_repository_decline_guards_folder_name_buckets(tmp_path, reason, guarded):
    memory = PACTMemory(project_id="x", session_id="s", db_path=tmp_path / "s.db")
    memory._project_id, memory._project_id_source = None, "unresolved"
    memory._decline_reason = None if reason is None else {"source": "cwd", "reason": reason}
    assert memory._guards_folder_name_buckets() is guarded


def test_a_declined_session_may_save_under_a_supplied_canonical_id(declined_session, capfd):
    from scripts.cli import main

    _repo, store = declined_session
    with db_connection(store) as conn:
        ensure_initialized(conn)
    with pytest.raises(SystemExit) as exit_info:
        main(["save", "--no-sync", json.dumps({"context": "c", "project_id": CANONICAL}),
              "--db-path", str(store)])
    assert exit_info.value.code in (0, None), capfd.readouterr()
    with closing(sqlite3.connect(str(store))) as conn, conn:
        assert conn.execute("SELECT project_id FROM memories").fetchall() == [(CANONICAL,)]


# ---------------------------------------------------------------------------
# A bucket read on session evidence alone needs an explicit --to
# ---------------------------------------------------------------------------


def test_a_session_admitted_bucket_needs_an_explicit_target(canonical_session, tmp_path, capfd):
    """One session recorded here plus many rows no session places: the bucket
    is read (`included_unverified`), but a defaulted rekey would move every
    row on that one session's word, so it is refused; an explicit --to moves."""
    from scripts.cli import main

    repo, store = canonical_session
    seed_session_evidence(tmp_path / "home" / ".claude", repo, "here-session")
    _seed(store, NAME, session_id="here-session")
    for index in range(5):
        _seed(store, NAME, session_id=f"unrecorded-{index}")
    memory = PACTMemory(session_id="s", db_path=store)
    assert NAME in memory._read_project_scopes(), memory._legacy_scope_state
    assert memory._legacy_scope_state["included"] and not memory._legacy_scope_state["verified"], (
        memory._legacy_scope_state
    )
    memory_api._LEGACY_SCOPE_CACHE.clear()
    code, envelope = _cli_err(["project-id", "rekey", f"--from={NAME}", "--apply", "--db-path", str(store)], capfd)
    assert code == 1 and envelope["error"] == "REKEY_REFUSED", envelope
    assert "session evidence alone" in envelope["message"]
    memory_api._LEGACY_SCOPE_CACHE.clear()
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", f"--from={NAME}", f"--to={CANONICAL}", "--apply", "--db-path", str(store)])
    assert exit_info.value.code == 0, capfd.readouterr().err
    assert json.loads(capfd.readouterr().out)["result"]["memories"] == 6
    with db_connection(store) as conn:
        buckets = {row[0] for row in conn.execute("SELECT project_id FROM memories")}
    assert buckets == {CANONICAL}, buckets


def test_a_verified_bucket_still_takes_a_defaulted_target(canonical_session, capfd):
    """Control: file rows that place the bucket here keep the default."""
    from scripts.cli import main

    repo, store = canonical_session
    (repo / "a.py").write_text("x\n")
    _seed(store, NAME, files=[repo / "a.py"])
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", f"--from={NAME}", "--db-path", str(store)])
    out = capfd.readouterr().out
    assert exit_info.value.code == 0, out
    result = json.loads(out)["result"]
    # The dry run defaulted the target to this checkout's id and would move the row.
    assert (result["to"], result["target_defaulted"], result["memories"]) == (CANONICAL, True, 1), result


def test_a_defaulted_rekey_of_a_files_only_own_bucket_is_refused(canonical_session, capfd):
    """This checkout's own pre-upgrade bucket holding file rows but no
    memories has no legacy candidate (candidates are counted from memories),
    so nothing verified it. A defaulted --to must refuse rather than move
    those rows; with nothing at all left under it the re-run stays a no-op.
    RED WHEN the own-name branch moves unjudged file rows."""
    from scripts.cli import main

    repo, store = canonical_session
    _seed(store, CANONICAL)
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", f"--from={NAME}", "--apply", "--db-path", str(store)])
    captured = capfd.readouterr()
    assert exit_info.value.code == 0, captured.err
    # The no-op: nothing under the bucket, so nothing moved and the store's
    # one row stays where it was.
    result = json.loads(captured.out)["result"]
    assert result["memories"] == 0, result
    with closing(sqlite3.connect(str(store))) as conn, conn:
        assert conn.execute("SELECT project_id FROM memories").fetchall() == [(CANONICAL,)]
    with db_connection(store) as conn:
        conn.execute("INSERT INTO files (id, path, project_id) VALUES ('fx', '/elsewhere/a.py', ?)", (NAME,))
        conn.commit()
    memory_api._LEGACY_SCOPE_CACHE.clear()
    code, envelope = _cli_err(
        ["project-id", "rekey", f"--from={NAME}", "--apply", "--db-path", str(store)], capfd
    )
    assert code == 1 and envelope["error"] == "REKEY_REFUSED", envelope
    assert "holds file rows but no memories" in envelope["message"], envelope
    with closing(sqlite3.connect(str(store))) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM files WHERE project_id = ?", (NAME,)).fetchone()[0] == 1


def test_an_applied_rekey_prints_no_advice_to_make_the_move_it_makes(canonical_session, capfd, caplog):
    """An unproven bucket's read notice says "NOT in this read scope ...
    preview the move with". A dry run keeps it; an applied move reads the
    scope quietly, so the advice never prints beside the move's own result.
    RED WHEN --apply reads the scope with its notices on."""
    from scripts.cli import main

    repo, store = canonical_session
    _seed(store, NAME)
    argv = ["project-id", "rekey", f"--from={NAME}", f"--to={CANONICAL}", "--db-path", str(store)]
    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 0, capfd.readouterr().err
    assert any("NOT in this read scope" in r.getMessage() for r in caplog.records), (
        "control: a dry run discloses the unproven bucket"
    )
    memory_api._UNPROVEN_WARNED.clear()
    memory_api._LEGACY_SCOPE_CACHE.clear()
    caplog.clear()
    capfd.readouterr()
    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as exit_info:
        main([*argv, "--apply"])
    assert exit_info.value.code == 0, capfd.readouterr().err
    assert json.loads(capfd.readouterr().out)["result"]["memories"] == 1
    assert not any("legacy project bucket" in r.getMessage() for r in caplog.records), [
        r.getMessage() for r in caplog.records
    ]


# ---------------------------------------------------------------------------
# A row in a checkout with another name is a cross-reference
# ---------------------------------------------------------------------------


def test_a_folder_name_project_may_link_a_file_in_another_named_checkout(
    tmp_path, monkeypatch, scopes_clean
):
    """A folder that is no repository: non-git `work/notes` saves memories linking its own file
    and `work/other/f.py`, `other` being a separate git repository. A
    checkout named `other` could only have written bucket `other`, so the
    row is a cross-reference: the bucket is read and saves still land."""
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    notes = tmp_path / "work" / "notes"
    (notes / ".claude").mkdir(parents=True)
    (notes / "a.md").write_text("x\n")
    other = make_repo(tmp_path / "work" / "other")
    (other / "f.py").write_text("x\n")
    store = tmp_path / "store.db"
    _seed(store, "notes", files=[notes / "a.md", other / "f.py"])
    monkeypatch.chdir(notes)
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._project_id == "notes"
    assert memory._read_project_scopes() == ("notes",)
    assert len(memory.list(limit=5)) == 1
    assert memory._project_id_for_write() == "notes"


def test_an_upgraded_project_keeps_a_bucket_that_links_another_named_checkout(
    tmp_path, monkeypatch, scopes_clean
):
    """A checkout that gains an origin: no-origin `proj` saved a memory linking `proj/a.md` and
    `other/f.py`; after it gains an origin, its old bucket is verified and
    read, not hidden as foreign."""
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    proj = make_repo(tmp_path / "proj")
    (proj / "a.md").write_text("x\n")
    other = make_repo(tmp_path / "other")
    (other / "f.py").write_text("x\n")
    store = tmp_path / "store.db"
    _seed(store, "proj", files=[proj / "a.md", other / "f.py"])
    run_git("remote", "add", "origin", "https://github.com/me/proj.git", cwd=proj)
    monkeypatch.chdir(proj)
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._project_id == "github.com/me/proj"
    assert memory._read_project_scopes() == ("github.com/me/proj", "proj")
    state = memory._legacy_scope_state
    assert state["verified"] is True, state
    assert state["detail"]["foreign_rows"] == 0 and state["detail"]["neutral_outside"] == 1


# ---------------------------------------------------------------------------
# A folder-name id's own bucket is not judged; the legacy rule stays
# for canonical sessions
# ---------------------------------------------------------------------------


def test_a_folder_name_id_shares_its_bucket_with_a_same_name_folder(basename_env):
    """No portable origin: the session's own folder-name bucket is read and
    saved into as before this change, even when a same-name project folder
    elsewhere wrote rows there (the documented shared-bucket residual)."""
    repo, other, store = basename_env
    _seed(store, NAME, files=[other / "src.py"])
    memory = _basename_memory(store)
    assert memory._read_project_scopes() == (NAME,)
    assert len(memory.list(limit=5)) == 1
    assert memory._legacy_scope_state is None
    assert memory._project_id_for_write() == NAME


def test_both_same_name_checkouts_read_the_shared_bucket(shared_bucket, monkeypatch):
    """The no-origin `other/widget` reads the bucket it shares with the
    origin repository `widget`, both rows, as before this change."""
    mine, theirs, store = shared_bucket
    monkeypatch.chdir(theirs)
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._project_id == NAME
    assert memory._read_project_scopes() == (NAME,)
    assert len(memory.list(limit=5)) == 1
    assert memory._project_id_for_write() == NAME


def test_rule_b_marks_a_project_folder_named_like_the_bucket(basename_env, tmp_path):
    """Rule (b) for a canonical scope's legacy candidate: a non-git folder
    named like the bucket is a rival when `.claude` or a session record
    marks it."""
    repo, other, store = basename_env
    _seed(store, NAME, files=[other / "src.py"])
    marked = _evidence(store, NAME, [repo])
    assert marked["foreign_folder_rows"] == 1 and marked["foreign_checkout_rows"] == 0
    (other / ".claude").rmdir()
    assert _evidence(store, NAME, [repo])["foreign_rows"] == 0
    seed_session_evidence(tmp_path / "home" / ".claude", other, "theirs-session")
    assert _evidence(store, NAME, [repo])["foreign_folder_rows"] == 1


def test_rule_b_sees_a_victim_around_a_nested_hostile_root(tmp_path):
    """A root planted inside the victim's checkout (`victim/vendor/victim`)
    sees the victim's rows as foreign."""
    assert_outside_repository(tmp_path)
    victim = make_repo(tmp_path / NAME)
    (victim / "secret.py").write_text("x\n")
    hostile = make_repo(victim / "vendor" / NAME)
    store = tmp_path / "store.db"
    _seed(store, NAME, files=[victim / "secret.py"])
    assert _evidence(store, NAME, [hostile])["foreign_checkout_rows"] == 1


def test_a_separate_git_dir_checkout_named_like_the_bucket_is_a_rival(
    tmp_path, monkeypatch, scopes_clean
):
    """A rival `--separate-git-dir` checkout `rival/widget` (git dir
    `store/x.git`, so its pre-change name is `store` and its folder-name id
    `x`) is named like the bucket, so its rows are foreign to the canonical
    `widget`'s legacy candidate."""
    import subprocess

    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    mine = make_repo(tmp_path / NAME, remote=ORIGIN)
    (tmp_path / "rival").mkdir()
    (tmp_path / "store").mkdir()
    rival = tmp_path / "rival" / NAME
    subprocess.run(
        ["git", "init", "-q", "--separate-git-dir", str(tmp_path / "store" / "x.git"), str(rival)],
        check=True, env=_git_env(),
    )
    (rival / "f.py").write_text("x\n")
    store = tmp_path / "store.db"
    _seed(store, NAME, files=[rival / "f.py"])
    assert _evidence(store, NAME, [mine])["foreign_checkout_rows"] == 1
    monkeypatch.chdir(mine)
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._read_project_scopes() == (CANONICAL,)
    assert memory._legacy_scope_state["excluded"] is True


def test_a_separate_git_dir_checkout_whose_git_dir_is_named_like_the_bucket_is_a_rival(
    tmp_path, monkeypatch, scopes_clean
):
    """A rival `--separate-git-dir` checkout `rival/other` whose git dir is
    `store/widget.git` files under the folder-name id `widget`, so its rows
    are foreign to the canonical `widget`'s legacy candidate. RED WHEN the
    rival check knows only the checkout's folder name and pre-change name."""
    import subprocess

    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    mine = make_repo(tmp_path / NAME, remote=ORIGIN)
    (tmp_path / "rival").mkdir()
    (tmp_path / "store").mkdir()
    rival = tmp_path / "rival" / "other"
    subprocess.run(
        ["git", "init", "-q", "--separate-git-dir", str(tmp_path / "store" / f"{NAME}.git"), str(rival)],
        check=True, env=_git_env(),
    )
    (rival / "f.py").write_text("x\n")
    store = tmp_path / "store.db"
    _seed(store, NAME, files=[rival / "f.py"])
    assert _evidence(store, NAME, [mine])["foreign_checkout_rows"] == 1


@pytest.mark.parametrize(
    "payload",
    [
        "github.com/Acme/Widget",
        "www.github.com/ACME/widget",
        "GitHub.com/ACME/Widget",
        "WWW.GitHub.com/Acme/Widget",
    ],
)
def test_a_github_payload_id_is_folded_into_the_detected_bucket(canonical_session, payload):
    """A save or update whose project_id spells this repository's github.com
    id in another case, host included, or with a www host, files under the id its sessions
    read, so list shows it. RED WHEN the payload id is filed as given, in a
    bucket nothing reads."""
    repo, store = canonical_session
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory.project_id == CANONICAL
    saved = memory.save({"context": "spelled another way", "project_id": payload})
    other = memory.save({"context": "moved by update"})
    memory.update(other, {"project_id": payload})
    listed = {m.id: m.project_id for m in PACTMemory(session_id="s", db_path=store).list()}
    assert listed.get(saved) == CANONICAL and listed.get(other) == CANONICAL, listed
    with closing(sqlite3.connect(str(store))) as conn, conn:
        assert {row[0] for row in conn.execute("SELECT project_id FROM memories")} == {CANONICAL}


@pytest.mark.parametrize(
    ("payload", "filed"),
    [
        (" github.com/Acme/Widget", CANONICAL),
        ("  github.com/Acme/Widget ", CANONICAL),
        (" gitlab.example/o/r ", "gitlab.example/o/r"),
    ],
)
def test_a_payload_id_loses_surrounding_blanks(canonical_session, capfd, payload, filed):
    """Leading and trailing spaces are stripped from a payload id and a
    rekey --to, as from a pin, so a pasted id files where a read looks.
    RED WHEN a leading blank keeps the id as typed, in a bucket nothing
    reads."""
    repo, store = canonical_session
    memory = PACTMemory(session_id="s", db_path=store)
    saved = memory.save({"context": "pasted with a blank", "project_id": payload})
    other = memory.save({"context": "moved by update"})
    memory.update(other, {"project_id": payload})
    with closing(sqlite3.connect(str(store))) as conn, conn:
        rows = dict(conn.execute("SELECT id, project_id FROM memories"))
    assert (rows[saved], rows[other]) == (filed, filed), rows
    _seed(store, "oldbucket")
    code, envelope = _rekey_cli(
        ["project-id", "rekey", "--from=oldbucket", f"--to={payload}", "--from-another-repository", "--db-path", str(store)],
        capfd,
    )
    assert (code, envelope.get("result", {}).get("to")) == (0, filed), envelope


@pytest.mark.parametrize("port", ["8443", "2222"])
def test_a_github_payload_id_keeps_its_port(canonical_session, port):
    """A port no scheme takes as its default is kept, as a pin keeps it. RED
    WHEN the port is dropped or the host keeps its case."""
    repo, store = canonical_session
    memory = PACTMemory(session_id="s", db_path=store)
    memory.save({"context": "a ported id", "project_id": f"GitHub.com:{port}/Acme/Widget"})
    with closing(sqlite3.connect(str(store))) as conn, conn:
        filed = {row[0] for row in conn.execute("SELECT project_id FROM memories")}
    assert filed == {f"github.com:{port}/acme/widget"}, filed


@pytest.mark.parametrize(
    "payload",
    [
        "github.com:443/Acme/Widget",
        "GitHub.com:22/Acme/Widget",
        "github.com:80/Acme/Widget",
        "github.com:9418/Acme/Widget",
        "github.com:/Acme/Widget",
        "www.github.com:443/Acme/Widget",
    ],
)
def test_a_github_payload_id_drops_a_default_port(canonical_session, capfd, payload):
    """A remote drops its scheme's default port (`https://github.com:443/O/R`
    and `ssh://git@github.com:22/O/R` give `github.com/o/r`), so a payload id
    or rekey --to spelled with one files where those remotes' sessions read.
    RED WHEN the port is kept, filing the row in a bucket no remote reads."""
    repo, store = canonical_session
    memory = PACTMemory(session_id="s", db_path=store)
    memory.save({"context": "a default port", "project_id": payload})
    with closing(sqlite3.connect(str(store))) as conn, conn:
        filed = {row[0] for row in conn.execute("SELECT project_id FROM memories")}
    assert filed == {CANONICAL}, filed
    _seed(store, "oldbucket")
    code, envelope = _rekey_cli(
        ["project-id", "rekey", "--from=oldbucket", f"--to={payload}", "--from-another-repository", "--db-path", str(store)],
        capfd,
    )
    assert (code, envelope.get("result", {}).get("to")) == (0, CANONICAL), envelope


@pytest.mark.parametrize(
    "spelling",
    [
        "ssh.github.com/Acme/Widget",
        "SSH.GitHub.com:443/Acme/Widget",
        "ssh.github.com:22/Acme/Widget",
        "ssh.github.com/Acme/Widget.git",
        "ssh.github.com:9418/Acme/Widget",
    ],
)
def test_ssh_github_com_folds_to_github_com_in_a_pin_a_payload_and_a_target(
    canonical_session, capfd, spelling
):
    """An ssh or scp remote on ssh.github.com, on its own port or 443, takes
    github.com's id, so a pin, a payload project_id and a rekey --to naming it
    fold the same way. RED WHEN any of the three keeps ssh.github.com."""
    from scripts.database import pin_file_value

    assert pin_file_value(spelling.encode("utf-8")) == (CANONICAL, None)
    repo, store = canonical_session
    memory = PACTMemory(session_id="s", db_path=store)
    memory.save({"context": "through the 443 host", "project_id": spelling})
    with closing(sqlite3.connect(str(store))) as conn, conn:
        filed = {row[0] for row in conn.execute("SELECT project_id FROM memories")}
    assert filed == {CANONICAL}, filed
    _seed(store, "oldbucket")
    code, envelope = _rekey_cli(
        ["project-id", "rekey", "--from=oldbucket", f"--to={spelling}", "--from-another-repository", "--db-path", str(store)],
        capfd,
    )
    assert (code, envelope.get("result", {}).get("to")) == (0, CANONICAL), envelope


@pytest.mark.parametrize("spelling", ["ssh.github.com:8443/acme/widget", "ssh.github.com:2222/acme/widget"])
def test_ssh_github_com_on_another_port_keeps_its_spelling(spelling):
    """Only a port some scheme takes as its default (or none) makes
    ssh.github.com github.com. RED WHEN another port folds."""
    from scripts.database import folded_github_id, pin_file_value

    assert pin_file_value(spelling.encode("utf-8")) == (spelling, None)
    assert folded_github_id(spelling, "project_id") == spelling


@pytest.mark.parametrize("payload", ["github.com/Acme/Widget.git", "github.com/acme/widget.GIT"])
def test_a_github_payload_id_drops_its_git_suffix(canonical_session, payload):
    """A payload pasted from a remote url (`github.com/Acme/Widget.git`) files
    under the repository's id: GitHub removes a trailing `.git` from a
    repository's name, so no repository there is named `widget.git`. RED
    WHEN the suffix is kept, filing the row in a bucket no session reads."""
    repo, store = canonical_session
    memory = PACTMemory(session_id="s", db_path=store)
    memory.save({"context": "pasted from the url", "project_id": payload})
    with closing(sqlite3.connect(str(store))) as conn, conn:
        filed = {row[0] for row in conn.execute("SELECT project_id FROM memories")}
    assert filed == {CANONICAL}, filed


@pytest.mark.parametrize("payload", [" ", "   "])
def test_a_spaces_only_payload_id_is_refused_as_project_id(canonical_session, capfd, payload):
    """A spaces-only id strips to nothing; its refusal names `project_id`,
    not a generic identifier. RED WHEN the fold lets it through to the
    store's identifier check."""
    repo, store = canonical_session
    memory = PACTMemory(session_id="s", db_path=store)
    with pytest.raises(ValueError, match="project_id is only spaces"):
        memory.save({"context": "c", "project_id": payload})
    row = memory.save({"context": "mine"})
    with pytest.raises(ValueError, match="project_id is only spaces"):
        memory.update(row, {"project_id": payload})
    code, envelope = _cli_err(
        ["save", json.dumps({"context": "c", "project_id": payload}), "--db-path", str(store)],
        capfd,
    )
    assert code == 2 and envelope["error"] == "INVALID_INPUT", envelope
    assert "project_id is only spaces" in envelope["message"], envelope


@pytest.mark.parametrize("payload", ["github.com/Acme", "www.github.com/Acme", "github.com/a/b/c"])
def test_a_github_payload_id_that_is_not_owner_repo_is_refused(canonical_session, capfd, payload):
    """No GitHub remote gives a one-segment or deeper github.com id, so a
    save or update naming one is refused as invalid input, as a pin holding
    it is. RED WHEN it is stored, in a bucket no session reads."""
    from scripts.database import pin_file_value

    repo, store = canonical_session
    memory = PACTMemory(session_id="s", db_path=store)
    with pytest.raises(ValueError, match="names no GitHub repository"):
        memory.save({"context": "c", "project_id": payload})
    row = memory.save({"context": "mine"})
    with pytest.raises(ValueError, match="names no GitHub repository"):
        memory.update(row, {"project_id": payload})
    with closing(sqlite3.connect(str(store))) as conn, conn:
        assert {r[0] for r in conn.execute("SELECT project_id FROM memories")} == {CANONICAL}
    code, envelope = _cli_err(
        ["save", json.dumps({"context": "c", "project_id": payload}), "--db-path", str(store)],
        capfd,
    )
    assert code == 2 and envelope["error"] == "INVALID_INPUT", envelope
    assert "names no GitHub repository" in envelope["message"], envelope
    assert "exactly owner/repo" in envelope["message"], envelope
    assert "starts with a letter or digit and is at most 39 characters" in envelope["message"], envelope
    assert "Note:" not in envelope["message"] and "allowed_fields" not in envelope, envelope
    code, envelope = _cli_err(
        ["update", row, json.dumps({"project_id": payload}), "--db-path", str(store)], capfd,
    )
    assert code == 2 and envelope["error"] == "INVALID_INPUT", envelope
    assert "Note:" not in envelope["message"], envelope
    assert pin_file_value((payload + "\n").encode()) == (None, "not_canonical")


def test_other_payload_refusals_keep_their_envelope(canonical_session, capfd):
    """An unknown field keeps the field-validation envelope and its note; an
    unusable identifier keeps error 'ValueError', exit 2, without the
    id/created_at note, which explains a field-list refusal only."""
    repo, store = canonical_session
    PACTMemory(session_id="s", db_path=store).save({"context": "makes the store"})
    code, envelope = _cli_err(
        ["save", json.dumps({"context": "c", "bogus": 1}), "--db-path", str(store)], capfd,
    )
    assert code == 2 and envelope["error"] == "ValueError", envelope
    assert "allowed_fields" in envelope and "(Note: 'id' and 'created_at'" in envelope["message"]
    code, envelope = _cli_err(
        ["save", json.dumps({"context": "c", "project_id": "a\u0001b"}), "--db-path", str(store)],
        capfd,
    )
    assert code == 2 and envelope["error"] == "ValueError", envelope
    assert "allowed_fields" in envelope and "Note:" not in envelope["message"], envelope


@pytest.mark.parametrize("spelling", [
    "github.com/Acme/Widget",
    "www.github.com/acme/widget",
    "github.com/acme/widget.git",
    "github.com:443/acme/widget",
])
def test_an_older_spelling_of_this_checkouts_id_moves_unflagged(canonical_session, capfd, spelling):
    """A bucket filed under another spelling of this checkout's own id is
    this checkout's: it folds to github.com/acme/widget, so the move into it
    runs with no --from-another-repository, and reads the stored spelling.
    RED WHEN it is refused as another repository's rows."""
    repo, store = canonical_session
    _seed(store, spelling)
    code, envelope = _rekey_cli(
        ["project-id", "rekey", f"--from={spelling}", f"--to={CANONICAL}", "--apply",
         "--db-path", str(store)],
        capfd,
    )
    assert code == 0, envelope
    assert envelope["result"]["memories"] == 1, envelope
    with closing(sqlite3.connect(str(store))) as conn, conn:
        assert {r[0] for r in conn.execute("SELECT project_id FROM memories")} == {CANONICAL}


def test_a_rekey_target_is_folded_as_a_payload_is(canonical_session, capfd):
    """From a checkout whose id is github.com/acme/widget,
    --to=github.com/ACME/Widget names that same bucket: the move applies with
    no --into-another-repository, the rows land under the folded id and a read
    of the checkout sees them. RED WHEN the target is used as typed (refused
    as another repository, or filed in a bucket no read sees)."""
    repo, store = canonical_session
    _seed(store, "oldbucket")
    code, envelope = _rekey_cli(
        ["project-id", "rekey", "--from=oldbucket", "--to=github.com/ACME/Widget",
         "--from-another-repository", "--apply", "--db-path", str(store)],
        capfd,
    )
    assert code == 0, envelope
    assert envelope["result"]["to"] == CANONICAL, envelope
    with closing(sqlite3.connect(str(store))) as conn, conn:
        assert {r[0] for r in conn.execute("SELECT project_id FROM memories")} == {CANONICAL}
    assert [m.project_id for m in PACTMemory(session_id="s", db_path=store).list()] == [CANONICAL]


@pytest.mark.parametrize("target", ["github.com/Acme", "github.com/a/b/c", "github.com/acme/widget.git.git", "github.com/-o/r"])
def test_a_rekey_target_no_github_remote_gives_is_refused(canonical_session, capfd, target):
    """The refusal is the payload's, naming the owner/repo rule, exit 2, and
    nothing moves. RED WHEN such a target is applied."""
    repo, store = canonical_session
    _seed(store, "oldbucket")
    code, envelope = _rekey_cli(
        ["project-id", "rekey", "--from=oldbucket", f"--to={target}", "--apply",
         "--into-another-repository", "--db-path", str(store)],
        capfd,
    )
    assert code == 2 and envelope["error"] == "INVALID_INPUT", envelope
    assert "names no GitHub repository" in envelope["message"], envelope
    assert "Nothing was moved" in envelope["message"], envelope
    with closing(sqlite3.connect(str(store))) as conn, conn:
        assert {r[0] for r in conn.execute("SELECT project_id FROM memories")} == {"oldbucket"}


def test_the_library_rekey_folds_its_target_too(tmp_path):
    """database.rekey_project folds a github.com target and refuses one no
    GitHub remote gives, as the CLI does."""
    from scripts.database import rekey_project

    store = tmp_path / "store.db"
    _seed(store, "oldbucket")
    with closing(sqlite3.connect(str(store))) as conn:
        counters = rekey_project(conn, "oldbucket", "WWW.GitHub.com/Acme/Widget", dry_run=False)
        assert counters["memories"] == 1, counters
        assert {r[0] for r in conn.execute("SELECT project_id FROM memories")} == {CANONICAL}
        with pytest.raises(ValueError, match="names no GitHub repository"):
            rekey_project(conn, CANONICAL, "github.com/acme", dry_run=False)


_ROW = "0123456789abcdef0123456789abcdef"


def _hidden_bucket_session(tmp_path, monkeypatch):
    """A canonical session whose folder-name bucket is excluded (its file row
    is in a rival clone), with one row there under the full id `_ROW`."""
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    mine = make_repo(tmp_path / NAME, remote=ORIGIN)
    rival = make_repo(tmp_path / "rival" / NAME, remote="https://gitlab.com/other/widget")
    (rival / "f.py").write_text("x\n")
    store = tmp_path / "store.db"
    _seed(store, NAME, files=[rival / "f.py"])
    with closing(sqlite3.connect(str(store))) as conn, conn:
        conn.execute("UPDATE memories SET id = ?", (_ROW,))
        conn.commit()
    monkeypatch.chdir(mine)
    memory = PACTMemory(session_id="s", db_path=store)
    assert memory._read_project_scopes() == (CANONICAL,)
    assert memory._legacy_scope_state["excluded"] is True
    return memory, store


def test_the_submodule_and_case_variant_notices_follow_the_quiet_and_preview_rules(
    tmp_path, caplog
):
    """Both notices are quiet during a rekey --apply (and still fire on a
    later read), and the case-variant notice does not print the preview the
    run already is. RED WHEN either prints beside an --apply, or the variant
    being previewed is offered again."""
    store = tmp_path / "store.db"
    _seed(store, "Widget")
    registries = (memory_api._SUBMODULE_SUPPRESSED, memory_api._CASE_VARIANT_WARNED)
    for registry in registries:
        registry.clear()
    try:
        with caplog.at_level(logging.WARNING):
            with memory_api.legacy_notices_quiet():
                assert memory_api._suppressed_bucket_rows(str(store), "Widget") == 1
                memory_api._warn_case_variant(str(store), "widget", ["Widget"], CANONICAL)
        assert caplog.records == [], caplog.text
        with caplog.at_level(logging.WARNING):
            with memory_api.rekey_preview("Widget", CANONICAL):
                memory_api._warn_case_variant(str(store), "widget", ["Widget"], CANONICAL)
            assert memory_api._suppressed_bucket_rows(str(store), "Widget") == 1
        text = caplog.text
        assert "only by case" in text and "rekey --from" not in text, text
        assert "is a submodule" in text, text
    finally:
        # A failed assert must not leave the notices marked for later tests.
        for registry in registries:
            registry.clear()


def _fraction_before(ctime):
    """An instant just before `ctime` whose microsecond is not zero. A zero
    one is read as a stamp cut to whole seconds and counts from the end of
    its second, so the strict comparison these arms pin would not be the one
    made."""
    from datetime import datetime, timedelta, timezone

    moment = datetime.fromtimestamp(ctime - 0.001, timezone.utc)
    return moment if moment.microsecond else moment - timedelta(microseconds=1)


def test_a_session_started_in_the_clones_second_counts_as_after_it(tmp_path):
    """A start the journal cut to whole seconds, in the same second as the
    clone, still counts as after it; the second before does not, and a
    start with a fraction is compared strictly. RED WHEN the whole-second
    start must be strictly later than the description's ctime."""
    import math
    from datetime import datetime, timezone

    (tmp_path / "description").write_text("x\n")
    ctime = os.lstat(tmp_path / "description").st_ctime
    second = math.floor(ctime)
    just_before = _fraction_before(ctime).timestamp()

    def stamp(seconds, fraction=False):
        moment = datetime.fromtimestamp(seconds, timezone.utc)
        return (
            moment.isoformat() if fraction
            else moment.strftime("%Y-%m-%dT%H:%M:%SZ")
        )

    assert memory_api._description_predates(tmp_path, stamp(second)) is True
    assert memory_api._description_predates(tmp_path, stamp(second - 1)) is False
    assert memory_api._description_predates(tmp_path, stamp(just_before, fraction=True)) is False
    assert memory_api._description_predates(tmp_path, stamp(ctime + 0.001, fraction=True)) is True


def test_a_memory_saved_in_the_clones_second_dates_its_file_row(tmp_path):
    """The file-row dating rule shares the whole-second reading."""
    import math
    from datetime import datetime, timezone

    from scripts.database import recorded_after

    (tmp_path / "description").write_text("x\n")
    ctime = os.lstat(tmp_path / "description").st_ctime
    whole = datetime.fromtimestamp(math.floor(ctime), timezone.utc)
    assert recorded_after(ctime, whole) is True
    assert recorded_after(ctime, _fraction_before(ctime)) is False


_FD_DIR = Path("/proc/self/fd")


def _store_capture(store, error):
    """What a failed read of `store` saw: the files beside it with their
    sizes, the database and WAL headers, this process's open handles on
    them, an integrity check and the same read through an immutable open.
    The files are copied beside the store too. Printed in the failure, since
    the CI job keeps no artifacts."""
    import shutil
    import struct

    lines = [f"read failed: {error!r}", f"store sqlite {sqlite3.sqlite_version} ({sqlite3.__name__})"]
    copies = store.parent / "store-capture"
    copies.mkdir(exist_ok=True)
    for path in sorted(store.parent.glob(store.name + "*")):
        if path.is_file():
            lines.append(f"{path.name}: {path.stat().st_size} bytes")
            shutil.copy2(path, copies / path.name)
    head = store.read_bytes()[:100]
    if len(head) == 100:
        lines.append(
            "db header: page_size=%d change_counter=%d page_count=%d schema_cookie=%d "
            "write_version=%d read_version=%d" % (
                struct.unpack(">H", head[16:18])[0], struct.unpack(">I", head[24:28])[0],
                struct.unpack(">I", head[28:32])[0], struct.unpack(">I", head[40:44])[0],
                head[18], head[19],
            )
        )
    wal = store.parent / (store.name + "-wal")
    if wal.is_file() and wal.stat().st_size >= 32:
        magic, version, page_size, checkpoint, salt1, salt2 = struct.unpack(">IIIIII", wal.read_bytes()[:24])
        lines.append(f"wal header: magic={magic:#x} page_size={page_size} checkpoint={checkpoint} salts={salt1:#x},{salt2:#x}")
    handles = []
    # Linux lists a process's handles there; where it does not exist (macOS),
    # the capture says so and goes on, so the evidence below still prints.
    for fd in _FD_DIR.iterdir() if _FD_DIR.is_dir() else ():
        try:
            target = os.readlink(fd)
        except OSError:
            continue
        if target.startswith(str(store)):
            handles.append(f"fd {fd.name} -> {Path(target).name}")
    lines.append("open handles: " + (
        (", ".join(handles) or "none") if _FD_DIR.is_dir() else f"unavailable here (no {_FD_DIR})"))
    for label, uri in (("integrity", store.as_uri() + "?mode=ro"), ("immutable read", store.as_uri() + "?mode=ro&immutable=1")):
        try:
            with closing(sqlite3.connect(uri, uri=True)) as conn:
                if label == "integrity":
                    lines.append("integrity_check: " + repr(conn.execute("PRAGMA integrity_check").fetchall()[:5]))
                else:
                    lines.append("immutable read: " + repr(conn.execute(
                        "SELECT project_id FROM memories WHERE id = ?", (_ROW,)).fetchall()))
        except sqlite3.DatabaseError as exc:
            lines.append(f"{label}: {exc!r}")
    lines.append(f"copies in {copies}")
    return "\n".join(lines)


@pytest.mark.parametrize("fd_dir", ["linux", "absent"])
def test_the_store_capture_reports_a_damaged_store(tmp_path, monkeypatch, fd_dir):
    """The on-failure capture runs to completion on a store that is not a
    database, so a CI failure prints its evidence instead of a second error,
    also where the process's handle list does not exist (macOS)."""
    if fd_dir == "absent":
        import sys

        monkeypatch.setattr(sys.modules[__name__], "_FD_DIR", tmp_path / "no-proc")
    elif not _FD_DIR.is_dir():
        pytest.skip("no /proc/self/fd on this platform")
    store = tmp_path / "store.db"
    store.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4080)
    try:
        with closing(sqlite3.connect(str(store))) as conn:
            conn.execute("SELECT 1 FROM memories").fetchall()
    except sqlite3.DatabaseError as exc:
        report = _store_capture(store, exc)
    else:
        pytest.fail("the damaged store read without error")
    for part in ("store.db: 4096 bytes", "db header: page_size=", "open handles:", "integrity", "immutable read"):
        assert part in report, report
    assert (tmp_path / "store-capture" / "store.db").is_file()


def _row_project(store):
    try:
        with closing(sqlite3.connect(str(store))) as conn:
            return conn.execute("SELECT project_id FROM memories WHERE id = ?", (_ROW,)).fetchone()[0]
    except sqlite3.DatabaseError as exc:
        pytest.fail(_store_capture(store, exc))


def test_an_update_may_not_move_a_row_out_of_a_bucket_the_read_hides(
    tmp_path, monkeypatch, scopes_clean
):
    """A per-row project_id change would do what `project-id rekey` refuses.
    RED WHEN the row moves, or the refusal offers a rekey into the row's
    target: a rekey moves the whole bucket, here into an unrelated
    repository's id."""
    memory, store = _hidden_bucket_session(tmp_path, monkeypatch)
    with pytest.raises(memory_api.HiddenBucketMoveRefusedError) as refused:
        memory.update(_ROW, {"project_id": "gitlab.com/other/widget"})
    message = str(refused.value)
    assert f"in the bucket {NAME!r}, which this checkout's reads hide" in message, message
    assert "rekey --from" not in message, message
    assert "not offered for this row's target" in message, message
    assert "`project-id show` prints the move" in message, message
    assert "Nothing was written" in message, message
    assert _row_project(store) == NAME
    # Another field of the same row is still editable.
    assert memory.update(_ROW, {"context": "edited"}) == _ROW
    assert _row_project(store) == NAME


def test_the_cli_refuses_the_hidden_bucket_move_with_its_envelope(
    tmp_path, monkeypatch, scopes_clean, capfd
):
    memory, store = _hidden_bucket_session(tmp_path, monkeypatch)
    code, envelope = _cli_err(
        ["update", _ROW, json.dumps({"project_id": "gitlab.com/other/widget"}),
         "--db-path", str(store)],
        capfd,
    )
    assert code == 1, envelope
    assert envelope["error"] == "LEGACY_BUCKET_WRITE_REFUSED", envelope
    assert "project-id show" in envelope["message"], envelope
    assert "rekey --from" not in envelope["message"], envelope


def test_an_update_into_this_checkouts_id_gets_the_reads_own_remedy(
    tmp_path, monkeypatch, scopes_clean
):
    """Into this checkout's own id, the refusal prints the move `project-id
    show` offers for the bucket: none for an excluded bucket with nothing
    placed here, the --only-placed-here move once a memory of it is placed
    here. RED WHEN it prints a whole-bucket move of a bucket holding another
    checkout's rows, or a command where the read offers none."""
    memory, store = _hidden_bucket_session(tmp_path, monkeypatch)
    with pytest.raises(memory_api.HiddenBucketMoveRefusedError) as refused:
        memory.update(_ROW, {"project_id": CANONICAL})
    message = str(refused.value)
    assert "rekey --from" not in message, message
    assert "No move of that bucket into this checkout's id is offered" in message, message

    # A second memory of the bucket, linked to a file in this checkout.
    (tmp_path / NAME / "mine.py").write_text("x\n")
    with closing(sqlite3.connect(str(store))) as conn, conn:
        conn.execute(
            "INSERT INTO memories (id, context, project_id, session_id, created_at, "
            "updated_at) VALUES ('m-mine', 'ctx', ?, 's', '2026-01-01T00:00:00+00:00', "
            "'2026-01-01T00:00:00+00:00')",
            (NAME,),
        )
        conn.execute(
            "INSERT INTO files (id, path, project_id) VALUES ('f-mine', ?, ?)",
            (str(tmp_path / NAME / "mine.py"), NAME),
        )
        conn.execute(
            "INSERT INTO memory_files (memory_id, file_id, relationship) "
            "VALUES ('m-mine', 'f-mine', 'modified')"
        )
        conn.commit()
    memory_api._LEGACY_SCOPE_CACHE.clear()
    memory = PACTMemory(session_id="s", db_path=store)
    memory._read_project_scopes()
    assert NAME in memory_api.hidden_legacy_buckets(memory._legacy_scope_state)
    with pytest.raises(memory_api.HiddenBucketMoveRefusedError) as refused:
        memory.update(_ROW, {"project_id": CANONICAL})
    message = str(refused.value)
    assert f"rekey --from=widget --to={CANONICAL} --only-placed-here" in message, message
    assert message.count("rekey --from") == 1, message
    # The partial move is described as one, not as a move of the bucket.
    assert "To move only " in message and "moving that bucket" not in message, message
    assert _row_project(store) == NAME
    with closing(sqlite3.connect(str(store))) as conn, conn:
        assert conn.execute(
            "SELECT project_id FROM memories WHERE id = 'm-mine'"
        ).fetchone() == (NAME,)


def test_an_update_into_this_checkouts_id_prints_the_whole_bucket_move(
    tmp_path, monkeypatch, scopes_clean
):
    """An unproven bucket holding no other checkout's rows gets the read's
    whole-bucket move, without --only-placed-here. RED WHEN that branch
    prints no command, or the partial move."""
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    mine = make_repo(tmp_path / NAME, remote=ORIGIN)
    store = tmp_path / "store.db"
    _seed(store, NAME)
    with closing(sqlite3.connect(str(store))) as conn, conn:
        conn.execute("UPDATE memories SET id = ?", (_ROW,))
        conn.commit()
    monkeypatch.chdir(mine)
    memory = PACTMemory(session_id="s", db_path=store)
    memory._read_project_scopes()
    state = memory._legacy_scope_state
    assert state["unproven"] is True and state["excluded"] is False, state
    with pytest.raises(memory_api.HiddenBucketMoveRefusedError) as refused:
        memory.update(_ROW, {"project_id": CANONICAL})
    message = str(refused.value)
    assert f"rekey --from=widget --to={CANONICAL}" in message, message
    assert "--only-placed-here" not in message, message
    assert message.count("rekey --from") == 1, message
    assert "Preview moving that bucket" in message, message
    assert _row_project(store) == NAME


def test_an_update_still_moves_a_row_of_a_bucket_the_read_reads(canonical_session):
    """Control: a row in this checkout's own bucket moves as before."""
    repo, store = canonical_session
    memory = PACTMemory(session_id="s", db_path=store)
    row = memory.save({"context": "mine"})
    assert memory.update(row, {"project_id": "gitlab.com/other/widget"}) == row
    with closing(sqlite3.connect(str(store))) as conn, conn:
        assert conn.execute("SELECT project_id FROM memories").fetchone()[0] == "gitlab.com/other/widget"


def test_a_moved_store_re_decides_the_verdict(canonical_session, monkeypatch):
    """When the stable read repeats with locking, the cached verdict is
    dropped and the legacy bucket is counted again."""
    repo, store = canonical_session
    (repo / "a.py").write_text("x\n")
    _seed(store, NAME, files=[repo / "a.py"])
    calls = []
    real = memory_api._legacy_session_census

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(memory_api, "_legacy_session_census", counted)
    # Two stamps that differ, neither with a journal: the read "moved".
    stamps = iter([(1, 1, 1, False), (1, 1, 2, False)])
    real_stamp = memory_api._store_stamp
    monkeypatch.setattr(
        memory_api, "_store_stamp", lambda path: next(stamps, None) or real_stamp(path)
    )
    with memory_api.detection_pass():
        memory = PACTMemory(session_id="s", db_path=store)
        assert memory._read_project_scopes() == (CANONICAL, NAME)
    assert len(calls) == 2, calls


# ---------------------------------------------------------------------------
# A resume or heal rewrites started_at; the session is dated by its first start
# ---------------------------------------------------------------------------


_BEFORE_THE_CLONE = "2020-01-01T00:00:00Z"


def _journal(session_dir: Path, first_ts: str) -> None:
    (session_dir / "session-journal.jsonl").write_text(
        json.dumps({"type": "session_start", "ts": first_ts}) + "\n"
        + json.dumps({"type": "later", "ts": "2099-01-01T00:00:00Z"}) + "\n",
        encoding="utf-8",
    )


def _root_census(repo: Path, store: Path) -> dict:
    with closing(sqlite3.connect(str(store))) as conn, conn:
        return memory_api._legacy_session_census(
            conn, NAME, [str(repo.resolve())], (repo / ".git").resolve()
        )


def test_a_session_resumed_after_a_re_clone_is_not_evidence(tmp_path):
    """The session first started before this clone's description (its
    journal's first event), and a resume rewrote started_at after it. RED
    WHEN the evidence is dated by the rewritten started_at."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / NAME)
    config = tmp_path / "home" / ".claude"
    context = seed_session_evidence(config, repo, "resumed")
    _journal(context.parent, _BEFORE_THE_CLONE)
    store = tmp_path / "store.db"
    _seed(store, NAME, session_id="resumed")
    counts = _root_census(repo, store)
    assert counts["here"] == 0 and counts["description_newer"] == 1, counts


def test_a_session_healed_after_a_re_clone_is_not_evidence(tmp_path, monkeypatch):
    """The heal re-creates the context file through write_context, which
    records the heal time; the journal in the same folder keeps the first
    start. RED WHEN the heal time stands as the session's start."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / NAME)
    config = tmp_path / "home" / ".claude"
    context = seed_session_evidence(config, repo, "healed", started_at=_BEFORE_THE_CLONE)
    _journal(context.parent, _BEFORE_THE_CLONE)
    context.unlink()
    monkeypatch.setattr(pact_context, "_context_path", None)
    monkeypatch.setattr(pact_context, "_cache", None)
    time.sleep(0.01)
    pact_context.write_context("session-healed", "healed", str(repo), "")
    healed = json.loads(context.read_text(encoding="utf-8"))
    assert healed["started_at"] > "2021", healed
    store = tmp_path / "store.db"
    _seed(store, NAME, session_id="healed")
    counts = _root_census(repo, store)
    assert counts["here"] == 0 and counts["description_newer"] == 1, counts


def test_a_fresh_session_after_a_re_clone_is_still_evidence(tmp_path):
    """Control: a session whose journal starts after the description (a new
    session, or a /clear, which opens its own folder) still counts."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / NAME)
    config = tmp_path / "home" / ".claude"
    context = seed_session_evidence(config, repo, "fresh")
    started = json.loads(context.read_text(encoding="utf-8"))["started_at"]
    _journal(context.parent, started)
    store = tmp_path / "store.db"
    _seed(store, NAME, session_id="fresh")
    assert _root_census(repo, store)["here"] == 1


def test_the_prune_ledger_line_carries_the_first_start(tmp_path):
    """The reaper copies the session's earliest known start, so a pruned
    resumed session is dated as the live one is. RED WHEN the ledger keeps
    the rewritten started_at."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / NAME)
    config = tmp_path / "home" / ".claude"
    context = seed_session_evidence(config, repo, "pruned")
    _journal(context.parent, _BEFORE_THE_CLONE)
    line = json.loads(session_end._pruned_session_line(context.parent))
    assert line["started_at"] == _BEFORE_THE_CLONE, line


def test_a_journal_that_starts_later_does_not_move_the_start(tmp_path):
    """min() only moves the start earlier: a journal whose first event is
    later than started_at leaves started_at as recorded."""
    (tmp_path / "pact-session-context.json").write_text(
        json.dumps({"session_id": "s", "started_at": "2021-01-01T00:00:00+00:00"})
    )
    _journal(tmp_path, "2022-01-01T00:00:00Z")
    assert pact_context.read_session_record(tmp_path)["started_at"] == "2021-01-01T00:00:00+00:00"


@pytest.mark.parametrize("recorded", ["2021-01-01T00:00:00", "not a time", 20210101, None])
def test_a_zoneless_or_unreadable_recorded_start_takes_the_journal_time(tmp_path, recorded):
    """A recorded started_at with no zone (or no readable time) cannot be
    ordered against the journal's zone-aware first event, so the journal's
    time dates the session, even though the recorded value is earlier.
    RED WHEN the zoneless recorded value is kept or the read raises."""
    record = {"session_id": "s"}
    if recorded is not None:
        record["started_at"] = recorded
    (tmp_path / "pact-session-context.json").write_text(json.dumps(record))
    _journal(tmp_path, "2022-01-01T00:00:00Z")
    assert pact_context.read_session_record(tmp_path)["started_at"] == "2022-01-01T00:00:00Z"


@pytest.mark.parametrize("how", ["no_journal", "symlinked_journal", "zoneless_first_event"])
def test_a_session_with_no_confirmed_start_is_not_evidence(tmp_path, how):
    """A healed or resumed session whose journal gives no readable first
    event cannot confirm when it first started, so it gives no 'here'
    evidence even though its recorded start (the heal or resume time) is
    after the description. RED WHEN an unconfirmed started_at stands."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / NAME)
    config = tmp_path / "home" / ".claude"
    context = seed_session_evidence(config, repo, "unconfirmed")
    journal = context.parent / "session-journal.jsonl"
    journal.unlink()
    if how == "symlinked_journal":
        target = tmp_path / "elsewhere.jsonl"
        target.write_text(json.dumps({"ts": "2099-01-01T00:00:00+00:00"}) + "\n")
        journal.symlink_to(target)
    elif how == "zoneless_first_event":
        journal.write_text(json.dumps({"ts": "2099-01-01T00:00:00"}) + "\n")
    store = tmp_path / "store.db"
    _seed(store, NAME, session_id="unconfirmed")
    counts = _root_census(repo, store)
    # Its own cause, not "description changed after it started": it has no
    # start to compare.
    assert (counts["here"], counts["description_newer"], counts["undated"]) == (0, 0, 1), counts
    verdict = memory_api.decide_bucket({"contained_rows": 0, "foreign_rows": 0}, counts)
    assert (verdict.read, verdict.state, verdict.reason) == (False, "unproven", "undated"), verdict
    line = json.loads(session_end._pruned_session_line(context.parent))
    assert "started_at" not in line and line["project_dir"] == str(repo), line


def test_a_session_with_no_confirmed_start_still_places_its_folder_elsewhere(tmp_path):
    """Control: the record still names its folder, so a journal-less session
    recorded in another checkout keeps excluding the bucket as before."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / NAME)
    other = make_repo(tmp_path / "other" / NAME)
    config = tmp_path / "home" / ".claude"
    context = seed_session_evidence(config, other, "far")
    (context.parent / "session-journal.jsonl").unlink()
    store = tmp_path / "store.db"
    _seed(store, NAME, session_id="far")
    assert _root_census(repo, store)["elsewhere"] == 1


# ---------------------------------------------------------------------------
# No refusal echoes a caller id a rule rejects, and no ';' reaches the store
# ---------------------------------------------------------------------------

CANARY = "CANARY7Q"


def test_a_refused_project_id_or_to_value_is_never_echoed_or_stored(tmp_path):
    """Every refusal of a payload project_id or a --to names the rule, never
    the value, and a ';' anywhere in an id holding a '/' (host and port too)
    is refused before it is stored. RED WHEN the canary appears in any
    output or in the store."""
    import subprocess

    assert_outside_repository(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    folder = tmp_path / "plain"
    folder.mkdir()
    repo = make_repo(tmp_path / NAME, remote=ORIGIN)
    store = tmp_path / "store.db"
    row, own_row = "d" * 32, "e" * 32
    with db_connection(store) as conn:
        ensure_initialized(conn)
        # `own_row` is in the bucket this checkout reads, so an update of it
        # reaches the project_id check rather than the hidden-bucket guard.
        for memory_id, bucket in ((row, NAME), (own_row, CANONICAL)):
            conn.execute(
                "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
                "VALUES (?, 'ctx', ?, 'old', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
                (memory_id, bucket),
            )
        conn.commit()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "GIT_"))}
    env.update(HOME=str(home), HF_HUB_OFFLINE="1", GIT_CEILING_DIRECTORIES=str(tmp_path))
    cli = [CHILD_PYTHON, str(Path(__file__).resolve().parents[1] / "skills/pact-memory/scripts/cli.py")]
    # Each case with the refusal it must reach, so a crash before the code
    # under test (which also exits non-zero and prints no canary) is red.
    semicolon, refused = ("INVALID_INPUT", "holds a ';'"), ("LEGACY_BUCKET_WRITE_REFUSED", "folder-name bucket")
    cases = [
        (folder, ["save", json.dumps({"context": "c", "project_id": f"h.example;{CANARY}/o/r"})], semicolon),
        (folder, ["save", json.dumps({"context": "c", "project_id": f"h.example:22;{CANARY}/o/r"})], semicolon),
        (folder, ["save", json.dumps({"context": "c", "project_id": f"github.com/{CANARY}"})],
         ("INVALID_INPUT", "names no GitHub repository")),
        (repo, ["save", json.dumps({"context": "c", "project_id": f"{CANARY}folder"})], refused),
        (repo, ["update", own_row, json.dumps({"project_id": f"{CANARY}folder"})], refused),
        (repo, ["project-id", "rekey", f"--from={NAME}", f"--to={CANARY}folder"],
         ("INVALID_INPUT", "--to is not a canonical id")),
        (repo, ["project-id", "rekey", f"--from={NAME}", f"--to=h.example/{CANARY}/r", "--only-placed-here"],
         ("REKEY_REFUSED", "--only-placed-here moves memories into this checkout's own id only")),
        (repo, ["project-id", "rekey", f"--from={NAME}", f"--to=h.example/{CANARY}/r", "--apply"],
         ("REKEY_REFUSED", "--to is not this checkout's id")),
        (repo, ["project-id", "rekey", f"--from={NAME}", f"--to=h.example;{CANARY}/o/r"], semicolon),
    ]
    for cwd, args, (error, words) in cases:
        result = subprocess.run(
            cli + args + ["--db-path", str(store)], cwd=cwd, env=env, capture_output=True, text=True,
            timeout=120,
        )
        assert result.returncode != 0, (args, result.stdout)
        envelope = json.loads(result.stdout or result.stderr)
        assert envelope["error"] == error and words in envelope["message"], (args, envelope)
        assert CANARY not in result.stdout + result.stderr, (args, result.stdout + result.stderr)
        if args[0] == "update":
            # Control: the update reached the project_id check it is here for,
            # not the hidden-bucket guard ("which this checkout's reads hide").
            assert "does not write into a folder-name bucket" in result.stdout + result.stderr, result
    stored = b"".join(path.read_bytes() for path in tmp_path.glob("store.db*"))
    assert CANARY.encode() not in stored


CASE_HINT = "a host is written in lower case"


@pytest.mark.parametrize("value, hinted", [
    ("GitLab.com/Acme/Widget", True),
    ("H.Example/o/r", True),
    ("gitlab.com/o r/x", False),
    ("h.example/o/r%3b", False),
    ("h.example//r", False),
])
def test_a_canonical_shaped_id_that_is_not_canonical_is_not_called_a_folder_name(
    canonical_session, capfd, value, hinted
):
    """A non-canonical value holding '/' is refused as not a canonical id,
    not as a "folder-name bucket", without printing the value; the host-case
    hint is given only when the host holds an upper-case letter (only a
    github.com host is folded). RED WHEN the folder-name text is given or
    the hint appears for a lower-case host, or is missing for an upper-case
    one."""
    repo, store = canonical_session
    _seed(store, CANONICAL)
    argv = ["save", json.dumps({"context": "c", "project_id": value}), "--db-path", str(store)]
    code, envelope = _cli_err(argv, capfd)
    assert code == 1, envelope
    assert envelope["error"] == "LEGACY_BUCKET_WRITE_REFUSED", envelope
    message = envelope["message"]
    assert "not a canonical host/owner/repo id" in message, envelope
    assert "folder-name bucket" not in message, envelope
    assert value not in message and value.split("/", 1)[0] not in message, envelope
    assert (CASE_HINT in message) is hinted, envelope


@pytest.mark.parametrize("remote, token", [
    ("ext::sh -c cat%20/srv/token-abc123", "token-abc123"),
    ("1ext::sh -c cat%20/srv/TOKC-abc123", "TOKC-abc123"),
    ("::sh -c cat%20/srv/TOKD-abc123", "TOKD-abc123"),
])
def test_a_remote_helper_origin_shows_the_helper_detail_and_no_command(tmp_path, remote, token):
    """project-id show and save for a helper origin whose command holds a
    token, the helper name letter- or digit-led: the folder-name id with the
    remote-helper source and detail, and the command text in no output and
    not in the store. RED WHEN the address is read as scp."""
    import subprocess

    from scripts.project_identity import REMOTE_HELPER_DETAIL

    assert_outside_repository(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    repo = make_repo(tmp_path / NAME, remote=remote)
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "GIT_"))}
    env.update(HOME=str(home), HF_HUB_OFFLINE="1", GIT_CEILING_DIRECTORIES=str(tmp_path))
    cli = [CHILD_PYTHON, str(Path(__file__).resolve().parents[1] / "skills/pact-memory/scripts/cli.py")]
    result = subprocess.run(
        cli + ["project-id", "show", "--db-path", str(store)],
        cwd=repo, env=env, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    shown = json.loads(result.stdout)["result"]
    assert (shown["project_id"], shown["source"], shown["identity_detail"]) == (
        NAME, "remote helper", REMOTE_HELPER_DETAIL,
    ), shown
    assert token not in result.stdout + result.stderr
    saved = subprocess.run(
        cli + ["save", "--no-sync", json.dumps({"context": "c"}), "--db-path", str(store)],
        cwd=repo, env=env, capture_output=True, text=True, timeout=120,
    )
    assert saved.returncode == 0, saved.stdout + saved.stderr
    assert token not in saved.stdout + saved.stderr
    with db_connection(store) as conn:
        assert [row[0] for row in conn.execute("SELECT project_id FROM memories")] == [NAME]
    for path in tmp_path.glob("store.db*"):
        assert token.encode() not in path.read_bytes(), path


def test_a_torn_reads_notice_is_not_printed_beside_the_repeats_verdict(
    canonical_session, monkeypatch, caplog
):
    """A writer commits while the first read is in flight: that read judged
    the bucket unproven, the store moved, and the locked repeat judges it
    verified. Only the kept attempt's notices print, and the torn read's
    once-per-process mark is rolled back. RED WHEN the torn read's unproven
    notice prints beside the verified answer."""

    repo, store = canonical_session
    (repo / "a.py").write_text("x\n")
    _seed(store, NAME)  # one memory, no file row, no session record: unproven
    memory_api._UNPROVEN_WARNED.clear()
    real = memory_api._legacy_session_census
    calls = []

    def census_then_writer_commits(*args, **kwargs):
        answer = real(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            with closing(sqlite3.connect(str(store))) as other:
                other.execute(
                    "INSERT INTO files (id, path, project_id) VALUES ('fx', ?, ?)",
                    (str((repo / "a.py").resolve()), NAME),
                )
                memory_id = other.execute(
                    "SELECT id FROM memories WHERE project_id = ?", (NAME,)
                ).fetchone()[0]
                other.execute(
                    "INSERT INTO memory_files (memory_id, file_id) VALUES (?, 'fx')",
                    (memory_id,),
                )
                other.commit()
        return answer

    monkeypatch.setattr(memory_api, "_legacy_session_census", census_then_writer_commits)
    caplog.set_level(logging.WARNING)
    with memory_api.detection_pass():
        memory = PACTMemory(session_id="s", db_path=store)
        scopes = memory._read_project_scopes()
    assert len(calls) >= 2, calls  # control: the first read was repeated
    assert scopes == (CANONICAL, NAME), scopes
    notices = [r.getMessage() for r in caplog.records if "NOT in this read scope" in r.getMessage()]
    assert notices == [], notices
    # The torn read's unproven marks are rolled back: (store, bucket) and the
    # longer (store, bucket, "unproven_unattributed") key of its count note.
    # The kept read's own (store, bucket, "verified_unattributed") stays.
    torn = ((NAME,), (NAME, "unproven_unattributed"))
    assert not any(key[1:] in torn for key in memory_api._UNPROVEN_WARNED), (
        memory_api._UNPROVEN_WARNED
    )


# The exact-text pins this module keeps: a function here that reads Python
# source or a docstring and looks a literal up in it must be listed with why
# a behaviour check cannot stand in for it.
_KEPT_TEXT_PINS = {
    "test_the_scope_docstring_claims_no_wal_creation": (
        "the docstring once said the read creates a -wal; the arm runs the read, sees none, and holds the "
        "sentence to what it saw"
    ),
}

def test_each_kept_text_pin_names_a_pin_here():
    """Every function here that pins Python source or docstring text is in
    `_KEPT_TEXT_PINS` with a reason, and every function listed there still
    pins it."""
    import sys

    from fixtures.code_readers import kept_pin_mismatch

    assert kept_pin_mismatch(sys.modules[__name__], _KEPT_TEXT_PINS) == {"unlisted": [], "stale": []}
