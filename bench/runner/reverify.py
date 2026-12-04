#!/usr/bin/env python3
"""Re-verify retained Track B workspaces under the shipped verifier.

WHAT THIS OWNS
  - For every row of a retained raw run (<source>/results.jsonl), an integrity check of the
    subject's retained workspace (INTEGRITY_RULE): it exists, its HEAD is the commit the row
    recorded, no tracked file is modified, and no file outside .git is newer than the run's
    pty.log. Untracked session output is allowed, copied, scored and listed per row.
  - A scratch copy of each workspace that passes the check, scored by track_b.run_hidden_tests
    (the shipped verifier: allowlisted env, runner-owned ini, verdict.is_pass). The retained
    workspace itself is never written: integrity git runs with GIT_OPTIONAL_LOCKS=0, the copy
    skips special files (listed per row), a copy failure becomes that row's integrity error,
    a verifier raise becomes that row's harness error (never an abort of the run), processes
    the verification starts are swept by a per-row marker, any that escaped the sweep mark the
    row not clean (surviving_processes; the verdict stands, as in the runner), and the scratch copy is removed even when it holds
    read-only directories (a failure is the row's scratch_cleanup_error).
  - Evidence recomputed from each retained run directory by the runner's own reader
    (track_b.collect_evidence): a value the run did not record stays None, never 0.
  - results.jsonl, scorecard.json and summary.json in --out, produced by track_b.build_documents
    (the same producer a live matrix uses) with a derivation block that names the original
    scorer, the integrity checks, and every row whose verdict changed. They are written 0600
    (directories 0700) with the provider token redacted, as the runner's outputs are, and the
    harness names this host's CLI as verifier_claude_version, never as the sessions' version.

A row that fails integrity is status "error" (no verdict produced) and leaves n; the original
verdict is never reused for it. A workspace the subject left as a link or a non-directory, or
holding a link that resolves outside it, is scored as the runner scores it
(track_b.unusable_workspace): a measured fail, with integrity
recorded as not checked rather than failed, and it does not by itself make the exit code 1.

SCOPE
  Runs recorded before the shipped runner only: rows with no harness, isolation, plugin or model
  record. The derivation states that earlier runner's scorer and elapsed span as fact and the
  re-verified row keeps none of those records, so a source row carrying any of them (a row the
  shipped runner wrote, which its own verifier already scored) is refused by name before
  anything is written.

USED BY
  The committed bench/track-b/results/4.8.38/track-b-n3-2026-11-26b artifacts. Run:
    bench/.venv/bin/python bench/runner/reverify.py \
      --source bench/.runs/track-b/n3-2026-11-26b --run-id track-b-n3-2026-11-26b \
      --model 'deepseek-flash[1m]' --samples 3 --derived-session-cap 1800 \
      --plugin-sha 1befafb314dd8124ad9225b87d0d5b064f0a6af6 \
      --caveats-file bench/track-b/results/4.8.38/track-b-n3-2026-11-26b/reverify-caveats.json \
      --out bench/.runs/track-b/n3-2026-11-26b-reverify
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from external.runner import prepare  # noqa: E402
from runner import track_b  # noqa: E402

ORIGINAL_SCORER = (
    "an earlier runner revision, not in this tree: it ran `python -m pytest -q hidden_tests` from the "
    "workspace cwd with the host environment, scored a pass on exit code 0 alone (no JUnit report, "
    "no passed/skipped gate), capped the verifier at 120 s with no retry, and recorded no session cap"
)
INTEGRITY_CHECKS = [
    "the workspace in the retained run directory (<task>/<condition>/sample-N/workspace under --source) exists; the row's recorded path is not read",
    "git HEAD equals the commit the row recorded",
    "no tracked file is modified or staged (git status --porcelain --untracked-files=no is empty)",
    "no file outside .git, tracked or untracked, is newer than the run's pty.log",
]
# The integrity rule as ruled for this re-verification, recorded verbatim in the derivation.
INTEGRITY_RULE = (
    "integrity = HEAD equals the recorded commit AND no tracked file modified; untracked session "
    "output is allowed because the original verifier scored the same tree"
)
# Untracked files are not a failure: they are copied and scored with the workspace and listed
# per row (derivation.integrity.untracked_by_row).


# The records only the shipped runner writes on a row: their presence marks a source reverify
# must refuse (SCOPE above).
SHIPPED_RUNNER_FIELDS = ("harness", "isolation", "plugin", "model")


def refuse_shipped_runner_rows(rows: list[dict[str, Any]], path: Path) -> None:
    """SystemExit naming the first row that carries a SHIPPED_RUNNER_FIELDS record."""
    for row in rows:
        found = [field for field in SHIPPED_RUNNER_FIELDS if field in row]
        if found:
            raise SystemExit(
                f"{path}: the row for {row.get('task')}/{row.get('condition')}/sample-{row.get('sample')} carries "
                f"{', '.join(found)}, so the shipped runner wrote it; reverify re-verifies only runs recorded "
                "before the shipped runner"
            )


def snapshot_tasks_root(tasks_root: Path, names: list[str], dest: Path) -> Path:
    """dest, made fresh, holding a copy of each task directory in names that tasks_root holds
    (link targets copied as content, byte caches skipped). A name tasks_root lacks is left out,
    so its row fails to load its task exactly as it would from tasks_root."""
    track_b.fresh_dir(dest)
    for name in sorted(set(names)):
        if (tasks_root / name).is_dir():
            shutil.copytree(tasks_root / name, dest / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return dest


def _run_dir(source: Path, row: dict[str, Any]) -> Path:
    return source / str(row["task"]) / str(row["condition"]) / f"sample-{int(row['sample'])}"


def _workspace(run_dir: Path) -> Path:
    """The retained workspace inside the run directory, where the legacy and the shipped runner
    both leave it. Every input is read from --source: the row's recorded absolute "workspace"
    names where the run happened, which moves or disappears once the retained run is copied."""
    return run_dir / "workspace"


def _read_only_git_raw(work: Path, *args: str, git_dir: Path) -> str:
    """git against a retained workspace without writing it and without running its config:
    the repository is read through git_dir, a sanitised copy of the workspace's .git
    (_sanitised_git_dir), and GIT_OPTIONAL_LOCKS=0 stops `git status` from refreshing an
    index. Output is returned unstripped."""
    proc = subprocess.run(
        [
            *track_b.GIT,
            "-c", f"core.attributesFile={os.devnull}",
            # Never recurse into a submodule, whose own config would apply there.
            "-c", "status.submoduleSummary=false",
            "-c", "diff.ignoreSubmodules=all",
            f"--git-dir={git_dir}",
            f"--work-tree={work}",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=track_b.GIT_TIMEOUT,
        env={
            **track_b.git_env(),
            "GIT_OPTIONAL_LOCKS": "0",
            # No system or global config or attributes either (git_env sets the config pair;
            # restated so this reader does not depend on it).
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ATTR_NOSYSTEM": "1",
        },
        cwd=str(work),
    )
    return proc.stdout


def _read_only_git(work: Path, *args: str, git_dir: Path) -> str:
    """_read_only_git_raw, stripped: only for single-value output such as rev-parse."""
    return _read_only_git_raw(work, *args, git_dir=git_dir).strip()


# What reading a repository needs, and the only parts of a subject's .git that are copied.
# Everything else is left behind: config (rebuilt below), config.worktree, commondir,
# worktrees/, info/ (attributes, excludes), hooks/, logs/ and any other file.
GIT_READ_SET_FILES = ("HEAD", "index", "packed-refs", "shallow")
GIT_READ_SET_DIRS = ("objects", "refs", "reftable")
# Files whose presence points git outside the copy; the repository is refused, not adapted.
GIT_ESCAPES = ("commondir", "objects/info/alternates", "objects/info/http-alternates")
# Extension keys carried into the rebuilt config: what git needs to read the object store and
# refs. Any other extension (worktreeConfig, which re-enables config.worktree, among them)
# makes the repository refused.
SAFE_EXTENSIONS = {"objectformat", "refstorage"}
# The only keys the rebuilt config may hold, each with the exact value shape it accepts. A
# value is matched whole, so one carrying a newline (a smuggled second config line) fails.
SAFE_CONFIG_VALUES = {
    "core.repositoryformatversion": re.compile(r"[01]"),
    "extensions.objectformat": re.compile(r"sha1|sha256"),
    "extensions.refstorage": re.compile(r"files|reftable"),
}


class UnsafeRepository(ValueError):
    """The retained .git cannot be read through an allowlisted copy without trusting it."""


def _copy_read_set(source: Path, target: Path) -> None:
    """Copy only GIT_READ_SET_* from source to target, without following or copying a link:
    any symlink or special file in the read set refuses the repository."""
    target.mkdir()
    for name in GIT_READ_SET_FILES:
        path = source / name
        if not os.path.lexists(path):
            continue
        if path.is_symlink() or not path.is_file():
            raise UnsafeRepository(f".git/{name} is not a regular file")
        shutil.copy2(path, target / name, follow_symlinks=False)
    for name in GIT_READ_SET_DIRS:
        root = source / name
        if not os.path.lexists(root):
            continue
        if root.is_symlink() or not root.is_dir():
            raise UnsafeRepository(f".git/{name} is not a plain directory")
        for directory, dirs, files in os.walk(root, followlinks=False):
            here = Path(directory)
            relative = here.relative_to(source)
            (target / relative).mkdir(parents=True, exist_ok=True)
            for entry in dirs + files:
                path = here / entry
                mode = path.lstat().st_mode
                if stat.S_ISLNK(mode):
                    raise UnsafeRepository(f".git/{(relative / entry).as_posix()} is a symlink")
                if entry in files:
                    if not stat.S_ISREG(mode):
                        raise UnsafeRepository(f".git/{(relative / entry).as_posix()} is not a regular file")
                    shutil.copy2(path, target / relative / entry, follow_symlinks=False)


def _sanitised_git_dir(workspace: Path, scratch: Path) -> Path:
    """An allowlisted copy of workspace/.git under scratch: only the read set
    (GIT_READ_SET_*), with a config rebuilt from core.repositoryformatversion and the
    SAFE_EXTENSIONS keys. Reading the subject's config is data only (--no-includes; nothing in
    it is run). Raises UnsafeRepository for a .git that is not a plain directory, a link or
    special file in the read set, a file in GIT_ESCAPES, or any other extension."""
    source = workspace / ".git"
    if source.is_symlink() or not source.is_dir():
        raise UnsafeRepository(".git is not a plain directory (a gitfile, a link or missing)")
    for escape in GIT_ESCAPES:
        if os.path.lexists(source / escape):
            raise UnsafeRepository(f".git/{escape} points outside the repository")
    config_file = source / "config"
    if config_file.is_symlink():
        raise UnsafeRepository(".git/config is a symlink")
    kept: dict[str, str] = {}
    if config_file.is_file():
        # -z: each record is "key\nvalue\0", so a value holding a newline cannot pose as a
        # second record; it fails the whole-value match below instead.
        listed = subprocess.run(
            [*track_b.GIT, "config", "--file", str(config_file), "--no-includes", "-z", "--get-regexp",
             r"^(core\.repositoryformatversion|extensions\..+)$"],
            capture_output=True,
            text=True,
            env=track_b.git_env(),
            timeout=track_b.GIT_TIMEOUT,
        )
        if listed.returncode not in (0, 1):
            raise UnsafeRepository(f".git/config could not be read: {listed.stderr.strip()[:200]}")
        for record in listed.stdout.split("\0") if listed.returncode == 0 else []:
            if not record:
                continue
            key, _, value = record.partition("\n")
            key = key.lower()
            shape = SAFE_CONFIG_VALUES.get(key)
            if shape is None:
                raise UnsafeRepository(f"{key} is set; only {sorted(SAFE_CONFIG_VALUES)} are read")
            if "\n" in value or "\0" in value or not shape.fullmatch(value):
                raise UnsafeRepository(f"{key} has an unsupported value")
            kept[key] = value
    target = scratch / "git"
    _copy_read_set(source, target)
    config = target / "config"
    config.write_text("[core]\n\tbare = false\n", encoding="utf-8")
    for key, value in kept.items():
        subprocess.run(
            [*track_b.GIT, "config", "--file", str(config), key, value],
            check=True, capture_output=True, text=True, env=track_b.git_env(), timeout=track_b.GIT_TIMEOUT,
        )
    return target


def _copy_workspace(source: Path, target: Path) -> list[str]:
    """Copy a retained workspace, keeping links as links and skipping special files (a FIFO
    or socket would make copy2 raise or block). Returns the skipped paths, relative to source."""
    skipped: list[str] = []

    def ignore(directory: str, names: list[str]) -> list[str]:
        found = track_b.special_files(directory, names)
        skipped.extend(Path(directory, name).relative_to(source).as_posix() for name in found)
        return found

    shutil.copytree(source, target, symlinks=True, ignore=ignore)
    return sorted(skipped)


def check_integrity(row: dict[str, Any], run_dir: Path) -> tuple[list[str], list[str]]:
    """(failures, untracked). Each failure is a sentence; no failures means the workspace is
    the code the session left behind. untracked lists the session's untracked paths."""
    failures: list[str] = []
    workspace = _workspace(run_dir)
    log = run_dir / "pty.log"
    if workspace.is_symlink():
        return [f"workspace is a link: {workspace}"], []
    if not workspace.is_dir():
        return [f"workspace missing: {workspace}"], []
    if not log.is_file():
        return [f"pty.log missing: {log}"], []
    try:
        # A nested repository is refused before git runs at all: its own .git/config would apply
        # if git ever recursed into it.
        nested = _nested_git_dirs(workspace)
        if nested:
            return [f"nested repository in the work tree: {nested[:5]}"], []
        with tempfile.TemporaryDirectory(prefix="track-b-gitdir-") as scratch:
            git_dir = _sanitised_git_dir(workspace, Path(scratch))
            head = _read_only_git(workspace, "rev-parse", "HEAD", git_dir=git_dir)
            staged = _read_only_git_raw(workspace, "ls-files", "--stage", "-z", git_dir=git_dir).split("\0")
            gitlinks = [entry.split("\t", 1)[-1] for entry in staged if entry.startswith("160000 ")]
            if gitlinks:
                return [f"submodule (gitlink) entries in the index: {gitlinks[:5]}"], []
            # -z and no strip: porcelain lines can start with a space, and a path can too.
            tracked = [
                entry
                for entry in _read_only_git_raw(
                    workspace, "status", "--porcelain=v1", "-z", "--untracked-files=no", "--ignore-submodules=all",
                    git_dir=git_dir,
                ).split("\0")
                if entry
            ]
            untracked = [
                entry
                for entry in _read_only_git_raw(workspace, "ls-files", "--others", "-z", git_dir=git_dir).split("\0")
                if entry
            ]
    except Exception as exc:
        return [f"git failed: {type(exc).__name__}: {exc}"], []
    if head != row.get("commit"):
        failures.append(f"HEAD {head} is not the recorded commit {row.get('commit')}")
    if tracked:
        failures.append(f"tracked tree not clean: {len(tracked)} modified path(s)")
    cutoff = log.stat().st_mtime
    newer = _newer_than(workspace, cutoff)
    if newer:
        failures.append(f"{len(newer)} file(s) newer than pty.log: {sorted(newer)[:5]}")
    return failures, sorted(untracked)


def _nested_git_dirs(workspace: Path) -> list[str]:
    """Workspace-relative paths of every .git entry (directory, gitfile or link) below the top
    level. The walk never follows a link and never enters a .git it finds."""
    found = []
    for directory, dirs, names in os.walk(workspace, followlinks=False):
        here = Path(directory)
        if here == workspace:
            dirs[:] = [name for name in dirs if name != ".git"]
            names = [name for name in names if name != ".git"]
        for name in [*dirs, *names]:
            if name == ".git":
                found.append((here / name).relative_to(workspace).as_posix())
        dirs[:] = [name for name in dirs if name != ".git"]
    return sorted(found)


def _newer_than(workspace: Path, cutoff: float) -> list[str]:
    """Workspace-relative paths outside .git whose own lstat mtime is after cutoff. The walk
    never follows a symlink: a link is one entry (its own mtime), never a tree, so a link to a
    host directory cannot pull host files in and a link cycle cannot hang the walk."""
    newer = []
    for directory, dirs, names in os.walk(workspace, followlinks=False):
        here = Path(directory)
        if here == workspace:
            dirs[:] = [name for name in dirs if name != ".git"]
        # os.walk lists a directory symlink in dirs and does not descend into it; check it here.
        entries = names + [name for name in dirs if (here / name).is_symlink()]
        for name in entries:
            path = here / name
            try:
                if path.lstat().st_mtime > cutoff:
                    newer.append(path.relative_to(workspace).as_posix())
            except OSError:
                continue
    return newer


def _session_exception(row: dict[str, Any]) -> bool:
    """Whether the original session itself raised (so it measured nothing). An evidence-parse
    note the runner appended as "; evidence: ..." after a measured session is not one: the
    re-verified verdict stands for that row. A row with an explicit session_exception wins."""
    if "session_exception" in row:
        return bool(row["session_exception"])
    error = str(row.get("error") or "")
    return bool(error.split("; evidence:", 1)[0].strip())


def _evidence(run_dir: Path, condition: str) -> dict[str, Any]:
    """The runner's own evidence reader (track_b.collect_evidence): a value the retained run did
    not record stays None, never 0, and a PACT run with no session journal has unrecorded
    handoffs. Parser errors are kept on the row under evidence_errors."""
    evidence, errors = track_b.collect_evidence(run_dir / "config", journal_expected=condition == "pact")
    return {**evidence, "evidence_errors": errors}


def reverify_row(row: dict[str, Any], source: Path, out: Path, tasks_root: Path) -> dict[str, Any]:
    run_dir = _run_dir(source, row)
    original_hidden = row.get("hidden") or {}
    new: dict[str, Any] = {
        key: row.get(key)
        for key in ("task", "condition", "sample", "run_id", "workspace", "log", "commit", "branch", "sentinel", "timed_out",
                    "elapsed_seconds", "auto_approvals", "screens_cleared", "exit_code")
    }
    new.update(
        schema="pact-bench/track-b-run/1",
        original={
            "status": row.get("status"),
            "hidden_rc": original_hidden.get("rc"),
            "hidden_passed": original_hidden.get("passed"),
            "harness": row.get("harness"),
        },
        # The raw rows record no session cap; the verifier cap is the re-verification's own.
        session_timeout_seconds=row.get("session_timeout_seconds"),
        verifier_timeout_seconds=track_b.VERIFIER_TIMEOUT,
        session_exception=_session_exception(row),
        error=row.get("error"),
    )
    new.update(_evidence(run_dir, str(row["condition"])))
    # The paths this row was scored from (inside --source); the recorded absolute path is kept
    # as data only, because it names where the session ran, not where the retained run is now.
    new.update(workspace=str(_workspace(run_dir)), log=str(run_dir / "pty.log"),
               recorded_workspace=row.get("workspace"))
    # A workspace the subject left as a link or a non-directory, or linked outside itself, is the
    # runner's measured fail (track_b.unusable_workspace), never an integrity error: there is no tree to check, so
    # integrity is recorded as not checked rather than failed.
    unusable = track_b.unusable_workspace(_workspace(run_dir))
    failures, untracked = ([], []) if unusable is not None else check_integrity(row, run_dir)
    new["integrity"] = {"passed": not failures, "failures": failures, "untracked": untracked}
    if unusable is not None:
        new["integrity"].update(passed=None, not_checked=f"the workspace is {unusable}")
        new["hidden"] = track_b.unusable_workspace_result(unusable)
    elif failures:
        new["hidden"] = {"rc": None, "passed": False, "verdict": "error", "output_tail": "; ".join(failures)}
        new["error"] = "IntegrityError: " + "; ".join(failures)
    else:
        verify_dir = out / "verify" / str(row["task"]) / str(row["condition"]) / f"sample-{int(row['sample'])}"
        # As run_one does: a process that drops the marker and leaves the scratch copy escapes the
        # sweep, so the uid's orphans started since now are listed after it. Under --jobs > 1 a
        # sibling row's orphan lands here too, so the rows whose windows overlapped are recorded.
        window = f"reverify/{row['task']}/{row['condition']}/sample-{int(row['sample'])}"
        try:
            task = track_b.load_task(tasks_root / str(row["task"]))
            scratch = Path(tempfile.mkdtemp(prefix="track-b-reverify-"))
        except (track_b.TaskDefinitionError, OSError) as exc:
            # As a verifier raise is: this row's unjudged error, never an abort of the whole run,
            # and taken before the census opens, so no window is left open.
            failure = f"{type(exc).__name__}: {exc}"
            new["hidden"] = {"rc": None, "passed": False, "verdict": "error", "output_tail": failure}
            new["error"] = f"VerifierError: setup: {failure}"
            return _finish(new)
        before = track_b.census_open(window)
        # A per-row marker: subject code the hidden tests import can start detached children,
        # and the sweep finds them by it (or by a cwd inside the scratch copy).
        marker = scratch.name
        try:
            copy = scratch / "workspace"
            try:
                new["integrity"]["skipped_special"] = _copy_workspace(_workspace(run_dir), copy)
            except (OSError, shutil.Error) as exc:
                failure = f"copy failed: {type(exc).__name__}: {exc}"
                new["integrity"].update(passed=False, failures=[failure])
                new["hidden"] = {"rc": None, "passed": False, "verdict": "error", "output_tail": failure}
                new["error"] = "IntegrityError: " + failure
            else:
                try:
                    # An earlier re-verification's tree holds what subject code wrote (a
                    # read-only directory included); a removal failure is this row's error.
                    track_b.fresh_dir(verify_dir)
                    new["hidden"] = track_b.run_hidden_tests(task, copy, verify_dir, marker=marker)
                except Exception as exc:
                    # As run_one does: a verifier raise is this row's harness error, never an
                    # abort of the whole re-verification.
                    failure = f"{type(exc).__name__}: {exc}"
                    new["hidden"] = {"rc": None, "passed": False, "verdict": "error", "output_tail": failure}
                    new["error"] = f"VerifierError: {failure}"
        finally:
            new["swept_pids"] = track_b.sweep_run_processes(marker, [scratch])
            left, new["surviving_processes_window_overlap"] = track_b.census_close(window, before)
            new["surviving_processes"] = left
            # _remove_tree makes read-only directories the copy kept writable first; a removal
            # that still fails is recorded on the row, never left behind silently.
            new["scratch_cleanup_error"] = track_b.cleanup_error(scratch)
        # What this phase records: a process the sweep had to kill or that survived it, and a
        # scratch copy left behind. A uid-wide census also lists other tools' orphans, so a
        # survivor cannot be pinned on this row's subject code.
        new["isolation"] = {
            "session_scanned": False,
            "swept_pids": {"after_verify": new["swept_pids"]},
            "surviving_processes": left,
            "surviving_processes_window_overlap": new["surviving_processes_window_overlap"],
            "cleanup_error": new["scratch_cleanup_error"],
        }
    return _finish(new)


def _finish(new: dict[str, Any]) -> dict[str, Any]:
    """The fields every re-verified row ends with. Every row, whichever branch it took, carries an
    isolation record judged by the runner's own not-clean rule (track_b.dirty_flags) over what its
    phase recorded and its hidden result, so an unusable workspace (hidden.workspace_unverifiable)
    is not clean here as in a live run. The session was never scanned (session_scanned false), so
    an unflagged row is clean None, never clean. A row that is not measured enters neither count."""
    isolation = new.setdefault("isolation", {"session_scanned": False})
    isolation["clean"] = False if track_b.dirty_flags(isolation, new["hidden"]) else None
    new["outcome_pass"] = bool(new["hidden"].get("passed"))
    new["completed"] = bool(new["sentinel"])
    new["status"] = track_b.classify(new)
    return new


def _changed_verdicts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every row whose re-verified status OR hidden-test verdict differs from the original
    scorer's. Status alone hides a verdict change on a timed-out row (timeout-first: the
    status stays timeout whether its hidden tests pass or fail)."""
    changed = []
    for row in rows:
        hidden = row.get("hidden") or {}
        same_status = row["status"] == row["original"]["status"]
        same_verdict = bool(hidden.get("passed")) == bool(row["original"]["hidden_passed"])
        if same_status and same_verdict:
            continue
        changed.append(
            {
                "task": row["task"],
                "condition": row["condition"],
                "sample": row["sample"],
                "original_status": row["original"]["status"],
                "original_hidden_rc": row["original"]["hidden_rc"],
                "original_hidden_passed": row["original"]["hidden_passed"],
                "reverified_status": row["status"],
                "reverified_hidden_passed": bool(hidden.get("passed")),
                "reverified_counts": hidden.get("counts"),
                "integrity_passed": row["integrity"]["passed"],
            }
        )
    return changed


# What these rows' elapsed_seconds is, stated only as far as the data goes: the value is copied
# from the original rows, and the runner that recorded it is not in this tree.
ELAPSED_CAVEAT = (
    "elapsed_seconds is copied unchanged from the original run rows; the runner that recorded it is not "
    "in this tree, so the span it measures is not recorded here; session_seconds was not recorded"
)
# Untracked directories summarised as one entry: tool-managed trees whose file list says nothing.
BULK_DIRS = {".venv", "venv", "env", ".tox", "node_modules", ".mypy_cache", ".pytest_cache", ".ruff_cache"}


def _summarise_untracked(paths: list[str]) -> dict[str, Any]:
    """{"paths": files listed one by one, "directories": [{"path", "files"}]}. A path under a
    bulk directory (by name, or a directory holding an untracked pyvenv.cfg) is counted under
    the shallowest such directory instead of listed."""
    venvs = {path.rsplit("/", 1)[0] for path in paths if path.endswith("/pyvenv.cfg")}
    counts: dict[str, int] = {}
    listed: list[str] = []
    for path in paths:
        parts = path.split("/")
        prefix = None
        for depth in range(1, len(parts)):
            candidate = "/".join(parts[:depth])
            if parts[depth - 1] in BULK_DIRS or candidate in venvs:
                prefix = candidate
                break
        if prefix is None:
            listed.append(path)
        else:
            counts[prefix] = counts.get(prefix, 0) + 1
    return {
        "paths": sorted(listed),
        "directories": [{"path": path, "files": counts[path]} for path in sorted(counts)],
    }


OUTSIDE_REPO = "external"


def _source_label(source: Path, given: str) -> str:
    """The --source actually used: repository-relative when it is inside the repository (the
    committed form), else its last component under OUTSIDE_REPO, so a re-derivation from a copy
    elsewhere still yields an artifact that names no host path."""
    try:
        return source.relative_to(track_b.REPO.resolve()).as_posix()
    except ValueError:
        return f"{OUTSIDE_REPO}/{source.name}"


def _checked_plugin(probe: Path, expected: str) -> dict[str, Any]:
    """The plugin identity to publish. Rows recorded by the original runner name no plugin, and
    the probe manifest names whatever plugin was prepared last, so the identity is taken from the
    manifest only when it is the commit the caller says the sessions ran; anything else refuses."""
    if not re.fullmatch(r"[0-9a-f]{7,64}", expected):
        raise SystemExit(f"--plugin-sha {expected!r}: expected at least 7 lowercase hex digits")
    plugin = track_b.probe_provenance(probe)
    if not str(plugin.get("plugin_sha") or "").startswith(expected):
        raise SystemExit(
            f"--plugin-sha {expected} does not match the probe manifest's plugin sha {plugin.get('plugin_sha')} "
            f"({probe / 'manifest.json'}): prepare the probe at the commit the sessions ran"
        )
    return plugin


def _file_caveats(path: str | None) -> list[str]:
    if not path:
        return []
    try:
        caveats = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SystemExit(f"--caveats-file {path}: {type(exc).__name__}: {exc}") from None
    if not isinstance(caveats, list) or not all(isinstance(item, str) for item in caveats):
        raise SystemExit(f"{path}: expected a JSON list of strings")
    return caveats


def main(argv: list[str] | None = None) -> int:
    # Rows, scorecard and summary can carry the provider token (an error text, a caveat), as the
    # runner's can: create everything 0600/0700 under a private umask, as track_b.main does.
    with prepare.private_umask():
        return _reverify(argv)


def _reverify(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(description="Re-verify retained Track B workspaces under the shipped verifier.")
    parser.add_argument("--source", required=True, help="retained raw run directory holding results.jsonl")
    parser.add_argument("--out", required=True, help="output directory (gitignored run state)")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--model", required=True, help="the model the raw rows were produced with")
    parser.add_argument("--samples", type=int, required=True)
    parser.add_argument("--probe", default=str(track_b.DEFAULT_PROBE), help="prepared probe whose manifest names the plugin")
    parser.add_argument("--tasks-root", default=str(track_b.TASKS))
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--caveat", action="append", default=[],
                        help="a run-specific caveat appended to the scorecard (repeatable)")
    parser.add_argument("--caveats-file", default=None,
                        help="a JSON list of run-specific caveats, appended before any --caveat")
    parser.add_argument("--derived-session-cap", type=int, default=None,
                        help="session cap derived from the raw elapsed times, when the rows record none")
    parser.add_argument("--plugin-sha", required=True,
                        help="the plugin commit the sessions ran (at least 7 hex digits); the probe manifest must name it")
    args = parser.parse_args(argv)
    # ~ is expanded for every path argument, as track_b.run_matrix does for --out and --probe.
    source = Path(args.source).expanduser().resolve()
    out = Path(args.out).expanduser().resolve()
    # --out is rewritten (verify/ trees removed, results replaced): it must never be, contain or
    # sit inside the retained run it re-verifies.
    if out == source or out.is_relative_to(source) or source.is_relative_to(out):
        raise SystemExit(f"--out {out} overlaps --source {source}; choose an output outside the retained run")
    # A typo'd --source must not read as an empty population and exit 0.
    if not (source / "results.jsonl").is_file():
        raise SystemExit(f"--source {source} has no results.jsonl")
    # The runner's own reader: a non-JSON line, a row without a usable key or a duplicated key
    # is refused by name, never re-verified twice or skipped. Read, and refused if out of scope,
    # before anything is written.
    raw = track_b.read_result_rows(source / "results.jsonl")
    refuse_shipped_runner_rows(raw, source / "results.jsonl")
    tasks_root = Path(args.tasks_root).expanduser()
    probe = Path(args.probe).expanduser()
    plugin = _checked_plugin(probe, args.plugin_sha)
    # Every argument is checked before --out is created or any row is re-verified: a bad one
    # found after the work would leave a results.jsonl with no scorecard behind it.
    if args.jobs < 1:
        raise SystemExit(f"--jobs must be at least 1, got {args.jobs}")
    if args.derived_session_cap is not None and args.derived_session_cap < 1:
        raise SystemExit(f"--derived-session-cap must be at least 1, got {args.derived_session_cap}")
    caveats = _file_caveats(args.caveats_file)
    recorded_samples = track_b.population(raw)["samples"]
    if raw and args.samples != recorded_samples:
        raise SystemExit(
            f"--samples {args.samples} does not match the source rows, which hold samples 1-{recorded_samples}"
        )
    out.mkdir(parents=True, exist_ok=True)
    # Two re-verifications into one --out would remove each other's verify/ trees mid-run.
    lock = track_b.lock_dir(out, "another re-verification holds this --out; wait for it or choose another")
    try:
        return _write_reverification(args, source, out, tasks_root, probe, plugin, raw, caveats)
    finally:
        os.close(lock)


def _write_reverification(
    args: argparse.Namespace,
    source: Path,
    out: Path,
    tasks_root: Path,
    probe: Path,
    plugin: dict[str, Any],
    raw: list[dict[str, Any]],
    file_caveats: list[str],
) -> int:
    """_reverify after its arguments and the source rows are checked and --out is locked."""
    # Every per-row verify/ tree is this run's: one an earlier re-verification left (for a row
    # that now fails integrity, or that the source no longer holds) would sit beside these rows
    # and be counted in verify_redaction.
    try:
        track_b.fresh_dir(out / "verify")
    except OSError as exc:
        raise SystemExit(f"{out / 'verify'}: cannot clear an earlier re-verification's trees: {exc}") from None
    # Subject code the hidden tests import runs as the operator and can write the shared verifier
    # interpreter, which every later and concurrent row then runs under: fingerprinted around the
    # whole re-verification, as the runner does around each job.
    venv = track_b.BENCH_PYTHON.parent.parent
    venv_before = track_b.tree_fingerprint(venv)
    # Provenance is read now, and every row reads its task from a copy taken beside it, so an edit
    # to --tasks-root during the re-verification never reaches a row that names this tree.
    # Hashed before the read and checked after the copy: an edit inside that window refuses the
    # re-verification before anything is published.
    names = sorted({str(row["task"]) for row in raw if (tasks_root / str(row["task"])).is_dir()})
    dest = out / track_b.TASKS_SNAPSHOT
    before = {name: track_b.task_tree_digest(tasks_root / name, dest) for name in names}
    harness = track_b.harness_provenance()
    snapshot = snapshot_tasks_root(tasks_root, [str(row["task"]) for row in raw], dest)
    track_b.refuse_changed_snapshot(before, {name: tasks_root / name for name in names}, {name: snapshot / name for name in names}, dest)
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(pool.map(lambda row: reverify_row(row, source, out, snapshot), raw))
    verifier_python_changed = venv_before != track_b.tree_fingerprint(venv)
    rows.sort(key=lambda row: (row["task"], row["condition"], int(row["sample"])))
    # The CLI on this host did not run the sessions; the version the sessions ran under was
    # not recorded. Named for the verifier so it is never read as the sessions' version.
    harness["verifier_claude_version"] = harness.pop("claude_version", None)
    # harness_provenance reads tasks_tree and tasks_dirty from the repository's bench/tasks; the
    # hidden tests came from --tasks-root, so any other root publishes them as unknown.
    if tasks_root.resolve() != track_b.TASKS.resolve():
        harness["tasks_tree"] = None
        harness["tasks_dirty"] = None
    token = track_b.provider_token(probe)
    for row in rows:
        # Each re-verified verdict was produced by this harness, so each row records it (the
        # scorecard's harness_rows is read from the rows). A source row carries none (one that does
        # is refused), so original.harness is always None.
        row["harness"] = harness
        track_b.redact_row(row, token)
    # The per-row verify/ trees hold what subject code wrote during verification (JUnit output,
    # verifier-home/, verifier-tmp/): they are redacted like the runner's run directories.
    verify_redacted, verify_failed = track_b.redact_tree([out / "verify"], [token] if token else [])
    track_b.write_result_file(out, "results.jsonl", "".join(json.dumps(row) + "\n" for row in rows))
    integrity_passed = sum(1 for row in rows if row["integrity"]["passed"])
    integrity_not_checked = sum(1 for row in rows if row["integrity"]["passed"] is None)
    # Recorded only when every row records its cap: one row's record says nothing of the rest.
    caps_recorded = sum(1 for row in rows if row.get("session_timeout_seconds"))
    session_recorded = bool(rows) and caps_recorded == len(rows)
    derivation = {
        "source": _source_label(source, args.source) + "/results.jsonl",
        # Where the hidden tests were read from (repository-relative inside the repository).
        "tasks_root": _source_label(tasks_root.resolve(), args.tasks_root),
        "producer": "bench/runner/reverify.py through track_b.build_documents",
        "method": "re-verification of every retained workspace under the shipped verifier",
        "raw_runner_revision": ORIGINAL_SCORER,
        # The raw rows name no plugin: the published identity is the probe manifest's, accepted
        # only because it matched the commit the caller named.
        "plugin": {"source": "probe manifest at re-verification, matched to --plugin-sha", "expected_sha": args.plugin_sha},
        # The raw rows record no model either: the published one is the caller's --model.
        "model": {"source": "operator-supplied --model: the raw rows record no model", "value": args.model},
        "fields_normalised_to_the_fixed_runner": {
            "outcome_pass": "hidden.passed from the re-verification",
            "completed": "sentinel, as recorded",
            "timed_out": "as recorded",
            "verifier_timeout_seconds": track_b.VERIFIER_TIMEOUT,
            "tokens": "recomputed from the retained transcripts by the shipped parse_tokens",
            "journal": "recomputed from the retained journals by the shipped parse_journal",
        },
        "caps": {
            "verifier": {"recorded": True, "seconds": track_b.VERIFIER_TIMEOUT,
                         "evidence": "the re-verification's own cap, recorded in every row"},
            "session": (
                {"recorded": True}
                if session_recorded
                else {"recorded": False, "derived_seconds": args.derived_session_cap,
                      "evidence": (
                          "no raw row records the cap; derived from the elapsed times of the timed-out runs"
                          if not caps_recorded
                          else f"{caps_recorded} of {len(rows)} raw rows record a cap; the cap of the others is "
                          "derived from the elapsed times of the timed-out runs"
                      )}
            ),
        },
        "integrity": {
            "rule": INTEGRITY_RULE,
            "checks": INTEGRITY_CHECKS,
            "rows": len(rows),
            "passed": integrity_passed,
            # Rows whose workspace the subject left as a link or a non-directory: measured fails
            # with no tree to check, so neither passed nor failed.
            "not_checked": integrity_not_checked,
            # Untracked session output was copied with the workspace and scored, as originally.
            "rows_with_untracked_files": sum(1 for row in rows if row["integrity"]["untracked"]),
            # Workspace-relative paths only, one record per row that had untracked files.
            # Bulk directories (a virtualenv, node_modules, tool caches) are one entry with a file
            # count; the full per-file list stays in the gitignored results.jsonl.
            "untracked_by_row": [
                {"task": row["task"], "condition": row["condition"], "sample": row["sample"],
                 **_summarise_untracked(row["integrity"]["untracked"])}
                for row in rows
                if row["integrity"]["untracked"]
            ],
        },
        "changed_verdicts": _changed_verdicts(rows),
        # The raw rows do not record the secret their sessions used; the --probe token is the
        # only one there is, and an empty one is stated, never left to read as "redacted".
        "redaction": (
            "the provider token the --probe manifest names" if token
            else "none: the --probe manifest names no readable token, so nothing was redacted"
        ),
        "verify_redaction": {"redacted": len(verify_redacted), "failed": verify_failed},
        "verifier_python_changed": verifier_python_changed,
    }
    # The runner's elapsed_seconds caveat defines what the SHIPPED runner records; these rows
    # were recorded by the original runner, so that caveat is replaced, not repeated.
    caveats = [caveat for caveat in track_b.RUN_CAVEATS if not caveat.startswith("elapsed_seconds ")] + [
        "outcomes are from a re-verification of the retained workspaces under the shipped verifier; "
        "the original scorer was " + ORIGINAL_SCORER,
        ELAPSED_CAVEAT,
    ] + file_caveats + list(args.caveat)
    if verifier_python_changed:
        caveats.append(
            "the verifier interpreter (bench/.venv) changed during the re-verification, so a verdict may have "
            "run under code a subject wrote there; no verdict of this run is trustworthy"
        )
    scorecard, summary = track_b.build_documents(
        rows,
        run_id=args.run_id,
        provenance=plugin,
        model=args.model,
        this_invocation={"samples": args.samples},
        harness=harness,
        caveats=caveats,
        # The source run's own record of replaced attempts, carried into the derived scorecard.
        retried_attempts=track_b.retried_attempts(source / "retried.jsonl"),
        derivation=derivation,
    )
    track_b.redact_row(scorecard, token)
    track_b.redact_row(summary, token)
    track_b.write_result_file(out, "scorecard.json", json.dumps(scorecard, indent=2) + "\n")
    track_b.write_result_file(out, "summary.json", json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"rows": len(rows), "integrity_passed": integrity_passed,
                      "status_counts": scorecard["status_counts"],
                      "changed_verdicts": derivation["changed_verdicts"]}, indent=2))
    return reverify_exit_code(rows, verify_failed, verifier_python_changed=verifier_python_changed)


def reverify_exit_code(
    rows: list[dict[str, Any]], verify_redaction_failed: list[Any] | None = None, verifier_python_changed: bool = False
) -> int:
    """0 only when there were rows, every one passed integrity, the re-verification itself judged
    every one (no VerifierError row, and no no_verdict row whose every verifier attempt timed
    out), every scratch copy was removed, every verify/ file was redacted, and the verifier
    interpreter did not change during it: a run that judged or cleaned up less than all of it,
    or judged under a changed interpreter, is not a success."""
    if verifier_python_changed:
        return 1
    judged = all(
        not str(row.get("error") or "").startswith("VerifierError") and row.get("status") != "no_verdict" for row in rows
    )
    cleaned = all(not row.get("scratch_cleanup_error") for row in rows) and not verify_redaction_failed
    # A row integrity could not check (an unusable workspace) is a measured fail, not a failure.
    return 0 if rows and judged and cleaned and all(row["integrity"]["passed"] is not False for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
