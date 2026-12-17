"""
Location: pact-plugin/tests/test_handoff_deferral_no_context.py
Summary: The no-context deferral of both agent_handoff emit paths.

b1 (agent_handoff_emitter.py) runs as a REAL child process against a seeded
home with NO session context file: nothing is patched in the child. b2
(task_lifecycle_gate._emit_lead_side_agent_handoff) runs in-process with the
context module unset, which is the state its no-context path sees; neither
get_journal_path nor the resolver is patched.
"""

import json
import subprocess
from pathlib import Path

import pytest

from fixtures.role_frames import recorded_fields_taskcompleted_teammate_inprocess_turn_end
from helpers import CHILD_PYTHON

HOOKS_DIR = Path(__file__).resolve().parents[1] / "hooks"
EMITTER = HOOKS_DIR / "agent_handoff_emitter.py"

TEAM = "session-deferral"
SID = "eeeeeeee-4444-5555-6666-777777777777"
SLUG = "deferral-project"
HANDOFF = {"produced": "p", "decisions": "d", "reasoning_chain": "r",
           "uncertainty": "u", "integration": "i", "open_questions": "q"}
PREFIX = "PACT handoff emit deferred: reason=session_context_missing"


def _home(tmp_path: Path) -> Path:
    """A home with the team's store holding task 7 and NO context file."""
    home = tmp_path / "home"
    store = home / ".claude" / "tasks" / TEAM
    store.mkdir(parents=True)
    (store / "7.json").write_text(json.dumps({
        "id": "7", "owner": "architect", "subject": "deferral subject",
        "status": "completed", "metadata": {"handoff": HANDOFF},
    }), encoding="utf-8")
    return home


def _session_dir(home: Path) -> Path:
    return home / ".claude" / "pact-sessions" / SLUG / SID


def _persist_context(home: Path) -> None:
    session_dir = _session_dir(home)
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "pact-session-context.json").write_text(json.dumps({
        "team_name": TEAM, "session_id": SID, "project_dir": f"/tmp/{SLUG}",
        "plugin_root": "", "started_at": "2026-01-01T00:00:00Z",
    }), encoding="utf-8")
    (home / ".claude" / "teams" / TEAM).mkdir(parents=True, exist_ok=True)


def _run(home: Path, **frame):
    payload = {
        "hook_event_name": "TaskCompleted", "session_id": SID,
        "task_id": "7", "task_subject": "deferral subject",
        "cwd": "/w", **frame,
    }
    return subprocess.run(
        [CHILD_PYTHON, str(EMITTER)],
        input=json.dumps(payload),
        capture_output=True, text=True, timeout=30, cwd=str(home),
        env={"HOME": str(home), "CLAUDE_PROJECT_DIR": f"/tmp/{SLUG}",
             "PYTHONDONTWRITEBYTECODE": "1"},
    )


def _failures(home: Path) -> list[dict]:
    log = home / ".claude" / "pact-sessions" / "_session_init_failures.log"
    if not log.exists():
        return []
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x]


def _handoff_rows(home: Path) -> list[dict]:
    journal = _session_dir(home) / "session-journal.jsonl"
    if not journal.exists():
        return []
    rows = (json.loads(x) for x in journal.read_text(encoding="utf-8").splitlines() if x)
    return [r for r in rows if r.get("type") == "agent_handoff"]


def _markers(home: Path) -> list[Path]:
    return list((home / ".claude" / "teams").rglob(".agent_handoff_emitted/*"))


def _assert_deferred(result, home: Path, frame: str) -> None:
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"suppressOutput": True}
    assert result.stderr.splitlines() == [
        f"{PREFIX} frame={frame} source=agent_handoff_emitter task_id=7"
    ]
    assert _handoff_rows(home) == []
    assert _markers(home) == []


def _assert_silent_deferral(result, home: Path) -> None:
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"suppressOutput": True}
    assert result.stderr == ""
    assert _handoff_rows(home) == [] and _markers(home) == []


def test_lead_frame_defers_silently(tmp_path):
    """An is_lead frame (a lead started with --agent) prints nothing from the
    emitter and writes no failure-log entry: the lead-side emit reports that
    completion. Control: the same home and task in a teammate frame prints."""
    home = _home(tmp_path)
    _assert_silent_deferral(_run(home, agent_type="PACT:pact-orchestrator"), home)
    assert _failures(home) == []
    _assert_deferred(_run(home, agent_type="pact-architect"), home, "teammate")


def test_lead_without_agent_type_found_by_team_config_is_lead(tmp_path):
    """frame=lead from the team-config scan alone (a lead launched without
    --agent: no agent_type) prints the line but writes no failure-log entry:
    only an agent_type lead spelling writes one."""
    home = _home(tmp_path)
    team = home / ".claude" / "teams" / TEAM
    team.mkdir(parents=True)
    (team / "config.json").write_text(json.dumps({"leadSessionId": SID}), encoding="utf-8")
    result = _run(home, teammate_name="architect")
    _assert_deferred(result, home, "lead")
    assert _failures(home) == []


def test_in_process_teammate_frame_prints_as_teammate(tmp_path):
    """The recorded in-process teammate TaskCompleted (role_frames): agent_id,
    the member name as agent_type, and a session_id that is the team's
    leadSessionId. Its agent_type makes it frame=teammate, not lead. With no
    context this fire is the only report of a teammate self-completion: the
    lead-side emit is silent outside an is_lead frame. No failure-log entry."""
    home = _home(tmp_path)
    team = home / ".claude" / "teams" / TEAM
    team.mkdir(parents=True)
    (team / "config.json").write_text(json.dumps({"leadSessionId": SID}), encoding="utf-8")
    frame = recorded_fields_taskcompleted_teammate_inprocess_turn_end()
    frame.pop("_meta")
    frame.update(session_id=SID, team_name=TEAM, task_id="7",
                 task_subject="deferral subject", cwd="/w")
    result = _run(home, **frame)
    _assert_deferred(result, home, "teammate")
    assert _failures(home) == []


def test_frame_that_cannot_be_a_pact_session_prints_nothing(tmp_path):
    """A plain session's TaskCompleted (the captured lead shape minus a lead
    agent_type: no agent_type, no teammate_name) whose session leads no team
    classifies unknown and stays silent."""
    home = _home(tmp_path)
    result = _run(home)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"suppressOutput": True}
    assert result.stderr == ""
    assert _failures(home) == []
    assert _handoff_rows(home) == [] and _markers(home) == []


def test_teammate_frame_defers_with_stderr_only(tmp_path):
    home = _home(tmp_path)
    result = _run(home, teammate_name="architect")
    _assert_deferred(result, home, "teammate")
    assert _failures(home) == []


def test_separate_process_teammate_frame_defers_with_stderr_only(tmp_path):
    """The separate-process (tmux) teammate shape: its own agent_type and
    teammate_name, and its own session_id, which is no team's
    leadSessionId. No context: one line with frame=teammate, no entry."""
    home = _home(tmp_path)
    team = home / ".claude" / "teams" / TEAM
    team.mkdir(parents=True)
    (team / "config.json").write_text(json.dumps(
        {"leadSessionId": "ffffffff-0000-0000-0000-000000000000"}), encoding="utf-8")
    result = _run(home, agent_type="pact-architect", teammate_name="architect")
    _assert_deferred(result, home, "teammate")
    assert _failures(home) == []


def test_redispatch_after_the_context_persists_emits_exactly_once(tmp_path):
    home = _home(tmp_path)
    _assert_silent_deferral(_run(home, agent_type="PACT:pact-orchestrator"), home)
    _persist_context(home)
    for _ in range(2):
        result = _run(home, agent_type="PACT:pact-orchestrator")
        assert result.returncode == 0, result.stderr
        assert PREFIX not in result.stderr
    assert [r.get("task_id") for r in _handoff_rows(home)] == ["7"]


LEAD_FRAME = {"agent_type": "PACT:pact-orchestrator", "cwd": "/w", "session_id": SID}


def test_lead_side_twin_defers_with_the_same_token(capsys):
    """b2 with the context module unset: one stderr line with
    source=task_lifecycle_gate, frame=lead, and one failure-log entry."""
    from shared.failure_log import read_failures
    from task_lifecycle_gate import _emit_lead_side_agent_handoff

    _emit_lead_side_agent_handoff(TEAM, "7", "architect", "deferral subject",
                                  {"handoff": HANDOFF}, input_data=LEAD_FRAME)
    assert capsys.readouterr().err.splitlines() == [
        f"{PREFIX} frame=lead source=task_lifecycle_gate task_id=7"
    ]
    assert [(e["classification"], e["source"], e["cwd"]) for e in read_failures()] == [
        ("handoff_emit_deferred", None, "/w")
    ]
    assert "source=task_lifecycle_gate" in read_failures()[0]["error"]


INELIGIBLE_B2 = {
    "no_owner": ("", "deferral subject", {"handoff": HANDOFF}),
    "teachback": ("architect", "architect: TEACHBACK for x", {"handoff": HANDOFF}),
    "signal": ("architect", "deferral subject",
               {"handoff": HANDOFF, "type": "blocker"}),
    "no_handoff": ("architect", "deferral subject", {}),
}


@pytest.mark.parametrize("case", sorted(INELIGIBLE_B2))
def test_lead_side_twin_ineligible_completion_does_not_defer(capsys, case):
    """b2 checks eligibility BEFORE the no-context deferral: a completion
    that could never write a row prints no line and logs nothing."""
    from shared.failure_log import read_failures
    from task_lifecycle_gate import _emit_lead_side_agent_handoff

    owner, subject, metadata = INELIGIBLE_B2[case]
    _emit_lead_side_agent_handoff(TEAM, "7", owner, subject, metadata,
                                  input_data=LEAD_FRAME)
    assert capsys.readouterr().err == ""
    assert read_failures() == []


@pytest.mark.parametrize("frame", [
    {"agent_type": "preparer", "cwd": "/w", "session_id": SID},  # in-process teammate
    {"cwd": "/w", "session_id": SID},                            # no agent_type
    None,                                                        # no frame passed
])
def test_lead_side_twin_non_lead_frame_without_journal_is_silent(capsys, frame):
    """An eligible completion with no journal in a frame that is not is_lead
    (for example a context naming a team but no project_dir, which passes the
    canonical-frame gate) prints nothing and logs nothing. The dict frames
    carry a session_id so the is_lead check, not the session_id guard, is
    what keeps them silent."""
    from shared.failure_log import read_failures
    from task_lifecycle_gate import _emit_lead_side_agent_handoff

    _emit_lead_side_agent_handoff(TEAM, "7", "architect", "deferral subject",
                                  {"handoff": HANDOFF}, input_data=frame)
    assert capsys.readouterr().err == ""
    assert read_failures() == []


GATE = HOOKS_DIR / "task_lifecycle_gate.py"


def test_lead_side_twin_keeps_a_response_task_with_metadata_on_a_store_miss(tmp_path):
    """b2 as a real gate process, no context, a lead started with --agent: the
    TaskUpdate response carries the whole task (owner, dict metadata with a
    HANDOFF) and neither the team store nor the session store holds 7.json.
    The gate keeps the response task, so it defers with one line and one
    entry; a store read in its place would find nothing and stay silent."""
    home = tmp_path / "home"
    team = home / ".claude" / "teams" / TEAM
    team.mkdir(parents=True)
    (team / "config.json").write_text(json.dumps({"leadSessionId": SID}), encoding="utf-8")
    payload = {
        **LEAD_FRAME, "hook_event_name": "PostToolUse", "tool_name": "TaskUpdate",
        "tool_input": {"taskId": "7", "status": "completed"},
        "tool_response": {"task": {
            "id": "7", "owner": "architect", "subject": "deferral subject",
            "status": "completed", "metadata": {"handoff": HANDOFF},
        }},
    }
    result = subprocess.run(
        [CHILD_PYTHON, str(GATE)], input=json.dumps(payload),
        capture_output=True, text=True, timeout=30, cwd=str(home),
        env={"HOME": str(home), "CLAUDE_PROJECT_DIR": f"/tmp/{SLUG}",
             "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == 0, result.stderr
    assert [x for x in result.stderr.splitlines() if x.startswith(PREFIX)] == [
        f"{PREFIX} frame=lead source=task_lifecycle_gate task_id=7"
    ]
    assert [e["classification"] for e in _failures(home)] == ["handoff_emit_deferred"]
    assert _handoff_rows(home) == [] and _markers(home) == []
