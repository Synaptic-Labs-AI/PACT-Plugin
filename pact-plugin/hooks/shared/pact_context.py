"""
Location: pact-plugin/hooks/shared/pact_context.py

Shared session context module for PACT hooks.

Provides session identity (team_name, session_id, project_dir, plugin_root)
and agent name resolution for all hooks. Context is written once at SessionStart
by session_init.py and read by subsequent hooks via init() + accessors.

See: docs/architecture/pact-context-module.md for full design rationale.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from .session_state import (
    SESSION_ID_CONTROL_CHARS_RE,
    is_safe_path_component,
    is_safe_plugin_root,
)
# One-directional import: session_registry is a self-contained leaf (imports
# nothing from shared.*), so this introduces NO circular import. Used by
# resolve_agent_name Step 3.5 to recover a tmux teammate's friendly name.
from .session_registry import resolve as _registry_resolve
from .paths import get_claude_config_dir
from .git_helpers import loopfree_resolve
# constants is a leaf (imports only .paths), so this edge cannot cycle —
# the REVERSE edge (constants -> pact_context) WOULD, via session_state, and
# is exactly why the resolver below lives HERE rather than in constants.py.
from .constants import COMPACT_SUMMARY_NAME, get_compact_summary_path

# Slug sanitizer: collapse any character outside the safe-path-component
# allowlist into "_". The slug derives from CLAUDE_PROJECT_DIR's basename
# and flows into shell-quoted command bodies (bootstrap.md's `mkdir -p
# "<path>" && touch "<path>/bootstrap-complete"` interpolation), so a
# project-dir basename containing shell metacharacters (`"`, `$`, backtick,
# `;`, `&&`, `|`) would shell-inject without producer-side sanitization.
# S3 (security-engineer-review) defense: producer-side sanitize-substitute
# before the slug ever reaches the path tree. Sibling defense for session_id
# is the SESSION_ID_CONTROL_CHARS_RE strip applied below in init().
_UNSAFE_SLUG_CHARS_RE = re.compile(r"[^A-Za-z0-9_-]+")

# Session-scoped context file path, set by init().
# When None, get_pact_context() returns _EMPTY_CONTEXT (no file to read).
# Note: pact_session.py (in skills/pact-memory/scripts/) composes the same
# path in its own _context_file_path(), importing project_slug from here.
_context_path: Path | None = None

# Module-level cache: populated on first get_pact_context() call.
# Safe because the context file is write-once and each hook invocation
# is a fresh Python process (new module state = clean cache).
_cache: dict | None = None

# Per-process cache for the IDENTITY-MATCHED team name (get_team_name's
# detect-and-align result). Populated lazily on the first get_team_name()
# call and reused for the life of the process.
#
# COLD-START TRAP — this MUST stay a plain in-memory module global and MUST
# NEVER be persisted to disk or an env var. The platform team dir is born
# ~38s AFTER SessionStart, so a SessionStart-time resolution MISSES the real
# dir and resolves to the persisted-context default. If that early (wrong)
# value were memoized to disk, a later process would read it back BEFORE
# re-probing the now-present dir and re-introduce the bootstrap deadlock this
# whole change fixes. The born-and-die-per-process lifecycle IS the safety:
# each fresh hook process re-probes the live filesystem. None is the
# "not-yet-resolved" sentinel; "" is a legitimate resolved-empty value.
_aligned_cache: str | None = None

# Per-process memo of current_process_key(); None until first computed.
_process_key_cache: str | None = None

# Per-process journal reads: {journal path: ((mtime_ns, size), events)}. A
# hook run reads each journal once while it is unchanged.
_journal_cache: dict[str, tuple[tuple[int, int], list]] = {}

# Per-process lifecycle reads, each {journal path: ((mtime_ns, size), event)}:
# the last session_start-or-session_end (a tail read) and the first
# session_start (a head read).
_marks_cache: dict[str, tuple[tuple[int, int], dict | None]] = {}
_births_cache: dict[str, tuple[tuple[int, int], dict | None]] = {}

# Per-process scans of a project's session contexts: {slug dir: (mtime_ns,
# records)}. A new session dir changes the slug dir's mtime; a context
# rewritten inside an existing dir, or written after a scan saw its dir
# without one, is not seen until the next process.
_records_cache: dict[str, tuple[int, list]] = {}

# How far apart a session's session_end and the first session_start of the
# session its /clear started may be, in seconds, on either side (SessionEnd is
# async). Probe journals measured 0 to 1 s.
CLEAR_SUCCESSOR_WINDOW_SECONDS = 10

# Bytes read per step when scanning a journal backwards from its end.
_TAIL_BLOCK_BYTES = 65536

# Default context dict returned on any error
_EMPTY_CONTEXT = {
    "team_name": "",
    "session_id": "",
    "project_dir": "",
    "plugin_root": "",
    "started_at": "",
    "process_key": "",
    # Harness posture stamp: "" = unknown/default (TTY CLI posture not yet
    # determined); the single non-empty value in v1 is "non_tty" (set when the
    # transcript entrypoint or the team substrate says the session runs under a
    # non-TTY harness — remote/cloud or Desktop). MONOTONIC by contract: writers
    # may only SET it, never clear or change it; nothing gates on it in v1.
    "harness": "",
    # Lead's SendMessage address (#1666 item 1): "team-lead" locally, "main" in
    # a cloud session. "" = not recorded; readers fall back to the env value.
    "lead_address": "",
}

# Read-boundary path-safety guard for team_name. The persisted value is minted
# by generate_team_name() ("session-<[a-f0-9-]>"), but get_pact_context()
# re-validates what it reads back so the path-safety guarantee does NOT rest
# solely on the producer + the downstream sinks: a future writer that bypasses
# generate_team_name() (a hand-edited context file, a divergent minter) cannot
# leak a path-unsafe team_name through the read boundary. Validation reuses
# is_safe_path_component (the SAME positive allowlist the sinks apply —
# read_task_json's team-dir guard and the marker derivation), so the read
# boundary is consistent with, not stricter than, the sinks; it still rejects
# the path-traversal primitives INFO-1 targets (`/`, `\`, `..`, `.`, NUL, C0
# controls, whitespace). A non-conforming value is REJECTED TO EMPTY ("") rather
# than sanitized — an empty team_name is the existing fail-open/defer signal
# everywhere downstream (the _EMPTY_CONTEXT contract), so an invalid value
# degrades to the same safe state instead of being silently mutated into a
# different-but-"valid" name (which could mask a real corruption signal and
# still target an unintended dir).


def reset_for_tests() -> None:
    """Reset this module's mutable session-context state to its import-time
    default. Public test-isolation hook.

    ``pact_context`` memoizes the resolved session context in three
    module-level globals — ``_cache`` (the parsed context dict),
    ``_context_path`` (the resolved context-file path), and ``_aligned_cache``
    (the identity-matched team name). All are populated lazily on first read
    and persist for the life of the process. That is correct in production
    (one session per process) but leaks across tests, which reuse a single
    process: a test that populates the cache with a session bleeds it into
    every later test. The pytest autouse fixture in ``tests/conftest.py``
    calls this before AND after every test to guarantee cross-test isolation.

    Co-located with the state it resets ON PURPOSE: a future rename of
    ``_cache`` / ``_context_path`` / ``_aligned_cache`` must update THIS
    function in the same module, instead of silently turning an external
    direct-assignment reset into a no-op. Pure, no args, idempotent. Resets
    ONLY the mutable cache/path globals — ``_EMPTY_CONTEXT`` and the
    ``TOKEN_*`` / config constants are immutable defaults and are not touched.
    ADDITIVE: production caching behavior and all existing callers are
    unchanged; this is invoked only by tests.
    """
    global _cache, _context_path, _aligned_cache, _process_key_cache
    _cache = None
    _context_path = None
    _aligned_cache = None
    _process_key_cache = None
    _journal_cache.clear()
    _marks_cache.clear()
    _births_cache.clear()
    _records_cache.clear()


def _build_session_path(slug: str, session_id: str) -> Path:
    """Build the session-scoped directory path.

    Canonical path: ~/.claude/pact-sessions/{slug}/{session_id}/

    Used by init(), get_session_dir(), and write_context() to avoid
    duplicating path construction logic.

    session_id is sanitized HERE with _UNSAFE_SLUG_CHARS_RE before
    composition — the same allowlist init() applies, idempotent for
    callers that pre-sanitize — because raw stdin/persisted ids reach
    this guard from resolve_compact_summary_path, session_init's clears
    and marker-reset, and get_session_dir. Sanitize-substitute (NOT
    reject), matching the slug treatment below.

    Path traversal guard: resolves the constructed path and verifies it
    stays under ~/.claude/pact-sessions/ using Path.parents containment
    (immune to sibling-prefix collisions by design — matches
    session_resume._validate_under_pact_sessions). A malicious session_id
    like "../../etc" would resolve outside the expected tree — fall back
    to a sanitized basename. Fail-closed: if the validation itself
    raises, return a slug-only path (no session_id component). The
    containment check returns the candidate as constructed, so traversal
    segments must be collapsed BEFORE composition — which is what the
    session_id sanitization above does; containment is the backstop for
    everything the regex cannot produce.

    S3 defense (security-engineer-review): the slug derives from
    CLAUDE_PROJECT_DIR's basename and ends up interpolated into a
    shell-quoted command body in commands/bootstrap.md. Sanitize at the
    producer (here) so any non-allowlist character (shell metachars,
    control chars, whitespace) is collapsed to "_" before the slug
    reaches any downstream consumer. Sanitize-substitute (NOT reject)
    so sessions with unusual project-dir names still proceed.
    """
    safe_slug = _UNSAFE_SLUG_CHARS_RE.sub("_", slug) if slug else slug
    session_id = _UNSAFE_SLUG_CHARS_RE.sub("_", session_id)
    sessions_root = get_claude_config_dir() / "pact-sessions"
    candidate = sessions_root / safe_slug / session_id
    try:
        sessions_root_resolved = sessions_root.resolve()
        resolved = candidate.resolve(strict=False)
        if resolved == sessions_root_resolved or sessions_root_resolved in resolved.parents:
            return candidate
        basename = Path(session_id).name
        if basename in ("", ".", "..") or "/" in basename:
            candidate = sessions_root / safe_slug
        else:
            candidate = sessions_root / safe_slug / basename
    except (OSError, ValueError):
        candidate = sessions_root / safe_slug
    return candidate


def project_slug(project_dir: str) -> str:
    """Return the session slug for ``project_dir``: the resolved basename of
    the directory CLAUDE_PROJECT_DIR names, so a project launched through a
    symlink takes its target's name, as the pact-memory project id and the
    backlog key do.

    Single derivation for every session-scoped path (``init``,
    ``get_session_dir``, ``reconstruct_session_dir``,
    ``resolve_compact_summary_path``, ``build_context_cache``, and the
    session_init / session_end / pact_session callers). The pact-memory
    project id and the backlog key resolve a symlink the same way and share
    the fallback below, but the slug never normalises to a repository's main
    root: a worktree or in-repo subdirectory session keeps its own session
    directory.

    Empty input returns "" (``Path("").resolve()`` is the CWD, and the slug
    of no project must not become the CWD's name). When ``resolve()``
    raises, fall back to the unresolved basename so an unresolvable path
    keeps its previous slug. Never raises.
    """
    if not project_dir:
        return ""
    try:
        return loopfree_resolve(project_dir).name
    except (OSError, RuntimeError, ValueError):
        # ValueError: a path holding a NUL byte, which no syscall accepts.
        return Path(project_dir).name


def resolve_compact_summary_path(input_data: dict) -> Path:
    """Where this frame's compact summary is written. TOTAL.

    Session-scoped when the frame is identifiable: ``session_id`` present in
    ``input_data`` AND ``CLAUDE_PROJECT_DIR`` set in env. Otherwise the root
    singleton — the loss-free degradation destination (#1504). Never a skip,
    never None: whoever loses the bytes loses the only copy, so degradation
    must re-home them, not drop them.

    Composes ``_build_session_path(project_slug(project_dir), session_id)``
    (inheriting slug sanitization + traversal guard) with
    ``COMPACT_SUMMARY_NAME``; falls back to ``get_compact_summary_path()``.
    Reads ``CLAUDE_PROJECT_DIR`` from env inside the function, mirroring
    ``init()``, so callers pass the stdin dict only. Degradation lives INSIDE
    this function — the writer makes one call and has no fallback branch.

    The root leg feeds the drain ``session_init`` already runs on every
    non-compact SessionStart (move-not-delete into the clearing session's
    archive or the orphan slot), so degraded bytes ride existing machinery.
    ``session_init`` does NOT use this resolver for its own-dir clear: the
    degradation leg would retarget the root path its other clear already
    serves.
    """
    session_id = input_data.get("session_id", "") if isinstance(input_data, dict) else ""
    project_dir = os.environ.get("CLAUDE_PROJECT_DIR", "")
    if session_id and project_dir:
        return (
            _build_session_path(project_slug(project_dir), str(session_id))
            / COMPACT_SUMMARY_NAME
        )
    return get_compact_summary_path()


def _get_context_file_path() -> Path | None:
    """Return the session-scoped context file path, or None if init() not called.

    When None, get_pact_context() returns _EMPTY_CONTEXT without attempting
    any file I/O. There is no fallback to a global path — all reads require
    a session-scoped path established by init().
    """
    return _context_path


def is_initialized() -> bool:
    """Return True iff init() (or write_context()) has set _context_path.

    Used by callers (notably session_journal's implicit API) to detect the
    "hook ran before pact_context was initialized" failure mode without
    coupling to the private module attribute. False means subsequent
    reads/writes derived from session context will silently fail-open
    (empty list, None, False) and the caller may want to take an alternate
    path.
    """
    return _context_path is not None


def init(input_data: dict) -> None:
    """
    Initialize the context module with session-scoped path.

    Must be called by each hook after parsing stdin JSON. Extracts session_id
    from input_data and CLAUDE_PROJECT_DIR from environment to construct the
    session-scoped context file path:
        ~/.claude/pact-sessions/{project-slug}/{session-id}/pact-session-context.json

    Where project-slug is project_slug(project_dir): the resolved
    directory's basename (e.g., "PACT-Plugin").

    If session_id or project_dir is unavailable, leaves _context_path as None.
    Readers will return _EMPTY_CONTEXT without attempting any file I/O.

    No-op if _context_path is already set (e.g., by a test fixture or a prior
    init() call within the same process).

    Args:
        input_data: Parsed stdin JSON from the hook
    """
    global _context_path, _cache, _aligned_cache

    # Skip if already initialized (test fixtures pre-set _context_path)
    if _context_path is not None:
        return

    session_id = ""
    raw_id = input_data.get("session_id")
    if raw_id:
        # Apply the SAME allowlist-substitute regex as the slug producer
        # (one site below) so session_id and slug share one safe-path-
        # component contract. Symmetric defense per memory
        # patterns_symmetric_sanitization.md: every interpolation sink
        # shares the same allowlist regex `[^A-Za-z0-9_-]`, so asymmetric
        # strip sets across sinks cannot become an attacker entry point.
        # session_id reaches the disclosed PACT_SESSION_DIR= path
        # interpolated into bootstrap.md's shell command body, so shell
        # metacharacters (`$`, backtick, `;`, `(`, `)`, etc.) MUST be
        # substituted, not just control chars stripped.
        # Sanitize-substitute (NOT reject) so malformed stdin doesn't
        # crash the hook; cleaned id forms a single segment.
        session_id = _UNSAFE_SLUG_CHARS_RE.sub("_", str(raw_id))

    project_dir = os.environ.get("CLAUDE_PROJECT_DIR", "")

    if session_id and project_dir:
        slug = project_slug(project_dir)
        _context_path = (
            _build_session_path(slug, session_id) / "pact-session-context.json"
        )
        # Clear caches so subsequent reads use the new path. _aligned_cache is
        # DERIVED from the context (#989), so it must be invalidated whenever
        # the context path changes — otherwise a get_team_name() called before
        # init() (which resolves to "" with no path) would poison the cache and
        # be returned stale after init().
        _cache = None
        _aligned_cache = None
    # else: leave _context_path as None — readers return _EMPTY_CONTEXT


def get_pact_context() -> dict:
    """
    Read session context from the context file.

    Returns dict with keys: team_name, session_id, project_dir, plugin_root,
    started_at, process_key, lead_address (allowlisted; "" when not recorded).
    All values are strings. Returns empty strings for all keys on any error
    (file missing, malformed JSON, permission denied). A missing file is the
    normal state of a session with no PACT context (a plain session, or a
    teammate in its own process), so it prints nothing; every other read
    failure prints one line to stderr.

    Caching: Result is cached in a module-level variable after first read.
    The file is write-once/read-many, so caching is safe within a single
    hook process lifetime.
    """
    global _cache
    if _cache is not None:
        return _cache

    ctx_path = _get_context_file_path()
    if ctx_path is None:
        # init() was not called or session_id/project_dir unavailable —
        # no file to read. Return empty context without logging (this is
        # normal for hooks that run before session_init writes the file).
        _cache = dict(_EMPTY_CONTEXT)
        return _cache

    try:
        data = json.loads(ctx_path.read_text(encoding="utf-8"))
        # Read-boundary path-safety re-validation (defense in depth). A team_name
        # that is not a safe single path component is rejected to "" — the
        # existing fail-open/defer signal — rather than passed through raw.
        # is_safe_path_component is False for empty/non-str input, so an
        # already-empty value stays "" (a no-op that preserves the empty-context
        # defer path); every value generate_team_name mints passes, so this is
        # behavior-preserving today. Log the rejection on stderr (an invalid
        # persisted team_name is an anomaly worth surfacing in debug logs),
        # mirroring the read-error stderr path below.
        raw_team_name = str(data.get("team_name", ""))
        if raw_team_name and not is_safe_path_component(raw_team_name):
            print(
                f"pact_context: rejecting unsafe team_name "
                f"{raw_team_name!r} from context (using empty)",
                file=sys.stderr,
            )
            team_name = ""
        else:
            team_name = raw_team_name
        _cache = {
            "team_name": team_name,
            "session_id": str(data.get("session_id", "")),
            "project_dir": str(data.get("project_dir", "")),
            # Defence in depth: the writers record only a safe value, so an
            # unsafe one here means the file was edited; read it as "".
            "plugin_root": _safe_plugin_root_or_empty(data.get("plugin_root", "")),
            "started_at": str(data.get("started_at", "")),
            "process_key": str(data.get("process_key", "")),
            # Allowlisted at the read boundary: anything outside
            # LEAD_ADDRESSES (tampered, older file without the key) reads "".
            "lead_address": _valid_lead_address(data.get("lead_address")),
        }
        return _cache
    except FileNotFoundError:
        _cache = dict(_EMPTY_CONTEXT)
        return _cache
    except (OSError, json.JSONDecodeError, ValueError, TypeError, AttributeError, RecursionError) as e:
        print(
            f"pact_context: could not read context file: {e}",
            file=sys.stderr,
        )
        _cache = dict(_EMPTY_CONTEXT)
        return _cache


# Recency window for the branch-3 resume census (#1507), in SECONDS: a
# candidate team's tasks/<dir>/ store mtime must be within this window of
# "now" to count as LIVE. RESUME_CENSUS_RECENCY_SECONDS = 900 (15 minutes)
# — minutes-scale so a resume followed by a delayed dispatch still lands
# inside the window, while aged stores fall out. The window changes WHICH
# teams are candidates, so it can turn an ambiguous census into a unique one
# (this session's own store idles out of the window while a sibling's stays
# fresh). That is why a team a live PACT session of this project leads or
# records never counts (_owned_by_other_live_session): it is that session's.
RESUME_CENSUS_RECENCY_SECONDS = 900

# Journal event types proving prior TEAM ACTIVITY for the branch-3 census
# witness (see _journal_has_team_activity). `task_*` types are matched by
# prefix; these two are matched exactly. `dispatch_decision` is
# DELIBERATELY EXCLUDED (F1a, PR #1510 review): the gate journals EVERY
# decision INCLUDING DENIALS, so a single denied spawn would arm the
# "lived session" witness without any real team life — the cold-start
# guard's premise. Denials are gate verdicts, not team activity; the #1507
# incident journal satisfies `task_*` + `session_end` regardless.
_RESUME_CENSUS_ACTIVITY_EXACT_TYPES = frozenset(
    {"session_end", "session_consolidated"}
)


def _journal_events(session_dir: str) -> list:
    """Every event in ``session_dir``'s journal, read at most once per process
    while the file is unchanged (keyed on its path, mtime and size). [] when
    the journal is absent or unreadable. Never raises."""
    try:
        if not session_dir:
            return []
        journal = Path(session_dir) / "session-journal.jsonl"
        stat = journal.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = _journal_cache.get(str(journal))
        if cached is not None and cached[0] == stamp:
            return cached[1]
        from .session_journal import read_events_from

        events = read_events_from(session_dir)
        _journal_cache[str(journal)] = (stamp, events)
        return events
    except Exception:
        return []


def _journal_has_team_activity() -> bool:
    """Branch-3 witness (#1507): has THIS session LIVED as a team session?

    Proves the journal get_session_dir() points at contains at least one
    prior team ACTIVITY event (`task_*` / `session_end` /
    `session_consolidated`). This is the load-bearing
    cold-start guard: a FRESH session's journal has no prior team activity,
    so its census can never fire — without this witness, a fresh session
    (own team config unborn in the ~38 s cold-start window) plus a
    concurrently ACTIVE second PACT session would present exactly one
    candidate (the OTHER session) and the unambiguous-only rule alone would
    mis-align to it.

    Pure read; NEVER raises (any error -> False, i.e. census does not fire).

    The session_journal import is FUNCTION-LOCAL on purpose: session_journal
    itself imports pact_context function-LOCAL (see its get_session_dir /
    is_initialized call sites — there is no module-level cycle), so this
    mirrors the package's existing import idiom and keeps the journal
    reader loaded only on the census path.
    """
    try:
        for event in _journal_events(get_session_dir()):
            event_type = str(event.get("type", ""))
            if (
                event_type.startswith("task_")
                or event_type in _RESUME_CENSUS_ACTIVITY_EXACT_TYPES
            ):
                return True
        return False
    except Exception:
        # Never raises: the witness is a gate, and an unreadable/missing
        # journal means "cannot prove a lived session" -> census stays off.
        return False


def _own_journal_last_end_marker_ts() -> float | None:
    """Epoch seconds of this session's journal's LAST end-of-life marker.

    The max ts across `session_end` / `session_consolidated` events — the
    anchor the corroboration strengthening compares a candidate lead's
    joinedAt against (a re-provisioned team is born AFTER the old life
    ended; a sibling session active ACROSS the resume predates it). None
    when the journal has no end marker or the ts is unparseable (the
    strengthening is then skipped, never fatal). Never raises.
    """
    try:
        last_ts: float | None = None
        for event in _journal_events(get_session_dir()):
            if str(event.get("type", "")) not in ("session_end",
                                                  "session_consolidated"):
                continue
            raw_ts = str(event.get("ts", ""))
            try:
                parsed = datetime.fromisoformat(
                    raw_ts.replace("Z", "+00:00")
                ).timestamp()
            except ValueError:
                continue
            if last_ts is None or parsed > last_ts:
                last_ts = parsed
        return last_ts
    except Exception:
        return None


def _resume_census_candidate_corroborated(
    team_dir_name: str, config_data: dict
) -> bool:
    """Bind a census candidate to THIS session's platform identity (#1507).

    Set-uniqueness alone proves nothing (a sibling session's fresh store can
    be the unique candidate whenever this session's own team is unborn), so
    every candidate is corroborated FIRST, and only corroborated candidates
    are counted (_resume_census_unique_candidate). A candidate corroborates
    as THIS session's team by mechanism:

      * LEAD ENTRY: the config's members[] entry whose agentId EQUALS the
        config's leadAgentId (the platform's first-class key — NOT a
        members[0] or shape heuristic). A member-less / malformed config
        corroborates nothing -> suppressed.
      * SELF-CONSISTENCY: the lead's agentId ENDS WITH "@<team-dir-name>",
        binding the entry to the dir it sits in (a config copied from
        another team's dir — or from a longer-named team into a
        prefix-named dir — fails this; #1514).
      * SUBJECT ANCHOR: the lead entry's cwd must RAW-match (no resolve —
        an unresolved mismatch only ever fails safe) this session's
        project_dir (the persisted one, or CLAUDE_PROJECT_DIR before it is
        persisted) — the re-provisioned team's lead lives where THIS
        session lives; a sibling in another project or worktree does not.
        The hook's own cwd is not an anchor.
      * BIRTH ORDER (strengthening): when the journal has an end-of-life
        marker, the lead's joinedAt (epoch MILLIS, platform-verified) must
        sit strictly AFTER it — the own re-provisioned team is born after
        the old life ended; a sibling active ACROSS the resume predates it.
        Skipped (not fatal) when no marker or an unparseable ts.

    TRUST BOUNDARY (documented residual, mirrors the Backend-F2 pattern):
    this defeats ACCIDENTAL/environmental cross-alignment.
    A same-user MIRRORING adversary that reads this session's journal and
    context can also rewrite the plugin hooks themselves — every pure-read
    control here sits inside that same boundary, so mirroring-resistance
    is out of scope by construction. Residual hole: a sibling BORN between
    this session's end marker and its resume, running from the same
    directory.

    Never raises: any parse/compare failure corroborates nothing (False),
    which suppresses the census (fail-safe direction).
    """
    try:
        lead_agent_id = str(config_data.get("leadAgentId", ""))
        if not lead_agent_id:
            return False
        # SUFFIX match (#1514), not substring: a config copied from
        # session-aaaa1111 into a dir named session-aaaa must NOT
        # corroborate — "@<dir>" has to be the agentId's TAIL.
        if not lead_agent_id.endswith(f"@{team_dir_name}"):
            return False
        lead_entry = None
        for member in config_data.get("members") or []:
            if (isinstance(member, dict)
                    and str(member.get("agentId", "")) == lead_agent_id):
                lead_entry = member
                break
        if lead_entry is None:
            return False
        lead_cwd = str(lead_entry.get("cwd", ""))
        if not lead_cwd:
            return False
        if lead_cwd != _project_dir():
            return False
        end_marker_ts = _own_journal_last_end_marker_ts()
        if end_marker_ts is not None:
            joined_at = lead_entry.get("joinedAt")
            if not isinstance(joined_at, (int, float)):
                return False
            if (joined_at / 1000.0) <= end_marker_ts:
                return False
        return True
    except Exception:
        return False


def _project_dir() -> str:
    """This session's project dir: the persisted one, else CLAUDE_PROJECT_DIR
    (a SessionStart resolves before the context is persisted)."""
    return get_project_dir() or os.environ.get("CLAUDE_PROJECT_DIR", "")


def _lifecycle_event(line: bytes) -> dict | None:
    """The event on ``line`` when it is a session_start or session_end."""
    if b"session_" not in line:
        return None
    try:
        event = json.loads(line.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return None
    if isinstance(event, dict) and event.get("type") in (
        "session_start", "session_end"
    ):
        return event
    return None


def _last_lifecycle_event(journal: Path) -> dict | None:
    """The journal's last session_start or session_end, read backwards from
    the end of the file in blocks, so a long journal is not parsed whole."""
    with journal.open("rb") as handle:
        position = handle.seek(0, os.SEEK_END)
        carry = b""
        while position > 0:
            step = min(_TAIL_BLOCK_BYTES, position)
            position -= step
            handle.seek(position)
            lines = (handle.read(step) + carry).split(b"\n")
            # The first piece may continue a line that starts earlier.
            carry = lines.pop(0) if position > 0 else b""
            for line in reversed(lines):
                event = _lifecycle_event(line)
                if event is not None:
                    return event
    return None


def _first_session_start(journal: Path) -> dict | None:
    """The journal's first session_start: the session's birth."""
    with journal.open("rb") as handle:
        for line in handle:
            event = _lifecycle_event(line)
            if event is not None and event.get("type") == "session_start":
                return event
    return None


def _cached_journal_read(cache: dict, session_dir: str, reader) -> dict | None:
    """``reader(journal)`` for the session's journal, memoized in ``cache``
    per process while the file is unchanged. None when the journal is
    absent or unreadable. Never raises."""
    try:
        journal = Path(session_dir) / "session-journal.jsonl"
        stat = journal.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = cache.get(str(journal))
        if cached is not None and cached[0] == stamp:
            return cached[1]
        event = reader(journal)
        cache[str(journal)] = (stamp, event)
        return event
    except Exception:
        return None


def _session_last(session_dir: str) -> dict | None:
    """The session's last session_start or session_end (a tail read)."""
    return _cached_journal_read(_marks_cache, session_dir, _last_lifecycle_event)


def _session_birth(session_dir: str) -> dict | None:
    """The session's first session_start (a head read)."""
    return _cached_journal_read(_births_cache, session_dir, _first_session_start)


def _is_live(last: dict | None) -> bool:
    """True unless the last lifecycle event is a session_end. No event, or
    no journal, reads as live: when liveness is unknown, the team stays
    another session's (the fail-safe side)."""
    return last is None or last.get("type") != "session_end"


def _event_time(event: dict | None) -> float | None:
    """The event's ``ts`` as epoch seconds (UTC when unzoned), else None."""
    try:
        moment = datetime.fromisoformat(
            str((event or {}).get("ts", "")).replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


def _project_slug_dir(sessions_root: Path) -> Path | None:
    """This project's session dir under ``sessions_root``, contained in it,
    or None. Never raises."""
    try:
        project_dir = _project_dir()
        if not project_dir:
            return None
        root = sessions_root.resolve()
        slug_dir = (root / _UNSAFE_SLUG_CHARS_RE.sub(
            "_", project_slug(project_dir))).resolve()
        if root not in slug_dir.parents or not slug_dir.is_dir():
            return None
        return slug_dir
    except Exception:
        return None


def _project_session_records(sessions_root: Path) -> list[tuple[Path, dict]]:
    """(session dir, its context) for every PACT session dir of this
    project's slug under ``sessions_root``, contained in it, newest context
    first. Memoized per process while the slug dir is unchanged. [] on
    error. Never raises."""
    try:
        slug_dir = _project_slug_dir(sessions_root)
        if slug_dir is None:
            return []
        stamp = slug_dir.stat().st_mtime_ns
        cached = _records_cache.get(str(slug_dir))
        if cached is not None and cached[0] == stamp:
            return cached[1]
        dated = []
        for entry in sorted(slug_dir.iterdir()):
            try:
                resolved = entry.resolve()
                if resolved.parent != slug_dir or not resolved.is_dir():
                    continue
                context_file = resolved / "pact-session-context.json"
                data = json.loads(context_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    dated.append((context_file.stat().st_mtime_ns,
                                  resolved, data))
            except (OSError, ValueError, TypeError, AttributeError, RecursionError):
                continue
        dated.sort(key=lambda item: item[0], reverse=True)
        records = [(resolved, data) for _, resolved, data in dated]
        _records_cache[str(slug_dir)] = (stamp, records)
        return records
    except Exception:
        return []


def _is_own_session(
    session_dir: Path, data: dict, own_session_id: str, own_process_key: str
) -> bool:
    """Ours: this session's dir or id, or a session whose recorded
    process_key equals ours with both non-empty (an earlier life of this
    claude process); an empty key matches nothing."""
    recorded_sid = str(data.get("session_id", "")) or session_dir.name
    own_dir_name = _UNSAFE_SLUG_CHARS_RE.sub("_", own_session_id or "")
    return (session_dir.name == own_dir_name or recorded_sid == own_session_id
            or bool(own_process_key)
            and data.get("process_key") == own_process_key)


def _clear_births(
    sessions_root: Path, own_session_id: str, own_process_key: str
) -> list[tuple[float, Path]]:
    """(birth time, session dir) of each session of this project that is not
    ours (_is_own_session) and was born by a /clear: its FIRST session_start
    (a head read) has source 'clear' (a later compaction adds starts).
    Liveness is not read here. Built once per census and passed to each
    ownership check. [] on error. Never raises."""
    try:
        births = []
        for session_dir, data in _project_session_records(sessions_root):
            if _is_own_session(session_dir, data, own_session_id,
                               own_process_key):
                continue
            birth = _session_birth(str(session_dir))
            if not (birth and birth.get("source") == "clear"):
                continue
            born_at = _event_time(birth)
            if born_at is not None:
                births.append((born_at, session_dir))
        return births
    except Exception:
        return []


def _held_by_clear_successor(
    ended_at: float, owner_dir: Path, births: list[tuple[float, Path]]
) -> bool:
    """True iff a live session in ``births`` (not ours), born by a /clear
    within CLEAR_SUCCESSOR_WINDOW_SECONDS of ``ended_at`` on either side,
    may be the ended owner's successor and so still holds its team. Our own
    birth never counts, so a foreign /clear near our predecessor's end also
    excludes our own team (the fail-safe side). Liveness (a tail read) is
    read only for a birth inside the window."""
    for born_at, session_dir in births:
        if (session_dir != owner_dir
                and abs(born_at - ended_at) <= CLEAR_SUCCESSOR_WINDOW_SECONDS
                and _is_live(_session_last(str(session_dir)))):
            return True
    return False


def _owned_by_other_live_session(
    sessions_root: Path,
    team_name: str,
    lead_session_id: str,
    own_session_id: str,
    own_process_key: str,
    births: list[tuple[float, Path]] | None = None,
) -> bool:
    """True iff ``team_name`` belongs to a session of this project that is
    not ours (_is_own_session): one that leads it (its session id is the
    team's leadSessionId) or records it (its context's team_name) and is
    LIVE, or has ENDED while a live session that is not ours, born by a
    /clear near its end, may be its successor (_held_by_clear_successor),
    which holds the team whether or not it recorded it. ``births`` is
    _clear_births for this session (None builds it)."""
    ended_owners = []
    for session_dir, data in _project_session_records(sessions_root):
        if _is_own_session(session_dir, data, own_session_id, own_process_key):
            continue
        recorded_sid = str(data.get("session_id", "")) or session_dir.name
        leads = bool(lead_session_id) and recorded_sid == lead_session_id
        if not leads and data.get("team_name") != team_name:
            continue
        last = _session_last(str(session_dir))
        if _is_live(last):
            return True
        ended_at = _event_time(last)
        if ended_at is not None:
            ended_owners.append((ended_at, session_dir))
    if not ended_owners:
        return False
    if births is None:
        births = _clear_births(sessions_root, own_session_id, own_process_key)
    return any(_held_by_clear_successor(ended_at, session_dir, births)
               for ended_at, session_dir in ended_owners)


def team_owned_by_other_pact_session(
    team_name: str, session_id: str = "", process_key: str | None = None
) -> bool:
    """True iff ``team_name`` belongs to another PACT session of this
    project (_owned_by_other_live_session: a live session that is not ours
    leads or records it, or an ended one does while a live session that is
    not ours was born by a /clear near its end). The census applies the
    same rule.

    Ours means ``session_id`` (default: this context's session id), or a
    session whose recorded process key equals ``process_key`` (default: the
    key this context records), both non-empty: the earlier lives of this
    claude process before a /clear. Live means no session_end after the
    session's last session_start; a session whose liveness is unknown counts
    as live. The scan covers this project's session dirs only: a census
    candidate already needs its lead's cwd to equal this project dir, so a
    session that leads or records such a team runs in this project.

    A team the platform re-provisioned for THIS session after a resume has a
    leadSessionId no hook frame carries and is recorded by no other live
    session, so it is never reported as another session's. False on any
    error. Never raises.
    """
    try:
        if not is_safe_path_component(team_name):
            return False
        context = get_pact_context()
        own_sid = session_id or context.get("session_id", "")
        own_key = (process_key if process_key is not None
                   else context.get("process_key", ""))
        return _owned_by_other_live_session(
            get_claude_config_dir() / "pact-sessions",
            team_name, _read_lead_session_id(team_name), own_sid, own_key,
        )
    except Exception:
        return False


def _own_tasks_store_fresh(teams_root: Path, session_id: str) -> bool:
    """#1509 guard input: does this session's OWN sibling tasks store look
    ALIVE? True iff tasks/<session_id>/ is a dir whose mtime falls within
    RESUME_CENSUS_RECENCY_SECONDS of now — the same live-team signal the
    census applies to candidates, applied here to the branch-2 own
    substrate. A dead-looking own substrate (reaped remnant, or an idle
    store aged past the window) is the only world where the census may be
    consulted to preempt branch-2.

    Never raises: False on any error. False pushes ONLY toward
    preemption/suppression of branch-2 — never toward a foreign team (the
    census winner must corroborate, and post-N1 the preemption itself is
    end-marker-gated); a census-empty world still returns the substrate
    unchanged.
    """
    try:
        tasks_dir = teams_root.parent / "tasks" / session_id
        if not tasks_dir.is_dir():
            return False
        return tasks_dir.stat().st_mtime >= (
            time.time() - RESUME_CENSUS_RECENCY_SECONDS
        )
    except Exception:
        return False


def _resume_census_candidates(
    teams_root: Path, session_id: str, process_key: str | None = None
) -> list[tuple[str, bool, dict]]:
    """Branch-3 census input: every LIVE re-provisioned team, each with its
    corroboration result.

    Enumerates teams/*/config.json. A dir is a CANDIDATE iff its
    config.json carries a REAL string leadSessionId DIFFERENT from this
    session's id (a config missing/null on the field is malformed and
    never counts) AND no other PACT session of this project owns it
    (_owned_by_other_live_session, the realign verb's rule too; ``process_key``,
    default this context's recorded key, tells this process's earlier lives
    apart from other sessions) AND its
    sibling tasks/<dir>/ store mtime falls within
    RESUME_CENSUS_RECENCY_SECONDS of now (the "live team" signal) AND its
    dir name is a safe path component. Each candidate is returned as
    ``(name, corroborated, config)``, with ``corroborated`` computed once
    here by _resume_census_candidate_corroborated, so the census decision
    (_resume_census_unique_candidate) and the diagnostics that explain it
    read the same list and cannot disagree.

    Pure / FS-read-only / NEVER raises: [] on any outer error. The tasks
    root is derived as the SIBLING of teams_root (teams_root.parent /
    "tasks") so a teams_dir override relocates the tasks probe with it; the
    pact-sessions root the ownership scan reads is derived the same way.
    """
    try:
        tasks_root = teams_root.parent / "tasks"
        sessions_root = teams_root.parent / "pact-sessions"
        own_key = (process_key if process_key is not None
                   else get_pact_context().get("process_key", ""))
        births = _clear_births(sessions_root, session_id, own_key)
        cutoff = time.time() - RESUME_CENSUS_RECENCY_SECONDS
        candidates: list[tuple[str, bool, dict]] = []
        for entry in sorted(teams_root.iterdir()):
            try:
                if not entry.is_dir():
                    continue
                data = json.loads(
                    (entry / "config.json").read_text(encoding="utf-8")
                )
                # M1: a candidate must carry a REAL string leadSessionId that
                # differs from this session's id. A config MISSING the field
                # (None) is malformed and no longer counts — the != alone
                # would treat absence as foreign identity.
                candidate_lead_sid = data.get("leadSessionId")
                if not isinstance(candidate_lead_sid, str):
                    continue
                if candidate_lead_sid == session_id:
                    continue  # this session's own team — identity-match owns it
                if _owned_by_other_live_session(
                    sessions_root, entry.name, candidate_lead_sid, session_id,
                    own_key, births,
                ):
                    continue  # another live PACT session's team
                tasks_dir = tasks_root / entry.name
                if not tasks_dir.is_dir():
                    continue  # no live task store under this name
                if tasks_dir.stat().st_mtime < cutoff:
                    continue  # live-looking config, but an AGED task store
                # Path-safety the dir name BEFORE accepting it as a
                # candidate (mirrors the identity-match loop's tamper guard).
                if not is_safe_path_component(entry.name):
                    continue
                candidates.append((
                    entry.name,
                    _resume_census_candidate_corroborated(entry.name, data),
                    data,
                ))
            except (OSError, json.JSONDecodeError, ValueError, TypeError,
                    AttributeError, RecursionError):
                # Unreadable / malformed sibling — skip it, keep scanning.
                continue
        return candidates
    except Exception:
        # Total fail-safe: the census is an upgrade path, never a new raise
        # source. Any unexpected error -> no candidates -> stale default.
        return []


def _resume_census_unique_candidate(
    teams_root: Path, session_id: str, process_key: str | None = None
) -> str | None:
    """Branch-3 census: the single LIVE re-provisioned team that
    corroborates as this session's own, if exactly one does.

    Corroboration runs BEFORE the count: candidates that fail
    _resume_census_candidate_corroborated (a foreign live session in
    another directory, a pre-birth window) never count, so one foreign
    live team cannot suppress this session's own. Returns the dir name only
    when EXACTLY ONE corroborated candidate exists. None on zero, on >= 2
    corroborated (two simultaneous broken resumes of the same project ->
    stale default, never a guess), or on any error.

    Residual admitted by counting only corroborated candidates: a same-dir
    sibling session born after this session's end marker is itself
    corroborated, and wins when it is the only corroborated live
    candidate. That is the same hole documented on
    _resume_census_candidate_corroborated.

    The corroboration lives inside the get_team_name resolution path, so
    the marker-writer write-back (which calls get_team_name) can never
    persist an uncorroborated winner.

    Pure / FS-read-only / NEVER raises — same contract as the resolver that
    calls it.
    """
    corroborated = [
        name
        for name, is_corroborated, _ in _resume_census_candidates(
            teams_root, session_id, process_key
        )
        if is_corroborated
    ]
    return corroborated[0] if len(corroborated) == 1 else None


def current_process_key() -> str:
    """This hook's claude process, as '<pid>:<start time>'; '' when unknown.

    The pid is the hook's REAL parent (os.getppid()), which for a hook the
    platform launches is the claude process itself. CLAUDE_PID must be set
    and agree with it; anything else (a missing variable, a hook launched
    through a shell, a teammate whose env carries another process's pid)
    gives ''. The start time (``ps -o lstart=``, read in UTC so a time-zone
    change inside the process cannot change it) tells a reused pid apart
    from the process that held it before, to the second. Memoized per
    process. Never raises.
    """
    global _process_key_cache
    if _process_key_cache is not None:
        return _process_key_cache
    key = ""
    try:
        parent = os.getppid()
        if parent > 1 and os.environ.get("CLAUDE_PID", "").strip() == str(parent):
            import subprocess

            completed = subprocess.run(
                ["ps", "-o", "lstart=", "-p", str(parent)],
                capture_output=True, text=True, timeout=5,
                env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
            )
            started = " ".join(completed.stdout.split())
            if completed.returncode == 0 and started:
                key = f"{parent}:{started}"
    except Exception:
        key = ""
    _process_key_cache = key
    return key


def _latest_start_is_clear(session_dir: str) -> bool:
    """True iff the last session_start in ``session_dir``'s journal has
    source "clear". Never raises."""
    latest = None
    for event in _journal_events(session_dir):
        if event.get("type") == "session_start":
            latest = event
    return latest is not None and latest.get("source") == "clear"


def _clear_carryover_team(
    teams_root: Path,
    session_id: str,
    clear_start: bool | None,
    process_key: str | None,
) -> str | None:
    """The team this session's claude process was on before a /clear, or None.

    /clear gives the hook frames a NEW session id and a new session dir in
    the same claude process, while the platform keeps the session on its
    team. The predecessor is the newest OTHER session dir of this project,
    contained in the pact-sessions root, whose context records the same
    process key as this session; its recorded team is adopted when
    teams/<team>/config.json is readable. The process key is the binding:
    a concurrent session, or a later process reusing the pid, records a
    different key.

    Applies only to a clear-born life: ``clear_start`` (session_init passes
    whether this SessionStart is a clear, since the journal is not yet
    written) or, when None, the latest session_start in this session's
    journal is a clear (a later resume start disarms it). ``process_key``
    is this session's key (session_init passes the computed one; when None,
    the key this session's context recorded). An empty key, no predecessor,
    an unreadable context or config, or any error returns None.
    """
    try:
        if clear_start is None:
            clear_start = _latest_start_is_clear(get_session_dir())
        if not clear_start:
            return None
        key = process_key if process_key is not None else (
            get_pact_context().get("process_key", "")
        )
        project_dir = _project_dir()
        if not key or not project_dir:
            return None
        root = (get_claude_config_dir() / "pact-sessions").resolve()
        slug_dir = (root / _UNSAFE_SLUG_CHARS_RE.sub(
            "_", project_slug(project_dir))).resolve()
        if root not in slug_dir.parents or not slug_dir.is_dir():
            return None
        own_name = _UNSAFE_SLUG_CHARS_RE.sub("_", session_id)
        newest: tuple[tuple[str, float, str], str] | None = None
        for entry in slug_dir.iterdir():
            try:
                if entry.name == own_name:
                    continue
                resolved = entry.resolve()
                if resolved.parent != slug_dir or not resolved.is_dir():
                    continue
                context_file = resolved / "pact-session-context.json"
                data = json.loads(context_file.read_text(encoding="utf-8"))
                if data.get("process_key") != key:
                    continue
                order = (str(data.get("started_at", "")),
                         context_file.stat().st_mtime, entry.name)
                if newest is None or order > newest[0]:
                    newest = (order, str(data.get("team_name", "")))
            except (OSError, ValueError, TypeError, AttributeError, RecursionError):
                continue
        if newest is None:
            return None
        team = newest[1]
        if not is_safe_path_component(team):
            return None
        if not (teams_root / team / "config.json").is_file():
            return None
        return team
    except Exception:
        return None


def identity_matched_team(session_id: str, teams_dir: str | None = None) -> str:
    """The team dir whose config.json leadSessionId equals ``session_id``;
    '' when none, for an empty id, or on any error. Sorted scan, so two dirs
    claiming the same id resolve deterministically; a path-unsafe dir name
    is skipped. Never raises."""
    try:
        if not session_id:
            return ""
        teams_root = (
            Path(teams_dir) if teams_dir is not None
            else get_claude_config_dir() / "teams"
        )
        for entry in sorted(teams_root.iterdir()):
            try:
                if not entry.is_dir():
                    continue
                data = json.loads(
                    (entry / "config.json").read_text(encoding="utf-8")
                )
                if data.get("leadSessionId") != session_id:
                    continue
                if not is_safe_path_component(entry.name):
                    continue
                return entry.name
            except (OSError, json.JSONDecodeError, ValueError, TypeError,
                    AttributeError, RecursionError):
                continue
        return ""
    except Exception:
        return ""


def _resolve_aligned_team_name(
    session_id: str,
    teams_dir: str | None = None,
    default: str | None = None,
    clear_start: bool | None = None,
    process_key: str | None = None,
) -> str:
    """Resolve the REAL platform team name for ``session_id`` by IDENTITY MATCH.

    Detect-and-align (#989). ``session_init`` persists the COMPUTED team name
    (``generate_team_name`` -> ``session-<id8>``) at SessionStart, but in
    divergent launch contexts (Desktop child / print / rename-skip) the
    platform names the real team dir with the FULL session UUID instead. This
    resolver finds the dir that ACTUALLY belongs to this session so
    ``get_team_name`` returns the namespace the tasks really live under.

    IDENTITY-MATCH predicate (launcher-agnostic + collision-proof): a team dir
    is THIS session's team iff ``teams/<dir>/config.json`` exists and its
    ``leadSessionId`` field equals ``session_id``. This matches whether the
    platform named the dir ``session-<id8>`` (2.1.178+ CLI) or the full UUID
    (Desktop 2.1.177 child) — there is deliberately NO dir-name-prefix
    shortcut; full-UUID, ``session-<id8>``, and ``pact-<id8>`` are all
    first-class. A stale/foreign dir from another session carries a DIFFERENT
    ``leadSessionId`` and is rejected, so an ``id8`` collision cannot
    mis-resolve.

    BRANCH-3 RESUME CENSUS (#1507): after branch-1 (identity match) and
    branch-2 (config-less full-UUID witness, GUARDED per #1509 — a
    corroborated census winner preempts a dead-looking own substrate; see
    the inline branch-2 comment) both miss, a RESUMED session
    (clean end-session reaped the old team config; a new team + task store
    was provisioned under a new id while hook frames still carry the OLD
    session id) can still be realigned: census the teams root for LIVE
    re-provisioned teams (config leadSessionId != this session's id, tasks
    store mtime within RESUME_CENSUS_RECENCY_SECONDS), keep those that
    CORROBORATE as this session's team (lead member cwd anchor + birth
    order — see _resume_census_candidate_corroborated; uniqueness alone
    is not an ownership proof), and return the one that remains. Gated by a journal
    lived-session witness (prior team activity in THIS session's journal —
    kills cold-start concurrent-session cross-alignment) and by the
    fallback team's config being ABSENT (post-convergence the census goes
    inert). UNAMBIGUOUS-only: exactly one corroborated candidate wins; zero
    or >= 2 corroborated candidates fall to the fail-safe default, and an
    uncorroborated candidate never counts. See the inline branch-3 comment.

    CLEAR CARRY-OVER: /clear re-keys the hook session id while the platform
    keeps the session on its team. In a clear-born life, while the fallback
    names no live team, the team recorded by the newest earlier session of
    the same claude process (same process key) is returned when its config
    is readable (see _clear_carryover_team), before the census.

    FAIL-SAFE DEFAULT: on no identity match (the team dir is half-formed —
    ``inboxes/`` present but ``config.json`` not yet written — or simply
    absent at a cold-start probe, or anything raises), return ``default``.
    ``default`` falls back to the PERSISTED CONTEXT team_name
    (``get_pact_context()['team_name']``) when not supplied — that is exactly
    today's behavior, so a no-match is zero-regression. Detection can only
    UPGRADE (resolve a fresher identity-matched dir); it never degrades below
    the persisted value. ``session_init`` threads the freshly-computed name as
    an explicit ``default`` at its call site so a first-ever cold SessionStart
    (empty persisted context) resolves to the computed name, NOT "".

    PURE / FS-read-only / NEVER raises. The whole scan is wrapped in a TRUE
    ``except Exception`` (NOT the typed-tuple ``iter_team_members`` precedent at
    the ``members[]`` reader). The genuine raise sources the bare except must
    catch are:
      * ``get_claude_config_dir()`` -> ``Path.home()`` can raise
        ``RuntimeError`` when HOME is unresolvable (the ``teams_dir is None``
        branch composes the teams root via home).
      * ``Path(teams_dir)`` raises ``TypeError`` when ``teams_dir`` is a
        non-``None`` non-str (e.g. an int) — a path cannot be composed from it.
      * the per-entry ``config.json`` read (``read_text`` / ``json.loads`` /
        ``is_dir``) can raise ``OSError`` / ``json.JSONDecodeError`` /
        ``ValueError`` — but those are caught by the INNER typed
        ``except`` (skip the bad sibling, keep scanning), so they normally do
        NOT reach the outer except; the outer except is the backstop for an
        unexpected error in the loop scaffolding itself.
    A typed outer tuple would LEAK the RuntimeError/TypeError above and break
    never-raises, which is why the outer guard is a bare ``except Exception``.

    NOTE — ``session_id`` is NOT an uncaught raise source here. In the
    identity-match loop it is used ONLY as a string compared against
    ``config.json['leadSessionId']`` (and an empty check). In the branch-2
    fallthrough below it IS composed into a ``Path`` (``teams_root /
    session_id``), but ONLY after ``is_safe_path_component(session_id)`` gates
    it as the FIRST conjunct — so a path-unsafe raw ``session_id`` (embedded
    ``/`` or NUL) is rejected by that gate and falls through to ``default``,
    never reaching the composition. The subsequent ``is_dir()`` / ``exists()``
    probes raise at most an ``OSError``-family error, which the outer bare
    ``except`` catches. The path-safety gate also guards the matched DIR NAME
    in the loop (``is_safe_path_component`` there). The bare-except precedents
    in this module are ``persist_context`` and ``heal_context_if_missing``.

    PERF (SessionStart hot-path scan cost): on a MATCH the scan stops at the
    first matching dir; on NO MATCH it iterates EVERY team dir under
    ``teams/``, doing a ``stat``/``is_dir`` plus a small-JSON ``read_text`` +
    ``json.loads`` per entry. Acceptable: the directory holds a handful of
    entries in practice (worst case observed ~0.45ms over ~21 dirs), the
    no-match path is hit only in the cold-start window (the real team dir is
    born ~38s after SessionStart), and each fresh hook process pays it at most
    once because ``get_team_name`` memoizes the result via ``_aligned_cache``.

    Args:
        session_id: The current session id to identity-match against
            ``config.json['leadSessionId']``. Empty -> no match -> default.
        teams_dir: Override the teams directory (for testing). Defaults to
            ``<claude-config-dir>/teams``.
        default: Fail-safe return on no match / error. Defaults to the
            persisted-context team_name when None.
        clear_start: Whether this is a /clear SessionStart (session_init
            passes it; the journal is not yet written). None reads it from
            this session's latest session_start. Used only by the clear
            carry-over (_clear_carryover_team).
        process_key: This session's process key (session_init passes the
            computed one, or '' for a non-lead frame). None reads the key
            this session's context recorded. Used by the clear carry-over
            and by the census's ownership check.

    Returns:
        The identity-matched team dir name, else ``default`` (or the
        persisted-context team_name when ``default`` is None).
    """
    try:
        # Resolve the default first (inside the try): get_pact_context() is a
        # safe read, but compute the fallback before the scan so every exit
        # path — match, no-match, raise — returns a defined value.
        fallback = default if default is not None else get_pact_context().get(
            "team_name", ""
        )
        if not session_id:
            return fallback
        if teams_dir is not None:
            teams_root = Path(teams_dir)
        else:
            teams_root = get_claude_config_dir() / "teams"
        # Branch-1: identity match (sorted, path-safe; a bad sibling is
        # skipped, never aborts the scan).
        matched = identity_matched_team(session_id, teams_dir)
        if matched:
            return matched
        # Branch-2: config-less full-UUID divergence (Desktop child / older-CLI
        # / print). The identity-match loop above missed because no team dir
        # carries a config.json with this leadSessionId — but the platform may
        # still have created teams/<session_id>/ (full UUID) with inboxes/ and
        # no config.json. Anchor on the harness-invariant session_id directly:
        # if a real own-session substrate exists, resolve to it. is_safe_path_
        # component(session_id) is the FIRST conjunct (guard-order — short-
        # circuit before any FS probe; a path-unsafe session_id never reaches a
        # Path composition). The inboxes/ | file-edits.json witness proves the
        # platform built a genuine team substrate for this session (not a bare
        # dir). Unreachable under new-CLI: the platform names the dir
        # session-<id8>, so teams/<full-uuid>/ never exists (steady-state AND
        # the ~38s cold-start) -> CLI byte-identical.
        #
        # #1509 GUARD: the substrate witness alone cannot tell a LIVE own
        # session from a DEAD reaped remnant — both present inboxes/ or
        # file-edits.json. Branch-2 wins only when the own substrate looks
        # ALIVE (its sibling tasks store is fresh) OR the census has NO
        # corroborated unique winner to offer; a corroborated census winner
        # preempts the DEAD substrate (the i-b contract: live team or stale
        # default, never the dead dir). The census is consulted ONLY when
        # the witness holds and the own store is stale, and _resume_census_
        # unique_candidate already enforces the cycle-1 corroboration — an
        # uncorroborated candidate never counts and CANNOT preempt,
        # so the cross-alignment hole cannot reopen through this path. In every
        # census-empty world (including every #989 fixture with an empty
        # teams root) this is byte-identical to the pre-guard branch-2.
        # Preemption additionally requires an END MARKER in this session's
        # journal (N1): only an ENDED substrate may be preempted.
        census_winner: str | None = None
        if (
            is_safe_path_component(session_id)
            and (teams_root / session_id).is_dir()
            and (
                (teams_root / session_id / "inboxes").is_dir()
                or (teams_root / session_id / "file-edits.json").exists()
            )
        ):
            if not _own_tasks_store_fresh(teams_root, session_id):
                # N1 (cycle-2 review): preemption is legitimate only when
                # the own substrate was actually ENDED. A LIVE idle session
                # has no end marker in its journal and must keep cycle-1's
                # unconditional branch-2 precedence — otherwise a same-dir
                # sibling corroborates (cwd matches; birth-order skipped,
                # no marker) and the write-back makes the mis-alignment
                # sticky. Crash-resume without markers: pre-#1509 status
                # quo (no preemption, no regression). The marker conjunct
                # is the journal-derived gate this preemption path was
                # missing (it does not rely on branch-3's witness).
                if _own_journal_last_end_marker_ts() is not None:
                    census_winner = _resume_census_unique_candidate(
                        teams_root, session_id, process_key
                    )
            if census_winner is None:
                return session_id
        # Clear carry-over. /clear gives the hook frames a NEW session id in
        # the same claude process while the platform keeps the session on its
        # team, whose config still names the PREVIOUS session's id, so
        # identity match misses and the census's lived-session witness is
        # empty. The earlier session of the same process (same process key)
        # recorded the team (see _clear_carryover_team). Runs only while the
        # fallback names no live team, so a record that already points at a
        # real team stays.
        if not (
            fallback
            and is_safe_path_component(fallback)
            and (teams_root / fallback / "config.json").exists()
        ):
            carried = _clear_carryover_team(
                teams_root, session_id, clear_start, process_key
            )
            if carried is not None:
                return carried
        # Branch-3: resume census (#1507). After a clean end-session, resume
        # provisions a NEW team + task store under a new id while every hook
        # frame still carries the OLD session id. Identity-match (branch-1)
        # cannot fire: the new config carries a leadSessionId != this
        # session's id, and the OLD team's config was reaped at end-session.
        # Census the live teams root for the single recently-active
        # re-provisioned team. TRIGGER — all conjuncts, cheapest first:
        #   * fallback non-empty + path-safe (an empty fail-safe default
        #     has nothing to realign; get_team_name already short-circuits
        #     an EMPTY SSOT before calling the resolver, so this branch is
        #     reachable only on the NON-empty path — the empty-SSOT
        #     fail-closed gate stays untouched).
        #   * the fallback team's OWN config.json is ABSENT (teams/<fallback>
        #     missing or half-formed — the reaped-old-team signal; post-
        #     convergence the write-back persists the census winner, its
        #     config EXISTS, this conjunct goes false, and the census is
        #     inert — no flicker).
        #   * journal lived-session witness (_journal_has_team_activity) —
        #     prior team activity in THIS session's journal. Kills the
        #     cold-start concurrent-session cross-alignment: a fresh
        #     session's journal has no prior activity, so its census never
        #     fires even when another live session is the sole candidate.
        # UNAMBIGUOUS-only: zero or >= 2 corroborated candidates -> fall
        # through to the fail-safe default.
        if (
            fallback
            and is_safe_path_component(fallback)
            and not (teams_root / fallback / "config.json").exists()
            and _journal_has_team_activity()
        ):
            # Reuse the winner the #1509 guard may already have computed in
            # branch-2 (single census pass per resolution); compute it only
            # when branch-2 never ran it.
            if census_winner is None:
                census_winner = _resume_census_unique_candidate(
                    teams_root, session_id, process_key
                )
            if census_winner is not None:
                return census_winner
        return fallback
    except Exception:
        # TOTAL fail-safe: home-resolution RuntimeError (get_claude_config_dir
        # -> Path.home, the teams_dir=None branch), a non-str teams_dir
        # TypeError (Path(teams_dir)), or any other unexpected error -> the
        # persisted/computed default. (In the identity-match loop session_id is
        # only string-compared to leadSessionId; the branch-2 fallthrough DOES
        # compose teams_root / session_id, but only AFTER is_safe_path_component
        # gates it, and the is_dir()/exists() probes raise at most an
        # OSError-family error that THIS except catches — so session_id is still
        # not an uncaught raise source; see the NOTE in the docstring above.)
        # NEVER raises — get_team_name and the heal path depend on this contract.
        if default is not None:
            return default
        try:
            return get_pact_context().get("team_name", "")
        except Exception:
            return ""


def get_team_name() -> str:
    """Convenience: return the identity-matched team name, lowercased.

    Detect-and-align (#989): resolves the REAL platform team for this session
    via ``_resolve_aligned_team_name`` (identity match on
    ``config.json['leadSessionId']``) when the persisted SSOT team_name is
    NON-EMPTY, using the persisted value as the fail-safe default. Stays a
    PURE READ — never writes.

    EMPTY-SSOT SHORT-CIRCUIT — DELIBERATE SECURITY FAIL-CLOSED GATE (do not
    remove). When the persisted context team_name is EMPTY, return "" WITHOUT
    running identity-match. An empty SSOT is the existing "team unknown →
    refuse" signal: every downstream consumer (the dispatch gate, etc.)
    DENYs fail-closed on an empty team_name rather than guessing a path
    segment. Identity-match must NOT recover a team from an EMPTY SSOT — that
    would over-reach the fail-closed guard pinned by
    test_empty_ssot_team_fails_closed_both_modes. #989's real targets
    (resume-revert, Desktop full-UUID divergence) all have a NON-EMPTY but
    WRONG persisted value, so the gate still aligns them; only the
    empty/"unknown" case is short-circuited. The tmux leg already
    fails-closed (no identity match), but the empty-SSOT case must fail-closed
    in BOTH topologies — including the in-process leg where a real dir would
    otherwise identity-match.

    Per-process cached in ``_aligned_cache`` (born-and-die per process; see
    the module-global's cold-start-trap comment). The ``.lower()``
    normalization is preserved exactly as before — applied HERE, on the
    resolver's return, AFTER the resolver has path-safety-checked the raw
    matched-dir name. Empty string on error.
    """
    global _aligned_cache
    if _aligned_cache is not None:
        return _aligned_cache
    # Read the persisted SSOT first. An empty value is the fail-closed signal
    # (see the security-gate note above) — short-circuit BEFORE identity-match.
    #
    # LATENT COUPLING (the config-less fix depends on this): the
    # _resolve_aligned_team_name BRANCH-2 config-less fallback (session-id-
    # anchored teams/<uuid>/ resolution) is reached ONLY through the non-empty
    # path below. So branch-2's config-less reachability DEPENDS on the
    # persisted team_name being non-empty here. That holds today because
    # session_init persists a non-empty computed default (generate_team_name ->
    # session-<id8>, threaded as the resolver default at session_init main()).
    # If a future change ever persisted an EMPTY team_name, this short-circuit
    # would return '' BEFORE branch-2 ran and the config-less Desktop/SDK fix
    # would SILENTLY stop firing (the deadlock would return) — with no error,
    # because '' is the legitimate fail-closed "team unknown -> refuse" signal.
    # Do NOT "fix" that by recovering a team from an empty SSOT here: that would
    # break the deliberate fail-closed gate (test_empty_ssot_team_fails_closed_
    # both_modes). The correct invariant to preserve is upstream: keep the
    # persisted SSOT non-empty for a real session.
    ctx_team = get_pact_context().get("team_name", "")
    if not ctx_team:
        _aligned_cache = ""
        return _aligned_cache
    # Non-empty SSOT: identity-match can UPGRADE it to the real platform dir
    # (or no-op back to ctx_team on a cold-start / no-match). This is also the
    # ONLY path that reaches the branch-2 config-less fallback (see the LATENT
    # COUPLING note above).
    resolved = _resolve_aligned_team_name(get_session_id(), default=ctx_team)
    _aligned_cache = resolved.lower()
    return _aligned_cache


def membership_team(store_name: str) -> str:
    """The team whose members, roles and names apply beside tasks read from the
    folder `store_name`: the session's team, or that folder's name without one."""
    return get_team_name() or store_name


def get_session_id() -> str:
    """Convenience: return session_id from context. Empty string on error."""
    return get_pact_context().get("session_id", "")


def get_project_dir() -> str:
    """Convenience: return project_dir from context. Empty string on error."""
    return get_pact_context().get("project_dir", "")


def get_session_dir() -> str:
    """Return the session-scoped directory path, or '' if unavailable.

    Constructs: ~/.claude/pact-sessions/{slug}/{session_id}/

    Uses get_session_id() and get_project_dir() from the cached context.
    Returns "" if either is unavailable.

    The returned path may not exist on disk — callers must create it
    (mkdir -p) before writing files.
    """
    session_id = get_session_id()
    project_dir = get_project_dir()
    if not session_id or not project_dir:
        return ""
    slug = project_slug(project_dir)
    return str(_build_session_path(slug, session_id))


# The prune ledger: one file per project slug, beside its session folders
# (`<config root>/pact-sessions/<slug>/PRUNE_LEDGER_NAME`). The session reaper
# appends one JSON line per session folder it deletes, so the legacy-bucket
# evidence a session folder carried outlives the folder. The reaper iterates
# directories only, so it never reaps this file. The writer
# (`session_end._record_pruned_session`) and the memory store's evidence reader
# both name the file through this constant.
PRUNE_LEDGER_NAME = "pruned-sessions.jsonl"

# A compaction drops lines a session's only record may lie in, so it first
# leaves this marker beside the ledger, for good. The writer
# (`session_end._mark_ledger_cut`) and the memory store's reader
# (`memory_api._legacy_session_census`) both name it through this constant:
# while a marker exists, a session found in no record keeps its bucket from
# being moved without approval.
PRUNE_LEDGER_CUT_NAME = PRUNE_LEDGER_NAME + ".cut"

# A slug whose prune ledger cannot be written keeps every session folder past
# its age, since each is kept until its evidence line lands. The reaper then
# records the cause in `<config root>/pact-sessions/PRUNE_LEDGER_FAULT_PREFIX
# <slug>` (beside the slug folders, which may be the unwritable part), and
# removes it once a line lands; SessionStart reads it (`read_prune_ledger_fault`)
# and tells the user.
PRUNE_LEDGER_FAULT_PREFIX = ".prune-ledger-fault-"
_PRUNE_LEDGER_FAULT_MAX_BYTES = 1024
# The name prefix of the file `prune_ledger_writable` writes and removes.
_PRUNE_LEDGER_TRIAL_PREFIX = ".prune-ledger-trial."
# When this module was loaded: a trial file last written before it was left
# by an earlier process, since this one had not yet made any.
_LOADED_AT = time.time()


def prune_ledger_fault_path(sessions_root: Path, slug: str) -> Path:
    """The fault record of `slug`'s prune ledger under `sessions_root`."""
    return Path(sessions_root) / (PRUNE_LEDGER_FAULT_PREFIX + slug)


def read_prune_ledger_fault(sessions_root: Path, slug: str) -> str | None:
    """The cause recorded for `slug`'s unwritable prune ledger, or None when
    no record is there or it is not one: a regular file of at most 1 KiB whose
    first line is printable text. Never raises."""
    path = prune_ledger_fault_path(sessions_root, slug)
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with open(path, "rb") as handle:
            data = handle.read(_PRUNE_LEDGER_FAULT_MAX_BYTES + 1)
    except (OSError, ValueError):
        return None
    if len(data) > _PRUNE_LEDGER_FAULT_MAX_BYTES:
        return None
    cause = data.decode("utf-8", "replace").split("\n", 1)[0].strip()
    return cause if cause and cause.isprintable() else None


def prune_ledger_writable(sessions_root: Path, slug: str) -> bool:
    """Whether `slug`'s prune ledger can be written now, so a recorded fault
    (`read_prune_ledger_fault`) no longer holds: the ledger is absent or a
    regular file that opens for append, and its folder takes a new file and
    a write. A slug folder that is gone also answers True: it holds no
    session folder to keep, and the next session's own folder creates it
    anew. The trial file is removed, and so is each trial file an earlier
    process left when it died before removing its own (`_drop_stale_trials`);
    the ledger itself is not created or changed. False on any other doubt.
    Never raises."""
    slug_dir = Path(sessions_root) / slug
    ledger = slug_dir / PRUNE_LEDGER_NAME
    try:
        try:
            os.lstat(slug_dir)
        except FileNotFoundError:
            return True
        try:
            if not stat.S_ISREG(os.lstat(ledger).st_mode):
                return False
            os.close(os.open(
                ledger,
                os.O_WRONLY | os.O_APPEND
                | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
            ))
        except FileNotFoundError:
            pass
        _drop_stale_trials(slug_dir)
        fd, trial = tempfile.mkstemp(dir=str(slug_dir), prefix=_PRUNE_LEDGER_TRIAL_PREFIX)
        try:
            # About one ledger line, so a full disk answers False.
            return os.write(fd, b"\n" * 512) == 512
        finally:
            os.close(fd)
            try:
                os.unlink(trial)
            except FileNotFoundError:
                # Another process's sweep took it; the write above stands.
                pass
    except Exception:
        return False


def _drop_stale_trials(slug_dir: Path) -> None:
    """Remove each trial file in `slug_dir` that an earlier process left: a
    regular file (not a symlink, not a folder) whose name starts with the
    trial prefix and whose last write is older than this module's load. A
    trial another process is writing now is newer than that, unless that
    process started before this one and is between its write and its
    removal; its own removal then finds the file gone and passes. A file
    that cannot be read or removed is left. Never raises."""
    try:
        with os.scandir(slug_dir) as entries:
            names = [entry.name for entry in entries if entry.name.startswith(_PRUNE_LEDGER_TRIAL_PREFIX)]
    except OSError:
        return
    for name in names:
        path = os.path.join(slug_dir, name)
        try:
            status = os.lstat(path)
            if stat.S_ISREG(status.st_mode) and status.st_mtime < _LOADED_AT:
                os.unlink(path)
        except OSError:
            pass


# A session context file is a few hundred bytes; anything larger is not one.
SESSION_CONTEXT_MAX_BYTES = 64 * 1024

# A journal's first event is a small JSON line; a longer one reads as no date.
_JOURNAL_FIRST_LINE_MAX_BYTES = 64 * 1024


# The `source` values of a `session_start` that begins a session id:
# `startup`, and `clear` and `fork`, which each continue under a new id and
# so a new folder. None is a start written before the field existed.
# `resume` and `compact` continue an id, so a journal that begins with one
# began after the session did. `unknown`, which SessionStart writes for a
# source outside its five names, is left out on purpose: a start nobody has
# named cannot be told from a continued session, so it dates nothing.
_FIRST_START_SOURCES = (None, "startup", "clear", "fork")


def _journal_first_start(folder) -> str | None:
    """The `ts` of the first event in `<folder>/session-journal.jsonl`, when
    it is a zone-aware ISO-8601 time, else None. Never raises.

    A resume or a heal rewrites the context file's `started_at` but keeps
    the session folder and appends to its journal, so the journal's first
    event dates the session's first start when SessionStart wrote it AT a
    first start (`_FIRST_START_SOURCES`). None when the first event is
    anything else: a `session_start` whose source is a resume or a
    compaction (the journal began after the session did), one a prompt
    recorded because SessionStart recorded none, or any other event that
    landed first after SessionStart's write failed; the session's real start
    is then unknown, and a later date would read as newer than it is. Reads at most
    `_JOURNAL_FIRST_LINE_MAX_BYTES` of a regular file (a symlink or FIFO is
    refused, as for the context file).
    """
    path = os.path.join(folder, "session-journal.jsonl")
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        fd = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0),
        )
    except Exception:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        head = os.read(fd, _JOURNAL_FIRST_LINE_MAX_BYTES)
        first = json.loads(head.split(b"\n", 1)[0].decode("utf-8"))
        # ONLY SESSIONSTART'S OWN `session_start` AT A FIRST START DATES THE
        # SESSION. One written at a prompt (`source: prompt`, from
        # bootstrap_prompt_gate), at a resume or a compaction, with a source
        # this list does not name, or any other first event dates a later
        # moment, not the session's start.
        if (
            not isinstance(first, dict)
            or first.get("type") != "session_start"
            or first.get("source") not in _FIRST_START_SOURCES
        ):
            return None
        ts = first.get("ts")
        if isinstance(ts, str) and datetime.fromisoformat(ts).tzinfo is not None:
            return ts
        return None
    except Exception:
        return None
    finally:
        os.close(fd)


def read_session_record(folder) -> dict | None:
    """`<folder>/pact-session-context.json` as a dict, or None. Never raises.

    Its `started_at` is the EARLIER of the recorded value and the first
    journal event's time (`_journal_first_start`), because a resume or a
    heal records its own time there. A recorded value earlier than the
    journal's first event is kept although the journal does not confirm it:
    the earlier date is the safe one to compare with a repository's
    creation. With no readable first journal event the start cannot be
    checked, and `started_at` is removed: the record then names its
    folder but dates nothing, so it never counts as evidence that a bucket
    is this repository's (it can still place the session elsewhere). Both
    readers compare it with a repository's `description` ctime.

    The two readers that take a session folder's record as evidence (the
    reaper's prune-ledger line and the memory store's session census) read it
    here. Only a REGULAR file is read: a symlink is refused by lstat and by
    O_NOFOLLOW, O_NONBLOCK keeps a FIFO from blocking the open, and a file
    larger than `SESSION_CONTEXT_MAX_BYTES` is refused rather than read.
    """
    path = os.path.join(folder, "pact-session-context.json")
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        fd = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0),
        )
    except Exception:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = b""
        while len(data) <= SESSION_CONTEXT_MAX_BYTES:
            chunk = os.read(fd, SESSION_CONTEXT_MAX_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
        if len(data) > SESSION_CONTEXT_MAX_BYTES:
            return None
        record = json.loads(data.decode("utf-8"))
        if not isinstance(record, dict):
            return None
    except Exception:
        return None
    finally:
        os.close(fd)
    first = _journal_first_start(folder)
    if first is None:
        record.pop("started_at", None)
        return record
    recorded = record.get("started_at")
    try:
        recorded_time = datetime.fromisoformat(recorded) if isinstance(recorded, str) else None
    except ValueError:
        recorded_time = None
    # A recorded start with no zone cannot be ordered against the journal's
    # zone-aware one, so it is unusable and the journal's time dates the session.
    if (
        recorded_time is not None
        and recorded_time.tzinfo is not None
        and recorded_time < datetime.fromisoformat(first)
    ):
        return record
    record["started_at"] = first
    return record


def reconstruct_session_dir(project_dir: str, session_id: str) -> str:
    """Reconstruct the absolute session directory from explicit context-file
    fields — the off-lead, frame-independent counterpart to get_session_dir().

    An off-lead reader (notably the `pact-secretary` harvest, which runs in a
    teammate frame where get_session_dir() false-returns '') resolves the dir by
    reading `pact-session-context.json` and passing its `project_dir` +
    `session_id` fields here. Both fields are persisted RAW (write_context stores
    the caller-supplied values; init() sanitizes only the PATH segment it builds,
    not the stored field — see build_context_cache / the write_context contract),
    so this helper MUST reproduce the writer's path-sanitization to land on the
    SAME on-disk directory init() wrote to:

      - session_id: sanitized via _UNSAFE_SLUG_CHARS_RE (mirrors the substitution
        init() applies to the id before building the context path).
      - slug: derived by project_slug() and sanitized + traversal-guarded
        inside _build_session_path (the single source of truth for the slug leg).

    Routing BOTH axes through the writer's derivation (the regex for the id, the
    shared path-builder for the slug) makes this SSOT-by-construction: an off-lead
    reconstruction cannot drift from the writer, and a future change to either
    guard updates both the writer and this reader at once. Without this, a
    project basename or session_id containing a non-`[A-Za-z0-9_-]` character
    (e.g. a dot or space) would reconstruct a DIFFERENT directory than the one the
    journal was written to → the off-lead read silently returns 0 events.

    Args:
        project_dir: The `project_dir` field from pact-session-context.json.
        session_id: The `session_id` field from pact-session-context.json (raw).

    Returns:
        The absolute session directory path, or '' if either input is falsy
        (matching get_session_dir()'s empty-on-unavailable contract).
    """
    if not project_dir or not session_id:
        return ""
    safe_id = _UNSAFE_SLUG_CHARS_RE.sub("_", str(session_id))
    slug = project_slug(project_dir)
    return str(_build_session_path(slug, safe_id))


def get_plugin_root() -> str:
    """Convenience: return plugin_root from context. Falls back to the
    CLAUDE_PLUGIN_ROOT env var (exported into every hook process by the
    harness) when the context-file value is empty or the file is missing.

    Fallback-AFTER-file-read, never a replacement: the file value wins
    whenever it is non-empty, and the uniform ``or`` covers both the
    file-missing and field-empty cases. If the platform ever regresses
    the env export, behavior degrades to the historical file-only read
    rather than introducing a new failure mode. Empty string when both
    sources are unavailable.
    """
    # Provenance / defense-in-depth (security review): in the empty-context
    # case the env value flows into is_marker_set's signature computation
    # (sha256(sid|plugin_root|version|1)), i.e. the fallback root PARTICIPATES
    # in bootstrap-marker verification. CLAUDE_PLUGIN_ROOT is operator/
    # harness-owned — exported by the platform into every hook process, the
    # same trust domain as this hook itself — and is not reflectable from
    # untrusted request content. No new privilege boundary: a wrong or
    # tampered env value makes the marker's compare_digest FAIL → marker
    # False → fail-closed, and the context-file value always wins when
    # non-empty.
    return get_pact_context().get("plugin_root", "") or os.environ.get(
        "CLAUDE_PLUGIN_ROOT", ""
    )


def generate_team_name(input_data: dict) -> str:
    """
    Generate a session-unique PACT team name.

    Uses the first 8 characters of the session_id from the SessionStart hook
    stdin JSON to create a unique team name like "session-0001639f". Falls back
    to a random 8-character hex suffix if session_id is not in stdin.

    Args:
        input_data: Parsed JSON from stdin (SessionStart hook input)

    Returns:
        Team name string like "session-0001639f"
    """
    # INVARIANT: all PACT-minted team directory names MUST be produced by
    # this function. Output is lowercase ASCII hex ([a-f0-9-]) prefixed
    # with "session-" to ADOPT the platform's implicit per-session team:
    # Claude Code v2.1.178+ auto-creates exactly one team per session named
    # "session-" + session_id[:8] (at ~/.claude/teams/session-<id8>/) and
    # IGNORES the Agent(team_name=) arg. Deriving the same name makes
    # get_team_name() resolve the REAL platform store, and every
    # team-scoped consumer reads through that single minted value.
    #
    # Reaper coupling: the cleanup_old_tasks skip-set keys off
    # get_team_name(), so it protects the current session's tasks dir
    # (~/.claude/tasks/session-<id8>/). The cleanup_old_teams teams-reaper
    # stays "^pact-"-scoped and therefore does NOT reap "session-" dirs at
    # all — the platform owns teardown of its own session-* namespace, so
    # this prefix change cannot expose the live team dir to reaping. The
    # [a-f0-9-] charset constraint is retained because the tasks skip-set's
    # allowlist still relies on it. Exception: in a cloud session
    # `cloud_team_default` passes the platform's full session id as the
    # resolver *default*; that id is adopted, not minted, and satisfies the
    # same `[a-f0-9-]` charset.
    raw_id = input_data.get("session_id")
    session_id = str(raw_id) if raw_id else ""
    if session_id:
        suffix = re.sub(r"[^a-f0-9-]", "", session_id[:8]) or secrets.token_hex(4)
    else:
        suffix = secrets.token_hex(4)
    return f"session-{suffix}"


# Cloud harness signal (#1666). is_cloud_session() is the ONLY env read of
# CLAUDE_CODE_REMOTE in PACT, and never an input of the harness stamp.
# Absent/other value -> local behaviour.
CLOUD_SESSION_ENV = "CLAUDE_CODE_REMOTE"
LEAD_ADDRESS_LOCAL = "team-lead"
LEAD_ADDRESS_CLOUD = "main"
LEAD_ADDRESSES = frozenset({LEAD_ADDRESS_LOCAL, LEAD_ADDRESS_CLOUD})
# A cloud session id is a lowercase UUID (8-4-4-4-12 hex). The strict shape
# rejects degenerate ids such as "-" or "--" that the [a-f0-9-] charset alone
# admits; any other id falls back to generate_team_name.
_FULL_SESSION_ID_RE = re.compile(
    r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}"
)


def is_cloud_session() -> bool:
    """True iff this process runs in a cloud session (CLAUDE_CODE_REMOTE=true)."""
    return os.environ.get(CLOUD_SESSION_ENV, "").strip().lower() == "true"


def cloud_team_default(session_id: str) -> str | None:
    """The resolver default for a cloud session: the full session id, which
    the platform uses as the team name there. None when not cloud, or when
    the id is not a lowercase UUID that is also a safe single path component
    (caller falls back to generate_team_name)."""
    if not is_cloud_session():
        return None
    sid = str(session_id or "")
    if (
        sid
        and not _is_unknown_or_missing_session(sid)
        and _FULL_SESSION_ID_RE.fullmatch(sid)
        and is_safe_path_component(sid)
    ):
        return sid
    return None


def resolve_lead_address() -> str:
    """The lead's SendMessage address for this harness, from the environment."""
    return LEAD_ADDRESS_CLOUD if is_cloud_session() else LEAD_ADDRESS_LOCAL


def _valid_lead_address(value: object) -> str:
    """Read-boundary allowlist: an allowlisted value, else ""."""
    return value if isinstance(value, str) and value in LEAD_ADDRESSES else ""


def get_lead_address() -> str:
    """Recorded lead address for this session; when none is recorded (or the
    recorded value is not allowlisted), the environment-derived value. Never
    returns anything outside LEAD_ADDRESSES."""
    return get_pact_context().get("lead_address") or resolve_lead_address()


def _is_unknown_or_missing_session(raw_id: object) -> bool:
    """Return True if the session_id is missing, blank, a sentinel, or contains control chars.

    Single canonical predicate for the malformed-stdin gate. Three call
    sites consult this helper so the gates can never drift: the persistence
    call sites at the top of session_init's main() (build_context_cache +
    persist_context + append_event), the CLAUDE.md write at session_init
    step 5b, and the self-heal gate in heal_context_if_missing() below
    (a missing/sentinel id would make generate_team_name go RANDOM and
    create an unreapable session dir). Drift previously allowed
    three corruption classes:

    * Whitespace-only ids (e.g. `"   "`) were truthy and bypassed
      `not raw_id`, leaking through to the context-persist path
      (build_context_cache resolves it, persist_context mkdir's it) as a
      literal directory name.
    * An attacker-supplied `"unknown-foo"` value passed `not raw_id` because
      the string is non-empty, then later passed `startswith("unknown")`
      and was written into CLAUDE.md anyway via a different code path.
    * A session_id containing C0 control characters (newline, CR, NUL,
      etc.) passed all existing non-empty/non-sentinel checks but, when
      interpolated into the ``- Resume:`` line
      (``claude --agent PACT:pact-orchestrator --resume {session_id}``)
      by update_session_info, could inject a fake CLAUDE.md line via
      embedded newlines. The unified helper strips C0 controls to close
      this injection path at the session_id entry point.

    The unified helper rejects all of: None, non-strings, empty strings,
    whitespace-only strings, any string already shaped like the
    `unknown-*` sentinel, and any string containing C0 control characters
    or DEL.
    """
    if not raw_id:
        return True
    if not isinstance(raw_id, str):
        return True
    stripped = raw_id.strip()
    if not stripped:
        return True
    if SESSION_ID_CONTROL_CHARS_RE.search(raw_id):
        return True
    return stripped.startswith("unknown-")


def resolve_agent_name(
    input_data: dict,
    team_name: str | None = None,
    teams_dir: str | None = None,
) -> str:
    """
    Resolve the human-readable agent name from hook stdin JSON.

    Resolution chain:
    1. input_data["agent_name"] — if present, use directly
    2. input_data["agent_id"] string split — if contains "@", split and
       return the name part (format: "name@team_name")
    3. input_data["agent_id"] → lookup in team config members array
    3.5. input_data["session_id"] → self-registration registry self-lookup,
       split "@" and return the name part (recovers a tmux teammate's name
       that is absent from hook stdin; fail-safe, falls through on miss)
    4. input_data["agent_type"] → strip "pact-" prefix as fallback name, after
       one leading "PACT:" when "pact-" follows it
    5. "" — unknown agent (main process, non-PACT context)

    Args:
        input_data: Parsed stdin JSON from the hook
        team_name: Override team name (defaults to get_team_name())
        teams_dir: Override teams directory path (for testing)

    Returns:
        Agent name string, or "" if unresolvable
    """
    # Step 1: direct agent_name field
    agent_name = input_data.get("agent_name")
    if agent_name:
        return str(agent_name)

    # Step 2: agent_id string split (common case — avoids file I/O)
    agent_id = input_data.get("agent_id")
    if agent_id and "@" in str(agent_id):
        return str(agent_id).split("@")[0]

    # Step 3: agent_id → team config lookup (fallback for non-@ formats)
    if agent_id:
        resolved_team = team_name if team_name else get_team_name()
        if resolved_team:
            name = _lookup_agent_in_team_config(
                str(agent_id), resolved_team, teams_dir
            )
            if name:
                return name

    # Step 3.5: own session_id → self-registration registry. Recovers a tmux
    # teammate's friendly name@team, which is ABSENT from tmux hook stdin (no
    # agent_name / agent_id), by self-looking-up its OWN session_id. Skipped
    # for any frame in the lead's session (is_lead_context_frame): an
    # in-process teammate's Bash/Edit frame carries neither agent_name nor
    # agent_id and reaches this step, and every in-process teammate shares the
    # lead's session_id, so a registry row under that id names whichever
    # teammate registered last, never the actor. Such frames fall to Step 4.
    # resolve() is fail-safe (None on any miss/error, never raises); on None
    # we fall through to Step 4. The value is name@team — return the name
    # half, matching Step 2's split("@")[0] shape.
    session_id = input_data.get("session_id")
    if session_id and not is_lead_context_frame(input_data):
        resolved = _registry_resolve(str(session_id))
        if resolved and "@" in resolved:
            return resolved.split("@")[0]

    # Step 4: agent_type → strip "pact-" prefix. The namespaced spelling
    # "PACT:pact-<name>" resolves like "pact-<name>"; a "PACT:" not followed by
    # "pact-" is left in place, so every other value resolves as before.
    agent_type = input_data.get("agent_type")
    if agent_type:
        type_str = str(agent_type)
        unqualified = strip_pact_namespace(type_str)
        if unqualified.startswith("pact-"):
            return unqualified[len("pact-"):]
        return type_str

    # Step 5: unresolvable
    return ""


# Lead agent_type spellings — the single source of truth for is_lead /
# classify_session_role. Both forms the harness can stamp when the
# orchestrator is launched: the qualified `--agent PACT:pact-orchestrator`
# and the unqualified `--agent pact-orchestrator`. Case-SENSITIVE exact
# match (a mixed-case spelling is NOT a lead). Deliberately a 2-element
# literal, NOT derived from _specialist_registry(): pact-orchestrator.md
# lives in agents/, so a registry-derived set would both conflate the
# orchestrator with a specialist AND miss the qualified `PACT:` spelling.
LEAD_AGENT_TYPES = frozenset({"PACT:pact-orchestrator", "pact-orchestrator"})

# The platform spells a plugin agent `<plugin name>:<agent>`, and this plugin
# is named PACT.
PACT_NAMESPACE = "PACT:"


def strip_pact_namespace(value: str) -> str:
    """``value`` without one leading ``PACT:``. Case-sensitive; no other
    namespace is stripped."""
    if value.startswith(PACT_NAMESPACE):
        return value[len(PACT_NAMESPACE):]
    return value


def is_lead(input_data: dict) -> bool:
    """Return True iff this hook frame belongs to the PACT team-lead.

    Reads the TOP-LEVEL ``agent_type`` field DIRECTLY (not via
    ``resolve_agent_name``) and tests membership in ``LEAD_AGENT_TYPES``.
    Reading ``agent_type`` directly drops ``resolve_agent_name``'s Step-4
    prefix-strip ambiguity and the ``agent_id`` resolution surface entirely
    out of the role decision: the lead/teammate question reduces to one
    dict lookup on one harness-set field.

    PURE: reads ONLY ``agent_type``. Never reads ``tool_input``,
    ``agent_id``, environment variables, or team config — purity is a
    tested assertion (a future author must not smuggle other signals in).

    TOTAL (given a dict): never raises when ``input_data`` is a dict. The
    membership test is guarded by an ``isinstance(..., str)`` check because
    ``x in frozenset`` raises ``TypeError`` for an unhashable ``x`` (a malformed
    ``agent_type`` that is a list/dict) — and a non-string ``agent_type`` is
    definitionally not a lead spelling anyway, so it short-circuits to False.
    ``dict.get`` on a non-dict input would still raise, so callers that may pass
    a non-dict must guard upstream; in practice every hook parses stdin into a
    dict before calling. Totality preserves each gate's existing exception
    posture (``bootstrap_gate`` fail-CLOSED; the pin gates fail-OPEN) — a raising
    predicate would change that per-gate fail semantics. (We deliberately do NOT
    add an ``isinstance(input_data, dict)`` guard: it would change those per-gate
    postures, which rely on a non-dict stdin raising through to each gate's own
    try/except.)

    COORDINATION CONTROL, NOT A SECURITY BOUNDARY. This predicate decides
    *coordination* (which frame performs lead-only writes / drives the
    bootstrap gate), not *authorization*. Lead, teammate, and plain frames
    all run as the same OS user, so there is no privilege boundary to
    breach here. ``agent_type`` is harness-spawn-set from process context
    and is NOT reflectable from untrusted request content (prompt text,
    file-under-review, tool arguments cannot forge it) — but a future
    author must NOT hang an access-control decision on this function.

    EMPIRICAL PROVENANCE. ``agent_type`` is the UNIVERSAL role discriminator:
    it is the field that carries the lead/teammate signal on every hook event
    where this predicate is READ — SessionStart, UserPromptSubmit, PreToolUse,
    PostToolUse (including the ``TaskCreate`` / ``TaskUpdate``-matched frames),
    TaskCompleted, and PostCompact. ONE EXCEPTION, captured live: an in-process teammate's
    compaction frames (PreCompact, SessionStart with ``source: compact``, and
    PostCompact) fire in the lead's process carrying the LEAD's ``agent_type``,
    so this predicate returns True for them. ``shared/compaction_owner.py``
    settles whose compaction it was from the transcripts, after the compaction
    hooks have returned. The signal is VALUE-MEMBERSHIP,
    not field-presence: a lead
    stamps one of the two ``LEAD_AGENT_TYPES`` spellings, a teammate stamps its
    specialist value (e.g. ``pact-architect``), and a plain / non-PACT primary
    frame omits the field entirely. ``agent_id`` / ``agent_name`` / ``team_name``
    are ABSENT on tmux frames — a predicate keyed on any of those would mis-
    resolve, which is exactly why this one keys on ``agent_type`` alone.

    Capture scope (Claude Code 2.1.167). Verbatim tmux stdin was captured for
    SessionStart, UserPromptSubmit, PostToolUse, and TaskCompleted. The
    TaskCompleted hook (``agent_handoff_emitter``) reads this predicate: to
    skip the emit on an owned task for a frame that passes
    ``is_canonical_journal_frame`` and carries a non-blank, non-lead
    ``agent_type``; to keep its no-context deferral line silent in a lead
    frame, whose completion the lead-side emit reports; and through
    ``shared/frame_role.classify_frame`` to label that line.
    PreToolUse was captured later
    (Claude Code 2.1.177), and PostCompact was captured for a lead on 2026-08-26
    and, with PreCompact and SessionStart(compact), for an in-process teammate
    and a lead on 2026-09-14. The captured
    frames live in ``tests/fixtures/role_frames.py`` (the ``captured_*``
    accessors); the per-event truth table — which rows are captured vs inferred
    — is in ``hooks/shared/HOOK_STDIN_DISCRIMINATORS.md``.

    Args:
        input_data: Parsed stdin JSON from the hook.

    Returns:
        True iff ``input_data["agent_type"]`` is one of LEAD_AGENT_TYPES.
    """
    agent_type = input_data.get("agent_type")
    # isinstance guard keeps the predicate TOTAL: `x in frozenset` raises
    # TypeError for an unhashable x (list/dict). A non-string agent_type is
    # not a lead spelling, so short-circuit to False.
    return isinstance(agent_type, str) and agent_type in LEAD_AGENT_TYPES


def classify_session_role(input_data: dict) -> str:
    """Classify the hook frame's session role as a 3-way value.

    A bare ``is_lead`` boolean cannot separate "teammate" from "neither"
    (a non-PACT / no-``--agent`` primary frame). The startup warning in
    session_init needs that distinction — it fires ONLY for the "unknown"
    role — so this companion classifier reads the same ``agent_type`` field
    and the same ``LEAD_AGENT_TYPES`` SSOT as ``is_lead``.

        lead     := agent_type in LEAD_AGENT_TYPES
        teammate := agent_type present (truthy) and not in LEAD_AGENT_TYPES
        unknown  := agent_type absent (None / missing / empty)

    PURE / TOTAL on the same contract as ``is_lead``. Same coordination-not-
    security caveat applies.

    Args:
        input_data: Parsed stdin JSON from the hook.

    Returns:
        One of ``"lead"``, ``"teammate"``, ``"unknown"``.
    """
    # Delegate the lead test to is_lead so there is a SINGLE expression of
    # "what lead means" (DRY) — a future change to the lead predicate (e.g.
    # normalization) then lands in one place. is_lead carries the isinstance
    # guard that keeps the membership test TOTAL for an unhashable agent_type.
    if is_lead(input_data):
        return "lead"
    if input_data.get("agent_type"):
        return "teammate"
    return "unknown"


def _read_lead_session_id(team_name: str, teams_dir: str | None = None) -> str:
    """Read the top-level ``leadSessionId`` from
    ``~/.claude/teams/{team_name}/config.json``.

    LOGIC-PARITY: this is the SSOT copy — ``task_claim_gate`` imports it
    directly (its former inline copy is consolidated here; the ``teams_dir``
    test override is part of the shared signature). The ONE remaining inline
    copy is ``session_registry._read_lead_session_id``, INLINED there by
    design: that module's self-contained-leaf invariant forbids ``shared.*``
    imports, so it must not be re-pointed here. Keep the two implementations
    behaviorally identical — the behavioral-parity drift-guard test compares
    them on the same logical inputs.

    Fail-safe: returns "" on any of: unsafe team_name, missing/unreadable
    file, malformed JSON, non-object top-level, or a missing/non-string key.
    Callers treat "" as "topology unresolvable" and take their own fail-safe
    branch. Never raises.

    CURRENCY DEPENDENCY (shared with both parity copies): the value is only
    as current as the platform-maintained team config — a stale
    ``leadSessionId`` after a session resume can misclassify an in-process
    frame as tmux (or vice-versa). Consumers must bound that blast radius to
    coordination-only decisions (see ``is_canonical_journal_frame``).
    """
    if not is_safe_path_component(team_name):
        return ""
    if teams_dir:
        config_path = Path(teams_dir) / team_name / "config.json"
    else:
        config_path = get_claude_config_dir() / "teams" / team_name / "config.json"
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
        lead_session_id = data.get("leadSessionId")
    except (OSError, json.JSONDecodeError, ValueError, AttributeError, TypeError, RecursionError):
        return ""
    return lead_session_id if isinstance(lead_session_id, str) else ""


def is_lead_context_frame(input_data: dict) -> bool:
    """True iff this frame's stdin ``session_id`` is the session a PACT lead
    context file was written for: the lead's own frame, or an in-process
    teammate's frame (it shares the lead's session id and project dir).

    The context file lives under the stdin session id, and only a lead frame
    persists it, so a non-empty context ``session_id`` equal to the frame's
    id places the frame in the lead's session. That holds after a resume
    into a re-provisioned team, where the team config's ``leadSessionId``
    names an id no hook frame carries, because the stdin id never changes.
    A tmux teammate has its own session id and no context file at that
    path, so it reads False.

    Calls ``init(input_data)`` itself (a no-op once the context path is
    set). Never raises: False on any error.
    """
    try:
        sid = input_data.get("session_id")
        if not (isinstance(sid, str) and sid):
            return False
        init(input_data)
        context_sid = get_pact_context().get("session_id", "")
        return bool(context_sid) and sid == context_sid
    except Exception:
        return False


def is_lead_session_frame(
    input_data: dict, team_name: str, lead_session_id: str | None = None
) -> bool:
    """True iff this frame runs in the lead's session: the lead-context leg
    (``is_lead_context_frame``) or the frame's ``session_id`` equals
    ``team_name``'s config ``leadSessionId``. A caller that has already read
    that config passes its ``lead_session_id`` (None reads the config).

    The caller passes the team. Resolving it here through
    ``get_team_name()`` would make the config leg dead, because that
    resolver returns "" whenever the context is empty, which is exactly
    the frame the config leg exists for (a lead frame before its context
    is persisted). Never raises: False on any error.
    """
    try:
        if is_lead_context_frame(input_data):
            return True
        sid = input_data.get("session_id")
        if not (isinstance(sid, str) and sid):
            return False
        if lead_session_id is None:
            lead_session_id = _read_lead_session_id(team_name)
        return bool(lead_session_id) and sid == lead_session_id
    except Exception:
        return False


def is_canonical_journal_frame(input_data: dict) -> bool:
    """True iff THIS process's journal writes land in the canonical
    (lead-session) journal: the lead frame in either teammateMode, or an
    in-process teammate frame. False for a tmux teammate frame (distinct
    session_id) and on ANY resolution failure of the topology leg: skipping
    defers durability to the completion-time seams — never worse than the
    shipped baseline — while emitting from a misclassified frame could silo
    the event AND poison the shared content-hash marker namespace,
    suppressing a later canonical emit. The is_lead leg is independent of
    config readability, so lead-written keys keep full both-modes coverage
    even when the topology leg cannot resolve. Never raises.

    The topology leg (non-lead frames) admits the lead's session by either
    id: the config's leadSessionId, or the session id the lead context
    records (is_lead_context_frame), which stays true after a resume into a
    re-provisioned team whose leadSessionId no frame carries. It does so
    ONLY while the config of the RAW persisted team_name is readable. That
    is the team whose store the per-write emit legs read
    (tasks/<persisted team>/) and whose marker namespace they claim. When
    that config is gone, the persisted name is the stale one, and a task
    file with the same id there belongs to the old team, so emitting would
    journal the old team's content; skipping is a deliberate safety rule
    there, deferring to the lead's completion seam. The persisted name is
    used, not get_team_name(): the resolver can upgrade to the new team
    through the census while the emit still reads the old store. An empty
    persisted team (the "team unknown -> refuse" signal) fails closed by
    the same conjunct.
    """
    try:
        if is_lead(input_data):
            return True
        sid = input_data.get("session_id")
        if not (isinstance(sid, str) and sid):
            # Missing/non-string session_id: topology unresolvable — skip
            # before paying the config read.
            return False
        init(input_data)
        persisted_team = get_pact_context().get("team_name", "")
        lead_session_id = _read_lead_session_id(persisted_team)
        return bool(lead_session_id) and (
            sid == lead_session_id or is_lead_context_frame(input_data)
        )
    except Exception:
        return False


def iter_team_members(
    team_name: str,
    teams_dir: str | None = None,
) -> list[dict]:
    """Read and validate the members[] list from a team config file.

    Returns a list of dict members from
    ``~/.claude/teams/{team_name}/config.json``, with non-dict entries
    filtered out so callers can safely apply ``member.get(...)`` predicates
    without per-call ``isinstance`` guards.

    Returns ``[]`` silently on any of:
        - empty team_name
        - missing config file (FileNotFoundError)
        - I/O error (OSError, including PermissionError)
        - malformed JSON (json.JSONDecodeError, ValueError)
        - non-object top-level JSON (AttributeError on .get())
        - missing or non-list ``members`` key
        - any unexpected TypeError during validation

    Silent-on-error is intentional: callers (writer's
    ``_team_has_secretary``, lookup's ``_lookup_agent_in_team_config``)
    use the empty result as the "team config not usable" signal and
    own their own user-visible advisory if any. This consolidates the
    JSON-shape validation that previously lived inline in two places.

    Args:
        team_name: Team name for config path. Empty string returns [].
        teams_dir: Override teams directory (for testing).
    """
    if not team_name:
        return []
    if teams_dir:
        config_path = Path(teams_dir) / team_name / "config.json"
    else:
        config_path = (
            get_claude_config_dir() / "teams" / team_name / "config.json"
        )
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
        members = data.get("members")
    except (OSError, json.JSONDecodeError, ValueError, AttributeError, TypeError, RecursionError):
        return []
    if not isinstance(members, list):
        return []
    return [m for m in members if isinstance(m, dict)]


def member_agent_type(
    team_name: str,
    name: str,
    teams_dir: str | None = None,
) -> str | None:
    """The type of the first member called ``name``, without one leading
    ``PACT:``; None when there is no such member or it has no usable type.

    The config stores the type as the lead typed it at the spawn, so both
    ``pact-*`` and ``PACT:pact-*`` occur. Compare a member's type through this
    function. ``iter_team_members`` keeps the raw spelling for callers that
    need it.

    Does not catch: a RuntimeError from ``Path.home()`` passes through
    ``iter_team_members``, and each caller has its own answer for it.
    """
    if not isinstance(name, str) or not name:
        return None
    for member in iter_team_members(team_name, teams_dir):
        if member.get("name") == name:
            agent_type = member.get("agentType")
            if not isinstance(agent_type, str):
                return None
            return strip_pact_namespace(agent_type) or None
    return None


def _lookup_agent_in_team_config(
    agent_id: str,
    team_name: str,
    teams_dir: str | None = None,
) -> str:
    """
    Look up agent name from team config file by agent id.

    Scans ``iter_team_members(team_name, teams_dir)`` for an entry where
    ``member["id"] == agent_id`` and returns its name.

    Args:
        agent_id: The agent UUID to look up
        team_name: Team name for config path
        teams_dir: Override teams directory (for testing)

    Returns:
        Agent name if found, empty string otherwise
    """
    for member in iter_team_members(team_name, teams_dir):
        if member.get("id") == agent_id:
            return str(member.get("name", ""))
    return ""


def _safe_plugin_root_or_empty(value: object) -> str:
    """``value`` when it is a safe plugin root (is_safe_plugin_root), else "".
    An unsafe value is logged to stderr, never echoed in full."""
    if is_safe_plugin_root(value):
        return value  # type: ignore[return-value]  # is_safe_plugin_root implies str
    if value:
        print(
            "pact_context: rejecting unsafe plugin_root (using empty)",
            file=sys.stderr,
        )
    return ""


def _read_recorded_context(target: Path, session_id: str) -> dict:
    """The context dict recorded at ``target`` when it belongs to
    ``session_id``; {} when the file is absent, unreadable, malformed, not a
    dict, or written for another session. Never raises."""
    try:
        recorded = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, RecursionError):
        return {}
    if not isinstance(recorded, dict) or recorded.get("session_id") != session_id:
        return {}
    return recorded


def build_context_cache(
    team_name: str,
    session_id: str,
    project_dir: str,
    plugin_root: str = "",
    started_at: str | None = None,
    process_key: str | None = None,
    harness: str = "",
    lead_address: str | None = None,
) -> tuple[Path, dict] | None:
    """Build the session context dict + path and populate the in-process cache.

    The cache-half of the session-context write: it never WRITES disk. It
    builds the ``context`` dict, resolves the session-scoped ``target`` path,
    and populates the module-level ``_cache`` / ``_context_path`` so same-process
    readers (``get_session_dir()`` and ``append_event()``'s implicit
    path-resolution) work immediately. Its one disk read: when the caller
    leaves ``process_key``, ``harness`` or ``lead_address`` unset, it reads
    ``target`` once and carries the values recorded there for THIS session.

    Returns ``(target, context)`` so a caller can pass them straight to
    ``persist_context()``; returns ``None`` when the session-scoped path cannot
    be computed (missing ``session_id`` / ``project_dir``), preserving the
    historical skip-write behavior (readers fall back to ``_EMPTY_CONTEXT``).

    CACHE OWNERSHIP (#877, the disk/cache seam): this function is the SOLE owner
    of ``_cache`` / ``_context_path``. The cache is the PROCESS'S OWN working
    context — populated UNCONDITIONALLY for every frame (lead, teammate, plain),
    independent of whether the disk file is ever persisted. Disk persistence is
    a separate, ``is_lead``-gated best-effort side-effect (``persist_context``)
    for OTHER processes to read; a non-lead frame builds+caches and never
    persists, and a lead frame whose ``persist_context`` later raises STILL has
    its correct in-memory context (it is NOT unset on persist failure). This
    uniform rule replaced the old ``write_disk`` flag — see ``persist_context``.

    Args:
        team_name: The generated team name (e.g., "session-0001639f")
        session_id: Session ID from stdin JSON or env var
        project_dir: CLAUDE_PROJECT_DIR value
        plugin_root: CLAUDE_PLUGIN_ROOT value (path to installed plugin directory)
        started_at: The value to record; None records now. A compaction is not
            a session start, so session_init passes the value already on disk.
        process_key: This session's claude process key
            (current_process_key()). Only a lead hook frame computes one;
            None keeps the key the file already records for this session, so
            a writer running outside a hook (the realign verb's shell) never
            replaces it.
        harness: The harness posture stamp ("" unknown, "non_tty" the single
            v1 value). Callers pass the MONOTONIC carry-forward: a non-empty
            value already recorded for this session wins over a fresh "" read
            (set_harness_stamp owns same-value idempotence; this parameter
            only threads the value through the cache/persist seam).
        lead_address: The lead's SendMessage address ("team-lead" / "main").
            An allowlisted value is recorded as given (session_init recomputes
            it every SessionStart). None (every write_context rewriter) keeps
            the value recorded for THIS session, else derives it from the
            environment. NOT monotonic, unlike ``harness``.

    Returns:
        ``(target, context)`` on success, or ``None`` if the path is uncomputable.
    """
    global _context_path, _cache, _aligned_cache

    context = {
        "team_name": team_name,
        "session_id": session_id,
        "project_dir": project_dir,
        # Recorded only when safe (is_safe_plugin_root): the model reads
        # this file directly (bootstrap.md's per-field fallback) and pastes
        # the value into double-quoted shell commands.
        "plugin_root": _safe_plugin_root_or_empty(plugin_root),
        "started_at": started_at or datetime.now(timezone.utc).isoformat(),
        "process_key": "",
        "harness": harness if isinstance(harness, str) else "",
        "lead_address": "",
    }

    # Use _context_path if already set (from init() or test fixture),
    # otherwise compute from session_id and project_dir.
    if _context_path is not None:
        target = _context_path
    elif session_id and project_dir:
        slug = project_slug(project_dir)
        target = (
            _build_session_path(slug, session_id) / "pact-session-context.json"
        )
    else:
        # Cannot compute session-scoped path — skip.
        # Readers fall back to empty context via _EMPTY_CONTEXT.
        print(
            "pact_context: skipping write — session_id or project_dir unavailable",
            file=sys.stderr,
        )
        return None

    # ONE guarded read of the context already recorded at the target, shared
    # by the three carries below (process_key, harness, lead_address), and
    # skipped when the caller threads all three values. It is used only when
    # it was written for THIS session: a file left by another session (or
    # unreadable, malformed, or not a dict) carries nothing.
    needs_carry = (
        process_key is None or not harness or not _valid_lead_address(lead_address)
    )
    recorded = _read_recorded_context(target, session_id) if needs_carry else {}

    if process_key is None:
        process_key = str(recorded.get("process_key", "")) if recorded else ""
    context["process_key"] = process_key or ""

    # HARNESS carry-forward (monotonic never-clear, the same discipline the
    # process_key carry applies): when the caller threads NO harness value
    # ("" — write_context, the realign healer, any rebuild-after-stamp
    # writer), a non-empty harness already recorded for THIS session is kept.
    # Without this, write_context (which rebuilds the context from parameters)
    # would blank the stamp on its next rewrite — violating the never-clear
    # contract set_harness_stamp declares. Callers that DO thread a value
    # (session_init, monotonic: saved-or-transcript) are unaffected — the
    # carry only fires on the parameter's default. Like the other two carries,
    # it requires the recorded session_id to match, so a stamp is never
    # inherited from a different session's file.
    if not harness:
        recorded_harness = recorded.get("harness", "")
        if isinstance(recorded_harness, str) and recorded_harness:
            harness = recorded_harness
    context["harness"] = harness if isinstance(harness, str) else ""

    # LEAD ADDRESS (#1666 item 1). An allowlisted value from the caller wins
    # (session_init recomputes it every SessionStart). None -- every
    # write_context rewriter -- keeps the value recorded for THIS session, and
    # with nothing valid recorded (the healer's absent file) derives it from
    # the environment, so a rewrite never blanks it.
    resolved_address = _valid_lead_address(lead_address) or _valid_lead_address(
        recorded.get("lead_address")
    )
    context["lead_address"] = resolved_address or resolve_lead_address()

    # Populate the in-process cache UNCONDITIONALLY (Option A). The cache is the
    # process's own working truth; disk persistence is an independent side-effect.
    # Invalidate _aligned_cache (#989): it is DERIVED from the context team_name,
    # so a context (re)write must drop the memoized aligned value — the next
    # get_team_name() then re-resolves against the freshly-written context (whose
    # team_name is already the aligned name on the session_init / write-back
    # paths). Keeps the aligned cache coherent with _cache.
    _context_path = target
    _cache = context
    _aligned_cache = None
    return target, context


def persist_context(target: Path, context: dict) -> bool:
    """Atomically write the session context to disk. The impure half of the seam.

    Writes ``context`` to ``target`` via a temp file + ``os.rename`` (crash-safe
    atomic write), 0o600 permissions. Called ONLY for a lead frame (the on-disk
    session-context file is a lead-only artifact a teammate/plain frame must NOT
    clobber — #877). Fail-open: any error is logged and swallowed.

    RETURNS THE OUTCOME, because the caller is the only one that can surface it.
    The log line this function writes goes to hook stderr, which the platform
    does not show to users, so a swallowed failure reached nobody; session_init
    now reports the False on the user-visible channel. Callers that do not read
    the value keep their behaviour unchanged.

    DOES NOT touch ``_cache`` / ``_context_path`` — ``build_context_cache`` is the
    sole owner of cache state (Option A). A persist failure therefore leaves the
    process's in-memory context intact (correct values), rather than unsetting it
    and degrading the lead to empty strings. ``target`` / ``context`` are exactly
    the pair returned by ``build_context_cache``.

    When ``target`` already holds exactly the bytes this write would produce,
    the file is left untouched (inode and mtime preserved), so a SessionStart
    that re-derives the same context writes nothing; a mode looser than 0o600
    is still tightened.

    Args:
        target: The resolved session-context file path (from build_context_cache).
        context: The context dict to serialize (from build_context_cache).
    """
    context_dir = target.parent
    try:
        # The single disk-write sink: every writer (build_context_cache, and
        # set_harness_stamp re-persisting a recorded dict) passes through
        # here, so an unsafe plugin_root is never written, whatever its source.
        if context.get("plugin_root") and not is_safe_plugin_root(
            context["plugin_root"]
        ):
            context = {**context, "plugin_root": ""}
        serialized = json.dumps(context)
        try:
            if target.read_bytes() == serialized.encode("utf-8"):
                if target.stat().st_mode & 0o077:
                    os.chmod(target, 0o600)
                return True
        except OSError:
            pass  # absent or unreadable: write it
        context_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

        # Write to temp file in the same directory (required for atomic rename)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(context_dir),
            prefix=".pact-session-context-",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(serialized)
            os.chmod(tmp_path, 0o600)
            os.rename(tmp_path, str(target))
        except Exception:
            # Clean up temp file on failure
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
    except Exception as e:
        print(
            f"pact_context: could not write context file: {e}",
            file=sys.stderr,
        )
        return False
    return True


def write_context(
    team_name: str,
    session_id: str,
    project_dir: str,
    plugin_root: str = "",
    started_at: str | None = None,
    process_key: str | None = None,
) -> None:
    """
    Write the session context file (full op: build + cache + persist to disk).

    Computes the session-scoped path from session_id and project_dir:
        ~/.claude/pact-sessions/{project-slug}/{session-id}/pact-session-context.json
    Requires session_id and project_dir — returns without writing if either
    is missing (the fail-open read behavior handles the no-file case).

    Uses atomic write (write to temp file, then os.rename) for crash safety.
    File permissions: 0o600 (user-only read/write).

    Also populates ``_cache`` / ``_context_path`` so subsequent reads in the same
    process use the correct path (relevant for callers that read context after
    writing).

    SEAM (#877): this is the thin composition of the two halves —
    ``build_context_cache`` (pure: build dict + path + populate cache) followed by
    ``persist_context`` (impure: disk write). ``session_init`` does NOT call this
    full op; it composes the two halves directly so it can populate the cache for
    EVERY frame while gating the disk persist on ``is_lead`` (a teammate/plain
    frame must not clobber the lead's on-disk file). Every OTHER caller wants the
    full build+cache+persist and keeps this unchanged public contract.

    Args:
        team_name: The generated team name (e.g., "session-0001639f")
        session_id: Session ID from stdin JSON or env var
        project_dir: CLAUDE_PROJECT_DIR value
        plugin_root: CLAUDE_PLUGIN_ROOT value (path to installed plugin directory)
        started_at: Passed to build_context_cache (None records now).
        process_key: Passed to build_context_cache (None keeps the key the
            file records).
    """
    result = build_context_cache(
        team_name, session_id, project_dir, plugin_root,
        started_at=started_at, process_key=process_key,
    )
    if result is not None:
        persist_context(*result)


# The single legal harness-stamp value in v1. Single-key/single-value by
# ruling: launcher identity rides the non-gating journal entrypoint diagnostic,
# NOT the stamp — no per-launcher values here.
HARNESS_NON_TTY = "non_tty"


def set_harness_stamp(value: str, input_data: dict | None = None) -> bool:
    """Set ``context["harness"] = value``; MONOTONIC; LEAD-GATED; never raises.

    The harness-stamp writer seam (bootstrap_marker_writer's substrate
    refinement; session_init threads its transcript-read value through
    build_context_cache instead). Surgical read-modify-write of the ONE key:
    every other recorded field is preserved byte-for-byte — unlike
    write_context, which REBUILDS the context from parameters and is the
    wrong tool for a single-field diagnostic update.

    Lead gate (#877 symmetry): the on-disk session-context file is a
    lead-only artifact a teammate/plain frame must not rewrite — same rule
    as persist_context. ``input_data`` is the hook frame; a non-lead frame
    (or an unreadable one) returns False without touching disk.

    Monotonicity: a non-empty value already on disk is never cleared and never
    changed (v1 has exactly one legal value, so "changed" cannot arise from a
    conforming caller; the guard makes the contract hold against a
    non-conforming one anyway). Same-value writes are no-ops (the
    byte-identical skip in the write below).

    Returns True iff a write landed. Fail-open on every error (missing
    context path, unreadable/unwritable file, malformed JSON): the stamp is
    diagnostic-only — nothing gates on it — so a lost write degrades to
    absence, never to wrong behavior.
    """
    try:
        if not is_lead(input_data if isinstance(input_data, dict) else {}):
            return False
        if value != HARNESS_NON_TTY:
            # Single legal value (v1); anything else is a caller bug, and the
            # monotonic contract says refuse rather than record it.
            return False
        if _context_path is None:
            return False
        try:
            recorded = json.loads(_context_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return False
        if not isinstance(recorded, dict):
            return False
        current = recorded.get("harness", "")
        if isinstance(current, str) and current:
            return False  # already stamped (monotonic: set, never change)
        recorded["harness"] = value
        persist_context(_context_path, recorded)
        if isinstance(_cache, dict):
            _cache["harness"] = value
        return True
    except Exception:
        return False


def describe_context_failure() -> str:
    """One-line diagnosis of WHY session context is empty, for embedding in
    consumer deny messages (e.g. dispatch_gate). Returns '' when context is
    healthy (file present and readable). Cases:

      - _context_path is None → 'session context underivable (no session_id
        in hook stdin or CLAUDE_PROJECT_DIR unset)'
      - path set, file absent → 'context file not found: {path} — ...'
        naming the derived path, the likely session_init root cause, and
        the two recovery actions (self-heal on next prompt / /PACT:bootstrap)
      - path set, file present (readable or not) → '' (not a missing-context
        failure; read errors are already stderr-logged by get_pact_context)

    Deliberately NOT auto-injected into get_pact_context(), which must stay
    silent on file-absent (normal for pre-session_init hooks and non-PACT
    sessions). TOTAL: no exceptions escape — an OSError from exists() maps
    to the file-absent arm (an unstattable path is not a healthy context).
    """
    if _context_path is None:
        return (
            "session context underivable (no session_id in hook stdin or "
            "CLAUDE_PROJECT_DIR unset)"
        )
    try:
        file_present = _context_path.exists()
    except OSError:
        file_present = False
    if not file_present:
        return (
            f"context file not found: {_context_path} — session_init may "
            "have failed at SessionStart; submit any message to trigger "
            "self-heal, or run /PACT:bootstrap"
        )
    return ""


class TeamAlignment(NamedTuple):
    """describe_team_alignment's result.

    state: 'resolved' (nothing to explain), 'no_candidates', 'unresolved'
    (live candidates, none matches this session) or 'ambiguous' (two or
    more match). candidates: (team dir, matches this session) per live
    candidate, the list the census decides on. text: '' when resolved,
    else one line naming the recorded team, the candidates and what to do.
    """

    state: str
    candidates: tuple[tuple[str, bool], ...]
    text: str


_ALIGNMENT_RESOLVED = TeamAlignment("resolved", (), "")
_ALIGNMENT_RECOVERY = (
    "Follow the team-split recovery in `pact-state-recovery.md`."
)


def is_used_cloud_team(team: str) -> bool:
    """True when ``team`` is this cloud session's own team and it is in use,
    so its missing config.json is normal and not a team split.

    Both must hold. The name is the one the platform gives a cloud session's
    team (cloud_team_default). The team's roster shows that a lead spawn
    started an agent there: an intent with a bind or a confirm. A roster file,
    or an intent alone, is not enough: a refused spawn leaves an intent, and a
    local team whose config was removed can hold a roster too. Never raises:
    False on error, so the caller keeps reporting.
    """
    try:
        if not team or team != cloud_team_default(get_session_id()):
            return False
        from .cloud_roster import load_roster
        roster = load_roster(team)
        return roster is not None and bool(roster.attached)
    except Exception:
        return False


def describe_team_alignment() -> TeamAlignment:
    """The one description of a session whose team cannot be decided, for
    SessionStart context, the ambiguity notice and dispatch_gate's denial.

    'resolved' unless the persisted team_name is non-empty, its
    teams/<team>/config.json is absent, the journal shows prior team
    activity (the census trigger), and the census did NOT find exactly one
    corroborated candidate. Also 'resolved' when no candidate is corroborated
    and the recorded team is this cloud session's team in use
    (is_used_cloud_team). The candidates come from the same
    _resume_census_candidates list the census decides on, so the
    description cannot disagree with the decision.

    Team names are interpolated only after is_safe_path_component (the
    recorded name here; every candidate inside the census), whose allowlist
    admits no whitespace, controls or backticks. Never raises: 'resolved'
    on error.
    """
    try:
        team = get_pact_context().get("team_name", "")
        if not team or not is_safe_path_component(team):
            return _ALIGNMENT_RESOLVED
        teams_root = get_claude_config_dir() / "teams"
        if (teams_root / team / "config.json").exists():
            return _ALIGNMENT_RESOLVED
        if not _journal_has_team_activity():
            return _ALIGNMENT_RESOLVED
        candidates = tuple(
            (name, bool(is_corroborated))
            for name, is_corroborated, _ in _resume_census_candidates(
                teams_root, get_session_id()
            )
        )
        matching = sum(1 for _, is_corroborated in candidates if is_corroborated)
        if matching == 1 or (matching == 0 and is_used_cloud_team(team)):
            return _ALIGNMENT_RESOLVED
        head = f"PACT's recorded team `{team}` has no config."
        if not candidates:
            return TeamAlignment(
                "no_candidates", candidates,
                f"{head} No live candidate teams. {_ALIGNMENT_RECOVERY}",
            )
        listed = ", ".join(
            f"`{name}` ("
            + ("matches this session" if is_corroborated else "does not match")
            + ")"
            for name, is_corroborated in candidates
        )
        if matching >= 2:
            return TeamAlignment(
                "ambiguous", candidates,
                f"{head} Live candidate teams: {listed}. PACT cannot tell "
                f"which team is this session's. Do not spawn. "
                f"{_ALIGNMENT_RECOVERY}",
            )
        return TeamAlignment(
            "unresolved", candidates,
            f"{head} Live candidate teams: {listed}. {_ALIGNMENT_RECOVERY}",
        )
    except Exception:
        return _ALIGNMENT_RESOLVED


def heal_context_if_missing(input_data: dict) -> bool:
    """Re-create a missing pact-session-context.json from the same inputs
    session_init would use (stdin session_id, CLAUDE_PROJECT_DIR,
    CLAUDE_PLUGIN_ROOT). Lead frames only (#877). Returns True iff healed.

    Fires ONLY when ALL hold:
      1. init(input_data) derived a path (_context_path is not None)
      2. the file is ABSENT on disk — a present-but-malformed file is NOT
         clobbered (different failure class, preserve the evidence; read
         errors are already stderr-logged by get_pact_context)
      3. is_lead(input_data) — a teammate/plain frame must never create
         or clobber the lead's on-disk file (#877). Callable on BOTH the
         UserPromptSubmit and the PostToolUse(Agent) frame (#975 registers
         bootstrap_marker_writer under both, and _try_write_marker invokes
         this heal first); is_lead is PURE and event-agnostic (reads ONLY
         the top-level agent_type), so binding 3 holds identically on either
         event — a teammate/plain frame (agent_type a teammate spelling or
         absent) → no heal regardless of which event fired, exactly as
         intended
      4. NOT _is_unknown_or_missing_session(input_data.get("session_id"))
         — a missing/sentinel id would make generate_team_name go RANDOM
         (fabricated team name) and create an unreapable session dir;
         mirrors session_init's session_id_was_missing persist gate

    Heal = write_context(_resolve_aligned_team_name(str(raw_id),
    default=cloud_team_default(str(raw_id)) or generate_team_name(input_data)),
    str(raw_id), CLAUDE_PROJECT_DIR, CLAUDE_PLUGIN_ROOT) — the existing build+cache+persist seam: atomic write
    (mkstemp+rename), 0o600, and build_context_cache resets _cache so THIS
    process's subsequent get_team_name()/get_session_dir() calls see the
    healed values.

    Detect-and-align on the crash-recovery path (#989): this is a 3rd
    context-writer, so it MUST persist the IDENTITY-MATCHED name (not the
    raw computed name) — otherwise a heal could re-write the wrong
    ``session-<id8>`` name into the context, undoing the alignment. The
    computed name is threaded as the resolver's ``default`` so a cold heal
    (real team dir not yet present) still writes a valid computed name
    rather than "". When the real dir IS present (the gate-time heal), the
    resolver returns the aligned name -> the context converges in one prompt.

    Content parity with session_init: session_id is persisted as
    str(raw_id) — RAW, exactly as session_init's main() persists it
    (init() sanitizes only the PATH segment, not the stored value).
    started_at is heal time, not session start. The legacy-bucket evidence
    readers (read_session_record) date the session by the earlier of it and
    the journal's first event, and give no evidence at all when the journal
    has no readable first event or its first event is the `session_start` a
    prompt recorded (SessionStart recorded none, as when a heal follows), so
    the heal time cannot make an old session count as evidence.

    Two-healer race (bootstrap_marker_writer + bootstrap_prompt_gate fire
    on the same prompt; the platform runs same-event hooks in parallel):
    persist_context is atomic (mkstemp + rename), and both healers compute
    IDENTICAL content except started_at → last-writer-wins with equivalent
    content. Benign.

    TOTAL: never raises — any internal exception is swallowed to a stderr
    line and False (both callers are fail-open hooks; the heal must not
    convert a degraded session into a crashed hook).

    Args:
        input_data: Parsed stdin JSON from the hook (UserPromptSubmit or
            PostToolUse(Agent) frame — #975).

    Returns:
        True iff the context file was absent and is now healed on disk.
    """
    try:
        if _context_path is None:
            return False
        if _context_path.exists():
            return False
        if not is_lead(input_data):
            return False
        raw_id = input_data.get("session_id")
        if _is_unknown_or_missing_session(raw_id):
            return False
        # Detect-and-align (#989): persist the IDENTITY-MATCHED team name on
        # the heal path. Thread the computed name as the resolver default so a
        # cold heal (real dir not yet present) still writes a valid computed
        # name, while a gate-time heal (real dir present) writes the aligned
        # name and converges the context in one prompt. In a cloud session
        # the default is the full session id (#1666 item 2), the same helper
        # session_init's startup default uses.
        aligned_team = _resolve_aligned_team_name(
            str(raw_id),
            default=cloud_team_default(str(raw_id)) or generate_team_name(input_data),
        )
        write_context(
            aligned_team,
            str(raw_id),
            os.environ.get("CLAUDE_PROJECT_DIR", ""),
            os.environ.get("CLAUDE_PLUGIN_ROOT", ""),
            process_key=current_process_key(),
        )
        # write_context's persist half is fail-open (errors swallowed to
        # stderr) — verify on disk so the contract "True iff healed" holds.
        return _context_path.exists()
    except Exception as e:
        print(f"pact_context: self-heal failed: {e}", file=sys.stderr)
        return False
