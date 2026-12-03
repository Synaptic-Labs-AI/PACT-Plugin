#!/usr/bin/env python3
"""
Location: pact-plugin/hooks/pact_wait.py
Summary: Structural wait mechanism — a deliverable watcher with a
         process-held identity lock, launched by the team-lead as a
         harness-tracked background Bash task
         (`run_in_background: true`) BEFORE ending its turn on a teammate
         deliverable. The watcher polls the task file for the named
         deliverable predicate; its process completion is the wake that
         re-invokes the lead. Deliberately NOT registered in hooks.json:
         it is a plain stdlib CLI, launched solely by the lead's own Bash
         frame (a hook-spawned process is not harness-tracked and wakes
         nothing).
Used by: the lead's arm command (supplied ready-to-run by
         hooks/task_lifecycle_gate.py PostToolUse branch and the
         hooks/wait_filler_gate.py tier-3 outlet); hooks/shared/wait_target.py
         (predicate registry + one-pass evaluation); tests/test_pact_wait.py.

Exit contract (loud by design; the watch outcomes are 0, 3 and 4 — 2 and 1
belong to argument parsing and crashes):
    0  FIRED — the deliverable is present (checked before the first sleep,
       so a duplicate watcher armed after delivery fast-exits here)
    3  EXPIRED — the watch RAN to completion and the deadline passed with
       the deliverable absent
    4  TERMINAL — the watch cannot do its job at all: an unknown
       predicate, an unusable team/task target, a live duplicate, an absent
       blocked or reachability-unknown HANDOFF, or a task file that is absent,
       unreadable or unparseable on two consecutive reads
    2  usage error — missing/invalid CLI arguments (argparse; caller bug,
       surfaces before any watching starts)
    1  unexpected runtime error — an uncaught exception escapes with its
       traceback (a crash must never masquerade as EXPIRED)

Stdout on FIRED and stderr on EXPIRED/TERMINAL carry the predicate, task id
and team name so the background-completion notification answers "what woke
me" without re-deriving it. A stable empty lock file is reused by the existing
filler-state TTL reaper; lock existence is not liveness. The held flock is the
only exclusion authority and is released on every return or exception.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import stat
import sys
import time

from contextlib import ExitStack

from shared import state_file, wait_target
from shared.paths import get_claude_config_dir
from shared.task_utils import sanitize_task_id, task_dir_for

# Poll cadence. The bounded internal poll is the ONE permitted sleep loop in
# the wait discipline: it runs inside this subprocess, invisible to the
# harness and to the lead's own flow.
POLL_INTERVAL_SECONDS = 5.0

# A task file that is absent, unreadable or unparseable on this many
# CONSECUTIVE polls is broken, not mid-rewrite: a rewrite finishes in
# milliseconds, so a bad read that persists to the next poll is a broken
# precondition and exits TERMINAL instead of burning the deadline toward a
# misleading EXPIRED. One bad read alone is tolerated.
MAX_CONSECUTIVE_BAD_READS = 2

# The deadline ceiling (24 h). A larger deadline is a usage error: the
# expiry leg of the wake contract must fire within a working session.
MAX_DEADLINE_SECONDS = 86400.0

# Outcomes that cannot change between polls: TERMINAL on the first read.
_FIXED_FAILURES = (
    wait_target.EVAL_UNKNOWN_PREDICATE,
    wait_target.EVAL_TARGET_INVALID,
    wait_target.EVAL_TARGET_BLOCKED,
    wait_target.EVAL_TARGET_REACHABILITY_UNKNOWN,
)
# Outcomes a concurrent rewrite can produce for one read: TERMINAL only
# when they persist for MAX_CONSECUTIVE_BAD_READS consecutive reads.
_TRANSIENT_FAILURES = (
    wait_target.EVAL_TARGET_MISSING,
    wait_target.EVAL_TARGET_UNREADABLE,
    wait_target.EVAL_TARGET_CORRUPT,
)

EXIT_FIRED = 0
EXIT_EXPIRED = 3
EXIT_TERMINAL = 4


def _positive_float(text: str) -> float:
    """argparse type for the deadline. Rejects non-numbers, any value
    <= 0, any value above MAX_DEADLINE_SECONDS, and any non-finite value as
    usage errors (exit 2). Non-finite is load-bearing: `nan` fails every remaining <= 0
    comparison and `inf` never runs out, so either arms a watcher that can
    never emit EXPIRED — the deadline leg of the wake contract would die."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError(f"must be finite, got {text!r}")
    if value <= 0:
        raise argparse.ArgumentTypeError(f"must be > 0, got {text!r}")
    if value > MAX_DEADLINE_SECONDS:
        raise argparse.ArgumentTypeError(
            f"must be <= {MAX_DEADLINE_SECONDS:g}, got {text!r}"
        )
    return value


def _build_parser() -> argparse.ArgumentParser:
    """The arm-command argument surface: --team/--task/--predicate/--deadline,
    all required. --tasks-base-dir is a testing seam mirroring the
    tasks_base_dir override idiom of the shared readers."""
    script = str(__file__)
    examples = (
        "Examples:\n"
        f'  python3 "{script}" --team my-team --task 12 --predicate handoff --deadline 900\n'
        f'  python3 "{script}" --team my-team --task 12 --predicate teachback_submit --deadline 600'
    )
    parser = argparse.ArgumentParser(
        prog="pact_wait.py",
        description="Watch a task file for a deliverable; exit 0 when it "
        "arrives, 3 on deadline expiry, 4 when the watch cannot run.",
        epilog=examples,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--team", required=True, help="team name (tasks/{team}/ store)")
    parser.add_argument("--task", required=True, help="task id to watch")
    parser.add_argument(
        "--predicate",
        required=True,
        help=f"deliverable predicate; one of: {', '.join(sorted(wait_target.PREDICATES))}",
    )
    parser.add_argument(
        "--deadline",
        required=True,
        type=_positive_float,
        help="maximum seconds to wait (REQUIRED, nonzero)",
    )
    parser.add_argument(
        "--tasks-base-dir",
        default=None,
        help=argparse.SUPPRESS,
    )
    return parser


def _team_directory_identity(team_name: str, tasks_base_dir: str | None) -> list:
    """Identify the real store, keeping unstatable paths conservatively apart."""
    team_dir = task_dir_for(team_name, tasks_base_dir=tasks_base_dir)
    if team_dir is not None:
        try:
            info = team_dir.stat()
            if stat.S_ISDIR(info.st_mode):
                return ["inode", info.st_dev, info.st_ino]
        except OSError:
            pass
        return ["path", os.path.abspath(team_dir)]
    return ["invalid", team_name]


def _lock_path_for_identity(identity: list, task_id: str, predicate_name: str):
    serialized = json.dumps(
        [identity, sanitize_task_id(task_id), predicate_name],
        separators=(",", ":"),
    )
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return get_claude_config_dir() / "pact-filler-state" / f"wait-{digest}.lock"


def _watcher_lock_path(
    team_name: str,
    task_id: str,
    predicate_name: str,
    tasks_base_dir: str | None = None,
):
    """The stable-path lock, which survives directory rename and recreation."""
    team_dir = task_dir_for(team_name, tasks_base_dir=tasks_base_dir)
    identity = (
        ["path", os.path.realpath(team_dir)]
        if team_dir is not None
        else ["invalid", team_name]
    )
    return _lock_path_for_identity(identity, task_id, predicate_name)


def _watcher_inode_lock_path(
    team_name: str,
    task_id: str,
    predicate_name: str,
    tasks_base_dir: str | None = None,
):
    """The actual-directory lock, which merges aliases of one directory."""
    return _lock_path_for_identity(
        _team_directory_identity(team_name, tasks_base_dir), task_id, predicate_name
    )


def _watcher_lock_paths(
    team_name: str,
    task_id: str,
    predicate_name: str,
    tasks_base_dir: str | None = None,
) -> list:
    """Ordered unique locks for stable-path and actual-directory identity."""
    return list(dict.fromkeys((
        _watcher_lock_path(team_name, task_id, predicate_name, tasks_base_dir),
        _watcher_inode_lock_path(team_name, task_id, predicate_name, tasks_base_dir),
    )))


def _reachability_details(
    team_name: str, task_id: str, tasks_base_dir: str | None
) -> str:
    """Read the latest blocker state only to explain a terminal outcome."""
    evaluation = wait_target.reachability_for_target(
        team_name, task_id, tasks_base_dir=tasks_base_dir
    )
    if evaluation is None:
        return "latest_target=unreadable"
    return (
        f"open_ids={list(evaluation.open_ids)}; "
        f"unknown_ids={list(evaluation.unknown_ids)}"
    )


def _poll_deliverable(
    team_name: str,
    task_id: str,
    predicate_name: str,
    tasks_base_dir: str | None,
    poll_interval: float,
    deadline_at: float,
    deadline: float,
) -> int:
    bad_streak = 0
    while True:
        outcome = wait_target.evaluate_target(
            team_name, task_id, predicate_name, tasks_base_dir=tasks_base_dir
        )
        if outcome == wait_target.EVAL_PRESENT:
            print(
                f"pact-wait FIRED: predicate '{predicate_name}' satisfied "
                f"for task {task_id} (team {team_name})"
            )
            return EXIT_FIRED
        if outcome in _FIXED_FAILURES:
            detail = ""
            if outcome in (
                wait_target.EVAL_TARGET_BLOCKED,
                wait_target.EVAL_TARGET_REACHABILITY_UNKNOWN,
            ):
                detail = "; " + _reachability_details(
                    team_name, task_id, tasks_base_dir
                )
            print(
                f"pact-wait TERMINAL: cannot watch task {task_id} "
                f"(team {team_name}, predicate '{predicate_name}'): {outcome}"
                f"{detail}",
                file=sys.stderr,
            )
            return EXIT_TERMINAL
        if outcome in _TRANSIENT_FAILURES:
            bad_streak += 1
            if bad_streak >= MAX_CONSECUTIVE_BAD_READS:
                print(
                    f"pact-wait TERMINAL: cannot watch task {task_id} "
                    f"(team {team_name}, predicate '{predicate_name}'): "
                    f"{outcome} on {bad_streak} consecutive reads — "
                    "broken, not mid-rewrite",
                    file=sys.stderr,
                )
                return EXIT_TERMINAL
        else:
            bad_streak = 0
        remaining = deadline_at - time.monotonic()
        if remaining <= 0:
            print(
                f"pact-wait EXPIRED: deadline {deadline}s reached with the "
                f"deliverable absent (predicate '{predicate_name}', "
                f"task {task_id}, team {team_name}) — re-arm the watcher "
                "to keep waiting, or escalate if the teammate has stalled",
                file=sys.stderr,
            )
            return EXIT_EXPIRED
        time.sleep(min(poll_interval, remaining))


def wait_for_deliverable(
    team_name: str,
    task_id: str,
    predicate_name: str,
    deadline: float,
    tasks_base_dir: str | None = None,
    poll_interval: float = POLL_INTERVAL_SECONDS,
) -> int:
    """Hold the target identity while polling it, rejecting live duplicates."""
    deadline_at = time.monotonic() + deadline
    sanitized = sanitize_task_id(task_id) if isinstance(task_id, str) else ""
    valid_shape = (
        predicate_name in wait_target.PREDICATES
        and bool(sanitized)
        and task_dir_for(team_name, tasks_base_dir=tasks_base_dir) is not None
    )
    if not valid_shape:
        return _poll_deliverable(
            team_name, task_id, predicate_name, tasks_base_dir,
            poll_interval, deadline_at, deadline,
        )
    paths = _watcher_lock_paths(
        team_name, task_id, predicate_name, tasks_base_dir=tasks_base_dir
    )
    try:
        with ExitStack() as stack:
            for path in paths:
                stack.enter_context(
                    state_file.hold_lock_nonblocking(path, get_claude_config_dir())
                )
            return _poll_deliverable(
                team_name, task_id, predicate_name, tasks_base_dir,
                poll_interval, deadline_at, deadline,
            )
    except state_file.AlreadyLocked:
        covered = wait_target.covered_revision_for_target(
            team_name, task_id, predicate_name, tasks_base_dir=tasks_base_dir
        )
        covered_text = "unknown" if covered is None else str(covered)
        print(
            f"pact-wait DUPLICATE: task {sanitized} (raw team {team_name}, "
            f"predicate '{predicate_name}', covered_revision={covered_text}) "
            "already has a live watcher; no polling started and its deadline "
            "is unchanged",
            file=sys.stderr,
        )
        return EXIT_TERMINAL


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint. Returns the exit code per the module exit contract;
    unexpected exceptions propagate (traceback + exit 1, deliberately
    uncaught)."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.task == wait_target.TASK_ID_PLACEHOLDER:
        parser.error(
            f"--task is still the placeholder {wait_target.TASK_ID_PLACEHOLDER}: "
            "substitute the id of the task you are waiting on"
        )
    return wait_for_deliverable(
        args.team,
        args.task,
        args.predicate,
        args.deadline,
        tasks_base_dir=args.tasks_base_dir,
    )


if __name__ == "__main__":
    sys.exit(main())
