"""
A launch that finds work in flight surfaces a resumption claim.

A plain resume in the middle of a workflow left no record that the session
was resuming one: the resumption marker was written only when a pause or
refresh claim surfaced. The secretary keys its Working Memory hold on that
marker, so it rebuilt the block in the middle of the feature. A launch
(``startup`` or ``resume``) now also surfaces a claim when the previous
session's journal holds a workflow phase that started and never finished, or
its recorded team's task store holds in-progress tasks. A compaction or a
clear never does, a pause or refresh claim still wins, and a previous session
that is still live is never read as finished work.

session_init.main() runs in process over the real path derivations
(tests/fixtures/team_split.py); the marker is read back from the journal.

Counter-tests, measured by source-only mutation in a scratch copy
(cardinality of this file's run, 14 cases):
  remove the in-flight arm -> 7 failed
  treat a /clear as a launch -> 1 failed (the measured clear shape)
  drop the ended-predecessor check -> 1 failed
  read the recorded team after this launch rewrote it -> 1 failed
  let the in-flight claim outrank a refresh claim -> 1 failed
  ignore unfinished phases -> 3 failed
  keep open phases across a consolidation -> 1 failed
  compare the own dir by raw string -> 1 failed
  call the first-prompt check without launch=True -> 1 failed
"""

import io
import json
import re
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from fixtures.role_frames import (
    captured_compaction_lead_sessionstart,
    captured_lead_userpromptsubmit_qualified,
)
from fixtures.team_split import (
    NEW_SID,
    NEW_TEAM,
    OLD_SID,
    OLD_TEAM,
    SECOND_TEAM,
    clear_frame,
    clear_world,
    read_journal,
    reset_context_module,
    recorded_team,
    run_hook,
    seed_team,
    saved_team_name,
    split_world,
    write_context_file,
    write_task,
)

import session_init

_CLAIM = "Work was in progress"
_IN_FLIGHT = [
    {"id": "215", "status": "in_progress", "owner": "coder-a"},
    {"id": "202", "status": "in_progress", "owner": "auditor"},
    {"id": "201", "status": "completed", "owner": "preparer"},
]
_DONE = [{"id": "201", "status": "completed", "owner": "preparer"}]
_STARTUP_SID = "dddd2222-3333-4444-8555-666677778888"
_CHECK = (" Before you resume one of these tasks, check it: it can belong to another session, or can "
          "already have been re-created and finished under another team. When it is this session's "
          "and unfinished but `TaskList` does not show it, create it again.")
_CHECK_EARLIER = (" Before you resume one of these tasks, check it: it can belong to a session other than the "
                  "earlier one, or can already have been re-created and finished under another team. When it "
                  "is the earlier session's and unfinished but `TaskList` does not show it, create it again.")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _frame(world, source, session_id=OLD_SID):
    frame = captured_compaction_lead_sessionstart()
    frame.update(session_id=session_id, cwd=str(world.project_dir),
                 source=source)
    return frame


def _run(monkeypatch, world, frame):
    monkeypatch.chdir(world.project_dir)
    reset_context_module()
    with patch("sys.stdin", io.StringIO(json.dumps(frame))), \
         patch("sys.stdout", new_callable=io.StringIO) as out:
        with pytest.raises(SystemExit) as exc:
            session_init.main()
    assert exc.value.code == 0
    reset_context_module()
    return json.loads(out.getvalue()).get("hookSpecificOutput", {}).get(
        "additionalContext", "")


def _claimed_ids(context):
    """The task ids the claim names, read from its own clause: a bare
    substring check also matches the digits in the test's tmp paths."""
    found = re.search(r"in-progress tasks ([\d, ]+) in `tasks/", context)
    return set(found.group(1).split(", ")) if found else set()


def _named(context, own=True):
    """The parts of the claim's task list, one per folder. The request to check
    the tasks follows the list, once and the same for all of them. The claim of
    another session never calls that session "this session"."""
    found = re.search(r"Work was in progress when (.+?) last ran: .*?in-progress tasks (.+?)\. "
                      r"Treat this as a resume\.(.*)", context)
    if not found:
        return set()
    assert found.group(1) == ("this session" if own else "the earlier session")
    assert found.group(3) == (_CHECK if own else _CHECK_EARLIER)
    parts = found.group(2).split(" and ")
    folders = [part.split(" in ")[1] for part in parts]
    assert len(folders) == len(set(folders)), f"a folder is named twice: {parts}"
    return set(parts)


def _append(session_dir, event):
    with open(session_dir / "session-journal.jsonl", "a", encoding="utf-8") as journal:
        journal.write(json.dumps({"v": 1, "ts": _now(), **event}) + "\n")


def _end(session_dir):
    _append(session_dir, {"type": "session_end"})


def _surfaced(session_dir):
    return [e for e in read_journal(session_dir)
            if e.get("type") == "session_resumption_surfaced"]


def _world(tmp_path, monkeypatch, *, old_tasks=(), journal=None, **kw):
    """The session recorded OLD and ran its work there; the CLAUDE.md
    session block names this session's dir, so a resume reads it back."""
    if journal is None:
        journal = ("task_metadata_snapshot", "session_end")
    return split_world(tmp_path, monkeypatch, saved_team=OLD_TEAM,
                       old_tasks=old_tasks, journal=journal, claude_md=True,
                       live_store_aged=True, **kw)


def test_a_resume_with_in_progress_tasks_surfaces_a_claim(tmp_path,
                                                          monkeypatch):
    """The recorded team's store holds in-progress tasks: the resume names
    them, and the resumption marker is journaled."""
    world = _world(tmp_path, monkeypatch, old_tasks=_IN_FLIGHT)
    context = _run(monkeypatch, world, _frame(world, "resume"))
    assert _CLAIM in context
    assert _claimed_ids(context) == {"202", "215"}
    assert len(_surfaced(world.session_dir)) == 1


def test_the_own_dir_is_recognised_through_another_spelling(tmp_path,
                                                            monkeypatch):
    """The CLAUDE.md block names this session's dir through a symlinked
    parent, so its spelling differs from the dir the context module derives.
    It is still this session's own dir: the claim names the recorded team's
    in-progress tasks rather than being refused as a live predecessor's."""
    from fixtures.team_split import write_session_block
    world = _world(tmp_path, monkeypatch, old_tasks=_IN_FLIGHT)
    link = tmp_path / "config-link"
    link.symlink_to(world.root, target_is_directory=True)
    spelled = link / world.session_dir.relative_to(world.root)
    assert str(spelled) != str(world.session_dir)
    write_session_block(OLD_SID, OLD_TEAM, spelled, world.plugin_root)
    context = _run(monkeypatch, world, _frame(world, "resume"))
    assert _CLAIM in context and f"tasks/{OLD_TEAM}/" in context
    assert len(_surfaced(world.session_dir)) == 1


def test_a_resume_with_an_unfinished_phase_surfaces_a_claim(tmp_path,
                                                            monkeypatch):
    """A phase started and never finished, no in-progress task: the resume
    still surfaces a claim."""
    journal = ("task_metadata_snapshot",
               {"type": "phase_transition", "phase": "CODE", "status": "started"},
               "session_end")
    world = _world(tmp_path, monkeypatch, old_tasks=_DONE, journal=journal)
    context = _run(monkeypatch, world, _frame(world, "resume"))
    assert _CLAIM in context
    assert len(_surfaced(world.session_dir)) == 1


def test_a_finished_phase_surfaces_nothing(tmp_path, monkeypatch):
    """Control for the cell above: the same phase completed later."""
    journal = ("task_metadata_snapshot",
               {"type": "phase_transition", "phase": "CODE", "status": "started"},
               {"type": "phase_transition", "phase": "CODE", "status": "completed"},
               "session_end")
    world = _world(tmp_path, monkeypatch, old_tasks=_DONE, journal=journal)
    context = _run(monkeypatch, world, _frame(world, "resume"))
    assert _CLAIM not in context
    assert _surfaced(world.session_dir) == []


def test_a_phase_open_before_a_consolidation_surfaces_nothing(tmp_path,
                                                              monkeypatch):
    """A phase started, and the session consolidated after it (a wrap-up or
    a refresh): the workflow was closed out, so the launch claims nothing."""
    journal = ("task_metadata_snapshot",
               {"type": "phase_transition", "phase": "CODE", "status": "started"},
               "session_consolidated",
               "session_end")
    world = _world(tmp_path, monkeypatch, old_tasks=_DONE, journal=journal)
    context = _run(monkeypatch, world, _frame(world, "resume"))
    assert _CLAIM not in context
    assert _surfaced(world.session_dir) == []


def test_the_first_prompt_also_surfaces_a_predecessors_work(tmp_path,
                                                            monkeypatch):
    """When SessionStart recorded nothing, the first lead prompt records the
    session and reads the predecessor the CLAUDE.md block names. An ended
    predecessor with an unfinished phase is claimed there too, and the
    marker lands in the new session's journal."""
    import bootstrap_prompt_gate
    journal = (
        {"type": "session_start", "session_id": OLD_SID, "project_dir": "p",
         "source": "startup"},
        {"type": "phase_transition", "phase": "CODE", "status": "started"},
        "session_end")
    world = _world(tmp_path, monkeypatch, old_tasks=_DONE, journal=journal)
    own_dir = world.session_dir.parent / _STARTUP_SID
    own_dir.mkdir(parents=True)
    monkeypatch.chdir(world.project_dir)
    reset_context_module()
    text = bootstrap_prompt_gate._record_unrecorded_lead(
        {"session_id": _STARTUP_SID, "agent_type": "PACT:pact-orchestrator"},
        str(own_dir))
    reset_context_module()
    assert _CLAIM in text
    assert len(_surfaced(own_dir)) == 1


def test_the_first_prompt_reads_this_sessions_own_work_behind_an_empty_session(tmp_path, monkeypatch):
    """This session ran, another one started after it and did nothing, and this
    one resumes with its session dir removed in between. The block names the empty
    session, whose recorded predecessor is this one."""
    import bootstrap_prompt_gate
    world = _world(tmp_path, monkeypatch, old_tasks=_DONE, journal=("session_end",))
    own_dir = world.session_dir.parent / _STARTUP_SID
    own_dir.mkdir(parents=True)
    (world.session_dir / "session-journal.jsonl").unlink()
    _append(world.session_dir, {"type": "session_start", "session_id": OLD_SID, "project_dir": "p",
                                "source": "startup", "prev_session_dir": str(own_dir)})
    _end(world.session_dir)
    folder = f"session-{_STARTUP_SID[:8]}"
    (world.tasks / folder).mkdir()
    write_task(world.tasks / folder, {"id": "202", "status": "in_progress"})
    monkeypatch.chdir(world.project_dir)
    reset_context_module()
    text = bootstrap_prompt_gate._record_unrecorded_lead(
        {"session_id": _STARTUP_SID, "agent_type": "PACT:pact-orchestrator"}, str(own_dir))
    reset_context_module()
    assert _named(text) == {f"202 in `tasks/{folder}/`"}


def test_a_resume_with_no_work_in_flight_surfaces_nothing(tmp_path,
                                                          monkeypatch):
    world = _world(tmp_path, monkeypatch, old_tasks=_DONE)
    context = _run(monkeypatch, world, _frame(world, "resume"))
    assert _CLAIM not in context
    assert _surfaced(world.session_dir) == []


def test_a_compaction_never_surfaces_the_claim(tmp_path, monkeypatch):
    """Work in flight, but the session did not launch: no claim."""
    world = _world(tmp_path, monkeypatch, old_tasks=_IN_FLIGHT)
    context = _run(monkeypatch, world, _frame(world, "compact"))
    assert _CLAIM not in context
    assert _surfaced(world.session_dir) == []


@pytest.mark.parametrize("source,claimed", [("clear", False), ("startup", True)])
def test_a_clear_never_surfaces_the_work_of_the_session_it_replaced(
        tmp_path, monkeypatch, source, claimed):
    """The measured clear shape: a new session id and dir, after a session
    that ended with tasks in flight in its recorded team's store. A /clear
    is not a launch, so it claims nothing; a startup in the same place does
    (the control)."""
    world = clear_world(tmp_path, monkeypatch, prev_team=OLD_TEAM,
                        old_tasks=_IN_FLIGHT, live_store_aged=True)
    frame = clear_frame(world, captured_compaction_lead_sessionstart)
    frame["source"] = source
    context = run_hook(world, "session_init", frame)
    assert (_CLAIM in context) is claimed
    assert (len(_surfaced(world.clear_dir)) == 1) is claimed


def test_the_claim_reads_the_team_recorded_before_this_launch(tmp_path,
                                                              monkeypatch):
    """The launch realigns the record to the live team, whose store is empty;
    the in-progress tasks sit in the team recorded before the launch, and the
    claim names them."""
    world = split_world(tmp_path, monkeypatch, saved_team=OLD_TEAM,
                        old_tasks=_IN_FLIGHT, claude_md=True,
                        foreign="foreign-cwd")
    context = _run(monkeypatch, world, _frame(world, "resume"))
    assert saved_team_name(world) == NEW_TEAM, (
        "precondition: this launch realigned the record")
    assert _CLAIM in context and _claimed_ids(context) == {"202", "215"}


@pytest.mark.parametrize("folder", [OLD_TEAM, OLD_SID], ids=["default-team", "session-id"])
@pytest.mark.parametrize("own", [True, False], ids=["own-session", "another-session"])
def test_the_folders_named_for_the_sessions_id_are_read(tmp_path, monkeypatch, own, folder):
    """The record names another team, and no config names the session as lead:
    only its id leads to its own folders. That holds for a resume, and for the
    startup of a new session that takes over the work."""
    world = _world(tmp_path, monkeypatch, live_team=None)
    write_context_file(OLD_SID, NEW_TEAM, world.project_dir, world.plugin_root)
    (world.tasks / folder).mkdir()
    write_task(world.tasks / folder, {"id": "202", "status": "in_progress"})
    frame = (_frame(world, "resume") if own
             else _frame(world, "startup", session_id=_STARTUP_SID))
    assert _named(_run(monkeypatch, world, frame), own) == {f"202 in `tasks/{folder}/`"}


@pytest.mark.parametrize("cloud, live_lead, holding", [
    (False, NEW_SID, [OLD_SID]),
    (False, OLD_SID, [OLD_SID]),
    (True, None, [OLD_SID]),
    (True, None, [OLD_TEAM, OLD_SID]),
    (False, OLD_SID, [NEW_TEAM]),
    (False, OLD_SID, [OLD_TEAM, NEW_TEAM]),
    (False, OLD_SID, [OLD_TEAM, NEW_TEAM, OLD_SID]),
], ids=["replaced-team-id-folder", "own-lead-id-folder", "cloud-id-folder", "cloud-saved-and-id",
        "current-team-folder", "saved-and-current", "all-three"])
def test_a_resume_that_moves_the_record_names_each_own_folder_with_work(
        tmp_path, monkeypatch, cloud, live_lead, holding):
    """The launch moves the record off the saved team. The session's tasks can
    sit in the saved team's folder, the current team's or the session id's:
    each one that holds in-progress tasks is named with its own ids."""
    if cloud:
        monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    world = split_world(tmp_path, monkeypatch, saved_team=OLD_TEAM, claude_md=True,
                        live_team=NEW_TEAM if live_lead else None, live_lead_sid=live_lead,
                        foreign="foreign-cwd", foreign_tasks=_IN_FLIGHT)
    for n, folder in enumerate(holding):
        (world.tasks / folder).mkdir(exist_ok=True)
        write_task(world.tasks / folder, {"id": str(301 + n), "status": "in_progress"})
    context = _run(monkeypatch, world, _frame(world, "resume"))
    assert saved_team_name(world) == (OLD_SID if cloud else NEW_TEAM), "precondition"
    assert _named(context) == {f"{301 + n} in `tasks/{f}/`" for n, f in enumerate(holding)}


@pytest.mark.parametrize("own_folder", [None, OLD_TEAM, OLD_SID],
                         ids=["in-the-new-team-only", "default-team", "session-id"])
def test_every_resume_names_a_team_led_by_another_session(
        tmp_path, monkeypatch, own_folder):
    """The live team can be this session's, provisioned at the resume, or another
    session's: its config names another lead in both cases. So each resume names
    its tasks. The record moves to the live team and back, and no resume loses
    either."""
    world = split_world(tmp_path, monkeypatch, saved_team=OLD_TEAM, claude_md=True,
                        live_team=NEW_TEAM, live_lead_sid=NEW_SID,
                        live_tasks=[{"id": "301", "status": "in_progress"}])
    parts = {f"301 in `tasks/{NEW_TEAM}/`"}
    if own_folder:
        (world.tasks / own_folder).mkdir(exist_ok=True)
        write_task(world.tasks / own_folder, {"id": "202", "status": "in_progress"})
        parts.add(f"202 in `tasks/{own_folder}/`")
    records = []
    for _ in range(3):
        context = _run(monkeypatch, world, _frame(world, "resume"))
        assert _named(context) == parts
        records.append(saved_team_name(world))
        _end(world.session_dir)
    assert records == [NEW_TEAM, OLD_TEAM, OLD_TEAM], "precondition: the record moves"


@pytest.mark.parametrize("source", ["resume", "startup"])
def test_the_team_kept_through_a_clear_is_named_after_it(tmp_path, monkeypatch, source):
    """A /clear gives the session a new id and keeps its team, whose config still
    names the earlier id."""
    world = clear_world(tmp_path, monkeypatch, prev_team=NEW_TEAM, live_team=NEW_TEAM,
                        live_lead_sid=OLD_SID,
                        live_tasks=[{"id": "301", "status": "in_progress"}])
    run_hook(world, "session_init", clear_frame(world, captured_compaction_lead_sessionstart))
    # Work after the clear, so that the claim is this session's, not the earlier one's.
    _append(world.clear_dir, {"type": "task_metadata_snapshot", "task_id": "17", "metadata": {}})
    for _ in range(3 if source == "resume" else 1):
        _end(world.clear_dir)
        frame = clear_frame(world, captured_compaction_lead_sessionstart)
        frame.update(source=source,
                     session_id=world.clear_sid if source == "resume" else _STARTUP_SID)
        context = run_hook(world, "session_init", frame)
        assert _named(context, source == "resume") == {f"301 in `tasks/{NEW_TEAM}/`"}


def test_a_startup_reads_the_team_whose_config_names_the_predecessor_as_lead(tmp_path, monkeypatch):
    """The predecessor never recorded that team; a resume would, at its start."""
    world = split_world(tmp_path, monkeypatch, saved_team=OLD_TEAM, claude_md=True,
                        live_team=NEW_TEAM, live_lead_sid=OLD_SID,
                        live_tasks=[{"id": "301", "status": "in_progress"}])
    context = _run(monkeypatch, world, _frame(world, "startup", session_id=_STARTUP_SID))
    assert _named(context, own=False) == {f"301 in `tasks/{NEW_TEAM}/`"}


@pytest.mark.parametrize("event", [
    {"type": "team_realigned", "from": NEW_TEAM, "to": OLD_TEAM},
    {"type": "team_realigned", "from": OLD_TEAM, "to": NEW_TEAM},
    {"type": "session_start", "team": NEW_TEAM, "source": "startup"},
    {"type": "session_start", "team": OLD_TEAM, "saved_team": NEW_TEAM, "source": "resume"},
], ids=["realigned-from", "realigned-to", "start", "start-saved"])
def test_a_team_that_only_the_journal_still_names_is_read(tmp_path, monkeypatch, event):
    world = _world(tmp_path, monkeypatch, live_team=None, journal=(event, "session_end"))
    (world.tasks / NEW_TEAM).mkdir()
    write_task(world.tasks / NEW_TEAM, {"id": "301", "status": "in_progress"})
    context = _run(monkeypatch, world, _frame(world, "resume"))
    assert _named(context) == {f"301 in `tasks/{NEW_TEAM}/`"}


def _prompt(world, sid):
    """A lead prompt: the marker writer moves the record to the live team."""
    frame = captured_lead_userpromptsubmit_qualified()
    frame.update(session_id=sid, cwd=str(world.project_dir))
    run_hook(world, "bootstrap_marker_writer", frame)


@pytest.mark.parametrize("first", ["cleared", "nothing-made", "id-folder"])
@pytest.mark.parametrize("resumes", [0, 3])
def test_no_later_launch_loses_a_task_of_a_team_the_session_moved_to(tmp_path, monkeypatch, first, resumes):
    """The first team never had a config or a folder of its name, so the move to
    the team of the resume writes no event. The next resume moves the record
    back, and only its start event still names that team. A new session that
    takes over is told too, with no resume in between or with several."""
    if first == "cleared":
        world = clear_world(tmp_path, monkeypatch, prev_team=OLD_TEAM, live_team=None)
        sid, session_dir = world.clear_sid, world.clear_dir
        run_hook(world, "session_init", clear_frame(world, captured_compaction_lead_sessionstart))
        _end(session_dir)
    else:
        world = _world(tmp_path, monkeypatch, live_team=None, journal=(
            {"type": "session_start", "session_id": OLD_SID, "project_dir": "p",
             "team": OLD_TEAM, "source": "startup"}, "session_end"))
        sid, session_dir = OLD_SID, world.session_dir
    expected = {f"301 in `tasks/{NEW_TEAM}/`"}
    if first == "id-folder":
        (world.tasks / sid).mkdir()
        write_task(world.tasks / sid, {"id": "202", "status": "in_progress"})
        expected.add(f"202 in `tasks/{sid}/`")

    def launch(source, session_id=sid):
        context = run_hook(world, "session_init", _frame(world, source, session_id=session_id))
        return _named(context, source == "resume")

    launch("resume")
    seed_team(world.root, NEW_TEAM, lead_sid=NEW_SID, lead_cwd=str(world.project_dir),
              joined_at_ms=int(datetime.now(timezone.utc).timestamp() * 1000),
              tasks=[{"id": "301", "status": "in_progress"}])
    _prompt(world, sid)
    assert recorded_team(session_dir) == NEW_TEAM, "precondition: the record moved"
    assert "team_realigned" not in {e["type"] for e in read_journal(session_dir)}, "precondition"
    _append(session_dir, {"type": "task_metadata_snapshot", "task_id": "301", "metadata": {}})
    _end(session_dir)
    # A clean end of the resumed process removes the team's config.
    (world.teams / NEW_TEAM / "config.json").unlink()
    for _ in range(resumes):
        assert launch("resume") == expected
        _end(session_dir)
    assert (recorded_team(session_dir) == NEW_TEAM) is (resumes == 0), "precondition: the record moved back"
    assert launch("startup", _STARTUP_SID) == expected


def test_a_startup_never_reports_its_own_folders_as_the_predecessors(tmp_path, monkeypatch):
    """The predecessor left an open phase and no task; the tasks under the new
    session's id and team are not the predecessor's."""
    world = _world(tmp_path, monkeypatch, old_tasks=_DONE, journal=(
        {"type": "phase_transition", "phase": "CODE", "status": "started"}, "session_end"))
    for folder in (_STARTUP_SID, f"session-{_STARTUP_SID[:8]}"):
        (world.tasks / folder).mkdir()
        write_task(world.tasks / folder, _IN_FLIGHT[0])
    context = _run(monkeypatch, world, _frame(world, "startup", session_id=_STARTUP_SID))
    assert f"in-progress tasks none in `tasks/{OLD_TEAM}/`. Treat this as a resume." in context
    assert "Work was in progress when the earlier session last ran: " in context
    assert "check it: " not in context, "there is no task to check"


def test_a_refresh_claim_wins_over_work_in_flight(tmp_path, monkeypatch):
    """A refresh claim and in-progress tasks: the refresh claim surfaces and
    the in-flight claim does not, so a session gets one resumption prompt."""
    journal = ("task_metadata_snapshot",
               {"type": "session_refreshed", "ts": _now(),
                "consolidation_completed": True, "halt_active": False,
                "feature_subject": "the refreshed feature"},
               "session_end")
    world = _world(tmp_path, monkeypatch, old_tasks=_IN_FLIGHT, journal=journal)
    context = _run(monkeypatch, world, _frame(world, "resume"))
    assert "the refreshed feature" in context
    assert _CLAIM not in context


_NO_FILE_LEFT = (" No task file of the earlier session is left, so its tasks cannot be checked: before you "
                 "resume, ask the user whether a HALT or other work of that session is still open.")


def _emptied(folder):
    """A store as a session's end can leave it: the folder without its task files."""
    folder.mkdir(exist_ok=True)
    for name in (".lock", ".highwatermark"):
        (folder / name).write_text("7", encoding="utf-8")


def _refresh_journal(claim, *first):
    refreshed = {"type": "session_refreshed", "ts": _now(), "consolidation_completed": True,
                 "halt_active": claim == "halt", "halt_task_ids": ["7"]}
    paused = {"type": "session_paused", "ts": "no-time", "pr_number": 5, "branch": "b",
              "worktree_path": "/w", "consolidation_completed": True}
    return (*first, "task_metadata_snapshot", refreshed, *([paused] if claim == "conflict" else []),
            "session_end")


def _assert_folder_note(context, claim, own, named):
    """`named`: the folders the claim must name, or None when the claim must say
    that no task file is left. A claim that does not mention `TaskList` has no note."""
    assert "Refreshed workstream detected" in context
    assert ("HALT/algedonic" in context, "CONFLICT" in context) == (claim == "halt", claim == "conflict")
    whose = "this session" if own else "the earlier session"
    note = _NO_FILE_LEFT if named is None else (
        f" `TaskList` can leave out {whose}'s tasks: read the task files in "
        + " and ".join(f"`tasks/{f}/`" for f in named) + " too.") if named else ""
    if claim == "no-task-list":
        note = ""
    assert not note or context.count(note) == 1, context
    assert ("can leave out" in context, "No task file" in context) == (
        "can leave out" in note, "No task file" in note), context


@pytest.mark.parametrize("claim", ["halt", "conflict", "no-task-list"])
@pytest.mark.parametrize("source, moved, folders, emptied, named", [
    ("resume", True, [OLD_TEAM, OLD_SID], [], [OLD_TEAM, OLD_SID]),
    ("compact", True, [OLD_TEAM], [], [OLD_TEAM]),
    ("resume", True, [], [], []),
    ("resume", True, [], [OLD_TEAM], []),
    ("resume", True, [OLD_SID], [OLD_TEAM], [OLD_SID]),
    ("resume", False, [OLD_TEAM], [], []),
    ("resume", False, [OLD_SID], [], []),
    ("resume", False, [], [], []),
    ("startup", False, [OLD_TEAM, OLD_SID], [], [OLD_TEAM, OLD_SID]),
    ("startup", False, [], [], None),
    ("startup", False, [], [OLD_TEAM], None),
    ("startup", False, [OLD_SID], [OLD_TEAM], [OLD_SID]),
    ("clear", False, [OLD_TEAM], [], [OLD_TEAM]),
    ("clear", False, [], [], None),
    ("clear", False, [], [OLD_TEAM], None),
], ids=["own-after-a-move", "own-compaction-after-a-move", "own-moved-and-old-folder-gone",
        "own-moved-and-old-folder-emptied", "own-one-folder-emptied", "own-one-team",
        "own-store-named-for-the-id", "own-no-folder", "another-session", "another-session-no-folder",
        "another-session-folder-emptied", "another-session-one-folder-emptied",
        "clear", "clear-no-folder", "clear-folder-emptied"])
def test_a_claim_that_sends_the_lead_to_task_list_names_the_folders_it_leaves_out(
        tmp_path, monkeypatch, source, moved, folders, emptied, named, claim):
    """`TaskList` shows one folder, the current team's, so an open HALT in another
    folder of the claim's session would look resolved. The HALT task here is
    pending: a folder counts when it holds a task file, whatever its status."""
    realigned = [{"type": "team_realigned", "from": OLD_TEAM, "to": NEW_TEAM}] if source == "compact" else []
    world = split_world(tmp_path, monkeypatch, saved_team=NEW_TEAM if source == "compact" else OLD_TEAM,
                        live_team=NEW_TEAM if moved else None, live_lead_sid=OLD_SID, claude_md=True,
                        journal=_refresh_journal(claim, *realigned))
    for folder in folders:
        (world.tasks / folder).mkdir()
        write_task(world.tasks / folder, {"id": "7", "status": "pending"})
    for folder in emptied:
        _emptied(world.tasks / folder)
    monkeypatch.setattr("shared.session_resume._check_pr_state", lambda _: "OPEN")
    own = source in ("resume", "compact")
    context = _run(monkeypatch, world, _frame(world, source, session_id=OLD_SID if own else _STARTUP_SID))
    if own:
        assert saved_team_name(world) == (NEW_TEAM if moved else OLD_TEAM), "precondition"
    assert (world.tasks / NEW_TEAM).is_dir() is moved, "precondition: the current team's folder"
    _assert_folder_note(context, claim, own, named)


@pytest.mark.parametrize("own", [True, False], ids=["own-session", "another-session"])
def test_the_note_names_a_team_that_only_the_record_names(tmp_path, monkeypatch, own):
    """The record before this launch for the session's own claim, the context file
    for another session's. No journal event and no config names the team. Its one
    task file cannot be parsed: it is still there to be read."""
    from shared.session_resume import check_resume_state
    world = split_world(tmp_path, monkeypatch, saved_team=NEW_TEAM if own else SECOND_TEAM, live_team=None,
                        journal=_refresh_journal("halt"))
    (world.tasks / SECOND_TEAM).mkdir()
    (world.tasks / SECOND_TEAM / "7.json").write_text("{", encoding="utf-8")
    reader = world.session_dir if own else world.session_dir.parent / _STARTUP_SID
    claim = check_resume_state(str(world.session_dir), own_session_dir=str(reader),
                               own_saved_team=SECOND_TEAM if own else NEW_TEAM)
    _assert_folder_note(claim, "halt", own, [SECOND_TEAM])


@pytest.mark.parametrize("claim", ["halt", "conflict"])
@pytest.mark.parametrize("shared, extra, named", [
    (True, None, []), (True, "emptied", []), (True, "task", [OLD_SID]), (False, None, None), (False, "task", [OLD_SID]),
], ids=["shared-folder-only", "id-folder-emptied", "id-folder-too", "shared-folder-emptied",
        "shared-folder-emptied-id-folder-too"])
def test_after_a_clear_the_shared_teams_folder_is_not_named(tmp_path, monkeypatch, shared, extra, named, claim):
    """A /clear keeps the team, so `TaskList` still shows the earlier session's folder."""
    world = clear_world(tmp_path, monkeypatch, prev_team=NEW_TEAM, live_team=NEW_TEAM, live_lead_sid=OLD_SID,
                        live_tasks=[{"id": "7", "status": "pending"}] if shared else [],
                        prev_journal=_refresh_journal(claim))
    if not shared:
        _emptied(world.tasks / NEW_TEAM)
    if extra == "task":
        (world.tasks / OLD_SID).mkdir()
        write_task(world.tasks / OLD_SID, {"id": "7", "status": "pending"})
    elif extra == "emptied":
        _emptied(world.tasks / OLD_SID)
    context = run_hook(world, "session_init", clear_frame(world, captured_compaction_lead_sessionstart))
    assert recorded_team(world.clear_dir) == NEW_TEAM, "precondition: the team is kept"
    _assert_folder_note(context, claim, False, named)


def _startup_after(tmp_path, monkeypatch, prev_journal):
    """The previous session (OLD) recorded the CLAUDE.md block; a NEW session
    starts in the same project and reads OLD's journal as its predecessor."""
    world = _world(tmp_path, monkeypatch, old_tasks=_DONE, journal=prev_journal)
    return world, _run(monkeypatch, world,
                       _frame(world, "startup", session_id=_STARTUP_SID))


def test_a_startup_reads_a_finished_predecessors_unfinished_phase(
        tmp_path, monkeypatch):
    """Control for the cell below: the predecessor ended with a phase open,
    so a new session's startup surfaces the claim."""
    _, context = _startup_after(tmp_path, monkeypatch, (
        {"type": "session_start", "session_id": OLD_SID, "project_dir": "p",
         "source": "startup"},
        {"type": "phase_transition", "phase": "CODE", "status": "started"},
        "session_end"))
    assert _CLAIM in context


def test_a_startup_never_reads_a_live_predecessor(tmp_path, monkeypatch):
    """The predecessor has a phase open but has not ended (no session_end
    after its last session_start): it may be a parallel live session, so a
    new session's startup surfaces nothing."""
    _, context = _startup_after(tmp_path, monkeypatch, (
        {"type": "session_start", "session_id": OLD_SID, "project_dir": "p",
         "source": "startup"},
        {"type": "phase_transition", "phase": "CODE", "status": "started"}))
    assert _CLAIM not in context
