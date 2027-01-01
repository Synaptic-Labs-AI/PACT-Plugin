"""
Location: pact-plugin/tests/test_validate_handoff_cloud_turn_end.py
Summary: What a turn end means in a cloud session, whose team has no
         config.json. A teammate skips the prose HANDOFF check and gets the
         background-work check; every other agent keeps the prose check.
Used by: the pact-plugin test suite.

Two questions are kept apart. PROSE: may this frame skip the prose check? The
roster naming the agent is enough, and so is metadata whose toolUseId, name and
type all match one lead spawn that is not confirmed for another agent. ROLE:
whose turn end is it? Only the roster answers that, because the answer decides
which jobs are charged to whom.

The proof is the process tests: the real hook against files written where
production writes them. The in-process cells at the end only say which function
a failure comes from.

The frame and metadata shape is fixtures/cloud_turn_end_frames.py's, taken from a
captured cloud session.
"""

import json
import shutil
from dataclasses import dataclass, field

import pytest
import validate_handoff
from fixtures import cloud_turn_end_frames as cloud
from fixtures import roster_frames as roster
from shared import background_work, cloud_roster, pact_context, turn_end_gate
from test_stop_background_gate import (
    HOOKS_DIR,
    LEAD_SID,
    LEAD_TYPE,
    SUPPRESS,
    TEAM,
    TRACK_FILES,
    World,
    job,
    output,
    stop_frame,
    subagent_shell_launch_frame,
    valid_wait,
)
from test_validate_handoff_turn_end import (
    GOOD_HANDOFF,
    POOR_CLOSING,
    only_decision,
    run,
)

TYPE = "pact-backend-coder"
NAMESPACED = f"PACT:{TYPE}"
NAME = "coder"
AGENT, OTHER_AGENT = roster.agent_id(1), roster.agent_id(2)
OWN_SPAWN, OTHER_SPAWN = roster.tool_use_id(1), roster.tool_use_id(2)
PROSE_REFUSAL = "PACT Handoff Refusal"
BACKGROUND_REFUSAL = "background work you started"


@dataclass(frozen=True)
class Cell:
    """One state of the roster, the metadata and the frame at a turn end."""

    records: "list | None" = field(default_factory=list)  # None: no roster file
    meta: "dict | None" = None
    skips_prose: bool = False
    is_teammate: bool = False
    frame_type: str = TYPE
    has_config: bool = False
    raw_lines: tuple = ()


def _spawn(name=NAME, tool_use_id=OWN_SPAWN):
    return roster.intent(tool_use_id, name, TYPE)


def _bind(tool_use_id=OWN_SPAWN, agent_id=AGENT):
    return roster.bind(tool_use_id, agent_id, TYPE)


def _confirm():
    return roster.confirm(OWN_SPAWN, AGENT, TYPE)


def _meta(name: "str | None" = NAME, tool_use_id=OWN_SPAWN, **fields):
    return cloud.metadata(TYPE, name, tool_use_id, **fields)


TEAMMATE = (True, True)  # skips_prose, is_teammate
JOINED = (True, False)  # known to be a teammate, but not which one
SIBLING_BOUND = [_spawn(), _bind(agent_id=OTHER_AGENT)]
SIBLING_CONFIRMED = [*SIBLING_BOUND, roster.confirm(OWN_SPAWN, OTHER_AGENT, TYPE)]

# The turn end of ONE agent (AGENT). Every checked cell differs from a skipping
# one in a single input, so it cannot pass for an unrelated reason.
CELLS = {
    "01-bound-metadata-agrees": Cell([_spawn(), _bind()], _meta(), *TEAMMATE),
    "02-confirmed-metadata-agrees": Cell([_spawn(), _bind(), _confirm()], _meta(), *TEAMMATE),
    "03-confirmed-no-metadata": Cell([_spawn(), _confirm()], None, *TEAMMATE),
    "04-bound-namespaced-frame-type": Cell(
        [_spawn(), _bind()], _meta(), *TEAMMATE, frame_type=NAMESPACED),
    "05-unbound-metadata-matches-its-spawn": Cell([_spawn()], _meta(), *JOINED),
    "06-bound-to-a-siblings-spawn": Cell(
        [_spawn(), _spawn("coder2", OTHER_SPAWN), _bind(OTHER_SPAWN)], _meta(), *JOINED),
    "07-bound-no-metadata": Cell([_spawn(), _bind()], None),
    "08-metadata-takes-another-spawns-name": Cell(
        [_spawn(), _spawn("victim", OTHER_SPAWN), _bind()], _meta("victim")),
    "09-unnamed-no-roster-row": Cell(SIBLING_BOUND, _meta(None, OTHER_SPAWN)),
    "10-unnamed-holding-an-orphan-spawn": Cell(
        [_spawn("ghost"), _bind()], _meta(None, OTHER_SPAWN)),
    "11-nested": Cell(SIBLING_BOUND, _meta(None, OTHER_SPAWN, spawnDepth=2)),
    "12-nested-claiming-a-roster-name": Cell(
        SIBLING_BOUND, _meta(NAME, OTHER_SPAWN, spawnDepth=2)),
    "13-no-roster-file-named-metadata": Cell(None, _meta()),
    "14-no-roster-file-no-metadata": Cell(None, None),
    "15-roster-unreadable": Cell([], _meta(), raw_lines=("not json",)),
    "16-team-config-present": Cell(
        [_spawn(), _bind(), _confirm()], _meta(), has_config=True),
    # The metadata names a spawn that the roster gives to another agent. A binding
    # joins by type and can be wrong; a confirmation comes from the lead's own call.
    "17-its-spawn-bound-to-another": Cell(SIBLING_BOUND, _meta(), *JOINED),
    "18-its-spawn-confirmed-for-another": Cell(SIBLING_CONFIRMED, _meta()),
    # Cell 05 while another teammate has its own confirmed spawn.
    "21-another-spawn-confirmed-for-another": Cell(
        [_spawn(), _spawn("coder2", OTHER_SPAWN), roster.confirm(OTHER_SPAWN, OTHER_AGENT, TYPE)],
        _meta(), *JOINED),
    # Cell 05 with the PACT: prefix on one side only.
    "19-unbound-namespaced-spawn-type": Cell(
        [roster.intent(OWN_SPAWN, NAME, NAMESPACED)], _meta(), *JOINED),
    "20-unbound-namespaced-frame-type": Cell(
        [_spawn()], _meta(), *JOINED, frame_type=NAMESPACED),
    # Cell 05 with one field of the spawn match broken in each.
    "join-control-spawn-depth": Cell([_spawn()], _meta(spawnDepth=2)),
    "join-control-frame-type": Cell([_spawn()], _meta(), frame_type="pact-frontend-coder"),
    "join-control-name": Cell([_spawn()], _meta("coder2")),
}
BOUND = "01-bound-metadata-agrees"
CONFIRMED = "02-confirmed-metadata-agrees"
UNBOUND = "05-unbound-metadata-matches-its-spawn"
DISPUTED = "06-bound-to-a-siblings-spawn"
each_cell = pytest.mark.parametrize("cell", CELLS.values(), ids=CELLS)


def _world(tmp_path, cell: Cell) -> World:
    world = World(tmp_path)
    config_file = world.config / "teams" / TEAM / "config.json"
    if not cell.has_config:
        config_file.unlink()
    assert config_file.exists() is cell.has_config
    if cell.records is not None:
        roster.write_roster(world.config, TEAM, cell.records, cell.raw_lines)
    if cell.meta is not None:
        cloud.write_metadata(world.config, LEAD_SID, AGENT, cell.meta)
    return world


def _stop(world: World, frame_type=TYPE, closing=POOR_CLOSING, jobs=(), **fields) -> dict:
    return cloud.subagent_stop(
        world.config, LEAD_SID, AGENT, frame_type,
        last_assistant_message=closing, background_tasks=list(jobs), **fields)


def _launch(world: World, job_id: str, agent_id: str = AGENT) -> None:
    """A background Bash call by this agent, recorded by the production hook."""
    frame = subagent_shell_launch_frame(job_id)
    frame.update(agent_id=agent_id, agent_type=TYPE,
                 transcript_path=cloud.lead_transcript(world.config, LEAD_SID))
    output(world.run(frame, script=TRACK_FILES))
    assert job_id in [r.get("harness_task_id") for r in world.records()], "launch not recorded"


def _traces(world: World) -> list:
    return [(t["role"], t["verdict"], t.get("ids", [])) for t in world.traces(LEAD_SID)]


# --------------------------------------------------------------------------
# The prose check and the role, per cell
# --------------------------------------------------------------------------


@each_cell
def test_only_a_teammate_skips_the_prose_check(tmp_path, cell):
    world = _world(tmp_path, cell)
    out = only_decision(run(world, _stop(world, cell.frame_type)))

    if cell.skips_prose:
        assert out == SUPPRESS
    else:
        assert out.get("decision") == "block" and PROSE_REFUSAL in out["reason"], out


@each_cell
def test_only_a_roster_backed_name_gives_the_teammate_role(tmp_path, cell):
    world = _world(tmp_path, cell)
    only_decision(run(world, _stop(world, cell.frame_type, GOOD_HANDOFF, [job("bother1")])))

    assert _traces(world) == [
        ("teammate", "allow_flagged", []) if cell.is_teammate
        else ("unresolved", "allow_role_unresolved", [])
    ]


def test_an_id_of_another_shape_is_not_matched_to_a_spawn(tmp_path):
    """Cell 05 for an agent_id that no roster record can hold."""
    world = _world(tmp_path, CELLS[UNBOUND])
    agent_id = f"a{NAME}-0123456789abcdef"
    cloud.write_metadata(world.config, LEAD_SID, agent_id, _meta())
    frame = cloud.subagent_stop(
        world.config, LEAD_SID, agent_id, TYPE, last_assistant_message=POOR_CLOSING)
    out = only_decision(run(world, frame))

    assert out.get("decision") == "block" and PROSE_REFUSAL in out["reason"], out


@pytest.mark.parametrize("agent_type", [LEAD_TYPE, "pact-orchestrator"])
@pytest.mark.parametrize("has_config", [False, True], ids=["cloud", "local"])
def test_the_orchestrators_own_type_skips_the_prose_check_only_in_the_cloud(
        tmp_path, has_config, agent_type):
    # No roster and no metadata, so nothing but the type can exempt the frame.
    world = _world(tmp_path, Cell(None, has_config=has_config))
    out = only_decision(run(world, _stop(world, agent_type)))

    if has_config:
        assert out.get("decision") == "block" and PROSE_REFUSAL in out["reason"], out
    else:
        assert out == SUPPRESS


@pytest.mark.parametrize("in_cloud, has_config, agent_type, checked", [
    (True, False, LEAD_TYPE, False),
    (True, False, "pact-orchestrator", False),
    (True, False, TYPE, True),
    (True, True, LEAD_TYPE, True),
    (False, False, LEAD_TYPE, True),
], ids=["cloud", "cloud-bare-type", "cloud-specialist", "cloud-with-config", "local-before-its-team"])
def test_the_orchestrators_own_type_needs_no_team_folder_in_the_cloud(
        tmp_path, monkeypatch, in_cloud, has_config, agent_type, checked):
    """Before the team folder exists, only the environment says it is a cloud session."""
    if in_cloud:
        monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    world = _world(tmp_path, Cell(None, has_config=has_config))
    if not has_config:
        shutil.rmtree(world.config / "teams" / TEAM)
    out = only_decision(run(world, _stop(world, agent_type)))

    if checked:
        assert out.get("decision") == "block" and PROSE_REFUSAL in out["reason"], out
    else:
        assert out == SUPPRESS


@pytest.mark.parametrize("team_folder", [True, False], ids=["team-folder", "no-team-folder"])
@pytest.mark.parametrize("meta, readable, checked", [
    (_meta(None, OTHER_SPAWN), True, True),
    (_meta(None, OTHER_SPAWN, spawnDepth=2), True, True),
    (_meta(None, OTHER_SPAWN), False, True),
    (None, True, False),
], ids=["spawned", "nested", "unreadable", "the-platforms-own-run"])
def test_a_dispatched_agent_of_the_orchestrators_type_keeps_the_prose_check(
        tmp_path, monkeypatch, team_folder, meta, readable, checked):
    """A dispatched agent has a metadata file; the platform's own run has none."""
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    world = _world(tmp_path, Cell(None, meta))
    if not readable:
        next(world.config.rglob(f"agent-{AGENT}.meta.json")).write_text("{", encoding="utf-8")
    if not team_folder:
        shutil.rmtree(world.config / "teams" / TEAM)
    out = only_decision(run(world, _stop(world, LEAD_TYPE)))

    if checked:
        assert out.get("decision") == "block" and PROSE_REFUSAL in out["reason"], out
    else:
        assert out == SUPPRESS


def test_a_stop_without_a_closing_text_is_accepted(tmp_path):
    """An agent that ends with no text sends a frame without the key."""
    world = _world(tmp_path, CELLS["09-unnamed-no-roster-row"])
    frame = _stop(world)
    del frame["last_assistant_message"]
    assert only_decision(run(world, frame)) == SUPPRESS


# --------------------------------------------------------------------------
# Background work. The closing text passes the prose check, so a block here
# can only be the background one.
# --------------------------------------------------------------------------


def test_a_teammate_is_blocked_over_its_own_unflagged_job(tmp_path):
    world = _world(tmp_path, CELLS[BOUND])
    world.add_task(7, NAME)
    _launch(world, "bown1")
    out = only_decision(run(world, _stop(world, closing=GOOD_HANDOFF, jobs=[job("bown1")])))

    assert out.get("decision") == "block" and BACKGROUND_REFUSAL in out["reason"], out
    assert "`bown1`" in out["reason"]
    assert _traces(world) == [("teammate", "block", ["bown1"])]
    assert world.told(LEAD_SID) == ["bown1"]


@pytest.mark.parametrize("task_folder", [TEAM, LEAD_SID], ids=["team-name", "session-id"])
def test_a_wait_on_the_teammates_own_task_covers_its_job(tmp_path, task_folder):
    world = _world(tmp_path, CELLS[BOUND])
    _launch(world, "bown1")
    world.add_task(7, NAME, wait=valid_wait())
    (world.config / "tasks" / TEAM).rename(world.config / "tasks" / task_folder)
    out = only_decision(run(world, _stop(world, closing=GOOD_HANDOFF, jobs=[job("bown1")])))

    assert out == SUPPRESS
    assert _traces(world) == [("teammate", "allow_flagged", [])]


def test_a_wait_on_someone_elses_task_does_not_cover_it(tmp_path):
    world = _world(tmp_path, CELLS[BOUND])
    _launch(world, "bown1")
    world.add_task(7, NAME)
    world.add_task(8, "coder2", wait=valid_wait())
    out = only_decision(run(world, _stop(world, closing=GOOD_HANDOFF, jobs=[job("bown1")])))

    assert out.get("decision") == "block" and "`bown1`" in out["reason"], out
    assert _traces(world) == [("teammate", "block", ["bown1"])]


def test_another_agents_job_is_not_charged_to_the_teammate(tmp_path):
    world = _world(tmp_path, CELLS[BOUND])
    world.add_task(7, NAME)
    _launch(world, "bown1")
    _launch(world, "bother1", OTHER_AGENT)
    jobs = [job("bother1"), job("bown1")]
    out = only_decision(run(world, _stop(world, closing=GOOD_HANDOFF, jobs=jobs)))

    assert out.get("decision") == "block" and "`bown1`" in out["reason"], out
    assert "`bother1`" not in out["reason"]
    assert _traces(world) == [("teammate", "block", ["bown1"])]


@pytest.mark.parametrize("name", [UNBOUND, DISPUTED])
def test_a_teammate_the_roster_cannot_name_is_not_blocked_over_its_job(tmp_path, name):
    world = _world(tmp_path, CELLS[name])
    world.add_task(7, NAME)
    _launch(world, "bown1")
    out = only_decision(run(world, _stop(world, closing=GOOD_HANDOFF, jobs=[job("bown1")])))

    assert out == SUPPRESS
    assert _traces(world) == [("unresolved", "allow_role_unresolved", [])]


def test_a_teammates_job_is_not_charged_to_the_lead(tmp_path):
    world = _world(tmp_path, CELLS[BOUND])
    _launch(world, "bown1")

    assert output(world.run(stop_frame(jobs=[job("bown1")], agent_type=LEAD_TYPE))) == SUPPRESS
    assert _traces(world) == [("lead", "allow_flagged", [])]


def test_stop_hook_active_warns_and_leaves_the_job_reportable(tmp_path):
    world = _world(tmp_path, CELLS[BOUND])
    world.add_task(7, NAME)
    _launch(world, "bown1")
    out = only_decision(run(world, _stop(
        world, closing=GOOD_HANDOFF, jobs=[job("bown1")], stop_hook_active=True)))

    assert "decision" not in out
    assert BACKGROUND_REFUSAL in out.get("systemMessage", ""), out
    assert _traces(world) == [("teammate", "allow_loop_guard", ["bown1"])]
    assert world.told(LEAD_SID) is None


def _wait(**fields) -> dict:
    return {**valid_wait(), **fields}


def _before_the_launch() -> str:
    return roster.iso(minutes_ago=10)


@pytest.mark.parametrize("others, verdict", [
    ([cloud.LEAD_WATCHER], "allow_flagged"), ([], "allow_no_job")], ids=["leads-watcher", "none"])
def test_the_agent_itself_and_the_leads_watcher_are_not_its_jobs(tmp_path, others, verdict):
    """A stop with no job of its own, with and without the lead's watcher running."""
    world = _world(tmp_path, CELLS[CONFIRMED])
    world.add_task(3, NAME)
    jobs = [cloud.own_entry(AGENT, TYPE), *others]

    assert only_decision(run(world, _stop(world, jobs=jobs))) == SUPPRESS
    assert _traces(world) == [("teammate", verdict, [])]
    assert [t["running"] for t in world.traces(LEAD_SID)] == [len(others)], "only a shell is counted"


@pytest.mark.parametrize("status, wait, blocked", [
    ("in_progress", _wait, False),
    ("in_progress", None, True),
    ("completed", _wait, False),
    ("completed", None, True),
    ("completed", lambda: _wait(covers_since=_before_the_launch()), True),
    ("completed", lambda: _wait(since="2026-12-29T04:46:16", covers_since=None), True),
], ids=["handoff-wait", "handoff-no-wait", "accepted-wait", "accepted-wait-cleared",
        "accepted-wait-from-before-the-launch", "accepted-wait-without-a-time-zone"])
def test_a_later_stop_with_its_own_job_running(tmp_path, status, wait, blocked):
    """A stop after the HANDOFF, and one after its acceptance."""
    world = _world(tmp_path, CELLS[CONFIRMED])
    _launch(world, "bown1")
    world.add_task(3, NAME, status=status, wait=wait and wait())
    frame = _stop(world, jobs=[cloud.own_entry(AGENT, TYPE), job("bown1")])

    first = only_decision(run(world, frame))
    second = only_decision(run(world, frame))

    if blocked:
        assert first.get("decision") == "block" and "`bown1`" in first["reason"], first
        assert AGENT not in first["reason"] and PROSE_REFUSAL not in first["reason"]
        verdicts = ["block", "allow_already_told"]
    else:
        assert first == SUPPRESS
        verdicts = ["allow_flagged", "allow_flagged"]
    assert second == SUPPRESS
    assert [(t["role"], t["verdict"], t["running"]) for t in world.traces(LEAD_SID)] == [
        ("teammate", verdict, 1) for verdict in verdicts]


@pytest.mark.parametrize("name, advised", [
    (BOUND, True), ("09-unnamed-no-roster-row", False)], ids=["teammate", "unnamed"])
def test_only_a_teammate_gets_the_launch_advisory(tmp_path, name, advised):
    world = _world(tmp_path, CELLS[name])
    frame = subagent_shell_launch_frame("unused")
    del frame["tool_response"]
    frame["tool_input"]["command"] = "npm run dev"  # a bare sleep is refused as filler
    frame.update(hook_event_name="PreToolUse", agent_id=AGENT, agent_type=TYPE,
                 transcript_path=cloud.lead_transcript(world.config, LEAD_SID))
    out = output(world.run(frame, script=HOOKS_DIR / "wait_filler_gate.py")) or {}

    assert ("additionalContext" in out.get("hookSpecificOutput", {})) is advised, out


@pytest.mark.parametrize("name, opening", [
    (BOUND, "As an in-process or cloud teammate,"),
    ("09-unnamed-no-roster-row", "As an Agent-tool subagent,"),
], ids=["teammate", "unnamed"])
def test_the_filler_wait_advice_fits_the_agent(tmp_path, name, opening):
    """The advice comes with the later denials, and the task folder has another name."""
    world = _world(tmp_path, CELLS[name])
    (world.config / "tasks" / TEAM).rename(world.config / "tasks" / LEAD_SID)
    frame = {
        "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "true"},
        "session_id": LEAD_SID, "agent_id": AGENT, "agent_type": TYPE, "cwd": str(world.project),
        "transcript_path": cloud.lead_transcript(world.config, LEAD_SID),
    }
    for _ in range(4):
        proc = world.run(frame, script=HOOKS_DIR / "wait_filler_gate.py")
    reason = json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecisionReason"]

    assert proc.returncode == 2 and opening in reason, reason


# --------------------------------------------------------------------------
# One teammate from its spawn to its second turn end, each step through its hook
# --------------------------------------------------------------------------


def test_a_teammate_from_spawn_to_second_turn_end(tmp_path, monkeypatch):
    """The first turn ends before the lead's Agent call returns, so the roster
    holds only the binding then; the confirmation arrives between the two."""
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(HOOKS_DIR.parent))
    world = _world(tmp_path, Cell(None))
    world.add_task(7, NAME)
    in_this_session = {
        "session_id": LEAD_SID,
        "transcript_path": cloud.lead_transcript(world.config, LEAD_SID),
        "cwd": str(world.project),
    }

    def step(frame, script):
        output(world.run({**frame, **in_this_session}, script=HOOKS_DIR / script))
        return [r["k"] for r in roster.read_roster(world.config, TEAM)]

    spawn = roster.pre_agent_frame(world.config, OWN_SPAWN, NAME, NAMESPACED)
    assert step(spawn, "dispatch_gate.py") == ["intent"]
    start = roster.subagent_start_frame(world.config, AGENT, TYPE)
    assert step(start, "roster_writer.py") == ["intent", "bind"]
    cloud.write_metadata(world.config, LEAD_SID, AGENT, _meta())
    _launch(world, "bown1")

    first = only_decision(run(world, _stop(world, jobs=[job("bown1")])))
    assert first.get("decision") == "block" and "`bown1`" in first["reason"], first
    assert PROSE_REFUSAL not in first["reason"]

    world.add_task(7, NAME, wait=valid_wait())
    confirm = roster.post_agent_frame(world.config, OWN_SPAWN, AGENT, TYPE)
    assert step(confirm, "roster_writer.py") == ["intent", "bind", "confirm"]

    assert only_decision(run(world, _stop(world, jobs=[job("bown1")]))) == SUPPRESS
    assert _traces(world) == [
        ("teammate", "block", ["bown1"]), ("teammate", "allow_flagged", [])]


# --------------------------------------------------------------------------
# The same cells, function by function
# --------------------------------------------------------------------------


@pytest.fixture
def stopped(tmp_path, monkeypatch):
    """Build a cell's world for this process and return its stop frame."""

    def build(cell: Cell) -> dict:
        world = _world(tmp_path, cell)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(world.config))
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(world.project))
        cloud_roster.clear_load_cache()
        frame = _stop(world, cell.frame_type)
        pact_context.init(frame)
        assert pact_context.get_team_name() == TEAM
        return frame

    yield build
    cloud_roster.clear_load_cache()


@each_cell
def test_teammate_identity_per_cell(stopped, cell):
    assert turn_end_gate.teammate_identity(stopped(cell), TEAM) == (NAME if cell.is_teammate else "")


@each_cell
def test_resolve_role_per_cell(stopped, cell):
    expected = ("teammate", NAME, TEAM) if cell.is_teammate else ("unresolved", "", TEAM)
    assert turn_end_gate.resolve_role(stopped(cell)) == expected


@each_cell
def test_teammate_launch_name_per_cell(stopped, cell):
    # The name is read from fields a launch frame has too.
    assert background_work.teammate_launch_name(stopped(cell), TEAM) == (
        NAME if cell.is_teammate else "")


@pytest.mark.parametrize("row_name", [AGENT, NAME], ids=["agent-id", "member-name"])
def test_a_row_with_an_unknown_owner_role_is_charged_to_nobody(stopped, monkeypatch, row_name):
    row = {"agent_name": row_name, "owner_role": "other", "harness_task_id": "bown1",
           "session_id": LEAD_SID, "task_ids": [], "registered_at": roster.iso()}
    # Reading the file drops an unknown role, so the row is handed to the gate directly.
    monkeypatch.setattr(background_work, "load_records_for_discharge", lambda _team: [row])
    verdict = turn_end_gate.evaluate({**stopped(CELLS[BOUND]), "background_tasks": [job("bown1")]})

    assert verdict is not None
    assert (verdict.role, verdict.verdict) == ("teammate", "allow_flagged")


@each_cell
def test_is_teammate_frame_per_cell(stopped, cell):
    assert validate_handoff._is_teammate_frame(stopped(cell)) is cell.skips_prose


def test_an_error_while_identifying_the_agent_keeps_the_prose_check(stopped, monkeypatch):
    frame = stopped(CELLS["09-unnamed-no-roster-row"])

    def fail(*_args, **_kwargs):
        raise OSError("unreadable")

    monkeypatch.setattr(pact_context, "get_team_name", fail)
    assert validate_handoff._is_teammate_frame(frame) is False
