"""
Location: pact-plugin/tests/test_dispatch_gate_task_store.py
Summary: Whether dispatch_gate finds a spawn's task when the task folder and
         the session team have different names.
Used by: the pact-plugin test suite.
"""

from __future__ import annotations

import json

import pytest
from fixtures import roster_frames as roster
from test_stop_background_gate import HOOKS_DIR, LEAD_SID, TEAM, World

NAME, TYPE = "coder", "PACT:pact-backend-coder"


def _spawn(world: World) -> dict:
    """The lead's spawn of NAME through the real gate."""
    frame = roster.pre_agent_frame(world.config, roster.tool_use_id(1), NAME, TYPE)
    proc = world.run({**frame, "session_id": LEAD_SID, "cwd": str(world.project)},
                     script=HOOKS_DIR / "dispatch_gate.py")
    assert proc.returncode in (0, 2), proc.stderr  # 2 is a refusal
    return json.loads(proc.stdout).get("hookSpecificOutput", {})


@pytest.mark.parametrize("owner, refused", [(NAME, False), ("someone-else", True)])
@pytest.mark.parametrize("has_config", [True, False], ids=["local", "cloud"])
@pytest.mark.parametrize("store", [TEAM, LEAD_SID], ids=["same-name", "split-names"])
def test_the_spawns_task_is_looked_up_in_the_live_task_folder(
        tmp_path, monkeypatch, store, has_config, owner, refused):
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(HOOKS_DIR.parent))
    world = World(tmp_path)
    if not has_config:
        (world.config / "teams" / TEAM / "config.json").unlink()
    world.add_task(1, owner)
    tasks = world.config / "tasks"
    (tasks / TEAM).rename(tasks / store)

    out = _spawn(world)

    assert (out.get("permissionDecision") == "deny") is refused, out
    if refused:
        assert "no Task assigned" in out["permissionDecisionReason"]


@pytest.mark.parametrize("owner, refused", [(NAME, False), ("someone-else", True)])
def test_with_two_task_folders_the_session_teams_folder_is_read(
        tmp_path, monkeypatch, owner, refused):
    """The saved team name is another team's and both have a task folder, so no
    live folder resolves. The session team, found by its config, decides."""
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(HOOKS_DIR.parent))
    world = World(tmp_path)
    context = world.session_dir(LEAD_SID) / "pact-session-context.json"
    context.write_text(json.dumps({**json.loads(context.read_text()), "team_name": "session-saved"}))
    (world.config / "tasks" / "session-saved").mkdir()
    world.add_task(1, owner)

    assert (_spawn(world).get("permissionDecision") == "deny") is refused
