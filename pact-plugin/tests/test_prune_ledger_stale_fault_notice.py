"""
Location: pact-plugin/tests/test_prune_ledger_stale_fault_notice.py
Summary: SessionStart shows the recorded prune-ledger fault only while the
ledger still cannot be written. Once the path is fixed the notice stops at the
next session start and the stale record is removed, without waiting for a
session end to land a line. The real session_init hook runs as a child process.
The writability check also removes a trial file an earlier process left.
Used by: the test suite; no production code imports it.
"""

from __future__ import annotations

import errno
from helpers import CHILD_PYTHON
import json
import os
import subprocess
from pathlib import Path

import pytest
import shared.pact_context as pact_context

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "session_init.py"
LEDGER = pact_context.PRUNE_LEDGER_NAME
SESSION = "bbbbbbbb-1111-2222-3333-444444444444"
CAUSE = "it is not a regular file"


def _start_session(config: Path, project: Path, home: Path) -> str:
    """Start a real session in `project`; its systemMessage."""
    env = dict(os.environ)
    env.update(
        CLAUDE_CONFIG_DIR=str(config),
        CLAUDE_PROJECT_DIR=str(project),
        HOME=str(home),
    )
    done = subprocess.run(
        [CHILD_PYTHON, str(HOOK)],
        input=json.dumps({
            "session_id": SESSION,
            "source": "startup",
            "agent_type": "PACT:pact-orchestrator",
        }),
        capture_output=True, text=True, timeout=60, env=env, cwd=str(project),
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout).get("systemMessage", "")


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
        return _start_session(config, project, tmp_path)

    return slug_dir, record, run


def test_the_notice_reads_the_slug_the_reaper_sweeps(tmp_path):
    """The reaper sweeps the project's resolved name with its unsafe
    characters replaced, so that is where it records a fault. RED WHEN the
    notice looks the fault up under the name as it is spelled, and a project
    reached through a link whose real folder has a space never sees it."""
    config = tmp_path / "config"
    real = tmp_path / "my proj"
    real.mkdir()
    project = tmp_path / "link"
    project.symlink_to(real)
    root = config / "pact-sessions"
    swept = "my_proj"
    (root / swept).mkdir(parents=True)
    (root / swept / LEDGER).mkdir()  # the fault still stands
    pact_context.prune_ledger_fault_path(root, swept).write_text(CAUSE + "\n", encoding="utf-8")
    shown = _start_session(config, project, tmp_path)
    assert str(root / swept / LEDGER) in shown and CAUSE in shown, shown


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


def test_a_record_whose_slug_folder_is_gone_is_dropped_without_a_notice(tmp_path):
    """A slug folder that was deleted holds nothing to keep, so its record is
    stale. The record sits under the project's spelled name here, whose folder
    the start does not create (it creates the resolved name's). RED WHEN the
    user is told to make a path writable inside a folder that is gone."""
    config = tmp_path / "config"
    real = tmp_path / "real"
    real.mkdir()
    project = tmp_path / "link"
    project.symlink_to(real)
    root = config / "pact-sessions"
    root.mkdir(parents=True)
    record = pact_context.prune_ledger_fault_path(root, "link")
    record.write_text(CAUSE + "\n", encoding="utf-8")
    assert pact_context.prune_ledger_writable(root, "link") is True
    shown = _start_session(config, project, tmp_path)
    assert "prune ledger" not in shown, shown
    assert not record.exists()
    assert not (root / "link").exists()


def test_control_a_slug_folder_that_is_a_file_keeps_the_record(tmp_path):
    """Only a folder that is gone clears the record: a file in its place
    still blocks the ledger."""
    root = tmp_path / "pact-sessions"
    root.mkdir()
    (root / "slug").write_text("", encoding="utf-8")
    assert pact_context.prune_ledger_writable(root, "slug") is False


def test_a_trial_file_an_earlier_process_left_is_removed(tmp_path):
    """A process killed between writing its trial file and removing it leaves
    the file. The next check removes it. RED WHEN such files pile up in the
    slug folder, or the sweep takes a file that is not a stale trial: one
    written since this process loaded the module, a symlink, a folder, or a
    file of another name."""
    root = tmp_path / "pact-sessions"
    slug_dir = root / "slug"
    slug_dir.mkdir(parents=True)
    before = pact_context._LOADED_AT - 60
    prefix = pact_context._PRUNE_LEDGER_TRIAL_PREFIX
    stale = slug_dir / (prefix + "stale")
    stale.write_text("", encoding="utf-8")
    os.utime(stale, (before, before))
    live = slug_dir / (prefix + "live")
    live.write_text("", encoding="utf-8")
    after = pact_context._LOADED_AT + 60
    os.utime(live, (after, after))
    target = tmp_path / "target"
    target.write_text("kept", encoding="utf-8")
    os.utime(target, (before, before))
    link = slug_dir / (prefix + "link")
    link.symlink_to(target)
    os.utime(link, (before, before), follow_symlinks=False)
    folder = slug_dir / (prefix + "folder")
    folder.mkdir()
    os.utime(folder, (before, before))
    other = slug_dir / "prune-ledger-trial.other"
    other.write_text("", encoding="utf-8")
    os.utime(other, (before, before))

    assert pact_context.prune_ledger_writable(root, "slug") is True
    assert sorted(os.listdir(slug_dir)) == sorted([live.name, link.name, folder.name, other.name])
    assert target.read_text(encoding="utf-8") == "kept"


def test_a_trial_file_another_sweep_took_does_not_change_the_answer(tmp_path, monkeypatch):
    """A second process's sweep can remove this process's trial file between
    its write and its removal. RED WHEN the missing file turns a writable
    ledger's answer to False."""
    root = tmp_path / "pact-sessions"
    (root / "slug").mkdir(parents=True)
    real_close = os.close

    def close_and_take(fd):
        real_close(fd)
        for name in os.listdir(root / "slug"):
            os.unlink(root / "slug" / name)

    monkeypatch.setattr(pact_context.os, "close", close_and_take)
    assert pact_context.prune_ledger_writable(root, "slug") is True


@pytest.mark.parametrize("call", ["lstat", "unlink"])
def test_a_trial_file_the_sweep_cannot_read_or_remove_is_left(tmp_path, monkeypatch, call):
    """A stale trial file whose `lstat` or `unlink` fails with an error that
    is no permission error (an I/O error here) is left where it is, and the
    check still answers for the ledger. RED WHEN that error leaves the sweep,
    which turns a writable ledger's answer to False."""
    root = tmp_path / "pact-sessions"
    slug_dir = root / "slug"
    slug_dir.mkdir(parents=True)
    before = pact_context._LOADED_AT - 60
    stuck = slug_dir / (pact_context._PRUNE_LEDGER_TRIAL_PREFIX + "stuck")
    stuck.write_text("", encoding="utf-8")
    os.utime(stuck, (before, before))
    real = getattr(os, call)
    failed = []

    def failing(path, *args, **kwargs):
        if os.fspath(path) == str(stuck):
            failed.append(path)
            raise OSError(errno.EIO, "Input/output error", str(stuck))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(pact_context.os, call, failing)
    assert pact_context._drop_stale_trials(slug_dir) is None
    assert pact_context.prune_ledger_writable(root, "slug") is True
    monkeypatch.undo()
    assert len(failed) == 2  # control: each sweep met the error
    assert os.listdir(slug_dir) == [stuck.name]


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
