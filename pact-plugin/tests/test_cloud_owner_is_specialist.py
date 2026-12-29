"""
Location: pact-plugin/tests/test_cloud_owner_is_specialist.py
Summary: Whether a task owner is a PACT specialist when the team has no
         config.json (cloud), so its type comes from the cloud roster, and what
         that switches on: the variety check on a dispatch, the dispatch_site
         event, and the watcher command for a task that is ready to start.
Used by: the pact-plugin test suite.

The gates run as real subprocesses. An agent file in a parent .claude/agents
shadows a bare type, so every test runs from an empty project directory.
"""

from __future__ import annotations

import json

import pytest
from fixtures import roster_frames as roster
from shared import dispatch_helpers, pact_context
from shared.dispatch_helpers import is_pact_specialist_owner
from test_stop_background_gate import (
    HOOKS_DIR,
    LEAD_SID,
    LEAD_TYPE,
    TEAM,
    World,
)

TYPE = "pact-backend-coder"
NAMESPACED = f"PACT:{TYPE}"
CODER, SECRETARY, LEAD = "coder", "note-keeper", "second-lead"
STAMP = {"variety": {
    "novelty": 1, "novelty_rationale": "n", "scope": 1, "scope_rationale": "s",
    "uncertainty": 1, "uncertainty_rationale": "u", "risk": 1, "risk_rationale": "r",
    "total": 4,
}}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A cloud team, whose task store is named after the session, not the team."""
    world = World(tmp_path)
    (world.config / "teams" / TEAM / "config.json").unlink()
    (world.config / "tasks" / TEAM).rename(world.config / "tasks" / LEAD_SID)
    # The registered specialists are the agent files of the session's plugin root.
    plugin_root = str(HOOKS_DIR.parent)
    context_file = world.session_dir(LEAD_SID) / "pact-session-context.json"
    context = json.loads(context_file.read_text())
    context_file.write_text(json.dumps({**context, "plugin_root": plugin_root}))
    monkeypatch.setattr(pact_context, "get_plugin_root", lambda: plugin_root)
    dispatch_helpers._specialist_registry.cache_clear()
    monkeypatch.chdir(world.project)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(world.config))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(world.project))
    yield world
    dispatch_helpers._specialist_registry.cache_clear()


def _spawned(world: World, *spawns, refused=()) -> None:
    """Spawns that each started an agent, then spawns that were refused."""
    records = []
    for n, (name, agent_type) in enumerate([*spawns, *refused], 1):
        records.append(roster.intent(roster.tool_use_id(n), name, agent_type))
        if n <= len(spawns):
            records.append(roster.confirm(roster.tool_use_id(n), roster.agent_id(n), agent_type))
    roster.write_roster(world.config, TEAM, records)


def _the_team(world: World) -> None:
    _spawned(world, (CODER, TYPE), (SECRETARY, "PACT:pact-secretary"), (LEAD, LEAD_TYPE))


def _shadow(world: World) -> None:
    agents = world.project / ".claude" / "agents"
    agents.mkdir(parents=True)
    (agents / f"{TYPE}.md").write_text(f"---\nname: {TYPE}\n---\n")


# --------------------------------------------------------------------------
# The owner's type
# --------------------------------------------------------------------------


@pytest.mark.parametrize("types, specialist", [
    ([TYPE], True),
    ([NAMESPACED], True),
    ([TYPE, NAMESPACED], True),
    ([TYPE, "pact-architect"], True),
    ([TYPE, "general-purpose"], False),
    (["general-purpose"], False),
    (["pact-no-such-agent"], False),
    (["pact-orchestrator"], False),
    ([LEAD_TYPE], False),
    ([TYPE, LEAD_TYPE], False),
], ids=lambda value: "+".join(value) if isinstance(value, list) else "")
def test_every_type_recorded_for_the_name_must_be_a_specialist(world, types, specialist):
    _spawned(world, *[(CODER, agent_type) for agent_type in types])
    assert is_pact_specialist_owner(CODER, TEAM) is specialist


def test_an_unknown_name_and_a_missing_roster_are_not_specialists(world):
    assert is_pact_specialist_owner(CODER, TEAM) is False
    _spawned(world, (CODER, TYPE))
    assert is_pact_specialist_owner("someone-else", TEAM) is False


@pytest.mark.parametrize("started, refused, specialist", [
    ([], [TYPE], False),
    ([TYPE], [TYPE], True),
    ([TYPE], ["general-purpose"], False),
], ids=["refused-only", "started-then-refused", "refused-with-another-type"])
def test_a_refused_spawn_alone_makes_no_specialist(world, started, refused, specialist):
    _spawned(world, *[(CODER, t) for t in started], refused=[(CODER, t) for t in refused])
    assert is_pact_specialist_owner(CODER, TEAM) is specialist


def test_of_two_overlapping_spawns_the_unbound_one_is_no_specialist_until_confirmed(world):
    """Both spawns are asked for before either starts: the first start binds to
    the second spawn, so the first name has no agent until the lead's confirm."""
    first, second = roster.tool_use_id(1), roster.tool_use_id(2)
    records = [roster.intent(first, CODER, TYPE), roster.intent(second, "coder2", TYPE)]
    roster.write_roster(world.config, TEAM, records)
    for agent in (roster.agent_id(1), roster.agent_id(2)):
        world.run({**roster.subagent_start_frame(world.config, agent, TYPE),
                   "session_id": LEAD_SID, "cwd": str(world.project)},
                  script=HOOKS_DIR / "roster_writer.py")
    assert [r["tu"] for r in roster.read_roster(world.config, TEAM) if r["k"] == "bind"] == [second]
    assert is_pact_specialist_owner(CODER, TEAM) is False
    assert is_pact_specialist_owner("coder2", TEAM) is True

    roster.write_roster(world.config, TEAM, [
        *records, roster.confirm(first, roster.agent_id(1), TYPE)])
    assert is_pact_specialist_owner(CODER, TEAM) is True


def test_a_refused_spawn_beside_a_started_one_stops_counting_at_the_confirm(world):
    """Both are asked for together and "coder2" is refused. The one start binds
    to the later spawn, so until the confirm each name reads as the other."""
    first, second, agent = roster.tool_use_id(1), roster.tool_use_id(2), roster.agent_id(1)
    records = [roster.intent(first, CODER, TYPE), roster.intent(second, "coder2", TYPE),
               roster.bind(second, agent, TYPE)]
    names = (CODER, "coder2")
    roster.write_roster(world.config, TEAM, records)
    assert [is_pact_specialist_owner(name, TEAM) for name in names] == [False, True]
    roster.write_roster(world.config, TEAM, [*records, roster.confirm(first, agent, TYPE)])
    assert [is_pact_specialist_owner(name, TEAM) for name in names] == [True, False]


@pytest.mark.parametrize("agent_type, specialist", [(TYPE, False), (NAMESPACED, True)])
def test_a_project_agent_file_shadows_only_the_bare_type(world, agent_type, specialist):
    _shadow(world)
    _spawned(world, (CODER, agent_type))
    assert is_pact_specialist_owner(CODER, TEAM) is specialist


def test_a_team_config_is_the_only_source_when_there_is_one(world):
    _spawned(world, (CODER, TYPE))
    (world.config / "teams" / TEAM / "config.json").write_text(json.dumps(
        {"leadSessionId": LEAD_SID, "members": []}))
    assert is_pact_specialist_owner(CODER, TEAM) is False


# --------------------------------------------------------------------------
# What it switches on
# --------------------------------------------------------------------------


def _add_task(world: World, task_id: int, owner: str, **fields) -> None:
    task = {"id": str(task_id), "subject": "work", "status": "pending", "owner": owner,
            "blocks": [], "blockedBy": [], "metadata": {}, **fields}
    (world.config / "tasks" / LEAD_SID / f"{task_id}.json").write_text(json.dumps(task))


def _send(world: World, script: str, **fields) -> dict:
    """One frame, the lead's unless `fields` say otherwise, through one gate."""
    proc = world.run({
        "session_id": LEAD_SID, "agent_type": LEAD_TYPE,
        "transcript_path": roster.lead_transcript(world.config), "cwd": str(world.project),
        **fields,
    }, script=HOOKS_DIR / script)
    assert proc.returncode in (0, 2), proc.stderr  # 2 is a refusal
    return json.loads(proc.stdout).get("hookSpecificOutput", {})


def _update(world: World, script: str, event: str, **tool_input) -> dict:
    """The lead's TaskUpdate on task 2, through one gate."""
    frame: dict = {"hook_event_name": event, "tool_name": "TaskUpdate",
                   "tool_input": {"taskId": "2", **tool_input}}
    if event == "PostToolUse":
        frame["tool_response"] = {
            "success": True, "taskId": "2", "updatedFields": list(tool_input)}
    return _send(world, script, **frame)


@pytest.mark.parametrize("owner, metadata, denied", [
    (CODER, {}, True),
    (CODER, STAMP, False),
    (SECRETARY, {}, False),
    (LEAD, {}, False),
], ids=["specialist", "specialist-stamped", "secretary", "lead"])
def test_only_a_specialists_dispatch_needs_a_variety_stamp(world, owner, metadata, denied):
    _the_team(world)
    _add_task(world, 1, owner, subject=f"{owner}: TEACHBACK for work")
    _add_task(world, 2, "", metadata=metadata)

    out = _update(world, "handoff_ordering_gate.py", "PreToolUse",
                  owner=owner, addBlockedBy=["1"])

    assert (out.get("permissionDecision") == "deny") is denied, out


@pytest.mark.parametrize("owner, warned", [(CODER, True), (SECRETARY, False)])
def test_the_secretarys_task_may_complete_without_a_handoff(world, owner, warned):
    _the_team(world)
    _add_task(world, 2, owner, status="in_progress")
    out = _update(world, "handoff_ordering_gate.py", "PreToolUse", status="completed")
    assert ("no metadata.handoff" in out.get("additionalContext", "")) is warned, out


@pytest.mark.parametrize("owner, sites", [(CODER, ["2"]), (SECRETARY, []), (LEAD, [])])
def test_only_a_specialists_dispatch_is_journaled(world, owner, sites):
    _the_team(world)
    _add_task(world, 2, owner, metadata=STAMP)
    _update(world, "task_lifecycle_gate.py", "PostToolUse", owner=owner)
    assert [e["task_id"] for e in world.events(LEAD_SID) if e["type"] == "dispatch_site"] == sites


@pytest.mark.parametrize("owner, blocker, armed", [
    (CODER, None, True),
    (CODER, "completed", True),
    (CODER, "pending", False),
    (SECRETARY, None, False),
    (LEAD, None, False),
], ids=["specialist", "specialist-unblocked", "specialist-blocked", "secretary", "lead"])
def test_only_a_specialists_ready_task_gets_a_watcher_command(world, owner, blocker, armed):
    _the_team(world)
    if blocker:
        _add_task(world, 1, owner, status=blocker)
    _add_task(world, 2, owner, metadata=STAMP, blockedBy=["1"] if blocker else [])

    out = _update(world, "task_lifecycle_gate.py", "PostToolUse", owner=owner)

    command = f"--team {LEAD_SID} --task 2 --predicate handoff"
    assert (command in out.get("additionalContext", "")) is armed, out


def _rules(world: World) -> list:
    """The rules that the one completion or creation in this test broke."""
    (decision,) = [e for e in world.events(LEAD_SID) if e["type"] == "lifecycle_decision"]
    return decision["rules"]


@pytest.mark.parametrize("owner, warned", [("pact-secretary", False), (TYPE, True)])
def test_only_the_secretarys_task_needs_no_teachback_gate(world, owner, warned):
    _spawned(world, ("pact-secretary", "pact-secretary"), (TYPE, TYPE))
    _add_task(world, 2, owner)
    _send(world, "task_lifecycle_gate.py", hook_event_name="PostToolUse", tool_name="TaskCreate",
          tool_input={"subject": "work", "description": "work", "owner": owner},
          tool_response={"task": {"id": "2", "subject": "work"}})
    assert ("work_addblockedby_missing" in _rules(world)) is warned


@pytest.mark.parametrize("name, agent_type, rules", [
    (CODER, TYPE, ["self_completion"]), (SECRETARY, "pact-secretary", [])],
    ids=["specialist", "secretary"])
def test_a_teammate_completing_its_own_task_is_named_from_the_roster(
        world, name, agent_type, rules):
    spawn, agent = roster.tool_use_id(1), roster.agent_id(1)
    roster.write_roster(world.config, TEAM, [
        roster.intent(spawn, name, agent_type), roster.confirm(spawn, agent, agent_type)])
    _add_task(world, 2, name, status="completed")
    _send(world, "task_lifecycle_gate.py", hook_event_name="PostToolUse", tool_name="TaskUpdate",
          agent_id=agent, agent_type=agent_type,
          tool_input={"taskId": "2", "status": "completed"},
          tool_response={"success": True, "taskId": "2", "updatedFields": ["status"],
                         "statusChange": {"from": "in_progress", "to": "completed"}})
    assert _rules(world) == rules
