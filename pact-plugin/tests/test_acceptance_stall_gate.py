"""Real-store contract tests for the lead acceptance-stall PreToolUse hook.

The hook runs as a subprocess against real team, task and state files, and
each guard clause in the hook has an arm here that fails when it is removed.

REVERT-CARDINALITY NON-VACUITY: reverting the non-lead agent_type exit in an
isolated copy fails these arms and no others:
test_stopped_role_control_precedes_acceptance_and_preserves_state and the two
in-process arms of test_teammate_and_subagent_frames_are_never_the_lead, which
catch the teammate-shaped call writing the previously byte-identical stopped
state, and the teammate and subagent arms of the shared-import probe.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from shared.pact_context import project_slug

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "acceptance_stall_gate.py"
TEAM = "session-acceptance-stall"
LEAD_SESSION = "aaaaaaaa-0000-4000-8000-000000000101"
LEAD_TYPE = "PACT:pact-orchestrator"
TERMINAL_PREFIX = (
    "PACT acceptance-stall: this call was denied and did not run, and this "
    "turn is ended. 2 non-resolution calls were already allowed while these "
    "valid teachbacks await acceptance, and every further one is denied until "
    "the pending set changes. "
    "Pending: "
)
TERMINAL_SUFFIX = (
    ". Accept or reject each pending teachback and send its paired wake, "
    "or delete the task. Asking the user is allowed. Each pending task's "
    "file may be read once (Read, or the documented cat piped to "
    "jq .metadata.teachback_submit); a repeat is denied. Stopping a "
    "task's owner is allowed but does not clear this stop."
)
ACCOUNT = TERMINAL_PREFIX.split("turn is ended. ")[1]
WRAPPER_STOPPED_PREFIX = (
    "PACT acceptance-stall: this wrapper call is allowed and not counted, "
    "and the stop is in force. " + ACCOUNT
)
WRAPPER_UNDECIDED_PREFIX = (
    "PACT acceptance-stall: this wrapper call is allowed and not counted. "
    "Valid teachbacks await acceptance and the pending set did not change "
    "over the last 2 wrapper calls. Pending: "
)
WRAPPER_UNDECIDED_SUFFIX = TERMINAL_SUFFIX.split(" Asking the user")[0]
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
        tool_name: str = "TaskGet",
        tool_input: object = None,
        *,
        role: str = "lead",
        session_id: str | None = None,
        extra: dict | None = None,
    ) -> subprocess.CompletedProcess:
        if tool_input is None:
            tool_input = {"taskId": "101"}
        env = os.environ.copy()
        env.update({
            "HOME": str(self.root),
            "CLAUDE_CONFIG_DIR": str(self.config),
            "CLAUDE_PROJECT_DIR": str(self.project),
        })
        if not self.export_config:
            del env["CLAUDE_CONFIG_DIR"]
        return subprocess.run(
            [sys.executable, str(HOOK)],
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


def _terminal(proc: subprocess.CompletedProcess, notice: str = "") -> str:
    output = _output(proc)
    reason = output.get("stopReason")
    assert output == {
        "continue": False,
        "stopReason": reason,
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        },
    }
    assert reason.startswith(TERMINAL_PREFIX)
    assert reason.endswith(TERMINAL_SUFFIX + notice)
    return reason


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
    assert advance_stall(third, team=TEAM, signature="s1") == (third, True)
    fresh, terminal = advance_stall(third, team=TEAM, signature="s2")
    assert (fresh["count"], fresh["stopped"], terminal) == (1, False, False)
    unlatched = dict(third, stopped=False)
    repaired, terminal = advance_stall(unlatched, team=TEAM, signature="s1")
    assert (repaired["count"], repaired["stopped"], terminal) == (3, True, True)


def test_is_resolution_admits_only_decisions_on_a_pending_gate():
    from acceptance_stall_gate import PendingTeachback, is_resolution

    pending = [PendingTeachback("101", 1, "hash", "coder")]
    assert is_resolution("TaskUpdate", {"taskId": "101", "status": "completed"}, pending)
    rejection = {
        "reason": "revise",
        "corrections": ["correct the omission"],
        "since": "2026-12-03T00:00:00+00:00",
        "revision_number": 1,
    }
    assert is_resolution(
        "TaskUpdate", {"taskId": "101", "metadata": {"teachback_rejection": rejection}}, pending
    )
    assert is_resolution(
        "TaskUpdate", {"taskId": "101", "metadata": {"teachback_rejection": {}}}, pending
    )
    assert is_resolution("TaskUpdate", {"taskId": 101, "status": "deleted"}, pending)
    second_revision = [PendingTeachback("101", 2, "hash", "coder")]
    assert not is_resolution(
        "TaskUpdate",
        {"taskId": "101", "metadata": {"teachback_rejection": rejection}},
        second_revision,
    )
    assert not is_resolution(
        "TaskUpdate", {"taskId": "101", "metadata": {"teachback_rejection": "no"}}, pending
    )
    assert not is_resolution("TaskUpdate", {"taskId": "101", "status": "pending"}, pending)
    assert not is_resolution(
        "TaskUpdate", {"taskId": "102", "status": "completed"}, pending
    )
    assert not is_resolution("SendMessage", {"to": "coder", "message": "wake"}, pending)
    assert not is_resolution("TaskGet", {"taskId": "101"}, pending)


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


def test_third_non_resolution_call_is_terminal_and_latched(seam):
    _allow(seam.invoke(tool_name="Bash", tool_input={"command": "python3 -c 'print(1)'"}))
    assert seam.stall()["count"] == 1
    _allow(seam.invoke(tool_name="ListAgents", tool_input={}))
    assert seam.stall()["count"] == 2
    before = seam.state_path.read_bytes()
    _terminal(seam.invoke(tool_name="TaskList", tool_input={}))
    stopped = seam.state_path.read_bytes()
    assert seam.stall()["count"] == 3
    assert seam.stall()["stopped"] is True
    assert stopped != before
    _terminal(seam.invoke(tool_name="TaskGet", tool_input={"taskId": "101"}))
    assert seam.state_path.read_bytes() == stopped


def test_unrelated_and_alternating_messages_reach_terminal(seam):
    unrelated = {"to": "coder-1", "message": "unrelated status"}
    _allow(seam.invoke("SendMessage", unrelated))
    assert seam.stall()["count"] == 1
    _allow(seam.invoke("TaskList", {}))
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
    _terminal(seam.invoke("TaskList", {}))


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
    _allow(seam.invoke("TaskUpdate", update))
    assert seam.stall()["count"] == 1

    seam.land("101", metadata={"teachback_rejection": stale})
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(seam.config))
    from acceptance_stall_gate import pending_teachbacks

    assert "101" in [entry.task_id for entry in pending_teachbacks(TEAM, TEAM)]
    _allow(seam.invoke())
    assert seam.stall()["count"] == 2


def test_stopped_role_control_precedes_acceptance_and_preserves_state(seam):
    before = seam.seed_stopped(extra=True)
    _allow(seam.invoke(role="teammate"))
    assert seam.state_path.read_bytes() == before
    _terminal(seam.invoke())
    assert seam.state_path.read_bytes() == before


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
    assert seam.stall() == before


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

    for task_id in ("101", "102", "103", "104"):
        _allow(seam.invoke("TaskUpdate", seam.accept_input(task_id)))
        assert seam.stall() == original
        gate = json.loads((seam.tasks_dir / f"{task_id}.json").read_text())
        gate["status"] = "completed"
        seam.write_task(gate)
        _allow(seam.invoke("SendMessage", seam.wake_input(f"coder-{int(task_id) - 100}")))
        assert seam.stall() == original

        if task_id == "101":
            _allow(seam.invoke())
            assert seam.stall()["count"] == 1
            assert seam.stall()["stopped"] is False
            original = seam.stall()

    _allow(seam.invoke("TaskUpdate", seam.reject_input("105")))
    assert seam.stall() == original
    rejected = json.loads((seam.tasks_dir / "105.json").read_text())
    rejected["metadata"]["teachback_rejection"] = seam.reject_input("105")["metadata"]["teachback_rejection"]
    seam.write_task(rejected)
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-5")))
    assert seam.stall() == original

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
        io.StringIO(json.dumps(seam.frame("TaskGet", {"taskId": "101"}))),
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


def test_corrupt_state_fails_open_loudly_without_a_write(seam):
    seam.state_path.parent.mkdir(parents=True)
    seam.state_path.write_text("{not json", encoding="utf-8")
    before = seam.state_path.read_bytes()
    _fail_open(seam.invoke())
    assert seam.state_path.read_bytes() == before


def test_no_pending_or_plain_consumer_performs_no_state_write(seam):
    for gate in seam.pending_gates():
        gate["status"] = "completed"
        seam.write_task(gate)
    _allow(seam.invoke())
    _allow(seam.invoke(role="plain"))
    assert not seam.state_path.exists()


def test_malformed_stdin_fails_open_loudly(tmp_path):
    env = os.environ.copy()
    env["CLAUDE_CONFIG_DIR"] = str(tmp_path / "config")
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input="{bad",
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    _fail_open(proc)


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


@pytest.mark.parametrize(
    "state",
    [["not", "an", "object"], {LEAD_TYPE: "not an object"}],
    ids=["file-not-object", "agent-section-not-object"],
)
def test_state_the_gate_does_not_own_fails_open_visibly_without_a_write(seam, state):
    seam.write_state(state)
    before = seam.state_path.read_bytes()
    _fail_open(seam.invoke())
    assert seam.state_path.read_bytes() == before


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
            [sys.executable, str(filler_hook)],
            input=json.dumps(frame), capture_output=True, text=True,
            env=env, timeout=30, check=False,
        )
        assert filler.returncode == 2
        assert "FILLER-LOCK" not in filler.stdout
        assert seam.stall()["count"] == expected
    _terminal(seam.invoke("Bash", {"command": "true"}))
    filler = subprocess.run(
        [sys.executable, str(filler_hook)],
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
    reason = _terminal(seam.invoke())
    named = ", ".join(f"Task #{100 + n} (coder-{n})" for n in range(1, 6))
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


UNCOUNTED = ["AskUserQuestion", "ToolSearch"]
WRAPPERS = ["REPL", "Poll"]


def test_uncounted_tools_are_the_escalation_loading_and_wrapper_tools():
    import acceptance_stall_gate

    assert acceptance_stall_gate._UNCOUNTED_TOOLS == frozenset(UNCOUNTED)
    assert acceptance_stall_gate._WRAPPER_TOOLS == frozenset(WRAPPERS)


@pytest.mark.parametrize("role", ["lead", "plain"])
@pytest.mark.parametrize("tool_name", UNCOUNTED)
def test_escalation_and_tool_loading_are_never_counted_or_denied(
    seam, tool_name, role
):
    for _ in range(4):
        _allow(seam.invoke(tool_name, {"query": "anything"}, role=role))
    assert not seam.state_path.exists()
    before = seam.seed_stopped()
    for _ in range(4):
        _allow(seam.invoke(tool_name, {"query": "anything"}, role=role))
    assert seam.state_path.read_bytes() == before
    _terminal(seam.invoke("TaskList", {}))  # the stop itself is still in force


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
    calls do; each later one is allowed with the pending gates named."""
    for _ in range(2):
        _allow(seam.invoke(tool_name, {"code": "anything"}, role=role))
    settled = seam.state_path.read_bytes()
    assert "acceptance_stall" not in _wrapper_section(seam, role)
    for _ in range(4):
        text = _context(seam.invoke(tool_name, {"code": "anything"}, role=role))
        assert text == (
            WRAPPER_UNDECIDED_PREFIX + _named(1, 2, 3, 4, 5) + WRAPPER_UNDECIDED_SUFFIX
        )
    assert seam.state_path.read_bytes() == settled  # the notice writes nothing
    # The wrapper tally never feeds the stop: two counted calls are still free.
    for _ in range(2):
        _allow(seam.invoke("TaskList", {}, role=role))
    _terminal(seam.invoke("TaskList", {}, role=role))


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
    force; the call leaves the state byte-identical."""
    _allow(seam.invoke(tool_name, {"code": "anything"}, role=role))
    for _ in range(2):
        _allow(seam.invoke("TaskList", {}, role=role))
    reason = _terminal(seam.invoke("TaskList", {}, role=role))
    stopped = seam.state_path.read_bytes()
    for _ in range(4):
        text = _context(seam.invoke(tool_name, {"code": "anything"}, role=role))
        assert text == WRAPPER_STOPPED_PREFIX + _named(1, 2, 3, 4, 5) + TERMINAL_SUFFIX
        assert text.split("stop is in force. ")[1] == reason.split("turn is ended. ")[1]
    assert seam.state_path.read_bytes() == stopped
    _terminal(seam.invoke("TaskList", {}, role=role))  # the stop is still in force
    # A stop for another pending set is not in force for this one.
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101"), role=role))
    seam.land("101", status="completed")
    _allow(seam.invoke(tool_name, {"code": "anything"}, role=role))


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
    _terminal(seam.invoke("TaskList", {}))


def test_stop_text_matches_behaviour_on_the_trip_and_on_later_calls(seam):
    """Each factual claim in the stop text, beside what the hook does: on the
    call that trips the stop, on a later call of that turn, and on the first
    call of a later turn. The hook keeps no turn state, so the last two are
    the same input to it; both are made."""
    import re as regex

    allowed = 0
    while "continue" not in (output := _output(seam.invoke("TaskList", {}))):
        assert output == {"suppressOutput": True}
        allowed += 1
    tripping = output["stopReason"]
    stopped = seam.state_path.read_bytes()
    later_same_turn = _terminal(seam.invoke("Bash", {"command": "true"}))
    next_turn = _terminal(seam.invoke("TaskGet", {"taskId": "102"}))
    assert tripping == later_same_turn == next_turn
    assert seam.state_path.read_bytes() == stopped  # nothing further is counted

    # "this call was denied ..., and this turn is ended" is the output shape
    # _terminal asserts. "N non-resolution calls were already allowed":
    claimed = regex.search(r"(\d+) non-resolution calls were already allowed", tripping)
    assert int(claimed.group(1)) == allowed
    assert "3 non-resolution calls" not in tripping
    # "Asking the user is allowed."
    assert "Asking the user is allowed." in tripping
    _allow(seam.invoke("AskUserQuestion", {"questions": []}))
    # "... may be read once (Read, or the documented cat ...); a repeat is denied."
    assert "may be read once" in tripping and "a repeat is denied" in tripping
    path = str(seam.tasks_dir / "101.json")
    _allow(seam.invoke("Read", {"file_path": path}))
    _terminal(seam.invoke("Read", {"file_path": path}))
    _terminal(seam.invoke("Bash", _cat(path)))
    _allow(seam.invoke("Bash", _cat(str(seam.tasks_dir / "102.json"))))
    # "Stopping a task's owner is allowed but does not clear this stop."
    _allow(seam.invoke("TaskStop", {"task_id": "coder-1"}))
    assert _terminal(seam.invoke()) == tripping
    # "Accept or reject ... and send its paired wake, or delete the task", and
    # "every further one is denied until the pending set changes".
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-1")))
    assert _terminal(seam.invoke()) == tripping  # the store does not show it yet
    seam.land("101", status="completed")
    _allow(seam.invoke())  # the pending set changed
    _allow(seam.invoke("TaskUpdate", seam.reject_input("102")))
    _allow(seam.invoke("TaskUpdate", seam.delete_input("103")))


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
    told = seam.state_path.read_bytes()
    _terminal(seam.invoke("SendMessage", near_miss))
    assert seam.state_path.read_bytes() == told
    assert "message_sha256" not in seam.section()["acceptance_wakes"]["101"]
    _allow(seam.invoke("SendMessage", seam.wake_input("coder-1")))  # still free


def test_notice_is_per_decision_not_per_owner(seam):
    """A later decision for the same owner, or the same decision made again,
    is a new exchange and is told once more; an old one is not repeated."""
    seam.add_gate(6)
    seam.land("106", owner="coder-1")
    unrelated = {"to": "coder-1", "message": "unrelated status"}
    _allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    _noticed(seam.invoke("SendMessage", unrelated), _notice("coder-1", "101"))
    _allow(seam.invoke("TaskUpdate", seam.accept_input("106")))
    _noticed(seam.invoke("SendMessage", unrelated), _notice("coder-1", "106"))
    _terminal(seam.invoke("SendMessage", unrelated))
    _allow(seam.invoke("TaskUpdate", seam.accept_input("106")))
    _terminal(seam.invoke("SendMessage", unrelated), " " + _notice("coder-1", "106"))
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
    ],
    ids=["shutdown-request", "task-stop", "task-stop-by-shell-id",
         "task-stop-by-team-agent-id", "task-stop-by-in-process-agent-id",
         "shutdown-request-by-team-agent-id"],
)
def test_stopping_a_pending_owner_is_allowed_while_stopped(seam, tool_name, tool_input):
    before = seam.seed_stopped()
    _allow(seam.invoke(tool_name, tool_input))
    assert seam.state_path.read_bytes() == before


@pytest.mark.parametrize(
    "tool_name, tool_input",
    [
        ("SendMessage", {"to": "secretary", "message": {"type": "shutdown_request"}}),
        ("SendMessage", {"to": "coder-1", "message": {"type": "plan_approval_response"}}),
        ("TaskStop", {"task_id": "b1234567"}),
        ("TaskStop", {"task_id": f"secretary@{TEAM}"}),
        ("TaskStop", {"task_id": "coder-1@another-team"}),
        ("TaskStop", {"task_id": "acoder-1-0123456789abcdefX"}),
        ("TaskStop", {"task_id": "asecretary-0123456789abcdef"}),
    ],
    ids=["shutdown-of-non-owner", "other-structured-message", "stop-of-non-owner",
         "team-agent-id-of-non-owner", "agent-id-in-another-team",
         "malformed-in-process-agent-id", "in-process-agent-id-of-non-owner"],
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
    assert "acceptance_stall" not in json.loads(seam.state_path.read_text())[LEAD_TYPE]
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
    before = seam.seed_stopped()
    stopped = seam.stall()
    for task_id in ("101", "102", "103", "104"):
        _allow(seam.invoke("TaskUpdate", seam.accept_input(task_id)))
        seam.land(task_id, status="completed")
    for number in (1, 2, 3, 4):
        _allow(seam.invoke("SendMessage", seam.wake_input(f"coder-{number}")))
        assert seam.stall() == stopped
    assert seam.state_path.read_bytes() != before  # the wakes were recorded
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
    state = json.loads(seam.state_path.read_text(encoding="utf-8"))
    assert "acceptance_stall" not in state[LEAD_TYPE]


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
    assert "acceptance_stall" not in json.loads(seam.state_path.read_text())[LEAD_TYPE]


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


def test_local_lead_spellings_match_the_shared_set():
    import acceptance_stall_gate
    from shared.pact_context import LEAD_AGENT_TYPES

    assert acceptance_stall_gate._LEAD_AGENT_TYPES == LEAD_AGENT_TYPES


_IMPORT_PROBE = """
import io, runpy, sys
sys.stdin = io.StringIO(sys.argv[2])
try:
    runpy.run_path(sys.argv[1], run_name="__main__")
except SystemExit:
    pass
print("shared" in sys.modules, file=sys.stderr)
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
    kwargs = {"tool_name": "TaskGet", "tool_input": {"taskId": "101"}, **frame_kwargs}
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
        [sys.executable, "-c", _IMPORT_PROBE, str(HOOK), json.dumps(frame)],
        capture_output=True, text=True, env=env, timeout=30, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"suppressOutput": True}
    assert proc.stderr.strip().splitlines()[-1] == loads_shared


# --- one arm per guard clause -------------------------------------------------


def test_only_a_task_update_can_resolve():
    from acceptance_stall_gate import PendingTeachback, is_resolution

    pending = [PendingTeachback("101", 1, "hash", "coder")]
    completed = {"taskId": "101", "status": "completed"}
    assert is_resolution("TaskUpdate", completed, pending)
    assert not is_resolution("TaskGet", completed, pending)
    assert not is_resolution("TaskCreate", completed, pending)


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
    }
    assert terminal is False


def test_wake_credits_are_capped_and_drop_the_oldest(seam):
    credit = {"team": TEAM, "owner": "coder-9", "revision": 1, "decision": "accepted"}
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
    assert "acceptance_stall" not in seam.section()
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
    assert "acceptance_stall" not in seam.section()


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


def test_session_id_that_cannot_be_a_file_name_fails_open_visibly(seam):
    """The frame names its own team, so the store resolves without a context."""
    named = {"team_name": TEAM, "teammate_name": "coder-1"}
    _fail_open(seam.invoke(session_id="lead.session", extra=named))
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


# --- one uncounted read of each pending teachback's own task file -------------


def _cat(path: str, jq: str = ".metadata.teachback_submit") -> dict:
    return {"command": f'cat "{path}" | jq {jq}'}


def test_one_read_of_each_pending_task_file_is_allowed_while_stopped(seam):
    seam.seed_stopped()
    before = seam.stall()
    own = str(seam.tasks_dir / "101.json")
    _allow(seam.invoke("Read", {"file_path": own}))
    assert seam.stall() == before
    _terminal(seam.invoke("Read", {"file_path": own}))
    _allow(seam.invoke("Read", {"file_path": str(seam.tasks_dir / "102.json")}))
    documented = "${CLAUDE_CONFIG_DIR:-$HOME/.claude}" + f"/tasks/{TEAM}/103.json"
    _allow(seam.invoke("Bash", _cat(documented)))
    _terminal(seam.invoke("Bash", _cat(documented)))
    _allow(seam.invoke(
        "Bash", _cat(str(seam.tasks_dir / "104.json"), "'.metadata.teachback_submit'")
    ))
    assert seam.stall() == before
    _terminal(seam.invoke())


def test_free_read_is_not_counted_before_the_stop(seam):
    _allow(seam.invoke("Read", {"file_path": str(seam.tasks_dir / "101.json")}))
    assert "acceptance_stall" not in seam.section()
    _allow(seam.invoke("Read", {"file_path": str(seam.tasks_dir / "101.json")}))
    assert seam.stall()["count"] == 1


def test_resubmitted_teachback_can_be_read_once_more(seam):
    own = {"file_path": str(seam.tasks_dir / "101.json")}
    _allow(seam.invoke("Read", own))
    gate = seam.pending_gates()[0]
    gate["metadata"]["teachback_submit"] = _submission("revised")
    seam.write_task(gate)
    _allow(seam.invoke("Read", own))
    assert "acceptance_stall" not in seam.section()
    assert len(seam.section()["acceptance_reads"]) == 1


@pytest.mark.parametrize(
    "tool_name, tool_input",
    [
        ("Read", {"file_path": "TASKS/201.json"}),
        ("Read", {"file_path": "TASKS/../config.json"}),
        ("Read", {"file_path": 5}),
        ("Grep", {"path": "TASKS/101.json", "pattern": "x"}),
        ("Bash", {"command": 'cat "TASKS/101.json"'}),
        ("Bash", {"command": 'cat "TASKS/101.json" | jq .metadata'}),
        ("Bash", {"command": 'cat "TASKS/101.json" | jq .metadata.teachback_submit; true'}),
        ("Bash", {"command": 'cat "TASKS/101.json" "TASKS/102.json" | jq .metadata.teachback_submit'}),
        ("Bash", {"command": 'cat TASKS/101.json | jq .metadata.teachback_submit'}),
        ("Bash", {"command": 'cat "$(true)TASKS/101.json" | jq .metadata.teachback_submit'}),
    ],
    ids=[
        "work-task", "other-file", "path-not-a-string", "another-tool",
        "cat-alone", "another-filter", "trailing-command", "two-files",
        "unquoted", "substitution",
    ],
)
def test_reads_that_are_not_the_bound_teachback_read_stay_contained(
    seam, tool_name, tool_input
):
    seam.seed_stopped()
    tool_input = {
        key: value.replace("TASKS", str(seam.tasks_dir))
        if isinstance(value, str) else value
        for key, value in tool_input.items()
    }
    _terminal(seam.invoke(tool_name, tool_input))


def test_owner_stop_text_and_behaviour_agree(seam):
    """The stop text says an owner stop does not clear the stop; it does not."""
    seam.seed_stopped()
    shutdown = {"to": "coder-1", "message": {"type": "shutdown_request"}}
    _allow(seam.invoke("SendMessage", shutdown))
    reason = _terminal(seam.invoke())
    assert "owner is allowed but does not clear this stop" in reason
    assert "or stop its owner" not in reason


def test_message_retires_only_the_credits_of_its_own_team(seam):
    """One session can hold sent-wake credits for the same owner name on two
    teams; a message on this team leaves the other team's credit alone."""
    sent = {
        "owner": "coder-1", "revision": 1, "decision": "accepted",
        "message_sha256": "a" * 64,
    }
    seam.write_state({LEAD_TYPE: {"acceptance_wakes": {
        "101": dict(sent, team=TEAM),
        "901": dict(sent, team="another-team"),
    }}})
    _allow(seam.invoke("SendMessage", {"to": "coder-1", "message": "status"}))
    assert list(seam.section()["acceptance_wakes"]) == ["901"]


def test_one_read_is_bound_on_the_default_config_root(tmp_path):
    """With CLAUDE_CONFIG_DIR unset the store is under ~/.claude: the documented
    shell spelling and the resolved path are both the bound read."""
    world = Seam(tmp_path, config_name=".claude", export_config=False)
    for number in (1, 2):
        world.add_gate(number)
    world.seed_stopped()
    documented = "${CLAUDE_CONFIG_DIR:-$HOME/.claude}" + f"/tasks/{TEAM}/101.json"
    _allow(world.invoke("Bash", _cat(documented)))
    _terminal(world.invoke("Bash", _cat(documented)))
    _allow(world.invoke("Bash", _cat(str(world.tasks_dir / "102.json"))))
    _terminal(world.invoke("Bash", _cat(str(world.tasks_dir / "102.json"))))
