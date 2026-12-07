"""A git that ran out of time is asked again later in the same detection pass.

A timeout measures how long that asker waited, not what git answers
(`answered_once`), so no reader keeps it as the pass's answer: the next asker
runs git again. Catches a reader that turns the timeout into None and lets
the pass memo store that None, so every later question in the command
answers "no repository" or "no worktrees" though git would have answered.
The ownership question's single wait after a timeout is pinned separately
(tests/test_git_timeout_single_wait.py).
"""

from __future__ import annotations

import subprocess

import pytest
from fixtures.identity_git import assert_outside_repository, make_repo

from scripts import memory_api, project_identity


def _first_ask_times_out(monkeypatch):
    """Each distinct git command times out the first time it runs and runs
    for real after that. Returns the list of commands run."""
    real_run = subprocess.run
    ran: list = []

    def run(command, *args, **kwargs):
        key = tuple(command) if isinstance(command, (list, tuple)) else (command,)
        ran.append(key)
        if key[:1] == ("git",) and ran.count(key) == 1:
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 5))
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    return ran


READERS = {
    "common dir": lambda repo: memory_api.main_repo_common_dir(str(repo)),
    "git dir and top level": lambda repo: memory_api._git_dir_and_toplevel(str(repo)),
    "rev-parse --show-toplevel": lambda repo: memory_api._git_rev_parse(str(repo), "--show-toplevel"),
    "worktree listing": lambda repo: project_identity.listed_worktree_records(str(repo)),
    "git dir (control: never kept)": lambda repo: project_identity.git_dir_answer(str(repo)),
}


def _answered(value) -> bool:
    if isinstance(value, tuple):
        return all(part is not None for part in value)
    return isinstance(value, (str, list)) or hasattr(value, "is_absolute")


@pytest.mark.parametrize("reader", list(READERS))
def test_a_timed_out_question_is_asked_again_in_the_pass(tmp_path, monkeypatch, reader):
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj")
    ask = READERS[reader]
    ran = _first_ask_times_out(monkeypatch)
    with memory_api.detection_pass():
        first = ask(repo)
        asked_once = len(ran)
        second = ask(repo)
        asked_twice = len(ran)
        third = ask(repo)
    assert not _answered(first), first  # control: the first ask timed out
    assert asked_twice > asked_once, ran  # git ran again for the second asker
    assert _answered(second), second
    # A completed answer is still kept: the third asker runs no git.
    assert (len(ran), third) == (asked_twice, second), ran


def test_a_stuck_git_is_asked_again_once_per_pass(tmp_path, monkeypatch):
    """Every git call times out. The pass's first timed-out question is asked
    once more; after that a timeout is kept, so each question waits at most
    twice and the whole pass makes one extra call. RED WHEN every asker of a
    timed-out question runs git again, so a stuck git costs a wait per ask."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj")
    ran: list = []

    def run(command, *args, **kwargs):
        key = tuple(command) if isinstance(command, (list, tuple)) else (command,)
        if key[:1] == ("git",):
            ran.append(key)
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 5))
        return subprocess.run.__wrapped__(command, *args, **kwargs)

    run.__wrapped__ = subprocess.run
    monkeypatch.setattr(subprocess, "run", run)
    with memory_api.detection_pass():
        for _ in range(3):
            for ask in READERS.values():
                ask(repo)
    assert ran, ran  # control: the readers asked git
    assert max(ran.count(key) for key in ran) <= 2, ran
    assert len(ran) <= len(set(ran)) + 1, ran


def test_a_timeout_under_a_kept_question_is_not_kept_either(tmp_path, monkeypatch):
    """A question whose answer is built from a timed-out one is not kept:
    the outer memo would otherwise hold the inner timeout's None."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj")
    ran = _first_ask_times_out(monkeypatch)
    outer = ("probe", str(repo))
    with memory_api.detection_pass():
        first = project_identity.detection_answer(outer, lambda: memory_api._git_rev_parse(str(repo), "--show-toplevel"))
        second = project_identity.detection_answer(outer, lambda: memory_api._git_rev_parse(str(repo), "--show-toplevel"))
    assert first is None, first  # control: the inner ask timed out
    assert second is not None, (second, ran)


def test_a_git_dir_timeout_under_a_kept_question_is_not_kept(tmp_path, monkeypatch):
    """`git_dir_answer` runs under the pass's kept identity question
    (`detect_id_for_root` reaches it through the submodule check), so its
    timeout must reach the enclosing ask too. RED WHEN `git_dir_answer`
    returns None on a timeout without noting it, and the outer memo keeps
    that None for the rest of the pass."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj")
    ran = _first_ask_times_out(monkeypatch)
    outer = ("probe git dir", str(repo))
    with memory_api.detection_pass():
        first = project_identity.detection_answer(outer, lambda: project_identity.git_dir_answer(str(repo)))
        second = project_identity.detection_answer(outer, lambda: project_identity.git_dir_answer(str(repo)))
    assert first is None, first  # control: the inner ask timed out
    assert second is not None, (second, ran)
