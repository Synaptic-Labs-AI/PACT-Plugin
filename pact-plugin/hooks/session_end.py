#!/usr/bin/env python3
"""
Location: pact-plugin/hooks/session_end.py
Summary: SessionEnd hook that writes a session_end journal event and performs
         session directory cleanup.
Used by: hooks.json SessionEnd hook

Actions:
1. Write session_end event to the session journal
2. Detect open PRs that were not paused (append warning to journal)
3. Clean up stale session directories using a dual TTL (30 days active, 180 days paused/refreshed)

Purely observational — no destructive operations on project files. Session
directory cleanup is best-effort and never blocks session termination.

Input: JSON from stdin with session context
Output: None (SessionEnd hooks cannot inject context)
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import re
import shutil
import stat
import sys
import time
from pathlib import Path

# Add hooks directory to path for shared package imports
_hooks_dir = Path(__file__).parent
if str(_hooks_dir) not in sys.path:
    sys.path.insert(0, str(_hooks_dir))

from shared.error_output import hook_error_json
from shared import check_pr_state, state_file
import shared.pact_context as pact_context
from shared.pact_context import (
    PRUNE_LEDGER_CUT_NAME,
    PRUNE_LEDGER_NAME,
    _UNSAFE_SLUG_CHARS_RE,
    prune_ledger_fault_path,
    get_project_dir,
    get_session_id,
    get_team_name,
    project_slug,
    read_session_record,
)
from shared.session_journal import (
    _parse_ts,
    append_event,
    make_event,
    read_events,
    read_last_event_from,
    wrap_up_closed,
)

from shared.session_state import is_safe_path_component
from shared.session_registry import get_registry_path as _get_registry_path
from shared.paths import get_claude_config_dir
from shared.task_utils import get_task_list

# Suppress false "hook error" display in Claude Code UI on bare exit paths
_SUPPRESS_OUTPUT = json.dumps({"suppressOutput": True})


def get_project_slug() -> str:
    """Derive project slug from session context (resolved basename of
    project_dir, via the shared derivation every session path uses)."""
    return project_slug(get_project_dir())


def _at_or_after(ts: object, ref_ts: object) -> bool:
    """True iff both timestamps parse and `ts` is at or after `ref_ts`. A
    missing or unparseable value is False: it proves nothing."""
    try:
        return _parse_ts(ts) >= _parse_ts(ref_ts)
    except (ValueError, TypeError):
        return False


# A PR number is a positive C int on GitHub, so ten digits bound it.
_PR_NUMBER_MAX_DIGITS = 10


def _as_pr_int(pr_number: object) -> int | None:
    """The PR number as an int: an int (not a bool) as is, a string of at most
    ten ASCII digits converted, anything else None, which matches no wrap-up
    record. Never raises: `str.isdigit` alone accepts `²`, which `int()`
    refuses, and `int()` refuses a decimal string past 4300 digits."""
    if isinstance(pr_number, bool):
        return None
    if isinstance(pr_number, int):
        return pr_number
    if (
        isinstance(pr_number, str)
        and len(pr_number) <= _PR_NUMBER_MAX_DIGITS
        and pr_number.isascii()
        and pr_number.isdigit()
    ):
        return int(pr_number)
    return None


def check_unpaused_pr(
    tasks: list[dict] | None,
    project_slug: str,
) -> str | None:
    """
    Safety-net: detect open PRs that were NOT paused (no memory consolidation).

    The signal for "wrap-up ran for this PR" is session_journal's
    wrap_up_closed: a wrap-up `session_end` that recorded this PR as MERGED,
    at or after the latest `review_dispatch` (at any time when there is
    none). That returns None with no network call. A wrap-up that recorded
    any other state silences nothing by itself. A pause or a
    consolidation at or after the latest review covers an OPEN PR (pause
    owns it into the next session) but not a MERGED one: that costs one gh
    call, and a MERGED PR then warns that /PACT:wrap-up did not run. With no
    `review_dispatch`, any pause or consolidation silences, as before.

    Also checks task metadata as fallback for PRs not tracked through the normal
    review workflow (preserves the existing safety-net regex detection).

    Timestamps are compared as parsed datetimes. A missing or unparseable
    `ts` never counts as covering the review, so a corrupt journal errs
    toward a warning.

    This is detection-only. SessionEnd is async fire-and-forget and cannot run
    agents or memory operations.

    Args:
        tasks: List of task dicts from get_task_list(), or None
        project_slug: Project identifier for the session directory

    Returns:
        Warning string if an unpaused PR is detected, otherwise None.
    """
    if not project_slug:
        return None

    review_events = read_events("review_dispatch")

    def covers(event: dict) -> bool:
        """The event is at or after the latest review_dispatch (any event
        covers when there is none)."""
        if not review_events:
            return True
        return _at_or_after(event.get("ts"), review_events[-1].get("ts"))

    # Fix B (#453) and the pause-vs-review reconciliation: a consolidation
    # (wrap-up or pause Pass 2) or a pause at or after the latest review.
    # Fail-open: read_events returns [] on missing / unreadable / corrupt
    # journals, which falls through to the logic below.
    covered = any(covers(e) for e in read_events("session_consolidated")) or any(
        covers(e) for e in read_events("session_paused")
    )
    if covered and not review_events:
        return None

    # Check journal for PR creation
    pr_number = None
    if review_events:
        # Use the most recent review_dispatch event's PR number
        pr_number = review_events[-1].get("pr_number")

    # Fallback: scan task metadata for PR indicators (safety net for PRs
    # not tracked through the review workflow journal events)
    if not pr_number and tasks:
        for task in tasks:
            metadata = task.get("metadata") or {}
            if metadata.get("pr_number") is not None:
                pr_number = metadata["pr_number"]
                break
            handoff = metadata.get("handoff") or {}
            for value in handoff.values():
                if isinstance(value, str):
                    match = re.search(r'github\.com/[^/]+/[^/]+/pull/([0-9]+)', value)
                    if match:
                        pr_number = match.group(1)
                        break
            if pr_number:
                break

    if not pr_number:
        return None

    # Wrap-up closed this merged PR: no network (AC#4 for wrap-up cases).
    since_ts = review_events[-1].get("ts") if review_events else None
    if wrap_up_closed(read_events("session_end"), _as_pr_int(pr_number), since_ts):
        return None

    # Fix A (#453): live PR-state check. A CLOSED PR needs nothing. A MERGED
    # PR (including one merged via the GitHub web UI mid-session) warns: the
    # wrap-up check above already returned for a PR wrap-up closed. This
    # hook's own session_end carries no source and never counts.
    #
    # Fail-open: check_pr_state returns "" on gh-missing / timeout /
    # auth-expired / OSError. A covered (paused) PR stays silent then; an
    # uncovered one gets the open-PR warning, the conservative behavior when
    # we cannot distinguish "offline" from "PR actually open."
    pr_state = check_pr_state(pr_number)
    if pr_state == "CLOSED":
        return None
    if pr_state == "MERGED":
        return (
            f"PR #{pr_number} was merged but /PACT:wrap-up did not run: "
            f"the consolidation and the retrospective were skipped. Run /PACT:wrap-up."
        )
    if covered:
        return None

    return (
        f"Session ended without memory consolidation. "
        f"PR #{pr_number} may still be open but pause-mode was not run. "
        f"Run /PACT:pause or /PACT:wrap-up in next session."
    )


# Regex for validating UUID-format directory names (session IDs).
# `\Z` (strict end-of-string) is used instead of `$`: in Python `re`,
# `$` matches end-of-string OR immediately before a trailing newline,
# so `deadbeef-dead-beef-dead-beefdeadbeef\n` would pass a `$` anchor
# and re-enter the skip-set / reaper allowlist as a crafted name.
# `\Z` rejects trailing newlines and is the stricter anchor.
_UUID_PATTERN = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z'
)

# Regex gating which team directory names the teams-reaper may consider
# reaping. generate_team_name was migrated to emit `session-<id8>`
# (shared/pact_context.py); this reaper DELIBERATELY stays `^pact-`-scoped
# — its historical namespace — because the platform owns teardown of its
# own `session-*` namespace, so widening toward `session-*` would arm
# `shutil.rmtree` against live platform-owned dirs. Within the `pact-`
# namespace the regex accepts any `pact-`-prefixed lowercase-hex-and-hyphen
# shape to tolerate drift (e.g. a future naming scheme that introduces
# internal hyphens) without silently reaping a live team dir.
# Non-matching entries in ~/.claude/teams/ belong to other tooling and
# MUST NOT be reaped by cleanup_old_teams, even if they're stale by
# mtime. The reaper treats ~/.claude/teams/ as shared space, not
# PACT-owned space. `\Z` (strict end-of-string) — see _UUID_PATTERN.
_TEAM_NAME_PATTERN = re.compile(r'^pact-[a-f0-9-]+\Z')

# Default threshold for active (neither paused nor refreshed) session
# directory cleanup.
# 30 days balances disk usage (~50KB × 30 sessions = ~1.5MB) against
# cross-session recovery value.
_SESSION_MAX_AGE_DAYS = 30

# Extended threshold for checkpointed (paused or refreshed) session
# directories. A checkpoint marks in-progress work the user means to resume,
# so it gets a longer TTL than active sessions to protect the pause→resume
# and refresh→resume workflows across long gaps. The extended TTL is
# protection, not permanent retention — checkpointed sessions still age out
# past this threshold.
_PAUSED_SESSION_MAX_AGE_DAYS = 180

# TTL for filler-gradient counters and acceptance-stall state, and the upper
# bound on the watcher-lock TTL below.
# Separate constant from _SESSION_MAX_AGE_DAYS (same split rationale as the
# teams/tasks TTL fields): the counter state is bounded by session count
# and a file is a few hundred bytes, but 30 days still caps the
# accumulation. The dirname is shared by wait_filler_gate.py,
# acceptance_stall_gate.py, and pact_wait.py; held locally here because
# session_end must not import a PreToolUse hook module to learn a string.
_FILLER_STATE_MAX_AGE_DAYS = 30

# TTL for an unheld watcher lock. A watcher holds its lock for the whole watch
# and a held lock is never reaped, so an unheld one belongs to a watch that has
# ended. The day counts from when a watcher last took the lock (taking it
# rewrites the holder record and so the mtime), not from when the watch ended:
# a lock whose watch ran over a day can be removed as soon as that watch ends.
_WATCHER_LOCK_MAX_AGE_DAYS = 1
_FILLER_STATE_DIRNAME = "pact-filler-state"


def _is_paused_session(session_dir: str) -> bool:
    """
    Return True iff this session has ever recorded a session_paused event.

    This is a pure "has-ever-been-paused" existence predicate — it does NOT
    compare timestamps against session_end events. A session that was paused
    and later ended still counts as paused from the cleanup policy's
    perspective; the caller (`cleanup_old_sessions`) then applies the
    extended paused TTL (`_PAUSED_SESSION_MAX_AGE_DAYS`, default 180 days)
    to such sessions.

    Splitting the predicate from the policy closes two data-loss bugs that
    existed in the older timestamp-comparison form:

    - AdvF1 (pause→quit race): `/PACT:pause` writes `session_paused`, then
      quitting Claude Code fires `session_end` ~1s later. Any ordering where
      `session_end.ts >= session_paused.ts` used to return False and delete
      the paused state at the 30-day TTL.
    - BugF2 (equal-timestamp tie): journal timestamps have 1-Hz ISO
      precision, so pause and end events landing in the same wall-clock
      second produced equal `ts` fields and hit the old `>=` comparison.

    By dropping the timestamp comparison entirely, neither race nor tie can
    produce a wrong answer.

    Fail-open: if the journal is missing, empty, or unreadable,
    `read_last_event_from` returns None and this predicate returns False so
    the caller is free to apply the standard active-session TTL.

    Args:
        session_dir: Absolute path to the session directory.

    Returns:
        True iff a `session_paused` event exists in the session's journal.
    """
    return read_last_event_from(session_dir, "session_paused") is not None


def _is_checkpointed_session(session_dir: str) -> bool:
    """True iff the session ever recorded a session_paused OR session_refreshed
    event. Pure existence — NO ts comparison (the pause→quit race precedent:
    ts-ordering against session_end deletes state the user meant to keep;
    the same race exists verbatim for refresh→quit, where session_end fires
    ~1s after the session_refreshed write).

    Extends the `_is_paused_session` policy predicate to refresh checkpoints
    so `cleanup_old_sessions` applies the extended paused TTL
    (`_PAUSED_SESSION_MAX_AGE_DAYS`, default 180 days) to a
    refreshed-but-never-resumed journal. This guard protects the JOURNAL
    only: the tasks/teams stores keep their own 30-day reapers (which never
    read journals), so past 30 days a refresh resume degrades to
    journal-only fidelity — the resume prompt's HALT cross-check against
    live tasks then surfaces its loud mismatch warning by design.

    Fail-open like `_is_paused_session`: unreadable journal ⇒ False ⇒
    standard active-session TTL.

    Args:
        session_dir: Absolute path to the session directory.

    Returns:
        True iff a `session_paused` or `session_refreshed` event exists.
    """
    # Composed on _is_paused_session (not inlined) so there is exactly ONE
    # paused-existence predicate — the two can never drift.
    return (_is_paused_session(session_dir)
            or read_last_event_from(session_dir, "session_refreshed") is not None)


def _journal_carries_unharvested_handoffs(session_dir: str) -> bool | None:
    """
    Tri-state carrier test on one session journal.

    This does NOT call `read_last_event_from`. That helper ends in a bare
    `except Exception: return None`, so "the event is absent" and "the
    journal could not be read" give it the same value, and a caller cannot
    separate them. A guard built on it removes the directory on an
    unreadable journal, which is the fail-open direction this predicate
    closes. This function opens the file itself, so a read failure reaches
    its own `except` and becomes the third state.

    The event name comes from the `type` field, because that is where the
    journal writer puts it. A read keyed on `event` matches no line and
    gives a confident absence rather than an error.

    This catches `OSError` only. A bare `except Exception` can swallow a
    programming error and give the refuse value, which keeps the bytes and
    hides the defect. The caller carries the never-raises contract.

    `session_consolidated` RESETS the flag. It does not end the scan. A
    refresh emits that event mid-journal and the workstream CONTINUES in
    the same session and the same file, so a handoff written after it is
    un-harvested. The question is POSITIONAL: is a handoff present after
    the last consolidation, and not merely present somewhere.

    A torn line makes the answer UN-EVALUABLE rather than absent, but only
    when one other line of the file parses as an event. A file of which no
    line parses is not a journal this predicate can read, and it keeps the
    False answer that the shipped reaper depends on.

    Args:
        session_dir: Absolute path to the session directory.

    Returns:
        True: an `agent_handoff` event is present after the last
            `session_consolidated` event, or with no such event in the
            file. The knowledge reached no durable second carrier.
        False: no such handoff is present, OR the journal file is absent,
            OR no line in the file parses as an event.
            KNOWN BOUND, and it is a decision rather than an oversight: a
            file of which the ONLY line is torn answers False, and the
            caller REMOVES it, because `saw_event` stays False. That is
            the degenerate end of the crashed-session shape this guard
            protects. The alternative refuses for each file that is not a
            journal, which retains any non-journal file forever, so this
            bound is accepted.
        None: the read raised, OR the file holds a torn line together with
            at least one well-formed event. The carrier question is
            un-evaluable, and the caller must refuse.
    """
    journal = Path(session_dir) / "session-journal.jsonl"
    try:
        if not journal.exists():
            return False
        has_handoff = False
        saw_event = False
        saw_torn_line = False
        # `utf-8-sig` strips a leading byte-order mark. Decoded as plain
        # utf-8 the mark reaches `json.loads` on the first line and makes
        # THAT LINE unparseable. The outcome then splits. If one other line
        # of the file parses, the answer is None and the caller refuses. If
        # no other line parses, the answer is False and the caller REMOVES
        # a journal that holds a handoff. The two answers are incorrect and
        # one of them erases.
        with journal.open(encoding="utf-8-sig", errors="replace") as fh:
            for line in fh:
                # Parse each line. DO NOT add a substring pre-filter on the
                # raw line as a speed measure. A `type` value written with a
                # JSON escape sequence parses to the correct name and does
                # NOT contain the literal text, so such a filter drops the
                # line and the verdict reads as if the event were absent,
                # which removes the directory. The verdict keys on the
                # PARSED `type` field and on nothing else.
                try:
                    event = json.loads(line)
                except (json.JSONDecodeError, ValueError, RecursionError):
                    # A torn line is NOT an absent event. The writer takes
                    # an exclusive lock and does no fsync, so a crash mid
                    # write leaves a partial line, and that is the crashed
                    # session this guard exists for. Record it and decide
                    # at the end of the file.
                    if line.strip():
                        saw_torn_line = True
                    continue
                if not isinstance(event, dict):
                    continue
                saw_event = True
                event_type = event.get("type")
                if event_type == "session_consolidated":
                    # RESET, and NOT an early return. A refresh emits this
                    # mid-journal and the workstream continues in the same
                    # file, so a handoff below this line is un-harvested.
                    # Clear the flag and let the rest of the file decide.
                    has_handoff = False
                elif event_type == "agent_handoff":
                    has_handoff = True
        if has_handoff:
            return True
        if saw_torn_line and saw_event:
            # The file is a journal AND one line of it is unreadable, so
            # the carrier question cannot be answered. Refuse. A file of
            # which NO line parses keeps the False answer, which the
            # shipped malformed-journal behaviour depends on.
            return None
        return False
    except OSError:
        return None


def cleanup_old_sessions(
    project_slug: str,
    current_session_id: str,
    sessions_dir: str | None = None,
    max_age_days: int = _SESSION_MAX_AGE_DAYS,
    paused_max_age_days: int = _PAUSED_SESSION_MAX_AGE_DAYS,
    old_slug: str | None = None,
) -> None:
    """
    Remove stale session directories, applying a dual TTL.

    Sweeps the slug directory for ``project_slug`` and, when ``old_slug``
    differs from it, that directory too with the same TTL and carrier guard:
    a project launched through a symlink wrote earlier sessions under the
    unresolved name, and those age out beside the resolved one. Both slugs
    pass through the writers' sanitiser first, so a raw name reaches the
    directory the writers created and cannot name a path outside the root.

    Each candidate session directory is checked against a TTL selected per
    entry: checkpointed sessions (those whose journal contains any
    `session_paused` or `session_refreshed` event) use the extended
    `paused_max_age_days` threshold (default 180 days), while active
    sessions use `max_age_days` (default 30 days). The extended threshold
    protects in-progress user work across the pause→resume and
    refresh→resume workflows without retaining checkpoint state forever —
    checkpointed sessions still age out past 180 days.

    A directory's age runs from the newer of its own mtime and its newest
    direct child's (`_dir_max_child_mtime`); a directory whose children
    cannot be observed is kept.

    A directory older than its TTL is removed ONLY when
    `_journal_carries_unharvested_handoffs` returns False. It answers True
    for a journal that holds an `agent_handoff` event AFTER its last
    `session_consolidated` event. The test is POSITIONAL, so a session that
    consolidated and then kept working counts as a carrier. That knowledge
    reached no durable second carrier and nothing regenerates it. It
    answers None when the carrier question cannot be answered at all, which
    covers a read that raised AND a torn line together with at least one
    well-formed event. True and None each KEEP the directory, so this
    reaper holds the bytes on every path where the answer is protect or
    unknown.

    Best-effort cleanup — never raises. Skips the current session's
    directory and any entry that doesn't look like a UUID directory.

    Args:
        project_slug: Project identifier (basename of project_dir)
        current_session_id: Current session's UUID (never deleted)
        sessions_dir: Override for base directory (testing)
        max_age_days: TTL for active sessions in days (default: 30)
        paused_max_age_days: TTL for checkpointed (paused or refreshed)
            sessions in days (default: 180).
            Exposed as a kwarg so tests can inject smaller values for
            boundary verification; production call sites use the default.
        old_slug: The unresolved project basename; swept as well when it
            differs from ``project_slug``.
    """
    if not project_slug or not current_session_id:
        return

    if sessions_dir is None:
        sessions_dir = str(get_claude_config_dir() / "pact-sessions")

    slugs = [_UNSAFE_SLUG_CHARS_RE.sub("_", project_slug)]
    if old_slug:
        safe_old = _UNSAFE_SLUG_CHARS_RE.sub("_", old_slug)
        if safe_old != slugs[0]:
            slugs.append(safe_old)
    for slug in slugs:
        _reap_slug_dir(
            Path(sessions_dir) / slug,
            current_session_id,
            max_age_days,
            paused_max_age_days,
        )


def _reap_slug_dir(
    slug_dir: Path,
    current_session_id: str,
    max_age_days: int,
    paused_max_age_days: int,
) -> None:
    """Sweep one slug directory on the cleanup_old_sessions contract. Never
    raises."""
    if not slug_dir.exists():
        return

    ledger_wait = True
    faults: list = []
    recorded = False
    try:
        for entry in slug_dir.iterdir():
            # Skip symlinks (live or dangling) — is_symlink uses lstat
            # semantics, short-circuiting before is_dir (which follows
            # symlinks). Prevents a planted link from pinning alive or
            # leaking mtime information about its target.
            if entry.is_symlink():
                continue
            if not entry.is_dir():
                continue
            if not _UUID_PATTERN.match(entry.name):
                continue
            if entry.name == current_session_id:
                continue
            try:
                # Age by the newer of the dir's own mtime and its newest
                # child's: a journal append or an in-place rewrite does not
                # move the dir's own mtime (see _dir_max_child_mtime), so a
                # live session would otherwise age out. The max can only make
                # an entry younger than its own mtime says. None means the
                # children could not be observed: keep the dir.
                child_mtime = _dir_max_child_mtime(entry, glob="*")
                if child_mtime is None:
                    continue
                newest = max(entry.stat().st_mtime, child_mtime)
                age_days = (time.time() - newest) / 86400
                # Select TTL per entry: checkpointed sessions (paused OR
                # refreshed) get the extended threshold; active sessions
                # get the standard one.
                threshold = (
                    paused_max_age_days
                    if _is_checkpointed_session(str(entry))
                    else max_age_days
                )
                if age_days > threshold:
                    # Carrier guard, below the age test so the added read
                    # runs only for an entry that is about to be removed.
                    # `is False` is load-bearing: True (the journal holds
                    # un-harvested HANDOFFs) and None (the carrier question
                    # is un-evaluable) must EACH skip the removal. A truth
                    # test on the negation removes on None, which is the
                    # fail-open direction. `is False` also skips on a
                    # future return value outside the contract.
                    if _journal_carries_unharvested_handoffs(
                        str(entry)
                    ) is False:
                        # The evidence line goes BEFORE the removal. A line
                        # that could not be written (the lock held, the
                        # ledger unusable) KEEPS THE FOLDER for a later
                        # sweep, so its evidence is never lost with it.
                        # After one lock timeout the run tries each later
                        # line once without waiting, so a held lock costs
                        # ~1 s, not 1 s a folder, and a lock freed mid-sweep
                        # still records the rest.
                        landed: list = []
                        if not _record_pruned_session(
                            slug_dir, entry, wait=ledger_wait, faults=faults,
                            landed=landed,
                        ):
                            ledger_wait = False
                            continue
                        recorded = recorded or bool(landed)
                        shutil.rmtree(entry, ignore_errors=True)
            except Exception:
                # Wider than OSError, and the width is load-bearing HERE
                # rather than in the predicate. A pathological journal line
                # can make the carrier test raise something that is not an
                # OSError, for example a RecursionError from deeply nested
                # JSON. Catching it at the predicate would hide a
                # programming error in the predicate itself. Catching it
                # for each ENTRY keeps the never-raises contract of this
                # function, skips the one bad entry, and lets the loop and
                # the cleanup_summary event that follows it continue.
                continue
    except OSError:
        pass
    _warn_ledger_fault(slug_dir, faults)
    _keep_ledger_fault_record(slug_dir, faults, recorded)


def _keep_ledger_fault_record(slug_dir: Path, faults: list, recorded: bool) -> None:
    """Record the first fault for SessionStart to show
    (`pact_context.prune_ledger_fault_path`), or remove the record once a
    line is written with no fault (`recorded`). A sweep that wrote no line
    (it tried none, its folders had no evidence line, or the ledger already
    held each) leaves the record as it is. Never raises."""
    record = prune_ledger_fault_path(slug_dir.parent, slug_dir.name)
    _remove_fault_record_leftovers(record)
    with contextlib.suppress(Exception):
        if faults:
            fd, temporary = tempfile.mkstemp(dir=str(slug_dir.parent), prefix=record.name + ".")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(f"{faults[0]}\n")
                os.replace(temporary, record)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(temporary)
                raise
        elif recorded:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(record)


# A fault-record write lasts milliseconds; a new file this old was left by a
# write that stopped before its rename.
_FAULT_RECORD_LEFTOVER_SECONDS = 3600


def _remove_fault_record_leftovers(record: Path) -> None:
    """Remove the new files of earlier fault-record writes that stopped
    before their rename: `record`'s name + '.' + the 8 characters `mkstemp`
    adds, once `_FAULT_RECORD_LEFTOVER_SECONDS` old, so a write another
    session end has in progress is left alone. A slug holds no '.', so no
    slug's record has such a name. Only regular files go; never raises."""
    pattern = re.compile(rf"{re.escape(record.name)}\.[a-z0-9_]{{8}}")
    try:
        names = os.listdir(record.parent)
    except OSError:
        return
    for name in names:
        if not pattern.fullmatch(name):
            continue
        path = record.parent / name
        with contextlib.suppress(OSError):
            found = os.lstat(path)
            if (stat.S_ISREG(found.st_mode)
                    and time.time() - found.st_mtime > _FAULT_RECORD_LEFTOVER_SECONDS):
                os.unlink(path)


def _warn_ledger_fault(slug_dir: Path, faults: list) -> None:
    """Say ONCE PER SWEEP of a slug that its prune ledger cannot be written
    for a reason that will not clear on its own, since every old folder is
    kept until it can be. A held lock is never reported. Never raises."""
    if not faults:
        return
    with contextlib.suppress(Exception):
        print(
            "Hook warning (session_end prune ledger): "
            f"{str(slug_dir / PRUNE_LEDGER_NAME)!r} cannot be written ({faults[0]}); "
            "session folders past their age are kept until it can be.",
            file=sys.stderr,
        )


def _pruned_session_line(entry: Path) -> str | None:
    """The prune-ledger line for the session folder `entry`, or None.

    `{session_id, project_dir, started_at}` copied from the folder's own
    `pact-session-context.json`, with `started_at` the session's earliest
    confirmed start (`read_session_record`: a bounded read of a regular
    file). With no confirmed start (no readable first journal event, or a
    start that is not a zone-aware ISO-8601 timestamp) the line has no
    `started_at`: it still places the session's folder, and readers take it
    as no evidence that a bucket is the repository's. None when the context
    is absent, not a regular file, oversized or malformed, when its sanitized
    session id is not the folder's name, or when `project_dir` is absent. A
    `project_dir` on a drive that is not mounted reads as absent, and its
    line is dropped with it. A `project_dir` whose stat fails for any other
    cause (no permission, an I/O error) is not shown gone, and keeps its
    line. Reads only; never raises.
    """
    try:
        context = read_session_record(entry)
        if context is None:
            return None
        session_id = context.get("session_id")
        project_dir = context.get("project_dir")
        started_at = context.get("started_at")
        if not isinstance(session_id, str) or not session_id:
            return None
        if not isinstance(project_dir, str) or not project_dir:
            return None
        if _UNSAFE_SLUG_CHARS_RE.sub("_", session_id) != entry.name:
            return None
        try:
            os.stat(project_dir)
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError:
            pass
        line = {"session_id": session_id, "project_dir": project_dir}
        # `read_session_record` gives a zone-aware ISO start or none at all.
        if started_at is not None:
            line["started_at"] = started_at
        return json.dumps(line) + "\n"
    except Exception:
        return None


# The memory store's evidence reader reads only the last 1 MiB of the ledger
# (`memory_api._PRUNE_LEDGER_TAIL_BYTES`), so lines older than that window are
# never read. Past twice the window the writer keeps only the last window's
# whole lines, which bounds the file without dropping a line the reader sees.
# test_prune_ledger_window_bound holds the writer's keep at least the reader's.
_PRUNE_LEDGER_KEEP_BYTES = 1024 * 1024
_PRUNE_LEDGER_COMPACT_BYTES = 2 * _PRUNE_LEDGER_KEEP_BYTES


def _mark_ledger_cut(ledger: Path) -> None:
    """Leave the cut marker beside `ledger`, on disk, before any line is
    dropped. An entry already at its name (an earlier marker, or anything
    planted there, which O_EXCL does not follow) is left as it is: the reader
    counts any entry by that name as a cut. Raises OSError when the marker
    cannot be made, and the caller then drops no line."""
    try:
        os.close(os.open(ledger.parent / PRUNE_LEDGER_CUT_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        pass
    _fsync_directory(ledger.parent)


def _cut_back_file_pattern(ledger: Path) -> "re.Pattern[str]":
    """The exact name of a cut-back's new file: '.' + the ledger's name + '.'
    + 8 lowercase hex digits, as `_create_cut_back_file` makes it."""
    return re.compile(rf"\.{re.escape(ledger.name)}\.[0-9a-f]{{8}}")


def _create_cut_back_file(ledger: Path) -> tuple[int, Path]:
    """Create the cut-back's new file next to the ledger, mode 0600, and
    return its fd and path. O_EXCL never reuses a name; a collision retries."""
    for _ in range(16):
        path = ledger.parent / f".{ledger.name}.{os.urandom(4).hex()}"
        try:
            # O_EXCL refuses any existing name, a symlink included.
            return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), path
        except FileExistsError:
            continue
    raise FileExistsError(f"no free cut-back name next to {ledger}")


def _remove_cut_back_leftovers(ledger: Path) -> None:
    """Remove the new files of earlier cut-backs that stopped before their
    rename. The caller holds the ledger's lock, and a cut-back's file exists
    only while its cut-back holds that lock, so none of these is in use. Only
    regular files with the exact cut-back name go; never raises."""
    pattern = _cut_back_file_pattern(ledger)
    try:
        names = os.listdir(ledger.parent)
    except OSError:
        return
    for name in names:
        if not pattern.fullmatch(name):
            continue
        path = ledger.parent / name
        with contextlib.suppress(OSError):
            if stat.S_ISREG(os.lstat(path).st_mode):
                os.unlink(path)


def _compact_ledger(ledger: Path, fd: int, size: int) -> None:
    """Replace the ledger open on `fd` with its last whole lines within the
    reader's window. The caller holds the lock. The kept lines go to a new
    file in the same folder, which is then renamed over the ledger, so the
    unlocked reader sees the whole old file or the whole new one, never an
    empty or half-written one. A writer waiting on the old file's lock finds
    the inode changed and reopens (`_open_locked_ledger`)."""
    # Read from ONE BYTE BEFORE the window, so dropping everything through the
    # first newline drops only a partial line: when the window starts exactly
    # on a line boundary, that byte is the newline and the first line is kept.
    want = _PRUNE_LEDGER_KEEP_BYTES + 1
    os.lseek(fd, size - want, os.SEEK_SET)
    tail = b""
    while len(tail) < want:
        chunk = os.read(fd, want - len(tail))
        if not chunk:
            break
        tail += chunk
    # No newline in the window: it holds one partial line only, so keep none.
    newline = tail.find(b"\n")
    tail = tail[newline + 1:] if newline >= 0 else b""
    # The marker is on disk before a line is dropped: a crash between the two
    # leaves the marker and every line, never lost lines and no marker.
    _mark_ledger_cut(ledger)
    _remove_cut_back_leftovers(ledger)
    new_fd, new_path = _create_cut_back_file(ledger)
    try:
        try:
            _write_all(new_fd, tail)
            os.fsync(new_fd)
        finally:
            os.close(new_fd)
        os.replace(new_path, ledger)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(new_path)
        raise
    _fsync_directory(ledger.parent)


def _fsync_directory(directory: Path) -> None:
    """Flush `directory`'s entries, so a rename into it survives a crash.
    Best effort: a folder that cannot be opened or flushed is left as is."""
    with contextlib.suppress(OSError):
        dir_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)


# The ledger lock is taken non-blocking and retried for at most about one
# second; a holder past that costs one evidence line, never a hung SessionEnd.
_LEDGER_LOCK_ATTEMPTS = 20
_LEDGER_LOCK_PAUSE_SECONDS = 0.05


def _lock_ledger_bounded(fd: int, wait: bool = True) -> bool:
    """Take the exclusive lock on `fd` within the bounded retry, or in one
    attempt when `wait` is False; False when another holder kept it. A busy
    lock is not a fault: the append answers False with nothing recorded, and
    the folder is kept for the next reap, which under many session ends at
    once is the expected answer for a few of them."""
    attempts = _LEDGER_LOCK_ATTEMPTS if wait else 1
    for attempt in range(attempts):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if attempt + 1 < attempts:
                time.sleep(_LEDGER_LOCK_PAUSE_SECONDS)
    return False


_NOT_A_REGULAR_FILE = "it is not a regular file"


class _LedgerNotRegular(Exception):
    """The file opened at the ledger's path is not a regular file."""


def _open_locked_ledger(ledger: Path, wait: bool = True) -> int | None:
    """Open the ledger for append and take its exclusive lock; return the fd,
    or None when the lock stayed held past the bounded retry
    (`_lock_ledger_bounded`). Raises `_LedgerNotRegular` when the opened
    file is not a regular one.

    A compaction renames a new file over the ledger, so a writer that opened
    the old file and then waited for the lock would append to a file no one
    reads. After the lock, the open file must still be the one at the path;
    if it is not, reopen and lock again.
    """
    for _ in range(8):
        fd = os.open(
            ledger,
            os.O_RDWR | os.O_APPEND | os.O_CREAT
            | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
            0o600,
        )
        keep = False
        try:
            held = os.fstat(fd)
            if not stat.S_ISREG(held.st_mode):
                raise _LedgerNotRegular()
            if not _lock_ledger_bounded(fd, wait):
                # Another session end holds the lock too long: skip this
                # evidence line rather than hang the hook.
                return None
            current = os.lstat(ledger)
            keep = (current.st_dev, current.st_ino) == (held.st_dev, held.st_ino)
        except FileNotFoundError:
            continue
        finally:
            if not keep:
                os.close(fd)  # the only close, so no way out repeats it
        if keep:
            return fd
    return None


def _write_all(fd: int, data: bytes) -> None:
    """Write every byte of `data` to `fd`; `os.write` may write fewer."""
    while data:
        data = data[os.write(fd, data):]


def _read_ledger_tail(fd: int, size: int) -> bytes:
    """The last `_PRUNE_LEDGER_KEEP_BYTES` of the ledger open on `fd`, the
    window its reader sees. Leaves the file offset where it was."""
    start = max(0, size - _PRUNE_LEDGER_KEEP_BYTES)
    chunks = []
    while start < size:
        chunk = os.pread(fd, size - start, start)
        if not chunk:
            break
        chunks.append(chunk)
        start += len(chunk)
    return b"".join(chunks)


def _ledger_cause(exc: BaseException) -> str:
    """The cause a ledger fault is reported with: the OS's words for an
    errno, else the exception's type."""
    errno_value = getattr(exc, "errno", None)
    return os.strerror(errno_value) if errno_value else type(exc).__name__


def _append_ledger_line(
    slug_dir: Path, line: str, wait: bool = True, faults: list | None = None,
    landed: list | None = None,
) -> bool:
    """Append `line` to the slug's prune ledger. Never raises. False when the
    line was not written: the ledger could not be opened and locked (another
    holder kept the lock past the bounded wait, or the ledger is not a
    regular file), or the write itself failed. A caller keeps the folder, and can
    try its remaining appends with `wait=False` (one lock attempt, no wait)
    rather than wait again for each.

    A line the reader's window already holds is not written again and answers
    True: a folder whose removal failed is recorded once, however many sweeps
    retry it. A ledger whose last byte is not a newline gets one first, so
    the line never joins onto a record that was cut short.

    `faults`, when given, gets the cause of a failure that a later sweep
    would meet again (a ledger that is not a regular file, whether the lstat
    or the opened descriptor shows it, an open or write the OS refuses); a
    held lock adds nothing, since it clears on its own. `landed`, when
    given, gets one item when this call wrote the line: a line skipped as
    already held adds nothing.

    Refuses a ledger that is a symlink or not a regular file. O_NOFOLLOW
    refuses a symlink planted after the lstat, and O_NONBLOCK keeps a planted
    FIFO from hanging the hook on open. The append and any compaction run
    under an exclusive lock, so concurrent session ends do not interleave.
    The written line is flushed to disk before the answer, since the caller
    removes the session's folder on True; when this call created the
    ledger, its folder's entry is flushed too. A write that fails partway, or a
    line that cannot be flushed, is cut back, so no partial line remains, and
    answers False, as any failure before the line was written does; a
    failure after it (the compaction) answers True.
    """
    written = created = False
    try:
        ledger = slug_dir / PRUNE_LEDGER_NAME
        try:
            if not stat.S_ISREG(os.lstat(ledger).st_mode):
                _note_fault(faults, _NOT_A_REGULAR_FILE)
                return False
        except FileNotFoundError:
            created = True
        try:
            fd = _open_locked_ledger(ledger, wait)
        except _LedgerNotRegular:
            # Swapped in after the lstat: as lasting as one found by it.
            _note_fault(faults, _NOT_A_REGULAR_FILE)
            return False
        except OSError as exc:
            # A symlink planted after the lstat (O_NOFOLLOW refuses it), or
            # any other failed open (a read-only ledger or file system, a
            # slug folder that cannot be written): the ledger was not opened.
            _note_fault(faults, _ledger_cause(exc))
            return False
        if fd is None:
            # A held lock, which clears on its own: nothing to report.
            return False
        try:
            before = os.fstat(fd).st_size
            data = line.encode("utf-8")
            # Each append reads the reader's window again (up to
            # `_PRUNE_LEDGER_KEEP_BYTES`) and flushes, once per reaped
            # folder. That is a cost only for a slug with thousands of aged
            # folders, and the hook runs async, so no session waits on it.
            tail = _read_ledger_tail(fd, before)
            if b"\n" + data in b"\n" + tail:
                return True
            if tail and not tail.endswith(b"\n"):
                data = b"\n" + data
            try:
                _write_all(fd, data)
                # The caller removes the session's folder next, so the line
                # must be on disk first: a crash would otherwise lose both.
                os.fsync(fd)
            except BaseException:
                # A short write (ENOSPC) would leave a partial line the next
                # append joins onto, and a line that could not be flushed is
                # not known to be kept; cut back to the last whole line.
                os.ftruncate(fd, before)
                raise
            if created:
                # The first line of a new ledger: its directory entry must be
                # on disk too, or a crash loses the file with the folder.
                _fsync_directory(ledger.parent)
            written = True
            if landed is not None:
                landed.append(True)
            size = os.fstat(fd).st_size
            if size > _PRUNE_LEDGER_COMPACT_BYTES:
                _compact_ledger(ledger, fd, size)
        finally:
            os.close(fd)
    except Exception as exc:
        # A LINE THAT WAS NOT WRITTEN (ENOSPC, EIO) answers False, so the
        # caller keeps the folder; a later step failing (the compaction)
        # after the line was written answers True.
        if not written:
            _note_fault(faults, _ledger_cause(exc))
        return written
    return True


def _note_fault(faults: list | None, cause: str) -> None:
    """Add `cause` to `faults` when the caller collects them."""
    if faults is not None:
        faults.append(cause)


def _record_pruned_session(
    slug_dir: Path, entry: Path, wait: bool = True, faults: list | None = None,
    landed: list | None = None,
) -> bool:
    """Record `entry`'s evidence in the slug's prune ledger before it is reaped.

    Never raises out of the hook. A failure a later sweep would meet again
    is added to `faults` for the sweep's one warning (`_warn_ledger_fault`);
    every other error is silent. Returns `_append_ledger_line`'s answer: False when the line was not written (the
    ledger could not be opened and locked, or the write failed), which keeps
    the folder for a later sweep. True when the line was written, the ledger
    already held it, or there is no line to write (no usable evidence);
    `landed` gets an item only in the first of those.
    """
    line = _pruned_session_line(entry)
    if line is None:
        return True
    return _append_ledger_line(slug_dir, line, wait, faults, landed)


def _dir_max_child_mtime(entry: Path, glob: str = "*.json") -> float | None:
    """
    Return the max mtime across children of `entry` matching `glob`.

    Generalized helper used by all three reapers:
    - tasks reaper passes `glob="*.json"` — platform `TaskUpdate` rewrites
      individual `{id}.json` files; only *.json entries carry the signal.
    - teams reaper passes `glob="*"` — the team dir holds config.json
      AND member subdirectories AND arbitrary future sidecars; any child
      touch indicates the team is live.
    - session reaper (`_reap_slug_dir`) passes `glob="*"` and ages the
      session dir by the newer of this result and the dir's own mtime — a
      journal append rewrites a child without moving the dir's mtime.

    Why max-child rather than parent-dir stat: POSIX in-place overwrite
    (e.g. `config.json` rewrite via write-then-rename-or-truncate) does
    NOT bump the parent directory's mtime — the parent's mtime only
    changes on create/unlink/rename of its entries. So a team dir whose
    config.json is rewritten in place but has no member subdirs created
    would false-reap on parent-dir mtime. Max-child mtime is the tight
    upper bound on "when was anything under this dir last touched."

    Return values (cycle-5 refinement):
    - `float`: either the max mtime of the children whose `lstat()`
      succeeded (an mtime at or below 0, from 1970 or earlier, is still an
      observation and is returned as is), OR the parent's
      `lstat().st_mtime` when the dir is legitimately empty (no children
      matched the glob).
    - `None` sentinel: "no child could be observed." Two triggers:
      (a) outer `entry.glob()` raised OSError AND parent `lstat()` also
      raised — we can't enumerate OR fall back; OR
      (b) children were seen but EVERY `child.lstat()` raised —
      distinguishable from empty-dir because we saw children.
      Callers MUST skip the entry on `None` rather than proceed to an age
      calculation that would collapse "can't observe" into "use parent
      mtime" (a false-reap risk under permission regressions). The tasks
      and teams reapers count the entry as skipped; the session reaper
      keeps the dir and counts nothing. The empty-dir case keeps the old
      semantic (fall back to parent mtime so stale empty dirs still age
      out).

    Fail-open: never raises. Returns a valid mtime or `None` in every
    branch. The parent-stat fallback uses `lstat()` (symlink-own
    semantics) for defense-in-isolation against callers that might
    forget an `is_symlink` guard — cycle-2 F2 pattern.

    Args:
        entry: Directory to probe.
        glob: Glob pattern selecting which children to consult. Default
            `"*.json"` matches the tasks-reaper convention; the teams and
            session reapers pass `"*"` to walk all children.

    Returns:
        Max child mtime, or parent mtime on empty-dir, or `None` sentinel
        when age cannot be determined (see above).
    """
    latest = None
    saw_any_child = False
    try:
        for child in entry.glob(glob):
            saw_any_child = True
            try:
                # lstat() uses symlink-own semantics (no dereference). A
                # symlink child (attacker-planted `tasks/{real-dir}/x.json`
                # → `/var/log/syslog`) must NOT be allowed to pin the
                # parent's effective mtime to an arbitrary target; the
                # link's own mtime is the correct signal.
                # Path.stat(follow_symlinks=False) is equivalent at the
                # 3.12 floor; lstat is kept as the established form here.
                mtime = child.lstat().st_mtime
            except OSError:
                continue
            latest = mtime if latest is None else max(latest, mtime)
    except OSError:
        pass
    # Any observed child answers, whatever its value: an mtime at or below 0
    # (1970 or earlier) is an observation, not a failure to observe.
    if latest is not None:
        return latest
    # No child observed. Two distinct scenarios:
    # - saw_any_child=False: legitimately empty (or outer glob raised
    #   before yielding). Fall back to parent mtime so stale empties age
    #   out — the intended empty-dir semantic.
    # - saw_any_child=True: we saw children but every child.lstat()
    #   raised. Collapsing this into "use parent mtime" would lose the
    #   signal that we CAN'T observe the dir. Return sentinel so the
    #   caller skips instead of false-reaping under a permission skew.
    if saw_any_child:
        return None
    try:
        # lstat (not stat) — cycle-5 defensive-in-isolation: the caller
        # already filters symlinks via is_symlink before calling us, but
        # using lstat here makes the helper safe even when called in
        # isolation (e.g. from future consumers that forget the guard).
        return entry.lstat().st_mtime
    except OSError:
        # Can neither observe children nor the parent — sentinel.
        return None


def cleanup_old_teams(
    current_team_name: str,
    teams_base_dir: str | None = None,
    max_age_days: int = _SESSION_MAX_AGE_DAYS,
) -> tuple[int, int]:
    """
    Remove stale team directories under ~/.claude/teams/ (issue #412 Fix B).

    Three defense layers:
    1. Name-pattern gate — only directories matching `_TEAM_NAME_PATTERN`
       (`^pact-[a-f0-9-]+$`) are candidates. This gate is DELIBERATELY
       NARROWER than `generate_team_name`'s current `session-<id8>` output:
       after the `pact-<id8>` -> `session-<id8>` migration the platform
       owns teardown of its own `session-*` namespace, so this reaper must
       NEVER reap live `session-*` dirs (widening `^pact-` to match
       `session-*` would arm `shutil.rmtree` against platform-owned dirs).
       See the "Reaper coupling" note on `generate_team_name` in
       shared/pact_context.py. Non-PACT writers that create
       `~/.claude/teams/foo-bar/` are out of scope: `~/.claude/teams/` is
       shared space, not PACT-owned space.
    2. Current-team skip — exact-match skip of `current_team_name`.
    3. Fail-closed on empty `current_team_name` — returns (0, 0) without
       reaping anything. An empty skip key combined with a permissive
       name filter would be catastrophic; the guard is belt-and-suspenders
       against a callsite bug even though layer (1) already filters.

    Age probe walks child mtimes via `_dir_max_child_mtime(entry, glob="*")`.
    Parent-dir mtime is wrong here: POSIX in-place overwrites (e.g.
    `config.json` rewritten without rename/unlink) do NOT bump the
    parent's mtime — only create/unlink/rename of entries does. Walking
    ALL children ("*") covers both the config.json-rewrite case AND the
    SubagentStart member-subdir creation case, giving a tight upper
    bound on "when was this team dir last touched."

    Best-effort: never raises. Swallows OSError per-entry and outer.

    Args:
        current_team_name: Current session's team_name from
            pact_context.get_team_name(). MUST be non-empty.
        teams_base_dir: Override for base directory (testing). Defaults
            to ~/.claude/teams.
        max_age_days: TTL in days (default: 30).

    Returns:
        (reaped, skipped) — `reaped` counts directories the TTL predicate
        selected and passed to `shutil.rmtree(..., ignore_errors=True)`;
        because `ignore_errors=True` swallows permission/EBUSY failures,
        `reaped` is attempted-deletions, NOT verified-deletions. `skipped`
        counts entries where stat/rmtree raised OSError before the rmtree
        dispatch (i.e. the TTL probe itself failed).
    """
    if not current_team_name:
        return 0, 0

    if teams_base_dir is None:
        teams_base_dir = str(get_claude_config_dir() / "teams")
    base = Path(teams_base_dir)
    if not base.exists():
        return 0, 0

    reaped = 0
    skipped = 0
    try:
        for entry in base.iterdir():
            # Skip symlinks (live or dangling) — is_symlink uses lstat
            # semantics, short-circuiting before is_dir (which follows
            # symlinks). Prevents a planted link from pinning alive or
            # leaking mtime information about its target.
            if entry.is_symlink():
                continue
            if not entry.is_dir():
                continue
            # Name-shape gate: only touch `pact-`-prefixed team dirs
            # (legacy/orphaned). DELIBERATELY narrower than
            # generate_team_name's current `session-<id8>` output: the
            # platform owns teardown of its own `session-*` namespace, so
            # this reaper must NEVER reap them (do NOT widen `^pact-` to
            # match `session-*`). Non-matching entries belong to other
            # tooling and are out of scope for this reaper.
            if not _TEAM_NAME_PATTERN.match(entry.name):
                continue
            # Case-insensitive skip (cycle-5 defensive): pact_context's
            # `get_team_name()` lowercases its return value and the
            # generate_team_name INVARIANT pins lowercase, so byte-exact
            # compare is correct-by-coincidence today. `.lower()` on both
            # sides tolerates future drift in either producer without a
            # silent reap of the current session's dir.
            if entry.name.lower() == current_team_name.lower():
                continue
            try:
                mtime = _dir_max_child_mtime(entry, glob="*")
                # Cycle-5 sentinel check: `None` means the helper couldn't
                # determine the dir's effective age (all child stats
                # raised, or glob + parent lstat both raised). Treat as
                # "cannot observe" → skipped; do NOT proceed to the age
                # calculation (which would TypeError on None anyway, but
                # an explicit guard makes the invariant self-documenting).
                if mtime is None:
                    skipped += 1
                    continue
                age_days = (time.time() - mtime) / 86400
                if age_days > max_age_days:
                    shutil.rmtree(entry, ignore_errors=True)
                    reaped += 1
            except OSError:
                skipped += 1
                continue
    except OSError:
        pass
    return reaped, skipped


def cleanup_old_tasks(
    skip_names: set[str],
    tasks_base_dir: str | None = None,
    max_age_days: int = _SESSION_MAX_AGE_DAYS,
) -> tuple[int, int]:
    """
    Remove stale task subdirectories under ~/.claude/tasks/ (issue #412 Fix B).

    Skips every entry whose name is in `skip_names`. Fails closed —
    returns (0, 0) if `skip_names` is empty or contains only blank
    strings. Per-entry mtime is probed via
    `_dir_max_child_mtime(entry, glob="*.json")` because platform writes
    update individual `{id}.json` files without bumping the parent dir's
    mtime.

    Best-effort: never raises. Swallows OSError per-entry and outer.

    Args:
        skip_names: Set of current-session names to preserve. Must
            contain at least one non-blank entry. Caller assembles
            {team_name, task_list_id, session_id} filtering empties.
        tasks_base_dir: Override for base directory (testing). Defaults
            to ~/.claude/tasks.
        max_age_days: TTL in days (default: 30).

    Returns:
        (reaped, skipped) — same semantics as cleanup_old_teams: `reaped`
        is attempted-deletions (rmtree called with ignore_errors=True, so
        failures are silent), `skipped` is entries where the TTL probe or
        rmtree dispatch itself raised OSError.
    """
    if not skip_names or all(not n for n in skip_names):
        return 0, 0

    if tasks_base_dir is None:
        tasks_base_dir = str(get_claude_config_dir() / "tasks")
    base = Path(tasks_base_dir)
    if not base.exists():
        return 0, 0

    reaped = 0
    skipped = 0
    try:
        for entry in base.iterdir():
            # Skip symlinks (live or dangling) — is_symlink uses lstat
            # semantics, short-circuiting before is_dir (which follows
            # symlinks). Prevents a planted link from pinning alive or
            # leaking mtime information about its target.
            if entry.is_symlink():
                continue
            if not entry.is_dir():
                continue
            if entry.name in skip_names:
                continue
            try:
                mtime = _dir_max_child_mtime(entry, glob="*.json")
                # Cycle-5 sentinel check: `None` means the helper couldn't
                # determine the dir's effective age. Skip rather than
                # false-reap under a permission regression.
                if mtime is None:
                    skipped += 1
                    continue
                age_days = (time.time() - mtime) / 86400
                if age_days > max_age_days:
                    shutil.rmtree(entry, ignore_errors=True)
                    reaped += 1
            except OSError:
                skipped += 1
                continue
    except OSError:
        pass
    return reaped, skipped


_LOCK_RECORD_MAX_BYTES = 256


def _read_lock_record(source) -> dict:
    """The holder record pact_wait writes at the start of a watcher lock file
    (a path, read without locking, or a held descriptor), or {} when it
    cannot be read as a JSON object."""
    try:
        if isinstance(source, int):
            raw = os.pread(source, _LOCK_RECORD_MAX_BYTES, 0)
        else:
            flags = (
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NONBLOCK", 0)
            )
            fd = os.open(source, flags)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    return {}
                raw = os.read(fd, _LOCK_RECORD_MAX_BYTES)
            finally:
                os.close(fd)
        record = json.JSONDecoder().raw_decode(raw.decode("utf-8"))[0]
    except (OSError, ValueError, RecursionError):
        return {}
    return record if isinstance(record, dict) else {}


def _watch_ended(record: dict) -> bool:
    """True iff the record's numeric 'until' is in the past. A record with no
    usable until falls back to the age rule."""
    until = record.get("until")
    return (
        isinstance(until, (int, float))
        and not isinstance(until, bool)
        and until < time.time()
    )


def cleanup_old_filler_state(
    state_base_dir: str | None = None,
    max_age_days: int = _FILLER_STATE_MAX_AGE_DAYS,
) -> tuple[int, int]:
    """
    Remove stale filler-gradient, acceptance-stall, and watcher-lock files under
    <config>/pact-filler-state/.

    The root is PACT-OWNED — wait_filler_gate.py, acceptance_stall_gate.py,
    and pact_wait.py create files there — so unlike cleanup_old_teams there is
    NO name-pattern gate: every regular file in the root is covered state.
    What stays guarded:
    - Symlinks are skipped (lstat semantics via `entry.is_symlink()`):
      a planted link is never followed and never unlinked.
    - Non-file entries are skipped, never rmtree'd: this reaper owns
      FILES, and a directory inside the root is not ours by
      construction, so it is left entirely alone rather than recursed.
    - Age probe is the FILE's own mtime: state_file writes replace the
      file atomically on every update, so mtime tracks the last touch
      exactly — no child-mtime walk is needed (unlike the teams reaper).
    - Watcher locks (`wait-*.lock`) have their own, shorter TTL: the smaller
      of `max_age_days` and `_WATCHER_LOCK_MAX_AGE_DAYS`, or none once the
      holder record's `until` has passed. One younger than the TTL whose
      record names no passed `until` is left alone without being locked, so
      this reaper never makes a watcher arming at the same moment see its
      lock as held (its record is read, without a lock, to learn `until`).
      One past the TTL or its `until` is
      reaped only while holding its own inode's nonblocking flock. A live
      holder skips cleanup; after acquiring, the reaper rechecks that the
      pathname still names the same regular file and that it is still past
      the TTL before unlinking. This prevents a stale pathname from being
      removed beneath a live watcher and recreated for a second lock.

    Best-effort: never raises. Swallows OSError per-entry and outer.

    Args:
        state_base_dir: Override for the base directory (testing).
            Defaults to <config>/pact-filler-state.
        max_age_days: TTL in days (default: 30); watcher locks use the
            smaller of this and one day.

    Returns:
        (reaped, skipped) — `reaped` counts attempted unlinks,
        `skipped` counts live watcher locks, watcher-lock names that are no
        regular file (a directory or a symlink, also one found so under
        the lock), and regular files whose lock, identity, or age probe
        failed.
    """
    if state_base_dir is None:
        state_base_dir = os.path.join(
            str(get_claude_config_dir()), _FILLER_STATE_DIRNAME
        )
    base = Path(state_base_dir)
    if not base.exists():
        return 0, 0

    reaped = 0
    skipped = 0
    lock_max_age_days = min(max_age_days, _WATCHER_LOCK_MAX_AGE_DAYS)
    try:
        for entry in base.iterdir():
            # Skip symlinks (live or dangling) — same lstat-first
            # discipline as cleanup_old_teams; see its comment.
            is_watcher_lock = (
                entry.name.startswith("wait-") and entry.name.endswith(".lock")
            )
            if entry.is_symlink() or not entry.is_file():
                # A watcher lock name that is no regular file is left alone
                # and counted; any other such entry is left alone silently.
                skipped += is_watcher_lock
                continue
            if is_watcher_lock:
                try:
                    unlocked_age_days = (
                        time.time() - entry.stat(follow_symlinks=False).st_mtime
                    ) / 86400
                    # A lock whose recorded watch deadline has passed is
                    # reaped at any age, once unheld; otherwise the age rule.
                    if unlocked_age_days <= lock_max_age_days and not (
                        _watch_ended(_read_lock_record(entry))
                    ):
                        continue
                    with state_file.hold_lock_nonblocking(
                        entry, base, create=False
                    ) as lock_fd:
                        locked = os.fstat(lock_fd)
                        current = entry.stat(follow_symlinks=False)
                        if not stat.S_ISREG(locked.st_mode) or not stat.S_ISREG(
                            current.st_mode
                        ):
                            skipped += 1
                            continue
                        if (locked.st_dev, locked.st_ino) != (
                            current.st_dev,
                            current.st_ino,
                        ):
                            skipped += 1
                            continue
                        age_days = (time.time() - locked.st_mtime) / 86400
                        if age_days > lock_max_age_days or _watch_ended(
                            _read_lock_record(lock_fd)
                        ):
                            entry.unlink()
                            reaped += 1
                except state_file.AlreadyLocked:
                    skipped += 1
                except OSError:
                    skipped += 1
                continue
            try:
                age_days = (time.time() - entry.stat().st_mtime) / 86400
                if age_days > max_age_days:
                    entry.unlink()
                    reaped += 1
            except OSError:
                skipped += 1
                continue
    except OSError:
        pass
    return reaped, skipped


def _assemble_tasks_skip_set(
    team_name: str,
    task_list_id: str,
    session_id: str,
) -> set[str]:
    """
    Build the skip-set for `cleanup_old_tasks` from the three platform-
    key channels that can address `~/.claude/tasks/{name}/`.

    The three channels:
    - `team_name` — PACT canonical (from pact_context.get_team_name()).
      Bounded by the `generate_team_name` producer-side filter, but a
      non-PACT writer or future producer drift could still leak unsafe
      values, so the same allowlist applies (cycle-7 symmetry).
    - `task_list_id` — user-controlled env var `CLAUDE_CODE_TASK_LIST_ID`
      (platform-sourced). The positive-regex allowlist prevents a
      crafted value from bypassing the skip-set via unicode line
      terminators or path separators. Per PR #426 cycle-1 finding
      (patterns_path_name_fallback_escape) — the allowlist matches
      real-world task_list_id shapes (hex, uuid, alphanumeric ids)
      while rejecting dots, slashes, null bytes, and control chars
      by construction.
    - `session_id` — bare Claude Code fallback per
      `task_utils.get_task_list` (platform-sourced via SessionStart
      stdin). Flows through the SAME allowlist as `task_list_id`
      (cycle-5 symmetry) — defense-in-depth should not asymmetrically
      trust one channel.

    Fail-discard on allowlist mismatch: a failing value is silently
    dropped. The skip-set is ADDITIVE — missing a skip entry means we
    fall back to the other keys that DID pass, so discarding is
    strictly safer than trusting an untrusted value as a path key.
    Empty-string members are pruned by `discard("")`, so the caller
    does not need to pre-filter empties.

    Extracted from `main()` for direct unit testability — the function
    takes only primitives and returns a deterministic set, so callers
    can assert skip-set contents without mocking the session context.

    Args:
        team_name: Raw team_name from pact_context. May be empty.
        task_list_id: Raw CLAUDE_CODE_TASK_LIST_ID env var. May be empty.
        session_id: Raw session_id from pact_context. May be empty.

    Returns:
        The skip-set, with empty strings and allowlist-failing values
        removed. Caller treats a non-empty return as "the tasks reaper
        is safe to run"; empty means "all channels short-circuited or
        failed — do NOT run the tasks reaper" (fail-closed).
    """
    safe_team_name = team_name if is_safe_path_component(team_name) else ""
    safe_task_list_id = (
        task_list_id if is_safe_path_component(task_list_id) else ""
    )
    safe_session_id = session_id if is_safe_path_component(session_id) else ""
    skip_names = {safe_team_name, safe_task_list_id, safe_session_id}
    skip_names.discard("")
    return skip_names


def _is_safe_team_segment(team: str) -> bool:
    """Return True iff ``team`` is a single safe path component — usable to build
    a ``teams/<team>`` path without raising or escaping the teams root.

    The ``@team`` half of a registry value is SELF-ASSERTED and unsanitized (only
    the name half is sanitized at write, since team is config-validated on read),
    so a garbled/adversarial value could carry a NUL byte (an ``os.stat``/``open``
    syscall rejects it with ``ValueError: embedded null byte``; ``Path.is_dir()``
    only swallows it since Python 3.12), a path separator, or a ``..`` traversal
    that resolves to a real directory and is wrongly KEPT on every Python version.
    Legitimate team names are single lowercase-hex components (``pact-<hex>``, per
    ``generate_team_name``), so reject: empty, any C0 control char / DEL / NUL,
    ``/`` or ``\\``, and the traversal segments ``.`` / ``..``. Never raises.
    """
    if not team:
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in team):
        return False
    if "/" in team or "\\" in team:
        return False
    if team in (".", ".."):
        return False
    return True


def _prune_registry_dead_teams(
    registry_path: Path | None = None,
    teams_dir: Path | None = None,
) -> int:
    """Prune self-registration registry lines whose ``@team`` is no longer a
    live team directory under ``~/.claude/teams/``.

    The registry (``~/.claude/pact-sessions/.teammate-registry.jsonl``) grows one
    line per teammate per session. Last-wins-on-read makes stale lines harmless
    to correctness, but they accumulate, so SessionEnd drops the lines whose team
    has already been reaped — keeping the file bounded. A line is KEPT when its
    value's ``@team`` still has a directory under teams_dir; everything else
    (lines for reaped teams, malformed lines, lines with no ``@``, lines whose
    ``@team`` is not a safe single path segment) is dropped.

    Best-effort: never raises. The self-asserted ``@team`` is validated as a safe
    single path segment (``_is_safe_team_segment``) BEFORE any ``teams/<team>``
    path build, so a garbled/adversarial value cannot raise (e.g. a NUL byte) or
    escape the teams root. A missing registry / unreadable file / non-UTF-8
    content / write race is swallowed (the hook-fail-open invariant; a stale
    line is harmless). The
    rewrite preserves 0o600 and goes via a temp file renamed into place, so the
    registry is never open for writing: a failed write leaves the original
    intact, and a planted symlink cannot redirect it.

    Args:
        registry_path: the registry file. Defaults to the shared get_registry_path().
        teams_dir: the live-teams root. Defaults to ~/.claude/teams.

    Returns:
        Number of lines pruned (0 if the file is absent, the teams root cannot
        be observed, or nothing was stale).
    """
    if registry_path is None:
        registry_path = _get_registry_path()
    if teams_dir is None:
        teams_dir = get_claude_config_dir() / "teams"
    # SAFETY GUARANTEE 1 of 6 — the unobservable root. Absence or
    # unreadability of the teams root is NOT evidence that its teams are dead,
    # so a root this function cannot stat returns 0 and prunes nothing.
    #
    # os.stat rather than a directory PREDICATE: `Path.is_dir()` swallows
    # OSError INTERNALLY and returns False, so on a root the process cannot
    # traverse it would report every live team as dead from a call that never
    # raised — no exception, nothing for an `except` below to catch.
    #
    # NOT the idiom in `cleanup_old_teams` / `cleanup_old_tasks`, despite the
    # resemblance: those two survive an unenumerable root only because they
    # call `iterdir()`, which RAISES into their outer `except OSError`. This
    # function stats children one at a time, so no backstop fires and the
    # refusal has to be explicit.
    try:
        st = os.stat(teams_dir)
    except OSError:
        return 0  # cannot observe the teams root → prune nothing
    # SAFETY GUARANTEE 2 of 6 — a root that exists but is not a directory.
    # stat reports that a thing EXISTS, not that it is a directory: on a
    # plain-file root every per-entry stat below raises ENOTDIR, which is a
    # statement about a PATH COMPONENT rather than about the leaf, and reading
    # it as "that team is gone" empties the registry.
    #
    # What this line holds that guarantee 6 does not: ORDERING. Guarantee 6
    # catches the same ENOTDIR per entry, so no assertion on `pruned` or on
    # the file's contents can tell the two apart — delete this line and a
    # plain-file root still prunes nothing. What changes is that the registry
    # gets READ first. Refusing an unusable root before touching the file is
    # the property, and only a spy on the read can see it.
    if not stat.S_ISDIR(st.st_mode):
        return 0  # not a directory → the per-entry probes below are meaningless

    try:
        # SAFETY GUARANTEE 4 of 6 — a DELIBERATE symlink at the registry path
        # is refused here, before any write. Do not delete this as redundant
        # with the rewrite below: `os.replace` REPLACES a symlink rather than
        # refusing it, so without this line a user's deliberate link would be
        # silently swapped for a regular file.
        if not registry_path.exists() or registry_path.is_symlink():
            return 0
        raw = registry_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        # SAFETY GUARANTEE 5 of 6 — a registry that is not valid UTF-8.
        # UnicodeDecodeError is named explicitly because it subclasses
        # ValueError, NOT OSError — without it, a registry holding invalid
        # UTF-8 raises straight out of a function whose contract is
        # never-raises. A half-written registry is a live possibility: the
        # rewrite below used to truncate in place, which could leave a
        # severed multi-byte sequence. Do not widen this to ValueError; a
        # corrupt registry is UNOBSERVABLE, not stale, so it prunes nothing.
        return 0

    kept_lines: list[str] = []
    pruned = 0
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        keep = False
        try:
            obj = json.loads(stripped)
            value = obj.get("value") if isinstance(obj, dict) else None
            if isinstance(value, str) and "@" in value:
                team = value.partition("@")[2]
                # Validate the self-asserted @team is a single safe path segment
                # BEFORE building an FS path: a garbled/adversarial @team (NUL,
                # control char, slash, '..') must never raise out of the prune
                # (honor the never-raises contract) nor build an uncontained
                # teams/<team> path.
                if _is_safe_team_segment(team):
                    try:
                        os.stat(teams_dir / team)
                        keep = True
                    except FileNotFoundError:
                        keep = False  # verified dead under this root
                    except OSError:
                        # SAFETY GUARANTEE 6 of 6 — an unobservable TEAM.
                        # One deletable unit, one property, one failure
                        # direction: delete it or turn it into `keep = False`
                        # and a team we cannot see becomes a team we call dead,
                        # dropping a live registration.
                        #
                        # PermissionError is an OSError and so is
                        # NotADirectoryError. Neither may reach the handler
                        # below, which would turn "I cannot tell" back into
                        # "drop it". Bail out instead, pruning nothing.
                        return 0
        except (ValueError, RecursionError):
            # Malformed JSON only, a line nested too deep to parse included.
            # Do NOT widen this back to OSError: that is the route by which
            # an unobservable team becomes a dropped line.
            keep = False
        if keep:
            kept_lines.append(stripped)
        else:
            pruned += 1

    if pruned == 0:
        return 0  # nothing stale → leave the file untouched (no needless rewrite)

    # Write a sibling temp and rename it into place: the registry is NEVER
    # open for writing, so there is no window in which it exists empty on
    # disk. Writing in place with O_TRUNC truncated at OPEN, so a failing
    # write (ENOSPC, EDQUOT, EIO — no adversary needed) left 0 bytes behind
    # and still returned 0, reporting "nothing pruned" over a destroyed file.
    #
    # SAFETY GUARANTEE 3 of 6 — the explicit 0600. os.replace does NOT
    # preserve the destination's mode, so whatever the TEMP carries becomes the
    # registry's. O_CREAT's mode argument sets 0600 here, but it is masked by
    # the process umask: at umask 022 the two agree and the fchmod changes
    # nothing, at umask 200 the mode argument alone yields 0400. The fchmod is
    # what makes the guarantee umask-INDEPENDENT — it is not what provides
    # 0600 in the normal case.
    #
    # Symlinks: O_CREAT|O_EXCL refuses to open one, and rename operates on the
    # link rather than its target, so a link planted here cannot redirect the
    # write. A deliberate link is refused earlier, at guarantee 4.
    tmp_path = registry_path.with_name(f"{registry_path.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.fchmod(fd, 0o600)
            payload = ("\n".join(kept_lines) + "\n") if kept_lines else ""
            _write_all(fd, payload.encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp_path, registry_path)
    except OSError:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass  # cleanup is best-effort; the registry is intact either way
        return 0  # never raise; the original file is untouched

    return pruned


def main():
    try:
        try:
            input_data = json.load(sys.stdin)
        except (json.JSONDecodeError, RecursionError):
            input_data = {}

        pact_context.init(input_data)
        project_slug = get_project_slug()
        current_session_id = get_session_id()

        # Safety-net: warn if open PR detected but pause-mode wasn't run.
        # Returns a warning string (or None) so we can emit a single
        # session_end event with an optional `warning=` field.
        # The check has its own try: a fault in it (a corrupt journal or task
        # record, say) must not skip the session_end write and the cleanup
        # below.
        tasks = get_task_list()
        try:
            warning = check_unpaused_pr(
                tasks=tasks,
                project_slug=project_slug,
            )
        except Exception as e:
            print(f"Hook warning (session_end PR check): {e}", file=sys.stderr)
            warning = None

        # Write a single session_end event to the journal (best-effort).
        # Wrapped in its own try/except so a journal failure does not skip
        # the cleanup steps that follow.
        try:
            event_kwargs = {"warning": warning} if warning else {}
            append_event(make_event("session_end", **event_kwargs))
        except Exception as e:
            print(f"Hook warning (session_end journal): {e}", file=sys.stderr)

        # Clean up stale session directories (dual TTL: 30d active, 180d
        # paused or refreshed)
        cleanup_old_sessions(
            project_slug=project_slug,
            current_session_id=current_session_id,
            old_slug=Path(get_project_dir()).name,
        )

        # Clean up stale ~/.claude/teams/ and ~/.claude/tasks/ (#412 Fix B).
        # Callsite short-circuit on empty team_name is the belt-and-suspenders
        # layer around the internal fail-closed guard.
        current_team_name = get_team_name()

        # Registry cleanup: SessionEnd also prunes the self-registration
        # registry (~/.claude/pact-sessions/.teammate-registry.jsonl), dropping
        # lines whose @team no longer has a live directory under ~/.claude/teams/.
        # The registry grows one line per teammate per session; last-wins-on-read
        # keeps stale lines harmless to correctness, but they accumulate, so the
        # prune (after the teams reaper, so reaped teams are already gone) keeps
        # the file bounded. Best-effort + fail-safe: a missing file / write race
        # is swallowed and never blocks session termination. (Run AFTER
        # cleanup_old_teams so a team reaped this run is also pruned here.)

        teams_r, teams_s = 0, 0
        tasks_r, tasks_s = 0, 0
        teams_reaper_ran = False
        tasks_reaper_ran = False
        if current_team_name:
            teams_r, teams_s = cleanup_old_teams(
                current_team_name=current_team_name,
            )
            teams_reaper_ran = True

        _prune_registry_dead_teams()

        # Filler-gradient counter files (issue #1657): one per session_id
        # under pact-filler-state/, TTL-reaped here. The current session's
        # file needs no skip entry — every write atomically replaces it,
        # so its mtime is always fresh. Counts surface on stderr only
        # when something was reaped: the cleanup_summary journal schema
        # pins its exact field set, and extending it would touch
        # shared/session_journal.py, which is outside this change's scope.
        filler_r, _filler_s = cleanup_old_filler_state()
        if filler_r:
            print(
                f"session_end: reaped {filler_r} stale filler-state "
                f"counter file(s)",
                file=sys.stderr,
            )

        # Assemble skip-set via the module-level helper — see
        # `_assemble_tasks_skip_set` for the full rationale on the three
        # platform-key channels and the positive-regex allowlist. The
        # helper takes only primitives so it's directly unit-testable
        # without mocking the session context.
        skip_names = _assemble_tasks_skip_set(
            team_name=current_team_name,
            task_list_id=os.environ.get("CLAUDE_CODE_TASK_LIST_ID", ""),
            session_id=current_session_id or "",
        )
        if skip_names:
            tasks_r, tasks_s = cleanup_old_tasks(
                skip_names=skip_names,
            )
            tasks_reaper_ran = True

        # Best-effort audit record for the reapers. A journal write
        # failure does not undo the cleanup that already happened.
        # `teams_ran`/`tasks_ran` discriminate "reaper executed and
        # found nothing" (True, 0/0) from "reaper short-circuited at
        # callsite" (False, 0/0) per side — otherwise the two states
        # are indistinguishable in the journal. Cycle-8 replaces the
        # older single `reaper_ran` bool with per-reaper bools so an
        # auditor can tell WHICH side short-circuited. Likewise
        # `teams_ttl_days`/`tasks_ttl_days` replace the single
        # `ttl_days` — currently both default to `_SESSION_MAX_AGE_DAYS`
        # but the split future-proofs against TTL divergence (e.g. if
        # the tasks reaper ever gets a dual-TTL like cleanup_old_sessions).
        try:
            append_event(make_event(
                "cleanup_summary",
                teams_reaped=teams_r,
                teams_skipped=teams_s,
                tasks_reaped=tasks_r,
                tasks_skipped=tasks_s,
                teams_ttl_days=_SESSION_MAX_AGE_DAYS,
                tasks_ttl_days=_SESSION_MAX_AGE_DAYS,
                teams_ran=teams_reaper_ran,
                tasks_ran=tasks_reaper_ran,
            ))
        except Exception as e:
            print(f"Hook warning (cleanup_summary journal): {e}", file=sys.stderr)

        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    except Exception as e:
        print(f"Hook warning (session_end): {e}", file=sys.stderr)
        print(hook_error_json("session_end", e))
        sys.exit(0)


if __name__ == "__main__":
    main()
