"""
Location: pact-plugin/hooks/shared/failure_log.py
Summary: Bounded ring buffer log for hook failures that cannot use the
         normal per-session journal path.
Used by: session_init.py (R3 malformed-stdin gate) to record failures that
         leave no per-session directory, giving post-hoc observability across
         ALL affected sessions (team-lead and teammates) without risking an
         unreapable `unknown-{hex}/` directory leak; pin_caps_gate.py
         (_FAIL_BASELINE_READ, _FAIL_DECISION, _FAIL_UNEXPECTED); and
         task_lifecycle_gate.py, through shared/frame_role.note_deferral, for
         a lead-side handoff emit deferred because the session context is not
         yet persisted (agent_handoff_emitter.py writes no entry).

The normal session_journal.py writes into a per-session directory keyed by
session_id. When session_init.py hits a malformed-stdin path it has no
valid session_id: creating a synthetic `unknown-{hex}/` directory would leak
indefinitely because session_end.cleanup_old_sessions filters on
_UUID_PATTERN and will never reap an "unknown-*" slug. PR #390 R3 chose to
drop the session_start anchor entirely rather than leak disk — at the cost
of leaving no persistent record that the hook even fired. That loss is
especially painful for teammate sessions, whose first-message context is
never seen by the user; a silent teammate degradation would only surface as
downstream wrongness whose cause could not be traced back to the hook.

This file is that post-hoc record. A small bounded ring buffer at a fixed
global path — underscore-prefixed so cleanup_old_sessions never matches it —
captures one JSONL line per failure with just enough fields to detect
patterns (timestamp, classification, truncated error, cwd, source) without
leaking sensitive payload content.

Fail-open invariant (SACROSANCT): append_failure MUST NEVER raise. The log
exists to observe session_init failures, not create new ones. Every write
path is wrapped in a top-level try/except that swallows ALL exceptions and
returns cleanly — lock timeouts, OSError, JSON encode failures, any unknown
exception class. The call site in session_init.py adds its own
belt-and-suspenders try/except for defense in depth.

Rotation: read all → keep last (MAX_ENTRIES - 1) → append new → write back,
under an exclusive `file_lock` from claude_md_manager. The file is small
(~10KB max at 100 entries × ~100 bytes/entry), so a full rewrite is cheap
and the semantics are trivially correct. This is structurally different
from session_journal's O_APPEND path — a ring buffer cannot append blindly
without losing the oldest entry.

File location: ~/.claude/pact-sessions/_session_init_failures.log
Permissions: 0o600 (owner read/write only); parent directory 0o700.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .claude_md_manager import file_lock
from .paths import get_claude_config_dir


# Locked decision: global log at the pact-sessions root. Underscore prefix
# prevents cleanup_old_sessions from reaping it (that reaper filters on
# _UUID_PATTERN, which "_session_init_failures.log" never matches).
# Accessor (B1) — resolves $CLAUDE_CONFIG_DIR at CALL time (avoids the
# import-time freeze; consumers call get_failure_log_path()).
def get_failure_log_path() -> Path:
    return (
        get_claude_config_dir() / "pact-sessions" / "_session_init_failures.log"
    )

# Bounded ring buffer cap: large enough to see a multi-day failure pattern,
# small enough that read-truncate-write stays fast (~10KB file at steady state).
MAX_ENTRIES = 100

# Error field truncation limit. Bounds entry size and prevents a pathological
# exception message (e.g., a huge stdin echoed back) from blowing up the log.
_ERROR_MAX_CHARS = 200


def _same_entry(line: str, record: dict[str, Any]) -> bool:
    """True when the stored JSONL line has the record's classification and
    dedupe_key."""
    try:
        entry = json.loads(line)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return False
    return (
        isinstance(entry, dict)
        and entry.get("classification") == record["classification"]
        and entry.get("dedupe_key") == record["dedupe_key"]
    )


def append_failure(
    classification: str,
    error: str | None,
    cwd: str | None = None,
    source: str | None = None,
    dedupe_key: str | None = None,
) -> None:
    """
    Append a hook failure record to the ring buffer log.

    Record fields:
        ts             — ISO 8601 UTC timestamp (matches session_journal)
        classification — enum string identifying the failure kind
                         (e.g. "malformed_json", "missing_session_id",
                         "non_string_session_id", "empty_session_id",
                         "sentinel_session_id", "other" from session_init;
                         "pin_caps_gate_baseline_read",
                         "pin_caps_gate_decision",
                         "pin_caps_gate_unexpected" from pin_caps_gate;
                         "handoff_emit_deferred" from task_lifecycle_gate,
                         through frame_role.note_deferral)
        error          — free-form error detail, truncated to 200 chars;
                         None is tolerated and normalized to an empty string
        cwd            — current working directory (optional)
        source         — caller-chosen hint (optional): the session source
                         ("startup", "resume", "compact") from session_init,
                         the tool name from pin_caps_gate
        dedupe_key     — sha256 hex of the caller's dedupe key; present only
                         when one was given

    Rotation: reads the existing log, keeps the most recent
    (MAX_ENTRIES - 1) entries, appends the new record, and writes the full
    result back under an exclusive `file_lock`. The file stays bounded.

    Fail-open contract: returns None on success AND on any failure. Never
    raises. Lock timeouts, missing directories, disk errors, JSON encode
    failures, and malformed existing content are all swallowed silently.
    The log exists to observe hook failures, not create new ones.

    Args:
        classification: Short enum string identifying the failure kind.
        error: Human-readable error detail. Truncated to 200 chars.
               None is tolerated and recorded as an empty string — call
               sites may occasionally pass None unintentionally, and the
               ring buffer handles it gracefully rather than raising.
        cwd: Current working directory at the time of failure (optional).
        source: Caller-chosen hint (optional): session_init passes the
                session source, pin_caps_gate the tool name; note_deferral
                leaves it unset and puts the hook name in error.
        dedupe_key: When given, the record stores its sha256 hex as
                "dedupe_key", and nothing is appended if an entry that this
                append's rotation keeps already has this classification and
                that dedupe_key. The full key is
                hashed, never a truncated copy. The check runs under the same
                lock as the append, so concurrent callers log once. None
                appends every call.
    """
    try:
        # Construct the record up front so any formatting failure (unlikely
        # with these field types, but defensive) is caught by the outer
        # except and drops the append cleanly rather than propagating.
        # All free-form string fields are bounded by _ERROR_MAX_CHARS so a
        # pathological cwd, source, or error cannot blow up the log size
        # (#366 R5 L1). None values pass through unchanged so the JSON
        # representation stays null instead of empty string — the original
        # cwd/source contract is Optional[str] and call sites distinguish
        # "not provided" from "empty string".
        record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "classification": classification,
            "error": (error or "")[:_ERROR_MAX_CHARS],
            "cwd": cwd[:_ERROR_MAX_CHARS] if cwd is not None else None,
            "source": source[:_ERROR_MAX_CHARS] if source is not None else None,
        }
        if dedupe_key is not None:
            record["dedupe_key"] = hashlib.sha256(
                dedupe_key.encode("utf-8", "surrogatepass")
            ).hexdigest()

        log_path = get_failure_log_path()
        # Ensure parent dir exists. 0o700 matches the rest of PACT's
        # secure-by-default permission scheme.
        log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

        # file_lock serializes the read-mutate-write critical section.
        # Timeout fails open via the outer try/except below.
        with file_lock(log_path):
            # Symlink guard (TOCTOU defense): inside the lock so no concurrent
            # writer can swap the file between check and write. is_symlink()
            # is lstat-based and does not follow the link, so an attacker who
            # replaces log_path with a symlink to /etc/passwd cannot trick us
            # into clobbering the target. Silent fail-open preserves the
            # SACROSANCT invariant.
            if log_path.is_symlink():
                return

            existing_lines: list[str] = []
            if log_path.exists():
                try:
                    # errors="replace" matches session_journal read conventions:
                    # a single bad byte substitutes U+FFFD instead of raising,
                    # so a corrupt byte in one line cannot poison the whole read.
                    existing_lines = log_path.read_text(
                        encoding="utf-8", errors="replace"
                    ).splitlines()
                except OSError:
                    existing_lines = []

            # Keep only well-formed existing lines. Malformed lines are
            # silently dropped on rotation — fail-open read semantics match
            # session_journal's _read_events_at.
            kept: list[str] = []
            for line in existing_lines:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    json.loads(stripped)
                except (json.JSONDecodeError, ValueError, RecursionError):
                    continue
                kept.append(stripped)

            # Ring buffer cap: keep the most recent (MAX_ENTRIES - 1) so the
            # new record lands within the cap.
            if len(kept) > MAX_ENTRIES - 1:
                kept = kept[-(MAX_ENTRIES - 1):]

            # After the trim: an entry this append would drop must not
            # suppress it.
            if "dedupe_key" in record and any(
                _same_entry(line, record) for line in kept
            ):
                return

            new_line = json.dumps(record, separators=(",", ":"))
            kept.append(new_line)

            # Single write under the lock — read-truncate-write is correct
            # for a bounded ring buffer and avoids O_APPEND's "lose oldest"
            # impossibility.
            log_path.write_text(
                "\n".join(kept) + "\n", encoding="utf-8"
            )
            try:
                log_path.chmod(0o600)
            except OSError:
                # Permission bump is best-effort; the write already succeeded.
                pass
    except Exception:
        # SACROSANCT: never raise. A logging failure must not crash
        # session_init. Silent swallow matches the fail-open invariant.
        return


def read_failures() -> list[dict[str, Any]]:
    """
    Read the ring buffer log and return parsed entries in chronological order.

    Acquires the same ``file_lock`` as ``append_failure`` for the read. The
    writer's rotation path uses ``Path.write_text`` (truncate-then-write),
    which is NOT atomic against unlocked readers: a concurrent reader could
    observe a zero-length or partially-written file during the narrow window
    between truncate and write. Taking the lock serializes the read against
    any in-flight rotation so the reader always sees a coherent file.

    Fail-open contract: returns [] on any failure — missing file, lock
    timeout, OSError, malformed JSON. Malformed individual lines are
    silently skipped (matching session_journal's _read_events_at).

    Returns:
        List of parsed record dicts, oldest first. Empty list on any error
        or when the log does not exist.
    """
    try:
        log_path = get_failure_log_path()
        if not log_path.exists():
            return []
        with file_lock(log_path):
            # errors="replace" prevents one bad byte from poisoning the scan.
            # A single stray byte substitutes U+FFFD rather than raising,
            # so a corrupt byte cannot block reads of the surviving entries.
            content = log_path.read_text(encoding="utf-8", errors="replace")
        entries: list[dict[str, Any]] = []
        for line in content.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                entry = json.loads(stripped)
            except (json.JSONDecodeError, ValueError, RecursionError):
                continue  # Skip malformed or too-deep lines
            if isinstance(entry, dict):  # and a line that is not an object
                entries.append(entry)
        return entries
    except Exception:
        return []
