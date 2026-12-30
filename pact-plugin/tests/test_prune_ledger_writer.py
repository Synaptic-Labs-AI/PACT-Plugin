"""The prune ledger's writer: a reaped session keeps its legacy evidence.

Location: pact-plugin/tests/test_prune_ledger_writer.py.

A legacy memory bucket whose file rows are all relative is admitted only on a
recorded session from this repository, and the session reaper
(`hooks/session_end.py::_reap_slug_dir`) deletes session folders after 30 days
(180 if paused). Before it deletes one, it appends that session's evidence line
`{session_id, project_dir, started_at}` to the slug's prune ledger
(`shared.pact_context.PRUNE_LEDGER_NAME`), copied from the folder's own
`pact-session-context.json`, so the evidence outlives the folder. Its
`started_at` is the earliest start the session's journal confirms; with no
readable first journal event the line omits it. The memory
store's reader then requires the repository at `project_dir` to predate
`started_at` (its `description` file's ctime), on a live record and a ledger
line alike.

These arms pin the writer's guarantees: a line on reap and the reap itself, no
line when the record cannot be trusted, a symlinked or non-regular ledger
refused, and a failure that never keeps a folder alive. Each arm for a record
that cannot be trusted or a ledger that is refused also reaps a trustworthy
sibling and requires ITS line, so it cannot pass against a writer that writes
nothing. Two arms reap no sibling: the one that plants a FIFO after the lstat
calls the append alone and reads its answer and its fault, and the fault-record
arm whose folder has no evidence line stands beside a control arm that writes
one. The end-to-end arm runs the real context writer and
the real reaper over the per-test sandbox config root, with nothing mocked.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest
import session_end
import shared.pact_context as pact_context
from shared.paths import get_claude_config_dir

SID = "aaaaaaaa-1111-2222-3333-444444444444"
OTHER = "bbbbbbbb-1111-2222-3333-444444444444"
GOOD = "cccccccc-1111-2222-3333-444444444444"
STARTED = "2026-09-06T10:00:00.000000+00:00"
LEDGER = pact_context.PRUNE_LEDGER_NAME


def _age(path: Path, days: float = 40) -> None:
    """Make `path` and every child look `days` old to the reaper."""
    old = time.time() - days * 86400
    for child in [path, *path.rglob("*")]:
        os.utime(child, (old, old), follow_symlinks=False)


def _write_context(entry: Path, record: dict) -> None:
    (entry / "pact-session-context.json").write_text(json.dumps(record), encoding="utf-8")
    _age(entry)


def _session(slug_dir: Path, project_dir: Path, session_id: str = SID, **context) -> Path:
    """An aged session folder whose context names `project_dir`, with the
    journal whose first event confirms its start, as a real session has."""
    entry = slug_dir / session_id
    entry.mkdir(parents=True)
    (entry / "session-journal.jsonl").write_text(
        json.dumps({"v": 1, "type": "session_start", "ts": STARTED}) + "\n",
        encoding="utf-8",
    )
    record = {
        "session_id": session_id,
        "project_dir": str(project_dir),
        "started_at": STARTED,
    }
    record.update(context)
    _write_context(entry, record)
    return entry


def _reap(slug_dir: Path) -> None:
    session_end._reap_slug_dir(slug_dir, OTHER, max_age_days=30, paused_max_age_days=180)


def _lines(slug_dir: Path) -> list:
    ledger = slug_dir / LEDGER
    if not ledger.exists():
        return []
    return [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]


def _ids(slug_dir: Path) -> list:
    return [line["session_id"] for line in _lines(slug_dir)]


def _with_control(slug_dir: Path, project: Path) -> list:
    """A trustworthy sibling session reaped in the same sweep; its id."""
    control_project = project.parent / "control"
    control_project.mkdir()
    _session(slug_dir, control_project, session_id=GOOD)
    return [GOOD]


@pytest.fixture
def world(tmp_path):
    project = tmp_path / "checkout" / "proj"
    project.mkdir(parents=True)
    slug_dir = tmp_path / "pact-sessions" / "proj"
    slug_dir.mkdir(parents=True)
    return project, slug_dir


class TestTheReaperRecordsBeforeItDeletes:
    def test_a_reaped_session_leaves_one_ledger_line_and_is_still_reaped(self, world):
        """Catches evidence lost with the folder, and a ledger write that keeps
        the folder alive. RED WHEN the reaper deletes without recording, or
        records without deleting."""
        project, slug_dir = world
        entry = _session(slug_dir, project)
        _reap(slug_dir)
        assert not entry.exists(), "the aged session folder was not reaped"
        assert _lines(slug_dir) == [{
            "session_id": SID,
            "project_dir": str(project),
            "started_at": STARTED,
        }]
        assert (slug_dir / LEDGER).stat().st_mode & 0o777 == 0o600

    def test_a_failed_delete_leaves_folder_and_line_and_counts_the_session_once(
        self, monkeypatch
    ):
        """The line is written before the delete, so a delete that fails leaves
        the folder AND its ledger line. The census reader still counts the
        session's rows once: a present folder is the record, and a session
        found in several records is counted at one place. RED WHEN a later
        sweep writes the kept folder's line again, or the reader adds a
        session's rows once per record it finds."""
        import scripts.database as database
        from scripts.memory_api import _legacy_session_census

        root = get_claude_config_dir()
        project = root.parent / "work" / "proj"
        project.mkdir(parents=True)
        target, context = pact_context.build_context_cache("session-x", SID, str(project))
        target.parent.mkdir(parents=True, exist_ok=True)
        assert pact_context.persist_context(target, context)
        entry = target.parent
        _age(entry)
        import shutil

        class _KeepFolders:
            """session_end's `shutil` with only `rmtree` stubbed, so no other
            code in the process loses `shutil.rmtree` for this test."""

            def __getattr__(self, name):
                return getattr(shutil, name)

            @staticmethod
            def rmtree(*args, **kwargs):
                return None

        monkeypatch.setattr(session_end, "shutil", _KeepFolders())
        # Three sweeps meet the same kept folder: its line is written once.
        for _ in range(3):
            session_end.cleanup_old_sessions(pact_context.project_slug(str(project)), OTHER)
        assert entry.exists() and _ids(entry.parent) == [SID]

        monkeypatch.setattr(database, "bucket_session_counts", lambda conn, candidate: [(SID, 3)])
        counts = _legacy_session_census(None, "proj", [str(project)], None)
        assert sum(counts.values()) == 3 and counts["unattributed"] == 0, counts

    def test_a_second_reap_appends_and_never_rewrites(self, world):
        """Catches a writer that truncates the ledger. RED WHEN the open drops
        O_APPEND or uses a rewrite."""
        project, slug_dir = world
        _session(slug_dir, project)
        _reap(slug_dir)
        _with_control(slug_dir, project)
        _reap(slug_dir)
        assert _ids(slug_dir) == [SID, GOOD]


class TestNoLineWithoutATrustworthyRecord:
    def test_a_gone_project_dir_writes_nothing(self, world):
        """Catches a line naming a checkout that no longer exists. RED WHEN the
        writer records without checking project_dir, or records nothing at all
        (the control's line is then missing)."""
        project, slug_dir = world
        expected = _with_control(slug_dir, project)
        entry = _session(slug_dir, project)
        project.rmdir()
        _reap(slug_dir)
        assert not entry.exists()
        assert _ids(slug_dir) == expected

    @pytest.mark.requires_non_root
    def test_a_project_dir_that_cannot_be_examined_keeps_its_line(self, world):
        """Only a checkout that is absent drops the line. A stat the OS
        refuses for another reason (here a parent folder with no search
        permission) does not show the checkout gone. RED WHEN any failed stat
        drops the evidence with the folder."""
        project, slug_dir = world
        entry = _session(slug_dir, project)
        project.parent.chmod(0)
        try:
            with pytest.raises(PermissionError):  # control: the stat is refused
                os.stat(project)
            _reap(slug_dir)
        finally:
            project.parent.chmod(0o755)
        assert not entry.exists()
        assert _ids(slug_dir) == [SID]

    @pytest.mark.parametrize(
        "started_at",
        [None, "", "yesterday", "2026-09-06T10:00:00", 1757152800, STARTED],
        ids=["absent", "empty", "unparseable", "naive", "not-a-string", "valid"],
    )
    def test_a_start_no_journal_confirms_is_not_recorded(self, world, started_at):
        """Catches a line the reader could only judge by guessing. With no
        readable first journal event the start is not confirmed (a heal or
        resume records its own time), so the line keeps the folder and omits
        started_at, whatever the context holds. RED WHEN the writer copies an
        unconfirmed started_at, or drops the line (its folder still places
        the session)."""
        project, slug_dir = world
        _with_control(slug_dir, project)
        entry = _session(slug_dir, project)
        (entry / "session-journal.jsonl").unlink()
        record = json.loads((entry / "pact-session-context.json").read_text())
        if started_at is None:
            del record["started_at"]
        else:
            record["started_at"] = started_at
        _write_context(entry, record)
        _reap(slug_dir)
        assert not entry.exists()
        lines = {line["session_id"]: line for line in _lines(slug_dir)}
        assert lines[SID] == {"session_id": SID, "project_dir": str(project)}, lines
        assert lines[GOOD]["started_at"] == STARTED, lines

    @pytest.mark.parametrize(
        "started_at",
        ["", "yesterday", "2026-09-06T10:00:00", 1757152800],
        ids=["empty", "unparseable", "naive", "not-a-string"],
    )
    def test_a_journalled_session_s_bad_start_never_reaches_the_line(self, world, started_at):
        """The writer copies the start the record reader gives it, unchecked,
        so the reader alone keeps a start the ledger cannot compare (empty,
        unparseable, naive, not a string) out of the line, even when the
        session's journal is there to confirm a start. The line's start is
        then absent or carries its zone. RED WHEN the reader hands such a
        record start on."""
        project, slug_dir = world
        _with_control(slug_dir, project)
        entry = _session(slug_dir, project)
        assert (entry / "session-journal.jsonl").exists()  # control: a journal is there
        record = json.loads((entry / "pact-session-context.json").read_text())
        record["started_at"] = started_at
        _write_context(entry, record)
        first = json.loads((entry / "session-journal.jsonl").read_text().splitlines()[0])["ts"]
        _reap(slug_dir)
        line = {line["session_id"]: line for line in _lines(slug_dir)}[SID]
        # The journal's time stands in for a start the record cannot give.
        assert line.get("started_at") == first, line

    @pytest.mark.parametrize("body", ["{not json", "[]", '"a string"'])
    def test_a_malformed_context_is_skipped_and_still_reaped(self, world, body):
        """Catches a malformed context that raises out of the reaper, stops the
        sweep, or writes a line. RED WHEN a parse error escapes or the
        well-formed sibling loses its line."""
        project, slug_dir = world
        expected = _with_control(slug_dir, project)
        entry = _session(slug_dir, project)
        (entry / "pact-session-context.json").write_text(body, encoding="utf-8")
        _age(entry)
        _reap(slug_dir)
        assert not entry.exists()
        assert _ids(slug_dir) == expected

    def test_a_session_id_that_is_not_the_folder_name_writes_nothing(self, world):
        """Catches a context copied into another session's folder. RED WHEN the
        writer skips the name check."""
        project, slug_dir = world
        expected = _with_control(slug_dir, project)
        entry = _session(slug_dir, project, session_id=SID)
        record = json.loads((entry / "pact-session-context.json").read_text())
        record["session_id"] = OTHER
        _write_context(entry, record)
        _reap(slug_dir)
        assert not entry.exists()
        assert _ids(slug_dir) == expected

    def test_a_symlinked_context_is_not_read(self, world, tmp_path):
        """Catches evidence read through a planted context link. RED WHEN the
        writer follows a symlinked pact-session-context.json."""
        project, slug_dir = world
        expected = _with_control(slug_dir, project)
        entry = _session(slug_dir, project)
        real = tmp_path / "planted-context.json"
        (entry / "pact-session-context.json").rename(real)
        (entry / "pact-session-context.json").symlink_to(real)
        _age(entry)
        _reap(slug_dir)
        assert not entry.exists()
        assert _ids(slug_dir) == expected


class TestTheLedgerIsNeverWrittenThroughALink:
    def test_a_symlinked_ledger_is_refused_and_the_folder_kept(self, world, tmp_path):
        """Catches a write through a planted link. RED WHEN the writer follows
        the symlink (the link's target gains a line), deletes the folder whose
        line it could not write, or records nothing once the link is gone."""
        project, slug_dir = world
        target = tmp_path / "elsewhere.txt"
        target.write_text("", encoding="utf-8")
        (slug_dir / LEDGER).symlink_to(target)
        entry = _session(slug_dir, project)
        _reap(slug_dir)
        assert entry.exists(), "a folder whose line was refused was deleted"
        assert target.read_text(encoding="utf-8") == ""
        (slug_dir / LEDGER).unlink()
        _with_control(slug_dir, project)
        _reap(slug_dir)
        assert not entry.exists()
        assert SID in _ids(slug_dir) and GOOD in _ids(slug_dir), _ids(slug_dir)

    def test_a_fifo_ledger_never_hangs_the_reaper(self, world):
        """A planted FIFO ledger is refused and the reaper returns. Two type
        checks refuse it, the lstat before the open and the descriptor's
        after it, and either alone does: RED WHEN both are dropped (the line
        goes into the FIFO and the folder is deleted), or when the writer
        records nothing once the FIFO is gone. The arm below pins the
        descriptor's check alone. The open's O_NONBLOCK is not pinned: on
        Linux an O_RDWR open of a FIFO does not block, so its absence cannot
        hang this arm; the bounded wait keeps a platform where it would block
        from hanging the run."""
        project, slug_dir = world
        fifo = slug_dir / LEDGER
        os.mkfifo(fifo)
        entry = _session(slug_dir, project)
        errors = []

        def reap():
            try:
                _reap(slug_dir)
            except BaseException as exc:  # surfaced by the assertion below
                errors.append(exc)

        reaper = threading.Thread(target=reap, daemon=True)
        reaper.start()
        reaper.join(timeout=10)
        hung = reaper.is_alive()
        if hung:
            # Open the read end so the blocked writer's open returns and the
            # thread ends instead of outliving the test.
            release = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
            try:
                reaper.join(timeout=10)
            finally:
                os.close(release)
        assert not hung, "the reaper blocked on a FIFO ledger for 10 s"
        assert errors == []
        assert entry.exists(), "a folder whose line could not be written was deleted"
        (slug_dir / LEDGER).unlink()
        _with_control(slug_dir, project)
        _reap(slug_dir)
        assert not entry.exists()
        assert SID in _ids(slug_dir) and GOOD in _ids(slug_dir), _ids(slug_dir)

    def test_a_fifo_planted_after_the_lstat_is_refused_by_the_descriptor(self, world, monkeypatch):
        """The FIFO appears between the lstat and the open: the lstat is
        answered as a regular file, so only the check on the opened
        descriptor can refuse it. RED WHEN that check is dropped."""
        import session_end

        project, slug_dir = world
        fifo = slug_dir / LEDGER
        os.mkfifo(fifo)
        _session(slug_dir, project)
        import stat

        real_lstat = os.lstat
        planted = real_lstat(fifo)
        # The FIFO's own identity with a regular file's type, so the check
        # after the lock that the path still names the open file passes.
        regular = os.stat_result((stat.S_IFREG | 0o600, *tuple(planted)[1:]))

        def lstat(path, *args, **kwargs):
            return regular if str(path) == str(fifo) else real_lstat(path, *args, **kwargs)

        # session_end.os is the process-wide os module: every lstat in the
        # process goes through this stand-in, which changes only the FIFO's.
        monkeypatch.setattr(session_end.os, "lstat", lstat)
        faults = []
        assert session_end._append_ledger_line(slug_dir, "{}\n", True, faults) is False
        # It will not clear on its own, so it is a fault, not a held lock.
        assert faults == ["it is not a regular file"], faults


def _start_source(entry: Path, source) -> None:
    """Rewrite `entry`'s journal so its first event is a `session_start`
    carrying `source` (None: the field is absent)."""
    event = {"v": 1, "type": "session_start", "ts": STARTED}
    if source is not None:
        event["source"] = source
    (entry / "session-journal.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
    _age(entry)


class TestOnlyAFirstStartDatesTheSession:
    @pytest.mark.parametrize("source", ["resume", "compact", "unknown", "prompt", "later-kind"])
    def test_a_journal_that_begins_after_the_start_dates_nothing(self, world, source):
        """A journal whose first event is a resume or a compaction began after
        the session did, so its time would read as newer than the session
        is. RED WHEN such a first event dates the session: the record or the
        ledger line carries a started_at."""
        project, slug_dir = world
        _with_control(slug_dir, project)
        entry = _session(slug_dir, project)
        _start_source(entry, source)
        record = pact_context.read_session_record(entry)
        assert record is not None and "started_at" not in record, record
        _reap(slug_dir)
        lines = {line["session_id"]: line for line in _lines(slug_dir)}
        assert lines[SID] == {"session_id": SID, "project_dir": str(project)}, lines
        assert lines[GOOD]["started_at"] == STARTED, lines

    @pytest.mark.parametrize("source", ["startup", "clear", "fork", None])
    def test_control_a_first_start_dates_the_session(self, world, source):
        """startup, clear and fork each begin a session id; a start with no
        source is one written before the field existed."""
        project, slug_dir = world
        entry = _session(slug_dir, project)
        _start_source(entry, source)
        assert pact_context.read_session_record(entry)["started_at"] == STARTED
        _reap(slug_dir)
        assert _lines(slug_dir)[0]["started_at"] == STARTED


class TestTheFaultRecordFollowsWhatWasWritten:
    """The fault record SessionStart shows is removed only by a line that was
    written, the one thing a sweep does that shows the ledger writable."""

    @staticmethod
    def _fault(slug_dir: Path) -> Path:
        record = pact_context.prune_ledger_fault_path(slug_dir.parent, slug_dir.name)
        record.write_text("kept\n", encoding="utf-8")
        return record

    def test_a_folder_with_no_evidence_line_leaves_the_record(self, world):
        """RED WHEN a folder removed with no line to write counts as a line
        that landed."""
        project, slug_dir = world
        entry = _session(slug_dir, project)
        (entry / "pact-session-context.json").write_text("{not json", encoding="utf-8")
        _age(entry)
        record = self._fault(slug_dir)
        _reap(slug_dir)
        assert not entry.exists() and _lines(slug_dir) == []
        assert record.read_text(encoding="utf-8") == "kept\n"

    def test_a_line_the_ledger_already_holds_leaves_the_record(self, world):
        """RED WHEN a line skipped as already recorded counts as a write."""
        project, slug_dir = world
        entry = _session(slug_dir, project)
        line = session_end._pruned_session_line(entry)
        (slug_dir / LEDGER).write_text(line, encoding="utf-8")
        record = self._fault(slug_dir)
        _reap(slug_dir)
        assert not entry.exists() and _ids(slug_dir) == [SID]
        assert record.read_text(encoding="utf-8") == "kept\n"

    def test_control_a_written_line_removes_the_record(self, world):
        project, slug_dir = world
        entry = _session(slug_dir, project)
        record = self._fault(slug_dir)
        _reap(slug_dir)
        assert not entry.exists() and _ids(slug_dir) == [SID]
        assert not record.exists()


class TestTheLineIsOnDiskBeforeTheFolderGoes:
    @staticmethod
    def _watch(monkeypatch, fail: bool = False) -> list:
        """Record each fsync (by the inode flushed) and each rmtree, in order.
        `fail` makes every fsync raise EIO."""
        import errno
        import shutil

        events = []
        real_fsync = os.fsync

        def fsync(fd):
            events.append(("fsync", os.fstat(fd).st_ino))
            if fail:
                raise OSError(errno.EIO, "Input/output error")
            return real_fsync(fd)

        class _Watched:
            def __getattr__(self, name):
                return getattr(shutil, name)

            @staticmethod
            def rmtree(*args, **kwargs):
                events.append("rmtree")
                return shutil.rmtree(*args, **kwargs)

        monkeypatch.setattr(session_end.os, "fsync", fsync)
        monkeypatch.setattr(session_end, "shutil", _Watched())
        return events

    def test_the_line_is_flushed_before_the_folder_is_removed(self, world, monkeypatch):
        """RED WHEN the folder is removed while its line is still only in the
        page cache, so a crash loses both."""
        project, slug_dir = world
        entry = _session(slug_dir, project)
        events = self._watch(monkeypatch)
        (slug_dir / LEDGER).write_text("")
        _reap(slug_dir)
        assert not entry.exists()
        assert events == [("fsync", (slug_dir / LEDGER).stat().st_ino), "rmtree"], events

    def test_a_new_ledgers_folder_entry_is_flushed_before_the_folder_is_removed(self, world, monkeypatch):
        """RED WHEN the first reap in a slug removes the folder while the new
        ledger's directory entry is still only in the page cache, so a crash
        loses the ledger file together with the folder it records."""
        project, slug_dir = world
        entry = _session(slug_dir, project)
        assert not (slug_dir / LEDGER).exists()  # control: this reap creates it
        events = self._watch(monkeypatch)
        _reap(slug_dir)
        assert not entry.exists()
        assert events == [
            ("fsync", (slug_dir / LEDGER).stat().st_ino), ("fsync", slug_dir.stat().st_ino), "rmtree",
        ], events

    def test_a_line_that_cannot_be_flushed_keeps_the_folder(self, world, monkeypatch):
        """RED WHEN a failed flush still removes the folder, or leaves the
        unflushed line behind."""
        project, slug_dir = world
        entry = _session(slug_dir, project)
        events = self._watch(monkeypatch, fail=True)
        _reap(slug_dir)
        assert entry.exists() and "rmtree" not in events, events
        assert _lines(slug_dir) == []


class TestTheContextFileGainsNoField:
    def test_the_context_records_exactly_its_existing_fields(self, tmp_path):
        """Catches an inode capture creeping back into every session's context.
        The evidence rule needs only `started_at`, which the context already
        records. RED WHEN build_context_cache adds a field."""
        project = tmp_path / "proj"
        project.mkdir()
        _target, context = pact_context.build_context_cache("session-x", SID, str(project))
        assert set(context) == {
            "team_name", "session_id", "project_dir", "plugin_root",
            "started_at", "process_key", "harness", "lead_address",
        }


class TestOneLedgerName:
    def test_the_writer_and_the_reader_name_the_ledger_through_the_constant(self):
        """Catches two spellings of one file name. RED WHEN session_end,
        session_init or the memory store's reader spells the name as a
        literal."""
        hooks = Path(session_end.__file__).parent
        scripts = hooks.parent / "skills" / "pact-memory" / "scripts"
        for source in (hooks / "session_end.py", hooks / "session_init.py", scripts / "memory_api.py"):
            text = source.read_text(encoding="utf-8")
            assert "PRUNE_LEDGER_NAME" in text, f"{source.name} does not use the constant"
            for quote in ('"', "'"):
                literal = quote + LEDGER + quote
                assert literal not in text, f"{source.name} spells the ledger name literally"


class TestEndToEndOverTheRealSeam:
    def test_session_init_context_then_reap_writes_its_start_time(self):
        """The writer and the reaper meet only through a file under the config
        root, so this runs both for real over the per-test sandbox root:
        build_context_cache + persist_context write the context, the real
        cleanup_old_sessions reaps it, and the ledger line carries the
        context's own started_at, set an hour before the journal's first
        event so the record's start is the earlier one. RED WHEN the reaper
        stops recording, the line drops the start time, or the reader takes
        the journal's time over an earlier recorded start."""
        root = get_claude_config_dir()
        project = root.parent / "work" / "proj"
        project.mkdir(parents=True)
        from datetime import datetime, timedelta, timezone

        from shared.session_journal import append_event, make_event

        target, context = pact_context.build_context_cache("session-x", SID, str(project))
        context["started_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        target.parent.mkdir(parents=True, exist_ok=True)
        assert pact_context.persist_context(target, context)
        entry = target.parent
        assert append_event(
            make_event("session_start", session_id=SID, project_dir=str(project)),
            session_dir=str(entry),
        )
        first = json.loads((entry / "session-journal.jsonl").read_text().splitlines()[0])["ts"]
        # control: the recorded start is the earlier of the two
        assert datetime.fromisoformat(context["started_at"]) < datetime.fromisoformat(first)
        _age(entry)
        session_end.cleanup_old_sessions(pact_context.project_slug(str(project)), OTHER)
        assert not entry.exists()
        assert _lines(entry.parent) == [{
            "session_id": SID,
            "project_dir": str(project),
            "started_at": context["started_at"],
        }]


class TestAHeldLedgerLockIsWaitedOnOnce:
    def test_a_held_lock_costs_one_wait_and_keeps_every_folder(
        self, tmp_path, monkeypatch
    ):
        """RED WHEN each folder waits out the held lock again, so a contended
        ledger stalls SessionEnd about a second per folder, or when a folder
        whose line could not be written is deleted, losing its evidence. After
        the one wait, each later line gets one attempt without waiting."""
        import fcntl

        slug_dir = tmp_path / "slug"
        project = tmp_path / "proj"
        project.mkdir()
        entries = [
            _session(slug_dir, project, session_id=f"{i:08d}-1111-2222-3333-444444444444")
            for i in range(5)
        ]
        ledger = slug_dir / LEDGER
        ledger.write_bytes(b"")
        waits = []
        real_lock = session_end._lock_ledger_bounded

        def counted(fd, wait=True):
            waits.append(wait)
            return real_lock(fd, wait)

        monkeypatch.setattr(session_end, "_lock_ledger_bounded", counted)
        holder = os.open(ledger, os.O_RDWR)
        fcntl.flock(holder, fcntl.LOCK_EX)
        # The retry's pauses are counted, not slept: a clock on a loaded
        # machine says nothing about how many waits the sweep made.
        pauses = []
        monkeypatch.setattr(session_end.time, "sleep", pauses.append)
        try:
            _reap(slug_dir)
        finally:
            os.close(holder)
        assert waits == [True, False, False, False, False], waits
        assert len(pauses) == session_end._LEDGER_LOCK_ATTEMPTS - 1, pauses
        assert all(entry.exists() for entry in entries)
        assert _lines(slug_dir) == []
        # The next sweep, with the lock free, records and removes them.
        _reap(slug_dir)
        assert not any(entry.exists() for entry in entries)
        assert len(_lines(slug_dir)) == 5

    def test_control_a_free_lock_records_every_folder(self, tmp_path):
        slug_dir = tmp_path / "slug"
        project = tmp_path / "proj"
        project.mkdir()
        ids = [f"{i:08d}-1111-2222-3333-444444444444" for i in range(5)]
        for session_id in ids:
            _session(slug_dir, project, session_id=session_id)
        _reap(slug_dir)
        assert sorted(_ids(slug_dir)) == ids

    def test_a_lock_freed_mid_sweep_records_the_later_folders(
        self, tmp_path, monkeypatch
    ):
        """RED WHEN the sweep gives up on the ledger after its one wait, so a
        lock released mid-sweep loses every later line."""
        import fcntl

        slug_dir = tmp_path / "slug"
        project = tmp_path / "proj"
        project.mkdir()
        ids = [f"{i:08d}-1111-2222-3333-444444444444" for i in range(5)]
        for session_id in ids:
            _session(slug_dir, project, session_id=session_id)
        ledger = slug_dir / LEDGER
        ledger.write_bytes(b"")
        holder = [os.open(ledger, os.O_RDWR)]
        fcntl.flock(holder[0], fcntl.LOCK_EX)
        waits = []
        real_lock = session_end._lock_ledger_bounded

        def release_after_first_wait(fd, wait=True):
            waits.append(wait)
            taken = real_lock(fd, wait)
            if holder:
                os.close(holder.pop())
            return taken

        monkeypatch.setattr(session_end, "_lock_ledger_bounded", release_after_first_wait)
        pauses = []
        monkeypatch.setattr(session_end.time, "sleep", pauses.append)
        try:
            _reap(slug_dir)
        finally:
            for fd in holder:
                os.close(fd)
        assert waits == [True, False, False, False, False], waits
        assert len(pauses) == session_end._LEDGER_LOCK_ATTEMPTS - 1, pauses
        assert len(_ids(slug_dir)) == 4 and set(_ids(slug_dir)) < set(ids), _ids(slug_dir)


def test_a_failed_write_keeps_the_folder_and_writes_no_line(tmp_path, monkeypatch):
    """A write that fails after the lock is taken (ENOSPC, EIO) leaves no line,
    so the folder is kept for a later sweep, which records and removes it.
    RED WHEN the write failure answers True and the folder is deleted with
    its evidence lost."""
    import errno

    slug_dir = tmp_path / "slug"
    project = tmp_path / "proj"
    project.mkdir()
    entry = _session(slug_dir, project)
    real = session_end._write_all

    def full_disk(fd, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(session_end, "_write_all", full_disk)
    _reap(slug_dir)
    assert entry.exists(), "a folder whose line could not be written was deleted"
    assert _lines(slug_dir) == []
    monkeypatch.setattr(session_end, "_write_all", real)
    _reap(slug_dir)
    assert not entry.exists()
    assert len(_lines(slug_dir)) == 1


def test_a_stop_after_the_ledger_is_closed_is_not_lost(tmp_path, monkeypatch):
    """The lock stays held, so the ledger is closed, and a stop arrives right after.
    RED WHEN the cleanup closes the descriptor again: that OSError replaces the stop."""
    monkeypatch.setattr(session_end, "_lock_ledger_bounded", lambda fd, wait: False)
    real_close, closed = os.close, []

    def close_then_stop(fd):
        real_close(fd)
        closed.append(fd)
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(session_end.os, "close", close_then_stop)
        with pytest.raises(KeyboardInterrupt):
            session_end._open_locked_ledger(tmp_path / LEDGER)
    assert len(closed) == 1


# The exact-text pins this module keeps, each with why a behaviour check
# cannot stand in for it (`fixtures.code_readers.source_text_pins` lists the
# functions that look a literal up in Python source).
_KEPT_TEXT_PINS = {
    "TestOneLedgerName.test_the_writer_and_the_reader_name_the_ledger_through_the_constant": (
        "the hooks and the memory store's reader cannot import one another's module at test time "
        "to compare a value, and the defect is a second spelling of the file name: only the source "
        "shows a literal that happens to equal the constant today"
    ),
}


def test_each_kept_text_pin_names_a_pin_here():
    """Every function here that pins Python source text is in
    `_KEPT_TEXT_PINS` with a reason, and every function listed there still
    pins it."""
    from fixtures.code_readers import kept_pin_mismatch

    assert kept_pin_mismatch(sys.modules[__name__], _KEPT_TEXT_PINS) == {"unlisted": [], "stale": []}
