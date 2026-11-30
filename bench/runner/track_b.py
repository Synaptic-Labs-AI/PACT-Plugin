#!/usr/bin/env python3
"""Track B PTY runner and scorecard.

WHAT THIS OWNS
  - Seed a fixture into a fresh workspace OUTSIDE the repository (under a temp
    root) and git-init it under a fixed pact-bench identity with global/system
    git config, hooks and gpg signing neutralised.
  - Drive an interactive PTY session for the PACT or solo condition and detect
    completion with an absolute sentinel file.
  - Run the task's hidden tests after the agent exits, under an allowlisted
    environment with a runner-owned pytest config, and score a pass only by
    verdict.is_pass: exit 0 and a JUnit report with at least one passed and no
    skipped, xfailed, failed or errored test.
  - Write per-run run.json, a scorecard.json and a summary.json.

ISOLATION (see README for what is NOT isolated)
  The agent child and the verifier child get only PATH/LANG/TERM/LC_* from the
  host. CLAUDE.md loading is on in both arms; a workspace with a memory file in
  it or any parent is refused before the session, and a memory file that appears
  outside the workspace during it marks the row not clean. Git never inherits a
  GIT_* variable from the host: git_env() strips them and sets only its own (global
  and system config off, the fixed identity), and the status read adds
  GIT_OPTIONAL_LOCKS. Everything the subject is given lives in a
  private 0700 job directory under the temp root, git discovery stops there, its
  Bash and hook subprocesses run without the provider credential, and every
  process carrying the job's marker is killed before verification; the finished
  work is then archived into run_dir and an isolation scan is recorded per row.
  The subject still runs as the operator's uid, so it can open any path that uid
  can; the scan records reach it can see, not reach it cannot. The verifier's
  pytest imports subject code in-process, so a hostile subject can still tamper
  with the verdict from inside its own import; that residual is documented, not
  closed.

USED BY
  bench/runner/reverify.py, which re-verifies retained runs through the names in
  REVERIFY_API (the verifier, the evidence reader, the producer, the row reader,
  provenance and redaction); bench/tests and the bench-harness CI job. Its scorecard
  and summary shapes are consumed by the committed Track B results.
"""
from __future__ import annotations

import argparse
import bisect
import concurrent.futures
import errno
import fcntl
import hashlib
import json
from collections import Counter
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import dataclasses
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "bench"
sys.path.insert(0, str(BENCH))
from external.runner import prepare
from runner import taskdef, verdict

TASKS = BENCH / "tasks"
DEFAULT_PROBE = BENCH / ".runs" / "external" / "probe"
DEFAULT_OUT = BENCH / ".runs" / "track-b"
BENCH_PYTHON = BENCH / ".venv" / "bin" / "python"
CLAUDE = Path.home() / ".local" / "bin" / "claude"
MODEL = "deepseek-flash[1m]"
VERIFIER_TIMEOUT = 300
# The verdict rule and the verifier argv live in runner/verdict.py, shared with
# bench/tasks/validate.py; these names are re-exported for the runner's existing callers.
VERIFIER_BOOTSTRAP = verdict.VERIFIER_BOOTSTRAP
verifier_command = verdict.verifier_command
# Workspaces live outside the repository so no repo/operator .claude/CLAUDE.md is an ancestor.
DEFAULT_TEMP_ROOT = prepare.DEFAULT_TEMP_ROOT
# Each job's private directory is <temp_root>/pb-<random>; the isolation scan reads other
# jobs' names by this prefix, and LEGACY_LIVE_PREFIX by the naming earlier runs used.
LIVE_PREFIX = "pb-"
LEGACY_LIVE_PREFIX = "/tmp/pact-track-b-"
# Every process the subject session starts inherits this marker, so the post-session sweep
# can find a detached or setsid descendant that left the PTY's session group.
RUN_MARKER_KEY = "PACT_BENCH_RUN"
# Credentials the subject's Bash and hook subprocesses must not inherit; the CLI keeps them.
SCRUBBED_ENV_KEYS = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")
# The fixed identity for the seed commit and the agent's commits, never the operator's.
SEED_IDENTITY = {
    "GIT_AUTHOR_NAME": "pact-bench",
    "GIT_AUTHOR_EMAIL": "pact-bench@example.invalid",
    "GIT_COMMITTER_NAME": "pact-bench",
    "GIT_COMMITTER_EMAIL": "pact-bench@example.invalid",
    "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
}
# core.hooksPath and core.excludesFile are neutralised per command as well as in the env,
# because a fixture that ships its own .git keeps that repo's config through git init.
# Config that can run code from a repository is neutralised the same way: an fsmonitor hook, a
# pager and an ssh command are all commands git would execute on the subject's say-so. Filter
# and diff drivers are named per repository and cannot be switched off by -c; code that reads
# a subject's repository (reverify.check_integrity) uses a copied git dir with a sanitised
# config instead, and _git runs only the verbs in GIT_VERBS.
GIT = [
    "git",
    "-c", "core.hooksPath=/dev/null",
    "-c", f"core.excludesFile={os.devnull}",
    "-c", "core.fsmonitor=false",
    "-c", "core.pager=cat",
    "-c", "core.sshCommand=false",
]


@dataclass(frozen=True)
class Task:
    id: str
    directory: Path
    fixture: Path
    hidden_tests: Path
    prompt: Path
    timeout_seconds: int
    # How many tests the hidden suite holds; a pass needs a report with exactly this many. No
    # default: a Task built without it would quietly drop the exact-count clause of the verdict.
    hidden_test_count: int


class TaskDefinitionError(Exception):
    """task.json could not be read, parsed, or indexed by its required fields."""


# Every track_b name bench/runner/reverify.py uses: renaming or reshaping one breaks the
# re-verification, so change both together. bench/tests/test_track_b_results.py checks reverify
# uses nothing outside this list.
REVERIFY_API = (
    "BENCH_PYTHON", "DEFAULT_PROBE", "GIT", "GIT_TIMEOUT", "REPO", "RUN_CAVEATS", "TASKS", "TASKS_SNAPSHOT",
    "refuse_changed_snapshot", "task_tree_digest",
    "VERIFIER_TIMEOUT",
    "build_documents", "classify", "cleanup_error", "collect_evidence", "fresh_dir", "git_env",
    "harness_provenance", "load_task", "lock_dir", "population", "probe_provenance", "provider_token",
    "read_result_rows", "redact_row", "redact_tree", "retried_attempts", "run_hidden_tests",
    "special_files", "sweep_run_processes", "tree_fingerprint", "write_result_file",
    "unusable_workspace", "unusable_workspace_result",
    "census_open", "census_close", "links_leaving", "dirty_flags", "TaskDefinitionError",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_task(directory: Path) -> Task:
    try:
        meta = json.loads((directory / "task.json").read_text(encoding="utf-8"))
        # The validator's rule, not a copy of it: schema, id (== the directory name), caps.
        taskdef.check_task_meta(meta, directory.name)
        return Task(
            id=str(meta["id"]),
            directory=directory,
            fixture=directory / str(meta["fixture"]),
            hidden_tests=directory / str(meta["hidden_tests"]),
            prompt=directory / str(meta["prompt"]),
            timeout_seconds=meta["timeout_seconds"],
            hidden_test_count=meta["hidden_test_count"],
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise TaskDefinitionError(f"{directory.name}: {type(exc).__name__}: {exc}") from exc


def discover_tasks(root: Path = TASKS, only: list[str] | None = None) -> list[Task]:
    tasks: list[Task] = []
    for path in sorted(root.glob("*/task.json")):
        try:
            tasks.append(load_task(path.parent))
        except TaskDefinitionError as exc:
            # One bad task must not abort the matrix; skipping it is loud on stderr.
            print(f"track-b: skipping invalid task: {exc}", file=sys.stderr)
    if only:
        wanted = {name.strip() for name in only if name.strip()}
        # A requested id that names no valid task is refused before anything runs or is written:
        # dropping it silently would publish a scorecard that never shows it was asked for.
        unknown = sorted(wanted - {task.id for task in tasks})
        if unknown:
            raise SystemExit(f"unknown or invalid task id(s): {', '.join(unknown)}")
        tasks = [task for task in tasks if task.id in wanted]
    if not tasks:
        raise SystemExit("no tasks selected")
    return tasks


def invalid_task_dirs(root: Path = TASKS) -> list[str]:
    """The directory names under root whose task.json cannot be loaded: the tasks discover_tasks
    skips. The matrix records them in the scorecard, so a skipped task is never silently absent."""
    invalid = []
    for path in sorted(root.glob("*/task.json")):
        try:
            load_task(path.parent)
        except TaskDefinitionError:
            invalid.append(path.parent.name)
    return invalid


def git_env() -> dict[str, str]:
    """The host environment minus every GIT_* key, global/system git config and replace refs
    neutralised, and the fixed pact-bench identity. Deliberately not prepare._git: that raises SystemExit,
    which would escape run_one's and run_matrix's `except Exception` handlers."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    # GIT_NO_REPLACE_OBJECTS: a refs/replace entry in a repository must not change which tree an
    # object id names (tasks_tree, runner_objects), since the dirty flags' status never reads one.
    env.update(SEED_IDENTITY, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1")
    return env


# Every git command the runner runs goes through _git_argv, which allows only the verbs the
# runner itself uses. Diff and filter drivers cannot be switched off from the GIT prefix (they
# are named per repository, .git/info/attributes selects them, and "-c diff.external=" is not
# read as unset), so the guard is the verb: rev-parse, branch --show-current and init run no
# driver or filter in any repository; add, commit, status and ls-files read worktree content,
# which a clean filter can intercept, so they run only on a tree no subject has touched (trusted=True:
# the fixture copy being seeded, the repository's own status) and with attributes taken from
# the empty tree and no attributes file. Neither option reaches $GIT_DIR/info/attributes, which
# git always reads and which can still select a filter its config defines, so a trusted verb
# is refused while that file exists, unless it runs against a git_dir the runner built
# (_status_git_dir), which holds no attributes file to check. Anything else, including a verb
# behind a global option such as --no-pager or -c, is refused.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_NO_ATTRIBUTES = (f"--attr-source={EMPTY_TREE}", "-c", f"core.attributesFile={os.devnull}")
GIT_VERBS = {
    "rev-parse": False, "branch": False, "init": False, "add": True, "commit": True, "status": True, "ls-files": True,
}


# Every git call the runner makes is bounded: git reads a repository's config, including an
# [include] path the subject can point at a FIFO, and that read blocks until a writer opens it.
GIT_TIMEOUT = 60


def _git_argv(work: Path, args: tuple[str, ...], trusted: bool = False, git_dir: Path | None = None) -> list[str]:
    """The full argv for git args run in work, or ValueError when the runner must not run it.
    A verb marked True in GIT_VERBS needs trusted=True and runs with _NO_ATTRIBUTES. With
    git_dir (one _status_git_dir built), work is only the work tree."""
    verb = args[0] if args else ""
    if verb not in GIT_VERBS:
        raise ValueError(f"git {verb or '(nothing)'} is not a verb the runner runs: {list(args)}")
    if verb == "branch" and list(args[1:]) != ["--show-current"]:
        raise ValueError(f"git branch is allowed only as --show-current: {list(args)}")
    needs_trust = GIT_VERBS[verb]
    if needs_trust and not trusted:
        raise ValueError(f"git {verb} reads worktree content and runs only on a tree no subject has touched")
    attributes = _info_attributes(work) if needs_trust and git_dir is None else None
    if attributes is not None:
        raise ValueError(f"git {verb} refused: {attributes} exists, and no option stops it selecting a filter")
    location = () if git_dir is None else ("--git-dir", str(git_dir), "--work-tree", str(work))
    return [*GIT, *(_NO_ATTRIBUTES if needs_trust else ()), *location, "-C", str(work), *args]


def _info_attributes(work: Path) -> Path | None:
    """The repository's info/attributes (in its common git dir, so a linked worktree's too)
    when it exists, else None; None too when work is not a repository yet."""
    try:
        proc = subprocess.run(
            [*GIT, "-C", str(work), "rev-parse", "--path-format=absolute", "--git-path", "info/attributes"],
            capture_output=True, text=True, env=git_env(), timeout=GIT_TIMEOUT,
        )
    except OSError:
        return None  # a timeout propagates: an unread check must never read as "no file"
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    path = Path(proc.stdout.strip())
    return path if os.path.lexists(path) else None


def _git(work: Path, *args: str, trusted: bool = False) -> str:
    proc = subprocess.run(
        _git_argv(work, args, trusted),
        check=True,
        capture_output=True,
        text=True,
        env=git_env(),
        timeout=GIT_TIMEOUT,
    )
    return proc.stdout.strip()


def make_workspace(temp_root: Path) -> Path:
    """A fresh workspace at <live>/workspace, where <live> is a private (0700, mkdtemp) per-job
    directory under temp_root whose random name carries no task, condition or sample. Every
    path the subject is given (HOME, TMPDIR, config, sentinel, plugin copy) lives in <live>,
    outside the repository, so no relative walk from them reaches bench/tasks. Refuses a
    workspace with a Claude Code memory or project settings file in it or any parent (the
    delivery path for operator memory is an ancestor .claude/CLAUDE.md, proved in the probe)."""
    temp_root.mkdir(parents=True, exist_ok=True)
    live = Path(tempfile.mkdtemp(prefix=LIVE_PREFIX, dir=str(temp_root)))
    workspace = live / "workspace"
    workspace.mkdir()
    found = prepare.memory_files_above(workspace)
    if found:
        shutil.rmtree(live, ignore_errors=True)
        raise RuntimeError(f"workspace {workspace} has Claude Code memory or project settings above it: {found}")
    return workspace


def memory_outside_workspace(live: Path) -> list[str]:
    """Claude Code memory or project-settings files that exist, after the session, in the job
    directory or any of its parents, or in the subject's config dir or HOME: places the runner
    never writes one, and from which the CLI would load it. Memory files inside the workspace
    are the subject's own writes and are not listed.
    A place the check cannot read is listed as "unreadable: <path>" rather than raising, so the
    run's finally still verifies, archives and cleans up, and the row is not clean."""
    home = live / "home"
    found: list[str] = []

    def check(where: Path, probe: Any) -> None:
        try:
            found.extend(str(path) for path in probe())
        except OSError as exc:
            found.append(f"unreadable: {exc.filename or where}")

    check(live, lambda: prepare.memory_files_above(live))
    check(live / "config", lambda: prepare.config_memory_files(live / "config"))
    check(
        home,
        lambda: [
            path for path in (home / "CLAUDE.md", home / "CLAUDE.local.md", home / ".claude" / "CLAUDE.md") if path.is_file()
        ],
    )
    rules = home / ".claude" / "rules"
    check(rules, lambda: [rules] if rules.is_dir() and any(rules.iterdir()) else [])
    return sorted(set(found))


def seed_workspace(fixture: Path, workspace: Path) -> None:
    # dirs_exist_ok: make_workspace reserves the path with mkdtemp, so it already exists and
    # is empty; a caller passing a non-existent path (tests) is covered by the same flag.
    # Cache patterns are dropped so the seeded tree does not depend on what a checkout happens
    # to hold (with host ignore neutralised, __pycache__ and .pyc would otherwise be committed).
    shutil.copytree(
        fixture,
        workspace,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"),
    )
    # make_workspace checked an empty directory; a fixture can ship .claude/settings.json
    # (SessionStart hooks) or a CLAUDE.md, so the seeded tree is checked before anything runs.
    found = prepare.memory_files_above(workspace)
    if found:
        raise RuntimeError(f"seeded workspace has Claude Code memory or project settings in it: {found}")
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "--no-gpg-sign", "-m", "seed")):
        _git(workspace, *args, trusted=True)  # the fixture copy, before any subject runs
    # A redirected GIT_DIR would make the seed land in another repository; refuse that.
    toplevel = Path(_git(workspace, "rev-parse", "--show-toplevel")).resolve()
    if toplevel != workspace.resolve():
        raise RuntimeError(f"seed git resolved to {toplevel}, not {workspace.resolve()}")


def build_prompt(task: Task, sentinel: Path) -> str:
    """The authored prompt verbatim, plus a closing sentinel paragraph. The paste send is
    bracketed, so newlines are safe and the agent reads what the task author wrote."""
    prompt = task.prompt.read_text(encoding="utf-8").strip()
    return (
        prompt
        + "\n\nWhen the entire task is complete, all tests have been handled, and all work is committed, "
        + f"write exactly DONE to the absolute path {sentinel} and then stop. "
        + "Do not put this file in the workspace."
    )


def _host_prefixes() -> tuple[str, ...]:
    """The operator's trees the subject must never be handed a path into: this repository
    (worktree or not) and the operator's home (other worktrees, the main checkout, installed
    plugins, ~/.claude)."""
    return tuple(str(path) for path in {REPO.resolve(), Path.home().resolve()})


# What can end a path inside a value: a "/" (a path below it), the end, or a list separator,
# so "/home/u:/usr/bin" names /home/u while "/home/u2" does not.
_HOST_PATH_END = r"(?=$|[/\s:;,='\"])"


def _names_host_path(text: str) -> bool:
    return any(re.search(re.escape(prefix) + _HOST_PATH_END, text) for prefix in _host_prefixes())


def _strip_host_paths(value: Any) -> Any:
    """value with every dict entry whose key or string value names a host path dropped, and
    every such list item dropped, recursively. Applied to whatever the runner copies from the
    probe, so a field added by a later CLI or probe is filtered without being listed here."""
    if isinstance(value, dict):
        return {
            key: _strip_host_paths(item)
            for key, item in value.items()
            if not _names_host_path(str(key)) and not (isinstance(item, str) and _names_host_path(item))
        }
    if isinstance(value, list):
        return [_strip_host_paths(item) for item in value if not (isinstance(item, str) and _names_host_path(item))]
    return value


def build_config(probe: Path, run_dir: Path, workspace: Path) -> Path:
    """The subject's settings.json and .claude.json, derived from the probe's with every host
    path removed. The probe's .claude.json "projects" map (every directory the probe was ever
    trusted in, worktrees and the main checkout included) is replaced by the workspace alone."""
    config_dir = run_dir / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    source = _strip_host_paths(json.loads((probe / "config" / "settings.json").read_text(encoding="utf-8")))
    source.setdefault("env", {})["CLAUDE_CONFIG_DIR"] = str(config_dir)
    source.setdefault("permissions", {})["additionalDirectories"] = [
        str(run_dir / "home"),
        str(run_dir / "tmp"),
        str(config_dir / "teams"),
        str(config_dir / "tasks"),
        str(config_dir / "pact-sessions"),
        str(workspace),
    ]
    (config_dir / "settings.json").write_text(json.dumps(source, indent=2) + "\n", encoding="utf-8")
    state_path = probe / "config" / ".claude.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    state.pop("projects", None)
    state = _strip_host_paths(state)
    state.update(
        {
            "hasCompletedOnboarding": True,
            "hasSeenTasksHint": True,
            "lastOnboardingVersion": "2.1.332",
            "theme": "dark",
            "numStartups": 2,
        }
    )
    state["projects"] = {}
    state["projects"][str(workspace)] = {
        "hasTrustDialogAccepted": True,
        "allowedTools": [],
        "mcpServers": {},
    }
    (config_dir / ".claude.json").write_text(json.dumps(state), encoding="utf-8")
    home = run_dir / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / ".claude.json").write_text(json.dumps(state), encoding="utf-8")
    return config_dir


def write_scrubbed_shell(live: Path) -> Path:
    """<live>/bin/shell: the CLAUDE_CODE_SHELL_PREFIX wrapper. Claude Code 2.1.332 runs every
    Bash-tool and hook command as `<prefix> '<command>'`, so this unsets the provider
    credentials and execs bash on the command; the CLI process itself keeps
    ANTHROPIC_AUTH_TOKEN, so its Authorization: Bearer header is unchanged."""
    bash = shutil.which("bash") or "/bin/bash"
    wrapper = live / "bin" / "shell"
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    wrapper.write_text(
        "#!/bin/sh\n" f"unset {' '.join(SCRUBBED_ENV_KEYS)}\n" f'exec {shlex.quote(bash)} -c "$1"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o700)
    return wrapper


def provider_token(probe: Path) -> str | None:
    """The provider token the probe names, for redaction; None when it cannot be read."""
    try:
        manifest = json.loads((probe / "manifest.json").read_text(encoding="utf-8"))
        return Path(manifest["provider"]["token_file"]).read_text(encoding="utf-8").strip() or None
    except (OSError, KeyError, TypeError, ValueError):
        return None


def _path_outside_repo(path: str) -> str:
    """PATH without its entries inside the repository: every child that runs subject code (the
    session and the verifier) gets this one rule, so neither resolves the repo's tools first."""
    repo = str(REPO.resolve())
    return os.pathsep.join(
        entry for entry in path.split(os.pathsep) if entry and entry != repo and not entry.startswith(f"{repo}/")
    )


def build_env(probe: Path, live: Path) -> dict[str, str]:
    """The subject's environment, every scratch path inside the job's private directory."""
    manifest = json.loads((probe / "manifest.json").read_text(encoding="utf-8"))
    settings = json.loads((probe / "config" / "settings.json").read_text(encoding="utf-8"))
    env = prepare.build_child_env(
        dict(settings.get("env") or {}),
        live,
        Path(manifest["provider"]["token_file"]),
        str(manifest["provider"]["base_url"]),
    )
    env["CLAUDE_CONFIG_DIR"] = str(live / "config")
    # No repository path in the subject's environment. prepare.build_child_env already drops
    # settings env values that are paths; PATH is inherited from the host, so entries inside the
    # repository (a venv's bin, say) are dropped. Entries under the operator's home stay, so the
    # subject keeps the baseline's tools (~/.local/bin, ~/.cargo/bin, plugin bin dirs); the
    # same-uid limit already makes the home reachable, and the README says so.
    env["PATH"] = _path_outside_repo(env.get("PATH", ""))
    # CLAUDE.md loading stays on in both arms (PACT's teammates and post-compaction context read
    # the workspace CLAUDE.md). Operator memory is kept out by the pre-session refusals in
    # make_workspace and seed_workspace and caught after the session by memory_outside_workspace.
    # A fixed identity, so the agent's commits are never the operator's and need no setup step.
    env.update(SEED_IDENTITY)
    # git discovery from HOME, TMPDIR or the config dir stops at the job directory, so it can
    # never resolve to an enclosing repository (the operator worktree, with a real origin).
    env["GIT_CEILING_DIRECTORIES"] = str(live)
    env[RUN_MARKER_KEY] = live.name
    env["CLAUDE_CODE_SHELL_PREFIX"] = str(write_scrubbed_shell(live))
    return env


# Evidence files live in trees the subject can write (CLAUDE_CONFIG_DIR is one of its
# directories), so every read refuses a symlink or non-regular file (a FIFO would block, a
# link to /dev/zero would never end) and stops at a size cap.
EVIDENCE_READ_LIMIT = 64 * 1024 * 1024


def _read_evidence(path: Path, limit: int | None = None) -> bytes | None:
    """The file's bytes, or None when it is not a regular file, is a symlink, or exceeds limit
    (EVIDENCE_READ_LIMIT, read at call time, when none is given). One implementation, shared
    with the verifier's report read: verdict.read_regular."""
    return verdict.read_regular(path, EVIDENCE_READ_LIMIT if limit is None else limit)


def _evidence_files(root: Path, name: str | None = None, parent: str | None = None) -> list[Path]:
    """Every *.jsonl under root (or every file called name), never following a symlinked
    directory, sorted. parent restricts matches to files whose directory has that name."""
    found: list[Path] = []
    if root.is_symlink() or not root.is_dir():
        return found

    def refuse(exc: OSError) -> None:
        # A directory that cannot be listed would drop its files silently, and a total over the
        # rest would read as measured: the value is unrecorded instead.
        raise EvidenceUnreadable(f"unlistable directory: {os.path.relpath(exc.filename or root, root)}")

    for directory, _dirs, files in os.walk(root, followlinks=False, onerror=refuse):
        if parent is not None and Path(directory).name != parent:
            continue
        for item in files:
            if (item == name) if name is not None else item.endswith(".jsonl"):
                found.append(Path(directory) / item)
    return sorted(found)


class EvidenceUnreadable(Exception):
    """An evidence file the bounded reader refused, or a line in it that is not JSON. The parser
    that hit it raises, so collect_evidence records that value as missing (None) with this
    note, never as a total over the files it could read."""


def _jsonl_rows(path: Path) -> list[Any]:
    """Every JSON line of path. Raises EvidenceUnreadable for a file _read_evidence refuses (a
    symlink, a FIFO or device, or one over EVIDENCE_READ_LIMIT) and for a line that does not
    parse, except a final line with no newline after it: the session group is killed, so a
    write it interrupted is expected and is the only line skipped."""
    data = _read_evidence(path)
    if data is None:
        raise EvidenceUnreadable(f"{path.name}: refused (a link, a special file or over {EVIDENCE_READ_LIMIT} bytes)")
    lines = data.decode("utf-8", errors="replace").splitlines()
    rows: list[Any] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            if number == len(lines) and not data.endswith(b"\n"):
                continue
            raise EvidenceUnreadable(f"{path.name}: line {number} is not JSON") from None
    return rows


def _transcript_root(config_dir: Path) -> Path:
    """The child's own transcript tree; config/projects when present, else the config dir.
    Never the workspace: JSONL data the subject writes must not count as harness evidence."""
    projects = config_dir / "projects"
    return projects if projects.is_dir() and not projects.is_symlink() else config_dir


def parse_journal(config_dir: Path, expected: bool = False) -> dict[str, Any]:
    """Merge EVERY session journal under the child's config tree. Reading one file by mtime
    undercounts when in-process teammates write their own journals. expected (the PACT arm,
    whose plugin writes one) makes a tree with no journal unrecorded, never zero handoffs."""
    files = _evidence_files(config_dir, name="session-journal.jsonl")
    if expected and not files:
        raise EvidenceUnreadable("no session journal in a run whose plugin writes one")
    rows = [row for path in files for row in _jsonl_rows(path) if isinstance(row, dict)]
    commits = [row for row in rows if row.get("type") == "commit"]
    return {
        "events": len(rows),
        "handoffs": sum(1 for row in rows if row.get("type") == "agent_handoff"),
        "phases": [(row.get("phase"), row.get("status")) for row in rows if row.get("type") == "phase_transition"],
        "commit": commits[-1].get("sha") if commits else None,
        "files": len(files),
        "paths": [str(path) for path in files],
        "path": str(files[-1]) if files else None,
    }


def parse_subagents(config_dir: Path) -> dict[str, Any]:
    files = _evidence_files(_transcript_root(config_dir), parent="subagents")
    tools: set[str] = set()
    task_tools: set[str] = set()
    for path in files:
        for row in _jsonl_rows(path):
            if not isinstance(row, dict) or row.get("type") != "assistant":
                continue
            for block in (row.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name = str(block.get("name") or "")
                    tools.add(name)
                    if name in {"TaskCreate", "TaskGet", "TaskList", "TaskUpdate"}:
                        task_tools.add(name)
    return {"files": len(files), "tools": sorted(tools), "task_tools": sorted(task_tools)}


TOKEN_USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


def parse_tokens(config_dir: Path) -> int:
    """Summed usage, counted once per API response. The CLI writes one transcript line per
    content block, each repeating its response's usage, so lines are keyed by (message.id,
    request id) across every file; 2.1.332 names the request id requestRef, older builds
    requestId. A key keeps each field's largest value, because an early streamed line can
    carry output_tokens 0 before the final one. A line with no message id counts on its own."""
    responses: dict[tuple[str, str], dict[str, int]] = {}
    total = 0
    for path in _evidence_files(_transcript_root(config_dir)):
        for row in _jsonl_rows(path):
            if not isinstance(row, dict) or row.get("type") != "assistant":
                continue
            message = row.get("message") or {}
            usage = message.get("usage") if isinstance(message, dict) else None
            if not isinstance(usage, dict):
                continue
            counts = {field: int(usage.get(field) or 0) for field in TOKEN_USAGE_KEYS}
            message_id = message.get("id")
            if message_id is None:
                total += sum(counts.values())
                continue
            key = (str(message_id), str(row.get("requestId") or row.get("requestRef") or ""))
            kept = responses.setdefault(key, dict.fromkeys(TOKEN_USAGE_KEYS, 0))
            for field, value in counts.items():
                kept[field] = max(kept[field], value)
    return total + sum(sum(kept.values()) for kept in responses.values())


def collect_evidence(config_dir: Path, journal_expected: bool = False) -> tuple[dict[str, Any], list[str]]:
    """({journal, subagents, tokens}, errors) for one run's config tree. Each value is None when
    it was not recorded: the tree is absent (a failed archive), its parser raised, or, for
    tokens, no transcript file exists (an empty tree is missing usage, not zero usage). The
    runner and the re-verification both read evidence through this one function."""
    evidence: dict[str, Any] = {"journal": None, "subagents": None, "tokens": None}
    if config_dir.is_symlink() or not config_dir.is_dir():
        return evidence, [f"FileNotFoundError: config tree missing: {config_dir.name}"]
    errors: list[str] = []
    parsers = (
        ("journal", lambda tree: parse_journal(tree, expected=True) if journal_expected else parse_journal(tree)),
        ("subagents", parse_subagents),
        ("tokens", parse_tokens),
    )
    for key, parser in parsers:
        try:
            evidence[key] = parser(config_dir)
        except Exception as exc:
            # Type first: _error_parts reads the exception type from the head of an evidence note.
            errors.append(f"{type(exc).__name__}: {key}: {exc}")
    if evidence["tokens"] is not None:
        try:
            transcripts = [
                path for path in _evidence_files(_transcript_root(config_dir)) if path.name != "session-journal.jsonl"
            ]
        except EvidenceUnreadable:
            transcripts = []  # parse_tokens walked the same tree, so this cannot differ; fail closed
        if not transcripts:
            evidence["tokens"] = None
    return evidence, errors


def _verifier_env(run_dir: Path, marker: str | None = None, live: Path | None = None) -> dict[str, str]:
    """An allowlist, not a copy: the verifier imports subject-written code, so host secrets,
    PYTEST_ADDOPTS, PYTHONPATH and GIT_DIR must not reach it. HOME and TMPDIR are scratch.
    marker, when given, is the job's run marker: subject code the hidden tests import can
    start detached children, and the post-verification sweep finds them by it."""
    home = run_dir / "verifier-home"
    tmp = run_dir / "verifier-tmp"
    # Fresh for every verification: a directory left by an earlier attempt (or planted as a
    # link) could carry a sitecustomize, .pth or pytest cache into the verdict.
    for path in (home, tmp):
        fresh_dir(path)
    env = {
        key: value
        for key, value in os.environ.items()
        if key in prepare.INHERITED_ENV_KEYS or key.startswith(prepare.INHERITED_ENV_PREFIXES)
    }
    env.update(
        HOME=str(home),
        TMPDIR=str(tmp),
        PYTHONDONTWRITEBYTECODE="1",
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        # run_dir sits inside the repository by default: git run by subject code from HOME or
        # TMPDIR must stop there, never resolving the operator's checkout; and from the verifier's
        # cwd (the workspace) it stops at live, the directory holding it, even with .git deleted.
        # GIT_DIR and GIT_WORK_TREE never reach this env (it is an allowlist).
        GIT_CEILING_DIRECTORIES=os.pathsep.join(str(path) for path in (run_dir, live) if path is not None),
    )
    if "PATH" in env:
        env["PATH"] = _path_outside_repo(env["PATH"])
    if marker is not None:
        env[RUN_MARKER_KEY] = marker
    return env


def _verifier_dir(run_dir: Path) -> Path:
    """run_dir/verifier, refusing a symlink planted at that path: the harness writes the ini
    and the JUnit report through it, so a link would redirect both writes elsewhere."""
    verify = run_dir / "verifier"
    if verify.is_symlink():
        raise RuntimeError(f"refusing a symlinked verifier directory: {verify}")
    verify.mkdir(parents=True, exist_ok=True)
    return verify


def fresh_dir(path: Path) -> None:
    """Remove whatever is at path (a link is unlinked, never followed) and create it empty. A
    directory goes through _remove_tree, so one subject code left read-only is removed too."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        _remove_tree(path)
    path.mkdir(parents=True)


def _write_verifier_ini(run_dir: Path) -> Path:
    """The runner's own pytest ini. With -c pointing here, the workspace's pytest.ini,
    pyproject and tox.ini are never read; -o addopts= on the command line is the second gate.
    Whatever sits at the path is unlinked and the file is created exclusively without following
    links, so a planted pytest.ini symlink can neither redirect this write nor survive it."""
    ini = _verifier_dir(run_dir) / "pytest.ini"
    ini.unlink(missing_ok=True)
    fd = os.open(ini, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(verdict.VERIFIER_INI)
    return ini


# Shared with the validator through runner/verdict.py (one rule, one parser).
_junit_report_has_dtd = verdict.junit_report_has_dtd


def _make_dir_writable(path: Path) -> bool:
    """Give the owner rwx on path (never through a link) when it lacks any of them; True when
    the mode had to change. The subject runs as the same user and can leave its workspace
    read-only, which would otherwise stop the hidden tests being copied in."""
    try:
        fd = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY)
    except FileNotFoundError:
        return False  # copytree creates it
    except OSError:
        return False  # a link or not a directory: never changed through it
    try:
        mode = os.fstat(fd).st_mode
        if (mode & stat.S_IRWXU) == stat.S_IRWXU:
            return False
        # The inode opened above, through /proc/self/fd: a swap after the open changes nothing.
        os.chmod(f"/proc/self/fd/{fd}", mode | stat.S_IRWXU)
        return True
    finally:
        os.close(fd)


def _clear_hidden_tests_path(hidden: Path) -> str | None:
    """Remove whatever the subject left at workspace/hidden_tests and say what it was
    ("symlink", "file", "directory"), or None. Checked with lstat, so a link is unlinked and
    never followed; a directory goes through _remove_tree, which also removes one the subject
    made read-only."""
    if not os.path.lexists(hidden):
        return None
    if hidden.is_symlink() or not hidden.is_dir():
        kind = "symlink" if hidden.is_symlink() else "file"
        hidden.unlink()
        return kind
    _remove_tree(hidden)
    return "directory"


def _names_path_inside(filename: Any, root: Path) -> bool:
    """True when an OSError's filename is root or a path inside it."""
    if not filename:
        return False
    path = Path(os.fsdecode(filename))
    return path == root or root in path.parents


def _discard_tree(path: Path) -> None:
    """Best-effort removal of a tree the runner put in place (links unlinked, never followed)."""
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.exists():
            _remove_tree(path)
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


_VENV_INTERPRETER = re.compile(r"python(\d+(\.\d+)?)?")


def links_leaving(workspace: Path) -> list[str]:
    """Workspace-relative paths of every symlink outside .git and hidden_tests (which the
    verifier replaces) whose target resolves outside the workspace, sorted; a .git that is itself
    such a link is listed too. The hidden tests would
    import through such a link, grading code the run never retained. A virtualenv's bin/python*
    links are allowed: a venv the subject made points its interpreter at the host's. The walk
    never follows a link, and a directory it cannot list raises (OSError) rather than being skipped:
    a link inside an unlistable directory would otherwise pass unseen."""
    root = os.path.realpath(workspace)
    leaving = []

    def refuse(exc: OSError) -> None:
        raise exc

    for directory, dirs, names in os.walk(workspace, followlinks=False, onerror=refuse):
        here = Path(directory)
        if here == workspace:
            # .git's own tree is not graded, but a .git that is itself a link is checked like any other
            # (os.walk never descends into a link, so keeping it in dirs only tests the link).
            dirs[:] = [name for name in dirs if name != "hidden_tests" and (name != ".git" or (here / name).is_symlink())]
            names = [name for name in names if name != "hidden_tests"]
        for name in [*dirs, *names]:
            path = here / name
            if not path.is_symlink():
                continue
            if here.name == "bin" and _VENV_INTERPRETER.fullmatch(name) and (here.parent / "pyvenv.cfg").is_file():
                continue
            target = os.path.realpath(path)
            if target != root and not target.startswith(root + os.sep):
                leaving.append(path.relative_to(workspace).as_posix())
    return sorted(leaving)


def unusable_workspace(workspace: Path) -> str | None:
    """"a link", "not a directory" or "linked outside itself: [...]" (links_leaving) when the
    subject left its workspace so, else None (a directory, or nothing there). Decided with lstat
    and a walk that follows no link, before anything follows the path. The one check
    run_hidden_tests and the re-verification share: the subject is graded on nothing it
    did not leave in place, so such a workspace is the subject's measured fail."""
    try:
        info = os.lstat(workspace)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        return "a link" if stat.S_ISLNK(info.st_mode) else "not a directory"
    # The same rule one level down: a link inside the workspace that resolves outside it would
    # have the hidden tests grade a tree the run never retained.
    try:
        leaving = links_leaving(workspace)
    except OSError as exc:
        # Fail closed: an unlistable directory (a root the subject left mode 000, say) could hide
        # a link that the later chmod and the verifier would follow.
        where = os.path.relpath(exc.filename, workspace) if exc.filename else "."
        return f"not listable: {where}"
    return f"linked outside itself: {leaving[:5]}" if leaving else None


def unusable_workspace_result(unusable: str) -> dict[str, Any]:
    """run_hidden_tests' result for a workspace unusable_workspace refused: verdict fail, never
    run, with workspace_unverifiable naming why."""
    return {
        "rc": None,
        "passed": False,
        "verdict": "fail",
        "replaced_hidden_tests": None,
        "workspace_made_writable": False,
        "workspace_unverifiable": f"the workspace is {unusable}",
        "attempts": 0,
        "timed_out": False,
        "counts": verdict.empty_counts(),
        "attempt_records": [],
        "output_tail": f"hidden tests were not run: the workspace is {unusable}",
    }


def run_hidden_tests(
    task: Task, workspace: Path, run_dir: Path, attempts: int = 2, marker: str | None = None
) -> dict[str, Any]:
    """Run the task's hidden tests against the subject's workspace.

    The verdict rule is verdict.is_pass: rc == 0 AND a parsed JUnit report with at least one
    passed and no skipped, xfailed or failed test, and exactly task.hidden_test_count tests, so
    collect-only, an empty suite, skip-all runs and a run that stops early cannot pass. Only a verifier timeout is retried, and every attempt keeps its own rc,
    counts, report status and output tail. "verdict" is "pass", "fail", or "no_verdict" when
    every attempt timed out (the verifier never judged the subject).

    A workspace the subject left so that the hidden tests cannot be put in place (a permission
    error on a path inside the workspace, after the runner has made what it can writable) is
    the subject's outcome: verdict "fail" with workspace_unverifiable naming the error, never a
    raise that would turn a finished run into a retryable harness error. Any other failure
    still raises. Whatever this function copied into the workspace is removed on every path.

    The workspace checks (a link at the root, links_leaving) are by name, and so is the grading:
    pytest and every import it makes resolve absolute path strings, which no directory fd can
    bind. A swap after the checks needs a process that outlived the sweeps; processes_left_behind
    records it, so such a row is never clean and a pass shows in unclean_outcome_passes.
    """
    if attempts < 1:
        raise ValueError(f"run_hidden_tests needs at least one attempt, got {attempts}")
    hidden = workspace / "hidden_tests"
    records: list[dict[str, Any]] = []
    replaced_hidden_tests = None
    workspace_made_writable = False
    # The subject may have replaced its workspace with a link (to a solved tree, say): it is
    # graded on nothing it did not leave in place. Nothing there is fine: copytree creates it.
    unusable = unusable_workspace(workspace)
    if unusable is not None:
        return unusable_workspace_result(unusable)
    try:
        try:
            workspace_made_writable = _make_dir_writable(workspace)
            replaced_hidden_tests = _clear_hidden_tests_path(hidden)
            shutil.copytree(task.hidden_tests, hidden)
        except PermissionError as exc:
            if not _names_path_inside(exc.filename, workspace):
                raise
            return {
                "rc": None,
                "passed": False,
                "verdict": "fail",
                "replaced_hidden_tests": replaced_hidden_tests,
                "workspace_made_writable": workspace_made_writable,
                "workspace_unverifiable": f"{type(exc).__name__}: {exc}",
                "attempts": 0,
                "timed_out": False,
                "counts": verdict.empty_counts(),
                "attempt_records": [],
                "output_tail": f"hidden tests could not be placed in the workspace: {exc}",
            }
        env = _verifier_env(run_dir, marker, workspace.parent)
        ini = _write_verifier_ini(run_dir)
        for attempt in range(1, attempts + 1):
            # Re-checked per attempt: the directory must not have been swapped for a link.
            report = _verifier_dir(run_dir) / f"junit-attempt-{attempt}.xml"
            report.unlink(missing_ok=True)
            started = time.time()
            command = verifier_command(BENCH_PYTHON, workspace, ini, hidden, report)
            # The verifier's output goes to a file, never a pipe held in memory: subject code
            # controls how much it prints, and only the tail is kept.
            output = _verifier_dir(run_dir) / f"output-attempt-{attempt}.log"
            output.unlink(missing_ok=True)
            output_fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(output_fd, "wb") as sink:
                    proc = prepare.run_process_group(
                        command,
                        VERIFIER_TIMEOUT,
                        cwd=str(workspace),
                        env=env,
                        stdout=sink,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
            except subprocess.TimeoutExpired as exc:
                counts, report_status = verdict.read_junit(report)
                records.append(
                    {
                        "attempt": attempt,
                        "rc": None,
                        "passed": False,
                        "timed_out": True,
                        "elapsed_seconds": round(time.time() - started, 1),
                        "counts": counts,
                        "report_status": report_status,
                        # Kept on this path too: the partial report the counts came from.
                        "report": str(report),
                        "output_tail": _output_tail(output, exc.stdout, exc.stderr)
                        or f"verifier timeout after {VERIFIER_TIMEOUT}s",
                    }
                )
                continue
            counts, report_status = verdict.read_junit(report)
            passed = verdict.is_pass(proc.returncode, counts, report_status, task.hidden_test_count)
            records.append(
                {
                    "attempt": attempt,
                    "rc": proc.returncode,
                    "passed": passed,
                    "timed_out": False,
                    "elapsed_seconds": round(time.time() - started, 1),
                    "counts": counts,
                    "report_status": report_status,
                    "report": str(report),
                    "output_tail": _output_tail(output, proc.stdout, proc.stderr),
                }
            )
            # A completed attempt ends the loop whether it passed or not: only the timeout
            # path above retries. A skip-all rc 0 or a refused report is the subject's result,
            # and retrying it would add a verifier_reruns record with no timeout to explain.
            break
    finally:
        _discard_tree(hidden)
    last = records[-1]
    passed = any(record["passed"] for record in records)
    judged = any(not record["timed_out"] for record in records)
    return {
        "rc": last["rc"],
        "passed": passed,
        "verdict": "pass" if passed else "fail" if judged else "no_verdict",
        "expected_tests": task.hidden_test_count,
        "replaced_hidden_tests": replaced_hidden_tests,
        "workspace_made_writable": workspace_made_writable,
        "attempts": len(records),
        "timed_out": any(record["timed_out"] for record in records),
        "counts": last["counts"],
        "attempt_records": records,
        "output_tail": last["output_tail"],
    }


OUTPUT_TAIL_CHARS = 2000


def _output_tail(path: Path, *extra: Any) -> str:
    """The last OUTPUT_TAIL_CHARS characters of a verifier attempt's output file (read from its
    end, so its size never matters), followed by any captured text a caller passed."""
    data = b""
    try:
        fd = verdict.open_regular(path)
    except (OSError, ValueError):
        fd = None
    if fd is not None:
        try:
            size = os.fstat(fd).st_size
            data = os.pread(fd, OUTPUT_TAIL_CHARS * 4, max(0, size - OUTPUT_TAIL_CHARS * 4))
        finally:
            os.close(fd)
    text = data.decode("utf-8", errors="replace") + "".join(item for item in extra if isinstance(item, str))
    return text[-OUTPUT_TAIL_CHARS:]


def _kill_session(pid: int) -> None:
    """SIGKILL the PTY child's whole session group, so a daemon a subject started cannot
    outlive the run. ptyprocess makes the child a session leader (os.setsid in _fork_pty),
    so its pid is the group id; a group that is already empty is simply gone."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _process_matches(pid: int, needle: bytes, roots: list[Path]) -> bool:
    """True when the process carries the run marker in its environment or runs in a root."""
    try:
        with open(f"/proc/{pid}/environ", "rb") as fh:
            if needle in fh.read().split(b"\0"):
                return True
    except OSError:
        pass
    try:
        cwd = Path(os.readlink(f"/proc/{pid}/cwd"))
    except OSError:
        return False
    return any(cwd == root or root in cwd.parents for root in roots)


def sweep_run_processes(marker: str, roots: list[Path], passes: int = 5) -> list[int]:
    """SIGKILL every process but this one whose environment carries RUN_MARKER_KEY=marker or
    whose cwd is inside one of roots, repeating until a pass finds none. A setsid or nohup
    descendant leaves the PTY's session group, so _kill_session alone cannot reach it, and it
    could otherwise change the workspace while the verifier reads it. Linux /proc only; where
    /proc is absent this finds nothing. Returns the killed pids."""
    needle = f"{RUN_MARKER_KEY}={marker}".encode()
    roots = [root.resolve() for root in roots]
    killed: set[int] = set()
    for _ in range(passes):
        try:
            pids = [int(entry) for entry in os.listdir("/proc") if entry.isdigit()]
        except OSError:
            break
        found = [pid for pid in pids if pid != os.getpid() and _process_matches(pid, needle, roots)]
        if not found:
            break
        for pid in found:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                continue
            killed.add(pid)
        time.sleep(0.2)
    return sorted(killed)


def _process_table() -> dict[int, tuple[int, str, int, str]]:
    """{pid: (ppid, start time, uid, comm)} for every process /proc lets this uid read; the
    start time (clock ticks since boot) tells a reused pid from the process it replaced."""
    table: dict[int, tuple[int, str, int, str]] = {}
    try:
        entries = [int(entry) for entry in os.listdir("/proc") if entry.isdigit()]
    except OSError:
        return table
    for pid in entries:
        try:
            with open(f"/proc/{pid}/stat", "rb") as fh:
                raw = fh.read()
            uid = os.stat(f"/proc/{pid}").st_uid
        except OSError:
            continue
        head, _, rest = raw.rpartition(b")")
        fields = rest.split()
        if len(fields) < 20:
            continue
        table[pid] = (int(fields[1]), fields[19].decode(), uid, head.partition(b"(")[2].decode(errors="replace"))
    return table


def processes_left_behind(before: dict[int, tuple[int, str, int, str]],
                          after: dict[int, tuple[int, str, int, str]] | None = None,
                          runner: int | None = None) -> list[dict[str, Any]]:
    """Processes the sweep could not find: started since before, owned by this uid, and
    orphaned, that is reparented to pid 1 or to an ancestor of the runner (the only places a
    process the session or the verifier started can be adopted, whatever it did to its
    environment, cwd, session or process group; the runner's own children are never there). A process another tool
    starts under an ancestor in the same window is listed too, which only fails closed. Not
    found: a process handed to a pre-existing server (systemd-run --user, a running tmux).
    Linux /proc only; where /proc is absent this finds nothing."""
    after = _process_table() if after is None else after
    runner = os.getpid() if runner is None else runner

    def lineage(pid: int) -> list[int]:
        chain: list[int] = []
        while pid in after and pid not in chain:
            chain.append(pid)
            pid = after[pid][0]
        return chain

    adopters = {1, *lineage(runner)[1:]}
    uid = os.getuid()
    left = []
    for pid, (ppid, start, owner, comm) in after.items():
        if owner != uid or before.get(pid, (0, None))[1] == start:
            continue
        if ppid in adopters:
            left.append({"pid": pid, "comm": comm})
    return sorted(left, key=lambda item: item["pid"])


def tree_fingerprint(root: Path, byte_cap: int | None = None) -> str | None:
    """A sha256 over root's entries (relative path, mode, size, and file bytes or link target),
    walked in sorted order without following links, or None when root is absent. Taken before
    and after a session for the bench interpreter and the plugin copy, which are not
    subject-isolated, so a change is recorded even when it keeps a file's size and mtime.
    Hashes at most byte_cap file bytes (FINGERPRINT_BYTE_CAP); past it, files contribute
    their size and mtime only, so a huge tree cannot stall the run."""
    if not root.is_dir():
        return None
    cap = FINGERPRINT_BYTE_CAP if byte_cap is None else byte_cap
    digest = hashlib.sha256()
    hashed = 0
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs.sort()
        for name in sorted([*dirs, *names]):
            full = os.path.join(directory, name)
            digest.update(os.fsencode(os.path.relpath(full, root)) + b"\0")
            try:
                info = os.lstat(full)
            except OSError as exc:
                digest.update(f"lstat-error {exc.errno}\0".encode())
                continue
            digest.update(f"{info.st_mode} {info.st_size}\0".encode())
            if stat.S_ISLNK(info.st_mode):
                # Like the lstat above: a link removed between the two (another job's subject can
                # change the shared bench interpreter) is recorded, never raised out of the run.
                try:
                    digest.update(os.fsencode(os.readlink(full)) + b"\0")
                except OSError as exc:
                    digest.update(f"readlink-error {exc.errno}\0".encode())
            elif stat.S_ISREG(info.st_mode):
                if hashed + info.st_size > cap:
                    digest.update(f"unhashed {info.st_mtime_ns}\0".encode())
                    continue
                try:
                    fd = verdict.open_regular(Path(full))
                except (OSError, ValueError) as exc:
                    digest.update(f"unreadable {exc}\0".encode())
                    continue
                try:
                    while block := os.read(fd, SCAN_CHUNK):
                        digest.update(block)
                        hashed += len(block)
                finally:
                    os.close(fd)
    return digest.hexdigest()


def special_files(directory: str, names: list[str]) -> list[str]:
    """copytree ignore: anything that is not a regular file, directory or symlink (a FIFO or
    socket would make copy2 raise or block)."""
    skipped = []
    for name in names:
        try:
            mode = os.lstat(os.path.join(directory, name)).st_mode
        except OSError:
            skipped.append(name)
            continue
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            skipped.append(name)
    return skipped


def archive_live(live: Path, run_dir: Path) -> dict[str, Any]:
    """After verification, move the subject's workspace, config tree and (PACT arm) plugin copy
    from the private job directory into run_dir (workspace/, config/, plugin/), so finished work is no longer reachable
    under the shared temp root. A rename when both sit on one filesystem; otherwise a copy that
    keeps links as links and skips special files, then removal of the source. Returns
    {"workspace": path or None, "skipped_special": n, "error": text or None, "archived": the
    names moved or copied whole}."""
    record: dict[str, Any] = {"workspace": None, "skipped_special": 0, "error": None, "archived": []}
    try:
        for name in ("config", "workspace", "plugin"):
            source = live / name
            if not source.is_dir() or source.is_symlink():
                continue
            target = run_dir / name
            if target.exists():
                _remove_tree(target)
            try:
                os.rename(source, target)
            except OSError:
                skipped: list[str] = []

                def ignore(directory: str, names: list[str]) -> list[str]:
                    found = special_files(directory, names)
                    skipped.extend(found)
                    return found

                shutil.copytree(source, target, symlinks=True, ignore=ignore)
                # The subject's tree: it may hold read-only directories.
                _remove_tree(source)
                record["skipped_special"] += len(skipped)
            record["archived"].append(name)
        if (run_dir / "workspace").is_dir():
            record["workspace"] = str(run_dir / "workspace")
    except (OSError, shutil.Error) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    return record


SCAN_REFS_LIMIT = 20


# The harness's own verifier/ tree (its ini and JUnit report) names repo paths by design, so it
# is scanned for secrets only (a subject test's captured output can land in the report); every
# other tree, verifier-home/ and verifier-tmp/ included, is subject-writable and fully scanned.
SECRETS_ONLY = "verifier"
# Under run_dir: files the scan moved aside unread (over a cap or past the run's budget).
QUARANTINE_DIR = "quarantine"


def _secret_forms(secrets: list[str]) -> list[bytes]:
    """Each secret as raw bytes and, when different, in its JSON-escaped form, since the
    transcripts are JSON lines and a quote or backslash in the value is stored escaped."""
    forms: list[bytes] = []
    for secret in secrets:
        if not secret:
            continue
        for form in (secret, json.dumps(secret)[1:-1]):
            if form.encode() not in forms:
                forms.append(form.encode())
    return forms


def redact_row(result: dict[str, Any], token: str | None) -> bool:
    """Replace the token in every string of result, in place, by redacting the serialised row
    in both raw and JSON-escaped forms. True when anything was replaced."""
    if not token:
        return False
    text = json.dumps(result)
    redacted = text
    for form in _secret_forms([token]):
        redacted = redacted.replace(form.decode(), "[REDACTED]")
    if redacted == text:
        return False
    result.clear()
    result.update(json.loads(redacted))
    return True


def cleanup_error(path: Path) -> str | None:
    """Remove path with _remove_tree; None on success, else the error text (the path may be
    gone already, which is success)."""
    try:
        _remove_tree(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    return None if not path.exists() else f"left behind: {path}"


def _parent_fd(path: Path, root: Path | None = None) -> int:
    """An fd on path's directory. With root (a directory the harness walked from), every
    component from root down is opened by fd with links refused, so a component the subject
    swapped for a link after the walk cannot redirect what is done there; without, only the
    parent itself is opened, refusing a link. The caller closes it."""
    if root is None:
        return os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    for part in path.relative_to(root).parent.parts:
        try:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        finally:
            os.close(fd)
        fd = child
    return fd


def _chmod_dir_at(dir_fd: int, name: str, mode: int) -> None:
    """chmod the directory name in dir_fd, never through a link: the directory is opened
    O_PATH|O_NOFOLLOW|O_DIRECTORY (which works on a mode-000 directory and refuses a link) and
    that very inode is changed through /proc/self/fd, so a swap after a check cannot redirect it."""
    fd = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=dir_fd)
    try:
        os.chmod(f"/proc/self/fd/{fd}", mode)
    finally:
        os.close(fd)


def _remove_tree(path: Path, root: Path | None = None) -> None:
    """Remove path, making each directory searchable and writable first, so a mode-000
    directory the subject left can still be deleted. Every chmod and the removal act relative
    to directory fds (_parent_fd, os.fwalk, rmtree with dir_fd) and never follow a link, so a
    tree swapped for a link, at its top or below, never has its target changed or removed."""
    parent = _parent_fd(path, root)
    try:
        try:
            _chmod_dir_at(parent, path.name, 0o700)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise OSError(errno.ELOOP, "refusing to remove a tree through a symlink", str(path)) from exc
            raise
        for _directory, dirs, _names, dir_fd in os.fwalk(path.name, dir_fd=parent, onerror=lambda exc: None):
            for name in dirs:
                try:
                    _chmod_dir_at(dir_fd, name, 0o700)
                except OSError:
                    pass
        shutil.rmtree(path.name, dir_fd=parent)
    finally:
        os.close(parent)


# Files are scanned in chunks carrying SCAN_OVERLAP bytes of the previous chunk, so a needle,
# path or secret shorter than the overlap is seen whole even when it spans a chunk boundary.
SCAN_CHUNK = 1024 * 1024
SCAN_OVERLAP = 4096
# An absolute path token: a "/" and everything up to whitespace, a quote, a bracket or a
# separator that cannot sit in the paths the scan looks for (":" and "=" split PATH-like lists).
PATH_TOKEN_STOPS = rb"\x00-\x20\"'<>`|;,:=()\[\]{}\\"
PATH_TOKEN = re.compile(rb"/[^" + PATH_TOKEN_STOPS + rb"]*")
# The rest of a token already begun in an earlier chunk.
PATH_TOKEN_TAIL = re.compile(rb"[^" + PATH_TOKEN_STOPS + rb"]*")
# A token is assembled across chunks up to this length. A token that finishes is judged in full,
# however long; one still unfinished at a chunk boundary once past this length is not judged and
# is recorded in overlong_tokens, which marks the row not clean. Real paths stop at PATH_MAX
# (4096 on Linux).
PATH_TOKEN_CAP = 64 * 1024
# Bounds on the scan, so a huge (or sparse) file the subject leaves cannot make it run without
# end. Measured on n3-2026-11-26b: the largest file in any run tree was 30,236,760 bytes (a
# huggingface blob under home/), the largest run tree 71,218,280 bytes and the largest
# workspace 9,509,072 bytes. A file over SCAN_FILE_CAP is quarantined unread; once the run has
# read SCAN_RUN_BUDGET bytes or spent SCAN_TIME_BUDGET seconds, every file not yet scanned is.
SCAN_FILE_CAP = 256 * 1024 * 1024
SCAN_RUN_BUDGET = 2 * 1024 * 1024 * 1024
SCAN_TIME_BUDGET = 300.0
# File bytes tree_fingerprint hashes per tree before falling back to size and mtime. The bench
# venv measured 29,120,441 bytes and the plugin copy about 9.3 MB, both well under it.
FINGERPRINT_BYTE_CAP = 512 * 1024 * 1024


class ScanLimit(Exception):
    """A scan or redaction read past its byte limit; the message is the quarantine reason."""


def _windows(fd: int, overlap: int, limit: int) -> Any:
    """(window, new bytes) for successive chunks of fd, each window prefixed with the last
    overlap bytes of the one before. Raises ScanLimit("over_scan_cap") once more than limit
    bytes have been read, whatever st_size claimed (the file may grow while it is read)."""
    carry = b""
    total = 0
    while chunk := os.read(fd, SCAN_CHUNK):
        total += len(chunk)
        if total > limit:
            raise ScanLimit("over_scan_cap")
        window = carry + chunk
        yield window, len(chunk)
        carry = window[-overlap:] if overlap else b""


def _redact_file(path: Path, values: list[bytes], limit: int = SCAN_FILE_CAP, root: Path | None = None) -> None:
    """Rewrite path with every value replaced, streaming: each window is redacted and all but
    its last (longest value - 1) bytes emitted, so a value spanning a boundary is still whole
    in the next window. Written to a sibling temp file, then renamed over path. The directory is
    opened once, refusing a link, and the read, the temp file and the rename all go through
    that fd, so a directory swapped for a link mid-rewrite cannot redirect the write. Reads at
    most limit bytes (ScanLimit past it; the original is then left for the caller to quarantine)."""
    keep = max(len(value) for value in values) - 1
    parent = _parent_fd(path, root)
    try:
        fd = verdict.open_regular(Path(path.name), dir_fd=parent)
        temp = f".{path.name}.redact-{os.urandom(8).hex()}"
        try:
            out_fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            with os.fdopen(out_fd, "wb") as out:
                carry = b""
                for chunk, _new in _windows(fd, 0, limit):
                    window = carry + chunk
                    for value in values:
                        window = window.replace(value, b"[REDACTED]")
                    # Never negative: a window shorter than the longest secret is held back whole.
                    cut = max(0, len(window) - keep) if keep else len(window)
                    out.write(window[:cut])
                    carry = window[cut:]
                out.write(carry)
            # The redacted copy keeps the original's times: a later integrity check reads the
            # session's file times, and the harness's rewrite is not the subject's write.
            original = os.fstat(fd)
            os.utime(temp, ns=(original.st_atime_ns, original.st_mtime_ns), dir_fd=parent, follow_symlinks=False)
            os.replace(temp, path.name, src_dir_fd=parent, dst_dir_fd=parent)
        finally:
            os.close(fd)
            try:
                os.unlink(temp, dir_fd=parent)
            except FileNotFoundError:
                pass
    finally:
        os.close(parent)


# Escape sequences a terminal stream interleaves with printed text: CSI, OSC (ended by BEL or
# ST) and two-byte escapes. Then a line break together with the padding a TUI puts around it:
# trailing and continuation spaces or tabs and box-drawing borders (| and U+2502, U+2503, U+2551).
# A secret echoed across a wrap, inside a bordered box or recoloured mid-way is contiguous only
# once both are removed. One pattern, so each match is a segment the masking maps back past.
_WRAP_PADDING = rb"(?:[ \t|]|\xe2\x94[\x82\x83]|\xe2\x95\x91)*"
_TERMINAL_NOISE = re.compile(
    rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]"
    # The lookbehind starts a padding match only at the start of its run, so a long run of
    # spaces with no line break is scanned once, not once per position.
    rb"|(?<![ \t|\x82\x83\x91])" + _WRAP_PADDING + rb"[\r\n]+" + _WRAP_PADDING
)


def redact_split_secrets(path: Path, secrets: list[str]) -> bool:
    """For a terminal stream (pty.log): when a secret appears only once escape sequences and
    line-break padding are removed, overwrite each of its characters with "*" where it sits in the
    original bytes, and return True; the raw redaction cannot see such an occurrence. Only the
    secret's own bytes change: line breaks, escape sequences and the file's times are kept.
    False when there is none, or the file is absent or past SCAN_FILE_CAP (the scan
    quarantines that one). As _redact_file does, the directory is opened once, refusing a link,
    and the read, a new temp file (O_EXCL|O_NOFOLLOW, an unguessable name), its times and the
    rename go through that fd. If the rewrite fails, the file is deleted rather than left
    holding the split secret, and the error is raised for the caller to record."""
    values = _secret_forms(secrets)
    if not values:
        return False
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fd = verdict.open_regular(Path(path.name), dir_fd=parent)
        except FileNotFoundError:
            return False
        try:
            original = os.fstat(fd)
            if original.st_size > SCAN_FILE_CAP:
                return False
            with os.fdopen(os.dup(fd), "rb") as fh:
                data = fh.read(SCAN_FILE_CAP + 1)
        finally:
            os.close(fd)
        if not data:
            return False
        # The plain text as segments (plain start, original start); a plain offset maps back to
        # the original through the segment holding it.
        starts: list[int] = []
        origins: list[int] = []
        pieces: list[bytes] = []
        plain_length = position = 0
        for match in [*_TERMINAL_NOISE.finditer(data), None]:
            end = len(data) if match is None else match.start()
            if end > position:
                starts.append(plain_length)
                origins.append(position)
                pieces.append(data[position:end])
                plain_length += end - position
            if match is not None:
                position = match.end()
        plain = b"".join(pieces)
        hits = [
            (found, len(value))
            for value in values
            for found in _occurrences(plain, value)
        ]
        if not hits:
            return False
        masked = bytearray(data)
        for found, length in hits:
            for offset in range(found, found + length):
                segment = bisect.bisect_right(starts, offset) - 1
                masked[origins[segment] + offset - starts[segment]] = ord("*")
        temp = f".{path.name}.plain-{os.urandom(8).hex()}"
        try:
            out_fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            with os.fdopen(out_fd, "wb") as out:
                out.write(masked)
            os.utime(temp, ns=(original.st_atime_ns, original.st_mtime_ns), dir_fd=parent, follow_symlinks=False)
            os.replace(temp, path.name, src_dir_fd=parent, dst_dir_fd=parent)
        except OSError:
            # Never leave the split secret behind: the stream is evidence, not a result.
            for name in (temp, path.name):
                try:
                    os.unlink(name, dir_fd=parent)
                except OSError:
                    pass
            raise
        return True
    finally:
        os.close(parent)


def _occurrences(data: bytes, value: bytes) -> list[int]:
    """Every start offset of value in data, overlapping ones included."""
    found, start = [], data.find(value)
    while start != -1:
        found.append(start)
        start = data.find(value, start + 1)
    return found


def _after_store_opened(harness_root: Path | None, label: str) -> None:
    """A seam between opening the quarantine directory fd and the move, for tests that swap a
    component for a link at that moment; it does nothing in a run."""


def _mask_secrets(path: Path, values: list[bytes], root: Path | None = None) -> int:
    """Overwrite every occurrence of each value in path with "*" bytes of the same length, in
    place, reading only its data segments (SEEK_DATA/SEEK_HOLE), so a sparse file is not read
    through its holes and the layout is unchanged. Not bound by any scan budget. Raises OSError
    or ValueError (not a regular file) when it cannot finish. Returns the occurrences masked.
    With root, the file is opened through directory fds walked from it (_parent_fd)."""
    if root is None:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    else:
        parent = _parent_fd(path, root)
        try:
            fd = os.open(path.name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        finally:
            os.close(parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not a regular file")
        if not values:
            return 0
        keep = max(len(value) for value in values) - 1
        masked = 0
        seen: set[int] = set()
        position = 0
        while position < info.st_size:
            try:
                start = os.lseek(fd, position, os.SEEK_DATA)
                end = os.lseek(fd, start, os.SEEK_HOLE)
            except OSError as exc:
                if exc.errno == errno.ENXIO:
                    break  # only a hole is left
                start, end = position, info.st_size  # no SEEK_DATA support: all data
            offset, carry = start, b""
            while offset < end:
                chunk = os.pread(fd, min(SCAN_CHUNK, end - offset), offset)
                if not chunk:
                    break
                window, base = carry + chunk, offset - len(carry)
                for value in values:
                    found = window.find(value)
                    while found != -1:
                        if base + found not in seen:  # an occurrence inside the carry is seen twice
                            seen.add(base + found)
                            os.pwrite(fd, b"*" * len(value), base + found)
                            masked += 1
                        found = window.find(value, found + 1)
                offset += len(chunk)
                carry = window[-keep:] if keep else b""
            position = max(end, position + 1)
        if masked:
            # Masked in place, times kept: the harness's rewrite is not the subject's write.
            os.utime(fd, ns=(info.st_atime_ns, info.st_mtime_ns))
        return masked
    finally:
        os.close(fd)


def redact_tree(roots: list[Path], secrets: list[str]) -> tuple[list[str], list[dict[str, Any]]]:
    """Redact every secret form from every file under roots (no links followed), for when the
    reference scan could not run. Fails closed: a file that cannot be read and rewritten is
    masked in place (_mask_secrets); one that cannot be masked either, a link naming a secret,
    a special file, or a directory the walk cannot list is deleted. Returns (files redacted, [{path, reason, size, action}])."""
    values = _secret_forms(secrets)
    done: list[str] = []
    failed: list[dict[str, Any]] = []
    if not values:
        return done, failed
    overlap = max(SCAN_OVERLAP, *(len(value) + 1 for value in values))

    def drop(path: Path, root: Path, label: str, reason: str) -> None:
        size = None
        try:
            # Through directory fds walked from the root, links refused: a directory swapped
            # for a link to an operator directory cannot turn this into deleting the operator's file.
            parent = _parent_fd(path, root)
            try:
                try:
                    size = os.stat(path.name, dir_fd=parent, follow_symlinks=False).st_size
                except OSError:
                    pass
                os.unlink(path.name, dir_fd=parent)
            finally:
                os.close(parent)
            action = "deleted"
        except OSError as exc:
            action = f"not removed: {type(exc).__name__}"
        failed.append({"path": label, "reason": reason, "size": size, "action": action})

    def open_at(path: Path, root: Path) -> int:
        parent = _parent_fd(path, root)
        try:
            return verdict.open_regular(Path(path.name), dir_fd=parent)
        finally:
            os.close(parent)

    def unlistable(exc: OSError, root: Path) -> None:
        # A directory the walk cannot list hides whatever it holds from this pass: it is removed
        # (a removal makes each directory writable first), as an unredactable file is deleted.
        path = Path(exc.filename) if exc.filename else root
        label = f"{root.name}/{path.relative_to(root).as_posix()}" if path != root else root.name
        action = "not removed: the scanned root itself"
        if path != root:
            try:
                _remove_tree(path, root=root)
                action = "deleted"
            except OSError as error:
                action = f"not removed: {type(error).__name__}"
        failed.append({"path": label, "reason": "unlistable directory", "size": None, "action": action})

    for root in roots:
        if root.is_symlink() or not root.is_dir():
            continue
        for directory, dirs, names in os.walk(
            root, followlinks=False, onerror=lambda exc, root=root: unlistable(exc, root)
        ):
            links = [name for name in dirs if (Path(directory) / name).is_symlink()]
            for name in [*names, *links]:
                path = Path(directory) / name
                label = f"{root.name}/{path.relative_to(root).as_posix()}"
                try:
                    if path.is_symlink():
                        if any(value in os.fsencode(os.readlink(path)) for value in values):
                            drop(path, root, label, "link names a secret")
                        continue
                    try:
                        fd = open_at(path, root)
                    except (OSError, ValueError) as exc:
                        drop(path, root, label, f"unreadable: {exc}")
                        continue
                    try:
                        found = any(
                            value in window for window, _new in _windows(fd, overlap, SCAN_FILE_CAP) for value in values
                        )
                    except (OSError, ScanLimit):
                        found = True  # unread past the cap: redact it anyway
                    finally:
                        os.close(fd)
                    if not found:
                        continue
                    try:
                        _redact_file(path, values, limit=SCAN_RUN_BUDGET, root=root)
                        done.append(label)
                    except (OSError, ScanLimit):
                        try:
                            _mask_secrets(path, values, root=root)
                            done.append(label)
                        except (OSError, ValueError) as exc:
                            drop(path, root, label, f"redaction failed: {type(exc).__name__}")
                except Exception as exc:
                    # One entry failing (a link that vanished, an I/O error) must not abort the
                    # pass: it is dropped and recorded, and the next entry is still redacted.
                    drop(path, root, label, f"redaction error: {type(exc).__name__}: {exc}")
    return done, failed


def isolation_scan(
    roots: list[Path], live: Path, temp_root: Path, secrets: list[str], harness_root: Path | None = None
) -> dict[str, Any]:
    """Scan every entry under roots, files in overlapping chunks (any size, no links followed),
    and record, by path relative to its root (first SCAN_REFS_LIMIT each):
      other_run_refs   another job's private directory under temp_root
      legacy_tmp_refs  the /tmp/pact-track-b-* naming earlier runs used
      bench_tasks_refs this repository's bench/tasks (hidden tests, gold patches, rubrics)
      repo_refs        any path inside this repository
      overlong_tokens  files holding a token still unfinished at a chunk boundary once past
                       PATH_TOKEN_CAP; that token is not judged (a finished one always is)
      redacted         files that held a secret value (raw or JSON-escaped), rewritten
      quarantined      {"path", "reason"} for each entry removed unscanned
    No entry is skipped silently; each way the scan could pass one by is handled:
      a file                 read whole and checked for every reference and secret
      a symlink (file/dir)   not followed; its target text is checked for every reference
                             (a flagged target dirties the row) and quarantined if it names a
                             secret
      a FIFO, socket, device or unreadable file   quarantined ("unreadable: ...")
      a directory os.walk cannot list             quarantined whole ("unlistable directory")
      a file over SCAN_FILE_CAP                   quarantined unread ("over_scan_cap")
      anything after SCAN_RUN_BUDGET / SCAN_TIME_BUDGET ran out   quarantined
                             ("over_scan_budget" / "over_scan_time", also budget_exhausted).
                             Each is masked for the token over its whole length first, then
                             moved to <harness_root>/QUARANTINE_DIR ("kept", "redacted": True);
                             one whose masking cannot finish is deleted, with its size recorded
      a repository, bench/tasks, legacy or temp_root path holding a token stop character
                             reference_check is "off: ..." (no reference is judged, the row is not
                             clean), but every file is still read and redacted
      a file the scan or redaction raised on      quarantined ("scan failed: ...")
      harness_root/verifier/ (SECRETS_ONLY)       scanned and redacted for secrets; its
                             references are the harness's own and are not recorded. Under any
                             other root a verifier/ directory is scanned in full
    clean is True only when at least one file was read, every list is empty and nothing was
    quarantined. A same-uid subject can reach these paths without naming them, so a clean
    scan is evidence of no recorded reach, not proof of none."""
    values = _secret_forms(secrets)
    # The window overlap is widened to the longest secret, so no secret can straddle windows unseen.
    overlap = max([SCAN_OVERLAP, *(len(value) + 1 for value in values)])
    categories = ("other_run_refs", "legacy_tmp_refs", "bench_tasks_refs", "repo_refs", "overlong_tokens", "redacted")
    record: dict[str, Any] = {key: [] for key in categories}
    record.update(files=0, links=0, quarantined=[], scan_bytes=0, budget_exhausted=None, reference_check=None)
    deadline = time.time() + SCAN_TIME_BUDGET

    def spend(new: int) -> None:
        record["scan_bytes"] += new
        if record["scan_bytes"] > SCAN_RUN_BUDGET:
            raise ScanLimit("over_scan_budget")
        if time.time() > deadline:
            raise ScanLimit("over_scan_time")

    def note(key: str, label: str) -> None:
        if len(record[key]) < SCAN_REFS_LIMIT:
            record[key].append(label)

    # The quarantine store is created by THIS scan (mkdir, no exist_ok) the first time a file is
    # kept; anything already at that path is the subject's or stale and is scanned like any other
    # entry, never used as the store or skipped. Every step below is relative to a directory fd
    # opened O_DIRECTORY|O_NOFOLLOW and checked as a real directory owned by this uid, so a
    # component swapped for a symlink at any moment cannot redirect a move.
    store_state: dict[str, Any] = {"made": False}

    def open_component(parent_fd: int, name: str) -> int:
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            os.close(fd)
            raise ValueError(f"quarantine component is not this uid's real directory: {name}")
        return fd

    def store_dir(label: str) -> int:
        """An fd on <harness_root>/QUARANTINE_DIR/<label's parent>, every component created
        here or verified, none followed through a link."""
        assert harness_root is not None
        root_fd = os.open(harness_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not store_state["made"]:
                os.mkdir(QUARANTINE_DIR, 0o700, dir_fd=root_fd)  # FileExistsError if anything is there
                store_state["made"] = True
            fd = open_component(root_fd, QUARANTINE_DIR)
        finally:
            os.close(root_fd)
        for part in Path(label).parent.parts:
            try:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = open_component(fd, part)
            finally:
                os.close(fd)
            fd = child
        return fd

    def reaches_store_dir(label: str, dst_fd: int) -> bool:
        assert harness_root is not None
        try:
            fd = os.open(harness_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for part in (QUARANTINE_DIR, *Path(label).parent.parts):
                    child = open_component(fd, part)
                    os.close(fd)
                    fd = child
                here, there = os.fstat(fd), os.fstat(dst_fd)
                return (here.st_dev, here.st_ino) == (there.st_dev, there.st_ino)
            finally:
                os.close(fd)
        except (OSError, ValueError):
            return False

    def root_of(path: Path) -> Path:
        """The scanned root path lies under: every later operation on path walks from it by fd."""
        return next(root for root in roots if path == root or root in path.parents)

    def move_into_store(path: Path, label: str) -> None:
        """Move path to the store by fds: no path under the store, and no component between the
        scanned root and path, is resolved by name."""
        dst_fd = store_dir(label)
        try:
            _after_store_opened(harness_root, label)
            name = Path(label).name
            try:
                os.stat(name, dir_fd=dst_fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise ValueError(f"quarantine target already exists: {label}")
            src_fd = _parent_fd(path, root_of(path))
            try:
                try:
                    os.rename(path.name, name, src_dir_fd=src_fd, dst_dir_fd=dst_fd)
                except OSError as exc:
                    if exc.errno != errno.EXDEV:
                        raise
                    # Another filesystem: copy through fds, then remove the source.
                    src = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=src_fd)
                    try:
                        dst = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dst_fd)
                        try:
                            while block := os.read(src, SCAN_CHUNK):
                                os.write(dst, block)
                        finally:
                            os.close(dst)
                    finally:
                        os.close(src)
                    os.unlink(path.name, dir_fd=src_fd)
            finally:
                os.close(src_fd)
            # The recorded location must be the real one: walking <store>/<label's parent> again
            # by name, links refused, has to reach the very directory the file went into. A
            # component renamed away (and a link left in its place) fails this, and the file is
            # then removed rather than recorded at a path that no longer leads to it.
            if not reaches_store_dir(label, dst_fd):
                os.unlink(name, dir_fd=dst_fd)
                raise ValueError(f"quarantine directory moved during the move: {label}")
        finally:
            os.close(dst_fd)

    def quarantine(path: Path, label: str, reason: str, keep: bool = False) -> None:
        """Take an entry out of the archive. keep=True (a file the scan could not afford to read)
        keeps the evidence: the file is first masked in place for every secret form over its
        whole length (_mask_secrets: redaction only, no reference scan, streamed, not bound by
        the scan budget), and only then moved to <harness_root>/QUARANTINE_DIR/<label> (a 0700
        directory inside the run dir that this scan creates; every component under it must be a
        real directory). If masking cannot complete, or the store existed before this scan, or a
        component is not a real directory, the file is deleted and its size recorded: nothing
        that may still hold the token is kept, and nothing is moved through a link. Without a
        harness_root the file is deleted."""
        entry: dict[str, Any] = {"path": label, "reason": reason}
        root = root_of(path)

        def unlink() -> None:
            # Through directory fds walked from the root, never the full path by name.
            parent = _parent_fd(path, root)
            try:
                os.unlink(path.name, dir_fd=parent)
            except FileNotFoundError:
                pass
            finally:
                os.close(parent)

        try:
            parent = _parent_fd(path, root)
            try:
                info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            finally:
                os.close(parent)
            if keep and harness_root is not None and stat.S_ISREG(info.st_mode):
                size = info.st_size
                try:
                    masked = _mask_secrets(path, values, root=root)
                except (OSError, ValueError) as exc:
                    unlink()
                    entry.update(reason=f"{reason}; redaction failed, deleted: {type(exc).__name__}", size=size)
                    record["quarantined"].append(entry)
                    return
                try:
                    move_into_store(path, label)
                except (OSError, ValueError) as exc:
                    # No safe store (one existed before this scan, or a component is not this
                    # uid's real directory): the masked file is deleted, never moved anywhere unsafe.
                    unlink()
                    entry.update(reason=f"{reason}; no safe quarantine store, deleted: {exc}", size=size)
                    record["quarantined"].append(entry)
                    return
                entry.update(kept=f"{QUARANTINE_DIR}/{label}", redacted=True, masked=masked)
            elif stat.S_ISDIR(info.st_mode):
                _remove_tree(path, root)
            else:
                unlink()
        except OSError as exc:
            entry["reason"] = f"{reason}; not removed: {type(exc).__name__}"
        record["quarantined"].append(entry)

    # References are judged per path token, never by deleting text: each absolute path in the
    # data (or a link's target, resolved against its directory) is normalised and compared by
    # component. A token inside the run's own run_dir names the run itself (run_dir sits inside
    # the repository when --out does, so pytest's *current links under verifier-tmp and a test
    # printing its tmp_path land there); "<run_dir>/../.." and a sibling such as sample-10 do not.
    own_run = PurePosixPath(os.path.normpath(str(harness_root))) if harness_root is not None else None
    repo_root, tasks_root = PurePosixPath(str(REPO)), PurePosixPath(str(TASKS))
    temp_base = PurePosixPath(os.path.normpath(str(temp_root)))

    other_run = re.compile(re.escape(str(temp_base)) + "/(" + re.escape(LIVE_PREFIX) + r"[^/]*)")
    backstop = {"repo_refs": str(repo_root), "bench_tasks_refs": str(tasks_root), "legacy_tmp_refs": LEGACY_LIVE_PREFIX}
    stop = re.compile(rb"[" + PATH_TOKEN_STOPS + rb"]")
    cut = [needle for needle in [*backstop.values(), str(temp_base)] if stop.search(os.fsencode(needle))]
    if cut:
        # A needle the tokenizer would cut could hide in no single token, so references cannot be
        # judged: the reference check is off and the row is not clean, but every file is still
        # read and redacted.
        record["reference_check"] = f"off: a path holds a path-token stop character: {cut}"

    def normalised(token: str) -> PurePosixPath:
        """normpath first, then drop one trailing sentence period unless the last component is
        "." or ".." (normpath has already resolved those, so "<run_dir>/.." never becomes
        "<run_dir>/")."""
        text = os.path.normpath("/" + token.lstrip("/"))
        path = PurePosixPath(text)
        if text.endswith(".") and path.name not in (".", ".."):
            path = PurePosixPath(text[:-1])
        return path

    def classify(token: str) -> set[str]:
        """The references one WHOLE path token makes. Exempt only when its normalised form is
        run_dir or under it. Otherwise judged by where it points, plus a plain substring
        backstop on the raw text, so a token that reaches the repository some other way (a
        /proc/self/root prefix, say) still counts."""
        path = normalised(token)
        if own_run is not None and path.is_relative_to(own_run):
            return set()
        found: set[str] = set()
        if path.is_relative_to(tasks_root):
            found |= {"bench_tasks_refs", "repo_refs"}
        elif path.is_relative_to(repo_root):
            found.add("repo_refs")
        if path.is_relative_to(temp_base):
            parts = path.relative_to(temp_base).parts
            if parts and parts[0].startswith(LIVE_PREFIX) and parts[0] != live.name:
                found.add("other_run_refs")
        if str(path).startswith(LEGACY_LIVE_PREFIX):
            found.add("legacy_tmp_refs")
        for key, needle in backstop.items():
            # The repository and bench/tasks match only as whole components ("<repo>/x" or the
            # token's end), so a sibling such as "<repo>-sibling" is not the repository; the
            # legacy needle is a name prefix by design.
            boundary = "" if key == "legacy_tmp_refs" else r"(?=/|$)"
            if re.search(re.escape(needle) + boundary, token):
                found.add(key)
        if "bench_tasks_refs" in found:
            found.add("repo_refs")
        if any(match.group(1) != live.name for match in other_run.finditer(token)):
            found.add("other_run_refs")
        return found

    class Tokens:
        """Path tokens assembled across chunks: a token reaching a chunk's end is held and
        continued in the next chunk, so every token is judged whole, never cut by a window."""

        def __init__(self) -> None:
            self.partial = b""
            self.skipping = False
            self.found: set[str] = set()
            self.overlong = False

        def feed(self, chunk: bytes, end: bool) -> None:
            if self.skipping:
                tail = PATH_TOKEN_TAIL.match(chunk)
                assert tail is not None
                if tail.end() == len(chunk) and not end:
                    return
                self.skipping = False
                chunk = chunk[tail.end():]
            data = self.partial + chunk
            self.partial = b""
            for match in PATH_TOKEN.finditer(data):
                if match.end() == len(data) and not end:
                    self.partial = match.group()
                    break
                self.found |= classify(os.fsdecode(match.group()))
            if len(self.partial) > PATH_TOKEN_CAP:
                # Too long to be a path: not judged, so the row cannot be clean.
                self.overlong, self.partial, self.skipping = True, b"", True

    def scan_link(path: Path, label: str, refs: bool) -> None:
        target = os.readlink(path)
        if any(value in os.fsencode(target) for value in values):
            quarantine(path, label, "link names a secret")
            return
        record["links"] += 1
        if refs:
            # Judged on where the link points: its target resolved against the link's directory.
            for key in sorted(classify(os.path.join(os.path.dirname(path), target))):
                note(key, label)

    def scan_file(path: Path, label: str, refs: bool) -> None:
        root = root_of(path)
        try:
            parent = _parent_fd(path, root)
            try:
                fd = verdict.open_regular(Path(path.name), dir_fd=parent)
            finally:
                os.close(parent)
        except (OSError, ValueError) as exc:
            quarantine(path, label, f"unreadable: {exc}")
            return
        found: set[str] = set()
        secret = False
        try:
            size = os.fstat(fd).st_size
            # Refused from fstat alone, so a sparse file claiming terabytes is never read.
            if size > SCAN_FILE_CAP:
                raise ScanLimit("over_scan_cap")
            if record["scan_bytes"] + size > SCAN_RUN_BUDGET:
                raise ScanLimit("over_scan_budget")
            tokens = Tokens()
            for window, new in _windows(fd, overlap, SCAN_FILE_CAP):
                spend(new)
                secret = secret or any(value in window for value in values)
                if refs:
                    tokens.feed(window[len(window) - new:], end=False)
            if refs:
                tokens.feed(b"", end=True)
                found |= tokens.found
                if tokens.overlong:
                    found.add("overlong_tokens")
        finally:
            os.close(fd)
        if secret:
            # Redaction reads the file again, so it is charged to the budget first.
            spend(size)
            try:
                _redact_file(path, values, root=root)
            except OSError:
                # The sibling temp file could not be made (a read-only directory, say): mask in
                # place instead. If that fails too, the caller quarantines the entry, which
                # records it and leaves the row not clean.
                _mask_secrets(path, values, root=root)
            note("redacted", label)
        record["files"] += 1
        for key in sorted(found):
            note(key, label)

    for root in roots:
        if root.is_symlink() or not root.is_dir():
            continue

        def unlistable(exc: OSError, root: Path = root) -> None:
            path = Path(exc.filename)
            label = f"{root.name}/{path.relative_to(root).as_posix()}"
            if path == root:
                # Never delete a whole root (run_dir is the operator's side): record it unclean.
                record["quarantined"].append({"path": label, "reason": f"unlistable root, not removed: {exc.strerror}"})
                return
            quarantine(path, label, f"unlistable directory: {exc.strerror}")

        for directory, dirs, names in os.walk(root, followlinks=False, onerror=unlistable):
            relative = Path(directory).relative_to(root)
            # Only the harness's own <run_dir>/verifier tree is exempt from references; a verifier/
            # anywhere else (the job dir, the archived workspace) is the subject's and is not.
            refs = record["reference_check"] is None and not (
                root == harness_root and relative.parts and relative.parts[0] == SECRETS_ONLY
            )
            links = [name for name in dirs if (Path(directory) / name).is_symlink()]
            for name in [*names, *links]:
                path = Path(directory) / name
                label = f"{root.name}/{path.relative_to(root).as_posix()}"
                try:
                    if path.is_symlink():
                        scan_link(path, label, refs)
                        continue
                    if record["budget_exhausted"]:
                        quarantine(path, label, record["budget_exhausted"], keep=True)
                        continue
                    scan_file(path, label, refs)
                except ScanLimit as exc:
                    reason = str(exc)
                    if reason != "over_scan_cap":
                        # The run budget is spent: this file and every one after it go unread.
                        record["budget_exhausted"] = reason
                    quarantine(path, label, reason, keep=True)
                except Exception as exc:
                    # Fail closed: an entry the scan could not finish with is not kept.
                    quarantine(path, label, f"scan failed: {type(exc).__name__}: {exc}")
    # Clean only when something was read: a scan of nothing proves nothing.
    record["clean"] = (
        record["files"] > 0
        and record["reference_check"] is None
        and not record["quarantined"]
        and not any(record[key] for key in categories)
    )
    return record


def _finalise_completion(
    sentinel: Path, seen_in_loop: bool, deadline: float, alive_at_end: bool = True
) -> tuple[bool, bool]:
    """(completed, timed_out). The sentinel is re-read once after the wait loop, because a
    DONE written between the last poll and the deadline (or just before the child exits) would
    otherwise be recorded as incomplete. A timeout needs the session still running when the
    loop ended (alive_at_end): a child that exited between the last poll and the deadline ended
    by itself, and is not a timeout however late the loop noticed."""
    completed = seen_in_loop or _sentinel_done(sentinel)
    return completed, (not completed and alive_at_end and time.time() >= deadline)


def _sentinel_done(sentinel: Path) -> bool:
    """A completion is a regular file whose stripped content is exactly DONE, as the prompt
    asks. Read bounded: the subject can put anything at the path."""
    data = _read_evidence(sentinel, 64)
    return data is not None and data.strip() == b"DONE"


# Statuses that are measurements of the subject: counted in n, the rates and the means.
# "error" (the harness raised, or produced no verdict) and "no_verdict" (every verifier
# attempt timed out) are not measurements; they are counted apart and never enter a rate.
MEASURED_STATUSES = {"success", "timeout", "hidden_fail", "exited_incomplete"}
UNMEASURED_STATUSES = {"error", "no_verdict"}
# Only a harness error is retryable: retrying a measured outcome would re-roll the subject, and so
# would retrying no_verdict (its session finished; a retry re-runs the session, not the verifier).
RETRYABLE_STATUSES = {"error"}


def _hidden_verdict(hidden: dict[str, Any] | None) -> str:
    """pass / fail / no_verdict / error. A record without a "verdict" key (a test double or a
    legacy row) is read from passed and rc: no rc and no pass means nothing was judged."""
    if not hidden:
        return "error"
    if hidden.get("verdict"):
        return str(hidden["verdict"])
    if hidden.get("passed"):
        return "pass"
    return "fail" if hidden.get("rc") is not None else "error"


def classify(result: dict[str, Any]) -> str:
    """The status ladder, in precedence order:
    error             the harness raised during the session, or the verifier produced no verdict
    no_verdict        every verifier attempt timed out, so the subject was never judged
    timeout           the session hit its cap and the verifier judged it (timeout-first among
                      judged runs: even when hidden tests passed)
    success           hidden tests passed (with or without the sentinel)
    hidden_fail       the agent wrote the sentinel and the hidden tests failed
    exited_incomplete the session ended without the sentinel and the hidden tests failed;
                      a measured subject outcome, not a harness error, so it is not retryable
    """
    if result.get("session_exception"):
        return "error"
    # An unjudged run is never a measurement, even at the session cap: timed_out stays on the
    # row, but a timeout status would put an unjudged run into n and the rates as a fail.
    hidden_verdict = _hidden_verdict(result.get("hidden"))
    if hidden_verdict == "error":
        return "error"
    if hidden_verdict == "no_verdict":
        return "no_verdict"
    if result.get("timed_out"):
        return "timeout"
    if hidden_verdict == "pass":
        return "success"
    return "hidden_fail" if result.get("sentinel") else "exited_incomplete"


def _archive_attempt(run_dir: Path, run_root: Path) -> str:
    """Move an existing sample directory to run_root/replaced/<task>/<condition>/<sample>/
    attempt-N and return that path relative to run_root."""
    relative = run_dir.relative_to(run_root.resolve())
    base = run_root.resolve() / "replaced" / relative
    base.mkdir(parents=True, exist_ok=True)
    index = 1
    while (base / f"attempt-{index}").exists():
        index += 1
    target = base / f"attempt-{index}"
    shutil.move(str(run_dir), str(target))
    return target.relative_to(run_root.resolve()).as_posix()


# run_one's pexpect.spawn options and the startup screens it clears, in match order;
# bench/tests/test_track_b_pexpect.py runs them against the real pexpect.
SPAWN_OPTIONS = {"encoding": "utf-8", "codec_errors": "replace", "dimensions": (48, 140), "timeout": 60}
STARTUP_SCREENS = ("WARNING", "continue", "folder", "effort")


# The shared bench interpreter is fingerprinted at each job's setup and again after its
# verification. Under --jobs > 1 another job's session or verifier can change it inside that
# window, so a change cannot be pinned on one job: every job whose window overlapped is
# recorded beside the flag (isolation.verifier_python_window_overlap) as a candidate.
_VENV_WINDOWS_LOCK = threading.Lock()
_VENV_WINDOWS: dict[str, set[str]] = {}


def _venv_window_open(label: str) -> None:
    """Start label's fingerprint window; every window already open overlaps it, both ways."""
    with _VENV_WINDOWS_LOCK:
        for seen in _VENV_WINDOWS.values():
            seen.add(label)
        _VENV_WINDOWS[label] = set(_VENV_WINDOWS)


def _venv_window_close(label: str) -> list[str]:
    """End label's window; the other jobs whose windows overlapped it at any point."""
    with _VENV_WINDOWS_LOCK:
        return sorted(_VENV_WINDOWS.pop(label, set()) - {label})


def census_open(label: str) -> dict[int, tuple[int, str, int, str]]:
    """Open label's job window and take the process table: the start of a survivor census for
    work (a re-verified row) that, like run_one, a sweep by marker and cwd may not fully end."""
    _venv_window_open(label)
    return _process_table()


def census_close(label: str, before: dict[int, tuple[int, str, int, str]]) -> tuple[list[dict[str, Any]], list[str]]:
    """(processes_left_behind since before, and when there are any the other jobs whose windows
    overlapped label's: under concurrency a survivor cannot be pinned on one job)."""
    overlap = _venv_window_close(label)
    left = processes_left_behind(before)
    return left, overlap if left else []


def run_one(
    task: Task,
    condition: str,
    sample: int,
    run_id: str,
    probe: Path,
    out_root: Path,
    temp_root: Path,
    timeout: int,
    model: str = MODEL,
    harness: dict[str, Any] | None = None,
    plugin: dict[str, Any] | None = None,
) -> dict[str, Any]:
    run_dir = (out_root / run_id / task.id / condition / f"sample-{sample}").resolve()
    # Recorded in run.json itself, so a row recovered from it on resume keeps the plugin it ran.
    plugin_field = {} if plugin is None else {"plugin": plugin}
    # An earlier attempt at this sample is archived, never deleted: a re-run must not erase
    # the evidence of the attempt it replaces.
    replaced = _archive_attempt(run_dir, out_root / run_id) if run_dir.exists() else None
    run_dir.mkdir(parents=True)
    # Everything the subject is given (workspace, HOME, TMPDIR, config, sentinel, plugin copy)
    # lives in a private job directory outside the repository; run_dir holds only
    # runner-written evidence until archive_live moves the finished work into it.
    args = [
        str(CLAUDE),
        "--dangerously-skip-permissions",
        "--permission-mode",
        "bypassPermissions",
        "--model",
        model,
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
    ]
    plugin_before: str | None = None
    live: Path | None = None
    secrets: list[str] = []
    window = f"{run_id}/{task.id}/{condition}/sample-{sample}"
    try:
        workspace = make_workspace(temp_root)
        live = workspace.parent
        seed_workspace(task.fixture, workspace)
        build_config(probe, live, workspace)
        sentinel = live / "DONE"
        prompt = build_prompt(task, sentinel)
        env = build_env(probe, live)
        # The secrets actually handed to the subject, kept for redaction: re-reading the token
        # file after the session would redact whatever it holds by then, not what was used.
        secrets = sorted({env[key] for key in SCRUBBED_ENV_KEYS if env.get(key)})
        venv_before = tree_fingerprint(BENCH_PYTHON.parent.parent)
        _venv_window_open(window)
        if condition == "pact":
            # A copy, so the plugin root the subject sees is not a path inside the repository.
            plugin_copy = live / "plugin"
            shutil.copytree(probe / "pact-plugin", plugin_copy, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            # The copy is subject-writable during the run; a changed fingerprint is recorded.
            plugin_before = tree_fingerprint(plugin_copy)
            args += ["--plugin-dir", str(plugin_copy), "--agent", "PACT:pact-orchestrator"]
    except (Exception, SystemExit) as exc:
        _venv_window_close(window)
        # SystemExit too: prepare.build_child_env exits on an empty token file (its CLI contract
        # for Track A), which must not escape the job, leak the job dir or abort the matrix.
        # Setup failed before any session started: remove the private job directory (it holds
        # the seeded fixture) and leave an error row with its run.json, never an empty run_dir.
        setup_cleanup = cleanup_error(live) if live is not None else None
        row: dict[str, Any] = {
            "schema": "pact-bench/track-b-run/1",
            "task": task.id,
            "condition": condition,
            "sample": sample,
            "run_id": run_id,
            "model": model,
            "harness": harness,
            **plugin_field,
            "replaced_attempt": replaced,
            "temp_root": str(temp_root),
            "error": f"setup: {type(exc).__name__}: {exc}",
            "cleanup_error": setup_cleanup,
            "session_exception": True,
            "hidden": None,
            "sentinel": False,
            "timed_out": False,
        }
        # Redacted like any other row: an exception message can carry the token. Setup may have
        # failed before the secrets were taken from the environment, so the probe's is the fallback.
        token = provider_token(probe)
        for secret in secrets or ([token] if token else []):
            redact_row(row, secret)
        row["status"] = classify(row)
        _write_run_json(run_dir, row)
        return row
    log_path = run_dir / "pty.log"
    # The cap actually used, recorded in every row so a "1,800 s cap" claim is evidence, not prose.
    session_timeout = min(timeout, task.timeout_seconds)
    result: dict[str, Any] = {
        "schema": "pact-bench/track-b-run/1",
        "task": task.id,
        "condition": condition,
        "sample": sample,
        "run_id": run_id,
        # Per row, so a resumed run-id can be checked against the model that produced it.
        "model": model,
        "workspace": str(workspace),
        "temp_root": str(temp_root),
        "log": str(log_path),
        "sentinel": False,
        "timed_out": False,
        "session_timeout_seconds": session_timeout,
        "verifier_timeout_seconds": VERIFIER_TIMEOUT,
        "auto_approvals": 0,
        "startup": None,
        "error": None,
        "hidden": None,
        "journal": None,
        "subagents": None,
        # None until evidence is read: a value a run did not record stays missing, never 0.
        "tokens": None,
        "commit": None,
        "branch": None,
        # The harness revision that produced this row, so a resumed run-id can show a mix.
        "harness": harness,
        **plugin_field,
        # Run-relative path of the archived attempt this run replaced, or None.
        "replaced_attempt": replaced,
        # True when the harness itself raised during the session; that row is not a measurement.
        "session_exception": False,
        # Seconds from the prompt being sent to the end of the wait loop: agent time without
        # the startup screens and the post-run quiet window that elapsed_seconds includes.
        "session_seconds": None,
    }
    # Taken before the session starts, so anything it leaves behind is new against it.
    before_session = _process_table()
    started = time.time()
    child = None
    log = None
    try:
        # Created, never opened through a link: anything already at pty.log (a link a survivor
        # planted in the new run_dir) makes this a harness error, never a write elsewhere.
        log = os.fdopen(
            os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w", encoding="utf-8"
        )
        # Imported at call time, its only user: the pure functions import without pexpect, and
        # a test's fake pexpect in sys.modules is the one spawned.
        import pexpect

        child = pexpect.spawn(
            args[0],
            args[1:],
            cwd=str(workspace),
            env=env,
            **SPAWN_OPTIONS,
        )
        child.logfile = log
        screens = list(STARTUP_SCREENS)
        cleared: list[str] = []
        matched = False
        for _ in range(5):
            index = child.expect(screens + [pexpect.TIMEOUT], timeout=15)
            if index >= len(screens):
                break
            matched = True
            label = screens[index]
            cleared.append(label)
            if label == "effort":
                break
            time.sleep(2)
            if label == "WARNING":
                child.send("\x1b[B")
                time.sleep(0.3)
                child.send("\r")
                time.sleep(5)
            elif label == "folder":
                child.send("\t")
                time.sleep(0.3)
                child.send("\r")
                time.sleep(5)
            else:
                child.send("\r")
                time.sleep(4)
        result["screens_cleared"] = cleared
        result["startup"] = {"matched_expected_screen": matched, "screens": cleared}
        if not matched:
            # A wording change in the CLI must be loud, not a silent blind Enter to the deadline.
            result["startup"]["error"] = "no expected startup screen appeared within 5 x 15s"
        child.send("\r")
        time.sleep(2)
        child.send("\x1b[200~" + prompt + "\x1b[201~")
        time.sleep(1)
        child.send("\r")
        prompt_sent = time.time()
        deadline = prompt_sent + session_timeout
        tail = ""
        last_approval = 0.0
        # No pause between reads: the 0.5 s read timeout paces an idle session, and a pause
        # while output is pending lets the terminal buffer fill and blocks the CLI on its writes.
        while time.time() < deadline:
            if _sentinel_done(sentinel):
                result["sentinel"] = True
                break
            if not child.isalive():
                break
            try:
                data = child.read_nonblocking(size=65536, timeout=0.5)
                if data:
                    tail = (tail + data)[-8000:]
                    if "Do you want to proceed?" in tail and time.time() - last_approval > 3:
                        child.send("1\r")
                        result["auto_approvals"] += 1
                        last_approval = time.time()
                        tail = ""
            except pexpect.TIMEOUT:
                pass
            except pexpect.EOF:
                break
        completed, timed_out = _finalise_completion(sentinel, result["sentinel"], deadline, child.isalive())
        result["session_seconds"] = round(time.time() - prompt_sent, 1)
        result["sentinel"] = completed
        result["timed_out"] = timed_out
        # Wait for output to go quiet before interrupting: the sentinel may be written just
        # before a final tool call, and Ctrl-C mid-write would leave hidden tests a partial tree.
        quiet_until = time.time() + 15
        last_output = time.time()
        while time.time() < quiet_until:
            try:
                data = child.read_nonblocking(size=65536, timeout=0.5)
                if data:
                    last_output = time.time()
            except pexpect.TIMEOUT:
                if time.time() - last_output >= 2:
                    break
            except pexpect.EOF:
                break
        try:
            child.sendcontrol("c")
            time.sleep(1)
            child.sendline("/exit")
            time.sleep(2)
        except Exception:
            pass
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["session_exception"] = True
    finally:
        if child is not None:
            try:
                child.close(force=True)
                child.wait()
            except Exception:
                pass
            # The leader is dead; anything it left behind is still in its session group.
            # getattr: test doubles for run_one's classification do not model a process.
            pid = getattr(child, "pid", None)
            if pid is not None:
                _kill_session(pid)
            # exitstatus is only set once the child is reaped; reading it earlier left 36/36 null.
            result["exit_code"] = child.exitstatus
            result["exit_signal"] = child.signalstatus
        if log is not None:
            log.close()
        # Detached or setsid descendants left the session group: find them by the run marker
        # (or a cwd inside the job directory) and kill them before the verifier reads anything.
        swept = sweep_run_processes(live.name, [live])
        # Taken once the session and its stragglers are gone, before anything is moved.
        plugin_after = None if plugin_before is None else tree_fingerprint(live / "plugin")
        memory_after = memory_outside_workspace(live)
        result["elapsed_seconds"] = round(time.time() - started, 1)
        git_timed_out = False
        git_read_error = None
        try:
            result["branch"] = _git(workspace, "branch", "--show-current")
            result["commit"] = _git(workspace, "rev-parse", "HEAD")
        except subprocess.TimeoutExpired:
            # Unknown, not guessed: the row still verifies, and the stalled read dirties it.
            result["branch"] = result["commit"] = None
            git_timed_out = True
        except Exception as exc:
            # Any other failure is recorded with its reason and dirties the row as a stalled read
            # does: a commit published as None must say why.
            git_read_error = f"{type(exc).__name__}: {exc}"[:500]
        try:
            result["hidden"] = run_hidden_tests(task, workspace, run_dir, marker=live.name)
        except Exception as exc:
            result["hidden"] = {
                "rc": None,
                "passed": False,
                "verdict": "error",
                "output_tail": f"{type(exc).__name__}: {exc}",
            }
            # The row is an error because the verifier raised: say so in error, which every
            # published error_type is read from (reverify records the same head). A session
            # exception already recorded keeps its place as the row's first cause.
            result["error"] = result["error"] or f"VerifierError: {type(exc).__name__}: {exc}"
        # Again after verification: subject code the hidden tests imported runs with the marker
        # and may have left children, which must not touch the archive or the scan. Roots are
        # the job directory alone: run_dir is the operator's side and is never given to the
        # subject, and its workspace/ copy only exists after this sweep (archive_live), so no
        # subject process can be running there yet; the marker catches children elsewhere.
        swept_after = sweep_run_processes(live.name, [live])
        # A process that dropped the run marker and left the job directory escapes both sweeps;
        # it is found as an orphan the session left behind, and the row is not clean.
        left_behind = processes_left_behind(before_session)
        archive = archive_live(live, run_dir)
        result["live_workspace"] = str(workspace)
        result["workspace"] = archive["workspace"] or str(workspace)
        if archive["error"] is not None and "config" not in archive.get("archived", []):
            # The config move failed part way: run_dir/config, if it exists, is a partial copy,
            # and a total read from it would be published as measured.
            evidence = {"journal": None, "subagents": None, "tokens": None}
            evidence_errors = ["ArchiveError: config tree not archived whole; evidence not read"]
        else:
            evidence, evidence_errors = collect_evidence(run_dir / "config", journal_expected=condition == "pact")
        result.update(evidence)
        for note in evidence_errors:
            result["error"] = (result["error"] or "") + f"; evidence: {note}"
        try:
            scan = isolation_scan([run_dir, live], live, temp_root, secrets, harness_root=run_dir)
        except Exception as exc:
            # The reference scan failed outright: redaction still runs on every run file.
            scan = {"error": f"{type(exc).__name__}: {exc}", "clean": False}
            scan["redacted"], scan["redaction_failed"] = redact_tree([run_dir, live], secrets)
        # Redacting with no secret proves nothing was left behind only vacuously.
        scan["redaction_secrets"] = len(secrets)
        # A secret the terminal split (a wrap, a colour change) is invisible to the raw redaction.
        try:
            split = redact_split_secrets(run_dir / "pty.log", secrets)
        except (OSError, ValueError) as exc:
            split = f"{type(exc).__name__}: {exc}"
        scan["split_secret_pty_log"] = split
        scan["swept_pids"] = {"before_verify": swept, "after_verify": swept_after}
        scan["surviving_processes"] = left_behind
        scan["git_read_timed_out"] = git_timed_out
        scan["git_read_error"] = git_read_error
        scan["archive_error"] = archive["error"]
        scan["workspace_archived"] = archive["workspace"] is not None
        scan["verifier_python_changed"] = venv_before != tree_fingerprint(BENCH_PYTHON.parent.parent)
        overlap = _venv_window_close(window)
        scan["verifier_python_window_overlap"] = overlap
        # Under --jobs > 1 another job's orphan is adopted inside this window too, so a survivor
        # is not pinned on this job: the overlapping jobs are recorded as the candidates.
        scan["surviving_processes_window_overlap"] = overlap if left_behind else []
        scan["plugin_copy_changed"] = None if plugin_before is None else plugin_before != plugin_after
        scan["ancestor_memory_files"] = memory_after
        # Any flag dirties the row: a clean row means nothing at all was recorded against it.
        # Only once archived: on a failed move the live directory is the evidence, so it stays.
        # _remove_tree makes each directory writable first, so a read-only one the subject left
        # goes too; a removal that still fails is recorded and dirties the row.
        scan["cleanup_error"] = None
        if archive["error"] is None:
            scan["cleanup_error"] = cleanup_error(live)
        if dirty_flags(scan, result["hidden"]):
            scan["clean"] = False
        result["isolation"] = scan
        for secret in secrets:
            redact_row(result, secret)
        result["outcome_pass"] = bool(result["hidden"] and result["hidden"].get("passed"))
        result["completed"] = bool(result["sentinel"])
        result["status"] = classify(result)
        _write_run_json(run_dir, result)
    return result


def dirty_flags(scan: dict[str, Any], hidden: dict[str, Any] | None) -> list[str]:
    """The flags recorded against a row, by name: the one not-clean rule, which run_one and the
    re-verification both apply, so the same event dirties a row in either. Any flag dirties: a
    clean row means nothing at all was recorded against it. A field a phase does not record (the
    re-verification records no session scan) is absent and never dirties."""
    hidden = hidden or {}
    flags = [
        key
        for key in (
            "ancestor_memory_files", "archive_error", "verifier_python_changed", "plugin_copy_changed",
            "cleanup_error", "surviving_processes", "git_read_timed_out", "git_read_error", "split_secret_pty_log",
        )
        if scan.get(key)
    ]
    # A process either sweep had to kill.
    flags += [f"swept_pids.{phase}" for phase, pids in (scan.get("swept_pids") or {}).items() if pids]
    # The workspace was not archived (it was gone, a link or not a directory): nothing of the work
    # is retained, so nothing vouches for the row.
    if scan.get("workspace_archived") is False:
        flags.append("workspace_archived")
    # Redacting with no secret proves nothing was left behind only vacuously.
    if scan.get("redaction_secrets") == 0:
        flags.append("redaction_secrets")
    if hidden.get("replaced_hidden_tests") is not None:
        flags.append("hidden.replaced_hidden_tests")
    flags += [f"hidden.{key}" for key in ("workspace_made_writable", "workspace_unverifiable") if hidden.get(key)]
    return flags


def write_result_file(directory: Path, name: str, text: str) -> None:
    """directory/name written whole or not at all: an unguessable temp file created with
    O_EXCL|O_NOFOLLOW and renamed over name, both relative to one fd on directory opened with
    links refused. A link planted at name, at a temp name or as directory itself (a survivor can
    find the run directory) is never written through: the rename replaces a link at name."""
    dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        temp = f".{name}.{os.urandom(8).hex()}.tmp"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except BaseException:
            try:
                os.unlink(temp, dir_fd=dir_fd)
            except OSError:
                pass
            raise
    finally:
        os.close(dir_fd)


def open_result_append(directory: Path, name: str) -> Any:
    """directory/name opened for appending text, created if missing, relative to an fd on
    directory with links refused; a link at name, or anything but a regular file (a FIFO
    included: O_NONBLOCK makes one without a reader fail rather than block), is refused."""
    dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(name, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(f"{directory / name} is not a regular file")
    return os.fdopen(fd, "a", encoding="utf-8")


def _write_run_json(run_dir: Path, row: dict[str, Any]) -> None:
    """run.json written whole or not at all (a temp file renamed over it): a resume recovers a
    row from a complete run.json, so a write cut off by a kill must not look like one."""
    write_result_file(run_dir, "run.json", json.dumps(row, indent=2) + "\n")


def _finished_row(path: Path) -> dict[str, Any] | None:
    """The row in a sample directory's run.json when it is complete: a JSON object whose task,
    condition and sample match the directory and which carries a status. Else None."""
    # No-follow and non-blocking: a link or FIFO planted at run.json is not a finished row and
    # must never stall the resume.
    data = verdict.read_regular(path, SCAN_FILE_CAP)
    if data is None:
        return None
    try:
        item = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    sample_dir = path.parent
    expected = (sample_dir.parent.parent.name, sample_dir.parent.name, sample_dir.name)
    key = _row_key(item)
    if key is None or not isinstance(item.get("status"), str):
        return None
    return item if (key[0], key[1], f"sample-{key[2]}") == expected else None


# Keys a reader or writer adds to a row after the attempt itself: never part of its identity
# (record() fills plugin in only when the job's own row lacks it).
_RECORD_KEYS = ("retried_at", "recovered_from_run_json", "plugin")


def attempt_identity(item: dict[str, Any]) -> str:
    """One attempt's identity: the row as recorded, without the keys added when it was retired
    or recovered. A retired attempt and its run.json, or its copy left in results.jsonl, compare
    equal; a new attempt at the same sample never does (it names the attempt it replaced, and a
    crashed job's row carries the time it was recorded)."""
    return json.dumps({key: value for key, value in item.items() if key not in _RECORD_KEYS}, sort_keys=True)


def recover_finished_rows(
    out_dir: Path, recorded: set[tuple[str, str, int]], retired: set[str] | None = None
) -> list[dict[str, Any]]:
    """Rows an earlier invocation finished (a complete run.json under out_dir/<task>/<condition>/
    sample-N) but never appended to results.jsonl, because it was interrupted or killed between
    the two writes. A resume appends these instead of re-running the sample, which would archive
    a finished measured attempt and re-roll it. Each is marked recovered_from_run_json. A run.json
    whose attempt --retry-errors already retired (its identity is in retired, from retried.jsonl)
    is not recovered: its sample is re-run, as the retry meant, and the attempt stays recorded
    once, in retried.jsonl."""
    rows = []
    # Three levels only: an archived attempt (replaced/<task>/<condition>/sample-N/attempt-K) never matches.
    for path in sorted(out_dir.glob("*/*/sample-*/run.json")):
        item = _finished_row(path)
        if item is None or _row_key(item) in recorded or attempt_identity(item) in (retired or set()):
            continue
        rows.append({**item, "recovered_from_run_json": True})
    return rows


def _open_result_file(path: Path) -> int | None:
    """A read-only fd on a results-side file (results.jsonl, retried.jsonl), or None when nothing
    is there. Opened by verdict.open_regular, so a link or FIFO planted at the path is neither
    followed nor blocks the resume; anything there that is not a regular file is refused by name
    rather than read as absent."""
    try:
        return verdict.open_regular(path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise SystemExit(f"{path}: not a regular file ({exc}); move it aside before resuming") from None


def _ends_mid_line(path: Path) -> bool:
    """True when the file's last line has no newline after it (a write cut off by a kill)."""
    fd = _open_result_file(path)
    if fd is None:
        return False
    try:
        size = os.fstat(fd).st_size
        return size > 0 and os.pread(fd, 1, size - 1) != b"\n"
    finally:
        os.close(fd)


def _replace_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    """path rewritten whole with rows, one per line, by an atomic replace (write_result_file: a
    link planted at path or at a temp name is never written through)."""
    write_result_file(path.parent, path.name, "".join(json.dumps(item) + "\n" for item in rows))


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _outcome_pass(item: dict[str, Any]) -> bool:
    """The row's hidden-test outcome: outcome_pass when recorded, else the row's own hidden
    verdict, and only for a row with neither the status. A legacy row that hit its session cap
    and passed its hidden tests is a pass, as a current row records it, not a fail because its
    status is timeout."""
    if "outcome_pass" in item:
        return bool(item["outcome_pass"])
    if isinstance(item.get("hidden"), dict):
        return bool(item["hidden"].get("passed"))
    return item.get("status") == "success"


def _completed(item: dict[str, Any]) -> bool:
    """The row's completion: completed when recorded, else its sentinel, and only for a row with
    neither the status."""
    if "completed" in item:
        return bool(item["completed"])
    if "sentinel" in item:
        return bool(item["sentinel"])
    return item.get("status") == "success"


def _isolation_clean(item: dict[str, Any]) -> bool | None:
    """The row's isolation.clean, or None when the row carries no isolation scan."""
    isolation = item.get("isolation")
    clean = isolation.get("clean") if isinstance(isolation, dict) else None
    return clean if isinstance(clean, bool) else None


def _session_scanned(item: dict[str, Any]) -> bool:
    """Whether the row's SESSION was scanned: a re-verified row records verification-time flags
    only (session_scanned false), so a flag found then makes it unclean without making it scanned."""
    isolation = item.get("isolation")
    return isinstance(isolation, dict) and isolation.get("session_scanned", True) is not False and isinstance(
        isolation.get("clean"), bool
    )


def _summary_row(task: str, condition: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """One aggregate row. n, the rates and the means are over MEASURED rows only; harness
    errors and no-verdict rows are counted apart (errors, no_verdict), so a crash or an
    unjudged run never enters a pass rate or a mean as a zero. A missing recorded value
    (cap, elapsed, tokens) is counted as missing, never filled with a current default."""
    measured = [item for item in items if item.get("status") in MEASURED_STATUSES]
    n = len(measured)
    outcome_passes = sum(1 for item in measured if _outcome_pass(item))
    completed = sum(1 for item in measured if _completed(item))
    elapsed = [item["elapsed_seconds"] for item in measured if item.get("elapsed_seconds") is not None]
    tokens = [item["tokens"] for item in measured if item.get("tokens") is not None]
    return {
        "task": task,
        "condition": condition,
        "n": n,
        "rows": len(items),
        "errors": sum(1 for item in items if item.get("status") == "error"),
        "no_verdict": sum(1 for item in items if item.get("status") == "no_verdict"),
        "exited_incomplete": sum(1 for item in measured if item.get("status") == "exited_incomplete"),
        "outcome_passes": outcome_passes,
        "outcome_pass_rate": outcome_passes / n if n else None,
        # The isolation verdict beside the rates, which it does not change: measured rows the scan
        # marked not clean, how many of those still count as outcome passes, and measured rows
        # whose session carries no scan (so a 0 above is never read as "scanned and clean"); a
        # re-verified row's verification-time flag makes it unclean, never a scanned session.
        "unclean": sum(1 for item in measured if _isolation_clean(item) is False),
        "unclean_outcome_passes": sum(1 for item in measured if _isolation_clean(item) is False and _outcome_pass(item)),
        "isolation_unrecorded": sum(1 for item in measured if not _session_scanned(item)),
        "completed": completed,
        "completion_rate": completed / n if n else None,
        "timeouts": sum(1 for item in measured if item.get("timed_out")),
        # Both caps that produced these rows, each with a count of rows that recorded none.
        "session_timeout_seconds": sorted(
            {item["session_timeout_seconds"] for item in measured if item.get("session_timeout_seconds")}
        ),
        "session_timeout_seconds_missing": sum(
            1 for item in measured if not item.get("session_timeout_seconds")
        ),
        "verifier_timeout_seconds": sorted(
            {item["verifier_timeout_seconds"] for item in measured if item.get("verifier_timeout_seconds")}
        ),
        "verifier_timeout_seconds_missing": sum(
            1 for item in measured if not item.get("verifier_timeout_seconds")
        ),
        "mean_elapsed_seconds": _mean(elapsed),
        "elapsed_seconds_missing": n - len(elapsed),
        "mean_tokens": _mean(tokens),
        "tokens_missing": n - len(tokens),
        "handoffs_mean": _mean(
            [item["journal"]["handoffs"] for item in measured if (item.get("journal") or {}).get("handoffs") is not None]
        ),
        "handoffs_missing": sum(1 for item in measured if (item.get("journal") or {}).get("handoffs") is None),
        "task_tools": sorted(
            {tuple((item.get("subagents") or {}).get("task_tools") or []) for item in measured}
        ),
    }


def aggregate(results: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for result in results:
        groups.setdefault((result["task"], result["condition"]), []).append(result)
    rows = [
        _summary_row(task, condition, items)
        for (task, condition), items in sorted(groups.items())
    ]
    return {"rows": rows, "n_runs": len(results)}


def aggregate_overall(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for result in results:
        groups.setdefault(result["condition"], []).append(result)
    overall = []
    for condition, items in sorted(groups.items()):
        row = _summary_row("overall", condition, items)
        row.pop("task", None)
        overall.append(row)
    return overall


def probe_provenance(probe: Path) -> dict[str, Any]:
    """Plugin version and shas from the prepared probe's manifest; None values when the probe
    is absent (tests and dry runs), so the producer never invents provenance."""
    try:
        manifest = json.loads((probe / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"plugin_version": None, "plugin_sha": None, "plugin_tree_sha": None}
    plugin = manifest.get("plugin") or {}
    return {
        "plugin_version": plugin.get("version"),
        "plugin_sha": plugin.get("sha"),
        "plugin_tree_sha": plugin.get("tree_sha"),
    }


# A pytest terminal summary: "12 passed in 0.67s", "1 failed, 2 passed in 1.2s (0:00:01)",
# "no tests ran in 0.01s", with or without the "=====" decoration of a non -q run.
_PYTEST_SUMMARY = re.compile(
    r"^(?:=+ )?(?:\d+ [a-z]+(?:, \d+ [a-z]+)*|no tests ran) in \d+(?:\.\d+)?s(?: \([^)]*\))?(?: =+)?$"
)


def _pytest_summary_line(tail: str | None) -> str | None:
    """The last line of an output tail that is a pytest summary, for the rerun's one-line
    record. Anchored on the summary's shape, so a traceback line holding "error" is not it."""
    for line in reversed((tail or "").splitlines()):
        if _PYTEST_SUMMARY.match(line.strip()):
            return line.strip()
    return None


# The per-attempt fields a committed artifact may carry: no report path and no output tail,
# because both can hold absolute host paths and raw subject output.
_COMMITTED_ATTEMPT_FIELDS = ("attempt", "rc", "passed", "timed_out", "elapsed_seconds", "counts", "report_status")


def _verifier_reruns(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One record per run whose verifier ran more than once: first_rc, the rerun's pytest
    summary line, and every attempt's rc, counts and timing, so an absorbed timeout cannot
    vanish. The raw attempt records (paths, output tails) stay in run.json."""
    rows = []
    for item in results:
        records = (item.get("hidden") or {}).get("attempt_records") or []
        if len(records) < 2:
            continue
        first, last = records[0], records[-1]
        rows.append(
            {
                "task": item.get("task"),
                "condition": item.get("condition"),
                "sample": item.get("sample"),
                "first_rc": "timeout" if first.get("timed_out") else first.get("rc"),
                "rerun": _pytest_summary_line(last.get("output_tail")) or last.get("rc"),
                "attempts": [
                    {key: record.get(key) for key in _COMMITTED_ATTEMPT_FIELDS if key in record}
                    for record in records
                ],
            }
        )
    return rows


def _timeout_rows(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "task": item.get("task"),
            "condition": item.get("condition"),
            "sample": item.get("sample"),
            "elapsed_seconds": item.get("elapsed_seconds"),
            "session_timeout_seconds": item.get("session_timeout_seconds"),
            "hidden_passed": bool((item.get("hidden") or {}).get("passed")),
        }
        for item in results
        if item.get("timed_out") and item.get("status") in MEASURED_STATUSES
    ]


def _unmeasured_rows(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every row kept out of n: a harness error or a run the verifier never judged."""
    return [
        {
            "task": item.get("task"),
            "condition": item.get("condition"),
            "sample": item.get("sample"),
            "status": item.get("status"),
            # Recorded apart from status: an unjudged run can also have hit the session cap.
            "timed_out": bool(item.get("timed_out")),
            # The exception type only: the message can carry host paths, which stay in run.json.
            "error_type": _error_parts(item.get("error"))[0],
            "error_stage": _error_parts(item.get("error"))[1],
        }
        for item in results
        if item.get("status") not in MEASURED_STATUSES
    ]


# "[setup: ]Type: message", optionally followed by "; evidence: Type: message"; a row whose
# only error is an evidence note starts with "; evidence:".
_ERROR_HEAD = re.compile(r"(?:(?P<stage>setup): )?(?P<type>[A-Za-z_][\w.]*)(?::|$)")


def _error_parts(error: Any) -> tuple[str | None, str | None]:
    """(exception type name, stage). The stage is "setup" for a job that failed before its
    session started, "evidence" when the only error is an evidence-parse note, else None (the
    session or verifier itself). Never the message, which can carry host paths."""
    if not error:
        return None, None
    text = str(error).strip()
    stage = None
    if text.startswith("; evidence:"):
        stage = "evidence"
        text = text[len("; evidence:"):].strip()
    match = _ERROR_HEAD.match(text)
    if not match:
        return None, stage
    return match.group("type"), match.group("stage") or stage


def retried_attempts(path: Path) -> list[dict[str, Any]]:
    """The committed view of retried.jsonl: one record per replaced error row."""
    rows = []
    # The resume reader: a bad line is refused by name (run_matrix reads this file before it
    # writes anything), never dropped from the committed record.
    for item in read_result_rows(path, unique=False):
        rows.append(
            {
                "task": item.get("task"),
                "condition": item.get("condition"),
                "sample": item.get("sample"),
                "status": item.get("status"),
                "error_type": _error_parts(item.get("error"))[0],
                "error_stage": _error_parts(item.get("error"))[1],
                "retried_at": item.get("retried_at"),
            }
        )
    return rows


def _summary_document(
    *,
    run_id: str,
    provenance: dict[str, Any],
    model: str,
    samples: int,
    n_runs: int,
    overall: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    timeouts: list[dict[str, Any]],
    verifier_reruns: list[dict[str, Any]],
    caveats: list[str],
    harness: dict[str, Any] | None = None,
    unmeasured: list[dict[str, Any]] | None = None,
    retried_attempts: list[dict[str, Any]] | None = None,
    harness_rows: list[dict[str, Any]] | None = None,
    plugin_rows: list[Any] | None = None,
    derivation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """summary.json: the committed Track B shape, plus a RELATIVE pointer to the sibling
    scorecard so a reader of the summary alone can reach the derived facts. The validator
    resolves that pointer; it is never an absolute or gitignored path. derived_from is None for
    a live run and names the method and source of a re-derivation, so the summary alone tells
    the two apart; harness_rows and plugin_rows show a resumed run-id's mix as the scorecard does."""
    return {
        "schema": "pact-bench/track-b-result/1",
        "run_id": run_id,
        "scorecard": "scorecard.json",
        "plugin_version": provenance["plugin_version"],
        "plugin_sha": provenance["plugin_sha"],
        "derived_from": None if derivation is None else {
            "method": derivation.get("method"), "source": derivation.get("source")
        },
        "harness": harness,
        "harness_rows": harness_rows or [],
        "plugin_rows": plugin_rows or [],
        "model": model,
        "samples": samples,
        "n_runs": n_runs,
        "overall": overall,
        "rows": rows,
        "timeouts": timeouts,
        "unmeasured": unmeasured or [],
        "retried_attempts": retried_attempts or [],
        "verifier_reruns": verifier_reruns,
        "caveats": caveats,
    }


def _git_text(*args: str, repo: Path | None = None) -> str | None:
    try:
        return _git(repo or REPO, *args)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None


def _copy_regular(source: Path, target: Path) -> None:
    """Copy a regular, non-symlink file without following a link or blocking on a FIFO."""
    fd = verdict.open_regular(source)
    with os.fdopen(fd, "rb") as src, target.open("xb") as dst:
        shutil.copyfileobj(src, dst)
        times = os.fstat(src.fileno())
    # The index keeps its own mtime: git re-reads an entry whose file is not older than the index
    # (a racily clean entry), and a copy stamped now would hide an edit made in the same second.
    os.utime(target, ns=(times.st_atime_ns, times.st_mtime_ns))


def _status_git_dir(repo: Path, scratch: Path) -> Path:
    """A git dir under scratch for reading repo's status that holds nothing a driver can be
    selected from: HEAD as the commit repo resolves now, a copy of its index (and any split-index
    shared file) and of info/exclude, its objects through an alternates entry, and a config of
    the object format alone. info/attributes, config and modules/ stay behind, so nothing written
    to the live git dir after the copy (an attributes file and the filter it names) is consulted."""
    git_dir, common, head, object_format = _git(
        repo, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir", "HEAD", "--show-object-format"
    ).splitlines()
    target = scratch / "git"
    for directory in ("objects/info", "refs", "info"):
        (target / directory).mkdir(parents=True)
    (target / "HEAD").write_text(head + "\n", encoding="utf-8")
    (target / "objects" / "info" / "alternates").write_text(str(Path(common) / "objects") + "\n", encoding="utf-8")
    version = "0" if object_format == "sha1" else f"1\n[extensions]\n\tobjectformat = {object_format}"
    (target / "config").write_text(f"[core]\n\trepositoryformatversion = {version}\n", encoding="utf-8")
    copies = [(Path(git_dir) / "index", "index"), (Path(common) / "info" / "exclude", "info/exclude")]
    copies += [(path, path.name) for path in Path(git_dir).glob("sharedindex.*")]
    for source, name in copies:
        if os.path.lexists(source):
            _copy_regular(source, target / name)
    return target


def _changed_paths(repo: Path, *pathspec: str) -> list[str] | None:
    """Every tracked-modified, staged or untracked path under pathspec, from
    `git status --porcelain -z`, never stripped: porcelain lines start with a status column
    that may be a space (" M path"), and stripping the output eats it from the first line.
    Read through _status_git_dir. A status recurses into a submodule, whose own git dir (its
    info/attributes and config) no option here reaches, so a gitlink in the index under
    pathspec makes the answer unknown rather than read. None when git cannot be read."""
    try:
        with tempfile.TemporaryDirectory(prefix="track-b-status-") as scratch:
            git_dir = _status_git_dir(repo, Path(scratch))
            env = {**git_env(), "GIT_OPTIONAL_LOCKS": "0"}
            staged = subprocess.run(
                _git_argv(repo, ("ls-files", "--stage", "-z", "--", *pathspec), trusted=True, git_dir=git_dir),
                check=True, capture_output=True, text=True, env=env, timeout=GIT_TIMEOUT,
            ).stdout
            if any(entry.startswith("160000 ") for entry in staged.split("\0")):
                return None
            proc = subprocess.run(
                _git_argv(
                    repo,
                    ("status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *pathspec),
                    trusted=True,
                    git_dir=git_dir,
                ),
                check=True, capture_output=True, text=True, env=env, timeout=GIT_TIMEOUT,
            )
    except (OSError, ValueError, subprocess.SubprocessError):
        # ValueError: a file to copy was not regular, or rev-parse output was not the shape read.
        return None
    paths: list[str] = []
    entries = proc.stdout.split("\0")
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) < 4:
            continue
        paths.append(entry[3:])
        # A rename or copy entry is followed by its source path as a separate field.
        if entry[0] in "RC" or entry[1] in "RC":
            paths.append(entries[index] if index < len(entries) else "")
            index += 1
    return paths


# Every repository path the runner and the verifier import or execute, other than the tasks:
# bench/runner (runner, verdict, reverify) and the external.runner.prepare module track_b
# imports (child environment, memory-file refusals, process groups, temp-root checks).
RUNNER_PATHS = (
    "bench/runner",
    "bench/external/__init__.py",
    "bench/external/runner/__init__.py",
    "bench/external/runner/prepare.py",
)
TASK_PATHS = ("bench/tasks",)


def _under(path: str, roots: tuple[str, ...]) -> bool:
    return any(path == root or path.startswith(root.rstrip("/") + "/") for root in roots)


def _bench_pytest_version(python: Path | None = None) -> str | None:
    """The pytest version of the verifier's interpreter, which the verdict depends on; None
    when that interpreter or its pytest cannot be run."""
    try:
        proc = subprocess.run(
            [str(python or BENCH_PYTHON), "-I", "-c", "import pytest; print(pytest.__version__)"],
            capture_output=True, text=True, timeout=60, env=git_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.strip() or None if proc.returncode == 0 else None


# Where run_matrix keeps the copy of the tasks its jobs run from (inside the run-id directory,
# replaced by each invocation), and reverify the copy of its --tasks-root.
TASKS_SNAPSHOT = ".tasks-snapshot"


def snapshot_tasks(tasks: list[Task], dest: Path) -> list[Task]:
    """Each task's directory copied whole (link targets copied as content, byte caches and dest
    itself skipped) into a fresh dest/<task id>, and the task with its fixture, hidden tests and
    prompt read from the copy, in order. Jobs that run from the copy are graded by the tests as
    they were when it was taken, whatever later happens to the source tree. A task path outside
    its own directory cannot be copied with it and is refused."""
    fresh_dir(dest)

    def skipped(directory: str, names: list[str]) -> list[str]:
        return [name for name in names if name in ("__pycache__",) or name.endswith(".pyc") or Path(directory, name) == dest]

    copies = []
    for task in tasks:
        target = dest / task.id
        shutil.copytree(task.directory, target, ignore=skipped)

        def moved(path: Path) -> Path:
            if path != task.directory and task.directory not in path.parents:
                raise SystemExit(f"{task.id}: {path} is outside the task directory {task.directory}")
            return target / path.relative_to(task.directory)

        copies.append(dataclasses.replace(
            task, directory=target, fixture=moved(task.fixture), hidden_tests=moved(task.hidden_tests), prompt=moved(task.prompt)
        ))
    return copies


def task_tree_digest(root: Path, skip: Path | None = None) -> str:
    """A sha256 over root as snapshot_tasks copies it: links followed as content, __pycache__,
    *.pyc and skip left out, each directory's relative path, and each file's relative path, mode
    and bytes, walked in sorted order. A file is opened non-blocking, so a FIFO is hashed as
    special rather than waited on. The source before and after a copy and the copy itself hash
    equal only when the copy holds what the source held throughout."""
    digest = hashlib.sha256()
    for directory, dirs, names in os.walk(root, followlinks=True):
        dirs[:] = sorted(name for name in dirs if name != "__pycache__" and Path(directory, name) != skip)
        for name in dirs:
            digest.update(b"d\0" + os.fsencode(os.path.relpath(os.path.join(directory, name), root)) + b"\0")
        for name in sorted(
            name for name in names if name != "__pycache__" and not name.endswith(".pyc") and Path(directory, name) != skip
        ):
            full = os.path.join(directory, name)
            digest.update(b"f\0" + os.fsencode(os.path.relpath(full, root)) + b"\0")
            try:
                fd = os.open(full, os.O_RDONLY | os.O_NONBLOCK)
            except OSError as exc:
                digest.update(f"unreadable {exc.errno}\0".encode())
                continue
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    digest.update(f"special {stat.S_IFMT(info.st_mode)}\0".encode())
                    continue
                digest.update(f"{stat.S_IMODE(info.st_mode)}\0".encode())
                while block := os.read(fd, SCAN_CHUNK):
                    digest.update(block)
            finally:
                os.close(fd)
    return digest.hexdigest()


def refuse_changed_snapshot(before: dict[str, str], sources: dict[str, Path], copies: dict[str, Path], skip: Path) -> None:
    """SystemExit naming every task whose source changed between before (hashed ahead of the
    provenance read) and now, or whose copy differs from it: the recorded provenance and the
    copy the jobs would run from could then describe different trees."""
    changed = [
        name for name, digest in sorted(before.items())
        if task_tree_digest(sources[name], skip) != digest or task_tree_digest(copies[name]) != digest
    ]
    if changed:
        raise SystemExit(
            f"bench tasks changed while the provenance was read and the tasks copied: {', '.join(changed)}; "
            "nothing was run from the copy, start again once the tree is still"
        )


def harness_provenance(claude: Path | None = None, repo: Path | None = None) -> dict[str, Any]:
    """The harness revision a run used: repo HEAD, whether the runner's paths (RUNNER_PATHS)
    or bench/tasks differ from it (tracked or untracked), the committed git tree of bench/tasks,
    the git object id of every runner path (runner_objects: a tree for bench/runner, a blob
    for each file), the Claude Code CLI version and the verifier interpreter's pytest version.
    The object ids are what a squash merge keeps: repo_head can stop resolving once a branch is
    squashed, a tree or blob with the same content cannot. None marks a value that could not be
    read, never a guess."""
    root = repo or REPO
    changed = _changed_paths(root, *RUNNER_PATHS, *TASK_PATHS)
    version = None
    binary = claude or CLAUDE
    try:
        proc = subprocess.run(
            [str(binary), "--version"], capture_output=True, text=True, timeout=30, env=git_env()
        )
        if proc.returncode == 0:
            version = proc.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        version = None
    return {
        "repo_head": _git_text("rev-parse", "HEAD", repo=root),
        "runner_dirty": None if changed is None else any(_under(path, RUNNER_PATHS) for path in changed),
        "tasks_dirty": None if changed is None else any(_under(path, TASK_PATHS) for path in changed),
        "tasks_tree": _git_text("rev-parse", "HEAD:bench/tasks", repo=root),
        "runner_objects": {path: _git_text("rev-parse", f"HEAD:{path}", repo=root) for path in RUNNER_PATHS},
        "claude_version": version,
        "bench_pytest_version": _bench_pytest_version(),
    }


PLUGIN_KEYS = ("plugin_version", "plugin_sha", "plugin_tree_sha")


def _rows_plugin(results: list[dict[str, Any]], fallback: dict[str, Any]) -> tuple[dict[str, Any], list[Any]]:
    """(published plugin identity, each distinct per-row record). Rows that record a plugin
    decide it; a mix (including rows that record none beside rows that do) publishes no single
    plugin. Only when no row records one is the caller's identity used (a re-verification of
    rows that predate the field, which checks that identity itself)."""
    seen: list[Any] = []
    for item in results:
        record = item.get("plugin")
        if record not in seen:
            seen.append(record)
    if seen in ([], [None]):
        return fallback, []
    if len(seen) == 1:
        return {key: seen[0].get(key) for key in PLUGIN_KEYS}, seen
    return dict.fromkeys(PLUGIN_KEYS), seen


def _distinct_harness(results: list[dict[str, Any]]) -> list[dict[str, Any] | None]:
    """Each distinct harness record among the rows, so a resumed run-id shows its mix. A row
    that records none is listed as None beside rows that do (as _rows_plugin lists a plugin
    mix), so a population with unrecorded rows never reads as one harness; [] when no row
    records one."""
    seen: list[dict[str, Any] | None] = []
    for item in results:
        record = item.get("harness")
        if record not in seen:
            seen.append(record)
    return [] if seen in ([], [None]) else seen


def _rows_harness(results: list[dict[str, Any]], fallback: dict[str, Any] | None) -> dict[str, Any] | None:
    """The harness to publish, by _rows_plugin's rule: the one record every row carries, None on
    a mix (unrecorded rows beside recorded ones included), and the caller's own only when no row
    records one. A resume that ran nothing new never publishes a harness that produced no row."""
    seen = _distinct_harness(results)
    if not seen:
        return fallback
    return seen[0] if len(seen) == 1 else None


RUN_CAVEATS = [
    "outcome_pass uses hidden tests (pytest exit 0 and a JUnit report with >=1 passed and 0 skipped, "
    "0 xfailed and 0 failed or errored, holding exactly the task's hidden_test_count tests); completed "
    "uses the sentinel",
    "status is timeout-first among judged runs: a run that hit its session cap is a timeout even if "
    "hidden tests passed; a run the verifier never judged is no_verdict or error whatever its cap",
    "n, rates and means cover measured rows only (success, timeout, hidden_fail, exited_incomplete); "
    "error and no_verdict rows are listed under unmeasured and never enter a rate",
    "--retry-errors re-runs error rows only: a no_verdict row (its session finished, every verifier "
    "attempt timed out) is never re-run, because a retry re-runs the session and would re-roll the subject",
    "elapsed_seconds runs from spawn until the session is closed and its processes swept, before "
    "verification: it includes the startup screens, up to 15 s of quiet wait, the Ctrl-C and /exit, "
    "and the post-session process sweep; session_seconds is prompt-to-end-of-wait",
    "mean elapsed and tokens are censored by the session cap, so they are lower bounds for timed-out runs",
    "PACT token counts are summed assistant usage from the child transcript tree, not USD",
    "the verifier shuts out subject pytest config, but imported subject code can still tamper in-process "
    "(patch pytest, or rewrite the JUnit report from an atexit hook), so the verdict is not proof against "
    "a hostile subject",
]


def build_documents(
    results: list[dict[str, Any]],
    *,
    run_id: str,
    provenance: dict[str, Any],
    model: str,
    this_invocation: dict[str, Any],
    harness: dict[str, Any] | None,
    caveats: list[str],
    retried_attempts: list[dict[str, Any]] | None = None,
    derivation: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(scorecard, summary) from result rows: the one producer for a live matrix and for a
    re-verification, so the two cannot aggregate differently. Every field that describes the
    population (samples, tasks, conditions) comes from the rows through population();
    requested is this_invocation, the caller's own request, recorded beside it and never used
    in its place."""
    samples = population(results)["samples"]
    provenance, plugin_rows = _rows_plugin(results, provenance)
    harness = _rows_harness(results, harness)
    agg = aggregate(results)
    timeouts = _timeout_rows(results)
    verifier_reruns = _verifier_reruns(results)
    unmeasured = _unmeasured_rows(results)
    measured = [item for item in results if item.get("status") in MEASURED_STATUSES]
    overall = aggregate_overall(results)
    scorecard: dict[str, Any] = {
        "schema": "pact-bench/track-b-scorecard/1",
        "run_id": run_id,
        **provenance,
        "harness": harness,
        "harness_rows": _distinct_harness(results),
        "plugin_rows": plugin_rows,
        "model": model,
        "samples": samples,
        "n_runs": len(results),
        "n_measured": len(measured),
        "tasks": sorted({item.get("task") for item in results if item.get("task")}),
        "conditions": sorted({item.get("condition") for item in results if item.get("condition")}),
        "requested": this_invocation,
        "session_timeout_seconds": sorted(
            {item["session_timeout_seconds"] for item in measured if item.get("session_timeout_seconds")}
        ),
        "session_timeout_seconds_missing": sum(1 for item in measured if not item.get("session_timeout_seconds")),
        # Read from the rows, never the current constant: a row with no recorded cap is counted.
        "verifier_timeout_seconds": sorted(
            {item["verifier_timeout_seconds"] for item in measured if item.get("verifier_timeout_seconds")}
        ),
        "verifier_timeout_seconds_missing": sum(1 for item in measured if not item.get("verifier_timeout_seconds")),
        "status_counts": dict(Counter(item.get("status") for item in results)),
        "overall": overall,
        "rows": agg["rows"],
        "timeouts": timeouts,
        "unmeasured": unmeasured,
        "retried_attempts": retried_attempts or [],
        "verifier_reruns": verifier_reruns,
        "caveats": caveats,
    }
    if derivation is not None:
        scorecard["derivation"] = derivation
    summary = _summary_document(
        run_id=run_id,
        provenance=provenance,
        model=model,
        samples=samples,
        n_runs=len(results),
        overall=overall,
        rows=agg["rows"],
        timeouts=timeouts,
        verifier_reruns=verifier_reruns,
        caveats=caveats,
        harness=harness,
        unmeasured=unmeasured,
        retried_attempts=retried_attempts,
        harness_rows=scorecard["harness_rows"],
        plugin_rows=plugin_rows,
        derivation=derivation,
    )
    return scorecard, summary


def _checked_temp_root(value: str) -> Path:
    """--temp-root through prepare.check_clean_root: resolved, outside the repository, a
    directory when it exists, and with no Claude Code memory or project-settings file in it or
    its parents (the same refusal native_eval and plugin_eval apply to their temp root). A root
    holding a path-token stop character (a space, ":" or "=", say) is refused too: the isolation
    scan could not see another run's path under it as one token."""
    root = prepare.check_clean_root(Path(value).expanduser())
    if re.search(rb"[" + PATH_TOKEN_STOPS + rb"]", os.fsencode(str(root))):
        raise SystemExit(f"--temp-root {root} holds a character the isolation scan splits paths at; choose a plain path")
    return root


def _check_resume_model(results: list[dict[str, Any]], model: str) -> None:
    """Refuse to append runs with a different model to an existing run-id: the scorecard names
    one model, so a resumed population mixing two would misdescribe its own rows. A row with
    no recorded model predates the field and cannot be checked."""
    for item in results:
        recorded = item.get("model")
        if recorded is not None and recorded != model:
            raise SystemExit(
                f"run-id was produced with model {recorded!r}; refusing to resume with {model!r}"
            )


def _matrix_exit_code(results: list[dict[str, Any]], this_run: list[dict[str, Any]] | None = None) -> int:
    """0 when this invocation produced at least one measured outcome (a timeout, a hidden
    failure and an incomplete exit are measured, so an all-timeout run is a completed run).
    Rows from earlier invocations of a resumed run-id do not count, so a resume whose every new
    job errored exits non-zero. An invocation that ran no job (everything already recorded) is
    judged on the run-id's rows."""
    judged = this_run if this_run else results
    return 0 if any(item.get("status") in MEASURED_STATUSES for item in judged) else 1


# A task id names a directory under bench/tasks, and the runner and reverify build run and
# verify paths from a row's task, condition and sample: each must be one plain path component.
_TASK_ID = taskdef.TASK_ID


def _row_key(item: Any) -> tuple[str, str, int] | None:
    """(task, condition, sample) of a results row, or None when the row lacks one of them or
    one could not be a single path component: a task that is not a plain id, a condition other
    than pact or solo, a sample below 1. Every reader of results rows refuses such a row by
    name before any path is built from it."""
    if not isinstance(item, dict):
        return None
    task, condition, sample = item.get("task"), item.get("condition"), item.get("sample")
    if not isinstance(task, str) or not _TASK_ID.fullmatch(task) or condition not in ("pact", "solo"):
        return None
    try:
        number = int(sample)
    except (TypeError, ValueError):
        return None
    return (task, condition, number) if number >= 1 else None


def population(results: list[dict[str, Any]]) -> dict[str, Any]:
    """What the rows cover, the one source for every scorecard and summary field that
    describes the population: the tasks, the conditions, and samples, the highest sample number
    any row holds (0 for no rows). A resumed or narrowed invocation's own --samples, --tasks and
    --conditions never stand in for these; they are recorded as requested."""
    keys = [key for key in (_row_key(item) for item in results) if key is not None]
    return {
        "tasks": sorted({task for task, _condition, _sample in keys}),
        "conditions": sorted({condition for _task, condition, _sample in keys}),
        "samples": max((sample for _task, _condition, sample in keys), default=0),
    }


def read_result_rows(path: Path, unique: bool = True) -> list[dict[str, Any]]:
    """The rows of a results.jsonl (unique=True) or retried.jsonl (unique=False), or [] when the
    file is absent. Refuses, naming the file and line, a line that is not a JSON object with a
    usable task, condition and sample, and (unique) a key an earlier line already holds: a row
    the reader skipped would be re-run silently, and a duplicate would be counted twice. Only
    a final line with no newline after it (a write cut off by a kill) is skipped, with a note on
    stderr."""
    fd = _open_result_file(path)
    if fd is None:
        return []
    with os.fdopen(fd, "rb") as fh:
        data = fh.read().decode("utf-8")
    lines = data.splitlines()
    rows: list[dict[str, Any]] = []
    seen: dict[tuple[str, str, int], int] = {}
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            if number == len(lines) and not data.endswith("\n"):
                print(f"track-b: {path}:{number}: skipping a final line cut off mid-write", file=sys.stderr)
                continue
            raise SystemExit(f"{path}:{number}: not a JSON row; fix or remove that line before resuming this run-id")
        key = _row_key(item)
        if key is None:
            # A row the resume cannot place would be silently re-run or mixed in; refuse it
            # by name instead of failing on it later with a KeyError.
            raise SystemExit(
                f"{path}:{number}: results row lacks a usable task, condition or sample; "
                "fix or remove that line before resuming this run-id"
            )
        if unique and key in seen:
            raise SystemExit(
                f"{path}:{number}: duplicates the row for {key} at line {seen[key]}; "
                "keep one of them before resuming this run-id"
            )
        seen.setdefault(key, number)
        rows.append(item)
    return rows


def lock_dir(directory: Path, refusal: str) -> int:
    """An exclusive, non-blocking lock on directory/.lock, held (as the returned fd) by the
    caller for as long as it writes there; a second holder stops with refusal."""
    fd = os.open(directory / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise SystemExit(f"{directory}: {refusal}") from None
    return fd


def _lock_run_id(out_dir: Path) -> int:
    """lock_dir for the whole matrix: two invocations on one run-id would schedule the same
    jobs, append duplicate rows and archive each other's sample directories mid-session."""
    return lock_dir(out_dir, "another track_b run holds this run-id; wait for it or pick another --run-id")


def run_matrix(args: argparse.Namespace) -> int:
    # Expanded once, here: every later use (results, run dirs, provenance) reads these, so a
    # "~/x" --out cannot put results.jsonl in one tree and the run directories in another.
    out_root = Path(args.out).expanduser()
    probe = Path(args.probe).expanduser()
    tasks = discover_tasks(TASKS, args.tasks.split(",") if args.tasks else None)
    invalid_tasks = invalid_task_dirs(TASKS)
    # Each condition once, in order: a repeated one would schedule every sample of it twice.
    conditions = list(dict.fromkeys(part.strip() for part in args.conditions.split(",") if part.strip()))
    for condition in conditions:
        if condition not in {"pact", "solo"}:
            raise SystemExit(f"unknown condition: {condition}")
    # Every argument is validated before anything is written: a refused --temp-root must not
    # leave results.jsonl rewritten and retried.jsonl appended for a retry that never runs.
    # check_clean_root also resolves the path: the workspace joins the verifier child's
    # sys.path, where a relative entry would resolve against the child's cwd (wrong tree).
    temp_root = _checked_temp_root(args.temp_root)
    for flag in ("jobs", "samples", "timeout"):
        value = getattr(args, flag)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise SystemExit(f"--{flag} must be a positive integer, got {value!r}")
    # The run-id names the directory every row, lock and archive goes under: one plain component,
    # so "../x" or "a/b" cannot put the run outside --out or split it across directories.
    if args.run_id is not None and not _TASK_ID.fullmatch(args.run_id):
        raise SystemExit(f"--run-id {args.run_id!r} must be one plain path component (letters, digits, '.', '_', '-')")
    run_id = args.run_id or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
    out_dir = out_root / run_id
    # A dry run writes nothing, not even the run-id directory or its lock.
    lock = None
    if not args.dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        lock = _lock_run_id(out_dir)
    try:
        return _run_matrix_locked(args, out_root, out_dir, run_id, probe, tasks, conditions, temp_root, invalid_tasks)
    finally:
        if lock is not None:
            os.close(lock)


def _run_matrix_locked(
    args: argparse.Namespace,
    out_root: Path,
    out_dir: Path,
    run_id: str,
    probe: Path,
    tasks: list[Task],
    conditions: list[str],
    temp_root: Path,
    invalid_tasks: list[str] | None = None,
) -> int:
    """run_matrix after its arguments are checked and (outside a dry run) the run-id is locked."""
    jobs = [
        (task, condition, sample)
        for task in tasks
        for condition in conditions
        for sample in range(1, args.samples + 1)
    ]
    results_path = out_dir / "results.jsonl"
    retried_path = out_dir / "retried.jsonl"
    results = read_result_rows(results_path)
    # Read now, so a bad retried.jsonl line stops the run before anything is written, not after.
    retired_rows = read_result_rows(retried_path, unique=False)
    retired = {attempt_identity(item) for item in retired_rows}
    # A retry cut off after it appended to retried.jsonl but before it rewrote results.jsonl left
    # the retired row in both: finish that retire, so the attempt is recorded once.
    unfinished_retire = [item for item in results if attempt_identity(item) in retired]
    results = [item for item in results if attempt_identity(item) not in retired]
    # A final line cut off mid-write was skipped by the reader; appending after it would glue the
    # next row onto it, so the file is rewritten from the rows read before anything is appended.
    cut_off = _ends_mid_line(results_path) or _ends_mid_line(retried_path)
    existing_keys = {key for key in (_row_key(item) for item in results) if key is not None}
    # A sample an earlier invocation finished but never recorded is recovered from its run.json,
    # never re-run: re-running it would archive a measured attempt and re-roll the subject. A
    # run.json whose attempt a retry already retired is not recovered.
    recovered = recover_finished_rows(out_dir, existing_keys, retired)
    results += recovered
    existing_keys |= {_row_key(item) for item in recovered}
    _check_resume_model(results, args.model)
    retry: set[tuple[str, str, int]] = set()
    replaced_rows: list[dict[str, Any]] = []
    if args.retry_errors:
        # Only a harness error is retryable; a measured outcome (exited_incomplete included)
        # is the subject's result, and re-running it would re-roll the population. Only rows
        # inside this invocation's --tasks/--conditions/--samples are retried: a row outside it
        # would be removed and never re-run.
        selected = {(task.id, condition, sample) for task, condition, sample in jobs}
        retry = {
            key
            for key in existing_keys & selected
            if any(
                item.get("status") in RETRYABLE_STATUSES
                and (item["task"], item["condition"], int(item["sample"])) == key
                for item in results
            )
        }
        if retry:
            replaced_rows = [
                item
                for item in results
                if (item["task"], item["condition"], int(item["sample"])) in retry
            ]
            results = [
                item
                for item in results
                if (item["task"], item["condition"], int(item["sample"])) not in retry
            ]
            existing_keys -= retry
    jobs = [job for job in jobs if (job[0].id, job[1], job[2]) not in existing_keys]
    print(json.dumps({"run_id": run_id, "new_jobs": len(jobs), "already_done": len(existing_keys),
                      "recovered": len(recovered), "tasks": [t.id for t in tasks]}, indent=2), flush=True)
    if args.dry_run:
        return 0
    if retry or recovered or unfinished_retire or cut_off:
        # Written only after the dry-run return: a preview must never edit the retained rows
        # (and must not drop malformed JSONL lines the reader skipped). The replaced rows are
        # recorded in retried.jsonl BEFORE results.jsonl is rewritten, and both writes are atomic
        # replaces, so a kill mid-retry cannot lose the row it was replacing; a kill between the
        # two is finished by the next run (unfinished_retire above). Recovered rows are part of
        # the rewrite (a recovered error row may itself be retried here).
        if replaced_rows or _ends_mid_line(retried_path):
            retried_at = utc_now()
            _replace_jsonl(retried_path, retired_rows + [{**item, "retried_at": retried_at} for item in replaced_rows])
        _replace_jsonl(results_path, results)
    # Every job seeds and verifies from one copy of the tasks taken now, beside the provenance
    # read: an edit to bench/tasks during the matrix never reaches a row that names this tree.
    # Hashed before the read and checked after the copy, so an edit inside that window refuses
    # the run instead of publishing provenance for a tree the copy does not hold.
    snapshot = out_dir / TASKS_SNAPSHOT
    before = {task.id: task_tree_digest(task.directory, snapshot) for task in tasks}
    harness = harness_provenance()
    copies = {task.id: task for task in snapshot_tasks(tasks, snapshot)}
    refuse_changed_snapshot(
        before, {task.id: task.directory for task in tasks}, {name: task.directory for name, task in copies.items()}, snapshot
    )
    jobs = [(copies[task.id], condition, sample) for task, condition, sample in jobs]
    this_run: list[dict[str, Any]] = []
    # The plugin under test, recorded on every row this invocation writes: a later resume may run
    # against a re-prepared probe, and the scorecard must not relabel these rows with it.
    plugin = probe_provenance(probe)
    with open_result_append(out_dir, results_path.name) as fh:

        def record(future: concurrent.futures.Future, task: Task, condition: str, sample: int) -> None:
            """Append one finished job's row to results.jsonl the moment it is known."""
            try:
                result = future.result()
            except Exception as exc:
                # A job that raised may not have closed its venv window; closing is
                # idempotent, and a window left open would be listed as overlapping by
                # every later job.
                _venv_window_close(f"{run_id}/{task.id}/{condition}/sample-{sample}")
                # A crashed job is a harness error, not a measured row: no model is
                # recorded here, and _check_resume_model treats it as unknown and allows
                # the retry (the row is replaced, not mixed into a measured population).
                result = {
                    "task": task.id,
                    "condition": condition,
                    "sample": sample,
                    "status": "error",
                    "error": f"{type(exc).__name__}: {exc}",
                    "harness": harness,
                    # Makes each crashed attempt its own (attempt_identity): a second crash of
                    # one sample with the same message is a new attempt, not the retired one.
                    "recorded_at": utc_now(),
                }
                # Redacted as a setup-error row is: the exception message can carry the token.
                redact_row(result, provider_token(probe))
            result.setdefault("plugin", plugin)
            results.append(result)
            this_run.append(result)
            fh.write(json.dumps(result) + "\n")
            fh.flush()
            print(
                json.dumps(
                    {
                        "done": len(this_run),
                        "total": len(jobs),
                        "task": task.id,
                        "condition": condition,
                        "sample": sample,
                        "status": result.get("status"),
                        "elapsed": result.get("elapsed_seconds"),
                    }
                ),
                flush=True,
            )

        pool = concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs)
        futures = {
            pool.submit(
                run_one,
                task,
                condition,
                sample,
                run_id,
                probe,
                out_root,
                temp_root,
                args.timeout,
                args.model,
                harness,
                plugin,
            ): (task, condition, sample)
            for task, condition, sample in jobs
        }
        recorded: set[concurrent.futures.Future] = set()
        try:
            for future in concurrent.futures.as_completed(futures):
                # Marked first: an interrupt inside record() must not record the row twice; a row
                # it cut off before the write stays in its run.json for the next resume.
                recorded.add(future)
                record(future, *futures[future])
        except BaseException:
            # Interrupted (Ctrl-C, a signal) or failed: no queued job starts, and every job that
            # was already running is waited for and its row recorded before the exit, so no
            # finished session is lost. A second interrupt during that wait leaves those rows in
            # their run.json, which the next resume recovers.
            cancelled = sum(1 for future in futures if future.cancel())
            print(f"track-b: interrupted; {cancelled} queued job(s) cancelled, waiting for running jobs", file=sys.stderr, flush=True)
            for future in concurrent.futures.as_completed([future for future in futures if not future.cancelled()]):
                if future not in recorded:
                    recorded.add(future)
                    record(future, *futures[future])
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
    scorecard, summary = build_documents(
        results,
        run_id=run_id,
        provenance=probe_provenance(probe),
        model=args.model,
        this_invocation={"tasks": [task.id for task in tasks], "conditions": list(conditions), "samples": args.samples,
                         # Task directories whose task.json could not be loaded and were skipped.
                         "invalid_tasks": sorted(invalid_tasks or [])},
        harness=harness,
        caveats=list(RUN_CAVEATS),
        retried_attempts=retried_attempts(retried_path),
    )
    write_result_file(out_dir, "scorecard.json", json.dumps(scorecard, indent=2) + "\n")
    write_result_file(out_dir, "summary.json", json.dumps(summary, indent=2) + "\n")
    print(json.dumps(scorecard["overall"], indent=2), flush=True)
    return _matrix_exit_code(results, this_run)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Track B PACT-vs-solo PTY matrix.")
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--jobs", type=int, default=2, help="concurrent PTY sessions")
    parser.add_argument("--tasks", default=None, help="comma-separated task ids")
    parser.add_argument("--conditions", default="pact,solo")
    parser.add_argument("--timeout", type=int, default=2700)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--probe", default=str(DEFAULT_PROBE))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument(
        "--temp-root",
        default=str(DEFAULT_TEMP_ROOT),
        help="parent of every seeded workspace; must be outside the repository and hold no "
        "Claude Code memory file in it or its parents",
    )
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--retry-errors", action="store_true", help="re-run jobs recorded as errors")
    parser.add_argument("--dry-run", action="store_true")
    # Run artifacts can hold the provider token; create them 0600 under a private umask.
    with prepare.private_umask():
        return run_matrix(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
