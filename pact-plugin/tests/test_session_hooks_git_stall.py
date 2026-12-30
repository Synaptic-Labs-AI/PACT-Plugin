"""
Location: pact-plugin/tests/test_session_hooks_git_stall.py
Summary: The session hooks, each run as its own process with a `git` on PATH
         that logs every launch. A checkout whose git does not answer costs
         one wait per directory inside one hook process (it cost three and
         four), says the same decline as before and writes nothing; a worktree
         listing that stalls alone costs its one wait and the root is still
         recovered; healthy and fast-refusing runs ask exactly what they asked
         before; the note is off outside a hook process, on for every
         spelling a registered hook is launched with, and off again for a
         script that sits in the hooks directory without being registered,
         or beside a hooks.json that cannot be read or cannot be walked; the
         guard's hooks.json cache and the note do not carry over from one
         test to the next; and the commit check asks every question about
         the other files after one slow answer, and blocks, naming the file
         once, when a read of one staged file never answers: a staged file
         git did not answer for is read once in one run, and a block that
         names only such files is headed as a failed commit check in which
         no violation was found; a commit the command names with `-C`,
         reaches with a `cd` or names with `GIT_DIR` in another repository
         is scanned there; the ten shapes a warm review measured, a `git
         commit` behind a wrapper, a redirection or `builtin cd`, are each
         asked of the other repository; an echo that a shell reads is asked
         of the checkout, and so is the commit after an asynchronous list; a
         commit the command does not place is blocked before git is
         launched; `git commit -a` reads the changed file from the work
         tree; and a git that cannot be launched blocks the commit at the
         list. What three Bugbot threads found in the commit check, and the
         shapes of the same family the review added, each with the real
         hook: a commit with an environment name that places nothing, set
         to a value the command does not show, is scanned with the key
         named; a commit naming paths asks for the paths it writes alone
         and is left to git, and with a brace in its path asks for the two
         paths the shell makes and names the key; a directory a backquoted
         command computes leaves the commit unplaced with git launched not
         once; and a git command held in a variable is asked of the
         repository its words name. What a later review lane found in that
         reader, each with the real hook: a shift in arithmetic and a
         commit on the next line, asked of the checkout with the key
         named; three wrapper shapes naming another repository, asked
         there, and a wrapper directory the command does not show, left
         unplaced with git launched not once; an echo written to a file,
         left alone with git launched not once; and a commit after
         `unset V; cd "$V"`, asked of the checkout with the key named.
         What the next review found in that reader, each with the real
         hook: a here-document a shell reads, asked of the checkout; a
         program word and a subcommand the command does not show, blocked
         before git is launched; a string a shell is handed with escaped
         spaces or held in a variable, and one nested to the eighth, asked
         of the other repository, and one nested past it blocked before
         git is launched; a git command read inside a substitution, left
         alone; a file an echo wrote, left alone when no shell gets it; an
         echo behind a wrapper with a directory left alone, and one piped
         into a shell asked of the checkout; a backquote after an option's
         value, asked of the other repository when a literal echo prints
         the subcommand there, and blocked before git is launched when any
         other substitution stands there.
Used by: pytest. Real hook scripts and real repositories; the fake git is
         tests/fixtures/fake_git.py, the frames tests/fixtures/role_frames.py.
         No resolver is patched. About 54 s of real waits: eight waits of
         about 5 s (three blocked session or prompt hooks, a start stalled
         by an include FIFO, a resume stalled in its worktree listing, the
         commit check behind one slow answer, and the commit check behind
         one stalled read and behind one stalled list) and four waits of
         3 s, a script's first question in three arms.
         This module never raises git's timeout exception in this process and
         never replaces `subprocess.run`: it runs a hook script in this
         process, where the guard answers True, so either would arm the note
         for later tests (the census lives in the note module,
         tests/test_git_unanswered_note.py).

Counter-test, measured by a source-only revert of the note (both production
files, git_helpers.py and project_scope.py, restored from the base commit,
these tests left in place):
  this file alone (103 tests): 30 failed, 71 passed, 2 errors. Red: the five
    blocked or launch-count arms, which each wait more than once (the blocked
    start, the nested worktree blocked only there, the include FIFO, the
    listing that stalls alone, the first prompt); the thirteen arms of the
    guard that answer it, the pre-fix helper having none; the seven
    scratch-tree hooks.json arms of the membership check, which it has
    neither; the three arms whose script passes the note's parameter, which
    the pre-fix helper does not take (a script outside the hooks directory,
    one with a registered name outside it, and an unregistered script at
    process level); the hooks.json pin, which reads hooks.json with the
    guard's own reader, absent from the pre-fix helper; and the arm of a
    git that cannot be launched, the pre-fix helper letting that launch
    error through to the hook.
    The errors are the two cache arms, for the hooks.json cache and for the
    note, whose fills read what the pre-fix helper does not keep. Green: the
    healthy and fast-refusal arms and the sixty-five other commit-check
    arms, thirty-seven of them the Bugbot, lane and earlier shapes and
    twenty-eight the shapes of the next review; the check is not one of the
    reverted files.
  with tests/test_git_unanswered_note.py in one session (162 tests):
    30 failed, 71 passed, 120 errors.
"""

from __future__ import annotations

import json
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from fixtures import fake_git
from fixtures.identity_git import make_repo, run_git as real_git
from fixtures.role_frames import (
    captured_lead_sessionstart_qualified,
    captured_lead_userpromptsubmit_qualified,
    captured_pretooluse_lead_inprocess,
    captured_teammate_sessionstart,
)
from helpers import CHILD_PYTHON
from shared import git_helpers

_HOOKS = fake_git.HOOKS
_LEAD_START = captured_lead_sessionstart_qualified

# What a start says when git does not answer, measured before the fix.
_SKIPPED = ("Project CLAUDE.md skipped: git could not answer, so the project memory "
            "target is unknown; this start wrote nothing to either checkout.")
_UNKNOWN = ("Project memory file unavailable (git could not answer). "
            "Do not create or edit a project CLAUDE.md this session.")


def _context(run) -> str:
    return run.out.get("hookSpecificOutput", {}).get("additionalContext", "")


def _run(world, hook, factory, mode, project=None, slow="", **fields):
    """Run `hook` in `world` with the fake git answering per `mode`. Returns
    the run and the git questions asked, oldest first."""
    project = world.project if project is None else project
    fake_git.fake_git(world.bin, world.log, mode, slow)
    world.log.unlink(missing_ok=True)
    # The mark of an earlier stalled launch, so that one found after the run
    # was made by this run.
    Path(f"{world.log}.slow").unlink(missing_ok=True)
    run = fake_git.run_hook(hook, fake_git.frame(factory, project, **fields),
                            fake_git.hook_env(world, project), project)
    # A first healthy start prints a session_resume warning on stderr, before
    # the fix as after it.
    assert run.proc.returncode == 0 and "Traceback" not in run.proc.stderr, (
        hook, mode, run.proc.returncode, run.proc.stderr[-2000:])
    return run, fake_git.launches(world.log, world.labels)


def _files(directory: Path) -> set[str]:
    """Every file under `directory`, outside the repository's own metadata."""
    return {str(path.relative_to(directory)) for path in directory.rglob("*")
            if path.is_file() and ".git" not in path.parts}


def _known_root(run, project: Path) -> bool:
    return f"Project memory file: `{project / '.claude' / 'CLAUDE.md'}`" in _context(run)


def test_s1_a_blocked_start_waits_once_declines_as_before_and_writes_nothing(tmp_path):
    """Then a healthy start in the same world, which asks every question
    again: the note dies with the process that wrote it."""
    world = fake_git.world(tmp_path)
    files = _files(world.project)

    blocked, asked = _run(world, "session_init", _LEAD_START, "never", source="startup")
    assert asked == ["main rev-parse --git-dir"]
    assert _UNKNOWN in _context(blocked)
    assert blocked.out["systemMessage"].endswith(_SKIPPED)
    assert _files(world.project) == files
    assert not list(world.home.rglob("CLAUDE.md"))

    healthy, asked = _run(world, "session_init", _LEAD_START, "real", source="startup")
    assert len(asked) == 5, asked
    assert _known_root(healthy, world.project)
    assert (world.project / ".claude" / "CLAUDE.md").is_file()


def test_s3_a_healthy_start_asks_the_same_five_questions_in_the_same_order(tmp_path):
    world = fake_git.world(tmp_path)
    healthy, asked = _run(world, "session_init", _LEAD_START, "real", source="startup")
    assert asked == ["main rev-parse --git-dir", "main rev-parse --git-common-dir",
                     "main rev-parse --show-toplevel", "main rev-parse --git-dir",
                     "main rev-parse --git-common-dir"]
    assert _known_root(healthy, world.project)
    assert "Session info updated in project CLAUDE.md" in _context(healthy)


def test_s4_a_healthy_worktree_start_asks_eleven_questions_and_names_the_main_checkout(tmp_path):
    world = fake_git.world(tmp_path, "nested")
    started, asked = _run(world, "session_init", _LEAD_START, "real",
                          project=world.wt, source="startup")
    assert asked == [
        "wt rev-parse --git-dir", "wt rev-parse --git-common-dir",
        "main rev-parse --show-toplevel", "main rev-parse --git-common-dir",
        "wt rev-parse --show-toplevel", "main worktree list --porcelain -z",
        "main rev-parse --show-toplevel",
        "wt rev-parse --git-dir", "wt rev-parse --git-common-dir",
        "wt rev-parse --show-toplevel", "main worktree list --porcelain -z",
    ], asked
    assert _known_root(started, world.project)
    assert (world.project / ".claude" / "CLAUDE.md").is_file()
    assert not (world.wt / ".claude" / "CLAUDE.md").exists()
    assert fake_git.record(world).is_file()


@pytest.mark.parametrize("factory", [_LEAD_START, captured_teammate_sessionstart],
                         ids=["lead", "teammate"])
def test_s5_a_fast_refusal_asks_the_three_questions_it_always_did(tmp_path, factory):
    """The lead's refusal says what the blocked start says (above); a
    teammate frame is not told about the project memory file."""
    world = fake_git.world(tmp_path)
    refused, asked = _run(world, "session_init", factory, "refuse", source="startup")
    assert asked == ["main rev-parse --git-dir", "main rev-parse --git-dir",
                     "main rev-parse --git-common-dir"]
    if factory is _LEAD_START:
        assert _UNKNOWN in _context(refused)
        assert refused.out["systemMessage"].endswith(_SKIPPED)
    assert not list(world.project.rglob("CLAUDE.md"))


def test_s6_a_fast_refusal_in_a_worktree_resume_with_its_record_asks_the_five_questions_it_always_did(tmp_path):
    world = fake_git.world(tmp_path, "nested")
    _run(world, "session_init", _LEAD_START, "real", project=world.wt, source="startup")
    refused, asked = _run(world, "session_init", _LEAD_START, "refuse",
                          project=world.wt, source="resume")
    assert asked == [
        "wt rev-parse --git-dir", "main rev-parse --show-toplevel",
        "main rev-parse --git-dir", "wt rev-parse --git-dir",
        "wt rev-parse --git-common-dir",
    ], asked
    assert _UNKNOWN in _context(refused)


def test_s2b_a_nested_worktree_blocked_only_there_waits_once_and_keeps_the_main_checkout_as_root(tmp_path):
    """The layout this project uses. Git blocks inside the worktree and
    answers in the main checkout, which contains the worktree, so the root is
    recovered after one wait instead of three."""
    world = fake_git.world(tmp_path, "nested")
    _run(world, "session_init", _LEAD_START, "real", project=world.wt, source="startup")
    record = fake_git.record(world).read_bytes()
    fake_git.block_worktree(world.wt)

    resumed, asked = _run(world, "session_init", _LEAD_START, "real",
                          project=world.wt, source="resume")
    assert asked == ["wt rev-parse --git-dir", "main rev-parse --show-toplevel",
                     "main rev-parse --git-common-dir"], asked
    assert _known_root(resumed, world.project)
    assert "Session info updated in project CLAUDE.md" in _context(resumed)
    assert fake_git.record(world).read_bytes() == record
    assert not (world.wt / ".claude" / "CLAUDE.md").exists()


def test_the_real_git_stalled_by_an_include_fifo_waits_once(tmp_path):
    """The issue's own stall shape, with the real git: `.git/config` includes
    a FIFO, which git opens for reading and waits on. The first question
    waits out its 5 s and the note answers the rest, so the start costs one
    wait instead of three, and says what a blocked start always said."""
    world = fake_git.world(tmp_path)
    files = _files(world.project)
    fake_git.block_include(world.project)

    blocked, asked = _run(world, "session_init", _LEAD_START, "real", source="startup")

    assert asked == ["main rev-parse --git-dir"]
    assert _UNKNOWN in _context(blocked)
    assert blocked.out["systemMessage"].endswith(_SKIPPED)
    assert _files(world.project) == files
    assert not list(world.home.rglob("CLAUDE.md"))


def test_a_healthy_worktree_resume_asks_ten_questions(tmp_path):
    """The count the release note quotes for a resume in a linked worktree
    that has its record. Git answers every time, so nothing is waited on."""
    world = fake_git.world(tmp_path, "nested")
    _run(world, "session_init", _LEAD_START, "real", project=world.wt, source="startup")

    resumed, asked = _run(world, "session_init", _LEAD_START, "real",
                          project=world.wt, source="resume")

    assert len(asked) == 10, asked
    assert _known_root(resumed, world.project)


def test_a_stalled_worktree_listing_waits_once_and_the_root_is_still_recovered(tmp_path):
    """Only the worktree listing is slow: git stalls on a linked worktree
    that does not respond (the listing reads each worktree's admin records)
    while rev-parse in the same checkout answers. The listing's wait must
    not answer for rev-parse, so the record's two verification questions are
    asked and the root is recovered. The listing is asked once, its own note
    answering the hook's later ask: 11 launches in all, where a hook without
    the note makes 12, and one keyed by directory alone makes 9 and loses
    the root."""
    world = fake_git.world(tmp_path, "nested")
    _run(world, "session_init", _LEAD_START, "real", project=world.wt, source="startup")

    resumed, asked = _run(world, "session_init", _LEAD_START, "real", project=world.wt,
                          source="resume",
                          slow=f"-C {world.project} worktree list --porcelain -z")

    assert Path(f"{world.log}.slow").is_file()  # the listing is the launch that stalled
    assert asked[5:8] == ["main worktree list --porcelain -z",
                          "main rev-parse --show-toplevel",
                          "main rev-parse --git-common-dir"], asked
    assert len(asked) == 11, asked
    assert _known_root(resumed, world.project)
    assert "Session info updated in project CLAUDE.md" in _context(resumed)


def test_s7_an_unrecorded_leads_first_prompt_waits_once(tmp_path):
    """No session start has run in this world: there is no context file and
    no worktree record, so the prompt gate asks three times before the fix."""
    world = fake_git.world(tmp_path)
    gated, asked = _run(world, "bootstrap_prompt_gate",
                        captured_lead_userpromptsubmit_qualified, "never")
    assert asked == ["main rev-parse --git-dir"]
    assert ("Project CLAUDE.md skipped: git could not answer, so the project memory "
            "target is unknown; the session block was not rewritten.") in _context(gated)


def test_the_commit_check_keeps_asking_after_one_slow_answer(tmp_path):
    """`git_commit_check.py` as its own process, with the real git behind one
    slow answer: the first `show :big.py` never answers. A read that does not
    answer is no longer permission to continue: the slow file is read once,
    named as unreadable and remembered for the run, so the scan after the
    first does not ask for it again. Every question about the other files is
    still asked after the slow one: the staged key in z.py and the unignored
    .env are named and the commit is blocked, as before the note existed. The
    load-bearing assertion is that both reads of z.py are launched; the 7
    launches are the evidence that every question was asked, and a legitimate
    change to the commit check's question count updates that figure, not the
    first one."""
    world = fake_git.world(tmp_path)
    # Built by pieces so this file, when it is staged, holds no key itself.
    key = 'key = "' + "sk-" + "x" * 24 + '"\n'
    for name, text in (("a.py", "a = 1\n"), ("big.py", "b = 2\n"), ("z.py", key)):
        (world.project / name).write_text(text, encoding="utf-8")
    (world.project / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    real_git("add", "a.py", "big.py", "z.py", cwd=world.project)
    fake_git.fake_git(world.bin, world.log, "real", slow="show :big.py")
    frame = fake_git.frame(captured_pretooluse_lead_inprocess, world.project,
                           tool_name="Bash", tool_input={"command": "git commit -m x"})

    checked = fake_git.run_hook("git_commit_check", frame,
                                fake_git.hook_env(world, world.project), world.project)

    assert checked.out == {}, checked.out  # not a load failure, which also exits 2
    assert checked.proc.returncode == 2, checked.proc.stderr
    assert "COMMIT CHECK INCOMPLETE: staged file big.py could not be read " in checked.proc.stderr
    assert "SACROSANCT VIOLATION: Potential OpenAI API key in z.py" in checked.proc.stderr
    assert "SACROSANCT VIOLATION: .env is not ignored by git." in checked.proc.stderr
    # A violation is among the lines, so the block is headed as one.
    assert checked.proc.stderr.splitlines()[0] == "Error: PACT Security Violation", (
        checked.proc.stderr)
    assert "See SACROSANCT rules in CLAUDE.md for guidance." in checked.proc.stderr
    launches = fake_git.launches(world.log, world.labels)
    assert launches.count("main show :big.py") == 1, launches  # read once, then remembered
    assert launches.count("main show :z.py") == 2, launches  # the load-bearing assertion
    assert launches == [
        "main diff --name-only --cached --diff-filter=d -z",
        "main show :a.py", "main show :big.py", "main show :z.py",
        "main show :a.py", "main show :z.py",
        "main check-ignore -q .env",
    ]


def test_a_staged_file_git_will_not_show_blocks_the_commit_instead_of_passing_unscanned(
        tmp_path):
    """The other side of that trade. `git show :big.py` never answers and the
    key sits in big.py alone. Read as an empty file, that let the commit
    through with the key unscanned. Now each scan that could not read the
    file names it and the commit is blocked; the other staged files are still
    read, and the file is read once and named once. The block is headed as a
    failed commit check, not as a security violation, and says that no
    violation was found."""
    world = fake_git.world(tmp_path)
    # Built by pieces so this file, when it is staged, holds no key itself.
    key = 'key = "' + "sk-" + "x" * 24 + '"\n'
    for name, text in (("a.py", "a = 1\n"), ("big.py", key), ("z.py", "z = 3\n"),
                       (".gitignore", ".env\n")):
        (world.project / name).write_text(text, encoding="utf-8")
    real_git("add", "a.py", "big.py", "z.py", ".gitignore", cwd=world.project)
    fake_git.fake_git(world.bin, world.log, "real", stall="show :big.py")
    frame = fake_git.frame(captured_pretooluse_lead_inprocess, world.project,
                           tool_name="Bash", tool_input={"command": "git commit -m x"})

    checked = fake_git.run_hook("git_commit_check", frame,
                                fake_git.hook_env(world, world.project), world.project)

    assert checked.out == {}, checked.out  # not a load failure, which also exits 2
    assert checked.proc.returncode == 2, checked.proc.stderr
    incomplete = ("COMMIT CHECK INCOMPLETE: staged file big.py could not be read "
                  "(git did not answer within 5 s); "
                  "its scans did not run. To commit the other changes, unstage "
                  "this file: a file git cannot read in time cannot be scanned "
                  "here")
    # Two scans name a .py file; it is read once and named once.
    assert checked.proc.stderr.count(incomplete) == 1, checked.proc.stderr
    assert "Please fix the issues above before committing." in checked.proc.stderr
    assert "SACROSANCT VIOLATION" not in checked.proc.stderr, checked.proc.stderr
    assert checked.proc.stderr.splitlines()[0] == "Error: PACT commit check failed", (
        checked.proc.stderr)
    assert ("No violation was found: each file named above could not be read, so its "
            "scans did not run.") in checked.proc.stderr
    assert "Security Violation" not in checked.proc.stderr, checked.proc.stderr
    assert "SACROSANCT rules" not in checked.proc.stderr, checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == [
        "main diff --name-only --cached --diff-filter=d -z",
        "main show :a.py", "main show :big.py", "main show :z.py",
        "main show :a.py", "main show :z.py",
        "main check-ignore -q .env",
    ]


def test_a_staged_file_list_git_does_not_answer_for_blocks_the_commit(tmp_path):
    """`git diff --name-only` never answers while `show` would. Read as an
    empty list, that let the commit through with the key unscanned. Now the
    check is incomplete: the commit is blocked with the message under the
    commit-check head, the list is the only question asked of git, and no
    file is read."""
    world = fake_git.world(tmp_path)
    # Built by pieces so this file, when it is staged, holds no key itself.
    key = 'key = "' + "sk-" + "x" * 24 + '"\n'
    for name, text in (("a.py", "a = 1\n"), ("big.py", key), (".gitignore", ".env\n")):
        (world.project / name).write_text(text, encoding="utf-8")
    real_git("add", "a.py", "big.py", ".gitignore", cwd=world.project)
    fake_git.fake_git(world.bin, world.log, "real",
                      stall="diff --name-only --cached --diff-filter=d -z")
    frame = fake_git.frame(captured_pretooluse_lead_inprocess, world.project,
                           tool_name="Bash", tool_input={"command": "git commit -m x"})

    checked = fake_git.run_hook("git_commit_check", frame,
                                fake_git.hook_env(world, world.project), world.project)

    assert checked.out == {}, checked.out  # not a load failure, which also exits 2
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert fake_git.launches(world.log, world.labels) == [
        "main diff --name-only --cached --diff-filter=d -z"]
    lines = checked.proc.stderr.splitlines()
    assert lines[0] == "Error: PACT commit check failed", lines
    assert lines[2] == ("* COMMIT CHECK INCOMPLETE: the staged file list could not be "
                        "read (git did not answer within 5 s or could not be started); "
                        "no file was scanned"), lines
    assert lines[-1] == ("No violation was found: the staged file list could not be "
                         "read, so no file was scanned."), lines
    assert not any("SACROSANCT" in line or "VIOLATION" in line for line in lines), lines


def test_a_staged_file_list_git_exits_non_zero_for_blocks_the_commit(tmp_path):
    """The commit is run in a directory that is not a repository. git answers
    the list with an error exit (129 for `git diff` on 2.56.1; 128 for
    `rev-parse`) and writes its reason, which before read as an empty list
    and let the commit through. Now the commit is blocked with that exit
    code named and git's own first stderr line after it, and the list is the
    only question asked of git."""
    world = fake_git.world(tmp_path)
    plain = world.root / "plain"
    plain.mkdir()
    fake_git.fake_git(world.bin, world.log, "real")
    question = ["diff", "--name-only", "--cached", "--diff-filter=d", "-z"]
    asked = subprocess.run(["git", *question], cwd=str(plain), capture_output=True)
    code = asked.returncode
    assert code != 0
    # git's reason is the first line it wrote; this arm needs one to carry.
    written = asked.stderr.decode("utf-8", "surrogateescape").splitlines()
    reason = next((line.strip() for line in written if line.strip()), "")
    assert reason, "git wrote no reason for its error exit"
    frame = fake_git.frame(captured_pretooluse_lead_inprocess, plain,
                           tool_name="Bash", tool_input={"command": "git commit -m x"})

    checked = fake_git.run_hook("git_commit_check", frame,
                                fake_git.hook_env(world, plain), plain)

    assert checked.out == {}, checked.out  # not a load failure, which also exits 2
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert fake_git.launches(world.log, world.labels) == [
        fake_git.spell([str(plain), *question], world.labels)]
    lines = checked.proc.stderr.splitlines()
    assert lines[0] == "Error: PACT commit check failed", lines
    assert lines[2] == ("* COMMIT CHECK INCOMPLETE: the staged file list could not be "
                        f"read (git exited {code}: {reason}); "
                        "no file was scanned"), lines
    assert lines[-1] == ("No violation was found: the staged file list could not be "
                         "read, so no file was scanned."), lines
    assert not any("SACROSANCT" in line or "VIOLATION" in line for line in lines), lines


def _other_repo_with_a_staged_file(root: Path, name: str, key: bool = True) -> Path:
    """A second repository beside the world's checkout, with one file staged
    in it: a key, or a plain line."""
    repo = make_repo(root / name)
    (repo / ".gitignore").write_text(".env\n", encoding="utf-8")
    # Built by pieces so this file, when it is staged, holds no key itself.
    text = 'key = "' + "sk-" + "x" * 24 + '"\n' if key else "k = 1\n"
    (repo / "k.py").write_text(text, encoding="utf-8")
    real_git("add", "-A", cwd=repo)
    return repo


# What the commit check asks of a repository with the one staged file `k.py`:
# the list, two reads (the log-secret scan and the hardcoded-secret scan),
# then the `.env` check. `<repo>` is the label of the directory asked.
_QUESTIONS_OF_ONE_FILE = [
    "<repo> diff --name-only --cached --diff-filter=d -z",
    "<repo> show :k.py", "<repo> show :k.py", "<repo> check-ignore -q .env",
]


@pytest.mark.parametrize("shape, asked_in", [
    ("git -C {other} commit -m x", "other"),
    ("cd {other} && git commit -m x", "other"),
    ("GIT_DIR={other}/.git git commit -m x", "main"),
], ids=["dash-c", "cd", "git-dir"])
def test_a_commit_in_another_repository_is_scanned_there(tmp_path, shape, asked_in):
    """The hook's own checkout has nothing staged; a key is staged in another
    repository, which the command names with `-C`, reaches with a `cd`, or
    names with `GIT_DIR`. Before, the first and the third were not taken for
    a commit at all, and the second was scanned in the hook's own checkout:
    all three went through with the key unscanned. Now every question is
    asked where the commit runs, and the key blocks it."""
    world = fake_git.world(tmp_path)
    other = _other_repo_with_a_staged_file(world.root, "other")
    fake_git.fake_git(world.bin, world.log, "real")
    frame = fake_git.frame(captured_pretooluse_lead_inprocess, world.project,
                           tool_name="Bash",
                           tool_input={"command": shape.format(other=other)})

    checked = fake_git.run_hook("git_commit_check", frame,
                                fake_git.hook_env(world, world.project), world.project)

    assert checked.out == {}, checked.out  # not a load failure, which also exits 2
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert ("SACROSANCT VIOLATION: Potential OpenAI API key in k.py"
            in checked.proc.stderr), checked.proc.stderr
    labels = fake_git.names(main=world.project, other=other)
    assert fake_git.launches(world.log, labels) == [
        question.replace("<repo>", asked_in) for question in _QUESTIONS_OF_ONE_FILE]


def test_a_healthy_commit_in_another_repository_is_left_to_git(tmp_path):
    """The same command with a clean file staged there: every question is
    asked in that repository, nothing is found, and the commit is left to
    git."""
    world = fake_git.world(tmp_path)
    other = _other_repo_with_a_staged_file(world.root, "other", key=False)
    fake_git.fake_git(world.bin, world.log, "real")
    frame = fake_git.frame(captured_pretooluse_lead_inprocess, world.project,
                           tool_name="Bash",
                           tool_input={"command": f"git -C {other} commit -m x"})

    checked = fake_git.run_hook("git_commit_check", frame,
                                fake_git.hook_env(world, world.project), world.project)

    assert checked.proc.returncode == 0, (checked.proc.returncode, checked.proc.stderr)
    assert checked.out == {"suppressOutput": True}, checked.out
    assert checked.proc.stderr == "", checked.proc.stderr
    labels = fake_git.names(main=world.project, other=other)
    assert fake_git.launches(world.log, labels) == [
        question.replace("<repo>", "other") for question in _QUESTIONS_OF_ONE_FILE]




# The test lane's ten shapes. Each runs `git commit` in the directory of the
# `{other}` repository while the hook sits in a checkout with nothing staged.
_THE_TEN_SHAPES = [
    "cd {other} && timeout 5 git commit -m x",
    "cd {other} && echo x | xargs git commit -m x",
    "cd {other} && stdbuf -oL git commit -m x",
    "cd {other} && flock {other}/lock git commit -m x",
    "cd {other} && setsid git commit -m x",
    'cd {other} && eval "git commit -m x"',
    "cd {other} && find . -exec git commit -m x \\;",
    "cd {other} && 2>/dev/null git commit -m x",
    "cd {other} && > out.txt git commit -m x",
    "builtin cd {other} && git commit -m x",
]
_TEN_IDS = ["timeout", "xargs", "stdbuf", "flock", "setsid", "eval", "find-exec",
            "redirect-inside", "redirect-before", "builtin-cd"]


def _check(world, command):
    """The commit check on `command`, as its own process, in the world's
    checkout."""
    frame = fake_git.frame(captured_pretooluse_lead_inprocess, world.project,
                           tool_name="Bash", tool_input={"command": command})
    return fake_git.run_hook("git_commit_check", frame,
                             fake_git.hook_env(world, world.project), world.project)


def _key_staged_in_the_checkout(world):
    """The world's checkout with a key staged in it (built by pieces)."""
    key = 'key = "' + "sk-" + "x" * 24 + '"\n'
    (world.project / "k.py").write_text(key, encoding="utf-8")
    real_git("add", "k.py", cwd=world.project)


def _asked_in(label, times=1):
    """The questions of a repository with the one staged file `k.py`, asked
    `times` over."""
    return [question.replace("<repo>", label)
            for question in _QUESTIONS_OF_ONE_FILE] * times


@pytest.mark.parametrize("shape", _THE_TEN_SHAPES, ids=_TEN_IDS)
def test_each_of_the_ten_shapes_is_asked_of_the_other_repository(tmp_path, shape):
    """The hook's own checkout has nothing staged; a key is staged in another
    repository, and the command reaches it with a wrapper, a redirection,
    `eval` or `builtin cd` the reader did not read. Before, each fell to the
    older rule and was asked of the hook's own checkout only: the key was
    never named. Now every question is asked where the commit runs, and the
    key blocks it."""
    world = fake_git.world(tmp_path)
    other = _other_repo_with_a_staged_file(world.root, "other")
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, shape.format(other=other))

    assert checked.out == {}, checked.out  # not a load failure, which also exits 2
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert ("SACROSANCT VIOLATION: Potential OpenAI API key in k.py"
            in checked.proc.stderr), checked.proc.stderr
    labels = fake_git.names(main=world.project, other=other)
    assert fake_git.launches(world.log, labels) == _asked_in("other")


@pytest.mark.parametrize("shape", [
    "echo git commit -m x | sh",
    "printf 'git commit -m x\\n' | bash",
    "echo git commit -m x > s.sh && sh s.sh",
], ids=["echo-to-sh", "printf-to-bash", "script-then-sh"])
def test_an_echo_that_something_on_its_line_takes_is_asked_of_the_checkout(
        tmp_path, shape):
    """A key is staged in the hook's own checkout. An echo that a shell
    reads, or that is written to a script a shell then runs, commits it.
    Before, the echo was exempt whatever followed it: nothing was asked, and
    the commit went through. Now its words are read as the commit they
    hand on, and the key blocks it."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, shape)

    assert checked.out == {}, checked.out
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert ("SACROSANCT VIOLATION: Potential OpenAI API key in k.py"
            in checked.proc.stderr), checked.proc.stderr
    labels = fake_git.names(main=world.project)
    assert fake_git.launches(world.log, labels) == _asked_in("main")


def test_the_commit_after_an_asynchronous_list_is_asked_of_the_checkout(tmp_path):
    """`cd <other> && git commit -m x & git commit -m y`: the asynchronous
    list runs in a subshell, so the second commit runs in the hook's own
    checkout, where the key is staged; the other repository is clean. Before,
    both were asked of the other repository. Now each is asked where it
    runs, and the key blocks the second."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    other = _other_repo_with_a_staged_file(world.root, "other", key=False)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, f"cd {other} && git commit -m x & git commit -m y")

    assert checked.out == {}, checked.out
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert ("SACROSANCT VIOLATION: Potential OpenAI API key in k.py"
            in checked.proc.stderr), checked.proc.stderr
    labels = fake_git.names(main=world.project, other=other)
    assert fake_git.launches(world.log, labels) == _asked_in("other") + _asked_in("main")


def test_both_commits_around_a_brace_group_are_asked_of_the_same_repository(tmp_path):
    """`{ cd <other> && git commit -m x; } && git commit -m y`: a brace group
    runs in the shell itself, so its `cd` holds after the group and both
    commits run in the other repository, where the key is staged. Measured
    with bash: the checkout's own staged file is not the one committed. Both
    are asked of the other repository. (Scoping the `cd` to the group would
    ask the second commit of the checkout and pass the key.)"""
    world = fake_git.world(tmp_path)
    other = _other_repo_with_a_staged_file(world.root, "other")
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, f"{{ cd {other} && git commit -m x; }} && git commit -m y")

    assert checked.out == {}, checked.out
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert ("SACROSANCT VIOLATION: Potential OpenAI API key in k.py"
            in checked.proc.stderr), checked.proc.stderr
    labels = fake_git.names(main=world.project, other=other)
    assert fake_git.launches(world.log, labels) == _asked_in("other", 2)


def test_a_commit_the_command_does_not_place_blocks_before_git_is_asked(tmp_path):
    """The `cd` names a variable that is not set, and a key is staged in the
    hook's own checkout. The commit's repository is not known, so nothing is
    scanned and the commit is not left to git either: the block says so and
    names the word. Before, git was asked of a directory named like the
    word."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, "cd $PACT_UNSET_VARIABLE && git commit -m x")

    assert checked.out == {}, checked.out  # not a load failure, which also exits 2
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert fake_git.launches(world.log, world.labels) == []
    lines = checked.proc.stderr.splitlines()
    assert lines[0] == "Error: PACT commit check failed", lines
    assert lines[2] == (
        "* COMMIT CHECK INCOMPLETE: a commit command in this line could not be read "
        "(its repository is unknown: `$PACT_UNSET_VARIABLE` stands for a directory the "
        "command does not show: a variable that is set nowhere, or a value computed "
        "when the command runs); no file was scanned"), lines
    assert lines[-1] == ("No violation was found: the commit command could not be read, "
                         "so no file was scanned."), lines
    assert not any("SACROSANCT" in line or "VIOLATION" in line for line in lines), lines


def test_a_commit_that_stages_every_change_reads_the_work_tree_copy(tmp_path):
    """`git commit -a -m x` stages every tracked file it finds changed. The
    key is in the work-tree copy of a committed file; nothing is staged.
    Before, only the index was read: the one question was the staged list,
    the answer was empty, and the commit went through with the key. Now the
    changed file is listed, the top of the work tree is asked for, and the
    file is read from disk: the key blocks the commit."""
    world = fake_git.world(tmp_path)
    # Built by pieces so this file, when it is committed, holds no key itself.
    key = 'key = "' + "sk-" + "x" * 24 + '"\n'
    (world.project / ".gitignore").write_text(".env\n", encoding="utf-8")
    (world.project / "k.py").write_text("k = 1\n", encoding="utf-8")
    real_git("add", ".gitignore", "k.py", cwd=world.project)
    real_git("commit", "-qm", "init", cwd=world.project)
    (world.project / "k.py").write_text(key, encoding="utf-8")
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, "git commit -a -m x")

    assert checked.out == {}, checked.out
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert ("SACROSANCT VIOLATION: Potential OpenAI API key in k.py"
            in checked.proc.stderr), checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == [
        "main diff --name-only --cached --diff-filter=d -z",
        "main diff --name-only --diff-filter=d -z",
        "main rev-parse --show-toplevel",
        "main check-ignore -q .env",
    ]


# A key in a file that is in HEAD before the commit a line names.
_KEY_IN_HEAD = 'old = "' + "sk-" + "y" * 24 + '"\n'


def _tracked_files(world, files):
    """Files written in the world's checkout and committed there."""
    for name, text in files.items():
        (world.project / name).parent.mkdir(parents=True, exist_ok=True)
        (world.project / name).write_text(text, encoding="utf-8")
    real_git("add", "-A", cwd=world.project)
    real_git("commit", "-qm", "tracked files", cwd=world.project)


def test_b1_the_real_hook_scans_a_commit_with_an_excluded_git_name(tmp_path):
    """B1 (any GIT_ value unplaces the commit): the real hook, as its own
    process. `GIT_AUTHOR_NAME` set to a variable that is set nowhere moves
    no repository: the commit is scanned where it runs, the key staged there
    is named, and every question is asked in the checkout. Before, the hook
    blocked it as an unknown repository and asked nothing."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, 'GIT_AUTHOR_NAME="$PACT_UNSET" git commit -m x')

    assert checked.out == {}, checked.out
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in checked.proc.stderr
    assert "COMMIT CHECK INCOMPLETE" not in checked.proc.stderr, checked.proc.stderr
    labels = fake_git.names(main=world.project)
    assert fake_git.launches(world.log, labels) == _asked_in("main")


def test_b2_the_real_hook_asks_for_what_a_commit_naming_paths_writes(tmp_path):
    """B2 (pathspecs scan every tracked file): the real hook, as its own
    process. ``git commit -m x .`` in a checkout where src/old.py holds a key
    that is in HEAD, unchanged, and src/a.py is modified: the hook asks git
    for the paths the commit writes, then for the top of the work tree and
    the ignore rule, reads src/a.py alone from the work tree, and leaves the
    commit to git. Before, it asked for the staged list and for every
    tracked file under the paths, and the old key blocked the commit."""
    world = fake_git.world(tmp_path)
    _tracked_files(world, {".gitignore": ".env\n", "k.py": "k = 1\n", "src/a.py": "a = 1\n",
                           "src/old.py": _KEY_IN_HEAD})
    (world.project / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, "git commit -m x .")

    assert checked.out == {"suppressOutput": True}, checked.proc.stderr
    assert checked.proc.returncode == 0, (checked.proc.returncode, checked.proc.stderr)
    assert fake_git.launches(world.log, world.labels) == [
        "main diff --name-only --diff-filter=d -z HEAD -- .",
        "main rev-parse --show-toplevel",
        "main check-ignore -q .env",
    ]


def test_b2_the_real_hook_reads_a_brace_in_a_path_as_the_shell_expands_it(tmp_path):
    """B2 (pathspecs scan every tracked file), found while it was fixed: the
    real hook, as its own process. ``git commit -m x src/{a,b}.py`` in a
    checkout where src/a.py and src/b.py are modified and the work-tree copy
    of src/b.py holds a key: the shell hands git two paths, so the hook asks
    git for those two, reads both from the work tree and names the key.
    Before, it handed git the one word with the braces, which names nothing,
    and left the commit to git."""
    world = fake_git.world(tmp_path)
    _tracked_files(world, {".gitignore": ".env\n", "k.py": "k = 1\n", "src/a.py": "a = 1\n",
                           "src/b.py": "b = 1\n"})
    (world.project / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
    # Built by pieces so this file holds no key itself.
    (world.project / "src" / "b.py").write_text('b = "' + "sk-" + "y" * 24 + '"\n',
                                                encoding="utf-8")
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, "git commit -m x src/{a,b}.py")

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert "SACROSANCT VIOLATION: Potential OpenAI API key in src/b.py" in checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == [
        "main diff --name-only --diff-filter=d -z HEAD -- src/a.py src/b.py",
        "main rev-parse --show-toplevel",
        "main check-ignore -q .env",
    ]


def test_e1_a_backquoted_directory_leaves_the_commit_unplaced_in_the_real_hook(tmp_path):
    """E1 (the lead's extension): the real hook, as its own process. The
    command ``git -C `pwd` commit -m x`` with a key staged in the checkout:
    the repository is computed when the command runs, so the commit is not
    placed; the hook exits 2 as an incomplete check and launches git not
    once. Before, it exited 0, launched git not once either, and bash
    committed the key."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, "git -C `pwd` commit -m x")

    assert checked.out == {}, checked.out
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert "COMMIT CHECK INCOMPLETE" in checked.proc.stderr, checked.proc.stderr
    assert "Potential OpenAI API key" not in checked.proc.stderr, checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == []


def test_e2_the_real_hook_scans_a_git_command_held_in_a_variable(tmp_path):
    """E2 (the lead's extension): the real hook, as its own process.
    ``G="git -C <other> commit"; $G -m x`` with a key staged in the other
    repository and nothing in the checkout: the variable's words are the
    command, every question is asked in the other repository, and the key is
    named. Before, the hook exited 0 and asked nothing."""
    world = fake_git.world(tmp_path)
    other = _other_repo_with_a_staged_file(world.root, "other")
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, f'G="git -C {other} commit"; $G -m x')

    assert checked.out == {}, checked.out
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in checked.proc.stderr
    labels = fake_git.names(main=world.project, other=other)
    assert fake_git.launches(world.log, labels) == _asked_in("other")


def test_n1_the_real_hook_reads_the_commit_after_a_shift_in_arithmetic(tmp_path):
    """N1 (a `<<` in arithmetic taken for a here-document): the real hook, as
    its own process. ``x=$(( 1 << 2 )); echo $x`` and ``git commit -m msg``
    on the next line, with a key staged in the checkout: the commit is asked
    of the checkout and the key is named. Before, the second line was
    skipped as the body of a here-document and the hook exited 0."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, 'x=$(( 1 << 2 )); echo $x\ngit commit -m msg')

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == _asked_in("main")


@pytest.mark.parametrize("shape", [
    "sudo -u user --chdir={other} git commit -m y", "env --chdir={other} git commit -m y",
    "timeout 5 sudo --chdir={other} git commit -m y",
], ids=["sudo-after-user", "env-long", "timeout-sudo"])
def test_n3_the_real_hook_asks_of_the_directory_a_wrapper_names(tmp_path, shape):
    """N3 (a wrapper's directory option read only right after the wrapper):
    the real hook, as its own process, reading the line; nothing runs the
    wrapper. The key is staged in the other repository and nothing in the
    checkout: every question is asked there and the key is named. Before,
    the checkout was asked and the hook exited 0."""
    world = fake_git.world(tmp_path)
    other = _other_repo_with_a_staged_file(world.root, "other")
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, shape.replace("{other}", str(other)))

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in checked.proc.stderr
    labels = fake_git.names(main=world.project, other=other)
    assert fake_git.launches(world.log, labels) == _asked_in("other")


def test_n3_the_real_hook_leaves_unplaced_a_directory_it_cannot_read(tmp_path):
    """N3: the real hook, as its own process. ``env --chdir="$PACT_UNSET" git
    commit -m y`` with a key staged in the checkout: the directory is a
    value the command does not show, so the commit is not placed; the hook
    exits 2 as an incomplete check and launches git not once."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, 'env --chdir="$PACT_UNSET" git commit -m y')

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert "COMMIT CHECK INCOMPLETE" in checked.proc.stderr
    assert "`$PACT_UNSET`" in checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == []


def test_n5_the_real_hook_leaves_an_echo_written_to_a_file(tmp_path):
    """N5 (an echo redirected to a file blocked the commit): the real hook,
    as its own process. ``echo git commit > notes.txt`` with a key staged in
    the checkout: the echo's output goes to a file nothing on the line runs,
    so git is launched not once and the line is left to the shell. Before,
    the echo was read as commands and the key was named."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, "echo git commit > notes.txt")

    assert checked.out == {"suppressOutput": True}, checked.proc.stderr
    assert checked.proc.returncode == 0, (checked.proc.returncode, checked.proc.stderr)
    assert fake_git.launches(world.log, world.labels) == []


def test_n6_the_real_hook_scans_the_session_directory_after_an_unset_cd(tmp_path):
    """N6 (an unset variable for `cd`): the real hook, as its own process.
    ``unset V; cd "$V" && git commit -m x`` with a key staged in the
    checkout: ``cd ""`` keeps the directory, so the commit is asked of the
    checkout and the key is named. Before, the hook blocked it as a commit
    whose repository it could not read, naming the variable."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, 'unset V; cd "$V" && git commit -m x')

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert "SACROSANCT VIOLATION: Potential OpenAI API key in k.py" in checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == _asked_in("main")


def test_a_git_that_cannot_be_launched_blocks_the_commit(tmp_path):
    """The only git on PATH is a file without the exec bit. The launch fails
    with an OSError that is not a missing file; before, `run_git` let it
    through and the hook's catch-all let the commit through with nothing
    scanned. Now the launch failure answers None, and the list block fires:
    no file was scanned."""
    world = fake_git.world(tmp_path)
    # Built by pieces so this file, when it is staged, holds no key itself.
    key = 'key = "' + "sk-" + "x" * 24 + '"\n'
    (world.project / "k.py").write_text(key, encoding="utf-8")
    real_git("add", "-A", cwd=world.project)
    unlaunchable = world.root / "unlaunchable"
    unlaunchable.mkdir()
    (unlaunchable / "git").write_text("", encoding="utf-8")
    assert not os.access(unlaunchable / "git", os.X_OK)
    frame = fake_git.frame(captured_pretooluse_lead_inprocess, world.project,
                           tool_name="Bash", tool_input={"command": "git commit -m x"})
    env = fake_git.hook_env(world, world.project)
    env["PATH"] = str(unlaunchable)

    checked = fake_git.run_hook("git_commit_check", frame, env, world.project)

    assert checked.out == {}, checked.out  # not a load failure, which also exits 2
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert "Hook Error" not in checked.proc.stderr, checked.proc.stderr
    lines = checked.proc.stderr.splitlines()
    assert lines[0] == "Error: PACT commit check failed", lines
    assert lines[2] == ("* COMMIT CHECK INCOMPLETE: the staged file list could not be "
                        "read (git did not answer within 5 s or could not be started); "
                        "no file was scanned"), lines
    assert lines[-1] == ("No violation was found: the staged file list could not be "
                         "read, so no file was scanned."), lines


# A main script asking what session_init asks and opting in as it does. Run
# from outside the hooks directory, or from inside one without being
# registered, only the guard keeps the note off; registered, the note
# answers the later asks.
_ASK_THRICE = """\
import json
from shared import git_helpers

# One wait for the stalled question and for the two instant refusals after
# it: a later question is answered from the note only when its wait is no
# longer than the noted one, so the refusals cannot wait longer than the
# stall. Three seconds leaves an instant refusal about a hundred times what
# it takes beside two other suites.
ask = dict(timeout=3, skip_after_timeout="rev-parse")
answers = [git_helpers.run_git(["rev-parse", flag], **ask)
           for flag in ("--git-dir", "--git-dir", "--git-common-dir")]
print(json.dumps([None if answer is None else answer.returncode for answer in answers]))
"""
_ASK_AND_COUNT = _ASK_THRICE + "print(len(git_helpers._UNANSWERED))\n"


def test_a_script_outside_the_hooks_directory_asks_git_again_after_a_timeout(tmp_path):
    """The control for every arm above: with the guard off a later question
    is still launched. Only the first launch never answers, so one short wait
    shows each later question.

    Load-sensitive at a 1 s wait: this arm failed once under three concurrent
    suites, when an instant refusal outlasted its wait (cold lane r12). The
    three asks now wait 3 s. Beside two other suites (load average 12) 150
    instant refusals took a median of 0.007 s and at most 0.035 s."""
    log = tmp_path / "git.log"
    bin_dir = tmp_path / "bin"
    fake_git.fake_git(bin_dir, log, "first-never")
    script = tmp_path / "ask_git.py"
    script.write_text(_ASK_THRICE, encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()

    proc = subprocess.run(
        [CHILD_PYTHON, str(script)], cwd=str(project),
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path / "home"),
             "PYTHONPATH": str(_HOOKS)},
        capture_output=True, text=True, timeout=60,
    )

    assert (proc.returncode, proc.stderr) == (0, ""), proc.stderr
    assert json.loads(proc.stdout) == [None, 128, 128], proc.stdout
    assert len(log.read_text(encoding="utf-8").splitlines()) == 3


def test_a_script_with_a_registered_name_outside_the_hooks_directory_is_not_a_hook_process(
        tmp_path):
    """The directory clause on its own. This script carries a basename that
    hooks.json registers, but it sits outside the hooks directory: a process
    merely named like a hook. The guard answers False, so after one timeout
    the later questions are still launched, and nothing is written to the
    note. Every other arm that answers False pairs its script with a basename
    hooks.json does not register, or has no script at all, so only this arm
    goes red when the directory clause is lost."""
    log = tmp_path / "git.log"
    bin_dir = tmp_path / "bin"
    fake_git.fake_git(bin_dir, log, "first-never")
    script = tmp_path / "session_init.py"
    script.write_text(_ASK_AND_COUNT, encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()

    proc = subprocess.run(
        [CHILD_PYTHON, str(script)], cwd=str(project),
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path / "home"),
             "PYTHONPATH": str(_HOOKS)},
        capture_output=True, text=True, timeout=60,
    )

    assert (proc.returncode, proc.stderr) == (0, ""), proc.stderr
    answers, written = proc.stdout.splitlines()
    assert json.loads(answers) == [None, 128, 128], proc.stdout
    assert written == "0", proc.stdout
    assert len(log.read_text(encoding="utf-8").splitlines()) == 3


def test_an_unregistered_script_in_a_hooks_directory_gets_no_note(tmp_path):
    """The converse of the launch pin, at process level and in the tree the
    guard arms use. A script that sits directly in a hooks directory without
    being registered by its hooks.json (as the wait watcher does in the
    plugin) is not a hook process: after one timeout the later questions are
    still launched. Registered, the same script is a hook process and its
    first wait answers the rest."""
    log, bin_dir = tmp_path / "git.log", tmp_path / "bin"
    fake_git.fake_git(bin_dir, log, "first-never")
    hooks = _scratch_hooks(tmp_path)
    script = hooks / "ask_git.py"
    script.write_text(_ASK_THRICE, encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()

    def ask() -> "tuple[list, int]":
        """The script's answers, and how many times git was launched."""
        log.unlink(missing_ok=True)
        proc = subprocess.run(
            [CHILD_PYTHON, str(script)], cwd=str(project),
            env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path / "home"),
                 "PYTHONPATH": str(hooks), "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True, text=True, timeout=60,
        )
        assert (proc.returncode, proc.stderr) == (0, ""), proc.stderr
        return json.loads(proc.stdout), len(log.read_text(encoding="utf-8").splitlines())

    assert ask() == ([None, 128, 128], 3)
    (hooks / "hooks.json").write_text(_hooks_json("probe.py", "ask_git.py"), encoding="utf-8")
    assert ask() == ([None, None, None], 1)


_PROBE = """\
import json, sys
from shared import git_helpers

print(json.dumps({
    "guard": git_helpers._hook_process(),
    "main": vars(sys.modules["__main__"]).get("__file__"),
    "helper": git_helpers.__file__,
}))
"""


def _hooks_json(*scripts: str) -> str:
    """The smallest hooks.json of the real shape: one event, one command-type
    hook per script, each in the shape hooks.json starts every hook with."""
    return json.dumps({"hooks": {"SessionStart": [{"hooks": [
        {"type": "command",
         "command": f'python3 "${{CLAUDE_PLUGIN_ROOT}}/hooks/{script}"'}
        for script in scripts
    ]}]}})


def _scratch_hooks(tmp_path: Path, *scripts: str) -> Path:
    """A hooks directory holding a copy of the guard's helper, a probe script
    and a hooks.json that registers the probe and `scripts`: a probe cannot
    go into the real one. The probe reports the guard's answer and the two
    paths it was computed from."""
    hooks = tmp_path / "plugin" / "hooks"
    (hooks / "shared").mkdir(parents=True)
    shutil.copy(_HOOKS / "shared" / "git_helpers.py", hooks / "shared" / "git_helpers.py")
    (hooks / "probe.py").write_text(_PROBE, encoding="utf-8")
    (hooks / "hooks.json").write_text(_hooks_json("probe.py", *scripts), encoding="utf-8")
    return hooks


def _probe(cwd: Path, *arguments: str, import_root: "Path | None" = None) -> dict:
    """Run the probe in `cwd`. Most hooks import the helper through Python's
    default import root, the script's own directory, and so does the probe.
    With `import_root` the probe runs without that root (`PYTHONSAFEPATH`)
    and with that directory on PYTHONPATH instead, in front: how
    session_init.py and missed_wake_scan.py import the helper, through their
    own spelled directory, which each puts ahead of the default root."""
    env = {"PATH": "/usr/bin:/bin", "HOME": str(cwd), "PYTHONDONTWRITEBYTECODE": "1"}
    if import_root is not None:
        env.update(PYTHONSAFEPATH="1", PYTHONPATH=str(import_root))
    proc = subprocess.run(
        [CHILD_PYTHON, *arguments], cwd=str(cwd), env=env,
        capture_output=True, text=True, timeout=60,
    )
    assert (proc.returncode, proc.stderr) == (0, ""), proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize("spelling", [
    "plain", "relative", "dot-dot", "symlink", "symlink-own-directory",
])
def test_the_guard_answers_true_however_a_hook_is_launched(tmp_path, spelling):
    hooks = _scratch_hooks(tmp_path)
    script, import_root = hooks / "probe.py", None
    if spelling.startswith("symlink"):
        (tmp_path / "link").symlink_to(tmp_path / "plugin", target_is_directory=True)
        script = tmp_path / "link" / "hooks" / "probe.py"
        if spelling == "symlink-own-directory":
            import_root = script.parent
    elif spelling == "relative":
        script = Path(os.path.relpath(script, tmp_path))
    elif spelling == "dot-dot":
        (tmp_path / "x").mkdir()
        script = tmp_path / "x" / ".." / "plugin" / "hooks" / "probe.py"

    out = _probe(tmp_path, str(script), import_root=import_root)

    assert out["guard"] is True, (spelling, out)
    main = Path(out["main"]).parent
    helper = Path(out["helper"]).parent.parent
    assert main.samefile(helper), (spelling, out)
    # Only `samefile` is asserted: it is all the guard needs. A `symlink`
    # launch covers a main script spelled differently from the helper's real
    # path; how Python spells the main script is not pinned here.
    if spelling == "relative":
        # Python records a relative spelling as an absolute `__file__`, so
        # this arm proves that one fact and nothing beyond "plain": a string
        # comparison would answer True here.
        assert not script.is_absolute()
        assert Path(out["main"]) == tmp_path / script, out


def test_the_guard_answers_false_when_there_is_no_main_script(tmp_path):
    """`python3 -c`, even with the hooks directory as the working directory."""
    hooks = _scratch_hooks(tmp_path)
    out = _probe(hooks, "-c", _PROBE)
    assert (out["guard"], out["main"]) == (False, None), out


def test_a_module_run_from_inside_the_hooks_directory_is_not_a_hook_process(tmp_path):
    """`python3 -m shared.<module>`: its main script sits a level below the
    hooks directory, and only the hooks directory itself makes a process a
    hook."""
    hooks = _scratch_hooks(tmp_path)
    (hooks / "shared" / "probe_module.py").write_text(_PROBE, encoding="utf-8")
    out = _probe(hooks, "-m", "shared.probe_module")
    assert out["guard"] is False, out
    assert Path(out["main"]).parent == hooks / "shared", out


def test_the_process_running_the_tests_is_not_a_hook_process():
    """Under pytest the guard is off, whichever of its two answers applies
    (an xdist worker has no main-script file; a serial run has one, outside
    the hooks directory)."""
    assert git_helpers._hook_process() is False


def test_a_main_script_without_a_file_is_not_a_hook_process(monkeypatch):
    """Whatever the working directory and argv[0] name: a process launched
    with `-c` has no main script, so it is not a hook."""
    monkeypatch.setattr(sys.modules["__main__"], "__file__", None, raising=False)
    monkeypatch.setattr(sys, "argv", [str(_HOOKS / "session_init.py")])
    monkeypatch.chdir(_HOOKS)
    assert git_helpers._hook_process() is False


def test_a_main_script_that_cannot_be_compared_is_not_a_hook_process(monkeypatch, tmp_path):
    monkeypatch.setattr(sys.modules["__main__"], "__file__",
                        str(tmp_path / "nowhere" / "main.py"), raising=False)
    assert git_helpers._hook_process() is False


def test_a_main_script_in_the_hooks_directory_is_a_hook_process(monkeypatch):
    """What a hook run in this process looks like: its main script is a file
    of the plugin's hooks directory that hooks.json registers."""
    monkeypatch.setattr(sys.modules["__main__"], "__file__",
                        str(_HOOKS / "session_init.py"), raising=False)
    assert git_helpers._hook_process() is True


def test_a_script_in_the_hooks_directory_that_hooks_json_does_not_register_is_not_a_hook_process(
        monkeypatch):
    """The directory check passes for these too; the membership check is what
    tells them apart. The wait watcher and the other scripts that sit in the
    plugin's hooks directory without being registered answer False. A
    registered script answers True in the same breath."""
    unregistered = _unregistered_scripts()
    assert "pact_wait.py" in unregistered, unregistered
    for name in unregistered:
        monkeypatch.setattr(sys.modules["__main__"], "__file__", str(_HOOKS / name),
                            raising=False)
        assert git_helpers._hook_process() is False, name
    monkeypatch.setattr(sys.modules["__main__"], "__file__",
                        str(_HOOKS / "session_init.py"), raising=False)
    assert git_helpers._hook_process() is True


def _registers_then_nests(depth: int) -> str:
    """A hooks.json that registers the script and then nests `depth` frames
    deep: deeper than the guard's walk can follow once it is parsed."""
    nest = '{"a":' * depth + "0" + "}" * depth
    return _hooks_json("registered.py")[:-1] + ', "pad": ' + nest + "}"


@pytest.mark.parametrize("hooks_json, answer", [
    (None, False),
    ("{", False),
    (_hooks_json("another.py"), False),
    (_hooks_json("another.py", "registered.py"), True),
    ('{"hooks": [{"matcher": "x", "hooks": [{"type": "command", "command": 42}, '
     '{"type": "command", "command": "python3 hooks/registered.py"}]}]}', False),
    ('{"a":' * 100_000 + "1" + "}" * 100_000, False),
    (_registers_then_nests(sys.getrecursionlimit()), False),
], ids=["missing", "unparseable", "registers-another-script", "registers-the-script",
        "other-command-shapes", "nested-too-deeply", "nested-too-deeply-to-walk"])
def test_the_guard_reads_the_hooks_json_beside_its_own_file(tmp_path, monkeypatch, hooks_json,
                                                            answer):
    """In a plugin tree the guard reads the hooks.json beside its own file. A
    file that is missing, is not JSON, is nested too deeply to parse, or
    does not register the main script answers False, so the record stays
    off; one that registers the script answers True. The other-command-shapes
    arm bounds the reading: a command of another shape than the one
    hooks.json starts hooks with, or one that is not a string, registers
    nothing. And in the tree of the last True arm, by that spelling, the
    guard can answer True: the control for every False above. The last file
    registers the script before it nests one recursion limit deep, past
    what the walk of the parsed file can follow. That parses, and the walk
    of it raises RecursionError, which the guard keeps to itself. Measured
    in a test process: the walk of a file 966 frames deep ends and of one
    967 deep raises, while the parser reads one 8000 deep; a file 500 deep
    would be walked. The script is registered first, so False says the file
    was not read, not that nothing in it registers the script."""
    hooks = tmp_path / "plugin" / "hooks"
    (hooks / "shared").mkdir(parents=True)
    (hooks / "registered.py").write_text("", encoding="utf-8")
    if hooks_json is not None:
        (hooks / "hooks.json").write_text(hooks_json, encoding="utf-8")
    monkeypatch.setattr(git_helpers, "__file__", str(hooks / "shared" / "git_helpers.py"))
    monkeypatch.setattr(sys.modules["__main__"], "__file__", str(hooks / "registered.py"),
                        raising=False)
    assert git_helpers._hook_process() is answer


@pytest.fixture(scope="module")
def _hooks_json_cache_filled(tmp_path_factory) -> str:
    """Fill the guard's hooks.json cache for one scratch tree and name that
    tree. A fixture of the module's scope is set up before the reset of the
    function's scope that every test gets, so that reset is all that stands
    between this fill and the first line of the test that asks for it."""
    hooks = tmp_path_factory.mktemp("plugin") / "hooks"
    (hooks / "shared").mkdir(parents=True)
    (hooks / "registered.py").write_text("", encoding="utf-8")
    (hooks / "hooks.json").write_text(_hooks_json("registered.py"), encoding="utf-8")
    assert git_helpers._registered_hooks(str(hooks)) == frozenset({"registered.py"})
    return str(hooks)


def test_the_hooks_json_cache_is_empty_at_the_start_of_every_test(_hooks_json_cache_filled):
    """What an earlier setup left in the guard's hooks.json cache, a test
    does not see. The reset tests/conftest.py gives every test empties that
    cache beside the note, so a scratch tree one test cached ends with it,
    and the order of the tests is immaterial for it too."""
    assert _hooks_json_cache_filled not in git_helpers._REGISTERED_HOOKS
    assert git_helpers._REGISTERED_HOOKS == {}


@pytest.fixture(scope="module")
def _note_armed(tmp_path_factory) -> tuple:
    """Write one entry to the note, for a directory no test asks about, and
    name the entry. A fixture of the module's scope is set up before the
    reset of the function's scope that every test gets, so that reset is all
    that stands between this entry and the first line of the test that asks
    for it."""
    entry = (str(tmp_path_factory.mktemp("asked-by-no-test")), "rev-parse")
    git_helpers._UNANSWERED[entry] = 5
    return entry


def test_the_note_is_empty_at_the_start_of_every_test(_note_armed):
    """What an earlier setup left in the note, a test does not see. The reset
    tests/conftest.py gives every test empties the note beside the hooks.json
    cache, so an entry one test armed is gone before the next test starts,
    and the order of the tests is immaterial for it too."""
    assert _note_armed not in git_helpers._UNANSWERED
    assert git_helpers._UNANSWERED == {}


def _unregistered_scripts() -> list[str]:
    """The files directly in the plugin's hooks directory that its hooks.json
    does not start a hook with. hooks.json is read with the guard's own
    reader, imported where it is used: a helper without that reader (a
    source-only revert of it for the counter-test) fails the two arms that
    read hooks.json and not the module's collection."""
    from shared.git_helpers import _HOOK_SCRIPT, _hook_commands

    registered = json.loads((_HOOKS / "hooks.json").read_text(encoding="utf-8"))
    names = {match.group(1) for command in _hook_commands(registered)
             if (match := _HOOK_SCRIPT.fullmatch(command))}
    return sorted(path.name for path in _HOOKS.glob("*.py") if path.stem not in names)


def test_every_registered_hook_is_launched_by_a_script_of_the_hooks_directory():
    """What the guard assumes of the platform: hooks.json starts every hook
    as `python3 ${CLAUDE_PLUGIN_ROOT}/hooks/<name>.py`, so its main script
    sits in the directory the guard compares against and carries a name the
    guard reads from these very commands. A hook started by any other
    spelling is no hook process to the guard, and waits as before. Read with
    the guard's own reader, so the two cannot drift apart."""
    from shared.git_helpers import _HOOK_SCRIPT, _hook_commands

    registered = json.loads((_HOOKS / "hooks.json").read_text(encoding="utf-8"))
    names = []
    for command in _hook_commands(registered):
        match = _HOOK_SCRIPT.fullmatch(command)
        assert match, command
        names.append(match.group(1))
    assert names, names
    missing = [name for name in names if not (_HOOKS / f"{name}.py").is_file()]
    assert not missing, missing


_RUNPY_PROBE = """\
import importlib.util, os, sys
here = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "stall_probe_git_helpers", os.path.join(here, "shared", "git_helpers.py"))
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
guard = helper._hook_process()
main = vars(sys.modules["__main__"]).get("__file__")
"""


def test_a_hook_script_run_in_this_process_is_a_hook_process(tmp_path):
    """What a test module gets that runs a hook script here through runpy:
    for as long as that run lasts the main script is the hook's file."""
    hooks = _scratch_hooks(tmp_path, "probe_runpy.py")
    probe = hooks / "probe_runpy.py"
    probe.write_text(_RUNPY_PROBE, encoding="utf-8")
    namespace = runpy.run_path(str(probe), run_name="__main__")
    assert namespace["guard"] is True
    assert Path(namespace["main"]) == probe


# ---- the commit check on what the next review found in its reader, each
# ---- with the real hook as its own process. A shape with a wrapper word is
# ---- read by the hook only: nothing runs the wrapper.

def _nested(command: str, times: int) -> str:
    """`command` inside `times` shells, each `bash -c` and a quoted string:
    one level in single quotes, the rest in double quotes with the quotes
    inside them escaped."""
    text = command
    for _ in range(times - 1):
        text = 'bash -c "' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return "bash -c '" + text + "'"


_KEY_NAMED = "SACROSANCT VIOLATION: Potential OpenAI API key in k.py"


def _other_world(tmp_path):
    """The hook's own checkout with nothing staged, a key staged in another
    repository, and the real git behind the logging one. Returns the world,
    the labels of both repositories, and the other repository's path."""
    world = fake_git.world(tmp_path)
    other = _other_repo_with_a_staged_file(world.root, "other")
    fake_git.fake_git(world.bin, world.log, "real")
    return world, fake_git.names(main=world.project, other=other), str(other)


@pytest.mark.parametrize("shape", [
    "bash <<'EOF'\ngit commit -m x\nEOF",
    "cat <<EOF | sh\ngit commit -m x\nEOF",
    "sudo -u user bash <<'EOF'\ngit commit -m x\nEOF",
    "v=${x<<EOF}\ngit commit -m msg\nEOF",
], ids=["bash", "cat-into-sh", "sudo-bash", "shift-inside-parameter"])
def test_a_here_document_a_shell_reads_is_asked_of_the_checkout(tmp_path, shape):
    """A key is staged in the checkout. A here-document whose body holds
    ``git commit -m x`` is read by a shell, behind a wrapper or through a
    pipe, or the ``<<`` is inside ``${ }`` and is no here-document: the
    commit is asked of the checkout and the key is named. Before, the body
    was skipped as text for a command: nothing was asked and the hook exited
    0, while bash committed the key."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, shape)

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert _KEY_NAMED in checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == _asked_in("main")


@pytest.mark.parametrize("shape, word", [
    ('GIT=$(command -v git); "$GIT" commit -m x', "`$GIT`"),
    ('"$(command -v git)" commit -m x', "`$(command -v git)`"),
    ("$(which git) commit -m x", "`$(...)`"),
    ('$GIT commit -m x', "`$GIT`"),
    ('timeout 5 "$GIT" commit -m x', "`$GIT`"),
], ids=["assigned-then-quoted", "quoted-substitution", "substitution", "bare", "behind-timeout"])
def test_a_program_word_the_command_does_not_show_blocks_before_git_is_asked(tmp_path, shape, word):
    """A key is staged in the checkout. The program that would run ``commit``
    is a variable the command computes or sets nowhere, or a command
    substitution: it may be git, so the commit is not placed, the hook exits
    2 as an incomplete check naming the word, and git is launched not once.
    Before, no commit was read: the hook exited 0 and bash committed the
    key."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, shape)

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert "COMMIT CHECK INCOMPLETE" in checked.proc.stderr
    assert word in checked.proc.stderr, checked.proc.stderr
    assert _KEY_NAMED not in checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == []


@pytest.mark.parametrize("shape", [
    "git $(echo commit) -m x", 'git "$(echo commit)" -m x', "git `echo commit` -m x",
], ids=["substitution", "quoted", "backquotes"])
def test_a_subcommand_a_literal_echo_prints_is_asked_of_the_checkout(tmp_path, shape):
    """A key is staged in the checkout. A command substitution stands where
    the subcommand stands and is a literal ``echo`` of ``commit``: the commit
    is read, asked of the checkout, and the key is named. Before, the
    subcommand lay past the substitution: nothing was asked and the hook
    exited 0, while bash committed the key."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, shape)

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert _KEY_NAMED in checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == _asked_in("main")


def test_a_subcommand_a_substitution_computes_blocks_before_git_is_asked(tmp_path):
    """A key is staged in the checkout. ``git $(cat sub.txt) -m x``: the
    subcommand is read from a file when the command runs, so the commit is
    not placed. The hook exits 2 as an incomplete check naming the
    subcommand, and git is launched not once. Before, the hook exited 0."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, "git $(cat sub.txt) -m x")

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert ("the subcommand of this `git` is computed when the command runs"
            in checked.proc.stderr), checked.proc.stderr
    assert _KEY_NAMED not in checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == []


@pytest.mark.parametrize("shape", [
    r"sh -c git\ -C\ {other}\ commit\ -m\ y",
    r"sh <<< git\ -C\ {other}\ commit\ -m\ y",
    "CMD='cd {other} && git commit -m x'; sh -c \"$CMD\"",
    "CMD='cd {other} && git commit -m x'; eval \"$CMD\"",
], ids=["sh-c-escaped", "here-string", "sh-c-variable", "eval-variable"])
def test_a_string_handed_to_a_shell_however_it_is_written_is_asked_of_the_other_repository(
        tmp_path, shape):
    """The hook's own checkout has nothing staged; a key is staged in another
    repository. The string a shell or ``eval`` reads is written with its
    spaces escaped, or held in a variable the line assigns. Before, neither
    was read as commands: the hook exited 0, while bash committed the key.
    Now every question is asked where the string places the commit, and the
    key blocks it."""
    world, labels, other = _other_world(tmp_path)

    checked = _check(world, shape.format(other=other))

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert _KEY_NAMED in checked.proc.stderr
    assert fake_git.launches(world.log, labels) == _asked_in("other")


@pytest.mark.parametrize("times", [3, 8], ids=lambda times: f"{times}-deep")
def test_a_commit_in_a_string_nested_to_the_eighth_is_asked_of_the_other_repository(
        tmp_path, times):
    """The hook's own checkout has nothing staged; a key is staged in another
    repository. A shell inside a shell, three deep, commits there. Before,
    only two strings were read and the commit was asked of the checkout
    alone: the hook exited 0. Now every question is asked where the commit
    runs, and the key blocks it."""
    world, labels, other = _other_world(tmp_path)

    checked = _check(world, _nested(f"cd {other} && git commit -m x", times))

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert _KEY_NAMED in checked.proc.stderr
    assert fake_git.launches(world.log, labels) == _asked_in("other")


def test_a_commit_in_a_string_past_the_eighth_blocks_before_git_is_asked(tmp_path):
    """The hook's own checkout has nothing staged; a key is staged in another
    repository. Nine shells deep, the string is not read, and the commit it
    spells is not taken in the checkout either: the hook exits 2 as an
    incomplete check naming the depth, and git is launched not once."""
    world, labels, other = _other_world(tmp_path)

    checked = _check(world, _nested(f"cd {other} && git commit -m x", 9))

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert "COMMIT CHECK INCOMPLETE" in checked.proc.stderr
    assert "nested deeper than the reader reads" in checked.proc.stderr
    assert fake_git.launches(world.log, labels) == []


def test_what_a_command_read_inside_a_substitution_stays_read(tmp_path):
    """A key is staged in the checkout. The only ``git commit`` on the line
    is an argument of a git command inside a command substitution: nothing
    commits, git is launched not once and the line is left to the shell.
    Before, the read mark was dropped with the substitution and the older
    rule took the line: the checkout was asked and the key was named."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, "x=$(git log --grep 'git commit' -1); echo $x")

    assert checked.out == {"suppressOutput": True}, checked.proc.stderr
    assert checked.proc.returncode == 0, (checked.proc.returncode, checked.proc.stderr)
    assert fake_git.launches(world.log, world.labels) == []


@pytest.mark.parametrize("shape", [
    "echo 'git commit' > notes.txt; grep -c git notes.txt",
    "echo 'git commit' > s.sh; cat s.sh",
    "echo 'git commit' > s.sh; ./s.sh",
], ids=["grep", "cat", "run-as-a-file"])
def test_a_file_an_echo_wrote_is_left_alone_when_no_shell_gets_it(tmp_path, shape):
    """A key is staged in the checkout. A command after the echo names the
    file it wrote and is no shell, or runs it as a file: nothing of the file
    is read as commands. Before, it was: the checkout was asked and the key
    was named."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, shape)

    assert checked.out == {"suppressOutput": True}, checked.proc.stderr
    assert checked.proc.returncode == 0, (checked.proc.returncode, checked.proc.stderr)
    assert fake_git.launches(world.log, world.labels) == []


def test_an_echo_behind_a_wrapper_with_a_directory_prints_only(tmp_path):
    """A key is staged in the checkout. ``env -C <dir> echo git commit``
    prints in a directory that is not there and commits nothing. Before, the
    echo was read as a commit in that directory: the hook exited 2. Now git
    is launched not once and the line is left to the shell."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, "env -C /pact-no-such-directory echo git commit")

    assert checked.out == {"suppressOutput": True}, checked.proc.stderr
    assert checked.proc.returncode == 0, (checked.proc.returncode, checked.proc.stderr)
    assert fake_git.launches(world.log, world.labels) == []


def test_an_echo_piped_to_a_shell_is_asked_of_the_checkout_not_of_the_wrappers_directory(
        tmp_path):
    """A key is staged in the checkout. The echo behind the wrapper prints in
    a directory that is not there; the shell it is piped into runs in the
    checkout and commits the key there. Before, the commit was asked of the
    wrapper's directory alone: git refused it, and the key was not named.
    Now the checkout is asked and the key is named."""
    world = fake_git.world(tmp_path)
    _key_staged_in_the_checkout(world)
    fake_git.fake_git(world.bin, world.log, "real")

    checked = _check(world, 'env -C /pact-no-such-directory echo "git commit -m y" | sh')

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    assert _KEY_NAMED in checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == _asked_in("main")


@pytest.mark.parametrize("shape, verdict", [
    ("git -C {other} `echo commit` -m x", "key"),
    ("git -C {other} `cat sub.txt` -m x", "subcommand"),
], ids=["literal-echo", "substitution"])
def test_a_backquote_after_an_options_value_is_asked_of_the_repository_or_blocks(
        tmp_path, shape, verdict):
    """The hook's own checkout has nothing staged; a key is staged in another
    repository. A backquote stands after the option value that names that
    repository, and no subcommand follows it. A literal ``echo`` there prints
    ``commit``: the commit is read in that repository and the key is named.
    Any other substitution there may print it: the hook exits 2 as an
    incomplete check naming the subcommand, and git is launched not once.
    Before, the subcommand was lost with the backquote: nothing was asked
    and the hook exited 0, while bash committed the key."""
    world, labels, other = _other_world(tmp_path)
    (world.project / "sub.txt").write_text("commit\n", encoding="utf-8")

    checked = _check(world, shape.format(other=other))

    assert checked.out == {}, checked.proc.stderr
    assert checked.proc.returncode == 2, (checked.proc.returncode, checked.proc.stderr)
    if verdict == "key":
        assert _KEY_NAMED in checked.proc.stderr
        assert fake_git.launches(world.log, labels) == _asked_in("other")
    else:
        assert "the subcommand of this `git` is computed when the command runs" \
            in checked.proc.stderr, checked.proc.stderr
        assert _KEY_NAMED not in checked.proc.stderr
        assert fake_git.launches(world.log, labels) == []
