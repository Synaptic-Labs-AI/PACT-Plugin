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

Exit contract (loud by design; the watch outcomes are 0, 3, 4 and 5 — 2
and 1 belong to argument parsing and crashes):
    0  FIRED — the deliverable is present (checked before the first sleep,
       so a watcher armed after delivery fast-exits here, and before the
       DUPLICATE answer, so a re-arm on a delivered target exits 0 even
       while another watcher still holds it)
    3  EXPIRED — the watch RAN to completion and the deadline passed with
       the deliverable absent
    4  TERMINAL — the watch cannot do its job at all: an unknown
       predicate, an unusable team/task target, an absent
       blocked or reachability-unknown HANDOFF, or a task file that is absent,
       unreadable or unparseable on two consecutive reads. A blocked or
       reachability-unknown HANDOFF (a blocker that is open, or whose
       record cannot be read) is tolerated for one read, like the task
       file itself: a blocker's completion may still be landing on disk
       when the watcher is armed. Blocked reads are counted on their own:
       a bad read followed by one blocked read does not end the watch
    5  DUPLICATE — a live watcher from the same launching session already
       holds the target; no polling started and the holder is untouched
    2  usage error — missing/invalid CLI arguments (argparse; caller bug,
       surfaces before any watching starts)
    1  unexpected runtime error — an uncaught exception escapes with its
       traceback (a crash must never masquerade as EXPIRED)

Stdout on FIRED and stderr on EXPIRED/TERMINAL carry the predicate, task id
and team name so the background-completion notification answers "what woke
me" without re-deriving it.

Duplicate exclusion is the flock held on each lock file for the life of the
watch, released on every return or exception. The lock file's content (the
holder's pid and the UTC time it took the lock) is written for the DUPLICATE
diagnostic, and the launching session id, which the filler gate reads to tell
whether this session has a watcher running; it decides no exclusion, and lock
existence is not liveness. A lock file is named
wait-<session>-<digest>.lock (wait-<digest>.lock with no usable session id),
and the watcher removes it on exit while still holding it; an arm that opened
the old file re-opens the name. A lock
found held is tried once more after a 0.2 s pause before the arm is refused,
so the reaper's momentary hold on a stale lock file is not read as a watcher;
a true duplicate is refused 0.2 s later than it otherwise would be. A lock
file left behind (a killed watcher) is removed by the filler-state TTL reaper
once it is unheld and its recorded deadline has passed, or it is a day old. Exclusion is auxiliary to the wait: when a lock file cannot be created
or opened, the watcher says so on stderr and polls without it.

Exclusion is per launching session: the lock keys include the session id and
process id the harness puts in the environment of every command a session
runs, so two sessions watching one target each run their own watcher and each
gets its own wake, while one session arming the same watch twice is refused.
With neither variable set the keys carry no launcher and any second watcher
is refused. A session and the in-process agents it runs share one
environment, hence one key: a DUPLICATE does not say which of them armed the
running watcher, so its line gives a reader who did not arm it a command
that returns when that watcher exits or its deadline passes, to run as its
own background wait before re-arming.

What the two locks cover, for one launcher: a second watcher for the same task
and predicate armed through the same team-directory path, including after that directory
was deleted and recreated; and one armed through another name that resolves
to the same directory at that moment. Not covered: a team name that is a
symlink retargeted to a different directory while a watch runs (neither key
matches, so a second watcher starts), and a directory renamed while a watch
runs and then armed under its new name (the directory key still matches, so
that arm is refused although the first watcher now reads the old path).
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import hashlib
import json
import math
import os
import re
import signal
import stat
import sys
import time

from contextlib import ExitStack, contextmanager, suppress

from shared import state_file, wait_target
from shared.paths import get_claude_config_dir
from shared.task_utils import sanitize_task_id, task_dir_for

# Poll cadence. The bounded internal poll is the ONE permitted sleep loop in
# the wait discipline: it runs inside this subprocess, invisible to the
# harness and to the lead's own flow.
POLL_INTERVAL_SECONDS = 5.0

# A task file that is absent, unreadable or unparseable on this many
# CONSECUTIVE polls is persistent, not mid-rewrite: a rewrite finishes in
# milliseconds, so a bad read that persists to the next poll is a broken
# precondition and exits TERMINAL instead of burning the deadline toward a
# misleading EXPIRED. One bad read alone is tolerated. An open blocker is
# counted the same way but on its own: only consecutive blocked reads end
# the watch as blocked.
MAX_CONSECUTIVE_BAD_READS = 2

# The deadline ceiling (24 h). A larger deadline is a usage error: the
# expiry leg of the wake contract must fire within a working session.
MAX_DEADLINE_SECONDS = 86400.0

# Outcomes that cannot change between polls: TERMINAL on the first read.
_FIXED_FAILURES = (
    wait_target.EVAL_UNKNOWN_PREDICATE,
    wait_target.EVAL_TARGET_INVALID,
)
# Outcomes a concurrent rewrite can produce for one read: TERMINAL only
# when they persist for MAX_CONSECUTIVE_BAD_READS consecutive reads. A
# blocker record caught mid-rewrite reads as reachability-unknown exactly as
# the task file caught mid-rewrite reads as corrupt.
_TRANSIENT_FAILURES = (
    wait_target.EVAL_TARGET_MISSING,
    wait_target.EVAL_TARGET_UNREADABLE,
    wait_target.EVAL_TARGET_CORRUPT,
    wait_target.EVAL_TARGET_REACHABILITY_UNKNOWN,
)

# A lock found held is tried once more after this pause before the arm is
# refused as a duplicate. The session-end reaper holds a stale lock file's
# flock for the instant it takes to unlink it; a watcher holds its lock for
# the whole watch, so it is still there after the pause and the reaper is not.
_CONTENDED_RETRY_PAUSE_SECONDS = 0.2

# A holder wait takes the lock shared for a moment when the watcher it waited
# on exits, and several released together can each still hold it one pause
# later. No watcher holds its lock shared, so a lock held only shared is
# retried up to this many pauses before the arm is refused.
_SHARED_HOLDER_PAUSE_LIMIT = 10

# A lock taken on a file whose name was removed or re-created between the open
# and the lock is dropped and taken again, after this pause, up to this many
# attempts in all. Every watcher removes its lock name on exit, so a name can
# change under an arm; a name that changes on every attempt is being taken by
# other watchers, and the arm is refused as a duplicate, never run unprotected.
_REPLACED_ATTEMPT_LIMIT = 5
_REPLACED_RETRY_PAUSE_SECONDS = 0.05

# Bound on the holder record read back for the DUPLICATE diagnostic.
_HOLDER_RECORD_MAX_BYTES = 256
_HOLDER_TIME_SHAPE = re.compile(r"[0-9T:.+-]{1,40}\Z")
# The launching session id the holder record carries, when it has this shape.
_HOLDER_SESSION = re.compile(r"[A-Za-z0-9_-]{1,64}")

EXIT_FIRED = 0
EXIT_EXPIRED = 3
EXIT_TERMINAL = 4
EXIT_DUPLICATE = 5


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
        "arrives, 3 on deadline expiry, 4 when the watch cannot run, 5 when "
        "a live watcher already holds the target (DUPLICATE).",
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


# Environment variables the harness gives every command an agent session
# runs: the session's id and the pid of its process. Together they name the
# session whose turn a watcher's exit starts.
_LAUNCHER_ENV = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_PID")


def _launcher_identity() -> list | None:
    """The session that launched this watcher, or None when the environment
    names none. Two sessions watching one target each need their own wake,
    so each gets its own lock key; one session re-arming keeps one key."""
    values = [os.environ.get(name, "").strip() for name in _LAUNCHER_ENV]
    return values if any(values) else None


def _launch_session() -> str:
    """The launching session id when it can sit in a file name, else ""."""
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "").strip()
    return session if _HOLDER_SESSION.fullmatch(session) else ""


def _lock_path_for_identity(identity: list, task_id: str, predicate_name: str):
    """wait-<session>-<digest>.lock, or wait-<digest>.lock when no usable
    session id is set. The digest already keys on the launcher, so the name
    prefix changes no exclusion; it lets the filler gate open only its own
    session's locks."""
    key = [identity, sanitize_task_id(task_id), predicate_name]
    launcher = _launcher_identity()
    if launcher is not None:
        key.append(launcher)
    serialized = json.dumps(key, separators=(",", ":"))
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    session = _launch_session()
    name = f"wait-{session}-{digest}.lock" if session else f"wait-{digest}.lock"
    return get_claude_config_dir() / "pact-filler-state" / name


def _watcher_lock_path(
    team_name: str,
    task_id: str,
    predicate_name: str,
    tasks_base_dir: str | None = None,
):
    """The path-keyed lock: the same team-directory path keeps one key when
    the directory there is deleted and recreated. A symlinked name keys on
    its current target, so retargeting the link changes the key."""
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
    """The directory-keyed lock: every name that reaches one directory at
    arm time shares a key. The key follows the directory, not the name, so
    it stays with a directory that is later renamed."""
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


def _reachability_details(evaluation, task_id) -> str:
    """The blocker state the deciding read saw, for a terminal outcome. A
    task that lists itself as a blocker is still reported blocked, and the
    line says so: no other task's completion clears that entry."""
    details = (
        f"open_ids={list(evaluation.open_ids)}; "
        f"unknown_ids={list(evaluation.unknown_ids)}"
    )
    if task_id in evaluation.open_ids:
        details += (
            f"; task {task_id} lists itself in blockedBy, which no other task's "
            "completion clears and TaskUpdate cannot remove — create a "
            "replacement task with the correct blockers and delete this one"
        )
    return details


def _fired(team_name: str, task_id: str, predicate_name: str) -> int:
    print(
        f"pact-wait FIRED: predicate '{predicate_name}' satisfied "
        f"for task {task_id} (team {team_name})"
    )
    return EXIT_FIRED


def _poll_deliverable(
    team_name: str,
    task_id: str,
    predicate_name: str,
    tasks_base_dir: str | None,
    poll_interval: float,
    deadline_at: float,
    deadline: float,
) -> int:
    # Consecutive reads of one kind: bad reads, or blocked reads. A read of
    # the other kind, or a good one, starts the count again.
    streak: list = []
    streak_kind = None
    while True:
        seen: dict = {}
        outcome = wait_target.evaluate_target(
            team_name, task_id, predicate_name,
            tasks_base_dir=tasks_base_dir, seen=seen,
        )
        if outcome == wait_target.EVAL_PRESENT:
            return _fired(team_name, task_id, predicate_name)
        if outcome in _FIXED_FAILURES:
            print(
                f"pact-wait TERMINAL: cannot watch task {task_id} "
                f"(team {team_name}, predicate '{predicate_name}'): {outcome}",
                file=sys.stderr,
            )
            return EXIT_TERMINAL
        kind = (
            "blocked" if outcome == wait_target.EVAL_TARGET_BLOCKED
            else "bad" if outcome in _TRANSIENT_FAILURES
            else None
        )
        if kind != streak_kind:
            streak, streak_kind = [], kind
        if kind is not None:
            streak.append(outcome)
            if len(streak) >= MAX_CONSECUTIVE_BAD_READS:
                detail = ""
                if "reachability" in seen:
                    detail = "; " + _reachability_details(
                        seen["reachability"], task_id
                    )
                # Name each read when they differ, so the line states what
                # was read.
                read = outcome if len(set(streak)) == 1 else " then ".join(streak)
                print(
                    f"pact-wait TERMINAL: cannot watch task {task_id} "
                    f"(team {team_name}, predicate '{predicate_name}'): "
                    f"{read} on {len(streak)} consecutive reads — "
                    f"persistent, not mid-rewrite{detail}",
                    file=sys.stderr,
                )
                return EXIT_TERMINAL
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


def _names_locked_file(lock_fd: int, path) -> bool:
    """True iff `path` still names the regular file `lock_fd` holds. False
    when the name was unlinked or re-created after the open: a lock on a
    file no later opener can reach excludes nobody."""
    try:
        held = os.fstat(lock_fd)
        named = os.stat(path, follow_symlinks=False)
    except OSError:
        return False
    return stat.S_ISREG(named.st_mode) and (held.st_dev, held.st_ino) == (
        named.st_dev,
        named.st_ino,
    )


def _unlink_if_named(lock_fd: int, path) -> None:
    """Remove path while lock_fd still holds the file it names. flock is
    advisory: no process that follows the lock protocol (pact_wait and the
    session-end cleanup) names a new file there while the lock is held, so
    the check and the unlink cannot race one of them; any error leaves the
    file for the reaper."""
    with suppress(OSError):
        if _names_locked_file(lock_fd, path):
            os.unlink(path)


def _record_holder(lock_fd: int, until: float | None = None) -> None:
    """Write this process's pid, the UTC time it took the lock and, when
    given, the epoch second its watch ends (`until`) into the lock file,
    replacing any earlier holder's record. The write also renews
    the file's mtime, so the age the TTL reaper reads counts from the last
    acquisition. Diagnostic only: a failed write leaves the held lock, the
    only exclusion authority, untouched."""
    fields = {
        "pid": os.getpid(),
        "locked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(
            timespec="seconds"
        ),
    }
    if until is not None:
        fields["until"] = math.ceil(until)
    session = _launch_session()
    if session:
        fields["session"] = session
    record = json.dumps(fields).encode("ascii")
    # New bytes first, then the cut: a concurrent reader never sees an empty file.
    with suppress(OSError):
        os.pwrite(lock_fd, record, 0)
        os.ftruncate(lock_fd, len(record))


def _holder_record(path) -> dict:
    """The holder record in a lock file, or {} when it cannot be read as a
    JSON object. Bytes after the first object are ignored: they are the tail
    of a longer earlier record, left until the new holder cuts the file."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            text = os.read(fd, _HOLDER_RECORD_MAX_BYTES).decode("utf-8")
        finally:
            os.close(fd)
        record = json.JSONDecoder().raw_decode(text)[0]
    except (OSError, ValueError, RecursionError):
        return {}
    return record if isinstance(record, dict) else {}


def _holder_text(path) -> str:
    """The holder record of a lock another process holds, for the DUPLICATE
    line. Only an integer pid and a timestamp-shaped string are echoed;
    anything else reads as unknown."""
    record = _holder_record(path)
    pid = record.get("pid")
    locked_at = record.get("locked_at")
    if (
        not isinstance(pid, int)
        or isinstance(pid, bool)
        or not isinstance(locked_at, str)
        or not _HOLDER_TIME_SHAPE.match(locked_at)
    ):
        return "holder unknown"
    return f"holder pid {pid}, lock taken {locked_at}"


def _holder_wait_seconds(path) -> int:
    """The bound of the holder wait a DUPLICATE line prints: the seconds
    left of the holder's watch, from its record, at least 1; the longest
    deadline a watch may have when the record gives no end."""
    until = _holder_record(path).get("until")
    if not isinstance(until, int) or isinstance(until, bool):
        return wait_target.HOLDER_WAIT_MAX_SECONDS
    left = math.ceil(until - time.time())
    return min(max(left, 1), wait_target.HOLDER_WAIT_MAX_SECONDS)


def _held_exclusively(path) -> bool:
    """True unless a shared lock on `path` can be taken right now, which
    shows that nothing holds it exclusively: its holders are holder waits,
    not a watcher. A file that cannot be opened reads as held exclusively."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


def _take_watcher_lock(path, root, until: float | None = None) -> ExitStack:
    """Take one watcher lock and return the stack that releases it. `until`
    is the epoch time the watch ends, written to the holder record.

    A lock found held is tried again after _CONTENDED_RETRY_PAUSE_SECONDS:
    once when it is held exclusively (a watcher, or the reaper for an
    instant), and up to _SHARED_HOLDER_PAUSE_LIMIT times when it is held
    only shared (holder waits letting go). state_file.AlreadyLocked is
    raised when it is still held after that. A lock taken on a file whose
    name was unlinked or re-created between the open and the lock is dropped
    and the open repeated after _REPLACED_RETRY_PAUSE_SECONDS; when that
    happens on all _REPLACED_ATTEMPT_LIMIT attempts, AlreadyLocked is raised,
    so the arm is refused as a duplicate rather than run unprotected."""
    exclusive_pauses = shared_pauses = replaced = 0
    while True:
        held = ExitStack()
        try:
            lock_fd = held.enter_context(
                state_file.hold_lock_nonblocking(path, root)
            )
            if _names_locked_file(lock_fd, path):
                # Runs before the lock's own release (LIFO): the name goes
                # while the lock is still held, so expired locks do not pile
                # up, and an arm that opened this inode first re-opens.
                # Registered before the record is written: a stop during the
                # write must remove the file too.
                held.callback(_unlink_if_named, lock_fd, path)
                _record_holder(lock_fd, until)
                return held
        except state_file.AlreadyLocked:
            if _held_exclusively(path):
                if exclusive_pauses >= 1:
                    raise
                exclusive_pauses += 1
            else:
                if shared_pauses >= _SHARED_HOLDER_PAUSE_LIMIT:
                    raise
                shared_pauses += 1
            time.sleep(_CONTENDED_RETRY_PAUSE_SECONDS)
            continue
        except BaseException:
            held.close()
            raise
        held.close()
        replaced += 1
        if replaced >= _REPLACED_ATTEMPT_LIMIT:
            raise state_file.AlreadyLocked(
                f"watcher lock {path} was replaced on each of {replaced} "
                "attempts to take it"
            )
        time.sleep(_REPLACED_RETRY_PAUSE_SECONDS)


@contextmanager
def _hold_watcher_lock(path, root, until: float | None = None):
    """Hold one watcher lock for the life of the watch, yielding `path`.
    Raises as _take_watcher_lock does, before the body runs."""
    with _take_watcher_lock(path, root, until):
        yield path


def _protection_left(held: list) -> str:
    """What still refuses a duplicate when a lock fault stopped the locks
    from being taken in full. Locks are taken path lock first, so a held
    lock is the path lock."""
    if not held:
        return "WITHOUT duplicate protection"
    return (
        "with duplicate protection by path only: a second watcher on this "
        "team directory's real path is still refused, one that reaches the "
        "same directory under another path (after a rename, for example) "
        "is not"
    )


def wait_for_deliverable(
    team_name: str,
    task_id: str,
    predicate_name: str,
    deadline: float,
    tasks_base_dir: str | None = None,
    poll_interval: float = POLL_INTERVAL_SECONDS,
) -> int:
    """Hold the target identity while polling it, rejecting live duplicates.
    A lock that cannot be created or opened costs duplicate protection, never
    the wait: the fault is reported once on stderr and polling proceeds."""
    deadline_at = time.monotonic() + deadline
    until = time.time() + deadline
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
    # A SIGTERM waits while locks are taken and while they are released: one
    # that lands between a lock file's creation and the point where `stack` owns
    # it, or before its removal, would leave the file behind. `ending` closes
    # first and blocks the signal; the first callback of `stack` runs last and
    # restores the mask, so a stop that waited still exits 143. A second stack,
    # because a signal that lands before `ending` blocks still unwinds `stack`.
    with ExitStack() as stack, ExitStack() as ending:
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, ())
        stack.callback(signal.pthread_sigmask, signal.SIG_SETMASK, mask)
        ending.callback(signal.pthread_sigmask, signal.SIG_BLOCK, {signal.SIGTERM})
        path = None
        held: list = []
        try:
            signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
            try:
                root = get_claude_config_dir()
                for path in _watcher_lock_paths(
                    team_name, task_id, predicate_name, tasks_base_dir=tasks_base_dir
                ):
                    stack.enter_context(_hold_watcher_lock(path, root, until))
                    held.append(path)
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        # AlreadyLocked is itself an OSError: it must be matched first.
        except state_file.AlreadyLocked:
            if wait_target.evaluate_target(
                team_name, task_id, predicate_name, tasks_base_dir=tasks_base_dir
            ) == wait_target.EVAL_PRESENT:
                return _fired(team_name, task_id, predicate_name)
            covered = wait_target.covered_revision_for_target(
                team_name, task_id, predicate_name, tasks_base_dir=tasks_base_dir
            )
            covered_text = "unknown" if covered is None else str(covered)
            try:
                holder_wait = wait_target.holder_wait_command(
                    path, _holder_wait_seconds(path)
                )
            except ValueError:
                holder_wait = None
            if holder_wait is None:
                what_to_do = (
                    f"No holder-wait command could be built for lock {str(path)!r}. "
                    "An in-process teammate SETs intentional_wait with "
                    "expected_resolver naming the lead, tells the team-lead by "
                    "SendMessage that the target is already watched, and ends "
                    "its turn. A lead or a separate-process teammate re-arms "
                    "once that watcher has ended."
                )
            else:
                what_to_do = (
                    "An in-process teammate does not run "
                    "the command below: it SETs intentional_wait with "
                    "expected_resolver naming the lead, tells the team-lead by "
                    "SendMessage that the target is already watched, and ends "
                    "its turn. A lead or a separate-process teammate runs the "
                    "command below as one tracked background task (it returns "
                    "when that watcher exits or its deadline passes), ends its "
                    "turn, and re-arms when it completes:\n"
                    f"{holder_wait}"
                )
            print(
                f"pact-wait DUPLICATE: task {sanitized} (raw team {team_name}, "
                f"predicate '{predicate_name}', covered_revision={covered_text}) "
                f"is already watched by another process ({_holder_text(path)}); "
                "no polling started here and that watcher's deadline is "
                "unchanged. Its exit notifies only the agent that armed it: "
                "if you armed it, do not arm another; if you did not, its "
                f"exit will not wake you. {what_to_do}",
                file=sys.stderr,
            )
            return EXIT_DUPLICATE
        except (OSError, RuntimeError) as fault:
            print(
                f"pact-wait LOCK UNAVAILABLE: watching task {sanitized} "
                f"(raw team {team_name}, predicate '{predicate_name}') "
                f"{_protection_left(held)} — {type(fault).__name__}: {fault}",
                file=sys.stderr,
            )
        return _poll_deliverable(
            team_name, task_id, predicate_name, tasks_base_dir,
            poll_interval, deadline_at, deadline,
        )


def _stop_on_sigterm(signum, _frame):
    """A stopped watcher unwinds like a finished one, so its ExitStack still
    removes the lock files it holds. A second SIGTERM is ignored, so it
    cannot interrupt that cleanup."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit(128 + signum)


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
    signal.signal(signal.SIGTERM, _stop_on_sigterm)
    return wait_for_deliverable(
        args.team,
        args.task,
        args.predicate,
        args.deadline,
        tasks_base_dir=args.tasks_base_dir,
    )


if __name__ == "__main__":
    sys.exit(main())
