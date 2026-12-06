"""
Location: pact-plugin/tests/test_admin_gitdir_fifo.py
Summary: A start inside a linked worktree's admin dir whose `gitdir` file is
a FIFO: the memory CLI and the project-memory root answer without blocking,
and so does each memory-script reader of that file (database,
project_identity, memory_api), because every admin `gitdir` read goes
through a bounded, regular-file-only reader.
Used by: pytest. Real repos, real git. The CLI and project-root reads each
run in a child process with a hard time limit; the memory scripts' own
readers (the last test) run in this process on a daemon thread joined with a
time limit (`_within`), which releases a blocked open before it fails.
"""

import json
from helpers import CHILD_PYTHON
import os
import re
import subprocess
from pathlib import Path

import pytest

CLI = Path(__file__).resolve().parent.parent / "skills" / "pact-memory" / "scripts" / "cli.py"
HOOKS = Path(__file__).resolve().parent.parent / "hooks"


def _git(*args, cwd=None):
    subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
                   cwd=None if cwd is None else str(cwd), check=True, capture_output=True)


def _admin_dir(tmp_path, kind):
    main = tmp_path / "main"
    _git("init", "-q", str(main))
    _git("commit", "-q", "--allow-empty", "-m", "c", cwd=main)
    _git("worktree", "add", "-q", str(tmp_path / "wt"), "-b", "w", cwd=main)
    admin = main / ".git" / "worktrees" / "wt"
    if kind == "fifo":
        (admin / "gitdir").unlink()
        os.mkfifo(admin / "gitdir")
    return admin


def _env(tmp_path):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLAUDE_", "GIT_", "PACT_", "PYTEST_"))}
    (tmp_path / "home" / ".claude").mkdir(parents=True, exist_ok=True)
    env.update(HOME=str(tmp_path / "home"), CLAUDE_CONFIG_DIR=str(tmp_path / "home" / ".claude"),
               PACT_TEST_MEMORY_DIR=str(tmp_path / "mem"))
    # The embedding-marker redirect the suite's conftest sets, so the child's
    # markers land in the test's directory, not the real /tmp.
    if os.environ.get("PACT_TEST_MARKER_DIR"):
        env["PACT_TEST_MARKER_DIR"] = os.environ["PACT_TEST_MARKER_DIR"]
    return env


@pytest.mark.parametrize("kind", ["regular", "fifo"])
def test_project_id_show_from_an_admin_dir_does_not_block(tmp_path, kind):
    """`project-id show` from inside the admin dir answers instead of
    hanging. The regular file is the control that the route reads it: it
    resolves the main checkout, which the FIFO cannot give."""
    admin = _admin_dir(tmp_path, kind)
    result = subprocess.run([CHILD_PYTHON, str(CLI), "project-id", "show"], cwd=str(admin),
                            env=_env(tmp_path), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    shown = json.loads(result.stdout)["result"]
    # The regular file is read through to the main checkout's folder name;
    # the FIFO is refused as a redirect git could not confirm, not waited on.
    expected = ("main", "git root") if kind == "regular" else (None, "unresolved")
    assert (shown["project_id"], shown["source"]) == expected, shown


@pytest.mark.parametrize("kind", ["regular", "fifo"])
def test_the_project_memory_root_from_an_admin_dir_does_not_block(tmp_path, kind):
    """The project-memory root of the admin dir: the main checkout through a
    regular `gitdir` file, and an answer (not a hang) through a FIFO."""
    admin = _admin_dir(tmp_path, kind)
    code = (
        "import sys;"
        "from shared.project_scope import memory_root_of;"
        "print(memory_root_of(sys.argv[1])[0])"
    )
    env = {**_env(tmp_path), "PYTHONPATH": str(HOOKS)}
    result = subprocess.run([CHILD_PYTHON, "-c", code, str(admin)],
                            env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    expected = str((tmp_path / "main").resolve()) if kind == "regular" else "None"
    assert result.stdout.strip() == expected, result.stdout


# The child runs git as a git before 2.36 would: `worktree list -z` is
# refused, so the listing falls back to reading every admin `gitdir` file.
_WITHOUT_THE_Z_LISTING = """
import subprocess, sys
from shared import project_scope
real = project_scope.run_git
ran = {"refused": 0, "fallback": 0}
def run_git(args, **kwargs):
    if "worktree" in args and "-z" in args:
        ran["refused"] += 1
        return subprocess.CompletedProcess(args, 129, b"", b"unknown switch")
    return real(args, **kwargs)
project_scope.run_git = run_git
read_admin_files = project_scope._worktree_paths_from_admin_gitdirs
def fallback(checkout):
    ran["fallback"] += 1
    return read_admin_files(checkout)
project_scope._worktree_paths_from_admin_gitdirs = fallback
print(project_scope.memory_root_of(sys.argv[1])[0])
print("refused", ran["refused"], "fallback", ran["fallback"], file=sys.stderr)
"""


@pytest.mark.parametrize("kind", ["regular", "fifo"])
def test_the_old_git_listing_skips_a_fifo_admin_gitdir(tmp_path, kind):
    """Without `worktree list -z`, the listing reads each admin dir's `gitdir`
    file. A second worktree's file that is a FIFO is skipped, not waited on,
    and the first worktree is still listed and verified. Controls: the same
    layout with a regular file gives the same answer, so the answer does not
    depend on the FIFO; and the `-z` listing was refused and the admin-file
    listing ran, so the answer came through the path under test."""
    _admin_dir(tmp_path, "regular")
    main = tmp_path / "main"
    _git("worktree", "add", "-q", str(tmp_path / "wt2"), "-b", "w2", cwd=main)
    if kind == "fifo":
        other = main / ".git" / "worktrees" / "wt2" / "gitdir"
        other.unlink()
        os.mkfifo(other)
    env = {**_env(tmp_path), "PYTHONPATH": str(HOOKS)}
    result = subprocess.run(
        [CHILD_PYTHON, "-c", _WITHOUT_THE_Z_LISTING, str(tmp_path / "wt")],
        env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(main.resolve()), result.stdout
    refused, fallback = re.fullmatch(r"refused (\d+) fallback (\d+)", result.stderr.strip().splitlines()[-1]).groups()
    assert int(refused) >= 1 and int(fallback) >= 1, result.stderr


def _within(seconds, fifo, call):
    """`call()`'s answer, failing if it has not returned in `seconds`; a
    blocked open of `fifo` is released so the thread ends."""
    import threading

    answers = []
    worker = threading.Thread(target=lambda: answers.append(call()), daemon=True)
    worker.start()
    worker.join(timeout=seconds)
    if worker.is_alive():
        release = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
        worker.join(timeout=1)
        os.close(release)
        pytest.fail(f"a reader blocked on the FIFO at {fifo} for {seconds} s")
    return answers[0]


def _store_admin_check(main, worktree, admin):
    from scripts.database import _worktree_admin_of

    return _worktree_admin_of(str(worktree), str(main / ".git"), "wt")


def _identity_gate_roots(main, worktree, admin):
    from scripts import project_identity

    listing = [[f"worktree {main}"], [f"worktree {worktree}"]]
    return project_identity.verified_worktree_roots(main, main / ".git", listing)


def _api_moved_entry(main, worktree, admin):
    from scripts import memory_api

    records = [[f"worktree {main}"], [f"worktree {worktree}", "prunable gitdir file points nowhere"]]
    return memory_api._entry_listed_as_moved(admin, records)


# Each in-process reader of an admin `gitdir` file outside project_scope,
# with the answer it gives when that file names nothing.
_IN_PROCESS_READERS = {
    "database._worktree_admin_of": (_store_admin_check, lambda main, wt: False),
    "project_identity.verified_worktree_roots": (_identity_gate_roots, lambda main, wt: [main.resolve()]),
    "memory_api._entry_listed_as_moved": (_api_moved_entry, lambda main, wt: False),
}


@pytest.mark.parametrize("reader", sorted(_IN_PROCESS_READERS))
@pytest.mark.parametrize("kind", ["regular", "fifo"])
def test_each_in_process_reader_answers_on_a_fifo_admin_gitdir(tmp_path, reader, kind):
    """The memory scripts' own readers of an admin `gitdir` file answer at
    once on a FIFO, reading it as naming nothing. Control: with the regular
    file each names the worktree (True, the worktree among the roots, a
    moved entry), so the FIFO's answer is not one the reader always gives.
    RED WHEN a reader opens the file blocking."""
    admin = _admin_dir(tmp_path, kind)
    main, worktree = (tmp_path / "main").resolve(), (tmp_path / "wt").resolve()
    read, nothing = _IN_PROCESS_READERS[reader]
    answer = _within(10, admin / "gitdir", lambda: read(main, worktree, admin.resolve()))
    if kind == "fifo":
        assert answer == nothing(main, worktree), answer
    else:
        assert answer != nothing(main, worktree), answer
