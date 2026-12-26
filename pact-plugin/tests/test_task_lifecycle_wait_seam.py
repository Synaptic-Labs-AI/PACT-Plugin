"""Non-mocked child-process seam test for task_lifecycle_gate's wait-arm advisory.

Location: pact-plugin/tests/test_task_lifecycle_wait_seam.py
Summary: Maps task_lifecycle_gate into COVERED_L2 of test_hook_infra_classifier.py.
Every frame runs hooks/task_lifecycle_gate.py as a real child process via
subprocess.run over a real temp CLAUDE_CONFIG_DIR, session-context file, team
config and task JSON files on disk. Nothing is monkeypatched or patched in this
module: the real wait_identity / resolve_task_dir / evaluate_lifecycle chain
resolves the store and emits hookSpecificOutput.additionalContext on stdout.

Non-vacuity / revert-cardinality record: the positive arm asserts the new
no-handle contract markers in the real subprocess output and the negative
control asserts a non-arming write emits no additionalContext. Source-revert
of hooks/task_lifecycle_gate.py to the pre-remediation HEAD advisory strings,
leaving this test unchanged, was measured at {1 failed, 1 passed} (positive
arm failed on the missing marker; negative control passed).
"""

import json
import os
import subprocess
from pathlib import Path

from helpers import CHILD_PYTHON

_PLUGIN = Path(__file__).resolve().parents[1]
HOOK = _PLUGIN / "hooks" / "task_lifecycle_gate.py"
TEAM = "session-wait-seam"
SID = "aaaa1111-0000-4000-8000-0000000000aa"

NO_HANDLE_MARKER = "On a lead `REPL`-plus-`Poll`-only surface, do not launch `pact_wait`"
ABSENT_PREDICATE_MARKER = (
    "if the deliverable predicate is absent, leave its expiry job armed, "
    "never delete it"
)
KEY_MARKER = "`PACT-WAIT-EXPIRY team=<team> task=<id> predicate=<predicate>`"


def _world(tmp_path: Path):
    project = tmp_path / "proj"
    home = tmp_path / "home"
    config = tmp_path / "config"
    project.mkdir()
    home.mkdir()
    (config / "teams" / TEAM).mkdir(parents=True)
    (config / "teams" / TEAM / "config.json").write_text(
        json.dumps({
            "leadSessionId": SID,
            "members": [
                {"name": "team-lead", "agentType": "pact-orchestrator"},
                {"name": "backend-coder", "agentType": "pact-backend-coder"},
            ],
        }),
        encoding="utf-8",
    )
    ctx_dir = config / "pact-sessions" / project.resolve().name / SID
    ctx_dir.mkdir(parents=True)
    (ctx_dir / "pact-session-context.json").write_text(
        json.dumps({
            "team_name": TEAM,
            "session_id": SID,
            "project_dir": str(project),
            "plugin_root": str(_PLUGIN),
            "started_at": "2026-12-26T00:00:00Z",
        }),
        encoding="utf-8",
    )
    (config / "tasks" / TEAM).mkdir(parents=True)
    (config / "tasks" / TEAM / "B.json").write_text(
        json.dumps({
            "id": "B",
            "subject": "pact-backend-coder: TEACHBACK for hook work",
            "status": "pending",
            "owner": "pact-backend-coder",
        }),
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}
    env.update(
        CLAUDE_CONFIG_DIR=str(config),
        HOME=str(home),
        CLAUDE_PROJECT_DIR=str(project),
        CLAUDE_PLUGIN_ROOT=str(_PLUGIN),
        PYTHONDONTWRITEBYTECODE="1",
    )
    return env, project


def _run_hook(env, project, frame):
    return subprocess.run(
        [CHILD_PYTHON, "-B", str(HOOK)],
        input=json.dumps(frame),
        capture_output=True,
        text=True,
        env=env,
        cwd=str(project),
        timeout=60,
        check=False,
    )


def test_child_process_emits_no_handle_wait_advisory(tmp_path):
    env, project = _world(tmp_path)
    frame = {
        "session_id": SID,
        "hook_event_name": "PostToolUse",
        "tool_name": "TaskUpdate",
        "cwd": str(project),
        "tool_input": {"taskId": "B", "owner": "pact-backend-coder"},
        "tool_response": {"success": True, "taskId": "B", "updatedFields": ["owner"]},
    }
    proc = _run_hook(env, project, frame)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    hook_out = out["hookSpecificOutput"]
    assert hook_out["hookEventName"] == "PostToolUse"
    ctx = hook_out["additionalContext"]
    assert NO_HANDLE_MARKER in ctx
    assert ABSENT_PREDICATE_MARKER in ctx
    assert KEY_MARKER in ctx
    # The real emitted arm command targets this on-disk task and team with a
    # finite --deadline (seconds).
    cmd_lines = [ln for ln in ctx.splitlines() if ln.startswith("python3 ")]
    assert len(cmd_lines) == 1, ctx
    assert f"--team {TEAM}" in cmd_lines[0]
    assert "--task B " in cmd_lines[0]
    assert "--predicate teachback_submit" in cmd_lines[0]
    assert "--deadline 1800" in cmd_lines[0]


def test_child_process_non_arming_and_non_lead_frames_emit_no_advisory(tmp_path):
    env, project = _world(tmp_path)
    non_arming = {
        "session_id": SID,
        "hook_event_name": "PostToolUse",
        "tool_name": "TaskUpdate",
        "cwd": str(project),
        "tool_input": {"taskId": "B", "status": "pending"},
        "tool_response": {"success": True, "taskId": "B", "updatedFields": ["status"]},
    }
    non_lead = dict(non_arming)
    non_lead.update(
        agent_type="pact-backend-coder",
        tool_input={"taskId": "B", "owner": "pact-backend-coder"},
        tool_response={"success": True, "taskId": "B", "updatedFields": ["owner"]},
    )
    for frame in (non_arming, non_lead):
        proc = _run_hook(env, project, frame)
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        ctx = out.get("hookSpecificOutput", {}).get("additionalContext", "")
        assert "PACT-WAIT-EXPIRY" not in ctx
        assert NO_HANDLE_MARKER not in ctx
