"""
Location: pact-plugin/tests/fixtures/fake_git.py
Summary: A `git` first on a hook child's PATH that writes each launch to a log
         before it answers: never (it outlasts the hook's timeout), a refusal
         at once, never on its first launch only, or the real git, behind one
         slow answer, or behind a stall on one command at every launch, when a
         test asks for it. Also the two ways to stall the REAL git inside a
         checkout (a FIFO the config includes, a FIFO in a worktree's admin
         dir). The same file builds the child environment, runs a hook as its
         own process and lays out the repositories the git-stall arms start
         from.
Used by: tests/test_session_hooks_git_stall.py and
         tests/test_git_unanswered_note.py. Direct import, per the
         thin-conftest rule.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

from helpers import CHILD_PYTHON, logging_git_wrapper
from fixtures.identity_git import assert_outside_repository, make_repo, make_worktree

PLUGIN = Path(__file__).resolve().parents[2]
HOOKS = PLUGIN / "hooks"
# A live session's hook processes carry their session id; the worktree record
# is read only by the session that wrote it.
SESSION_ID = "0bb00a11-2222-4333-8444-555566667777"


def fake_git(bin_dir: Path, log: Path, mode: str, slow: str = "", stall: str = "") -> Path:
    """`bin_dir/git`. Every launch appends `<directory>\\t<arguments>` to `log`
    (the directory git is asked in, each `-C` resolved), then answers:
    `never` sleeps past the hook's timeout, `refuse` exits 128 at once,
    `first-never` sleeps on the first launch only and refuses after it, `real`
    runs the real git. With `slow`, the FIRST launch whose arguments are
    exactly `slow` sleeps past the timeout instead; every later launch answers
    as `mode` says. With `stall`, EVERY launch whose arguments are exactly
    `stall` sleeps past the timeout."""
    real = shutil.which("git")
    assert real and os.path.isabs(real), real
    refuse = 'echo "fatal: fake git refuses at once" >&2\nexit 128\n'
    every_slow = (
        f'case "$*" in \'{stall}\')\n  exec sleep 30 ;;\nesac\n'
        if stall else ""
    )
    first_slow = (
        f'case "$*" in \'{slow}\')\n'
        f'  if [ ! -e "{log}.slow" ]; then : > "{log}.slow"; exec sleep 30; fi ;;\nesac\n'
        if slow else ""
    )
    before = every_slow + first_slow + {
        "never": "exec sleep 30\n",
        "refuse": refuse,
        "first-never": (
            f'if [ "$(wc -l < "{log}" 2>/dev/null || echo 0)" -le 1 ]; then exec sleep 30; fi\n'
            + refuse
        ),
        "real": "",
    }[mode]
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "git"
    fake.write_text(logging_git_wrapper(log, real, before_exec=before), encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    return fake


def names(**labels: Path) -> dict[str, str]:
    """`{real path: label}` for spelling a launch without its scratch path."""
    return {os.path.realpath(path): label for label, path in labels.items()}


def spell(tokens, labels: dict[str, str]) -> str:
    """`<label> <argument> ...`: each token naming a labelled directory is
    replaced by its label, so a launch reads the same in every run."""
    return " ".join(labels.get(os.path.realpath(token), token) for token in tokens)


def launches(log: Path, labels: dict[str, str]) -> list[str]:
    """The launches in `log`, oldest first: the label of the directory git
    was asked in, then its arguments."""
    if not log.exists():
        return []
    asked = []
    for line in log.read_text(encoding="utf-8").splitlines():
        where, _, arguments = line.partition("\t")
        asked.append(f"{labels.get(os.path.realpath(where), where)} {arguments}")
    return asked


def world(tmp_path: Path, linked: str = "") -> SimpleNamespace:
    """A scratch world under `tmp_path/stall`: `home` with its config root
    `.claude`, the main checkout `project` and, with `linked` "nested" or
    "beside", a worktree `wt` of it. This project keeps its worktrees at
    `<main>/.worktrees/<name>`, which is the nested layout. `bin` and `log`
    are where `fake_git` goes."""
    root = tmp_path / "stall"
    root.mkdir()
    assert_outside_repository(root)
    home = root / "home"
    (home / ".claude").mkdir(parents=True)
    project = make_repo(root / "project")
    wt = None
    labels = {"main": project}
    if linked:
        path = project / ".worktrees" / "wt" if linked == "nested" else root / "wt"
        wt = make_worktree(project, path)
        labels["wt"] = wt
    return SimpleNamespace(
        root=root, home=home, config=home / ".claude", project=project, wt=wt,
        bin=root / "bin", log=root / "git.log", labels=names(**labels),
    )


def frame(factory, project: Path, **fields) -> dict:
    """A captured hook frame, for this scratch session working in `project`."""
    return {**factory(), "session_id": SESSION_ID, "cwd": str(project), **fields}


def hook_env(world: SimpleNamespace, project: Path) -> dict:
    """A CONSTRUCTED environment for a hook child of `world`, working in
    `project`: never a copy of this process's. An inherited PYTEST_CURRENT_TEST
    makes the hook refuse to read the session record, and the child would
    take the no-record path."""
    return {
        "PATH": f"{world.bin}:/usr/bin:/bin",
        "HOME": str(world.home),
        "CLAUDE_CONFIG_DIR": str(world.config),
        "CLAUDE_PROJECT_DIR": str(project),
        "CLAUDE_PLUGIN_ROOT": str(PLUGIN),
        "CLAUDE_CODE_SESSION_ID": SESSION_ID,
        "PYTHONDONTWRITEBYTECODE": "1",
        "LANG": "C.UTF-8",
        "GIT_CONFIG_NOSYSTEM": "1",
    }


def run_hook(hook: str, frame: dict, env: dict, cwd: Path) -> SimpleNamespace:
    """`python3 hooks/<hook>.py` as its own process, the frame on stdin, as
    hooks.json runs it. `out` is the parsed stdout, `{}` when it printed
    nothing."""
    proc = subprocess.run(
        [CHILD_PYTHON, str(HOOKS / f"{hook}.py")], input=json.dumps(frame),
        capture_output=True, text=True, env=env, cwd=str(cwd), timeout=60,
    )
    return SimpleNamespace(
        proc=proc, out=json.loads(proc.stdout) if proc.stdout.strip() else {},
    )


def block_worktree(worktree: Path) -> Path:
    """Make git block when it is asked inside `worktree` only, and answer in
    the main checkout: the admin dir's `commondir` becomes a FIFO."""
    found = subprocess.run(
        [shutil.which("git"), "-C", str(worktree), "rev-parse", "--absolute-git-dir"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    commondir = Path(found) / "commondir"
    assert commondir.is_file(), commondir
    commondir.unlink()
    os.mkfifo(commondir)
    return commondir


def block_include(project: Path) -> Path:
    """Make the real git block on every question asked in `project`: its
    `.git/config` gains `[include] path = <FIFO>`, which git opens for reading
    and waits on. The issue's own stall shape. The FIFO sits beside the
    checkout and never gets a writer; the hook's timeout kills git."""
    fifo = project.parent / "blocking.fifo"
    os.mkfifo(fifo)
    with open(project / ".git" / "config", "a", encoding="utf-8") as config:
        config.write(f"\n[include]\n\tpath = {fifo}\n")
    return fifo


def record(world: SimpleNamespace) -> Path:
    """The worktree record session_init wrote for this session in `world`."""
    found = list(world.config.glob(f"pact-sessions/*/{SESSION_ID}/worktree-identity.json"))
    assert len(found) == 1, found
    return found[0]
