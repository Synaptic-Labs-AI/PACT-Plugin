"""
Location: pact-plugin/tests/test_session_hooks_git_stall.py
Summary: The session hooks, each run as its own process with a `git` on PATH
         that logs every launch. A checkout whose git does not answer costs
         one wait per directory inside one hook process (it cost three and
         four), says the same decline as before and writes nothing; healthy
         and fast-refusing runs ask exactly what they asked before; the note
         is off outside a hook process and on for every spelling a hook is
         launched with.
Used by: pytest. Real hook scripts and real repositories; the fake git is
         tests/fixtures/fake_git.py, the frames tests/fixtures/role_frames.py.
         No resolver is patched. About 17 s of real waits: three blocked runs
         of about 5 s and one of 1 s.
         This module never raises git's timeout exception in this process and
         never replaces `subprocess.run`: it runs a hook script in this
         process, where the guard answers True, so either would arm the note
         for later tests (the census lives in
         tests/test_git_unanswered_note.py).

Counter-test, measured by a source-only revert of the fix commit (its one
production file restored from the parent commit, these tests left in place):
  this file alone (21 tests): 15 failed, 6 passed. Red: the three blocked
    arms, which each wait three times, and twelve arms of the guard, which
    the pre-fix helper does not have. Green: the healthy, fast-refusal and
    non-hook arms, which the fix leaves unchanged.
  with tests/test_git_unanswered_note.py in one session (34 tests):
    15 failed, 6 passed, 13 errors.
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
from fixtures.role_frames import (
    captured_lead_sessionstart_qualified,
    captured_lead_userpromptsubmit_qualified,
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


def _run(world, hook, factory, mode, project=None, **fields):
    """Run `hook` in `world` with the fake git answering per `mode`. Returns
    the run and the git questions asked, oldest first."""
    project = world.project if project is None else project
    fake_git.fake_git(world.bin, world.log, mode)
    world.log.unlink(missing_ok=True)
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
    assert blocked.elapsed < 10.0, blocked.elapsed  # two waits are 10 s by the hook's own clock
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
    assert resumed.elapsed < 10.0, resumed.elapsed
    assert _known_root(resumed, world.project)
    assert "Session info updated in project CLAUDE.md" in _context(resumed)
    assert fake_git.record(world).read_bytes() == record
    assert not (world.wt / ".claude" / "CLAUDE.md").exists()


def test_s7_an_unrecorded_leads_first_prompt_waits_once(tmp_path):
    """No session start has run in this world: there is no context file and
    no worktree record, so the prompt gate asks three times before the fix."""
    world = fake_git.world(tmp_path)
    gated, asked = _run(world, "bootstrap_prompt_gate",
                        captured_lead_userpromptsubmit_qualified, "never")
    assert asked == ["main rev-parse --git-dir"]
    assert gated.elapsed < 10.0, gated.elapsed
    assert ("Project CLAUDE.md skipped: git could not answer, so the project memory "
            "target is unknown; the session block was not rewritten.") in _context(gated)


# A main script OUTSIDE the hooks directory, asking what session_init asks.
_ASK_THRICE = """\
import json, sys
sys.path.insert(0, sys.argv[1])
from shared import git_helpers

answers = [git_helpers.run_git(["rev-parse", flag], timeout=1)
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
        [CHILD_PYTHON, str(script), str(_HOOKS)], cwd=str(project),
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path / "home")},
        capture_output=True, text=True, timeout=60,
    )

    assert (proc.returncode, proc.stderr) == (0, ""), proc.stderr
    assert json.loads(proc.stdout) == [None, 128, 128], proc.stdout
    assert len(log.read_text(encoding="utf-8").splitlines()) == 3


_PROBE = """\
import json, sys
{root}
from shared import git_helpers

print(json.dumps({{
    "guard": git_helpers._hook_process(),
    "main": vars(sys.modules["__main__"]).get("__file__"),
    "helper": git_helpers.__file__,
}}))
"""
# Most hooks import the helper through Python's default import root.
_DEFAULT_ROOT = ""
# session_init.py and missed_wake_scan.py put their own spelled directory first.
_OWN_DIRECTORY_FIRST = (
    "import os\n"
    "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
)


def _scratch_hooks(tmp_path: Path) -> Path:
    """A hooks directory holding a copy of the guard's helper and two probe
    scripts: a probe cannot go into the real one. A probe reports the guard's
    answer and the two paths it was computed from."""
    hooks = tmp_path / "plugin" / "hooks"
    (hooks / "shared").mkdir(parents=True)
    shutil.copy(_HOOKS / "shared" / "git_helpers.py", hooks / "shared" / "git_helpers.py")
    for name, root in (("probe.py", _DEFAULT_ROOT), ("probe_own.py", _OWN_DIRECTORY_FIRST)):
        (hooks / name).write_text(_PROBE.format(root=root), encoding="utf-8")
    return hooks


def _probe(cwd: Path, *arguments: str) -> dict:
    proc = subprocess.run(
        [CHILD_PYTHON, *arguments], cwd=str(cwd),
        env={"PATH": "/usr/bin:/bin", "HOME": str(cwd), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, timeout=60,
    )
    assert (proc.returncode, proc.stderr) == (0, ""), proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize("spelling", [
    "plain", "relative", "dot-dot", "symlink", "symlink-own-directory",
])
def test_the_guard_answers_true_however_a_hook_is_launched(tmp_path, spelling):
    hooks = _scratch_hooks(tmp_path)
    script = hooks / ("probe_own.py" if spelling == "symlink-own-directory" else "probe.py")
    if spelling.startswith("symlink"):
        (tmp_path / "link").symlink_to(tmp_path / "plugin", target_is_directory=True)
        script = tmp_path / "link" / "hooks" / script.name
    elif spelling == "relative":
        script = Path(os.path.relpath(script, tmp_path))
    elif spelling == "dot-dot":
        (tmp_path / "x").mkdir()
        script = tmp_path / "x" / ".." / "plugin" / "hooks" / "probe.py"

    out = _probe(tmp_path, str(script))

    assert out["guard"] is True, (spelling, out)
    main = Path(out["main"]).parent
    helper = Path(out["helper"]).parent.parent
    assert main.samefile(helper), (spelling, out)
    if spelling == "symlink":
        # The main script keeps the spelling it was launched with and the
        # helper is imported through its real path, so comparing the two as
        # strings would answer False.
        assert str(main) != str(helper), out


def test_the_guard_answers_false_when_there_is_no_main_script(tmp_path):
    """`python3 -c`, even with the hooks directory as the working directory."""
    hooks = _scratch_hooks(tmp_path)
    out = _probe(hooks, "-c", _PROBE.format(root=_DEFAULT_ROOT))
    assert (out["guard"], out["main"]) == (False, None), out


def test_a_module_run_from_inside_the_hooks_directory_is_not_a_hook_process(tmp_path):
    """`python3 -m shared.<module>`: its main script sits a level below the
    hooks directory, and only the hooks directory itself makes a process a
    hook."""
    hooks = _scratch_hooks(tmp_path)
    (hooks / "shared" / "probe_module.py").write_text(
        _PROBE.format(root=_DEFAULT_ROOT), encoding="utf-8")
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
