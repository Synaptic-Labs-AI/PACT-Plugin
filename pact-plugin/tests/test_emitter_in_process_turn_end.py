"""
Location: pact-plugin/tests/test_emitter_in_process_turn_end.py
Summary: The teammate-side emitter steps aside for an in-process frame.

TaskCompleted also fires at an in-process teammate's TURN END while it holds
an in-progress task, so agent_handoff_emitter.py skips its agent_handoff emit
for a frame that carries agent_id and passes
pact_context.is_canonical_journal_frame; the lead-side emit
(task_lifecycle_gate._emit_lead_side_agent_handoff) writes the row at the
real completion. Every run is a REAL child process against a seeded home
(persisted session context, team config with leadSessionId); nothing is
patched in the child.
"""

import inspect
import json
import subprocess
from pathlib import Path

from helpers import CHILD_PYTHON

HOOKS_DIR = Path(__file__).resolve().parents[1] / "hooks"
EMITTER = HOOKS_DIR / "agent_handoff_emitter.py"

TEAM = "session-turnend"
SID = "aaaaaaaa-1111-2222-3333-444444444444"
SLUG = "turnend-project"
AGENT_ID = "architect@session-turnend"
LEAD = "PACT:pact-orchestrator"
SUBJECT = "turn-end subject"
HANDOFF = {"produced": "p", "decisions": "d", "reasoning_chain": "r",
           "uncertainty": "u", "integration": "i", "open_questions": "q"}
PREFIX = "PACT handoff emit deferred: reason=session_context_unavailable"

# The lead's acceptance-time call, run in its own child against the same home.
LEAD_SIDE_EMIT = (
    "import json, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import shared.pact_context as ctx\n"
    "ctx.init({'session_id': sys.argv[2]})\n"
    "from task_lifecycle_gate import _emit_lead_side_agent_handoff\n"
    "_emit_lead_side_agent_handoff(sys.argv[3], '7', 'architect', sys.argv[4],\n"
    "                              {'handoff': json.loads(sys.argv[5])})\n"
)


def _env(home: Path) -> dict:
    return {"HOME": str(home), "CLAUDE_PROJECT_DIR": f"/tmp/{SLUG}",
            "PYTHONDONTWRITEBYTECODE": "1"}


def _home(tmp_path: Path, *, context: bool = True, lead_session_id=SID) -> Path:
    """Task 7 in progress with a stored handoff; optionally the persisted
    context, and a team config whose leadSessionId is lead_session_id (None:
    no config at all)."""
    home = tmp_path / "home"
    store = home / ".claude" / "tasks" / TEAM
    store.mkdir(parents=True)
    (store / "7.json").write_text(json.dumps({
        "id": "7", "owner": "architect", "subject": SUBJECT,
        "status": "in_progress",
        # notes: a sibling key, so the snapshot has a non-handoff payload.
        "metadata": {"handoff": HANDOFF, "notes": "mid-task"},
    }), encoding="utf-8")
    team = home / ".claude" / "teams" / TEAM
    team.mkdir(parents=True)
    if lead_session_id is not None:
        (team / "config.json").write_text(
            json.dumps({"leadSessionId": lead_session_id}), encoding="utf-8")
    if context:
        session_dir = _session_dir(home)
        session_dir.mkdir(parents=True)
        (session_dir / "pact-session-context.json").write_text(json.dumps({
            "team_name": TEAM, "session_id": SID, "project_dir": f"/tmp/{SLUG}",
            "plugin_root": "", "started_at": "2026-01-01T00:00:00Z",
        }), encoding="utf-8")
    return home


def _session_dir(home: Path) -> Path:
    return home / ".claude" / "pact-sessions" / SLUG / SID


def _run(home: Path, **frame):
    payload = {
        "hook_event_name": "TaskCompleted", "session_id": SID,
        "task_id": "7", "task_subject": SUBJECT, "cwd": "/w", **frame,
    }
    result = subprocess.run(
        [CHILD_PYTHON, str(EMITTER)], input=json.dumps(payload),
        capture_output=True, text=True, timeout=30, cwd=str(home), env=_env(home),
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"suppressOutput": True}
    return result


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
    home = _home(tmp_path)
    _run(home, agent_id=AGENT_ID, teammate_name="architect", team_name=TEAM)
    assert _rows(home, "agent_handoff") == []
    assert _markers(home) == []
    assert [r.get("task_id") for r in _rows(home, "task_metadata_snapshot")] == ["7"]


def test_lead_side_emit_after_the_turn_end_writes_exactly_one_row(tmp_path):
    home = _home(tmp_path)
    _run(home, agent_id=AGENT_ID, teammate_name="architect", team_name=TEAM)
    lead = subprocess.run(
        [CHILD_PYTHON, "-c", LEAD_SIDE_EMIT, str(HOOKS_DIR), SID, TEAM,
         SUBJECT, json.dumps(HANDOFF)],
        capture_output=True, text=True, timeout=30, cwd=str(home), env=_env(home),
    )
    assert lead.returncode == 0, lead.stderr
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]


def test_lead_frame_without_agent_id_still_emits(tmp_path):
    home = _home(tmp_path)
    _run(home, agent_type=LEAD)
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]


def test_agent_id_frame_with_no_team_config_keeps_the_emit(tmp_path):
    home = _home(tmp_path, lead_session_id=None)
    _run(home, agent_id=AGENT_ID, teammate_name="architect", team_name=TEAM)
    assert [r.get("task_id") for r in _rows(home, "agent_handoff")] == ["7"]


def test_agent_id_frame_after_a_lead_resume_still_steps_aside(tmp_path):
    """A stale leadSessionId (a resumed lead) does not make the frame
    non-canonical: the persisted context records this session as the lead's,
    so the lead-side emit runs here too and this emit steps aside."""
    home = _home(tmp_path, lead_session_id="ffffffff-9999-8888-7777-666666666666")
    _run(home, agent_id=AGENT_ID, teammate_name="architect", team_name=TEAM)
    assert _rows(home, "agent_handoff") == []


def _assert_lead_deferral(result, home: Path) -> None:
    assert result.stderr.splitlines() == [
        f"{PREFIX} frame=lead source=agent_handoff_emitter task_id=7"
    ]
    assert [e["classification"] for e in _failures(home)] == ["handoff_emit_deferred"]
    assert _rows(home, "agent_handoff") == []


def test_no_context_agent_id_frame_found_by_team_scan_defers_as_lead(tmp_path):
    """Position is not behaviourally observable. With no context,
    is_canonical_journal_frame is False for every non-lead frame, and lead
    frames carry no agent_id, so the skip gate cannot pre-empt the deferral
    in any real frame. The source-order test pins the position."""
    home = _home(tmp_path, context=False)
    result = _run(home, agent_id=AGENT_ID, teammate_name="architect")
    _assert_lead_deferral(result, home)



def test_deferral_precedes_in_process_skip_in_source():
    """The skip sits after the no-context deferral and after the snapshot."""
    import agent_handoff_emitter

    src = inspect.getsource(agent_handoff_emitter.main)
    deferral = "if not get_journal_path():"
    skip = "pact_context.is_canonical_journal_frame(input_data)"
    assert src.count(deferral) == 1
    assert src.count(skip) == 1
    assert src.index(deferral) < src.index(skip)
    assert src.index("emit_task_metadata_snapshot(") < src.index(skip)
