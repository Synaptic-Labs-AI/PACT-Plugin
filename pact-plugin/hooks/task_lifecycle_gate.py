#!/usr/bin/env python3
"""
Location: pact-plugin/hooks/task_lifecycle_gate.py
Summary: PostToolUse hook (matcher='Agent|TaskCreate|TaskUpdate') enforcing PACT
         lifecycle invariants. Cannot DENY (post-action); emits structural
         advisory via additionalContext, plus a metadata writeback for
         self-completion violations. On a claim (TaskUpdate to
         in_progress) it also adds the claimed task to its owner's live
         background-work launch records. On a spawn (Agent) it only
         records the first dispatches that the spawn completes.
Used by: hooks.json PostToolUse matcher='Agent|TaskCreate|TaskUpdate'.

Self-completion writeback recursion mitigation: the metadata writeback marks
metadata.gate_writeback=true. The gate's first check skips on this marker
so the gate's own write does not re-trigger the self-completion advisory
on itself.

Safety: fail-closed-as-advisory on module-load failure (mirrors the
bootstrap_gate fail-closed-as-deny pattern, adapted for PostToolUse —
cannot DENY, emits advisory + exit 0).
hookEventName always emitted on every output path (per the
hookSpecificOutput schema-rejection defense — missing hookEventName
triggers silent platform-layer rejection).

Rule coverage:
  - teachback_addblocks_missing — Teachback Task owner-wiring
    TaskUpdate landed without addBlocks=[<work_task_id>]. Fires at the
    canonical Step-3 wiring boundary (lead sets owner on a teachback
    Task) rather than at TaskCreate — the historical TaskCreate-time
    check was structurally unsatisfiable because the work-task id did
    not exist yet at TaskCreate(A).
    Fire condition (4-clause AND): subject is teachback-shaped AND
    tool_input.owner is set AND tool_input.addBlocks is absent/empty
    AND task_a.blocks is empty (benign late-wiring guard).
  - work_addblockedby_missing — pact-* work Task created without
    addBlockedBy=[<teachback_id>]
  - self_completion — Teammate self-completed a Task without carve-out
    → advisory + completion_disputed writeback
  - teachback_submit_missing — Teachback Task completed without
    metadata.teachback_submit payload
  - teachback_submit_schema_invalid — metadata.teachback_submit present
    but malformed against the 5-field canonical schema (disjoint with
    teachback_submit_missing)
  - reasoning_reconstruction_missing_at_required_band — Teachback
    submitted at REQUIRED band (Task B variety.total >= 11) without
    reasoning_reconstruction
  - reasoning_reconstruction_band_unresolvable — band traversal failed
    (missing blocks, missing Task B, missing variety, or variety present
    but no resolvable total); fail-open advisory documents the gap without
    blocking lifecycle
  - variety_missing_on_dispatch_task — pact-* work Task created with
    metadata.variety present but malformed per-dimension rationales OR no
    resolvable variety total. (The ABSENT-stamp arm was moved to the
    dispatch-boundary gate in handoff_ordering_gate.py per the #865 surgical
    split — this PostToolUse rule keeps only the present-but-malformed checks.)
  - variety_missing_on_recorded_dispatch — a dispatch_site was just recorded
    (at the spawn or at an owner write) and the task's metadata.variety is
    absent or invalid. Lead frame only, once per task
  - variety_acknowledgment_missing — Teachback submitted without
    variety_acknowledgment field (D10 teammate verification)
  - variety_acknowledgment_schema_invalid_at_write_time — Teachback
    submitted with variety_acknowledgment present but malformed
    (STRING instead of OBJECT; invalid enum; missing concern)
  - reasoning_reconstruction_in_handoff — reasoning_reconstruction
    placed inside metadata.handoff (wrong slot — belongs on
    teachback_submit)
  - reasoning_reconstruction_subkeys_invalid — reasoning_reconstruction
    present on teachback_submit but the 3 sub-keys are wrong-shape
    (non-canonical names, missing keys, or empty/non-string values)
  - intentional_wait_nested_in_teachback_submit — intentional_wait
    placed inside teachback_submit instead of as a sibling top-level
    metadata key (Step 3 of the canonical 3-step shape)
  - Every gate decision emits a session_journal lifecycle_decision event
"""

from __future__ import annotations

# ─── stdlib first (used by _emit_load_failure_advisory BEFORE wrapped imports) ─
import json
import os
import sys
from typing import Any, NoReturn


_SUPPRESS_OUTPUT = json.dumps({"suppressOutput": True})


# Cap on exception text interpolated into context-bound output (warning
# strings reaching Claude's context and the user banner). Exception
# messages can embed attacker-influencable content (file contents, paths,
# crafted payloads in tracebacks) — bound + sanitize before interpolation.
# The stderr diagnostic line keeps the full text (debug channel).
_ERROR_TEXT_MAX = 200

# Cap on the crash-path stdin read in _emit_gate_health_event. Generous:
# real PostToolUse frames embed tool_response payloads (file contents,
# command output) and stay well under this; anything larger is not a
# realistic hook frame and must not be slurped unbounded by a best-effort
# emitter. An over-cap frame truncates mid-JSON → JSONDecodeError → the
# guard's stderr disposition (marker-only outcome, never a raise).
# This cap bounds MEMORY only — it does NOT reject sub-cap input: a frame
# with a valid JSON prefix still parses (harmless — degraded never grants
# allow, primary fails-open).
# VALUE MUST EQUAL bootstrap_gate._STDIN_READ_MAX (twin-VALUE discipline).
_STDIN_READ_MAX = 8 * 1024 * 1024  # 8 MB


def _bounded_error_text(error: BaseException) -> str:
    """Sanitized, length-bounded rendering of an exception for embedding in
    context-bound warning text: control/non-printable characters become
    spaces, and the result is truncated to _ERROR_TEXT_MAX chars with an
    explicit marker. Full text still goes to stderr at the call site.

    Total over hostile exceptions, structurally: the type name is captured
    first — a metaclass can make __name__ a property that raises (caught;
    falls back to a literal) or return any non-str value, INCLUDING a str
    subclass whose own __str__/__format__ raises. The exact-type check below
    (type(...) is str, which rejects str subclasses too) reduces type_name to
    an EXACT str, whose __format__/__str__ are str's own built-ins and cannot
    be overridden — so neither f-string branch below can raise on type_name
    regardless of the original __name__ value. The only exception-owned code
    left is the message render (error's own __str__), isolated to the main
    branch and guarded by the fallback. The function therefore returns a
    string for ANY exception object."""
    try:
        type_name = type(error).__name__
    except BaseException:  # noqa: BLE001 — hostile metaclass __name__ must not escape
        type_name = "exception"
    # __name__ can also RETURN (not raise) a non-str value — including a str
    # SUBCLASS whose own __str__/__format__ raises, which an isinstance check
    # would wave through. An EXACT-type check (type(...) is str) rejects
    # subclasses too, so type_name is provably an exact str whose formatting
    # uses str's own unpatchable built-ins → both f-string branches below
    # (incl. the fallback, which re-interpolates type_name) cannot raise on it.
    if type(type_name) is not str:
        type_name = "exception"
    try:
        text = f"{type_name}: {error}"
    except BaseException:  # noqa: BLE001 — hostile __str__ must not escape the renderer
        text = f"{type_name}: <exception str() raised>"
    truncated = len(text) > _ERROR_TEXT_MAX
    if truncated:
        # MemoryError-safe by STRUCTURE: bounding first keeps the sanitize
        # join O(cap) not O(n) — a multi-GB input never materializes a
        # sanitized copy; asserted structurally, not via a runtime test.
        text = text[:_ERROR_TEXT_MAX]        # bound BEFORE the O(n) sanitize join
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    if truncated:
        text = text + "...[truncated]"
    return text


def _emit_gate_health_event(
    stage: str, error_text: str, input_data: dict | None
) -> None:
    """Best-effort durable journal emit for a crash-path gate_health event.

    Lazy-imports pact_context + session_journal so it stays functional on
    the import-stage crash path (works unless the breakage hits those very
    modules or shared/__init__ — then the lazy import raises into the guard
    below and the stdout marker remains the only record; prep §2.1 table).
    On the import-stage path stdin is still unconsumed: read (capped at
    _STDIN_READ_MAX) + init here.
    Never raises; never load-bearing (tmux teammate fires self-drop, #877).
    """
    try:
        import shared.pact_context as _lazy_pact_context
        import shared.session_journal as _lazy_session_journal

        if input_data is None:
            input_data = json.loads(sys.stdin.read(_STDIN_READ_MAX))
        if not isinstance(input_data, dict):
            return
        if not _lazy_pact_context.is_initialized():
            _lazy_pact_context.init(input_data)
        # tool_name is attacker-set stdin on the import-stage path (main()'s
        # TaskCreate/TaskUpdate allowlist short-circuit never ran) — apply
        # the same sanitize+bound discipline as the error text before it
        # reaches the durable journal.
        tool_name = input_data.get("tool_name", "")
        if not isinstance(tool_name, str):
            tool_name = f"<non-str {type(tool_name).__name__}>"
        tool_name = "".join(ch if ch.isprintable() else " " for ch in tool_name)
        if len(tool_name) > _ERROR_TEXT_MAX:
            tool_name = tool_name[:_ERROR_TEXT_MAX] + "...[truncated]"
        event = _lazy_session_journal.make_event(
            "gate_health",
            hook="task_lifecycle_gate",
            status="failed",
            stage=stage,
            error=error_text,
            tool_name=tool_name,
        )
        written = _lazy_session_journal.append_event(event)
        if not written:
            try:
                print(
                    "task_lifecycle_gate: gate_health journal emit skipped "
                    "(append_event returned False)",
                    file=sys.stderr,
                )
            except BaseException:  # noqa: BLE001 — a diagnostic-write raise must not flip the exit code
                pass
    except BaseException:  # noqa: BLE001 — the crash handler must not crash:
        # mirror the import gauntlet's breadth (except BaseException at the
        # wrapped-import block). The lazy imports execute arbitrary module
        # bodies — a module-level sys.exit or KeyboardInterrupt surfacing
        # here would exit nonzero AFTER the floor marker printed, and stdout
        # JSON is only honored on exit 0.
        try:
            print(
                "task_lifecycle_gate: gate_health journal emit unavailable "
                "(late import or init failed)",
                file=sys.stderr,
            )
        except BaseException:  # noqa: BLE001 — a diagnostic-write raise must not flip the exit code
            pass


def _emit_load_failure_advisory(
    stage: str, error: BaseException, input_data: dict | None = None
) -> NoReturn:
    """Stdlib-only fail-advisory (PostToolUse cannot DENY).

    Mirrors bootstrap_gate._emit_load_failure_deny but for PostToolUse —
    advisory output + exit 0 since deny is not a valid PostToolUse verdict.
    Uses ONLY stdlib (json, sys) so it remains functional even when every
    wrapped import below fails.

    Crash-path health surfacing: a top-level pactGateHealth key (stripped by
    the platform's non-strict output schema; assertable on RAW stdout only)
    plus a systemMessage mirror of the advisory, plus a best-effort
    gate_health journal event. Error text is bounded/sanitized for all
    context-bound output; the stderr diagnostic keeps the full text.
    """
    # Thin call-site fallback (defense-in-depth over the now-total helper):
    # the FLOOR below must print no matter what the renderer does. The
    # fallback is a raise-proof CONSTANT — type(error).__name__ would
    # re-invoke the same attribute access (hostile metaclass __name__) that
    # is the helper's one remaining fall-through path.
    try:
        error_text = _bounded_error_text(error)
    except BaseException:  # noqa: BLE001 — floor must survive any renderer defect
        error_text = "<error text unavailable>"
    advisory = (
        f"PACT task_lifecycle_gate {stage} failure — lifecycle "
        f"rule enforcement skipped this turn. "
        f"{error_text}. Investigate hook "
        "installation and shared module availability."
    )
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": advisory,
        },
        "systemMessage": advisory,
        "pactGateHealth": {
            "v": 1,
            "hook": "task_lifecycle_gate",
            "status": "failed",
            "stage": stage,
            "error": error_text,
        },
    }
    print(json.dumps(output))                                   # floor FIRST
    # Guarded full-text rendering: this line runs AFTER the floor printed,
    # but an unguarded str(error) raising here would exit nonzero — and
    # stdout JSON is only honored on exit 0, voiding the floor retroactively.
    try:
        error_full = f"{error}"
    except BaseException:  # noqa: BLE001 — hostile __str__; keep the exit-0 path
        error_full = "<exception str() raised>"
    try:
        print(
            f"Hook load error (task_lifecycle_gate / {stage}): {error_full}",  # full text
            file=sys.stderr,
        )
    except BaseException:  # noqa: BLE001 — a diagnostic-write raise must not flip the exit code
        pass
    _emit_gate_health_event(stage, error_text, input_data)      # bonus LAST
    sys.exit(0)


# ─── fail-closed wrapper around cross-package imports ─────────────────────────
try:
    import shared.pact_context as pact_context
    from shared.actor_identity import (
        ROLE_TEAMMATE,
        ActorIdentity,
        resolve_actor,
        valid_name,
    )
    from shared.agent_handoff_marker import (
        claim_pending,
        emit_side_subject,
        handoff_already_emitted,
        handoff_content_key,
        handoff_unclaim,
        is_signal_task,
        journal_task_id,
        mark_done,
        occupant_hash,
        sanitize_path_component,
        unclaim,
    )
    from shared.dispatch_helpers import (
        is_dispatchable_specialist_type,
        is_owner_bearing_write,
        is_pact_specialist_owner,
        variety_stamp_as_of_write,
    )
    from shared.frame_role import FRAME_LEAD, deferral_line, note_deferral
    from shared.handoff_schema import (
        HANDOFF_SCHEMA_ECHO,
        validate_handoff_schema,
    )
    from shared.intentional_wait import (
        TEACHBACK_EXEMPT_AGENT_TYPES,
        is_self_complete_exempt,
        is_teachback_exempt,
    )
    from shared.session_journal import (
        append_event,
        append_event_checked,
        get_journal_path,
        make_event,
        read_events,
    )
    from shared.task_metadata_snapshot import (
        PER_WRITE_MIRROR_KEYS,
        emit_task_metadata_snapshot,
    )
    from shared.task_utils import is_teachback_subject as _is_teachback_subject
    from shared.task_utils import normalize_task_id as _norm_id
    from shared.task_utils import (
        iter_team_task_jsons,
        open_blocker_ids,
        read_task_json,
        resolve_task_dir,
        task_dir_for,
    )
    from shared.teachback_schema import (
        TEACHBACK_RECOMMENDED_BAND_MIN,
        TEACHBACK_REASONING_RECONSTRUCTION_REQUIRED_MIN,
        TEACHBACK_REQUIRED_SUBKEYS,
        TEACHBACK_SCHEMA_ECHO,
        TEACHBACK_VARIETY_ACK_VALID_VALUES,
        project_dispatch_variety,
        resolve_variety_total,
        validate_reasoning_reconstruction,
        validate_teachback_submit,
        validate_variety_acknowledgment,
    )
    from shared.tool_response import extract_tool_response
    from shared.wait_target import (
        arm_command,
        handoff_present,
        revision_number,
        wait_identity,
    )
except BaseException as _module_load_error:  # noqa: BLE001 — fail-closed catch-all
    _emit_load_failure_advisory("module imports", _module_load_error)


# ─── constants ────────────────────────────────────────────────────────────────

# Self-completion carve-out resolution is delegated entirely to
# is_self_complete_exempt(task, team_name) in shared.intentional_wait
# (the SSOT). The predicate keys on team-config agentType (NOT owner
# name) — secretaries spawned under any name reach the carve-out as
# long as the team-config records agentType=pact-secretary, with or
# without the `PACT:` prefix. team_name
# is resolved via pact_context at the call site below. The dispatch_gate
# RESERVED_NAMES set still reserves the `secretary`/`pact-secretary`
# literals as a defense-in-depth name perimeter — see
# dispatch_gate.RESERVED_NAMES comment block for the name-perimeter
# rationale (the SSOT for self-completion exemption is agentType, but
# the name perimeter blocks teammates from spawning under reserved
# names that could shadow legitimate secretary spawn).

# The secretary's canonical task-owner names; a secretary spawned under
# another name is recognised by its team-config agentType instead.
_SECRETARY_NAMES = frozenset({"secretary", "pact-secretary"})

# Teachback-exempt dispatch carve-out resolution is delegated entirely to
# is_teachback_exempt(owner, team_name) in shared.intentional_wait.

# Handoff schema constants (HANDOFF_SCHEMA_ECHO) and validate_handoff_schema
# are imported from shared.handoff_schema (SSOT). A local 6-tuple of required
# handoff fields used to live here; it was WRONG, not merely duplicated —
# reasoning_chain is RECOMMENDED per the template surfaces, so a six-field
# requirement fires on handoffs the docs call correct, including this repo's
# own VALID_HANDOFF fixture. The SSOT derives the required set as FIVE.

# Teachback schema constants (TEACHBACK_REQUIRED_FIELDS,
# TEACHBACK_VARIETY_ACK_VALID_VALUES, TEACHBACK_REASONING_RECONSTRUCTION_REQUIRED_MIN)
# and the reasoning_reconstruction validator are imported from
# shared.teachback_schema (SSOT). TEACHBACK_REQUIRED_SUBKEYS and
# validate_reasoning_reconstruction are consumed by the write-time advisory
# rules below. TEACHBACK_SCHEMA_ECHO (also from the SSOT) is appended to the
# teachback_submit_schema_invalid advisory so the deny message echoes the full
# canonical schema, not only the offending field(s).

# Required per-dimension rationale fields on metadata.variety (D11).
# 4-tuple. Each rationale is one sentence explaining THIS dispatch's score
# on THAT dimension. Cargo-cult-via-single-rationale (D4 legacy) is no longer
# schema-conformant; four distinct rationales force four fresh articulations.
_VARIETY_REQUIRED_RATIONALES = (
    "novelty_rationale",
    "scope_rationale",
    "uncertainty_rationale",
    "risk_rationale",
)

# Sentinel problem string returned by _validate_variety_schema when the
# rationales are well-formed but no resolvable variety total exists. The R4
# rule keys on this exact value to select the distinct unresolvable-total
# advisory message (vs. the rationale-malformed message).
_NO_RESOLVABLE_TOTAL = (
    "no resolvable total (need an integer 4-16 under key 'total', "
    "or a recoverable fallback)"
)


# ─── artifact_paths emit backstop (durability nudge) ─────────────────────────
#
# Maps a phase-task subject PREFIX to its artifact_paths `workflow` tag, but
# ONLY for the phases that MUST emit a durable artifact pointer — PREPARE and
# ARCHITECT, which write recoverable disk artifacts (docs/preparation/,
# docs/architecture/) that the git-immune, GC-durable journal event protects.
# CODE:/TEST:/ATOMIZE:/CONSOLIDATE: phases are DELIBERATELY ABSENT: their output
# is git-tracked (CODE/TEST) or non-artifact (ATOMIZE/CONSOLIDATE), so a missing
# artifact_paths event is expected, not an anomaly — leaving them out makes the
# backstop silently skip them. The `workflow` values mirror the lowercase enum
# in session_journal's artifact_paths registration (plan-mode / prepare /
# architect / peer-review / code-auditor); only the two phase-task-backed
# workflows appear here (plan-mode / peer-review are command syntheses with no
# phase-completion TaskUpdate for this PostToolUse hook to observe).
_ARTIFACT_EMIT_PHASE_WORKFLOWS = {
    "PREPARE:": "prepare",
    "ARCHITECT:": "architect",
}


def _phase_artifact_requirement(subject: str) -> "tuple[str, str] | None":
    """Map a phase-task subject to its (workflow, feature) artifact key, or
    None when this subject does not require an artifact_paths emit.

    Returns None (skip the backstop nudge) for:
      - a non-PREPARE/ARCHITECT subject (CODE/TEST/ATOMIZE/CONSOLIDATE/other →
        exempt by design — their artifacts are git-tracked or absent), and
      - a malformed phase subject with no ": " feature separator (rare; the
        orchestrate command creates phase tasks as exactly "PREPARE: {feature}"
        / "ARCHITECT: {feature}", so a missing separator is degenerate — fail
        open as a no-op rather than nudging on an unresolvable feature slug).

    The feature slug is the subject suffix after the "{PHASE}: " prefix; it must
    equal the orchestrate {feature-slug} that the lead-frame emit site writes as
    the event's `feature` field, so the (workflow, feature) presence check
    aligns with the dedup SSOT key. Pure; never raises.
    """
    if not isinstance(subject, str):
        return None
    for prefix, workflow in _ARTIFACT_EMIT_PHASE_WORKFLOWS.items():
        if subject.startswith(prefix):
            # Split on the canonical "{PHASE}: " separator; the suffix is the
            # feature slug. A subject that startswith the bare prefix but has no
            # ": " (e.g. "PREPAREthing") cannot match prefix anyway; one that is
            # exactly the prefix with nothing after yields an empty slug → skip.
            _, sep, suffix = subject.partition(": ")
            feature = suffix.strip()
            if not sep or not feature:
                return None
            return workflow, feature
    return None


def _artifact_paths_event_present(workflow: str, feature: str) -> bool:
    """Return True iff an artifact_paths journal event exists for this
    (workflow, feature) in the CURRENT session's journal.

    Uses the IMPLICIT read_events() (canonical-journal frame): this backstop is
    is_canonical_journal_frame-gated at its single call site, so
    get_session_dir() resolves the canonical journal in each frame that reaches
    it (the lead in either teammateMode, and the in-process teammate, which
    shares the lead session). The off-lead masked-read hazard (read_events()
    false-returning [] for a teammate frame) is strictly the SECRETARY HARVEST
    reader's concern: that reader runs off-lead and MUST use
    read_events_from(session_dir). This backstop does not, because the frame
    gate excludes the tmux teammate, the only frame that reads off-session.
    The hook frame carries no worktree/session_dir to pass anyway.

    Fail-OPEN by construction: read_events swallows its own errors and returns []
    (treated as "absent" → the nudge fires). A false nudge is non-blocking and
    self-corrects; a false-silence (missing the forgotten emit) is the dangerous
    error this presence check exists to prevent, so absent-on-error is safe-side.
    Pure read; never raises (read_events is internally fail-open).
    """
    events = read_events("artifact_paths")
    for event in events:
        if not isinstance(event, dict):
            continue
        if event.get("workflow") == workflow and event.get("feature") == feature:
            return True
    return False


# `_is_teachback_subject` (the canonical Teachback Task subject predicate) was
# HOISTED to shared/task_utils.py so the handoff_ordering_gate PreToolUse hook
# can reuse it without importing this PostToolUse module. It is re-imported at
# the top of this file as `_is_teachback_subject` (private-name alias preserving
# the gate's existing call sites). SINGLE definition lives in task_utils; do NOT
# re-introduce the regex here — duplication reopens the drift class.


# ─── metadata.completion_disputed writeback (direct FS) ──────────────────────


def _writeback_dispute(task_id: str) -> bool:
    """Set metadata.completion_disputed=true and metadata.gate_writeback=true
    on the task JSON, directly via filesystem write (no harness round-trip).

    Per user decision: direct FS write (no CLI shim). Reads via
    shared.task_utils.read_task_json (path-traversal safe), mutates metadata,
    writes back atomically (.tmp + os.replace).

    The gate_writeback marker is a recursion guard: if anything (the harness
    or a future tool) replays the metadata change as a TaskUpdate, this
    gate's step ① recursion check will skip it.

    Fail-OPEN by design: any IOError swallowed and returns False — advisory
    is still emitted by the caller (per the writeback-failure convention:
    the advisory's user-facing surface is the load-bearing signal; the
    metadata writeback is best-effort accounting). Logged via
    lifecycle_decision journal event.

    Returns True iff the writeback succeeded.
    """
    if not task_id or not isinstance(task_id, str):
        return False
    # M2 (security): sanitize_path_component strips C0 / \x00 control chars too —
    # a bare `re.sub(r'[/\\]|\.\.')` lets a NUL byte through to task_file.exists(),
    # which raises an uncaught ValueError ('embedded null byte') that propagates to
    # the gate catch-all and suppresses rule-enforcement for the turn (advisory-
    # suppression DoS). read_task_json's ValueError catch backstops other callers.
    sanitized_id = sanitize_path_component(task_id)
    if not sanitized_id:
        return False
    # #1020 migration: resolve the LIVE store through the resolver seam instead
    # of the raw persisted context name, which addressed tasks/session-<id8>/
    # while the store lived under the full session UUID on config-less
    # substrates. The resolver owns name validation and containment, so the
    # local charset regex retires with the raw read. None (no live store, or
    # an ambiguous aligned-vs-persisted substrate) fails OPEN to False — the
    # advisory is the load-bearing user-facing signal either way.
    resolved_task_dir = resolve_task_dir()
    if resolved_task_dir is None:
        return False
    team_name = resolved_task_dir.name

    task = read_task_json(sanitized_id, team_name)
    if not task:
        return False

    metadata = task.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        task["metadata"] = metadata
    metadata["completion_disputed"] = True
    metadata["gate_writeback"] = True

    tasks_root = resolved_task_dir
    target = tasks_root / f"{sanitized_id}.json"
    tmp = tasks_root / f".{sanitized_id}.json.tmp"
    try:
        tasks_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp.write_text(json.dumps(task), encoding="utf-8")
        os.replace(str(tmp), str(target))
        return True
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return False


# #906: auditor verdict severity ladder for destructive-downgrade detection.
# Higher rank = more severe. A lead overwrite that LOWERS the rank (e.g.
# RED->GREEN) is a destructive downgrade that escalates the advisory SEVERITY
# only — ranks are NEVER used to gate preservation (always-preserve regardless
# of direction, per the architect ruling). Unknown / non-dict signals yield
# None → no escalation (the advisory still fires, without the downgrade
# emphasis).
_AUDIT_SIGNAL_RANK = {"GREEN": 0, "YELLOW": 1, "RED": 2}


def _audit_signal_rank(audit_summary: object) -> "int | None":
    """Return the severity rank of an audit_summary's `signal`, or None if the
    shape/signal is unrankable. Pure; never raises."""
    if not isinstance(audit_summary, dict):
        return None
    signal = audit_summary.get("signal")
    if not isinstance(signal, str):
        return None
    return _AUDIT_SIGNAL_RANK.get(signal.strip().upper())


def _is_destructive_audit_downgrade(prior: object, incoming: object) -> bool:
    """Return True iff `incoming` LOWERS `prior`'s verdict severity (e.g.
    RED->GREEN). Unknown signals on either side → False (cannot rank → no
    escalation). Pure; never raises. Used ONLY for advisory wording — preservation
    is unconditional regardless of the return value."""
    prior_rank = _audit_signal_rank(prior)
    incoming_rank = _audit_signal_rank(incoming)
    if prior_rank is None or incoming_rank is None:
        return False
    return incoming_rank < prior_rank


def _writeback_audit_recovery(task_id: str, updates: dict) -> bool:
    """#906 codified-mirror writeback — durable, direct-FS metadata update for
    auditor-verdict overwrite-protection. Mirrors _writeback_dispute exactly
    (read via shared.task_utils.read_task_json [path-traversal safe] → mutate
    metadata → atomic .tmp + os.replace), and sets the gate_writeback recursion
    guard so a replayed metadata change cannot re-fire the gate.

    Used by BOTH branches of the codified mirror:
      - MIRROR  : updates={"audit_summary_authored": <authored verdict>}
      - RECOVER : updates={"lead_close_note": <lead's overwriting value>}

    Task JSON lives in the team dir (~/.claude/tasks/{team}/), which is writable
    from ANY teammate process. The journal EMIT SEAMS are different: they are
    frame-gated, so an emit drops in a tmux teammate frame and it fires in an
    in-process teammate frame, which shares the lead's session. That is why the
    auditor's verdict can
    be captured at AUTHOR time (the MIRROR), sidestepping the post-overwrite
    read-of-a-clobbered-value problem.

    Fail-OPEN by design: any IOError swallowed → returns False. The advisory is
    the load-bearing user-facing signal; the metadata writeback is best-effort
    accounting (same convention as _writeback_dispute). Returns True iff the
    writeback succeeded.
    """
    if not task_id or not isinstance(task_id, str):
        return False
    # M2 (security): sanitize_path_component strips C0 / \x00 control chars too —
    # a bare `re.sub(r'[/\\]|\.\.')` lets a NUL byte through to task_file.exists(),
    # which raises an uncaught ValueError ('embedded null byte') that propagates to
    # the gate catch-all and suppresses rule-enforcement for the turn (advisory-
    # suppression DoS). read_task_json's ValueError catch backstops other callers.
    sanitized_id = sanitize_path_component(task_id)
    if not sanitized_id:
        return False
    # #1020 migration: same resolver-seam replacement as _writeback_dispute —
    # raw persisted name -> resolve_task_dir() (validation + containment owned
    # by the seam; None fails OPEN to False, the advisory still fires).
    resolved_task_dir = resolve_task_dir()
    if resolved_task_dir is None:
        return False
    team_name = resolved_task_dir.name

    task = read_task_json(sanitized_id, team_name)
    if not task:
        return False

    metadata = task.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        task["metadata"] = metadata
    for key, value in updates.items():
        metadata[key] = value
    metadata["gate_writeback"] = True

    tasks_root = resolved_task_dir
    target = tasks_root / f"{sanitized_id}.json"
    tmp = tasks_root / f".{sanitized_id}.json.tmp"
    try:
        tasks_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp.write_text(json.dumps(task), encoding="utf-8")
        os.replace(str(tmp), str(target))
        return True
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return False


# O_EXCL marker namespace for the dispatch_site family — a SEPARATE namespace
# from the agent_handoff and task_metadata_snapshot marker dirs so the three
# event families can never suppress one another. Module constant, never
# input-derived.
DISPATCH_SITE_MARKER_NAMESPACE: str = ".dispatch_site_emitted"

# Fixed third key component, making the effective dedup key exactly
# (team, task_id). Three things about this literal are load-bearing and none of
# them are visible from the value, so they are written here rather than left to
# be re-derived:
#
# 1. IT MUST BE NON-EMPTY. An empty occupant hits the marker module's degenerate
#    guard, which FAIL-OPENS: no marker is written, nothing raises, and dedup
#    silently never fires while appearing to work. Measured: an empty third arg
#    lets both of two consecutive calls claim, so both writes emit. That
#    is the repeat-write over-count this claim exists to collapse, arriving
#    through the claim itself.
# 2. IT MUST BE A CONSTANT, NOT occupant_hash(owner, subject). The dedup has to
#    be OWNER-INDEPENDENT: re-wiring the same Task-B to a DIFFERENT owner is
#    the same dispatch site, not a second one. An owner-bearing key would emit
#    twice and OVER-COUNT — fabricating an un-stamped site whenever only one of
#    the two writes carried variety, which is the coverage-0.5 failure in the
#    harmful direction. This is the opposite choice from agent_handoff
#    (occupant+content-keyed) and task_metadata_snapshot (content-keyed), where
#    re-emission on a changed payload IS wanted.
# 3. The literal is spelled out rather than abbreviated because these markers
#    are met in a directory listing, not here: they land as `91-dispatch_site`.
_DISPATCH_SITE_MARKER_KEY: str = "dispatch_site"


def _claim_dispatch_site(team_name: str, task_id: str) -> int | None:
    """Claim the dispatch_site marker — hard-bound to its namespace. None when
    another process has the claim; otherwise this one has to write the row, then
    pass the result to ``mark_done`` or ``_dispatch_site_unclaim``.

    A process killed between the claim and the row leaves the marker pending, and
    a later witness takes it over (see ``claim_pending``). A row of another team
    is not this claim's row: a resumed session can hold two teams in one journal,
    each with this task id. A row without a team, from an older version, counts.

    Thin wrapper over ``agent_handoff_marker.claim_pending`` that HARD-BINDS
    both the namespace and the fixed key slot, mirroring
    ``task_metadata_snapshot.snapshot_already_emitted``. The emit path calls
    ONLY this wrapper and its ``_dispatch_site_unclaim`` twin, never the raw
    ``claim_pending`` and ``unclaim``: a
    forgotten namespace argument would claim in one dir and no-op-unclaim
    against the other, leaving a marker that suppresses every future emit for
    that task with no journal entry to show for it. The wrapper makes that
    impossible by construction rather than by discipline.

    ROUTING IS LOAD-BEARING, not stylistic. The ``str()`` coercion that makes a
    non-str ``task_id`` safe lives inside ``_resolve_marker_target``, so it is
    inherited ONLY by the marker module's own functions. A direct
    ``sanitize_path_component`` call is deliberately still non-coercing (it is
    half of a security pair with ``read_task_json``, and coercion in a path
    sanitizer is the fail-open direction). Reaching the marker path by any
    other route therefore re-raises the old TypeError, the caller's guard
    swallows it, the emit skips, and Q5's population silently loses a site.

    Root policy is the default team-scoped root: the emit refuses to run on an
    empty ``team_name`` (§5.2 step 2), so the empty-team fallback that
    ``task_metadata_snapshot`` needs is unreachable here.

    ACCEPTED RESIDUAL — CROSS-ARC task_id REUSE, stated because it is real and
    has no witness. These markers are TASK-scoped, not session-scoped (so
    fire-once survives pause/resume), and are cleaned only when the team reaper
    removes the team dir. The platform REUSES low task_ids across arcs, so a
    prior arc's ``91-dispatch_site`` marker will SUPPRESS a later arc's task-91
    emit. Ruled ACCEPT rather than fixed, and the direction is why: one event
    carries both the site and its stamp, so a suppressed emit drops that
    dispatch from the distribution AND the site count together — the mean is
    taken over fewer samples, but no dispatch is recorded as un-stamped that
    was not. Under-count is the safe direction; over-count would fabricate a
    gap. The only arc-distinguishing key available here is the task subject,
    and keying on it re-opens an over-count on any mid-arc subject edit, which
    trades a benign silent loss for a harmful visible one. This is a bounded
    residual, NOT a solved problem: it shrinks N invisibly and nothing reports
    it.
    """
    return claim_pending(
        team_name,
        task_id,
        _DISPATCH_SITE_MARKER_KEY,
        namespace=DISPATCH_SITE_MARKER_NAMESPACE,
        recorded=lambda: any(
            str(row.get("task_id")) == str(task_id)
            and str(row.get("team", team_name)).lower() == team_name.lower()
            for row in read_events("dispatch_site")
        ),
    )


def _dispatch_site_unclaim(team_name: str, task_id: str, claim: int) -> None:
    """Compensating rollback for a claim whose journal write failed.

    Hard-bound twin of ``_claim_dispatch_site`` — same namespace
    constant, same fixed key, same default root — so the claim and the
    rollback can never derive divergent paths. Without it an optimistic claim
    whose write then failed would permanently suppress that task's site.
    The marker goes before its lock does, so nobody can take it over in between.
    """
    unclaim(
        team_name,
        task_id,
        _DISPATCH_SITE_MARKER_KEY,
        namespace=DISPATCH_SITE_MARKER_NAMESPACE,
    )
    if claim >= 0:
        os.close(claim)


def _dispatch_site_variety(tool_input: dict, task: dict) -> dict:
    """Project the dispatched Task-B's variety stamp for a dispatch_site
    payload: the four dimensions + total, WITHOUT the ``*_rationale`` strings.

    The projection is ``project_dispatch_variety``, which the dispatch_variety
    emit also uses, so the two streams cannot drift apart.
    An empty result means "no resolvable stamp", which the caller renders as
    an ABSENT ``variety`` key — the coverage gap itself, and a legal event.

    SOURCE IS THE POST-WRITE STAMP — see ``variety_stamp_as_of_write``, which
    owns that model. ``TaskUpdate`` replaces ``metadata.variety`` wholesale, so
    the stamp is the incoming one when this write names ``variety`` at all and
    the disk one otherwise; it is NOT a union of the two. Recording a union
    would emit a sample the task never holds — disk dimensions beside a newly
    written one, and a total inconsistent with them — for a dispatch that
    post-write resolves to nothing.

    THE RESOLUTION IS SHARED with the enforcement gate in handoff_ordering_gate
    rather than copied, because the two answer the same question ("what will
    this dispatch's stamp be once this write lands?") and a divergence between
    them would mean the gate enforcing one stamp while this emit records
    another.

    The enforcement gate resolves a TOTAL from the unfiltered stamp, where a
    non-canonical ``score`` key is a legal candidate. The projection drops
    ``score`` and writes the total it resolves to under ``total``, so a stamp keyed
    that way is not recorded as missing. A task whose only total is the
    ``metadata.variety_score`` sibling has no stamp to project: the gate accepts
    it, the event carries no variety, and the lead is told.

    READ-ONLY on every input: builds new dicts only, never mutates ``task``,
    ``tool_input`` or either metadata mapping.
    """
    return project_dispatch_variety(variety_stamp_as_of_write(tool_input, task))


def _emit_dispatch_site(
    input_data: dict,
    team_name: str,
    task_id: str,
    tool_input: dict,
    task: dict,
    *,
    spawned: bool = False,
) -> str:
    """Emit ONE ``dispatch_site`` event per dispatched Task-B, when a
    non-teachback, non-exempt task is in a pact specialist's hands. The event's
    EXISTENCE is a dispatch site; the OPTIONAL ``variety`` within it carries that
    dispatch's stamp. Returns what is wrong with the stamp of a site it recorded
    for the lead, otherwise "".

    THREE WITNESSES, one ladder and one marker:

      * The owner write (``spawned=False``): a TaskUpdate naming an ``owner``
        who is already a member. This is how a reused teammate gets work.
      * The claim, from the same caller: a write that sets ``in_progress`` and
        names no owner stands for the owner on disk. It records a dispatch that
        the other two missed, for example when the spawn's append failed.
      * The spawn (``spawned=True``, from ``_record_spawned_dispatches``). The
        owner is written before the spawn, when the name is not a member yet
        and cannot be recognised, so a first dispatch is recorded here. The
        caller has read the type from the ``Agent`` call and proved both
        specialist and not teachback-exempt, so step (4) and the first
        check of step (6) do not look it up.

    The distribution and the site count come from one stream, so they can
    never be sourced over different populations.

    MEMBERSHIP IS WITNESSED, NEVER INFERRED, and PATH-BLIND: one
    event witnesses a dispatch and contributes ONE COUNTED SITE PER (team, task);
    it does not prove one dispatch per task across arcs. The dispatching path (work, review, otherwise) is
    never a membership input — a reviewer dispatch with owner wiring is a
    site exactly like a work dispatch. The stream counts ONE SITE PER
    (team, task), not one per witness: the dedup marker is
    task-scoped, so a repeat owner write on the same task, a respawn, and a later arc
    reusing the same task id, each leave no second event. The last is
    UNREPORTABLE: no counter records a deduped emit, so a reused-task-id
    dispatch is silently absent and the arc cannot be reported as fully
    accounted for. Two GROUPS are OUT and stay out — a grouping of the
    mechanism legs below, never a second enumeration:

      * Teachback Task-A gates — excluded by the SUBJECT carve-out at step
        (5). DEPENDENCE, named where the membership is defined: under the
        owner-bearing leg an owner-only write is exactly the split wiring a
        Task-A gate receives, so the subject carve-out is the SOLE
        discriminator — membership depends on the TEACHBACK subject
        convention. A gate whose subject loses that marker is counted as a
        site.
      * Everything failing a leg of every witness — owner absent, owner not
        a pact specialist, teachback-exempt owner, a blocker or algedonic
        signal task — plus
        writes whose emit preconditions fail (a non-canonical journal
        frame, an unresolvable team or task id, a write that also sets
        ``status`` to ``completed``), plus dispatches with no task at all,
        plus lead-owned coordination umbrellas, which are tasks and are
        dark through the SAME owner leg, never through a separate umbrella
        rule. Those lanes are examples of the mechanism, never its
        definition. Review panels dispatched by the peer-review command
        are IN this population — each owner-wired reviewer dispatch is
        itself a site — and the ``review_dispatch`` stream is a second,
        independent record of the panel roster, never a substitute; an
        external review lane has no command-specific
        ``review_dispatch`` roster event, but an owner-wired review task
        still emits ``dispatch_site``; the peer-review cold lane is taskless,
        so it has no ``dispatch_site`` while its roster entry remains in
        ``review_dispatch``.

    READ BY Q5, AND IT IS THE ONLY SOURCE: commands/wrap-up.md sources the
    retrospective's dispatch population from this stream and says so under a
    red flag. Changing this event's shape, its emit conditions, or dropping it
    changes what Q5 measures — there is no second stream to fall back on.

    WHY HERE AND NOT BESIDE THE dispatch_variety EMIT: that emit lives in the
    TaskCreate branch and is keyed on ``metadata.variety`` PRESENCE, precisely
    because ``TaskCreate(B)`` leaves owner empty — its own comment records that
    an owner gate there "would never fire". An owner-wiring predicate placed in
    that branch would return False forever: Q5 would stay exactly as dark as it
    is today with every test still green, and it would additionally inherit
    that block's frame gate. An owner is only observable on a TaskUpdate and,
    for a first dispatch, at the Agent call that follows it.

    THE ORDER BELOW IS LOAD-BEARING, NOT STYLISTIC, and is kept in ONE ladder
    so it can be audited at a single site. Two steps change the denominator
    SILENTLY if dropped or reordered:

      * step (2), the ``team_name`` precondition, is evaluated BEFORE any
        exemption. Without it an unresolvable team makes ``is_teachback_exempt``
        return False — "not exempt" — which admits every secretary task as an
        un-stamped site and craters the distribution while the number still
        renders. Gating the whole emit first converts that fail-DARK crater
        into a total stream loss — an ABSENT answer instead of a confident
        wrong one, which is the safer failure even though nothing detects it
        today (the liveness check that would have was retired with the Q5
        coverage ratio). ``team_name`` is also the
        one marker component with no ``str()`` coercion behind it: a non-str
        value fails with AttributeError at ``.lower()``, not the TypeError the
        marker resolver handles, so nothing else is standing here.
      * step (7), the O_EXCL claim, is what makes a repeat owner-bearing write
        yield one site rather than two. Cheap insurance against a
        high-severity, UNMEASURED-rate failure (a correctly-stamped dispatch
        reading coverage 0.5). The composite-repeat rate has never been
        measured; do not read this as evidence that repeats are known to occur.

    Hermetic: never raises to the caller, matching the sibling emit legs.
    """
    try:
        # (1) FRAME GATE — is_canonical_journal_frame, NOT is_lead. Class 3 is
        #     a lead launched without --agent, carrying no agent_type at all:
        #     a frame that SHOULD emit and that is_lead silently drops, zeroing
        #     the whole population while every other journal stream keeps
        #     writing. The topology leg survives it.
        if not pact_context.is_canonical_journal_frame(input_data):
            return ""
        # (2) team_name resolvable and non-empty — BEFORE the exemption legs.
        #     team_name is the STORE name. NOTHING BELOW REPEATS THIS CHECK:
        #     step (4) asks about the membership team, which can resolve while
        #     the store does not (an ambiguous store gives ""), and the marker
        #     would then be claimed under an empty name.
        #     team_name is also the one marker component with no str()
        #     coercion behind it: a non-str value fails with AttributeError at
        #     .lower() inside the marker path, BEFORE any sanitize call, which
        #     is why the marker module structurally cannot protect it.
        if not isinstance(team_name, str) or not team_name:
            return ""
        # (3) task_id resolvable.
        if not task_id:
            return ""
        # (4) The owner-BEARING write shape, then, for an owner write, the owner
        #     resolving to a pact specialist through the team config or, in a
        #     cloud session, the roster of the lead's spawns. Owners are BARE
        #     names, so this is never a `pact-` prefix test. Both are filed
        #     under the MEMBERSHIP team. Its name is the store's name in the
        #     cloud, but can differ in a config-less session outside it.
        #     Deliberately NOT the composite is_owner_wiring_shape (owner AND
        #     addBlockedBy in the same write): live dispatch practice wires
        #     owners in SPLIT writes — owner set in one update, blockers at
        #     creation or in a separate one — so a population keyed on the
        #     composite never fires on a real arc. Any owner-naming write to an
        #     existing member WITNESSES the dispatch. The composite stays the
        #     ordering gate's "terminal" predicate; the two legs are forked
        #     in shared.dispatch_helpers.
        if not is_owner_bearing_write(tool_input):
            return ""
        owner = tool_input.get("owner", "")
        member_team = pact_context.get_team_name() or team_name
        if not spawned and not is_pact_specialist_owner(
            owner, member_team, cloud_roster_leg=True
        ):
            return ""
        # (5) NOT a teachback Task-A gate (by subject).
        subject = task.get("subject") or "" if isinstance(task, dict) else ""
        if _is_teachback_subject(subject):
            return ""
        # (6) NOT teachback-exempt. is_teachback_exempt asks "should this owner
        #     be dispatched via a Task A + Task B pair?" — the question Q5's
        #     population asks. is_self_complete_exempt asks a DIFFERENT
        #     question ("may this owner self-complete?"), and the two policies
        #     are forbidden from being recoupled; see the frozenset comments in
        #     shared/intentional_wait.py.
        if not spawned and is_teachback_exempt(owner, member_team):
            return ""
        #     A blocker or algedonic task is no work at all, with or without
        #     completion_type, which is_self_complete_exempt also needs. Both
        #     are the ordering gate's exemptions, asked with the owner of this
        #     write. The auditor's task has no such type and stays in.
        if is_signal_task(task.get("metadata")) or is_self_complete_exempt(
            {**task, "owner": owner}, member_team
        ):
            return ""
        # (7) O_EXCL dedup claim on (team, task_id).
        claim = _claim_dispatch_site(team_name, task_id)
        if claim is None:
            return ""
        # (8) We OWN the marker from here, so ANY failure below must roll it
        #     back — otherwise the claim is poisoned and this task's site is
        #     suppressed forever with no journal entry to show for it.
        try:
            fields: dict = {"task_id": str(task_id), "team": team_name}
            variety = _dispatch_site_variety(tool_input, task)
            if variety:
                fields["variety"] = variety
            written = append_event_checked(
                make_event("dispatch_site", **fields),
                "dispatch_site",
                str(task_id),
            )
        except Exception:
            written = False
        if not written:
            _dispatch_site_unclaim(team_name, task_id, claim)
            return ""
        mark_done(claim)
        # (9) The recorded site's stamp. The marker makes this once per task.
        if _is_non_lead_frame(input_data):
            return ""
        return _recorded_stamp_problem(tool_input, task)
    except Exception:
        # Hermetic: a journal-emit failure must never break the gate's
        # advisory evaluation or its exit-0 contract.
        return ""


def _recorded_stamp_problem(tool_input: dict, task: dict) -> str:
    """What is wrong with the stamp a recorded dispatch holds after this write;
    "" when it is valid."""
    stamp = variety_stamp_as_of_write(tool_input, task)
    schema_problem = _validate_variety_schema(stamp)
    if schema_problem is None:
        return ""
    if stamp and schema_problem != _NO_RESOLVABLE_TOTAL:
        return f"its metadata.variety stamp is not valid: {schema_problem}"
    metadata: dict = {}
    for source in (task.get("metadata"), tool_input.get("metadata")):
        if isinstance(source, dict):
            metadata.update(source)
    if not stamp and metadata.get("variety") not in (None, {}):
        return "its metadata.variety is not an object"
    if resolve_variety_total({}, metadata) is not None:
        return (
            "its total is only in metadata.variety_score, which the wiring gate "
            "accepts and the dispatch record does not read"
        )
    if stamp:
        return "its metadata.variety stamp resolves to no total"
    return "it carries no metadata.variety stamp"


# Bounds of the one message a spawn can give for all of a name's tasks.
_ADVISORY_SUBJECT_CHARS = 60
_ADVISORY_TASKS_MAX = 20


def _recorded_dispatch_advisory(
    owner: str, problems: list[tuple[str, object, str]]
) -> list[tuple[str, str]]:
    """The one advisory for this event's recorded dispatches, given their
    (task id, subject, problem); empty when there is nothing to say.

    It is silent in the ordering gate's shadow mode. In warn that gate can have
    reported the same write; this hook cannot know whether it did, because the
    owner may have joined between the two hooks, so it reports as well.
    """
    if not problems:
        return []
    import handoff_ordering_gate as ordering_gate

    if ordering_gate.DISPATCH_VARIETY_MODE == "shadow":
        return []
    by_problem: dict[str, list[str]] = {}
    for task_id, raw_subject, problem in problems[:_ADVISORY_TASKS_MAX]:
        subject = str(raw_subject)
        if len(subject) > _ADVISORY_SUBJECT_CHARS:
            subject = subject[:_ADVISORY_SUBJECT_CHARS] + "..."
        by_problem.setdefault(problem, []).append(f"Task {task_id} ({subject!r})")
    listed = "; ".join(f"{', '.join(tasks)}: {p}" for p, tasks in by_problem.items())
    unlisted = len(problems) - _ADVISORY_TASKS_MAX
    if unlisted > 0:
        listed += f"; and {unlisted} more"
    return [(
        "variety_missing_on_recorded_dispatch",
        f"PACT task_lifecycle_gate: dispatched to {owner!r} without a valid "
        f"variety stamp. {listed}. Write the whole metadata.variety block of "
        "each in one TaskUpdate: novelty, scope, uncertainty and risk (1-4), a "
        "rationale for each, and total (4-16). The dispatch is recorded and "
        "nothing is blocked. A stamp written now still counts.",
    )]


def _dispatch_store(input_data: dict) -> str:
    """The name of the task store whose dispatches are recorded, or "".

    ``resolve_task_dir`` gives no answer when a resumed session has both its
    old and its new team's store. Here, and only here, the team whose config
    names this session then decides; without such a config nothing is recorded.
    It has to be the team get_team_name() gives: that one stays "" for a context
    without a team, and no team may be guessed there.
    """
    store = resolve_task_dir()
    if store is not None:
        return store.name
    team = pact_context.identity_matched_team(input_data.get("session_id", ""))
    if team != pact_context.get_team_name():
        return ""
    folder = task_dir_for(team)
    return team if folder is not None and folder.is_dir() else ""


def _record_written_dispatch(
    input_data: dict, team_name: str, task_id: str, tool_input: dict, task: dict
) -> list[tuple[str, str]]:
    """Record the dispatch a TaskUpdate witnesses, by its owner or by its claim.
    Returns its missing-stamp advisory. A task that is not in the store is no
    dispatch: its row would claim the id for a later task. Nor is a failed write:
    its response is an error text or says ``success: false``. Hermetic: never raises.
    """
    try:
        response = input_data.get("tool_response")
        if isinstance(response, str) or (
            isinstance(response, dict) and response.get("success") is False
        ):
            return []
        if not team_name:
            team_name = _dispatch_store(input_data)
            if not team_name:
                return []
            task = read_task_json(task_id, team_name, base_fallback=False)
        if not task:
            return []
        if tool_input.get("status") == "in_progress" and "owner" not in tool_input:
            tool_input = {**tool_input, "owner": task.get("owner")}
        problem = _emit_dispatch_site(input_data, team_name, task_id, tool_input, task)
        return _recorded_dispatch_advisory(
            tool_input.get("owner", ""),
            [(task_id, task.get("subject") or "", problem)] if problem else [],
        )
    except Exception:  # noqa: BLE001 — best-effort; the write already happened
        return []


def _record_spawned_dispatches(input_data: dict) -> list[tuple[str, str]]:
    """Record the dispatches a specialist spawn completes: every live work task
    the spawned name already owns. Returns one missing-stamp advisory for all.

    Name and type come from the ``Agent`` call, not from the team config, so
    this does not depend on the new member being listed yet. A ``tool_response``
    that is a string is the error text of a failed call. The role is read from
    ``agent_type`` alone: ``agent_id`` is absent on some teammate frames (see
    shared/HOOK_STDIN_DISCRIMINATORS.md).

    Hermetic: never raises.
    """
    try:
        tool_input = input_data.get("tool_input")
        if not isinstance(tool_input, dict):
            return []
        name = tool_input.get("name")
        if not isinstance(name, str) or not name:
            return []
        subagent_type = tool_input.get("subagent_type")
        if not is_dispatchable_specialist_type(subagent_type):
            return []
        if pact_context.strip_pact_namespace(subagent_type) in TEACHBACK_EXEMPT_AGENT_TYPES:
            return []
        if isinstance(input_data.get("tool_response"), str):
            return []
        if _is_non_lead_frame(input_data) or not pact_context.is_canonical_journal_frame(
            input_data
        ):
            return []
        store = _dispatch_store(input_data)
        if not store:
            return []
        problems: list[tuple[str, object, str]] = []
        for task in iter_team_task_jsons(store):
            if task.get("owner") == name and _live(task):
                task_id = _norm_id(task.get("id"))
                problem = _emit_dispatch_site(
                    input_data, store, task_id, {"owner": name}, task, spawned=True,
                )
                if problem:
                    problems.append((task_id, task.get("subject") or "", problem))
        return _recorded_dispatch_advisory(name, problems)
    except Exception:  # noqa: BLE001 — best-effort; the spawn already happened
        return []


def _read_task_without_context(task_id: object, input_data: dict) -> dict:
    """The completed task for a lead's no-context completion: read from the
    store of the team whose config.json leadSessionId is the stdin
    session_id, else from the store named by the session_id; {} when neither
    holds it or the session_id is blank.

    With no persisted context, resolve_task_dir has no candidates and the real
    PostToolUse(TaskUpdate) response carries no task, so the lead-side
    deferral could never see the owner or the HANDOFF. It feeds only the
    deferral line and the failure-log entry. read_task_json reads the named
    store only (folded name first, then as given), so no store path is
    compared."""
    session_id = input_data.get("session_id")
    if not isinstance(session_id, str) or not session_id.strip():
        return {}
    return read_task_json(
        str(task_id), pact_context.identity_matched_team(session_id), base_fallback=False
    ) or read_task_json(str(task_id), session_id, base_fallback=False)


def _completion_task(task_id: str, team_name: str, tool_response: object) -> dict:
    """The task a TaskUpdate(status=completed) completed: tool_response.task
    when it carries dict metadata, else the file in the named store, which
    REPLACES the whole response task (subject, owner and metadata); the
    response task is kept when that read misses. Named store only: a
    bare-base file is not this store's task and must never be journaled under
    this store's `team`."""
    task = tool_response.get("task") if isinstance(tool_response, dict) else None
    if not isinstance(task, dict) or not isinstance(task.get("metadata"), dict):
        disk_task = (
            read_task_json(task_id, team_name, base_fallback=False)
            if team_name else {}
        )
        if disk_task or not isinstance(task, dict):
            task = disk_task
    return task


def _emit_completion_handoff(
    input_data: dict, team_name: str, task_id: str, task: dict
) -> None:
    """The lead-side agent_handoff emit for a completed task. The caller has
    checked is_canonical_journal_frame. With no session journal in an is_lead
    frame and a task without dict metadata, the task is read from the store
    stdin names (_read_task_without_context); that read feeds only this emit,
    whose eligibility checks still decide."""
    owner = task.get("owner") or ""
    if not isinstance(owner, str):
        owner = ""
    subject = task.get("subject") or ""
    raw_metadata = task.get("metadata")
    metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
    if (
        not isinstance(raw_metadata, dict)
        and not get_journal_path()
        and pact_context.is_lead(input_data)
    ):
        found = _read_task_without_context(task_id, input_data)
        found_owner = found.get("owner")
        owner = found_owner if isinstance(found_owner, str) else ""
        found_subject = found.get("subject")
        subject = found_subject if isinstance(found_subject, str) else ""
        found_metadata = found.get("metadata")
        metadata = found_metadata if isinstance(found_metadata, dict) else {}
    _emit_lead_side_agent_handoff(
        team_name, task_id, owner, subject, metadata, input_data=input_data,
    )


def _emit_completion_handoff_after_failure(
    input_data: dict, decision: dict | None = None
) -> None:
    """main()'s exception path. A rule that raises before the completion block
    would otherwise skip the lead-side emit, which is the only writer of an
    owned task's row for an in-process teammate frame (the emitter steps aside
    there). Re-derive the completion and emit. Skip when the completion block
    already ran the emit in this fire (decision["completion_emitted"]): a
    second run writes no row, but on a fire with no session context it would
    print a second deferral line. Never raises."""
    try:
        if decision and decision.get("completion_emitted"):
            return
        tool_input = input_data.get("tool_input")
        if (
            input_data.get("tool_name") != "TaskUpdate"
            or not isinstance(tool_input, dict)
            or tool_input.get("status") != "completed"
        ):
            return
        incoming = tool_input.get("metadata")
        if isinstance(incoming, dict) and incoming.get("gate_writeback") is True:
            return
        if not pact_context.is_canonical_journal_frame(input_data):
            return
        resolved_task_dir = resolve_task_dir()
        team_name = resolved_task_dir.name if resolved_task_dir else ""
        task_id = _norm_id(tool_input.get("taskId"))
        task = _completion_task(
            task_id, team_name, extract_tool_response(input_data)
        )
        _emit_completion_handoff(input_data, team_name, task_id, task)
    except Exception:
        pass


def _emit_lead_side_agent_handoff(
    team_name: str,
    task_id: str,
    owner: str,
    subject: str,
    task_metadata: dict,
    input_data: dict | None = None,
) -> None:
    """Fix A (#869): emit a single agent_handoff event at the lead's
    acceptance-commit — the lead's TaskUpdate(status="completed") on a work
    task carrying a populated metadata.handoff.

    WHY HERE (the b2 emit point): agent_handoff is TaskCompleted-keyed; a
    stage-ready task completes mid-turn, so it is already "completed" at the
    lead's Stop-sweep and swept over → the TaskCompleted-keyed
    agent_handoff_emitter (b1) never fires for it. The lead's process has a
    populated context, so append_event writes the canonical journal via
    get_session_dir() with no resolver.

    EMIT-ELIGIBILITY MIRRORS agent_handoff_emitter (b1) — that hook is the
    CANONICAL source for the emit-shape (owner non-empty, not a teachback
    task, not a signal task, handoff present). The divergence-critical atoms
    (is_signal_task, occupant_hash, already_emitted) are SHARED via
    shared.agent_handoff_marker so the two paths cannot drift on signal-task
    exclusion or the dedup key (#887 class). The b2-specific frame gate
    (is_canonical_journal_frame) is applied by the caller. Eligibility keys on
    handoff PRESENCE
    (owner / not-teachback / not-signal / handoff-present), never on an
    owner-name prefix — bare owner names are the convention, so a `pact-`
    prefix gate would no-op. (A now-retired completion-time branch above once
    carried such a prefix gate; it was permanently dormant and was removed.)

    Shares the marker with b1: if a mid-turn TaskUpdate ALSO dispatches
    TaskCompleted (R2 — open until the real-tmux smoke), b1 and b2
    test-and-set the SAME marker and dedup to one event for each distinct
    handoff content. The key composes the occupant term with a content term
    (handoff_content_key), so a post-completion REVISION emits again rather
    than being suppressed. If the two paths ever observe DIFFERENT handoff
    mappings for one task, that gives TWO events rather than zero, which is
    the chosen direction: a duplicate resolves by latest timestamp and a
    suppression does not resolve at all.

    No persisted session context: the same deferral as the emitter's, taken
    only by a completion that passes the emit-eligibility checks (so it would
    have written a row) in a frame where pact_context.is_lead(input_data)
    holds. It writes no journal row, claims no marker, prints one
    `PACT handoff emit deferred:` stderr line with source=task_lifecycle_gate
    and frame=lead, and appends the one handoff_emit_deferred failure-log
    entry for that completion, carrying input_data's cwd (the emitter writes
    none). Any other frame without a journal, and a fire whose stdin has no
    non-blank session_id, returns silently.

    Best-effort: fail-open on any error (matches append_event's policy and
    this hook's livelock-safe exit-0 posture; never raises to the caller).
    """
    try:
        # #1165 parity: sanitize task_id at intake, mirroring b1's intake
        # pattern (agent_handoff_emitter sanitizes before its filesystem
        # sinks). Covers BOTH b2 call sites (acceptance-commit + the
        # write-after-completion backstop route through this function).
        # Without this, a pathological task_id yields a b1/b2 divergence:
        # the emitted event's task_id form differs from b1's (breaking the
        # reader's cross-family join) and the O_EXCL marker key can split
        # (b1 claims the sanitized form, b2 the raw form → dedup miss →
        # double emit). The marker resolver's own internal sanitization is
        # retained — this intake pass is what aligns the EVENT field.
        raw_task_id = task_id  # deferral_line derives the same form itself
        task_id = journal_task_id(task_id)
        # Emit-eligibility (mirrors b1). owner-empty / teachback / signal-task
        # / handoff-absent all suppress, same as the emitter's bypass gates.
        # #917 R2 (validate-before-claim): also reject a WHITESPACE-only owner —
        # it passes a bare falsy check but FAILS the journal's non-empty-str
        # `agent` schema, so it would claim the O_EXCL marker then fail
        # append_event (claim-without-write poison). Mirrors b1's owner guard.
        if not owner or not owner.strip() or _is_teachback_subject(subject):
            return
        if is_signal_task(task_metadata):
            return
        # M1: handoff must be a dict (the journal schema requires it). A
        # truthy-but-non-dict handoff (str/list) would pass a bare presence
        # check, claim the O_EXCL marker, then FAIL append_event's schema
        # validation — an orphaned/poisoned marker. isinstance makes a
        # malformed handoff DEFER (claim nothing). Mirrors b1's gate.
        handoff = task_metadata.get("handoff")
        if not isinstance(handoff, dict) or not handoff:
            return
        # Twin of the emitter's no-context deferral. get_journal_path() == ""
        # MEANS "no session context" (it is "" exactly when get_session_dir()
        # is, and it is the name existing harnesses patch to model a writable
        # process). Report and log only from an is_lead frame, checked here
        # rather than assumed: a context that names a team but has no
        # project_dir passes the canonical-frame gate in a non-lead frame
        # and also has no journal.
        # This is also the #917 marker-claim precondition: it runs before
        # handoff_already_emitted, so a fire with no journal never claims the
        # O_EXCL marker. A journal that resolves but fails to write is handled by
        # the compensating unclaim after append_event. Do not add a second
        # get_journal_path() check before the claim: the context is cached per
        # process, so it would test the same value and could never fire.
        # It runs AFTER the eligibility checks above, so only a completion
        # that would have written a row defers and logs.
        # F3 twin: agent_handoff_emitter.main.
        if not get_journal_path():
            frame_data = input_data if isinstance(input_data, dict) else {}
            session_id = frame_data.get("session_id")
            # No session_id: no dedupe key, so each fire would add an entry.
            if not pact_context.is_lead(frame_data) or not (
                isinstance(session_id, str) and session_id.strip()
            ):
                return
            try:
                print(
                    deferral_line("task_lifecycle_gate", FRAME_LEAD, raw_task_id),
                    file=sys.stderr,
                )
            except Exception:
                pass
            note_deferral(
                "task_lifecycle_gate",
                FRAME_LEAD,
                raw_task_id,
                frame_data.get("cwd"),
                session_id,
            )
            return
        # #917 R2 (validate-before-claim): THE SUBSTITUTION IS THE SHARED
        # HELPER, not a local copy. It is STRICT — any value that is not a
        # non-empty stripped STRING becomes the sentinel — so a non-str
        # subject can no longer raise here (the old `subject.strip()` did, and
        # this function's fail-open handler turned that into a silent
        # no-emit). The TaskCompleted emit and the harvest's disk identity
        # call the same helper, so the three cannot drift.
        # _is_teachback_subject above already ran on the original subject (a
        # blank subject is not a teachback), so substituting here does not
        # change the teachback gate.
        subject = emit_side_subject(subject)
        # The CONTENT term is hashed from the SAME `handoff` mapping passed
        # to make_event below, and never from a re-read of disk. b2 receives
        # its mapping from the caller, so hashing the value about to be
        # written is what keeps this key aligned with b1's for one content.
        occupant = occupant_hash(owner, subject)
        content_key = handoff_content_key(handoff)
        if handoff_already_emitted(team_name, task_id, occupant, content_key):
            return
        # #917 R1 (compensating-unclaim): we OWN the marker here (already_emitted
        # returned False = fresh O_EXCL claim). Roll the claim back if the write
        # returns False (schema rejection / unwritable dir — the paths the
        # no-context deferral does not cover) OR raises, so a later writable
        # fire can re-emit instead of being permanently suppressed by the
        # poisoned marker. Best-effort + fail-safe (worst case reverts to
        # today's behavior). F3 twin of agent_handoff_emitter.main.
        # `team` is the RESOLVED task-store name this emit read its task from
        # (the `team_name` parameter, derived by the same resolver as b1). It
        # is OMITTED entirely when the resolver fails closed: a registered
        # optional `str` rejects a present empty value, append_event then
        # returns False, and the compensating unclaim turns that into a LOST
        # event rather than a missing attribution. Twin shape: the b1 emit in
        # agent_handoff_emitter.main.
        fields = {
            "agent": owner,
            "task_id": task_id,
            "task_subject": subject,
            "handoff": handoff,
        }
        if isinstance(team_name, str) and team_name.strip():
            fields["team"] = team_name
        try:
            written = append_event(make_event("agent_handoff", **fields))
        except Exception:
            written = False
        if not written:
            handoff_unclaim(team_name, task_id, occupant, content_key)
    except Exception:
        # Fail-open: a journal-emit failure must never break the gate's
        # advisory evaluation or its exit-0 contract.
        pass


def _emit_per_write_snapshot(
    team_name: str,
    task_id: str,
    delta: dict,
    task: dict | None = None,
) -> None:
    """Per-write mirror emit — hermetic; never raises; READ-ONLY on every
    input (new dicts only: the overlay comprehension builds a fresh
    mapping; neither ``delta``, ``task``, nor ``task['metadata']`` is
    written). ``task=None`` → one read_task_json; the TaskUpdate leg passes
    its already-read task_a (zero marginal disk cost).

    Shared by the TaskCreate and TaskUpdate per-write legs. Degenerate
    inputs are the substrate's job (sentinel subject, owner normalize,
    empty-payload no-emit); ``task_id`` sanitization also happens inside
    ``emit_task_metadata_snapshot()``'s content-key-claim path — no new
    sanitizer here. A missing/drained task file (``task == {}``) degrades
    to a delta-only payload — correct: mirror what the write shows us. A
    None-valued delta key is the platform DELETE op; the overlay drops it
    so the emit mirrors the post-delete disk state (deduping if unchanged).
    """
    try:
        if task is None:
            # Named store only: a bare-base file is not this store's task and
            # must never be journaled under this store's `team`.
            task = (
                read_task_json(task_id, team_name, base_fallback=False)
                if team_name else {}
            )
        if not isinstance(task, dict):
            task = {}
        disk_md = (
            task.get("metadata")
            if isinstance(task.get("metadata"), dict)
            else {}
        )
        emit_task_metadata_snapshot(
            team_name,
            task_id,
            task.get("subject") or "",
            task.get("owner"),
            {**disk_md, **{k: v for k, v in delta.items() if v is not None}},
        )
    except Exception:
        # Exit-0 advisory contract: a mirror failure must never block or
        # annotate the hooked tool call.
        pass


def _created_task_id(tool_response: object, tool_input: dict) -> str:
    """Id of the task a TaskCreate just made: tool_response.task.id
    (canonical — the id does not exist in tool_input), falling back to a
    harness-echoed tool_input.taskId. "" when unresolvable.

    Extracted from the dispatch_variety emit block (behavior-identical) so
    the per-write TaskCreate leg and the dispatch_variety emit resolve the
    id through ONE expression of the create-result post-state shape.
    """
    created_task = (
        tool_response.get("task") if isinstance(tool_response, dict) else None
    )
    new_task_id = ""
    if isinstance(created_task, dict):
        new_task_id = str(created_task.get("id") or "")
    if not new_task_id:
        new_task_id = str(tool_input.get("taskId") or "")
    return new_task_id


# ─── core evaluation ─────────────────────────────────────────────────────────


def _validate_variety_acknowledgment(ack: object) -> str | None:
    """Compatibility wrapper for the shared five-field schema validator."""
    return validate_variety_acknowledgment(ack)


def _validate_teachback_submit_schema(teachback: object) -> str | None:
    """Compatibility wrapper; the variety band remains a separate check."""
    return validate_teachback_submit(teachback)


def _validate_variety_schema(
    variety: object, metadata: object = None
) -> str | None:
    """Return None if metadata.variety is well-formed per D11, or a short
    reason string. Pure function; never raises.

    Validates the four per-dimension rationale fields (presence +
    non-empty string) AND that the stamp carries a resolvable variety
    total. The total check consults the same shared resolver the
    read-time band resolver uses (resolve_variety_total) — this is the
    cross-rule consistency property: any variety shape that passes
    write-time validation MUST resolve at read-time. Dimension score
    range checks (1-4) are the orchestrator's authority; this hook is
    defense-in-depth for the cargo-cult-prevention property D11 codifies.

    The optional `metadata` argument is forwarded to the resolver so the
    non-canonical top-level `variety_score` sibling is reachable. Callers
    that only have the variety dict may omit it (the resolver simply skips
    that candidate). Rationale problems are checked first (cheap dict +
    string checks), then the total (one resolver call); the first problem
    found is returned, preserving the single-string-return contract.
    """
    if not isinstance(variety, dict):
        return f"must be object, got {type(variety).__name__}"
    missing = [
        r for r in _VARIETY_REQUIRED_RATIONALES if r not in variety
    ]
    if missing:
        return (
            f"missing required per-dimension rationales: "
            f"{', '.join(missing)}"
        )
    empty = [
        r for r in _VARIETY_REQUIRED_RATIONALES
        if not isinstance(variety.get(r), str) or not variety[r].strip()
    ]
    if empty:
        return (
            f"per-dimension rationales empty/non-string: "
            f"{', '.join(empty)}"
        )
    if resolve_variety_total(variety, metadata) is None:
        return _NO_RESOLVABLE_TOTAL
    return None


def _band_from_total(total: int) -> str:
    """Map a resolved variety total to a reasoning_reconstruction band
    string ("required" / "recommended" / "skipped"). Shared by the direct
    Task-B resolution path and the C2 parent-inheritance fallback so both
    apply the identical threshold logic (one band-cut SSOT)."""
    if total >= TEACHBACK_REASONING_RECONSTRUCTION_REQUIRED_MIN:
        return "required"
    if total >= TEACHBACK_RECOMMENDED_BAND_MIN:
        return "recommended"
    return "skipped"


def _inherit_band_from_parent(task_b: dict, team_name: str) -> str | None:
    """#891 Opt2 parent-inheritance fallback: when Task B carries no
    resolvable variety, inherit the band from its PARENT task's variety
    total. Returns a band string when the parent resolves, else None
    (caller treats None as "unresolvable" — the preserved floor).

    Modular/separable: this is the entire Opt2 surface. Deleting this
    function + its two call sites reverts to Opt1-alone behavior.

    Parent resolution + guardrail (don't inherit a WRONG parent's band —
    a wrong inherit mis-resolves the band, the exact bug being fixed):
      - Task B blocks the parent (Plan/feature/umbrella) task. The parent
        pointer is task_b.blocks[0], but only when blocks is UNAMBIGUOUS:
        a singleton list. Empty, multi-entry, or non-list blocks → fail
        open (None) rather than guess among candidates.
      - The parent must itself carry a resolvable variety total (via the
        shared resolve_variety_total, reused unchanged). A non-parent task
        (phase / teachback gate) does not carry variety, so a mis-pointed
        blocks[0] fails open here rather than inheriting a wrong band. This
        is the structural "looks like a Plan/feature task" guardrail: the
        defining property of an inheritable parent is that it is stamped.
    """
    blocks = task_b.get("blocks")
    # Singleton-only: >1 entry is ambiguous (which is the parent?); 0/None
    # has no parent pointer. Either way fail open.
    if not isinstance(blocks, list) or len(blocks) != 1:
        return None
    parent_id = blocks[0]
    if not isinstance(parent_id, str) or not parent_id:
        return None
    parent = read_task_json(parent_id, team_name)
    if not parent:
        return None
    parent_metadata = parent.get("metadata")
    if not isinstance(parent_metadata, dict):
        return None
    parent_variety = parent_metadata.get("variety")
    if not isinstance(parent_variety, dict):
        return None
    parent_total = resolve_variety_total(parent_variety, parent_metadata)
    if parent_total is None:
        return None
    return _band_from_total(parent_total)


def _resolve_required_band_via_blocks(
    task_a: dict, team_name: str
) -> str:
    """Resolve the REQUIRED band for reasoning_reconstruction from Task A
    via blocks traversal to Task B.

    Returns one of:
      - "required": resolved total >= TEACHBACK_REASONING_RECONSTRUCTION_REQUIRED_MIN
      - "recommended": TEACHBACK_RECOMMENDED_BAND_MIN <= total < required-min
      - "skipped": total < TEACHBACK_RECOMMENDED_BAND_MIN
      - "unresolvable": blocks link missing, Task B file missing, or
        variety absent/malformed/untotaled on Task B AND the parent
        inheritance fallback also failed (fail-open: caller emits a separate
        band_unresolvable advisory documenting the gap)

    The total is resolved via the shared resolve_variety_total helper, so a
    non-canonical stamp (score / top-level variety_score / dimension-sum)
    resolves rather than reading as "unresolvable" — the same resolver the
    write-time validator consults (the cross-rule consistency property).

    #891 Opt2: when Task B has no resolvable variety, the band is inherited
    from the parent (Plan/feature/umbrella) task before returning
    "unresolvable" — see _inherit_band_from_parent. This keeps an unstamped
    Task B's band resolvable (consultations are frequently 11-13) instead of
    silently mis-resolving as "skipped".
    """
    blocks = task_a.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        return "unresolvable"
    # Convention: Task A blocks Task B (the work task). The first blocked
    # ID is the canonical work-task pointer in the Teachback-Gated Dispatch
    # shape — multi-block teachback tasks are not in current convention.
    task_b_id = blocks[0]
    if not isinstance(task_b_id, str) or not task_b_id:
        return "unresolvable"
    if not team_name:
        return "unresolvable"
    task_b = read_task_json(task_b_id, team_name)
    if not task_b:
        return "unresolvable"
    metadata = task_b.get("metadata")
    # Opt2 broadened the inherit trigger: a metadata-not-dict OR variety-not-dict
    # Task B (not only an absent variety) now resolves total=None and flows to
    # the parent-inherit fallback below, rather than returning "unresolvable"
    # immediately as the pre-Opt2 code did. The floor is preserved (an
    # unresolvable parent still yields "unresolvable").
    variety = metadata.get("variety") if isinstance(metadata, dict) else None
    total = (
        resolve_variety_total(variety, metadata)
        if isinstance(variety, dict)
        else None
    )
    if total is None:
        # Task B variety absent/malformed/untotaled → try parent inheritance
        # (Opt2) before conceding "unresolvable". Floor preserved: a parent
        # that also fails to resolve returns None → "unresolvable".
        return _inherit_band_from_parent(task_b, team_name) or "unresolvable"
    return _band_from_total(total)


def _wait_arm_advisory(
    shape: str, team_name: str, task_id: str, predicate: str
) -> tuple[str, str]:
    """The (rule, message) advisory supplying the ready-to-run arm command
    for one teammate-deliverable wait, built by shared/wait_target.py's
    arm_command (the one builder every emitter uses). The deadline is a
    sane default the lead edits when the expected wait differs. ADVISORY
    ONLY: this gate never spawns the watcher; the lead launches it as a
    background task the harness tracks, because a hook-spawned process is
    not harness-tracked and its completion would reach nothing idle."""
    command = arm_command(team_name, task_id, predicate, 1800)
    message = (
        f"PACT task_lifecycle_gate: {shape} — you are about to wait on a "
        "teammate deliverable. Arm the structural wait BEFORE you end this "
        "turn, normally as one background task the harness tracks: one "
        "`Bash` call with `run_in_background: true`. "
        "On a lead `REPL`-plus-`Poll`-only surface, do not launch "
        "`pact_wait`: read the raw task first and process an "
        "already-present predicate without creating a job; otherwise use "
        "the supplied command's finite timeout (seconds, the `--deadline` "
        "unit) as the logical deadline. Success is the teammate's original "
        "`SendMessage` plus the named predicate present in the raw task "
        "JSON. Before any counted `CronCreate` or `CronDelete`, accept or "
        "reject every valid pending teachback. Arm exactly one finite "
        "expiry: use nested `tools.CronList` to find a live job by checking "
        "each job's `prompt` string for the key `PACT-WAIT-EXPIRY "
        "team=<team> task=<id> predicate=<predicate>` (jobs carry `id` and "
        "`prompt`, not a key field). In that key, replace `<team>`, `<id>` "
        "and `<predicate>` with the command's `--team` value, `--task` "
        "value (the same task id as TASK_ID) and `--predicate` value. The "
        "required fire time is the first pinned five-field local-time "
        "minute no earlier than the logical deadline; a `tools.CronCreate` "
        "job uses `recurring: false` and `durable: false` at that minute "
        "with a prompt carrying that key, ISO deadline, raw task location "
        "and expiry procedure. Reuse the matching live job ONLY when its "
        "`nextFireAt` is no later than the required fire time (an earlier "
        "fire is safe because it reschedules; a later fire misses the "
        "logical deadline). If no matching job exists or its `nextFireAt` "
        "is later, record the old matching job's `id` (if any), create the "
        "replacement with nested `tools.CronCreate`, verify the returned "
        "new job `id` and actual `nextFireAt` no later than the required "
        "fire time, and only then call nested `tools.CronDelete` on the "
        "recorded old job `id` and never on the new job `id`, leaving "
        "exactly one live expiry for that key. Scheduling failure (no "
        "returned new job `id` or unverified `nextFireAt`) is a blocker, "
        "never a reason for `Monitor`, `ToolSearch`, awaited `REPL`, "
        "`Promise.all`, `RemoteTrigger` or `Poll`. End the turn "
        "immediately. On the original message, re-read the raw task: if the "
        "deliverable predicate is absent, leave its expiry job armed, never "
        "delete it, and end the turn with no further tool calls; if "
        "present, process it and only then call nested `tools.CronDelete` "
        "for the recorded job id once completion decisions permit (safe if "
        "the one-shot job already auto-deleted), leaving every other job "
        "armed. At `schedule_wakeup`, re-read the raw task: before the ISO "
        "deadline, reschedule the remaining interval without reporting "
        "EXPIRED; at or after it, predicate present is late success and "
        "absent is EXPIRED. A message, cron fire or successful `CronDelete` "
        "alone is never delivery evidence."
        " Use this command for direct `Bash`:\n"
        f"{command}\n"
        "For that direct-`Bash` watcher, its completion notification "
        "re-invokes you only after you end this turn with no further tool "
        "calls; do not call `Poll` while the background watcher is pending: "
        "exit 0 deliverable landed, 3 deadline expired with it absent, 4 "
        "could not watch at all, 5 DUPLICATE. An already-delivered target "
        "exits 0 immediately, even while another watcher holds it. A second "
        "arm while a watcher for the target is live exits 5 with DUPLICATE, "
        "its covered revision and, when readable, the holder's pid: if you "
        "armed that watcher, do not retry, its exit notifies you; if you "
        "did not, run the command that line ends with as one tracked "
        "background task and re-arm when it completes; when the line names "
        "no command, follow its own instruction. An absent HANDOFF exits 4 "
        "on the second read when a blocker is open or its record is "
        "unreadable. For a direct-`Bash` wait when the user may be away, also "
        "schedule a recurring `CronCreate` check keyed on the deliverable, "
        "not on whether a message arrived, and delete it when the wait "
        "resolves."
    )
    return "wait_arm_supply", message


def _wait_arm_withheld_advisory(task_id: str, blocker_ids: list) -> tuple[str, str]:
    """The (rule, message) advisory saying why no arm command was supplied
    for a task this write would otherwise have made ready: blockers whose
    records cannot be read, so whether the task can start is unknown."""
    return "wait_arm_withheld_unreadable_blockers", (
        f"PACT task_lifecycle_gate: no wait-watcher arm command is supplied "
        f"for Task {task_id}: its blocker record(s) {', '.join(blocker_ids)} "
        "could not be read: the file exists but is unreadable or not a task "
        "object, so whether the task can start is unknown. Fix or read those "
        "records; once each is completed, arm the watcher for this task "
        "yourself before you wait on it."
    )


def _wait_arm_self_blocked_advisory(task_id: str) -> tuple[str, str]:
    """The (rule, message) advisory saying why no arm command was supplied
    for a task this write would otherwise have made ready: it lists itself
    in blockedBy, so no other task's completion can make it ready."""
    return "wait_arm_withheld_self_blocker", (
        f"PACT task_lifecycle_gate: no wait-watcher arm command is supplied "
        f"for Task {task_id}: it lists itself in blockedBy, which no other "
        "task's completion clears and TaskUpdate cannot remove, so it can "
        "never become ready. Create a replacement task with the correct "
        "blockers and delete this one; the replacement is armed like any "
        "other task."
    )


def _wait_arm_open_blockers_advisory(task_id: str, blocker_ids: list) -> tuple[str, str]:
    """The (rule, message) advisory saying why a rejection supplied no arm
    command: the task's HANDOFF is absent until revised and blockers still
    hold the task, so a watcher armed now would exit as blocked."""
    return "wait_arm_withheld_open_blockers", (
        f"PACT task_lifecycle_gate: no wait-watcher arm command is supplied "
        f"for Task {task_id}: its HANDOFF was rejected and blocker task(s) "
        f"{', '.join(blocker_ids)} are open or could not be read, so a watcher "
        "armed now would exit as blocked. An arm command is supplied when the "
        "last of them completes; if you delete one instead, arm the watcher "
        "for this task yourself once none is open."
    )


def _is_non_lead_frame(input_data: dict) -> bool:
    """True iff this frame's agent_type positively names a NON-lead actor —
    a teammate (in-process or separate-process) or an Agent-tool subagent.
    The wait-arm advisories are lead-shaped, so such frames are suppressed.

    The INVERSE of a lead test on purpose: ``pact_context.is_lead`` returns
    False for a lead launched with no --agent flag, and gating the supply on
    it would re-darken the advisory for exactly the plain-lead launch class.
    Suppression instead keys on the only field that positively identifies a
    non-lead actor: an agent_type that is present and is not a lead
    spelling (the same shape wait_filler_gate.is_teammate_frame tests).
    Pure; never raises on a dict."""
    agent_type = (
        input_data.get("agent_type") if isinstance(input_data, dict) else None
    )
    return (
        isinstance(agent_type, str)
        and bool(agent_type)
        and agent_type not in pact_context.LEAD_AGENT_TYPES
    )


def _norm_ids(*sources: object) -> list:
    """The normalised, de-duplicated ids named by each list in sources, in
    order. Non-list sources and entries that name no task are dropped
    before de-duplication."""
    ids: list = []
    for source in sources:
        if isinstance(source, list):
            ids.extend(i for i in (_norm_id(v) for v in source) if i)
    return list(dict.fromkeys(ids))


def _live(record: dict) -> bool:
    return record.get("status") in ("pending", "in_progress")


def _open_blockers(
    task: dict,
    store_team: str,
    added: object = None,
    done: frozenset = frozenset(),
    unreadable: list | None = None,
    task_id: str = "",
    self_blocked: list | None = None,
) -> list:
    """Open or unreadable blockers; either class makes a target unready.

    Blocker records are read from the store directory exactly as named
    (shared.task_utils.open_blocker_ids), never from a case-folded sibling:
    the watcher an arm command starts reads that same directory, so the
    advisory and the watcher agree on what blocks a task.

    `unreadable` (out-parameter): when a list is passed and no blocker is
    confirmed open, the unreadable blocker ids are appended, so the caller
    can say why it supplied no arm command.

    `self_blocked` (out-parameter): when a list is passed and `task_id`
    (the task's own id) is among its open blockers, that id is appended."""
    evaluation = open_blocker_ids(
        task,
        store_team,
        added=added,
        done=done,
    )
    if unreadable is not None and not evaluation.open_ids:
        unreadable.extend(evaluation.unknown_ids)
    own = _norm_id(task_id)
    if self_blocked is not None and own and own in evaluation.open_ids:
        self_blocked.append(own)
    return list(evaluation.open_ids + evaluation.unknown_ids)


def _handoff_ready(
    task_id: str,
    store_team: str,
    done: frozenset = frozenset(),
    added: object = None,
    member_team: str = "",
    unreadable: list | None = None,
    self_blocked: list | None = None,
) -> bool:
    """HANDOFF-READY: the task is live, is not a teachback gate, is owned by
    a specialist who is not the lead or the secretary, and has no open
    blocker. Task records come from the store team; the owner's role comes
    from the membership team's config (they differ in a config-less
    substrate). The blocker check runs last, so `unreadable` receives ids
    only for a task that unreadable blockers alone keep from being ready,
    and `self_blocked` the task's id only when it is otherwise ready."""
    record = read_task_json(task_id, store_team, base_fallback=False)
    owner = record.get("owner")
    member_team = member_team or store_team
    return (
        _live(record)
        and not _is_teachback_subject(record.get("subject") or "")
        and isinstance(owner, str)
        and bool(owner.strip())
        and is_pact_specialist_owner(owner, member_team)
        and not _secretary_owned(owner, member_team)
        and not _open_blockers(
            record, store_team, added, done, unreadable, task_id, self_blocked
        )
    )


def _secretary_owned(owner: str, member_team: str) -> bool:
    """True for a task the secretary owns: its canonical name, or a member
    whose team-config agentType is teachback-exempt (the secretary). The
    lead does not wait on the secretary's bookkeeping, so no arm."""
    return owner.strip() in _SECRETARY_NAMES or is_teachback_exempt(owner, member_team)


def _teachback_ready(
    task_id: str,
    store_team: str,
    member_team: str = "",
    done: frozenset = frozenset(),
    added: object = None,
    claimed: bool = False,
    unreadable: list | None = None,
    self_blocked: list | None = None,
) -> bool:
    """TEACHBACK-READY: a teachback gate handed to its teammate (pending,
    with an owner who is not the secretary), not yet accepted, and with no
    open blocker. With `claimed` (a blocker's completion), a gate the
    teammate already claimed counts too while it carries no
    teachback_submit: the teammate could not start it until now."""
    record = read_task_json(task_id, store_team, base_fallback=False)
    owner = record.get("owner")
    status = record.get("status")
    metadata = record.get("metadata")
    submitted = isinstance(metadata, dict) and bool(metadata.get("teachback_submit"))
    return (
        (status == "pending" or (claimed and status == "in_progress" and not submitted))
        and _is_teachback_subject(record.get("subject") or "")
        and isinstance(owner, str)
        and bool(owner.strip())
        and not _secretary_owned(owner, member_team or store_team)
        and not _open_blockers(
            record, store_team, added, done, unreadable, task_id, self_blocked
        )
    )


def _changed(tool_response: object, field: str) -> bool:
    """False only when the harness reports the fields this write changed
    and `field` is not among them; a write that changed nothing the
    arming predicates read is not an evaluation write. Without that report
    the write counts as a change."""
    if isinstance(tool_response, dict):
        updated = tool_response.get("updatedFields")
        if isinstance(updated, list):
            return field in updated
    return True


_REVISED_DELIVERABLE = {
    "handoff_rejection": "handoff",
    "teachback_rejection": "teachback_submit",
}


def _current_revision(metadata: object) -> int:
    """The teammate's current revision, read by the watcher's own parser
    (shared/wait_target.revision_number) so the advisory and the watcher
    cannot disagree."""
    return revision_number(
        metadata.get("revision_number") if isinstance(metadata, dict) else None
    )


def revision_advisories(input_data: dict, tool_input: dict, store_team: str) -> list:
    """Advisories that keep the watcher's revision check honest.

    A lead write recording a rejection must carry the revision being
    rejected, the teammate's current metadata.revision_number (1 when
    absent); any other number either holds the revised deliverable past its
    arrival or fires the watcher on the rejected original. A teammate write
    that raises metadata.revision_number must carry the revised deliverable
    in the same write; raised alone, a watcher already waiting fires on the
    rejected original still on disk. A teammate write that re-submits the
    deliverable must leave metadata.revision_number above the rejection's;
    otherwise the watcher keeps holding and never sees the revision."""
    out: list = []
    task_id = _norm_id(tool_input.get("taskId"))
    metadata = tool_input.get("metadata")
    if not task_id or not isinstance(metadata, dict):
        return out
    if not _is_non_lead_frame(input_data):
        record = read_task_json(task_id, store_team, base_fallback=False)
        expected = _current_revision(record.get("metadata"))
        for rejection_key in _REVISED_DELIVERABLE:
            rejection = metadata.get(rejection_key)
            if not isinstance(rejection, dict):
                continue
            written = rejection.get("revision_number")
            if written is None and expected == 1:
                continue  # the watcher reads an omitted number as 1
            if written != expected or isinstance(written, bool):
                out.append((
                    "rejection_revision_mismatch",
                    f"PACT task_lifecycle_gate: Task {task_id}'s "
                    f"{rejection_key} carries revision_number={written!r}, "
                    f"but the revision being rejected is {expected} (the "
                    "teammate's current metadata.revision_number, 1 when "
                    "absent). Rewrite the rejection with "
                    f"revision_number={expected}: the deliverable watcher "
                    "holds the rejected deliverable until the teammate's "
                    "revision number exceeds the rejection's, so a wrong "
                    "number fires it early or holds the revision past its "
                    "arrival.",
                ))
        return out
    raises = "revision_number" in metadata
    delivers = any(d in metadata for d in _REVISED_DELIVERABLE.values())
    if not raises and not delivers:
        return out
    record = read_task_json(task_id, store_team, base_fallback=False)
    on_disk = record.get("metadata") if isinstance(record, dict) else None
    on_disk = on_disk if isinstance(on_disk, dict) else {}
    for rejection_key, deliverable in _REVISED_DELIVERABLE.items():
        rejection = on_disk.get(rejection_key)
        if not isinstance(rejection, dict):
            continue
        rejected = revision_number(rejection.get("revision_number"))
        if deliverable in metadata and _current_revision(on_disk) <= rejected:
            out.append((
                "revised_deliverable_without_raised_revision",
                f"PACT task_lifecycle_gate: this write re-submits Task {task_id}'s "
                f"metadata.{deliverable} but metadata.revision_number is "
                f"{_current_revision(on_disk)}, not above the rejected "
                f"revision {rejected}. Raise metadata.revision_number to "
                f"{rejected + 1} in the same TaskUpdate as the revised "
                f"{deliverable}: a watcher waiting on the revision holds "
                "until the number rises past the rejection's, so without it "
                "the revision is never seen.",
            ))
        # Only the number that clears this rejection can be the raise; a
        # post-write frame cannot tell it from a rewrite of that same number,
        # so the text is conditional.
        written = revision_number(metadata.get("revision_number"))
        if raises and deliverable not in metadata and written == rejected + 1:
            out.append((
                "revision_raised_without_deliverable",
                f"PACT task_lifecycle_gate: this write sets Task {task_id}'s "
                f"metadata.revision_number to {written}, one above the "
                f"rejected revision {rejected}, but does not carry the revised "
                f"metadata.{deliverable}. If this write is what raised it, "
                f"re-send the full revised {deliverable} object and the "
                "raised revision_number in ONE TaskUpdate: a watcher waiting "
                "on the revision fires as soon as the number rises, and "
                "would read the rejected original still on disk. If the "
                f"revised {deliverable} was already written with this "
                "number, nothing is needed.",
            ))
    return out


def _newly_completed(tool_response: object) -> bool:
    """False only when the harness's statusChange shows this completion
    did not move the task into completed (it was already completed). A
    missing or malformed statusChange (not a dict, or no "to") counts as a
    completion, so a malformed response never suppresses an arm."""
    if isinstance(tool_response, dict):
        change = tool_response.get("statusChange")
        if isinstance(change, dict) and "to" in change:
            return change.get("to") == "completed" and change.get("from") != "completed"
    return True


def arm_candidates(
    tool_name: str,
    tool_input: dict,
    tool_response: object,
    store_team: str,
    member_team: str = "",
    unreadable: dict | None = None,
    self_blocked: list | None = None,
    rejected_behind_blockers: dict | None = None,
) -> list:
    """The (task_id, predicate, shape) arms this lead write supplies under
    the arming invariant: every task the write could have made ready, whose
    predicate now holds. Evaluated only at the writes that can flip a
    predicate; the caller gates on a lead frame and a resolved store team.

    E1 owner wiring (a TaskUpdate that changes the owner) and E2 a TaskCreate
    with an owner: the task itself, TEACHBACK-READY for a teachback gate,
    else HANDOFF-READY. E3 a completion of X: every task X blocks (from the
    response record, the disk record, and a store scan for blockedBy naming
    X), TEACHBACK-READY or else HANDOFF-READY with X counted as done and its
    HANDOFF not yet present. E4 a rejection in this write's
    metadata: the written task, live only, predicate by rejection kind.
    Adding a blocker (addBlockedBy alone) can only make a task not ready;
    an addBlockedBy carried by an E1 or E2 write counts as open for it
    unless its record is completed or deleted, or has no file at all.
    A repeated arm line is safe: a second watcher from the same session
    exits 5 with DUPLICATE and leaves the first running, and a watcher
    fast-exits when the deliverable is present and holds a rejected one
    until its revision. Both teams come
    from shared/wait_target.wait_identity: tasks are read from store_team,
    owner roles from member_team.

    `unreadable` (out-parameter): when a dict is passed, each task that
    would have been armed but for blockers whose records cannot be read is
    recorded as task_id -> those blocker ids.

    `self_blocked` (out-parameter): when a list is passed, each task that
    would have been armed but lists itself in blockedBy is appended once.

    `rejected_behind_blockers` (out-parameter): when a dict is passed, a task
    whose HANDOFF this write rejects while blockers hold it, and that neither
    reason above explains, is recorded as task_id -> those blocker ids."""
    out: list = []
    member_team = member_team or store_team

    def note_self_blocked(task_id, own):
        if own and self_blocked is not None and task_id not in self_blocked:
            self_blocked.append(task_id)

    def ready(check, task_id, *args, **kwargs):
        ids: list = []
        own: list = []
        result = check(task_id, *args, unreadable=ids, self_blocked=own, **kwargs)
        if ids and unreadable is not None:
            unreadable.setdefault(task_id, ids)
        note_self_blocked(task_id, own)
        return result

    def add(task_id, predicate, shape):
        item = (task_id, predicate, shape)
        if task_id and all(o[:2] != item[:2] for o in out):
            out.append(item)

    if not isinstance(tool_input, dict) or not store_team:
        return out
    response_task = (
        tool_response.get("task") if isinstance(tool_response, dict) else None
    )
    response_task = response_task if isinstance(response_task, dict) else {}

    if tool_name == "TaskCreate":
        task_id = _norm_id(_created_task_id(tool_response, tool_input))
        record = read_task_json(task_id, store_team, base_fallback=False) if task_id else {}
        owner = response_task.get("owner") or record.get("owner") or tool_input.get("owner")
        if task_id and isinstance(owner, str) and owner.strip():
            if ready(
                _teachback_ready, task_id, store_team, member_team,
                added=tool_input.get("addBlockedBy"),
            ):
                add(task_id, "teachback_submit", "teachback gate dispatched")
            elif ready(
                _handoff_ready, task_id, store_team,
                added=tool_input.get("addBlockedBy"), member_team=member_team,
            ):
                add(task_id, "handoff", "work task created")
        return out

    if tool_name != "TaskUpdate":
        return out
    task_id = _norm_id(tool_input.get("taskId"))
    if not task_id:
        return out

    owner = tool_input.get("owner")
    if isinstance(owner, str) and owner.strip() and _changed(tool_response, "owner"):
        if ready(
            _teachback_ready, task_id, store_team, member_team,
            added=tool_input.get("addBlockedBy"),
        ):
            add(task_id, "teachback_submit", "teachback gate dispatched")
        elif ready(
            _handoff_ready, task_id, store_team,
            added=tool_input.get("addBlockedBy"), member_team=member_team,
        ):
            add(task_id, "handoff", "work task wired")

    if tool_input.get("status") == "completed" and _newly_completed(tool_response):
        record = read_task_json(task_id, store_team, base_fallback=False)
        done = frozenset({task_id})
        dependents = _norm_ids(response_task.get("blocks"), record.get("blocks"))
        for other in iter_team_task_jsons(store_team, tasks_base_dir=None):
            if isinstance(other, dict) and task_id in _norm_ids(other.get("blockedBy")):
                dependents = _norm_ids(dependents, [other.get("id")])
        for dependent in dependents:
            if dependent == task_id:
                continue
            if ready(
                _teachback_ready, dependent, store_team, member_team, done,
                claimed=True,
            ):
                add(dependent, "teachback_submit", "blocker completed")
            elif not handoff_present(
                read_task_json(dependent, store_team, base_fallback=False)
            ) and ready(
                _handoff_ready, dependent, store_team, done, member_team=member_team
            ):
                # A HANDOFF written while the task was blocked leaves nothing to watch.
                add(dependent, "handoff", "blocker completed")

    metadata = tool_input.get("metadata")
    if isinstance(metadata, dict):
        for rejection_key, predicate in (
            ("handoff_rejection", "handoff"),
            ("teachback_rejection", "teachback_submit"),
        ):
            if not isinstance(metadata.get(rejection_key), dict):
                continue
            record = read_task_json(task_id, store_team, base_fallback=False)
            if not _live(record):
                continue
            unread: list = []
            own: list = []
            blockers = (
                _open_blockers(
                    record, store_team, unreadable=unread,
                    task_id=task_id, self_blocked=own,
                )
                if predicate == "handoff" and not handoff_present(record)
                else []
            )
            if blockers:
                if unread and unreadable is not None:
                    unreadable.setdefault(task_id, unread)
                note_self_blocked(task_id, own)
                if not unread and not own and rejected_behind_blockers is not None:
                    rejected_behind_blockers.setdefault(task_id, blockers)
                continue
            add(task_id, predicate, "deliverable rejected")
    return out


def evaluate_lifecycle(
    input_data: dict, *, decision: dict | None = None
) -> list[tuple[str, str]]:
    """Return list of (rule, message) advisory tuples. Empty list → ALLOW
    silently.

    The ``rule`` element is a behavioral identifier (e.g.
    ``"teachback_addblocks_missing"``, ``"self_completion"``) used in
    journal events; the ``message`` element is the human-readable
    advisory text emitted via additionalContext.

    ``decision`` (keyword-only out-parameter): when a dict is passed, the
    completion block writes ``decision["actor"]`` (the resolved actor plus
    ``task_id`` and ``owner_match``) for the lifecycle_decision journal
    event, and ``decision["completion_emitted"] = True`` once it has run the
    lead-side emit, so main()'s exception path does not run it again. Callers
    that do not pass it are unaffected.
    """
    advisories: list[tuple[str, str]] = []
    tool_name = input_data.get("tool_name", "")
    tool_input = input_data.get("tool_input") or {}
    # Defense-in-depth: extract_tool_response is the SSOT helper that prefers
    # the canonical `tool_response` field, falls back to legacy `tool_output`
    # (covers captured-from-production test fixtures predating the rename and
    # any future platform envelope rename), and warns to stderr on
    # dual-envelope payloads (categorically suspicious — no legitimate platform
    # fire emits both). This hook fires on every Task-tool use, so a missed
    # read here would silently disable lifecycle advisories. DO NOT remove.
    tool_response = extract_tool_response(input_data)
    if not isinstance(tool_input, dict):
        tool_input = {}

    # ① Recursion guard (self-completion writeback self-trigger): skip
    # silently if THIS update is the gate's own writeback. Checked FIRST
    # before any other rule.
    incoming_metadata = tool_input.get("metadata") or {}
    if isinstance(incoming_metadata, dict) and incoming_metadata.get("gate_writeback") is True:
        return []

    # Resolve team_name once at function scope. Both branches need it:
    # TaskCreate's work_addblockedby_missing rule consumes it via
    # is_teachback_exempt; TaskUpdate's self-completion carve-out consumes
    # it via is_self_complete_exempt; and the TaskUpdate disk-fallback read
    # uses it for the team-scoped task path. Empty string on failure
    # (fail-closed downstream: both predicates return False on empty
    # team_name).
    # #1020 migration: the name comes from the resolver seam (the live store's
    # dir name), not the raw persisted context value — the raw read addressed
    # tasks/session-<id8>/ while the store lived under the full session UUID
    # on config-less substrates. This is also the lead-side emit twin's marker
    # key derivation, so ALL emit paths still converge on one O_EXCL marker
    # key by construction (the teammate twin resolves the same way).
    resolved_task_dir = resolve_task_dir()
    team_name = resolved_task_dir.name if resolved_task_dir else ""

    # ②a #906 auditor-verdict overwrite-protection (codified mirror).
    # ONE hook, TWO structural branches keyed on is_lead (no new matcher):
    #   MIRROR (non-lead writes audit_summary): durably snapshot the authored
    #     verdict → metadata.audit_summary_authored so a later lead overwrite of
    #     the live audit_summary key cannot lose it. Task JSON is team-dir-scoped
    #     → writable from the auditor's teammate process. The journal EMIT SEAMS
    #     are different: they are frame-gated, so an emit drops in a tmux
    #     teammate frame and fires in an in-process teammate frame. Capturing at
    #     AUTHOR time is what sidesteps the post-overwrite read-of-a-clobbered-
    #     value problem (the prior is saved BEFORE the lead can clobber it).
    #   RECOVER (lead overwrites a DIVERGENT authored verdict): the prior is
    #     ALREADY preserved in audit_summary_authored (no clobbered read); emit
    #     the audit_summary_overwrite advisory + route the lead's value →
    #     metadata.lead_close_note. Preservation is UNCONDITIONAL; a destructive
    #     downgrade (severity lowered, e.g. RED->GREEN) escalates the advisory
    #     SEVERITY only — never gates preservation (an upgrade / lateral change
    #     must preserve the auditor's detail too). Gated on audit_summary_authored
    #     EXISTING so a lead-authored-from-scratch summary is not a false fire.
    # Both branches persist via _writeback_audit_recovery (the _writeback_dispute
    # sibling). The platform's synchronous task-JSON write has already landed by
    # PostToolUse, so this writeback is the LAST write and is not clobbered.
    if tool_name == "TaskUpdate":
        incoming_audit = (
            incoming_metadata.get("audit_summary")
            if isinstance(incoming_metadata, dict)
            else None
        )
        ah_task_id = _norm_id(tool_input.get("taskId"))
        if incoming_audit is not None and team_name and ah_task_id:
            ah_task = read_task_json(ah_task_id, team_name)
            ah_meta = ah_task.get("metadata") if isinstance(ah_task, dict) else None
            authored = (
                ah_meta.get("audit_summary_authored")
                if isinstance(ah_meta, dict)
                else None
            )
            if pact_context.is_lead(input_data):
                # RECOVER — only when a DIFFERENT authored verdict exists.
                if authored is not None and authored != incoming_audit:
                    downgrade = _is_destructive_audit_downgrade(
                        authored, incoming_audit
                    )
                    _writeback_audit_recovery(
                        ah_task_id, {"lead_close_note": incoming_audit}
                    )
                    advisories.append((
                        "audit_summary_overwrite",
                        f"PACT task_lifecycle_gate: lead TaskUpdate "
                        f"{'DESTRUCTIVELY DOWNGRADED' if downgrade else 'overwrote'} "
                        f"Task {ah_task_id}'s auditor audit_summary. The auditor's "
                        "authored verdict is PRESERVED in "
                        "metadata.audit_summary_authored and the lead's value was "
                        "routed to metadata.lead_close_note — the verdict is not "
                        "lost. "
                        + (
                            "DESTRUCTIVE DOWNGRADE (verdict severity lowered, "
                            "e.g. RED->GREEN / terminal->reopen): confirm the "
                            "auditor's concern was genuinely resolved before "
                            "closing. "
                            if downgrade
                            else ""
                        )
                        + "Never infer auditor silence from a read-after-write "
                        "timeout — the window is unbounded.",
                    ))
            else:
                # MIRROR — snapshot/refresh the authored verdict. Idempotent:
                # skip the FS write when the mirror already matches.
                if authored != incoming_audit:
                    _writeback_audit_recovery(
                        ah_task_id, {"audit_summary_authored": incoming_audit}
                    )

    # ② TaskCreate rules — teachback addBlocks + work-task addBlockedBy
    if tool_name == "TaskCreate":
        subject = (tool_input.get("subject") or "")
        is_teachback = _is_teachback_subject(subject)
        owner = tool_input.get("owner") or ""
        if not isinstance(owner, str):
            owner = ""

        # Clause order is intentional: the cheap checks
        # (is_teachback dict-lookup, owner.startswith string-prefix,
        # tool_input.get dict-lookup) precede the disk-reading
        # is_teachback_exempt predicate. Common path (well-formed
        # dispatch with addBlockedBy provided) short-circuits at the
        # 3rd clause and never hits disk. Failure path (missing
        # addBlockedBy) does hit disk via iter_team_members, but this is
        # the rare misconfiguration path — amortized cost near zero.
        #
        # Cached short-circuit: `_teachback_exempt` is computed at most
        # once per TaskCreate and reused by R4 below. Both rules share
        # the same disk-touching predicate; the cache amortizes the
        # `is_teachback_exempt(owner, team_name)` cost across rules.
        # `None` sentinel means "not yet computed"; `False/True` is the
        # cached result. The lazy fill preserves the cheap-first clause
        # ordering (no eager disk read when cheap predicates fail).
        _teachback_exempt: bool | None = None

        def _exempt() -> bool:
            nonlocal _teachback_exempt
            if _teachback_exempt is None:
                _teachback_exempt = is_teachback_exempt(owner, team_name)
            return _teachback_exempt

        if (
            not is_teachback
            and owner.startswith("pact-")
            and not tool_input.get("addBlockedBy")
            and not _exempt()
        ):
            advisories.append((
                "work_addblockedby_missing",
                f"PACT task_lifecycle_gate: pact-* Task created "
                f"(owner={owner!r}) without addBlockedBy=[<teachback_id>]. "
                "Work tasks must block on teachback acceptance.",
            ))

        # R4: variety_missing_on_dispatch_task (D11-refined).
        # SURGICAL SPLIT (#865 enforce-vs-advise re-scope): the ABSENT-stamp
        # arm (variety entirely missing on a dispatched Task B) was MOVED to
        # the dispatch-boundary gate in handoff_ordering_gate.py — that is the
        # FIRST-OBSERVABLE-WRITE concern with a timing constraint (catch it at
        # the terminal owner+addBlockedBy wiring write, deterministically). R4
        # KEEPS the present-but-malformed arm: a variety that IS stamped but
        # carries malformed per-dimension rationales OR no resolvable total.
        # These are post-write QUALITY checks with no dispatch-boundary timing
        # constraint, so they stay a PostToolUse advisory here. The rule name
        # is retained for the malformed-present paths; the bare-absent path no
        # longer fires here (the wiring write refuses it for an existing
        # member, and the lead is told when its own spawn or owner write
        # records the dispatch_site; a site that a teammate's write recorded
        # gives no message). Clause order
        # mirrors L575-580: cheap dict-lookups first, disk-touching
        # exempt-check last (cached via `_exempt()`).
        if (
            not is_teachback
            and owner.startswith("pact-")
            and not _exempt()
        ):
            incoming_metadata = tool_input.get("metadata") or {}
            incoming_variety = incoming_metadata.get("variety")
            # ABSENT variety is no longer enforced here (moved to the wiring
            # write). Only validate a variety that IS present.
            if incoming_variety:
                # The validator forwards the surrounding metadata so the
                # non-canonical top-level variety_score sibling is reachable
                # by the shared resolver. It returns the rationale problem
                # first (if any), then the total problem; the total problem
                # carries the distinctive _NO_RESOLVABLE_TOTAL sentinel so
                # the two paths emit distinct message text under one rule.
                schema_problem = _validate_variety_schema(
                    incoming_variety, incoming_metadata
                )
                if schema_problem == _NO_RESOLVABLE_TOTAL:
                    advisories.append((
                        "variety_missing_on_dispatch_task",
                        f"PACT task_lifecycle_gate: pact-* Task created "
                        f"(owner={owner!r}) with metadata.variety carrying "
                        "no resolvable total (need an integer 4-16 under "
                        "key 'total', or a recoverable fallback). Per "
                        "pact-variety.md the canonical key is 'total'. The "
                        "hook's read-time band resolver requires a "
                        "resolvable total; stamping without one trips a "
                        "band-unresolvable advisory at teachback-submit time.",
                    ))
                elif schema_problem:
                    advisories.append((
                        "variety_missing_on_dispatch_task",
                        f"PACT task_lifecycle_gate: pact-* Task created "
                        f"(owner={owner!r}) with malformed "
                        f"metadata.variety — {schema_problem}. Per D11 "
                        "schema, all four per-dimension rationales must "
                        "be present as non-empty strings.",
                    ))

        # #955 dispatch_variety emit — GC-immune mirror of the per-dispatch
        # variety stamp. Fires on the TaskCreate of a Task-B carrying
        # metadata.variety (one per dispatch, D3). Keyed on the frame gate +
        # metadata.variety PRESENCE — NOT on owner (per orchestrate.md the
        # TaskCreate(B) sets metadata.variety but leaves owner empty; owner is
        # wired by a SEPARATE later TaskUpdate, so an owner gate here would never
        # fire). The new Task-B id comes from the create-result post-state
        # (tool_response.task.id — the same shape the ③ completion branch reads),
        # falling back to tool_input.taskId if the harness echoes it. Best-effort:
        # a missing id or an append failure skips the emit (coverage degrades by
        # one dispatch) but never breaks the gate's advisory evaluation or its
        # exit-0 contract.
        #
        # FRAME GATE - is_canonical_journal_frame, NOT is_lead. The emit must run
        # in a process that writes the canonical journal: the lead frame in
        # either teammateMode, AND the in-process teammate frame (session_id ==
        # leadSessionId, one process one session). A tmux teammate frame skips,
        # because an emit there can silo the event and poison the shared marker
        # namespace. DO NOT restore is_lead: it returns False for a lead
        # launched with no --agent flag, and that frame DOES write the canonical
        # journal.
        if pact_context.is_canonical_journal_frame(input_data):
            new_task_id = _created_task_id(tool_response, tool_input)
            # task_created: one event per creation, independent of any
            # variety stamp. The harvest separates two instances of one task
            # id by the creation that opened each. It stays inside this frame
            # gate: a tmux teammate's persisted team can be stale, and a
            # creation journaled under the wrong team would split that team's
            # revisions. Empty team and subject are omitted, never written.
            if new_task_id:
                created_fields = {"task_id": new_task_id}
                if isinstance(team_name, str) and team_name.strip():
                    created_fields["team"] = team_name
                created_subject = tool_input.get("subject")
                if isinstance(created_subject, str) and created_subject.strip():
                    created_fields["subject"] = created_subject
                try:
                    append_event_checked(
                        make_event("task_created", **created_fields),
                        "task_created",
                        new_task_id,
                    )
                except Exception:
                    pass  # fail-open: emit failure never breaks the gate
            create_variety = (
                incoming_metadata.get("variety")
                if isinstance(incoming_metadata, dict)
                else None
            )
            if isinstance(create_variety, dict) and create_variety:
                if new_task_id:
                    # §Per-Dispatch Variety Stamping-fidelity projection:
                    # mirror ONLY the 4 dimensions + total, dropping the
                    # *_rationale strings — the journal mirror is GC-immune
                    # numeric backup, not a rationale archive (write-only
                    # today: no consumer reads it). The dispatch_site emit
                    # projects through the same helper.
                    projected_variety = project_dispatch_variety(create_variety)
                    # Append-only, no dedup by design: a Task-B is created ONCE,
                    # so this fires naturally-once per dispatch (unlike
                    # agent_handoff, which can re-fire across b1/b2/backstop and
                    # therefore needs the O_EXCL occupant marker).
                    # The bool is CAPTURED, not discarded: a schema rejection
                    # returns False without raising, and this event is the
                    # per-dispatch calibration mirror — a silently dropped one
                    # is indistinguishable downstream from a dispatch that was
                    # never stamped. Still fail-open (the try covers make_event,
                    # which the helper cannot).
                    try:
                        append_event_checked(
                            make_event(
                                "dispatch_variety",
                                task_id=new_task_id,
                                variety=projected_variety,
                            ),
                            "dispatch_variety",
                            new_task_id,
                        )
                    except Exception:
                        pass  # fail-open: emit failure never breaks the gate

        # task_metadata_snapshot seam — per-write mirror, TaskCreate leg. A
        # created task whose initial metadata carries a targeted key
        # (PER_WRITE_MIRROR_KEYS) mirrors the whole payload immediately —
        # the create IS the first write of the open-task-consumed class.
        # SIBLING of the dispatch_variety block above, deliberately NOT
        # nested under its gate: this leg carries its OWN frame gate. The
        # two now use the SAME predicate (is_canonical_journal_frame), so
        # the split is structural rather than a difference of predicate:
        # each leg fires on its own eligibility. The platform-assigned id
        # exists only in
        # the create response, so resolution goes through _created_task_id;
        # a missing id skips the emit (coverage degrades by one write,
        # never breaks the gate — the dispatch_variety posture). The
        # helper's own read_task_json returns the just-created file (the
        # platform write lands before PostToolUse), so subject/owner
        # resolve from disk and the overlay is a near-identity merge.
        if (
            isinstance(incoming_metadata, dict)
            and any(k in PER_WRITE_MIRROR_KEYS for k in incoming_metadata)
            and pact_context.is_canonical_journal_frame(input_data)
        ):
            new_task_id = _created_task_id(tool_response, tool_input)
            if new_task_id:
                _emit_per_write_snapshot(
                    team_name, new_task_id, incoming_metadata
                )

    # ③ TaskUpdate-to-completed rules — paired-send, handoff presence,
    # handoff schema, self-completion
    if tool_name == "TaskUpdate" and tool_input.get("status") == "completed":
        # A JSON-number taskId must reach read_task_json as a string; integer
        # 0 is a real id ("0").
        task_id = _norm_id(tool_input.get("taskId"))
        # team_name resolved at function scope above; consumed here by the
        # disk-fallback read and the self-completion carve-out predicate
        # (is_self_complete_exempt keys on team-config agentType).
        # Final post-state — prefer tool_response.task; fallback to disk.
        # Every reader below (the teachback checks, the HANDOFF schema
        # advisory, the artifact-paths backstop, the lead-side emit and its
        # metadata snapshot, and the self-completion rule) reads this task.
        task = _completion_task(task_id, team_name, tool_response)

        subject = task.get("subject") or ""
        is_teachback = _is_teachback_subject(subject)
        owner = task.get("owner") or ""
        if not isinstance(owner, str):
            owner = ""
        raw_metadata = task.get("metadata")
        metadata = raw_metadata if isinstance(raw_metadata, dict) else {}

        # RETIRED: the work-task handoff-presence/schema branch (gated on
        # `is_work_task = not is_teachback and owner.startswith("pact-")`,
        # emitting handoff_missing / handoff_schema_invalid) was permanently
        # dormant. Real teammate owners are bare names (devops, auditor,
        # backend), never "pact-"-prefixed, so the guard was always False and
        # neither advisory could fire. Disposition is to retire rather than
        # re-point at bare owners: the lead-side emitter below already covers
        # HANDOFF presence at acceptance-commit (its own handoff-present
        # eligibility), so re-activating would duplicate coverage, not fill a
        # gap. THAT REASONING HOLDS FOR THE PRESENCE ARM AND NOT FOR THE
        # SCHEMA ARM: the emitter keys on presence and dict-ness and has never
        # looked at a field name. The schema arm now lives below as
        # handoff_schema_invalid_at_completion, co-located with its teachback
        # sibling. The PRESENCE arm remains uncovered by design: the emitter's
        # eligibility answers "should this emit?", which is a different
        # question from "may this owner complete without a HANDOFF?", and
        # reusing the first to answer the second mis-fires on the signal,
        # briefing and exempt completions that legitimately carry none.

        # Fix A (#869): lead-side agent_handoff emission at acceptance-commit.
        # Self-contained, with no owner-name prefix gate (none is needed — bare
        # owner names are the convention; cf. the retired branch above):
        # _emit_lead_side_agent_handoff applies the b1-mirrored emit-eligibility
        # (owner / not-teachback / not-signal / handoff-present) + the shared
        # occupant-keyed dedup.
        #
        # FRAME GATE - is_canonical_journal_frame, NOT is_lead. The emit must run
        # in a process that writes the canonical journal: the lead frame in
        # either teammateMode, AND the in-process teammate frame (session_id ==
        # leadSessionId, one process one session). A tmux teammate frame skips,
        # because an emit there can silo the event and poison the shared marker
        # namespace (it would no-op AND must not be double-counted). DO NOT
        # restore is_lead: it returns False for a lead launched with no --agent
        # flag, and that frame DOES write the canonical journal.
        if pact_context.is_canonical_journal_frame(input_data):
            _emit_completion_handoff(input_data, team_name, task_id, task)
            if decision is not None:
                decision["completion_emitted"] = True
            # task_metadata_snapshot seam — lead completion (additive-after;
            # hermetic). Mirrors non-handoff sibling metadata into the
            # journal at the lead's acceptance-commit, the completion-time
            # point that lands BEFORE the boundary-shaped task-store drain
            # that would destroy the source file. The {**disk, **incoming}
            # shallow merge mirrors the platform's shallow metadata-merge
            # semantics and the pass-it-resolved pattern of the handoff
            # backstop below (order-independent: correct whether or not the
            # platform's write has landed at fire time). A None-valued
            # incoming key is the platform's DELETE op (set-to-null removes
            # the key), so the overlay drops it rather than mirroring a
            # phantom null the post-state no longer carries. All eligibility,
            # dedup, and size-bounding live in the substrate; a snapshot
            # failure must never affect the handoff emit above or this
            # hook's advisory evaluation.
            try:
                incoming_md = (
                    incoming_metadata
                    if isinstance(incoming_metadata, dict)
                    else {}
                )
                emit_task_metadata_snapshot(
                    team_name,
                    task_id,
                    subject,
                    owner,
                    {
                        **metadata,
                        **{
                            k: v
                            for k, v in incoming_md.items()
                            if v is not None
                        },
                    },
                )
            except Exception:
                pass

        # artifact_paths emit BACKSTOP (#927 durability nudge). A FAIL-OPEN
        # advisory: when a PREPARE/ARCHITECT phase task completes but the
        # lead-frame emit site forgot to write the durable artifact_paths
        # pointer, nudge so the GC-immune recovery pointer isn't silently
        # missed. The pointer is what survives `git worktree remove` and lets
        # the secretary distill the disk artifact at harvest; without it, that
        # phase degrades to HANDOFF-only recovery (the #927 failure path).
        #
        # FRAME GATE - is_canonical_journal_frame, NOT is_lead. The emit must run
        # in a process that writes the canonical journal: the lead frame in
        # either teammateMode, AND the in-process teammate frame (session_id ==
        # leadSessionId, one process one session). A tmux teammate frame skips,
        # because an emit there can silo the event and poison the shared marker
        # namespace. DO NOT restore is_lead: it returns False for a lead
        # launched with no --agent flag, and that frame DOES write the canonical
        # journal.
        # The advisory reaches the same output surface in the in-process
        # teammate frame (one process, one session), so the nudge is not
        # misdirected there.
        #
        # This hook canNOT glob (no worktree path in the PostToolUse frame) — it
        # only DETECTS the missing emit (the journal read is path-independent in
        # a canonical-journal frame) and nudges; it never blocks the TaskUpdate.
        # EXEMPT:
        #   - CODE:/TEST:/ATOMIZE:/CONSOLIDATE:/other subjects → not in the
        #     phase→workflow map → _phase_artifact_requirement returns None →
        #     silent (their artifacts are git-tracked or non-existent).
        #   - skipped phases (metadata.skipped is exactly True) → no artifact
        #     produced. The guard uses a strict `is not True` identity check, so
        #     ONLY the boolean True exempts; a truthy-but-non-True value
        #     (1, "yes", etc.) does NOT count as skipped and the backstop still
        #     fires — fail-safe toward nudging on an ambiguous skip marker.
        # Emit ordering is satisfied by construction: the emit site fires at
        # phase-output validation BEFORE the lead completes the phase task, so by
        # this PostToolUse(completed) the event is already on disk (a synchronous
        # journal append). Fail-open covers any residual race.
        if (
            metadata.get("skipped") is not True
            and pact_context.is_canonical_journal_frame(input_data)
        ):
            requirement = _phase_artifact_requirement(subject)
            if requirement is not None:
                workflow, feature = requirement
                if not _artifact_paths_event_present(workflow, feature):
                    advisories.append((
                        "artifact_paths_emit_missing",
                        f"PACT task_lifecycle_gate: phase Task {task_id} "
                        f"({subject!r}) completed without an artifact_paths "
                        f"journal event for (workflow={workflow!r}, "
                        f"feature={feature!r}). The lead-frame emit (glob the "
                        f"phase's docs/ output + write --type artifact_paths) "
                        "appears to have been skipped — the GC-durable recovery "
                        "pointer is missing, so this phase's disk artifact will "
                        "degrade to HANDOFF-only at harvest. Emit the "
                        "artifact_paths event for this phase before the worktree "
                        "is torn down. Advisory only — not blocking.",
                    ))

        # Work-task HANDOFF schema advisory — the lead-side, completion-time
        # structural sibling of the teachback_submit_schema_invalid gate
        # below, and a SIBLING of the frame-gated emit block above, not a
        # nested branch of it: a schema verdict is not a journal write, so it
        # is not frame-scoped.
        #
        # Gated on THREE conditions — present, a dict, and non-empty — which
        # together are why it needs no owner/teachback/signal re-check: a
        # populated handoff is worth validating whoever wrote it.
        #
        # THE NON-DICT ARM IS REJECTED AT THE GATE, NOT AT THE VALIDATOR, AND
        # THAT DIVERGES FROM THE WRITE-TIME SITE ON PURPOSE. The write-time
        # rule gates on `is not None`, so a non-dict handoff reaches
        # validate_handoff_schema there and draws the "must be object, got
        # <type>" advisory. Here it does not: malformed coverage is write-time
        # only. Do not "restore symmetry" by widening this guard — the
        # completion-side half of that coverage was dropped deliberately.
        #
        # AND WRITE-TIME MEANS WRITE-TIME. That rule is guarded on
        # `status != "completed"`, so a SINGLE TaskUpdate carrying BOTH
        # status=completed and a non-dict handoff reaches NEITHER site and
        # draws nothing at all. Measured against a same-shape positive
        # control: the same one-call write carrying a DICT that misses a
        # required field DOES fire here, so the silence is this guard and not
        # a dead branch. The gap is real and its population is empty —
        # not-a-dict measures 0 of 640 submitted handoffs
        # (scripts/handoff_census.py) — which is why it is recorded here
        # rather than closed by widening the guard.
        #
        # A completion carrying NO handoff likewise draws nothing here —
        # signal completions, session briefings and other exempt work
        # legitimately store none.
        completed_handoff = metadata.get("handoff")
        if isinstance(completed_handoff, dict) and completed_handoff:
            handoff_problem = validate_handoff_schema(completed_handoff)
            if handoff_problem:
                advisories.append((
                    "handoff_schema_invalid_at_completion",
                    f"PACT task_lifecycle_gate: Task {task_id} "
                    f"{handoff_problem}. {HANDOFF_SCHEMA_ECHO}",
                ))

        # Teachback-subject completion-time checks: teachback_submit presence
        # + schema. R1/R2 are disjoint on the missing-vs-malformed split:
        #   teachback_submit missing/empty → R1, skip schema check.
        #   present but malformed → R2.
        if is_teachback and owner:
            teachback_submit = metadata.get("teachback_submit")
            if not teachback_submit:
                advisories.append((
                    "teachback_submit_missing",
                    f"PACT task_lifecycle_gate: Teachback Task {task_id} "
                    f"completed without metadata.teachback_submit. The "
                    "teammate skipped the canonical teachback gate "
                    "(pact-teachback skill).",
                ))
            else:
                schema_problem = _validate_teachback_submit_schema(
                    teachback_submit
                )
                if schema_problem:
                    # Echo the FULL canonical schema (every field, with the
                    # variety_acknowledgment-is-an-OBJECT note) after the
                    # specific problem, so the relayed rejection covers ANY
                    # schema-invalid sub-reason — missing field, empty/non-string
                    # field, OR a malformed variety_acknowledgment (e.g. a
                    # free-text string) — in one read. This is the LEAD-SIDE
                    # completion advisory: the teammate receives the schema when
                    # the lead relays the rejection, not at their own write
                    # moment. Appended at this single advisory site (not per
                    # validator branch) because all sub-reasons funnel into this
                    # one `teachback_submit_schema_invalid` advisory;
                    # TEACHBACK_SCHEMA_ECHO is the DRY schema-derived string.
                    advisories.append((
                        "teachback_submit_schema_invalid",
                        f"PACT task_lifecycle_gate: Teachback Task {task_id} "
                        f"{schema_problem}. {TEACHBACK_SCHEMA_ECHO}",
                    ))

            # #955 teachback_ack emit — GC-immune mirror of the teammate's
            # variety_acknowledgment, emitted at the lead's TaskUpdate(A,
            # completed) accepting the teachback. The ack lives on the DISK
            # Task-A (the teammate wrote teachback_submit earlier; the lead's
            # accept TaskUpdate carries only status), so read it from `metadata`
            # (the on-disk post-state resolved above).
            # FRAME GATE (mirrors b2) - is_canonical_journal_frame, NOT is_lead.
            # The emit must run in a process that writes the canonical journal:
            # the lead frame in either teammateMode, AND the in-process teammate
            # frame (session_id == leadSessionId, one process one session). A
            # tmux teammate frame skips, because an emit there can silo the
            # event and poison the shared marker namespace. DO NOT restore
            # is_lead: it returns False for a lead launched with no --agent
            # flag, and that frame DOES write the canonical journal.
            # Best-effort: any malformed/absent ack or an append failure skips
            # the emit without breaking the gate.
            if isinstance(teachback_submit, dict) and pact_context.is_canonical_journal_frame(
                input_data
            ):
                ack = teachback_submit.get("variety_acknowledgment")
                if isinstance(ack, dict):
                    flag = ack.get("rationale_articulates_this_dispatch")
                    if isinstance(flag, str) and flag:
                        ack_fields = {
                            "task_id": str(task_id),
                            "rationale_articulates_this_dispatch": flag,
                        }
                        concern = ack.get("concern")
                        if isinstance(concern, str) and concern.strip():
                            ack_fields["concern"] = concern  # optional field
                        # Append-only, no dedup by design: the lead's accepting
                        # TaskUpdate(A, status="completed") fires naturally-once
                        # per teachback acceptance, so no occupant marker is
                        # needed (cf. the dispatch_variety note above).
                        # Bool captured (see append_event_checked): a dropped
                        # ack is silently indistinguishable from a teachback
                        # that carried no acknowledgment at all.
                        try:
                            append_event_checked(
                                make_event("teachback_ack", **ack_fields),
                                "teachback_ack",
                                str(task_id),
                            )
                        except Exception:
                            pass  # fail-open

            # NOTE (#897): a per-completion paired-wake detector was removed
            # here. It read inboxes/{owner}.json, but that store is
            # platform-written ASYNC on delivery (file mtime == embedded msg
            # ts) — AFTER this synchronous PostToolUse(TaskUpdate-completed)
            # read. SendMessage does reach PreToolUse, but that fires before
            # delivery, and PostToolUse on it is unmeasured, so no send-side
            # hook can observe the wake landing. The check was
            # ~100% false-positive by construction (the from-field was already
            # literal "team-lead", so it was never a from-field bug). Do NOT
            # restore it pointed at the same store. The genuine missed-wake gap
            # (teammate idles on awaiting_lead_completion) has no automated net
            # today; it is tracked as a separate follow-up.

        # Lead-only completion check (#1666 item 4, rule B): any non-lead
        # completing an owned, non-exempt task is flagged. The actor comes
        # from harness data only (frame agent_type/agent_id, team config,
        # subagent meta.json, and in the cloud the lead-written cloud roster)
        # via shared.actor_identity — never the session registry. The
        # carve-out is is_self_complete_exempt: surface 1
        # (owner's team-config agentType), 1b (the actor's harness-derived
        # type, for the cloud where no team config exists) and surface 2
        # (signal tasks).
        #
        # TMUX IS A DOCUMENTED GAP, NOT COVERED: a tmux teammate's own
        # process has no lead context, so team_name (and so owner) is empty
        # here and the rule is silent. tmux is untested in this repo (#878).
        # A TaskCompleted-based check (harness teammate_name) is the
        # follow-up.
        actor = resolve_actor(input_data, team_name)
        if decision is not None:
            decision["actor"] = {
                **actor.journal_view(),
                "task_id": str(task_id),
                "owner_match": bool(owner and owner == actor.name),
            }
        exempt = is_self_complete_exempt(
            task, team_name,
            actor_agent_type=actor.agent_type, actor_name=actor.name,
        )
        # owner="" written in THIS call (one TaskUpdate clearing the owner
        # and completing) is not an unowned task: rule B still applies.
        owner_cleared = not owner and tool_input.get("owner") == ""
        for rule, msg, writeback in _completion_rule_B(
            actor, owner, task_id, exempt, owner_cleared=owner_cleared
        ):
            advisories.append((rule, msg))
            if writeback:
                _writeback_dispute(task_id)

    # ④ TaskUpdate write-time rules — R3 + R5 fire when a teammate writes
    # metadata.teachback_submit (NOT at completion). Co-located: both rules
    # share one read_task_json(task_a) for the subject + blocks traversal.
    # Gated on status != "completed" so R3/R5 do not double up with R1/R2
    # in the rare case a teammate bundles teachback_submit + completion in
    # one TaskUpdate (R1/R2 cover the completion-time surface; R3/R5 are
    # the teammate-facing first-line write-time correction).
    #
    # Also at this block: 4 cross-slot/cross-key shape advisories that catch
    # canonical-schema deviations at the wrong-write moment (rather than at
    # lead-review-time). Rule names are LOAD-BEARING grep-anchors for the
    # pact-teachback skill's Common Mistakes section — do not rename without
    # paired SKILL.md edit.
    if (
        tool_name == "TaskUpdate"
        and tool_input.get("status") != "completed"
    ):
        incoming_teachback = (
            incoming_metadata.get("teachback_submit")
            if isinstance(incoming_metadata, dict)
            else None
        )
        incoming_handoff = (
            incoming_metadata.get("handoff")
            if isinstance(incoming_metadata, dict)
            else None
        )

        # Cross-slot check: reasoning_reconstruction belongs on
        # teachback_submit, NOT on handoff. Fires whenever HANDOFF is
        # being written with rr nested inside it, regardless of whether
        # teachback_submit is also being written — catches the wrong-slot
        # mistake at the work-task surface (where HANDOFFs land) as well
        # as the teachback-task surface. handoff.reasoning_chain is the
        # canonical sender-side field; reasoning_reconstruction is the
        # receiver-side teachback field. Symmetric concept, different slot.
        if isinstance(incoming_handoff, dict) and "reasoning_reconstruction" in incoming_handoff:
            task_id = tool_input.get("taskId", "") or ""
            advisories.append((
                "reasoning_reconstruction_in_handoff",
                f"PACT task_lifecycle_gate: Task {task_id} "
                "placed reasoning_reconstruction inside metadata.handoff "
                "(wrong slot). Correct destination depends on task type: "
                "for a Teachback Task, place reasoning_reconstruction at "
                "top-level on metadata.teachback_submit. For a work task "
                "carrying a HANDOFF, the HANDOFF schema has "
                "reasoning_chain (sender's view) — not "
                "reasoning_reconstruction (the receiver-side teachback "
                "field). See pact-teachback skill Common mistakes row 2.",
            ))

        # Write-time HANDOFF schema advisory, reaching the AUTHOR at their own
        # write and before the lead reads anything — so the correction is made
        # by the only party who knows what they meant, with one more
        # TaskUpdate. Reads the SAME incoming_handoff as the cross-slot rule
        # above: no new extraction, no new disk read.
        #
        # A handoff key that is absent must stay SILENT. A teammate writing
        # only intentional_wait, or a lead writing owner, is not writing a
        # HANDOFF and must not be nagged; and `None` is also the platform's
        # DELETE op. Container-absence is a different question from schema
        # validity and is not answered here.
        if incoming_handoff is not None:
            handoff_problem = validate_handoff_schema(incoming_handoff)
            if handoff_problem:
                task_id = tool_input.get("taskId", "") or ""
                advisories.append((
                    "handoff_schema_invalid_at_write_time",
                    f"PACT task_lifecycle_gate: Task {task_id} "
                    f"{handoff_problem}. {HANDOFF_SCHEMA_ECHO} Correct it with "
                    "one more TaskUpdate before the lead accepts — the write "
                    "has already landed, so nothing is lost and nothing is "
                    "blocked. Advisory only — not blocking.",
                ))

        # Shared task_a disk read — lifted to sibling of the cross-slot
        # handoff check above so the wiring-boundary
        # teachback_addblocks_missing rule and the teachback_submit
        # write-time rules below all consume one disk read per
        # non-completed TaskUpdate. Single-pay disk cost across all
        # write-time rules that need task_a's subject + blocks.
        task_id = _norm_id(tool_input.get("taskId"))
        # Named store only: a bare-base file is not this store's task and
        # must never be journaled under this store's `team`.
        task_a = (
            read_task_json(task_id, team_name, base_fallback=False)
            if team_name else {}
        )
        if not isinstance(task_a, dict):
            task_a = {}
        subject = task_a.get("subject") or ""

        # dispatch_site emit — the coverage DENOMINATOR, one event per
        # dispatched Task-B. This is the owner-write witness; a first dispatch
        # is recorded at its spawn (_record_spawned_dispatches). Consumes the shared
        # task_a read above (subject for the teachback carve-out, metadata for
        # the variety projection), so it adds no disk cost of its own. The full
        # §5.2 evaluation order lives inside the helper as ONE auditable
        # ladder rather than being split between here and there; it is
        # hermetic and total, so it is called unconditionally.
        advisories.extend(
            _record_written_dispatch(input_data, team_name, task_id, tool_input, task_a)
        )

        # Wiring-boundary teachback_addblocks_missing — fires when the
        # canonical Step-3 wiring TaskUpdate (lead sets owner on a
        # teachback Task) lands WITHOUT addBlocks=[<work_task_id>].
        # Predicates: subject is teachback-shaped AND incoming owner is
        # being set AND addBlocks is absent on the wiring update AND the
        # task_a already-on-disk record does not have blocks wired (benign
        # late-wiring guard: if an earlier TaskUpdate already wired blocks,
        # a later owner-only update is not a violation). Re-times the
        # historical TaskCreate-time check (which was structurally
        # unsatisfiable because the work-task id did not exist yet at
        # TaskCreate(A)) to the moment the lead can satisfy both clauses
        # in one TaskUpdate.
        if (
            _is_teachback_subject(subject)
            and tool_input.get("owner")
            and not tool_input.get("addBlocks")
            and not task_a.get("blocks")
        ):
            advisories.append((
                "teachback_addblocks_missing",
                f"PACT task_lifecycle_gate: Teachback Task {task_id} "
                "owner-wiring TaskUpdate landed without "
                "addBlocks=[<work_task_id>]. Canonical sequence pairs "
                "owner + addBlocks in one update; split-write leaves "
                "the teachback gate unwired.",
            ))

        # task_id, subject, task_a are hoisted to L776-780 (sibling-of-cross-slot-handoff-check); this branch consumes the hoisted values.
        if isinstance(incoming_teachback, dict):
            if _is_teachback_subject(subject):
                # R5 (D10): variety_acknowledgment presence check.
                # Presence-only at write-time; full schema validation is
                # the next rule's job (write-time schema check forwarded
                # from R2's completion-time surface).
                if "variety_acknowledgment" not in incoming_teachback:
                    advisories.append((
                        "variety_acknowledgment_missing",
                        f"PACT task_lifecycle_gate: Teachback Task "
                        f"{task_id} submitted without "
                        "variety_acknowledgment. Per D10, the teammate "
                        "must record judgment of the orchestrator's "
                        "variety scoring before lead-side teachback "
                        "review. See pact-teachback skill.",
                    ))
                else:
                    # variety_acknowledgment present → forward the schema
                    # check from R2's completion-time surface to write-time
                    # so the wrong shape (e.g. STRING instead of OBJECT) is
                    # caught at the wrong-write moment. Disjoint with R5
                    # by predicate (R5 fires on absent; this rule fires on
                    # present-but-malformed).
                    ack_problem = _validate_variety_acknowledgment(
                        incoming_teachback["variety_acknowledgment"]
                    )
                    if ack_problem:
                        advisories.append((
                            "variety_acknowledgment_schema_invalid_at_write_time",
                            f"PACT task_lifecycle_gate: Teachback Task "
                            f"{task_id} submitted with malformed "
                            f"variety_acknowledgment — {ack_problem}. "
                            "Per D10, variety_acknowledgment is an OBJECT "
                            "(NOT a free-text string) with "
                            f"rationale_articulates_this_dispatch in "
                            f"{TEACHBACK_VARIETY_ACK_VALID_VALUES} + concern "
                            "(when != 'yes'). See pact-teachback skill "
                            "Common mistakes row 1.",
                        ))

                # reasoning_reconstruction sub-key schema check —
                # disjoint from R3 (R3 fires on absent-at-required-band;
                # this rule fires on present-but-malformed regardless of
                # band). Pure validator from shared.teachback_schema; lead
                # will reject with malformed_reasoning_reconstruction or
                # empty_reasoning_reconstruction_field.
                if "reasoning_reconstruction" in incoming_teachback:
                    rr_problem = validate_reasoning_reconstruction(
                        incoming_teachback["reasoning_reconstruction"]
                    )
                    if rr_problem:
                        advisories.append((
                            "reasoning_reconstruction_subkeys_invalid",
                            f"PACT task_lifecycle_gate: Teachback Task "
                            f"{task_id} reasoning_reconstruction "
                            f"rejected — {rr_problem}. Canonical 3 "
                            f"sub-keys are {TEACHBACK_REQUIRED_SUBKEYS} "
                            "as non-empty strings. Lead will reject with "
                            "the same reason enum. See pact-teachback "
                            "skill Common mistakes row 3.",
                        ))

                # Cross-key check: intentional_wait is a sibling
                # top-level metadata key (Step 3 of the canonical 3-step
                # shape), NOT nested inside teachback_submit. Nested
                # placement hides it from hooks/missed_wake_scan.py, which
                # runs on UserPromptSubmit and SessionStart, reads
                # metadata.intentional_wait, and does not descend into
                # nested objects, so no missed-wake alarm is emitted.
                # is_self_complete_exempt governs self-completion
                # exemption instead and does not read the field in
                # either placement.
                if "intentional_wait" in incoming_teachback:
                    advisories.append((
                        "intentional_wait_nested_in_teachback_submit",
                        f"PACT task_lifecycle_gate: Teachback Task "
                        f"{task_id} placed intentional_wait inside "
                        "teachback_submit. It must be a top-level "
                        "metadata key (separate TaskUpdate call per "
                        "the canonical Step 1 / Step 3 ordering). No "
                        "missed-wake alarm will fire for your idle: "
                        "missed_wake_scan.py reads "
                        "metadata.intentional_wait and does not descend "
                        "into nested objects. is_self_complete_exempt "
                        "governs self-completion exemption, not the "
                        "wait. See pact-teachback skill Common "
                        "mistakes row 4.",
                    ))

                # R3: reasoning_reconstruction required at >= 11 band.
                # Traversal helper returns "required" | "recommended" |
                # "skipped" | "unresolvable". Fail-open: traversal
                # failure emits a separate band_unresolvable advisory
                # rather than no signal — the gap is documented but
                # not blocking.
                band = _resolve_required_band_via_blocks(task_a, team_name)
                if band == "required":
                    rr = incoming_teachback.get("reasoning_reconstruction")
                    if not isinstance(rr, dict) or not rr:
                        advisories.append((
                            "reasoning_reconstruction_missing_at_required_band",
                            f"PACT task_lifecycle_gate: Teachback Task "
                            f"{task_id} submitted at REQUIRED band "
                            "(Task B variety >= 11) without "
                            "reasoning_reconstruction. Per "
                            "pact-ct-teachback.md §When to "
                            "Method-Reconstruct, lead will reject; "
                            "revise before submission.",
                        ))
                elif band == "unresolvable":
                    advisories.append((
                        "reasoning_reconstruction_band_unresolvable",
                        f"PACT task_lifecycle_gate: Teachback Task "
                        f"{task_id} cannot resolve the variety band. One "
                        "of: Task A.blocks is missing/empty; team context "
                        "is unavailable; the Task B file is missing; or "
                        "Task B.metadata.variety is absent OR present but "
                        "carries no resolvable total (no integer 4-16 under "
                        "'total' or a recoverable fallback). Advisory only "
                        "— not blocking. If the variety stamp is the cause, "
                        "re-stamp Task B with a canonical "
                        "metadata.variety.total (see pact-variety.md "
                        "Per-Dispatch Variety Stamping).",
                    ))

        # #956 write-time BACKSTOP — re-emit agent_handoff when a metadata-only
        # TaskUpdate SETS handoff on an ALREADY-completed task. b1 (TaskCompleted-
        # keyed) and b2 (lead-side at the completing TaskUpdate) both gate on
        # metadata.handoff PRESENCE at completion time, so a handoff written
        # AFTER completion is observed by NEITHER — the residual write-after-
        # completion race. This ④ block (status != "completed") is exactly where
        # that later metadata-only write lands (D4 — runtime-confirmed: a
        # metadata-only TaskUpdate setting handoff reaches this block). Re-call
        # the SAME b2 emitter; _emit_lead_side_agent_handoff owns all eligibility
        # (owner / not-teachback / not-signal / handoff-is-dict) AND the shared
        # O_EXCL marker, which composes the occupant term with a CONTENT term.
        #
        # SO THIS RE-FIRE IS NOT IDEMPOTENT ON CHANGED CONTENT, AND THAT IS THE
        # WHOLE POINT OF THE BACKSTOP. An UNCHANGED re-write derives the same
        # key and handoff_already_emitted() short-circuits it to a safe no-op.
        # A REVISED handoff derives a DIFFERENT key and EMITS AGAIN. That second
        # event is the only route by which a post-completion revision reaches
        # the journal at all, and the reader resolves a group of events for one
        # task by latest timestamp.
        #
        # DO NOT "RESTORE" IDEMPOTENCY HERE, and the cause is worth the space
        # because the change reads like a regression. An occupant-only key
        # suppressed each revision for the lifespan of the team AND left no
        # record that it had suppressed one, so no reader can separate a
        # suppressed revision from a revision nobody wrote. The two states agree
        # in the journal bytes, which is why the repair acts at the WRITE.
        #
        # No new eligibility logic here. The only job of the backstop is to CALL
        # the emitter on the write event that b1 and b2 structurally cannot see.
        #
        # FRAME GATE (mirrors b2 at the completion surface) -
        # is_canonical_journal_frame, NOT is_lead. The emit must run in a
        # process that writes the canonical journal: the lead frame in either
        # teammateMode, AND the in-process teammate frame (session_id ==
        # leadSessionId, one process one session). A tmux teammate frame skips,
        # because an emit there can silo the event and poison the shared marker
        # namespace. DO NOT restore is_lead: it returns False for a lead
        # launched with no --agent flag, and that frame DOES write the canonical
        # journal.
        #
        # ACCEPTED RESIDUAL: if this fires-open on a hard crash AND the handoff
        # is then never set in a later TaskUpdate, exactly one agent_handoff
        # journal event is lost — recoverable out-of-band (git) when the work
        # was committed. This is the deliberate posture: the nudge gate is
        # advisory (never blocks), the backstop is the guarantee, and a
        # journal-emit failure must never break completion. One lost durable
        # record is strictly better than a stranded completion.
        task_bs = task_a
        # No context file: the store is unresolved, so task_a is empty. Read
        # the task from the store stdin names, as the completion block does,
        # so a late HANDOFF on a completed task defers and logs.
        if (
            isinstance(incoming_handoff, dict)
            and incoming_handoff
            and not (isinstance(task_a, dict) and task_a)
            and not get_journal_path()
            and pact_context.is_lead(input_data)
        ):
            task_bs = _read_task_without_context(task_id, input_data)
        if (
            isinstance(incoming_handoff, dict)
            and incoming_handoff
            and isinstance(task_bs, dict)
            and task_bs
            and task_bs.get("status") == "completed"
            and pact_context.is_canonical_journal_frame(input_data)
        ):
            owner_bs = task_bs.get("owner") or ""
            subject_bs = task_bs.get("subject") or ""
            # Pass the incoming handoff merged onto the on-disk metadata view so
            # the emitter sees it explicitly (order-independent: the platform's
            # synchronous metadata write has landed by PostToolUse, so the
            # on-disk handoff IS the incoming handoff — but pass it resolved to
            # stay correct regardless of write-ordering). _emit_lead_side_agent_handoff
            # re-validates owner/teachback/signal/handoff-dict + dedups.
            meta_bs = task_bs.get("metadata") if isinstance(task_bs.get("metadata"), dict) else {}
            meta_for_emit = {**meta_bs, "handoff": incoming_handoff}
            _emit_lead_side_agent_handoff(
                team_name, task_id, owner_bs, subject_bs, meta_for_emit,
                input_data=input_data,
            )

        # task_metadata_snapshot seam — post-completion backstop (hermetic).
        # GENERALIZES the handoff backstop above from handoff-only to
        # any-metadata: a metadata-only TaskUpdate landing on an ALREADY-
        # completed task (late verification records, a superseding analysis
        # write) is observed by neither completion-time seam, so it is
        # mirrored here. Kept a SIBLING block of the handoff backstop — the
        # fire predicates differ by design (handoff-dict vs any-metadata);
        # do not merge the conditions. Content-key dedup in the substrate
        # makes the re-fire idempotent: an unchanged payload no-ops, a
        # changed one emits a superseding event readers resolve latest-ts.
        # A None-valued incoming key is the platform's DELETE op (set-to-null
        # removes the key), so the overlay drops it rather than mirroring a
        # phantom null the disk state no longer carries; a delete-ONLY write
        # therefore mirrors the disk state as-is (deduping if unchanged).
        # FRAME GATE like every canonical-frame emit -
        # is_canonical_journal_frame, NOT is_lead. The emit must run in a
        # process that writes the canonical journal: the lead frame in either
        # teammateMode, AND the in-process teammate frame (session_id ==
        # leadSessionId, one process one session). A tmux teammate frame skips,
        # because an emit there can silo the event and poison the shared marker
        # namespace. DO NOT restore is_lead: it returns False for a lead
        # launched with no --agent flag, and that frame DOES write the canonical
        # journal.
        if (
            isinstance(incoming_metadata, dict)
            and incoming_metadata
            and isinstance(task_a, dict)
            and task_a
            and task_a.get("status") == "completed"
            and pact_context.is_canonical_journal_frame(input_data)
        ):
            try:
                disk_md = (
                    task_a.get("metadata")
                    if isinstance(task_a.get("metadata"), dict)
                    else {}
                )
                emit_task_metadata_snapshot(
                    team_name,
                    task_id,
                    task_a.get("subject") or "",
                    task_a.get("owner"),
                    {
                        **disk_md,
                        **{
                            k: v
                            for k, v in incoming_metadata.items()
                            if v is not None
                        },
                    },
                )
            except Exception:
                pass

        # task_metadata_snapshot seam — OPEN-task per-write mirror. A
        # metadata write carrying a targeted key (PER_WRITE_MIRROR_KEYS:
        # the open-task-consumed class that a status-blind whole-store
        # drain destroys while load-bearing) mirrors the whole overlay
        # immediately, instead of waiting for a completion-time seam that
        # a drained task never reaches. SIBLING of the post-completion
        # backstop above — disjoint by construction on the same
        # task_a.status read (backstop fires == "completed", this leg
        # fires otherwise); do not merge the conditions. A COMPLETING
        # TaskUpdate carrying targeted keys never lands here (status ==
        # "completed" routes to the completion block, whose lead-completion
        # seam mirrors the same overlay — no double-fire). Missing task
        # file / unknown status is treated as open → fire: an over-fire of
        # already-mirrored content dedups to a no-op on the shared
        # content-hash marker, while a skipped fire is a durability hole —
        # over-firing is self-correcting, under-firing is not.
        #
        # Frame gate is is_canonical_journal_frame, NOT is_lead: targeted
        # keys include teammate-written ones (teachback_submit), and the
        # in-process teammate frame writes the canonical journal (one
        # process, one session). A tmux teammate frame skips — emitting
        # there could silo the event AND poison the shared content-hash
        # marker namespace. Conjunction order is deliberate (perf):
        # ns-scale registry scan first, already-paid disk-status read
        # second, the predicate's config.json read LAST (paid only on
        # matched non-lead frames — rare by construction).
        #
        # NOTE (deliberate split, applies to BOTH per-write legs): the
        # predicate resolves its team via the identity-matched
        # pact_context.get_team_name(), while this leg's emit + task_a
        # read use the persisted ctx team_name resolved once at function
        # top — do not unify either direction; full rationale at the
        # resolver call inside is_canonical_journal_frame.
        if (
            isinstance(incoming_metadata, dict)
            and any(k in PER_WRITE_MIRROR_KEYS for k in incoming_metadata)
            and (
                task_a.get("status") != "completed"
                if isinstance(task_a, dict)
                else True
            )
            and pact_context.is_canonical_journal_frame(input_data)
        ):
            _emit_per_write_snapshot(
                team_name, task_id, incoming_metadata, task=task_a
            )

    # The wait mechanism's store and membership come from wait_identity,
    # the one identity source both arm-command producers share; nothing on
    # these paths resolves a team any other way.
    identity = wait_identity(input_data)

    # Revision-number coherence: the watcher holds a rejected deliverable
    # until metadata.revision_number exceeds the rejection's, so both sides
    # of that comparison must be written as the protocol says.
    if tool_name == "TaskUpdate" and identity.store_team:
        advisories.extend(
            revision_advisories(input_data, tool_input, identity.store_team)
        )

    # Structural wait arming: one invariant, evaluated by arm_candidates at
    # the writes that can make a task ready. ADVISORY ONLY — the lead
    # launches the watcher with its own Bash frame; this gate never spawns
    # a process. LEAD-SHAPED: a frame whose agent_type names a non-lead
    # actor evaluates nothing.
    if not _is_non_lead_frame(input_data):
        store_team = identity.store_team
        unreadable: dict = {}
        self_blocked: list = []
        rejected_behind_blockers: dict = {}
        for arm_task_id, predicate, shape in arm_candidates(
            tool_name, tool_input, tool_response, store_team,
            identity.member_team, unreadable=unreadable,
            self_blocked=self_blocked,
            rejected_behind_blockers=rejected_behind_blockers,
        ):
            advisories.append(
                _wait_arm_advisory(shape, store_team, arm_task_id, predicate)
            )
        for held_task_id, blocker_ids in unreadable.items():
            advisories.append(_wait_arm_withheld_advisory(held_task_id, blocker_ids))
        for held_task_id in self_blocked:
            advisories.append(_wait_arm_self_blocked_advisory(held_task_id))
        for held_task_id, blocker_ids in rejected_behind_blockers.items():
            advisories.append(
                _wait_arm_open_blockers_advisory(held_task_id, blocker_ids)
            )

    return advisories


# ─── completion rule ─────────────────────────────────────────────────────────


def _completion_rule_B(
    actor: ActorIdentity,
    owner: str,
    task_id: Any,
    exempt: bool,
    *,
    owner_cleared: bool = False,
) -> list[tuple[str, str, bool]]:
    """Rule B (role-level, #1666 item 4): only the lead completes tasks.
    Pure, no I/O.

    Returns a list of (rule, message, writeback) tuples; ``writeback`` means
    the caller must mark the task ``completion_disputed``.

      - lead / unknown frame, or exempt: silent.
      - no owner: silent, UNLESS ``owner_cleared`` (this same TaskUpdate set
        owner=""), which is flagged as ``non_lead_completion``. Otherwise
        TaskUpdate(owner="", status="completed") would escape the rule.
      - resolved actor name == owner: ``self_completion`` + writeback
        (message text unchanged from the original rule).
      - any other non-lead completion (a peer's task, an owner reassigned
        in the same call, or an unresolved name): ``non_lead_completion``
        + writeback. The role is keyed on agent_type, so a missing name
        changes only the message.

    The role decision was gated on probe P2 (design section 9.2): on real
    TaskUpdate frames the lead carries a lead agent_type and no agent_id,
    and a subagent carries a non-lead agent_type and an a<16hex> agent_id.

    RESIDUAL: a task whose owner was already "" BEFORE this call stays
    silent. Accepted: flagging it would flag teammates' unowned personal
    tracking tasks. Clearing the owner in a separate earlier TaskUpdate
    still escapes; the journal's per-write snapshot records that write.

    The task owner is teammate-writable and unbounded, so it is echoed into
    the message only when it passes ``valid_name`` (1-128 characters, no
    control characters); otherwise a fixed placeholder stands in.
    """
    if actor.role != ROLE_TEAMMATE or exempt:
        return []
    if not owner and not owner_cleared:
        return []
    if owner and actor.name is not None and actor.name == owner:
        return [(
            "self_completion",
            f"PACT task_lifecycle_gate: teammate {actor.name!r} "
            f"self-completed Task {task_id} without carve-out. "
            "Lead-only completion authority — see "
            "pact-completion-authority.md. Task marked "
            "metadata.completion_disputed=true; lead must re-complete "
            "intentionally to clear.",
            True,
        )]
    who = _who_phrase(actor)
    return [(
        "non_lead_completion",
        f"PACT task_lifecycle_gate: {who} completed Task {task_id}, "
        f"{_owner_phrase(owner)}. Only the lead completes tasks — see "
        "pact-completion-authority.md. Task marked "
        "metadata.completion_disputed=true; lead must re-complete "
        "intentionally to clear.",
        True,
    )]


def _who_phrase(actor: ActorIdentity) -> str:
    """How the non_lead_completion message names the completing actor.

    A cloud actor whose roster name and meta.json name disagree (source
    `unattributed`) is named by both claims, so the advisory frames neither.
    Both names already passed ``valid_name``.
    """
    if actor.name is not None:
        return f"teammate {actor.name!r}"
    if actor.dispute is not None:
        roster_name, meta_name = actor.dispute
        return (
            f"a teammate (identity disputed: roster says {roster_name!r}, "
            f"meta.json says {meta_name!r})"
        )
    return f"a teammate (name unresolved: {actor.source})"


def _owner_phrase(owner: str) -> str:
    """How the non_lead_completion message names the task's owner."""
    if not owner:
        return "after clearing its owner in the same call"
    shown = valid_name(owner)
    if shown is None:
        return f"owned by an owner that cannot be shown ({len(owner)} characters)"
    return f"owned by {shown!r}"


# ─── journal emit ────────────────────────────────────────────────────────────


def _journal_lifecycle_decision(
    input_data: dict,
    advisories: list[tuple[str, str]],
    *,
    actor: dict | None = None,
) -> None:
    """Emit a free-form 'lifecycle_decision' journal event. Best-effort —
    fail-open if journal append fails (matches existing append_event policy).

    Each advisory is a (rule, message) tuple; the journal records both the
    behavioral rule identifiers and the human-readable messages so
    downstream tooling can group by rule without parsing prose.

    ``actor`` (completions only) is the resolved actor view: role, source,
    name, agent_type, task_id, owner_match. It never holds agent_id,
    session ids or paths. Omitted from the event when None.
    """
    try:
        rules = [rule for rule, _ in advisories]
        messages = [msg for _, msg in advisories]
        extra = {"actor": actor} if actor is not None else {}
        event = make_event(
            "lifecycle_decision",
            tool_name=input_data.get("tool_name", ""),
            advisories_count=len(advisories),
            rules=rules,
            advisories=messages,
            verdict="advisory" if advisories else "allow",
            **extra,
        )
        # Bool captured (see append_event_checked): this is the per-invocation
        # decision record, so a dropped one reads downstream as a turn in which
        # the gate never ran at all.
        append_event_checked(event, "lifecycle_decision")
    except Exception:
        pass


def _extend_launch_records_on_claim(input_data: dict) -> None:
    """When a task is claimed, add it to its owner's live background-work records.

    Best-effort: any failure leaves the registry as it was and never changes
    this hook's output. The owner is read from the task on disk, never from
    the frame, because no actor id rides PostToolUse; the platform's task
    write has landed by the time this runs. The team comes from
    `frame_team_and_name`, because a separate-process teammate claiming its own
    task has no session context from which `get_team_name` could read it.
    """
    try:
        tool_input = input_data.get("tool_input")
        if input_data.get("tool_name") != "TaskUpdate" or not isinstance(tool_input, dict):
            return
        if tool_input.get("status") != "in_progress":
            return
        task_id = tool_input.get("taskId")
        if not task_id:
            return
        from shared.background_work import extend_records_for_claim, frame_team_and_name

        team_name, _name = frame_team_and_name(input_data)
        if not team_name:
            return
        task = read_task_json(str(task_id), team_name)
        owner = task.get("owner") if isinstance(task, dict) else None
        if not isinstance(owner, str) or not owner:
            return
        extend_records_for_claim(owner, task_id, team_name=team_name)
    except Exception:  # noqa: BLE001 — best-effort; the lifecycle verdict stands
        pass


# ─── main ────────────────────────────────────────────────────────────────────


def main() -> None:
    try:
        input_data = json.loads(sys.stdin.read(_STDIN_READ_MAX))
    except (json.JSONDecodeError, ValueError, RecursionError):
        # Malformed stdin, or JSON nested too deep to parse → no-op
        # (input-side failure is harness's domain).
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    if not isinstance(input_data, dict):
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    # Short-circuit on tools we don't care about (defensive — matcher should
    # already restrict to Agent|TaskCreate|TaskUpdate, but PostToolUse hooks can
    # be invoked from a co-located matcher entry alongside other tools).
    tool_name = input_data.get("tool_name", "")
    if tool_name not in ("Agent", "TaskCreate", "TaskUpdate"):
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    # Created before the try so the exception path can read it.
    decision: dict = {}
    try:
        # ORDERING IS LOAD-BEARING: init() must run BEFORE either branch below.
        # The frame gates below resolve the team through get_team_name(), and an
        # unpopulated context makes the topology leg unresolvable. The gate then
        # degrades SILENTLY to is_lead and a canonical-frame emit is lost with no
        # record. Do not move this call and do not make it lazy.
        pact_context.init(input_data)
        if tool_name == "Agent":
            advisories = _record_spawned_dispatches(input_data)
        else:
            advisories = evaluate_lifecycle(input_data, decision=decision)
    except Exception as e:  # noqa: BLE001 — runtime catch-all → advisory
        _emit_completion_handoff_after_failure(input_data, decision)
        _emit_load_failure_advisory("runtime", e, input_data)
        return  # unreachable; helper exits

    _extend_launch_records_on_claim(input_data)
    # A spawn that needed no advice leaves no decision row: every unnamed
    # subagent passes through here too.
    if advisories or tool_name != "Agent":
        _journal_lifecycle_decision(input_data, advisories, actor=decision.get("actor"))

    if not advisories:
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    output = {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": "\n\n".join(msg for _, msg in advisories),
        }
    }
    print(json.dumps(output))
    sys.exit(0)


if __name__ == "__main__":
    main()
