"""
Location: pact-plugin/tests/test_handoff_deferral_coverage.py
Summary: The arms the no-context deferral seam tests left open: which exits
emit the deferral token and which do not, the frame that reaches frame=lead
through the team config alone, the silent frame=unknown, a failure-log sink
that cannot be written, a real lead-side (b2) hook process, concurrent emits,
and the get_journal_path / get_session_dir equivalence the deferral check
relies on.

Every hook arm runs the REAL hook as a child process against a seeded home.
Nothing is patched in the child, except the one test that replaces a rule
with one that raises, which says so.
"""

import json
import subprocess
from pathlib import Path

import pytest

from fixtures.role_frames import (
    captured_lead_posttooluse_taskupdate_completed,
    recorded_fields_posttooluse_teammate_inprocess_taskupdate_completed,
)
from helpers import CHILD_PYTHON

HOOKS_DIR = Path(__file__).resolve().parents[1] / "hooks"
EMITTER = HOOKS_DIR / "agent_handoff_emitter.py"
GATE = HOOKS_DIR / "task_lifecycle_gate.py"

TEAM = "session-coverage"
SID = "cccccccc-1111-2222-3333-444444444444"
SLUG = "coverage-project"
PROJECT_DIR = f"/tmp/{SLUG}"
LEAD_AGENT_TYPE = "PACT:pact-orchestrator"
HANDOFF = {"produced": "p", "decisions": "d", "reasoning_chain": "r",
           "uncertainty": "u", "integration": "i", "open_questions": "q"}
PREFIX = "PACT handoff emit deferred:"
TOKEN = f"{PREFIX} reason=session_context_missing"
NO_DIR_TOKEN = f"{PREFIX} reason=session_context_no_project_dir"
# A separate-process teammate's TaskCompleted frame: the emitter prints for it.
TEAMMATE_FRAME = {"agent_type": "pact-architect", "teammate_name": "architect"}


def _home(tmp_path, *, task=None, context=False, lead_session=None):
    home = tmp_path / "home"
    store = home / ".claude" / "tasks" / TEAM
    store.mkdir(parents=True)
    record = {"id": "7", "owner": "architect", "subject": "coverage subject",
              "status": "completed", "metadata": {"handoff": HANDOFF}}
    if task is not None:
        record = task
    (store / "7.json").write_text(json.dumps(record), encoding="utf-8")
    team = home / ".claude" / "teams" / TEAM
    team.mkdir(parents=True)
    if lead_session is not None:
        (team / "config.json").write_text(
            json.dumps({"leadSessionId": lead_session}), encoding="utf-8")
    if context:
        _persist_context(home)
    return home


def _session_dir(home):
    return home / ".claude" / "pact-sessions" / SLUG / SID


def _persist_context(home):
    session_dir = _session_dir(home)
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "pact-session-context.json").write_text(json.dumps({
        "team_name": TEAM, "session_id": SID, "project_dir": PROJECT_DIR,
        "plugin_root": "", "started_at": "2026-01-01T00:00:00Z",
    }), encoding="utf-8")


def _env(home):
    return {"HOME": str(home), "CLAUDE_PROJECT_DIR": PROJECT_DIR,
            "PYTHONDONTWRITEBYTECODE": "1"}


def _emitter_payload(**frame):
    payload = {"hook_event_name": "TaskCompleted", "session_id": SID,
               "task_id": "7", "task_subject": "coverage subject", "cwd": "/w"}
    payload.update(frame)
    return {k: v for k, v in payload.items() if v is not None}


def _run(script, home, payload):
    return subprocess.run(
        [CHILD_PYTHON, str(script)], input=json.dumps(payload),
        capture_output=True, text=True, timeout=30, cwd=str(home), env=_env(home),
    )


def _failures(home):
    log = home / ".claude" / "pact-sessions" / "_session_init_failures.log"
    if not log.is_file():
        return []
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x]


def _handoff_rows(home):
    journal = _session_dir(home) / "session-journal.jsonl"
    if not journal.exists():
        return []
    rows = (json.loads(x) for x in journal.read_text(encoding="utf-8").splitlines() if x)
    return [r for r in rows if r.get("type") == "agent_handoff"]


def _markers(home):
    return list((home / ".claude" / "teams").rglob(".agent_handoff_emitted/*"))


def _token_lines(result):
    return [x for x in result.stderr.splitlines() if x.startswith(PREFIX)]


# --- Negative arm: context PRESENT, a legitimate no-handoff exit -------------
# Each exit below writes nothing by design. With the context present the
# deferral is never the reason, so the token must not appear. The positive
# control proves the context in this harness really resolves: without it,
# every negative arm here would pass on a harness that silently deferred.

NO_HANDOFF_EXITS = {
    "no_owner": ({"id": "7", "subject": "coverage subject", "status": "completed",
                  "metadata": {"handoff": HANDOFF}}, {}),
    "not_completed": ({"id": "7", "owner": "architect", "subject": "coverage subject",
                       "status": "in_progress", "metadata": {"handoff": HANDOFF}},
                      {"hook_event_name": None}),
    "no_handoff": ({"id": "7", "owner": "architect", "subject": "coverage subject",
                    "status": "completed", "metadata": {}}, {}),
}


def test_positive_control_context_present_emits_one_row(tmp_path):
    home = _home(tmp_path, context=True)
    result = _run(EMITTER, home, _emitter_payload(agent_type=LEAD_AGENT_TYPE))
    assert result.returncode == 0, result.stderr
    assert _token_lines(result) == []
    assert [r.get("task_id") for r in _handoff_rows(home)] == ["7"]


@pytest.mark.parametrize("exit_name", sorted(NO_HANDOFF_EXITS))
def test_context_present_no_handoff_exit_emits_no_token(tmp_path, exit_name):
    task, frame = NO_HANDOFF_EXITS[exit_name]
    home = _home(tmp_path, task=task, context=True)
    result = _run(EMITTER, home, _emitter_payload(**frame))
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"suppressOutput": True}
    assert _token_lines(result) == []
    assert _failures(home) == []
    assert _handoff_rows(home) == []


# --- The accepted converse: NO context, a task that would not hand off -------
# With no context the store cannot be read, so the hook cannot tell this task
# from one carrying a HANDOFF. The token still fires. The emitter writes no
# failure-log entry for it: only the lead-side emit, which checks eligibility
# first, writes one.

@pytest.mark.parametrize("exit_name", sorted(NO_HANDOFF_EXITS))
def test_no_context_task_without_a_handoff_still_gets_the_token(tmp_path, exit_name):
    task, frame = NO_HANDOFF_EXITS[exit_name]
    home = _home(tmp_path, task=task)
    result = _run(EMITTER, home, _emitter_payload(**TEAMMATE_FRAME, **frame))
    assert result.returncode == 0, result.stderr
    assert _token_lines(result) == [
        f"{TOKEN} frame=teammate source=agent_handoff_emitter task_id=7"
    ]
    assert _failures(home) == []


# --- Context present: a lead launched without --agent keeps its emit -------
# The in-process skip keys on a non-lead agent_type. A frame with NO
# agent_type (the lead's own TaskCompleted when it was launched without
# --agent) is canonical and not is_lead, yet it must keep the emit.

def test_context_present_frame_without_agent_type_keeps_the_emit(tmp_path):
    home = _home(tmp_path, context=True, lead_session=SID)
    result = _run(EMITTER, home, _emitter_payload())
    assert result.returncode == 0, result.stderr
    assert [r.get("task_id") for r in _handoff_rows(home)] == ["7"]


# --- Frames reached by the team-config leg, and the unknown frame -----------

def test_lead_without_agent_type_or_teammate_name_is_lead_by_team_config(tmp_path):
    """An inferred frame, not a recorded one: a lead launched without --agent
    would carry no agent_type and no teammate_name, with a session_id that is
    the team's leadSessionId. It prints frame=lead and
    writes no failure-log entry: only an agent_type lead spelling writes."""
    home = _home(tmp_path, lead_session=SID)
    result = _run(EMITTER, home, _emitter_payload())
    assert result.returncode == 0, result.stderr
    assert _token_lines(result) == [
        f"{TOKEN} frame=lead source=agent_handoff_emitter task_id=7"
    ]
    assert _failures(home) == []
    assert _handoff_rows(home) == [] and _markers(home) == []


def test_no_role_and_no_matching_team_is_unknown_and_silent(tmp_path):
    """frame=unknown: no lead agent_type, no team whose leadSessionId is this
    session, and no teammate_name, so stdin does not identify a PACT session
    (a lead started without --agent before its team config exists is one):
    no line, no entry."""
    home = _home(tmp_path, lead_session="some-other-session")
    result = _run(EMITTER, home, _emitter_payload())
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"suppressOutput": True}
    assert result.stderr == ""
    assert _failures(home) == []
    assert _handoff_rows(home) == [] and _markers(home) == []


# --- A failure-log sink that cannot be written ------------------------------

def test_unwritable_failure_log_still_exits_zero_with_the_token(tmp_path):
    home = _home(tmp_path)
    # A regular FILE where the pact-sessions directory belongs: the
    # failure-log append cannot create its parent and must fail open.
    (home / ".claude" / "pact-sessions").write_text("not a dir", encoding="utf-8")
    result = _run(EMITTER, home, _emitter_payload(**TEAMMATE_FRAME))
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"suppressOutput": True}
    assert _token_lines(result) == [
        f"{TOKEN} frame=teammate source=agent_handoff_emitter task_id=7"
    ]
    assert _markers(home) == []


# --- The lead-side twin (b2) through a REAL task_lifecycle_gate process ------

def _b2_payload(task_id: str = "7") -> dict:
    """The recorded lead PostToolUse(TaskUpdate, status=completed) frame,
    bound to this home. Its tool_response carries no task, so the gate reads
    the completed task from disk."""
    frame = captured_lead_posttooluse_taskupdate_completed()
    frame.pop("_meta")
    frame.update(session_id=SID, cwd="/w",
                 tool_input={"taskId": task_id, "status": "completed"})
    assert "task" not in frame["tool_response"]
    return frame


B2_PAYLOAD = _b2_payload()


def test_b2_hook_process_defers_with_the_same_token(tmp_path):
    """No context, the real lead frame (no task in tool_response): the gate
    finds the task through the team whose leadSessionId is this session and
    defers with one line and one failure-log entry."""
    home = _home(tmp_path, lead_session=SID)
    result = _run(GATE, home, B2_PAYLOAD)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"suppressOutput": True}
    assert _token_lines(result) == [
        f"{TOKEN} frame=lead source=task_lifecycle_gate task_id=7"
    ]
    # cwd comes from the hook's stdin; source stays the session source.
    assert [(e["classification"], e["source"], e["cwd"]) for e in _failures(home)] == [
        ("handoff_emit_deferred", None, "/w")
    ]
    assert "source=task_lifecycle_gate" in _failures(home)[0]["error"]
    assert _handoff_rows(home) == [] and _markers(home) == []


def test_b2_rule_raising_after_the_emit_prints_the_line_once(tmp_path):
    """No context, the real lead frame, and the artifact-paths rule, which
    runs after the completion emit, replaced in the child by one that raises.
    The exception path must not run the emit a second time: one line and one
    failure-log entry for the fire."""
    home = _home(tmp_path, lead_session=SID)
    script = (
        "import task_lifecycle_gate as g\n"
        "def _boom(*args, **kwargs):\n"
        "    raise RuntimeError('rule failed')\n"
        "g._phase_artifact_requirement = _boom\n"
        "g.main()\n"
    )
    result = subprocess.run(
        [CHILD_PYTHON, "-c", script], input=json.dumps(B2_PAYLOAD),
        capture_output=True, text=True, timeout=30, cwd=str(home),
        env={**_env(home), "PYTHONPATH": str(HOOKS_DIR)},
    )
    assert result.returncode == 0, result.stderr
    # The patched rule really raised: the gate printed its runtime advisory.
    assert "rule failed" in result.stdout
    assert _token_lines(result) == [
        f"{TOKEN} frame=lead source=task_lifecycle_gate task_id=7"
    ]
    assert len(_failures(home)) == 1
    assert _handoff_rows(home) == [] and _markers(home) == []


@pytest.mark.parametrize("holders, expected", [
    ((TEAM,), 1), ((SID,), 1), ((TEAM, SID), 1), ((), 0)])
def test_b2_no_context_reads_the_one_candidate_store_holding_the_task(
        tmp_path, holders, expected):
    """The team store and a store named for the session both exist. The gate
    reads the team store first, then the session store: one line and one
    entry when either holds 7.json, including both; none when neither does."""
    home = _home(tmp_path, lead_session=SID)
    tasks = home / ".claude" / "tasks"
    team_file = tasks / TEAM / "7.json"
    record = team_file.read_text(encoding="utf-8")
    team_file.unlink()
    (tasks / SID).mkdir()
    for store in holders:
        (tasks / store / "7.json").write_text(record, encoding="utf-8")
    result = _run(GATE, home, B2_PAYLOAD)
    assert result.returncode == 0, result.stderr
    assert (len(_token_lines(result)), len(_failures(home))) == (expected, expected)


@pytest.mark.parametrize("team_has_handoff, expected", [(True, 1), (False, 0)])
def test_b2_no_context_reads_the_team_store_before_the_session_store(
        tmp_path, team_has_handoff, expected):
    """Both stores hold 7.json and only one copy carries the HANDOFF. The gate
    reads the team store's copy: a line and an entry when that copy has the
    HANDOFF, none when only the session store's copy has it."""
    home = _home(tmp_path, lead_session=SID)
    tasks = home / ".claude" / "tasks"
    record = json.loads((tasks / TEAM / "7.json").read_text(encoding="utf-8"))
    bare = {**record, "metadata": {}}
    (tasks / SID).mkdir()
    (tasks / TEAM / "7.json").write_text(
        json.dumps(record if team_has_handoff else bare), encoding="utf-8")
    (tasks / SID / "7.json").write_text(
        json.dumps(bare if team_has_handoff else record), encoding="utf-8")
    result = _run(GATE, home, B2_PAYLOAD)
    assert result.returncode == 0, result.stderr
    assert (len(_token_lines(result)), len(_failures(home))) == (expected, expected)


@pytest.mark.parametrize("where, expected", [
    ("team", 1), ("session", 1), ("config", 0), ("none", 0)])
def test_b2_no_context_reads_only_the_named_store(tmp_path, where, expected):
    """The task is in the team store, or in the store named by the session_id
    with no team store (one line, one entry each); or only at the config
    root's tasks/7.json beside an empty team store, or in no store at all:
    the gate never falls back to the root, so those print nothing."""
    home = _home(tmp_path, lead_session=SID)
    tasks = home / ".claude" / "tasks"
    if where == "session":
        (tasks / TEAM).rename(tasks / SID)
    elif where == "config":
        (tasks / TEAM / "7.json").rename(tasks / "7.json")
    elif where == "none":
        (tasks / TEAM).rename(tmp_path / "moved")
    result = _run(GATE, home, B2_PAYLOAD)
    assert result.returncode == 0, result.stderr
    assert (len(_token_lines(result)), len(_failures(home))) == (expected, expected)


@pytest.mark.parametrize("subject, lines", [
    ("architect: TEACHBACK for x", 0), ("architect: build x", 1)])
def test_emitter_no_context_line_skips_a_teachback_subject(tmp_path, subject, lines):
    """The emitter's no-context line is skipped for a teachback subject and
    printed for any other (control), in a teammate frame."""
    home = _home(tmp_path, lead_session=SID)
    result = _run(EMITTER, home, _emitter_payload(**TEAMMATE_FRAME,
                                                  task_subject=subject))
    assert result.returncode == 0, result.stderr
    assert len(_token_lines(result)) == lines, result.stderr


@pytest.mark.parametrize("session_id", [None, "", "   "])
def test_b2_no_context_with_a_blank_session_id_reads_no_store(tmp_path, session_id):
    """A blank or missing session_id names no store, even when a store dir
    with that exact name holds the task: no line, no entry. Two checks give
    this: the lookup's own session_id guard and task_dir_for's name
    validation, and the lead-side deferral's own session_id guard covers
    the same frame."""
    home = _home(tmp_path, lead_session=SID)
    tasks = home / ".claude" / "tasks"
    if session_id:
        (tasks / TEAM).rename(tasks / session_id)
    payload = dict(B2_PAYLOAD)
    payload.pop("session_id")
    if session_id is not None:
        payload["session_id"] = session_id
    result = _run(GATE, home, payload)
    assert result.returncode == 0, result.stderr
    assert _token_lines(result) == [] and _failures(home) == []


@pytest.mark.parametrize("session_id, expected", [
    (None, (0, 0)), ("", (0, 0)), ("   ", (0, 0)), (SID, (2, 1))])
def test_b2_no_session_id_with_the_task_in_the_response_does_not_defer(
        tmp_path, session_id, expected):
    """The TaskUpdate response carries the task, so no store read is needed.
    With no session_id, or a blank one, two fires print no line and write no
    failure-log entry, so entries without a dedupe_key cannot pile up.
    Control: with the session_id, two fires print two lines and log one
    entry."""
    home = _home(tmp_path, lead_session=SID)
    record = json.loads((home / ".claude" / "tasks" / TEAM / "7.json").read_text(encoding="utf-8"))
    payload = dict(B2_PAYLOAD)
    payload.pop("session_id")
    if session_id is not None:
        payload["session_id"] = session_id
    payload["tool_response"] = {**payload["tool_response"], "task": record}
    lines = []
    for _ in range(2):
        result = _run(GATE, home, payload)
        assert result.returncode == 0, result.stderr
        lines += _token_lines(result)
    assert (len(lines), len(_failures(home))) == expected
    assert all("dedupe_key" in entry for entry in _failures(home))


def test_b2_response_task_without_metadata_reads_the_store(tmp_path):
    """No context, and the TaskUpdate response carries the task WITHOUT
    metadata (so no HANDOFF): the gate still reads the task from the store
    the session names, sees the HANDOFF and defers with one line and one
    entry. Removing the metadata test from the no-context store read leaves
    the emit with no HANDOFF, and it falls silent."""
    home = _home(tmp_path, lead_session=SID)
    record = json.loads((home / ".claude" / "tasks" / TEAM / "7.json").read_text(encoding="utf-8"))
    record.pop("metadata")
    payload = dict(B2_PAYLOAD)
    payload["tool_response"] = {**payload["tool_response"], "task": record}
    result = _run(GATE, home, payload)
    assert result.returncode == 0, result.stderr
    assert _token_lines(result) == [
        f"{TOKEN} frame=lead source=task_lifecycle_gate task_id=7"
    ]
    assert len(_failures(home)) == 1


TEACHBACK_SUBMIT = {
    "understanding": "u", "most_likely_wrong": "m", "least_confident_item": "l",
    "first_action": "f",
    "variety_acknowledgment": {"rationale_articulates_this_dispatch": "yes"},
}
MISSING_TEACHBACK = "completed without metadata.teachback_submit"


@pytest.mark.parametrize("disk_metadata, warned", [
    ({"teachback_submit": TEACHBACK_SUBMIT}, False), ({}, True)])
def test_response_task_without_metadata_reads_teachback_submit_from_disk(
        tmp_path, disk_metadata, warned):
    """With the context present, a TaskUpdate response that carries a
    teachback task without metadata falls back to the task file, so the
    teachback check reads the disk's teachback_submit and raises no false
    missing advisory. Control: a disk task without one is still warned."""
    task = {"id": "7", "owner": "architect", "subject": "architect: TEACHBACK for x",
            "status": "completed", "metadata": disk_metadata}
    home = _home(tmp_path, task=task, context=True, lead_session=SID)
    payload = dict(B2_PAYLOAD)
    payload["tool_response"] = {**payload["tool_response"],
                                "task": {k: v for k, v in task.items() if k != "metadata"}}
    result = _run(GATE, home, payload)
    assert result.returncode == 0, result.stderr
    assert (MISSING_TEACHBACK in result.stdout) is warned, result.stdout


def _response_without_metadata(task, **response_fields):
    """B2_PAYLOAD whose tool_response carries `task` without its metadata,
    with `response_fields` overriding the disk task's values."""
    response_task = {k: v for k, v in task.items() if k != "metadata"}
    response_task.update(response_fields)
    payload = dict(B2_PAYLOAD)
    payload["tool_response"] = {**payload["tool_response"], "task": response_task}
    return payload


def _context_text(result):
    """The advisory text the gate returned, or "" when it returned none."""
    output = json.loads(result.stdout)
    return output.get("hookSpecificOutput", {}).get("additionalContext", "")


def test_response_task_without_metadata_journals_the_disk_owner_and_subject(tmp_path):
    """The task file replaces the WHOLE metadata-less response task, not only
    its metadata: when the response's owner and subject differ from the
    file's, the lead-side emit journals the file's owner and subject."""
    task = {"id": "7", "owner": "architect", "subject": "coverage subject",
            "status": "completed", "metadata": {"handoff": HANDOFF}}
    home = _home(tmp_path, task=task, context=True, lead_session=SID)
    result = _run(GATE, home, _response_without_metadata(
        task, owner="response-owner", subject="response subject"))
    assert result.returncode == 0, result.stderr
    assert [(r.get("agent"), r.get("task_subject")) for r in _handoff_rows(home)] == [
        ("architect", "coverage subject")]


@pytest.mark.parametrize("response_task", [False, True])
def test_integer_task_id_reads_the_task_from_disk_and_journals_the_row(
        tmp_path, response_task):
    """A JSON-number taskId reaches the disk read as a string: the gate exits
    0 with no load-failure advisory and journals the HANDOFF row under "7",
    both for the recorded response with no task and for a response task
    without metadata."""
    task = {"id": "7", "owner": "architect", "subject": "coverage subject",
            "status": "completed", "metadata": {"handoff": HANDOFF}}
    home = _home(tmp_path, task=task, context=True, lead_session=SID)
    payload = _response_without_metadata(task) if response_task else dict(B2_PAYLOAD)
    payload["tool_input"] = {"taskId": 7, "status": "completed"}
    result = _run(GATE, home, payload)
    assert result.returncode == 0, result.stderr
    assert "runtime failure" not in result.stdout, result.stdout
    assert "Hook load error" not in result.stderr, result.stderr
    assert [(r.get("task_id"), r.get("agent")) for r in _handoff_rows(home)] == [
        ("7", "architect")]


def test_integer_task_id_on_a_metadata_write_runs_every_rule(tmp_path):
    """A JSON-number taskId on a non-completing metadata write reaches both
    disk reads (the audit_summary mirror and the shared write-time read) as
    a string, so the gate does not abort into its runtime-failure advisory."""
    home = _home(tmp_path, context=True, lead_session=SID)
    payload = dict(B2_PAYLOAD)
    payload["agent_type"] = "pact-architect"
    payload["tool_input"] = {"taskId": 7, "metadata": {"audit_summary": "GREEN"}}
    result = _run(GATE, home, payload)
    assert result.returncode == 0, result.stderr
    assert "runtime failure" not in result.stdout, result.stdout
    assert "Hook load error" not in result.stderr, result.stderr


NON_LEAD_COMPLETION = "Only the lead completes tasks"


@pytest.mark.parametrize("disk_metadata, flagged", [
    ({"completion_type": "signal", "type": "blocker"}, False), ({}, True)])
def test_response_task_without_metadata_reads_the_disk_metadata_for_self_completion(
        tmp_path, disk_metadata, flagged):
    """The self-completion rule reads the task file's metadata when the
    response task has none: an in-process teammate completing its own signal
    task, whose signal metadata is on disk only, is exempt and not flagged.
    Control: with no signal metadata on disk the completion is flagged."""
    task = {"id": "7", "owner": "preparer", "subject": "coverage subject",
            "status": "completed", "metadata": disk_metadata}
    home = _home(tmp_path, task=task, context=True, lead_session=SID)
    frame = recorded_fields_posttooluse_teammate_inprocess_taskupdate_completed()
    frame.pop("_meta")
    frame.update(session_id=SID, cwd="/w",
                 tool_input={"taskId": "7", "status": "completed"},
                 tool_response={"task": {k: v for k, v in task.items()
                                         if k != "metadata"}})
    result = _run(GATE, home, frame)
    assert result.returncode == 0, result.stderr
    assert (NON_LEAD_COMPLETION in _context_text(result)) is flagged, result.stdout


def test_response_task_without_metadata_reads_the_disk_subject_for_the_teachback_check(
        tmp_path):
    """The teachback check reads the task file's subject: a file subject that
    names a teachback, with no teachback_submit, is warned even though the
    response subject names ordinary work."""
    task = {"id": "7", "owner": "architect", "subject": "architect: TEACHBACK for x",
            "status": "completed", "metadata": {}}
    home = _home(tmp_path, task=task, context=True, lead_session=SID)
    result = _run(GATE, home, _response_without_metadata(
        task, subject="architect: implement x"))
    assert result.returncode == 0, result.stderr
    assert MISSING_TEACHBACK in _context_text(result), result.stdout


SCHEMA_ADVISORY = "Task 7 metadata.handoff missing required fields: produced"


@pytest.mark.parametrize("disk_handoff, warned", [
    ({k: v for k, v in HANDOFF.items() if k != "produced"}, True), (HANDOFF, False)])
def test_response_task_without_metadata_reads_the_disk_handoff_for_the_schema_advisory(
        tmp_path, disk_handoff, warned):
    """The completion-time HANDOFF schema advisory reads the task file's
    HANDOFF when the response task has no metadata. Control: a complete
    HANDOFF draws no advisory."""
    task = {"id": "7", "owner": "architect", "subject": "coverage subject",
            "status": "completed", "metadata": {"handoff": disk_handoff}}
    home = _home(tmp_path, task=task, context=True, lead_session=SID)
    result = _run(GATE, home, _response_without_metadata(task))
    assert result.returncode == 0, result.stderr
    assert (SCHEMA_ADVISORY in _context_text(result)) is warned, result.stdout


ARTIFACT_ADVISORY = "completed without an artifact_paths journal event"


@pytest.mark.parametrize("disk_metadata, warned", [
    ({"handoff": HANDOFF, "skipped": True}, False), ({"handoff": HANDOFF}, True)])
def test_response_task_without_metadata_reads_the_disk_skip_for_the_artifact_backstop(
        tmp_path, disk_metadata, warned):
    """The artifact-paths backstop reads metadata.skipped from the task file
    when the response task has no metadata, so a skipped phase draws no
    nudge. Control: the same phase task without the skip is nudged."""
    task = {"id": "7", "owner": "architect", "subject": "PREPARE: coverage-feature",
            "status": "completed", "metadata": disk_metadata}
    home = _home(tmp_path, task=task, context=True, lead_session=SID)
    result = _run(GATE, home, _response_without_metadata(task))
    assert result.returncode == 0, result.stderr
    assert (ARTIFACT_ADVISORY in _context_text(result)) is warned, result.stdout


def test_b2_no_context_reads_a_store_reached_by_two_spellings(tmp_path):
    """Two spellings of one store, as a case-insensitive filesystem gives:
    tasks/mixed-team is a symlink to tasks/Mixed-Team, the store of the team
    Mixed-Team that leads this session. The gate reads the task once: one
    line, one entry."""
    home = _home(tmp_path)
    claude = home / ".claude"
    record = (claude / "tasks" / TEAM / "7.json").read_text(encoding="utf-8")
    (claude / "tasks" / TEAM).rename(tmp_path / "moved")
    team = claude / "teams" / "Mixed-Team"
    team.mkdir(parents=True)
    (team / "config.json").write_text(json.dumps({"leadSessionId": SID}), encoding="utf-8")
    store = claude / "tasks" / "Mixed-Team"
    store.mkdir()
    (store / "7.json").write_text(record, encoding="utf-8")
    (claude / "tasks" / "mixed-team").symlink_to(store, target_is_directory=True)
    result = _run(GATE, home, B2_PAYLOAD)
    assert result.returncode == 0, result.stderr
    assert (len(_token_lines(result)), len(_failures(home))) == (1, 1)


# Case-sensitive filesystem required (Linux CI): the stores differ only by case.
# Each value: True = 7.json with a HANDOFF, False = 7.json without, None = no file.
@pytest.mark.parametrize("stores, expected", [
    ({"mixed-team": True}, 1), ({"Mixed-Team": True}, 1),
    ({"mixed-team": None, "Mixed-Team": True}, 1),
    ({"mixed-team": True, "Mixed-Team": None}, 1),
    ({"mixed-team": True, "Mixed-Team": True}, 1),
    ({"mixed-team": False, "Mixed-Team": True}, 0)])
def test_b2_no_context_reads_the_case_variant_store_holding_the_task(
        tmp_path, stores, expected):
    """A team dir named Mixed-Team leads this session; its store may exist as
    mixed-team, as Mixed-Team, or both. The gate reads the one store that
    holds 7.json (one line, one entry), even when the other case variant
    exists without it; when both hold 7.json it reads the lowercase one, as
    read_task_json does wherever it reads a named store."""
    home = _home(tmp_path)
    claude = home / ".claude"
    (claude / "tasks" / TEAM).rename(tmp_path / "moved")
    team = claude / "teams" / "Mixed-Team"
    team.mkdir(parents=True)
    (team / "config.json").write_text(json.dumps({"leadSessionId": SID}), encoding="utf-8")
    for name, has_handoff in stores.items():
        (claude / "tasks" / name).mkdir(parents=True)
        if has_handoff is None:
            continue
        record = {"id": "7", "owner": "architect", "subject": "coverage subject",
                  "status": "completed",
                  "metadata": {"handoff": HANDOFF} if has_handoff else {}}
        (claude / "tasks" / name / "7.json").write_text(json.dumps(record), encoding="utf-8")
    result = _run(GATE, home, B2_PAYLOAD)
    assert result.returncode == 0, result.stderr
    assert (len(_token_lines(result)), len(_failures(home))) == (expected, expected)


def _context_without_project_dir(home):
    """A context that names the team but has no project_dir: the store
    resolves, the journal does not."""
    session_dir = _session_dir(home)
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "pact-session-context.json").write_text(json.dumps({
        "team_name": TEAM, "session_id": SID, "project_dir": "",
        "plugin_root": "", "started_at": "2026-01-01T00:00:00Z",
    }), encoding="utf-8")


def test_b2_late_handoff_writes_print_each_time_and_log_once(tmp_path):
    """Metadata-only TaskUpdates that set the HANDOFF on a completed task reach
    the lead-side emit through the late-handoff backstop. With no journal,
    each write prints the deferral line, and the failure log keeps one entry
    for the task: twice the same HANDOFF, then a changed one, gives 3 lines
    and 1 entry."""
    home = _home(tmp_path, lead_session=SID)
    _context_without_project_dir(home)
    payload = _b2_payload()
    lines = []
    for handoff in (HANDOFF, HANDOFF, {**HANDOFF, "produced": "changed"}):
        payload["tool_input"] = {"taskId": "7", "metadata": {"handoff": handoff}}
        result = _run(GATE, home, payload)
        assert result.returncode == 0, result.stderr
        lines += _token_lines(result)
    assert lines == [f"{NO_DIR_TOKEN} frame=lead source=task_lifecycle_gate task_id=7"] * 3
    assert len(_failures(home)) == 1
    assert _handoff_rows(home) == [] and _markers(home) == []


def _context_with_a_blank_session_id(home):
    """A context that names the team and has a project_dir but a blank
    session_id: the store resolves, the journal does not."""
    session_dir = _session_dir(home)
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "pact-session-context.json").write_text(json.dumps({
        "team_name": TEAM, "session_id": "", "project_dir": PROJECT_DIR,
        "plugin_root": "", "started_at": "2026-01-01T00:00:00Z",
    }), encoding="utf-8")


def test_b2_late_handoff_writes_with_a_blank_context_session_id_print_missing_and_log_once(tmp_path):
    """A context file with a project_dir but a blank session_id resolves the
    store, so a metadata-only HANDOFF write on a completed task reaches the
    lead-side emit, but no journal: each of two writes prints the deferral line
    with reason=session_context_missing, and the failure log keeps one entry."""
    home = _home(tmp_path, lead_session=SID)
    _context_with_a_blank_session_id(home)
    payload = _b2_payload()
    payload["tool_input"] = {"taskId": "7", "metadata": {"handoff": HANDOFF}}
    lines = []
    for _ in range(2):
        result = _run(GATE, home, payload)
        assert result.returncode == 0, result.stderr
        lines += _token_lines(result)
    assert lines == [f"{TOKEN} frame=lead source=task_lifecycle_gate task_id=7"] * 2
    failures = _failures(home)
    assert [f["classification"] for f in failures] == ["handoff_emit_deferred"]
    assert failures[0]["error"] == lines[0]
    assert _handoff_rows(home) == [] and _markers(home) == []


def test_b2_completion_then_late_handoff_writes_log_once(tmp_path):
    """The completion and two later HANDOFF writes on one task: 3 lines, 1
    entry."""
    home = _home(tmp_path, lead_session=SID)
    _context_without_project_dir(home)
    late = _b2_payload()
    late["tool_input"] = {"taskId": "7", "metadata": {"handoff": HANDOFF}}
    lines = []
    for payload in (B2_PAYLOAD, late, late):
        result = _run(GATE, home, payload)
        assert result.returncode == 0, result.stderr
        lines += _token_lines(result)
    assert len(lines) == 3 and len(_failures(home)) == 1


def test_emitter_context_without_project_dir_prints_one_deferral_line(tmp_path):
    """A context file that names the team but has no project_dir: the
    journal path resolves to '', so the real emitter prints exactly one
    deferral line, naming the missing project_dir, and writes no row and no
    marker."""
    home = _home(tmp_path, lead_session=SID)
    _context_without_project_dir(home)
    result = _run(EMITTER, home, _emitter_payload(**TEAMMATE_FRAME))
    assert result.returncode == 0, result.stderr
    assert _token_lines(result) == [
        f"{NO_DIR_TOKEN} frame=teammate source=agent_handoff_emitter task_id=7"
    ]
    assert _handoff_rows(home) == [] and _markers(home) == []


@pytest.mark.parametrize("status, expected", [("completed", 1), ("in_progress", 0)])
def test_b2_late_handoff_write_without_a_context_file_defers_on_a_completed_task(
    tmp_path, status, expected,
):
    """With no context file the store is unresolved, so the late-HANDOFF
    backstop reads the task through the team whose leadSessionId is this
    session. On a completed task it defers like the completion: one line,
    one entry, no row and no marker. A task that is not completed gets
    neither."""
    record = {"id": "7", "owner": "architect", "subject": "coverage subject",
              "status": status, "metadata": {"handoff": HANDOFF}}
    home = _home(tmp_path, task=record, lead_session=SID)
    late = _b2_payload()
    late["tool_input"] = {"taskId": "7", "metadata": {"handoff": HANDOFF}}
    result = _run(GATE, home, late)
    assert result.returncode == 0, result.stderr
    assert _token_lines(result) == [
        f"{TOKEN} frame=lead source=task_lifecycle_gate task_id=7"
    ] * expected
    assert len(_failures(home)) == expected
    assert _handoff_rows(home) == [] and _markers(home) == []


def test_b2_two_completions_without_a_context_file_print_twice_and_log_once(tmp_path):
    """No context file: two completion fires on one task reach the deferral
    through the team config, so each prints the line and the log keeps one
    entry."""
    home = _home(tmp_path, lead_session=SID)
    lines = []
    for _ in range(2):
        result = _run(GATE, home, B2_PAYLOAD)
        assert result.returncode == 0, result.stderr
        lines += _token_lines(result)
    assert lines == [f"{TOKEN} frame=lead source=task_lifecycle_gate task_id=7"] * 2
    assert len(_failures(home)) == 1


def test_b2_a_second_task_gets_its_own_entry(tmp_path):
    """The log-once rule is per task: completing task 7 and then task 8 in one
    home gives two entries, one per task id."""
    home = _home(tmp_path, lead_session=SID)
    store = home / ".claude" / "tasks" / TEAM
    (store / "8.json").write_text(json.dumps({
        "id": "8", "owner": "architect", "subject": "coverage subject",
        "status": "completed", "metadata": {"handoff": HANDOFF}}), encoding="utf-8")
    for payload in (B2_PAYLOAD, _b2_payload("8"), B2_PAYLOAD):
        result = _run(GATE, home, payload)
        assert result.returncode == 0, result.stderr
    assert sorted(e["error"] for e in _failures(home)) == [
        f"{TOKEN} frame=lead source=task_lifecycle_gate task_id={t}" for t in ("7", "8")
    ]


def test_b2_two_sessions_deferring_one_task_id_log_two_entries(tmp_path):
    """Two lead sessions, each with its own team store holding task 7, defer
    with no context file: the failure log keeps one entry per session."""
    home = _home(tmp_path, lead_session=SID)
    other_sid = "dddddddd-1111-2222-3333-444444444444"
    other_team = "session-coverage-two"
    (home / ".claude" / "teams" / other_team).mkdir(parents=True)
    (home / ".claude" / "teams" / other_team / "config.json").write_text(
        json.dumps({"leadSessionId": other_sid}), encoding="utf-8")
    other_store = home / ".claude" / "tasks" / other_team
    other_store.mkdir(parents=True)
    (home / ".claude" / "tasks" / TEAM / "7.json").replace(other_store / "7.json")
    (home / ".claude" / "tasks" / TEAM / "7.json").write_text(
        (other_store / "7.json").read_text(encoding="utf-8"), encoding="utf-8")
    second = _b2_payload()
    second["session_id"] = other_sid
    lines = []
    for payload in (B2_PAYLOAD, second, B2_PAYLOAD, second):
        result = _run(GATE, home, payload)
        assert result.returncode == 0, result.stderr
        lines += _token_lines(result)
    assert len(lines) == 4
    keys = [e.get("dedupe_key") for e in _failures(home)]
    assert len(keys) == 2 and len(set(keys)) == 2
    assert all(isinstance(k, str) and len(k) == 64 for k in keys)


def test_b2_task_ids_sharing_a_long_prefix_log_two_entries(tmp_path):
    """Two task ids that share their first 128 characters, the cap on the
    printed task_id, and differ only past it each keep their own failure-log
    entry: the dedupe key holds the whole journal-form id, not the printed one."""
    home = _home(tmp_path, lead_session=SID)
    store = home / ".claude" / "tasks" / TEAM
    ids = ["7" * 128 + "a", "7" * 128 + "b"]
    for task_id in ids:
        (store / f"{task_id}.json").write_text(json.dumps({
            "id": task_id, "owner": "architect", "subject": "coverage subject",
            "status": "completed", "metadata": {"handoff": HANDOFF}}), encoding="utf-8")
    for task_id in ids + ids:
        result = _run(GATE, home, _b2_payload(task_id))
        assert result.returncode == 0, result.stderr
    assert len(_failures(home)) == 2


def test_b2_raw_ids_with_one_journal_form_log_one_entry(tmp_path):
    """The dedupe key holds the journal-form task_id, not the raw stdin id:
    '7' and '../7' journal as '7', so one session logs one entry for both."""
    home = _home(tmp_path, lead_session=SID)
    lines = []
    for task_id in ("7", "../7"):
        result = _run(GATE, home, _b2_payload(task_id))
        assert result.returncode == 0, result.stderr
        lines += _token_lines(result)
    assert len(lines) == 2
    assert [e["error"] for e in _failures(home)] == [
        f"{TOKEN} frame=lead source=task_lifecycle_gate task_id=7"
    ]


def _read_without_context(home, session_id):
    """task_lifecycle_gate._read_task_without_context('7', {session_id}) in a
    child process against this home; returns the task dict it read."""
    script = (
        "import json, task_lifecycle_gate as g\n"
        "print(json.dumps(g._read_task_without_context('7', {'session_id': "
        + repr(session_id) + "})))\n"
    )
    result = subprocess.run(
        [CHILD_PYTHON, "-c", script], capture_output=True, text=True,
        timeout=30, cwd=str(home), env={**_env(home), "PYTHONPATH": str(HOOKS_DIR)},
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[-1])


def test_no_context_lookup_reads_nothing_for_a_whitespace_session_id(tmp_path):
    """A whitespace-only session_id reads no store, even when a team config
    names that same value as its leadSessionId, so the team scan alone would
    resolve the team's store: the lookup's own blank check is what refuses
    it. The matching non-blank session_id reads the task from that store."""
    blank = _home(tmp_path / "blank", lead_session="   ")
    assert _read_without_context(blank, "   ") == {}
    named = _home(tmp_path / "named", lead_session=SID)
    assert _read_without_context(named, SID)["id"] == "7"


def _note_deferrals(home, calls):
    """Run note_deferral(source, 'lead', '7', None, session_id) for each
    (source, session_id) in a child process against this home."""
    script = (
        "from shared.frame_role import note_deferral\n"
        "for source, sid in " + repr(calls) + ":\n"
        "    note_deferral(source, 'lead', '7', None, sid)\n"
    )
    result = subprocess.run(
        [CHILD_PYTHON, "-c", script], capture_output=True, text=True,
        timeout=30, cwd=str(home), env={**_env(home), "PYTHONPATH": str(HOOKS_DIR)},
    )
    assert result.returncode == 0, result.stderr


def test_note_deferral_keeps_one_entry_per_source(tmp_path):
    """The log-once rule is per source too: the same task deferred from two
    hook names in one session gives two entries, and a repeat adds none."""
    home = tmp_path / "home"
    home.mkdir()
    _note_deferrals(home, [("task_lifecycle_gate", SID), ("agent_handoff_emitter", SID),
                           ("task_lifecycle_gate", SID)])
    assert sorted(e["error"] for e in _failures(home)) == [
        f"{TOKEN} frame=lead source={s} task_id=7"
        for s in ("agent_handoff_emitter", "task_lifecycle_gate")
    ]


def test_note_deferral_keeps_distinct_unjournalable_ids_apart(tmp_path):
    """'..' and '/' have no journal form (both sanitise to ''), yet they are
    different tasks: each logs its own entry, and a repeat adds none. './.'
    has the journal form '..', the same text as the raw '..': the tag on a
    raw-id key keeps those two apart."""
    home = tmp_path / "home"
    home.mkdir()
    script = (
        "from shared.frame_role import note_deferral\n"
        "for tid in ('..', '/', '..', './.'):\n"
        "    note_deferral('task_lifecycle_gate', 'lead', tid, None, "
        + repr(SID) + ")\n"
    )
    result = subprocess.run(
        [CHILD_PYTHON, "-c", script], capture_output=True, text=True,
        timeout=30, cwd=str(home), env={**_env(home), "PYTHONPATH": str(HOOKS_DIR)},
    )
    assert result.returncode == 0, result.stderr
    entries = _failures(home)
    assert len(entries) == 3
    assert len({e["dedupe_key"] for e in entries}) == 3


@pytest.mark.parametrize("session_id", [None, "", "   "])
def test_note_deferral_without_a_session_id_appends_every_call(tmp_path, session_id):
    """With no non-blank session id there is no dedupe key, so each call
    appends."""
    home = tmp_path / "home"
    home.mkdir()
    _note_deferrals(home, [("task_lifecycle_gate", session_id)] * 3)
    entries = _failures(home)
    assert len(entries) == 3 and all("dedupe_key" not in e for e in entries)


# './.' sanitises to '..' once and to '' twice, so it pins that the gate passes
# its RAW id to both the stderr line and the failure-log entry. Each case:
# (stdin task_id, store file stem, printed task_id).
@pytest.mark.parametrize("raw_id, stem, rendered", [
    ("../7", "7", "7"), ("a/b", "ab", "ab"), ("./.", "..", ".."),
    ("0", "0", "0"), ("7\x7f", "7\x7f", "7"),
    ("\u200b\u200b", "\u200b\u200b", "unknown"), ("7" * 140, "7" * 140, "7" * 128)])
def test_both_writers_render_the_task_id_the_same(tmp_path, raw_id, stem, rendered):
    """The emitter and the lead-side emit print the same task_id for one
    completion, so a host can group its lines: path characters removed, then
    control and invisible characters stripped and the id cut at 128."""
    home = _home(tmp_path, lead_session=SID,
                 task={"id": stem, "owner": "architect",
                       "subject": "coverage subject", "status": "completed",
                       "metadata": {"handoff": HANDOFF}})
    store = home / ".claude" / "tasks" / TEAM
    (store / "7.json").rename(store / f"{stem}.json")
    emitter = _run(EMITTER, home, _emitter_payload(**TEAMMATE_FRAME, task_id=raw_id))
    gate = _run(GATE, home, _b2_payload(raw_id))
    assert [_token_lines(r)[0].rsplit(" ", 1)[1] for r in (emitter, gate)] == [
        f"task_id={rendered}", f"task_id={rendered}"
    ], (emitter.stderr, gate.stderr)
    if len(raw_id) < 100:  # the 140-character id's entry is cut at 200
        assert [e["error"].rsplit(" ", 1)[1] for e in _failures(home)] == [
            f"task_id={rendered}"
        ]


# (stdin task_id, journal row task_id, line task_id): an ordinary id, integer
# 0, a path character, a control character, only invisible characters, and an
# id over 128 characters, and an id that sanitizes to nothing ('..': row None,
# the store read misses so nothing is journaled). The line is the row's task_id
# after report_safe (control and invisible characters stripped, cut at 128),
# or unknown when nothing is left.
@pytest.mark.parametrize("task_id, row_id, line_id", [
    ("7", "7", "7"), (0, "0", "0"), ("../7", "7", "7"),
    ("7\x7f", "7\x7f", "7"), ("\u200b\u200b", "\u200b\u200b", "unknown"),
    ("7" * 140, "7" * 140, "7" * 128), ("..", None, "unknown")])
def test_deferral_line_task_id_is_the_journal_row_task_id_made_report_safe(
        tmp_path, task_id, row_id, line_id):
    """The same fire, deferred without the context and then re-dispatched
    with it: the line prints the journal row's task_id after report_safe."""
    stem = "" if row_id is None else row_id
    home = _home(tmp_path, lead_session=SID,
                 task={"id": stem, "owner": "architect",
                       "subject": "coverage subject", "status": "completed",
                       "metadata": {"handoff": HANDOFF}})
    store = home / ".claude" / "tasks" / TEAM
    (store / "7.json").rename(store / f"{stem}.json")
    # No agent_type: a lead started without --agent, named by the team
    # config. It prints when deferred and keeps its emit once the context
    # exists.
    payload = _emitter_payload(task_id=task_id)
    deferred = _run(EMITTER, home, payload)
    _persist_context(home)
    emitted = _run(EMITTER, home, payload)
    assert emitted.returncode == 0, emitted.stderr
    assert [x.rsplit(" task_id=", 1)[1] for x in _token_lines(deferred)] == [line_id]
    assert [r.get("task_id") for r in _handoff_rows(home)] == (
        [] if row_id is None else [row_id])


def test_b2_hook_process_with_context_emits_and_prints_no_token(tmp_path):
    home = _home(tmp_path, context=True, lead_session=SID)
    result = _run(GATE, home, B2_PAYLOAD)
    assert result.returncode == 0, result.stderr
    assert _token_lines(result) == []
    assert [r.get("task_id") for r in _handoff_rows(home)] == ["7"]


# --- Concurrency (P1): two emitter fires and one b2 fire --------------------

def test_two_emitter_fires_and_a_b2_fire_journal_exactly_one_row(tmp_path):
    home = _home(tmp_path, context=True, lead_session=SID)
    fires = [(EMITTER, _emitter_payload(agent_type=LEAD_AGENT_TYPE)),
             (EMITTER, _emitter_payload(agent_type=LEAD_AGENT_TYPE)),
             (GATE, B2_PAYLOAD)]
    procs = [subprocess.Popen(
        [CHILD_PYTHON, str(script)], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        cwd=str(home), env=_env(home)) for script, _ in fires]
    outs = [p.communicate(json.dumps(payload), timeout=30)
            for p, (_, payload) in zip(procs, fires)]
    assert [p.returncode for p in procs] == [0, 0, 0], [o[1] for o in outs]
    assert [r.get("task_id") for r in _handoff_rows(home)] == ["7"]
    assert len(_markers(home)) == 1


# --- Re-dispatch with team_name and teammate_name in the payload ------------
# A constructed frame: the recorded teammate TaskCompleted carries team_name
# and teammate_name, the recorded lead one carries neither, and this frame
# pairs no agent_type with both. With both present, a
# deferral that claimed the marker from stdin would hold the exact key the
# later emit needs. The arm pins that the deferral claims nothing even when
# the key is derivable, and that the re-dispatch then emits exactly once.

def test_redispatch_with_team_name_in_the_payload_emits_exactly_once(tmp_path):
    home = _home(tmp_path)
    payload = _emitter_payload(team_name=TEAM, teammate_name="architect")
    first = _run(EMITTER, home, payload)
    assert _token_lines(first) == [
        f"{TOKEN} frame=teammate source=agent_handoff_emitter task_id=7"
    ]
    assert _markers(home) == []
    _persist_context(home)
    for _ in range(2):
        again = _run(EMITTER, home, payload)
        assert again.returncode == 0, again.stderr
        assert _token_lines(again) == []
    assert [r.get("task_id") for r in _handoff_rows(home)] == ["7"]


# --- Repeated emitter fires, one gate fire: ONE entry ----------------------
# TaskCompleted can fire more than once for one task (an in-process
# teammate's task at each of its turn ends, then the lead's completion). Each
# emitter fire prints its line and writes no entry; the lead's real gate
# process is the one writer.

def test_repeated_emitter_fires_and_a_b2_fire_write_one_entry(tmp_path):
    home = _home(tmp_path, lead_session=SID)
    for _ in range(2):
        result = _run(EMITTER, home, _emitter_payload(**TEAMMATE_FRAME))
        assert result.returncode == 0, result.stderr
        assert len(_token_lines(result)) == 1
    assert _failures(home) == []
    gate = _run(GATE, home, B2_PAYLOAD)
    assert gate.returncode == 0, gate.stderr
    entries = [e for e in _failures(home)
               if e["classification"] == "handoff_emit_deferred"]
    assert len(entries) == 1
    assert "source=task_lifecycle_gate" in entries[0]["error"]
    assert _markers(home) == []
    assert _handoff_rows(home) == []


# --- get_journal_path() == "" exactly when get_session_dir() == "" -----------

@pytest.mark.parametrize("state", [
    "no_init", "no_file", "empty_session_id", "empty_project_dir",
    "malformed_json", "full",
])
def test_journal_path_is_empty_exactly_when_session_dir_is(tmp_path, monkeypatch, state):
    import shared.pact_context as pc
    from shared.session_journal import get_journal_path

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", PROJECT_DIR)
    monkeypatch.setattr(pc, "_context_path", None)
    monkeypatch.setattr(pc, "_cache", None)
    monkeypatch.setattr(pc, "_aligned_cache", None)
    if state != "no_init":
        pc.init({"session_id": SID})
        ctx = pc._context_path
        assert ctx is not None
        record = {"team_name": TEAM, "session_id": SID, "project_dir": PROJECT_DIR}
        if state == "empty_session_id":
            record["session_id"] = ""
        if state == "empty_project_dir":
            record["project_dir"] = ""
        if state != "no_file":
            ctx.parent.mkdir(parents=True, exist_ok=True)
            ctx.write_text("{not json" if state == "malformed_json" else json.dumps(record),
                           encoding="utf-8")
    session_dir = pc.get_session_dir()
    assert (get_journal_path() == "") == (session_dir == "")
    assert (session_dir == "") == (state != "full")
