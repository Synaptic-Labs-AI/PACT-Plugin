"""
Location: pact-plugin/tests/test_git_unanswered_note.py
Summary: In a hook process, after one timeout in a directory `run_git` answers
         the later questions of that directory and question family with None
         without launching git, for the callers that ask it (a
         `skip_after_timeout` family: project_scope's three rev-parse readers
         and its worktree-listing reader, whose callers turn None into
         "unknown"). A wait answers only the later questions of its own family:
         a listing's wait answers no rev-parse question, and a rev-parse wait
         answers no listing, because a listing can stall alone while rev-parse
         still answers and recovers the root. A question about another
         directory, or with a longer wait, still launches. A refusal, a missing
         git and a timeout inside a `git_results_pass` record nothing (and
         inside a pass the guard is not even consulted), a command with git's
         own `--git-dir` or `--work-tree` option, before the subcommand or
         attached, is never skipped while `rev-parse --git-dir` stays a
         question about the directory, nor is one whose `-C` is attached, later
         or doubled (such a command is never answered from the note and never
         writes it), a call that does not ask for it is never answered from the
         note and never writes it, a family the note does not know raises
         ValueError before git is asked, a success does not clear the note, a
         zero or negative timeout is asked where nothing is noted, outside a
         hook process nothing is read or written, and a helper without a file
         of its own is never in one. Three layouts also run the real
         `session_init.main()` here (one with only the worktree listing
         stalled: 11 launches and the root recovered; one of them again through
         a symlinked directory), and one census names every module that can arm
         the note for a later test: one that names a way to deliver a timeout
         to `run_git`, runs a hook in this process or turns the guard on, and
         does not empty the note. A reset in tests/conftest.py empties the note
         before every test, so a leak changes no later test whatever the order;
         the census is what names the module that can leak.
Used by: pytest. A fake `subprocess.run` answers every git launch at once, so
         no arm waits; the child-process arms with a real wait and the arms of
         the guard itself are in tests/test_session_hooks_git_stall.py.
         Models: tests/test_git_timeout_not_kept.py (the fake) and
         tests/test_worktree_git_failure_skip.py (main() in-process). The
         pass rule itself is pinned by tests/test_git_helpers.py.

Counter-test, measured by a source-only revert of the note (both production
files, git_helpers.py and project_scope.py, restored from the base commit,
these tests left in place):
  this file alone (59 tests): 118 errors, two for each arm: its fixture
    turns the guard on and its teardown empties the note, and the pre-fix
    helper has neither.
  with tests/test_session_hooks_git_stall.py in one session (210 tests):
    29 failed, 10 passed, 120 errors.
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

from fixtures import fake_git
from fixtures.project_dir import enable_record_discovery
from fixtures.role_frames import captured_lead_sessionstart_qualified
from shared import git_helpers

_TESTS = Path(__file__).resolve().parent


def _empty_note() -> None:
    """Forget every question this process waited on git in."""
    git_helpers._UNANSWERED.clear()


@pytest.fixture(autouse=True)
def _empty_note_after_each_test():
    """The tests of this module arm the note as they work; this empties it
    after each one. What an earlier test may have left is emptied before
    every test by tests/conftest.py, in whatever order the tests run."""
    yield
    _empty_note()


@pytest.fixture(autouse=True)
def _note_on(monkeypatch, _empty_note_after_each_test):
    """Turn the note on as it is in a hook process, for the test alone."""
    monkeypatch.setattr(git_helpers, "_hook_process", lambda: True)
    yield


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
    """`run_git` as the session hooks ask their rev-parse questions: a read
    that is once per pass and names the `rev-parse` family of the note
    (`project_scope._raw_rev_parse`)."""
    return git_helpers.run_git(
        question, once_per_pass=True, skip_after_timeout="rev-parse", **options
    )


def _asked_by_the_listing(question, **options):
    """`run_git` as `project_scope._worktree_list_paths` asks: the
    `worktree-list` family of the note."""
    return git_helpers.run_git(question, skip_after_timeout="worktree-list", **options)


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

    # ... and replaces the note: the directory now holds the 30 s spent.
    assert git_helpers._UNANSWERED == {
        (os.path.realpath(here), "rev-parse"): 30, (os.path.realpath(there), "rev-parse"): 5,
    }
    assert _asked_by_the_hooks(["rev-parse", "--git-common-dir"], timeout=10) is None
    assert len(launched) == 3, launched  # 10 s is no longer than the 30 s spent
    assert _asked_by_the_hooks(["rev-parse", "--git-common-dir"], timeout=40) is None
    assert len(launched) == 4, launched  # a wait longer than the new record is asked

    # A success does not clear the note: a call that waits longer than the
    # 40 s noted and is answered leaves the entry, and the next call with the
    # default wait is still skipped.
    answered = subprocess.CompletedProcess(["git"], 0, "", "")
    later = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: later.append(a) or answered)
    assert _asked_by_the_hooks(["rev-parse", "--git-dir"], timeout=60) is answered
    assert len(later) == 1, later  # launched: 60 s is longer than the 40 s noted
    assert git_helpers._UNANSWERED == {
        (os.path.realpath(here), "rev-parse"): 40, (os.path.realpath(there), "rev-parse"): 5,
    }
    assert _asked_by_the_hooks(["rev-parse", "--git-common-dir"]) is None
    assert len(later) == 1, later  # not launched: the note still answers


def test_an_emptied_note_lets_the_next_question_launch(tmp_path, monkeypatch):
    """What the fixture of this module does after each test: an emptied note
    lets the next question launch."""
    _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None
    assert _asked_by_the_hooks(["rev-parse", "--git-common-dir"]) is None
    assert len(launched) == 1, launched

    _empty_note()
    assert _asked_by_the_hooks(["rev-parse", "--git-common-dir"]) is None
    assert len(launched) == 2, launched


def test_a_command_that_starts_with_git_dir_is_never_skipped(tmp_path, monkeypatch):
    """Such a command names its own repository, so no directory is asked:
    neither answer is taken from the note, and neither wait is kept in it."""
    here = _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None
    repository = str(tmp_path / "repository")
    for named in (["--git-dir", repository, "config", "--get", "core.bare"],
                  [f"--git-dir={repository}", "config", "--get", "core.bare"]):
        assert git_helpers.run_git(named, skip_after_timeout="rev-parse") is None
    assert len(launched) == 3, launched
    assert git_helpers._UNANSWERED == {(os.path.realpath(here), "rev-parse"): 5}


# A `-C` in a spelling other than the leading, separated `-C <dir>`, each
# asking about `there`.
_OTHER_C_SPELLINGS = {
    "attached": lambda there: ["-C" + str(there), "rev-parse", "--git-dir"],
    "after-another-argument": lambda there: ["--no-optional-locks", "-C", str(there),
                                             "rev-parse", "--git-dir"],
    "a-second-one": lambda there: ["-C", str(there), "-C", "..", "rev-parse", "--git-dir"],
    "given-no-directory": lambda there: ["-C"],
}


@pytest.mark.parametrize("spelling", sorted(_OTHER_C_SPELLINGS))
def test_a_question_asked_with_another_c_spelling_is_never_answered_from_the_note(
        tmp_path, monkeypatch, spelling):
    """The note keys the working directory and one leading, separated
    `-C <dir>`. Any other `-C` has no key, so the call is launched every time
    and writes nothing, whatever is noted. Keyed on the working directory
    instead, the attached and the later form were answered from a note there
    (two asks, no launch), and two switches wrote a key under a third
    directory."""
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    monkeypatch.chdir(here)
    launched = _git_never_answers(monkeypatch)
    ask = dict(once_per_pass=True, skip_after_timeout="rev-parse")
    assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None  # a note on the cwd
    noted = {(os.path.realpath(here), "rev-parse"): 5}
    assert git_helpers._UNANSWERED == noted

    for _ in range(2):
        assert git_helpers.run_git(_OTHER_C_SPELLINGS[spelling](there), **ask) is None
    assert len(launched) == 3, launched  # the first question, then this one each time
    assert git_helpers._UNANSWERED == noted, "nothing was written for it"


# Git's own `--git-dir` option, and `--work-tree` with it, each asking about
# `there` while it names another repository or work tree:
# {spelling: (the family of its question, the argv)}.
_OWN_REPOSITORY_SPELLINGS = {
    "after-the-directory": ("rev-parse", lambda there, own: [
        "-C", str(there), "--git-dir", str(own), "rev-parse", "--show-toplevel"]),
    "attached-after-a-token": ("rev-parse", lambda there, own: [
        "-C", str(there), "--no-optional-locks", f"--git-dir={own}", "rev-parse", "--show-toplevel"]),
    "attached-after-the-directory": ("rev-parse", lambda there, own: [
        "-C", str(there), f"--git-dir={own}", "rev-parse", "--show-toplevel"]),
    "beside-another-subcommand": ("worktree-list", lambda there, own: [
        "-C", str(there), "worktree", "list", f"--git-dir={own}"]),
    "work-tree-attached-after-the-directory": ("rev-parse", lambda there, own: [
        "-C", str(there), f"--work-tree={own}", "rev-parse", "--show-toplevel"]),
}


@pytest.mark.parametrize("spelling", sorted(_OWN_REPOSITORY_SPELLINGS))
def test_a_command_with_gits_own_git_dir_option_is_never_answered_from_the_note(
        tmp_path, monkeypatch, spelling):
    """Such a command names its repository itself, so it asks about no
    directory: a note on the directory it runs in, or on the one it was
    switched to, must not answer it, and its own timeout is kept nowhere. The
    option counts wherever git takes it: before the subcommand, separated or
    attached. Beside a subcommand git refuses it and runs nothing (exit 129,
    `error: unknown option`); the rule keeps that placement unskipped too,
    the safe direction. `--work-tree` names the work tree the same way and is
    treated the same. A rule that
    counted the token anywhere, rev-parse's own flag included, turned the
    note off for `rev-parse --git-dir`, the first question of every hook
    start: measured, the blocked main-checkout start made 3 launches instead
    of 1, and 24 arms went red (19 here, 5 in the seam module)."""
    family, question = _OWN_REPOSITORY_SPELLINGS[spelling]
    here, there, own = tmp_path / "here", tmp_path / "there", tmp_path / "own"
    here.mkdir()
    there.mkdir()
    monkeypatch.chdir(here)
    launched = _git_never_answers(monkeypatch)
    assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None  # a note on the cwd
    assert git_helpers.run_git(["-C", str(there), "rev-parse", "--git-dir"],
                              once_per_pass=True, skip_after_timeout="rev-parse") is None
    noted = dict(git_helpers._UNANSWERED)
    assert len(noted) == 2  # the cwd and `there`, each of the rev-parse family

    for _ in range(2):
        assert git_helpers.run_git(question(there, own), once_per_pass=True,
                                   skip_after_timeout=family) is None
    assert len(launched) == 4, launched  # the two notes exist, neither answers this
    assert git_helpers._UNANSWERED == noted, "nothing was written for it"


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
        assert _asked_by_the_hooks(question) is refusal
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
        assert _asked_by_the_hooks(question) is None
    assert len(launched) == 3, launched
    assert git_helpers._UNANSWERED == {}


def test_inside_a_pass_the_reask_is_kept_and_nothing_is_recorded(tmp_path, monkeypatch):
    _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    with git_helpers.git_results_pass():
        assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None
        assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None
        assert _asked_by_the_hooks(["rev-parse", "--git-common-dir"]) is None
    assert len(launched) == 3, launched  # a pass keeps no timeout
    assert git_helpers._UNANSWERED == {}

    assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None
    assert len(launched) == 4, launched  # outside the pass the question is asked again
    assert _asked_by_the_hooks(["rev-parse", "--git-common-dir"]) is None
    assert len(launched) == 4, launched  # and THAT wait is the first one kept


def test_the_note_is_not_read_inside_a_pass(tmp_path, monkeypatch):
    _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None
    consulted = []
    monkeypatch.setattr(git_helpers, "_hook_process", lambda: consulted.append(1) or True)
    with git_helpers.git_results_pass():
        assert _asked_by_the_hooks(["rev-parse", "--git-common-dir"]) is None
    assert len(launched) == 2, launched  # the pass asks although the directory is noted
    assert consulted == [], consulted  # and never asks whether this is a hook process


def test_a_directory_that_will_not_resolve_is_asked_every_time(tmp_path, monkeypatch):
    """The directory lookup answers None for it: it is asked, never shared,
    and its wait is kept nowhere. Inside a pass too: with no memo key the
    question is asked each time, even where the first answer would have been
    kept."""
    _in(tmp_path, monkeypatch)
    monkeypatch.setattr(git_helpers, "_directory_and_rest", lambda argv, cwd: None)
    launched = _git_never_answers(monkeypatch)
    for question in (["rev-parse", "--git-dir"], ["rev-parse", "--git-common-dir"]):
        assert _asked_by_the_hooks(question) is None
    assert len(launched) == 2, launched
    assert git_helpers._UNANSWERED == {}

    answered = subprocess.CompletedProcess(["git"], 0, "", "")
    monkeypatch.setattr(subprocess, "run",
                        lambda command, *args, **kwargs: launched.append(list(command)) or answered)
    with git_helpers.git_results_pass():
        for _ in range(2):
            assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is answered
    assert len(launched) == 4, launched


def test_outside_a_hook_process_nothing_is_read_or_written(monkeypatch, tmp_path):
    """The control for every arm above: with the guard off a timeout is
    neither kept nor honoured."""
    monkeypatch.setattr(git_helpers, "_hook_process", lambda: False)
    _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    for question in (["rev-parse", "--git-dir"], ["rev-parse", "--git-common-dir"]):
        assert _asked_by_the_hooks(question) is None
    assert len(launched) == 2, launched
    assert git_helpers._UNANSWERED == {}


def test_a_helper_loaded_without_its_own_file_is_not_a_hook_process(tmp_path, monkeypatch):
    """A `git_helpers` built by hand has no `__file__` of its own. The guard
    answers False instead of raising, so a call with a family reaches git
    once and keeps nothing. The test process is given a main-script file
    first, so that the guard has to read the helper's own path to answer,
    whichever way this run was started."""
    (tmp_path / "main.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(sys.modules["__main__"], "__file__", str(tmp_path / "main.py"),
                        raising=False)
    source = Path(git_helpers.__file__).read_text(encoding="utf-8")
    hand_made = types.ModuleType("git_helpers_without_a_file")
    exec(compile(source, git_helpers.__file__, "exec"), hand_made.__dict__)
    launched = _git_never_answers(monkeypatch)

    assert hand_made.run_git(["rev-parse", "--git-dir"], skip_after_timeout="rev-parse") is None
    assert len(launched) == 1, launched
    assert hand_made._UNANSWERED == {}


def test_a_call_that_does_not_ask_for_the_note_is_answered_by_git(tmp_path, monkeypatch):
    """The rule that keeps the commit check at its old behaviour: only a
    reader that turns None into "unknown" asks for the note. A call without
    it is launched although the note holds its directory."""
    here = _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None
    assert git_helpers._UNANSWERED == {(os.path.realpath(here), "rev-parse"): 5}

    for question in (["show", ":big.py"],
                     ["check-ignore", "-q", ".env"]):
        assert git_helpers.run_git(question) is None
    assert git_helpers.run_git(["rev-parse", "--show-toplevel"], once_per_pass=True) is None
    assert len(launched) == 4, launched
    assert git_helpers._UNANSWERED == {(os.path.realpath(here), "rev-parse"): 5}


def test_a_timeout_of_a_call_that_does_not_ask_for_the_note_records_nothing(tmp_path, monkeypatch):
    """The same rule on the writing side: three timeouts of calls that do not
    ask for the note leave it empty, so the next call that does is launched."""
    _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    for question in (["show", ":big.py"], ["show", ":z.py"],
                     ["check-ignore", "-q", ".env"]):
        assert git_helpers.run_git(question) is None
    assert len(launched) == 3, launched
    assert git_helpers._UNANSWERED == {}
    assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None
    assert len(launched) == 4, launched


def test_a_timeout_that_is_not_a_number_neither_skips_nor_records(tmp_path, monkeypatch):
    """`timeout=None` gives git no limit. Such a call is launched although the
    note holds its directory, reaches git with the None, and keeps nothing."""
    here = _in(tmp_path, monkeypatch)
    _git_never_answers(monkeypatch)
    assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None
    noted = {(os.path.realpath(here), "rev-parse"): 5}
    assert git_helpers._UNANSWERED == noted

    waits = []

    def run(command, *args, **kwargs):
        waits.append(kwargs.get("timeout"))
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))

    monkeypatch.setattr(subprocess, "run", run)
    assert git_helpers.run_git(["rev-parse", "--git-common-dir"], timeout=None,
                               skip_after_timeout="rev-parse") is None
    assert git_helpers.run_git(["rev-parse", "--git-common-dir"], timeout=None,
                               skip_after_timeout="rev-parse", once_per_pass=True) is None
    assert waits == [None, None], waits
    assert git_helpers._UNANSWERED == noted


def test_the_four_readers_that_ask_for_the_note_are_answered_after_one_wait(tmp_path, monkeypatch):
    """`project_scope`'s four readers turn None into "unknown", and each names
    a family in the note. After the first rev-parse reader has waited in a
    directory, the other two of its family are not asked there again. The
    worktree listing is of another family: it is asked once, and its own
    wait then answers it. A rev-parse wait answers no listing."""
    from shared import project_scope

    here = _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    assert project_scope._raw_rev_parse(here, "--show-toplevel") == (None, False)
    assert project_scope._inside_a_git_dir(here) is None
    assert project_scope._git_dir_answers(here) is False
    assert launched == [["git", "-C", str(here), "rev-parse", "--show-toplevel"]], launched
    assert project_scope._worktree_list_paths(here) is None  # of another family: asked
    assert launched == [
        ["git", "-C", str(here), "rev-parse", "--show-toplevel"],
        ["git", "-C", str(here), "worktree", "list", "--porcelain", "-z"]], launched
    assert project_scope._worktree_list_paths(here) is None  # its own note answers it
    assert len(launched) == 2, launched


@pytest.mark.parametrize("family", ["rev_parse", "worktree_list", "Worktree-list"])
def test_a_family_the_note_does_not_know_is_refused_before_git_is_asked(
        tmp_path, monkeypatch, family):
    """`skip_after_timeout` takes two families, or "" for none. Any other
    value raises ValueError before anything is asked or written: a family
    misspelt at a call site is loud, in every arm that reaches the call, and
    not a family no note answers, whose calls would each wait out their
    timeout in silence."""
    _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)

    with pytest.raises(ValueError) as refused:
        git_helpers.run_git(["rev-parse", "--git-dir"], skip_after_timeout=family)

    assert repr(family) in str(refused.value), refused.value
    assert launched == [], launched
    assert git_helpers._UNANSWERED == {}


# The three readers of the rev-parse family, each asked for one answer, and
# the answer a timeout gives through it.
_REV_PARSE_READERS = [
    (lambda scope, directory: scope._raw_rev_parse(directory, "--show-toplevel"), (None, False)),
    (lambda scope, directory: scope._inside_a_git_dir(directory), None),
    (lambda scope, directory: scope._git_dir_answers(directory), False),
]


@pytest.mark.parametrize("reader, answer", _REV_PARSE_READERS,
                         ids=["raw-rev-parse", "inside-a-git-dir", "git-dir-answers"])
def test_after_a_worktree_listing_timed_out_a_rev_parse_reader_is_still_asked(
        tmp_path, monkeypatch, reader, answer):
    """The other direction, at each reader that names the rev-parse family: a
    listing can stall alone while rev-parse answers, so its wait must not
    answer for rev-parse. Each reader is asked right after the listing's
    wait; it is then covered by its own note, and the listing by its."""
    from shared import project_scope

    here = _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    assert project_scope._worktree_list_paths(here) is None
    assert reader(project_scope, here) == answer
    assert len(launched) == 2, launched  # the listing, then this reader's question
    assert launched[1][:4] == ["git", "-C", str(here), "rev-parse"], launched

    # ... and nothing is asked a second time.
    assert project_scope._worktree_list_paths(here) is None
    assert reader(project_scope, here) == answer
    assert len(launched) == 2, launched


def test_a_worktree_listing_that_timed_out_does_not_cover_a_rev_parse_question(
        tmp_path, monkeypatch):
    """The note is keyed by directory and question family. A linked worktree
    on an unresponsive mount stalls `worktree list` while `rev-parse` in the
    same checkout answers, so a listing's wait must not silence a rev-parse
    question that could recover the root."""
    here = _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    listing = ["-C", str(here), "worktree", "list", "--porcelain", "-z"]

    assert _asked_by_the_listing(listing) is None
    assert _asked_by_the_hooks(["rev-parse", "--git-dir"]) is None
    assert len(launched) == 2, launched  # the rev-parse question is still asked
    assert _asked_by_the_listing(listing) is None
    assert _asked_by_the_hooks(["rev-parse", "--git-common-dir"]) is None
    assert len(launched) == 2, launched  # each is answered by its own family's note
    assert git_helpers._UNANSWERED == {
        (os.path.realpath(here), "worktree-list"): 5, (os.path.realpath(here), "rev-parse"): 5,
    }


def test_a_zero_or_negative_wait_is_asked_where_nothing_is_noted(tmp_path, monkeypatch):
    """The skip needs a positive noted wait. `0 <= 0` would answer a call with
    a zero timeout from an empty note; it is asked, for either family, and so
    is a call with a negative timeout."""
    here = _in(tmp_path, monkeypatch)
    launched = _git_never_answers(monkeypatch)
    listing = ["-C", str(here), "worktree", "list", "--porcelain", "-z"]
    for question, ask in ((["rev-parse", "--git-dir"], _asked_by_the_hooks),
                          (listing, _asked_by_the_listing)):
        assert ask(question, timeout=0) is None
        assert ask(question, timeout=-1) is None
    assert len(launched) == 4, launched  # every one reached git


def _blocked_in(*directories: Path) -> frozenset:
    """`directories`, resolved: git is asked by its resolved directory, so the
    blocked set is compared resolved against resolved. A directory spelled
    through a symlink is one directory to git under either spelling."""
    return frozenset(Path(directory).resolve() for directory in directories)


def _session_init_in_process(world, monkeypatch, blocked=frozenset(), source="resume",
                             stalled=None):
    """The real `session_init.main()`, run in this process in `world.wt` with
    the note on. Git asked in a directory of `blocked` times out at once; with
    `stalled`, only a launch of that exact command does. Every other command
    runs for real. Returns the hook's output and the git questions asked, each
    spelled with the world's labels."""
    import session_init

    asked = []
    real_run = subprocess.run

    def run(command, *args, **kwargs):
        if list(command[:1]) == ["git"]:
            asked.append(list(command))
            where = Path(command[2]) if command[1] == "-C" else Path.cwd()
            if stalled is not None:
                stalling = list(command) == stalled
            else:
                stalling = where.resolve() in blocked
            if stalling:
                raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 5))
        return real_run(command, *args, **kwargs)

    frame = fake_git.frame(captured_lead_sessionstart_qualified, world.wt, source=source)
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
    out, asked = _session_init_in_process(world, monkeypatch,
                                          _blocked_in(world.wt, world.project))
    assert asked == ["wt rev-parse --git-dir", "main rev-parse --show-toplevel"]
    assert "Project CLAUDE.md skipped: git could not answer" in out["systemMessage"]


def test_the_same_resume_reached_through_a_symlinked_directory_asks_each_directory_once(
        tmp_path, monkeypatch):
    """The control for the resolved comparison: the same resume with the
    whole world reached through a symlinked directory. Git is asked by that
    spelling and answers by the resolved one. Compared unresolved, nothing
    is blocked and git answers eleven times. A symlinked temp root cannot
    show this: pytest resolves it before handing out a path, so a TMPDIR set
    to a symlink leaves the unresolved comparison green."""
    link = tmp_path / "link"
    link.symlink_to(tmp_path, target_is_directory=True)
    world = _world_with_a_record(link, "nested")
    out, asked = _session_init_in_process(world, monkeypatch,
                                          _blocked_in(world.wt, world.project))
    assert asked == ["wt rev-parse --git-dir", "main rev-parse --show-toplevel"]
    assert "Project CLAUDE.md skipped: git could not answer" in out["systemMessage"]


def test_s2c_a_worktree_beside_its_main_checkout_blocked_only_there_stays_unknown(tmp_path, monkeypatch):
    """The control for the nested layout: git blocks in the worktree alone
    and answers in the main checkout, which does not contain the worktree, so
    no root is recovered."""
    world = _world_with_a_record(tmp_path, "beside")
    out, asked = _session_init_in_process(world, monkeypatch, _blocked_in(world.wt))
    assert asked == ["wt rev-parse --git-dir", "main rev-parse --show-toplevel",
                     "main rev-parse --git-common-dir"]
    assert "Project CLAUDE.md skipped: git could not answer" in out["systemMessage"]


def test_a_worktree_without_its_record_is_asked_about_itself_only(tmp_path, monkeypatch):
    """The control for the two layouts above: with no record nothing names
    the main checkout, so the second launch of a recorded resume is the
    record's doing."""
    world = fake_git.world(tmp_path, "nested")
    out, asked = _session_init_in_process(world, monkeypatch,
                                          _blocked_in(world.wt, world.project))
    assert asked == ["wt rev-parse --git-dir"]
    assert "Project CLAUDE.md skipped: git could not answer" in out["systemMessage"]


def test_a_blocked_worktree_start_without_its_record_waits_once(tmp_path, monkeypatch):
    """A first start in a worktree, with git never answering: before the note
    it asked three times, about the worktree alone. Nothing names the main
    checkout yet, so one launch is the whole start's cost."""
    world = fake_git.world(tmp_path, "nested")
    out, asked = _session_init_in_process(
        world, monkeypatch, _blocked_in(world.wt, world.project), source="startup")
    assert asked == ["wt rev-parse --git-dir"]
    assert "Project CLAUDE.md skipped: git could not answer" in out["systemMessage"]
    assert not list(world.config.glob(f"pact-sessions/*/{fake_git.SESSION_ID}/worktree-identity.json"))


def test_a_stalled_worktree_listing_in_a_resume_leaves_the_root_recovered(tmp_path, monkeypatch):
    """The in-process twin of the seam module's stalled-listing arm, with no
    real wait: a resume in a nested worktree with its record, where only the
    worktree listing times out. The listing's wait does not answer for
    rev-parse, so the record's two verification questions are asked and the
    root is recovered. The listing is asked once, its own note answering the
    next ask, which makes 11 launches: the count the release note quotes."""
    world = _world_with_a_record(tmp_path, "nested")
    listing = ["git", "-C", str(world.project), "worktree", "list", "--porcelain", "-z"]

    out, asked = _session_init_in_process(world, monkeypatch, stalled=listing)

    assert asked == [
        "wt rev-parse --git-dir", "wt rev-parse --git-common-dir",
        "main rev-parse --show-toplevel", "main rev-parse --git-common-dir",
        "wt rev-parse --show-toplevel", "main worktree list --porcelain -z",
        "main rev-parse --show-toplevel", "main rev-parse --git-common-dir",
        "wt rev-parse --git-dir", "wt rev-parse --git-common-dir",
        "wt rev-parse --show-toplevel",
    ], asked
    context = out["hookSpecificOutput"]["additionalContext"]
    assert f"Project memory file: `{world.project / '.claude' / 'CLAUDE.md'}`" in context


# Names runpy or one of its run functions anywhere in the module, in code or
# in a string: the cheap gate before the module is parsed.
_HOOK_RUN_TEXT = re.compile(r"\brunpy\b|\brun_(?:path|module)\b")
_RUNPY_FUNCTIONS = ("run_path", "run_module")
# The ways a test delivers a timeout to `run_git` without a real wait. The
# first is the exception CONSTRUCTED, in any spelling: `subprocess.TimeoutExpired(...)`,
# an alias such as `sp.TimeoutExpired(...)`, or a bare name after a
# from-import. A module that only names it in prose, catches it, or expects
# it from the code under test delivers nothing. Not seen: an instance
# obtained without a construction spelled in the module, such as one
# re-raised from a helper or the class handed to a mock as a side effect.
_TIMEOUT_DELIVERY = [
    re.compile(r"TimeoutExpired\s*\("),
    re.compile(r"""["'][\w.]*subprocess\.(?:run|Popen)["']"""),
    re.compile(r"""subprocess\s*,\s*["'](?:run|Popen)["']"""),
    re.compile(r"subprocess\.(?:run|Popen)\s*=(?!=)"),
]
# The guard, turned on by a patch. Two patches do it, each read by its
# spelling on one line: a `setattr` or `patch` call that names
# `_hook_process`, or an assignment to it; and a `setattr` call, or an
# assignment, that gives the main module's `__file__` a new value (a hooks
# path makes the process a hook one; the value itself is not read). A module
# that only reads the guard is not named.
# Limits, none of them in the tree today: a `setattr` call whose arguments
# start on the next line is not seen, and a sentence that quotes a spelling
# is taken for a patch. Three spellings of the main-file patch are not read:
# `monkeypatch.setattr("__main__.__file__", ...)`, the target given as a
# dotted string; a fresh module object (`ModuleType("__main__")`) installed as
# the main module; and a whole-module swap,
# `sys.modules["__main__"] = <module with a hooks __file__>`. A patch built at
# run time is not seen.
# The delivery patterns have two limits of their own, neither in the tree
# today. A quoted `"subprocess.run"` counts as a patch even in prose, so a
# docstring quoting it names its module. And a timeout delivered by a
# fixture or helper module on behalf of a module that runs a hook is not
# seen: the helper does not run the hook and the runner does not name the
# delivery. Such a leak skips no later test's question, because the reset
# in tests/conftest.py empties the note before every test; what is missed
# is the leaker's name.
_GUARD = re.compile(
    r"""\b(?:setattr|patch(?:\.\w+)?)\([^)\n]*_hook_process"""
    r"""|_hook_process\s*=(?!=)"""
    r"""|__main__["']\]\s*(?:,\s*["']__file__["']|\.\s*__file__\s*=(?!=))"""
)
# The ways a module can arm the note for a later test of its worker.
_CAN_ARM_THE_NOTE = _TIMEOUT_DELIVERY + [_GUARD]
# A module that empties the note itself keeps what it arms from reaching a
# later test. The census goes by the presence of a `clear()` call, not its
# use. A module that has the call and does not use it still leaks; the reset
# in tests/conftest.py keeps that leak from skipping a later test's
# question, and the census still names the module.
_EMPTIES_THE_NOTE = re.compile(r"\b_UNANSWERED\s*\.\s*clear\s*\(")
# One way of arming the note per delivery pattern, each matched by that
# pattern alone: the planted modules of the per-pattern control.
_ONE_WAY_TO_ARM = [
    "raise subprocess.TimeoutExpired(command, 5)\n",
    'monkeypatch.setattr("shared.git_helpers.subprocess.run", never_answers)\n',
    'monkeypatch.setattr(subprocess, "run", never_answers)\n',
    "subprocess.run = never_answers\n",
]
# One patch per spelling that turns the guard on, each matched by `_GUARD`
# alone.
_ONE_WAY_TO_TURN_THE_GUARD_ON = [
    'monkeypatch.setattr(git_helpers, "_hook_process", lambda: True)\n',
    "git_helpers._hook_process = lambda: True\n",
    'monkeypatch.setattr(sys.modules["__main__"], "__file__", "hooks/session_init.py")\n',
    'sys.modules["__main__"].__file__ = "hooks/session_init.py"\n',
]


def _runpy_function_names(tree: ast.AST) -> frozenset:
    """The names that mean runpy's `run_path` or `run_module` in a module:
    those it imports from runpy (`from runpy import run_path as run`), and
    the bare names where it imports runpy at all."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(alias.name == "runpy" for alias in node.names):
            names.update(_RUNPY_FUNCTIONS)
        elif isinstance(node, ast.ImportFrom) and node.module == "runpy" and not node.level:
            names.update(_RUNPY_FUNCTIONS)
            names.update(alias.asname or alias.name for alias in node.names
                         if alias.name in _RUNPY_FUNCTIONS)
    return frozenset(names)


def _names_runpy(function, names: frozenset) -> bool:
    """Whether a call's function is runpy's `run_path` or `run_module`, under
    any spelling: an attribute of either name, whatever its object (`runpy`,
    an alias of it, or a name the census cannot read); a name the module
    binds to one of them; or `getattr` with the name as a string. A name or
    a string built at run time is not seen."""
    if isinstance(function, ast.Attribute):
        return function.attr in _RUNPY_FUNCTIONS
    if isinstance(function, ast.Name):
        return function.id in names
    return (
        isinstance(function, ast.Call)
        and isinstance(function.func, ast.Name) and function.func.id == "getattr"
        and len(function.args) >= 2
        and isinstance(function.args[1], ast.Constant)
        and function.args[1].value in _RUNPY_FUNCTIONS
    )


def _runs_as_main(call: ast.Call) -> bool:
    """Whether the call runs its script as the main module: `run_name` is
    "__main__", or is given in a form the census cannot read (a positional
    argument, a `**` spread, a name). runpy's own default, "<run_path>",
    leaves the main module alone."""
    given = [keyword.value for keyword in call.keywords if keyword.arg == "run_name"]
    if len(call.args) > 1 or any(keyword.arg is None for keyword in call.keywords):
        return True
    return bool(given) and (not isinstance(given[0], ast.Constant) or given[0].value == "__main__")


def _runs_a_hook_in_this_process(text: str) -> bool:
    """Whether a module's own code runs a script as this process's main
    module: a call of runpy's `run_path` or `run_module`, under any of its
    spellings, that names its run "__main__". Only a call does: the same text
    inside a string constant is a child process's source, which runs in a
    process of its own and cannot arm the note here. A module that names
    runpy but does not parse counts, so a reader cannot hide the call from
    the census."""
    if not _HOOK_RUN_TEXT.search(text):
        return False
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return True
    names = _runpy_function_names(tree)
    return any(
        isinstance(node, ast.Call) and _names_runpy(node.func, names) and _runs_as_main(node)
        for node in ast.walk(tree)
    )


def _modules_that_can_arm_the_note(tests: Path) -> "tuple[list[str], list[str]]":
    """The modules under `tests` that run a hook in this process, and those
    that can arm the note for a later test: a module that names a way to
    deliver a timeout to `run_git`, runs a hook that way or turns the guard
    on by a patch, and never empties the note. This module turns the guard on
    itself and empties the note around each of its tests, so it is not
    named; the seam module turns it on too and delivers no timeout."""
    running, arming = [], []
    for path in sorted(tests.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if _runs_a_hook_in_this_process(text):
            running.append(path.name)
        if not any(pattern.search(text) for pattern in _TIMEOUT_DELIVERY):
            continue
        if (path.name in running or _GUARD.search(text)) and not _EMPTIES_THE_NOTE.search(text):
            arming.append(path.name)
    return running, arming


def test_no_module_that_runs_a_hook_in_this_process_can_arm_the_note():
    """A hook run in this process through runpy is a hook process to the
    guard, so a timeout delivered there arms the note for every later test
    of the same worker. A module that runs a hook that way therefore
    constructs neither the timeout exception nor a replacement of
    `subprocess.run`, or empties the note."""
    own = Path(__file__).read_text(encoding="utf-8")
    assert any(pattern.search(own) for pattern in _CAN_ARM_THE_NOTE)
    running, arming = _modules_that_can_arm_the_note(_TESTS)
    assert "test_session_hooks_git_stall.py" in running
    assert arming == []


@pytest.mark.parametrize("index", range(len(_TIMEOUT_DELIVERY)),
                         ids=["exception", "target-string", "target-args", "assignment"])
def test_a_module_that_runs_a_hook_here_and_arms_the_note_is_reported(tmp_path, index):
    """One planted module per delivery pattern, each naming that pattern
    alone. When a pattern stops matching, its own planted module is no longer
    reported and this arm fails; the other three stay green."""
    planted = tmp_path / "planted.py"
    planted.write_text(
        "import runpy\n"
        "runpy.run_path('hooks/session_init.py', run_name='__main__')\n"
        + _ONE_WAY_TO_ARM[index],
        encoding="utf-8",
    )
    assert _modules_that_can_arm_the_note(tmp_path) == ([planted.name], [planted.name])


@pytest.mark.parametrize("construction", [
    "from subprocess import TimeoutExpired\nraise TimeoutExpired(command, 5)\n",
    "import subprocess as sp\nraise sp.TimeoutExpired(command, 5)\n",
], ids=["from-import", "alias"])
def test_a_timeout_constructed_under_another_name_still_arms_the_note(tmp_path, construction):
    """The pattern binds the construction, not one path to the class: the
    exception built under a from-import or an alias name is read like
    `subprocess.TimeoutExpired(...)`. Bound to that dotted spelling alone,
    this module would run a hook here and not be named."""
    planted = tmp_path / "renamed.py"
    planted.write_text(
        "import runpy\n"
        "runpy.run_path('hooks/session_init.py', run_name='__main__')\n" + construction,
        encoding="utf-8",
    )
    assert _modules_that_can_arm_the_note(tmp_path) == ([planted.name], [planted.name])


def test_a_module_that_runs_a_hook_here_and_only_names_the_timeout_is_not_arming(tmp_path):
    """The pattern binds the construction: a module that names the exception
    in prose, catches it, or expects it from the code under test delivers no
    timeout, so it is not named as arming, though it still runs a hook in
    this process."""
    planted = tmp_path / "mentions.py"
    planted.write_text(
        "import runpy\n"
        '"""What the hook prints on subprocess.TimeoutExpired."""\n'
        "runpy.run_path('hooks/session_init.py', run_name='__main__')\n"
        "try:\n    pass\nexcept subprocess.TimeoutExpired:\n    pass\n"
        "with pytest.raises(subprocess.TimeoutExpired):\n    pass\n",
        encoding="utf-8",
    )
    assert _modules_that_can_arm_the_note(tmp_path) == ([planted.name], [])


def test_a_module_that_runs_a_hook_here_and_empties_the_note_is_not_arming(tmp_path):
    """The runpy branch has the exemption the guard-patch branch has: a
    module that runs a hook here, delivers a timeout and empties the note
    keeps what it arms from reaching a later test, so it is not named."""
    planted = tmp_path / "careful_hook_runner.py"
    planted.write_text(
        "import runpy\n"
        "runpy.run_path('hooks/session_init.py', run_name='__main__')\n"
        + _ONE_WAY_TO_ARM[0]
        + "git_helpers._UNANSWERED.clear()\n",
        encoding="utf-8",
    )
    assert _modules_that_can_arm_the_note(tmp_path) == ([planted.name], [])


@pytest.mark.parametrize("body", [
    "from runpy import run_path\nrun_path('hooks/session_init.py', run_name='__main__')\n",
    "import runpy as rp\nrp.run_path('hooks/session_init.py', run_name='__main__')\n",
    "from runpy import run_path as run\nrun('hooks/session_init.py', run_name='__main__')\n",
    "import runpy\ngetattr(runpy, 'run_path', None)('hooks/session_init.py', run_name='__main__')\n",
], ids=["from-import", "module-alias", "from-import-alias", "getattr"])
def test_every_spelling_of_a_run_as_main_is_seen(tmp_path, body):
    """Each way of spelling runpy's call that the dotted form hides. When
    the census stops reading one, its module is no longer reported and this
    arm fails."""
    planted = tmp_path / "spelled.py"
    planted.write_text(body + _ONE_WAY_TO_ARM[0], encoding="utf-8")
    assert _modules_that_can_arm_the_note(tmp_path) == ([planted.name], [planted.name])


@pytest.mark.parametrize("patch", _ONE_WAY_TO_TURN_THE_GUARD_ON,
                         ids=["guard-function", "guard-function-assignment",
                              "main-file-setattr", "main-file-assignment"])
def test_a_module_that_turns_the_guard_on_without_emptying_the_note_is_named(tmp_path, patch):
    """No runpy: the module turns the guard on itself and delivers a
    timeout. The note it arms outlives its test, so it is named like a module
    that runs a hook in this process. One arm per patch: when the census
    stops reading a spelling, its own arm fails and the other three stay
    green."""
    planted = tmp_path / "patched.py"
    planted.write_text(patch + _ONE_WAY_TO_ARM[0], encoding="utf-8")
    assert _modules_that_can_arm_the_note(tmp_path) == ([], [planted.name])


def test_a_module_that_turns_the_guard_on_and_empties_the_note_is_not_named(tmp_path):
    """What this module does: it empties the note around each of its tests,
    so the note it arms cannot reach another test."""
    planted = tmp_path / "careful.py"
    planted.write_text(
        _ONE_WAY_TO_TURN_THE_GUARD_ON[0] + _ONE_WAY_TO_ARM[0]
        + "git_helpers._UNANSWERED.clear()\n",
        encoding="utf-8",
    )
    assert _modules_that_can_arm_the_note(tmp_path) == ([], [])


def test_a_module_that_turns_the_guard_on_and_delivers_no_timeout_is_not_named(tmp_path):
    """What the seam module does: it turns the guard on to assert its answer
    and never delivers a timeout, so nothing it does can arm the note."""
    planted = tmp_path / "reads.py"
    planted.write_text(_ONE_WAY_TO_TURN_THE_GUARD_ON[1], encoding="utf-8")
    assert _modules_that_can_arm_the_note(tmp_path) == ([], [])


def test_a_hook_run_as_a_child_process_does_not_count_as_run_in_this_one(tmp_path):
    """The same runpy text inside a string constant is another process's
    source: the module that holds it is not reported, whatever else it
    names."""
    (tmp_path / "child_only.py").write_text(
        "_CHILD = \"import runpy\\n\"\n"
        "\"runpy.run_path('hooks/session_init.py', run_name='__main__')\\n\"\n"
        "\"raise subprocess.TimeoutExpired(command, 5)\\n\"\n",
        encoding="utf-8",
    )
    assert _modules_that_can_arm_the_note(tmp_path) == ([], [])


def test_a_run_that_leaves_the_main_module_alone_does_not_count(tmp_path):
    """Without `run_name="__main__"` runpy runs the script under another
    name: the main module stays the test runner's, the guard stays off, and
    such a run cannot arm the note."""
    (tmp_path / "beside.py").write_text(
        "import runpy\n"
        "runpy.run_path('hooks/session_init.py')\n"
        "runpy.run_path('hooks/session_init.py', run_name='<run_path>')\n"
        "subprocess.run = never_answers\n",
        encoding="utf-8",
    )
    assert _modules_that_can_arm_the_note(tmp_path) == ([], [])


def test_a_run_name_the_census_cannot_read_counts(tmp_path):
    """A `run_name` that is a name, not a constant, may be "__main__": the
    module is reported as every other one that runs a hook here."""
    (tmp_path / "named.py").write_text(
        "import runpy\n"
        "runpy.run_path('hooks/session_init.py', run_name=NAME)\n"
        "subprocess.run = never_answers\n",
        encoding="utf-8",
    )
    assert _modules_that_can_arm_the_note(tmp_path) == (["named.py"], ["named.py"])
