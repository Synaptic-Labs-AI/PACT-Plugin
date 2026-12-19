"""
Location: pact-plugin/tests/test_git_unanswered_note.py
Summary: In a hook process, after one timeout in a directory `run_git`
         answers the later questions about that directory with None without
         launching git; a question about another directory, or with a longer
         wait, still launches.
Used by: pytest. Fake `subprocess.run` only: no real git launch and no wait.
"""

from __future__ import annotations

import subprocess

import pytest

from shared import git_helpers


@pytest.fixture(autouse=True)
def _note_on(monkeypatch):
    """Turn the note on as it is in a hook process, and empty it before and
    after the test: it is module state, so one test's directories must not
    reach the next."""
    monkeypatch.setattr(git_helpers, "_hook_process", lambda: True)
    git_helpers._UNANSWERED.clear()
    yield
    git_helpers._UNANSWERED.clear()


def _git_never_answers(monkeypatch):
    """Every git launch raises TimeoutExpired; any other command runs for
    real. Returns the list of argv launched."""
    real_run = subprocess.run
    launched: list = []

    def run(command, *args, **kwargs):
        if list(command[:1]) == ["git"]:
            launched.append(list(command))
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 5))
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    return launched


def test_after_a_timeout_one_launch_per_directory_and_a_longer_wait_still_launches(
        tmp_path, monkeypatch):
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    monkeypatch.chdir(here)
    launched = _git_never_answers(monkeypatch)

    assert git_helpers.run_git(["rev-parse", "--git-dir"]) is None
    assert len(launched) == 1  # the first question about this directory launches

    for question in (["rev-parse", "--git-common-dir"],
                     ["-C", str(here), "rev-parse", "--show-toplevel"]):
        assert git_helpers.run_git(question) is None
    assert len(launched) == 1, launched  # later questions about it do not

    assert git_helpers.run_git(["-C", str(there), "rev-parse", "--git-dir"]) is None
    assert len(launched) == 2, launched  # another directory is asked on its own
    assert git_helpers.run_git(["-C", str(there), "rev-parse", "--git-dir"]) is None
    assert git_helpers.run_git(["rev-parse", "--git-dir"]) is None
    assert len(launched) == 2, launched  # and neither is asked twice

    assert git_helpers.run_git(["rev-parse", "--git-dir"], timeout=30) is None
    assert len(launched) == 3, launched  # a longer wait is asked
