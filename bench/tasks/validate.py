#!/usr/bin/env python3
"""Validate Track B task fixtures, hidden tests, and gold patches.

A task is valid only when:
  - the untouched fixture's seed tests pass;
  - hidden tests fail on the untouched fixture with pytest exit 1 (tests ran
    and failed; a collection error or an empty suite does not count);
  - every task.json path, and every symlink inside the fixture and hidden_tests,
    resolves inside the task directory;
  - the gold patch leaves hidden_tests/ alone, applies, changes the tree, makes
    at least one hidden test pass with none skipped, xfailed or failed, and exactly
    task.json's hidden_test_count tests in the report (the runner's verdict rule), and
    keeps seed tests green with no fewer passing and no more skipped than before
    (counted from pytest's JUnit report, which must be written). A patch that
    rewrites that report from a conftest can still fool it; the check targets
    accidental skips, not a hostile patch.

Every task is validated and reported; the exit code is 1 if any task failed.
Any Exception inside one task becomes that task's fail row.
Children (git and pytest) get only PATH, LANG, TERM and LC_* from the host
environment, with HOME and TMPDIR pointed at the task's temp dir. Git also runs
with no global or system config and with hooks off. Hidden-test runs use the
runner's own invocation (an explicit ini, -o addopts= and a --confcutdir at the
hidden-tests directory), so a fixture conftest.py, pyproject or pytest.ini cannot
change what validation proves. Not isolated: the fixture's own SEED runs keep
pytest's ini search walking up from the temp dir, so an ini file there or above
(e.g. a stray /tmp/pytest.ini) still applies to them.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

# Run directly (python bench/tasks/validate.py), bench/ is not on sys.path yet.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from external.runner import prepare  # noqa: E402
from runner import verdict  # noqa: E402

REQUIRED_FIELDS = (
    "schema",
    "id",
    "title",
    "class",
    "variety",
    "revision",
    "timeout_seconds",
    "max_turns",
    "prompt",
    "fixture",
    "hidden_tests",
    "gold_patch",
    "rubric",
    "hidden_test_count",
)
HIDDEN_DIR = "hidden_tests"
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "pact-bench",
    "GIT_AUTHOR_EMAIL": "pact-bench@example.invalid",
    "GIT_COMMITTER_NAME": "pact-bench",
    "GIT_COMMITTER_EMAIL": "pact-bench@example.invalid",
    "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
}
# A fixture that ships its own .git keeps that repo's config on git init; this turns its hooks off.
GIT = ["git", "-c", "core.hooksPath=/dev/null"]


class TaskInvalid(SystemExit):
    """A task failed validation; main() reports it and moves to the next task."""


def _child_env(home: Path) -> dict[str, str]:
    """An allowlist, not a denylist: task code runs here, and host secrets, GIT_DIR or
    PYTEST_ADDOPTS must not reach it. HOME in the temp dir also hides the host's
    per-user git ignore file."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key in prepare.INHERITED_ENV_KEYS or key.startswith(prepare.INHERITED_ENV_PREFIXES)
    }
    env.update(
        GIT_ENV,
        HOME=str(home),
        TMPDIR=str(home),
        PYTHONDONTWRITEBYTECODE="1",
        # The runner's verifier disables plugin autoload; validation must prove that run.
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
    )
    return env


def _run(cmd: list[str], cwd: Path, task_id: str, timeout: int) -> subprocess.CompletedProcess[str]:
    """Run cmd in its own process group; a timeout or signal kills its grandchildren too."""
    try:
        return prepare.run_process_group(
            # cwd is <temp dir>/work, so its parent is this task's temp dir.
            cmd, timeout, cwd=str(cwd), env=_child_env(cwd.parent), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True,
        )
    except OSError as exc:
        raise TaskInvalid(f"{task_id}: cannot run {cmd[0]!r}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise TaskInvalid(f"{task_id}: {' '.join(cmd)} timed out after {timeout}s") from exc


def _git(args: list[str], work: Path, task_id: str, timeout: int) -> subprocess.CompletedProcess[str]:
    proc = _run([*GIT, *args], work, task_id, timeout)
    if proc.returncode != 0:
        raise TaskInvalid(f"{task_id}: git {' '.join(args)} failed:\n{proc.stderr[-4000:]}")
    return proc


def _snapshot(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _load_meta(task_dir: Path) -> dict[str, Any]:
    meta_path = task_dir / "task.json"
    if not meta_path.is_file():
        raise TaskInvalid(f"{task_dir.name}: missing task.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    missing = [field for field in REQUIRED_FIELDS if field not in meta]
    if missing:
        raise TaskInvalid(f"{task_dir.name}: missing task.json fields: {missing}")
    if meta.get("schema") != "pact-bench/task/1":
        raise TaskInvalid(f"{task_dir.name}: unsupported schema {meta.get('schema')!r}")
    timeout = meta["timeout_seconds"]
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise TaskInvalid(f"{task_dir.name}: timeout_seconds must be a positive integer, got {timeout!r}")
    count = meta["hidden_test_count"]
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        raise TaskInvalid(f"{task_dir.name}: hidden_test_count must be a positive integer, got {count!r}")
    return meta


def validate_task(task_dir: Path, python: str) -> dict[str, Any]:
    task_dir = task_dir.resolve()
    meta = _load_meta(task_dir)
    task_id = str(meta["id"])
    timeout = meta["timeout_seconds"]
    paths: dict[str, Path] = {}
    for label in ("fixture", "hidden_tests", "gold_patch", "prompt", "rubric"):
        value = meta[label]
        if not isinstance(value, str):
            raise TaskInvalid(f"{task_id}: {label} must be a path string, got {value!r}")
        # resolve() follows symlinks, so a link pointing out of the task is caught too.
        path = (task_dir / value).resolve()
        if not path.is_relative_to(task_dir):
            raise TaskInvalid(f"{task_id}: {label} {value!r} resolves outside the task directory")
        if not path.exists():
            raise TaskInvalid(f"{task_id}: missing {label}: {path}")
        paths[label] = path
    for label in ("fixture", "hidden_tests"):
        if paths[label].is_dir() and (links := _outside_links(paths[label], task_dir)):
            raise TaskInvalid(f"{task_id}: {label} has symlinks resolving outside the task directory: {links}")
    _check_in_temp(
        task_id, paths["fixture"], paths["hidden_tests"], paths["gold_patch"], python, timeout, meta["hidden_test_count"]
    )
    return {
        "id": meta["id"],
        "path": str(task_dir),
        "class": meta["class"],
        "variety": meta["variety"],
        "status": "pass",
        "seed": "pass",
        "hidden_before": "fail",
        "hidden_after": "pass",
        "seed_after": "pass",
    }


def _hidden_pytest_cmd(
    python: str, workspace: Path, hidden: Path, ini: Path, report: Path | None = None
) -> list[str]:
    """The runner's verifier command for hidden tests, taken from the shared verdict module
    (runner.verdict.verifier_command) rather than copied: a parallel argv would drift, and
    validation would stop proving what production does."""
    return verdict.verifier_command(python, workspace, ini, hidden, report)


def _check_in_temp(
    task_id: str, fixture: Path, hidden: Path, gold: Path, python: str, timeout: int, expected_tests: int
) -> None:
    pytest_cmd = [python, "-m", "pytest", "-q", "-p", "no:randomly", "-p", "no:cacheprovider"]

    def pytest(*extra: str) -> subprocess.CompletedProcess[str]:
        return _run([*pytest_cmd, *extra], work, task_id, timeout)

    def counted(name: str, *extra: str) -> tuple[subprocess.CompletedProcess[str], dict[str, int]]:
        # The report lives outside work/, so it never shows up in the git status check.
        report = Path(tmp) / f"{name}.xml"
        proc = pytest(f"--junitxml={report}", *extra)
        counts, status = verdict.read_junit(report)
        if proc.returncode == 0 and status == verdict.REPORT_MISSING:
            raise TaskInvalid(f"{task_id}: pytest wrote no JUnit report for the {name} run (junitxml disabled?)")
        # Zero counts from a report that could not be read would make the seed comparison below
        # vacuous: "no fewer passed" holds against 0 whatever the patch does.
        if proc.returncode == 0 and status != verdict.REPORT_OK:
            raise TaskInvalid(f"{task_id}: the {name} run's JUnit report is {status}, so its test counts cannot be checked")
        return proc, counts

    with tempfile.TemporaryDirectory(prefix="pact-task-") as tmp:
        work = Path(tmp) / "work"
        hidden_ini = Path(tmp) / "hidden-pytest.ini"
        hidden_ini.write_text(verdict.VERIFIER_INI, encoding="utf-8")
        shutil.copytree(fixture, work)
        _git(["init", "-q", "-b", "main"], work, task_id, timeout)
        _git(["add", "-A"], work, task_id, timeout)
        _git(["commit", "-q", "--no-gpg-sign", "-m", "seed"], work, task_id, timeout)

        seed, seed_counts = counted("seed")
        if seed.returncode != 0:
            raise TaskInvalid(f"{task_id}: seed tests failed:\n{seed.stdout[-4000:]}\n{seed.stderr[-2000:]}")

        shutil.copytree(hidden, work / HIDDEN_DIR)
        hidden_cmd = _hidden_pytest_cmd(python, work, work / HIDDEN_DIR, hidden_ini)
        before = _run(hidden_cmd, work, task_id, timeout)
        if before.returncode == 0:
            raise TaskInvalid(
                f"{task_id}: hidden tests exited 0 on the untouched fixture (every test passed or was skipped), "
                "so they cannot tell the bug from the fix (vacuous)"
            )
        if before.returncode != 1:
            raise TaskInvalid(
                f"{task_id}: hidden tests did not run and fail on the untouched fixture "
                f"(pytest exit {before.returncode}; 1 = tests failed):\n{before.stdout[-4000:]}"
            )

        hidden_before = _snapshot(work / HIDDEN_DIR)
        applied = _run([*GIT, "apply", "--whitespace=nowarn", str(gold.resolve())], work, task_id, timeout)
        if applied.returncode != 0:
            raise TaskInvalid(f"{task_id}: gold patch did not apply:\n{applied.stderr[-4000:]}")
        # Comparing contents, not patch paths, also catches renames out and quoted names.
        if _snapshot(work / HIDDEN_DIR) != hidden_before:
            raise TaskInvalid(f"{task_id}: gold patch modifies {HIDDEN_DIR}/")
        # status (unlike diff) also sees files the patch adds.
        changed = _git(
            ["status", "--porcelain", "--untracked-files=all", "--", ".", f":(exclude){HIDDEN_DIR}"],
            work, task_id, timeout,
        )
        if not changed.stdout.strip():
            raise TaskInvalid(f"{task_id}: gold patch applied but changed nothing")

        report = Path(tmp) / "hidden-after.xml"
        after = _run(_hidden_pytest_cmd(python, work, work / HIDDEN_DIR, hidden_ini, report), work, task_id, timeout)
        if after.returncode == 0 and not report.is_file():
            raise TaskInvalid(f"{task_id}: pytest wrote no JUnit report for the hidden-after run (junitxml disabled?)")
        after_counts, after_report = verdict.read_junit(report)
        if after.returncode != 0:
            raise TaskInvalid(f"{task_id}: hidden tests failed after gold patch:\n{after.stdout[-4000:]}\n{after.stderr[-2000:]}")
        # The runner's verdict rule, not a copy of it: the messages below say which clause failed.
        if not verdict.is_pass(after.returncode, after_counts, after_report, expected_tests):
            raise TaskInvalid(
                f"{task_id}: after the gold patch hidden tests must run and pass, none skipped or xfailed: "
                f"{after_counts['passed']} passed, {after_counts['skipped']} skipped, "
                f"{after_counts['xfailed']} xfailed, {after_counts['failed']} failed (report {after_report}); "
                f"{verdict.tests_run(after_counts)} tests ran, task.json hidden_test_count is {expected_tests}"
            )

        seed_after, seed_after_counts = counted("seed-after", f"--ignore={HIDDEN_DIR}")
        if seed_after.returncode != 0:
            raise TaskInvalid(f"{task_id}: seed tests failed after gold patch:\n{seed_after.stdout[-4000:]}")
        if seed_after_counts["passed"] < seed_counts["passed"] or seed_after_counts["skipped"] > seed_counts["skipped"]:
            raise TaskInvalid(
                f"{task_id}: the gold patch removed or skipped seed tests: {seed_counts} before, {seed_after_counts} after"
            )


def _outside_links(directory: Path, task_dir: Path) -> list[str]:
    """Symlinks under directory that resolve outside the task (copytree would copy their targets in)."""
    found = []
    # followlinks matches copytree, which descends into directory links. A link cycle ends
    # at the OS symlink-depth limit (ELOOP), which os.walk skips; test_directory_link_cycle_does_not_hang.
    # An outside directory link is recorded and pruned, so the walk never enters a host tree.
    def outside(path: Path) -> bool:
        if path.is_symlink() and not path.resolve().is_relative_to(task_dir):
            found.append(str(path.relative_to(task_dir)))
            return True
        return False

    for root, dirs, files in os.walk(directory, followlinks=True):
        dirs[:] = [name for name in dirs if not outside(Path(root) / name)]
        for name in files:
            outside(Path(root) / name)
    return found


def _task_id(task_dir: Path) -> str:
    """Best-effort id for a failure row: task.json's id, else the directory name, whatever task.json holds."""
    try:
        return str(json.loads((task_dir / "task.json").read_text(encoding="utf-8"))["id"])
    except Exception:
        return task_dir.name


def discover(root: Path) -> list[Path]:
    return sorted(
        path.parent
        for path in root.glob("*/task.json")
        if path.is_file()
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Track B tasks (every task under --root by default).")
    parser.add_argument("--root", default=None, help="task suite root (default bench/tasks)")
    parser.add_argument("--task", action="append", default=None, help="specific task directory (repeatable)")
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="interpreter path for the task's pytest (default: this one); it runs with the allowlisted env, "
        "so a shim that needs HOME or other host variables may not start",
    )
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parent
    targets = [Path(item).resolve() for item in args.task] if args.task else discover(root)
    if not targets:
        raise SystemExit("no tasks found")
    results: list[dict[str, Any]] = []
    for target in targets:
        # The per-task boundary: any error in one task (bad JSON or encoding, a wrong field
        # type, an OSError, a failed check) becomes that task's fail row; the run goes on.
        try:
            results.append(validate_task(target, args.python))
        except (TaskInvalid, Exception) as exc:
            task_id = _task_id(target)
            error = str(exc) if isinstance(exc, TaskInvalid) else f"{task_id}: {type(exc).__name__}: {exc}"
            results.append({"id": task_id, "path": str(target), "status": "fail", "error": error})
    print(json.dumps({"schema": "pact-bench/task-validation/1", "tasks": results}, indent=2))
    return 0 if all(item["status"] == "pass" for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
