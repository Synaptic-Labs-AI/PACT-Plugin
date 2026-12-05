"""
Location: pact-plugin/tests/test_prune_ledger_stale_fault_notice.py
Summary: SessionStart shows the recorded prune-ledger fault only while the
ledger still cannot be written. Once the path is fixed the notice stops at the
next session start and the stale record is removed, without waiting for a
session end to land a line. The real session_init hook runs as a child process.
Used by: the test suite; no production code imports it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import shared.pact_context as pact_context

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "session_init.py"
LEDGER = pact_context.PRUNE_LEDGER_NAME
SESSION = "bbbbbbbb-1111-2222-3333-444444444444"
CAUSE = "it is not a regular file"


@pytest.fixture
def start(tmp_path):
    """(slug_dir, record, run): a project whose slug carries a fault record,
    and `run()`, which starts a real session and returns its systemMessage."""
    config = tmp_path / "config"
    project = tmp_path / "proj"
    project.mkdir()
    root = config / "pact-sessions"
    slug = pact_context.project_slug(str(project))
    slug_dir = root / slug
    slug_dir.mkdir(parents=True)
    record = pact_context.prune_ledger_fault_path(root, slug)
    record.write_text(CAUSE + "\n", encoding="utf-8")

    def run() -> str:
        env = dict(os.environ)
        env.update(
            CLAUDE_CONFIG_DIR=str(config),
            CLAUDE_PROJECT_DIR=str(project),
            HOME=str(tmp_path),
        )
        done = subprocess.run(
            [os.path.abspath(sys.executable), str(HOOK)],
            input=json.dumps({
                "session_id": SESSION,
                "source": "startup",
                "agent_type": "PACT:pact-orchestrator",
            }),
            capture_output=True, text=True, timeout=60, env=env, cwd=str(project),
        )
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout).get("systemMessage", "")

    return slug_dir, record, run


def test_a_fixed_ledger_stops_the_notice_and_drops_the_record(start):
    """RED WHEN the notice outlives the fault until a later session end
    happens to record a line."""
    slug_dir, record, run = start
    (slug_dir / LEDGER).mkdir()
    shown = run()
    assert str(slug_dir / LEDGER) in shown and CAUSE in shown, shown
    assert record.exists()

    (slug_dir / LEDGER).rmdir()
    assert "prune ledger" not in run()
    assert not record.exists()
    # The start itself creates its own session folder; the re-test adds nothing.
    assert os.listdir(slug_dir) == [SESSION]


def test_a_fixed_ledger_that_exists_is_left_as_it_was(start):
    slug_dir, record, run = start
    ledger = slug_dir / LEDGER
    ledger.write_text('{"session_id": "kept"}\n', encoding="utf-8")
    assert "prune ledger" not in run()
    assert not record.exists()
    assert ledger.read_text(encoding="utf-8") == '{"session_id": "kept"}\n'
    assert sorted(os.listdir(slug_dir)) == sorted([LEDGER, SESSION])


@pytest.mark.requires_non_root
def test_a_ledger_still_read_only_keeps_the_notice(start):
    slug_dir, record, run = start
    ledger = slug_dir / LEDGER
    ledger.write_text("", encoding="utf-8")
    ledger.chmod(0o444)
    assert CAUSE in run()
    assert record.exists()


@pytest.mark.requires_non_root
def test_a_slug_folder_still_unwritable_keeps_the_notice(start):
    slug_dir, record, run = start
    slug_dir.chmod(0o555)
    try:
        assert CAUSE in run()
    finally:
        slug_dir.chmod(0o755)
    assert record.exists()


def test_a_symlinked_ledger_keeps_the_notice(start, tmp_path):
    slug_dir, record, run = start
    target = tmp_path / "elsewhere"
    target.write_text("", encoding="utf-8")
    (slug_dir / LEDGER).symlink_to(target)
    assert CAUSE in run()
    assert record.exists()
