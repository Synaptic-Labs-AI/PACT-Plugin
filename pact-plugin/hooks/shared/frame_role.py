"""
Location: pact-plugin/hooks/shared/frame_role.py
Summary: Frame classification and the deferral report shared by the two
agent_handoff emit paths (agent_handoff_emitter.main and
task_lifecycle_gate._emit_lead_side_agent_handoff) for a fire that arrives
before the session context is persisted.
Used by: hooks/agent_handoff_emitter.py, hooks/task_lifecycle_gate.py.

The hooks print the line deferral_line() returns themselves: the livelock
guard scans registered hook files, not their imports, so a print hidden in
this module would be an emission sink the guard cannot see.
"""

from __future__ import annotations

from typing import Any

import shared.pact_context as pact_context
from shared.agent_handoff_marker import journal_task_id, report_safe
from shared.failure_log import append_failure

FRAME_LEAD = "lead"
FRAME_TEAMMATE = "teammate"
FRAME_UNKNOWN = "unknown"

DEFERRAL_PREFIX = "PACT handoff emit deferred:"
REASON_SESSION_CONTEXT_UNAVAILABLE = "session_context_unavailable"
DEFERRAL_CLASSIFICATION = "handoff_emit_deferred"


def classify_frame(input_data: dict[str, Any]) -> str:
    """lead | teammate | unknown for a hook frame with NO persisted context.

    lead     = is_lead(input_data) OR the stdin session_id equals some
               teams/*/config.json leadSessionId (in-process teammate, or a
               lead launched without --agent).
    teammate = no lead signal AND a non-blank stdin teammate_name.
    unknown  = anything else, including any error. Stdin does not identify
               such a frame as a PACT session (a lead started without --agent
               before its team config exists is one), so the callers print
               and log nothing for it.
    Never reads the context file. Never raises.
    """
    try:
        if pact_context.is_lead(input_data):
            return FRAME_LEAD
        session_id = input_data.get("session_id")
        if (
            isinstance(session_id, str)
            and session_id.strip()
            and pact_context.identity_matched_team(session_id)
        ):
            return FRAME_LEAD
        teammate_name = input_data.get("teammate_name")
        if isinstance(teammate_name, str) and teammate_name.strip():
            return FRAME_TEAMMATE
        return FRAME_UNKNOWN
    except Exception:
        return FRAME_UNKNOWN


def deferral_line(source: str, frame: str, task_id: object) -> str:
    """The one-line stderr record. Pure; never raises.

    The single rendering of task_id for both emit paths: report_safe over
    journal_task_id(task_id), the value both writers journal, or "unknown"
    when nothing printable remains. Pass the RAW id."""
    try:
        safe_id = report_safe(journal_task_id(task_id)) or "unknown"
    except Exception:
        safe_id = "unknown"
    return (
        f"{DEFERRAL_PREFIX} reason={REASON_SESSION_CONTEXT_UNAVAILABLE} "
        f"frame={frame} source={source} task_id={safe_id}"
    )


def note_deferral(
    source: str,
    frame: str,
    task_id: object,
    cwd: object = None,
    session_id: object = None,
) -> None:
    """Failure-log entry. Call it only from a frame whose agent_type is a
    PACT lead spelling (pact_context.is_lead); a frame classified lead by the
    team-config scan alone (an in-process teammate, or a lead launched
    without --agent) must not call it. A teammate or unknown frame writes
    nothing here either. Never raises. At most one entry per session, source
    and task_id while that entry is in the log: the dedupe key is the
    session_id, source and journal_task_id(task_id), untruncated, so repeated
    writes or completions of one task in one session log once. With no
    non-blank string session_id every call appends. Its one caller is the
    lead-side emit, after the eligibility checks.

    The failure log's source field names the session source, so it is left
    unset; the hook name is in the error text (source=<hook>)."""
    if frame != FRAME_LEAD:
        return
    try:
        dedupe_key = None
        if isinstance(session_id, str) and session_id.strip():
            dedupe_key = "\x00".join(
                (session_id, source, journal_task_id(task_id))
            )
        append_failure(
            classification=DEFERRAL_CLASSIFICATION,
            error=deferral_line(source, frame, task_id),
            cwd=cwd if isinstance(cwd, str) else None,
            dedupe_key=dedupe_key,
        )
    except Exception:
        pass
