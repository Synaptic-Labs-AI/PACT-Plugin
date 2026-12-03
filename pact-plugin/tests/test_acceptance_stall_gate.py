"""Real-store contract tests for the lead acceptance-stall PreToolUse hook.

REVERT-CARDINALITY NON-VACUITY: mutating the teammate role exclusion to
``if False`` in an isolated copy produced 1 failed, 15 deselected. The failure was
test_stopped_role_control_precedes_acceptance_and_preserves_state, which caught
the teammate-shaped call writing the previously byte-identical stopped state.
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
TERMINAL_REASON = (
    "PACT acceptance-stall: ended this turn after 3 non-resolution calls "
    "with valid teachbacks awaiting acceptance. The denied call did not run. "
    "Accept or reject each pending teachback and send its paired wake."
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


def _signature(tasks: list[dict]) -> str:
    entries = []
    for task in tasks:
        metadata = task.get("metadata", {})
        submission = metadata["teachback_submit"]
        digest = hashlib.sha256(
            json.dumps(submission, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest()
        entries.append([
            _task_id(task),
            metadata.get("revision_number", 1),
            digest,
        ])
    entries.sort()
    return json.dumps(entries, separators=(",", ":"))


class Seam:
    def __init__(self, root: Path):
        self.root = root
        self.config = root / "config"
        self.project = root / "project"
        self.project.mkdir()
        self.tasks_dir = self.config / "tasks" / TEAM
        self.tasks_dir.mkdir(parents=True)
        members = [
            {
                "name": f"coder-{index}",
                "agentType": "pact-backend-coder",
            }
            for index in range(1, 6)
        ]
        members.append({"name": "secretary", "agentType": "pact-secretary"})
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

    def seed_stopped(self, *, extra: bool = False) -> bytes:
        stall = {
            "version": 1,
            "team": TEAM,
            "signature": _signature(self.pending_gates()),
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

    def frame(
        self,
        tool_name: str,
        tool_input: object,
        *,
        role: str = "lead",
        session_id: str | None = None,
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
        return frame

    def invoke(
        self,
        tool_name: str = "TaskGet",
        tool_input: object = None,
        *,
        role: str = "lead",
        session_id: str | None = None,
    ) -> subprocess.CompletedProcess:
        if tool_input is None:
            tool_input = {"taskId": "101"}
        env = os.environ.copy()
        env.update({
            "HOME": str(self.root),
            "CLAUDE_CONFIG_DIR": str(self.config),
            "CLAUDE_PROJECT_DIR": str(self.project),
        })
        return subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(self.frame(
                tool_name, tool_input, role=role, session_id=session_id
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

    def wake_input(self, owner: str = "coder-1") -> dict:
        task_id = 100 + int(owner.rsplit("-", 1)[1])
        return {"to": owner, "message": f"Task #{task_id} resolution wake"}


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


def _terminal(proc: subprocess.CompletedProcess) -> None:
    assert _output(proc) == {
        "continue": False,
        "stopReason": TERMINAL_REASON,
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": TERMINAL_REASON,
        },
    }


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


def test_is_resolution_admits_only_pending_canonical_decisions():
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
    assert not is_resolution(
        "TaskUpdate", {"taskId": "101", "metadata": {"teachback_rejection": {}}}, pending
    )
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


def test_wake_requires_observed_decision_and_supports_identical_retry(seam):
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
    _allow(seam.invoke("SendMessage", unrelated))
    assert seam.stall()["count"] == 1
    wrong_task = {"to": "coder-1", "message": "Task #102 resolution wake"}
    _allow(seam.invoke("SendMessage", wrong_task))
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


def test_empty_rejection_neither_resolves_nor_suppresses_pending(seam, monkeypatch):
    empty_rejection = {
        "taskId": "101",
        "metadata": {"teachback_rejection": {}},
    }
    _allow(seam.invoke("TaskUpdate", empty_rejection))
    assert seam.stall()["count"] == 1

    gate = seam.pending_gates()[0]
    gate["metadata"]["teachback_rejection"] = {}
    seam.write_task(gate)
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


@pytest.mark.parametrize("decision", ["accept_input", "reject_input"])
def test_failed_resolution_releases_neither_latch_nor_wake(seam, decision):
    seam.seed_stopped()
    before = seam.stall()
    _allow(seam.invoke("TaskUpdate", getattr(seam, decision)("101")))
    assert seam.stall() == before
    _terminal(seam.invoke("SendMessage", seam.wake_input()))
    assert seam.stall() == before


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

    def fail_update(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(
        acceptance_stall_gate.state_file, "locked_update", fail_update
    )
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(json.dumps(seam.frame("TaskGet", {"taskId": "101"}))),
    )
    assert acceptance_stall_gate.main() == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"suppressOutput": True}
    assert "acceptance_stall_gate" in captured.err
    assert str(error) in captured.err
    assert seam.state_path.read_bytes() == before


def test_corrupt_state_fails_open_loudly_without_a_write(seam):
    seam.state_path.parent.mkdir(parents=True)
    seam.state_path.write_text("{not json", encoding="utf-8")
    before = seam.state_path.read_bytes()
    proc = seam.invoke()
    _allow(proc)
    assert "acceptance_stall_gate" in proc.stderr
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
    _allow(proc)
    assert "acceptance_stall_gate" in proc.stderr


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


def test_invalid_stall_shape_fails_open_without_repair(seam):
    seam.write_state({
        LEAD_TYPE: {"acceptance_stall": {"version": 1, "count": "3"}}
    })
    before = seam.state_path.read_bytes()
    proc = seam.invoke()
    _allow(proc)
    assert "acceptance_stall_gate" in proc.stderr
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
