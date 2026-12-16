"""
Location: pact-plugin/hooks/shared/wait_target.py
Summary: Deliverable predicate registry for the structural wait mechanism.
         ONE evaluation pass of a watched task file, classified into an
         outcome the caller maps onto its exit contract. The registry is the
         keying seam: changing WHAT counts as "the deliverable arrived" is a
         predicate name in the caller's command text, never schema or output
         surgery.
Used by: hooks/pact_wait.py (the watcher CLI: registry lookup + poll loop),
         hooks/task_lifecycle_gate.py and hooks/wait_filler_gate.py (emit
         the arm command through arm_command), shared/turn_end_gate.py
         (classifies a running watcher through is_wait_watcher_command),
         tests/test_pact_wait.py, tests/test_structural_wait_matrix.py.

Contract: pure functions; never raise. Every filesystem error path resolves
to an explicit outcome constant — the caller decides loudness, not this
module. Target containment is delegated to the shared task_utils seam
(``task_dir_for``): the team name is validated and joined AS GIVEN with the
symlink-escape anchor, never re-implemented here.

Public surface:
- EVAL_* outcome constants — one evaluation pass, mutually exclusive:
    EVAL_PRESENT            deliverable present (predicate satisfied)
    EVAL_NOT_PRESENT        task file parsed, predicate not satisfied
    EVAL_TARGET_INVALID     team name or task id unusable (no file to watch)
    EVAL_TARGET_MISSING     task file absent
    EVAL_TARGET_UNREADABLE  task file exists but cannot be read (OSError)
    EVAL_TARGET_CORRUPT     task file read but not a JSON object
    EVAL_TARGET_BLOCKED     absent HANDOFF with confirmed-open blockers
    EVAL_TARGET_REACHABILITY_UNKNOWN  absent HANDOFF with unreadable blockers
                            (each is one read; the CLI ends the watch when
                            either persists to the second)
    EVAL_UNKNOWN_PREDICATE  predicate_name not in PREDICATES
- handoff_present(task) — `handoff` predicate: metadata.handoff with a
  non-empty `produced` string, or a list holding one, not the one a
  handoff_rejection rejected.
- teachback_submit_present(task) — `teachback_submit` predicate, not the
  one a teachback_rejection rejected.
- PREDICATES — name -> predicate mapping (the registry).
- revision_number(value) — the ONE parser of a revision number; the
  lifecycle gate's revision advisories read through it.
- covered_revision(task, predicate_name) and covered_revision_for_target(...)
  — the revision currently awaited, for duplicate diagnostics only.
- evaluate_target(team_name, task_id, predicate_name, tasks_base_dir=None,
  seen=None) — ONE pass: resolve, read, parse, evaluate.
- WATCHER_PATH, TASK_ID_PLACEHOLDER, arm_command(...) —
  the ONE builder of the watcher arm command every emitter uses.
- is_wait_watcher_command(command) — the ONE classifier of a running
  watcher's command text; it accepts every form arm_command emits.
- holder_wait_command(lock_path, seconds), is_holder_wait_command(command) — the
  builder and the classifier of the command a DUPLICATE line gives a reader
  who did not arm the running watcher.
- wait_identity(input_data) — the ONE source of an arm command's store
  team (and the membership team and member name beside it).
"""

from __future__ import annotations

import json
import os
import re
import shlex
from typing import Any, Callable, NamedTuple

from shared.task_utils import (
    TASK_FILE_MAX_BYTES,
    open_blocker_ids,
    read_regular_file,
    sanitize_task_id,
    task_dir_for,
)
from shared.paths import get_claude_config_dir


# Outcome constants (plain strings, not an Enum, matching the house style of
# intentional_wait's vocabulary constants). How the CLI treats them: PRESENT
# fires and NOT_PRESENT keeps polling; MISSING, UNREADABLE, CORRUPT and
# REACHABILITY_UNKNOWN are tolerated for one read (a rewrite in flight) and
# end the watch on the second consecutive one of them; BLOCKED is tolerated
# for one read (a blocker's completion in flight) and ends the watch on the
# second consecutive BLOCKED read, counted apart from the others; INVALID
# and UNKNOWN_PREDICATE end it at once.
EVAL_PRESENT = "present"
EVAL_NOT_PRESENT = "not_present"
EVAL_TARGET_INVALID = "target_invalid"
EVAL_TARGET_MISSING = "target_missing"
EVAL_TARGET_UNREADABLE = "target_unreadable"
EVAL_TARGET_CORRUPT = "target_corrupt"
EVAL_TARGET_BLOCKED = "target_blocked"
EVAL_TARGET_REACHABILITY_UNKNOWN = "target_reachability_unknown"
EVAL_UNKNOWN_PREDICATE = "unknown_predicate"


def revision_number(value: Any) -> int:
    """A revision number as the rejection protocol writes it: a positive int
    (bool excluded). Anything else counts as 1, the first submission."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    return 1


def covered_revision(task: dict, predicate_name: str) -> int:
    """Revision the dynamic predicate currently awaits, for diagnostics."""
    metadata = task.get("metadata") if isinstance(task, dict) else None
    metadata = metadata if isinstance(metadata, dict) else {}
    current = revision_number(metadata.get("revision_number"))
    rejection_key = {
        "handoff": "handoff_rejection",
        "teachback_submit": "teachback_rejection",
    }.get(predicate_name)
    rejection = metadata.get(rejection_key) if rejection_key else None
    if isinstance(rejection, dict):
        return max(current, revision_number(rejection.get("revision_number")) + 1)
    return current


def _read_target_for_diagnostic(
    team_name: str, task_id: str, tasks_base_dir: str | None
) -> dict | None:
    """Read the raw target used by evaluate_target, without folded siblings."""
    team_dir = task_dir_for(team_name, tasks_base_dir=tasks_base_dir)
    sanitized = sanitize_task_id(task_id) if isinstance(task_id, str) else ""
    if team_dir is None or not sanitized:
        return None
    path = team_dir / f"{sanitized}.json"
    try:
        if not path.exists():
            return None
        raw = read_regular_file(
            path, team_dir.parent, max_bytes=TASK_FILE_MAX_BYTES
        )
        task = json.loads(raw) if raw is not None else None
    except (OSError, ValueError, RecursionError):
        return None
    return task if isinstance(task, dict) else None


def covered_revision_for_target(
    team_name: str,
    task_id: str,
    predicate_name: str,
    tasks_base_dir: str | None = None,
) -> int | None:
    """Current covered revision from the raw store, or None when unreadable."""
    task = _read_target_for_diagnostic(team_name, task_id, tasks_base_dir)
    return covered_revision(task, predicate_name) if task is not None else None


def _awaiting_revision(metadata: dict[str, Any], rejection_key: str) -> bool:
    """True while the deliverable on disk is the one the lead REJECTED.

    The rejection record stays on disk after the teammate re-submits, so
    presence of the deliverable alone cannot tell a revision from the
    rejected original. The rejection carries the revision it rejected
    (`revision_number`, 1 on the first rejection) and the teammate raises
    `metadata.revision_number` past it when re-submitting (absent counts
    as 1). The deliverable counts as delivered again only once
    `metadata.revision_number` exceeds the rejection's.
    """
    rejection = metadata.get(rejection_key)
    if not isinstance(rejection, dict):
        return False
    return revision_number(metadata.get("revision_number")) <= revision_number(
        rejection.get("revision_number")
    )


def handoff_present(task: dict[str, Any]) -> bool:
    """The `handoff` predicate: True iff the task carries a HANDOFF whose
    `produced` field is a non-empty string, or a list holding at least one
    non-empty string, and that HANDOFF is not the one a
    `metadata.handoff_rejection` rejected (see _awaiting_revision).

    Keying per hooks/shared/handoff_schema.py: `produced` is a REQUIRED
    canonical field and the watch keys on the canonical key only. It does
    NOT resolve the legacy alias spellings that read-side consumers
    (handoff_merge.py, session_resume.py — via resolve_handoff_field)
    accept: a handoff whose `produced` sits under a legacy spelling passes
    lead-side reads yet reads as ABSENT here, so the watch burns its
    deadline to a loud EXPIRED instead of firing. That degraded-loud
    asymmetry is accepted, not hidden. A list-typed `produced` is the
    wrong shape (handoff_schema flags it as an advisory) but it is still a
    delivered handoff, so waking on it lets the lead read the handoff and
    correct the shape; reading it as absent would burn the deadline to a
    false EXPIRED. An empty list, or one holding only empty or
    whitespace-only strings, is a placeholder and reads as absent.
    """
    metadata = task.get("metadata")
    if not isinstance(metadata, dict):
        return False
    if _awaiting_revision(metadata, "handoff_rejection"):
        return False
    handoff = metadata.get("handoff")
    if not isinstance(handoff, dict):
        return False
    produced = handoff.get("produced")
    items = produced if isinstance(produced, list) else [produced]
    return any(isinstance(item, str) and item.strip() != "" for item in items)


def teachback_submit_present(task: dict[str, Any]) -> bool:
    """The `teachback_submit` predicate: True iff the task carries a
    metadata.teachback_submit object with at least one field, and that
    object is not the one a `metadata.teachback_rejection` rejected.

    Presence of the sub-object is the witness, not its schema conformance.
    A rejected teachback stays on disk under the same key until the
    teammate rewrites it, so a watch armed after a rejection must not fire
    on it: the revision-number comparison in _awaiting_revision holds the
    watch until the teammate re-submits.
    """
    metadata = task.get("metadata")
    if not isinstance(metadata, dict):
        return False
    if _awaiting_revision(metadata, "teachback_rejection"):
        return False
    teachback = metadata.get("teachback_submit")
    return isinstance(teachback, dict) and len(teachback) > 0


# The registry. Adding a predicate is one function + one entry; the arm
# command then names it. NEVER key a new predicate on a field that is not
# required by its schema module (handoff_schema.py, teachback_schema.py):
# a recommended-only field goes dark on legitimate handoffs and the watch
# silently burns its whole deadline.
PREDICATES: dict[str, Callable[[dict[str, Any]], bool]] = {
    "handoff": handoff_present,
    "teachback_submit": teachback_submit_present,
}


def evaluate_target(
    team_name: str,
    task_id: str,
    predicate_name: str,
    tasks_base_dir: str | None = None,
    seen: dict | None = None,
) -> str:
    """ONE evaluation pass of the watched deliverable; returns an EVAL_*
    outcome. Polling (when to call this again) is the CLI's concern.

    Reads exactly ``tasks/{team_name}/{task_id}.json`` under the tasks base
    (default the harness config dir). task_id is sanitized to the same
    single-component form read_task_json uses, then joined inside the
    containment-validated team dir. The team dir resolves under the RAW
    name only (``task_dir_for``, never folded): a legacy non-lowercase
    team name reads MISSING here while read-side consumers resolve
    folded-first candidates — accepted, production team names are minted
    lowercase.

    Args:
        team_name: The {team_name} path component under the tasks root.
        task_id: Task identifier (the task file's stem).
        predicate_name: A PREDICATES key; anything else resolves to
            EVAL_UNKNOWN_PREDICATE (never raises).
        tasks_base_dir: Override for the tasks base dir (testing only).
        seen: Out-parameter. When a dict is passed and this pass evaluated
            blockers, the BlockerEvaluation it decided on is stored under
            "reachability", so a caller reports what this read saw.
    """
    check = PREDICATES.get(predicate_name) if isinstance(predicate_name, str) else None
    if check is None:
        return EVAL_UNKNOWN_PREDICATE
    if not isinstance(task_id, str) or not task_id:
        return EVAL_TARGET_INVALID
    sanitized = sanitize_task_id(task_id)
    if not sanitized:
        return EVAL_TARGET_INVALID
    # Every exception the resolve/read/parse path can raise, mapped to an
    # outcome so the watcher never exits 1 on a bad file:
    #   resolving the tasks base and the team dir: RuntimeError (Path.home
    #                             with no home, a symlink loop) -> INVALID
    #   exists() / open / read:   OSError, incl. PermissionError -> UNREADABLE
    #   not a regular file:       a FIFO, device, socket or directory -> UNREADABLE
    #   over-limit read:          ValueError -> UNREADABLE
    #   read decode:              UnicodeDecodeError (a ValueError) -> CORRUPT
    #   json.loads():             JSONDecodeError and the int-digit limit
    #                             (both ValueError), RecursionError -> CORRUPT
    # MemoryError is deliberately not caught: it is not a property of the
    # file and the interpreter may not survive handling it.
    try:
        base = tasks_base_dir if tasks_base_dir else str(get_claude_config_dir() / "tasks")
        team_dir = task_dir_for(team_name, tasks_base_dir=base)
    except RuntimeError:
        return EVAL_TARGET_INVALID
    if team_dir is None:
        return EVAL_TARGET_INVALID
    task_file = team_dir / f"{sanitized}.json"
    try:
        if not task_file.exists():
            return EVAL_TARGET_MISSING
        raw = read_regular_file(
            task_file, team_dir.parent, max_bytes=TASK_FILE_MAX_BYTES
        )
    except OSError:
        return EVAL_TARGET_UNREADABLE
    except UnicodeDecodeError:
        return EVAL_TARGET_CORRUPT
    except ValueError:
        return EVAL_TARGET_UNREADABLE
    if raw is None:
        return EVAL_TARGET_UNREADABLE
    try:
        task = json.loads(raw)
    except (ValueError, RecursionError):
        return EVAL_TARGET_CORRUPT
    if not isinstance(task, dict):
        return EVAL_TARGET_CORRUPT
    if check(task):
        return EVAL_PRESENT
    if predicate_name != "handoff":
        return EVAL_NOT_PRESENT
    reachability = open_blocker_ids(
        task, team_name, tasks_base_dir=tasks_base_dir
    )
    if seen is not None:
        seen["reachability"] = reachability
    if reachability.open_ids:
        return EVAL_TARGET_BLOCKED
    if reachability.unknown_ids:
        return EVAL_TARGET_REACHABILITY_UNKNOWN
    return EVAL_NOT_PRESENT


# --- the arm command: one builder, one classifier ---------------------------

# hooks/pact_wait.py, resolved from this file so an emitted command always
# names the live install's real path.
WATCHER_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pact_wait.py"
)

# Emitted where the emitter does not know the task id; the agent substitutes
# the real id before running the command. A plain word with no shell
# metacharacters, so a run that skips the substitution redirects nothing, and
# pact_wait refuses it as a usage error instead of watching a task so named.
TASK_ID_PLACEHOLDER = "TASK_ID"


def _arg(value: object) -> str:
    return shlex.quote(str(value))


def arm_command(
    team_name: str,
    task_id: str,
    predicate: str,
    deadline: int,
    watcher: str = WATCHER_PATH,
) -> str:
    """The ready-to-run watcher arm command. Every value is shlex-quoted,
    so any install path or team name survives the shell, and
    is_wait_watcher_command accepts the result once a placeholder task id
    is substituted."""
    return (
        f"python3 {_arg(watcher)} --team {_arg(team_name)} "
        f"--task {_arg(task_id)} --predicate {_arg(predicate)} "
        f"--deadline {_arg(deadline)}"
    )


# The watcher command shape. Each value slot is ONE shell word built only
# from shell-inert pieces: shlex.quote's no-op character set bare, a
# single-quoted span, or a double-quoted span holding no expansion or
# escape character. Adjacent pieces concatenate, which is how shlex.quote
# renders a value containing a single quote. A ; | & < > ( ) $ or backtick
# outside quotes cannot sit inside a word, so a command composed onto the
# watcher (in any slot, spaced or not) does not match and still counts as
# a job the ending frame must account for. Slots are separated by spaces or
# tabs only: a newline ends a shell command, so a line break between slots
# would start another job (leading and trailing whitespace of any kind runs
# nothing and is admitted). Admitted around the invocation:
# an optional `cd <dir> &&`, env assignments, a python3 interpreter bare
# or by path, and a trailing `2>&1`. The script word, once the shell's
# quote removal is applied, must name a file called exactly pact_wait.py.
_BARE = r"[A-Za-z0-9_@%+=:,./-]"
_PIECE = rf"""(?:{_BARE}|'[^']*'|"[^"$`\\]*")"""
_WORD = rf"{_PIECE}+"
# The wrapper every classified command may carry around its core: before, an
# optional `cd <dir> &&` and env assignments, then python3 bare or by path;
# after, an optional `2>&1`. Shared, so the classifiers cannot differ on
# the forms a recorded command takes.
_LEAD_IN = (
    rf"\A\s*(?:cd[ \t]+{_WORD}[ \t]*&&[ \t]*)?"
    rf"(?:[A-Za-z_][A-Za-z0-9_]*=(?:{_WORD})?[ \t]+)*"
)
_PYTHON = rf"(?:{_BARE}*/)?python3(?:\.\d+)?[ \t]+"
_LEAD_OUT = r"(?:[ \t]+2>&1)?\s*\Z"
_PACT_WAIT_SHAPE = re.compile(
    _LEAD_IN
    + rf"(?:{_PYTHON})?"
    rf"(?P<script>{_WORD})[ \t]+"
    rf"--team[ \t]+{_WORD}[ \t]+--task[ \t]+{_WORD}[ \t]+"
    rf"--predicate[ \t]+{_WORD}[ \t]+--deadline[ \t]+{_WORD}"
    + _LEAD_OUT,
    re.ASCII,
)


def is_wait_watcher_command(command: Any) -> bool:
    """True iff `command` IS an armed pact-wait watcher, in the shape
    described above. A command that only mentions the watcher, runs it
    partially, or composes another command onto it does not match."""
    if not isinstance(command, str):
        return False
    match = _PACT_WAIT_SHAPE.match(command)
    if match is None:
        return False
    try:
        script = shlex.split(match.group("script"))
    except ValueError:
        return False
    return len(script) == 1 and os.path.basename(script[0]) == "pact_wait.py"


# --- the holder wait: one builder, one classifier ---------------------------

# Blocks until the lock on the named file is released or the given number
# of seconds passes, then exits 0 either way. A watcher removes its lock file
# on exit, so a file already gone means the holder has exited: exit 0 too.
_HOLDER_WAIT_CODE = (
    "import fcntl,os,signal,sys;signal.signal(signal.SIGALRM,lambda*_:os._exit(0));"
    "signal.alarm(int(sys.argv[2]));"
    'exec("try:fcntl.flock(open(sys.argv[1]),fcntl.LOCK_SH)\\nexcept OSError:pass")'
)
HOLDER_WAIT_MAX_SECONDS = 86400
_HOLDER_WAIT_SHAPE = re.compile(
    _LEAD_IN + _PYTHON
    + rf"-c[ \t]+(?P<code>{_WORD})[ \t]+(?P<lock>{_WORD})[ \t]+(?P<bound>{_WORD})"
    + _LEAD_OUT,
    re.ASCII,
)
_HOLDER_WAIT_BOUND = re.compile(r"[1-9][0-9]{0,4}\Z", re.ASCII)
# pact_wait's lock names: wait-<session>-<digest>.lock, or wait-<digest>.lock
# when the launcher has no usable session id.
_WATCHER_LOCK_NAME = re.compile(r"wait-(?:[A-Za-z0-9_-]{1,64}-)?[0-9a-f]{64}\.lock\Z")
_HOLDER_WAIT_PATH_MAX_BYTES = 4096


def holder_wait_command(lock_path: object, seconds: int) -> str:
    """A command that returns when the watcher holding `lock_path` exits,
    or after `seconds` (1 to HOLDER_WAIT_MAX_SECONDS), whichever is first.
    Run as a tracked background task it gives its launcher the wake the
    holder's own exit gives only to the agent that armed the holder. It
    waits on the held lock itself, so it works when the holder's pid
    cannot be read; the bound stops it following a later watcher that
    takes the lock after the holder exits.

    Raises ValueError rather than emit a command is_holder_wait_command
    would not accept: a bound that is not an int in range, a lock path
    longer than _HOLDER_WAIT_PATH_MAX_BYTES or holding a control character,
    or one that is not a watcher lock file in a shell-inert word."""
    if (
        not isinstance(seconds, int)
        or isinstance(seconds, bool)
        or not 1 <= seconds <= HOLDER_WAIT_MAX_SECONDS
    ):
        raise ValueError(f"holder wait bound out of range: {seconds!r}")
    path = str(lock_path)
    if len(path.encode("utf-8", "surrogateescape")) > _HOLDER_WAIT_PATH_MAX_BYTES:
        raise ValueError("holder wait lock path too long")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in path):
        raise ValueError(f"holder wait lock path holds a control character: {path!r}")
    command = f"python3 -c {_arg(_HOLDER_WAIT_CODE)} {_arg(path)} {seconds}"
    if not is_holder_wait_command(command):
        raise ValueError(f"holder wait lock path not a watcher lock: {path!r}")
    return command


def is_holder_wait_command(command: Any) -> bool:
    """True iff `command` IS the holder wait holder_wait_command builds:
    python3 running exactly that code on one watcher lock file with a
    decimal bound of 1 to HOLDER_WAIT_MAX_SECONDS seconds, each of the three
    values one shell-inert word, inside the same wrapper the watcher shape
    admits and nothing else."""
    if not isinstance(command, str):
        return False
    match = _HOLDER_WAIT_SHAPE.match(command)
    if match is None:
        return False
    try:
        code, lock = shlex.split(match.group("code")), shlex.split(match.group("lock"))
    except ValueError:
        return False
    bound = match.group("bound")
    return (
        code == [_HOLDER_WAIT_CODE]
        and len(lock) == 1
        and _WATCHER_LOCK_NAME.match(os.path.basename(lock[0])) is not None
        and _HOLDER_WAIT_BOUND.match(bound) is not None
        and int(bound) <= HOLDER_WAIT_MAX_SECONDS
    )


# --- one identity source for both arm-command producers --------------------


class WaitIdentity(NamedTuple):
    """store_team: the team an arm command's --team names and the store the
    lifecycle gate reads tasks from. member_team: the team whose config
    holds membership and role (in a config-less substrate the config is
    keyed session-<id8> while the store is the session-UUID directory, so
    the two differ). member: this frame's teammate name, "" for a lead or a
    frame whose name does not resolve."""

    store_team: str
    member_team: str
    member: str


def wait_identity(input_data: Any) -> WaitIdentity:
    """The one resolver both producers (the lifecycle advisory and the
    filler gate's tier-3 outlet) use for an arm command's identity. Never
    raises; an unresolvable identity is WaitIdentity("", "", "").

    The store is the live task store (resolve_task_dir). Only a frame with
    NO session context (frame_team_and_name named a member: the registry,
    frame-field or agent_id routes a separate-process teammate takes) falls
    back to its frame team, and only when that team's store directory
    exists. A frame WITH a context whose store resolver returns None (the
    ambiguous both-names-exist case, or no store at all) stays without a
    store: no command is better than one aimed at a guessed store."""
    try:
        from shared.background_work import frame_team_and_name, teammate_launch_name
        from shared.task_utils import resolve_task_dir

        frame_team, frame_name = frame_team_and_name(input_data)
        task_dir = resolve_task_dir()
        if task_dir is not None:
            store_team = task_dir.name
        elif frame_name and frame_team:
            base = get_claude_config_dir() / "tasks"
            frame_dir = task_dir_for(frame_team, tasks_base_dir=str(base))
            store_team = frame_team if frame_dir is not None and frame_dir.is_dir() else ""
        else:
            store_team = ""
        member_team = frame_team or store_team
        member = teammate_launch_name(input_data, member_team) if member_team else ""
        return WaitIdentity(store_team, member_team, member or "")
    except Exception:
        return WaitIdentity("", "", "")
