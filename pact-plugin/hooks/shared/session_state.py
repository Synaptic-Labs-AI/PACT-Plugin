"""
Location: pact-plugin/hooks/shared/session_state.py
Summary: Single-session state summarizer for PACT compaction hooks.
         Replaces the cross-session task_scanner.py (#411 root cause).
Used by: precompact_state_reminder.py

Produces a 10-key state dict that is a superset of the legacy
analyze_task_state (8 keys) + scan_team_members (2 keys) outputs. Every
legacy key is preserved with the same type and null-semantics so
downstream render logic in the two consumer hooks is unchanged.

Source mix (hybrid per architecture §3):
- Journal-sourced fields (authoritative event-sourced state for THIS
  session): feature_subject, feature_id, current_phase, variety_score.
  Read via session_journal.read_events_from(session_dir).
- Disk-sourced fields (session-scoped snapshot, keyed by team_name —
  never iterates a parent directory): completed/in_progress/pending/
  total task counts (from ~/.claude/tasks/{team_name}/*.json) and the
  teammates/team_names roster (from ~/.claude/teams/{team_name}/
  config.json).

Fail-open invariant (SACROSANCT): every error path returns the 10-key
defaults dict. summarize_session_state never raises. Compaction hooks
call this on the hot path; a crash here would block compaction.

Architecture reference: docs/architecture/journal-based-task-scanner.md
in the fix/journal-based-task-scanner worktree.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any

from shared import pact_context
from shared.constants import (
    SYSTEM_TASK_PREFIXES,
    VARIETY_ASSESSED_DISPATCH_SCOPE,
)
from shared.paths import get_claude_config_dir
from shared.session_journal import _parse_ts, read_events_from


# Maximum length for sanitized render-bound strings. Matches the
# institutional `_ERROR_MAX_CHARS = 200` bound used by the failure
# ring buffer, so every string we surface to the compaction model has
# the same length cap regardless of source.
_NAME_MAX_CHARS = 200


# Positive allowlist for path components (team_name, feature_id). Any
# input containing anything outside [A-Za-z0-9_-] is rejected. This
# matches the shape of legitimate values:
#   - team_name: "pact-" + hex-with-hyphens (per generate_team_name
#     in shared/pact_context.py, which uses `re.sub(r"[^a-f0-9-]", "",
#     session_id[:8])`).
#   - feature_id: numeric task IDs or UUIDs (hex + hyphens).
# Rejects ".", "..", "../etc", path separators, control chars, null,
# whitespace, and all shell/URL metacharacters by construction.
# See security-engineer memory patterns_path_name_fallback_escape.md:
# positive regex allowlist is the recommended defense (option 1 over
# Path.name identity checks, which admit ".." as .name returns ".."
# verbatim rather than the expected empty string).
SAFE_PATH_COMPONENT_RE = re.compile(r"[A-Za-z0-9_-]+")
# Back-compat alias for callers that imported the pre-cycle-8 private name.
# The underscore-prefixed binding remains a module-local alias so existing
# test imports (`from shared.session_state import _SAFE_PATH_COMPONENT_RE`)
# and any external consumer that grandfathered in keeps working. New code
# should import the public name via shared/__init__.py.
_SAFE_PATH_COMPONENT_RE = SAFE_PATH_COMPONENT_RE


# Characters stripped from every string that flows into model-visible
# output (custom_instructions, systemMessage). Covers:
#   - C0 control chars 0x00-0x1F (includes NUL, BEL, tab 0x09,
#     LF 0x0A, CR 0x0D, ESC 0x1B, etc.)
#   - DEL (0x7F)
#   - NEL (U+0085), LINE SEPARATOR (U+2028), PARAGRAPH SEPARATOR
#     (U+2029) — Unicode line terminators recognized by
#     `str.splitlines()` and by LLM tokenizers; crafted names
#     containing these survive a naive C0-only filter and can inject
#     new lines into the rendered output.
# Single SSOT for the strip set: this regex IS the canonical
# SESSION_ID_CONTROL_CHARS_RE. Producer-side sanitizers in
# pact_context.init() (S9 defense) and session_init.py's
# classification ladder share one regex; previously each module
# defined its own copy and asymmetric strip sets across interpolation
# sinks could become the attacker's entry point. See security-engineer
# memory patterns_symmetric_sanitization.md.
#
# \ud83d\udd34 IT IS NARROWER THAN `_PROMPT_CONTROL_CHARS_RE`, ON PURPOSE, AND A WIDENING
# OF THAT ONE MUST NOT BE COPIED HERE. The two are different objects with
# different jobs, and the differences are the design:
#   - THIS one is a DETECTOR. Every call site uses `.search()`, so it answers
#     `does this identifier carry a line breaker`. It carries NO `+`, and that
#     is correct: for a search predicate a one-or-more quantifier matches the
#     same set of strings and buys nothing.
#   - THE OTHER one is a REPLACER. Its call sites use `.sub(" ", value)`, and
#     there the `+` IS load-bearing: without it a run of N control characters
#     becomes N spaces rather than one.
# ON LINE BREAKERS THE TWO ARE EQUAL. The other one covers U+0085 inside its
# `\x7f-\x9f` range, and this one names U+0085 by codepoint. This one omits
# ONLY the non-line-breaking C1 characters, which is what the list above says
# it intends. Making them one definition changes behaviour in either
# direction: the replacer would stop removing `\x80-\x84` and `\x86-\x9f` from
# model-visible prose, or this detector would start refusing session ids for
# C1 characters that break no line.
SESSION_ID_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\u0085\u2028\u2029]")
# Module-private alias (back-compat for existing call sites that import
# `_RENDER_STRIP_RE`). New code should import the public name via
# `shared.session_state` (or the shared package re-export).
_RENDER_STRIP_RE = SESSION_ID_CONTROL_CHARS_RE


def _sanitize_member_name(name: str) -> str:
    """
    Return a sanitized copy of `name` safe to surface into
    model-visible output (custom_instructions, systemMessage).

    Despite the historical name, this helper now sanitizes every
    render-bound string (teammate names, feature subjects, phase
    names, team names, task IDs). The name is retained for call-site
    stability — cycle-2 tests import it by this symbol.

    Defense-in-depth against prompt-injection via:
    - Crafted `~/.claude/teams/{team_name}/config.json` members[].name
      values (security review cycle 1, Finding 1).
    - Crafted `agent_handoff.task_subject` events in the session
      journal (security review cycle 3, F31 — render-facing fields
      from the journal were previously unsanitized, creating
      asymmetric defense).

    Filtering behavior:
    - Strip C0 control chars (0x00-0x1F) INCLUDING tab (0x09). The
      broader application to `feature_subject` / `current_phase` /
      `team_names` means a tab embedded in any of those fields would
      be garbage display — consumers format these with spaces, not
      tabs.
    - Strip DEL (0x7F) and Unicode line terminators NEL / U+2028 /
      U+2029.
    - Cap length at _NAME_MAX_CHARS.
    - Return empty string if nothing survives or input isn't a string;
      caller treats empty as "skip this value" (e.g., drop from list).

    This is a filter, not a strict validator: the goal is to neuter
    injection vectors, not RFC-compliance. An empty return signals
    pathological input.
    """
    if not isinstance(name, str):
        return ""
    cleaned = _RENDER_STRIP_RE.sub("", name)
    if len(cleaned) > _NAME_MAX_CHARS:
        cleaned = cleaned[:_NAME_MAX_CHARS]
    return cleaned


def is_safe_path_component(value: str) -> bool:
    """
    Return True if `value` is safe to use as a single-segment path
    component.

    Defense-in-depth against path-traversal via tampered session
    context (see security review Finding 2). The upstream allowlist
    lives in session_init's team-name generation — `re.sub(r"[^a-f0-9-]", "",
    session_id[:8])` — which already filters path separators, `..`,
    nulls, and controls at team-name generation time. This guard is a
    second line of defense at the I/O boundary.

    Uses a positive regex allowlist (`SAFE_PATH_COMPONENT_RE`) instead
    of the tempting `Path(value).name == value` identity check. The
    identity check is BROKEN: `Path("..").name == ".."` is True, so
    the check admits `..` as "safe" and permits one-level directory
    escape when composed against a trusted root (e.g.
    `~/.claude/teams/../something`). The positive allowlist sidesteps
    this by requiring every character to belong to a known-safe
    alphabet; `..`, `.`, `../etc`, path separators, controls, and
    whitespace all reject.

    See security-engineer agent memory
    `patterns_path_name_fallback_escape.md` for the authoritative
    write-up of this anti-pattern.
    """
    if not isinstance(value, str) or not value:
        return False
    return SAFE_PATH_COMPONENT_RE.fullmatch(value) is not None


# Back-compat alias for callers that imported the pre-cycle-8 private
# name. See the matching `_SAFE_PATH_COMPONENT_RE` alias above.
_is_safe_path_component = is_safe_path_component


# Plugin root allowlist (#1671 review, FUTURE-3 round 2). The value is pasted
# by the model into DOUBLE-QUOTED shell commands (python3 "{plugin_root}/...")
# and shown in backtick spans, so it is checked against a POSITIVE allowlist,
# not a deny-list: ASCII letters, digits and `._/+@:~ -` (space included, for
# home dirs with spaces, but never as the last character), plus non-ASCII LETTERS and NUMBERS (Unicode
# categories L* and N*, so /home/josé works). Everything else is rejected,
# including $ ` " ' \ ! (shell expansion and quote breakout) and every
# non-ASCII control, format or separator character (U+0085, U+2028, bidi
# overrides, zero-width characters, non-ASCII spaces).
#
# Two letter ranges are carved out of L*, because they look like the ASCII
# punctuation the allowlist rejects and could make a model retype a lookalike
# as the real character (#1671 security-rev, task #72):
#   - U+02B0-U+02FF, the Spacing Modifier Letters block. It holds U+02BB and
#     U+02BC, which look like ' and are REJECTED ON PURPOSE even though some
#     languages (Hawaiian okina, Ukrainian apostrophe) use them in names, and
#     U+02EE, which looks like ".
#   - U+01C0-U+01C3, the click letters, which look like | || ‡ !.
#   - U+07F4-U+07F5, the NKo tone apostrophes, which look like '.
#   - U+107B5-U+107B9, the modifier click letters (the superscript forms of
#     the clicks above).
#   - U+A717, MODIFIER LETTER DOT VERTICAL BAR, which looks like !.
# These ranges are best-effort, and the list is closed on purpose (#1671 user
# decision). The guarantee is that $ ` " \ ! and line breaks are rejected:
# they are the only characters special inside the double-quoted shell sink.
# Other confusable letters (for example U+A71D-U+A71F, U+A78B/U+A78C, U+0149)
# are a known limit and are deliberately not chased.
# Other modifier letters (Lm) stay allowed: Japanese names use U+30FC, U+3005,
# U+309D and U+30FD (/home/ユーザー, /home/佐々木). RTL letters stay allowed too.
PLUGIN_ROOT_MAX_LENGTH = 512
_PLUGIN_ROOT_ASCII_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/+@:~ -"
)
_PLUGIN_ROOT_LOOKALIKE_RANGES = (
    (0x01C0, 0x01C3),
    (0x02B0, 0x02FF),
    (0x07F4, 0x07F5),
    (0xA717, 0xA717),
    (0x107B5, 0x107B9),
)


def _is_plugin_root_char(char: str) -> bool:
    if char in _PLUGIN_ROOT_ASCII_CHARS:
        return True
    if char.isascii():
        return False
    codepoint = ord(char)
    if any(low <= codepoint <= high for low, high in _PLUGIN_ROOT_LOOKALIKE_RANGES):
        return False
    return unicodedata.category(char)[0] in ("L", "N")


def is_safe_plugin_root(value: object) -> bool:
    """True iff ``value`` is a plugin root that is safe to substitute into a
    double-quoted shell command or a backtick span: a str starting with "/",
    not ending in a space, at most PLUGIN_ROOT_MAX_LENGTH characters, every
    character on the allowlist above. The single check for every
    plugin_root sink, four in all: the substitution sentence, the CLAUDE.md
    "- Plugin root:" line, the context file (on write and on read), and the
    SessionStart banner (plugin_manifest.format_plugin_banner).

    A trailing space is refused because the CLAUDE.md line strips its value
    and the sentence does not: "/opt/x " would be shown as two different
    paths (final review M8). A leading space already fails the "/" check.

    The characters are checked in NFC form, so a decomposed accented name
    (macOS can report "e" + U+0301 for "é") passes when it composes to a
    letter; a combining mark that composes to nothing is still rejected.
    The value itself is not changed."""
    if not (
        isinstance(value, str)
        and value.startswith("/")
        and not value.endswith(" ")
        and len(value) <= PLUGIN_ROOT_MAX_LENGTH
    ):
        return False
    return all(
        _is_plugin_root_char(char) for char in unicodedata.normalize("NFC", value)
    )


# --- Default dict factory -------------------------------------------------


def _default_state(team_name: str) -> dict[str, Any]:
    """
    Build the 10-key defaults dict. Used both as the initial accumulator
    and as the last-resort fail-open return value.

    team_names is derived from the team_name arg (single-entry list if
    non-empty, else []) — it is not a disk read.
    """
    return {
        "completed": 0,
        "in_progress": 0,
        "pending": 0,
        "total": 0,
        "feature_subject": None,
        "feature_id": None,
        "current_phase": None,
        "variety_score": None,
        "teammates": [],
        "team_names": [team_name] if team_name else [],
    }


# --- Journal-sourced helpers ---------------------------------------------


def _derive_phase_from_journal(
    events: list[dict[str, Any]],
) -> str | None:
    """
    Return the latest-started phase that is not yet completed.

    Mirrors session_resume._build_journal_resume_inner lines 428-469.
    Tied-timestamp correctness (a started+completed pair sharing one
    `ts`) relies on the combination of (a) stable sort in `sorted()`
    preserving append order, (b) journal append-only semantics that
    put `completed` after its matching `started`, and (c) the `>=`
    comparison that lets the later-seen event overwrite the earlier.
    The `>=` alone is insufficient: if a reordered journal ever landed
    `started` after `completed` at the same ts, the `>=` would flip
    the phase back to active. In practice the journal writer stamps
    `ts` monotonically and only appends, so the combined invariant
    holds.

    Returns None if no active phase (empty journal, or every started
    phase has a matching completed).
    """
    phases = sorted(
        [e for e in events if e.get("type") == "phase_transition"],
        key=lambda e: e.get("ts", ""),
    )
    if not phases:
        return None

    latest_per_phase: dict[str, tuple[str, str]] = {}
    for p in phases:
        name = p.get("phase")
        status = p.get("status")
        ts = p.get("ts", "")
        if isinstance(name, str) and name and isinstance(status, str):
            prev = latest_per_phase.get(name)
            if prev is None or ts >= prev[0]:
                latest_per_phase[name] = (ts, status)

    active_entries = [
        (ts, name)
        for name, (ts, status) in latest_per_phase.items()
        if status == "started"
    ]
    if not active_entries:
        return None
    return max(active_entries)[1]


def _latest_feature_level_variety_event(
    events: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Return the LATEST-ts feature-level `variety_assessed` event, or None.

    Feature-level means: type `variety_assessed` AND NOT dispatch-marked
    (top-level `scope` equal to VARIETY_ASSESSED_DISPATCH_SCOPE). LATEST is
    the greatest PARSED instant, first-wins on an equal instant — the same
    selection direction as `variety_divergence.resolve_arc_start`, because
    both pick a CURRENT-ARC boundary/marker: in a resumed multi-arc session
    the latest feature-level event is the current arc's, while the FIRST
    binds renders to a prior arc. An event with a missing or unparseable
    `ts` cannot be ordered against the others and is skipped; if no
    feature-level event has a usable `ts`, None (the caller's fail-open
    paths take over, exactly as when no `variety_assessed` exists at all).

    Uses `session_journal._parse_ts` (the module this file already
    imports from) rather than a local copy: the Z-vs-+00:00 normalization
    is one implementation with three call sites across modules, and a
    fourth copy here would be the drift the extraction exists to prevent.
    """
    latest: dict[str, Any] | None = None
    latest_dt: datetime | None = None
    for event in events:
        if not isinstance(event, dict):
            continue
        if event.get("type") != "variety_assessed":
            continue
        if event.get("scope") == VARIETY_ASSESSED_DISPATCH_SCOPE:
            continue
        try:
            dt = _parse_ts(event.get("ts"))
            # Strict `>` keeps the FIRST of two equal instants — the
            # boundary-selection direction; see the docstring.
            if latest_dt is None or dt > latest_dt:
                latest_dt = dt
                latest = event
        except (ValueError, TypeError):
            continue
    return latest


def _derive_feature_from_journal(
    events: list[dict[str, Any]],
) -> tuple[str | None, str | None]:
    """
    Return (feature_id, feature_subject) derived from the session
    journal.

    Primary source: the `task_id` of the LATEST feature-level
    variety_assessed event (selected by `_latest_feature_level_variety_event`).
    Feature-level events are written by the orchestrate feature assessment,
    the comPACT feature task, and the rePACT sub-feature task — each once
    per arc — so this is the unambiguous feature marker whenever present,
    and in a comPACT/rePACT session the primary source resolves where the
    agent_dispatch fallback below used to (the derived feature shifts to
    the comPACT/rePACT feature task itself — a closer marker, intended;
    legacy journals carry no such events and render identically). The
    LATEST event by parsed ts wins, so a resumed multi-arc session derives
    its CURRENT arc's feature — the same current-arc selection
    `resolve_arc_start` applies. (The earlier first-event premise bound
    compaction/briefing renders to the OLDEST arc once per-arc feature
    events existed; first==latest in a single-arc session, so only
    resumed sessions change behavior.) Dispatch-marked events (TOP-LEVEL
    `scope` equal to VARIETY_ASSESSED_DISPATCH_SCOPE — the per-dispatch
    mirrors the dispatch command prose writes at the Task-B stamp site)
    are excluded from the selection: they can land before any
    feature-level event (a plan-mode consultation in a fresh session is
    the likeliest ordering), and this helper breaks on EVENT ORDERING,
    not on task-id collision — an un-excluded per-dispatch event would
    mis-identify the dispatch task as the feature for compaction renders
    and briefings. An event with no `scope` field remains feature-level
    by construction, so legacy journals render identically.

    Fallback (no variety_assessed yet): the chronologically-first
    `agent_dispatch.task_id` that does NOT resolve to a system task
    (algedonic markers, Phase tasks). Without this filter, the
    secretary's briefing task — typically dispatch #1 in a PACT
    session — would be mis-identified as the feature. Because
    agent_dispatch events do not carry `task_subject`, we cross-
    reference each candidate dispatch against `agent_handoff`
    events for the same task_id and reject if the handoff subject
    starts with a `SYSTEM_TASK_PREFIXES` entry. Dispatches without a
    matching handoff yet (pre-first-handoff) are accepted
    provisionally — the disk fallback in summarize_session_state
    can still reject at render time via its own prefix filter.

    feature_subject is sourced from the first agent_handoff event
    whose task_id matches feature_id. agent_dispatch events do NOT
    carry task_subject, so a feature_id with no matching handoff yet
    has no journal-derived subject — returned as None so the disk
    fallback in summarize_session_state can pick it up.

    Returns (None, None) if the journal has no usable variety_assessed
    OR non-system agent_dispatch — correctly reflects "no feature task
    yet declared".
    """
    feature_event = _latest_feature_level_variety_event(events)
    feature_id: str | None = None
    if feature_event is not None:
        raw_id = feature_event.get("task_id")
        if isinstance(raw_id, str) and raw_id:
            feature_id = raw_id

    # Pre-compute handoffs once so we can both (a) reject system-prefix
    # dispatches and (b) look up the feature_subject below without
    # re-scanning.
    handoffs = sorted(
        [e for e in events if e.get("type") == "agent_handoff"],
        key=lambda e: e.get("ts", ""),
    )

    if feature_id is None:
        # No variety_assessed event found — fall back to the first
        # non-system agent_dispatch. The secretary's briefing dispatch
        # (typically task #1 of any session) has a system-prefixed
        # subject like "Phase: PREPARE" or similar; rejecting it keeps
        # the feature_subject from surfacing as the secretary task.
        dispatch_events = sorted(
            [e for e in events if e.get("type") == "agent_dispatch"],
            key=lambda e: e.get("ts", ""),
        )
        for d in dispatch_events:
            raw_id = d.get("task_id")
            if not (isinstance(raw_id, str) and raw_id):
                continue
            # Reject if any handoff for this task_id has a system
            # prefix subject. If no handoff exists yet, accept
            # provisionally — the disk fallback in summarize_session_state
            # applies its own prefix filter before rendering.
            handoff_subject: str | None = None
            for h in handoffs:
                if h.get("task_id") == raw_id:
                    cand = h.get("task_subject")
                    if isinstance(cand, str) and cand:
                        handoff_subject = cand
                    break
            if handoff_subject and any(
                handoff_subject.startswith(p)
                for p in SYSTEM_TASK_PREFIXES
            ):
                continue  # System task; skip.
            feature_id = raw_id
            break

    if feature_id is None:
        return (None, None)

    # Look up subject from the chronologically-first handoff matching
    # this feature_id. agent_handoff carries task_subject as a required
    # field, so we trust the schema here.
    for h in handoffs:
        if h.get("task_id") == feature_id:
            subject = h.get("task_subject")
            if isinstance(subject, str) and subject:
                return (feature_id, subject)

    return (feature_id, None)


def _derive_variety_from_journal(
    events: list[dict[str, Any]],
) -> Any:
    """
    Return the variety dict from the LATEST feature-level
    variety_assessed event, or None if no such event exists (selected by
    `_latest_feature_level_variety_event`, the same current-arc selection
    `_derive_feature_from_journal` uses — the two helpers must agree on
    WHICH event is the feature's, or a resumed session renders one arc's
    feature id under another arc's variety). Opaque passthrough — this
    helper does not interpret the dict; consumers resolve the scalar
    total they need. Keeping the full dict preserves future flexibility
    (the novelty/scope/uncertainty/risk dimensions stay available to
    consumers that want them; the compaction-hook render resolves a
    single total via the shared `resolve_variety_total` helper, which
    prefers the canonical `total` key — see its docstring for the
    fallback chain). Dispatch-marked events (TOP-LEVEL `scope` equal to
    VARIETY_ASSESSED_DISPATCH_SCOPE) are excluded: a per-dispatch mirror
    must never supply the feature's variety, whichever position it lands
    in. An event with no `scope` field remains feature-level by
    construction.
    """
    feature_event = _latest_feature_level_variety_event(events)
    if feature_event is not None:
        variety = feature_event.get("variety")
        if variety is not None:
            return variety
    return None


# --- Disk-sourced helpers (session-scoped) -------------------------------


def _read_team_members(
    team_name: str,
    teams_base_dir: str | None = None,
) -> list[str]:
    """
    Read member names from ~/.claude/teams/{team_name}/config.json.

    Session-scoped by construction: only the {team_name}/config.json
    file is read — the parent ~/.claude/teams/ directory is never
    iterated. This is the #411 fix.

    Args:
        team_name: Current team identifier from pact_context.
        teams_base_dir: Override for ~/.claude/teams/ (testing).

    Returns:
        List of member names from config.json `members[]` in file
        order. Names are sanitized (C0 controls stripped, length
        capped) before inclusion — defense-in-depth against
        prompt-injection via crafted config. Empty list on any error.
    """
    if not team_name or not is_safe_path_component(team_name):
        return []

    try:
        teams_base = (
            Path(teams_base_dir) if teams_base_dir
            else get_claude_config_dir() / "teams"
        )
        team_dir = teams_base / team_name
        # Bounded containment parity (mirror iter_team_task_jsons / read_task_json
        # C3): reject a safe-NAMED team_dir that resolves OUTSIDE the teams base
        # (a SYMLINK escaping it); fail-open (return []) on the escape or an
        # unreadable path. SINGLE-named-file reader (reads ONE config.json, never
        # globs) -> only the 2-of-5 guards apply: is_safe_path_component (above) +
        # this resolve()/relative_to. The glob-result hygiene guards (per-file
        # is_symlink / dotfile skip) are correctly ABSENT.
        try:
            team_dir.resolve().relative_to(teams_base.resolve())
        except (ValueError, OSError):
            return []
        config_path = team_dir / "config.json"

        if not config_path.exists():
            return []

        data = json.loads(
            config_path.read_text(encoding="utf-8", errors="replace")
        )
        members = data.get("members", []) if isinstance(data, dict) else []
        if not isinstance(members, list):
            return []

        names: list[str] = []
        for member in members:
            if isinstance(member, dict):
                name = member.get("name", "")
                if isinstance(name, str) and name:
                    sanitized = _sanitize_member_name(name)
                    if sanitized:
                        names.append(sanitized)
        return names
    except (OSError, json.JSONDecodeError, ValueError, TypeError, RecursionError):
        return []


def _read_task_counts(
    team_name: str,
    tasks_base_dir: str | None = None,
) -> dict[str, int]:
    """
    Count tasks by status under ~/.claude/tasks/{team_name}/*.json.

    Session-scoped: iterates only the {team_name} subdirectory, never
    the parent ~/.claude/tasks/. This is the other #411 fix.

    Args:
        team_name: Current team identifier from pact_context.
        tasks_base_dir: Override for ~/.claude/tasks/ (testing).

    Returns:
        Dict with keys {completed, in_progress, pending, total}. Counts
        are ints; total is the sum. Malformed task JSON files are
        skipped silently. All-zero dict on any outer error.
    """
    counts = {"completed": 0, "in_progress": 0, "pending": 0, "total": 0}

    if not team_name or not is_safe_path_component(team_name):
        return counts

    try:
        tasks_base = (
            Path(tasks_base_dir) if tasks_base_dir
            else get_claude_config_dir() / "tasks"
        )
        team_dir = tasks_base / team_name
        # Bounded containment parity: reject a team_dir SYMLINK escaping the base
        # (fail-open). This is the GLOB reader, so it ALSO gets the per-file
        # is_symlink skip below (a *.json symlink could resolve outside the base
        # even when team_dir is contained) — mirroring iter_team_task_jsons.
        try:
            team_dir.resolve().relative_to(tasks_base.resolve())
        except (ValueError, OSError):
            return counts

        if not team_dir.exists():
            return counts

        for task_file in team_dir.glob("*.json"):
            # Dotfile skip (glob-result hygiene): glob('*.json') DOES match
            # dotfile-prefixed names; this is a COUNT reader, so a planted
            # `.evil.json` would inflate the tally. Mirror iter_team_task_jsons's
            # dotfile exclusion. (Security #37 5-mirror guard #4.)
            if task_file.name.startswith("."):
                continue
            # Per-file symlink skip (glob-result hygiene): glob returns symlink
            # entries; one could resolve outside the base. Skip silently.
            try:
                if task_file.is_symlink():
                    continue
            except OSError:
                continue
            try:
                data = json.loads(
                    task_file.read_text(encoding="utf-8", errors="replace")
                )
            except (json.JSONDecodeError, OSError, ValueError, RecursionError):
                continue
            if not isinstance(data, dict):
                continue

            status = data.get("status", "pending")
            if status in ("completed", "in_progress", "pending"):
                counts[status] += 1
            counts["total"] += 1
    except OSError:
        pass  # Fail-open: return whatever we tallied
    return counts


def _read_feature_subject_from_disk(
    team_name: str,
    feature_id: str,
    tasks_base_dir: str | None = None,
) -> str | None:
    """
    Fallback subject lookup for feature_id when the journal has no
    matching agent_handoff yet (pre-first-handoff case — see
    architecture §4.2 I4).

    Reads ~/.claude/tasks/{team_name}/{feature_id}.json and returns its
    subject. Returns None on any error (file missing, malformed, empty
    subject).

    Both team_name and feature_id are validated as single-segment path
    components before use — defense-in-depth against path-traversal
    via tampered session context or journal events.
    """
    if not team_name or not feature_id:
        return None
    if not is_safe_path_component(team_name):
        return None
    if not is_safe_path_component(feature_id):
        return None

    try:
        tasks_base = (
            Path(tasks_base_dir) if tasks_base_dir
            else get_claude_config_dir() / "tasks"
        )
        team_dir = tasks_base / team_name
        # Bounded containment parity (single-named-file reader -> 2-of-5 guards:
        # is_safe_path_component on team_name+feature_id above + this
        # resolve()/relative_to; glob-result hygiene guards correctly ABSENT —
        # reads ONE {feature_id}.json, never globs). Fail-open (return None) on a
        # team_dir symlink escaping the base or an unreadable path.
        try:
            team_dir.resolve().relative_to(tasks_base.resolve())
        except (ValueError, OSError):
            return None
        task_path = team_dir / f"{feature_id}.json"

        if not task_path.exists():
            return None

        data = json.loads(
            task_path.read_text(encoding="utf-8", errors="replace")
        )
        if not isinstance(data, dict):
            return None
        subject = data.get("subject")
        if isinstance(subject, str) and subject:
            return subject
        return None
    except (OSError, json.JSONDecodeError, ValueError, TypeError, RecursionError):
        return None


# --- Public API ----------------------------------------------------------


def summarize_session_state(
    session_dir: str | None = None,
    team_name: str | None = None,
    tasks_base_dir: str | None = None,
    teams_base_dir: str | None = None,
    task_store: str | None = None,
) -> dict[str, Any]:
    """
    Single-session state summary for PACT compaction hooks.

    Hybrid source model: event-sourced fields come from the session
    journal (authoritative for what happened THIS session); snapshot
    fields come from session-scoped disk reads of the current team's
    config and task files (authoritative for the "now" state).

    Args:
        session_dir: Journal directory. Defaults to
            pact_context.get_session_dir(). Empty string → journal
            fields fall back to defaults (None / [] / None).
        team_name: Team identifier for disk scoping. Defaults to
            pact_context.get_team_name(). Empty string → disk fields
            fall back to defaults (0 counts, [] lists).
        tasks_base_dir: Override for ~/.claude/tasks/ root (testing).
            None uses the home-dir default.
        teams_base_dir: Override for ~/.claude/teams/ root (testing).
            None uses the home-dir default.
        task_store: Folder under tasks/ that holds the team's tasks, when it
            has another name than the team. None uses team_name.

    Returns:
        10-key dict:
            completed (int), in_progress (int), pending (int),
            total (int), feature_subject (str|None),
            feature_id (str|None), current_phase (str|None),
            variety_score (Any), teammates (list[str]),
            team_names (list[str]).

    Fail-open: any exception reaching the outer try/except resolves to
    the 10-key defaults dict. Never raises.
    """
    # Resolve defaults from pact_context ONLY when the caller did not
    # pass an explicit value. Tests pass explicit strings (possibly
    # empty) to avoid any pact_context dependency; the None-default
    # branch is for the two compaction hooks.
    if session_dir is None:
        try:
            session_dir = pact_context.get_session_dir()
        except Exception:
            session_dir = ""
    if team_name is None:
        try:
            team_name = pact_context.get_team_name()
        except Exception:
            team_name = ""

    state = _default_state(team_name)

    try:
        # Journal-sourced fields ------------------------------------
        events: list[dict[str, Any]] = []
        if session_dir:
            try:
                events = read_events_from(session_dir)
            except Exception:
                events = []

        state["current_phase"] = _derive_phase_from_journal(events)
        feature_id, feature_subject = _derive_feature_from_journal(events)
        state["feature_id"] = feature_id
        state["feature_subject"] = feature_subject
        state["variety_score"] = _derive_variety_from_journal(events)

        # Disk-sourced fields ---------------------------------------
        task_store = task_store or team_name
        counts = _read_task_counts(task_store, tasks_base_dir)
        state["completed"] = counts["completed"]
        state["in_progress"] = counts["in_progress"]
        state["pending"] = counts["pending"]
        state["total"] = counts["total"]

        state["teammates"] = _read_team_members(team_name, teams_base_dir)

        # Feature-subject disk fallback: if the journal identified a
        # feature_id but no matching agent_handoff yet exists, look up
        # the subject from ~/.claude/tasks/{task_store}/{feature_id}.json.
        # Preserves the pre-refactor behavior where analyze_task_state
        # surfaced the subject directly from disk. Still session-scoped
        # — same folder as the counts.
        if feature_id and not feature_subject:
            fallback = _read_feature_subject_from_disk(
                task_store, feature_id, tasks_base_dir
            )
            # Only accept the fallback if it is a real feature subject,
            # not a system task subject (Phase:/BLOCKER:/etc.). If the
            # orchestrator's feature task really did start with a system
            # prefix that would be a different bug; preserving the
            # prefix filter matches analyze_task_state's behavior.
            # Prefix check runs on the RAW fallback (before sanitize)
            # so a crafted subject like "Phase:\u2028FAKE" is still
            # caught by the prefix filter before sanitization could
            # strip the U+2028 and let the rest through.
            if fallback and not any(
                fallback.startswith(p) for p in SYSTEM_TASK_PREFIXES
            ):
                state["feature_subject"] = fallback

        # Render-boundary sanitization (F31 — security review cycle 3):
        # Every string field that flows to the compaction model's
        # custom_instructions / systemMessage must pass through
        # _sanitize_member_name. `teammates` is already sanitized
        # inside _read_team_members per-entry. The remaining string
        # fields — feature_id, feature_subject, current_phase, and
        # each entry in team_names — are sanitized here at the module
        # boundary so a single-point-of-defense applies no matter
        # which helper produced the string. See security-engineer
        # memory patterns_symmetric_sanitization.md for the pattern
        # rationale (asymmetric strip sets across interpolation sinks
        # = no defense). Non-string values pass through untouched
        # (None stays None); _sanitize_member_name returns "" for
        # non-strings, so we guard the call site to preserve None.
        for field in ("feature_id", "feature_subject", "current_phase"):
            value = state[field]
            if isinstance(value, str) and value:
                state[field] = _sanitize_member_name(value)
        state["team_names"] = [
            sanitized
            for sanitized in (
                _sanitize_member_name(n) if isinstance(n, str) else ""
                for n in state["team_names"]
            )
            if sanitized
        ]
    except Exception:
        # Last-resort fail-open: return pristine defaults. Should not
        # be reachable given per-helper try/excepts, but the two
        # callers fire on the compaction hot path — a raise here would
        # block compaction.
        return _default_state(team_name)

    return state
