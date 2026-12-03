#!/usr/bin/env python3
"""Contain lead turns that make no progress on valid pending teachbacks.

Location: pact-plugin/hooks/acceptance_stall_gate.py
Used by: hooks.json as the first all-tool PreToolUse entry; the state shares
wait_filler_gate.py's locked per-session file. Acceptance and rejection remain
lead actions; this hook only counts non-resolution calls and stops the turn.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from shared import intentional_wait, pact_context, state_file, task_utils, wait_target
from shared.teachback_schema import validate_teachback_submit

_ALLOW_OUTPUT = json.dumps({"suppressOutput": True})
_MAX_NON_RESOLUTION = 3
_WAKE_FIELD = "acceptance_wake"
_SAFE_SESSION_ID = re.compile(r"[A-Za-z0-9_-]+")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TERMINAL_REASON = (
    "PACT acceptance-stall: ended this turn after 3 non-resolution calls "
    "with valid teachbacks awaiting acceptance. The denied call did not run. "
    "Accept or reject each pending teachback and send its paired wake."
)


class PendingTeachback(NamedTuple):
    task_id: str
    revision: int
    content_sha256: str
    owner: str


def _canonical_rejection(value: object, current_revision: int) -> bool:
    """True only for a complete rejection of the submission now on disk."""
    if not isinstance(value, dict):
        return False
    reason = value.get("reason")
    corrections = value.get("corrections")
    since = value.get("since")
    revision = value.get("revision_number")
    if not isinstance(reason, str) or not reason.strip():
        return False
    if not isinstance(corrections, list) or not corrections or not all(
        isinstance(item, str) and item.strip() for item in corrections
    ):
        return False
    if not isinstance(since, str) or not since.strip():
        return False
    try:
        parsed = datetime.fromisoformat(
            since[:-1] + "+00:00" if since.endswith("Z") else since
        )
    except ValueError:
        return False
    return (
        parsed.utcoffset() == timedelta(0)
        and isinstance(revision, int)
        and not isinstance(revision, bool)
        and revision == current_revision
    )


def _content_hash(submission: dict) -> str:
    canonical = json.dumps(submission, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def pending_teachbacks(
    store_team: str,
    member_team: str,
    *,
    tasks_base_dir: str | None = None,
) -> list[PendingTeachback]:
    """Return valid, rejection-current submissions awaiting lead acceptance."""
    pending = []
    for task in task_utils.iter_team_task_jsons(
        store_team, tasks_base_dir=tasks_base_dir
    ):
        owner = task.get("owner")
        if (
            task.get("status") != "in_progress"
            or not task_utils.is_teachback_subject(task.get("subject") or "")
            or not isinstance(owner, str)
            or not owner.strip()
            or intentional_wait.is_teachback_exempt(owner, member_team)
        ):
            continue
        metadata = task.get("metadata")
        if not isinstance(metadata, dict):
            continue
        submission = metadata.get("teachback_submit")
        if validate_teachback_submit(submission) is not None:
            continue
        raw_id = task.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)):
            continue
        task_id = str(raw_id).strip()
        if not task_id:
            continue
        revision = wait_target.revision_number(metadata.get("revision_number"))
        if _canonical_rejection(metadata.get("teachback_rejection"), revision):
            continue
        pending.append(PendingTeachback(
            task_id, revision, _content_hash(submission), owner
        ))
    return sorted(pending)


def _entries(pending: list[PendingTeachback]) -> list[list[object]]:
    return [
        [entry.task_id, entry.revision, entry.content_sha256]
        for entry in sorted(pending)
    ]


def _signature(pending: list[PendingTeachback]) -> str:
    return json.dumps(_entries(pending), separators=(",", ":"))


def is_resolution(
    tool_name: str,
    tool_input: object,
    pending: list[PendingTeachback],
) -> bool:
    """Admit only a canonical accept/reject write to a pending gate."""
    if tool_name != "TaskUpdate" or not isinstance(tool_input, dict):
        return False
    task_id = tool_input.get("taskId")
    if isinstance(task_id, bool) or not isinstance(task_id, (str, int)):
        return False
    task_id = str(task_id).strip()
    entry = next((item for item in pending if item.task_id == task_id), None)
    if entry is None:
        return False
    if tool_input.get("status") == "completed":
        return True
    metadata = tool_input.get("metadata")
    return isinstance(metadata, dict) and _canonical_rejection(
        metadata.get("teachback_rejection"), entry.revision
    )


def _valid_stall(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    count = value.get("count")
    stopped = value.get("stopped")
    return (
        value.get("version") == 1
        and isinstance(value.get("team"), str)
        and bool(value["team"])
        and isinstance(value.get("signature"), str)
        and bool(value["signature"])
        and isinstance(count, int)
        and not isinstance(count, bool)
        and 0 <= count <= _MAX_NON_RESOLUTION
        and isinstance(stopped, bool)
        and (not stopped or (count == _MAX_NON_RESOLUTION and value["signature"]))
    )


def advance_stall(
    current: object,
    *,
    team: str,
    signature: str,
) -> tuple[dict, bool]:
    """Advance one non-resolution call, returning the new state and verdict."""
    if current is not None and not _valid_stall(current):
        raise ValueError("corrupt acceptance_stall state")
    if (
        current is None
        or current["team"] != team
        or current["signature"] != signature
    ):
        current = {
            "version": 1,
            "team": team,
            "signature": signature,
            "count": 0,
            "stopped": False,
        }
    elif current["stopped"]:
        return dict(current), True
    new = dict(current)
    new["count"] = min(_MAX_NON_RESOLUTION, current["count"] + 1)
    new["stopped"] = new["count"] >= _MAX_NON_RESOLUTION
    return new, new["stopped"]


def _diagnostic(stage: str, error: object) -> None:
    detail = " ".join(str(error).split())[:300]
    print(f"acceptance_stall_gate: {stage}: {detail}", file=sys.stderr)


def _update_state(frame: dict, apply):
    session_id = frame.get("session_id")
    if not isinstance(session_id, str) or not _SAFE_SESSION_ID.fullmatch(session_id):
        raise ValueError("missing or unsafe session_id")
    config_root = os.environ.get("CLAUDE_CONFIG_DIR")
    if not config_root:
        raise ValueError("CLAUDE_CONFIG_DIR is unset")
    agent_type = frame.get("agent_type")
    agent_key = agent_type if isinstance(agent_type, str) else ""
    root = Path(config_root)
    path = root / "pact-filler-state" / f"{session_id}.json"

    def locked_apply(text: str):
        data = json.loads(text) if text else {}
        if not isinstance(data, dict):
            raise ValueError("filler state is not an object")
        section = data.get(agent_key, {})
        if not isinstance(section, dict):
            raise ValueError("agent state section is not an object")
        return apply(data, section, agent_key)

    return state_file.locked_update(path, locked_apply, root, timeout=2.0)


def _record_decision(
    frame: dict,
    team: str,
    pending: list[PendingTeachback],
    tool_input: dict,
) -> None:
    # A sibling credit keeps decision/wake bookkeeping from changing the latch.
    # It becomes usable only after the decision is visible in the task store.
    task_id = str(tool_input["taskId"]).strip()
    entry = next(item for item in pending if item.task_id == task_id)
    credit = {
        "team": team,
        "signature": _signature(pending),
        "task_id": entry.task_id,
        "revision": entry.revision,
        "content_sha256": entry.content_sha256,
        "owner": entry.owner,
        "decision": (
            "accepted" if tool_input.get("status") == "completed" else "rejected"
        ),
    }

    def apply(data: dict, section: dict, agent_key: str):
        if section.get(_WAKE_FIELD) == credit:
            return json.dumps(data), False, None
        new_data = dict(data)
        new_section = dict(section)
        new_section[_WAKE_FIELD] = credit
        new_data[agent_key] = new_section
        return json.dumps(new_data), True, None

    _update_state(frame, apply)


def _credit_shape(credit: object) -> bool:
    if not isinstance(credit, dict):
        return False
    if credit.get("decision") not in ("accepted", "rejected"):
        return False
    if any(
        not isinstance(credit.get(field), str) or not credit[field]
        for field in ("team", "signature", "task_id", "owner")
    ):
        return False
    revision = credit.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        return False
    if not _SHA256.fullmatch(credit.get("content_sha256", "")):
        return False
    message_hash = credit.get("message_sha256")
    return message_hash is None or (
        isinstance(message_hash, str) and bool(_SHA256.fullmatch(message_hash))
    )


def _decision_observed(team: str, credit: dict) -> bool:
    for task in task_utils.iter_team_task_jsons(team):
        if str(task.get("id")).strip() != credit["task_id"]:
            continue
        if task.get("owner") != credit["owner"]:
            return False
        if credit["decision"] == "accepted":
            return task.get("status") == "completed"
        metadata = task.get("metadata")
        if not isinstance(metadata, dict):
            return False
        revision = wait_target.revision_number(metadata.get("revision_number"))
        return _canonical_rejection(metadata.get("teachback_rejection"), revision)
    return False


def _wake_message_hash(
    team: str,
    pending: list[PendingTeachback],
    tool_input: object,
    credit: object,
) -> str | None:
    """Return the wake's hash only after its decision is visible on disk."""
    if not _credit_shape(credit) or not isinstance(tool_input, dict):
        return None
    if credit["team"] != team or tool_input.get("to") != credit["owner"]:
        return None
    message = tool_input.get("message")
    if not isinstance(message, str) or not message.strip():
        return None
    task_reference = re.compile(rf"\bTask #{re.escape(credit['task_id'])}\b")
    if task_reference.search(message) is None:
        return None
    digest = hashlib.sha256(message.encode("utf-8")).hexdigest()
    if credit.get("message_sha256") not in (None, digest):
        return None
    try:
        before = json.loads(credit["signature"])
        if not isinstance(before, list):
            return None
        expected = list(before)
        expected.remove([
            credit["task_id"], credit["revision"], credit["content_sha256"]
        ])
    except (ValueError, TypeError):
        return None
    if expected != _entries(pending) or not _decision_observed(team, credit):
        return None
    return digest


def _advance_persisted(
    frame: dict,
    team: str,
    signature: str,
    *,
    pending: list[PendingTeachback] | None = None,
    wake_input: object = None,
) -> bool:
    def apply(data: dict, section: dict, agent_key: str):
        if wake_input is not None:
            credit = section.get(_WAKE_FIELD)
            digest = _wake_message_hash(team, pending or [], wake_input, credit)
            if digest is not None:
                if credit.get("message_sha256") == digest:
                    return json.dumps(data), False, False
                new_data = dict(data)
                new_section = dict(section)
                new_credit = dict(credit)
                new_credit["message_sha256"] = digest
                new_section[_WAKE_FIELD] = new_credit
                new_data[agent_key] = new_section
                return json.dumps(new_data), True, False
            if not pending:
                return json.dumps(data), False, False

        current = section.get("acceptance_stall")
        new, terminal = advance_stall(current, team=team, signature=signature)
        if new == current:
            return json.dumps(data), False, terminal
        new_data = dict(data)
        new_section = dict(section)
        new_section["acceptance_stall"] = new
        new_data[agent_key] = new_section
        return json.dumps(new_data), True, terminal

    return _update_state(frame, apply)


def _terminal() -> None:
    print(json.dumps({
        "continue": False,
        "stopReason": _TERMINAL_REASON,
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": _TERMINAL_REASON,
        },
    }))


def main() -> int:
    try:
        try:
            frame = json.load(sys.stdin)
        except (ValueError, OSError) as error:
            _diagnostic("stdin", error)
            print(_ALLOW_OUTPUT)
            return 0
        if not isinstance(frame, dict) or frame.get("hook_event_name") != "PreToolUse":
            print(_ALLOW_OUTPUT)
            return 0
        role = pact_context.classify_session_role(frame)
        if role == "teammate":
            print(_ALLOW_OUTPUT)
            return 0
        identity = wait_target.wait_identity(frame)
        if not identity.store_team:
            print(_ALLOW_OUTPUT)
            return 0
        if role != "lead" and not pact_context.is_lead_session_frame(
            frame, identity.member_team
        ):
            print(_ALLOW_OUTPUT)
            return 0
        pending = pending_teachbacks(identity.store_team, identity.member_team)
        tool_name = frame.get("tool_name", "")
        tool_input = frame.get("tool_input")
        if is_resolution(tool_name, tool_input, pending):
            _record_decision(frame, identity.store_team, pending, tool_input)
            print(_ALLOW_OUTPUT)
            return 0
        if not pending and not (
            tool_name == "SendMessage" and isinstance(tool_input, dict)
        ):
            print(_ALLOW_OUTPUT)
            return 0
        terminal = _advance_persisted(
            frame,
            identity.store_team,
            _signature(pending),
            pending=pending,
            wake_input=tool_input if tool_name == "SendMessage" else None,
        )
        if terminal:
            _terminal()
        else:
            print(_ALLOW_OUTPUT)
        return 0
    except Exception as error:  # noqa: BLE001 — an all-tool gate must fail open
        _diagnostic("containment", error)
        print(_ALLOW_OUTPUT)
        return 0


if __name__ == "__main__":
    sys.exit(main())
