#!/usr/bin/env python3
"""Contain lead turns that make no progress on valid pending teachbacks.

Location: pact-plugin/hooks/acceptance_stall_gate.py
Used by: hooks.json as an all-tool PreToolUse entry; the state shares
wait_filler_gate.py's locked per-session file. Acceptance and rejection remain
lead actions; this hook only counts non-resolution calls and stops the turn.

Never counted, whichever teachback is pending: the lead's completion-authority
work on any task a teammate owns (the write that completes or rejects it or
records the review in its metadata, the paired wake, one read of the task's
file). A pending task file that cannot be read is not a change of the pending
set, so it neither clears the stop nor restarts the count.

The hook runs on every tool call of every session, so a frame of another event,
an uncounted tool, a frame whose agent_type is not a lead spelling, or a frame
with no agent_type in a session that can resolve no team exits before the
shared package is imported. A frame with a lead agent_type, or an untyped one
in a session that may resolve a team, pays for that import; that includes a
wrapper call, which is allowed either way but is told when the stop is in force.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from typing import NamedTuple

_ALLOW_OUTPUT = json.dumps({"suppressOutput": True})
_MAX_NON_RESOLUTION = 3
_WAKE_FIELD = "acceptance_wakes"
_READ_FIELD = "acceptance_reads"
_MAX_WAKE_CREDITS = 64
_MAX_NAMED_PENDING = 8
_SAFE_SESSION_ID = re.compile(r"[A-Za-z0-9_-]+")
_SHA256 = re.compile(r"[0-9a-f]{64}")
# Mirrors shared.pact_context.LEAD_AGENT_TYPES so a teammate frame exits before
# the shared package is imported; a test pins the two together.
_LEAD_AGENT_TYPES = frozenset({"PACT:pact-orchestrator", "pact-orchestrator"})
# Never counted and never denied. AskUserQuestion hands control to the user and
# ToolSearch loads a tool definition (the accept/reject tool itself may need
# loading).
_UNCOUNTED_TOOLS = frozenset({"AskUserQuestion", "ToolSearch"})
# Wrappers, also never counted and never denied: each tool call made inside one
# fires its own frame and is judged there, the harness adds Poll calls the lead
# did not choose, and a lead that reaches every tool through a wrapper could
# decide nothing if the wrapper were denied. A lead that only polls, or runs
# scripts that call no tool, would then never be told anything, so a wrapper
# call is allowed with a notice of what is pending once the stop is in force,
# or once two wrapper calls have passed with the pending set unchanged.
_WRAPPER_TOOLS = frozenset({"REPL", "Poll"})
_WRAPPER_FIELD = "acceptance_wrappers"
_SILENT_WRAPPER_CALLS = _MAX_NON_RESOLUTION - 1
_DECISIONS = ("accepted", "rejected", "deleted")
# The documented shell spelling of the config root, as a pattern: it is matched
# against a command the lead typed and is never shown to anyone.
_SHELL_ROOT_PATTERN = r"\$\{CLAUDE_CONFIG_DIR:-\$HOME/\.claude\}"


class PendingTeachback(NamedTuple):
    task_id: str
    revision: int
    content_sha256: str
    owner: str


class TaskRecord(NamedTuple):
    """A task a teammate owns, as the store shows it. content_sha256 is ""
    when the task carries no teachback and no HANDOFF."""
    owner: str
    revision: int
    status: object
    metadata: dict
    content_sha256: str


class AuthorityWrite(NamedTuple):
    """A lead write to a teammate's task. decision is "" for a write that
    decides nothing (an audit note, a repaired payload)."""
    task_id: str
    owner: str
    revision: int
    decision: str


def _config_root() -> str:
    """Mirrors shared.paths.get_claude_config_dir so the early exit does not
    import the shared package; a test pins the two together."""
    raw = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    home = os.path.expanduser("~")
    if not raw:
        return os.path.join(home, ".claude")
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return os.path.join(home, raw[2:])
    return raw


def may_resolve_a_team(frame: dict) -> bool:
    """Standard-library superset of the routes by which the lead's own frame
    resolves a team (shared.background_work.frame_team_and_name): a session
    context file, the frame's own team_name, or a teammate-registry row.
    False means no store can resolve, so nothing could be counted. Any doubt
    answers True and the full check runs. The name@team agent_id route is
    left out because no hook may read agent_id to decide a role: a frame whose
    only team route is its agent_id exits uncounted, and an untyped frame that
    resolves by one of the three routes is counted as the lead whether or not
    it carries an agent_id."""
    if isinstance(frame.get("team_name"), str):
        return True
    session_id = frame.get("session_id")
    if not session_id:
        return False
    if not isinstance(session_id, str) or not _SAFE_SESSION_ID.fullmatch(session_id):
        return True
    try:
        sessions = os.path.join(_config_root(), "pact-sessions")
        try:
            registry_path = os.path.join(sessions, ".teammate-registry.jsonl")
            with open(registry_path, encoding="utf-8") as registry:
                if session_id in registry.read():
                    return True
        except FileNotFoundError:
            pass
        with os.scandir(sessions) as slugs:
            return any(
                os.path.exists(os.path.join(
                    slug.path, session_id, "pact-session-context.json"
                ))
                for slug in slugs
            )
    except FileNotFoundError:
        return False
    except Exception:  # noqa: BLE001 — doubt runs the full check
        return True


def _task_id(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    return str(value).strip()


def _content_hash(submission: dict) -> str:
    canonical = json.dumps(submission, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def pending_teachbacks(
    store_team: str,
    member_team: str,
    *,
    tasks_base_dir: str | None = None,
) -> list[PendingTeachback]:
    """Return valid submissions awaiting lead acceptance.

    A submission the lead already rejected is selected by the same predicate
    the watcher and the teammate use, so the two sides agree on that state.
    """
    from shared import task_utils

    return _pending_among(
        task_utils.iter_team_task_jsons(store_team, tasks_base_dir=tasks_base_dir),
        member_team,
    )


def _pending_among(tasks, member_team: str) -> list[PendingTeachback]:
    from shared import intentional_wait, task_utils, wait_target
    from shared.teachback_schema import validate_teachback_submit

    pending = []
    for task in tasks:
        owner = task.get("owner")
        if (
            task.get("status") != "in_progress"
            or not task_utils.is_teachback_subject(task.get("subject"))
            or not isinstance(owner, str)
            or not owner.strip()
            or intentional_wait.is_teachback_exempt(owner, member_team)
            or not wait_target.teachback_submit_present(task)
        ):
            continue
        metadata = task["metadata"]
        submission = metadata.get("teachback_submit")
        if validate_teachback_submit(submission) is not None:
            continue
        task_id = _task_id(task.get("id"))
        if not task_id:
            continue
        revision = wait_target.revision_number(metadata.get("revision_number"))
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


def _rejection_current(rejection: object, revision: int) -> bool:
    """True for a rejection record the watcher honours for this revision."""
    from shared import wait_target

    return isinstance(rejection, dict) and (
        wait_target.revision_number(rejection.get("revision_number")) >= revision
    )


def teammate_tasks(tasks, pending: list[PendingTeachback]) -> dict[str, TaskRecord]:
    """Every task a teammate owns, by id. A pending gate whose file cannot be
    read right now is kept as the stall record has it."""
    from shared import pact_context, wait_target

    owned = {}
    for task in tasks:
        task_id = _task_id(task.get("id"))
        owner = task.get("owner")
        if (
            not task_id
            or not isinstance(owner, str)
            or not owner.strip()
            or owner.strip() in pact_context.LEAD_ADDRESSES
        ):
            continue
        metadata = task.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        deliverable = next(
            (
                metadata[key]
                for key in ("teachback_submit", "handoff")
                if isinstance(metadata.get(key), dict) and metadata[key]
            ),
            None,
        )
        owned[task_id] = TaskRecord(
            owner,
            wait_target.revision_number(metadata.get("revision_number")),
            task.get("status"),
            metadata,
            _content_hash(deliverable) if deliverable is not None else "",
        )
    for entry in pending:
        owned.setdefault(entry.task_id, TaskRecord(
            entry.owner, entry.revision, None, {}, entry.content_sha256
        ))
    return owned


def authority_write(
    tool_name: object,
    tool_input: object,
    owned: dict[str, TaskRecord],
    pending: list[PendingTeachback],
) -> AuthorityWrite | None:
    """The lead's completion-authority write this TaskUpdate makes to a
    teammate's task, or None. Completing the task, writing a rejection, and
    deleting a pending teachback task are decisions; any other metadata write
    (an audit record, a repaired payload) decides nothing and is still the
    lead's work on that task. A call that would change nothing in the store
    is not one: the same write repeated is an ordinary call."""
    if tool_name != "TaskUpdate" or not isinstance(tool_input, dict):
        return None
    task_id = _task_id(tool_input.get("taskId"))
    record = owned.get(task_id)
    if record is None:
        return None
    status = tool_input.get("status")
    metadata = tool_input.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    decision = ""
    if status == "completed" and record.status != "completed":
        decision = "accepted"
    elif status == "deleted" and any(entry.task_id == task_id for entry in pending):
        decision = "deleted"
    elif any(
        _rejection_current(metadata.get(key), record.revision)
        and metadata[key] != record.metadata.get(key)
        for key in ("teachback_rejection", "handoff_rejection")
    ):
        decision = "rejected"
    if decision or any(
        value != record.metadata.get(key) for key, value in metadata.items()
    ):
        return AuthorityWrite(task_id, record.owner, record.revision, decision)
    return None


def _names_pending_owner(
    target: object, pending: list[PendingTeachback], team: str
) -> bool:
    """True iff `target` is a pending gate's owner under a spelling this hook
    can attribute: the bare name, the agent id the team config records for
    that member, or the in-process agent id built from the name. Any other id
    (a background-task id, for one) cannot be tied to a member here."""
    if not isinstance(target, str):
        return False
    target = target.strip()
    owners = {entry.owner.strip() for entry in pending}
    if target in owners or any(
        re.fullmatch(re.escape(f"a{owner}-") + "[0-9a-f]{16}", target)
        for owner in owners
    ):
        return True
    from shared import pact_context

    return any(
        isinstance(member.get("name"), str)
        and member["name"] in owners
        and member.get("agentId") == target
        for member in pact_context.iter_team_members(team)
    )


def is_owner_stop(
    tool_name: object,
    tool_input: object,
    pending: list[PendingTeachback],
    team: str = "",
) -> bool:
    """True for a shutdown request or a stop aimed at a pending gate's owner."""
    if not isinstance(tool_input, dict):
        return False
    if tool_name == "TaskStop":
        target = tool_input.get("task_id") or tool_input.get("shell_id")
    elif tool_name == "SendMessage":
        message = tool_input.get("message")
        if not isinstance(message, dict) or message.get("type") != "shutdown_request":
            return False
        target = tool_input.get("to")
    else:
        return False
    return _names_pending_owner(target, pending, team)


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
        and (not stopped or count == _MAX_NON_RESOLUTION)
    )


def advance_stall(
    current: object,
    *,
    team: str,
    signature: str,
    owners: dict | None = None,
) -> tuple[dict, bool]:
    """Advance one non-resolution call, returning the new state and verdict.

    A missing or invalid record, another team's, or another pending set's
    starts a new episode. A record already at the bound stays there.
    """
    if (
        not _valid_stall(current)
        or current["team"] != team
        or current["signature"] != signature
    ):
        current = {
            "version": 1,
            "team": team,
            "signature": signature,
            "count": 0,
            "stopped": False,
            # Who owns each pending task, for a file that turns unreadable.
            "owners": owners or {},
        }
    new = dict(current)
    new["count"] = min(_MAX_NON_RESOLUTION, current["count"] + 1)
    new["stopped"] = new["count"] >= _MAX_NON_RESOLUTION
    return new, new["stopped"]


def _fail_open(stage: str, error: object) -> None:
    """Allow the call and say so where the user can see it."""
    detail = " ".join(str(error).split())[:300]
    text = f"acceptance_stall_gate: {stage}: {detail}"
    print(text, file=sys.stderr)
    print(json.dumps({
        "suppressOutput": True,
        "systemMessage": (
            f"PACT {text} (this call ran without the acceptance-stall check)"
        ),
    }))


def _agent_key(frame: dict) -> str:
    agent_type = frame.get("agent_type")
    return agent_type if isinstance(agent_type, str) else ""


def _update_state(frame: dict, apply):
    from shared import state_file
    from shared.paths import get_claude_config_dir

    session_id = frame.get("session_id")
    if not isinstance(session_id, str) or not _SAFE_SESSION_ID.fullmatch(session_id):
        raise ValueError("missing or unsafe session_id")
    agent_key = _agent_key(frame)
    root = get_claude_config_dir()
    path = root / "pact-filler-state" / f"{session_id}.json"

    def locked_apply(text: str):
        # A file or section that is not an object holds nothing to keep: it
        # reads as empty and the next write replaces it.
        try:
            data = json.loads(text)
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        section = data.get(agent_key)
        if not isinstance(section, dict):
            section = {}
        return apply(data, section, agent_key)

    return state_file.locked_update(path, locked_apply, root, timeout=2.0)


def _with_section_key(data: dict, section: dict, agent_key: str, key: str, value):
    new_data = dict(data)
    new_section = dict(section)
    new_section[key] = value
    new_data[agent_key] = new_section
    return json.dumps(new_data)


def _credits(section: dict) -> dict:
    value = section.get(_WAKE_FIELD)
    return dict(value) if isinstance(value, dict) else {}


def _record_decision(frame: dict, team: str, entry: AuthorityWrite) -> None:
    # One credit per decided task, granted when the decision's frame is seen,
    # so the paired wake is not counted whether or not the task store shows
    # the decision yet. A wake whose frame arrives before its decision's
    # frame has no credit and is counted.
    credit = {
        "team": team,
        "owner": entry.owner,
        "revision": entry.revision,
        "decision": entry.decision,
    }

    def apply(data: dict, section: dict, agent_key: str):
        credits = _credits(section)
        if credits.get(entry.task_id) == credit:
            return json.dumps(data), False, None
        credits.pop(entry.task_id, None)
        credits[entry.task_id] = credit
        while len(credits) > _MAX_WAKE_CREDITS:
            del credits[next(iter(credits))]
        return (
            _with_section_key(data, section, agent_key, _WAKE_FIELD, credits),
            True,
            None,
        )

    _update_state(frame, apply)


def _credit_shape(credit: object) -> bool:
    if not isinstance(credit, dict) or credit.get("decision") not in _DECISIONS:
        return False
    if any(
        not isinstance(credit.get(field), str) or not credit[field]
        for field in ("team", "owner")
    ):
        return False
    revision = credit.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        return False
    message_hash = credit.get("message_sha256")
    return message_hash is None or (
        isinstance(message_hash, str) and bool(_SHA256.fullmatch(message_hash))
    )


def _decision_uncontradicted(team: str, task_id: str, credit: dict) -> bool:
    """False when the store shows the credited decision cannot stand: the task
    has another owner, or an accepted or rejected task has no record. A task
    still in its undecided state passes, because the wake's frame may be seen
    before the decision is written."""
    from shared import task_utils

    if credit["decision"] == "deleted":
        return True
    for task in task_utils.iter_team_task_jsons(team):
        if _task_id(task.get("id")) == task_id:
            return task.get("owner") == credit["owner"]
    return False


def _matching_wake(
    team: str, tool_input: object, credits: dict
) -> tuple[str, str] | None:
    """The credited task this message wakes and the message hash, or None.

    A wake goes to the decided task's owner, names the task ("Task #<id>"; the
    hash or the space may be left out, not both) and follows a decision whose frame this hook saw.
    Once a wake is recorded, only the same message again is credited, so a
    retry after a send failure stays free.
    """
    if not isinstance(tool_input, dict):
        return None
    recipient = tool_input.get("to")
    message = tool_input.get("message")
    if (
        not isinstance(recipient, str)
        or not isinstance(message, str)
    ):
        return None
    digest = hashlib.sha256(message.encode("utf-8")).hexdigest()
    for task_id, credit in credits.items():
        if (
            not _credit_shape(credit)
            or credit["team"] != team
            or credit["owner"].strip() != recipient.strip()
            or credit.get("message_sha256") not in (None, digest)
        ):
            continue
        # A separator is required: "task101" or "task101.json" is not a wake.
        reference = rf"\btask(?:\s*#|\s+){re.escape(task_id)}\b"
        if re.search(reference, message, re.IGNORECASE) is None:
            continue
        if _decision_uncontradicted(team, task_id, credit):
            return task_id, digest
    return None


def _without_answered_credits(credits: dict, team: str, tool_input: object) -> dict:
    """The credits left after a message that is not a credited wake: those of
    its recipient whose wake was already sent are retired, so that wake's text
    stops being free once the lead has moved on to another message. A credit
    whose wake was never sent is kept."""
    recipient = tool_input.get("to") if isinstance(tool_input, dict) else None
    if not isinstance(recipient, str):
        return credits
    return {
        task_id: credit
        for task_id, credit in credits.items()
        if not (
            _credit_shape(credit)
            and credit["team"] == team
            and credit["owner"].strip() == recipient.strip()
            and credit.get("message_sha256") is not None
        )
    }


def _recipient_name(tool_input: object, teams: tuple[str, ...]) -> object:
    """The message with its recipient as a bare member name: "name@team" for
    one of this lead's own team names is the same member."""
    recipient = tool_input.get("to") if isinstance(tool_input, dict) else None
    if not isinstance(recipient, str):
        return tool_input
    name = recipient.strip()
    for team in teams:
        if name.endswith("@" + team):
            return dict(tool_input, to=name[: -len(team) - 1])
    return tool_input


def _unsent_wakes(credits: dict, team: str, tool_input: object) -> list[str]:
    """The decided tasks of this message's recipient whose wake is unsent and
    whose owner has not yet drawn the near-miss notice: one notice per
    decision, so it does not follow every later message to that owner."""
    recipient = tool_input.get("to") if isinstance(tool_input, dict) else None
    if not isinstance(recipient, str):
        return []
    return [
        task_id
        for task_id, credit in credits.items()
        if _credit_shape(credit)
        and credit["team"] == team
        and credit["owner"].strip() == recipient.strip()
        and credit.get("message_sha256") is None
        and not credit.get("noticed")
        and _decision_uncontradicted(team, task_id, credit)
    ]


def near_miss_notice(recipient: object, task_ids: list[str]) -> str:
    """What to tell the lead about a counted message to an owner whose wake is
    still unsent: the form a wake has to take."""
    owner = " ".join(str(recipient).split())[:60]
    named = ", ".join(f"Task #{task_id[:40]}" for task_id in task_ids[:3])
    return (
        f"PACT acceptance-stall: this message to {owner} is not the paired "
        f"wake for {named} and was counted as a non-resolution call. A wake "
        "is a SendMessage whose recipient is the task owner's name and whose "
        'message is plain text naming the task as "Task #<id>"; in that form '
        "it is not counted."
    )


def deliverable_read(
    tool_name: object,
    tool_input: object,
    owned: dict[str, TaskRecord],
    team: str,
) -> str | None:
    """The teammate task whose own file this call reads, when that task
    carries a teachback or a HANDOFF, or None: a Read of that file, or exactly
    the documented cat "<file>" | jq .metadata.teachback_submit (or
    .metadata.handoff). The id is matched as a bare word, so no id that would
    need quoting inside the double quotes can pass."""
    if not isinstance(tool_input, dict) or tool_name not in ("Read", "Bash"):
        return None
    from shared.paths import get_claude_config_dir

    root = str(get_claude_config_dir())
    task_id = None
    if tool_name == "Read":
        target = tool_input.get("file_path")
        if isinstance(target, str) and target.endswith(".json"):
            real = os.path.realpath(target)
            if os.path.dirname(real) == os.path.realpath(f"{root}/tasks/{team}"):
                task_id = os.path.basename(real)[: -len(".json")]
    else:
        command = tool_input.get("command")
        roots = [_SHELL_ROOT_PATTERN]
        if not set(root) & set('"$`\\\n'):
            roots.append(re.escape(root))
        match = isinstance(command, str) and re.fullmatch(
            r'\s*cat\s+"(?:' + "|".join(roots) + ")"
            + re.escape(f"/tasks/{team}/")
            + r'''(?P<id>[A-Za-z0-9_-]+)\.json"\s*\|\s*jq\s+(?P<q>'?)'''
            + r"\.metadata\.(?:teachback_submit|handoff)(?P=q)\s*",
            command,
        )
        if match:
            task_id = match.group("id")
    record = owned.get(task_id)
    return task_id if record is not None and record.content_sha256 else None


def _claim_read(frame: dict, owned: dict[str, TaskRecord], task_id: str) -> bool:
    """Record the one uncounted read of this submission; False when it was
    already used, so repeated reads are counted like any other call."""
    current = [
        [item, record.revision, record.content_sha256]
        for item, record in owned.items()
    ]
    key = [task_id, owned[task_id].revision, owned[task_id].content_sha256]

    def apply(data: dict, section: dict, agent_key: str):
        used = section.get(_READ_FIELD)
        used = [item for item in used if item in current] if isinstance(used, list) else []
        if key in used:
            return json.dumps(data), False, False
        return (
            _with_section_key(data, section, agent_key, _READ_FIELD, used + [key]),
            True,
            True,
        )

    return _update_state(frame, apply)


def _unreadable_task_file(team: str, task_id: str) -> bool:
    """True when the task's file is there but cannot be read as a task now: a
    write caught part-way, or a damaged file. A file that is gone is a deleted
    task, and one that reads is whatever it says."""
    from shared import task_utils

    directory = task_utils.task_dir_for(team)
    if directory is None or not _SAFE_SESSION_ID.fullmatch(task_id):
        return False
    path = directory / f"{task_id}.json"
    if path.is_symlink() or not path.is_file():
        return False
    try:
        return not isinstance(json.loads(path.read_text(encoding="utf-8")), dict)
    except (OSError, ValueError):
        return True


def _with_unreadable(
    frame: dict, team: str, pending: list[PendingTeachback]
) -> list[PendingTeachback]:
    """The pending set, with each gate the stall record counts whose file
    cannot be read now kept as recorded. Only a change of target, revision or
    content starts a new episode; a read that fails is none of those."""
    from shared.paths import get_claude_config_dir

    try:
        path = get_claude_config_dir() / "pact-filler-state" / f"{frame['session_id']}.json"
        stall = json.loads(path.read_text(encoding="utf-8"))[_agent_key(frame)][
            "acceptance_stall"
        ]
        if not _valid_stall(stall) or stall["team"] != team:
            return pending
        recorded = json.loads(stall["signature"])
        owners = stall.get("owners")
        owners = owners if isinstance(owners, dict) else {}
        known = {entry.task_id for entry in pending}
        kept = [
            PendingTeachback(task_id, revision, content, str(owners.get(task_id, "")))
            for task_id, revision, content in recorded
            if task_id not in known and _unreadable_task_file(team, task_id)
        ]
    except (OSError, ValueError, KeyError, TypeError):
        return pending
    return sorted(pending + kept)


def _advance_persisted(
    frame: dict,
    team: str,
    pending: list[PendingTeachback],
    wake_input: object = None,
) -> tuple[bool, list[str]]:
    """Count this call unless it is a credited wake. Returns whether the call
    is denied, and for a counted message the recipient's decided tasks whose
    wake is still unsent."""
    signature = _signature(pending)

    def apply(data: dict, section: dict, agent_key: str):
        unsent: list[str] = []
        if wake_input is not None:
            credits = _credits(section)
            match = _matching_wake(team, wake_input, credits)
            if match is not None:
                task_id, digest = match
                if credits[task_id].get("message_sha256") == digest:
                    return json.dumps(data), False, (False, unsent)
                credits[task_id] = dict(credits[task_id], message_sha256=digest)
                return (
                    _with_section_key(
                        data, section, agent_key, _WAKE_FIELD, credits
                    ),
                    True,
                    (False, unsent),
                )
            kept = _without_answered_credits(credits, team, wake_input)
            if not pending:
                if kept == credits:
                    return json.dumps(data), False, (False, unsent)
                return (
                    _with_section_key(data, section, agent_key, _WAKE_FIELD, kept),
                    True,
                    (False, unsent),
                )
            unsent = _unsent_wakes(credits, team, wake_input)

        current = section.get("acceptance_stall")
        new, terminal = advance_stall(
            current,
            team=team,
            signature=signature,
            owners={entry.task_id: entry.owner for entry in pending},
        )
        new_section = dict(section, acceptance_stall=new)
        if wake_input is not None:
            # A denied message was never sent, so it retires nothing.
            left = credits if terminal else kept
            left = {
                task_id: dict(credit, noticed=True) if task_id in unsent else credit
                for task_id, credit in left.items()
            }
            if left != credits:
                new_section[_WAKE_FIELD] = left
        if new_section == section:
            return json.dumps(data), False, (terminal, unsent)
        return (
            json.dumps(dict(data, **{agent_key: new_section})),
            True,
            (terminal, unsent),
        )

    return _update_state(frame, apply)


def _wrapper_call(frame: dict, team: str, pending: list[PendingTeachback]) -> str:
    """What a wrapper call is told: "stopped" while the stop is in force,
    "undecided" from the third wrapper call under one pending set, else "".
    The tally of wrapper calls feeds only this notice, never the stop: it is
    written for the first two calls and nothing is written after that."""
    signature = _signature(pending)

    def apply(data: dict, section: dict, agent_key: str):
        stall = section.get("acceptance_stall")
        if (
            _valid_stall(stall)
            and stall["team"] == team
            and stall["signature"] == signature
            and stall["stopped"]
        ):
            return json.dumps(data), False, "stopped"
        seen = section.get(_WRAPPER_FIELD)
        count = seen.get("count") if isinstance(seen, dict) else None
        if (
            not isinstance(count, int)
            or isinstance(count, bool)
            or count < 0
            or seen.get("signature") != signature
        ):
            count = 0
        if count >= _SILENT_WRAPPER_CALLS:
            return json.dumps(data), False, "undecided"
        seen = {"signature": signature, "count": count + 1}
        return (
            _with_section_key(data, section, agent_key, _WRAPPER_FIELD, seen),
            True,
            "",
        )

    return _update_state(frame, apply)


def _pending_account(pending: list[PendingTeachback]) -> str:
    """The pending gates and the calls that decide them, as every notice of
    this hook names them."""
    named = ", ".join(
        f"Task #{entry.task_id[:40]} ({' '.join(entry.owner.split())[:60] or 'owner unread'})"
        for entry in pending[:_MAX_NAMED_PENDING]
    )
    more = len(pending) - _MAX_NAMED_PENDING
    if more > 0:
        named += f", and {more} more"
    return (
        f"Pending: {named}. "
        "Accept or reject each pending teachback and send its paired wake, "
        "or delete the task."
    )


def _stop_account(pending: list[PendingTeachback]) -> str:
    """What happened and what clears the stop, as each stop notice says it."""
    return (
        f"{_MAX_NON_RESOLUTION - 1} non-resolution calls were "
        "already allowed while these valid teachbacks await acceptance, and "
        "every further one is denied until the pending set changes. "
        + _pending_account(pending)
        + " Asking the user is allowed. Each pending task's "
        "file may be read once (Read, or the documented cat piped to "
        "jq .metadata.teachback_submit); a repeat is denied. Stopping a "
        "task's owner is allowed but does not clear this stop."
    )


def terminal_reason(pending: list[PendingTeachback]) -> str:
    """The stop text, naming the gates the lead has to decide."""
    return (
        "PACT acceptance-stall: this call was denied and did not run, and this "
        "turn is ended. " + _stop_account(pending)
    )


def wrapper_notice(pending: list[PendingTeachback], stopped: bool) -> str:
    """What a wrapper call is told: the stop's own account while the stop is
    in force, else that nothing was decided over the last wrapper calls."""
    head = "PACT acceptance-stall: this wrapper call is allowed and not counted"
    if stopped:
        return f"{head}, and the stop is in force. " + _stop_account(pending)
    return (
        f"{head}. Valid teachbacks await acceptance and the pending set did "
        f"not change over the last {_SILENT_WRAPPER_CALLS} wrapper calls. "
        + _pending_account(pending)
    )


def _allow_with_context(text: str) -> None:
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": text,
        },
    }))


def _terminal(pending: list[PendingTeachback], notice: str = "") -> None:
    reason = terminal_reason(pending) + (f" {notice}" if notice else "")
    print(json.dumps({
        "continue": False,
        "stopReason": reason,
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        },
    }))


def main() -> int:
    try:
        try:
            frame = json.load(sys.stdin)
        except (ValueError, OSError) as error:
            _fail_open("stdin", error)
            return 0
        if not isinstance(frame, dict) or frame.get("hook_event_name") != "PreToolUse":
            print(_ALLOW_OUTPUT)
            return 0
        tool_name = frame.get("tool_name")
        if isinstance(tool_name, str) and tool_name in _UNCOUNTED_TOOLS:
            print(_ALLOW_OUTPUT)
            return 0
        agent_type = frame.get("agent_type")
        lead_typed = isinstance(agent_type, str) and agent_type in _LEAD_AGENT_TYPES
        # Teammate and subagent frames name a non-lead agent_type. Role is
        # decided on agent_type alone: some teammate frames carry no other
        # identity field.
        if agent_type and not lead_typed:
            print(_ALLOW_OUTPUT)
            return 0
        if not agent_type and not may_resolve_a_team(frame):
            print(_ALLOW_OUTPUT)
            return 0

        from shared import pact_context, task_utils, wait_target

        # With no team the store walk below finds nothing and every call is
        # allowed without a state write, so no separate exit is needed.
        identity = wait_target.wait_identity(frame)
        if not pact_context.is_lead(frame) and not pact_context.is_lead_session_frame(
            frame, identity.member_team
        ):
            print(_ALLOW_OUTPUT)
            return 0
        tasks = list(task_utils.iter_team_task_jsons(identity.store_team))
        pending = _with_unreadable(
            frame, identity.store_team, _pending_among(tasks, identity.member_team)
        )
        if isinstance(tool_name, str) and tool_name in _WRAPPER_TOOLS:
            told = _wrapper_call(frame, identity.store_team, pending) if pending else ""
            if told:
                _allow_with_context(wrapper_notice(pending, told == "stopped"))
            else:
                print(_ALLOW_OUTPUT)
            return 0
        tool_input = frame.get("tool_input")
        # The lead's completion-authority work on any teammate's task is not
        # counted, whoever's teachback is pending: the write, its paired wake
        # (through the credit recorded here) and one read of the task's file.
        owned = teammate_tasks(tasks, pending)
        write = authority_write(tool_name, tool_input, owned, pending)
        if write is not None:
            if write.decision:
                _record_decision(frame, identity.store_team, write)
            print(_ALLOW_OUTPUT)
            return 0
        if is_owner_stop(tool_name, tool_input, pending, identity.member_team):
            print(_ALLOW_OUTPUT)
            return 0
        if not pending and tool_name != "SendMessage":
            print(_ALLOW_OUTPUT)
            return 0
        read = deliverable_read(tool_name, tool_input, owned, identity.store_team)
        if read is not None and _claim_read(frame, owned, read):
            print(_ALLOW_OUTPUT)
            return 0
        wake_input = None
        if tool_name == "SendMessage":
            wake_input = _recipient_name(
                tool_input, (identity.store_team, identity.member_team)
            )
        terminal, unsent = _advance_persisted(
            frame, identity.store_team, pending, wake_input=wake_input
        )
        notice = near_miss_notice(wake_input.get("to"), unsent) if unsent else ""
        if terminal:
            _terminal(pending, notice)
        elif notice:
            _allow_with_context(notice)
        else:
            print(_ALLOW_OUTPUT)
        return 0
    except Exception as error:  # noqa: BLE001 — an all-tool gate must fail open
        _fail_open("containment", error)
        return 0


if __name__ == "__main__":
    sys.exit(main())
