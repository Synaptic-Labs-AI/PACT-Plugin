"""
Location: pact-plugin/tests/test_prune_ledger_append_integrity.py
Summary: The prune ledger stays one whole JSON line per pruned session: an
append after a tail with no newline starts on its own line, and a session
folder that could not be removed is not recorded again at every session end.
The real session_end hook runs as a child process.
Used by: the test suite; no production code imports it.
"""

from __future__ import annotations

import json
from helpers import CHILD_PYTHON
import os
import subprocess
import time
from pathlib import Path

import pytest
import shared.pact_context as pact_context

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "session_end.py"
LEDGER = pact_context.PRUNE_LEDGER_NAME
CURRENT = "bbbbbbbb-1111-2222-3333-444444444444"
IDS = ["aaaaaaaa-1111-2222-3333-44444444444%d" % i for i in range(2)]
STARTED = "2026-09-06T10:00:00.000000+00:00"


def _old_session(slug_dir: Path, project: Path, session_id: str) -> Path:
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
def ended(tmp_path):
    """(slug_dir, entries, end): two session folders past their age, and
    `end()`, which runs a real session end for the project."""
    config = tmp_path / "config"
    project = tmp_path / "proj"
    project.mkdir()
    slug_dir = config / "pact-sessions" / pact_context.project_slug(str(project))
    entries = [_old_session(slug_dir, project, sid) for sid in IDS]
    # The hook takes the ending session's id from that session's own record.
    current = slug_dir / CURRENT
    current.mkdir()
    (current / "pact-session-context.json").write_text(json.dumps({
        "session_id": CURRENT, "project_dir": str(project), "team_name": "",
    }), encoding="utf-8")

    def end() -> None:
        env = dict(os.environ)
        env.update(
            CLAUDE_CONFIG_DIR=str(config),
            CLAUDE_PROJECT_DIR=str(project),
            HOME=str(tmp_path),
        )
        done = subprocess.run(
            [CHILD_PYTHON, str(HOOK)],
            input=json.dumps({"session_id": CURRENT}),
            capture_output=True, text=True, timeout=60, env=env, cwd=str(project),
        )
        assert done.returncode == 0, done.stderr

    return slug_dir, entries, end


def _recorded_ids(ledger: Path) -> list:
    """The session id of every ledger line that parses, in order."""
    ids = []
    for line in ledger.read_text(encoding="utf-8").splitlines():
        try:
            ids.append(json.loads(line)["session_id"])
        except (ValueError, KeyError, TypeError):
            continue
    return ids


def test_control_a_real_session_end_records_and_removes(ended):
    slug_dir, entries, end = ended
    end()
    assert not any(entry.exists() for entry in entries)
    assert sorted(_recorded_ids(slug_dir / LEDGER)) == IDS


def test_a_tail_with_no_newline_does_not_swallow_the_next_line(ended):
    """RED WHEN the first line appended after a torn record joins onto it, so
    the folder is removed with its evidence unreadable."""
    slug_dir, entries, end = ended
    ledger = slug_dir / LEDGER
    ledger.write_text('{"session_id": "whole"}\n{"session_id": "to', encoding="utf-8")
    end()
    assert not any(entry.exists() for entry in entries)
    assert sorted(_recorded_ids(ledger)) == sorted(["whole", *IDS])
    assert ledger.read_text(encoding="utf-8").endswith("\n")


@pytest.mark.requires_non_root
def test_a_folder_that_cannot_be_removed_is_recorded_once(ended):
    """RED WHEN each session end appends the same line again for a folder
    whose removal failed, pushing other lines out of the reader's window."""
    slug_dir, entries, end = ended
    for entry in entries:
        entry.chmod(0o555)
    try:
        for _ in range(3):
            end()
        assert all(entry.exists() for entry in entries), "control: removal fails"
        assert sorted(_recorded_ids(slug_dir / LEDGER)) == IDS
    finally:
        for entry in entries:
            entry.chmod(0o755)
    end()
    assert not any(entry.exists() for entry in entries)
    assert sorted(_recorded_ids(slug_dir / LEDGER)) == IDS
