"""
Location: pact-plugin/tests/test_task_store_lookups.py
Summary: Hooks that look up a team's tasks find them when the task folder has
         another name than the team, as it does when the platform keys it by
         the session id. Members, inboxes, roles and counters stay under the
         team.
Used by: the pact-plugin test suite.

Each hook runs as a real subprocess, once with the folder named for the team
and once with it named for the lead's session id. Where the names are equal the
result was the same before the live folder was looked up.
"""

from __future__ import annotations

import json

import pytest
from fixtures import roster_frames as roster
from shared import pact_context, task_utils
from shared.session_state import summarize_session_state
from test_stop_background_gate import (
    HOOKS_DIR,
    LEAD_SID,
    LEAD_TYPE,
    MATE,
    MATE_SID,
    SUPPRESS,
    TEAM,
    World,
    _iso,
    job,
    launch_frame,
    output,
    stop_frame,
    valid_wait,
)
from test_validate_handoff_turn_end import (
    MATE_AGENT_ID,
    subagent_frame,
    teammate_metadata,
)

TYPE = "pact-backend-coder"
IN_PROCESS = {"session_id": LEAD_SID, "agent_type": MATE, "agent_id": MATE_AGENT_ID}

both_names = pytest.mark.parametrize("store", [TEAM, LEAD_SID], ids=["same-name", "split-names"])


@pytest.fixture
def world(tmp_path) -> World:
    return World(tmp_path)


def _name_the_folder(world: World, store: str) -> None:
    """After the tasks are written: World writes them under the team."""
    tasks = world.config / "tasks"
    (tasks / TEAM).rename(tasks / store)


def _edit_task(world: World, task_id: int, **fields) -> None:
    path = world.config / "tasks" / TEAM / f"{task_id}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))


def _run(world: World, script: str, frame: dict) -> dict:
    return output(world.run({"cwd": str(world.project), **frame}, script=HOOKS_DIR / script))


# --------------------------------------------------------------------------
# The folder's name
# --------------------------------------------------------------------------


@pytest.mark.parametrize("team, folders, name", [
    (TEAM, [TEAM, LEAD_SID], TEAM),
    (TEAM, [LEAD_SID], LEAD_SID),
    (TEAM.upper(), [LEAD_SID], LEAD_SID),
    (TEAM, ["session-saved"], "session-saved"),
    (TEAM, ["session-saved", LEAD_SID], LEAD_SID),
    (TEAM, [TEAM, "session-saved"], TEAM),
    (TEAM, [], TEAM),
    ("another-team", [LEAD_SID], "another-team"),
    ("", [LEAD_SID], ""),
], ids=["team-folder", "session-id-folder", "any-case", "saved-name-folder",
        "session-id-before-saved-name", "ambiguous", "no-folder", "another-team", "no-team"])
def test_the_folder_name(tmp_path, monkeypatch, team, folders, name):
    monkeypatch.setattr(pact_context, "get_team_name", lambda: TEAM)
    monkeypatch.setattr(pact_context, "get_pact_context", lambda: {
        "team_name": "session-saved", "session_id": LEAD_SID})
    for folder in folders:
        (tmp_path / folder).mkdir()
    assert task_utils.task_store_name(team, tmp_path) == name


@pytest.mark.parametrize("session_team, expected", [(TEAM, TEAM), ("", LEAD_SID)])
def test_members_come_from_the_session_team_or_else_the_folders_name(
        monkeypatch, session_team, expected):
    monkeypatch.setattr(pact_context, "get_team_name", lambda: session_team)
    assert pact_context.membership_team(LEAD_SID) == expected


# --------------------------------------------------------------------------
# The claim reminder
# --------------------------------------------------------------------------

CLAIM = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}}


def _claim_text(world: World, **frame) -> str:
    out = _run(world, "task_claim_gate.py", {**CLAIM, **frame})
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


@both_names
@pytest.mark.parametrize("registered", [True, False])
@pytest.mark.parametrize("blocker, reminded", [("completed", True), ("in_progress", False)])
def test_an_in_process_teammate_is_reminded_to_claim(world, store, registered, blocker, reminded):
    if registered:
        world.register_teammate(LEAD_SID, MATE)
    world.add_task(1, "someone-else", status=blocker)
    world.add_task(2, MATE, status="pending")
    _edit_task(world, 2, blockedBy=["1"])
    _name_the_folder(world, store)
    assert ("still `pending`" in _claim_text(world, **IN_PROCESS)) is reminded


def test_the_folder_of_a_team_the_session_left_is_not_read(world):
    """The record still names the old team, and only the session-id folder is live."""
    context = next((world.config / "pact-sessions").glob(f"*/{LEAD_SID}/pact-session-context.json"))
    context.write_text(json.dumps({**json.loads(context.read_text()), "team_name": "session-saved"}))
    world.add_task(2, MATE, status="pending")
    _edit_task(world, 2, blockedBy=["1"])
    world.add_task(1, "someone-else", status="completed")
    _name_the_folder(world, LEAD_SID)
    (world.config / "tasks" / "session-saved").mkdir()
    assert "still `pending`" in _claim_text(world, **IN_PROCESS)


@both_names
@pytest.mark.parametrize("blocker, reminded", [("completed", True), ("in_progress", False)])
def test_a_cloud_teammate_is_reminded_of_its_own_task(world, store, blocker, reminded):
    (world.config / "teams" / TEAM / "config.json").unlink()
    spawn, agent = roster.tool_use_id(1), roster.agent_id(1)
    roster.write_roster(world.config, TEAM, [
        roster.intent(spawn, MATE, TYPE), roster.confirm(spawn, agent, TYPE)])
    world.add_task(1, "someone-else", status=blocker)
    world.add_task(2, MATE, status="pending")
    _edit_task(world, 2, blockedBy=["1"])
    _name_the_folder(world, store)
    text = _claim_text(world, session_id=LEAD_SID, agent_type=TYPE, agent_id=agent)
    assert ("Your pre-assigned Task #2" in text) is reminded


@both_names
def test_a_separate_process_teammate_claims_only_under_the_team(world, store):
    """Its process has no session context, so it cannot tell which folder is live."""
    world.register_teammate(MATE_SID, MATE)
    world.add_task(2, MATE, status="pending")
    _name_the_folder(world, store)
    text = _claim_text(world, session_id=MATE_SID, agent_type=TYPE)
    task = json.loads((world.config / "tasks" / store / "2.json").read_text())
    claimed = store == TEAM
    assert ("Auto-claimed" in text, task["status"] == "in_progress") == (claimed, claimed)
    assert [path.name for path in (world.config / "tasks").iterdir()] == [store]


# --------------------------------------------------------------------------
# A teammate's background launch
# --------------------------------------------------------------------------


@both_names
def test_a_teammates_launch_is_charged_to_it_once_and_not_to_the_lead(world, store):
    world.add_task(7, MATE)
    _name_the_folder(world, store)
    world.run({**launch_frame("bmate1"), **IN_PROCESS}, script=HOOKS_DIR / "track_files.py")
    assert [(r["agent_name"], r["task_ids"]) for r in world.records()] == [(MATE, ["7"])]

    lead_stop = stop_frame(jobs=[job("bmate1")], agent_type=LEAD_TYPE)
    assert _run(world, "stop_background_gate.py", lead_stop) == SUPPRESS

    own_stop = subagent_frame(MATE, MATE_AGENT_ID, teammate_metadata(world), jobs=[job("bmate1")])
    first = _run(world, "validate_handoff.py", own_stop)
    assert first["decision"] == "block" and "`bmate1`" in first["reason"]
    assert "decision" not in _run(world, "validate_handoff.py", own_stop)


@both_names
def test_a_claimed_task_joins_its_owners_launch_record(world, store):
    world.add_task(7, MATE)
    world.add_task(8, MATE)
    world.add_record(MATE, "bmate1", ["7"])
    world.add_record("someone-else", "bother1", ["9"])
    _name_the_folder(world, store)
    _run(world, "task_lifecycle_gate.py", {
        **IN_PROCESS, "hook_event_name": "PostToolUse", "tool_name": "TaskUpdate",
        "tool_input": {"taskId": "8", "status": "in_progress"}, "tool_response": {}})
    assert [r["task_ids"] for r in world.records()] == [["7", "8"], ["9"]], (
        "a wait on task 8 covers its owner's job, never another owner's")


# --------------------------------------------------------------------------
# Idle, compaction and missed wakes
# --------------------------------------------------------------------------


@both_names
@pytest.mark.parametrize("held", [False, True], ids=["read-once", "read-again-after-the-hold"])
def test_an_idle_teammate_with_a_finished_task_is_counted_under_the_team(world, store, held):
    wait = {**valid_wait(), "reason": "awaiting_lead_completion"} if held else None
    world.add_task(7, MATE, status="completed", wait=wait)
    _name_the_folder(world, store)
    team_dir = world.config / "teams" / TEAM
    config = json.loads((team_dir / "config.json").read_text())
    config["members"][1]["backendType"] = "in-process"  # else no hold runs
    (team_dir / "config.json").write_text(json.dumps(config))
    (team_dir / "inboxes").mkdir()
    (team_dir / "inboxes" / f"{MATE}.json").write_text(json.dumps([
        {"from": "team-lead", "text": "accepted", "read": False}]))
    _run(world, "teammate_idle.py", {
        "hook_event_name": "TeammateIdle", "session_id": LEAD_SID,
        "teammate_name": MATE, "team_name": TEAM})
    counts = json.loads((team_dir / "idle_counts.json").read_text())
    assert counts == {MATE: {"count": 1, "task_id": "7"}}
    assert [path.name for path in (world.config / "teams").iterdir()] == [TEAM]


@both_names
def test_the_compaction_reminder_names_the_feature(world, store):
    world.add_task(3, MATE)
    _edit_task(world, 3, subject="Auth feature")
    _name_the_folder(world, store)
    (world.session_dir(LEAD_SID) / "session-journal.jsonl").write_text(json.dumps({
        "v": 1, "type": "variety_assessed", "task_id": "3",
        "variety": {"score": 6}, "ts": "2026-04-14T00:00:01Z"}) + "\n")
    text = _run(world, "precompact_state_reminder.py", {
        "hook_event_name": "PreCompact", "session_id": LEAD_SID})["custom_instructions"]
    assert "Auth feature" in text
    assert MATE in text, "the members still come from the team"


def test_the_task_counts_come_from_the_task_folder(world):
    world.add_task(3, MATE)
    _name_the_folder(world, LEAD_SID)
    state = summarize_session_state(
        session_dir="", team_name=TEAM, tasks_base_dir=str(world.config / "tasks"),
        teams_base_dir=str(world.config / "teams"), task_store=LEAD_SID)
    assert (state["in_progress"], state["total"]) == (1, 1)


@both_names
def test_the_lead_is_told_of_a_missed_wake(world, store):
    world.add_task(7, MATE, wait={
        "reason": "awaiting_lead_completion", "expected_resolver": "lead",
        "since": _iso(60), "covers_since": _iso(60)})
    _name_the_folder(world, store)
    out = _run(world, "missed_wake_scan.py", {
        "hook_event_name": "UserPromptSubmit", "session_id": LEAD_SID,
        "agent_type": LEAD_TYPE, "prompt": "hello"})
    assert "#7" in json.dumps(out)
