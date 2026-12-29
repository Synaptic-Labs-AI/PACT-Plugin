"""
Location: pact-plugin/tests/test_file_tracker_cloud_names.py
Summary: The edit-conflict warning between agents that share the lead's session
         and one agent type: cloud teammates, named from the cloud roster, and
         unnamed subagents in a local team.
Used by: the pact-plugin test suite.

file_tracker runs as a real subprocess, once for each edit.
"""

from __future__ import annotations

import json

import pytest
from fixtures import roster_frames as roster
from test_stop_background_gate import HOOKS_DIR, LEAD_SID, TEAM, World, output

TYPE = "pact-backend-coder"
FIRST, SECOND = roster.agent_id(1), roster.agent_id(2)


@pytest.fixture
def cloud(tmp_path) -> World:
    """Two teammates of one type, and no team config."""
    world = World(tmp_path)
    (world.config / "teams" / TEAM / "config.json").unlink()
    first, second = roster.tool_use_id(1), roster.tool_use_id(2)
    roster.write_roster(world.config, TEAM, [
        roster.intent(first, "coder-one", TYPE), roster.confirm(first, FIRST, TYPE),
        roster.intent(second, "coder-two", TYPE), roster.confirm(second, SECOND, TYPE)])
    return world


@pytest.fixture
def local(tmp_path) -> World:
    return World(tmp_path)


def _edit(world: World, agent_id: str, agent_type: str, name: str = "shared.py") -> str:
    """One edit by this agent. Returns the warning it draws, or ""."""
    out = output(world.run({
        "hook_event_name": "PostToolUse", "session_id": LEAD_SID, "agent_id": agent_id,
        "agent_type": agent_type, "tool_name": "Edit",
        "tool_input": {"file_path": str(world.project / name)}, "tool_response": {},
        "transcript_path": roster.lead_transcript(world.config), "cwd": str(world.project),
    }, script=HOOKS_DIR / "file_tracker.py")) or {}
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


def _editors(world: World) -> list:
    path = world.config / "teams" / TEAM / "file-edits.json"
    return [entry["agent"] for entry in json.loads(path.read_text())]


def test_two_cloud_teammates_of_one_type_conflict_by_name(cloud):
    assert _edit(cloud, FIRST, TYPE) == ""
    assert "was also edited by coder-one." in _edit(cloud, SECOND, TYPE)
    assert _editors(cloud) == ["coder-one", "coder-two"]


def test_two_local_unnamed_subagents_of_one_type_conflict(local):
    assert _edit(local, FIRST, "general-purpose") == ""
    assert "was also edited by" in _edit(local, SECOND, "general-purpose")


@pytest.mark.parametrize("where, agent_type", [("cloud", TYPE), ("local", "general-purpose")])
def test_one_agent_editing_twice_is_no_conflict(request, where, agent_type):
    world = request.getfixturevalue(where)
    assert [_edit(world, FIRST, agent_type) for _ in range(2)] == ["", ""]
    assert len(_editors(world)) == 2, "both edits are recorded"


def test_an_agent_named_only_after_its_first_edit_does_not_conflict_with_itself(cloud):
    spawn = roster.tool_use_id(1)
    started = roster.intent(spawn, "coder-one", TYPE)
    roster.write_roster(cloud.config, TEAM, [started])
    assert _edit(cloud, FIRST, TYPE) == ""
    roster.write_roster(cloud.config, TEAM, [started, roster.confirm(spawn, FIRST, TYPE)])
    assert _edit(cloud, FIRST, TYPE) == ""
    assert _editors(cloud) == ["backend-coder", "coder-one"], "the type's label, then the name"
    # Another agent's warning lists that editor once, by its latest label.
    assert "was also edited by coder-one." in _edit(cloud, SECOND, TYPE)


def test_two_files_are_no_conflict(cloud):
    assert _edit(cloud, FIRST, TYPE, "a.py") == _edit(cloud, SECOND, TYPE, "b.py") == ""
