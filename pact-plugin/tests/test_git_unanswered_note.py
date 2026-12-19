"""
Location: pact-plugin/tests/test_git_unanswered_note.py
Summary: In a hook process, after one timeout in a directory `run_git`
         answers the later questions about that directory with None without
         launching git; a question about another directory, or with a longer
         wait, still launches. A refusal, a missing git and a timeout inside a
         `git_results_pass` record nothing, a command that starts with
         `--git-dir` is never skipped, and outside a hook process nothing is
         read or written. Two layouts also run the real `session_init.main()`
         here, and one census keeps the modules that run a hook in this
         process from ever arming the note.
Used by: pytest. A fake `subprocess.run` answers every git launch at once, so
         no arm waits; the child-process arms with a real wait and the arms of
         the guard itself are in tests/test_session_hooks_git_stall.py.
         Models: tests/test_git_timeout_not_kept.py (the fake) and
         tests/test_worktree_git_failure_skip.py (main() in-process). The
         pass rule itself is pinned by tests/test_git_helpers.py.

Counter-test, measured by a source-only revert of the fix commit (its one
production file restored from the parent commit, these tests left in place):
  this file alone (13 tests): 13 errors. The pre-fix helper has neither the
    note nor its guard, so every arm fails in its first fixture.
  with tests/test_session_hooks_git_stall.py in one session (34 tests):
    15 failed, 6 passed, 13 errors.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from fixtures import fake_git
from fixtures.project_dir import enable_record_discovery
from fixtures.role_frames import captured_lead_sessionstart_qualified
from shared import git_helpers

_TESTS = Path(__file__).resolve().parent


def _empty_note() -> None:
    """Forget every directory this process waited on git in."""
    git_helpers._UNANSWERED.clear()


@pytest.fixture(autouse=True)
def _a_note_an_earlier_test_left():
    """Runs first: the note as an earlier test would leave it behind."""
    git_helpers._UNANSWERED["an earlier test"] = 5
    yield
    assert not git_helpers._UNANSWERED, "this test left its note armed"


@pytest.fixture(autouse=True)
def _note_on(monkeypatch, _a_note_an_earlier_test_left):
    """Turn the note on as it is in a hook process, and empty it before and
    after the test: it is module state, so one test's directories must not
    reach the next."""
    monkeypatch.setattr(git_helpers, "_hook_process", lambda: True)
    _empty_note()
    yield
    _empty_note()


@pytest.fixture(autouse=True)
def _note_empty_at_start(_note_on):
    """Runs after `_note_on`: the note an earlier test left is gone."""
    assert not git_helpers._UNANSWERED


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


def _in(tmp_path, monkeypatch):
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    return here


def _asked_by_the_hooks(question, **options):
    """`run_git` as the session hooks ask their questions: a read that is
    once per pass (`project_scope._raw_rev_parse`)."""
    return git_helpers.run_git(question, once_per_pass=True, **options)


def test_after_a_timeout_one_launch_per_directory_and_a_longer_wait_still_launches(
        tmp_path, monkeypatch):
    """The in-process twin of the blocked start in the seam module."""
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    monkeypatch.chdir(here)
    launched = _git_never_answers(monkeypatch)

    assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None
    assert len(launched) == 1  # the first question about this directory launches

    for question in (["rev-parse", "--git-common-dir"],
                     ["-C", str(here), "rev-parse", "--show-toplevel"]):
        assert _asked_by_the_hooks(question) is None
    assert len(launched) == 1, launched  # later questions about it do not

    assert _asked_by_the_hooks(["-C", str(there), "rev-parse", "--git-dir"]) is None
    assert len(launched) == 2, launched  # another directory is asked on its own
    assert _asked_by_the_hooks(["-C", str(there), "rev-parse", "--git-dir"]) is None
    assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None
    assert len(launched) == 2, launched  # and neither is asked twice

    assert _asked_by_the_hooks(["rev-parse", "--git-dir"], timeout=30) is None
    assert len(launched) == 3, launched  # a longer wait is asked


def test_an_emptied_note_lets_the_next_question_launch(tmp_path, monkeypatch):
    """What each test of this module starts and ends with."""
    _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    assert git_helpers.run_git(["rev-parse", "--git-dir"]) is None
    assert git_helpers.run_git(["rev-parse", "--git-common-dir"]) is None
    assert len(launched) == 1, launched

    _empty_note()
    assert git_helpers.run_git(["rev-parse", "--git-common-dir"]) is None
    assert len(launched) == 2, launched


def test_a_command_that_starts_with_git_dir_is_never_skipped(tmp_path, monkeypatch):
    """Such a command names its own repository, so no directory is asked:
    neither answer is taken from the note, and neither wait is kept in it."""
    here = _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    assert git_helpers.run_git(["rev-parse", "--git-dir"]) is None
    repository = str(tmp_path / "repository")
    for named in (["--git-dir", repository, "config", "--get", "core.bare"],
                  [f"--git-dir={repository}", "config", "--get", "core.bare"]):
        assert git_helpers.run_git(named) is None
    assert len(launched) == 3, launched
    assert git_helpers._UNANSWERED == {os.path.realpath(here): 5}


def test_a_nonzero_exit_is_an_answer_and_never_a_reason_to_stop_asking(tmp_path, monkeypatch):
    _in(tmp_path, monkeypatch)
    launched: list = []
    refusal = subprocess.CompletedProcess(["git"], 128, "", "fatal: not a git repository")

    def run(command, *args, **kwargs):
        launched.append(list(command))
        return refusal

    monkeypatch.setattr(subprocess, "run", run)
    for question in (["rev-parse", "--git-dir"], ["rev-parse", "--git-common-dir"],
                     ["rev-parse", "--show-toplevel"]):
        assert git_helpers.run_git(question) is refusal
    assert len(launched) == 3, launched
    assert git_helpers._UNANSWERED == {}


def test_a_missing_git_is_not_a_reason_to_stop_asking(tmp_path, monkeypatch):
    _in(tmp_path, monkeypatch)
    launched: list = []

    def run(command, *args, **kwargs):
        launched.append(list(command))
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", run)
    for question in (["rev-parse", "--git-dir"], ["rev-parse", "--git-common-dir"],
                     ["rev-parse", "--show-toplevel"]):
        assert git_helpers.run_git(question) is None
    assert len(launched) == 3, launched
    assert git_helpers._UNANSWERED == {}


def test_inside_a_pass_the_reask_is_kept_and_nothing_is_recorded(tmp_path, monkeypatch):
    _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    with git_helpers.git_results_pass():
        assert git_helpers.run_git(["rev-parse", "--git-dir"], once_per_pass=True) is None
        assert git_helpers.run_git(["rev-parse", "--git-dir"], once_per_pass=True) is None
        assert git_helpers.run_git(["rev-parse", "--git-common-dir"]) is None
    assert len(launched) == 3, launched  # a pass keeps no timeout
    assert git_helpers._UNANSWERED == {}

    assert git_helpers.run_git(["rev-parse", "--git-dir"]) is None
    assert len(launched) == 4, launched  # outside the pass the question is asked again
    assert git_helpers.run_git(["rev-parse", "--git-common-dir"]) is None
    assert len(launched) == 4, launched  # and THAT wait is the first one kept


def test_the_note_is_not_read_inside_a_pass(tmp_path, monkeypatch):
    _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    assert git_helpers.run_git(["rev-parse", "--git-dir"]) is None
    with git_helpers.git_results_pass():
        assert git_helpers.run_git(["rev-parse", "--git-common-dir"]) is None
    assert len(launched) == 2, launched  # the pass asks although the directory is noted


def test_a_directory_that_will_not_resolve_is_asked_every_time(tmp_path, monkeypatch):
    """`_question` answers None for it: it is asked, never shared, and its
    wait is kept nowhere."""
    _in(tmp_path, monkeypatch)
    monkeypatch.setattr(git_helpers, "_question", lambda argv, text, env, cwd: None)
    launched = _git_never_answers(monkeypatch)
    for question in (["rev-parse", "--git-dir"], ["rev-parse", "--git-common-dir"]):
        assert git_helpers.run_git(question) is None
    assert len(launched) == 2, launched
    assert git_helpers._UNANSWERED == {}


def test_outside_a_hook_process_nothing_is_read_or_written(monkeypatch, tmp_path):
    """The control for every arm above: with the guard off a timeout is
    neither kept nor honoured."""
    monkeypatch.setattr(git_helpers, "_hook_process", lambda: False)
    _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    for question in (["rev-parse", "--git-dir"], ["rev-parse", "--git-common-dir"]):
        assert git_helpers.run_git(question) is None
    assert len(launched) == 2, launched
    assert git_helpers._UNANSWERED == {}


def _resume_in_process(world, monkeypatch, blocked):
    """The real `session_init.main()`, run in this process as a resume in
    `world.wt` with the note on. Git asked in a directory of `blocked` times
    out at once; every other command runs for real. Returns the hook's output
    and the git questions asked, each spelled with the world's labels."""
    import session_init

    asked = []
    real_run = subprocess.run

    def run(command, *args, **kwargs):
        if list(command[:1]) == ["git"]:
            asked.append(list(command))
            where = Path(command[2]) if command[1] == "-C" else Path.cwd()
            if where.resolve() in blocked:
                raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 5))
        return real_run(command, *args, **kwargs)

    frame = fake_git.frame(captured_lead_sessionstart_qualified, world.wt, source="resume")
    environment = dict(os.environ)
    try:
        monkeypatch.setattr(subprocess, "run", run)
        os.environ.update(
            HOME=str(world.home), CLAUDE_CONFIG_DIR=str(world.config),
            CLAUDE_PROJECT_DIR=str(world.wt), CLAUDE_PLUGIN_ROOT=str(fake_git.PLUGIN),
            CLAUDE_CODE_SESSION_ID=fake_git.SESSION_ID,
        )
        monkeypatch.chdir(world.wt)
        enable_record_discovery(monkeypatch, None)
        out = io.StringIO()
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(frame)))
        monkeypatch.setattr(sys, "stdout", out)
        with pytest.raises(SystemExit) as exit_info:
            session_init.main()
    finally:
        os.environ.clear()
        os.environ.update(environment)
    assert exit_info.value.code == 0
    return json.loads(out.getvalue()), [
        fake_git.spell([token for token in command if token != "-C"][1:], world.labels)
        for command in asked
    ]


def _world_with_a_record(tmp_path, linked):
    """A worktree world after a healthy session start in the worktree, which
    is what leaves the session's worktree record on disk."""
    world = fake_git.world(tmp_path, linked)
    started = fake_git.run_hook(
        "session_init", fake_git.frame(captured_lead_sessionstart_qualified, world.wt),
        fake_git.hook_env(world, world.wt), world.wt,
    )
    assert started.proc.returncode == 0, started.proc.stderr
    assert fake_git.record(world).is_file()
    return world


def test_s2a_a_resume_in_a_worktree_with_its_record_asks_each_directory_once(tmp_path, monkeypatch):
    """Git never answers: one wait for the worktree and one for the main
    checkout the record names, and the root stays unknown. A worktree WITHOUT
    its record asks only about itself, so a second launch is the proof that
    the record was read."""
    world = _world_with_a_record(tmp_path, "nested")
    out, asked = _resume_in_process(world, monkeypatch, {world.wt, world.project})
    assert asked == ["wt rev-parse --git-dir", "main rev-parse --show-toplevel"]
    assert "Project CLAUDE.md skipped: git could not answer" in out["systemMessage"]


def test_s2c_a_worktree_beside_its_main_checkout_blocked_only_there_stays_unknown(tmp_path, monkeypatch):
    """The control for the nested layout: git blocks in the worktree alone
    and answers in the main checkout, which does not contain the worktree, so
    no root is recovered."""
    world = _world_with_a_record(tmp_path, "beside")
    fake_git.block_worktree(world.wt)
    out, asked = _resume_in_process(world, monkeypatch, {world.wt})
    assert asked == ["wt rev-parse --git-dir", "main rev-parse --show-toplevel",
                     "main rev-parse --git-common-dir"]
    assert "Project CLAUDE.md skipped: git could not answer" in out["systemMessage"]


def test_a_worktree_without_its_record_is_asked_about_itself_only(tmp_path, monkeypatch):
    """The control for the two layouts above: with no record nothing names
    the main checkout, so the second launch of a recorded resume is the
    record's doing."""
    world = fake_git.world(tmp_path, "nested")
    out, asked = _resume_in_process(world, monkeypatch, {world.wt, world.project})
    assert asked == ["wt rev-parse --git-dir"]
    assert "Project CLAUDE.md skipped: git could not answer" in out["systemMessage"]


_HOOK_RUN_IN_THIS_PROCESS = re.compile(r"runpy\.run_(?:path|module)\s*\(")
_CAN_ARM_THE_NOTE = [
    re.compile("TimeoutExpired"),
    re.compile(r"""["'][\w.]*subprocess\.(?:run|Popen)["']"""),
    re.compile(r"""subprocess\s*,\s*["'](?:run|Popen)["']"""),
    re.compile(r"subprocess\.(?:run|Popen)\s*=(?!=)"),
]


def test_no_module_that_runs_a_hook_in_this_process_can_arm_the_note():
    """A hook run in this process through runpy is a hook process to the
    guard, so a timeout delivered there arms the note for every later test
    of the same worker. A module that runs a hook that way therefore names
    neither the timeout exception nor a replacement of `subprocess.run`."""
    own = Path(__file__).read_text(encoding="utf-8")
    assert any(pattern.search(own) for pattern in _CAN_ARM_THE_NOTE)
    running, arming = [], []
    for path in sorted(_TESTS.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if _HOOK_RUN_IN_THIS_PROCESS.search(text):
            running.append(path.name)
            if any(pattern.search(text) for pattern in _CAN_ARM_THE_NOTE):
                arming.append(path.name)
    assert "test_session_hooks_git_stall.py" in running
    assert arming == []
