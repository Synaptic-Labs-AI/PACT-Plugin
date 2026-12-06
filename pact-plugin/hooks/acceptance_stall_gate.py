#!/usr/bin/env python3
"""Contain lead turns that make no progress on valid pending teachbacks.

Location: pact-plugin/hooks/acceptance_stall_gate.py
Used by: hooks.json as an all-tool PreToolUse entry; the state shares
wait_filler_gate.py's locked per-session file. Acceptance and rejection remain
lead actions; this hook only counts non-resolution calls and stops the turn.

One rule per tool decides what is not counted while a teachback is pending.
Each free call is either self-bounding (once it lands, the same call changes
nothing in the store and is counted) or draws a once-only key from one ledger
kept for the pending set:
- TaskUpdate on a teammate's task: a decision (complete it, reject its current
  revision while the store holds no current rejection, delete a pending
  teachback) is free; one further metadata change per task is free once.
- SendMessage: the wake for decided tasks of its recipient that it names; a
  HALT, once per recipient.
- TaskStop or a shutdown request aimed at a teammate: once per teammate.
- A read of one teammate task file: once per state of that file.
Everything else is counted.

Each task file is read once per call, into one snapshot every rule uses, so a
file cannot be unreadable for one check and readable for the next. A pending
task file that cannot be read is not a change of the pending set.

The hook runs on every tool call of every session, so a frame of another event,
an uncounted tool, a frame whose agent_type is not a lead spelling, or a frame
with no agent_type in a session that can resolve no team exits before the
shared package is imported. A frame the hook cannot use (no JSON object, no
usable session id, no tool_input object) is allowed without a word, because
the hook cannot tell whose call it is. Run as a script, the hook loads the
shared modules without running the shared package's own imports, which no
module on its path needs.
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
_LEDGER_FIELD = "acceptance_ledger"
_MAX_WAKE_CREDITS = 64
# A full ledger counts the call. No key is ever dropped to make room: a
# dropped key would make its once-only call free again.
_MAX_LEDGER_KEYS = 256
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
_REJECTION_KEYS = ("teachback_rejection", "handoff_rejection")
# The documented shell spelling of the config root, as a pattern: it is matched
# against a command the lead typed and is never shown to anyone.
_SHELL_ROOT_PATTERN = r"\$\{CLAUDE_CONFIG_DIR:-\$HOME/\.claude\}"
# One or more plain key steps: .metadata.handoff, .description.
_JQ_KEY_PATH = r"(?:\.[A-Za-z_][A-Za-z0-9_]*)+"
# The documented HALT text: an optional "[sender]" tag and warning sign, then
# HALT followed by a colon or the end of the text.
_HALT_TEXT = re.compile(r"\s*(?:\[[^\]\n]*\]\s*)?(?:⚠️?\s*)?HALT(?::|\s*\Z)")
_ORDERING = (
    "Audit reads, confirms, nudges, dispatch and watcher arming wait until "
    "nothing is pending."
)


class PendingTeachback(NamedTuple):
    task_id: str
    revision: int
    content_sha256: str
    owner: str


class Snapshot(NamedTuple):
    """Every task file of the team, as one pass over the directory read it."""
    raw: dict    # file stem -> the file's bytes, or None when it could not be read
    tasks: dict  # file stem -> the task object, for each file that parses
    by_id: dict  # task id -> file stem, for each file that parses

    def unreadable(self, stem: object) -> bool:
        """True for a file that is there and is not a task right now: a write
        caught part-way, or a damaged file. A file that is gone is not here."""
        return stem in self.raw and stem not in self.tasks


class TaskRecord(NamedTuple):
    """A task a teammate owns, as the snapshot shows it."""
    owner: str
    revision: int
    status: object
    metadata: dict


class AuthorityWrite(NamedTuple):
    """A lead write to a teammate's task. owner is "" when the task's file
    could not be read. decision is "" for a write that decides nothing (an
    audit note, a repaired payload). credited: it leaves a wake credit. once:
    it is free once per task for a pending set, where a decision on a task
    that reads is free whenever the store shows it is still to be made."""
    task_id: str
    owner: str
    revision: int
    decision: str
    credited: bool
    once: bool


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


def _content_hash(submission: dict) -> str:
    canonical = json.dumps(submission, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def take_snapshot(team: str, *, tasks_base_dir: str | None = None) -> Snapshot:
    """Read every task file of the team once. Every rule of one hook call
    works from this, so no file is read twice in a call."""
    from shared import task_utils

    raw: dict = {}
    tasks: dict = {}
    by_id: dict = {}
    for stem, data in task_utils.iter_team_task_files(
        team, tasks_base_dir=tasks_base_dir
    ):
        raw[stem] = data
        task = task_utils.parse_task_bytes(data)
        if task is None:
            continue
        tasks[stem] = task
        task_id = task_utils.normalize_task_id(task.get("id"))
        if task_id:
            by_id.setdefault(task_id, stem)
    return Snapshot(raw, tasks, by_id)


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
    snapshot = take_snapshot(store_team, tasks_base_dir=tasks_base_dir)
    return _pending_among(snapshot.tasks.values(), member_team)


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
        task_id = task_utils.normalize_task_id(task.get("id"))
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


def _teammate_record(task: dict) -> TaskRecord | None:
    """The task as a teammate's task, or None when the lead or nobody owns it."""
    from shared import pact_context, wait_target

    owner = task.get("owner")
    if (
        not isinstance(owner, str)
        or not owner.strip()
        or owner.strip() in pact_context.LEAD_ADDRESSES
    ):
        return None
    metadata = task.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    return TaskRecord(
        owner,
        wait_target.revision_number(metadata.get("revision_number")),
        task.get("status"),
        metadata,
    )


def authority_write(
    tool_name: object,
    tool_input: dict,
    snapshot: Snapshot,
    pending: list[PendingTeachback],
) -> AuthorityWrite | None:
    """The lead's completion-authority write this TaskUpdate makes to a
    teammate's task, or None. The call is judged whole: a decision is a
    decision whatever else the input carries, and a metadata change is the one
    further write whatever fields ride with it. A call that would change no
    metadata and decides nothing is an ordinary call."""
    if tool_name != "TaskUpdate":
        return None
    from shared import task_utils

    task_id = task_utils.normalize_task_id(tool_input.get("taskId"))
    status = tool_input.get("status")
    metadata = tool_input.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    gate = next((entry for entry in pending if entry.task_id == task_id), None)
    credited = metadata.get("terminated") is not True
    stem = snapshot.by_id.get(task_id)
    if stem is None:
        if not snapshot.unreadable(task_id):
            return None
        # The file is there and cannot be read: nothing shows what the write
        # would change or who owns the task, so it is the one further write.
        owner = gate.owner if gate is not None else ""
        if status == "deleted" and gate is not None:
            return AuthorityWrite(task_id, owner, gate.revision, "deleted", True, False)
        decision = (
            "accepted" if status == "completed"
            else "rejected" if any(
                isinstance(metadata.get(key), dict) for key in _REJECTION_KEYS
            )
            else ""
        )
        return AuthorityWrite(
            task_id, owner, 1, decision, bool(decision) and credited, True
        )
    record = _teammate_record(snapshot.tasks[stem])
    if record is None:
        return None
    if status == "completed" and record.status != "completed":
        return AuthorityWrite(
            task_id, record.owner, record.revision, "accepted", credited, False
        )
    if status == "deleted" and gate is not None:
        return AuthorityWrite(
            task_id, record.owner, record.revision, "deleted", True, False
        )
    if any(
        _rejection_current(metadata.get(key), record.revision)
        and not _rejection_current(record.metadata.get(key), record.revision)
        for key in _REJECTION_KEYS
    ):
        return AuthorityWrite(
            task_id, record.owner, record.revision, "rejected", True, False
        )
    if any(value != record.metadata.get(key) for key, value in metadata.items()):
        return AuthorityWrite(task_id, record.owner, record.revision, "", False, True)
    return None


def stop_target(tool_name: object, tool_input: dict) -> str:
    """Whom a TaskStop or a shutdown request is aimed at, or "" for any other
    call."""
    if tool_name == "TaskStop":
        target = tool_input.get("task_id") or tool_input.get("shell_id")
    elif tool_name == "SendMessage":
        message = tool_input.get("message")
        if not isinstance(message, dict) or message.get("type") != "shutdown_request":
            return ""
        target = tool_input.get("to")
    else:
        return ""
    return target.strip() if isinstance(target, str) else ""


def stopped_teammate(
    target: str, snapshot: Snapshot, pending: list[PendingTeachback], team: str
) -> str:
    """The name of the teammate target names, under a spelling this hook can
    attribute: the bare name, the in-process agent id built from the name, or
    the agent id the team config records. A teammate owns a task here or is a
    member the team config lists, and is not the lead. "" for any other id (a
    background-task id, for one), which cannot be tied to a teammate."""
    from shared import pact_context

    members = [
        member
        for member in pact_context.iter_team_members(team)
        if isinstance(member.get("name"), str)
        and member["name"].strip() not in pact_context.LEAD_ADDRESSES
    ]
    names = {member["name"].strip() for member in members}
    names.update(entry.owner.strip() for entry in pending)
    for task in snapshot.tasks.values():
        record = _teammate_record(task)
        if record is not None:
            names.add(record.owner.strip())
    names.discard("")
    if target in names:
        return target
    for name in sorted(names):
        if re.fullmatch(re.escape(f"a{name}-") + "[0-9a-f]{16}", target):
            return name
    return next(
        (member["name"].strip() for member in members if member.get("agentId") == target),
        "",
    )


def is_halt(tool_input: dict) -> bool:
    """True for a HALT in a documented form: a text message whose summary
    starts with "HALT:", or whose text starts with HALT after an optional
    sender tag and warning sign."""
    message = tool_input.get("message")
    if not isinstance(message, str):
        return False
    summary = tool_input.get("summary")
    return (
        isinstance(summary, str) and summary.startswith("HALT:")
    ) or _HALT_TEXT.match(message) is not None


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

    agent_key = _agent_key(frame)
    root = get_claude_config_dir()
    path = root / "pact-filler-state" / f"{frame['session_id']}.json"

    def locked_apply(text: str):
        # A file or section that is not an object holds nothing to keep: it
        # reads as empty and the next write replaces it. Text nested too deep
        # to parse is the same case as text that is not JSON.
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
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


def _draw(frame: dict, signature: str, key: list) -> bool:
    """Take a once-only key from the ledger of this pending set. False when
    the key was already taken or the ledger is full: the call is then counted
    like any other. Another pending set starts an empty ledger."""

    def apply(data: dict, section: dict, agent_key: str):
        ledger = section.get(_LEDGER_FIELD)
        keys = ledger.get("keys") if isinstance(ledger, dict) else None
        if not isinstance(keys, list) or ledger.get("signature") != signature:
            keys = []
        if key in keys or len(keys) >= _MAX_LEDGER_KEYS:
            return json.dumps(data), False, False
        ledger = {"signature": signature, "keys": keys + [key]}
        return (
            _with_section_key(data, section, agent_key, _LEDGER_FIELD, ledger),
            True,
            True,
        )

    return _update_state(frame, apply)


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
    """A usable credit. Its owner is "" when the decided task's file could
    not be read at the decision."""
    if not isinstance(credit, dict) or credit.get("decision") not in _DECISIONS:
        return False
    if not isinstance(credit.get("team"), str) or not credit["team"]:
        return False
    if not isinstance(credit.get("owner"), str):
        return False
    revision = credit.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        return False
    message_hash = credit.get("message_sha256")
    return message_hash is None or (
        isinstance(message_hash, str) and bool(_SHA256.fullmatch(message_hash))
    )


def _decision_uncontradicted(snapshot: Snapshot, task_id: str, credit: dict) -> bool:
    """False when the store shows the credited decision cannot stand: the task
    has another owner, or an accepted or rejected task has no file. A task
    still in its undecided state passes, because the wake's frame may be seen
    before the decision is written, and so does one whose file cannot be read
    right now: a read that fails shows nothing."""
    if credit["decision"] == "deleted":
        return True
    stem = snapshot.by_id.get(task_id)
    if stem is None:
        return snapshot.unreadable(task_id)
    return not credit["owner"] or snapshot.tasks[stem].get("owner") == credit["owner"]


def _sent_to(credit: object, team: str, recipient: str) -> bool:
    """True for a credit of this recipient whose wake was already sent."""
    return (
        _credit_shape(credit)
        and credit["team"] == team
        and credit["owner"].strip() == recipient
        and credit.get("message_sha256") is not None
    )


def _wakes(
    task_id: str,
    credit: object,
    team: str,
    recipient: str,
    message: str,
    digest: str,
    snapshot: Snapshot,
) -> bool:
    """True when this message is the wake for this credited task: it goes to
    the task's owner, names the task ("Task #<id>"; the hash or the space may
    be left out, not both), and the credit's wake is unsent or was this text."""
    if (
        not _credit_shape(credit)
        or credit["team"] != team
        or credit.get("message_sha256") not in (None, digest)
    ):
        return False
    owner = credit["owner"].strip()
    if owner:
        if owner != recipient:
            return False
    else:
        # Decided while its file could not be read: the owner is whoever the
        # store names now, and nobody can be checked while it still fails.
        stem = snapshot.by_id.get(task_id)
        if stem is not None:
            record = _teammate_record(snapshot.tasks[stem])
            if record is None or record.owner.strip() != recipient:
                return False
    # A separator is required: "task101" or "task101.json" is not a wake.
    reference = rf"\btask(?:\s*#|\s+){re.escape(task_id)}\b"
    if re.search(reference, message, re.IGNORECASE) is None:
        return False
    return _decision_uncontradicted(snapshot, task_id, credit)


def _settle_wakes(
    team: str, tool_input: dict, credits: dict, snapshot: Snapshot
) -> dict | None:
    """The credits after this message, when it is a wake, else None. One
    message settles every credited task of its recipient that it names: each
    records the message, so only the same message again is credited, and a
    retry after a send failure stays free. It is a different message from any
    wake that recipient was sent before, so those credits are retired."""
    recipient = tool_input.get("to")
    message = tool_input.get("message")
    if not isinstance(recipient, str) or not isinstance(message, str):
        return None
    recipient = recipient.strip()
    digest = hashlib.sha256(message.encode("utf-8")).hexdigest()
    woken = [
        task_id
        for task_id, credit in credits.items()
        if _wakes(task_id, credit, team, recipient, message, digest, snapshot)
    ]
    if not woken:
        return None
    settled = {}
    for task_id, credit in credits.items():
        if task_id in woken:
            settled[task_id] = dict(
                credit, owner=credit["owner"] or recipient, message_sha256=digest
            )
        elif not _sent_to(credit, team, recipient):
            settled[task_id] = credit
    return settled


def _without_answered_credits(credits: dict, team: str, tool_input: dict) -> dict:
    """The credits left after a message that is not a credited wake: those of
    its recipient whose wake was already sent are retired, so that wake's text
    stops being free once the lead has moved on to another message. A credit
    whose wake was never sent is kept."""
    recipient = tool_input.get("to")
    if not isinstance(recipient, str):
        return credits
    return {
        task_id: credit
        for task_id, credit in credits.items()
        if not _sent_to(credit, team, recipient.strip())
    }


def _recipient_name(tool_input: dict, teams: tuple[str, ...]) -> dict:
    """The message with its recipient as a bare member name: "name@team" for
    one of this lead's own team names is the same member."""
    recipient = tool_input.get("to")
    if not isinstance(recipient, str):
        return tool_input
    name = recipient.strip()
    for team in teams:
        if name.endswith("@" + team):
            return dict(tool_input, to=name[: -len(team) - 1])
    return tool_input


def _unsent_wakes(
    credits: dict, team: str, tool_input: dict, snapshot: Snapshot
) -> list[str]:
    """The decided tasks of this message's recipient whose wake is unsent and
    whose owner has not yet drawn the near-miss notice: one notice per
    decision, so it does not follow every later message to that owner."""
    recipient = tool_input.get("to")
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
        and _decision_uncontradicted(snapshot, task_id, credit)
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


def task_file_read(tool_name: object, tool_input: dict, team: str) -> str:
    """The file stem of the one task file this call reads, or "": a Read of
    that file, or exactly cat "<file>" | jq <key path>, the path being plain
    key steps (.metadata.handoff, .description), optionally in one pair of
    single quotes. The id is matched as a bare word, so no id that would need
    quoting inside the double quotes can pass."""
    if tool_name not in ("Read", "Bash"):
        return ""
    from shared.paths import get_claude_config_dir

    root = str(get_claude_config_dir())
    if tool_name == "Read":
        target = tool_input.get("file_path")
        if isinstance(target, str) and target.endswith(".json"):
            real = os.path.realpath(target)
            if os.path.dirname(real) == os.path.realpath(f"{root}/tasks/{team}"):
                return os.path.basename(real)[: -len(".json")]
        return ""
    command = tool_input.get("command")
    roots = [_SHELL_ROOT_PATTERN]
    # A root that would need escaping inside the double quotes is never
    # accepted in its literal form.
    if not set(root) & set('"$`\\\n'):
        roots.append(re.escape(root))
    match = isinstance(command, str) and re.fullmatch(
        r'\s*cat\s+"(?:' + "|".join(roots) + ")"
        + re.escape(f"/tasks/{team}/")
        + r'''(?P<id>[A-Za-z0-9_-]+)\.json"\s*\|\s*jq\s+(?P<q>'?)'''
        + _JQ_KEY_PATH
        + r"(?P=q)\s*",
        command,
    )
    return match.group("id") if match else ""


def _read_state(
    snapshot: Snapshot, pending: list[PendingTeachback], stem: str
) -> str:
    """The state of a teammate task file a read may be free for, as a hash of
    its bytes, or "" for any other file. A file that does not parse has no
    known owner, so it qualifies only as a pending gate kept from the stall
    record, whose owner is recorded."""
    task = snapshot.tasks.get(stem)
    if task is not None:
        if _teammate_record(task) is None:
            return ""
    elif not snapshot.unreadable(stem) or all(
        entry.task_id != stem for entry in pending
    ):
        return ""
    return hashlib.sha256(snapshot.raw[stem] or b"").hexdigest()


def _with_kept(
    frame: dict, team: str, pending: list[PendingTeachback], snapshot: Snapshot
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
            if task_id not in known and snapshot.unreadable(task_id)
        ]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return pending
    return sorted(pending + kept)


def _advance_persisted(
    frame: dict,
    team: str,
    pending: list[PendingTeachback],
    snapshot: Snapshot,
    wake_input: dict | None = None,
) -> tuple[bool, list[str]]:
    """Count this call unless it is a credited wake. Returns whether the call
    is denied, and for a counted message the recipient's decided tasks whose
    wake is still unsent."""
    signature = _signature(pending)

    def apply(data: dict, section: dict, agent_key: str):
        unsent: list[str] = []
        if wake_input is not None:
            credits = _credits(section)
            settled = _settle_wakes(team, wake_input, credits, snapshot)
            if settled is not None:
                if settled == credits:
                    return json.dumps(data), False, (False, unsent)
                return (
                    _with_section_key(
                        data, section, agent_key, _WAKE_FIELD, settled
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
            unsent = _unsent_wakes(credits, team, wake_input, snapshot)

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
        f"Task #{entry.task_id[:40]} ({' '.join(entry.owner.split())[:60] or 'owner not recorded'})"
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
        + " Asking the user is allowed. A teammate task file may be read "
        'once per change to it (Read, or cat "<file>" | jq with one key path '
        "such as .metadata.teachback_submit or .metadata.handoff); a repeat "
        "read of an unchanged file is denied. One metadata write per teammate "
        "task, one shutdown request or TaskStop per teammate, and one HALT "
        "message per recipient are allowed and do not clear this stop. "
        + _ORDERING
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
        + " "
        + _ORDERING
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


def _free(frame: dict, team: str, pending, snapshot, tool_name, tool_input) -> bool:
    """True when one of the per-tool rules makes this call free. A rule that
    is free once draws its key only while something is pending: with nothing
    pending nothing is counted, so there is nothing to bound."""
    signature = _signature(pending)

    def once(key: list) -> bool:
        return not pending or _draw(frame, signature, key)

    write = authority_write(tool_name, tool_input, snapshot, pending)
    if write is not None and (not write.once or once(["write", write.task_id])):
        if write.credited:
            _record_decision(frame, team, write)
        return True
    # The key is the teammate, not the spelling: one free stop each.
    target = stop_target(tool_name, tool_input)
    teammate = stopped_teammate(target, snapshot, pending, team) if target else ""
    if teammate and once(["stop", teammate]):
        return True
    if not pending:
        return tool_name != "SendMessage"
    stem = task_file_read(tool_name, tool_input, team)
    state = _read_state(snapshot, pending, stem) if stem else ""
    if state and once(["read", stem, state]):
        return True
    recipient = tool_input.get("to")
    return (
        tool_name == "SendMessage"
        and isinstance(recipient, str)
        and is_halt(tool_input)
        and once(["halt", recipient.strip()])
    )


def main() -> int:
    try:
        try:
            frame = json.load(sys.stdin)
        except Exception:  # noqa: BLE001 — no frame, so nobody to tell
            print(_ALLOW_OUTPUT)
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
        # The state file is named by the session id, so a frame without a
        # usable one can be neither counted nor credited.
        session_id = frame.get("session_id")
        if not isinstance(session_id, str) or not _SAFE_SESSION_ID.fullmatch(session_id):
            print(_ALLOW_OUTPUT)
            return 0
        wrapper = isinstance(tool_name, str) and tool_name in _WRAPPER_TOOLS
        tool_input = frame.get("tool_input")
        if not wrapper and not isinstance(tool_input, dict):
            print(_ALLOW_OUTPUT)
            return 0

        from shared import pact_context, wait_target

        # With no team the snapshot below is empty and every call is allowed
        # without a state write, so no separate exit is needed.
        identity = wait_target.wait_identity(frame)
        if not pact_context.is_lead(frame) and not pact_context.is_lead_session_frame(
            frame, identity.member_team
        ):
            print(_ALLOW_OUTPUT)
            return 0
        team = identity.store_team
        snapshot = take_snapshot(team)
        pending = _with_kept(
            frame,
            team,
            _pending_among(snapshot.tasks.values(), identity.member_team),
            snapshot,
        )
        if wrapper:
            told = _wrapper_call(frame, team, pending) if pending else ""
            if told:
                _allow_with_context(wrapper_notice(pending, told == "stopped"))
            else:
                print(_ALLOW_OUTPUT)
            return 0
        if tool_name == "SendMessage":
            tool_input = _recipient_name(tool_input, (team, identity.member_team))
        if _free(frame, team, pending, snapshot, tool_name, tool_input):
            print(_ALLOW_OUTPUT)
            return 0
        wake_input = tool_input if tool_name == "SendMessage" else None
        terminal, unsent = _advance_persisted(
            frame, team, pending, snapshot, wake_input=wake_input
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
    # Importing a module of the shared package runs the package's own
    # imports first, which load modules this hook never uses. A bare package
    # object in their place skips them. Only here, in the hook's own process:
    # a process that imports this module keeps the real package.
    if "shared" not in sys.modules:
        import types

        _package = types.ModuleType("shared")
        _package.__path__ = [
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "shared")
        ]
        sys.modules["shared"] = _package
    sys.exit(main())
