"""One arm per row of the census of calls the protocols tell the lead to make.

Each entry of CENSUS is one call from a cited line of
protocols/pact-completion-authority.md (CA) or agents/pact-orchestrator.md
(OR), with the verdict the acceptance-stall hook gives it while a teachback is
pending. The real hook runs as a subprocess against real task and state files.

Every entry has a pending arm (a free call leaves the count alone, a counted
one adds one) and a stopped arm (a free call is allowed and leaves the stop as
it was, a counted one ends the turn). Every entry whose freedom is bounded has
a bound arm: the repeat that the bound makes an ordinary call.

The line anchors tie each entry to its protocol line: when a protocol edit
moves or rewrites a cited line, test_census_lines_are_where_the_table_says
names every entry to revisit. test_every_tool_line_is_in_the_census fails when
the protocol gains a line naming a tool that no entry and no exclusion covers.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import tests.test_acceptance_stall_gate as base

HOOK = base.HOOK
TEAM = base.TEAM
PLUGIN = Path(__file__).resolve().parents[1]
DOCS = {
    "CA": PLUGIN / "protocols" / "pact-completion-authority.md",
    "OR": PLUGIN / "agents" / "pact-orchestrator.md",
}
REJECTION = dict(base._REJECTION)
HALT = {
    "message": (
        "[team-lead→coder-3] ⚠️ HALT: SECURITY. Stop all work immediately. "
        "Preserve current state and await further instructions."
    ),
    "summary": "HALT: SECURITY",
}


def _cat(task_id: str, path: str) -> dict:
    return {"command": f'cat "TASKS/{task_id}.json" | jq {path}'}


def _message(text: object, to: str = "coder-5") -> dict:
    return {"to": to, "message": text}


ACCEPT_205 = ("call", "TaskUpdate", {"taskId": "205", "status": "completed"})
REJECT_205 = ("call", "TaskUpdate", {"taskId": "205", "metadata": {"handoff_rejection": REJECTION}})
WAKE_205 = _message("[team-lead→coder-5] Task #205 accepted. Work complete.")

# kind: "free" (a decision, bounded by the store showing it), "wake", "once"
# (one key of the ledger), "read" (once per state of the file), "counted",
# "uncounted" (never counted, never denied) or "wrapper".
# Fields: row, document, line, text on that line, kind, tool, input, then
# optional setup steps (free calls and store writes made first) and, for a
# decision, the store change that shows it landed.
CENSUS = [
    ("CA-15", "CA", 15, "**Load deferred tools.**", "uncounted", "ToolSearch",
     {"query": "select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage"}),
    ("CA-17/respawn", "CA", 16, "**Check the lead session.**", "counted", "Agent",
     {"subagent_type": "pact-backend-coder", "name": "coder-6", "prompt": "the dispatch again"}),
    ("CA-17/shell", "CA", 16, "**Check the lead session.**", "counted", "Bash",
     {"command": "claude --version"}),
    ("CA-22", "CA", 22, "**Relay residual structured content.**", "once", "TaskUpdate",
     {"taskId": "205", "metadata": {"handoff": {"produced": "relayed by message"}}}),
    ("CA-27", "CA", 27, '`TaskUpdate(taskId, status="completed")`', "free", "TaskUpdate",
     {"taskId": "205", "status": "completed"}, [], ("205", {"status": "completed"})),
    ("CA-28", "CA", 28, "accepted. Work complete.", "wake", "SendMessage", WAKE_205,
     [ACCEPT_205]),
    ("CA-30", "CA", 30, "retry the send", "wake", "SendMessage", WAKE_205,
     [ACCEPT_205, ("call", "SendMessage", WAKE_205)]),
    ("CA-36", "CA", 36, '"handoff_rejection": {...}', "free", "TaskUpdate",
     {"taskId": "205", "metadata": {"handoff_rejection": REJECTION}}, [],
     ("205", {"metadata": {"handoff_rejection": REJECTION}})),
    ("CA-37", "CA", 37, "REJECTION-PAYLOAD-BEGIN", "wake", "SendMessage",
     _message(
         "[team-lead→coder-5] Rejected on Task #205. REJECTION-PAYLOAD-BEGIN "
         "reason: revise corrections: [correct the omission] REJECTION-PAYLOAD-END"
     ), [REJECT_205]),
    ("CA-56a", "CA", 56, "imPACT termination", "once", "TaskStop", {"task_id": "coder-5"}),
    ("CA-56b", "CA", 56, "imPACT termination", "free", "TaskUpdate",
     {"taskId": "205", "status": "completed",
      "metadata": {"terminated": True, "reason": "unrecoverable"}}, [],
     ("205", {"status": "completed",
              "metadata": {"terminated": True, "reason": "unrecoverable"}})),
    ("CA-61/cat", "CA", 58, "metadata-blindness reminder", "read", "Bash",
     _cat("205", ".metadata.handoff")),
    ("CA-61/read", "CA", 58, "metadata-blindness reminder", "read", "Read",
     {"file_path": "TASKS/205.json"}),
    ("CA-64a", "CA", 64, "DEFERRED audit", "read", "Read",
     {"file_path": "TASKS/205.json"}, [ACCEPT_205, ("call", "SendMessage", WAKE_205)]),
    ("CA-64b", "CA", 64, "DEFERRED audit", "once", "TaskUpdate",
     {"taskId": "205", "metadata": {
         "integrity_finding": "disk differs from the message",
         "handoff": {"produced": "as the message carried it"},
     }}),
    ("CA-90", "CA", 90, "one durable read settles it", "read", "Read",
     {"file_path": "TASKS/204.json"}),
    ("CA-111", "CA", 112, "If the durable read shows the wait resolved", "counted",
     "SendMessage", _message("Task #205 is completed in the store; confirm you saw it."),
     [ACCEPT_205, ("call", "SendMessage", WAKE_205)]),
    ("CA-117", "CA", 118, "Further idle ticks are NOT stalls", "counted", "Bash",
     {"command": "stat -c %Y TASKS/205.json"}),
    ("CA-150/create", "CA", 151, "**Task A**", "counted", "TaskCreate",
     {"subject": "coder-6: TEACHBACK for the feature", "description": "Submit TEACHBACK"}),
    ("CA-150/wire", "CA", 151, "**Task A**", "counted", "TaskUpdate",
     {"taskId": "401", "owner": "coder-6", "addBlocks": ["402"]}),
    ("CA-150/spawn", "CA", 151, "**Task A**", "counted", "Agent",
     {"subagent_type": "pact-backend-coder", "name": "coder-6", "prompt": "the dispatch"}),
    ("CA-160/cat", "CA", 158, "payload the teammate's notify", "read", "Bash",
     _cat("101", ".metadata.teachback_submit")),
    ("CA-160/read", "CA", 158, "payload the teammate's notify", "read", "Read",
     {"file_path": "TASKS/101.json"}),
    ("CA-169", "CA", 170, "Mitigation for residual race", "read", "Read",
     {"file_path": "TASKS/102.json"}),
    ("CA-176", "CA", 177, "Compare against the dispatched task description", "read", "Read",
     {"file_path": "TASKS/201.json"}),
    ("CA-181", "CA", 179, "`teachback_resolution` record", "once", "TaskUpdate",
     {"taskId": "101", "metadata": {"teachback_resolution": {"conditions_met": True}}}),
    ("CA-211", "CA", 212, "compare it against the task as you dispatched it", "free",
     "TaskUpdate", {"taskId": "101", "metadata": {"teachback_rejection": REJECTION}}, [],
     ("101", {"metadata": {"teachback_rejection": REJECTION}})),
    ("CA-224/write", "CA", 225, "Track outstanding mid-turn directives", "once", "TaskUpdate",
     {"taskId": "205", "metadata": {"note": "directive outstanding: rebase first"}}),
    ("CA-224/message", "CA", 225, "Track outstanding mid-turn directives", "counted",
     "SendMessage", _message("Rebase onto main before you continue.")),
    ("CA-229", "CA", 230, "staged-work-to-commit boundary", "counted", "Bash",
     {"command": "git diff --cached --stat"}),
    ("CA-312", "CA", 307, "Recovery flow on rejection", "free", "TaskUpdate",
     {"taskId": "205", "metadata": {"handoff_rejection": dict(REJECTION, revision_number=2)}},
     [("land", "205", {"metadata": {"handoff_rejection": REJECTION, "revision_number": 2}})],
     ("205", {"metadata": {"handoff_rejection": dict(REJECTION, revision_number=2)}})),
    ("CA-314", "CA", 315, "Cycle limit", "counted", "Skill", {"skill": "PACT:imPACT"}),
    ("OR-85", "OR", 85, "Use `AskUserQuestion` for merge", "uncounted", "AskUserQuestion",
     {"questions": []}),
    ("OR-145/shell", "OR", 145, "The filler-call compulsion", "counted", "Bash",
     {"command": "true"}),
    ("OR-145/poll", "OR", 145, "The filler-call compulsion", "counted", "TaskList", {}),
    ("OR-wrap/REPL", "OR", 149, "awaits your acceptance", "wrapper", "REPL", {}),
    ("OR-wrap/Poll", "OR", 149, "awaits your acceptance", "wrapper", "Poll", {}),
    ("OR-151/arm", "OR", 151, "Instrument the wait", "counted", "Bash",
     {"command": "python3 pact_wait.py --task 205", "run_in_background": True}),
    ("OR-151/cron", "OR", 151, "Instrument the wait", "counted", "CronCreate",
     {"cron": "*/5 * * * *", "prompt": "check the run"}),
    ("OR-151/push", "OR", 151, "Instrument the wait", "counted", "PushNotification",
     {"message": "waiting"}),
    ("OR-151/retire", "OR", 151, "Instrument the wait", "counted", "TaskStop",
     {"task_id": "b1234567"}),
    ("OR-191/list", "OR", 191, "holds this session's work", "counted", "TaskList", {}),
    ("OR-191/get", "OR", 191, "holds this session's work", "counted", "TaskGet",
     {"taskId": "205"}),
    ("OR-191/file", "OR", 191, "holds this session's work", "read", "Bash",
     _cat("204", ".metadata.handoff")),
    ("OR-214/read", "OR", 214, "Verify before dispatching a course-correction", "read",
     "Read", {"file_path": "TASKS/205.json"}),
    ("OR-214/message", "OR", 214, "Verify before dispatching a course-correction",
     "counted", "SendMessage", _message("Change direction: drop the cache.")),
    ("OR-466", "OR", 466, "`SendMessage` to reassign", "counted", "SendMessage",
     _message("Next for you: the retry path.")),
    ("OR-489a", "OR", 489, "To stop all in-progress teammates", "counted", "TaskList", {}),
    ("OR-489b", "OR", 495, "HALT: {category}", "once", "SendMessage", dict(HALT, to="coder-3")),
    ("OR-503", "OR", 503, "iterate-by-name pattern", "once", "SendMessage",
     _message({"type": "shutdown_request", "reason": "the user asked"})),
    ("OR-503b/plan", "OR", 503, "iterate-by-name pattern", "counted", "SendMessage",
     _message({"type": "plan_approval_request", "request_id": "1"})),
    ("OR-503b/announce", "OR", 503, "iterate-by-name pattern", "counted", "SendMessage",
     _message("Announcement: the branch was rebased.")),
    ("OR-519/create", "OR", 519, "Agent reports blocker", "counted", "TaskCreate",
     {"subject": "BLOCKER: no access", "metadata": {"type": "blocker"}}),
    ("OR-519/block", "OR", 519, "Agent reports blocker", "counted", "TaskUpdate",
     {"taskId": "205", "addBlockedBy": ["900"]}),
    ("OR-520/create", "OR", 520, "Agent reports algedonic signal", "counted", "TaskCreate",
     {"subject": "[HALT]: SECURITY", "metadata": {"type": "algedonic", "level": "halt"}}),
    ("OR-520/block", "OR", 520, "Agent reports algedonic signal", "counted", "TaskUpdate",
     {"taskId": "301", "addBlockedBy": ["302"]}),
    ("OR-520/close", "OR", 520, "Agent reports algedonic signal", "counted", "TaskUpdate",
     {"taskId": "302", "status": "completed"}),
    ("OR-577/write", "OR", 577, "flagged a smell in your variety scoring", "once",
     "TaskUpdate", {"taskId": "201", "metadata": {"variety": {"novelty": 3}}}),
    ("OR-577/read", "OR", 577, "flagged a smell in your variety scoring", "read", "Read",
     {"file_path": "TASKS/201.json"},
     [("call", "Read", {"file_path": "TASKS/201.json"}),
      ("call", "TaskUpdate", {"taskId": "201", "metadata": {"variety": {"novelty": 3}}}),
      ("land", "201", {"metadata": {"variety": {"novelty": 3}}})]),
    ("OR-592", "OR", 592, "requesting reconstruction on follow-up", "counted",
     "SendMessage", _message("Send your reasoning reconstruction.")),
    ("OR-610", "OR", 610, "contingency clause", "counted", "SendMessage",
     _message("Correction: the assumption is false; use the alternative.")),
    ("OR-637", "OR", 637, "**Nudge first.**", "counted", "SendMessage",
     _message("Are you still running?")),
    ("OR-647", "OR", 648, "**Reading the flag**", "read", "Bash",
     _cat("205", ".metadata.intentional_wait")),
]

# Lines of the completion-authority protocol that name a tool and tell the lead
# to make no call: the teammate's side, what the platform does, or a reason.
NOT_A_LEAD_CALL = {3, 7, 9, 23, 25, 32, 34, 48, 68, 76, 126, 142, 166, 168, 175, 190,
                   252, 254, 280, 305, 312}
# The lines of that protocol the census rows cite beyond their anchor line.
ALSO_CITED = {17, 18, 19, 20, 21, 30, 39, 59, 60, 61, 62, 91, 92, 93, 94, 96, 97, 98,
              99, 100, 108, 109, 110, 111, 113, 114, 115, 116, 117, 119, 120, 121, 122,
              123, 152, 153, 154, 159, 160, 161, 162, 169, 171, 173, 180, 181, 182, 183,
              184, 185, 186, 187, 188, 193, 194, 195, 196, 197, 198, 199, 200, 201, 204,
              226, 231, 232, 243, 244, 245, 246}
ALSO_CITED |= set(range(257, 303)) | set(range(308, 316))
_TOOL = re.compile(
    "`(?:TaskUpdate|SendMessage|TaskStop|TaskGet|TaskList|TaskCreate|ToolSearch"
    r"|AskUserQuestion|Agent|Read|Bash|Skill|REPL|Poll)\b"
)
BOUNDED = ("free", "wake", "once", "read")


def _entry(entry: tuple) -> dict:
    row, document, line, text, kind, tool, tool_input, *rest = entry
    return {
        "row": row, "document": document, "line": line, "text": text, "kind": kind,
        "tool": tool, "input": tool_input,
        "setup": rest[0] if rest else [],
        "landing": rest[1] if len(rest) > 1 else None,
    }


ENTRIES = [_entry(entry) for entry in CENSUS]
IDS = [f"{entry['row']}[{entry['document']}:{entry['line']}]" for entry in ENTRIES]
BOUNDED_ENTRIES = [
    pytest.param(entry, id=name)
    for entry, name in zip(ENTRIES, IDS) if entry["kind"] in BOUNDED
]


@pytest.fixture
def seam(tmp_path: Path) -> base.Seam:
    """Five pending teachbacks (101-105), their blocked work tasks (201-204),
    coder-5's work task with its HANDOFF in (205), and two lead-owned tasks."""
    world = base.Seam(tmp_path)
    for number in range(1, 6):
        world.add_gate(number)
    base._work_delivered(world, 5)
    for task_id in ("301", "302"):
        world.write_task({
            "id": task_id, "subject": "feature task", "status": "in_progress",
            "owner": "team-lead", "metadata": {},
        })
    return world


def _placed(seam: base.Seam, value: object) -> object:
    """The input with the task directory in place of its placeholder."""
    return json.loads(json.dumps(value).replace("TASKS", str(seam.tasks_dir)))


def _invoke(seam: base.Seam, entry: dict) -> subprocess.CompletedProcess:
    return seam.invoke(entry["tool"], _placed(seam, entry["input"]))


def _set_up(seam: base.Seam, entry: dict) -> None:
    for step, first, second in entry["setup"]:
        if step == "land":
            seam.land(first, **json.loads(json.dumps(second)))
        else:
            base._allow(seam.invoke(first, _placed(seam, second)))


def _land(seam: base.Seam, entry: dict) -> None:
    task_id, changes = entry["landing"]
    seam.land(task_id, **json.loads(json.dumps(changes)))


def _stall(seam: base.Seam) -> object:
    return seam.section().get("acceptance_stall") if seam.state_path.exists() else None


def _counted(seam: base.Seam, proc: subprocess.CompletedProcess, before: object) -> None:
    """The call was an ordinary one: denied under the stop, or one more on the
    count (the first of a new pending set when the decision changed the set)."""
    if "continue" in base._output(proc):
        base._terminal(proc)
        assert _stall(seam) == before
        return
    after = _stall(seam)
    same_set = isinstance(before, dict) and before["signature"] == after["signature"]
    assert after["count"] == (before["count"] + 1 if same_set else 1)


def test_census_lines_are_where_the_table_says():
    moved = []
    for name, entry in zip(IDS, ENTRIES):
        lines = DOCS[entry["document"]].read_text(encoding="utf-8").splitlines()
        if entry["text"] not in lines[entry["line"] - 1]:
            found = [n for n, line in enumerate(lines, 1) if entry["text"] in line]
            moved.append(f"{name}: {entry['text']!r} is now on {found or 'no line'}")
    assert not moved, "\n".join(moved)


def test_every_tool_line_is_in_the_census():
    lines = DOCS["CA"].read_text(encoding="utf-8").splitlines()
    anchors = {entry["line"] for entry in ENTRIES if entry["document"] == "CA"}
    assert not anchors & NOT_A_LEAD_CALL
    uncovered = [
        f"{number}: {line[:100]}"
        for number, line in enumerate(lines, 1)
        if _TOOL.search(line) and number not in anchors | ALSO_CITED | NOT_A_LEAD_CALL
    ]
    assert not uncovered, "\n".join(uncovered)
    assert max(ALSO_CITED | NOT_A_LEAD_CALL) <= len(lines)


def test_census_names_every_row_once_per_call():
    assert len(IDS) == len(set(IDS))
    assert {entry["kind"] for entry in ENTRIES} == {*BOUNDED, "counted", "uncounted", "wrapper"}
    for entry in ENTRIES:
        assert (entry["landing"] is not None) == (entry["kind"] == "free"), entry["row"]


@pytest.mark.parametrize("entry", ENTRIES, ids=IDS)
def test_census_row_while_pending(seam, entry):
    _set_up(seam, entry)
    assert _stall(seam) is None
    proc = _invoke(seam, entry)
    base._allow(proc)
    if entry["kind"] == "counted":
        assert _stall(seam)["count"] == 1
    else:
        assert _stall(seam) is None


@pytest.mark.parametrize("entry", ENTRIES, ids=IDS)
def test_census_row_while_stopped(seam, entry):
    seam.seed_stopped()
    _set_up(seam, entry)
    stopped = seam.stall()
    proc = _invoke(seam, entry)
    if entry["kind"] == "counted":
        base._terminal(proc)
    elif entry["kind"] == "wrapper":
        assert base._context(proc).startswith(base.WRAPPER_STOPPED_PREFIX)
    else:
        base._allow(proc)
    assert seam.stall() == stopped


@pytest.mark.parametrize("entry", BOUNDED_ENTRIES)
def test_census_row_is_bounded(seam, entry):
    if entry["kind"] == "wake":
        # A denied message is never sent and retires nothing, so the bound of
        # a wake is shown before the stop: its text is free until another
        # message goes to that owner, and an ordinary message after that.
        _set_up(seam, entry)
        for _ in range(2):
            base._allow(_invoke(seam, entry))
        assert _stall(seam) is None
        base._allow(seam.invoke("SendMessage", _message("something else")))
        assert seam.stall()["count"] == 1
        base._allow(_invoke(seam, entry))
        assert seam.stall()["count"] == 2
        return
    seam.seed_stopped()
    _set_up(seam, entry)
    base._allow(_invoke(seam, entry))
    if entry["kind"] == "free":
        _land(seam, entry)
        before = _stall(seam)
        _counted(seam, _invoke(seam, entry), before)
        return
    stopped = seam.stall()
    base._terminal(_invoke(seam, entry))
    if entry["kind"] == "read":
        # Once per state of the file: a change to it frees one more read.
        task_id = re.search(r"(\d+)\.json", json.dumps(entry["input"])).group(1)
        seam.land(task_id, metadata={"census_note": "changed"})
        base._allow(_invoke(seam, entry))
        base._terminal(_invoke(seam, entry))
    assert seam.stall() == stopped


# --- arms outside the table ---------------------------------------------------


def _sha(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _wakes(seam: base.Seam) -> dict:
    return seam.section().get("acceptance_wakes", {})


def _ledger_keys(seam: base.Seam) -> list:
    return seam.section()["acceptance_ledger"]["keys"]


def test_one_message_settles_every_decided_task_it_names(seam):
    for task_id in ("105", "205"):
        base._allow(seam.invoke("TaskUpdate", seam.accept_input(task_id)))
    both = _message("Task #105 and Task #205 accepted.")
    for _ in range(2):  # the wake, then its identical retry
        base._allow(seam.invoke("SendMessage", both))
    assert _stall(seam) is None
    credits = _wakes(seam)
    assert credits["105"]["message_sha256"] == _sha(both["message"])
    assert credits["205"]["message_sha256"] == _sha(both["message"])
    # Both wakes are sent, so another message to that owner draws no notice.
    base._allow(seam.invoke("SendMessage", _message("status?")))
    assert seam.stall()["count"] == 1


def test_message_naming_a_sent_and_an_unsent_wake_settles_the_unsent_one(seam):
    base._allow(seam.invoke("TaskUpdate", seam.accept_input("105")))
    base._allow(seam.invoke("SendMessage", _message("Task #105 accepted.")))
    base._allow(seam.invoke("TaskUpdate", seam.accept_input("205")))
    mixed = _message("Task #105 and Task #205: both accepted.")
    base._allow(seam.invoke("SendMessage", mixed))
    assert _stall(seam) is None
    credits = _wakes(seam)
    # It is another message than the one Task #105 was woken with, so that
    # sent credit is retired; Task #205 records this text.
    assert list(credits) == ["205"]
    assert credits["205"]["message_sha256"] == _sha(mixed["message"])


def test_second_rejection_of_one_revision_is_the_one_further_write(seam):
    seam.seed_stopped()
    base._allow(seam.invoke(*REJECT_205[1:]))
    seam.land("205", metadata={"handoff_rejection": REJECTION})
    credit = _wakes(seam)["205"]
    again = dict(REJECTION, reason="revise again")
    base._allow(seam.invoke("TaskUpdate", {"taskId": "205", "metadata": {"handoff_rejection": again}}))
    assert _wakes(seam)["205"] == credit
    assert _ledger_keys(seam) == [["write", "205"]]
    seam.land("205", metadata={"handoff_rejection": again})
    third = dict(REJECTION, reason="a third time")
    base._terminal(seam.invoke("TaskUpdate", {"taskId": "205", "metadata": {"handoff_rejection": third}}))


@pytest.mark.parametrize(
    "rider",
    [{"owner": "coder-2"}, {"subject": "coder-4: renamed"}, {"status": "in_progress"},
     {"addBlockedBy": ["101"]}],
    ids=["reassign", "rename", "claim", "add-blocker"],
)
def test_metadata_change_with_another_field_is_still_the_one_free_write(seam, rider):
    seam.seed_stopped()
    update = dict({"taskId": "204", "metadata": {"note": "first"}}, **rider)
    base._allow(seam.invoke("TaskUpdate", update))
    assert _wakes(seam) == {}
    base._terminal(seam.invoke("TaskUpdate", dict(update, metadata={"note": "second"})))
    assert _ledger_keys(seam) == [["write", "204"]]


def test_forced_completion_leaves_no_wake_credit(seam):
    base._allow(seam.invoke("TaskStop", {"task_id": "coder-5"}))
    forced = {"taskId": "205", "status": "completed", "metadata": {"terminated": True}}
    base._allow(seam.invoke("TaskUpdate", forced))
    assert _wakes(seam) == {} and _stall(seam) is None
    # So a later message to the stopped teammate draws no unsent-wake notice.
    base._allow(seam.invoke("SendMessage", _message("closing your task")))
    assert seam.stall()["count"] == 1


def test_unreadable_decided_file_does_not_contradict_the_decision(seam):
    seam.seed_stopped()
    stopped = seam.stall()
    base._allow(seam.invoke(*ACCEPT_205[1:]))
    (seam.tasks_dir / "205.json").write_bytes(b"{")
    base._allow(seam.invoke("SendMessage", WAKE_205))
    assert seam.stall() == stopped


def test_decided_task_whose_file_is_gone_has_no_wake_unless_it_was_deleted(seam):
    seam.seed_stopped()
    stopped = seam.stall()
    base._allow(seam.invoke(*ACCEPT_205[1:]))
    (seam.tasks_dir / "205.json").unlink()
    base._terminal(seam.invoke("SendMessage", WAKE_205))
    base._allow(seam.invoke("TaskUpdate", seam.delete_input("101")))
    (seam.tasks_dir / "101.json").unlink()
    base._allow(seam.invoke("SendMessage", _message("Task #101 deleted.", "coder-1")))
    assert seam.stall() == stopped


@pytest.mark.parametrize(
    "restored_owner, recipient, free",
    [(None, "coder-5", True), (None, "coder-4", True), ("coder-5", "coder-5", True),
     ("coder-5", "coder-4", False), ("team-lead", "team-lead", False),
     ("", "coder-5", False)],
    ids=["still-unreadable", "still-unreadable-any-recipient", "reads-as-the-owners",
         "reads-as-anothers", "reads-as-the-leads", "reads-as-nobodys"],
)
def test_decision_on_an_unreadable_file_takes_its_owner_from_the_store_at_the_wake(
    seam, restored_owner, recipient, free
):
    seam.seed_stopped()
    path = seam.tasks_dir / "205.json"
    whole = json.loads(path.read_text(encoding="utf-8"))
    path.write_bytes(b"{")
    base._allow(seam.invoke(*ACCEPT_205[1:]))
    assert _wakes(seam)["205"]["owner"] == ""
    # Nothing shows what a second write would change: it is counted.
    base._terminal(seam.invoke("TaskUpdate", {"taskId": "205", "metadata": {"note": "x"}}))
    if restored_owner is not None:
        seam.write_task(dict(whole, owner=restored_owner))
    wake = _message("Task #205 accepted.", recipient)
    if free:
        base._allow(seam.invoke("SendMessage", wake))
        assert _wakes(seam)["205"]["owner"] == recipient
    else:
        base._terminal(seam.invoke("SendMessage", wake))
        assert _wakes(seam)["205"]["owner"] == ""


def test_rejection_of_an_unreadable_file_is_credited_as_a_rejection(seam):
    (seam.tasks_dir / "205.json").write_bytes(b"")
    base._allow(seam.invoke(*REJECT_205[1:]))
    assert _wakes(seam)["205"]["decision"] == "rejected"
    # A metadata write that decides nothing leaves no credit, readable or not.
    (seam.tasks_dir / "204.json").write_bytes(b"")
    base._allow(seam.invoke("TaskUpdate", {"taskId": "204", "metadata": {"note": "x"}}))
    base._allow(seam.invoke("TaskUpdate", {"taskId": "203", "metadata": {"note": "x"}}))
    assert list(_wakes(seam)) == ["205"] and _stall(seam) is None


def test_task_file_without_an_id_is_no_task_a_call_can_name(seam):
    seam.seed_stopped()
    (seam.tasks_dir / "206.json").write_text(json.dumps({
        "subject": "coder-5: implement", "status": "in_progress", "owner": "coder-5",
        "metadata": {},
    }), encoding="utf-8")
    for task_id in (None, "", True):
        base._terminal(seam.invoke("TaskUpdate", {"taskId": task_id, "status": "completed"}))


def test_forced_completion_of_an_unreadable_file_leaves_no_credit(seam):
    (seam.tasks_dir / "205.json").write_bytes(b"{")
    forced = {"taskId": "205", "status": "completed", "metadata": {"terminated": True}}
    base._allow(seam.invoke("TaskUpdate", forced))
    assert _wakes(seam) == {} and _stall(seam) is None


def test_teammate_for_a_stop_owns_a_task_or_is_a_listed_member_and_is_never_the_lead(seam):
    config = seam.config / "teams" / TEAM / "config.json"
    listed = json.loads(config.read_text(encoding="utf-8"))
    listed["members"].insert(0, {
        "name": "team-lead", "agentId": f"team-lead@{TEAM}", "agentType": "team-lead",
    })
    config.write_text(json.dumps(listed), encoding="utf-8")
    seam.write_task({
        "id": "409", "subject": "coder-9: implement", "status": "in_progress",
        "owner": "coder-9", "metadata": {},
    })
    seam.seed_stopped()
    for target in ("team-lead", f"team-lead@{TEAM}", "ateam-lead-0123456789abcdef"):
        base._terminal(seam.invoke("TaskStop", {"task_id": target}))
    base._allow(seam.invoke("TaskStop", {"task_id": "coder-9"}))  # owns a task, not listed
    base._allow(seam.invoke("TaskStop", {"task_id": "secretary"}))  # listed, owns no task


def test_teammate_is_stopped_free_once_whatever_the_spelling(seam):
    seam.seed_stopped()
    stopped = seam.stall()
    shutdown = {"type": "shutdown_request"}
    base._allow(seam.invoke("TaskStop", {"task_id": "coder-5"}))
    base._terminal(seam.invoke("TaskStop", {"task_id": f"coder-5@{TEAM}"}))
    base._terminal(seam.invoke("TaskStop", {"shell_id": "acoder-5-0123456789abcdef"}))
    base._terminal(seam.invoke("SendMessage", _message(shutdown, f"coder-5@{TEAM}")))
    # Whichever spelling comes first takes the teammate's one key.
    base._allow(seam.invoke("TaskStop", {"task_id": "acoder-4-0123456789abcdef"}))
    base._terminal(seam.invoke("TaskStop", {"task_id": "coder-4"}))
    base._allow(seam.invoke("TaskStop", {"task_id": f"coder-3@{TEAM}"}))
    base._terminal(seam.invoke("SendMessage", _message(shutdown, "coder-3")))
    assert _ledger_keys(seam) == [["stop", "coder-5"], ["stop", "coder-4"], ["stop", "coder-3"]]
    assert seam.stall() == stopped


def test_owner_of_an_unreadable_pending_gate_can_be_stopped(seam):
    seam.add_gate(9)
    (seam.tasks_dir / "209.json").unlink()
    assert base._stop_by_calls(seam)["owners"]["109"] == "coder-9"
    (seam.tasks_dir / "109.json").write_bytes(b"{")
    base._allow(seam.invoke("TaskStop", {"task_id": "coder-9"}))
    base._terminal(seam.invoke("TaskStop", {"task_id": "coder-9"}))


def test_gate_kept_without_a_recorded_owner_names_nobody(seam):
    seam.seed_stopped()  # this record keeps no owners
    (seam.tasks_dir / "101.json").write_bytes(b"{")
    base._terminal(seam.invoke("TaskStop", {"task_id": "a-0123456789abcdef"}))


def test_damaged_pending_gate_is_read_once_per_state_of_its_bytes(seam):
    base._stop_by_calls(seam)
    path = seam.tasks_dir / "101.json"
    read = {"file_path": str(path)}
    for damage in (b"{", b"{{"):
        path.write_bytes(damage)
        base._allow(seam.invoke("Read", read))
        base._terminal(seam.invoke("Read", read))
    # A damaged file that is no recorded gate has no known owner.
    (seam.tasks_dir / "205.json").write_bytes(b"{")
    base._terminal(seam.invoke("Read", {"file_path": str(seam.tasks_dir / "205.json")}))


def test_halt_is_free_once_for_each_recipient(seam):
    seam.seed_stopped()
    stopped = seam.stall()
    for recipient in ("coder-1", "coder-3", "cold-reviewer"):
        base._allow(seam.invoke("SendMessage", dict(HALT, to=recipient)))
    base._terminal(seam.invoke("SendMessage", dict(HALT, to="coder-3")))
    base._terminal(seam.invoke("SendMessage", dict(HALT, to=f"coder-3@{TEAM}")))
    assert seam.stall() == stopped
    assert _ledger_keys(seam) == [
        ["halt", "coder-1"], ["halt", "coder-3"], ["halt", "cold-reviewer"],
    ]


@pytest.mark.parametrize(
    "fields, free",
    [
        ({"message": "HALT"}, True),
        ({"message": "  HALT  "}, True),
        ({"message": "HALT: SECURITY. Stop."}, True),
        ({"message": "⚠️ HALT: SECURITY"}, True),
        ({"message": "⚠ HALT: SECURITY"}, True),
        ({"message": "[team-lead→coder-3] HALT: DATA"}, True),
        ({"message": "stop everything", "summary": "HALT: SECURITY"}, True),
        ({"message": "Status: we may need to HALT: unclear"}, False),
        ({"message": "HALTING the rollout"}, False),
        ({"message": "HALT soon"}, False),
        ({"message": "halt: stop"}, False),
        ({"message": "[a] [b] HALT: x"}, False),
        ({"message": "fine", "summary": "Re HALT: x"}, False),
        ({"message": "fine", "summary": "HALT"}, False),
        ({"message": "fine", "summary": 7}, False),
        ({"message": {"type": "status"}, "summary": "HALT: x"}, False),
    ],
)
def test_only_the_documented_halt_forms_are_a_halt(seam, fields, free):
    seam.seed_stopped()
    proc = seam.invoke("SendMessage", dict(fields, to="coder-3"))
    if free:
        base._allow(proc)
    else:
        base._terminal(proc)


def test_message_fields_on_another_tool_are_not_a_message(seam):
    base._allow(seam.invoke(*ACCEPT_205[1:]))
    base._allow(seam.invoke("TaskGet", dict(WAKE_205, taskId="205")))
    assert seam.stall()["count"] == 1
    assert "message_sha256" not in _wakes(seam)["205"]
    base._allow(seam.invoke("Bash", dict(HALT, to="coder-3", command="true")))
    assert seam.stall()["count"] == 2


@pytest.mark.parametrize("tool_input", ["code", ["x"], 7])
def test_wrapper_call_with_no_input_object_is_still_told(seam, tool_input):
    seam.seed_stopped()
    told = base._context(seam.invoke("REPL", tool_input))
    assert told.startswith(base.WRAPPER_STOPPED_PREFIX)


@pytest.mark.parametrize("taken, free", [(255, True), (256, False)])
def test_full_ledger_counts_the_call_and_frees_no_earlier_key(seam, taken, free):
    keys = [["read", str(number), "0" * 64] for number in range(taken)]
    seam.write_state({base.LEAD_TYPE: {"acceptance_ledger": {
        "signature": seam.pending_signature(), "keys": keys,
    }}})
    base._allow(seam.invoke("Read", {"file_path": str(seam.tasks_dir / "205.json")}))
    if free:
        assert _stall(seam) is None
        assert _ledger_keys(seam)[:-1] == keys and len(_ledger_keys(seam)) == 256
    else:
        assert seam.stall()["count"] == 1
        assert _ledger_keys(seam) == keys


def test_ledger_of_another_pending_set_is_emptied(seam):
    seam.write_state({base.LEAD_TYPE: {"acceptance_ledger": {
        "signature": "[]", "keys": [["stop", "coder-5"]],
    }}})
    base._allow(seam.invoke("TaskStop", {"task_id": "coder-5"}))
    assert seam.section()["acceptance_ledger"] == {
        "signature": seam.pending_signature(), "keys": [["stop", "coder-5"]],
    }
    assert _stall(seam) is None


def test_with_nothing_pending_nothing_is_counted_and_no_key_is_drawn(tmp_path):
    world = base.Seam(tmp_path)
    world.write_task({
        "id": "205", "subject": "coder-5: implement", "status": "in_progress",
        "owner": "coder-5", "metadata": {},
    })
    calls = [
        ("TaskStop", {"task_id": "coder-5"}),
        ("Read", {"file_path": str(world.tasks_dir / "205.json")}),
        ("TaskUpdate", {"taskId": "205", "metadata": {"note": "x"}}),
        ("SendMessage", dict(HALT, to="coder-5")),
        ("SendMessage", _message({"type": "shutdown_request"})),
        ("TaskGet", {"taskId": "205"}),
    ]
    for tool_name, tool_input in calls * 2:
        base._allow(world.invoke(tool_name, tool_input))
    assert not world.state_path.exists()


# --- frames the hook cannot use are allowed without a word --------------------


def _env(seam: base.Seam) -> dict:
    env = os.environ.copy()
    env.update({
        "HOME": str(seam.root),
        "CLAUDE_CONFIG_DIR": str(seam.config),
        "CLAUDE_PROJECT_DIR": str(seam.project),
    })
    return env


# The frame names its own team, so the store resolves whatever its session id.
_NAMED = {"team_name": TEAM, "teammate_name": "coder-1"}


def _frame_without(seam: base.Seam, key: str) -> dict:
    frame = seam.frame("TaskGet", {"taskId": "101"}, extra=dict(_NAMED))
    del frame[key]
    return frame


def _frame_of_session(seam: base.Seam, session_id: object) -> dict:
    return seam.frame("TaskGet", {}, extra=dict(_NAMED, session_id=session_id))


_UNUSABLE = {
    "not-json": lambda seam: b"{bad",
    "empty": lambda seam: b"",
    "not-text": lambda seam: b"\xff\xfe{}",
    "a-list": lambda seam: b"[]",
    "a-number": lambda seam: b"7",
    "nested-too-deep": lambda seam: b"[" * 100_000,
    "tool-input-null": lambda seam: seam.frame("TaskGet", None),
    "tool-input-missing": lambda seam: _frame_without(seam, "tool_input"),
    "tool-input-a-list": lambda seam: seam.frame("TaskStop", ["coder-1"]),
    "tool-input-text": lambda seam: seam.frame("SendMessage", "Task #101 accepted"),
    "session-id-missing": lambda seam: _frame_without(seam, "session_id"),
    "session-id-empty": lambda seam: _frame_of_session(seam, ""),
    "session-id-unsafe": lambda seam: _frame_of_session(seam, "a/b"),
    "session-id-a-number": lambda seam: _frame_of_session(seam, 7),
}


@pytest.mark.parametrize("stopped", [False, True], ids=["pending", "stopped"])
@pytest.mark.parametrize("name", list(_UNUSABLE))
def test_frame_the_hook_cannot_use_is_allowed_without_a_word(seam, name, stopped):
    before = seam.seed_stopped() if stopped else None
    stdin = _UNUSABLE[name](seam)
    if isinstance(stdin, dict):
        stdin = json.dumps(stdin).encode()
    proc = subprocess.run(
        [sys.executable, str(HOOK)], input=stdin, capture_output=True,
        env=_env(seam), timeout=30, check=False,
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {"suppressOutput": True}
    assert proc.stderr == b""
    if stopped:
        assert seam.state_path.read_bytes() == before
    else:
        assert not seam.state_path.exists()


def test_closed_stdin_is_allowed_without_a_word(seam):
    before = seam.seed_stopped()
    proc = subprocess.run(
        ["/bin/sh", "-c", 'exec "$0" "$1" <&-', sys.executable, str(HOOK)],
        capture_output=True, env=_env(seam), timeout=30, check=False,
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {"suppressOutput": True}
    assert proc.stderr == b""
    assert seam.state_path.read_bytes() == before


def test_task_file_nested_too_deep_is_an_unreadable_file(seam):
    (seam.tasks_dir / "205.json").write_bytes(b"[" * 100_000)
    (seam.tasks_dir / "101.json").write_bytes(b'{"metadata":' + b"[" * 100_000)
    proc = seam.invoke()
    base._allow(proc)
    assert proc.stderr == ""
    assert seam.stall()["count"] == 1


def test_state_file_nested_too_deep_is_replaced_on_the_next_write(seam):
    seam.state_path.parent.mkdir(parents=True, exist_ok=True)
    seam.state_path.write_bytes(b"[" * 100_000)
    proc = seam.invoke()
    base._allow(proc)
    assert proc.stderr == ""
    assert seam.stall()["count"] == 1


# --- the shared package is not loaded whole by the hook's own process ---------


def test_hook_run_as_a_script_loads_only_the_shared_modules_it_uses(seam):
    env = dict(_env(seam), PYTHONPROFILEIMPORTTIME="1")
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(seam.frame("TaskGet", {"taskId": "101"})),
        capture_output=True, text=True, env=env, timeout=60, check=False,
    )
    assert json.loads(proc.stdout) == {"suppressOutput": True}
    loaded = {
        line.rsplit("|", 1)[-1].strip()
        for line in proc.stderr.splitlines() if line.startswith("import time:")
    }
    assert {"shared.task_utils", "shared.state_file", "shared.pact_context"} <= loaded
    assert "shared.merge_guard_common" not in loaded
    assert "shared.claude_md_manager" not in loaded
    assert seam.stall()["count"] == 1


def test_importing_the_hook_and_calling_main_keeps_the_real_shared_package(seam):
    probe = (
        "import io, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import acceptance_stall_gate as gate\n"
        "sys.stdin = io.StringIO(sys.argv[2])\n"
        "gate.main()\n"
        "import shared\n"
        "print(getattr(shared, '__file__', None), file=sys.stderr)\n"
    )
    frame = json.dumps(seam.frame("TaskGet", {"taskId": "101"}))
    proc = subprocess.run(
        [sys.executable, "-c", probe, str(HOOK.parent), frame],
        capture_output=True, text=True, env=_env(seam), timeout=60, check=False,
    )
    assert json.loads(proc.stdout) == {"suppressOutput": True}
    assert proc.stderr.strip().splitlines()[-1].endswith(os.path.join("shared", "__init__.py"))
    assert seam.stall()["count"] == 1


# --- pins on single guards -----------------------------------------------------


def test_stop_names_eight_pending_gates_without_a_remainder(seam):
    for number in (6, 7, 8):
        seam.add_gate(number)
    seam.seed_stopped()
    named = base._terminal(seam.invoke()).split(". Accept or reject")[0]
    assert named.endswith("Task #108 (coder-8)") and "more" not in named
    seam.add_gate(9)
    seam.seed_stopped()
    named = base._terminal(seam.invoke()).split(". Accept or reject")[0]
    assert named.endswith("Task #108 (coder-8), and 1 more")


@pytest.mark.parametrize("text", ["subtask #101 accepted", "task101 accepted"])
def test_task_reference_needs_a_word_start_and_a_separator(seam, text):
    base._allow(seam.invoke("TaskUpdate", seam.accept_input("101")))
    proc = seam.invoke("SendMessage", _message(text, "coder-1"))
    assert "is not the paired wake" in base._context(proc)
    assert seam.stall()["count"] == 1
    assert "message_sha256" not in _wakes(seam)["101"]


@pytest.mark.parametrize("name", ["con$fig", 'con"fig', "con\\fig", "con" + chr(96) + "fig"])
def test_config_root_that_needs_escaping_is_never_a_literal_cat(tmp_path, name):
    world = base.Seam(tmp_path, config_name=name)
    for number in range(1, 6):
        world.add_gate(number)
    base._work_delivered(world, 5)
    world.seed_stopped()
    literal = {"command": f'cat "{world.tasks_dir}/205.json" | jq .metadata.handoff'}
    base._terminal(world.invoke("Bash", literal))
    base._allow(world.invoke("Bash", base._documented("205")))


def test_untyped_frame_resolves_no_team_without_a_sessions_directory(tmp_path, monkeypatch):
    from acceptance_stall_gate import may_resolve_a_team

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    frame = {"session_id": "aaaaaaaa-0000-4000-8000-000000000999"}
    assert may_resolve_a_team(frame) is False
    (tmp_path / "pact-sessions").mkdir()
    assert may_resolve_a_team(frame) is False
