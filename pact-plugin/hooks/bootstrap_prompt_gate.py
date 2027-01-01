#!/usr/bin/env python3
"""
Location: pact-plugin/hooks/bootstrap_prompt_gate.py
Summary: UserPromptSubmit hook that injects a bootstrap-first instruction
         alongside every user message until the bootstrap-complete marker exists.
Used by: hooks.json UserPromptSubmit hook (no matcher — fires on every prompt)

Layer 2 of the four-layer bootstrap gate enforcement (#401). On each user
message, checks for the session-scoped bootstrap-complete marker file:
  - Marker exists and the journal has a session_start → suppressOutput (zero
    tokens, sub-ms). The lead-recorded flag counts as a session_start when
    the recording could not append one; see _RECORDED_FLAG
  - No marker + PACT team-lead session (is_lead) → inject additionalContext instructing bootstrap.
    When the session journal has no session_start event (session_init did not
    record this lead), the instruction is prefixed with a lead note, and the
    lead is recorded here instead: see _record_unrecorded_lead
  - Marker exists but the journal has no session_start (the marker writer
    stamped first, in parallel on the same prompt) + team-lead → the lead note
    and the recording, with no bootstrap instruction
  - Non-PACT session (no context file) → no-op passthrough
  - Non-lead / plain primary frame (not is_lead) → no-op passthrough
    (NOT a teammate: teammates have no UserPromptSubmit-fire path)

SACROSANCT (post-#662 module-load fail-closed retrofit): module-load
failures emit an advisory `additionalContext` block at exit 0 —
UserPromptSubmit cannot
DENY the prompt itself, so the strongest signal we can send is to surface
the load-failure to the LLM via additionalContext so the user is informed
and the orchestrator persona can react. Runtime exceptions in gate logic
remain fail-OPEN (suppressOutput) because injecting bootstrap-required
text on a hook-side bug would mislead a healthy session into rebooting.

Input: JSON from stdin with hook_event_name, session_id, prompt, etc.
Output: JSON with hookSpecificOutput.additionalContext (inject case)
        or {"suppressOutput": true} (fast path / passthrough)
"""

from __future__ import annotations

# ─── stdlib first (used by _emit_load_failure_advisory BEFORE wrapped imports) ─
import json
import sys
from typing import NoReturn


def _safe_error_detail(error: BaseException) -> str:
    """Return ``"<TypeName>: <message>"`` for an exception, NEVER raising.

    A hostile exception whose ``__str__`` / ``__repr__`` raises (or a type
    whose ``__name__`` access raises) must not make the load-failure advisory
    itself raise while composing its message — that would defeat the
    fail-closed advisory's whole purpose. Each part is computed behind its own
    guard with a safe placeholder. stdlib-only (no wrapped imports) so it holds
    even when the module-load failure that triggered the advisory broke every
    wrapped import.
    """
    try:
        type_name = type(error).__name__
    except BaseException:  # noqa: BLE001 — hostile __name__; never propagate
        type_name = "UnprintableError"
    try:
        message = str(error)
    except BaseException:  # noqa: BLE001 — hostile __str__; never propagate
        message = "<error message unavailable: str(error) raised>"
    return f"{type_name}: {message}"


def _emit_load_failure_advisory(stage: str, error: BaseException) -> NoReturn:
    """Emit fail-closed advisory for module-load failure.

    UserPromptSubmit cannot DENY the prompt; the strongest available signal
    is `additionalContext` injection. Uses ONLY stdlib (json, sys) so it
    remains functional even when every wrapped import below fails. Audit
    anchor: hookEventName must be present in any structured output. The error
    detail is composed via _safe_error_detail so a hostile exception whose
    __str__ raises cannot make this advisory raise while emitting.
    """
    error_detail = _safe_error_detail(error)
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": (
                f"PACT bootstrap_prompt_gate {stage} failure — the hook "
                f"could not verify bootstrap state. {error_detail}. "
                f"Until this is resolved, you should invoke "
                'Skill("PACT:bootstrap") before any code-editing or agent '
                "dispatch action; the companion `bootstrap_gate` PreToolUse "
                "will block those tools fail-closed."
            ),
        }
    }))
    print(
        f"Hook load error (bootstrap_prompt_gate / {stage}): {error_detail}",
        file=sys.stderr,
    )
    sys.exit(0)


# ─── fail-closed wrapper around cross-package imports ───────────────────────
try:
    from pathlib import Path

    import shared.pact_context as pact_context
    from bootstrap_gate import is_marker_set
    from shared.constants import NO_TEAMMATE_RUNS
    # Stale-session detector moved to the shared/ leaf (single SSOT, also
    # consumed by dispatch_gate's deny-message self-diagnosis). Re-bound to the
    # historical module-private name so this module's existing call site and
    # the test suite that imports/monkeypatches
    # `bootstrap_prompt_gate._detect_stale_session_block` stay behavior-identical.
    from shared.stale_session import (
        detect_stale_session_block as _detect_stale_session_block,
    )
    from shared.session_journal import _journal_path_from
except BaseException as _module_load_error:  # noqa: BLE001 — fail-closed catch-all
    _emit_load_failure_advisory("module imports", _module_load_error)


_SUPPRESS_OUTPUT = json.dumps({
    "suppressOutput": True,
    "hookSpecificOutput": {"hookEventName": "UserPromptSubmit"},
})

_BOOTSTRAP_INSTRUCTION_TEMPLATE = (
    "REQUIRED: Before responding to this message, invoke "
    'Skill("PACT:bootstrap"). Code-editing tools (Edit, Write) and agent '
    "dispatch (Agent) are mechanically blocked until bootstrap completes. "
    "This loads your operating instructions, governance policy, and "
    "workflow protocols."
    "{session_dir_hint}"
)

_SESSION_DIR_HINT = (
    "\n\nPACT_SESSION_DIR={session_dir}"
)

# Prepended for a lead whose session journal has no session_start event.
# session_init writes that event only for a frame it treats as the lead, so a
# lead without one either was not recognised at SessionStart or did not reach
# the journal write. Not recognised: a fork without `--agent`, or a lead resumed
# without `--agent` whose own session dir no longer holds its context file
# (reaped after the TTL, or the project moved); each got the no-role notice.
# Did not reach the write: session_init raised, had no session id, or got input
# that did not parse; each got the ladder. The note is true in every case: its
# second and third sentences speak only of a notice, so they are vacuous where
# none was given. The third keeps the one part of the notice that stays true,
# which the bootstrap command reads to decide on the secretary. Keyed on the
# journal, not on the heal's return: the marker writer heals the same file in
# parallel and can win that race.
_NOT_TREATED_AS_LEAD_NOTE = (
    "This session is the PACT team-lead. Any startup notice saying it has no "
    "recognized agent role, or that PACT cannot dispatch specialist agents "
    "in this session, does not apply. "
    f'If that notice also says "{NO_TEAMMATE_RUNS}", that part is still true.\n\n'
)

# `_detect_stale_session_block` (and its `_RESUME_LINE_RE` /
# `_STALENESS_WARNING_TEMPLATE` constants) moved to shared/stale_session.py —
# the single SSOT now also consumed by dispatch_gate. The historical
# module-private name is re-bound at import time above so this module's call
# site and tests are behavior-identical.


def _journal_has_session_start(session_dir: str) -> bool:
    """True once the session journal holds a session_start event.

    Reads FORWARD and stops at the first one. Do not swap in the tail-window
    reader: session_start sits at the head of a recorded journal (session_init
    writes it as the session starts, this hook at the first prompt that
    records the lead), so a
    forward scan reads one line where a tail read would read the whole window
    and then fall back to a full scan. Only a journal with no session_start is
    read to the end, and that is an unrecorded lead, whose recording writes
    one. A line that does not parse is skipped, and a journal that cannot be
    read counts as having none.
    """
    try:
        with _journal_path_from(session_dir).open("rb") as journal:
            for line in journal:
                if b"session_start" not in line:
                    continue
                try:
                    if json.loads(line).get("type") == "session_start":
                        return True
                except (ValueError, AttributeError, RecursionError):
                    # RecursionError: a line nested deeper than the decoder
                    # can recurse. Uncaught, it would silence the gate.
                    continue
    except OSError:
        pass
    return False


# Left in the session dir by _record_unrecorded_lead when its session_start
# append fails (an unwritable journal). It counts as recorded, so the note and
# the block rewrite are not repeated after the recording; while it stands
# without a session_start, each lead prompt retries the append quietly.
_RECORDED_FLAG = "lead-recorded"

# Counts the recordings whose block rewrite failed in a way that may clear.
# At _MAX_TRANSIENT_ATTEMPTS the lead is recorded anyway, with the failure
# shown, so no failure can keep a session unrecorded for its whole life.
_ATTEMPTS_FILE = "lead-record-attempts"
_MAX_TRANSIENT_ATTEMPTS = 3


def _may_retry_recording(session_dir: str) -> bool:
    """Count one transient rewrite failure; True while the count is under the
    bound. An error reading or writing the count returns False, so the lead is
    recorded instead of retried. Never raises."""
    path = Path(session_dir) / _ATTEMPTS_FILE
    try:
        try:
            attempts = int(path.read_text(encoding="utf-8")) + 1
        except FileNotFoundError:
            attempts = 1
        path.write_text(str(attempts), encoding="utf-8")
    except (OSError, ValueError):
        return False
    return attempts < _MAX_TRANSIENT_ATTEMPTS


def _append_session_start(
    input_data: dict, session_dir: str, prev_session_dir: str | None = None,
) -> bool:
    """Append this lead's session_start (source "prompt"); True when it
    landed. Records prev_session_dir when it is set and is not this
    session's own dir, and the team the context file names. Never raises."""
    try:
        import os

        from shared.session_journal import append_event, make_event
        from shared.session_resume import _same_dir

        extra = {}
        if prev_session_dir and not _same_dir(prev_session_dir, session_dir):
            extra["prev_session_dir"] = prev_session_dir
        # The recorded name, which `team` below can already differ from.
        saved_team = pact_context.get_pact_context().get("team_name")
        if saved_team:
            extra["saved_team"] = saved_team
        return append_event(
            make_event(
                "session_start",
                team=pact_context.get_team_name(),
                session_id=str(input_data["session_id"]),
                project_dir=os.environ.get("CLAUDE_PROJECT_DIR", "") or os.getcwd(),
                worktree="",
                source="prompt",
                **extra,
            ),
            session_dir=session_dir,
        )
    except Exception:  # noqa: BLE001 — called after the block rewrite and on quiet retries
        return False


def _check_bootstrap_needed(input_data: dict) -> str | None:
    """Determine whether a bootstrap instruction should be injected.

    Returns the additionalContext string to inject, or None if the gate
    should be a no-op (marker exists and the session is recorded, non-PACT
    session, or a plain/non-lead primary frame — NOT a teammate; teammates
    never fire UserPromptSubmit).
    """
    # Initialize context (sets session-scoped path from input_data)
    pact_context.init(input_data)

    # Self-heal: re-create a MISSING context file (session_init crashed at
    # SessionStart) so this gate and downstream consumers can resolve the
    # session again. Total/never-raises; no-op unless lead frame + valid
    # session_id + file absent. Does NOT forge bootstrap completion — a
    # healed session still flows into the no-marker inject branch below.
    pact_context.heal_context_if_missing(input_data)

    session_dir = pact_context.get_session_dir()
    if not session_dir:
        # No session dir → non-PACT session or uninitialized context → no-op
        return None

    # Fast path: the marker is set AND the journal records this session →
    # suppress (zero tokens). The marker alone is not enough: the marker writer
    # runs in parallel on the same prompt and can stamp before this check, and
    # a lead session_init did not record would then never be recorded. The
    # journal test is a forward scan that stops at the head of a recorded
    # journal, so it stays sub-ms.
    #
    # Use the same safe-marker-check helper as the sibling
    # bootstrap_gate.py so both enforcement points share one safe-check
    # contract. The helper enforces leaf-symlink, ancestor-symlink, and
    # marker-content fingerprint defenses (post-#662).
    marker_set = is_marker_set(Path(session_dir))
    if marker_set and _journal_has_session_start(session_dir):
        return None

    # Lead-role gate (#878): only the team-lead drives the bootstrap ritual.
    # This is NOT a teammate discriminator: an Agent-spawned team teammate has
    # no UserPromptSubmit-fire path (it wakes via inbox delivery, which fires
    # no UserPromptSubmit in the recipient; the sender's SendMessage itself
    # does reach PreToolUse), so this event never carries a
    # teammate frame (empirically
    # confirmed by the discriminator audit). The guard ensures a plain /
    # non-PACT primary frame (agent_type absent → is_lead False) does not drive
    # bootstrap. Migrated from the negative `resolve_agent_name(...) != ""`
    # heuristic — which returned non-empty for BOTH lead spellings (Step-4
    # prefix-strip), so under tmux the lead itself took this non-lead bypass
    # branch — to the positive is_lead predicate keyed on the harness-set
    # agent_type directly.
    if not pact_context.is_lead(input_data):
        return None

    # Recorded: session_start in the journal (already known absent when the
    # marker is set), or the flag a recording leaves when that append failed.
    # Under the flag, retry the append quietly: no note, no rewrite, no output.
    recorded = not marker_set and _journal_has_session_start(session_dir)
    if not recorded and (Path(session_dir) / _RECORDED_FLAG).exists():
        _append_session_start(input_data, session_dir)
        recorded = True

    if marker_set:
        if recorded:
            return None
        # Bootstrap is complete but the journal has no session_start: record
        # this lead, with no bootstrap instruction. A recording whose rewrite
        # fails, or raises before it, in a way that may clear leaves no
        # session_start and no flag, so the next prompt retries it, up to
        # _MAX_TRANSIENT_ATTEMPTS.
        return _NOT_TREATED_AS_LEAD_NOTE.rstrip("\n") + _record_unrecorded_lead(
            input_data, session_dir
        )

    # Lead session, no marker → inject bootstrap instruction with session dir.
    instruction = _BOOTSTRAP_INSTRUCTION_TEMPLATE.format(
        session_dir_hint=_SESSION_DIR_HINT.format(session_dir=session_dir)
    )
    if recorded:
        # Recorded by session_init (or by an earlier prompt here): append the
        # staleness advisory (or "").
        return instruction + (_detect_stale_session_block(input_data) or "")
    # Not recorded: session_init's block, journal anchor, worktree record and
    # session values are missing or name another session, so record them now.
    # No staleness advisory: the block is replaced below.
    return (
        _NOT_TREATED_AS_LEAD_NOTE
        + instruction
        + _record_unrecorded_lead(input_data, session_dir)
    )


def _record_unrecorded_lead(input_data: dict, session_dir: str) -> str:
    """Record a lead session_init did not record; return what follows the
    instruction.

    Reached on a lead prompt with no session_start in the journal and no
    lead-recorded flag, whether or not the bootstrap marker is set. The
    session_start written here (or the flag, when that append fails) closes
    that branch, so this runs once per session. A run whose block rewrite
    fails, or raises before it, in a way that may clear (the lock held past
    its timeout, an I/O error) writes neither and returns "", so the note goes
    out alone and the next prompt runs this again. The third such failure
    records the lead anyway, with the failure shown (see
    _MAX_TRANSIENT_ATTEMPTS). A failure that says the path is unusable records
    the lead at once, with the failure shown. In order:

    1. If the project CLAUDE.md holds a Current Session block the parser
       finds, read it. When the block names another session, read that
       session's pause or refresh claim. Then replace the block with this
       session's values (every field can be stale: the session id, the team,
       or the Session dir of a project that moved). A file with no block (a
       copy in a fenced example is not one), and a missing file, are left
       alone: this never creates or migrates CLAUDE.md. A block the parser
       cannot place (a duplicate, a stray marker, an uncertain region) is not
       read and not rewritten; the rewrite's refusal, naming the line, is
       reported after the session values. A file that is not valid UTF-8 is
       left alone too, and the skip is reported the same way. A skip like
       these, which the next prompt would meet again, still records the lead.
    2. Record the worktree identity, as session_init does for a lead.
    3. Append session_start (source "prompt") and, when a claim was read,
       session_resumption_surfaced. Both follow every read above. When the
       session_start append fails (an unwritable journal), create the
       lead-recorded flag in its place; later prompts retry the append
       quietly.
       bootstrap_marker_writer leaves this lead's block alone until it sees a
       session_start, so whichever hook runs first, the old block is read
       before anything replaces it.

    Returns the session-value sentence, followed by the claim, on the run
    that records. A fork's transcript carries its parent's session values, so
    the sentence says that these replace them. Never raises: on any error it
    returns "", and the note and instruction still go out.
    """
    if pact_context._is_unknown_or_missing_session(input_data.get("session_id")):
        return ""
    try:
        # Imported here: this branch runs only until the lead is recorded, and
        # the modules below are not needed on any other prompt.
        import os

        from shared.claude_md_manager import (
            SESSION_END_MARKER,
            SESSION_START_MARKER,
            resolve_managed_document,
        )
        from shared.project_scope import (
            _record_worktree_identity,
            session_memory_root,
            unknown_root_status,
        )
        from shared.session_journal import append_event, make_event
        from shared.session_resume import (
            RESUMPTION_MARKER_MISSING_DIRECTIVE,
            TransientSessionInfoFailure,
            _extract_prev_session_dir,
            _session_block_refusal,
            check_resume_state,
            format_session_substitutions,
            session_info_failure,
            update_session_info,
        )
        from shared.claude_md_markers import State, parse
        from shared.stale_session import recorded_session_id

        session_id = str(input_data["session_id"])
        team = pact_context.get_team_name()
        plugin_root = pact_context.get_plugin_root()
        project_dir = os.environ.get("CLAUDE_PROJECT_DIR", "") or os.getcwd()
        # The session's block is read AND rewritten in its ONE managed
        # document (the main checkout's for a linked worktree), resolved from
        # ONE observation. Only a DECLARED anchor reads or rewrites a block: a
        # frame the platform handed no project dir rewrites nothing.
        #
        # AN UNKNOWN root means NO block read and NO rewrite, and it is
        # REPORTED with the cause and anchor of that same observation. The
        # journal recording below still runs; it is not project memory.
        session = session_memory_root()
        doc = None
        claim = None
        prev_session_dir = None
        block_status = None
        if session.declared:
            if session.cause is not None:
                block_status = unknown_root_status(
                    "Project CLAUDE.md",
                    session.cause,
                    session.anchor,
                    "the session block was not rewritten.",
                )
            else:
                doc = resolve_managed_document(session.root)
        try:
            if doc is not None:
                # Read-only here (markers and the Resume line are ASCII); the
                # rewrite below decodes strictly and skips a file that is not
                # UTF-8, reporting it in its status.
                content = (
                    doc.path.read_text(encoding="utf-8", errors="replace")
                    if doc.exists else ""
                )
                block = parse(content).find_block(
                    SESSION_START_MARKER, SESSION_END_MARKER
                )
                if block.state is State.FOUND and (
                    recorded_session_id(content) != session_id
                ):
                    prev_session_dir = _extract_prev_session_dir(
                        project_dir, doc=doc
                    )
                    # The block can name a session that came after this one and
                    # did nothing, so the claim can be this session's own.
                    claim = check_resume_state(
                        prev_session_dir, launch=True,
                        own_session_dir=session_dir,
                        # The recorded name, which `team` can already differ from.
                        own_saved_team=pact_context.get_pact_context().get("team_name"),
                    )
                if block.state not in (State.FOUND, State.ABSENT):
                    # Not read and not rewritten, and nothing is locked or
                    # written: the refusal names the line, after the values.
                    block_status = _session_block_refusal(block.reason)
                elif block.state is State.FOUND:
                    # NOTHING AFTER THIS REWRITE MAY RAISE. The claim above
                    # was read from the block this call replaces. A raise
                    # after it returns "" and drops the claim, and the retry
                    # (still no session_start) finds the block naming this
                    # session and reads no claim. Every later step fails soft.
                    # Adding one that can raise needs per-step handling that
                    # still returns the claim. A raise up to and inside this
                    # call is caught below and classified like its status.
                    block_status = update_session_info(
                        session_id, team, session_dir, plugin_root, doc=doc,
                    )
        except Exception as e:  # noqa: BLE001 — classified and bounded below
            block_status = session_info_failure(e)
        if isinstance(
            block_status, TransientSessionInfoFailure
        ) and _may_retry_recording(session_dir):
            # The block was not replaced and may be next time: record
            # nothing, so the next prompt reads the same block, claim and
            # all, and tries again. At the bound, fall through and record
            # with the failure shown, as a skip does.
            print(
                "bootstrap_prompt_gate: could not record this lead "
                f"session: {block_status}",
                file=sys.stderr,
            )
            return ""
        _record_worktree_identity(session_id, project_dir)
        if not _append_session_start(input_data, session_dir, prev_session_dir):
            # The journal is not writable: the flag stands in for
            # session_start, so this note and rewrite are not repeated.
            try:
                (Path(session_dir) / _RECORDED_FLAG).touch()
            except OSError:
                pass
        parts = [
            format_session_substitutions(
                team, session_dir, plugin_root, pact_context.get_lead_address(),
                session_id,
            )
            + " These replace any session values earlier in this conversation."
        ]
        if claim:
            parts.append(claim)
            if not append_event(
                make_event("session_resumption_surfaced"), session_dir=session_dir
            ):
                parts.append(RESUMPTION_MARKER_MISSING_DIRECTIVE)
        if block_status and (
            "skipped" in block_status.lower() or "failed" in block_status.lower()
        ):
            parts.append(block_status)
        return "\n\n" + "\n\n".join(parts)
    except Exception as e:  # noqa: BLE001 — never block the instruction
        print(
            f"bootstrap_prompt_gate: could not record this lead session: {e}",
            file=sys.stderr,
        )
        return ""


def main():
    try:
        input_data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError, RecursionError):
        # Malformed stdin → fail-open
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    try:
        instruction = _check_bootstrap_needed(input_data)
    except Exception:
        # Runtime exception in gate logic → fail-OPEN: injecting
        # bootstrap-required text on a hook-side bug would mislead a healthy
        # session. Module-load failures are handled separately (advisory) by
        # the module-load wrapper above.
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    if instruction:
        # hookEventName is required by the harness; missing it silently fails open
        output = {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": instruction,
            }
        }
        print(json.dumps(output))
    else:
        print(_SUPPRESS_OUTPUT)

    sys.exit(0)


if __name__ == "__main__":
    main()
