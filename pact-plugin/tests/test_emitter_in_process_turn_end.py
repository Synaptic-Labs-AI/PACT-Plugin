"""
Location: pact-plugin/tests/test_emitter_in_process_turn_end.py
Summary: The teammate-side emitter steps aside for an in-process frame.

TaskCompleted also fires at an in-process teammate's TURN END while it holds
an in-progress task, so agent_handoff_emitter.py skips its agent_handoff emit
for an owned task in a frame whose agent_type is a non-blank, non-lead value
and that passes pact_context.is_canonical_journal_frame; the lead-side emit in
task_lifecycle_gate.py writes the row at the real completion. Every run is a
REAL hook child process against a seeded home (persisted session context,
team config with leadSessionId); nothing is patched in the child, except
that the gate-exception runs replace one rule with one that raises. The
in-process frames come from the recorded frames in fixtures/role_frames.py.
"""

import json
import subprocess
from pathlib import Path

import pytest

from fixtures.role_frames import (
    captured_posttooluse_subagent_taskupdate_completed,
    captured_taskcompleted_subagent,
    recorded_fields_posttooluse_teammate_inprocess_taskupdate_completed,
    recorded_fields_taskcompleted_teammate_inprocess_turn_end,
)
from helpers import CHILD_PYTHON

HOOKS_DIR = Path(__file__).resolve().parents[1] / "hooks"
EMITTER = HOOKS_DIR / "agent_handoff_emitter.py"
GATE = HOOKS_DIR / "task_lifecycle_gate.py"

TEAM = "session-turnend"
SID = "aaaaaaaa-1111-2222-3333-444444444444"
SLUG = "turnend-project"
LEAD = "PACT:pact-orchestrator"
SUBJECT = "turn-end subject"
HANDOFF = {"produced": "p", "decisions": "d", "reasoning_chain": "r",
           "uncertainty": "u", "integration": "i", "open_questions": "q"}
PREFIX = "PACT handoff emit deferred:"
MISSING = f"{PREFIX} reason=session_context_missing"
NO_DIR = f"{PREFIX} reason=session_context_no_project_dir"


def _env(home: Path) -> dict:
    return {"HOME": str(home), "CLAUDE_PROJECT_DIR": f"/tmp/{SLUG}",
            "PYTHONDONTWRITEBYTECODE": "1"}


def _task(home: Path) -> Path:
    return home / ".claude" / "tasks" / TEAM / "7.json"


def _home(tmp_path: Path, *, context: bool = True,
          lead_session_id: str | None = SID,
          owner: str | None = "architect",
          project_dir: str = f"/tmp/{SLUG}") -> Path:
    """Task 7 in progress with a stored handoff (owner None: no owner key);
    optionally the persisted context (project_dir "": no journal path), and a
    team config whose leadSessionId is lead_session_id (None: no config)."""
    home = tmp_path / "home"
    _task(home).parent.mkdir(parents=True)
    record = {
        "id": "7", "subject": SUBJECT, "status": "in_progress",
        # notes: a sibling key, so the snapshot has a non-handoff payload.
        "metadata": {"handoff": HANDOFF, "notes": "mid-task"},
    }
    if owner is not None:
        record["owner"] = owner
    _task(home).write_text(json.dumps(record), encoding="utf-8")
    team = home / ".claude" / "teams" / TEAM
    team.mkdir(parents=True)
    if lead_session_id is not None:
        (team / "config.json").write_text(
            json.dumps({"leadSessionId": lead_session_id}), encoding="utf-8")
    if context:
        session_dir = _session_dir(home)
        session_dir.mkdir(parents=True)
        (session_dir / "pact-session-context.json").write_text(json.dumps({
            "team_name": TEAM, "session_id": SID, "project_dir": project_dir,
            "plugin_root": "", "started_at": "2026-01-01T00:00:00Z",
        }), encoding="utf-8")
    return home


def _session_dir(home: Path) -> Path:
    return home / ".claude" / "pact-sessions" / SLUG / SID


def _turn_end_frame(**overrides) -> dict:
    """The recorded in-process turn-end TaskCompleted, bound to this home."""
    frame = recorded_fields_taskcompleted_teammate_inprocess_turn_end()
    frame.pop("_meta")
    frame.update(session_id=SID, team_name=TEAM, task_id="7",
                 task_subject=SUBJECT, teammate_name="architect", cwd="/w")
    frame.update(overrides)
    return frame


def _hook(script: Path, home: Path, payload: dict):
    result = subprocess.run(
        [CHILD_PYTHON, str(script)], input=json.dumps(payload),
        capture_output=True, text=True, timeout=30, cwd=str(home), env=_env(home),
    )
    assert result.returncode == 0, result.stderr
    return result


def _run(home: Path, payload: dict):
    result = _hook(EMITTER, home, payload)
    assert json.loads(result.stdout) == {"suppressOutput": True}
    return result


def _self_complete(home: Path, recorded=recorded_fields_posttooluse_teammate_inprocess_taskupdate_completed):
    """The actor's own TaskUpdate(status=completed) through the REAL gate:
    the task file turns completed on disk, then the recorded PostToolUse
    frame fires (its tool_response carries no task, so the gate reads the
    disk). Default actor: the in-process teammate."""
    record = json.loads(_task(home).read_text(encoding="utf-8"))
    record["status"] = "completed"
    _task(home).write_text(json.dumps(record), encoding="utf-8")
    frame = recorded()
    frame.pop("_meta")
    frame.update(session_id=SID, cwd="/w",
                 tool_input={"taskId": "7", "status": "completed"})
    return _hook(GATE, home, frame)


def _rewrite_handoff(home: Path):
    """The teammate's TaskUpdate re-writing metadata.handoff on the completed
    task, through the REAL gate in the recorded in-process frame."""
    frame = recorded_fields_posttooluse_teammate_inprocess_taskupdate_completed()
    frame.pop("_meta")
    frame.update(session_id=SID, cwd="/w",
                 tool_input={"taskId": "7", "metadata": {"handoff": HANDOFF}})
    return _hook(GATE, home, frame)


def _persist_project_dir(home: Path) -> None:
    path = _session_dir(home) / "pact-session-context.json"
    context = json.loads(path.read_text(encoding="utf-8"))
    context["project_dir"] = f"/tmp/{SLUG}"
    path.write_text(json.dumps(context), encoding="utf-8")


def _rows(home: Path, kind: str) -> list[dict]:
    journal = _session_dir(home) / "session-journal.jsonl"
    if not journal.exists():
        return []
    rows = (json.loads(x) for x in journal.read_text(encoding="utf-8").splitlines() if x)
    return [r for r in rows if r.get("type") == kind]


def _markers(home: Path) -> list[Path]:
    return list((home / ".claude" / "teams").rglob(".agent_handoff_emitted/*"))


def _failures(home: Path) -> list[dict]:
    log = home / ".claude" / "pact-sessions" / "_session_init_failures.log"
    if not log.exists():
        return []
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x]


def test_in_process_turn_end_writes_no_handoff_row_but_still_snapshots(tmp_path):
    """Also pins that the snapshot runs before the skip."""
    home = _home(tmp_path)
    _run(home, _turn_end_frame())
    assert _rows(home, "agent_handoff") == []
    assert _markers(home) == []
    assert [r.get("task_id") for r in _rows(home, "task_metadata_snapshot")] == ["7"]


def test_teammate_self_completion_through_the_real_gate_writes_exactly_one_row(tmp_path):
    """Turn end (skipped), then the teammate's own completion in its own
    in-process frame: the gate's lead-side emit is the only writer left, so
    it must write the row."""
    home = _home(tmp_path)
    _run(home, _turn_end_frame())
    assert _rows(home, "agent_handoff") == []
    _self_complete(home)
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]
    assert len(_markers(home)) == 1


def test_lead_agent_type_frame_still_emits(tmp_path):
    home = _home(tmp_path)
    frame = _turn_end_frame(agent_type=LEAD)
    for key in ("agent_id", "teammate_name", "team_name"):
        frame.pop(key)
    _run(home, frame)
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]


def test_blank_agent_type_is_not_an_in_process_frame(tmp_path):
    home = _home(tmp_path)
    _run(home, _turn_end_frame(agent_type="  "))
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]


def test_lead_without_agent_type_keeps_the_emit(tmp_path):
    """A lead launched without --agent: no agent_type, and its session is the
    team's leadSessionId, so the frame is canonical but is not skipped."""
    home = _home(tmp_path)
    frame = _turn_end_frame()
    for key in ("agent_type", "agent_id", "teammate_name", "team_name"):
        frame.pop(key)
    _run(home, frame)
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]


def test_unowned_task_keeps_the_emit(tmp_path):
    """The lead-side emit never writes an unowned task, so the in-process
    skip must not drop it: the stdin teammate_name fallback owns the row."""
    home = _home(tmp_path, owner=None)
    _run(home, _turn_end_frame())
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]


def test_agent_id_frame_with_no_team_config_keeps_the_emit(tmp_path):
    home = _home(tmp_path, lead_session_id=None)
    _run(home, _turn_end_frame())
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]


def test_agent_id_frame_after_a_lead_resume_still_steps_aside(tmp_path):
    """A stale leadSessionId (a resumed lead) does not make the frame
    non-canonical: the persisted context records this session as the lead's,
    so the lead-side emit runs here too and this emit steps aside."""
    home = _home(tmp_path, lead_session_id="ffffffff-9999-8888-7777-666666666666")
    _run(home, _turn_end_frame())
    assert _rows(home, "agent_handoff") == []


def test_no_context_agent_id_frame_defers_as_teammate(tmp_path):
    """The in-process frame's session is the team's leadSessionId, but its
    non-lead agent_type makes it frame=teammate: the line, and no failure-log
    entry."""
    home = _home(tmp_path, context=False)
    frame = _turn_end_frame()
    frame.pop("team_name")
    assert _run(home, frame).stderr.splitlines() == [
        f"{MISSING} frame=teammate source=agent_handoff_emitter task_id=7"
    ]
    assert _failures(home) == [] and _rows(home, "agent_handoff") == []


@pytest.mark.parametrize("agent_type", ["Explore", "general-purpose"])
def test_no_context_non_pact_subagent_frame_prints_nothing(tmp_path, agent_type):
    """A non-PACT Agent-tool subagent with no teammate_name is no PACT frame:
    no line, no failure-log entry, no row."""
    home = _home(tmp_path, context=False)
    frame = _turn_end_frame(agent_type=agent_type)
    for key in ("teammate_name", "team_name"):
        frame.pop(key)
    assert _run(home, frame).stderr == ""
    assert _failures(home) == [] and _rows(home, "agent_handoff") == []


@pytest.mark.parametrize("agent_type", ["pact-architect", "PACT:pact-architect"])
def test_no_context_pact_specialist_frame_defers_as_teammate(tmp_path, agent_type):
    """A PACT specialist agent_type with no teammate_name prints frame=teammate."""
    home = _home(tmp_path, context=False)
    frame = _turn_end_frame(agent_type=agent_type)
    for key in ("teammate_name", "team_name"):
        frame.pop(key)
    assert _run(home, frame).stderr.splitlines() == [
        f"{MISSING} frame=teammate source=agent_handoff_emitter task_id=7"
    ]
    assert _failures(home) == []


def test_no_context_lead_agent_type_frame_prints_nothing_from_the_emitter(tmp_path):
    """A lead agent_type frame gets no line and no failure-log entry from the
    emitter: the lead-side emit reports that completion. The frame keeps
    agent_id to show it plays no part in the deferral."""
    home = _home(tmp_path, context=False)
    frame = _turn_end_frame(agent_type=LEAD)
    for key in ("teammate_name", "team_name"):
        frame.pop(key)
    assert _run(home, frame).stderr == ""
    assert _failures(home) == [] and _rows(home, "agent_handoff") == []


def test_teammate_self_completion_without_a_journal_path_is_silent(tmp_path):
    """The real gate on the teammate's own in-process completion, with a
    context whose project_dir is empty: the lead-side emit has no journal and
    the frame is not the lead's, so it prints no deferral line and writes no
    failure-log entry. The control above, with a full context, writes the row."""
    home = _home(tmp_path, project_dir="")
    result = _self_complete(home)
    assert PREFIX not in result.stdout + result.stderr
    assert _failures(home) == []
    assert _rows(home, "agent_handoff") == []


def test_teammate_self_completion_without_a_journal_path_is_reported_by_the_emitter(tmp_path):
    """The teammate's own completion with no journal: the real gate prints
    nothing (not an is_lead frame), and the TaskCompleted that follows in the
    teammate's frame prints the one line, naming the missing project_dir. That
    line is the only report of the lost row."""
    home = _home(tmp_path, project_dir="")
    gate = _self_complete(home)
    emitter = _run(home, _turn_end_frame())
    assert [x for x in (gate.stderr + emitter.stderr).splitlines()
            if x.startswith(PREFIX)] == [
        f"{NO_DIR} frame=teammate source=agent_handoff_emitter task_id=7"
    ]
    assert _failures(home) == [] and _rows(home, "agent_handoff") == []


def test_self_completion_without_a_journal_path_recovers_by_a_handoff_rewrite(tmp_path):
    """The README's recovery for an in-process teammate that completed its own
    task before the context was persisted: once it is, re-dispatching
    TaskCompleted writes no row (the emitter steps aside), re-writing
    metadata.handoff writes it once, and a second re-write writes nothing."""
    home = _home(tmp_path, project_dir="")
    _self_complete(home)
    assert _rows(home, "agent_handoff") == []
    _persist_project_dir(home)
    _run(home, _turn_end_frame())
    assert _rows(home, "agent_handoff") == []
    _rewrite_handoff(home)
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]
    _rewrite_handoff(home)
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]


def _subagent_task_completed() -> dict:
    """The recorded Agent-tool subagent TaskCompleted, bound to this home. It
    carries no teammate_name or team_name."""
    frame = captured_taskcompleted_subagent()
    frame.pop("_meta")
    frame.update(session_id=SID, task_id="7", task_subject=SUBJECT, cwd="/w")
    return frame


def test_subagent_frame_steps_aside_and_the_gate_writes_the_row(tmp_path):
    """An Agent-tool subagent shares the lead's session and has a non-lead
    agent_type, so on an owned task the emitter skips it like an in-process
    teammate; its own TaskUpdate(completed) through the real gate writes the
    row once."""
    home = _home(tmp_path)
    _run(home, _subagent_task_completed())
    assert _rows(home, "agent_handoff") == []
    _self_complete(home, captured_posttooluse_subagent_taskupdate_completed)
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]


# --- The gate's completion emit survives a rule that raises ------------------
# main() turns an exception from evaluate_lifecycle into an advisory. These
# runs patch ONE rule in the child to raise; everything else is the real hook.

def _gate_with_raising_rule(home: Path, payload: dict, rule: str):
    """Run task_lifecycle_gate.main() in a child with `rule` replaced by a
    function that raises."""
    script = (
        "import task_lifecycle_gate as g\n"
        "def _boom(*args, **kwargs):\n"
        "    raise RuntimeError('rule failed')\n"
        f"setattr(g, {rule!r}, _boom)\n"
        "g.main()\n"
    )
    result = subprocess.run(
        [CHILD_PYTHON, "-c", script], input=json.dumps(payload),
        capture_output=True, text=True, timeout=30, cwd=str(home),
        env={**_env(home), "PYTHONPATH": str(HOOKS_DIR)},
    )
    assert result.returncode == 0, result.stderr
    # The patched rule really raised: the gate printed its runtime advisory.
    assert "rule failed" in result.stdout
    return result


def _complete_on_disk(home: Path) -> None:
    record = json.loads(_task(home).read_text(encoding="utf-8"))
    record["status"] = "completed"
    _task(home).write_text(json.dumps(record), encoding="utf-8")


def _in_process_completion(**tool_input) -> dict:
    frame = recorded_fields_posttooluse_teammate_inprocess_taskupdate_completed()
    frame.pop("_meta")
    frame.update(session_id=SID, cwd="/w",
                 tool_input={"taskId": "7", "status": "completed", **tool_input})
    return frame


def test_earlier_rule_raising_still_writes_the_completion_row(tmp_path):
    """The audit-summary mirror rule runs before the completion block. When it
    raises, the in-process teammate's completion still journals the row the
    emitter stepped aside for."""
    home = _home(tmp_path)
    _run(home, _turn_end_frame())
    assert _rows(home, "agent_handoff") == []
    _complete_on_disk(home)
    _gate_with_raising_rule(
        home, _in_process_completion(metadata={"audit_summary": "GREEN"}),
        "_writeback_audit_recovery",
    )
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]


def test_later_rule_raising_after_the_emit_writes_exactly_one_row(tmp_path):
    """The HANDOFF schema check runs after the completion emit. When it
    raises, the exception path sees that the completion block already
    emitted and does not emit again: exactly one row."""
    home = _home(tmp_path)
    _complete_on_disk(home)
    _gate_with_raising_rule(home, _in_process_completion(), "validate_handoff_schema")
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]


def test_rule_raising_on_a_non_completing_write_writes_no_row(tmp_path):
    """The exception path emits only for TaskUpdate(status=completed): a rule
    raising on an in-progress write of an owned task with a HANDOFF must not
    journal a row before the work is accepted."""
    home = _home(tmp_path)
    payload = _in_process_completion(metadata={"audit_summary": "GREEN"})
    payload["tool_input"]["status"] = "in_progress"
    _gate_with_raising_rule(home, payload, "_writeback_audit_recovery")
    assert _rows(home, "agent_handoff") == []
    assert _markers(home) == []


def test_rule_raising_in_a_non_canonical_frame_writes_no_row(tmp_path):
    """The persisted context resolves a journal, but with no team config the
    frame fails is_canonical_journal_frame, so the exception path must not
    emit there."""
    home = _home(tmp_path, lead_session_id=None)
    _complete_on_disk(home)
    _gate_with_raising_rule(
        home, _in_process_completion(metadata={"audit_summary": "GREEN"}),
        "_writeback_audit_recovery",
    )
    assert _session_dir(home).joinpath("pact-session-context.json").exists()
    assert _rows(home, "agent_handoff") == []
    assert _markers(home) == []


@pytest.mark.parametrize("metadata, expected", [
    ({"gate_writeback": True}, []),
    ({}, ["7"]),
])
def test_exception_path_skips_a_gate_writeback(tmp_path, metadata, expected):
    """evaluate_lifecycle itself raises, so main()'s exception path sees the
    write first: it skips the gate's own writeback and emits for any other
    completion."""
    home = _home(tmp_path)
    _complete_on_disk(home)
    _gate_with_raising_rule(
        home, _in_process_completion(metadata=metadata), "evaluate_lifecycle",
    )
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == expected


# --- The emitter steps aside only when a store resolved ----------------------

def test_no_resolved_store_keeps_the_in_process_emit(tmp_path):
    """The task file sits at the bare tasks base and no store resolves: the
    emitter reads it there, but the gate reads only a named store and would
    write nothing, so the emitter keeps its emit."""
    home = _home(tmp_path)
    store_file = _task(home)
    base_file = store_file.parent.parent / "7.json"
    store_file.replace(base_file)
    store_file.parent.rmdir()
    _run(home, _turn_end_frame())
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]
