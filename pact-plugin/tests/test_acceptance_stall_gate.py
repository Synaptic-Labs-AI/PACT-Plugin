"""Real-store contract tests for the lead acceptance-stall PreToolUse hook.

The hook runs as a subprocess against real team, task and state files. A
guard has an arm here or in test_acceptance_stall_census.py that fails when it
is removed, in this sense: every if and while test forced false, each ternary
forced each way, each operand of an and/or dropped, and each comprehension
filter dropped. That holds for the read-only shell classifier
(read_only_command and what it calls, where each member of its lists has an
arm too) and for main, authority_write, signal_bookkeeping, spent_notice,
_free, _draw, _record_decision,
_credits, _credit_shape, _sends, _wake_owner, _settle_wakes, _with_kept,
_valid_stall, _current_stall, advance_stall, _advance_persisted,
_wrapper_call, _deny and the stop texts. The remaining helpers are not held
to it by this module. Comparison operators, constants, patterns and except
clauses are not covered by that statement.

REVERT-CARDINALITY NON-VACUITY: reverting the non-lead agent_type exit in an
isolated copy fails these arms and no others, of this module and of
test_acceptance_stall_census.py:
test_stopped_role_control_precedes_acceptance_and_preserves_state and the two
in-process arms of test_teammate_and_subagent_frames_are_never_the_lead, which
catch the teammate-shaped call writing the previously byte-identical stopped
state; test_wrapper_frames_of_teammates_and_plain_sessions_say_nothing and
test_agent_type_that_is_not_text_is_not_the_lead; and the teammate and
subagent arms of
test_non_lead_agent_types_and_uncounted_tools_exit_before_the_shared_import.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from shared.pact_context import project_slug
from helpers import CHILD_PYTHON

# The entry hooks.json runs: it imports acceptance_stall_gate and calls main().
HOOK = Path(__file__).resolve().parents[1] / "hooks" / "acceptance_stall_launcher.py"
TEAM = "session-acceptance-stall"
LEAD_SESSION = "aaaaaaaa-0000-4000-8000-000000000101"
LEAD_TYPE = "PACT:pact-orchestrator"
ACCOUNT = (
    "2 non-resolution calls were already allowed while these valid "
    "teachbacks await acceptance, and every further one is denied until the "
    "pending set changes or the user types a new prompt. "
    "Pending: "
)
# The third and fourth counted calls: denied, and the turn goes on.
DENIED_PREFIX = (
    "PACT acceptance-stall: this call was denied and did not run. The turn "
    "goes on so that you can decide now; counted call 5 and every one after "
    "it also end the turn when made after a message that was denied. " + ACCOUNT
)
# The fifth counted call and every later one: denied, and the turn is ended.
TERMINAL_PREFIX = (
    "PACT acceptance-stall: this call was denied and did not run, and this "
    "turn is ended. " + ACCOUNT
)
TERMINAL_SUFFIX = (
    ". Accept or reject each pending teachback and send its paired wake, "
    "or delete the task. Only calls to these tools are counted: Edit, "
    "MultiEdit, Write, NotebookEdit, Bash, TaskCreate, TaskUpdate, TaskStop, "
    "SendMessage, Agent, Task, CronCreate, CronDelete, Workflow, "
    "RemoteTrigger, PushNotification, EnterWorktree, ExitWorktree and "
    "KillShell. A call to "
    "any other tool is never counted or denied, and neither is a foreground "
    "shell command made only of read-only commands. One metadata write per "
    "teammate task that leaves a pending teachback's submission, revision, "
    "owner, subject and status as they are, one shutdown request or TaskStop "
    "per teammate, and one HALT message per teammate are allowed and do not "
    "clear this stop; so are a HALT or blocker signal task, the blocking "
    "edges to it and closing it. "
    "Confirms, nudges, dispatch and watcher arming wait until nothing is "
    "pending."
)
ORDERING = TERMINAL_SUFFIX[TERMINAL_SUFFIX.index("Confirms, nudges"):]
WRAPPER_STOPPED_PREFIX = (
    "PACT acceptance-stall: this wrapper call is allowed and not counted, "
    "and the stop is in force. " + ACCOUNT
)
WRAPPER_UNDECIDED_PREFIX = (
    "PACT acceptance-stall: this wrapper call is allowed and not counted. "
    "Valid teachbacks await acceptance and the pending set did not change "
    "over the last 2 wrapper calls. Pending: "
)
WRAPPER_UNDECIDED_SUFFIX = TERMINAL_SUFFIX.split(" Only calls to these tools")[0] + " " + ORDERING
NOTICE_SUFFIX = (
    " and was counted as a non-resolution call. A wake is a SendMessage whose "
    "recipient is the task owner's name and whose message is plain text "
    'naming the task as "Task #<id>"; in that form it is not counted.'
)


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _submission(marker: str = "original") -> dict:
    return {
        "understanding": f"understanding {marker}",
        "most_likely_wrong": "role resolution",
        "least_confident_item": "state interleaving",
        "first_action": "claim the work task",
        "variety_acknowledgment": {"rationale_articulates_this_dispatch": "yes"},
        "reasoning_reconstruction": {
            "decision_attribution": "measured terminal seam",
            "assumption_trace": "dynamic revisions",
            "contingency_clause": "report a source contradiction",
        },
    }


def _task_id(task: dict) -> str:
    return str(task["id"])


class Seam:
    def __init__(
        self, root: Path, *, config_name: str = "config", export_config: bool = True
    ):
        self.root = root
        self.export_config = export_config
        self.config = root / config_name
        self.project = root / "project"
        self.project.mkdir()
        self.tasks_dir = self.config / "tasks" / TEAM
        self.tasks_dir.mkdir(parents=True)
        members = [
            {
                "name": f"coder-{index}",
                "agentId": f"coder-{index}@{TEAM}",
                "agentType": "pact-backend-coder",
            }
            for index in range(1, 6)
        ]
        members.append({
            "name": "secretary",
            "agentId": f"secretary@{TEAM}",
            "agentType": "pact-secretary",
        })
        _write_json(
            self.config / "teams" / TEAM / "config.json",
            {"leadSessionId": LEAD_SESSION, "members": members},
        )
        context = (
            self.config
            / "pact-sessions"
            / project_slug(str(self.project))
            / LEAD_SESSION
            / "pact-session-context.json"
        )
        _write_json(context, {
            "session_id": LEAD_SESSION,
            "project_dir": str(self.project),
            "team_name": TEAM,
        })

    def add_gate(self, number: int, *, submission: dict | None = None) -> dict:
        owner = f"coder-{number}"
        gate = {
            "id": str(100 + number),
            "subject": f"coder-{number}: TEACHBACK for safeguards",
            "status": "in_progress",
            "owner": owner,
            "blocks": [str(200 + number)],
            "metadata": {"teachback_submit": submission or _submission()},
        }
        work = {
            "id": str(200 + number),
            "subject": f"coder-{number}: implement safeguards",
            "status": "pending",
            "owner": owner,
            "blockedBy": [gate["id"]],
            "metadata": {},
        }
        self.write_task(gate)
        self.write_task(work)
        return gate

    def write_task(self, task: dict) -> None:
        _write_json(self.tasks_dir / f"{task['id']}.json", task)

    def pending_gates(self) -> list[dict]:
        return sorted(
            (
                json.loads(path.read_text(encoding="utf-8"))
                for path in self.tasks_dir.glob("10*.json")
            ),
            key=_task_id,
        )

    @property
    def state_path(self) -> Path:
        return (
            self.config
            / "pact-filler-state"
            / f"{LEAD_SESSION}.json"
        )

    def pending_signature(self) -> str:
        """The signature the hook itself computes for the store as it stands."""
        import acceptance_stall_gate

        return acceptance_stall_gate._signature(
            acceptance_stall_gate.pending_teachbacks(
                TEAM, TEAM, tasks_base_dir=str(self.config / "tasks")
            )
        )

    def seed_stopped(self, *, extra: bool = False) -> bytes:
        stall = {
            "version": 1,
            "team": TEAM,
            "signature": self.pending_signature(),
            "count": 3,
            "stopped": True,
        }
        section = {"acceptance_stall": stall}
        if extra:
            section.update({
                "pairs": {"deadbeef": 4},
                "total": 9,
                "valve_budget": 0,
                "future_key": {"keep": True},
            })
        self.write_state({
            LEAD_TYPE: section,
            "other-agent": {"pairs": {"cafe": 2}, "total": 2},
        })
        return self.state_path.read_bytes()

    def write_state(self, value: object) -> None:
        _write_json(self.state_path, value)

    def count(self) -> int:
        """The counted calls of the current episode; 0 with no record."""
        if not self.state_path.exists():
            return 0
        return self.section().get("acceptance_stall", {}).get("count", 0)

    def stall(self) -> dict:
        return json.loads(self.state_path.read_text(encoding="utf-8"))[
            LEAD_TYPE
        ]["acceptance_stall"]

    def section(self) -> dict:
        return json.loads(self.state_path.read_text(encoding="utf-8"))[LEAD_TYPE]

    def seed_credit(self, task_id: str, **fields: object) -> None:
        """Write one wake credit as a decision on task_id would have left it."""
        credit = {
            "team": TEAM,
            "owner": "coder-1",
            "revision": 1,
            "decision": "accepted",
            "at": int(time.time()),
        }
        credit.update(fields)
        self.write_state({LEAD_TYPE: {"acceptance_wakes": {task_id: credit}}})

    def frame(
        self,
        tool_name: str,
        tool_input: object,
        *,
        role: str = "lead",
        session_id: str | None = None,
        extra: dict | None = None,
    ) -> dict:
        agent_type = "coder-1" if role == "teammate" else LEAD_TYPE
        if role == "plain":
            agent_type = None
        frame = {
            "hook_event_name": "PreToolUse",
            "session_id": session_id or LEAD_SESSION,
            "tool_name": tool_name,
            "tool_input": tool_input,
        }
        if agent_type is not None:
            frame["agent_type"] = agent_type
        frame.update(extra or {})
        return frame

    def invoke(
        self,
        tool_name: str = "TaskCreate",
        tool_input: object = None,
        *,
        role: str = "lead",
        session_id: str | None = None,
        extra: dict | None = None,
    ) -> subprocess.CompletedProcess:
        """Run the hook on one frame. The default is a counted call: it
        changes something and is no decision, wake, stop or HALT."""
        if tool_input is None:
            tool_input = {"subject": "unrelated work"}
        env = os.environ.copy()
        env.update({
            "HOME": str(self.root),
            "CLAUDE_CONFIG_DIR": str(self.config),
            "CLAUDE_PROJECT_DIR": str(self.project),
        })
        if not self.export_config:
            del env["CLAUDE_CONFIG_DIR"]
        return subprocess.run(
            [CHILD_PYTHON, str(HOOK)],
            input=json.dumps(self.frame(
                tool_name, tool_input, role=role, session_id=session_id,
                extra=extra,
            )),
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )

    def accept_input(self, task_id: str) -> dict:
        return {"taskId": task_id, "status": "completed"}

    def reject_input(self, task_id: str, revision: int = 1) -> dict:
        return {
            "taskId": task_id,
            "metadata": {
                "teachback_rejection": {
                    "reason": "revise",
                    "corrections": ["correct the omission"],
                    "since": "2026-12-03T00:00:00+00:00",
                    "revision_number": revision,
                }
            },
        }

    def delete_input(self, task_id: str) -> dict:
        return {"taskId": task_id, "status": "deleted"}

    def wake_input(self, owner: str = "coder-1") -> dict:
        task_id = 100 + int(owner.rsplit("-", 1)[1])
        return {"to": owner, "message": f"Task #{task_id} resolution wake"}

    def land(self, task_id: str, **changes: object) -> None:
        """Apply a decision to the task store, as the tool itself would."""
        path = self.tasks_dir / f"{task_id}.json"
        task = json.loads(path.read_text(encoding="utf-8"))
        metadata = changes.pop("metadata", None)
        task.update(changes)
        if metadata:
            task["metadata"].update(metadata)
        self.write_task(task)


@pytest.fixture
def seam(tmp_path: Path) -> Seam:
    world = Seam(tmp_path)
    for number in range(1, 6):
        world.add_gate(number)
    return world


def _output(proc: subprocess.CompletedProcess) -> dict:
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _allow(proc: subprocess.CompletedProcess) -> None:
    assert _output(proc) == {"suppressOutput": True}


def _plain(reason: str) -> str:
    """The stop text names the denied call's tool; the rest of the text is
    compared with that name taken out."""
    named = re.match(r"PACT acceptance-stall: this (\S+) call was denied", reason)
    assert named, reason[:120]
    return reason.replace(f"this {named.group(1)} call", "this call", 1)


def _terminal(
    proc: subprocess.CompletedProcess, notice: str = "", *, ended: bool | None = None
) -> str:
    """A denied call, in the one shape its text announces: a denial that ends
    the turn carries continue:false and the stop reason, a denial that leaves
    the turn running carries neither. ended pins which of the two it is;
    test_denials_leave_the_turn_running_twice_then_end_it pins the order."""
    output = _output(proc)
    reason = output["hookSpecificOutput"]["permissionDecisionReason"]
    plain = _plain(reason)
    deny = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        },
    }
    turn_ended = "continue" in output
    if ended is not None:
        assert turn_ended is ended
    if turn_ended:
        assert output == {"continue": False, "stopReason": reason, **deny}
        assert plain.startswith(TERMINAL_PREFIX)
    else:
        assert output == deny
        assert plain.startswith(DENIED_PREFIX)
    assert plain.endswith(TERMINAL_SUFFIX + notice)
    return plain


def _notice(owner: str, *task_ids: str) -> str:
    named = ", ".join(f"Task #{task_id}" for task_id in task_ids)
    return (
        f"PACT acceptance-stall: this message to {owner} is not the paired "
        f"wake for {named}" + NOTICE_SUFFIX
    )


def _context(proc: subprocess.CompletedProcess) -> str:
    """The text of an allowed call that carries context for the lead."""
    output = _output(proc)
    text = output["hookSpecificOutput"]["additionalContext"]
    assert output == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": text,
        },
    }
    return text


def _noticed(proc: subprocess.CompletedProcess, notice: str) -> None:
    """An allowed, counted message that tells the lead the wake form."""
    assert _context(proc) == notice


def _named(*numbers: int) -> str:
    return ", ".join(f"Task #{100 + n} (coder-{n})" for n in numbers)


def _fail_open(proc: subprocess.CompletedProcess) -> None:
    """An allowed call whose skipped check is reported where the user sees it."""
    output = _output(proc)
    assert set(output) == {"suppressOutput", "systemMessage"}
    assert output["suppressOutput"] is True
    assert "acceptance_stall_gate" in output["systemMessage"]
    assert "acceptance_stall_gate" in proc.stderr


def test_advance_stall_counts_latches_and_resets():
    from acceptance_stall_gate import advance_stall

    first, terminal = advance_stall(None, team=TEAM, signature="s1")
    assert (first["count"], first["stopped"], terminal) == (1, False, False)
    second, terminal = advance_stall(first, team=TEAM, signature="s1")
    assert (second["count"], second["stopped"], terminal) == (2, False, False)
    third, terminal = advance_stall(second, team=TEAM, signature="s1")
    assert (third["count"], third["stopped"], terminal) == (3, True, True)
    fourth, terminal = advance_stall(third, team=TEAM, signature="s1")
    assert (fourth["count"], fourth["stopped"], terminal) == (4, True, True)
    fifth, terminal = advance_stall(fourth, team=TEAM, signature="s1")
    assert (fifth["count"], fifth["stopped"], terminal) == (5, True, True)
    assert advance_stall(fifth, team=TEAM, signature="s1") == (fifth, True)
    fresh, terminal = advance_stall(fifth, team=TEAM, signature="s2")
    assert (fresh["count"], fresh["stopped"], terminal) == (1, False, False)
    unlatched = dict(third, stopped=False)
    repaired, terminal = advance_stall(unlatched, team=TEAM, signature="s1")
    assert (repaired["count"], repaired["stopped"], terminal) == (4, True, True)


def _owned(**records):
    """A snapshot holding one readable teammate task per record."""
    from acceptance_stall_gate import Snapshot

    tasks = {
        task_id: {
            "id": task_id,
            "owner": fields.get("owner", "coder"),
            "status": fields.get("status", "in_progress"),
            "metadata": dict(
                fields.get("metadata", {}), revision_number=fields.get("revision", 1)
            ),
        }
        for task_id, fields in records.items()
    }
    raw = {task_id: json.dumps(task).encode() for task_id, task in tasks.items()}
    return Snapshot(raw, tasks, {task_id: task_id for task_id in tasks})


def _decision(tool_name, tool_input, owned, pending=()):
    from acceptance_stall_gate import authority_write

    write = authority_write(tool_name, tool_input, owned, list(pending))
    return None if write is None else write.decision


def test_authority_write_names_the_decisions_on_a_teammate_task():
    from acceptance_stall_gate import PendingTeachback

    owned = _owned(**{"101": {}})
    pending = [PendingTeachback("101", 1, "hash", "coder")]
    rejection = {
        "reason": "revise",
        "corrections": ["correct the omission"],
        "since": "2026-12-03T00:00:00+00:00",
        "revision_number": 1,
    }

    def update(**fields):
        return _decision("TaskUpdate", dict({"taskId": "101"}, **fields), owned, pending)

    assert update(status="completed") == "accepted"
    assert update(metadata={"teachback_rejection": rejection}) == "rejected"
    assert update(metadata={"handoff_rejection": rejection}) == "rejected"
    assert update(metadata={"teachback_rejection": {}}) == "rejected"
    assert _decision("TaskUpdate", {"taskId": 101, "status": "deleted"}, owned, pending) == "deleted"
    # A write that decides nothing is still the lead's work on that task.
    assert update(metadata={"teachback_resolution": {"conditions_met": True}}) == ""
    assert update(metadata={"teachback_rejection": "no"}) == ""
    # A rejection of an earlier revision decides nothing.
    second = _owned(**{"101": {"revision": 2}})
    stale = {"taskId": "101", "metadata": {"teachback_rejection": rejection}}
    assert _decision("TaskUpdate", stale, second, pending) == ""
    # Not a write to a teammate's task at all.
    assert update(status="pending") is None
    assert update(status="in_progress") is None
    assert update(owner="coder-2") is None
    assert update(metadata={}) is None
    assert update(metadata="note") is None
    assert _decision("TaskUpdate", {"taskId": "102", "status": "completed"}, owned, pending) is None
    assert _decision("TaskUpdate", {"taskId": "101", "status": "deleted"}, owned) is None


def test_authority_write_that_changes_nothing_is_an_ordinary_call():
    rejection = {"reason": "revise", "revision_number": 1}
    owned = _owned(**{
        "205": {
            "status": "completed",
            "metadata": {"handoff_rejection": rejection, "note": "seen"},
        },
    })

    def update(**fields):
        return _decision("TaskUpdate", dict({"taskId": "205"}, **fields), owned)

    assert update(status="completed") is None
    assert update(metadata={"handoff_rejection": rejection}) is None
    assert update(metadata={"note": "seen"}) is None
    assert update(metadata={"absent": None}) is None
    assert update(status="completed", metadata={"note": "seen"}) is None
    assert update(metadata={"note": "changed"}) == ""
    assert update(metadata={"note": None}) == ""
    assert update(status="completed", metadata={"terminated": True}) == ""


def test_pending_selection_validates_and_hashes_content(seam, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    from acceptance_stall_gate import pending_teachbacks

    pending = pending_teachbacks(TEAM, TEAM)
    assert [entry.task_id for entry in pending] == ["101", "102", "103", "104", "105"]
    assert pending[0].revision == 1
    assert pending[0].content_sha256 == hashlib.sha256(
        json.dumps(
            _submission(), sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()

    invalid = seam.pending_gates()[0]
    invalid["metadata"]["teachback_submit"]["first_action"] = ""
    seam.write_task(invalid)
    rejected = seam.pending_gates()[1]
    rejected["metadata"]["teachback_rejection"] = {
        "reason": "revise",
        "corrections": ["correct the omission"],
        "since": "2026-12-03T00:00:00+00:00",
        "revision_number": 1,
    }
    seam.write_task(rejected)
    pending = pending_teachbacks(TEAM, TEAM)
    assert [entry.task_id for entry in pending] == ["103", "104", "105"]


def test_third_counted_call_is_denied_and_the_fifth_latches(seam):
    _allow(seam.invoke(tool_name="Bash", tool_input={"command": "python3 -c 'print(1)'"}))
    assert seam.stall()["count"] == 1
    _allow(seam.invoke(tool_name="CronCreate", tool_input={}))
    assert seam.stall()["count"] == 2
    before = seam.state_path.read_bytes()
    _terminal(seam.invoke(tool_name="Agent", tool_input={"prompt": "unrelated"}), ended=False)
    assert seam.stall()["count"] == 3
    assert seam.stall()["stopped"] is True
    assert seam.state_path.read_bytes() != before
    _terminal(
        seam.invoke(tool_name="Write", tool_input={"file_path": "/tmp/x", "content": ""}),
        ended=False,
    )
    assert seam.stall()["count"] == 4
    _terminal(seam.invoke(), ended=True)
    latched = seam.state_path.read_bytes()
    assert seam.stall()["count"] == 5
    _terminal(seam.invoke(), ended=True)
    assert seam.state_path.read_bytes() == latched


def test_unrelated_and_alternating_messages_reach_terminal(seam):
    unrelated = {"to": "coder-1", "message": "unrelated status"}
    _allow(seam.invoke("SendMessage", unrelated))
    assert seam.stall()["count"] == 1
    _allow(seam.invoke())
    assert seam.stall()["count"] == 2
    _terminal(seam.invoke("SendMessage", unrelated))
    assert seam.stall()["stopped"] is True


def test_wake_follows_its_decision_and_supports_identical_retry(seam):
    _allow(seam.invoke())
    assert seam.stall()["count"] == 1
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    assert seam.stall()["count"] == 1

    gate = seam.pending_gates()[0]
    gate["status"] = "completed"
    seam.write_task(gate)
    wrong_recipient = {"to": "coder-2", "message": "resolution wake"}
    _allow(seam.invoke("SendMessage", wrong_recipient))
    assert seam.stall()["count"] == 1  # the observed acceptance resets the signature

    wake = seam.wake_input()
    _allow(seam.invoke("SendMessage", wake))
    _allow(seam.invoke("SendMessage", wake))  # identical retry after a send failure
    assert seam.stall()["count"] == 1
    different = {"to": "coder-1", "message": "different"}
    _allow(seam.invoke("SendMessage", different))
    assert seam.stall()["count"] == 2
    _terminal(seam.invoke())


@pytest.mark.parametrize("recipient", ["coder-1", f"coder-1@{TEAM}"])
def test_wake_to_an_owner_stored_as_name_at_team_is_free(seam, recipient):
    """The task store may name the owner as name@team; the credited owner and
    the recipient are compared without the team on every wake path: the
    near-miss notice names the unsent wake, the wake and its identical retry
    are free, and another message to that owner retires the sent wake."""
    gate = seam.pending_gates()[0]
    gate["owner"] = f"coder-1@{TEAM}"
    seam.write_task(gate)
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    near_miss = {"to": recipient, "message": "accepted, carry on"}
    _noticed(seam.invoke("SendMessage", near_miss), _notice("coder-1", "101"))
    assert seam.stall()["count"] == 1
    wake = {"to": recipient, "message": "Task #101 resolution wake"}
    _allow(seam.invoke("SendMessage", wake))
    _allow(seam.invoke("SendMessage", wake))
    assert seam.stall()["count"] == 1
    _allow(seam.invoke("SendMessage", {"to": recipient, "message": "unrelated note"}))
    assert seam.stall()["count"] == 2
    _terminal(seam.invoke("SendMessage", wake), ended=False)  # counted: the third
    assert seam.stall()["count"] == 3

@pytest.mark.parametrize("owner_team", [TEAM, LEAD_SESSION])
@pytest.mark.parametrize("bare", [True, False], ids=["bare", "at-team"])
def test_wake_credit_when_the_store_team_differs_from_the_session_team(
    tmp_path, owner_team, bare
):
    """The store is the session-id dir while the session's team is TEAM. An
    owner stored as name@TEAM or name@<store team> is credited, and the
    recipient may carry either team: both the session's team and the store
    team are stripped from the recipient and from the credited owner."""
    recipient = "coder-1" if bare else f"coder-1@{owner_team}"
    world = Seam(tmp_path)
    for number in range(1, 6):
        world.add_gate(number)
    store = world.tasks_dir.parent / LEAD_SESSION
    world.tasks_dir.rename(store)
    world.tasks_dir = store
    gate = world.pending_gates()[0]
    gate["owner"] = f"coder-1@{owner_team}"
    world.write_task(gate)
    _allow(world.invoke("TaskUpdate", world.accept_input("101")))
    world.land("101", status="completed")
    near_miss = {"to": recipient, "message": "accepted, carry on"}
    _noticed(world.invoke("SendMessage", near_miss), _notice("coder-1", "101"))
    assert world.stall()["count"] == 1
    wake = {"to": recipient, "message": "Task #101 resolution wake"}
    _allow(world.invoke("SendMessage", wake))
    _allow(world.invoke("SendMessage", wake))
    assert world.stall()["count"] == 1


def test_wake_is_bound_to_the_decision_task_across_two_pending_gates(seam):
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    gate = seam.pending_gates()[0]
    gate["status"] = "completed"
    seam.write_task(gate)

    unrelated = {"to": "coder-1", "message": "same-owner status"}
    _noticed(seam.invoke("SendMessage", unrelated), _notice("coder-1", "101"))
    assert seam.stall()["count"] == 1
    wrong_task = {"to": "coder-1", "message": "Task #102 resolution wake"}
    _allow(seam.invoke("SendMessage", wrong_task))  # told once already
    assert seam.stall()["count"] == 2

    wake = seam.wake_input()
    _allow(seam.invoke("SendMessage", wake))
    _allow(seam.invoke("SendMessage", wake))  # identical retry
    assert seam.stall()["count"] == 2

    _allow(seam.invoke("TaskUpdate", seam.accept_input("102")))
    second = seam.pending_gates()[1]
    second["status"] = "completed"
    seam.write_task(second)
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-2")))
    assert seam.stall()["count"] == 2


NEAR_CANONICAL_REJECTIONS = {
    "empty": {},
    "reason-and-corrections": {"reason": "revise", "corrections": ["fix it"]},
    "no-revision-number": {
        "reason": "revise",
        "corrections": ["fix it"],
        "since": "2026-12-03T00:00:00+00:00",
    },
    "naive-since": {
        "reason": "revise",
        "corrections": ["fix it"],
        "since": "2026-12-03T00:00:00",
        "revision_number": 1,
    },
    "offset-since": {
        "reason": "revise",
        "corrections": ["fix it"],
        "since": "2026-12-02T19:00:00-05:00",
        "revision_number": 1,
    },
    "corrections-string": {
        "reason": "revise",
        "corrections": "fix it",
        "since": "2026-12-03T00:00:00Z",
        "revision_number": 1,
    },
}


@pytest.mark.parametrize(
    "rejection",
    NEAR_CANONICAL_REJECTIONS.values(),
    ids=NEAR_CANONICAL_REJECTIONS.keys(),
)
def test_rejection_the_watcher_honours_resolves_while_stopped(seam, rejection):
    """The gate and the watcher read one rejection the same way."""
    from shared.wait_target import teachback_submit_present

    seam.seed_stopped()
    update = {"taskId": "101", "metadata": {"teachback_rejection": rejection}}
    _allow(seam.invoke("TaskUpdate", update))
    seam.land("101", metadata={"teachback_rejection": rejection})
    landed = json.loads((seam.tasks_dir / "101.json").read_text(encoding="utf-8"))
    assert not teachback_submit_present(landed)

    stopped = seam.stall()
    wake = {"to": "coder-1", "message": "Teachback rejected on Task #101. Revise."}
    _allow(seam.invoke("SendMessage", wake))
    assert seam.stall() == stopped  # the paired wake is not counted

    _allow(seam.invoke())  # 101 is no longer pending: a new episode starts
    assert seam.stall()["count"] == 1
    assert [entry[0] for entry in json.loads(seam.stall()["signature"])] == [
        "102", "103", "104", "105",
    ]


def test_stale_rejection_neither_resolves_nor_suppresses_pending(seam, monkeypatch):
    gate = seam.pending_gates()[0]
    gate["metadata"]["revision_number"] = 2
    seam.write_task(gate)
    stale = {"reason": "revise", "corrections": ["fix it"], "revision_number": 1}
    update = {"taskId": "101", "metadata": {"teachback_rejection": stale}}
    # A rejection of an earlier revision decides nothing: it is the one further
    # metadata write on that task, so it leaves no wake credit and the gate
    # stays pending.
    _allow(seam.invoke("TaskUpdate", update))
    section = seam.section()
    assert set(section) == {"acceptance_ledger", "acceptance_stall"}
    assert section["acceptance_ledger"] == {
        "signature": seam.pending_signature(), "keys": [["write", "101", 0]],
    }
    assert seam.count() == 0

    seam.land("101", metadata={"teachback_rejection": stale})
    _allow(seam.invoke("TaskUpdate", update))
    assert seam.stall()["count"] == 1
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    from acceptance_stall_gate import pending_teachbacks

    assert "101" in [entry.task_id for entry in pending_teachbacks(TEAM, TEAM)]
    _allow(seam.invoke())
    assert seam.stall()["count"] == 2
    assert "acceptance_wakes" not in seam.section()


def test_stopped_role_control_precedes_acceptance_and_preserves_state(seam):
    before = seam.seed_stopped(extra=True)
    _allow(seam.invoke(role="teammate"))
    assert seam.state_path.read_bytes() == before
    _terminal(seam.invoke())
    after = json.loads(seam.state_path.read_text(encoding="utf-8"))
    expected = json.loads(before)
    expected[LEAD_TYPE]["acceptance_stall"]["count"] = 4
    assert after == expected


@pytest.mark.parametrize("decision", ["accept_input", "reject_input", "delete_input"])
def test_decision_frame_keeps_the_latch_and_frees_the_wake_before_it_lands(
    seam, decision
):
    """The wake's frame may be seen before the decision is written: it is
    allowed at the bound, and a decision that never lands releases nothing."""
    seam.seed_stopped()
    before = seam.stall()
    _allow(seam.invoke("TaskUpdate", getattr(seam, decision)("101")))
    assert seam.stall() == before
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.stall() == before
    _terminal(seam.invoke())
    assert seam.stall() == dict(before, count=4)


def test_wake_is_free_at_the_bound_after_the_decision_landed(seam):
    seam.seed_stopped()
    before = seam.stall()
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.stall() == before  # not counted: no new episode was started


def test_wake_seen_before_its_decision_frame_is_counted(seam):
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.stall()["count"] == 1


def test_full_accept_reject_wake_and_revision_sequence(seam):
    seam.seed_stopped(extra=True)
    original = seam.stall()

    # A decision or a wake adds nothing to the count. The first key drawn
    # under a pending set that a landed decision changed starts that set's
    # episode at zero.
    counts = []
    for task_id in ("101", "102", "103", "104"):
        _allow(seam.invoke("TaskUpdate", seam.accept_input(task_id)))
        counts.append(seam.count())
        gate = json.loads((seam.tasks_dir / f"{task_id}.json").read_text())
        gate["status"] = "completed"
        seam.write_task(gate)
        _allow(seam.invoke("SendMessage", seam.wake_input(f"coder-{int(task_id) - 100}")))
        counts.append(seam.count())

        if task_id == "101":
            assert seam.stall() == original
            _allow(seam.invoke())
            assert seam.stall()["count"] == 1
            assert seam.stall()["stopped"] is False

    assert counts == [3, 3, 1, 1, 0, 0, 0, 0]
    _allow(seam.invoke("TaskUpdate", seam.reject_input("105")))
    assert seam.count() == 0
    rejected = json.loads((seam.tasks_dir / "105.json").read_text())
    rejected["metadata"]["teachback_rejection"] = seam.reject_input("105")["metadata"]["teachback_rejection"]
    seam.write_task(rejected)
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-5")))
    assert seam.count() == 0
    assert seam.section()["future_key"] == {"keep": True}

    rejected["metadata"]["teachback_submit"] = _submission("revision two")
    rejected["metadata"]["revision_number"] = 2
    seam.write_task(rejected)
    _allow(seam.invoke())
    assert seam.stall()["count"] == 1
    assert seam.stall()["stopped"] is False
    assert json.loads(seam.stall()["signature"])[0][:2] == ["105", 2]

    _allow(seam.invoke("TaskUpdate", seam.accept_input("105")))
    rejected["status"] = "completed"
    seam.write_task(rejected)
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-5")))
    _allow(seam.invoke())


def test_acceptance_state_write_preserves_existing_and_unknown_keys(seam):
    """Decision/wake bookkeeping preserves the latch and unrelated keys.

    The reverse writer direction is covered by test_wait_filler_gate.py's
    version-skew arms, which preserve acceptance_stall through filler writes.
    """
    seam.seed_stopped(extra=True)
    original = seam.stall()
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    assert seam.stall() == original
    gate = json.loads((seam.tasks_dir / "101.json").read_text())
    gate["status"] = "completed"
    seam.write_task(gate)
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-1")))
    assert seam.stall() == original

    _allow(seam.invoke())
    state = json.loads(seam.state_path.read_text(encoding="utf-8"))
    section = state[LEAD_TYPE]
    assert section["acceptance_stall"]["count"] == 1
    assert section["acceptance_stall"]["stopped"] is False
    assert section["pairs"] == {"deadbeef": 4}
    assert section["total"] == 9
    assert section["valve_budget"] == 0
    assert section["future_key"] == {"keep": True}
    assert state["other-agent"] == {"pairs": {"cafe": 2}, "total": 2}


def test_same_revision_new_content_resets_the_episode(seam):
    for _ in range(2):
        _allow(seam.invoke())
    _terminal(seam.invoke())
    gate = seam.pending_gates()[0]
    gate["metadata"]["teachback_submit"] = _submission("same revision, new content")
    seam.write_task(gate)
    _allow(seam.invoke())
    assert seam.stall()["count"] == 1
    assert seam.stall()["stopped"] is False


@pytest.mark.parametrize(
    "error",
    [TimeoutError("lock-timeout"), OSError("simulated write failure")],
    ids=["lock-timeout", "write-failure"],
)
def test_third_call_state_fault_fails_open_without_a_terminal_claim(
    seam, monkeypatch, capsys, error
):
    _allow(seam.invoke())
    _allow(seam.invoke())
    before = seam.state_path.read_bytes()
    monkeypatch.setenv("HOME", str(seam.root))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(seam.project))
    import acceptance_stall_gate
    import shared.state_file

    def fail_update(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(shared.state_file, "locked_update", fail_update)
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(json.dumps(seam.frame("TaskCreate", {"subject": "unrelated work"}))),
    )
    assert acceptance_stall_gate.main() == 0
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    assert output["suppressOutput"] is True
    assert "continue" not in output and "hookSpecificOutput" not in output
    assert str(error) in output["systemMessage"]
    assert "acceptance_stall_gate" in captured.err
    assert str(error) in captured.err
    assert seam.state_path.read_bytes() == before


@pytest.mark.parametrize("tool_name", ["TaskCreate", "REPL"], ids=["counted", "wrapper"])
def test_the_transcript_is_read_before_the_state_lock_is_taken(
    seam, monkeypatch, capsys, tool_name
):
    """The state lock is shared with wait_filler_gate, which gives up after 2
    seconds: the transcript is read before the lock is taken, never under it,
    for a denied counted call (prompt and message) and a wrapper call under a
    stop (prompt)."""
    ids = _ids("a", 3)
    path = _transcript(seam, [("msg_A", ids)])
    typed = {"type": "user", "uuid": "u-1", "origin": {"kind": "human"}, "message": {"content": "go"}}
    path.write_text(json.dumps(typed) + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    for tool_use_id in ids[:2]:
        seam.invoke(extra={"tool_use_id": tool_use_id, "transcript_path": str(path)})
    if tool_name == "REPL":
        # A stop that records a prompt, so the wrapper call compares one.
        seam.invoke(extra={"tool_use_id": ids[2], "transcript_path": str(path)})
        assert seam.stall()["stopped"] and seam.stall()["prompt"] == "u-1"
    monkeypatch.setenv("HOME", str(seam.root))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(seam.project))
    import acceptance_stall_gate as gate
    import shared.state_file

    held, reads = [], []
    real_update, real_tail = shared.state_file.locked_update, gate._transcript_tail

    def update(*args, **kwargs):
        held.append(True)
        try:
            return real_update(*args, **kwargs)
        finally:
            held.pop()

    def tail(frame):
        reads.append(bool(held))
        return real_tail(frame)

    monkeypatch.setattr(shared.state_file, "locked_update", update)
    monkeypatch.setattr(gate, "_transcript_tail", tail)
    frame = seam.frame(
        tool_name, {"subject": "unrelated work"} if tool_name == "TaskCreate" else {},
        extra={"tool_use_id": ids[2], "transcript_path": str(path)},
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(frame)))
    assert gate.main() == 0
    output = json.loads(capsys.readouterr().out)
    assert "hookSpecificOutput" in output
    assert reads and not any(reads), reads


@pytest.mark.parametrize(
    "state",
    ["{not json", '["not", "an", "object"]', json.dumps({LEAD_TYPE: "not an object", "other-agent": {"total": 2}})],
    ids=["not-json", "file-not-object", "agent-section-not-object"],
)
def test_state_that_is_not_an_object_is_replaced_on_the_next_write(seam, state):
    """Such a file holds nothing of this gate to keep. It reads as empty, the
    call is checked as usual with no fault message, and the write the call
    makes leaves a usable file; another agent's section survives."""
    seam.state_path.parent.mkdir(parents=True)
    seam.state_path.write_text(state, encoding="utf-8")
    # A call that writes nothing leaves the file as it was.
    _allow(seam.invoke("REPL", {}))
    _allow(seam.invoke("REPL", {}))
    assert _context(seam.invoke("REPL", {})).startswith(WRAPPER_UNDECIDED_PREFIX)
    _allow(seam.invoke())
    assert seam.stall()["count"] == 1
    if "other-agent" in state:
        assert json.loads(seam.state_path.read_text())["other-agent"] == {"total": 2}
    _allow(seam.invoke())
    _terminal(seam.invoke())


def test_no_pending_or_plain_consumer_performs_no_state_write(seam):
    for gate in seam.pending_gates():
        gate["status"] = "completed"
        seam.write_task(gate)
    _allow(seam.invoke())
    _allow(seam.invoke(role="plain"))
    assert not seam.state_path.exists()


def test_malformed_stdin_is_allowed_without_a_word(tmp_path):
    env = os.environ.copy()
    env["CLAUDE_CONFIG_DIR"] = str(tmp_path / "config")
    proc = subprocess.run(
        [CHILD_PYTHON, str(HOOK)],
        input="{bad",
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    _allow(proc)
    assert proc.stderr == ""
    assert not (tmp_path / "config").exists()


def test_state_that_cannot_be_written_fails_open_where_the_user_sees_it(seam):
    """A fault after the lead is identified is reported: the state directory
    is a file here, so the count cannot be kept."""
    (seam.config / "pact-filler-state").write_text("not a directory", encoding="utf-8")
    for _ in range(4):
        _fail_open(seam.invoke())


def test_plain_lead_context_is_counted_in_the_plain_agent_section(seam):
    _allow(seam.invoke(role="plain"))
    state = json.loads(seam.state_path.read_text(encoding="utf-8"))
    assert state[""]["acceptance_stall"]["count"] == 1
    assert state[""]["acceptance_stall"]["stopped"] is False


def test_unrelated_plain_session_has_no_store_and_writes_nothing(seam):
    _allow(seam.invoke(role="plain", session_id="bbbbbbbb-0000-4000-8000-000000000102"))
    assert not seam.state_path.exists()


def test_exempt_and_unclaimed_gates_are_not_pending(seam, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    seam.write_task({
        "id": "106",
        "subject": "secretary: TEACHBACK for bookkeeping",
        "status": "in_progress",
        "owner": "secretary",
        "metadata": {"teachback_submit": _submission()},
    })
    seam.write_task({
        "id": "107",
        "subject": "coder-1: TEACHBACK for unclaimed work",
        "status": "pending",
        "owner": "coder-1",
        "metadata": {"teachback_submit": _submission()},
    })
    from acceptance_stall_gate import pending_teachbacks

    assert [
        entry.task_id for entry in pending_teachbacks(TEAM, TEAM)
    ] == ["101", "102", "103", "104", "105"]


@pytest.mark.parametrize(
    "owner", ["team-lead", "main", f"team-lead@{TEAM}", f"main@{TEAM}", " team-lead "]
)
def test_a_teachback_the_lead_owns_never_starts_a_stall(seam, owner):
    """With no teammate teachback pending, a teachback task the lead owns
    starts no stall: it is not pending itself, so its accept, its delete, a
    rejection on it and every other call leave the count at zero."""
    for path in seam.tasks_dir.glob("10*.json"):
        path.unlink()
    seam.write_task({
        "id": "109",
        "subject": "team-lead: TEACHBACK for own work",
        "status": "in_progress",
        "owner": owner,
        "metadata": {"teachback_submit": _submission()},
    })
    import acceptance_stall_gate

    assert acceptance_stall_gate.pending_teachbacks(
        TEAM, TEAM, tasks_base_dir=str(seam.config / "tasks")
    ) == []
    for _ in range(4):
        _allow(seam.invoke())
    _allow(seam.invoke("TaskUpdate", seam.reject_input("109")))
    _allow(seam.invoke("TaskUpdate", seam.accept_input("109")))
    _allow(seam.invoke("TaskUpdate", seam.delete_input("109")))
    assert seam.count() == 0


@pytest.mark.parametrize("decision", ["reject", "accept", "delete"])
@pytest.mark.parametrize("owner", ["team-lead", f"main@{TEAM}"])
def test_the_lead_deciding_its_own_teachback_counts_while_teammates_wait(
    seam, owner, decision
):
    """While teammate teachbacks are pending, the lead's accept, rejection
    and delete on a teachback it owns are counted, as any TaskUpdate on a
    task the lead owns is, and leave no wake credit."""
    seam.write_task({
        "id": "109",
        "subject": "team-lead: TEACHBACK for own work",
        "status": "in_progress",
        "owner": owner,
        "metadata": {"teachback_submit": _submission()},
    })
    _allow(seam.invoke("TaskUpdate", getattr(seam, f"{decision}_input")("109")))
    assert seam.count() == 1
    assert "109" not in seam.section().get("acceptance_wakes", {})


@pytest.mark.parametrize("target", ["name", "agent-id"])
@pytest.mark.parametrize("lead", [f"team-lead@{TEAM}", f"main@{TEAM}"])
def test_stopping_the_lead_is_no_free_teammate_stop(seam, lead, target):
    """With teammate teachbacks pending and no stop in force, a TaskStop
    aimed at the lead, by name@team or by its agent id, is counted."""
    config = seam.config / "teams" / TEAM / "config.json"
    value = json.loads(config.read_text(encoding="utf-8"))
    value["members"].append({"name": lead, "agentId": "lead-agent-id"})
    _write_json(config, value)
    task_id = lead if target == "name" else "lead-agent-id"
    _allow(seam.invoke("TaskStop", {"task_id": task_id}))
    assert seam.count() == 1


@pytest.mark.parametrize("owner", ["main-coder", "team-lead-2", "team-leader", f"team-leader@{TEAM}"])
def test_a_teammate_named_like_the_lead_is_still_a_teammate(seam, owner):
    """A name that only starts with team-lead or main is a teammate's: its
    teachback is pending, the lead's accept on it is a decision with a wake
    credit, and stopping it is a free teammate stop."""
    seam.write_task({
        "id": "110",
        "subject": "teammate: TEACHBACK",
        "status": "in_progress",
        "owner": owner,
        "metadata": {"teachback_submit": _submission()},
    })
    import acceptance_stall_gate

    assert "110" in [
        entry.task_id for entry in acceptance_stall_gate.pending_teachbacks(
            TEAM, TEAM, tasks_base_dir=str(seam.config / "tasks")
        )
    ]
    _allow(seam.invoke("TaskUpdate", seam.accept_input("110")))
    assert "110" in seam.section()["acceptance_wakes"]
    assert seam.count() == 0


def test_invalid_stall_section_is_reset_and_the_gate_keeps_working(seam):
    seam.write_state({
        LEAD_TYPE: {
            "acceptance_stall": {"version": 1, "count": "3"},
            "pairs": {"deadbeef": 4},
        },
        "other-agent": {"total": 2},
    })
    _allow(seam.invoke())
    state = json.loads(seam.state_path.read_text(encoding="utf-8"))
    assert state[LEAD_TYPE]["acceptance_stall"]["count"] == 1
    assert state[LEAD_TYPE]["pairs"] == {"deadbeef": 4}
    assert state["other-agent"] == {"total": 2}
    _allow(seam.invoke())
    _terminal(seam.invoke())


def test_exact_filler_denial_composes_with_the_terminal_decision(seam):
    filler_hook = HOOK.parent / "wait_filler_gate.py"
    env = os.environ.copy()
    env.update({
        "HOME": str(seam.root),
        "CLAUDE_CONFIG_DIR": str(seam.config),
        "CLAUDE_PROJECT_DIR": str(seam.project),
    })
    frame = seam.frame("Bash", {"command": "true"})
    for expected in (1, 2):
        _allow(seam.invoke("Bash", {"command": "true"}))
        filler = subprocess.run(
            [CHILD_PYTHON, str(filler_hook)],
            input=json.dumps(frame), capture_output=True, text=True,
            env=env, timeout=30, check=False,
        )
        assert filler.returncode == 2
        assert "FILLER-LOCK" not in filler.stdout
        assert seam.stall()["count"] == expected
    _terminal(seam.invoke("Bash", {"command": "true"}))
    filler = subprocess.run(
        [CHILD_PYTHON, str(filler_hook)],
        input=json.dumps(frame), capture_output=True, text=True,
        env=env, timeout=30, check=False,
    )
    assert filler.returncode == 2
    assert "FILLER-LOCK" in filler.stdout
    assert seam.stall()["stopped"] is True
    assert json.loads(filler.stdout)["hookSpecificOutput"][
        "permissionDecision"
    ] == "deny"


# --- default-install state root ---------------------------------------------


def test_gate_contains_with_the_config_variable_unset(tmp_path):
    """The store, the session context and the gate state all resolve under
    HOME/.claude when CLAUDE_CONFIG_DIR is not exported."""
    world = Seam(tmp_path, config_name=".claude", export_config=False)
    for number in range(1, 3):
        world.add_gate(number)
    _allow(world.invoke("Bash", {"command": "python3 -c 'print(1)'"}))
    _allow(world.invoke("Bash", {"command": "python3 -c 'print(2)'"}))
    _terminal(world.invoke("Bash", {"command": "python3 -c 'print(3)'"}))
    assert world.state_path == tmp_path / ".claude" / "pact-filler-state" / (
        f"{LEAD_SESSION}.json"
    )
    assert world.stall()["stopped"] is True


# --- what the stop says and what it never blocks ------------------------------


def test_stop_reason_names_each_pending_task_and_owner(seam):
    seam.seed_stopped()
    named = ", ".join(f"Task #{100 + n} (coder-{n})" for n in range(1, 6))
    reason = _terminal(seam.invoke(), ended=False)
    assert reason == DENIED_PREFIX + named + TERMINAL_SUFFIX
    reason = _terminal(seam.invoke(), ended=True)
    assert reason == TERMINAL_PREFIX + named + TERMINAL_SUFFIX

    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    for _ in range(2):
        _allow(seam.invoke())
    reason = _terminal(seam.invoke())
    assert "Task #101" not in reason
    assert "Task #102 (coder-2)" in reason


def test_stop_reason_bounds_the_named_list():
    from acceptance_stall_gate import PendingTeachback, terminal_reason

    pending = [
        PendingTeachback(str(n), 1, "hash", f"owner\n{n}") for n in range(100, 111)
    ]
    reason = terminal_reason(pending)
    assert "Task #107 (owner 107)" in reason
    assert "Task #108" not in reason
    assert ", and 3 more" in reason


# --- the counted tools, and every other tool ------------------------------------

COUNTED = [
    "Edit", "MultiEdit", "Write", "NotebookEdit", "Bash", "TaskCreate",
    "TaskUpdate", "TaskStop", "SendMessage", "Agent", "Task", "CronCreate",
    "CronDelete", "Workflow", "RemoteTrigger", "PushNotification",
    "EnterWorktree", "ExitWorktree", "KillShell",
]
# Tools the gate does not list: readers, loaders, the plan and to-do tools,
# MCP tools and a name no harness has.
UNLISTED = [
    "AskUserQuestion", "ToolSearch", "Read", "Grep", "Glob", "TaskList",
    "TaskGet", "WebFetch", "WebSearch", "Skill", "TaskOutput", "BashOutput",
    "LSP", "NotebookRead", "CronList", "ListAgents", "Monitor",
    "EnterPlanMode", "ExitPlanMode", "TodoWrite", "ListMcpResourcesTool",
    "ReadMcpResourceTool", "mcp__github__get_issue",
    "mcp__github__create_issue", "ToolNobodyHasInvented", "bash", "",
]
WRAPPERS = ["REPL", "Poll"]


def test_counted_tools_are_one_named_list():
    import acceptance_stall_gate

    assert acceptance_stall_gate._COUNTED_TOOLS == frozenset(COUNTED)
    assert acceptance_stall_gate._WRAPPER_TOOLS == frozenset(WRAPPERS)
    assert not set(COUNTED) & set(UNLISTED) and not set(WRAPPERS) & set(UNLISTED)


@pytest.mark.parametrize("tool_name", COUNTED)
def test_each_listed_tool_is_counted_and_denied_under_the_stop(seam, tool_name):
    """An input that fits none of the free rules: counted once, then denied."""
    tool_input = {"command": "touch x"} if tool_name == "Bash" else {"note": "x"}
    _allow(seam.invoke(tool_name, tool_input))
    assert seam.count() == 1
    seam.seed_stopped()
    _terminal(seam.invoke(tool_name, tool_input), ended=False)
    assert seam.count() == 4


@pytest.mark.parametrize("role", ["lead", "plain"])
@pytest.mark.parametrize("tool_name", UNLISTED)
def test_tool_that_is_not_listed_is_never_counted_or_denied(seam, tool_name, role):
    """Pending, and under the stop: allowed with the state file untouched."""
    for _ in range(4):
        _allow(seam.invoke(tool_name, {"query": "anything"}, role=role))
    assert not seam.state_path.exists()
    before = seam.seed_stopped()
    for _ in range(4):
        _allow(seam.invoke(tool_name, {"query": "anything"}, role=role))
    assert seam.state_path.read_bytes() == before
    _terminal(seam.invoke())  # the stop itself is still in force


# --- wrapper calls --------------------------------------------------------------


def _wrapper_section(seam: Seam, role: str) -> dict:
    state = json.loads(seam.state_path.read_text(encoding="utf-8"))
    return state[LEAD_TYPE if role == "lead" else ""]


@pytest.mark.parametrize("role", ["lead", "plain"])
@pytest.mark.parametrize("tool_name", WRAPPERS)
def test_wrapper_only_stall_is_told_from_the_third_call_and_never_denied(
    seam, tool_name, role
):
    """A lead that only polls, or runs scripts that call no tool, makes no
    counted call at all. Two wrapper calls pass in silence, as two counted
    calls do; the third is allowed with the pending gates named, and each
    later one with a one-line reminder."""
    for _ in range(2):
        _allow(seam.invoke(tool_name, {"code": "anything"}, role=role))
    assert "acceptance_stall" not in _wrapper_section(seam, role)
    text = _context(seam.invoke(tool_name, {"code": "anything"}, role=role))
    assert text == (
        WRAPPER_UNDECIDED_PREFIX + _named(1, 2, 3, 4, 5) + WRAPPER_UNDECIDED_SUFFIX
    )
    settled = seam.state_path.read_bytes()
    for _ in range(3):
        text = _context(seam.invoke(tool_name, {"code": "anything"}, role=role))
        assert text == _reminder(1, 2, 3, 4, 5, stopped=False)
    assert seam.state_path.read_bytes() == settled  # the reminder writes nothing
    # The wrapper tally never feeds the stop: two counted calls are still free.
    for _ in range(2):
        _allow(seam.invoke(role=role))
    _terminal(seam.invoke(role=role))


@pytest.mark.parametrize("tool_name", WRAPPERS)
def test_mixed_wrapper_tools_share_one_tally(seam, tool_name):
    other = WRAPPERS[1 - WRAPPERS.index(tool_name)]
    _allow(seam.invoke(tool_name, {}))
    _allow(seam.invoke(other, {}))
    _context(seam.invoke(tool_name, {}))


@pytest.mark.parametrize("role", ["lead", "plain"])
@pytest.mark.parametrize("tool_name", WRAPPERS)
def test_wrapper_call_while_stopped_is_allowed_with_the_stop_account(
    seam, tool_name, role
):
    """Not before the stop, and in the stop text's own words once it is in
    force; each later wrapper call gets the one-line reminder and leaves the
    state byte-identical."""
    _allow(seam.invoke(tool_name, {"code": "anything"}, role=role))
    for _ in range(2):
        _allow(seam.invoke(role=role))
    reason = _terminal(seam.invoke(role=role))
    text = _context(seam.invoke(tool_name, {"code": "anything"}, role=role))
    assert text == WRAPPER_STOPPED_PREFIX + _named(1, 2, 3, 4, 5) + TERMINAL_SUFFIX
    assert text.split("stop is in force. ")[1] == reason[len(DENIED_PREFIX) - len(ACCOUNT):]
    stopped = seam.state_path.read_bytes()
    for _ in range(3):
        text = _context(seam.invoke(tool_name, {"code": "anything"}, role=role))
        assert text == _reminder(1, 2, 3, 4, 5, stopped=True)
    assert seam.state_path.read_bytes() == stopped
    _terminal(seam.invoke(role=role))  # the stop is still in force
    # A stop for another pending set is not in force for this one.
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101"), role=role))
    seam.land("101", status="completed")
    _allow(seam.invoke(tool_name, {"code": "anything"}, role=role))


def _reminder(*numbers: int, stopped: bool) -> str:
    named = ", ".join(f"Task #{100 + number}" for number in numbers)
    if stopped:
        return (
            "PACT acceptance-stall: this wrapper call is allowed and not counted, "
            f"and the stop is in force. Still pending: {named}. The full notice was "
            "given on an earlier wrapper call; the stop holds until the pending set "
            "changes or the user types a new prompt."
        )
    return (
        "PACT acceptance-stall: this wrapper call is allowed and not counted. "
        f"Still pending: {named}. The full notice was given on an earlier wrapper "
        "call and shows again when the pending set changes or the stop takes effect."
    )


def test_the_stop_taking_effect_shows_its_full_account_once(seam):
    """Under one pending set: the undecided notice once, then its reminder;
    the stop taking effect gives the stop's full account once, then its
    reminder."""
    for _ in range(2):
        _allow(seam.invoke("Poll", {}))
    assert _context(seam.invoke("Poll", {})).startswith(WRAPPER_UNDECIDED_PREFIX)
    assert _context(seam.invoke("REPL", {})) == _reminder(1, 2, 3, 4, 5, stopped=False)
    for _ in range(2):
        _allow(seam.invoke())
    _terminal(seam.invoke())
    assert _context(seam.invoke("REPL", {})) == (
        WRAPPER_STOPPED_PREFIX + _named(1, 2, 3, 4, 5) + TERMINAL_SUFFIX
    )
    assert _context(seam.invoke("Poll", {})) == _reminder(1, 2, 3, 4, 5, stopped=True)


def test_a_changed_pending_set_shows_the_full_notice_again(seam):
    seam.seed_stopped()
    assert _context(seam.invoke("REPL", {})).startswith(WRAPPER_STOPPED_PREFIX)
    assert _context(seam.invoke("REPL", {})) == _reminder(1, 2, 3, 4, 5, stopped=True)
    seam.land("101", status="completed")
    # The stop is not in force for the new set; its wrapper tally starts over.
    for _ in range(2):
        _allow(seam.invoke("Poll", {}))
    assert _context(seam.invoke("Poll", {})) == (
        WRAPPER_UNDECIDED_PREFIX + _named(2, 3, 4, 5) + WRAPPER_UNDECIDED_SUFFIX
    )
    assert _context(seam.invoke("Poll", {})) == _reminder(2, 3, 4, 5, stopped=False)


def test_the_reminder_names_the_first_tasks_and_counts_the_rest():
    import acceptance_stall_gate as gate

    pending = [gate.PendingTeachback(str(n), 1, "hash", "owner") for n in range(100, 111)]
    text = gate.wrapper_reminder(pending, stopped=False)
    assert "\n" not in text
    assert "Still pending: Task #100, " in text and "Task #107, and 3 more. " in text
    assert "Task #108" not in text


@pytest.mark.parametrize("told", ["undecided", "garbage", 7, None])
def test_a_recorded_notice_of_another_kind_gives_the_full_stop_account(seam, told):
    seam.seed_stopped()
    seam.write_state({LEAD_TYPE: dict(seam.section(), acceptance_wrappers={
        "signature": seam.pending_signature(), "count": 2, "told": told,
    })})
    assert _context(seam.invoke("REPL", {})).startswith(WRAPPER_STOPPED_PREFIX)
    assert seam.section()["acceptance_wrappers"]["told"] == "stopped"


def test_wrapper_notice_follows_the_pending_set(seam):
    """A decision restarts the silent calls and drops the decided gate from
    the notice; with nothing pending a wrapper call says nothing."""
    for _ in range(2):
        _allow(seam.invoke("Poll", {}))
    assert "Task #101 (coder-1)" in _context(seam.invoke("Poll", {}))
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    for _ in range(2):
        _allow(seam.invoke("Poll", {}))
    text = _context(seam.invoke("REPL", {}))
    assert text == WRAPPER_UNDECIDED_PREFIX + _named(2, 3, 4, 5) + WRAPPER_UNDECIDED_SUFFIX
    for number in range(2, 6):
        seam.land(str(100 + number), status="completed")
    for _ in range(4):
        _allow(seam.invoke("Poll", {}))


def test_the_registered_entry_runs_the_gate(seam):
    """hooks.json runs the launcher, and the launcher must call the gate's
    main(): with either link broken every call would pass unchecked."""
    hooks = json.loads((HOOK.parent / "hooks.json").read_text(encoding="utf-8"))
    commands = [
        hook["command"] for entry in hooks["hooks"]["PreToolUse"]
        for hook in entry["hooks"] if "acceptance_stall" in hook.get("command", "")
    ]
    assert commands == ['python3 "${CLAUDE_PLUGIN_ROOT}/hooks/' + HOOK.name + '"']
    seam.seed_stopped()
    _terminal(seam.invoke())


def test_wrapper_frames_of_teammates_and_plain_sessions_say_nothing(seam):
    before = seam.seed_stopped()
    _allow(seam.invoke("REPL", {}, role="teammate"))
    _allow(seam.invoke(
        "Poll", {}, role="plain", session_id="eeeeeeee-0000-4000-8000-000000000105"
    ))
    assert seam.state_path.read_bytes() == before


@pytest.mark.parametrize("seen", [
    "garbage", {"count": True}, {"count": -1}, {"count": 2},
    {"signature": "another set", "count": 2},
])
def test_wrapper_tally_the_gate_cannot_use_starts_over(seam, seen):
    seam.write_state({LEAD_TYPE: {"acceptance_wrappers": seen}})
    _allow(seam.invoke("Poll", {}))
    assert seam.section()["acceptance_wrappers"]["count"] == 1


def _stopped_lead_needs(seam: Seam) -> dict:
    """Every call a stopped lead needs to resolve or escalate the stall, by
    what it is for. Each must be allowed while the stop is in force."""
    path = str(seam.tasks_dir / "101.json")
    shutdown = {"type": "shutdown_request"}
    return {
        "accept": ("TaskUpdate", seam.accept_input("101")),
        "reject": ("TaskUpdate", seam.reject_input("101")),
        "delete": ("TaskUpdate", seam.delete_input("101")),
        "read-tool": ("Read", {"file_path": path}),
        "read-shell": ("Bash", _cat(path)),
        "stop-owner-task": ("TaskStop", {"task_id": "coder-1"}),
        "stop-owner-message": ("SendMessage", {"to": "coder-1", "message": shutdown}),
        "ask-user": ("AskUserQuestion", {"questions": []}),
        "load-tool": ("ToolSearch", {"query": "select:TaskUpdate"}),
        "wrapper-run": ("REPL", {"code": "await tools.TaskUpdate({})"}),
        "wrapper-wait": ("Poll", {}),
    }


@pytest.mark.parametrize("need", [
    "accept", "reject", "delete", "read-tool", "read-shell", "stop-owner-task",
    "stop-owner-message", "ask-user", "load-tool", "wrapper-run", "wrapper-wait",
])
def test_every_call_a_stopped_lead_needs_is_allowed(seam, need):
    seam.seed_stopped()
    output = _output(seam.invoke(*_stopped_lead_needs(seam)[need]))
    assert "continue" not in output
    assert "permissionDecision" not in output.get("hookSpecificOutput", {})
    if not need.startswith("wrapper"):
        assert output == {"suppressOutput": True}


def test_paired_wake_is_allowed_while_stopped_in_each_accepted_form(seam):
    """The wake is the one needed call that depends on an earlier one: it is
    free once its decision's frame was seen, with the stop still in force."""
    forms = {
        "101": {"to": "coder-1", "message": "Task #101 accepted"},
        "102": {"to": f"coder-2@{TEAM}", "message": "Task #102 accepted"},
        "103": {"to": "coder-3", "message": "accepted task 103, go on"},
    }
    seam.seed_stopped()
    for task_id in forms:
        _allow(seam.invoke("TaskUpdate", seam.accept_input(task_id)))
    stopped = seam.stall()
    for wake in forms.values():
        _allow(seam.invoke("SendMessage", wake))
    assert seam.stall() == stopped
    assert all(
        credit.get("message_sha256") for credit in seam.section()["acceptance_wakes"].values()
    )
    _terminal(seam.invoke())


def test_stop_text_names_the_denied_call(seam):
    """Each denial names the tool of the call it denied, so the lead can tell
    which call was counted; a call with no tool name keeps the plain form."""
    from acceptance_stall_gate import PendingTeachback, terminal_reason

    while "hookSpecificOutput" not in _output(proc := seam.invoke()):
        pass
    for tool_name, tool_input in (
        ("Bash", {"command": "git diff --ext-diff"}),
        ("Write", {"file_path": "/tmp/x", "content": ""}),
    ):
        proc = seam.invoke(tool_name, tool_input)
        _terminal(proc)
        reason = _output(proc)["hookSpecificOutput"]["permissionDecisionReason"]
        assert reason.startswith(f"PACT acceptance-stall: this {tool_name} call was denied and did not run")
    pending = [PendingTeachback("101", 1, "hash", "coder-1")]
    assert terminal_reason(pending, tool_name="mcp__x\n y" * 9).startswith(
        "PACT acceptance-stall: this " + ("mcp__x y" * 9)[:60] + " call was denied"
    )
    assert terminal_reason(pending).startswith("PACT acceptance-stall: this call was denied")


def test_stop_text_matches_behaviour_on_the_trip_and_on_later_calls(seam):
    """Each factual claim in the stop text, beside what the hook does: on the
    call that trips the stop, on the next one, and from the call that ends
    the turn. The hook keeps no turn state, so a later call of that turn and
    the first call of a later turn are the same input to it."""
    import re as regex

    allowed = 0
    while "hookSpecificOutput" not in (output := _output(seam.invoke())):
        assert output == {"suppressOutput": True}
        allowed += 1
        assert allowed < 10
    # "this call was denied and did not run. The turn goes on ...; counted
    # call 5 and every one after it also end the turn when made after a
    # message that was denied."
    tripping = _terminal(seam.invoke("Bash", {"command": "touch marker"}), ended=False)
    assert _plain(output["hookSpecificOutput"]["permissionDecisionReason"]) == tripping
    assert "continue" not in output and seam.stall()["count"] == 4
    ending = _terminal(
        seam.invoke("Write", {"file_path": "/tmp/x", "content": ""}), ended=True
    )
    assert seam.stall()["count"] == 5
    stopped = seam.state_path.read_bytes()
    assert _terminal(seam.invoke(), ended=True) == ending
    assert seam.state_path.read_bytes() == stopped  # nothing further is counted
    assert tripping[len(DENIED_PREFIX):] == ending[len(TERMINAL_PREFIX):]

    # "N non-resolution calls were already allowed":
    claimed = regex.search(r"(\d+) non-resolution calls were already allowed", tripping)
    assert int(claimed.group(1)) == allowed
    assert "3 non-resolution calls" not in tripping
    # "Only calls to these tools are counted: <the list>. A call to any other
    # tool is never counted or denied, and neither is a foreground shell
    # command made only of read-only commands."
    listed = tripping.split("Only calls to these tools are counted: ")[1].split(". ")[0]
    assert listed.replace(" and ", ", ").split(", ") == COUNTED
    assert "A call to any other tool is never counted or denied" in tripping
    path = str(seam.tasks_dir / "101.json")
    for _ in range(2):
        _allow(seam.invoke("Read", {"file_path": path}))
        _allow(seam.invoke("Grep", {"pattern": "x", "path": path}))
        _allow(seam.invoke("Glob", {"pattern": "*.json"}))
        _allow(seam.invoke("TaskList", {}))
        _allow(seam.invoke("TaskGet", {"taskId": "101"}))
        _allow(seam.invoke("Bash", _cat(path)))
        _allow(seam.invoke("AskUserQuestion", {"questions": []}))
        _allow(seam.invoke("mcp__github__create_issue", {"title": "x"}))
    assert seam.state_path.read_bytes() == stopped
    # "One metadata write per teammate task that leaves a pending teachback's
    # submission, revision, owner, subject and status as they are, one
    # shutdown request or TaskStop per teammate, and one HALT message per
    # teammate are allowed and do not clear this stop."
    assert "do not clear this stop" in tripping
    note = {"taskId": "104", "metadata": {"note": "seen"}}
    _allow(seam.invoke("TaskUpdate", note))
    _terminal(seam.invoke("TaskUpdate", dict(note, metadata={"note": "again"})))
    repair = {"taskId": "105", "metadata": {"teachback_submit": _submission("repaired")}}
    _terminal(seam.invoke("TaskUpdate", repair))
    halt = {"to": "coder-2", "message": "HALT: SECURITY. Stop work.", "summary": "HALT: SECURITY"}
    _allow(seam.invoke("SendMessage", halt))
    _terminal(seam.invoke("SendMessage", halt))
    _allow(seam.invoke("TaskStop", {"task_id": "coder-1"}))
    _terminal(seam.invoke("TaskStop", {"task_id": "coder-1"}))
    assert _terminal(seam.invoke()) == ending
    assert seam.stall() == json.loads(stopped)[LEAD_TYPE]["acceptance_stall"]
    # "Accept or reject ... and send its paired wake, or delete the task", and
    # "every further one is denied until the pending set changes or the user
    # types a new prompt".
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-1")))
    assert _terminal(seam.invoke()) == ending  # the store does not show it yet
    seam.land("101", status="completed")
    _allow(seam.invoke())  # the pending set changed
    _allow(seam.invoke("TaskUpdate", seam.reject_input("102")))
    _allow(seam.invoke("TaskUpdate", seam.delete_input("103")))


def test_denials_leave_the_turn_running_twice_then_end_it(seam):
    """Counted calls one and two run. Three and four are denied with the
    whole stop text and nothing that ends the turn, so a lead that already
    holds the payload can decide in the same turn. Five and every later one
    are denied and carry continue:false."""
    shapes = []
    for _ in range(7):
        output = _output(seam.invoke())
        shapes.append((
            output.get("hookSpecificOutput", {}).get("permissionDecision"),
            output.get("continue"),
            "stopReason" in output,
            seam.stall()["count"],
            seam.stall()["stopped"],
        ))
    assert shapes == [
        (None, None, False, 1, False),
        (None, None, False, 2, False),
        ("deny", None, False, 3, True),
        ("deny", None, False, 4, True),
        ("deny", False, True, 5, True),
        ("deny", False, True, 5, True),
        ("deny", False, True, 5, True),
    ]
    # Deciding between the two denials is possible and clears the stop.
    seam.write_state({})
    for _ in range(3):
        seam.invoke()
    _terminal(seam.invoke(), ended=False)
    for number in range(1, 6):
        _allow(seam.invoke("TaskUpdate", seam.accept_input(str(100 + number))))
        seam.land(str(100 + number), status="completed")
    _allow(seam.invoke())


# --- near-miss wakes ------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "accepted, carry on",
        {"type": "plan_approval_response", "request_id": "1", "approve": True},
        "accepted #101",
        "accepted task 1011",
    ],
    ids=["no-task", "structured-object", "hash-without-task", "longer-id"],
)
def test_counted_message_to_an_owner_with_an_unsent_wake_names_the_form(seam, message):
    """Once per decision: the notice does not follow later messages."""
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    near_miss = {"to": "coder-1", "message": message}
    _noticed(seam.invoke("SendMessage", near_miss), _notice("coder-1", "101"))
    assert seam.stall()["count"] == 1
    assert "message_sha256" not in seam.section()["acceptance_wakes"]["101"]
    _allow(seam.invoke("SendMessage", near_miss))
    assert seam.stall()["count"] == 2
    _terminal(seam.invoke("SendMessage", near_miss))
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-1")))  # still free


def test_near_miss_denied_at_the_bound_is_told_once_in_the_stop_text(seam):
    """The other order: the first near miss is the denied call."""
    seam.seed_stopped()
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    near_miss = {"to": "coder-1", "message": "accepted, carry on"}
    _terminal(seam.invoke("SendMessage", near_miss), " " + _notice("coder-1", "101"))
    _terminal(seam.invoke("SendMessage", near_miss), ended=True)
    told = seam.state_path.read_bytes()
    _terminal(seam.invoke("SendMessage", near_miss), ended=True)
    assert seam.state_path.read_bytes() == told
    assert "message_sha256" not in seam.section()["acceptance_wakes"]["101"]
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-1")))  # still free


def test_notice_is_per_decision_not_per_owner(seam):
    """A later decision for the same owner is a new exchange and is told once
    more; an old one is not repeated, and neither is the same decision made
    again, which keeps the credit it has."""
    seam.add_gate(6)
    seam.land("106", owner="coder-1")
    unrelated = {"to": "coder-1", "message": "unrelated status"}
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    _noticed(seam.invoke("SendMessage", unrelated), _notice("coder-1", "101"))
    _allow(seam.invoke("TaskUpdate", seam.accept_input("106")))
    _noticed(seam.invoke("SendMessage", unrelated), _notice("coder-1", "106"))
    _terminal(seam.invoke("SendMessage", unrelated))
    _allow(seam.invoke("TaskUpdate", seam.accept_input("106")))
    _terminal(seam.invoke("SendMessage", unrelated))
    for wake in ("Task #101 accepted", "Task #106 accepted"):
        _allow(seam.invoke("SendMessage", {"to": "coder-1", "message": wake}))


def test_two_unsent_wakes_of_one_owner_are_named_together_once(seam):
    seam.add_gate(6)
    seam.land("106", owner="coder-1")
    unrelated = {"to": "coder-1", "message": "unrelated status"}
    for task_id in ("101", "106"):
        _allow(seam.invoke("TaskUpdate", seam.accept_input(task_id)))
    _noticed(seam.invoke("SendMessage", unrelated), _notice("coder-1", "101", "106"))
    _allow(seam.invoke("SendMessage", unrelated))


@pytest.mark.parametrize(
    "recipient",
    ["coder-1@another-team", "coder-2", f"coder-2@{TEAM}", f"@{TEAM}"],
)
def test_message_to_anyone_but_the_owner_spends_no_credit_and_gets_no_notice(
    seam, recipient
):
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    _allow(seam.invoke("SendMessage", {"to": recipient, "message": "Task #101 accepted"}))
    assert seam.stall()["count"] == 1
    assert "message_sha256" not in seam.section()["acceptance_wakes"]["101"]


def test_no_notice_once_the_wake_was_sent_or_without_a_decision(seam):
    unrelated = {"to": "coder-1", "message": "unrelated status"}
    _allow(seam.invoke("SendMessage", unrelated))  # no decision yet
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-1")))
    _allow(seam.invoke("SendMessage", unrelated))  # the wake was sent
    assert seam.stall()["count"] == 2


def test_deleting_a_pending_gate_is_a_resolution(seam):
    seam.seed_stopped()
    stopped = seam.stall()
    _allow(seam.invoke("TaskUpdate", {"taskId": "101", "status": "deleted"}))
    assert seam.stall() == stopped
    _terminal(seam.invoke("TaskUpdate", {"taskId": "201", "status": "deleted"}))
    seam.land("101", status="deleted")
    _allow(seam.invoke())
    assert seam.stall()["count"] == 1


@pytest.mark.parametrize(
    "tool_name, tool_input",
    [
        ("SendMessage", {"to": "coder-1", "message": {"type": "shutdown_request"}}),
        ("TaskStop", {"task_id": "coder-1"}),
        ("TaskStop", {"shell_id": "coder-1"}),
        ("TaskStop", {"task_id": f"coder-1@{TEAM}"}),
        ("TaskStop", {"task_id": "acoder-1-0123456789abcdef"}),
        ("SendMessage", {"to": f"coder-1@{TEAM}", "message": {"type": "shutdown_request"}}),
        ("SendMessage", {"to": "secretary", "message": {"type": "shutdown_request"}}),
        ("TaskStop", {"task_id": f"secretary@{TEAM}"}),
        ("TaskStop", {"task_id": "asecretary-0123456789abcdef"}),
    ],
    ids=["shutdown-request", "task-stop", "task-stop-by-shell-id",
         "task-stop-by-team-agent-id", "task-stop-by-in-process-agent-id",
         "shutdown-request-by-team-agent-id", "shutdown-of-non-owner",
         "team-agent-id-of-non-owner", "in-process-agent-id-of-non-owner"],
)
def test_stopping_a_teammate_is_allowed_once_while_stopped(seam, tool_name, tool_input):
    """One stop per teammate for a pending set, pending owner or not. It is
    not counted and does not clear the stop; the same stop again is denied."""
    seam.seed_stopped()
    stopped = seam.stall()
    _allow(seam.invoke(tool_name, tool_input))
    assert seam.stall() == stopped
    keys = seam.section()["acceptance_ledger"]["keys"]
    assert len(keys) == 1 and keys[0][0] == "stop"
    _terminal(seam.invoke(tool_name, tool_input))
    assert seam.section()["acceptance_ledger"]["keys"] == keys


@pytest.mark.parametrize(
    "tool_name, tool_input",
    [
        ("SendMessage", {"to": "team-lead", "message": {"type": "shutdown_request"}}),
        ("SendMessage", {"to": "nobody", "message": {"type": "shutdown_request"}}),
        ("SendMessage", {"to": "coder-1", "message": {"type": "plan_approval_response"}}),
        ("TaskStop", {"task_id": "b1234567"}),
        ("TaskStop", {"task_id": "coder-1@another-team"}),
        ("TaskStop", {"task_id": "acoder-1-0123456789abcdefX"}),
        ("TaskStop", {"task_id": "anobody-0123456789abcdef"}),
        ("TaskStop", {}),
    ],
    ids=["shutdown-of-the-lead", "shutdown-of-a-stranger", "other-structured-message",
         "background-task-id", "agent-id-in-another-team",
         "malformed-in-process-agent-id", "in-process-agent-id-of-a-stranger",
         "no-target"],
)
def test_stops_aimed_elsewhere_stay_contained(seam, tool_name, tool_input):
    seam.seed_stopped()
    _terminal(seam.invoke(tool_name, tool_input))


# --- paired wakes in any order ------------------------------------------------


def test_sent_wake_stops_being_free_after_another_message_to_that_owner(seam):
    """The identical wake stays free as a retry, until a different message to
    its recipient shows the lead has moved on; then it is an ordinary message."""
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    for _ in range(2):
        _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.count() == 0
    _allow(seam.invoke("SendMessage", {"to": "coder-1", "message": "unrelated note"}))
    assert seam.stall()["count"] == 1
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.stall()["count"] == 2


def test_unsent_wake_survives_another_message_to_that_owner(seam):
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    unrelated = {"to": "coder-1", "message": "unrelated note"}
    _noticed(seam.invoke("SendMessage", unrelated), _notice("coder-1", "101"))
    assert seam.stall()["count"] == 1
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.stall()["count"] == 1


def test_message_to_someone_else_retires_no_credit(seam):
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    _allow(seam.invoke("SendMessage", {"to": "coder-2", "message": "unrelated note"}))
    assert seam.stall()["count"] == 1
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.stall()["count"] == 1


def test_denied_message_retires_no_credit(seam):
    """While stopped, a different message to the woken owner is denied and so
    was never sent; the identical wake stays a free retry."""
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    _allow(seam.invoke())
    _allow(seam.invoke())
    _terminal(seam.invoke())
    _terminal(seam.invoke("SendMessage", {"to": "coder-1", "message": "unrelated note"}))
    _allow(seam.invoke("SendMessage", seam.wake_input()))


def test_sent_wake_is_retired_with_no_teachback_pending(seam):
    for number in range(2, 6):
        (seam.tasks_dir / f"{100 + number}.json").unlink()
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    _allow(seam.invoke("SendMessage", {"to": "coder-1", "message": "unrelated note"}))
    credits = json.loads(seam.state_path.read_text())[LEAD_TYPE]["acceptance_wakes"]
    assert credits == {}


def test_batched_accepts_then_batched_wakes_are_all_free(seam):
    seam.seed_stopped()
    stopped = seam.stall()
    for task_id in ("101", "102", "103", "104"):
        _allow(seam.invoke("TaskUpdate", seam.accept_input(task_id)))
        # Only the first accept is under the stopped set; each later one is
        # the first key of a new pending set, whose episode starts at zero.
        assert seam.stall() == stopped if task_id == "101" else seam.count() == 0
        seam.land(task_id, status="completed")
    for number in (1, 2, 3, 4):
        _allow(seam.invoke("SendMessage", seam.wake_input(f"coder-{number}")))
        assert seam.count() == 0
        assert seam.section()["acceptance_wakes"][str(100 + number)]["sends"] == 1
    _allow(seam.invoke())  # only 105 is pending now: a new episode
    assert seam.stall()["count"] == 1


def test_teachback_arriving_between_accept_and_wake_keeps_the_wake_free(seam):
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    seam.write_task({
        "id": "106",
        "subject": "coder-1: TEACHBACK for a second dispatch",
        "status": "in_progress",
        "owner": "coder-1",
        "metadata": {"teachback_submit": _submission("arrived in between")},
    })
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.count() == 0


def test_wake_reference_is_case_insensitive_but_bound_to_the_exact_id(seam):
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    longer_id = {"to": "coder-1", "message": "accepted task #1011"}
    _noticed(seam.invoke("SendMessage", longer_id), _notice("coder-1", "101"))
    assert seam.stall()["count"] == 1
    lower_case = {"to": "coder-1", "message": "teachback accepted on task #101."}
    _allow(seam.invoke("SendMessage", lower_case))
    assert seam.stall()["count"] == 1



@pytest.mark.parametrize("message", ["Task #101 accepted", "accepted task 101", "Task#101 accepted"])
def test_wake_reference_forms_with_a_separator_are_free(seam, message):
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    _allow(seam.invoke("SendMessage", {"to": "coder-1", "message": message}))
    assert seam.count() == 0


@pytest.mark.parametrize("message", ["accepted task101", "see task101.json"])
def test_task_glued_to_the_id_is_not_a_wake_and_keeps_the_real_one_free(seam, message):
    """A near miss is counted and records nothing on the credit, so the real
    wake that follows is still the free one."""
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    glued = {"to": "coder-1", "message": message}
    _noticed(seam.invoke("SendMessage", glued), _notice("coder-1", "101"))
    assert seam.stall()["count"] == 1
    assert seam.section()["acceptance_wakes"]["101"].get("message_sha256") is None
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.stall()["count"] == 1


# --- frames that are not the lead's ------------------------------------------


OWN_SESSION = "cccccccc-0000-4000-8000-000000000103"


@pytest.mark.parametrize(
    "session_id, identity",
    [
        # In the lead's process the frame shares the lead's session id.
        (LEAD_SESSION, {"agent_type": "coder-1", "agent_id": "acoder-1-0123456789abcdef"}),
        (LEAD_SESSION, {"agent_type": "general-purpose", "agent_id": "a41556261a05e62df"}),
        # In its own process it has its own session id and no agent_id.
        (OWN_SESSION, {"agent_type": "pact-test-engineer"}),
        (OWN_SESSION, {"agent_type": "pact-test-engineer", "team_name": TEAM}),
    ],
    ids=["in-process-teammate", "in-process-subagent", "own-process-teammate",
         "own-process-teammate-naming-the-team"],
)
def test_teammate_and_subagent_frames_are_never_the_lead(seam, session_id, identity):
    """While the lead is stopped, a non-lead agent_type is allowed again and
    again and leaves the state untouched, in either process layout."""
    before = seam.seed_stopped()
    for _ in range(4):
        _allow(seam.invoke(role="plain", session_id=session_id, extra=identity))
    assert seam.state_path.read_bytes() == before
    _terminal(seam.invoke())


def test_agent_id_presence_does_not_decide_the_role(seam):
    """An untyped frame in the lead's session is counted as the lead with or
    without an agent_id: own-process frames never carry one, so its presence
    says nothing about role."""
    _allow(seam.invoke(role="plain", extra={"agent_id": "a41556261a05e62df"}))
    state = json.loads(seam.state_path.read_text(encoding="utf-8"))
    assert state[""]["acceptance_stall"]["count"] == 1
    _allow(seam.invoke(role="plain"))
    state = json.loads(seam.state_path.read_text(encoding="utf-8"))
    assert state[""]["acceptance_stall"]["count"] == 2
    # The in-process teammate id shape: the frame is still the lead's.
    _terminal(seam.invoke(role="plain", extra={"agent_id": "acoder-1-0123456789abcdef"}))


def test_local_lead_spellings_match_the_shared_set():
    import acceptance_stall_gate
    from shared.pact_context import LEAD_AGENT_TYPES

    assert acceptance_stall_gate._LEAD_AGENT_TYPES == LEAD_AGENT_TYPES


def test_local_signal_task_types_match_the_shared_tuple():
    import acceptance_stall_gate
    from shared.agent_handoff_marker import SIGNAL_TASK_TYPES

    assert acceptance_stall_gate._SIGNAL_TASK_TYPES == SIGNAL_TASK_TYPES


_IMPORT_PROBE = """
import io, runpy, sys
sys.stdin = io.StringIO(sys.argv[2])
try:
    runpy.run_path(sys.argv[1], run_name="__main__")
except SystemExit:
    pass
print(any(name.startswith("shared.") for name in sys.modules), file=sys.stderr)
"""


@pytest.mark.parametrize(
    "frame_kwargs, loads_shared",
    [
        ({"role": "teammate"}, "False"),
        (
            {"role": "plain", "extra": {
                "agent_type": "general-purpose", "agent_id": "a41556261a05e62df",
            }},
            "False",
        ),
        ({"tool_name": "AskUserQuestion"}, "False"),
        ({}, "True"),
        ({"role": "plain"}, "True"),
        (
            {"role": "plain",
             "session_id": "eeeeeeee-0000-4000-8000-000000000105"},
            "False",
        ),
    ],
    ids=[
        "teammate", "subagent", "uncounted-tool", "lead", "untyped",
        "untyped-no-team",
    ],
)
def test_non_lead_agent_types_and_uncounted_tools_exit_before_the_shared_import(
    seam, frame_kwargs, loads_shared
):
    kwargs = {"tool_name": "TaskCreate", "tool_input": {"subject": "x"}, **frame_kwargs}
    frame = seam.frame(kwargs.pop("tool_name"), kwargs.pop("tool_input"), **kwargs)
    env = os.environ.copy()
    env.update({
        "HOME": str(seam.root),
        "CLAUDE_CONFIG_DIR": str(seam.config),
        "CLAUDE_PROJECT_DIR": str(seam.project),
        # The hook imports its siblings; run under runpy it gets no script
        # directory on the path, so the probe is given it here.
        "PYTHONPATH": str(HOOK.parent),
    })
    proc = subprocess.run(
        [CHILD_PYTHON, "-c", _IMPORT_PROBE, str(HOOK), json.dumps(frame)],
        capture_output=True, text=True, env=env, timeout=30, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"suppressOutput": True}
    assert proc.stderr.strip().splitlines()[-1] == loads_shared


# --- one arm per guard clause -------------------------------------------------


def test_only_a_task_update_is_an_authority_write():
    owned = _owned(**{"101": {}})
    completed = {"taskId": "101", "status": "completed"}
    assert _decision("TaskUpdate", completed, owned) == "accepted"
    assert _decision("TaskGet", completed, owned) is None
    assert _decision("TaskCreate", completed, owned) is None


def test_pending_selection_needs_a_teachback_subject_an_owner_and_an_id(
    seam, monkeypatch
):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    valid = {"teachback_submit": _submission()}
    seam.write_task({
        "id": "108",
        "subject": "coder-1: implement safeguards",
        "status": "in_progress",
        "owner": "coder-1",
        "metadata": valid,
    })
    seam.write_task({
        "id": "109",
        "subject": "coder-1: TEACHBACK with a blank owner",
        "status": "in_progress",
        "owner": "   ",
        "metadata": valid,
    })
    _write_json(seam.tasks_dir / "110.json", {
        "id": "   ",
        "subject": "coder-1: TEACHBACK with a blank id",
        "status": "in_progress",
        "owner": "coder-1",
        "metadata": valid,
    })
    from acceptance_stall_gate import pending_teachbacks

    assert [
        entry.task_id for entry in pending_teachbacks(TEAM, TEAM)
    ] == ["101", "102", "103", "104", "105"]


_STOPPED_RECORD = {
    "version": 1, "team": TEAM, "signature": "s1", "count": 3, "stopped": True,
}


@pytest.mark.parametrize(
    "record",
    [
        dict(_STOPPED_RECORD, version=2),
        dict(_STOPPED_RECORD, count=7, stopped=False),
        dict(_STOPPED_RECORD, count=True, stopped=False),
        dict(_STOPPED_RECORD, count=1),
        dict(_STOPPED_RECORD, team="another-team"),
    ],
    ids=[
        "unknown-version", "count-out-of-range", "count-is-a-bool",
        "stopped-below-the-bound", "another-team",
    ],
)
def test_advance_stall_starts_over_from_a_record_it_cannot_use(record):
    from acceptance_stall_gate import advance_stall

    new, terminal = advance_stall(record, team=TEAM, signature="s1")
    assert new == {
        "version": 1, "team": TEAM, "signature": "s1", "count": 1, "stopped": False,
        "owners": {},
    }
    assert terminal is False


def test_transcript_that_cannot_be_opened_reads_as_none(tmp_path):
    from acceptance_stall_gate import _transcript_tail

    missing = tmp_path / "no-such-transcript.jsonl"
    assert _transcript_tail({"transcript_path": str(missing)}) is None


def test_relative_transcript_path_reads_as_none(tmp_path, monkeypatch):
    """A relative path is refused even when it names a readable file in
    the working directory."""
    from acceptance_stall_gate import _transcript_tail

    (tmp_path / "transcript.jsonl").write_bytes(b'{"type": "user"}\n')
    monkeypatch.chdir(tmp_path)
    assert _transcript_tail({"transcript_path": "transcript.jsonl"}) is None


def test_transcript_that_is_no_regular_file_reads_as_none():
    """The null device opens, seeks and reads as empty; only the
    regular-file check makes it None rather than b''."""
    from acceptance_stall_gate import _transcript_tail

    assert _transcript_tail({"transcript_path": os.devnull}) is None


def test_needle_lines_that_are_json_but_not_objects_are_skipped():
    """A list or string carrying the needle parses but is no entry;
    the object lines on either side of it are still yielded, newest first."""
    from acceptance_stall_gate import _entries_carrying

    tail = b'{"old": "N"}\n["N"]\n"N"\n{"new": "N"}\n[1, "N"]\n'
    assert list(_entries_carrying(tail, b"N")) == [{"new": "N"}, {"old": "N"}]


def test_wake_credits_are_capped_and_drop_the_oldest(seam):
    credit = dict(_GOOD_CREDIT, owner="coder-9")
    seam.write_state({
        LEAD_TYPE: {"acceptance_wakes": {f"old-{n}": credit for n in range(64)}}
    })
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    credits = seam.section()["acceptance_wakes"]
    assert len(credits) == 64
    assert "old-0" not in credits
    assert "old-1" in credits
    assert credits["101"]["owner"] == "coder-1"


@pytest.mark.parametrize(
    "credit, landed",
    [
        (
            {"decision": "undecided"},
            {"metadata": {"teachback_rejection": {"revision_number": 1}}},
        ),
        ({"owner": 5}, {"status": "completed"}),
        (
            {"decision": "rejected", "revision": "one"},
            {"metadata": {"teachback_rejection": {"revision_number": 1}}},
        ),
        ({"team": "another-team"}, {"status": "completed"}),
    ],
    ids=[
        "unknown-decision", "owner-not-a-string", "revision-not-a-number",
        "another-team",
    ],
)
def test_a_wake_credit_the_gate_cannot_trust_buys_nothing(seam, credit, landed):
    """The decision is visible in the store, so only the credit is at fault."""
    seam.seed_credit("101", **credit)
    seam.land("101", **landed)
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.stall()["count"] == 1


def test_wake_to_another_member_naming_the_decided_task_is_counted(seam):
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    wrong_recipient = {"to": "coder-2", "message": "Task #101 resolution wake"}
    _allow(seam.invoke("SendMessage", wrong_recipient))
    assert seam.stall()["count"] == 1


def test_second_different_message_naming_the_decided_task_is_counted(seam):
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.count() == 0
    follow_up = {"to": "coder-1", "message": "Task #101: one more thing"}
    _allow(seam.invoke("SendMessage", follow_up))
    assert seam.stall()["count"] == 1
    # The follow-up retired the credit, so the recorded wake now counts too.
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.stall()["count"] == 2


def test_wake_after_the_decided_gate_changed_owner_is_counted(seam):
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed", owner="coder-2")
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.stall()["count"] == 1


def test_wake_follows_a_delete_whose_task_file_is_gone(seam):
    _allow(seam.invoke("TaskUpdate", seam.delete_input("101")))
    (seam.tasks_dir / "101.json").unlink()
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.count() == 0


def test_wake_for_an_accept_whose_task_file_is_gone_is_counted(seam):
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    (seam.tasks_dir / "101.json").unlink()
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.stall()["count"] == 1


def test_messages_with_nothing_pending_are_never_counted(seam):
    for gate in seam.pending_gates():
        seam.land(gate["id"], status="completed")
    status = {"to": "coder-1", "message": "status"}
    for _ in range(4):
        _allow(seam.invoke("SendMessage", status))
    assert not seam.state_path.exists()


def test_frame_of_another_hook_event_is_ignored(seam):
    before = seam.seed_stopped()
    _allow(seam.invoke(extra={"hook_event_name": "PostToolUse"}))
    assert seam.state_path.read_bytes() == before
    _terminal(seam.invoke())


def test_separate_process_teammate_frame_without_agent_type_is_not_the_lead(seam):
    """A teammate in its own process has its own session id and no context;
    its frame names its team and itself, which resolves the same store."""
    own_session = "cccccccc-0000-4000-8000-000000000103"
    teammate = {"team_name": TEAM, "teammate_name": "coder-1"}
    for _ in range(4):
        _allow(seam.invoke(role="plain", session_id=own_session, extra=teammate))
    assert not (seam.config / "pact-filler-state").exists()


def test_lead_typed_frame_is_counted_from_a_session_the_team_does_not_record(seam):
    """The lead agent type alone admits the frame; the session check is for
    frames that carry no agent type."""
    other_session = "dddddddd-0000-4000-8000-000000000104"
    named = {"team_name": TEAM, "teammate_name": "coder-1"}
    for _ in range(2):
        _allow(seam.invoke(session_id=other_session, extra=named))
    _terminal(seam.invoke(session_id=other_session, extra=named))


def test_session_id_that_cannot_be_a_file_name_is_allowed_without_a_word(seam):
    """The frame names its own team, so the store resolves without a context.
    No state file can be named for it, so nothing is counted and nothing said."""
    named = {"team_name": TEAM, "teammate_name": "coder-1"}
    for _ in range(4):
        proc = seam.invoke(session_id="lead.session", extra=named)
        _allow(proc)
        assert proc.stderr == ""
    assert not (seam.config / "pact-filler-state").exists()


# --- untyped frames: the early exit must not skip a real lead -----------------


def _drop_context(seam: Seam) -> None:
    for path in (seam.config / "pact-sessions").glob("*/*/pact-session-context.json"):
        path.unlink()


@pytest.mark.parametrize("route", ["team_name", "registry"])
def test_untyped_lead_frame_without_a_context_is_still_counted(seam, route):
    """Each route that resolves a team without a session context keeps the
    full check: the session is the one the team config records as its lead."""
    _drop_context(seam)
    extra = {}
    if route == "team_name":
        extra = {"team_name": TEAM, "teammate_name": "coder-1"}
    else:
        registry = seam.config / "pact-sessions" / ".teammate-registry.jsonl"
        registry.write_text(
            json.dumps({"session_id": LEAD_SESSION, "value": f"coder-1@{TEAM}"})
            + "\n",
            encoding="utf-8",
        )
    for _ in range(2):
        _allow(seam.invoke(role="plain", extra=extra))
    _terminal(seam.invoke(role="plain", extra=extra))


@pytest.mark.parametrize("extra", [{}, {"agent_id": f"coder-1@{TEAM}"}], ids=["bare", "agent-id"])
def test_untyped_frame_that_can_resolve_no_team_writes_nothing(seam, extra):
    """The lead's own frame carries no agent_id, so a name@team agent_id alone
    does not keep an untyped frame in the full check."""
    _drop_context(seam)
    for _ in range(4):
        _allow(seam.invoke(role="plain", extra=extra))
    assert not (seam.config / "pact-filler-state").exists()


@pytest.mark.parametrize("raw", [None, "", "  ", "~", "~/cfg", "/abs/cfg", "rel"])
def test_local_config_root_matches_the_shared_resolver(monkeypatch, raw):
    import acceptance_stall_gate as gate
    from shared.paths import get_claude_config_dir

    # The suite redirects Path.home; the hook's own process reads HOME.
    monkeypatch.setenv("HOME", str(Path.home()))
    if raw is None:
        monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", raw)
    assert gate._config_root() == str(get_claude_config_dir())


def test_may_resolve_a_team_answers_true_on_every_doubt(seam, monkeypatch):
    import acceptance_stall_gate as gate

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    other = "eeeeeeee-0000-4000-8000-000000000105"
    assert gate.may_resolve_a_team({"session_id": LEAD_SESSION}) is True
    assert gate.may_resolve_a_team({"session_id": other}) is False
    assert gate.may_resolve_a_team({}) is False
    assert gate.may_resolve_a_team({"session_id": "lead.session"}) is True
    assert gate.may_resolve_a_team({"session_id": 7}) is True
    assert gate.may_resolve_a_team({"session_id": other, "team_name": "t"}) is True
    assert gate.may_resolve_a_team({"session_id": other, "agent_id": "a@t"}) is False
    monkeypatch.setattr(gate, "_config_root", lambda: 1 / 0)
    assert gate.may_resolve_a_team({"session_id": other}) is True


@pytest.mark.parametrize(
    "size, named, found",
    [(1 << 20, True, True), ((1 << 20) + 1, True, False), (1 << 20, False, False)],
)
def test_the_registry_is_read_up_to_one_mebibyte(seam, monkeypatch, size, named, found):
    """A registry row is found in a registry of exactly 1 MiB; one byte more
    and the registry reads as missing. A registry that does not name the
    session resolves nothing, and the read itself stops one byte past 1 MiB."""
    import acceptance_stall_gate as gate

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    other = "eeeeeeee-0000-4000-8000-000000000105"
    row = json.dumps({"session_id": other, "name": "coder-1@" + TEAM}) + "\n"
    if not named:
        row = row.replace(other, "f" * len(other))
    padding = "x" * (size - len(row) - 1) + "\n"
    registry = seam.config / "pact-sessions" / ".teammate-registry.jsonl"
    registry.write_text(padding + row, encoding="utf-8")
    assert registry.stat().st_size == size
    reads = []

    class _Recorded:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.handle.close()

        def read(self, limit=-1):
            reads.append(limit)
            return self.handle.read(limit)

    monkeypatch.setattr(
        gate, "open", lambda *a, **k: _Recorded(open(*a, **k)), raising=False
    )
    assert gate.may_resolve_a_team({"session_id": other}) is found
    assert reads == [(1 << 20) + 1]


# --- one uncounted read of each pending teachback's own task file -------------


def _cat(path: str, jq: str = ".metadata.teachback_submit") -> dict:
    return {"command": f'cat "{path}" | jq {jq}'}


def test_owner_stop_text_and_behaviour_agree(seam):
    """The stop text says an owner stop does not clear the stop; it does not."""
    seam.seed_stopped()
    shutdown = {"to": "coder-1", "message": {"type": "shutdown_request"}}
    _allow(seam.invoke("SendMessage", shutdown))
    reason = _terminal(seam.invoke())
    assert "one shutdown request or TaskStop per teammate" in reason
    assert "are allowed and do not clear this stop" in reason
    assert "or stop its owner" not in reason


def test_message_retires_only_the_credits_of_its_own_team(seam):
    """One session can hold sent-wake credits for the same owner name on two
    teams; a message on this team leaves the other team's credit alone."""
    sent = dict(_GOOD_CREDIT, message_sha256="a" * 64)
    seam.write_state({LEAD_TYPE: {"acceptance_wakes": {
        "101": dict(sent, team=TEAM),
        "901": dict(sent, team="another-team"),
    }}})
    _allow(seam.invoke("SendMessage", {"to": "coder-1", "message": "status"}))
    assert list(seam.section()["acceptance_wakes"]) == ["901"]


# --- completion-authority work on any teammate's task is never counted --------

_HANDOFF = {"produced": "the safeguards", "decisions": "none"}
_REJECTION = {
    "reason": "revise",
    "corrections": ["correct the omission"],
    "since": "2026-12-03T00:00:00+00:00",
    "revision_number": 1,
}


def _work_delivered(seam: Seam, number: int = 5) -> str:
    """Another teammate's work task with its HANDOFF in, while the five
    teachbacks of the fixture are still pending."""
    task_id = str(200 + number)
    seam.land(task_id, status="in_progress", metadata={"handoff": dict(_HANDOFF)})
    return task_id


def _documented(task_id: str, field: str = "handoff") -> dict:
    # The documented read with {config_dir} substituted by an absolute root.
    path = f"/config-root/tasks/{TEAM}/{task_id}.json"
    return _cat(path, f".metadata.{field}")


# Every call pact-completion-authority.md has the lead make on a teammate's
# task, as (name, calls). Each call is (tool, input, what lands in the store
# when the harness runs it).
_AUTHORITY_CALLS = {
    "accept-pair": [
        ("TaskUpdate", {"taskId": "205", "status": "completed"}, {"status": "completed"}),
        ("SendMessage", {
            "to": "coder-5",
            "message": "[team-lead→coder-5] Task #205 accepted. Work complete.",
            "summary": "Task accepted",
        }, None),
    ],
    "handoff-rejection-pair": [
        ("TaskUpdate", {"taskId": "205", "metadata": {"handoff_rejection": _REJECTION}},
         {"metadata": {"handoff_rejection": _REJECTION}}),
        ("SendMessage", {
            "to": "coder-5",
            "message": "[team-lead→coder-5] HANDOFF rejected on Task #205. Revise.",
        }, None),
    ],
    "accept-pair-to-name-at-team": [
        ("TaskUpdate", {"taskId": "205", "status": "completed"}, {"status": "completed"}),
        ("SendMessage", {"to": f"coder-5@{TEAM}", "message": "Task #205 accepted"}, None),
    ],
    "forced-completion": [
        ("TaskStop", {"task_id": "coder-5"}, None),
        ("TaskUpdate", {
            "taskId": "205", "status": "completed",
            "metadata": {"terminated": True, "reason": "unrecoverable"},
        }, {"status": "completed"}),
    ],
    "audit-read-then-accept-pair": [
        ("Bash", _documented("205"), None),
        ("TaskUpdate", {"taskId": "205", "status": "completed"}, {"status": "completed"}),
        ("SendMessage", {"to": "coder-5", "message": "Task #205 accepted"}, None),
    ],
    "accept-pair-then-deferred-audit-read": [
        ("TaskUpdate", {"taskId": "205", "status": "completed"}, {"status": "completed"}),
        ("SendMessage", {"to": "coder-5", "message": "Task #205 accepted"}, None),
        ("Read", {"file_path": "TASKS/205.json"}, None),
    ],
    "integrity-finding": [
        ("TaskUpdate", {"taskId": "205", "metadata": {"integrity_finding": "disk differs"}},
         {"metadata": {"integrity_finding": "disk differs"}}),
    ],
    "payload-repair": [
        ("TaskUpdate", {"taskId": "205", "metadata": {"handoff": {"produced": "from the message"}}},
         {"metadata": {"handoff": {"produced": "from the message"}}}),
    ],
    "resolution-record-on-a-completed-gate": [
        ("TaskUpdate", {"taskId": "106", "metadata": {"teachback_resolution": {"conditions_met": True}}},
         {"metadata": {"teachback_resolution": {"conditions_met": True}}}),
    ],
    "accept-then-reject-two-owners": [
        ("TaskUpdate", {"taskId": "205", "status": "completed"}, {"status": "completed"}),
        ("TaskUpdate", {"taskId": "204", "metadata": {"handoff_rejection": _REJECTION}},
         {"metadata": {"handoff_rejection": _REJECTION}}),
        ("SendMessage", {"to": "coder-4", "message": "Rejected on Task #204. Revise."}, None),
        ("SendMessage", {"to": "coder-5", "message": "Task #205 accepted"}, None),
    ],
}


@pytest.mark.parametrize("lands", [False, True], ids=["frames-first", "store-written"])
@pytest.mark.parametrize("name", list(_AUTHORITY_CALLS))
def test_completion_authority_calls_on_another_task_are_free_while_stopped(
    seam, name, lands
):
    """With other teammates' teachbacks pending and the stop in force, every
    call the completion-authority protocol has the lead make on any teammate's
    task is allowed and leaves the count alone, whether or not the store shows
    each write before the next call. The stop itself stays in force."""
    _work_delivered(seam, 5)
    _work_delivered(seam, 4)
    seam.write_task({
        "id": "106", "subject": "coder-5: TEACHBACK for the audit",
        "status": "completed", "owner": "coder-5",
        "metadata": {"teachback_submit": _submission()},
    })
    seam.seed_stopped()
    stopped = seam.stall()
    for tool_name, tool_input, landing in _AUTHORITY_CALLS[name]:
        tool_input = {
            key: value.replace("TASKS", str(seam.tasks_dir))
            if isinstance(value, str) else value
            for key, value in tool_input.items()
        }
        _allow(seam.invoke(tool_name, tool_input))
        if lands and landing:
            seam.land(tool_input["taskId"], **json.loads(json.dumps(landing)))
        assert seam.stall() == stopped
    _terminal(seam.invoke())


def test_another_teammates_accept_pair_is_never_split(seam):
    """The reported sequence, from a clean count: read the HANDOFF, complete
    the task, wake its owner. None of the three is counted, so the two calls
    the lead is allowed are still unspent afterwards."""
    task_id = _work_delivered(seam)
    _allow(seam.invoke("Bash", _documented(task_id)))
    _allow(seam.invoke("TaskUpdate", seam.accept_input(task_id)))
    seam.land(task_id, status="completed")
    _allow(seam.invoke("SendMessage", {"to": "coder-5", "message": "Task #205 accepted"}))
    assert seam.count() == 0
    _allow(seam.invoke())
    _allow(seam.invoke())
    _terminal(seam.invoke())


@pytest.mark.parametrize(
    "tool_name, tool_input, landing",
    [
        ("TaskUpdate", {"taskId": "205", "status": "completed"}, {"status": "completed"}),
        ("TaskUpdate", {"taskId": "205", "metadata": {"handoff_rejection": _REJECTION}},
         {"metadata": {"handoff_rejection": _REJECTION}}),
        ("TaskUpdate", {"taskId": "205", "metadata": {"integrity_finding": "x"}},
         {"metadata": {"integrity_finding": "x"}}),
    ],
    ids=["accept", "rejection", "audit-note"],
)
def test_authority_call_repeated_after_it_landed_is_an_ordinary_call(
    seam, tool_name, tool_input, landing
):
    """Each is free once. The same call again, with the store already showing
    it, changes nothing and is denied while stopped like any other call."""
    _work_delivered(seam)
    seam.seed_stopped()
    tool_input = {
        key: value.replace("TASKS", str(seam.tasks_dir))
        if isinstance(value, str) else value
        for key, value in tool_input.items()
    }
    _allow(seam.invoke(tool_name, tool_input))
    if landing:
        seam.land("205", **json.loads(json.dumps(landing)))
    _terminal(seam.invoke(tool_name, tool_input))


@pytest.mark.parametrize(
    "tool_input",
    [
        {"taskId": "205", "status": "in_progress"},
        {"taskId": "205", "status": "pending"},
        {"taskId": "205", "status": "deleted"},
        {"taskId": "205", "owner": "coder-2"},
        {"taskId": "205", "subject": "coder-5: something else"},
        {"taskId": "205", "addBlockedBy": ["101"]},
        {"taskId": "205", "metadata": {}},
        {"taskId": "205", "metadata": "a note"},
        {"taskId": "301", "status": "completed"},
        {"taskId": "301", "metadata": {"note": "x"}},
        {"taskId": "302", "status": "completed"},
        {"taskId": "303", "status": "completed"},
        {"taskId": "304", "status": "completed"},
        {"taskId": "304", "metadata": {"note": "x"}},
        {"taskId": "305", "status": "completed"},
        {"taskId": "305", "metadata": {"note": "x"}},
        {"taskId": "999", "status": "completed"},
        {"status": "completed"},
    ],
    ids=[
        "claim", "back-to-pending", "delete-a-work-task", "reassign", "rename",
        "add-blocker", "empty-metadata", "metadata-not-an-object",
        "lead-owned-complete", "lead-owned-note", "main-owned", "unowned",
        "lead-at-team-complete", "lead-at-team-note", "main-at-team-complete",
        "main-at-team-note", "no-such-task", "no-task-id",
    ],
)
def test_task_updates_outside_completion_authority_stay_contained(seam, tool_input):
    """Only a completion, a rejection or another metadata write on a task a
    TEAMMATE owns is the lead's completion-authority work."""
    _work_delivered(seam)
    for task_id, owner in (
        ("301", "team-lead"), ("302", "main"), ("303", ""),
        ("304", f"team-lead@{TEAM}"), ("305", f"main@{TEAM}"),
    ):
        seam.write_task({
            "id": task_id, "subject": "feature task", "status": "in_progress",
            "owner": owner, "metadata": {"handoff": dict(_HANDOFF)},
        })
    seam.seed_stopped()
    _terminal(seam.invoke("TaskUpdate", tool_input))


def test_decision_with_nothing_pending_still_frees_its_wake(seam):
    """An accept made while no teachback is pending leaves its credit, so the
    wake is not counted when a teachback lands between the two calls."""
    for gate in seam.pending_gates():
        seam.land(gate["id"], status="completed")
    task_id = _work_delivered(seam)
    _allow(seam.invoke("TaskUpdate", seam.accept_input(task_id)))
    assert seam.section()["acceptance_wakes"][task_id]["owner"] == "coder-5"
    # Nothing is pending, so nothing is counted and no key is drawn.
    assert "acceptance_ledger" not in seam.section()
    seam.land(task_id, status="completed")
    seam.add_gate(1)
    _allow(seam.invoke())
    _allow(seam.invoke())
    _allow(seam.invoke("SendMessage", {"to": "coder-5", "message": "Task #205 accepted"}))
    assert seam.stall()["count"] == 2
    _terminal(seam.invoke())


def test_other_task_wake_credit_follows_the_same_rules(seam):
    """The credit for another teammate's task is one exchange: a message that
    does not name the task is counted and told once, the wake is then free,
    and a different message afterwards retires it."""
    task_id = _work_delivered(seam)
    _allow(seam.invoke("TaskUpdate", seam.accept_input(task_id)))
    seam.land(task_id, status="completed")
    stray = {"to": "coder-5", "message": "good work"}
    _noticed(seam.invoke("SendMessage", stray), _notice("coder-5", "205"))
    assert seam.stall()["count"] == 1
    wake = {"to": "coder-5", "message": "Task #205 accepted"}
    _allow(seam.invoke("SendMessage", wake))
    _allow(seam.invoke("SendMessage", wake))
    assert seam.stall()["count"] == 1
    _allow(seam.invoke("SendMessage", {"to": "coder-5", "message": "task205 next"}))
    assert seam.stall()["count"] == 2
    _terminal(seam.invoke("SendMessage", wake))


# --- a task file that cannot be read is not a change of the pending set ------


def _stop_by_calls(seam: Seam) -> dict:
    _allow(seam.invoke())
    _allow(seam.invoke())
    _terminal(seam.invoke())
    return seam.stall()


@pytest.mark.parametrize(
    "damage", ["", '{"id": "101", "status"', "[1, 2]", "\x00\xff"],
    ids=["truncated-empty", "cut-part-way", "not-an-object", "not-text"],
)
def test_unreadable_pending_file_keeps_the_stop_and_its_restore_gives_no_calls(
    seam, damage
):
    stopped = _stop_by_calls(seam)
    assert stopped["owners"]["101"] == "coder-1"
    path = seam.tasks_dir / "101.json"
    whole = path.read_bytes()
    before = seam.state_path.read_bytes()
    path.write_bytes(damage.encode("latin-1"))
    reason = _terminal(seam.invoke(), ended=False)
    assert _named(1, 2, 3, 4, 5) in reason
    assert _context(seam.invoke("REPL", {})).startswith(WRAPPER_STOPPED_PREFIX)
    path.write_bytes(whole)
    _terminal(seam.invoke(), ended=True)
    assert seam.stall() == dict(stopped, count=5)
    assert seam.state_path.read_bytes() != before


def test_unreadable_pending_file_does_not_reset_the_count(seam):
    _allow(seam.invoke())
    path = seam.tasks_dir / "103.json"
    whole = path.read_bytes()
    path.write_bytes(b"")
    _allow(seam.invoke())
    assert seam.stall()["count"] == 2
    path.write_bytes(whole)
    _terminal(seam.invoke())


def test_unreadable_pending_gate_can_still_be_decided(seam):
    """The lead is not locked in by a damaged file: one write to that gate is
    free, and so is one deletion of it, whatever came before. Nothing shows
    what a second write would change, so it is counted."""
    _stop_by_calls(seam)
    (seam.tasks_dir / "101.json").write_bytes(b"")
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    assert seam.section()["acceptance_wakes"]["101"]["owner"] == "coder-1"
    _terminal(
        seam.invoke("TaskUpdate", seam.reject_input("101")),
        " PACT acceptance-stall: this reject" + _UNREADABLE + _WRITE_USED,
    )
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-1")))
    _allow(seam.invoke("TaskUpdate", seam.delete_input("101")))
    # The deletion that did not land is free once, not for ever.
    _terminal(
        seam.invoke("TaskUpdate", seam.delete_input("101")),
        " PACT acceptance-stall: this delete" + _UNREADABLE + _DELETE_USED,
    )
    assert seam.section()["acceptance_ledger"]["keys"] == [
        ["write", "101", 0], ["delete", "101", 0],
    ]


def test_decision_on_an_unreadable_gate_keeps_the_gates_revision(seam):
    seam.land("101", metadata={"revision_number": 2})
    _stop_by_calls(seam)
    (seam.tasks_dir / "101.json").write_bytes(b"")
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    assert seam.section()["acceptance_wakes"]["101"]["revision"] == 2


def test_pending_file_that_is_gone_or_changed_is_a_change(seam):
    """A deleted file is a deleted task and a file that reads is whatever it
    says: both start a new episode, as before."""
    _stop_by_calls(seam)
    (seam.tasks_dir / "101.json").unlink()
    _allow(seam.invoke())
    assert seam.stall()["count"] == 1
    assert "101" not in seam.stall()["owners"]
    seam.land("102", status="completed")
    _allow(seam.invoke())
    assert seam.stall()["count"] == 1


def test_unreadable_file_of_a_task_the_record_does_not_count_changes_nothing(seam):
    """Only a gate the stall record counts is kept: a damaged file with no
    record behind it is not pending, and a record of another team is not used."""
    (seam.tasks_dir / "101.json").write_bytes(b"")
    _allow(seam.invoke())
    assert json.loads(seam.stall()["signature"])[0][0] == "102"
    seam.write_state({LEAD_TYPE: {"acceptance_stall": dict(
        seam.stall(), team="another-team", count=3, stopped=True,
        signature=json.dumps([["101", 1, "h"]]),
    )}})
    _allow(seam.invoke())
    assert seam.stall()["count"] == 1


def test_stop_names_an_unreadable_gate_without_a_recorded_owner(seam):
    """A record written before owners were kept still holds the gate."""
    seam.seed_stopped()
    (seam.tasks_dir / "101.json").write_bytes(b"")
    reason = _terminal(seam.invoke())
    assert "Task #101 (owner not recorded), Task #102 (coder-2)" in reason


# --- guards a removed clause used to survive ---------------------------------


@pytest.mark.parametrize(
    "target",
    [
        "acoder-1-0123", "acoder-1-0123456789abcdef0", "acoder-1-0123456789abcdeg",
        "acoder-1-", "acoder-1-0123456789ABCDEF", "xacoder-1-0123456789abcdef",
    ],
    ids=["short", "long", "not-hex", "empty", "upper-case", "prefixed"],
)
def test_in_process_id_of_another_shape_is_not_an_owner_stop(seam, target):
    seam.seed_stopped()
    _terminal(seam.invoke("TaskStop", {"task_id": target}))


def test_wrapper_call_ignores_a_stop_recorded_for_another_team(seam):
    """The same pending signature under another team's name is not this
    lead's stop: the wrapper call is silent and starts its own tally."""
    seam.seed_stopped()
    seam.write_state({LEAD_TYPE: {"acceptance_stall": dict(seam.stall(), team="another-team")}})
    _allow(seam.invoke("Poll", {}))
    assert seam.section()["acceptance_wrappers"]["count"] == 1


@pytest.mark.parametrize("task_id", [True, None, 1.5, ["101"], {"id": 101}, "", "  "])
def test_task_id_that_is_not_a_string_or_an_integer_names_no_task(seam, task_id):
    seam.seed_stopped()
    _terminal(seam.invoke("TaskUpdate", {"taskId": task_id, "status": "completed"}))


def test_task_ids_are_normalised_by_the_shared_helper_alone():
    import acceptance_stall_gate as gate

    assert not hasattr(gate, "_task_id")


@pytest.mark.parametrize("task_id", [101, " 101 "])
def test_task_id_is_read_as_the_shared_normaliser_reads_it(seam, task_id):
    seam.seed_stopped()
    _allow(seam.invoke("TaskUpdate", {"taskId": task_id, "status": "completed"}))
    assert list(seam.section()["acceptance_wakes"]) == ["101"]


@pytest.mark.parametrize(
    "tool_name, tool_input",
    [
        ("TaskStop", {"task_id": 5}),
        ("SendMessage", {"to": 5, "message": "Task #101 accepted"}),
        ("SendMessage", {"to": ["coder-1"], "message": "Task #101 accepted"}),
        ("SendMessage", {"to": 5, "message": "HALT: stop"}),
        ("SendMessage", {"to": 5, "message": {"type": "shutdown_request"}}),
        ("Bash", {"command": 7}),
    ],
    ids=[
        "stop-number", "to-number", "to-list", "halt-to-number",
        "shutdown-to-number", "command-number",
    ],
)
def test_malformed_tool_input_field_is_counted_and_not_failed_open(
    seam, tool_name, tool_input
):
    """A field of the wrong type is an ordinary call: plain allow, one count.
    The decision first leaves a credit, so the recipient comparisons run."""
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    _allow(seam.invoke(tool_name, tool_input))
    assert seam.stall()["count"] == 1


@pytest.mark.parametrize("tool_name", ["NotebookEdit", "Write", "Agent"])
def test_read_only_command_under_another_tool_name_is_an_ordinary_call(seam, tool_name):
    seam.seed_stopped()
    _terminal(seam.invoke(tool_name, _documented("101", "teachback_submit")))
    _allow(seam.invoke("Bash", _documented("101", "teachback_submit")))


def test_snapshot_stays_inside_the_team_task_directory(seam, monkeypatch):
    """A file that is there and is not a task is unreadable; a file that is
    gone, a link out of the directory and a name outside it are not there."""
    import acceptance_stall_gate as gate

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    (seam.tasks_dir / "101.json").write_bytes(b"{")
    (seam.tasks_dir.parent / "outside.json").write_bytes(b"{")
    (seam.tasks_dir / "103.json").unlink()
    (seam.tasks_dir / "103.json").symlink_to(seam.tasks_dir.parent / "outside.json")
    (seam.tasks_dir / "104.json").unlink()
    snapshot = gate.take_snapshot(TEAM)
    assert snapshot.unreadable("101") is True
    assert snapshot.raw["101"] == b"{" and "101" not in snapshot.by_id
    assert snapshot.unreadable("102") is False and snapshot.by_id["102"] == "102"
    assert snapshot.unreadable("103") is False and "103" not in snapshot.raw
    assert snapshot.unreadable("104") is False and "104" not in snapshot.raw
    assert snapshot.unreadable("../outside") is False
    assert snapshot.unreadable(None) is False
    assert gate.take_snapshot("no/such team") == ({}, {}, {})


def test_snapshot_reads_each_task_file_once(seam, monkeypatch):
    """One hook call opens each task file once, whatever the call is: no rule
    reads a file again after the walk."""
    import builtins

    import acceptance_stall_gate as gate

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    monkeypatch.setenv("HOME", str(seam.root))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(seam.project))
    _work_delivered(seam)
    seam.seed_stopped()
    (seam.tasks_dir / "102.json").write_bytes(b"{")
    opened: list[str] = []
    real_open, real_os_open = builtins.open, os.open

    def note(path):
        if isinstance(path, (str, bytes, os.PathLike)):
            name = os.fsdecode(path)
            if os.path.dirname(name) == str(seam.tasks_dir):
                opened.append(os.path.basename(name))

    def counting_open(path, *args, **kwargs):
        note(path)
        return real_open(path, *args, **kwargs)

    def counting_os_open(path, *args, **kwargs):
        note(path)
        # A task file is opened by its name, relative to its directory.
        if kwargs.get("dir_fd") is not None and (seam.tasks_dir / os.fsdecode(path)).is_file():
            opened.append(os.fsdecode(path))
        return real_os_open(path, *args, **kwargs)

    calls = [
        ("TaskUpdate", seam.accept_input("101")),
        ("TaskUpdate", seam.accept_input("102")),
        ("SendMessage", seam.wake_input("coder-1")),
        ("TaskUpdate", {"taskId": "205", "metadata": {"note": "audited"}}),
        ("TaskStop", {"task_id": "coder-3"}),
        ("TaskCreate", {"subject": "unrelated work"}),
    ]
    for tool_name, tool_input in calls:
        opened.clear()
        monkeypatch.setattr(builtins, "open", counting_open)
        monkeypatch.setattr(io, "open", counting_open)
        monkeypatch.setattr(os, "open", counting_os_open)
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(seam.frame(tool_name, tool_input))))
        try:
            assert gate.main() == 0
        finally:
            monkeypatch.setattr(builtins, "open", real_open)
            monkeypatch.setattr(io, "open", real_open)
            monkeypatch.setattr(os, "open", real_os_open)
        names = sorted(name for name in opened if name.endswith(".json"))
        assert names == sorted(set(names)), (tool_name, names)
        assert "101.json" in names and "102.json" in names


_GOOD_STALL = {"version": 1, "team": TEAM, "signature": "[]", "count": 3, "stopped": True}
_GOOD_CREDIT = {
    "team": TEAM, "owner": "coder-1", "revision": 1, "decision": "accepted",
    "at": int(time.time()),
}


@pytest.mark.parametrize(
    "damage",
    [
        {"version": 2}, {"team": 7}, {"team": ""}, {"signature": 7}, {"signature": ""},
        {"count": "3"}, {"count": True, "stopped": False}, {"count": -1, "stopped": False},
        {"count": 6}, {"count": 6, "stopped": False}, {"stopped": 1}, {"count": 2},
    ],
    ids=lambda damage: ",".join(f"{key}={value!r}" for key, value in damage.items()),
)
def test_stall_record_with_one_wrong_field_is_not_a_record(damage):
    from acceptance_stall_gate import _valid_stall

    assert _valid_stall(dict(_GOOD_STALL)) is True
    assert _valid_stall(dict(_GOOD_STALL, count=0, stopped=False)) is True
    assert _valid_stall(dict(_GOOD_STALL, count=5)) is True
    assert _valid_stall(dict(_GOOD_STALL, count=4, stopped=False)) is True
    assert _valid_stall(dict(_GOOD_STALL, **damage)) is False
    assert _valid_stall([_GOOD_STALL]) is False


@pytest.mark.parametrize(
    "damage",
    [
        {"decision": "maybe"}, {"team": 7}, {"team": ""}, {"owner": 7}, {"owner": None},
        {"revision": True}, {"revision": "1"}, {"revision": 0},
        {"message_sha256": 7}, {"message_sha256": "abc"},
        {"sends": True}, {"sends": -1}, {"sends": 4}, {"sends": "1"},
        {"at": None}, {"at": True}, {"at": -5}, {"at": "now"},
        {"age": 3700}, {"age": -3700},
    ],
    ids=lambda damage: ",".join(f"{key}={value!r}" for key, value in damage.items()),
)
def test_wake_credit_with_one_wrong_field_is_not_a_credit(damage):
    from acceptance_stall_gate import _credit_shape

    assert _credit_shape(dict(_GOOD_CREDIT)) is True
    assert _credit_shape(dict(_GOOD_CREDIT, message_sha256="a" * 64)) is True
    assert _credit_shape(dict(_GOOD_CREDIT, sends=3, at=int(time.time()) - 3500)) is True
    if "age" in damage:  # older than the credit lasts, or from the future
        damage = {"at": int(time.time()) - damage["age"]}
    assert _credit_shape(dict(_GOOD_CREDIT, **damage)) is False
    assert _credit_shape([_GOOD_CREDIT]) is False
    # Only sends may be left out: a credit that never drew one.
    for field in ("at", "revision", "owner", "team", "decision"):
        assert _credit_shape({k: v for k, v in _GOOD_CREDIT.items() if k != field}) is False
    assert "sends" not in _GOOD_CREDIT


_NO_TEAM_SESSION = "eeeeeeee-0000-4000-8000-000000000105"


@pytest.mark.parametrize(
    "tool_name, tool_input",
    [
        ("TaskGet", {"taskId": "101"}),
        ("TaskUpdate", {"taskId": "101", "status": "completed"}),
        ("TaskStop", {"task_id": "coder-1"}),
        ("SendMessage", {"to": "coder-1", "message": "Task #101 accepted"}),
        ("Read", {"file_path": "/tmp/101.json"}),
        ("Poll", {}),
    ],
    ids=["get", "accept", "stop", "message", "read", "wrapper"],
)
def test_lead_frame_that_resolves_no_team_is_allowed_and_writes_nothing(
    seam, tool_name, tool_input
):
    for _ in range(4):
        _allow(seam.invoke(tool_name, tool_input, session_id=_NO_TEAM_SESSION))
    assert not (seam.config / "pact-filler-state").exists()


@pytest.mark.parametrize("session_id", [7, "", None, ["x"], "a/b", ".."])
def test_session_id_that_is_not_usable_text_is_allowed_without_a_word(seam, session_id):
    proc = seam.invoke(extra={
        "session_id": session_id, "team_name": TEAM, "teammate_name": "coder-1",
    })
    _allow(proc)
    assert proc.stderr == ""
    assert not (seam.config / "pact-filler-state").exists()


def _written(seam) -> tuple[int, int]:
    stat = seam.state_path.stat()
    return stat.st_ino, stat.st_mtime_ns


def test_call_that_changes_no_state_writes_no_state(seam):
    """A read, and a call denied at the last count, leave the state file
    untouched."""
    seam.seed_stopped()
    for _ in range(2):
        _terminal(seam.invoke())
    before = _written(seam)
    _terminal(seam.invoke(), ended=True)
    _terminal(seam.invoke("SendMessage", {"to": "coder-2", "message": "status?"}), ended=True)
    _allow(seam.invoke("Read", {"file_path": str(seam.tasks_dir / "101.json")}))
    assert _written(seam) == before


@pytest.mark.parametrize(
    "change", [{"team": "another-team"}, {"version": 2}], ids=["other-team", "not-a-record"]
)
def test_unreadable_file_is_kept_only_from_this_teams_valid_record(seam, change):
    """A record of another team, or one that is no record, lends no gate."""
    seam.seed_stopped()
    seam.write_state({LEAD_TYPE: {"acceptance_stall": dict(seam.stall(), **change)}})
    (seam.tasks_dir / "101.json").write_bytes(b"{")
    _allow(seam.invoke())
    assert [entry[0] for entry in json.loads(seam.stall()["signature"])] == [
        "102", "103", "104", "105"
    ]


def test_teachback_task_whose_owner_is_not_text_is_not_pending(seam):
    gate = seam.add_gate(6)
    seam.write_task(dict(gate, owner=7))
    _allow(seam.invoke())
    assert [entry[0] for entry in json.loads(seam.stall()["signature"])] == [
        "101", "102", "103", "104", "105"
    ]


def test_teammate_record_is_only_a_task_a_teammate_owns():
    from acceptance_stall_gate import _teammate_record

    for owner in (7, None, "", "  ", "team-lead", " main ", f"team-lead@{TEAM}", " main@x "):
        assert _teammate_record({"id": "1", "owner": owner}) is None
    assert _teammate_record({"id": "5", "owner": "coder-5", "metadata": ["handoff"]}) == (
        "coder-5", 1, None, {}
    )
    # Only the exact names are the lead: a teammate whose name starts with
    # one of them is still a teammate.
    for owner in ("main-coder", "team-lead-2", f"main-coder@{TEAM}", f"team-leader@{TEAM}"):
        assert _teammate_record({"id": "7", "owner": owner}) == (owner, 1, None, {})
    assert _teammate_record({
        "id": 6, "owner": "coder-6", "status": "in_progress",
        "metadata": {"handoff": {"produced": "x"}, "revision_number": 2},
    }) == ("coder-6", 2, "in_progress", {"handoff": {"produced": "x"}, "revision_number": 2})


@pytest.mark.parametrize("count", [True, -1, "2", None])
def test_wrapper_tally_with_an_unusable_count_starts_over(seam, count):
    signature = seam.pending_signature()
    seam.write_state({LEAD_TYPE: {"acceptance_wrappers": {"signature": signature, "count": count}}})
    _allow(seam.invoke("Poll", {}))
    assert seam.section()["acceptance_wrappers"] == {"signature": signature, "count": 1}


def test_wrapper_call_before_the_stop_is_silent_after_a_counted_call(seam):
    _allow(seam.invoke())
    _allow(seam.invoke("Poll", {}))
    assert seam.section()["acceptance_wrappers"]["count"] == 1
    assert seam.stall()["count"] == 1


@pytest.mark.parametrize("stdin", ["[1]", '"text"', "7", "null"])
def test_stdin_that_is_not_an_object_is_allowed_quietly(tmp_path, stdin):
    env = os.environ.copy()
    env["CLAUDE_CONFIG_DIR"] = str(tmp_path / "config")
    proc = subprocess.run(
        [CHILD_PYTHON, str(HOOK)], input=stdin, capture_output=True, text=True,
        env=env, timeout=30, check=False,
    )
    _allow(proc)
    assert proc.stderr == ""


@pytest.mark.parametrize("tool_name", [["Bash"], {"Bash": 1}, 7, None])
def test_tool_name_that_is_not_text_is_no_listed_tool(seam, tool_name):
    proc = seam.invoke(extra={"tool_name": tool_name})
    _allow(proc)
    assert proc.stderr == ""
    assert not seam.state_path.exists()


def test_shell_call_whose_input_is_no_object_is_allowed_without_a_word(seam):
    seam.seed_stopped()
    before = seam.state_path.read_bytes()
    proc = seam.invoke("Bash", ["ls"])
    _allow(proc)
    assert proc.stderr == ""
    assert seam.state_path.read_bytes() == before


def test_agent_type_that_is_not_text_is_not_the_lead(seam):
    seam.seed_stopped()
    before = seam.state_path.read_bytes()
    _allow(seam.invoke(extra={"agent_type": [LEAD_TYPE]}))
    assert seam.state_path.read_bytes() == before


def test_typed_lead_is_judged_even_when_the_cheap_team_check_says_no(
    seam, monkeypatch, capsys
):
    """The cheap no-team exit is for frames with no agent type: a wrong "no"
    from it must not silence the gate for a frame that names the lead type."""
    seam.seed_stopped()
    monkeypatch.setenv("HOME", str(seam.root))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(seam.project))
    import acceptance_stall_gate

    monkeypatch.setattr(acceptance_stall_gate, "may_resolve_a_team", lambda frame: False)
    monkeypatch.setattr(
        sys, "stdin", io.StringIO(json.dumps(seam.frame("TaskCreate", {"subject": "unrelated work"})))
    )
    assert acceptance_stall_gate.main() == 0
    output = json.loads(capsys.readouterr().out)
    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_team_member_whose_name_is_not_text_is_no_owner(seam):
    config = seam.config / "teams" / TEAM / "config.json"
    value = json.loads(config.read_text(encoding="utf-8"))
    value["members"].append({"name": ["coder-1"], "agentId": "odd-id"})
    _write_json(config, value)
    _allow(seam.invoke("TaskStop", {"task_id": "odd-id"}))
    assert seam.stall()["count"] == 1


@pytest.mark.parametrize("lead", [f"team-lead@{TEAM}", f"main@{TEAM}"])
def test_the_lead_as_name_at_team_is_no_teammate(seam, lead):
    """The lead under name@team owns no teammate task and is no teammate to
    stop or HALT: its own TaskUpdate is no decision, leaves no wake credit and
    is no free metadata write, and a stop or HALT sent to it is counted."""
    seam.write_task({
        "id": "304", "subject": "feature task", "status": "in_progress",
        "owner": lead, "metadata": {"handoff": dict(_HANDOFF)},
    })
    _allow(seam.invoke("TaskUpdate", {"taskId": "304", "status": "completed"}))
    assert "304" not in seam.section().get("acceptance_wakes", {})
    assert seam.stall()["count"] == 1
    _allow(seam.invoke("TaskUpdate", {"taskId": "304", "metadata": {"note": "x"}}))
    assert seam.stall()["count"] == 2
    config = seam.config / "teams" / TEAM / "config.json"
    value = json.loads(config.read_text(encoding="utf-8"))
    value["members"].append({"name": lead, "agentId": "lead-agent-id"})
    _write_json(config, value)
    for tool_name, tool_input in (
        ("SendMessage", {"to": lead, "message": "HALT: stop", "summary": "HALT: stop"}),
        ("SendMessage", {
            "to": lead.replace(TEAM, "other-team"), "message": "HALT: stop", "summary": "HALT: stop",
        }),
        ("SendMessage", {"to": lead, "message": {"type": "shutdown_request"}}),
        ("TaskStop", {"task_id": lead}),
    ):
        seam.seed_stopped()
        _terminal(seam.invoke(tool_name, tool_input))


def test_identical_wake_is_free_three_times_then_counted(seam):
    wake = {"to": "coder-1", "message": "Task #101 accepted"}
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    for sends in (1, 2, 3):
        _allow(seam.invoke("SendMessage", wake))
        assert seam.section()["acceptance_wakes"]["101"]["sends"] == sends
        assert seam.count() == 0
    _allow(seam.invoke("SendMessage", wake))
    assert seam.count() == 1


def test_decision_made_again_buys_no_further_wakes(seam):
    """A decision that does not land leaves a credit; making it again keeps
    that credit with the sends already drawn from it."""
    wake = {"to": "coder-1", "message": "Task #101 accepted"}
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    for _ in range(2):
        _allow(seam.invoke("SendMessage", wake))
    credit = seam.section()["acceptance_wakes"]["101"]
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    assert seam.section()["acceptance_wakes"]["101"] == credit
    _allow(seam.invoke("SendMessage", wake))
    assert seam.count() == 0
    _allow(seam.invoke("SendMessage", wake))
    assert seam.count() == 1


def test_decision_that_does_not_land_is_free_three_times_per_state_of_the_file(seam):
    """The store still shows the accept is to be made, so nothing but the
    ledger bounds it: three attempts, then a counted call, and three more
    once the task's file has changed."""
    accept = seam.accept_input("101")
    for attempt in range(3):
        _allow(seam.invoke("TaskUpdate", accept))
        assert seam.count() == 0
        assert seam.section()["acceptance_ledger"]["keys"][-1][-1] == attempt
    assert _context(seam.invoke("TaskUpdate", accept)) == SPENT_ACCEPT
    assert seam.count() == 1
    assert _context(seam.invoke("TaskUpdate", accept)) == SPENT_ACCEPT
    assert seam.count() == 2
    _terminal(seam.invoke("TaskUpdate", accept), " " + SPENT_ACCEPT, ended=False)
    # Another decision on that task has its own three attempts.
    for _ in range(3):
        _allow(seam.invoke("TaskUpdate", seam.reject_input("101")))
    _terminal(seam.invoke("TaskUpdate", seam.reject_input("101")), " " + SPENT_REJECT)
    # A change to the task's file that leaves the pending set as it was (a
    # note) is a new state: three more.
    seam.land("101", metadata={"note": "changed"})
    for _ in range(3):
        _allow(seam.invoke("TaskUpdate", accept))
    _terminal(seam.invoke("TaskUpdate", accept), " " + SPENT_ACCEPT, ended=True)


def test_recorded_gate_is_kept_only_while_its_file_is_there_and_unreadable(
    seam, monkeypatch
):
    """A gate the walk read is not carried a second time; one whose file does
    not parse is kept as recorded; one whose file is gone is dropped."""
    import acceptance_stall_gate as gate

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    seam.seed_stopped()
    frame = {"session_id": LEAD_SESSION, "agent_type": LEAD_TYPE}
    snapshot = gate.take_snapshot(TEAM)
    pending = gate._pending_among(snapshot.tasks.values(), TEAM)
    assert [entry.task_id for entry in pending] == ["101", "102", "103", "104", "105"]
    assert gate._with_kept(frame, TEAM, pending, snapshot) == pending
    assert gate._with_kept(frame, TEAM, pending[1:], snapshot) == pending[1:]
    (seam.tasks_dir / "101.json").write_bytes(b"{")
    torn = gate.take_snapshot(TEAM)
    assert gate._pending_among(torn.tasks.values(), TEAM) == pending[1:]
    # The seeded record keeps no owners, so the carried gate has none.
    assert gate._with_kept(frame, TEAM, pending[1:], torn) == [
        pending[0]._replace(owner="")
    ] + pending[1:]
    assert gate._with_kept(frame, "another-team", pending[1:], torn) == pending[1:]
    # A gate the walk read under another file name is not carried beside itself.
    seam.add_gate(1)
    (seam.tasks_dir / "101.json").rename(seam.tasks_dir / "copy.json")
    (seam.tasks_dir / "101.json").write_bytes(b"{")
    both = gate.take_snapshot(TEAM)
    assert both.by_id["101"] == "copy" and both.unreadable("101")
    assert gate._with_kept(frame, TEAM, pending, both) == pending
    (seam.tasks_dir / "101.json").unlink()
    gone = gate.take_snapshot(TEAM)
    assert gate._with_kept(frame, TEAM, pending[1:], gone) == pending[1:]


@pytest.mark.parametrize("shape", ["oversized", "symlink", "dirlink"])
def test_kept_gate_read_refuses_an_oversized_or_swapped_state_file(seam, monkeypatch, shape):
    """The kept-gate read is bounded and confined like every other state read:
    a state file past the bound, one behind a symlink, or one in a state
    directory that is a symlink keeps nothing and the call goes on with the
    pending set the walk read."""
    import acceptance_stall_gate as gate

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    seam.seed_stopped()
    frame = {"session_id": LEAD_SESSION, "agent_type": LEAD_TYPE}
    snapshot = gate.take_snapshot(TEAM)
    pending = gate._pending_among(snapshot.tasks.values(), TEAM)
    (seam.tasks_dir / "101.json").write_bytes(b"{")
    torn = gate.take_snapshot(TEAM)
    kept = [pending[0]._replace(owner="")] + pending[1:]
    assert gate._with_kept(frame, TEAM, pending[1:], torn) == kept
    state = json.loads(seam.state_path.read_text(encoding="utf-8"))
    if shape == "oversized":
        state["pad"] = "x" * gate._STATE_READ_MAX_BYTES
        seam.state_path.write_text(json.dumps(state), encoding="utf-8")
    elif shape == "symlink":
        elsewhere = seam.root / "elsewhere.json"
        elsewhere.write_text(json.dumps(state), encoding="utf-8")
        seam.state_path.unlink()
        seam.state_path.symlink_to(elsewhere)
    else:
        state_dir = seam.state_path.parent
        elsewhere = seam.root / "elsewhere_dir"
        state_dir.rename(elsewhere)
        state_dir.symlink_to(elsewhere, target_is_directory=True)
        assert seam.state_path.exists()
    assert gate._with_kept(frame, TEAM, pending[1:], torn) == pending[1:]


def test_near_miss_notice_marks_only_the_recipients_decisions(seam):
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    _allow(seam.invoke("TaskUpdate", seam.accept_input("102")))
    _noticed(
        seam.invoke("SendMessage", {"to": "coder-1", "message": "status?"}),
        _notice("coder-1", "101"),
    )
    _noticed(
        seam.invoke("SendMessage", {"to": "coder-2", "message": "status?"}),
        _notice("coder-2", "102"),
    )


# --- reading is never counted, and what a shell command has to be to read ------

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
READ_ONLY_COMMANDS = [
    'cat "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/tasks/t/101.json" | jq .metadata.handoff',
    "cat /a/b.json | jq '.metadata.teachback_submit | keys'",
    "date -u +%Y-%m-%dT%H:%M:%S+00:00",
    "tail -n 5 log", "tail -c 100 log", "tail -q a b", "gh pr checks 12",
    "cat -f | tail -n 1",
    "ls -la /tmp && pwd",
    "cd /repo && git status --short",
    "git -C /repo log --oneline -5",
    "git --no-pager diff --no-ext-diff --no-textconv --stat HEAD~1",
    "git branch --show-current",
    "git worktree list",
    "git config --get user.name",
    "gh pr view 12 --json state --jq .state",
    "gh pr checks 12",
    "gh api repos/o/r/commits/abc/check-runs --jq '.check_runs[]|select(.name|test(\"bugbot\";\"i\"))'",
    'grep -rn "a|b" src 2>/dev/null | head -5',
    'find . -name "*.py" -newer x',
    "sed -n 10,20p file.py",
    "sed -n '$p' file.py",
    "rg -n foo src; echo done",
    "test -f x || ls",
    "test -f x", "[ -f x ]", "test -f x && echo y || echo n", "[ -d dir ] || echo no",
    "wc -l a b 2>&1",
    "stat -c %Y x >/dev/null",
    "jq -r '.a\n| .b' f.json",
    "sort -u names.txt | head",
    # every command on the list, and the punctuation the tokenizer keeps
    "tail -5 f", "egrep a f", "fgrep a f", "cut -d: -f1 f", "tr a b",
    "basename /a/b", "dirname /a/b", "realpath x", "readlink x", "diff a b",
    "cmp a b", "which git", "printf x; ls", "true && ls", "false || ls",
    "[ -f x ] && cat x", "ls a#b", "rg foo src ", 'grep "a\\"b|c" f',
    "date -Iseconds", "date -u -Iseconds", "date -d yesterday +%s", "date -r f",
    "git show -s HEAD", "git rev-parse HEAD", "git ls-files", "git ls-tree HEAD",
    "git blame --no-textconv f", "git describe", "git merge-base a b", "git rev-list HEAD",
    "git cat-file -p HEAD", "git stash list", "git branch", "git branch -a",
    "git branch -r", "git branch -v", "git branch -vv", "git branch -l",
    "git branch --list", "git branch --all", "git branch --remotes",
    "git remote", "git remote -v", "git tag", "git tag -l", "git tag --list",
    "git config --get-all a.b", "git config --list", "git config -l",
    "gh pr list", "gh pr diff 1", "gh pr status", "gh issue view 1",
    "gh issue list", "gh issue status", "gh run view 1", "gh run list",
    "gh release view v1", "gh release list", "gh repo view", "gh auth status",
    # the plugin's own helper the lead files document, by its real path
    f'python3 "{PLUGIN_ROOT}/skills/pact-memory/scripts/cli.py" project-file',
    f"python3 {PLUGIN_ROOT}/hooks/../skills/pact-memory/scripts/cli.py project-file",
    # more than one line, a comment, a line continuation
    "ls\n", "ls\ncat x", "\nls\n\ncat x\n\n", "ls |\ncat", "ls &&\n cat x",
    "ls # c", "ls #", "ls ;ls #c", "ls # c \x60rm x\x60 $(rm y) 'z\ncat x",
    "cat a \\\n b", "ca\\\nt a", 'cat "a\\\nb"',
    # a dollar sign before a quote that double quotes make plain text
    'grep "a$" f', 'grep "x$\'y" f',
    # jq reading a file through "<", and a read piped to the JSON printer
    "jq . < f.json", "jq -r .a < f.json | head", "jq < f . ; ls",
    "cat f | python3 -m json.tool", "jq . < f | python3 -m json.tool | head",
    # date with a format, or with an option that takes a value
    "date +%s", "date --date yesterday", "date --date=yesterday +%F",
    "date --dat yesterday", "date --da yesterday", "date --reference f",
    "date --ref f +%s", "date --re f", "date --file f", "date --fi f", "date --f f", "date -ud yesterday", "date -Rr f",
    "date -f dates", "date --iso-8601=seconds", "date --rfc-email", "date -",
    "date --rfc-3339 seconds", "date --rfc-3 date", "date --rfc-3339=seconds",
    # a ";" that ends the command, also before a comment
    "cat F;", "git status;", "cat x ; # c", "ls ;", "ls ;\n", "ls;#c",
    # git and gh reads whose options run nothing and open nothing
    "git log --oneline -3", "git cat-file -t HEAD", "git blame --no-textconv -w f",
    "git diff --no-ext-diff --no-textconv --stat", "gh pr view 1 --json webUrl",
    "git blame --no-textconv -- f",
    "git cat-file --batch-check",
    "git blame --no-textconv --text f", "git cat-file --filter=blob:none --batch-check",
    # free although the repository may configure a program it runs (a clean
    # filter, textconv, diff.external, gpg): see _git_runs_a_program in the gate.
    "git status", "git status -v", "git status -vv",
    "git diff", "git diff --no-ext-diff", "git diff --no-textconv", "git diff --cached",
    "git diff HEAD~1 HEAD", "git diff --stat -p", "git diff --cached --stat -U3",
    "git diff --stat --binary", "git diff --stat -S foo HEAD~2 HEAD",
    "git diff --name-only -G bar HEAD~2 HEAD",
    "git show", "git show HEAD", "git show --stat --patch", "git show --no-ext-diff HEAD",
    "git show -s -p HEAD", "git show --format=%H -s --patch HEAD", "git show -s --binary",
    "git show --stat -G bar HEAD~1", "git show -S two --stat HEAD~1", "git show HEAD:f HEAD",
    "git log -p -1", "git log --patch -1", "git log -u -1", "git log -p -1 --no-textconv",
    "git log -1 --stat -p", "git log -S b --oneline", "git log -1 -Sb", "git log -G bar --oneline",
    "git log --pickaxe-regex -S two", "git log --oneline -S two --pickaxe-all",
    "git log --diff-filter=M -S two", "git log -L1,1:f.txt -1", "git log -L:one:a.txt",
    "git log --remerge-diff", "git log --dd -1", "git log --diff-merges=on -1",
    "git log --diff-merges=first-parent", "git log --stat --binary",
    "git log -1 -pR HEAD~1", "git log -1 -pw", "git log -1 -wp", "git log -1 -up",
    "git log -1 --format=%H", "git log --pretty=oneline -1", "git rev-list HEAD -1",
    "git blame f", "git blame -w f", "git blame -- f", "git blame --text f",
    "cd /repo && git diff",
    # options git rejects run nothing: blame completes no counted option, and
    # cat-file --filt and --filte are ambiguous
    "git blame --textc f", "git blame --tex f", "git cat-file --filt HEAD:f",
    "git cat-file --filte=x --batch-check",
    "git status --short", "git log", "git log --stat -1", "git log --name-only -1",
    "git show --no-patch", "git show HEAD:f", "git show --stat --no-ext-diff --no-textconv",
    "git diff --stat", "git --no-pager diff --stat HEAD~1", "git diff --no-ext-diff --stat",
    "git diff --cached --stat", "git diff --numstat", "git diff --shortstat",
    "git diff --name-only", "git diff --name-status", "git diff --raw", "git diff --summary",
    "git diff --dirstat", "git diff --stat=80", "git show --stat", "git show --name-only",
    "git diff --no-ext-diff --no-textconv HEAD~1 HEAD", "git log -p -1 --no-ext-diff --no-textconv",
    "git branch", "git stash list", "git worktree list",
    # options that share the start of a counted one: --output is matched by
    # its whole name, sort --c by "--co", rg names by their whole name
    "git diff --ours", "git diff --ours -- a.txt", "git diff --output-indicator-new=+",
    "git log -p --output-indicator-old=- -1", "sort --check f", "sort --check=quiet f",
    "rg --pre-glob '*.pdf' foo", "rg --pretty foo",
    # gh api: a GET, with or without query fields, and a graphql query
    "gh api -X GET repos/o/r", "gh api --method GET repos/o/r -f per_page=5",
    "gh api -XGET repos/o/r", "gh api --method=GET repos/o/r -F per_page=5",
    "gh api -i repos/o/r",
    "gh api graphql -f query='{ viewer { login } }'",
    "gh api graphql -f query='query($o: String!) { user(login: $o) { id } }' -f o=x",
    "gh api graphql --raw-field 'query=query { viewer { login } }' -F n=5",
    "gh api graphql -F query='{ viewer { login } }' --jq .data",
    # gh sends the method upper-cased; GET and HEAD only read, with or without a body
    "gh api -X get repos/o/r", "gh api --method=get repos/o/r", "gh api -Xget repos/o/r",
    "gh api --method get repos/o/r -f a=b", "gh api -X HEAD repos/o/r", "gh api -X head repos/o/r",
    "gh api -X GET repos/o/r --input f",
    # a graphql query, whatever the method, after any comment lines
    "gh api graphql -f query='# c\n{ a }'", "gh api graphql -f query='# c\n# d\n  query { a }'",
    "gh api graphql -X GET -f query='{ a }'", "gh api graphql -X POST -f query='{ a }'",
    # git read verbs, worktree list and stash list/show options
    "git grep -n x", "git grep -e -O x", "git grep -eO x", "git grep -A3 x", "git grep -A 3 x",
    "git grep --or -e a -e b", "git grep --max-count 2 x", "git grep -- -O", "git grep --max-depth -O x",
    "git show-ref", "git show-ref --verify refs/heads/main", "git for-each-ref",
    "git for-each-ref --format='%(refname)'", "git for-each-ref --format '%(contents:signature)'",
    "git shortlog -sn", "git name-rev HEAD", "git check-ignore -v f", "git count-objects -vH",
    "git cherry -v", "git range-diff a...b", "git version",
    "git worktree list --porcelain", "git worktree list -v", "git worktree list --porcelain -z",
    "git worktree list --expire 2.weeks", "git worktree list --expire=2.weeks",
    "git stash list --oneline", "git stash show", "git stash show -p stash@{0}",
    # gh read subcommands
    "gh repo list", "gh workflow list", "gh workflow view x", "gh label list",
    "gh search issues x", "gh search prs x", "gh search repos x", "gh search code x",
    "gh search commits x", "gh gist list", "gh gist view x", "gh cache list",
    "gh variable get x", "gh variable list", "gh secret list", "gh ruleset list",
    "gh ruleset view 1", "gh org list",
    "gh status", "gh status -o cli", "gh project list", "gh project view 1", "gh codespace list",
    "gh codespace view", "gh extension list",
    "gh pr ls", "gh issue ls", "gh run ls", "gh release ls", "gh repo ls", "gh workflow ls", "gh label ls",
    "gh gist ls", "gh cache ls", "gh variable ls", "gh secret ls", "gh ruleset ls", "gh rs ls", "gh rs view 1",
    "gh org ls", "gh project ls", "gh codespace ls", "gh cs ls", "gh cs view", "gh ext ls", "gh extension ls",
    "gh extensions ls", "gh extensions list",
    "git symbolic-ref --q HEAD", "git symbolic-ref --qu HEAD", "git symbolic-ref --s HEAD",
    "git symbolic-ref --sh HEAD", "git symbolic-ref --sho HEAD", "git symbolic-ref -q --s HEAD",
    "git notes --r x list", "git notes --re x show HEAD", "git notes --re=x list", "git notes --r=x",
    "git notes --re=x show HEAD", "git symbolic-ref -- HEAD", "git symbolic-ref -q -- HEAD", "git notes --",
    "git notes --ref",  # git refuses a missing value before it does anything
    "git ls-remote", "git ls-remote --tags origin", "git ls-remote -q origin", "git ls-remote --quiet origin",
    "git ls-remote -- origin", "git fsck -- HEAD",
    "git notes", "git notes list", "git notes show HEAD", "git notes --ref=x list", "git notes --ref x show HEAD",
    "git reflog", "git reflog show -n1", "git reflog list", "git reflog -n1", "git reflog HEAD",
    "git reflog exists HEAD",
    "git symbolic-ref HEAD", "git symbolic-ref -q --short HEAD", "git symbolic-ref --quiet HEAD",
    "git fsck", "git fsck --full --strict", "git var -l", "git var GIT_AUTHOR_IDENT",
    # git config reads: a get or list mode, the get and list subcommands, or
    # one key, with read options only
    "git config --get user.name", "git config --get-all remote.origin.fetch",
    "git config --get-regexp '^user'", "git config --get core.bare true",
    "git config --global --get user.name", "git config --file f --get a.b",
    "git config -f f --list", "git config --type=bool --get core.bare",
    "git config --type bool --get core.bare", "git config --show-origin -l --name-only",
    "git config -z --list", "git config get user.name",
    "git config get --all --show-origin user.name", "git config list --show-scope",
    "git config user.name", "git config --default x a.b", "git config -f f a.b",
    # git branch and tag listing: a filter, -l/--list or tag -n beside a pattern
    "git branch --contains", "git branch --contains main", "git branch --merged main nb2",
    "git branch --no-merged=main", "git branch --no-contains HEAD",
    "git branch --points-at=HEAD", "git branch -l 'ma*'", "git branch --list 'x*' -v",
    "git branch --sort=-committerdate", "git branch --sort refname", "git tag --sort refname",
    "git branch -l --sort refname 'x*'", "git tag -n", "git tag -n5", "git tag -n t1",
    "git tag --contains main t2", "git tag --points-at HEAD t3", "git tag -l 'v*'",
    "git tag --merged", "git tag --sort=-v:refname -l",
    "git remote get-url origin", "git remote get-url --push origin",
    "git remote get-url --all origin", "git remote",
    # every option the git completion helper prints for a listed command,
    # where it reads: whole, abbreviated or negated; git refuses a missing
    # value or a value on an option that takes none before it does anything
    "git symbolic-ref --quiet=x HEAD", "git symbolic-ref --n HEAD", "git branch --sort",
    "git worktree list --expire", "git ls-remote --exi .", "git ls-remote --no-exec .",
    "git symbolic-ref --recurse HEAD", "git symbolic-ref --no-recurse HEAD",
    "git symbolic-ref --no-short HEAD", "git symbolic-ref --no-quiet HEAD",
    "git symbolic-ref --no-delete HEAD", "git notes get-ref", "git notes --no-ref list",
    "git notes --no-r list", "git remote --verbose", "git remote --verb", "git remote --no-verbose",
    "git remote get-url --no-push origin", "git remote get-url --pu origin",
    "git worktree list --no-expire", "git worktree list --no-porcelain",
    "git config get --show-names user.name", "git config get --show-n user.name",
    "git config get --no-null user.name", "git config list --no-includes",
    "git config --show-names --get user.name", "git config --bool-or-str --get user.name",
    "git branch --list --format='%(refname)'", "git branch --format='%(refname)'",
    "git branch --with HEAD", "git branch --without HEAD x", "git branch --forked master",
    "git branch --forked=master x", "git branch -l --force x", "git branch --verbose",
    "git branch --column", "git branch --no-color", "git branch --cont HEAD x",
    "git tag -l --cleanup=strip", "git tag -l --create-reflog", "git tag --color",
    "git tag --format '%(refname)'", "git fsck --no-lost-found",
    "git range-diff --output-indicator-new=+ a...b", "git range-diff --no-ext-diff a...b",
    "git grep --text x", "git grep --no-textconv x", "git stash show --include-untracked",
    "git for-each-ref --sort=-committerdate", "git branch --sort=-v:refname",
    "git for-each-ref --format '%(contents:signature)' --sort=refname",
    "gh run list -w ci.yml", "gh run ls -w ci.yml", "gh run list -aw ci.yml",
    # sed -n with a line-range print and read options only
    "sed -nE 1p f", "sed -n -E 2,5p f", "sed --quiet 1p f", "sed --silent 1p f",
    "sed -n 1p -s a b", "sed -n -z 1p f", "sed --posix -n '$p' f", "sed -n 1p f -u",
    "sed --debug -n 1p f", "sed -n --regexp-extended 1p f",
]
COUNTED_COMMANDS = [
    # a git read given an option that itself asks for a program: an external
    # diff, a textconv filter, a signature check, a command to run
    "git diff --no-ext-diff --no-textconv --ext-diff", "git diff --ext-diff --stat",
    "git log --textconv -p -1", "git show --textconv HEAD", "git blame --textconv f",
    "git log --show-signature -1", "git show --show-signature -s",
    "git -C /repo log --show-signature -1", "git log --format=%G? -1",
    "git log -1 --pretty=%GK", "git log --pretty=format:%GS -1",
    "git rev-list --format=%G? -1 HEAD", "git show -s --format=%H%G?",
    "git cat-file --text HEAD:f", "git cat-file --textc HEAD:f", "git cat-file --t HEAD:f",
    "git cat-file --textconv HEAD:f", "git cat-file --filters HEAD:f",
    "gh browse", "gh browse 12", "gh pr view 1 --web",
    # redirection, substitution, background, more than one line
    "echo hi > out.txt", "cat a >> b", "ls 2> err", "ls > /dev/nullx", "cat < in",
    "echo $(rm x)", "echo `rm x`", "cat <(ls)", "ls &", "ls |& cat", "ls\nrm x",
    'cat "$(true)x"', "cat x\\ y", "| ls", "", "   ", 'cat "a',
    "cat `ls`", "cat x\nrm y", "cat x\rrm y", 'cat "a\\', "ls | | cat", "ls & & cat", "|ls|",
    # a segment that is not a known reader
    "cat x; rm y", "cat x && rm y", "cat x | tee y", "rm x", 'python3 -c "print(1)"',
    "FOO=1 cat x", "env cat x", "xargs cat", "awk 1 f", "sleep 1", "bash -c ls",
    "/bin/cat x", "file -C -m x", "uniq in out",
    # a read that never returns holds the turn open
    "tail -f log", "tail -F log", "tail -n 5 -f log", "tail -fn5 log",
    "tail -5f log", "tail --follow log", "tail --follow=name log",
    "tail --f log", "cat x | tail -f", "gh pr checks 12 --watch",
    "gh pr checks --watch --interval 5", "gh run view 5 --watch",
    "gh pr checks 12 --watch=true", "ls --watch",
    # nothing in it reads: the no-op a stalled lead fills a turn with
    "true", "echo waiting", "printf x; true", "cd /repo && echo ok", "false",
    # test and [ read; a writer beside them is still counted
    "test -f x && rm x", "[ -f x ] && touch x", "test -f x || echo n > out",
    # a reader with an argument that writes or runs something
    "find . -name x -delete", "find . -exec rm {} ;", 'find . ";" cat -delete',
    "find . -exec rm {} +", "find . -execdir rm {} +", "find . -ok rm {} +",
    "find . -okdir rm {} +", "find . -fprint out", "find . -fprint0 out",
    "find . -fprintf out %p", "find . -fls out",
    "sed", "sed -n", "sed -e 1p f", "sed -s 2p f",
    "sed 10,20p f", "sed -i s/a/b/ f", "sed -n w/out f", "sed -n 1p -i f",
    "sed -n -e 1p f", "sort -o out in", "sort --output=out in", "sort --out=o in",
    "sort -uo out in", "sort --compress-program=x in", "sort --co=x in",
    "sort --compress=x in", "date -s now",
    "date --set=now", "date -us now", "date -Rus now", "date --s=now",
    "rg --pre cat x", "rg --pre=cat x", "rg --hostname-bin x y", "rg --hostname-bin=x y",
    # rg -z runs the decompressors it names (gzip, xz and others)
    "rg -z x", "rg -iz x", "rg --search-zip x",
    # gh api: a field without -X GET is a POST; a mutation, a query gh reads
    # from a file, or a request the parser cannot place is counted
    "gh api repos/o/r -f a=b", "gh api -X POST repos/o/r", "gh api --method=PATCH repos/o/r",
    "gh api repos/o/r -iX GET", "gh api a b",
    "gh api repos/o/r -f", "gh api repos/o/r -X", "gh api repos/o/r -iXPOST",
    "gh api graphql", "gh api graphql -f owner=x",
    "gh api graphql -f query='mutation { x }'", "gh api graphql -F query=@q.graphql",
    "gh api graphql -f query='{ a } mutation { b }'", "gh api graphql -f query='subscription { a }'",
    "gh api graphql -f query='{ a } subscription { b }'",
    "gh api graphql -f query='{ a }' -f query='{ b }'",
    "gh api graphql -f query='# c\nmutation { a }'", "gh api graphql -f query='# mutation\n{ a }'",
    "gh api graphql --input f", "gh api graphql -F query='{ a }' --input f", "gh api repos/o/r --input f",
    "gh api -X post repos/o/r", "gh api -X delete repos/o/r", "gh api -X OPTIONS repos/o/r",
    "git grep -O x", "git grep -iO x", "git grep -C 1 -O", "git worktree prune",
    "git ls-remote --upload-pack=x origin", "git ls-remote --u=x origin", "git ls-remote -u x origin",
    "git ls-remote -qu x origin", "git help log", "git notes add -m n", "git notes --ref x add -m n",
    "git notes --ref=x remove HEAD", "git notes prune", "git reflog expire --all", "git reflog delete HEAD@{0}",
    "git reflog drop", "git reflog write HEAD a b m", "git reflog show --ext-diff -p",
    "git symbolic-ref HEAD refs/heads/x", "git symbolic-ref -d HEAD", "git symbolic-ref -m r HEAD refs/heads/x",
    "git symbolic-ref --short", "git fsck --lost-found", "git fsck --l", "git var", "git var -l x",
    "git var GIT_EDITOR GIT_PAGER", "git var -x", "gh project create", "gh project delete 1",
    "gh codespace create", "gh codespace delete", "gh extension install x",
    "gh cs create", "gh rs ls --web", "gh ext install x", "gh extensions remove x", "gh search ls", "gh auth ls",
    "gh ls", "gh pr ls -w", "git symbolic-ref --d HEAD", "git symbolic-ref -- HEAD refs/heads/x", "git symbolic-ref -q -- -d HEAD",
    "git symbolic-ref - HEAD", "git notes --r x add -m n", "git notes --re=x remove HEAD",
    "git notes -- list", "gh project view 1 --web",
    "gh api graphql -f query='# c { a }'", "git grep -Oecho x", "git grep --open x", "git grep --op=less x",
    "git grep --open-files-in-pager x", "git for-each-ref --format '%(signature)'",
    "git for-each-ref --format=%(signature:grade)",
    "git worktree list --bad", "git worktree add x", "git stash show --ext-diff",
    "git stash drop", "git stash pop", "git stash", "gh workflow run x", "gh label create x",
    "gh gist create f", "gh variable set x", "gh secret set x", "gh cache delete x",
    "gh workflow view -w x", "gh search prs x --web",
    # git config with a value, a write option or subcommand, a second mode, or
    # no key
    "git config user.name x", "git config --global user.name x", "git config --unset a.b",
    "git config --add a.b c", "git config --replace-all a.b c", "git config -e",
    "git config edit", "git config set a.b c", "git config unset a.b",
    "git config --get a.b c d", "git config --list a.b", "git config --get --list a.b",
    "git config get", "git config --get", "git config --file", "git config --comment c a.b v",
    "git config --global=x --get a.b", "git config --get a.b --file", "git config --list --get a.b",
    "git config get core",
    # git branch or tag given a name and no listing option creates it
    "git branch -v nb1", "git branch --sort=refname nb7", "git branch --format=%(refname) nb8",
    "git branch --format=%(refname)", "git branch nb", "git branch --sort refname nb1",
    "git tag --sort refname t1", "git tag --format '%(refname)' tf",
    "git tag --sort=refname t5", "git tag --sort=refname nb1",
    "git branch --sort=refname nb1", "git tag t1", "git tag -v t1", "git tag -d t1",
    "git tag -a t1 -m x", "git tag -nx t1", "git branch -n x", "git tag -l -d t1",
    "git branch --list --format=%(refname)",
    "git remote get-url", "git remote get-url a b", "git remote set-url origin x",
    "git remote get-url --bad origin", "git remote get-url --bad", "git remote add x y", "git remote -v x",
    # an option the git completion helper prints that writes, runs a program
    # or cancels listing, and each abbreviation that could name one
    "git grep --o x", "git grep --te x", "git grep --tex x", "git ls-remote --exec=x .",
    "git ls-remote --exe=x .", "git ls-remote --ex=x .", "git ls-remote --exec x .",
    "git branch -l --no-list x", "git branch -l --no-l x", "git branch --points-at=HEAD --no-points-at x",
    "git tag --points-at=HEAD --no-points-at x", "git branch --set-upstream-to=o/m",
    "git branch --unset-upstream", "git branch --edit-description", "git branch --delete-merged=main",
    "git branch --d x", "git branch --move a b", "git tag --verify t1", "git tag --delete t1",
    "git for-each-ref --sort=signature", "git for-each-ref --sort signature",
    "git branch --sort=signature", "git tag -l --sort=-v:signature",
    "git branch --format='%(signature:grade)'", "git branch --list --format '%(signature)'",
    "git range-diff --outp=f a...b", "git range-diff --ext a...b", "git fsck --lost",
    "git symbolic-ref --de HEAD", "git remote show origin", "git remote --verbose show origin",
    "git remote prune origin", "git worktree list --x", "git worktree list x", "git config get --edit a.b",
    "git stash show --textconv", "gh run view -w 1",
    # sed that writes, runs a script it reads, or prints without -n
    "sed -n -i 1p f", "sed -ni 1p f", "sed --in-place -n 1p f", "sed 1p f",
    "sed -n 1w out f", "sed -n -e 1p f", "sed -n 1p --follow-symlinks f",
    "sed -n -f s f", "sed --unbuffered 1p f", "sed -n",
    # git and gh subcommands that write
    "git commit -m x", "git push", "git branch -D x", "git branch new",
    "git diff --output=x", "git diff --output x", "git -c core.pager=x log",
    "git stash", "git stash pop", "git tag v1", "git config a.b c",
    "git config --get a --unset", "git checkout .", "git worktree add x",
    "git remote add o u", "git", "git -C /repo", "git config",
    'git diff --ou"tput=x"', "hub pr view 1", "glab api x",
    # python3 is no reader: only the documented helper, verb and path together
    "python3", "python3 -m this", "python3 cli.py project-file",
    "python3 /tmp/skills/pact-memory/scripts/cli.py project-file",
    f"python3 {PLUGIN_ROOT}/skills/pact-memory/scripts/cli.py",
    f"python3 {PLUGIN_ROOT}/skills/pact-memory/scripts/cli.py status",
    f"python3 {PLUGIN_ROOT}/skills/pact-memory/scripts/cli.py project-file x",
    f"python3 {PLUGIN_ROOT}/skills/pact-memory/scripts/cli.py save project-file",
    f"python3 -I {PLUGIN_ROOT}/skills/pact-memory/scripts/cli.py project-file",
    f"python3 {PLUGIN_ROOT}/hooks/acceptance_stall_gate.py project-file",
    f"python {PLUGIN_ROOT}/skills/pact-memory/scripts/cli.py project-file",
    f"python3.12 {PLUGIN_ROOT}/skills/pact-memory/scripts/cli.py project-file",
    "gh pr merge 1", "gh pr comment 1 -b x", "gh issue close 1", "gh pr",
    "gh api -X POST repos/o/r/issues", "gh api repos/o/r/issues -f title=x",
    "gh api graphql -f query=x", "gh api x --input f", "gh api -iF a=b x",
    "gh api x --method=DELETE", "gh api", "gh workflow run x",
    # ANSI-C and locale quoting move where a quote ends
    "cat /dev/null $'\\'' ; touch MARK ; \\'", "cat /dev/null $'\\'' > MARK \\'",
    "cat /dev/null $'\\'' $(touch MARK) \\'", 'cat $"x"', "cat a$'b'",
    "cat $'x'", 'cat a$"b"',
    # line breaks and comments that leave a command this hook does not read
    "ls\n| cat", "ls &\ncat", "\n", "# only a comment", "#",
    "ls\n# c\nrm x", "ls # c\nrm x", 'cat "a\nb"', "ls \\ \n cat",
    'sort "-\\\no" out in', "ls \\\n&& rm x", "ls #c \\\ntouch x",
    # "<" for anything but jq, or without a file word after it
    "jq . <", "jq . < < f", "jq . <(ls)", "jq . << f", "jq . <& 3", "head < f",
    "jq . < f > out", "ls < f", "< f jq .", "ls; < f",
    # the JSON printer anywhere but after a pipe, or with a file to write
    "python3 -m json.tool", "cat f && python3 -m json.tool",
    "cat f ; python3 -m json.tool", "cat f | python3 -m json.tool f out",
    "cat f | python3 -m json.tools", "cat f | python3 -m", "ls | cat && python3 -m json.tool",
    # date with an argument that sets the clock
    "date 010100002026", "date -u 010100002026", "date --rfc-email 010100002026",
    "date -d yesterday 0101", "date --d yesterday", "date --date=x 0101",
    "date -Iseconds 0101", "date -f fmt 2026", "date --utc 0101",
    "date --date x --set y", "date -d x -s y", "date --refe f 0101",
    "date --fil f 0101", "date --re=f 0101", "date -ds now", "date --r f",
    "date --f=x 0101", "date +%s 0101", "date -snow", "date -us12:00",
    "date --rfc- seconds", "date --rfc-3339 seconds 0101", "date --rfc-3339=date 0101",
    # an escaped character inside double quotes, a "#" inside a word
    'sort "-\\o" out in', "cat a#b; rm x",
    # shapes a looser pattern would take for a read
    "sed -n '1p;w /tmp/x' f", "sed -n p f", "cat a & cat b", "cat a>/dev/null",
    # a helper path that is not absolute, with no directory to read it from
    "python3 skills/pact-memory/scripts/cli.py project-file",
    # a ";" that ends the command only once, with nothing after it
    "cat F;;", "cat F; ;", ";",
    # a git read told to run a configured program, a gh read told to open a browser
    "git diff --ext-diff", "git diff --ext-diff=x", "git log -p --ext-diff",
    "git show --ext-diff", "git diff --textconv", "git show --textconv HEAD:f",
    "git log --exec=x", "git log --exec x", "git log --exec-path", "git cat-file --textconv HEAD:f",
    "git cat-file --textc HEAD:f", "git cat-file --filters HEAD:f",
    "git blame --textconv f",

    "git -c diff.external=x diff", "git --config-env=a.b=C diff",
    "git -C /r -c x=y log", "gh pr view 1 --web", "gh pr view --web 1",
    "gh pr view 1 --web=true", "gh pr list -w", "gh issue view 1 -w",
    "gh repo view -cw", "gh run view 1 --web", "gh pr view 1 --json state --web",
    # the JSON printer after "||" reads no pipe
    "cat f || python3 -m json.tool",
]


@pytest.mark.parametrize("command", READ_ONLY_COMMANDS)
def test_command_that_only_reads_is_recognised(command):
    from acceptance_stall_gate import read_only_command

    assert read_only_command(command) is True


@pytest.mark.parametrize("command", COUNTED_COMMANDS)
def test_command_not_known_to_only_read_is_not_recognised(command):
    from acceptance_stall_gate import read_only_command

    assert read_only_command(command) is False


@pytest.mark.parametrize("command", [None, 7, ["ls"], {"command": "ls"}, b"ls"])
def test_command_that_is_not_text_is_not_recognised(command):
    from acceptance_stall_gate import read_only_command

    assert read_only_command(command) is False


@pytest.mark.parametrize("stopped", [False, True], ids=["pending", "stopped"])
def test_reads_are_never_counted_or_denied(seam, stopped):
    """Any number of them, of any file, by a read tool or by a shell command
    that only reads: nothing is written to the state either way."""
    seam.write_task({
        "id": "301", "subject": "feature task", "status": "in_progress",
        "owner": "team-lead", "metadata": {},
    })
    before = seam.seed_stopped() if stopped else None
    documented = f"/config-root/tasks/{TEAM}/101.json"
    reads = [
        ("Read", {"file_path": str(seam.tasks_dir / "101.json")}),
        ("Read", {"file_path": str(seam.tasks_dir / "301.json")}),
        ("Read", {"file_path": "/nowhere/else.md", "offset": 1, "limit": 20}),
        ("Read", {"file_path": 7}),
        ("Grep", {"pattern": "x", "path": str(seam.tasks_dir)}),
        ("Glob", {"pattern": "**/*.json"}),
        ("TaskList", {}),
        ("TaskGet", {"taskId": "101"}),
        ("Bash", _cat(documented)),
        ("Bash", _cat(str(seam.tasks_dir / "301.json"), "'.metadata | keys'")),
        ("Bash", {"command": "date -u +%Y-%m-%dT%H:%M:%S+00:00"}),
        ("Bash", {"command": "git status --short", "run_in_background": False}),
    ]
    for _ in range(3):
        for tool_name, tool_input in reads:
            _allow(seam.invoke(tool_name, tool_input))
    if stopped:
        assert seam.state_path.read_bytes() == before
    else:
        assert not seam.state_path.exists()


def test_shell_command_that_is_not_a_read_is_counted(seam):
    _allow(seam.invoke("Bash", {"command": "echo x > out.txt"}))
    assert seam.count() == 1
    # A background shell is a spawn, whatever it runs.
    _allow(seam.invoke("Bash", {"command": "cat x", "run_in_background": True}))
    assert seam.count() == 2
    _terminal(seam.invoke("Bash", {"command": "true"}), ended=False)


# --- bounds on the free calls ---------------------------------------------------


def test_pending_file_turning_unreadable_keeps_the_ledger(seam):
    """Before any call was counted: the first key drawn records the pending
    set, so the damaged gate is kept and the key stays taken."""
    _allow(seam.invoke("TaskStop", {"task_id": "coder-1"}))
    record = seam.stall()
    assert (record["count"], record["stopped"]) == (0, False)
    assert record["owners"]["101"] == "coder-1"
    (seam.tasks_dir / "101.json").write_bytes(b"{")
    _allow(seam.invoke("TaskStop", {"task_id": "coder-1"}))
    assert seam.count() == 1
    assert seam.stall()["signature"] == record["signature"]
    assert seam.section()["acceptance_ledger"]["keys"] == [["stop", "coder-1", 0]]


@pytest.mark.parametrize(
    "change",
    [
        {"metadata": {"teachback_submit": _submission("repaired")}},
        {"metadata": {"teachback_submit": None}},
        {"metadata": {"revision_number": 2, "note": "x"}},
        {"owner": "coder-2", "metadata": {"note": "x"}},
        {"subject": "coder-1: renamed", "metadata": {"note": "x"}},
        {"status": "pending", "metadata": {"note": "x"}},
    ],
    ids=["submission", "submission-removed", "revision", "owner", "subject", "status"],
)
def test_write_that_would_change_a_pending_teachback_is_counted(seam, change):
    """The stop text says the one free metadata write does not clear the
    stop. A write that would change what the stop is keyed on is therefore
    never that write."""
    seam.seed_stopped()
    _terminal(seam.invoke("TaskUpdate", dict(change, taskId="101")))
    assert "acceptance_ledger" not in seam.section()
    assert seam.stall()["count"] == 4


def test_write_that_restates_a_pending_teachback_is_the_one_further_write(seam):
    seam.seed_stopped()
    gate = seam.pending_gates()[0]
    same = {
        "taskId": "101", "owner": gate["owner"], "subject": gate["subject"],
        "status": gate["status"],
        "metadata": {"teachback_submit": gate["metadata"]["teachback_submit"], "note": "x"},
    }
    _allow(seam.invoke("TaskUpdate", same))
    assert seam.section()["acceptance_ledger"]["keys"] == [["write", "101", 0]]
    assert seam.stall()["count"] == 3


def test_repair_of_a_submission_is_counted_and_keeps_the_count_when_it_lands(seam):
    repair = {"taskId": "101", "metadata": {"teachback_submit": _submission("repaired")}}
    _allow(seam.invoke("TaskUpdate", repair))
    assert seam.count() == 1
    seam.land("101", metadata=repair["metadata"])
    _allow(seam.invoke())
    assert seam.count() == 2


def test_wake_credit_expires(seam):
    """A credit an hour old is for a decision long settled: it frees nothing,
    draws no notice, and the next write drops it."""
    seam.seed_credit("101", at=int(time.time()) - 3700)
    _allow(seam.invoke("SendMessage", {"to": "coder-1", "message": "status?"}))
    assert seam.count() == 1
    assert seam.section().get("acceptance_wakes", {}) == {}
    seam.seed_credit("101", at=int(time.time()) - 3700)
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.count() == 1
    seam.seed_credit("101", at=int(time.time()) - 3000)
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.count() == 0


@pytest.mark.parametrize("at", [None, "now", True, -1, 1.5, "future"])
def test_wake_credit_without_a_usable_time_is_not_a_credit(seam, at):
    seam.seed_credit("101", at=int(time.time()) + 7200 if at == "future" else at)
    _allow(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.count() == 1


def test_rejection_value_that_is_no_object_on_an_unreadable_file_is_no_decision(seam):
    seam.write_task({
        "id": "205", "subject": "coder-5: implement", "status": "in_progress",
        "owner": "coder-5", "metadata": {},
    })
    (seam.tasks_dir / "205.json").write_bytes(b"{")
    update = {"taskId": "205", "metadata": {"handoff_rejection": "revise"}}
    _allow(seam.invoke("TaskUpdate", update))  # the one further write
    assert seam.section().get("acceptance_wakes", {}) == {}
    assert seam.section()["acceptance_ledger"]["keys"] == [["write", "205", 0]]


# --- the recogniser and the directory a command runs in -------------------------

_RELATIVE_HELPER = "python3 skills/pact-memory/scripts/cli.py project-file"


HELPER_CWD_ROWS = [
    (_RELATIVE_HELPER, str(PLUGIN_ROOT), True),
    (f"ls && {_RELATIVE_HELPER}", str(PLUGIN_ROOT), True),
    (_RELATIVE_HELPER, str(PLUGIN_ROOT / "hooks"), False),
    (_RELATIVE_HELPER, "/tmp", False),
    (_RELATIVE_HELPER, None, False),
    (_RELATIVE_HELPER, ".", False),
    (_RELATIVE_HELPER, 7, False),
    (f"cd /tmp && {_RELATIVE_HELPER}", str(PLUGIN_ROOT), False),
    (f"cd {PLUGIN_ROOT} && {_RELATIVE_HELPER}", str(PLUGIN_ROOT), False),
    (f"cd /tmp; ls | cat; {_RELATIVE_HELPER}", str(PLUGIN_ROOT), False),
    # an absolute path needs no directory, before or after a cd
    (f"cd /tmp && python3 {PLUGIN_ROOT}/skills/pact-memory/scripts/cli.py project-file",
     "/tmp", True),
]


@pytest.mark.parametrize("command, cwd, reads", HELPER_CWD_ROWS)
def test_relative_helper_path_is_read_from_the_frames_directory(command, cwd, reads):
    from acceptance_stall_gate import read_only_command

    assert read_only_command(command, cwd) is reads


def test_relative_helper_path_is_judged_by_the_cwd_the_frame_carries(seam):
    """Through the hook: uncounted from the plugin root, counted from
    anywhere else and from a frame that names no directory."""
    command = {"command": _RELATIVE_HELPER}
    _allow(seam.invoke("Bash", command, extra={"cwd": str(PLUGIN_ROOT)}))
    assert not seam.state_path.exists()
    _allow(seam.invoke("Bash", command, extra={"cwd": str(seam.root)}))
    assert seam.count() == 1
    _allow(seam.invoke("Bash", command))
    assert seam.count() == 2


def test_helper_reached_through_a_symlink_is_the_helper(tmp_path):
    from acceptance_stall_gate import read_only_command

    link = tmp_path / "link.py"
    link.symlink_to(PLUGIN_ROOT / "skills" / "pact-memory" / "scripts" / "cli.py")
    other = tmp_path / "other.py"
    other.symlink_to(HOOK)
    assert read_only_command(f"python3 {link} project-file") is True
    assert read_only_command("python3 link.py project-file", str(tmp_path)) is True
    assert read_only_command(f"python3 {other} project-file") is False


# --- HALT and blocker bookkeeping ------------------------------------------------

_HALT_TASK = {
    "subject": "[HALT]: SECURITY",
    "metadata": {"type": "algedonic", "level": "halt", "category": "security"},
}
_BLOCKER_TASK = {"subject": "BLOCKER: build is red", "metadata": {"type": "blocker"}}


def _four_counted_calls(seam: Seam) -> bytes:
    _allow(seam.invoke())
    _allow(seam.invoke())
    _terminal(seam.invoke(), ended=False)
    _terminal(seam.invoke(), ended=False)
    assert seam.count() == 4
    return seam.state_path.read_bytes()


def _signal_task(seam: Seam, task_id: str = "900", kind: str = "algedonic") -> None:
    seam.write_task({
        "id": task_id, "subject": "[HALT]: SECURITY", "status": "pending",
        "owner": "team-lead", "metadata": {"type": kind},
    })


@pytest.mark.parametrize("task", [_HALT_TASK, _BLOCKER_TASK], ids=["halt", "blocker"])
def test_signal_task_is_created_free_after_four_counted_calls(seam, task):
    """The fifth counted call would end the turn; the signal task is not one."""
    _four_counted_calls(seam)
    _allow(seam.invoke("TaskCreate", task))
    assert seam.count() == 4
    assert seam.section()["acceptance_ledger"]["keys"][0][0] == "signal-create"
    # The same create again, and a task of another type, are counted.
    _terminal(seam.invoke("TaskCreate", task), ended=True)
    assert seam.count() == 5


@pytest.mark.parametrize(
    "metadata",
    [None, {}, {"type": "feature"}, {"type": ["algedonic"]}, "algedonic",
     {"level": "halt"}],
)
def test_task_create_that_is_no_signal_task_is_counted(seam, metadata):
    seam.seed_stopped()
    _terminal(seam.invoke("TaskCreate", {"subject": "[HALT]: x", "metadata": metadata}))
    assert "acceptance_ledger" not in seam.section()


def test_signal_tasks_are_free_eight_times_per_pending_set(seam):
    seam.seed_stopped()
    for number in range(8):
        _allow(seam.invoke("TaskCreate", dict(_HALT_TASK, subject=f"[HALT]: {number}")))
    assert seam.stall()["count"] == 3
    _terminal(seam.invoke("TaskCreate", dict(_HALT_TASK, subject="[HALT]: 8")))
    # A HALT message is still free: the two allowances do not share a bound.
    _allow(seam.invoke("SendMessage", {"to": "coder-1", "message": "HALT: stop"}))


@pytest.mark.parametrize(
    "tool_input, key",
    [
        ({"taskId": "201", "addBlockedBy": ["900"]}, ["signal-edge", "201", "900", 0]),
        ({"taskId": "900", "addBlocks": ["202", "201"]},
         ["signal-edge", "900", "201", "202", 0]),
        ({"taskId": 201, "addBlockedBy": ["900", "901"]},
         ["signal-edge", "201", "900", "901", 0]),
        ({"taskId": "900", "addBlocks": ["201"], "addBlockedBy": ["202"]},
         ["signal-edge", "900", "201", "202", 0]),
    ],
    ids=["to-a-signal-task", "from-a-signal-task", "two-signal-tasks", "both-edge-kinds"],
)
def test_blocking_edges_of_a_signal_task_are_free_once(seam, tool_input, key):
    _signal_task(seam, "900")
    _signal_task(seam, "901", "blocker")
    before = _four_counted_calls(seam)
    _allow(seam.invoke("TaskUpdate", tool_input))
    assert seam.count() == 4
    assert seam.section()["acceptance_ledger"]["keys"] == [key]
    _terminal(seam.invoke("TaskUpdate", tool_input), ended=True)
    assert seam.state_path.read_bytes() != before


@pytest.mark.parametrize(
    "tool_input",
    [
        {"taskId": "201", "addBlockedBy": ["101"]},
        {"taskId": "201", "addBlockedBy": ["900", "101"]},
        {"taskId": "201", "addBlockedBy": ["999"]},
        {"taskId": "201", "addBlockedBy": []},
        {"taskId": "201", "addBlockedBy": "900"},
        {"taskId": "900", "addBlocks": "201"},
        {"taskId": "201", "addBlockedBy": ["900"], "addBlocks": "x"},
        {"taskId": "201", "addBlockedBy": ["900"], "subject": "renamed"},
        {"taskId": "201", "addBlockedBy": ["900"], "owner": "coder-2"},
        {"addBlockedBy": ["900"]},
        {"addBlockedBy": ["900"], "note": "x"},
        {"taskId": "201"},
        {"taskId": "900", "subject": "renamed"},
    ],
    ids=["to-a-teachback", "one-edge-is-no-signal", "to-no-task", "no-edges",
         "edges-not-a-list", "edges-of-a-signal-task-not-a-list",
         "second-edge-kind-not-a-list", "with-a-subject",
         "with-an-owner", "no-task-id", "another-key-for-the-task-id",
         "nothing-to-add", "signal-task-without-edges"],
)
def test_edge_update_that_is_no_signal_bookkeeping_is_counted(seam, tool_input):
    _signal_task(seam, "900")
    seam.seed_stopped()
    _terminal(seam.invoke("TaskUpdate", tool_input))
    assert "acceptance_ledger" not in seam.section()


@pytest.mark.parametrize("kind", ["algedonic", "blocker"])
def test_closing_a_signal_task_is_free_once_after_four_counted_calls(seam, kind):
    _signal_task(seam, "900", kind)
    before = _four_counted_calls(seam)
    close = {"taskId": "900", "status": "completed"}
    _allow(seam.invoke("TaskUpdate", close))
    assert seam.count() == 4
    assert seam.section()["acceptance_ledger"]["keys"] == [["signal-close", "900", 0]]
    _terminal(seam.invoke("TaskUpdate", close), ended=True)
    assert seam.state_path.read_bytes() != before


def test_each_signal_task_is_closed_free(seam):
    for number in range(9):
        _signal_task(seam, str(900 + number))
    seam.seed_stopped()
    for number in range(9):
        _allow(seam.invoke("TaskUpdate", {"taskId": 900 + number, "status": "completed"}))
    assert seam.stall()["count"] == 3


@pytest.mark.parametrize(
    "tool_input",
    [
        {"taskId": "900", "status": "in_progress"},
        {"taskId": "900", "status": ["completed"]},
        {"taskId": "900", "status": "deleted"},
        {"taskId": "950", "status": "completed"},
        {"taskId": "999", "status": "completed"},
        {"status": "completed"},
    ],
    ids=["another-status", "status-not-text", "a-delete", "no-signal-task",
         "no-task", "no-task-id"],
)
def test_task_update_that_closes_no_signal_task_is_counted(seam, tool_input):
    _signal_task(seam, "900")
    seam.write_task({
        "id": "950", "subject": "feature", "status": "in_progress",
        "owner": "team-lead", "metadata": {"type": "feature"},
    })
    seam.seed_stopped()
    _terminal(seam.invoke("TaskUpdate", tool_input))
    assert "acceptance_ledger" not in seam.section()


def test_blocking_edges_are_not_bounded_as_a_group(seam):
    """Eight is the bound on signal tasks, not on the edges to one."""
    _signal_task(seam, "900")
    seam.seed_stopped()
    for number in range(9):
        _allow(seam.invoke("TaskUpdate", {"taskId": "900", "addBlocks": [str(300 + number)]}))
    assert seam.stall()["count"] == 3


def test_signal_bookkeeping_under_another_tool_is_counted(seam):
    _signal_task(seam, "900")
    seam.seed_stopped()
    _terminal(seam.invoke("Agent", _HALT_TASK))
    _terminal(seam.invoke("Write", {"taskId": "201", "addBlockedBy": ["900"]}))


# --- a decision past its free attempts -------------------------------------------

_SPENT_TAIL = (
    " of Task #101 was counted as a non-resolution call. It was already sent "
    "3 times and the task's file has not changed since, so it is not landing; "
    "sending it again changes nothing. Still free for Task #101: a "
)
_SPENT_LEFT = (
    " (a delete only of a pending teachback), and one metadata write that "
    "leaves its submission, revision, owner, subject and status as they are."
)
SPENT_ACCEPT = (
    "PACT acceptance-stall: this accept" + _SPENT_TAIL + "reject or a delete" + _SPENT_LEFT
)
SPENT_REJECT = (
    "PACT acceptance-stall: this reject" + _SPENT_TAIL + "accept or a delete" + _SPENT_LEFT
)
SPENT_DELETE = (
    "PACT acceptance-stall: this delete" + _SPENT_TAIL + "accept or a reject" + _SPENT_LEFT
)


@pytest.mark.parametrize(
    "decision, text",
    [("accept", SPENT_ACCEPT), ("reject", SPENT_REJECT), ("delete", SPENT_DELETE)],
)
def test_decision_past_its_bound_is_told_it_is_not_landing(seam, decision, text):
    """Counted and allowed, then denied: both say which decision hit its
    bound and what is still free, and what they name as free is free."""
    inputs = {
        "accept": seam.accept_input("101"),
        "reject": seam.reject_input("101"),
        "delete": seam.delete_input("101"),
    }
    for _ in range(3):
        _allow(seam.invoke("TaskUpdate", inputs[decision]))
    assert _context(seam.invoke("TaskUpdate", inputs[decision])) == text
    assert _context(seam.invoke("TaskUpdate", inputs[decision])) == text
    assert seam.count() == 2
    _terminal(seam.invoke("TaskUpdate", inputs[decision]), " " + text, ended=False)
    for other in inputs:
        if other != decision:
            _allow(seam.invoke("TaskUpdate", inputs[other]))
    _allow(seam.invoke("TaskUpdate", {"taskId": "101", "metadata": {"note": "x"}}))
    assert seam.count() == 3
    # A call that is no decision gets the stop text alone.
    _terminal(seam.invoke(), ended=False)


_UNREADABLE = (
    " of Task #101 was counted as a non-resolution call. The file of Task "
    "#101 cannot be read, so nothing shows what a write to it would change. "
)
_WRITE_USED = (
    "One write to it was free and was already used; a delete of a pending "
    "teachback is still free once."
)
_DELETE_USED = (
    "Its one free delete was already used, and no further write to it is free."
)


def test_spent_notice_names_the_task_within_a_bound():
    import acceptance_stall_gate as gate

    write = gate.AuthorityWrite("1" * 50, "", 1, "deleted", True, ["delete", "1" * 50], 1)
    assert gate.spent_notice(write).startswith(
        "PACT acceptance-stall: this delete of Task #" + "1" * 40 + " was counted"
    )


def test_unreadable_gate_decision_past_its_bound_names_what_is_left(seam):
    """One write is free on a file that cannot be read; the accept or reject
    after it is counted and told so, and the delete it names is free once."""
    _allow(seam.invoke())
    (seam.tasks_dir / "101.json").write_bytes(b"{")
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    assert seam.count() == 1
    assert _context(seam.invoke("TaskUpdate", seam.accept_input("101"))) == (
        "PACT acceptance-stall: this accept" + _UNREADABLE + _WRITE_USED
    )
    assert seam.count() == 2
    _terminal(
        seam.invoke("TaskUpdate", seam.reject_input("101")),
        " PACT acceptance-stall: this reject" + _UNREADABLE + _WRITE_USED,
        ended=False,
    )
    _allow(seam.invoke("TaskUpdate", seam.delete_input("101")))
    _terminal(
        seam.invoke("TaskUpdate", seam.delete_input("101")),
        " PACT acceptance-stall: this delete" + _UNREADABLE + _DELETE_USED,
        ended=False,
    )
    # A write that decides nothing gets the stop text alone.
    _terminal(seam.invoke("TaskUpdate", {"taskId": "101", "metadata": {"note": "x"}}))


# --- a full ledger ---------------------------------------------------------------

def _fill_ledger(seam: Seam, keys: int) -> None:
    seam.seed_stopped()
    state = json.loads(seam.state_path.read_text(encoding="utf-8"))
    state[LEAD_TYPE]["acceptance_ledger"] = {
        "signature": seam.pending_signature(),
        "keys": [["filler", str(number), 0] for number in range(keys)],
    }
    seam.write_state(state)


def test_full_ledger_counts_a_free_call_that_is_no_decision(seam):
    _fill_ledger(seam, 255)
    _allow(seam.invoke("TaskStop", {"task_id": "coder-1"}))
    assert len(seam.section()["acceptance_ledger"]["keys"]) == 256
    _terminal(seam.invoke("TaskStop", {"task_id": "coder-2"}))
    _terminal(seam.invoke("TaskUpdate", {"taskId": "205", "metadata": {"note": "x"}}))
    assert len(seam.section()["acceptance_ledger"]["keys"]) == 256


@pytest.mark.parametrize("decision", ["accept_input", "reject_input", "delete_input"])
def test_full_ledger_never_counts_a_decision(seam, decision):
    _fill_ledger(seam, 256)
    stopped = seam.stall()
    _allow(seam.invoke("TaskUpdate", getattr(seam, decision)("101")))
    assert seam.stall() == stopped
    assert len(seam.section()["acceptance_ledger"]["keys"]) == 257


def test_full_ledger_never_counts_the_decision_on_an_unreadable_gate(seam):
    _allow(seam.invoke())
    (seam.tasks_dir / "101.json").write_bytes(b"{")
    state = json.loads(seam.state_path.read_text(encoding="utf-8"))
    state[LEAD_TYPE]["acceptance_ledger"] = {
        "signature": state[LEAD_TYPE]["acceptance_stall"]["signature"],
        "keys": [["filler", str(number), 0] for number in range(256)],
    }
    seam.write_state(state)
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    _allow(seam.invoke("TaskUpdate", seam.delete_input("101")))
    assert seam.count() == 1
    # The one further write that decides nothing is capped like any free call.
    _allow(seam.invoke("TaskUpdate", {"taskId": "101", "metadata": {"note": "x"}}))
    assert seam.count() == 2


# --- a task file that is no regular file -----------------------------------------

def test_fifo_named_as_a_task_file_does_not_hold_the_hook(seam):
    os.mkfifo(seam.tasks_dir / "900.json")
    _allow(seam.invoke())
    assert seam.count() == 1
    import acceptance_stall_gate as gate

    snapshot = gate.take_snapshot(TEAM, tasks_base_dir=str(seam.config / "tasks"))
    assert snapshot.unreadable("900") is True and snapshot.raw["900"] is None


# --- arms for guards no other test separates -------------------------------------

def test_first_file_that_carries_a_task_id_names_the_task(monkeypatch):
    import acceptance_stall_gate as gate
    from shared import task_utils

    files = [
        ("101", b'{"id": "101", "owner": "first"}'),
        ("copy", b'{"id": "101", "owner": "second"}'),
    ]
    monkeypatch.setattr(task_utils, "iter_team_task_files", lambda *a, **k: iter(files))
    snapshot = gate.take_snapshot(TEAM)
    assert snapshot.by_id == {"101": "101"}
    assert set(snapshot.tasks) == {"101", "copy"}


def test_rejection_for_a_later_revision_is_current():
    from acceptance_stall_gate import _rejection_current

    assert _rejection_current({"revision_number": 3}, 2) is True
    assert _rejection_current({"revision_number": 2}, 2) is True
    assert _rejection_current({"revision_number": 1}, 2) is False


def test_rejection_naming_a_later_revision_is_a_decision_while_stopped(seam):
    seam.seed_stopped()
    stopped = seam.stall()
    _allow(seam.invoke("TaskUpdate", seam.reject_input("101", revision=2)))
    assert seam.stall() == stopped


@pytest.mark.parametrize(
    "tool_name, tool_input",
    [
        ("TaskStop", {"task_id": " coder-3\t"}),
        ("SendMessage", {"to": " coder-3 ", "message": {"type": "shutdown_request"}}),
    ],
)
def test_stop_target_with_padding_is_the_teammate(seam, tool_name, tool_input):
    seam.seed_stopped()
    _allow(seam.invoke(tool_name, tool_input))
    assert seam.section()["acceptance_ledger"]["keys"] == [["stop", "coder-3", 0]]


def test_owner_of_a_pending_gate_is_a_teammate_with_no_file_and_no_config(
    seam, monkeypatch
):
    """A gate kept from the record while its file cannot be read: its owner
    is in no readable task file, and here in no team config either."""
    import acceptance_stall_gate as gate

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    pending = [gate.PendingTeachback("101", 1, "0" * 64, "ghost-7")]
    empty = gate.Snapshot({}, {}, {})
    assert gate.stopped_teammate("ghost-7", empty, pending, TEAM) == "ghost-7"
    assert gate.stopped_teammate("aghost-7-0123456789abcdef", empty, pending, TEAM) == "ghost-7"
    assert gate.stopped_teammate("ghost-7", empty, [], TEAM) == ""


def _sent_credit(**fields: object) -> dict:
    return dict(_GOOD_CREDIT, at=int(time.time()), message_sha256="a" * 64, **fields)


def test_message_to_a_padded_recipient_retires_that_recipients_sent_credit():
    from acceptance_stall_gate import _without_answered_credits

    credits = {"101": _sent_credit(), "102": _sent_credit(owner="coder-2")}
    assert _without_answered_credits(credits, TEAM, {"to": " coder-1\n"}) == {
        "102": credits["102"],
    }


def test_message_whose_recipient_is_not_text_retires_no_credit():
    from acceptance_stall_gate import _without_answered_credits

    credits = {"101": _sent_credit()}
    for recipient in (7, None, ["coder-1"]):
        assert _without_answered_credits(credits, TEAM, {"to": recipient}) == credits


def test_sent_credit_whose_owner_is_padded_is_that_recipients():
    from acceptance_stall_gate import _sent_to

    assert _sent_to(_sent_credit(owner=" coder-1 "), TEAM, "coder-1") is True
    assert _sent_to(_sent_credit(owner=" coder-1 "), TEAM, "coder-2") is False


@pytest.mark.parametrize(
    "recipient, name",
    [
        (f" coder-1@{TEAM}\n", "coder-1"),
        (f"coder-1@{TEAM}", "coder-1"),
        (f"coder-1@other-{TEAM}", f"coder-1@other-{TEAM}"),
        (f"coder{TEAM}", f"coder{TEAM}"),
        (TEAM, TEAM),
        (" coder-1 ", " coder-1 "),
    ],
    ids=["padded", "exact", "another-team-ending-alike", "no-at-sign", "team-name-alone",
         "bare-name"],
)
def test_recipient_is_a_bare_name_only_for_an_address_in_this_team(recipient, name):
    from acceptance_stall_gate import _recipient_name

    assert _recipient_name({"to": recipient}, ("unrelated", TEAM))["to"] == name


# --- an edit of a pending teachback does not restart the count --------------------

_GATE_EDITS = {
    "owner": {"owner": "coder-9"},
    "owner-to-the-lead": {"owner": "team-lead"},
    "owner-removed": {"owner": ""},
    "subject": {"subject": "renamed"},
    "status": {"status": "pending"},
    "submission": {"metadata": {"teachback_submit": _submission("changed")}},
    "revision": {"metadata": {"revision_number": 7}},
}


def _denied(proc: subprocess.CompletedProcess) -> bool:
    return _output(proc).get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


def _edit_gate(seam: Seam, kind: str, task_id: str = "101") -> None:
    """The lead's edit as a counted call that runs, then landed in the store."""
    _allow(seam.invoke("TaskUpdate", dict(_GATE_EDITS[kind], taskId=task_id)))
    seam.land(task_id, **json.loads(json.dumps(_GATE_EDITS[kind])))


@pytest.mark.parametrize("kind", list(_GATE_EDITS))
def test_edit_of_a_pending_teachback_as_the_first_counted_call_keeps_the_count(seam, kind):
    """Whether or not the edit changes the pending set, the next counted call
    is the second one."""
    _edit_gate(seam, kind)
    assert seam.count() == 1
    _allow(seam.invoke())
    assert seam.count() == 2
    assert _denied(seam.invoke())


@pytest.mark.parametrize("kind", list(_GATE_EDITS))
def test_edit_of_a_pending_teachback_as_the_second_counted_call_keeps_the_count(seam, kind):
    _allow(seam.invoke())
    _edit_gate(seam, kind)
    assert seam.count() == 2
    assert _denied(seam.invoke())
    assert seam.count() == 3
    # Under the stop the same edit is denied, so it cannot clear the stop.
    assert _denied(seam.invoke("TaskUpdate", dict(_GATE_EDITS[kind], taskId="102")))


def test_free_call_after_an_edit_of_a_pending_teachback_keeps_the_count(seam):
    _edit_gate(seam, "submission")
    _allow(seam.invoke("TaskUpdate", {"taskId": "104", "metadata": {"note": "x"}}))
    assert seam.count() == 1
    _allow(seam.invoke())
    assert seam.count() == 2


def test_count_kept_over_an_edit_is_kept_once(seam):
    """The teammate's own resubmission after it starts another episode."""
    _edit_gate(seam, "submission")
    _allow(seam.invoke())
    assert seam.count() == 2
    seam.land("102", metadata={"teachback_submit": _submission("resubmitted")})
    _allow(seam.invoke())
    assert seam.count() == 1


def test_edit_that_left_the_pending_set_as_it_was_does_not_hold_the_stop(seam):
    """An owner edit changes no pending set. Once the stop is in force, a
    change of the pending set clears it as it always does."""
    _edit_gate(seam, "owner")
    _allow(seam.invoke())
    assert _denied(seam.invoke())
    seam.land("102", metadata={"teachback_submit": _submission("resubmitted")})
    _allow(seam.invoke())
    assert seam.count() == 1


@pytest.mark.parametrize(
    "tool_name, tool_input",
    [
        ("Write", {"taskId": "101", "owner": "coder-9"}),
        ("TaskUpdate", {"taskId": "999", "owner": "coder-9"}),
        ("TaskUpdate", {"taskId": "201", "subject": "renamed"}),
        ("TaskUpdate", {"owner": "coder-9"}),
    ],
    ids=["another-tool", "no-task", "no-pending-teachback", "no-task-id"],
)
def test_call_that_edits_no_pending_teachback_keeps_no_count(seam, tool_name, tool_input):
    seam.invoke(tool_name, tool_input)
    assert seam.count() == 1
    seam.land("102", metadata={"teachback_submit": _submission("resubmitted")})
    _allow(seam.invoke())
    assert seam.count() == 1


def test_denied_edit_of_a_pending_teachback_does_not_hold_the_stop(seam):
    """A denied edit did not run, so a change of the pending set after it is
    not the lead's and clears the stop."""
    _allow(seam.invoke())
    _allow(seam.invoke())
    assert _denied(seam.invoke("TaskUpdate", dict(_GATE_EDITS["submission"], taskId="101")))
    seam.land("102", metadata={"teachback_submit": _submission("resubmitted")})
    _allow(seam.invoke())
    assert seam.count() == 1


@pytest.mark.parametrize("tool_name", ["Bash", "Write", "Edit"])
def test_task_file_written_by_hand_is_counted_and_starts_a_new_count(seam, tool_name):
    """Only a TaskUpdate is taken as the lead's own edit: a call that writes
    the task's file itself is counted, and the changed pending set starts the
    count again."""
    path = str(seam.tasks_dir / "101.json")
    tool_input = {
        "Bash": {"command": f"jq '.metadata.revision_number = 7' {path} > {path}.new"},
        "Write": {"file_path": path, "content": "{}"},
        "Edit": {"file_path": path, "old_string": "a", "new_string": "b"},
    }[tool_name]
    _allow(seam.invoke(tool_name, tool_input))
    assert seam.count() == 1
    seam.land("101", metadata={"revision_number": 7})
    _allow(seam.invoke())
    assert seam.count() == 1


@pytest.mark.parametrize("kind", ["owner-removed", "status"])
def test_edit_that_takes_the_last_pending_teachback_away_runs_and_nothing_is_counted(seam, kind):
    """Reassigning or withdrawing a task is the lead's to do: the edit runs as
    a counted call, and with nothing pending no later call is counted."""
    for number in range(2, 6):
        seam.land(str(100 + number), status="completed")
    _edit_gate(seam, kind)
    counted = seam.state_path.read_bytes()
    assert seam.count() == 1
    for _ in range(5):
        _allow(seam.invoke())
    assert seam.state_path.read_bytes() == counted


def test_count_is_not_kept_for_another_team():
    import acceptance_stall_gate as gate

    edited, _ = gate.advance_stall(None, team="team-a", signature="one", edit="two")
    assert edited["edited"] == "two"
    kept, _ = gate.advance_stall(edited, team="team-a", signature="two")
    assert (kept["count"], "edited" in kept) == (2, False)
    # Only for the pending set the edit was seen to leave.
    elsewhere, _ = gate.advance_stall(edited, team="team-a", signature="three")
    assert elsewhere["count"] == 1
    other, _ = gate.advance_stall(edited, team="team-b", signature="two")
    assert other["count"] == 1
    # A record the hook cannot use keeps nothing either.
    broken, _ = gate.advance_stall(dict(edited, version=2), team="team-a", signature="two")
    assert broken["count"] == 1


def test_counted_decision_that_lands_starts_another_episode(seam):
    for _ in range(3):
        _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.invoke("TaskUpdate", seam.accept_input("101"))
    assert seam.count() == 1
    seam.land("101", status="completed")
    _allow(seam.invoke())
    assert seam.count() == 1


# --- the kept count belongs to the pending set the edit leaves --------------------


def _counted_from(seam: Seam) -> int:
    """Run one counted call and return the count it left."""
    _allow(seam.invoke())
    return seam.count()


@pytest.mark.parametrize("kind", ["owner", "description"])
def test_count_kept_over_an_edit_restarts_after_a_landed_accept(seam, kind):
    """A counted call, the lead's edit of a pending teachback that leaves the
    pending set as it was, then an accept that lands and its wake: the count
    starts again, as it does without the edit."""
    edits = {"owner": {"owner": "coder-9"}, "description": {"description": "n"}}
    _allow(seam.invoke())
    _allow(seam.invoke("TaskUpdate", dict(edits[kind], taskId="101")))
    seam.land("101", **edits[kind])
    assert seam.count() == 2
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    _allow(seam.invoke("SendMessage", {"to": "coder-9" if kind == "owner" else "coder-1",
                                       "message": "Task #101 resolution wake"}))
    assert _counted_from(seam) == 1


def test_reassign_then_accept_another_gate_restarts_the_count(seam):
    """Reassign pending Task #101 as the first counted call, accept and land
    Task #103, send its wake: the next counted calls are 1 and 2."""
    _allow(seam.invoke("TaskUpdate", {"taskId": "101", "owner": "coder-9"}))
    seam.land("101", owner="coder-9")
    assert seam.count() == 1
    _allow(seam.invoke("TaskUpdate", seam.accept_input("103")))
    seam.land("103", status="completed")
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-3")))
    assert _counted_from(seam) == 1
    assert _counted_from(seam) == 2
    assert _denied(seam.invoke())


def test_count_kept_over_an_edit_restarts_after_a_teammate_resubmits(seam):
    """An owner edit at count 2, wrapper calls, then the teammate writes
    revision 2 of that teachback: the next counted call is 1."""
    _allow(seam.invoke())
    _allow(seam.invoke("TaskUpdate", {"taskId": "101", "owner": "coder-9"}))
    seam.land("101", owner="coder-9")
    for _ in range(3):
        assert _output(seam.invoke("REPL", {"code": "1"})).get("continue") is None
    seam.land("101", metadata={
        "teachback_submit": _submission("revision 2"), "revision_number": 2,
    })
    assert _counted_from(seam) == 1


def test_rename_then_accept_of_that_gate_restarts_the_count(seam):
    """Cold case A: a counted call, a rename that takes Task #101 out of the
    pending set, then its accept lands and its wake is sent. Another teachback
    is still pending, and the set is the one the rename left; the count still
    starts again, because a decision drops the mark."""
    _allow(seam.invoke("Edit", {"file_path": "/x", "old_string": "a", "new_string": "b"}))
    _allow(seam.invoke("TaskUpdate", {"taskId": "101", "subject": "renamed"}))
    seam.land("101", subject="renamed")
    assert seam.count() == 2
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    seam.land("101", status="completed")
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-1")))
    assert _counted_from(seam) == 1


def test_withdrawn_only_teachback_keeps_no_count_for_a_later_one(seam):
    """Cold case B: the only teachback is withdrawn by its status; later a
    different teammate submits. The lead's first counted call is call 1."""
    for number in range(2, 6):
        seam.land(str(100 + number), status="completed")
    _allow(seam.invoke())
    _allow(seam.invoke("TaskUpdate", {"taskId": "101", "status": "pending"}))
    seam.land("101", status="pending")
    assert seam.count() == 2
    seam.land("102", status="in_progress", metadata={
        "teachback_submit": _submission("later"),
    })
    assert _counted_from(seam) == 1


def test_count_kept_over_an_edit_with_a_free_call_between_is_kept_once(seam):
    """Edit, a free call, a counted call (2); then a teammate's resubmission
    starts the count again: the mark is not carried past its one use."""
    _edit_gate(seam, "submission")
    _allow(seam.invoke("TaskUpdate", {"taskId": "104", "metadata": {"note": "x"}}))
    assert _counted_from(seam) == 2
    seam.land("102", metadata={"teachback_submit": _submission("resubmitted")})
    assert _counted_from(seam) == 1


@pytest.mark.parametrize("kind", list(_GATE_EDITS))
def test_edited_signature_is_the_signature_after_the_edit_lands(seam, kind):
    import acceptance_stall_gate as gate

    snapshot = gate.take_snapshot(TEAM, tasks_base_dir=str(seam.config / "tasks"))
    pending = gate._pending_among(snapshot.tasks.values(), TEAM)
    predicted = gate.edited_signature(
        dict(_GATE_EDITS[kind], taskId="101"), snapshot, pending, TEAM
    )
    seam.land("101", **json.loads(json.dumps(_GATE_EDITS[kind])))
    assert predicted == seam.pending_signature()


@pytest.mark.parametrize(
    "tool_input",
    [
        {"taskId": "101", "owner": "coder-9", "unknownField": 1},
        {"taskId": "101", "metadata": "not an object"},
        {"taskId": "999", "owner": "coder-9"},
    ],
    ids=["field-not-modelled", "metadata-not-object", "no-such-task"],
)
def test_edit_whose_result_cannot_be_told_keeps_no_count(seam, tool_input):
    """The edit runs as a counted call and marks nothing, so any change of
    the pending set after it starts the count again."""
    import acceptance_stall_gate as gate

    snapshot = gate.take_snapshot(TEAM, tasks_base_dir=str(seam.config / "tasks"))
    pending = gate._pending_among(snapshot.tasks.values(), TEAM)
    assert gate.edited_signature(tool_input, snapshot, pending, TEAM) is None
    if tool_input["taskId"] == "101":
        _allow(seam.invoke("TaskUpdate", tool_input))
        assert "edited" not in seam.stall()
        seam.land("101", subject="renamed")
        assert _counted_from(seam) == 1


def test_edit_of_a_task_nested_too_deep_keeps_no_count(seam):
    """A task whose copy raises RecursionError is an edit whose result cannot
    be told, like a task file that cannot be read."""
    import acceptance_stall_gate as gate

    snapshot = gate.take_snapshot(TEAM, tasks_base_dir=str(seam.config / "tasks"))
    pending = gate._pending_among(snapshot.tasks.values(), TEAM)
    deep: list = []
    for _ in range(200_000):
        deep = [deep]
    stem = snapshot.by_id["101"]
    snapshot.tasks[stem]["metadata"]["deep"] = deep
    assert gate.edited_signature(
        {"taskId": "101", "subject": "renamed"}, snapshot, pending, TEAM
    ) is None


def test_edit_that_deletes_a_metadata_key_is_predicted(seam):
    import acceptance_stall_gate as gate

    snapshot = gate.take_snapshot(TEAM, tasks_base_dir=str(seam.config / "tasks"))
    pending = gate._pending_among(snapshot.tasks.values(), TEAM)
    predicted = gate.edited_signature(
        {"taskId": "101", "metadata": {"teachback_submit": None}}, snapshot, pending, TEAM
    )
    path = seam.tasks_dir / "101.json"
    task = json.loads(path.read_text(encoding="utf-8"))
    del task["metadata"]["teachback_submit"]
    seam.write_task(task)
    assert predicted == seam.pending_signature()


# --- a batch of counted calls in one assistant message ---------------------------


def _transcript(seam: Seam, messages: list[tuple[str, list[str]]]) -> Path:
    """A transcript as the harness writes it: one line per tool_use block,
    each carrying its message's id."""
    path = seam.root / "transcript.jsonl"
    lines = [json.dumps({"type": "user", "message": {"content": "go"}})]
    for message_id, tool_use_ids in messages:
        for tool_use_id in tool_use_ids:
            lines.append(json.dumps({
                "type": "assistant",
                "message": {
                    "id": message_id,
                    "content": [{
                        "type": "tool_use", "id": tool_use_id, "name": "TaskCreate",
                        "input": {},
                    }],
                },
            }))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _ids(prefix: str, count: int) -> list[str]:
    return [f"toolu_{prefix}{index:020d}" for index in range(count)]


def _shape(proc: subprocess.CompletedProcess) -> str:
    output = _output(proc)
    if output.get("hookSpecificOutput", {}).get("permissionDecision") != "deny":
        return "allow"
    return "end" if output.get("continue") is False else "deny"


def test_batch_in_one_message_is_denied_without_ending_the_turn(seam):
    """Eight counted calls of one assistant message: two run, six are denied,
    none ends the turn. The first counted call of the next message ends it."""
    first, second = _ids("a", 8), _ids("b", 1)
    path = _transcript(seam, [("msg_A", first), ("msg_B", second)])
    shapes = [
        _shape(seam.invoke(extra={"tool_use_id": tool_use_id, "transcript_path": str(path)}))
        for tool_use_id in first
    ]
    assert shapes == ["allow", "allow"] + ["deny"] * 6
    assert seam.count() == 5
    _terminal(
        seam.invoke(extra={"tool_use_id": second[0], "transcript_path": str(path)}),
        ended=True,
    )


def test_later_message_after_the_warning_denials_ends_the_turn_at_five(seam):
    """Calls 3 and 4 denied in one message; call 5, in the next, ends it."""
    first, second = _ids("a", 4), _ids("b", 1)
    path = _transcript(seam, [("msg_A", first), ("msg_B", second)])
    for tool_use_id in first:
        seam.invoke(extra={"tool_use_id": tool_use_id, "transcript_path": str(path)})
    assert seam.count() == 4
    _terminal(
        seam.invoke(extra={"tool_use_id": second[0], "transcript_path": str(path)}),
        ended=True,
    )


@pytest.mark.parametrize(
    "tool_use_id",
    [
        "repl_a1c58601-bb71-4866-bfef-f070c87fe898", "srvtoolu_01V8xsGos8bwd6aNLs2hUFn2",
        "toolu_0123456", "toolu_" + "a" * 81, "toolu_01V8xsGos8bwd6-NLs2hUFn2",
    ],
    ids=["wrapper", "server-tool", "too-short", "too-long", "hyphen"],
)
def test_an_id_without_the_toolu_prefix_is_never_placed(seam, tool_use_id):
    import acceptance_stall_gate as gate

    path = _transcript(seam, [("msg_A", [tool_use_id])])
    assert gate.assistant_message(
        {"tool_use_id": tool_use_id, "transcript_path": str(path)}
    ) is None


@pytest.mark.parametrize("prefix", ["bdrk_01", "vrtx_01"], ids=["bedrock", "vertex"])
def test_bedrock_and_vertex_ids_place_a_batch_in_its_message(seam, prefix):
    """Bedrock and Vertex ids carry an underscore after toolu_; they are placed
    in their message like any other, so a batch of one message is denied
    without ending the turn."""
    import acceptance_stall_gate as gate

    first, second = _ids(prefix, 6), _ids(prefix + "b", 1)
    path = _transcript(seam, [("msg_A", first), ("msg_B", second)])
    assert gate.assistant_message(
        {"tool_use_id": first[0], "transcript_path": str(path)}
    ) == "msg_A"
    shapes = [
        _shape(seam.invoke(extra={"tool_use_id": tool_use_id, "transcript_path": str(path)}))
        for tool_use_id in first
    ]
    assert shapes == ["allow", "allow"] + ["deny"] * 4
    _terminal(
        seam.invoke(extra={"tool_use_id": second[0], "transcript_path": str(path)}),
        ended=True,
    )


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"tool_use_id": "repl_a1c58601-bb71-4866-bfef-f070c87fe898"},
        {"tool_use_id": "toolu_" + "z" * 20},
        {"tool_use_id": "toolu_" + "a" * 20, "transcript_path": "relative.jsonl"},
    ],
    ids=["no-ids", "call-inside-a-wrapper", "no-transcript", "relative-path"],
)
def test_call_whose_message_cannot_be_told_ends_the_turn_at_five(seam, extra):
    """Without a readable message boundary the fifth counted call ends the
    turn, as it always did."""
    shapes = [_shape(seam.invoke(extra=extra)) for _ in range(5)]
    assert shapes == ["allow", "allow", "deny", "deny", "end"]


@pytest.mark.parametrize("order", ["unknown-then-known", "known-then-unknown"])
def test_denial_whose_message_cannot_be_told_keeps_the_old_rule(seam, order):
    """A denial of a call whose message cannot be told may have been read, so
    a later call at the last count ends the turn even in a known message."""
    known = _ids("a", 5)
    path = _transcript(seam, [("msg_A", known)])
    told = {"tool_use_id": known[0], "transcript_path": str(path)}
    _allow(seam.invoke())
    _allow(seam.invoke())
    if order == "unknown-then-known":
        assert _shape(seam.invoke()) == "deny"
        assert _shape(seam.invoke(extra=dict(told, tool_use_id=known[3]))) == "deny"
        assert _shape(seam.invoke(extra=dict(told, tool_use_id=known[4]))) == "end"
    else:
        assert _shape(seam.invoke(extra=dict(told, tool_use_id=known[2]))) == "deny"
        assert _shape(seam.invoke(extra=dict(told, tool_use_id=known[3]))) == "deny"
        assert _shape(seam.invoke()) == "end"


def test_call_not_found_in_the_transcript_ends_the_turn_at_five(seam):
    first = _ids("a", 5)
    path = _transcript(seam, [("msg_A", first[:4])])
    shapes = [
        _shape(seam.invoke(extra={"tool_use_id": tool_use_id, "transcript_path": str(path)}))
        for tool_use_id in first
    ]
    assert shapes == ["allow", "allow", "deny", "deny", "end"]


def test_transcript_line_nested_too_deep_is_read_like_a_torn_line(seam):
    """The call's line nested too deep places no call, as a torn line does,
    so the end-at-5 fallback applies."""
    import acceptance_stall_gate as gate

    first = _ids("a", 5)
    path = seam.root / "transcript.jsonl"
    deep = "[" * 200_000 + "]" * 200_000
    path.write_text("".join(
        '{"type": "assistant", "deep": %s, "message": {"id": "msg_A", "content": '
        '[{"type": "tool_use", "id": "%s", "input": {}}]}}\n' % (deep, tool_use_id)
        for tool_use_id in first
    ), encoding="utf-8")
    torn = seam.root / "torn.jsonl"
    torn.write_text('{"type": "assistant", "id": "%s"\n' % first[0], encoding="utf-8")
    for transcript in (path, torn):
        assert gate.assistant_message(
            {"tool_use_id": first[0], "transcript_path": str(transcript)}
        ) is None
    shapes = [
        _shape(seam.invoke(extra={"tool_use_id": tool_use_id, "transcript_path": str(path)}))
        for tool_use_id in first
    ]
    assert shapes == ["allow", "allow", "deny", "deny", "end"]


# --- a new prompt the user typed gives back the calls that keep the turn going ---


def _prompt_line(uuid: str, **extra) -> str:
    entry = {"type": "user", "uuid": uuid, "origin": {"kind": "human"},
             "message": {"role": "user", "content": "do the next thing"}}
    entry.update(extra)
    return json.dumps(entry)


def _queued_line(uuid: str, **extra) -> str:
    """A prompt the user typed while the lead's turn was running, as the
    transcript records it: an attachment with no origin of its own."""
    attachment = {"type": "queued_command", "prompt": "do the next thing", "commandMode": "prompt",
                  "origin": {"kind": "human"}, "humanTurn": True}
    entry = {"type": "attachment", "uuid": uuid, "isSidechain": False, "attachment": attachment}
    for key in ("commandMode", "origin"):
        if key in extra:
            attachment[key] = extra.pop(key)
    entry.update(extra)
    return json.dumps(entry)


def _write_transcript(seam: Seam, lines: list[str]) -> Path:
    path = seam.root / "transcript.jsonl"
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return path


def _append(path: Path, line: str) -> None:
    with path.open("a", encoding="utf-8") as transcript:
        transcript.write(line + "\n")


def _calls(seam: Seam, path: Path | None, count: int) -> list[str]:
    extra = {} if path is None else {"transcript_path": str(path)}
    return [_shape(seam.invoke(extra=extra)) for _ in range(count)]


FIVE = ["allow", "allow", "deny", "deny", "end"]


def test_one_prompt_keeps_the_count_across_calls(seam):
    path = _write_transcript(seam, [_prompt_line("p-1")])
    assert _calls(seam, path, 6) == FIVE + ["end"]
    assert seam.stall()["prompt"] == "p-1"


def test_a_new_prompt_starts_the_count_again(seam):
    path = _write_transcript(seam, [_prompt_line("p-1")])
    assert _calls(seam, path, 5) == FIVE
    _append(path, _prompt_line("p-2"))
    assert _calls(seam, path, 5) == FIVE
    _append(path, _prompt_line("p-3"))
    assert _calls(seam, path, 1) == ["allow"]
    assert (seam.count(), seam.stall()["prompt"]) == (1, "p-3")


def test_a_prompt_cannot_be_told_without_a_transcript(seam):
    assert _calls(seam, None, 5) == FIVE
    assert "prompt" not in seam.stall()
    assert _calls(seam, None, 2) == ["end", "end"]
    # A transcript that shows a prompt for the first time records it and
    # keeps the count.
    path = _write_transcript(seam, [_prompt_line("p-1")])
    assert _calls(seam, path, 1) == ["end"]
    assert seam.stall()["prompt"] == "p-1"


def test_a_prompt_beyond_the_read_tail_keeps_the_count(seam, monkeypatch):
    import acceptance_stall_gate as gate

    path = _write_transcript(seam, [_prompt_line("p-1")])
    assert _calls(seam, path, 5) == FIVE
    _append(path, _prompt_line("p-2"))
    _append(path, json.dumps({"type": "assistant", "pad": "x" * 2048}))
    monkeypatch.setattr(gate, "_TRANSCRIPT_TAIL_BYTES", 1024)
    assert gate.user_prompt({"transcript_path": str(path)}) == ""
    first, _ = gate.advance_stall(None, team="t", signature="s", prompt="p-1")
    kept, _ = gate.advance_stall(first, team="t", signature="s", prompt="")
    assert (first["count"], kept["count"], kept["prompt"]) == (1, 2, "")


def test_a_prompt_first_seen_after_a_tail_that_held_none_starts_the_count_again(seam):
    path = _write_transcript(seam, [json.dumps({"type": "assistant", "uuid": "a-1"})])
    assert _calls(seam, path, 5) == FIVE
    _append(path, _prompt_line("p-1"))
    assert _calls(seam, path, 5) == FIVE


_NOT_A_PROMPT = {
    "teammate message": json.dumps({"type": "user", "uuid": "n-1", "message": {"content":
        '<teammate-message teammate_id="coder-1">done, see "human" review</teammate-message>'}}),
    "other session message": json.dumps({"type": "user", "uuid": "n-2", "message": {"content":
        "Another Claude session sent a message: human"}}),
    "task notification": json.dumps({"type": "user", "uuid": "n-3",
        "origin": {"kind": "task-notification"}, "message": {"content": "<task-notification> human"}}),
    "hook context": json.dumps({"type": "user", "uuid": "n-4", "isMeta": True,
        "origin": {"kind": "human"}, "message": {"content": "A session-scoped Stop hook is now active"}}),
    "tool result": json.dumps({"type": "user", "uuid": "n-5", "toolUseResult": {"stdout": "human"},
        "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_x", "content": '"human"'}]}}),
    "compaction summary": json.dumps({"type": "user", "uuid": "n-6", "isCompactSummary": True,
        "message": {"content": "This session is being continued: human"}}),
    "command output": json.dumps({"type": "user", "uuid": "n-7", "message": {"content":
        "<local-command-stdout>human</local-command-stdout>"}}),
    "sidechain prompt": _prompt_line("n-8", isSidechain=True),
    "assistant quoting a prompt": json.dumps({"type": "assistant", "uuid": "n-9",
        "origin": {"kind": "human"}, "message": {"content": "human"}}),
    "prompt with no uuid": json.dumps({"type": "user", "origin": {"kind": "human"},
        "message": {"content": "human"}}),
    "torn prompt": _prompt_line("n-10")[:-1],
    "prompt nested too deep": '{"type": "user", "uuid": "n-11", "origin": {"kind": "human"}, "x": '
        + "[" * 200_000 + "]" * 200_000 + "}",
    "queued task notification": json.dumps({"type": "attachment", "uuid": "n-12", "isSidechain": False,
        "attachment": {"type": "queued_command", "prompt": "human", "commandMode": "task-notification",
                       "origin": {"kind": "task-notification", "producer": "session-task"}}}),
    "queued prompt not marked as a prompt": _queued_line("n-13", commandMode="bash"),
    "attachment of another kind": json.dumps({"type": "attachment", "uuid": "n-18", "attachment": {
        "type": "edited_text_file", "commandMode": "prompt", "origin": {"kind": "human"}}}),
    "attachment with an origin of its own": json.dumps({"type": "attachment", "uuid": "n-19",
        "origin": {"kind": "human"}, "attachment": {"type": "queued_command", "prompt": "human",
        "commandMode": "task-notification", "origin": {"kind": "task-notification"}}}),
    "queued prompt of another origin": _queued_line("n-14", origin={"kind": "channel"}),
    "queued prompt with no uuid": _queued_line(""),
    "queued prompt in a sidechain": _queued_line("n-15", isSidechain=True),
    "queued prompt as hook context": _queued_line("n-16", isMeta=True),
    "queued prompt with only a top-level origin": json.dumps({"type": "attachment", "uuid": "n-20",
        "isSidechain": False, "origin": {"kind": "human"}, "attachment": {"type": "queued_command",
        "prompt": "human", "commandMode": "prompt"}}),
    "task notification with a structural human": json.dumps({"type": "user", "uuid": "n-17",
        "origin": {"kind": "task-notification"}, "toolUseResult": {"role": "human"},
        "message": {"content": "<task-notification> done"}}),
}


@pytest.mark.parametrize("line", list(_NOT_A_PROMPT.values()), ids=list(_NOT_A_PROMPT))
def test_a_line_that_is_not_a_typed_prompt_keeps_the_count(seam, line):
    path = _write_transcript(seam, [_prompt_line("p-1")])
    assert _calls(seam, path, 5) == FIVE
    _append(path, line)
    assert _calls(seam, path, 1) == ["end"]
    assert seam.stall()["prompt"] == "p-1"


def _bare_line(uuid: str, **extra) -> str:
    """A typed prompt in a transcript that records no origin on any line."""
    entry = {"type": "user", "uuid": uuid, "message": {"role": "user", "content": "do the next thing"}}
    entry.update(extra)
    return json.dumps(entry)


def test_an_origin_less_typed_prompt_starts_the_count_again(seam):
    path = _write_transcript(seam, [_bare_line("o-1")])
    assert _calls(seam, path, 5) == FIVE
    assert seam.stall()["prompt"] == "o-1"
    _append(path, _bare_line("o-2"))
    assert _calls(seam, path, 1) == ["allow"]
    assert (seam.count(), seam.stall()["prompt"]) == (1, "o-2")


def test_origin_less_text_in_a_transcript_that_records_origins_keeps_the_count(seam):
    """The end read records an origin (here only a task notification's), so
    a user line without one is not read as a prompt."""
    path = _write_transcript(seam, [_NOT_A_PROMPT["task notification"]])
    assert _calls(seam, path, 5) == FIVE
    _append(path, _bare_line("o-1"))
    assert _calls(seam, path, 1) == ["end"]
    assert seam.stall()["prompt"] == ""


_NOT_AN_ORIGIN_LESS_PROMPT = {
    "teammate message": _NOT_A_PROMPT["teammate message"],
    "teammate message after space": _bare_line("m-1", message={"content": " <teammate-message>x</teammate-message>"}),
    "other session message": _NOT_A_PROMPT["other session message"],
    "command output": _NOT_A_PROMPT["command output"],
    "compaction summary": _NOT_A_PROMPT["compaction summary"],
    "tool result": json.dumps({"type": "user", "uuid": "m-2", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "toolu_x", "content": "ok"}]}}),
    "tool result with text": _bare_line("m-3", toolUseResult={"stdout": "ok"}),
    "hook context": _bare_line("m-4", isMeta=True),
    "sidechain prompt": _bare_line("m-5", isSidechain=True),
    "prompt with no uuid": _bare_line(""),
    "assistant text": _bare_line("m-6", type="assistant"),
}


@pytest.mark.parametrize("line", list(_NOT_AN_ORIGIN_LESS_PROMPT.values()), ids=list(_NOT_AN_ORIGIN_LESS_PROMPT))
def test_an_origin_less_line_that_is_not_a_typed_prompt_keeps_the_count(seam, line):
    path = _write_transcript(seam, [_bare_line("o-1")])
    assert _calls(seam, path, 5) == FIVE
    _append(path, line)
    assert _calls(seam, path, 1) == ["end"]
    assert seam.stall()["prompt"] == "o-1"


def test_no_usable_transcript_path_gives_no_prompt():
    import acceptance_stall_gate as gate

    assert gate.user_prompt({}) is None
    assert gate.user_prompt({"transcript_path": "relative.jsonl"}) is None


def test_the_newest_typed_prompt_wins_over_older_ones(seam):
    import acceptance_stall_gate as gate

    path = _write_transcript(seam, [_prompt_line("p-1"), _prompt_line("p-2"),
                                    _NOT_A_PROMPT["teammate message"]])
    assert gate.user_prompt({"transcript_path": str(path)}) == "p-2"


def test_a_prompt_queued_while_the_turn_runs_starts_the_count_again(seam):
    path = _write_transcript(seam, [_prompt_line("p-1")])
    assert _calls(seam, path, 5) == FIVE
    _append(path, _queued_line("q-1"))
    assert _calls(seam, path, 5) == FIVE
    assert seam.stall()["prompt"] == "q-1"


def test_a_queued_prompt_after_a_tail_with_none_starts_the_count_again(seam):
    path = _write_transcript(seam, [json.dumps({"type": "assistant", "uuid": "a-1"})])
    assert _calls(seam, path, 3) == ["allow", "allow", "deny"]
    _append(path, _queued_line("q-1"))
    assert _calls(seam, path, 1) == ["allow"]


def test_a_prompt_line_with_no_uuid_is_passed_over_for_an_older_one(seam):
    import acceptance_stall_gate as gate

    path = _write_transcript(seam, [_prompt_line("p-1"), _prompt_line(""), _queued_line("")])
    assert gate.user_prompt({"transcript_path": str(path)}) == "p-1"


@pytest.mark.parametrize("between", ["none", "free call"])
def test_a_prompt_after_the_leads_kept_edit_starts_the_count_again(seam, between):
    """The record the lead's own edit keeps its count in keeps the prompt too,
    also when a free call rebuilds it first: the next prompt starts over."""
    path = _write_transcript(seam, [_prompt_line("p-1")])
    extra = {"transcript_path": str(path)}
    _allow(seam.invoke(extra=extra))
    _allow(seam.invoke("TaskUpdate", {"taskId": "101", "subject": "renamed"}, extra=extra))
    seam.land("101", subject="renamed")
    if between == "free call":
        _allow(seam.invoke("TaskUpdate", {"taskId": "104", "metadata": {"note": "x"}}, extra=extra))
        assert seam.stall()["prompt"] == "p-1"
    _append(path, _prompt_line("p-2"))
    _allow(seam.invoke(extra=extra))
    assert (seam.count(), seam.stall()["prompt"]) == (1, "p-2")


def test_a_prompt_after_a_kept_edit_under_a_tail_with_none_starts_the_count_again(seam):
    """The kept record carries the stored "" (no prompt in the tail) as it
    carries a prompt, so the first prompt typed after the edit starts over."""
    path = _write_transcript(seam, [json.dumps({"type": "assistant", "uuid": "a-1"})])
    extra = {"transcript_path": str(path)}
    _allow(seam.invoke(extra=extra))
    _allow(seam.invoke("TaskUpdate", {"taskId": "101", "subject": "renamed"}, extra=extra))
    seam.land("101", subject="renamed")
    assert (seam.count(), seam.stall()["prompt"]) == (2, "")
    _append(path, _prompt_line("p-1"))
    _allow(seam.invoke(extra=extra))
    assert (seam.count(), seam.stall()["prompt"]) == (1, "p-1")


def test_the_leads_kept_edit_keeps_the_count_under_one_prompt(seam):
    path = _write_transcript(seam, [_prompt_line("p-1")])
    extra = {"transcript_path": str(path)}
    _allow(seam.invoke(extra=extra))
    _allow(seam.invoke("TaskUpdate", {"taskId": "101", "subject": "renamed"}, extra=extra))
    seam.land("101", subject="renamed")
    _terminal(seam.invoke(extra=extra))
    assert (seam.count(), seam.stall()["prompt"]) == (3, "p-1")


def test_a_new_prompt_clears_the_denials_the_batch_rule_reads(seam):
    """After a new prompt, the batch rule starts over too: calls of one
    message after the third are denied with the turn going on."""
    first = _ids("a", 5)
    second = _ids("b", 8)
    lines = [_prompt_line("p-1")]
    for tool_use_id in first:
        lines.append(json.dumps({"type": "assistant", "message": {"id": "msg_A", "content": [
            {"type": "tool_use", "id": tool_use_id, "name": "TaskCreate", "input": {}}]}}))
    path = _write_transcript(seam, lines)
    for tool_use_id in first[:3]:
        seam.invoke(extra={"tool_use_id": tool_use_id, "transcript_path": str(path)})
    _append(path, _prompt_line("p-2"))
    for tool_use_id in second:
        _append(path, json.dumps({"type": "assistant", "message": {"id": "msg_B", "content": [
            {"type": "tool_use", "id": tool_use_id, "name": "TaskCreate", "input": {}}]}}))
    shapes = [
        _shape(seam.invoke(extra={"tool_use_id": tool_use_id, "transcript_path": str(path)}))
        for tool_use_id in second
    ]
    assert shapes == ["allow", "allow"] + ["deny"] * 6


def _wrapper(seam: Seam, path: Path, tool_name: str = "REPL"):
    return seam.invoke(tool_name, {"code": "x"}, extra={"transcript_path": str(path)})


@pytest.mark.parametrize("line", [_prompt_line("p-2"), _queued_line("q-1")], ids=["typed", "queued"])
def test_a_wrapper_call_after_a_new_prompt_is_not_told_the_stop(seam, line):
    """A new prompt starts the count again on the next counted call, so the
    wrapper call before it is not told that the stop is in force: the
    wrapper tally decides, as with no stop."""
    path = _write_transcript(seam, [_prompt_line("p-1")])
    assert _calls(seam, path, 5) == FIVE
    assert _context(_wrapper(seam, path)).startswith(WRAPPER_STOPPED_PREFIX)
    _append(path, line)
    _allow(_wrapper(seam, path))
    _allow(_wrapper(seam, path, "Poll"))
    assert _context(_wrapper(seam, path)).startswith(WRAPPER_UNDECIDED_PREFIX)
    assert _calls(seam, path, 1) == ["allow"]


@pytest.mark.parametrize("line", [_prompt_line("p-1"), _queued_line("q-1")], ids=["typed", "queued"])
def test_a_wrapper_call_after_a_prompt_first_seen_under_a_stop_is_not_told_the_stop(seam, line):
    """The stop recorded "" (no prompt in the end read), so the first prompt
    seen after it is new: the wrapper call is not told the stop."""
    path = _write_transcript(seam, [json.dumps({"type": "assistant", "uuid": "a-1"})])
    assert _calls(seam, path, 5) == FIVE
    assert seam.stall()["prompt"] == ""
    assert _context(_wrapper(seam, path)).startswith(WRAPPER_STOPPED_PREFIX)
    _append(path, line)
    _allow(_wrapper(seam, path))
    assert _calls(seam, path, 1) == ["allow"]


def test_a_wrapper_call_under_the_same_prompt_is_told_the_stop(seam):
    path = _write_transcript(seam, [_prompt_line("p-1")])
    assert _calls(seam, path, 5) == FIVE
    assert _context(_wrapper(seam, path)).startswith(WRAPPER_STOPPED_PREFIX)
    _append(path, json.dumps({"type": "assistant", "uuid": "a-1"}))
    assert _context(_wrapper(seam, path)) == _reminder(1, 2, 3, 4, 5, stopped=True)
    assert _context(seam.invoke("Poll", {})) == _reminder(1, 2, 3, 4, 5, stopped=True)
    assert _calls(seam, path, 1) == ["end"]


_TRANSCRIPT_FIXTURE = Path(__file__).parent / "fixtures" / "acceptance_stall_transcript.jsonl"


def test_the_transcript_reader_reads_the_real_line_shapes(tmp_path):
    """An anonymised excerpt with the field names and nesting of a Claude Code
    session transcript: a typed prompt, an assistant tool_use, its
    tool_result, a prompt queued while the turn ran, and a second tool_use."""
    import acceptance_stall_gate as gate

    full = {"transcript_path": str(_TRANSCRIPT_FIXTURE)}
    assert gate.user_prompt(full) == "queued-uuid-1"
    head = tmp_path / "head.jsonl"
    head.write_text(
        "".join(_TRANSCRIPT_FIXTURE.read_text(encoding="utf-8").splitlines(True)[:3]),
        encoding="utf-8",
    )
    assert gate.user_prompt({"transcript_path": str(head)}) == "prompt-uuid-1"
    for tool_use_id, message in (
        ("toolu_PLACEHOLDER0001", "msg_placeholder_1"),
        ("toolu_PLACEHOLDER0002", "msg_placeholder_2"),
    ):
        assert gate.assistant_message(dict(full, tool_use_id=tool_use_id)) == message
    assert gate.assistant_message(dict(full, tool_use_id="toolu_PLACEHOLDER0009")) is None


def test_assistant_message_is_read_only_from_a_regular_file(seam):
    import acceptance_stall_gate as gate

    tool_use_id = _ids("a", 1)[0]
    path = _transcript(seam, [("msg_A", [tool_use_id])])
    assert gate.assistant_message(
        {"tool_use_id": tool_use_id, "transcript_path": str(path)}
    ) == "msg_A"
    # A later assistant line of another message that only quotes the id.
    with path.open("a", encoding="utf-8") as transcript:
        transcript.write(json.dumps({"type": "assistant", "message": {"id": "msg_Q", "content": [
            {"type": "tool_use", "id": "toolu_other0000000000", "input": {"note": tool_use_id}},
        ]}}) + "\n")
    assert gate.assistant_message(
        {"tool_use_id": tool_use_id, "transcript_path": str(path)}
    ) == "msg_A"
    fifo = seam.root / "fifo.jsonl"
    os.mkfifo(fifo)
    started = time.monotonic()
    assert gate.assistant_message(
        {"tool_use_id": tool_use_id, "transcript_path": str(fifo)}
    ) is None
    assert time.monotonic() - started < 5
    # A line that is not the call's tool_use block, or not an assistant line.
    path.write_text(
        json.dumps({"type": "user", "message": {"id": "msg_U", "content": [
            {"type": "tool_use", "id": tool_use_id}]}}) + "\n"
        + "{not json " + f'"id":"{tool_use_id}"' + "\n",
        encoding="utf-8",
    )
    assert gate.assistant_message(
        {"tool_use_id": tool_use_id, "transcript_path": str(path)}
    ) is None


# --- HALT bookkeeping with a full ledger -----------------------------------------


def test_full_ledger_keeps_halt_bookkeeping_free_up_to_its_own_bound(seam):
    _fill_ledger(seam, 256)
    stopped = seam.stall()
    _allow(seam.invoke("TaskCreate", _HALT_TASK))
    assert seam.stall() == stopped
    for number in range(1, 8):
        _allow(seam.invoke("TaskCreate", dict(_HALT_TASK, subject=f"[HALT]: {number}")))
    # The ninth signal task is past the bound of eight per pending set.
    _terminal(seam.invoke("TaskCreate", dict(_HALT_TASK, subject="[HALT]: 9")))
    assert seam.count() == 4


@pytest.mark.parametrize("held, free", [(23, True), (24, False)])
def test_full_ledger_bounds_all_halt_bookkeeping_together(seam, held, free):
    """24 signal keys past a full ledger, all kinds together."""
    _fill_ledger(seam, 256)
    state = json.loads(seam.state_path.read_text(encoding="utf-8"))
    state[LEAD_TYPE]["acceptance_ledger"]["keys"] += [
        ["signal-edge", str(number), "1", 0] for number in range(held)
    ]
    seam.write_state(state)
    proc = seam.invoke("TaskCreate", _HALT_TASK)
    if free:
        _allow(proc)
    else:
        _terminal(proc)


def test_edit_of_a_teachback_in_the_middle_of_the_set_is_predicted(seam):
    import acceptance_stall_gate as gate

    snapshot = gate.take_snapshot(TEAM, tasks_base_dir=str(seam.config / "tasks"))
    pending = gate._pending_among(snapshot.tasks.values(), TEAM)
    edit = {"metadata": {"teachback_submit": _submission("changed")}}
    predicted = gate.edited_signature(dict(edit, taskId="103"), snapshot, pending, TEAM)
    seam.land("103", **edit)
    assert predicted == seam.pending_signature()


def test_denied_edit_marks_nothing_even_when_its_change_lands_otherwise(seam):
    """Under the stop an edit is denied and did not run; if the same change
    then reaches the store some other way, it is not the lead's, and the
    stop is cleared."""
    _allow(seam.invoke())
    _allow(seam.invoke())
    assert _denied(seam.invoke("TaskUpdate", {"taskId": "101", "subject": "renamed"}))
    assert "edited" not in seam.stall()
    seam.land("101", subject="renamed")
    assert _counted_from(seam) == 1


def test_refused_decision_spends_an_attempt_and_the_fourth_is_counted(seam):
    """A decision another hook refuses never lands, so the task's file does
    not change: each refusal spends one of its three free attempts and the
    fourth is a counted call, so a decision refused every time cannot stay
    free for ever."""
    accept = seam.accept_input("101")
    for _ in range(3):
        _allow(seam.invoke("TaskUpdate", accept))  # refused elsewhere; nothing lands
        assert seam.count() == 0
    proc = seam.invoke("TaskUpdate", accept)
    assert seam.count() == 1
    assert "this accept of Task #101 was counted" in _context(proc)
