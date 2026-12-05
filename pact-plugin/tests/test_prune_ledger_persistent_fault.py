"""
Location: pact-plugin/tests/test_prune_ledger_persistent_fault.py
Summary: A prune ledger that cannot be written for a reason that will not
clear on its own (a read-only ledger, a ledger that is no regular file, a
slug folder that cannot be written) is reported once per sweep on stderr,
and the folders stay; a held lock is not reported, since it clears.
Used by: the test suite; no production code imports it.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
import session_end
import shared.pact_context as pact_context

LEDGER = pact_context.PRUNE_LEDGER_NAME
OTHER = "bbbbbbbb-1111-2222-3333-444444444444"
IDS = ["aaaaaaaa-1111-2222-3333-44444444444%d" % i for i in range(2)]
STARTED = "2026-09-06T10:00:00.000000+00:00"
WARNING = "Hook warning (session_end prune ledger)"


def _session(slug_dir: Path, project: Path, session_id: str) -> Path:
    entry = slug_dir / session_id
    entry.mkdir(parents=True)
    (entry / "session-journal.jsonl").write_text(
        json.dumps({"v": 1, "type": "session_start", "ts": STARTED}) + "\n", encoding="utf-8",
    )
    (entry / "pact-session-context.json").write_text(json.dumps({
        "session_id": session_id, "project_dir": str(project), "started_at": STARTED,
    }), encoding="utf-8")
    old = time.time() - 40 * 86400
    for child in [entry, *entry.rglob("*")]:
        os.utime(child, (old, old), follow_symlinks=False)
    return entry


@pytest.fixture
def slug(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    slug_dir = tmp_path / "slug"
    entries = [_session(slug_dir, project, sid) for sid in IDS]
    return slug_dir, entries


def _reap(slug_dir):
    session_end._reap_slug_dir(slug_dir, OTHER, max_age_days=30, paused_max_age_days=180)


def _warnings(capsys):
    return [line for line in capsys.readouterr().err.splitlines() if WARNING in line]


@pytest.mark.requires_non_root
def test_a_read_only_ledger_is_reported_once(slug, capsys):
    """RED WHEN an open the OS refuses keeps every folder with no signal."""
    slug_dir, entries = slug
    ledger = slug_dir / LEDGER
    ledger.write_text("", encoding="utf-8")
    ledger.chmod(0o444)
    _reap(slug_dir)
    assert all(entry.exists() for entry in entries)
    warned = _warnings(capsys)
    assert len(warned) == 1, warned
    assert os.strerror(13) in warned[0] and LEDGER in warned[0], warned


def test_a_ledger_that_is_no_regular_file_is_reported_once(slug, capsys):
    slug_dir, entries = slug
    (slug_dir / LEDGER).mkdir()
    _reap(slug_dir)
    assert all(entry.exists() for entry in entries)
    warned = _warnings(capsys)
    assert len(warned) == 1 and "not a regular file" in warned[0], warned


@pytest.mark.requires_non_root
def test_an_unwritable_slug_folder_is_reported_once(slug, capsys):
    slug_dir, entries = slug
    slug_dir.chmod(0o555)
    try:
        _reap(slug_dir)
    finally:
        slug_dir.chmod(0o755)
    assert all(entry.exists() for entry in entries)
    assert len(_warnings(capsys)) == 1


def test_a_write_the_disk_refuses_is_reported_once(slug, capsys, monkeypatch):
    """A full disk keeps the folders that would free space: say so. RED WHEN
    a failed write keeps every folder with no signal."""
    import errno

    slug_dir, entries = slug

    def full_disk(fd, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(session_end, "_write_all", full_disk)
    _reap(slug_dir)
    assert all(entry.exists() for entry in entries)
    warned = _warnings(capsys)
    assert len(warned) == 1 and os.strerror(errno.ENOSPC) in warned[0], warned


def test_a_held_lock_is_not_reported(slug, capsys, monkeypatch):
    """A lock another session end holds clears on its own: the folders stay
    and nothing is printed. RED WHEN a held lock is reported."""
    slug_dir, entries = slug
    ledger = slug_dir / LEDGER
    ledger.write_text("", encoding="utf-8")
    monkeypatch.setattr(session_end, "_lock_ledger_bounded", lambda fd, wait: False)
    _reap(slug_dir)
    assert all(entry.exists() for entry in entries)
    assert _warnings(capsys) == []


def test_control_a_writable_ledger_reaps_silently(slug, capsys):
    slug_dir, entries = slug
    _reap(slug_dir)
    assert not any(entry.exists() for entry in entries)
    assert _warnings(capsys) == []
    assert len((slug_dir / LEDGER).read_text(encoding="utf-8").splitlines()) == 2


def test_a_fault_is_recorded_for_session_start_and_cleared_once_fixed(slug, tmp_path, monkeypatch):
    """The fault lands where SessionStart reads it, with the cause and how to
    clear it; once the ledger is fixed, the next sweep reaps and removes the
    record, and no notice follows. A sweep that tries no line leaves the
    record. RED WHEN the only signal is SessionEnd's stderr, or the record
    outlives the fault."""
    import session_init

    slug_dir, entries = slug
    (slug_dir / LEDGER).mkdir()
    _reap(slug_dir)
    assert all(entry.exists() for entry in entries)
    assert pact_context.read_prune_ledger_fault(tmp_path, "slug") == "it is not a regular file"
    monkeypatch.setattr(session_init, "get_claude_config_dir", lambda: tmp_path / "config")
    root = tmp_path / "config" / "pact-sessions"
    root.mkdir(parents=True)
    os.replace(pact_context.prune_ledger_fault_path(tmp_path, "slug"),
               pact_context.prune_ledger_fault_path(root, "proj"))
    notice = session_init._prune_ledger_fault_notice(str(tmp_path / "proj"))
    assert notice and "not a regular file" in notice and "To clear it" in notice, notice
    assert str(root / "proj" / LEDGER) in notice, notice
    os.replace(pact_context.prune_ledger_fault_path(root, "proj"),
               pact_context.prune_ledger_fault_path(tmp_path, "slug"))

    (slug_dir / LEDGER).rmdir()
    _reap(slug_dir)
    assert not any(entry.exists() for entry in entries)
    assert not pact_context.prune_ledger_fault_path(tmp_path, "slug").exists()
    pact_context.prune_ledger_fault_path(tmp_path, "slug").write_text("kept\n", encoding="utf-8")
    _reap(slug_dir)  # nothing left to reap: the record is left as it is
    assert pact_context.read_prune_ledger_fault(tmp_path, "slug") == "kept"


def test_control_no_record_gives_no_notice(tmp_path, monkeypatch):
    import session_init

    monkeypatch.setattr(session_init, "get_claude_config_dir", lambda: tmp_path)
    assert session_init._prune_ledger_fault_notice(str(tmp_path / "proj")) is None


def _start(monkeypatch, project):
    """Run session_init's main for a fresh start in `project`; its
    systemMessage."""
    import io
    from unittest.mock import patch

    import session_init

    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    monkeypatch.chdir(project)
    stdin = json.dumps({"session_id": OTHER, "source": "startup", "agent_type": "PACT:pact-orchestrator"})
    with patch("sys.stdin", io.StringIO(stdin)), patch("sys.stdout", new_callable=io.StringIO) as out:
        with pytest.raises(SystemExit) as exit_info:
            session_init.main()
    assert exit_info.value.code == 0
    return json.loads(out.getvalue()).get("systemMessage", "")


def test_a_recorded_fault_reaches_a_real_session_start(tmp_path, monkeypatch):
    """End to end: a real sweep over a ledger that is no regular file records
    the fault, and a fresh session start's systemMessage carries the ledger's
    path and how to clear it. Control: the same start with no fault says
    nothing of the ledger. RED WHEN session_init stops appending the notice."""
    config = tmp_path / "config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    project = tmp_path / "proj"
    project.mkdir()
    slug_dir = config / "pact-sessions" / pact_context.project_slug(str(project))
    entries = [_session(slug_dir, project, sid) for sid in IDS]
    ledger = slug_dir / LEDGER

    clean = _start(monkeypatch, project)
    assert "prune ledger" not in clean, clean

    ledger.mkdir()
    _reap(slug_dir)
    assert all(entry.exists() for entry in entries)
    message = _start(monkeypatch, project)
    assert str(ledger) in message, message
    assert "not a regular file" in message and "To clear it" in message, message
