"""
Location: pact-plugin/tests/test_session_hooks_git_stall.py
Summary: The session hooks, each run as its own process with a `git` on PATH
         that logs every launch. A checkout whose git does not answer costs
         one wait per directory inside one hook process (it cost three and
         four), says the same decline as before and writes nothing; a worktree
         listing that stalls alone costs its one wait and the root is still
         recovered; healthy and fast-refusing runs ask exactly what they asked
         before; the note is off outside a hook process and on for every
         spelling a hook is launched with; and the commit check, which reads
         None as permission to continue, keeps asking after one slow answer.
Used by: pytest. Real hook scripts and real repositories; the fake git is
         tests/fixtures/fake_git.py, the frames tests/fixtures/role_frames.py.
         No resolver is patched. About 32 s of real waits: six runs of about
         5 s (three blocked session or prompt hooks, the commit check, a
         start stalled by an include FIFO and a resume stalled in its worktree
         listing) and one of 1 s.
         This module never raises git's timeout exception in this process and
         never replaces `subprocess.run`: it runs a hook script in this
         process, where the guard answers True, so either would arm the note
         for later tests (the census lives in
         tests/test_git_unanswered_note.py).

Counter-test, measured by a source-only revert of the note (both production
files, git_helpers.py and project_scope.py, restored from the base commit,
these tests left in place):
  this file alone (26 tests): 17 failed, 9 passed. Red: the four blocked
    arms, which each wait three times; twelve arms of the guard, which the
    pre-fix helper does not have; and the non-hook arm, whose script passes
    the note's parameter, which the pre-fix helper does not take. Green: the
    healthy and fast-refusal arms, the commit-check arm and the hooks.json
    pin, which the fix leaves unchanged; and the stalled-listing arm, because
    the base has no note and asks the record's two verification questions
    too. That arm checks launches six to eight, not the total: the base makes
    12 there and the note 11, a count this module does not pin; the in-process
    twin in tests/test_git_unanswered_note.py pins the 11.
  with tests/test_git_unanswered_note.py in one session (68 tests):
    17 failed, 9 passed, 42 errors.
"""

from __future__ import annotations

import json
import os
import re
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from fixtures import fake_git
from fixtures.identity_git import run_git as real_git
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
    asked and the root is recovered, as before the note existed. With the
    note keyed by directory alone both were skipped and the root was
    unknown."""
    world = fake_git.world(tmp_path, "nested")
    _run(world, "session_init", _LEAD_START, "real", project=world.wt, source="startup")

    resumed, asked = _run(world, "session_init", _LEAD_START, "real", project=world.wt,
                          source="resume",
                          slow=f"-C {world.project} worktree list --porcelain -z")

    assert Path(f"{world.log}.slow").is_file()  # the listing is the launch that stalled
    assert asked[5:8] == ["main worktree list --porcelain -z",
                          "main rev-parse --show-toplevel",
                          "main rev-parse --git-common-dir"], asked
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
    slow answer: the first `show :big.py` never answers. This hook reads None
    as permission to continue, so every question after the slow one must
    still be asked: the staged key and the unignored .env are named and the
    commit is blocked, as before the note existed."""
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
    assert "SACROSANCT VIOLATION: Potential OpenAI API key in z.py" in checked.proc.stderr
    assert "SACROSANCT VIOLATION: .env is not ignored by git." in checked.proc.stderr
    assert fake_git.launches(world.log, world.labels) == [
        "main diff --name-only --cached --diff-filter=d -z",
        "main show :a.py", "main show :big.py", "main show :z.py",
        "main show :a.py", "main show :big.py", "main show :z.py",
        "main check-ignore -q .env",
    ]


# A main script OUTSIDE the hooks directory, asking what session_init asks
# and opting in as it does: only the guard can keep the note off here.
_ASK_THRICE = """\
import json
from shared import git_helpers

ask = dict(timeout=1, skip_after_timeout="rev-parse")
answers = [git_helpers.run_git(["rev-parse", flag], **ask)
           for flag in ("--git-dir", "--git-dir", "--git-common-dir")]
print(json.dumps([None if answer is None else answer.returncode for answer in answers]))
"""


def test_a_script_outside_the_hooks_directory_asks_git_again_after_a_timeout(tmp_path):
    """The control for every arm above: with the guard off a later question
    is still launched. Only the first launch never answers, so one short wait
    shows each later question."""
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


_PROBE = """\
import json, sys
from shared import git_helpers

print(json.dumps({
    "guard": git_helpers._hook_process(),
    "main": vars(sys.modules["__main__"]).get("__file__"),
    "helper": git_helpers.__file__,
}))
"""


def _scratch_hooks(tmp_path: Path) -> Path:
    """A hooks directory holding a copy of the guard's helper and a probe
    script: a probe cannot go into the real one. The probe reports the
    guard's answer and the two paths it was computed from."""
    hooks = tmp_path / "plugin" / "hooks"
    (hooks / "shared").mkdir(parents=True)
    shutil.copy(_HOOKS / "shared" / "git_helpers.py", hooks / "shared" / "git_helpers.py")
    (hooks / "probe.py").write_text(_PROBE, encoding="utf-8")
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
    of the plugin's hooks directory."""
    monkeypatch.setattr(sys.modules["__main__"], "__file__",
                        str(_HOOKS / "session_init.py"), raising=False)
    assert git_helpers._hook_process() is True


_HOOK_COMMAND = re.compile(r'python3 "\$\{CLAUDE_PLUGIN_ROOT\}/hooks/([\w.-]+)\.py"')


def _commands(node):
    """The `command` of every command-type hook in a parsed hooks.json."""
    if isinstance(node, dict):
        if node.get("type") == "command":
            yield node["command"]
        for value in node.values():
            yield from _commands(value)
    elif isinstance(node, list):
        for item in node:
            yield from _commands(item)


def test_every_registered_hook_is_launched_by_a_script_of_the_hooks_directory():
    """What the guard assumes of the platform: hooks.json starts every hook
    as `python3 ${CLAUDE_PLUGIN_ROOT}/hooks/<name>.py`, so its main script
    sits in the directory the guard compares against. A hook started by any
    other spelling is no hook process to the guard, and waits as before."""
    registered = json.loads((_HOOKS / "hooks.json").read_text(encoding="utf-8"))
    names = []
    for command in _commands(registered):
        match = _HOOK_COMMAND.fullmatch(command)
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
    hooks = _scratch_hooks(tmp_path)
    probe = hooks / "probe_runpy.py"
    probe.write_text(_RUNPY_PROBE, encoding="utf-8")
    namespace = runpy.run_path(str(probe), run_name="__main__")
    assert namespace["guard"] is True
    assert Path(namespace["main"]) == probe
