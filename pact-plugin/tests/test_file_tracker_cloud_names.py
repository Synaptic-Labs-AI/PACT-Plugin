"""
Location: pact-plugin/tests/test_file_tracker_cloud_names.py
Summary: The edit-conflict warning between agents that share the lead's session
         and one agent type: cloud agents, told apart by agent id and named from
         the cloud roster, and unnamed subagents in a local team, which count
         as one editor.
Used by: the pact-plugin test suite.

file_tracker runs as a real subprocess, once for each edit.
"""

from __future__ import annotations

import json

import pytest
from fixtures import roster_frames as roster
from shared import actor_identity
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


def _edit(world: World, agent_id: "str | None", agent_type: str, name: str = "shared.py") -> str:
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


def test_two_local_unnamed_subagents_of_one_type_are_one_editor(local):
    assert _edit(local, FIRST, "general-purpose") == ""
    assert _edit(local, SECOND, "general-purpose") == ""
    rows = json.loads((local.config / "teams" / TEAM / "file-edits.json").read_text())
    assert [row["session_id"] for row in rows] == [LEAD_SID, LEAD_SID]


def test_a_local_team_never_resolves_the_actor(local, monkeypatch):
    """That resolution scans the agent definition files, and its answer is unused."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(local.config))
    calls = []
    monkeypatch.setattr(actor_identity, "resolve_actor", lambda *args: calls.append(args))
    assert actor_identity.roster_backed_name(
        {"agent_id": FIRST, "agent_type": TYPE}, TEAM) == ""
    assert calls == []


def test_the_warning_tells_another_agent_of_the_readers_type_from_the_reader(cloud):
    third = roster.agent_id(3)
    roster.write_roster(cloud.config, TEAM, [
        roster.intent(roster.tool_use_id(3), "coder-three", TYPE),
        roster.confirm(roster.tool_use_id(3), third, TYPE)])
    assert _edit(cloud, FIRST, TYPE) == ""
    assert "also edited by another backend-coder." in _edit(cloud, SECOND, TYPE)
    # The reader has a name here, and the others carry its type.
    warning = _edit(cloud, third, TYPE)
    assert warning.count(f"another backend-coder (agent {FIRST[:8]})") == 2, warning
    assert "session" not in warning.split("also edited by")[1]


def test_the_warning_tells_two_agents_of_one_name_apart(cloud):
    third, spawn = roster.agent_id(3), roster.tool_use_id(3)
    roster.write_roster(cloud.config, TEAM, [
        *roster.read_roster(cloud.config, TEAM),
        roster.intent(spawn, "coder-one", TYPE), roster.confirm(spawn, third, TYPE)])
    assert _edit(cloud, FIRST, TYPE) == ""
    assert "also edited by another coder-one." in _edit(cloud, third, TYPE)


def _old_row(world: World, label: str) -> None:
    """A row from before rows held an agent id: the lead's session instead."""
    (world.config / "teams" / TEAM / "file-edits.json").write_text(json.dumps([{
        "file": str((world.project / "shared.py").resolve()), "agent": label,
        "session_id": LEAD_SID, "tool": "Edit", "ts": 1}]))


@pytest.mark.parametrize("agent_id", [FIRST, roster.agent_id(9)], ids=["named", "unnamed"])
def test_an_agents_own_row_from_before_an_upgrade_is_no_conflict(cloud, agent_id):
    _old_row(cloud, "backend-coder")
    assert _edit(cloud, agent_id, TYPE) == ""


@pytest.mark.parametrize("label", ["orchestrator", "frontend-coder"])
def test_an_old_row_of_the_lead_or_another_type_still_conflicts(cloud, label):
    _old_row(cloud, label)
    assert f"was also edited by {label}." in _edit(cloud, FIRST, TYPE)


def test_the_leads_own_edit_still_conflicts_with_a_teammates(cloud):
    _edit(cloud, None, "PACT:pact-orchestrator")
    assert "was also edited by" in _edit(cloud, FIRST, TYPE)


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
