#!/usr/bin/env python3
"""Track B PTY runner and scorecard.

WHAT THIS OWNS
  - Seed a fixture into a fresh workspace OUTSIDE the repository (under a temp
    root) and git-init it under a fixed pact-bench identity with global/system
    git config, hooks and gpg signing neutralised.
  - Drive an interactive PTY session for the PACT or solo condition and detect
    completion with an absolute sentinel file.
  - Run the task's hidden tests after the agent exits, under an allowlisted
    environment with a runner-owned pytest config, and score a pass only from a
    JUnit report with at least one passed and no skipped tests.
  - Write per-run run.json, a scorecard.json and a summary.json.

ISOLATION (see README for what is NOT isolated)
  The agent child and the verifier child get only PATH/LANG/TERM/LC_* from the
  host; CLAUDE.md discovery is disabled in the agent child so no operator,
  project or ancestor memory reaches the measured agent. Git always runs with
  every GIT_* variable stripped. The verifier's pytest imports subject code
  in-process, so a hostile subject can still tamper with the verdict from
  inside its own import; that residual is documented, not closed.

USED BY
  bench/tests/test_track_b.py and the bench-harness CI job; its scorecard and
  summary shapes are consumed by the committed Track B results.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
from collections import Counter
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "bench"
sys.path.insert(0, str(BENCH))
from external.runner import prepare

TASKS = BENCH / "tasks"
DEFAULT_PROBE = BENCH / ".runs" / "external" / "probe"
DEFAULT_OUT = BENCH / ".runs" / "track-b"
BENCH_PYTHON = BENCH / ".venv" / "bin" / "python"
CLAUDE = Path.home() / ".local" / "bin" / "claude"
MODEL = "deepseek-flash[1m]"
VERIFIER_TIMEOUT = 300
# The workspace is appended only AFTER pytest is imported. `-P` keeps the cwd off sys.path
# while modules resolve, so a subject-authored pytest.py or pytest/ package cannot shadow the
# installed pytest; append (not insert) so the workspace can never shadow an importable module.
VERIFIER_BOOTSTRAP = (
    "import sys, pytest; sys.path.append(sys.argv[1]); raise SystemExit(pytest.main(sys.argv[2:]))"
)


def verifier_command(
    python: Path | str,
    workspace: Path,
    ini: Path,
    hidden: Path,
    report: Path | None = None,
) -> list[str]:
    """The verifier's pytest argv. bench/tasks/validate.py imports THIS function, so
    validation exercises the exact production invocation and the two cannot drift; a copied
    argv would go stale the moment this module changes."""
    command = [
        str(python),
        "-P",
        "-c",
        VERIFIER_BOOTSTRAP,
        str(workspace),
        "-q",
        "-p",
        "no:randomly",
        "-p",
        "no:cacheprovider",
        "-o",
        "addopts=",
        "-c",
        str(ini),
        f"--confcutdir={hidden}",
    ]
    if report is not None:
        command.append(f"--junitxml={report}")
    command.append(str(hidden))
    return command
# Workspaces live outside the repository so no repo/operator .claude/CLAUDE.md is an ancestor.
DEFAULT_TEMP_ROOT = prepare.DEFAULT_TEMP_ROOT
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
GIT = ["git", "-c", "core.hooksPath=/dev/null", "-c", f"core.excludesFile={os.devnull}"]


@dataclass(frozen=True)
class Task:
    id: str
    directory: Path
    fixture: Path
    hidden_tests: Path
    prompt: Path
    timeout_seconds: int


class TaskDefinitionError(Exception):
    """task.json could not be read, parsed, or indexed by its required fields."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_task(directory: Path) -> Task:
    try:
        meta = json.loads((directory / "task.json").read_text(encoding="utf-8"))
        return Task(
            id=str(meta["id"]),
            directory=directory,
            fixture=directory / str(meta["fixture"]),
            hidden_tests=directory / str(meta["hidden_tests"]),
            prompt=directory / str(meta["prompt"]),
            timeout_seconds=int(meta["timeout_seconds"]),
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
        wanted = set(only)
        tasks = [task for task in tasks if task.id in wanted]
    if not tasks:
        raise SystemExit("no tasks selected")
    return tasks


def _git_env() -> dict[str, str]:
    """The host environment minus every GIT_* key, global/system git config neutralised, and
    the fixed pact-bench identity. Deliberately not prepare._git: that raises SystemExit,
    which would escape run_one's and run_matrix's `except Exception` handlers."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(SEED_IDENTITY, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return env


def _git(work: Path, *args: str) -> str:
    proc = subprocess.run(
        [*GIT, "-C", str(work), *args],
        check=True,
        capture_output=True,
        text=True,
        env=_git_env(),
    )
    return proc.stdout.strip()


def make_workspace(run_dir: Path, temp_root: Path) -> Path:
    """A fresh workspace under temp_root, refusing one with a Claude Code memory or project
    settings file in it or any parent (the delivery path for operator memory is an ancestor
    .claude/CLAUDE.md, proved in the runner probe)."""
    temp_root.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix=f"pact-track-b-{run_dir.name}-", dir=str(temp_root)))
    found = prepare.memory_files_above(workspace)
    if found:
        shutil.rmtree(workspace, ignore_errors=True)
        raise RuntimeError(f"workspace {workspace} has Claude Code memory or project settings above it: {found}")
    return workspace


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
    env = _git_env()
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "--no-gpg-sign", "-m", "seed")):
        subprocess.run([*GIT, *args], cwd=workspace, env=env, check=True)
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


def build_config(probe: Path, run_dir: Path, workspace: Path) -> Path:
    config_dir = run_dir / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    source = json.loads((probe / "config" / "settings.json").read_text(encoding="utf-8"))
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
    state.update(
        {
            "hasCompletedOnboarding": True,
            "hasSeenTasksHint": True,
            "lastOnboardingVersion": "2.1.332",
            "theme": "dark",
            "numStartups": 2,
        }
    )
    state.setdefault("projects", {})[str(workspace)] = {
        "hasTrustDialogAccepted": True,
        "allowedTools": [],
        "mcpServers": {},
    }
    (config_dir / ".claude.json").write_text(json.dumps(state), encoding="utf-8")
    home = run_dir / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / ".claude.json").write_text(json.dumps(state), encoding="utf-8")
    return config_dir


def build_env(probe: Path, run_dir: Path) -> dict[str, str]:
    manifest = json.loads((probe / "manifest.json").read_text(encoding="utf-8"))
    settings = json.loads((probe / "config" / "settings.json").read_text(encoding="utf-8"))
    env = prepare.build_child_env(
        dict(settings.get("env") or {}),
        run_dir,
        Path(manifest["provider"]["token_file"]),
        str(manifest["provider"]["base_url"]),
    )
    env["CLAUDE_CONFIG_DIR"] = str(run_dir / "config")
    # Stop CLAUDE.md discovery entirely: the measured agent must see the task prompt, not the
    # operator's memory (an ancestor .claude/CLAUDE.md is one delivery route; probe in README).
    env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"
    # A fixed identity, so the agent's commits are never the operator's and need no setup step.
    env.update(SEED_IDENTITY)
    return env


def _transcript_root(config_dir: Path) -> Path:
    """The child's own transcript tree; config/projects when present, else the config dir.
    Never the workspace: JSONL data the subject writes must not count as harness evidence."""
    projects = config_dir / "projects"
    return projects if projects.is_dir() else config_dir


def parse_journal(config_dir: Path) -> dict[str, Any]:
    """Merge EVERY session journal under the child's config tree. Reading one file by mtime
    undercounts when in-process teammates write their own journals."""
    files = sorted(config_dir.rglob("session-journal.jsonl"))
    rows: list[dict[str, Any]] = []
    for path in files:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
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
    files = list(_transcript_root(config_dir).rglob("subagents/*.jsonl"))
    tools: set[str] = set()
    task_tools: set[str] = set()
    for path in files:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("type") != "assistant":
                continue
            for block in (row.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name = str(block.get("name") or "")
                    tools.add(name)
                    if name in {"TaskCreate", "TaskGet", "TaskList", "TaskUpdate"}:
                        task_tools.add(name)
    return {"files": len(files), "tools": sorted(tools), "task_tools": sorted(task_tools)}


def parse_tokens(config_dir: Path) -> int:
    total = 0
    for path in _transcript_root(config_dir).rglob("*.jsonl"):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            usage = ((row.get("message") or {}).get("usage")) if row.get("type") == "assistant" else None
            if isinstance(usage, dict):
                total += sum(
                    int(usage.get(key) or 0)
                    for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
                )
    return total


def _verifier_env(run_dir: Path) -> dict[str, str]:
    """An allowlist, not a copy: the verifier imports subject-written code, so host secrets,
    PYTEST_ADDOPTS, PYTHONPATH and GIT_DIR must not reach it. HOME and TMPDIR are scratch."""
    home = run_dir / "verifier-home"
    tmp = run_dir / "verifier-tmp"
    for path in (home, tmp):
        path.mkdir(parents=True, exist_ok=True)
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
    )
    return env


def _verifier_dir(run_dir: Path) -> Path:
    """run_dir/verifier, refusing a symlink planted at that path: the harness writes the ini
    and the JUnit report through it, so a link would redirect both writes elsewhere."""
    verify = run_dir / "verifier"
    if verify.is_symlink():
        raise RuntimeError(f"refusing a symlinked verifier directory: {verify}")
    verify.mkdir(parents=True, exist_ok=True)
    return verify


def _write_verifier_ini(run_dir: Path) -> Path:
    """The runner's own pytest ini. With -c pointing here, the workspace's pytest.ini,
    pyproject and tox.ini are never read; -o addopts= on the command line is the second gate."""
    ini = _verifier_dir(run_dir) / "pytest.ini"
    ini.write_text("[pytest]\naddopts =\n", encoding="utf-8")
    return ini


def _junit_report_has_dtd(raw: bytes) -> bool:
    """True when the report declares a DTD or an entity. Checked on DECODED text, not raw
    bytes: expat decodes UTF-16/32, where the ASCII marker is not contiguous in the bytes
    (measured: a UTF-16 payload with an internal entity expands under ElementTree)."""
    candidates = [raw.decode("utf-8", errors="ignore")]
    for encoding in ("utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be"):
        candidates.append(raw.decode(encoding, errors="ignore"))
    return any(
        "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper() for text in candidates
    )


def _junit_counts(report: Path) -> dict[str, int]:
    """Per-testcase outcomes, mirroring bench/tasks/validate.py: an xfail is not a skip.
    A missing report counts as nothing having run, so it can never pass the gate. The report
    is read once, here, and refused before parsing when it carries a DTD or entity: the
    subject can write this path (filesystem isolation is out of scope) and ElementTree's
    parser expands internal entities, so a crafted report could otherwise be a DoS vector."""
    counts = {"passed": 0, "failed": 0, "skipped": 0, "xfailed": 0}
    if not report.is_file():
        return counts
    raw = report.read_bytes()
    if _junit_report_has_dtd(raw):
        return counts
    for case in ET.fromstring(raw).iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            counts["failed"] += 1
        elif (skip := case.find("skipped")) is not None:
            counts["xfailed" if skip.get("type") == "pytest.xfail" else "skipped"] += 1
        else:
            counts["passed"] += 1
    return counts


def run_hidden_tests(task: Task, workspace: Path, run_dir: Path, attempts: int = 2) -> dict[str, Any]:
    """Run the task's hidden tests against the subject's workspace.

    Pass requires rc == 0 AND a JUnit report with at least one passed and no skipped test:
    collect-only (`--collect-only`, an empty suite) and skip-all runs cannot score a pass.
    Only a verifier timeout is retried, and every attempt keeps its own rc and output tail.
    """
    hidden = workspace / "hidden_tests"
    if hidden.exists():
        shutil.rmtree(hidden)
    shutil.copytree(task.hidden_tests, hidden)
    env = _verifier_env(run_dir)
    ini = _write_verifier_ini(run_dir)
    records: list[dict[str, Any]] = []
    try:
        for attempt in range(1, attempts + 1):
            # Re-checked per attempt: the directory must not have been swapped for a link.
            report = _verifier_dir(run_dir) / f"junit-attempt-{attempt}.xml"
            report.unlink(missing_ok=True)
            started = time.time()
            command = verifier_command(BENCH_PYTHON, workspace, ini, hidden, report)
            try:
                proc = prepare.run_process_group(
                    command,
                    VERIFIER_TIMEOUT,
                    cwd=str(workspace),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            except subprocess.TimeoutExpired as exc:
                records.append(
                    {
                        "attempt": attempt,
                        "rc": None,
                        "passed": False,
                        "timed_out": True,
                        "elapsed_seconds": round(time.time() - started, 1),
                        "counts": _junit_counts(report),
                        "output_tail": ((exc.stdout or "") + (exc.stderr or ""))[-2000:]
                        or f"verifier timeout after {VERIFIER_TIMEOUT}s",
                    }
                )
                continue
            counts = _junit_counts(report)
            passed = proc.returncode == 0 and counts["passed"] >= 1 and counts["skipped"] == 0
            records.append(
                {
                    "attempt": attempt,
                    "rc": proc.returncode,
                    "passed": passed,
                    "timed_out": False,
                    "elapsed_seconds": round(time.time() - started, 1),
                    "counts": counts,
                    "report": str(report),
                    "output_tail": (proc.stdout + proc.stderr)[-2000:],
                }
            )
            # A completed attempt ends the loop whether it passed or not: only the timeout
            # path above retries. A skip-all rc 0 or a refused report is the subject's result,
            # and retrying it would add a verifier_reruns record with no timeout to explain.
            break
    finally:
        shutil.rmtree(hidden, ignore_errors=True)
    last = records[-1]
    return {
        "rc": last["rc"],
        "passed": any(record["passed"] for record in records),
        "attempts": len(records),
        "timed_out": any(record["timed_out"] for record in records),
        "counts": last["counts"],
        "attempt_records": records,
        "output_tail": last["output_tail"],
    }


def _kill_session(pid: int) -> None:
    """SIGKILL the PTY child's whole session group, so a daemon a subject started cannot
    outlive the run. ptyprocess makes the child a session leader (os.setsid in _fork_pty),
    so its pid is the group id; a group that is already empty is simply gone."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _finalise_completion(sentinel: Path, seen_in_loop: bool, deadline: float) -> tuple[bool, bool]:
    """(completed, timed_out). The sentinel is re-read once after the wait loop, because a
    DONE written between the last poll and the deadline (or just before the child exits) would
    otherwise be recorded as incomplete."""
    completed = seen_in_loop or sentinel.is_file()
    return completed, (not completed and time.time() >= deadline)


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
) -> dict[str, Any]:
    run_dir = (out_root / run_id / task.id / condition / f"sample-{sample}").resolve()
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    workspace = make_workspace(run_dir, temp_root)
    seed_workspace(task.fixture, workspace)
    build_config(probe, run_dir, workspace)
    sentinel = run_dir / "DONE"
    sentinel.unlink(missing_ok=True)
    prompt = build_prompt(task, sentinel)
    env = build_env(probe, run_dir)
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
    if condition == "pact":
        args += ["--plugin-dir", str(probe / "pact-plugin"), "--agent", "PACT:pact-orchestrator"]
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
        "tokens": 0,
        "commit": None,
        "branch": None,
    }
    started = time.time()
    child = None
    log = log_path.open("w", encoding="utf-8")
    try:
        # pexpect is imported here, its only user, so the module and its pure functions run in
        # a pexpect-free interpreter (the advisory CI job runs the tests with no new dependency).
        import pexpect

        child = pexpect.spawn(
            args[0],
            args[1:],
            cwd=str(workspace),
            env=env,
            encoding="utf-8",
            codec_errors="replace",
            dimensions=(48, 140),
            timeout=60,
        )
        child.logfile = log
        screens = ["WARNING", "continue", "folder", "effort"]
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
        deadline = time.time() + session_timeout
        tail = ""
        last_approval = 0.0
        while time.time() < deadline:
            if sentinel.is_file():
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
            time.sleep(2)
        completed, timed_out = _finalise_completion(sentinel, result["sentinel"], deadline)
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
        log.close()
        result["elapsed_seconds"] = round(time.time() - started, 1)
        try:
            result["branch"] = _git(workspace, "branch", "--show-current")
            result["commit"] = _git(workspace, "rev-parse", "HEAD")
        except Exception:
            pass
        try:
            result["hidden"] = run_hidden_tests(task, workspace, run_dir)
        except Exception as exc:
            result["hidden"] = {"rc": None, "passed": False, "output_tail": f"{type(exc).__name__}: {exc}"}
        config_dir = run_dir / "config"
        try:
            result["journal"] = parse_journal(config_dir)
            result["subagents"] = parse_subagents(config_dir)
            result["tokens"] = parse_tokens(config_dir)
        except Exception as exc:
            result["error"] = (result["error"] or "") + f"; evidence: {type(exc).__name__}: {exc}"
        result["outcome_pass"] = bool(result["hidden"] and result["hidden"].get("passed"))
        result["completed"] = bool(result["sentinel"])
        # Timeout-first: a deadline run that hidden-passed is still a timeout, and every reader
        # reads the one key result["timed_out"].
        result["status"] = (
            "timeout"
            if result["timed_out"]
            else "success"
            if result["outcome_pass"]
            else "hidden_fail"
            if result["sentinel"]
            else "error"
        )
        (run_dir / "run.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def _summary_row(task: str, condition: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    outcome_passes = sum(
        1 for item in items if item.get("outcome_pass", item.get("status") == "success")
    )
    completed = sum(
        1 for item in items if item.get("completed", item.get("status") == "success")
    )
    timeouts = sum(1 for item in items if item.get("timed_out"))
    elapsed = [item.get("elapsed_seconds") or 0 for item in items]
    tokens = [item.get("tokens") or 0 for item in items]
    return {
        "task": task,
        "condition": condition,
        "n": len(items),
        "outcome_passes": outcome_passes,
        "outcome_pass_rate": outcome_passes / len(items),
        "completed": completed,
        "completion_rate": completed / len(items),
        "timeouts": timeouts,
        # Both caps that produced these rows, so a "1,800 s cap" claim is evidence. A row with
        # no recorded cap (a legacy row in a resumed run-id) is counted, not silently dropped.
        "session_timeout_seconds": sorted(
            {item["session_timeout_seconds"] for item in items if item.get("session_timeout_seconds")}
        ),
        "session_timeout_seconds_missing": sum(
            1 for item in items if not item.get("session_timeout_seconds")
        ),
        "verifier_timeout_seconds": sorted(
            {item.get("verifier_timeout_seconds", VERIFIER_TIMEOUT) for item in items}
        ),
        "mean_elapsed_seconds": sum(elapsed) / len(elapsed),
        "mean_tokens": sum(tokens) / len(tokens),
        "handoffs_mean": sum((item.get("journal") or {}).get("handoffs") or 0 for item in items) / len(items),
        "task_tools": sorted(
            {tuple((item.get("subagents") or {}).get("task_tools") or []) for item in items}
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


def _probe_provenance(probe: Path) -> dict[str, Any]:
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


def _pytest_summary_line(tail: str | None) -> str | None:
    """The last pytest summary-looking line of an output tail, for the rerun's one-line record."""
    for line in reversed((tail or "").splitlines()):
        if "passed" in line or "failed" in line or "error" in line:
            return line.strip()
    return None


def _verifier_reruns(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One record per run whose verifier ran more than once. Keeps the committed first_rc/rerun
    shape AND every attempt's own rc, counts and output tail, so an absorbed timeout cannot vanish."""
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
                "attempts": records,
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
        if item.get("timed_out")
    ]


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
) -> dict[str, Any]:
    """summary.json: the committed Track B shape, plus a RELATIVE pointer to the sibling
    scorecard so a reader of the summary alone can reach the derived facts. The validator
    resolves that pointer; it is never an absolute or gitignored path."""
    return {
        "schema": "pact-bench/track-b-result/1",
        "run_id": run_id,
        "scorecard": "scorecard.json",
        "plugin_version": provenance["plugin_version"],
        "plugin_sha": provenance["plugin_sha"],
        "model": model,
        "samples": samples,
        "n_runs": n_runs,
        "overall": overall,
        "rows": rows,
        "timeouts": timeouts,
        "verifier_reruns": verifier_reruns,
        "caveats": caveats,
    }


def _checked_temp_root(value: str) -> Path:
    """--temp-root through prepare.check_clean_root: resolved, outside the repository, a
    directory when it exists, and with no Claude Code memory or project-settings file in it or
    its parents (the same refusal native_eval and plugin_eval apply to their temp root)."""
    return prepare.check_clean_root(Path(value).expanduser())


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


MEASURED_STATUSES = {"success", "timeout", "hidden_fail"}


def _matrix_exit_code(results: list[dict[str, Any]]) -> int:
    """0 when at least one measured outcome exists. A timeout and a hidden failure are
    measured outcomes; only a matrix with nothing but harness errors (or no rows at all)
    exits non-zero, so an all-timeout run is a completed run."""
    return 0 if any(item.get("status") in MEASURED_STATUSES for item in results) else 1


def run_matrix(args: argparse.Namespace) -> int:
    tasks = discover_tasks(TASKS, args.tasks.split(",") if args.tasks else None)
    conditions = [part.strip() for part in args.conditions.split(",") if part.strip()]
    for condition in conditions:
        if condition not in {"pact", "solo"}:
            raise SystemExit(f"unknown condition: {condition}")
    run_id = args.run_id or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
    out_dir = Path(args.out).expanduser() / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    jobs = [
        (task, condition, sample)
        for task in tasks
        for condition in conditions
        for sample in range(1, args.samples + 1)
    ]
    results_path = out_dir / "results.jsonl"
    results: list[dict[str, Any]] = []
    existing_keys: set[tuple[str, str, int]] = set()
    if results_path.is_file():
        for line in results_path.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            results.append(item)
            existing_keys.add((item["task"], item["condition"], int(item["sample"])))
    _check_resume_model(results, args.model)
    retry: set[tuple[str, str, int]] = set()
    if args.retry_errors:
        retry = {
            key
            for key in existing_keys
            if any(
                item.get("status") == "error"
                and (item["task"], item["condition"], int(item["sample"])) == key
                for item in results
            )
        }
        if retry:
            results = [
                item
                for item in results
                if (item["task"], item["condition"], int(item["sample"])) not in retry
            ]
            existing_keys -= retry
    jobs = [job for job in jobs if (job[0].id, job[1], job[2]) not in existing_keys]
    print(json.dumps({"run_id": run_id, "new_jobs": len(jobs), "already_done": len(existing_keys), "tasks": [t.id for t in tasks]}, indent=2), flush=True)
    if args.dry_run:
        return 0
    if retry:
        # Written only after the dry-run return: a preview must never edit the retained rows
        # (and must not drop malformed JSONL lines the reader skipped).
        results_path.write_text(
            "".join(json.dumps(item) + "\n" for item in results), encoding="utf-8"
        )
    # check_clean_root also resolves the path: the workspace joins the verifier child's
    # sys.path, where a relative entry would resolve against the child's cwd (wrong tree).
    temp_root = _checked_temp_root(args.temp_root)
    with results_path.open("a", encoding="utf-8") as fh:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = {
                pool.submit(
                    run_one,
                    task,
                    condition,
                    sample,
                    run_id,
                    Path(args.probe),
                    Path(args.out),
                    temp_root,
                    args.timeout,
                    args.model,
                ): (task, condition, sample)
                for task, condition, sample in jobs
            }
            for future in concurrent.futures.as_completed(futures):
                task, condition, sample = futures[future]
                try:
                    result = future.result()
                except Exception as exc:
                    # A crashed job is a harness error, not a measured row: no model is
                    # recorded here, and _check_resume_model treats it as unknown and allows
                    # the retry (the row is replaced, not mixed into a measured population).
                    result = {
                        "task": task.id,
                        "condition": condition,
                        "sample": sample,
                        "status": "error",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                results.append(result)
                fh.write(json.dumps(result) + "\n")
                fh.flush()
                print(
                    json.dumps(
                        {
                            "done": len(results),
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
    agg = aggregate(results)
    provenance = _probe_provenance(Path(args.probe))
    timeouts = _timeout_rows(results)
    verifier_reruns = _verifier_reruns(results)
    caveats = [
        "outcome_pass uses hidden tests (JUnit: >=1 passed and 0 skipped); completed uses the sentinel",
        "status is timeout-first: a run that hit its session cap is a timeout even if hidden tests passed",
        "mean elapsed and tokens are censored by the session cap, so they are lower bounds for timed-out runs",
        "PACT token counts are summed assistant usage from the child transcript tree, not USD",
        "the verifier shuts out subject pytest config, but imported subject code can still tamper in-process",
    ]
    scorecard = {
        "schema": "pact-bench/track-b-scorecard/1",
        "run_id": run_id,
        **provenance,
        "model": args.model,
        "samples": args.samples,
        "n_runs": len(results),
        "tasks": sorted({item.get("task") for item in results if item.get("task")}),
        "conditions": sorted({item.get("condition") for item in results if item.get("condition")}),
        "requested": {
            "samples": args.samples,
            "tasks": [task.id for task in tasks],
            "conditions": conditions,
        },
        "session_timeout_seconds": sorted(
            {item["session_timeout_seconds"] for item in results if item.get("session_timeout_seconds")}
        ),
        # Rows in this run-id whose cap was not recorded (legacy rows after a resume).
        "session_timeout_seconds_missing": sum(
            1 for item in results if not item.get("session_timeout_seconds")
        ),
        "verifier_timeout_seconds": VERIFIER_TIMEOUT,
        "status_counts": dict(Counter(item.get("status") for item in results)),
        "overall": aggregate_overall(results),
        "rows": agg["rows"],
        "timeouts": timeouts,
        "verifier_reruns": verifier_reruns,
        "caveats": caveats,
    }
    summary = _summary_document(
        run_id=run_id,
        provenance=provenance,
        model=args.model,
        samples=args.samples,
        n_runs=len(results),
        overall=scorecard["overall"],
        rows=scorecard["rows"],
        timeouts=timeouts,
        verifier_reruns=verifier_reruns,
        caveats=caveats,
    )
    (out_dir / "scorecard.json").write_text(json.dumps(scorecard, indent=2) + "\n", encoding="utf-8")
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(scorecard["overall"], indent=2), flush=True)
    return _matrix_exit_code(results)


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
