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

from helpers import CHILD_PYTHON

HOOKS_DIR = Path(__file__).resolve().parents[1] / "hooks"
EMITTER = HOOKS_DIR / "agent_handoff_emitter.py"

TEAM = "session-deferral"
SID = "eeeeeeee-4444-5555-6666-777777777777"
SLUG = "deferral-project"
HANDOFF = {"produced": "p", "decisions": "d", "reasoning_chain": "r",
           "uncertainty": "u", "integration": "i", "open_questions": "q"}
PREFIX = "PACT handoff emit deferred: reason=session_context_unavailable"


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


def test_lead_frame_defers_with_stderr_and_failure_log(tmp_path):
    home = _home(tmp_path)
    result = _run(home, agent_type="PACT:pact-orchestrator")
    _assert_deferred(result, home, "lead")
    assert [(e["classification"], e["source"], e["cwd"]) for e in _failures(home)] == [
        ("handoff_emit_deferred", "agent_handoff_emitter", "/w")
    ]


def test_lead_without_agent_type_found_by_team_config_is_lead(tmp_path):
    home = _home(tmp_path)
    team = home / ".claude" / "teams" / TEAM
    team.mkdir(parents=True)
    (team / "config.json").write_text(json.dumps({"leadSessionId": SID}), encoding="utf-8")
    result = _run(home, teammate_name="architect")
    _assert_deferred(result, home, "lead")
    assert len(_failures(home)) == 1


def test_teammate_frame_defers_with_stderr_only(tmp_path):
    home = _home(tmp_path)
    result = _run(home, teammate_name="architect")
    _assert_deferred(result, home, "teammate")
    assert _failures(home) == []


def test_redispatch_after_the_context_persists_emits_exactly_once(tmp_path):
    home = _home(tmp_path)
    _assert_deferred(_run(home, agent_type="PACT:pact-orchestrator"), home, "lead")
    _persist_context(home)
    for _ in range(2):
        result = _run(home, agent_type="PACT:pact-orchestrator")
        assert result.returncode == 0, result.stderr
        assert PREFIX not in result.stderr
    assert [r.get("task_id") for r in _handoff_rows(home)] == ["7"]


def test_lead_side_twin_defers_with_the_same_token(capsys):
    """b2 with the context module unset: one stderr line with
    source=task_lifecycle_gate, frame=lead, and one failure-log entry."""
    from shared.failure_log import read_failures
    from task_lifecycle_gate import _emit_lead_side_agent_handoff

    _emit_lead_side_agent_handoff(TEAM, "7", "architect", "deferral subject",
                                  {"handoff": HANDOFF})
    assert capsys.readouterr().err.splitlines() == [
        f"{PREFIX} frame=lead source=task_lifecycle_gate task_id=7"
    ]
    assert [(e["classification"], e["source"]) for e in read_failures()] == [
        ("handoff_emit_deferred", "task_lifecycle_gate")
    ]


# --- The writability gate still runs before the marker claim -----------------
# With the early deferral keyed on get_journal_path(), a harness that patches
# it to "" stops at the deferral and never reaches the writability gate. These
# arms reach that gate with a REAL session context (so the early check passes)
# and a journal that turns unwritable on the gate's own call, and show that no
# marker is claimed and nothing is appended.

WRITABLE = "/tmp/deferral-writable/session-journal.jsonl"


def _seed_store(pact_context):
    from shared.paths import get_claude_config_dir

    pact_context(team_name=TEAM, session_id=SID)
    (get_claude_config_dir() / "tasks" / TEAM / "7.json").write_text(json.dumps({
        "id": "7", "owner": "architect", "subject": "deferral subject",
        "status": "completed", "metadata": {"handoff": HANDOFF},
    }), encoding="utf-8")


def _marker_files():
    from shared.paths import get_claude_config_dir

    return list((get_claude_config_dir() / "teams").rglob(".agent_handoff_emitted/*"))


def test_emitter_writability_gate_precedes_marker_claim(pact_context, monkeypatch, capsys):
    import io

    import agent_handoff_emitter

    _seed_store(pact_context)
    journal = iter([WRITABLE, ""])
    appended = []
    monkeypatch.setattr(agent_handoff_emitter, "get_journal_path", lambda: next(journal))
    monkeypatch.setattr(agent_handoff_emitter, "append_event",
                        lambda e: appended.append(e) or True)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({
        "hook_event_name": "TaskCompleted", "session_id": SID, "task_id": "7",
        "task_subject": "deferral subject", "teammate_name": "architect",
    })))
    try:
        agent_handoff_emitter.main()
    except SystemExit as e:
        assert e.code == 0
    assert next(journal, "exhausted") == "exhausted", "the writability gate was not reached"
    assert PREFIX not in capsys.readouterr().err
    assert [e for e in appended if e.get("type") == "agent_handoff"] == []
    assert _marker_files() == []


def test_twin_writability_gate_precedes_marker_claim(pact_context, monkeypatch):
    import task_lifecycle_gate

    _seed_store(pact_context)
    journal = iter([WRITABLE, ""])
    appended = []
    monkeypatch.setattr(task_lifecycle_gate, "get_journal_path", lambda: next(journal))
    monkeypatch.setattr(task_lifecycle_gate, "append_event",
                        lambda e: appended.append(e) or True)
    task_lifecycle_gate._emit_lead_side_agent_handoff(
        TEAM, "7", "architect", "deferral subject", {"handoff": HANDOFF}
    )
    assert next(journal, "exhausted") == "exhausted", "the writability gate was not reached"
    assert appended == []
    assert _marker_files() == []
