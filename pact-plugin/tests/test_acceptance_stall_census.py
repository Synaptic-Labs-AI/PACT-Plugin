"""One arm per row of the census of calls the lead files tell the lead to make.

Each entry of CENSUS is one call that protocols/pact-completion-authority.md
(CA) or agents/pact-orchestrator.md (OR) tells the lead to make, with the
verdict the acceptance-stall hook gives it while a teachback is pending. The
real hook runs as a subprocess against real task and state files.

The rule under test: the hook counts only calls to the tools COUNTED_TOOLS
names, each of which changes something or messages someone. A call to any
other tool is never counted, whether or not the hook has heard of the tool,
and neither is a foreground shell command made only of read-only commands.

Every entry has a pending arm (an uncounted call leaves the count alone, a
counted one adds one) and a stopped arm (an uncounted call is allowed and
leaves the stop as it was; a counted one is denied, the first two times with
the turn left running and from then on with the turn ended). Every entry
whose freedom is bounded has a bound arm: the repeat that the bound makes an
ordinary call.

Entries are tied to their sentence by a phrase of it, not by a line number,
and PINS holds a digest of that whole sentence, so an entry goes red when its
sentence is deleted, negated or otherwise edited. A sentence added beside it,
such as one on the next line that negates it, is outside the digest and is not
seen, except where the pinned sentence has no end mark before its paragraph
ends.
test_census_phrases_are_in_the_lead_files names every entry whose phrase is
gone. test_every_line_naming_a_countable_tool_is_covered fails when either
file gains a line that names a tool the hook can count and that no entry and
no COVERED phrase accounts for; a line that names only never-counted tools
needs no entry, because the rule covers it.
"""

from __future__ import annotations

import collections
import hashlib
import html
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

import tests.test_acceptance_stall_gate as base
from helpers import CHILD_PYTHON

HOOK = base.HOOK
TEAM = base.TEAM
PLUGIN = Path(__file__).resolve().parents[1]
DOCS = {
    "CA": PLUGIN / "protocols" / "pact-completion-authority.md",
    "OR": PLUGIN / "agents" / "pact-orchestrator.md",
}
REJECTION = dict(base._REJECTION)
RECONSTRUCT = dict(REJECTION, reason="missing_reasoning_reconstruction")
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


def _read(task_id: str) -> dict:
    return {"file_path": f"TASKS/{task_id}.json"}


ACCEPT_205 = ("call", "TaskUpdate", {"taskId": "205", "status": "completed"})
REJECT_205 = ("call", "TaskUpdate", {"taskId": "205", "metadata": {"handoff_rejection": REJECTION}})
REJECT_101 = ("call", "TaskUpdate", {"taskId": "101", "metadata": {"teachback_rejection": RECONSTRUCT}})
WAKE_205 = _message("[team-lead→coder-5] Task #205 accepted. Work complete.")
FORCED = {"status": "completed", "metadata": {"terminated": True, "reason": "unrecoverable"}}

# kind: "free" (a decision: uncounted three times per state of the task's
# file), "wake" (uncounted for three sends of one text), "once" (one key of
# the ledger), "counted", "uncounted" (never counted, never denied) or
# "wrapper".
# Fields: row, document, a phrase of the sentence, kind, tool, input, then
# optional setup steps (uncounted calls and store writes made first) and, for
# a decision, the store change that shows it landed.
CENSUS = [
    ("CA-15", "CA", "**Load deferred tools.**", "uncounted", "ToolSearch",
     {"query": "select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage"}),
    ("CA-17/respawn", "CA", "**Check the lead session.**", "counted", "Agent",
     {"subagent_type": "pact-backend-coder", "name": "coder-6", "prompt": "the dispatch again"}),
    ("CA-17/shell", "CA", "**Check the lead session.**", "counted", "Bash",
     {"command": "claude --version"}),
    ("CA-22", "CA", "**Relay residual structured content.**", "once", "TaskUpdate",
     {"taskId": "205", "metadata": {"handoff": {"produced": "relayed by message"}}}),
    ("CA-27", "CA", '`TaskUpdate(taskId, status="completed")` — status flip', "free", "TaskUpdate",
     {"taskId": "205", "status": "completed"}, [], ("205", {"status": "completed"})),
    ("CA-28", "CA", "accepted. Work complete.", "wake", "SendMessage", WAKE_205,
     [ACCEPT_205]),
    ("CA-30", "CA", "retry the send", "wake", "SendMessage", WAKE_205,
     [ACCEPT_205, ("call", "SendMessage", WAKE_205)]),
    ("CA-36", "CA", '"handoff_rejection": {...}', "free", "TaskUpdate",
     {"taskId": "205", "metadata": {"handoff_rejection": REJECTION}}, [],
     ("205", {"metadata": {"handoff_rejection": REJECTION}})),
    ("CA-36s", "CA", "write the current UTC time to the second", "uncounted", "Bash",
     {"command": "date -u +%Y-%m-%dT%H:%M:%S+00:00"}),
    ("CA-37", "CA", "REJECTION-PAYLOAD-BEGIN", "wake", "SendMessage",
     _message(
         "[team-lead→coder-5] Rejected on Task #205. REJECTION-PAYLOAD-BEGIN "
         "reason: revise corrections: [correct the omission] REJECTION-PAYLOAD-END"
     ), [REJECT_205]),
    # The teammate that is stopped and force-completed has nothing pending.
    ("CA-56a", "CA", "imPACT termination", "once", "TaskStop", {"task_id": "coder-9"}),
    ("CA-56b", "CA", "imPACT termination", "free", "TaskUpdate",
     dict(FORCED, taskId="409"), [], ("409", FORCED)),
    ("CA-61/cat", "CA", "metadata-blindness reminder", "uncounted", "Bash",
     _cat("205", ".metadata.handoff")),
    ("CA-61/documented", "CA", "metadata-blindness reminder", "uncounted", "Bash",
     base._documented("205")),
    ("CA-61/read", "CA", "metadata-blindness reminder", "uncounted", "Read", _read("205")),
    ("CA-64a", "CA", "DEFERRED audit", "uncounted", "Read", _read("205"),
     [ACCEPT_205, ("call", "SendMessage", WAKE_205)]),
    ("CA-64b", "CA", "DEFERRED audit", "once", "TaskUpdate",
     {"taskId": "205", "metadata": {
         "integrity_finding": "disk differs from the message",
         "handoff": {"produced": "as the message carried it"},
     }}),
    ("CA-90", "CA", "one durable read settles it", "uncounted", "Read", _read("204")),
    ("CA-111", "CA", "If the durable read shows the wait resolved", "counted",
     "SendMessage", _message("Task #205 is completed in the store; confirm you saw it."),
     [ACCEPT_205, ("call", "SendMessage", WAKE_205)]),
    ("CA-117", "CA", "Further idle ticks are NOT stalls", "uncounted", "Bash",
     {"command": "stat -c %Y TASKS/205.json"}),
    ("CA-150/create", "CA", "**Task A**", "counted", "TaskCreate",
     {"subject": "coder-6: TEACHBACK for the feature", "description": "Submit TEACHBACK"}),
    ("CA-150/wire", "CA", "**Task A**", "counted", "TaskUpdate",
     {"taskId": "401", "owner": "coder-6", "addBlocks": ["402"]}),
    ("CA-150/spawn", "CA", "**Task A**", "counted", "Agent",
     {"subagent_type": "pact-backend-coder", "name": "coder-6", "prompt": "the dispatch"}),
    ("CA-160/cat", "CA", "payload the teammate's notify", "uncounted", "Bash",
     _cat("101", ".metadata.teachback_submit")),
    ("CA-160/read", "CA", "payload the teammate's notify", "uncounted", "Read", _read("101")),
    # The read again, of a file that did not change in between.
    ("CA-169", "CA", "Mitigation for residual race", "uncounted", "Read", _read("102"),
     [("call", "Read", _read("102"))]),
    ("CA-176", "CA", "Compare against the dispatched task description", "uncounted",
     "Read", _read("201")),
    ("CA-181", "CA", "`teachback_resolution` record", "once", "TaskUpdate",
     {"taskId": "101", "metadata": {"teachback_resolution": {"conditions_met": True}}}),
    ("CA-211", "CA", "compare it against the task as you dispatched it", "free",
     "TaskUpdate", {"taskId": "101", "metadata": {"teachback_rejection": REJECTION}}, [],
     ("101", {"metadata": {"teachback_rejection": REJECTION}})),
    ("CA-224/write", "CA", "Track outstanding mid-turn directives", "once", "TaskUpdate",
     {"taskId": "205", "metadata": {"note": "directive outstanding: rebase first"}}),
    ("CA-224/message", "CA", "Track outstanding mid-turn directives", "counted",
     "SendMessage", _message("Rebase onto main before you continue.")),
    ("CA-229", "CA", "staged-work-to-commit boundary", "uncounted", "Bash",
     {"command": "git diff --cached --stat"}),
    ("CA-312", "CA", "Recovery flow on rejection", "free", "TaskUpdate",
     {"taskId": "205", "metadata": {"handoff_rejection": dict(REJECTION, revision_number=2)}},
     [("land", "205", {"metadata": {"handoff_rejection": REJECTION, "revision_number": 2}})],
     ("205", {"metadata": {"handoff_rejection": dict(REJECTION, revision_number=2)}})),
    ("CA-314", "CA", "Cycle limit", "uncounted", "Skill", {"skill": "PACT:imPACT"}),
    ("OR-53", "OR", "project-file`", "uncounted", "Bash",
     {"command": 'python3 "PLUGIN/skills/pact-memory/scripts/cli.py" project-file'}),
    ("OR-85", "OR", "Use `AskUserQuestion` for merge", "uncounted", "AskUserQuestion",
     {"questions": []}),
    ("OR-145/shell", "OR", "The filler-call compulsion", "counted", "Bash",
     {"command": "true"}),
    ("OR-145/sleep", "OR", "The filler-call compulsion", "counted", "Bash",
     {"command": "sleep 30"}),
    ("OR-145/poll", "OR", "The filler-call compulsion", "uncounted", "TaskList", {}),
    ("OR-wrap/REPL", "OR", "awaits your acceptance", "wrapper", "REPL", {}),
    ("OR-wrap/Poll", "OR", "awaits your acceptance", "wrapper", "Poll", {}),
    ("OR-151/arm", "OR", "Instrument the wait", "counted", "Bash",
     {"command": "python3 pact_wait.py --task 205", "run_in_background": True}),
    ("OR-179", "OR", "schedule a recurring `CronCreate` alongside it", "counted", "CronCreate",
     {"cron": "*/5 * * * *", "prompt": "check the run"}),
    ("OR-177", "OR", "send a `PushNotification` in the same turn", "counted", "PushNotification",
     {"message": "waiting"}),
    ("OR-151/retire", "OR", "Instrument the wait", "counted", "TaskStop",
     {"task_id": "b1234567"}),
    ("OR-189/worktrees", "OR", "identify active feature work", "uncounted", "Bash",
     {"command": "git worktree list"}),
    ("OR-189/journal", "OR", "Read session journal", "uncounted", "Read",
     {"file_path": "TASKS/session-journal.jsonl"}),
    ("OR-189/list", "OR", "holds this session's work", "uncounted", "TaskList", {}),
    ("OR-189/get", "OR", "on priority tasks for status and blocking", "uncounted", "TaskGet",
     {"taskId": "205"}),
    ("OR-189/file", "OR", "on priority tasks for status and blocking", "uncounted", "Bash",
     _cat("204", ".metadata.handoff")),
    ("OR-214/read", "OR", "Verify before dispatching a course-correction", "uncounted",
     "Read", _read("205")),
    ("OR-214/message", "OR", "Verify before dispatching a course-correction",
     "counted", "SendMessage", _message("Change direction: drop the cache.")),
    ("OR-296/write", "OR", "Before using `Edit` or `Write` on any file", "counted", "Write",
     {"file_path": "TASKS/notes.md", "content": "x"}),
    ("OR-296/edit", "OR", "Before using `Edit` or `Write` on any file", "counted", "Edit",
     {"file_path": "TASKS/notes.md", "old_string": "x", "new_string": "y"}),
    ("OR-466", "OR", "`SendMessage` to reassign", "counted", "SendMessage",
     _message("Next for you: the retry path.")),
    ("OR-489a", "OR", "To stop all in-progress teammates", "uncounted", "TaskList", {}),
    ("OR-489b", "OR", "HALT: {category}", "once", "SendMessage", dict(HALT, to="coder-3")),
    ("OR-503", "OR", "iterate-by-name pattern", "once", "SendMessage",
     _message({"type": "shutdown_request", "reason": "the user asked"})),
    ("OR-503b/plan", "OR", "iterate-by-name pattern", "counted", "SendMessage",
     _message({"type": "plan_approval_request", "request_id": "1"})),
    ("OR-503b/announce", "OR", "iterate-by-name pattern", "counted", "SendMessage",
     _message("Announcement: the branch was rebased.")),
    # A signal task (900 a blocker, 302 a HALT) is free to create once per
    # identical input, eight per pending set; its block edges are free once per
    # task and edge list.
    ("OR-519/create", "OR", "Agent reports blocker", "once", "TaskCreate",
     {"subject": "BLOCKER: no access", "metadata": {"type": "blocker"}}),
    ("OR-519/block", "OR", "Agent reports blocker", "once", "TaskUpdate",
     {"taskId": "205", "addBlockedBy": ["900"]}),
    ("OR-520/create", "OR", "Agent reports algedonic signal", "once", "TaskCreate",
     {"subject": "[HALT]: SECURITY", "metadata": {"type": "algedonic", "level": "halt"}}),
    ("OR-520/block", "OR", "Agent reports algedonic signal", "once", "TaskUpdate",
     {"taskId": "301", "addBlockedBy": ["302"]}),
    ("OR-520/blocks", "OR", "Agent reports algedonic signal", "once", "TaskUpdate",
     {"taskId": "302", "addBlocks": ["301"]}),
    # An edge between two tasks neither of which is a signal task is counted.
    ("OR-520/other-edge", "OR", "Agent reports algedonic signal", "counted", "TaskUpdate",
     {"taskId": "301", "addBlockedBy": ["205"]}),
    # Closing a signal task is free once per signal task.
    ("OR-520/close", "OR", "Agent reports algedonic signal", "once", "TaskUpdate",
     {"taskId": "302", "status": "completed"}),
    ("OR-564", "OR", 'You MUST `Read(file_path="../protocols/pact-completion-authority.md")`',
     "uncounted", "Read", {"file_path": "PLUGIN/protocols/pact-completion-authority.md"}),
    ("OR-577/write", "OR", "flagged a smell in your variety scoring", "once",
     "TaskUpdate", {"taskId": "201", "metadata": {"variety": {"novelty": 3}}}),
    ("OR-577/keys", "OR", "enumerate the keys of `metadata.variety`", "uncounted", "Bash",
     _cat("201", "'.metadata.variety|keys'"),
     [("call", "TaskUpdate", {"taskId": "201", "metadata": {"variety": {"novelty": 3}}}),
      ("land", "201", {"metadata": {"variety": {"novelty": 3}}})]),
    ("OR-592", "OR", "requesting reconstruction on follow-up", "counted",
     "SendMessage", _message("Send your reasoning reconstruction.")),
    ("OR-610/reject", "OR", "contingency clause", "free", "TaskUpdate", REJECT_101[2], [],
     ("101", {"metadata": {"teachback_rejection": RECONSTRUCT}})),
    ("OR-610/wake", "OR", "contingency clause", "wake", "SendMessage",
     _message(
         "[team-lead→coder-1] Rejected on Task #101. REJECTION-PAYLOAD-BEGIN reason: "
         "missing_reasoning_reconstruction REJECTION-PAYLOAD-END", "coder-1",
     ), [REJECT_101]),
    ("OR-637", "OR", "**Nudge first.**", "counted", "SendMessage",
     _message("Are you still running?")),
    ("OR-647", "OR", "**Reading the flag**", "uncounted", "Bash",
     _cat("205", ".metadata.intentional_wait")),
]
# The named list, as the lead file gives it. Rows for the counted tools no
# other row calls, then calls to tools outside the list: readers, a writer
# the hook has never heard of, and a name nobody has.
COUNTED_TOOLS = frozenset({
    "Edit", "MultiEdit", "Write", "NotebookEdit", "Bash", "TaskCreate", "TaskUpdate",
    "TaskStop", "SendMessage", "Agent", "Task", "CronCreate", "CronDelete", "Workflow",
    "RemoteTrigger", "PushNotification", "EnterWorktree", "ExitWorktree", "KillShell",
})
_LISTED = "The gate counts only calls to these tools"
_UNLISTED = "A call to any other tool is never counted or denied."
CENSUS += [
    (f"CA-32/{tool}", "CA", _LISTED, "counted", tool, tool_input)
    for tool, tool_input in [
        ("MultiEdit", {"file_path": "TASKS/n.txt", "edits": [{"old_string": "a", "new_string": "b"}]}),
        ("Task", {"description": "x", "prompt": "x", "subagent_type": "general-purpose"}),
        ("NotebookEdit", {"notebook_path": "TASKS/n.ipynb", "new_source": "x"}),
        ("CronDelete", {"id": "c1"}),
        ("Workflow", {"script": "x"}),
        ("RemoteTrigger", {"action": "run"}),
        ("EnterWorktree", {"name": "w"}),
        ("ExitWorktree", {"action": "keep"}),
        ("KillShell", {"shell_id": "b1234567"}),
    ]
] + [
    (f"CA-32/unlisted/{tool}", "CA", _UNLISTED, "uncounted", tool, tool_input)
    for tool, tool_input in [
        ("TaskOutput", {"task_id": "b1234567"}),
        ("BashOutput", {"bash_id": "b1234567"}),
        ("LSP", {"operation": "hover"}),
        ("NotebookRead", {"notebook_path": "TASKS/n.ipynb"}),
        ("CronList", {}),
        ("ListAgents", {}),
        ("Monitor", {"command": "tail -f log"}),
        ("EnterPlanMode", {}),
        ("ExitPlanMode", {"plan": "x"}),
        ("TodoWrite", {"todos": []}),
        ("ListMcpResourcesTool", {}),
        ("ReadMcpResourceTool", {"server": "s", "uri": "u"}),
        ("Grep", {"pattern": "x"}),
        ("Glob", {"pattern": "*.json"}),
        ("WebFetch", {"url": "https://example.com", "prompt": "x"}),
        ("WebSearch", {"query": "x"}),
        ("mcp__github__get_issue", {"number": 1}),
        ("mcp__github__create_issue", {"title": "x"}),
        ("ToolNobodyHasHeardOf", {"anything": True}),
    ]
]

# The sentences of the two paragraphs that state what the gate counts, frees
# or stops, one row per call each sentence names.
_CA_READ = "A `Bash` call is not counted when it is a foreground command made only of read-only commands"
_CA_SHELL = "Any other shell command is counted, including a `git` or `gh` command"
_CA_FREE = "These stay available throughout and are not counted"
_CA_WAIT = "including work described here for another teammate"
_CA_HALT = "A HALT and a blocker report do not wait"
_OR_READ = "Reads, including read-only `git` and `gh` shell commands, are never counted."
_OR_COUNTS = "The acceptance-stall gate counts your calls to the tools that change something"
_OR_PAIR = "The decision with its paired wake"
_OR_WAIT = "accept or reject it before any other counted call"
_OR_HALT = "a HALT or blocker report with its signal task, stay uncounted"
_OR_FREE = "lists the counted tools and every uncounted call"
_NUDGE = _message("Are you still running?")
_DISPATCH = {"subagent_type": "pact-backend-coder", "name": "coder-6", "prompt": "the next dispatch"}
_WATCH = {"command": "python3 pact_wait.py --task 205", "run_in_background": True}
_NOTE_205 = {"taskId": "205", "metadata": {"note": "reviewed"}}
_SIGNAL = {"subject": "BLOCKER: no access", "metadata": {"type": "blocker"}}
_HALT_SIGNAL = {"subject": "[HALT]: SECURITY", "metadata": {"type": "algedonic", "level": "halt"}}
_EDGE = {"taskId": "205", "addBlockedBy": ["900"]}
_CLOSE = {"taskId": "900", "status": "completed"}
_DELETE_101 = {"taskId": "101", "status": "deleted"}
_EDIT = {"file_path": "TASKS/notes.md", "old_string": "x", "new_string": "y"}
CENSUS += [
    ("CA-32/read", "CA", _CA_READ, "uncounted", "Bash",
     {"command": 'cat "TASKS/205.json" | jq .status && ls TASKS'}),
    ("CA-32/redirect", "CA", _CA_READ, "counted", "Bash",
     {"command": 'cat "TASKS/205.json" > TASKS/copy.json'}),
    ("CA-32/substitution", "CA", _CA_READ, "counted", "Bash",
     {"command": 'cat "$(ls TASKS)"'}),
    ("CA-32/background", "CA", _CA_READ, "counted", "Bash",
     {"command": 'cat "TASKS/205.json"', "run_in_background": True}),
    ("CA-32/git-program", "CA", _CA_SHELL,
     "counted", "Bash", {"command": "git log --show-signature"}),
    ("CA-32/git-config", "CA", _CA_READ,
     "uncounted", "Bash", {"command": "git log -p"}),
    ("CA-32/git-output", "CA", _CA_SHELL,
     "counted", "Bash", {"command": "git diff --output=x.patch"}),
    ("CA-32/git-free", "CA", _CA_READ, "uncounted", "Bash", {"command": "git worktree list"}),
    ("CA-32/git-list", "CA", _CA_READ, "uncounted", "Bash",
     {"command": "git branch --show-current"}),
    ("CA-32/git-other", "CA", _CA_SHELL, "counted", "Bash",
     {"command": "git branch nb1"}),
    ("CA-32/git-c", "CA", _CA_SHELL, "counted", "Bash",
     {"command": "git -c k=v log"}),
    ("CA-32/git-porcelain", "CA", _CA_SHELL, "counted", "Bash",
     {"command": "git worktree add x"}),
    ("CA-32/gh-free", "CA", _CA_READ, "uncounted", "Bash",
     {"command": "gh api repos/o/r/pulls/1/comments"}),
    ("CA-32/gh-method", "CA", _CA_READ, "uncounted", "Bash", {"command": "gh api -X GET repos/o/r"}),
    ("CA-32/gh-method-long", "CA", _CA_READ, "uncounted", "Bash", {"command": "gh api --method GET repos/o/r"}),
    ("CA-32/gh-post", "CA", _CA_SHELL, "counted", "Bash", {"command": "gh api -X POST repos/o/r"}),
    ("CA-32/gh-field", "CA", _CA_SHELL, "counted", "Bash", {"command": "gh api repos/o/r -f a=b"}),
    ("CA-32/gh-graphql", "CA", _CA_READ, "uncounted", "Bash",
     {"command": "gh api graphql -f query='{ viewer { login } }'"}),
    ("CA-32/gh-mutation", "CA", _CA_SHELL, "counted", "Bash",
     {"command": "gh api graphql -f query='mutation { a }'"}),
    ("CA-32/gh-query-file", "CA", _CA_SHELL, "counted", "Bash",
     {"command": "gh api graphql -F query=@q.graphql"}),
    ("CA-32/gh-other", "CA", _CA_SHELL, "counted", "Bash", {"command": "gh issue create"}),
    ("CA-32/gh-browse", "CA", _CA_SHELL, "counted", "Bash", {"command": "gh browse"}),
    ("CA-32/wrapper", "CA", "A `REPL` or `Poll` wrapper call is not counted", "wrapper", "REPL", {}),
    ("CA-32/first-two", "CA", "The first two counted calls run.", "counted", "Edit", _EDIT),
    ("CA-32/graded", "CA", "The third and fourth are denied and the turn goes on", "counted",
     "Write", {"file_path": "TASKS/notes.md", "content": "x"}),
    # The exception for calls sent in the message of the first denial needs
    # the frame's transcript, which a census frame does not carry, so this row
    # shows only the call that ends the turn; the gate test's batch tests
    # (test_batch_in_one_message_is_denied_without_ending_the_turn and the ones
    # after it) cover the exception.
    ("CA-32/batch", "CA", "The exception is a call sent directly", "counted", "Edit", _EDIT),
    ("CA-32/accept", "CA", _CA_FREE, "free", "TaskUpdate", {"taskId": "205", "status": "completed"},
     [], ("205", {"status": "completed"})),
    ("CA-32/delete", "CA", _CA_FREE, "free", "TaskUpdate", _DELETE_101, [],
     ("101", {"status": "deleted"})),
    ("CA-32/metadata", "CA", _CA_FREE, "once", "TaskUpdate", _NOTE_205),
    ("CA-32/pending-edit", "CA", _CA_FREE, "counted", "TaskUpdate",
     {"taskId": "102", "subject": "coder-2: TEACHBACK renamed"}),
    ("CA-32/wake", "CA", _CA_FREE, "wake", "SendMessage", WAKE_205, [ACCEPT_205]),
    ("CA-32/stop", "CA", _CA_FREE, "once", "TaskStop", {"task_id": "coder-9"}),
    ("CA-32/shutdown", "CA", _CA_FREE, "once", "SendMessage",
     _message({"type": "shutdown_request", "reason": "done"}, "coder-9")),
    ("CA-32/halt", "CA", _CA_FREE, "once", "SendMessage", dict(HALT, to="coder-3")),
    ("CA-32/signal", "CA", _CA_FREE, "once", "TaskCreate", _SIGNAL),
    ("CA-32/edge", "CA", _CA_FREE, "once", "TaskUpdate", _EDGE),
    ("CA-32/close", "CA", _CA_FREE, "once", "TaskUpdate", _CLOSE),
    ("CA-32/notice", "CA", "When a `REPL` or `Poll` call returns an acceptance-stall notice",
     "wrapper", "Poll", {}),
    ("CA-32/retry", "CA", "retry a failed wake with identical text", "wake", "SendMessage",
     WAKE_205, [ACCEPT_205, ("call", "SendMessage", WAKE_205)]),
    ("CA-32/unlanded", "CA", "A decision that does not land, including one another hook refuses",
     "free", "TaskUpdate", {"taskId": "205", "metadata": {"handoff_rejection": REJECTION}}, [],
     ("205", {"metadata": {"handoff_rejection": REJECTION}})),
    ("CA-32/other-message", "CA", "Any other `SendMessage` counts as non-resolution.", "counted",
     "SendMessage", _message("Status?")),
    ("CA-32/nudge", "CA", _CA_WAIT, "counted", "SendMessage", _NUDGE),
    ("CA-32/dispatch", "CA", _CA_WAIT, "counted", "Agent", _DISPATCH),
    ("CA-32/watcher", "CA", _CA_WAIT, "counted", "Bash", _WATCH),
    ("CA-32/halt-first", "CA", _CA_HALT, "once", "SendMessage", dict(HALT, to="coder-1")),
    ("CA-32/halt-signal", "CA", _CA_HALT, "once", "TaskCreate", _HALT_SIGNAL),
    ("CA-32/halt-edge", "CA", _CA_HALT, "once", "TaskUpdate", {"taskId": "301", "addBlockedBy": ["302"]}),
    ("CA-32/halt-close", "CA", _CA_HALT, "once", "TaskUpdate", {"taskId": "302", "status": "completed"}),
    ("CA-32/decide", "CA", "perform the normal accept/reject-then-wake pair in the same turn", "free",
     "TaskUpdate", {"taskId": "205", "status": "completed"}, [], ("205", {"status": "completed"})),
    ("CA-32/read-file", "CA", "read that task's file; otherwise keep the raw read", "uncounted",
     "Read", _read("101")),
    # The clause on a new prompt the user typed needs the frame's transcript,
    # which a census frame does not carry; the gate test's prompt tests
    # (test_a_new_prompt_starts_the_count_again and the ones around it) cover it.
    ("CA-32/latch", "CA", "Only an observed change in the pending target", "counted", "SendMessage",
     _message("Unrelated: the build is green.")),
    # The decision on a pending gate whose file cannot be read leaves it pending.
    ("CA-32/unreadable", "CA", "A pending task whose file cannot be read stays pending", "counted",
     "Edit", _EDIT, [("damage", "101", None), ("call", "TaskUpdate", {"taskId": "101", "status": "completed"})]),
    ("OR-149/turn", "OR", "the fifth and each later one are denied and end the turn", "counted", "Edit", _EDIT),
    ("OR-149/early-read", "OR", "A denial can name a task before its teammate's notify reaches you",
     "uncounted", "Read", _read("101")),
    ("CA-32/early-read", "CA", "A denial can name a task before its teammate's notify message",
     "uncounted", "Bash", _cat("101", ".metadata.teachback_submit")),
    ("OR-149/read", "OR", _OR_READ, "uncounted", "Bash", _cat("205", ".status")),
    ("OR-149/other", "OR", _OR_READ, "uncounted", "Read", _read("205")),
    ("OR-149/git-program", "OR", _OR_COUNTS,
     "counted", "Bash", {"command": "git diff --ext-diff"}),
    ("OR-149/git-free", "OR", _OR_READ, "uncounted", "Bash", {"command": "git stash list"}),
    ("OR-149/git-other", "OR", _OR_COUNTS, "counted", "Bash", {"command": "git fetch"}),
    ("OR-149/gh-free", "OR", _OR_READ, "uncounted", "Bash", {"command": "gh pr checks 1"}),
    ("OR-149/gh-other", "OR", _OR_COUNTS, "counted", "Bash", {"command": "gh api -X POST repos/o/r/issues"}),
    ("OR-149/git-config", "OR", _OR_READ,
     "uncounted", "Bash", {"command": "git show HEAD"}),
    ("OR-149/decide", "OR", _OR_PAIR, "free", "TaskUpdate", {"taskId": "205", "status": "completed"},
     [], ("205", {"status": "completed"})),
    ("OR-149/wake", "OR", _OR_PAIR, "wake", "SendMessage", WAKE_205, [ACCEPT_205]),
    ("OR-149/notice", "OR", _OR_WAIT,
     "wrapper", "REPL", {}),
    ("OR-149/confirm", "OR", _OR_WAIT, "counted", "SendMessage",
     _message("Task #205 is completed in the store; confirm you saw it.")),
    ("OR-149/nudge", "OR", _OR_WAIT, "counted", "SendMessage", _NUDGE),
    ("OR-149/dispatch", "OR", _OR_WAIT, "counted", "Agent", _DISPATCH),
    ("OR-149/watcher", "OR", _OR_WAIT, "counted", "Bash", _WATCH),
    ("OR-149/halt", "OR", _OR_HALT, "once", "SendMessage", dict(HALT, to="coder-3")),
    ("OR-149/signal", "OR", _OR_HALT, "once", "TaskCreate", _SIGNAL),
    ("OR-149/edge", "OR", _OR_HALT, "once", "TaskUpdate", _EDGE),
    ("OR-149/close", "OR", _OR_HALT, "once", "TaskUpdate", _CLOSE),
    ("OR-149/metadata", "OR", _OR_FREE, "once", "TaskUpdate", _NOTE_205),
    ("OR-149/stop", "OR", _OR_FREE, "once", "TaskStop", {"task_id": "coder-9"}),
    # Every row's arms check that the call leaves every task file as it was
    # (_store) and that each denial names each pending task and its owner
    # (_names_each_pending_gate); these rows tie the sentences that say so.
    ("CA-32/never-decides", "CA", "An acceptance-stall stop never accepts, rejects, or sends a wake",
     "counted", "Edit", _EDIT),
    ("CA-32/stop-text", "CA", "its stop text names the denied call, each pending task and its owner", "counted",
     "Write", {"file_path": "TASKS/notes.md", "content": "x"}),
    ("OR-149/stop-text", "OR", "The stop text names the denied call, each pending task and its owner", "counted",
     "Edit", _EDIT),
    ("OR-149/never-decides", "OR", "The gate never accepts, rejects, or wakes for you.", "counted",
     "SendMessage", _message("Task #101 accepted.", "coder-1")),
    ("CA-106", "CA", "the confirm below is counted while one is pending", "counted", "SendMessage",
     _message("Task #205 is completed in the store; confirm you saw it.")),
    ("CA-158/read", "CA", "the acceptance-stall gate does not count `Read` or the command below",
     "uncounted", "Read", _read("101")),
    ("CA-158/cat", "CA", "the acceptance-stall gate does not count `Read` or the command below",
     "uncounted", "Bash", _cat("101", ".metadata.teachback_submit")),
    ("OR-642", "OR", "confirm is counted while one is pending", "counted", "SendMessage",
     _message("Task #205 is completed in the store; confirm you saw it.")),
]

# The other lines of the two files that name a tool the hook can count, by a
# phrase of the line. The value is the census row whose call the line restates,
# or None when the line tells the lead to make no call: the teammate's side,
# what the platform or the hook does, or a reason.
COVERED = {
    "CA": {
        "**Purpose**: Lead-only completion": "CA-27",
        "are the **only** actor who marks teammate-owned tasks": "CA-27",
        "is pull-only at the platform level": "CA-28",
        # The lead corrects a call written as `Task(...)`; it does not make one.
        "The lead corrects `Task(...)`": None,
        # One line, two calls: the stop of the failed teammate, then its respawn.
        "**Replace the failed teammate once, after a correction.**": "CA-56a",
        "spawns one replacement: the corrected call": "CA-17/respawn",
        "**Stop on messaging failure.**": None,
        "### Acceptance — two-call atomic pair": "CA-27",
        "### Rejection — two-call atomic pair": "CA-36",
        "the ordering matches Acceptance": "CA-37",
        "The canonical predicate": None,
        "races the teammate's turn-end idle notification": None,
        "AND no inbound `SendMessage` from the teammate": "CA-111",
        "synchronous hook on the lead's send path": None,
        "Before the raw JSON read above is load-bearing": None,
        "is the load-bearing content-arrival signal": None,
        "**Raw read MUST follow": None,
        "**Deferred audit — disk vs message.**": "CA-64b",
        "The symmetric rule applies to HANDOFF inspection": None,
        "**rejection-receipt path**": None,
        "**Approving the TEACHBACK": "CA-27",
        "The status flip is the load-bearing approval action": "CA-28",
        "Reject with **dual-channel delivery**": "CA-36",
        "**Teachback rejection** (": "CA-211",
        "**HANDOFF rejection** (": "CA-36",
        "**Why dual-channel**": None,
        "Teammate raises `metadata.revision_number`": None,
    },
    "OR": {
        # The nudge for a stale wait; the resolving message is another row's.
        "**A hand-back during a wait is not a result.**": "OR-637",
        "Addressee is **team-lead or teammate**": "OR-466",
        "Addressee is **both**": "OR-466",
        "**Format-cue hijack.**": "OR-466",
        "A status update to the user that resolves an outstanding teammate question": "OR-466",
        "**Secretary spawn**": "CA-150/spawn",
        "**Placeholder substitution semantics**": None,
        "**Checkpoint**: Reaching for `Agent(subagent_type=...)`": "CA-150/spawn",
        "Include multiple `Agent` tool calls": "CA-150/spawn",
        "Specialists are spawned as teammates via": "CA-150/spawn",
        "**Spawn flag**: Pass `run_in_background: false`": "CA-150/spawn",
        "**NEVER** use plain `Agent(subagent_type=...)`": "CA-150/spawn",
        "the peer-review cold reviewer is not a specialist dispatch": "CA-150/spawn",
        "Every specialist dispatch is a Task A (TEACHBACK) + Task B (primary work": "CA-150/spawn",
        '`TaskCreate(subject="{name}: TEACHBACK for {topic}"': "CA-150/create",
        '`TaskCreate(subject="{name}: {primary work subject}"': "CA-150/create",
        '`TaskUpdate(A_id, owner="{name}", addBlocks=[B_id])`': "CA-150/wire",
        '`TaskUpdate(B_id, owner="{name}", addBlockedBy=[A_id])`': "CA-150/wire",
        '`Agent(name="{name}", team_name="{team_name}", subagent_type="pact-{type}"': "CA-150/spawn",
        "After your first spawn in a session": None,
        "**Compare the call with the live Agent schema.**": None,
        # One line, two calls: the stop of the failed teammate, then its respawn.
        "**Replace the failed teammate once, after a correction.**": "CA-56a",
        "spawns one replacement: the corrected call": "CA-17/respawn",
        # One line, two calls: the stop of a teammate that started, then its new dispatch.
        "A spawn that drew only a warning has started": "CA-56a",
        "before you dispatch it again": "CA-150/spawn",
        "**Relay residual structured content.**": "CA-22",
        "the lead sends the teammate a `SendMessage` that recovery is finished": "CA-224/message",
        "**Stop on messaging failure.**": None,
        '`TaskStop("{teammate_name}")` is the termination primitive': "CA-56a",
        "**Inter-teammate messages always go individually by name.**": "OR-466",
        "Each message lands at the teammate's next idle boundary": None,
        "**AGENTS MUST HAVE TANDEM TRACKING TASKS**": "CA-150/create",
        "**Stamp follow-up tasks**": "CA-150/create",
        "| Before dispatching agent |": "CA-150/create",
        "| After dispatching agent |": None,
        "| Teachback submitted (Task A) |": "CA-27",
        "| HANDOFF submitted (Task B) |": "CA-27",
        "**Key principle**: Under Agent Teams": None,
        "When an agent reports a blocker or algedonic signal via": None,
        "are the **only** actor who marks teammate-owned tasks": "CA-28",
        "**Acceptance — two-call atomic pair": "CA-27",
        '1. `TaskUpdate(taskId, status="completed")`': "CA-27",
        "Task #<id> accepted...": "CA-28",
        "Both calls are required, in this order.": "CA-30",
        "**Rejection — two-call atomic pair": "CA-36",
        'OR `metadata={"handoff_rejection": {...}}`': "CA-36",
        "Rejected on Task #<id>. REJECTION-PAYLOAD-BEGIN": "CA-37",
        "metadata-blindness reminder": "CA-27",
        "Each specialist dispatch is a Task A (TEACHBACK) + Task B (work) pair": None,
        "compare it against the task as you dispatched it": "CA-211",
        "RE-SEND THE FULL `variety` OBJECT": "OR-577/write",
        "| 11–14 | `ROUTE_PLAN_MODE` |": "CA-211",
        "**Rejection path** reuses the existing two-call atomic pair": "CA-211",
        "delivers a structured HANDOFF": None,
        "**Queryable knowledge for on-demand retrieval by any agent?**": "OR-466",
        "You keep a persistent agent-memory index of your own": "OR-296/edit",
        "The secretary returns relevant memory entries with IDs": None,
        "For ad-hoc work outside defined PACT workflows": "OR-466",
        # Ordinary non-pair SendMessage wake: counted while a teachback is pending (OR-466 shape).
        "When a separate-process teammate escalates an unavailable tracked launch": "OR-466",
        "Standard for all dispatches: tell specialists": None,
    },
}
# A line counts as naming a tool only by its backticked name: an instruction
# that names a counted tool with no backticks breaks the backtick rule and is
# outside what this census sees.
_TOOL = re.compile("`(" + "|".join(sorted(COUNTED_TOOLS)) + r")\b")
BOUNDED = ("free", "wake", "once")
# The entries per kind. Every "free", "wake" and "once" entry has a bound arm.
KINDS = {"free": 11, "wake": 7, "once": 31, "counted": 69, "uncounted": 64, "wrapper": 5}


def _entry(entry: tuple) -> dict:
    row, document, text, kind, tool, tool_input, *rest = entry
    return {
        "row": row, "document": document, "text": text, "kind": kind,
        "tool": tool, "input": tool_input,
        "setup": rest[0] if rest else [],
        "landing": rest[1] if len(rest) > 1 else None,
    }


ENTRIES = [_entry(entry) for entry in CENSUS]
IDS = [entry["row"] for entry in ENTRIES]
BOUNDED_ENTRIES = [
    pytest.param(entry, id=name)
    for entry, name in zip(ENTRIES, IDS) if entry["kind"] in BOUNDED
]


@pytest.fixture
def seam(tmp_path: Path) -> base.Seam:
    """Five pending teachbacks (101-105), their blocked work tasks (201-204),
    coder-5's work task with its HANDOFF in (205), a teammate with nothing
    pending (coder-9, task 409), a lead-owned feature task (301) and two
    lead-owned signal tasks (302 a HALT, 900 a blocker)."""
    world = base.Seam(tmp_path)
    for number in range(1, 6):
        world.add_gate(number)
    base._work_delivered(world, 5)
    world.write_task({
        "id": "409", "subject": "coder-9: implement", "status": "in_progress",
        "owner": "coder-9", "metadata": {},
    })
    signals = {"302": {"type": "algedonic", "level": "halt"}, "900": {"type": "blocker"}}
    for task_id in ("301", "302", "900"):
        world.write_task({
            "id": task_id, "subject": "feature task", "status": "in_progress",
            "owner": "team-lead", "metadata": signals.get(task_id, {}),
        })
    return world


def _placed(seam: base.Seam, value: object) -> object:
    """The input with the task directory and the plugin root in place of
    their placeholders."""
    text = json.dumps(value).replace("TASKS", str(seam.tasks_dir))
    return json.loads(text.replace("PLUGIN", str(PLUGIN)))


def _invoke(seam: base.Seam, entry: dict) -> subprocess.CompletedProcess:
    return seam.invoke(entry["tool"], _placed(seam, entry["input"]))


def _set_up(seam: base.Seam, entry: dict) -> None:
    for step, first, second in entry["setup"]:
        if step == "land":
            seam.land(first, **json.loads(json.dumps(second)))
        elif step == "damage":
            (seam.tasks_dir / f"{first}.json").write_bytes(b"{")
        else:
            base._allow(seam.invoke(first, _placed(seam, second)))


def _land(seam: base.Seam, entry: dict) -> None:
    task_id, changes = entry["landing"]
    seam.land(task_id, **json.loads(json.dumps(changes)))


def _stop(seam: base.Seam) -> tuple:
    """The stop as the record holds it: the pending set and the count."""
    stall = seam.stall()
    return stall["signature"], stall["count"], stall["stopped"]


def _spent(proc: subprocess.CompletedProcess, task_id: str) -> str:
    """The notice a denied decision past its bound carries after the stop
    text: it names the task. test_acceptance_stall_gate.py pins its wording."""
    reason = base._output(proc)["hookSpecificOutput"]["permissionDecisionReason"]
    notice = reason.split(base.TERMINAL_SUFFIX, 1)[1]
    assert notice.startswith(" PACT acceptance-stall: this ")
    assert f" of Task #{task_id} was counted as a non-resolution call." in notice
    return notice


def _store(seam: base.Seam) -> dict:
    """Every task file's bytes: the hook never accepts, rejects or wakes, so
    no call it judges changes them."""
    return {path.name: path.read_bytes() for path in sorted(seam.tasks_dir.glob("*.json"))}


def _names_each_pending_gate(seam: base.Seam, reason: str) -> None:
    """The stop text names each readable pending teachback task and its owner,
    as test_acceptance_stall_gate.py::test_stop_reason_names_each_pending_task_and_owner
    pins in full."""
    for path in sorted(seam.tasks_dir.glob("10*.json")):
        try:
            gate = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if gate.get("status") in ("pending", "in_progress"):
            assert f"Task #{gate['id']} ({gate['owner']})" in reason, (gate["id"], reason)


def _denied(
    seam: base.Seam, proc: subprocess.CompletedProcess, before: tuple, spent: str = ""
) -> None:
    """The call was denied as counted call before+1: the fourth leaves the
    turn running, the fifth and each later one end it; the count stops at 5.
    spent names the task of a decision denied past its bound. The stop text
    names each pending task and its owner."""
    signature, count, _ = before
    reason = base._terminal(proc, _spent(proc, spent) if spent else "", ended=count >= 4)
    _names_each_pending_gate(seam, reason)
    assert _stop(seam) == (signature, min(count + 1, 5), True)


def _counted(seam: base.Seam, proc: subprocess.CompletedProcess, before: tuple) -> None:
    """The call was an ordinary one: denied under the stop, or the first call
    of a new pending set when the decision before it changed the set."""
    if base._output(proc).get("hookSpecificOutput", {}).get("permissionDecision") == "deny":
        _denied(seam, proc, before)
        return
    base._allow(proc)
    assert _stop(seam)[0] != before[0] and seam.count() == 1


def _countable(line: str) -> bool:
    return bool(_TOOL.search(line))


def test_census_phrases_are_in_the_lead_files():
    texts = {name: path.read_text(encoding="utf-8") for name, path in DOCS.items()}
    gone = [
        f"{entry['row']}: {entry['text']!r} is in no line of {DOCS[entry['document']].name}"
        for entry in ENTRIES if entry["text"] not in texts[entry["document"]]
    ]
    assert not gone, "\n".join(gone)


_SENTENCE_END = re.compile(r"[.!?][*\"')\]`]*(?=\s|$)")


_BLOCK_START = re.compile(r"\s*(?:[-*+] |\d+\. |[|#>]|`{3}|~{3})")


def _paragraph(text: str, at: int, end: int) -> tuple:
    """The bounds of the lines the phrase's sentence can run over: its own
    line and the wrapped lines of the same paragraph or list item."""
    start = text.rfind("\n", 0, at) + 1
    while start and not _BLOCK_START.match(text, start):
        before = text.rfind("\n", 0, start - 1) + 1
        if not text[before:start].strip():
            break
        start = before
    stop = text.find("\n", end)
    while 0 <= stop < len(text) - 1:
        after = text.find("\n", stop + 1)
        line = text[stop + 1:len(text) if after < 0 else after]
        if not line.strip() or _BLOCK_START.match(line):
            break
        stop = after
    return start, len(text) if stop < 0 else stop


def _sentence(text: str, phrase: str) -> str:
    """The whole sentence (or sentences) that hold the phrase, from the end of
    the sentence before it to the end of the one it ends in, with whitespace
    normalised. A sentence runs over the wrapped lines of its paragraph or
    list item and no further; one that is only a bold label takes the
    sentence after it."""
    at = text.index(phrase)
    end = at + len(phrase)
    start, stop = _paragraph(text, at, end)
    for mark in _SENTENCE_END.finditer(text, start, stop):
        if mark.end() <= at:
            start = mark.end()
        elif mark.end() >= end:
            stop = mark.end()
            if not text[start:stop].endswith("**"):
                break
    return " ".join(text[start:stop].split())


def _pin(text: str, phrase: str) -> str:
    return hashlib.sha256(_sentence(text, phrase).encode("utf-8")).hexdigest()[:16]


def test_census_sentences_are_as_pinned():
    """An entry whose sentence changed in any way: read the new sentence
    against the entry's call and verdict before giving it a new pin."""
    texts = {name: path.read_text(encoding="utf-8") for name, path in DOCS.items()}
    changed = [
        f"{entry['row']}: {_pin(texts[entry['document']], entry['text'])} "
        f"{_sentence(texts[entry['document']], entry['text'])!r}"
        for entry in ENTRIES
        if entry["text"] in texts[entry["document"]]
        and _pin(texts[entry["document"]], entry["text"]) != PINS.get(entry["row"])
    ]
    assert not changed, "\n".join(changed)
    assert set(PINS) == set(IDS)


# Sentences that state what the gate or the watcher does without a call the
# census can make: each is pinned whole, so any change to one is read
# before its pin is renewed.
FIXED_DOCS = {
    "OR": DOCS["OR"],
    "SK": PLUGIN / "skills" / "pact-agent-teams" / "SKILL.md",
    "CL": PLUGIN.parent / "CHANGELOG.md",
    "RB": PLUGIN / "tests" / "runbooks" / "1738-acceptance-stall-live-probe.md",
}
FIXED_PINS = {
    ("OR", "A `LOCK UNAVAILABLE` line means"): "6683751cefbf89c0",
    ("SK", "A `LOCK UNAVAILABLE` line means"): "6683751cefbf89c0",
    ("CL", "a `git` read is counted only when the call itself asks for a program"): "c4808b29603ff982",
    ("CL", "The count persists across turns until the user types a new prompt"): "908b7de452186293",
    ("CL", "The read of the gates the stall record keeps"): "9f907cf0e7e82183",
    ("CL", "registers the launcher beside the gate"): "66020ce8870b110e",
    ("OR", "already covers exits 5 with `DUPLICATE`"): "f5c83af749f284b6",
    ("OR", "An already-delivered target exits 0 immediately"): "a2df73b5669b5c5a",
    ("SK", "A `DUPLICATE` exit (exit code 5) means"): "5f82ed93be79d1d2",
    ("SK", "A target whose deliverable is already present exits 0"): "e21022e7e11892da",
    ("OR", "follow the line's own instruction"): "43f8b19379ae511a",
    ("SK", "follow the line's own instruction"): "19b54011578073fc",
    ("CL", "A contender exits 5 before polling"): "3743af4975acfd89",
    ("CL", "A re-arm on a target whose deliverable is already present exits 0"): "64ce28b9822a375b",
    ("CL", "returns one line instead"): "71bd7f3d622888f6",
    ("CL", "every further one is denied until the pending set changes or the user types a new prompt"): "1250be2c3aed7ad2",
    ("CL", "is not told the stop, because the next counted call"): "77a0c9712e7b6843",
    ("CL", "directly does nothing"): "7fb0f001817a662e",
    ("RB", "The contender exits 5 before"): "5c8578a29e3e2ae2",
    ("RB", "An already-present deliverable exits 0 immediately"): "3a41f9364737753d",
    ("RB", "must say that two non-resolution calls were already allowed"): "25fa604dd327878e",
    ("RB", "call is not told the stop;"): "a0d5b92678e1d3ab",
    ("CL", "whose HANDOFF has not arrived"): "643aef0e3160869d",
    ("CL", "fails when that table and the gate"): "dc8bfc5c4992be8f",
    ("CL", "ids Bedrock and Vertex give"): "ed96195e00e9cf50",
    ("CL", "and a matcher that selects only the counted tools"): "68b74a8c2937e8e4",
    ("CL", "instead of compiling the gate on every call it matches"): "728891eba317fde0",
    ("CL", "names no inner call until after it has run"): "18f5eac52f6b5392",
    ("CL", "--git-completion-helper-all` prints for these commands"): "d218bed8aa5d65fe",
    ("CL", "`git remote` alone, `git branch` and `tag` listing"): "0616f0585545e4ba",
    ("CL", "prints for a `gh` read is in a table"): "2a131ddde6d42099",
    ("CL", "The claim gate decides each blocker through the same shared check"): "6513cdc37868f103",
    ("CL", "A teachback on a task the lead owns"): "440664f5a5d7c5ca",
    ("CL", "or row in a teammate registry of at most 1 MiB"): "b28c7bd275abed59",
    ("CL", "The command exits 0 both when the holder lets go and when its bound passes"): "3b7e3ee01cdfe201",
    ("CL", "so a live holder's record never reads as empty while it is rewritten"): "7742f8bfd5d1195a",
    ("CL", "so a directory swapped for a symlink after the containment check is refused rather than followed"): "9df4e69421507bb1",
    ("CL", "When the builder refuses, the contender still prints `DUPLICATE` and exits 5"): "eb0fd8b63ce17aff",
    ("CL", "tell a reader whose `DUPLICATE` line names no command to follow that line's own instruction"): "2874acd9914abc19",
}


def test_byte_bounds_the_changelog_names_are_the_gates():
    """The pinned CHANGELOG sentences name these bounds; a new value needs a
    new sentence."""
    import acceptance_stall_gate as gate

    assert gate._STATE_READ_MAX_BYTES == 1 << 20
    assert gate._REGISTRY_READ_MAX_BYTES == 1 << 20
    assert gate._TRANSCRIPT_TAIL_BYTES == 4 << 20


def test_fixed_sentences_are_as_pinned():
    """A sentence that changed in any way: read it against the gate or the
    watcher before giving it a new pin."""
    changed = []
    for (document, phrase), pin in FIXED_PINS.items():
        text = FIXED_DOCS[document].read_text(encoding="utf-8")
        assert text.count(phrase) == 1, f"{document}: {phrase!r} is not in the file exactly once"
        if _pin(text, phrase) != pin:
            changed.append(f"{document}: {_pin(text, phrase)} {_sentence(text, phrase)!r}")
    assert not changed, "\n".join(changed)


def test_sentence_of_a_phrase_runs_between_sentence_ends_on_its_line():
    text = "One. **Two has** the phrase here. Three.\nNext line the phrase.\n"
    assert _sentence(text, "the phrase") == "**Two has** the phrase here."
    assert _sentence(text, "phrase here. Three") == "**Two has** the phrase here. Three."
    assert _sentence(text, "Next") == "Next line the phrase."
    assert _sentence("- **Label first.** Then do it. Later.", "Label") == "- **Label first.** Then do it."
    wrapped = "Before.\n\n1. Item one\n2. **Do this (or\n   that) now.** And then stop.\n3. Item three.\n"
    assert _sentence(wrapped, "that) now") == "**Do this (or that) now.** And then stop."
    assert _sentence(wrapped, "Item one") == "Item one"
    assert _pin(text, "the phrase") != _pin(text.replace("**Two has**", "**Two never has**"), "the phrase")


@pytest.mark.parametrize("document", list(DOCS))
def test_every_line_naming_a_countable_tool_is_covered(document):
    lines = [
        line for line in DOCS[document].read_text(encoding="utf-8").splitlines()
        if _countable(line)
    ]
    assert lines
    rows = {entry["text"] for entry in ENTRIES if entry["document"] == document}
    phrases = rows | set(COVERED[document])
    uncovered = [line[:120] for line in lines if not any(p in line for p in phrases)]
    assert not uncovered, "\n".join(uncovered)
    # A phrase that is on no such line any more is a stale entry.
    stale = [
        phrase for phrase in COVERED[document]
        if not any(phrase in line for line in lines)
    ]
    assert not stale, "\n".join(stale)
    unknown = {row for row in COVERED[document].values() if row is not None} - set(IDS)
    assert not unknown


def test_line_naming_only_never_counted_tools_needs_no_entry():
    assert not _countable("run `TaskList`, then `Read(file_path=...)` and `Skill(\"x\")`")
    assert not _countable("read it with `TaskOutput`, `LSP` or `mcp__github__get_issue`")
    assert _countable("schedule it with `CronCreate`")
    assert _countable("run `TaskList`, then `TaskUpdate(taskId)`")
    assert _countable("a `Bash` call")


# Every piece of code the two files show is either a shell command with a
# verdict in SHELL_COMMANDS ("read": recognised as read-only once its
# placeholders are filled in, so never counted; or "counted") or an entry of
# NOT_SHELL, the reviewed list of code that is no shell command. "Code" is each
# non-blank line of each fenced block (backtick or tilde fence, labelled or
# not, in a blockquote too), each line of each <pre> block, each line indented
# as a code block, and each inline code span of two or more words. Code that starts with a program of PROGRAMS, with sudo, nohup or
# watch, or with an upper-case NAME=value assignment is a command and cannot
# sit in NOT_SHELL.
# Limits: a one-word span is not seen; a command that starts with a program
# missing from PROGRAMS, or with a lower-case assignment, can be listed in
# NOT_SHELL by a reviewer's mistake; a NOT_SHELL entry that ends in "…" stands
# for any code that starts with it, so the rest of that code is not compared;
# a multi-line command is judged line by line; a fence is closed by any fence
# of the same character, whatever its length; an instruction to run a command
# written as plain prose, with no code span, fence, indent or <pre> block, is
# not code and is not seen.
PROGRAMS = frozenset({
    "awk", "bash", "cat", "cd", "chmod", "claude", "cmp", "cp", "curl", "cut",
    "date", "diff", "echo", "env", "find", "gh", "git", "grep", "head", "jq",
    "kill", "ls", "mkdir", "mv", "npm", "pgrep", "pkill", "printf", "ps",
    "pytest", "python", "python3", "readlink", "realpath", "rg", "rm", "sed",
    "sh", "sleep", "sort", "stat", "tail", "tee", "test", "tmux", "touch", "tr",
    "true", "uv", "wc", "which", "xargs",
})
_TASK_FILE = '"{config_dir}/tasks/'
SHELL_COMMANDS = {
    "CA": {
        "git diff": "read",
        "git status": "read",
        "git log": "read",
        "gh pr view": "read",
        "date -u +%Y-%m-%dT%H:%M:%S+00:00": "read",
        "cat " + _TASK_FILE + '{team_name}/{taskId}.json" | jq .metadata.handoff': "read",
        "cat " + _TASK_FILE + '{team_name}/{A_id}.json" | jq .metadata.teachback_submit': "read",
        "cat ... | jq .metadata.handoff": "read",
        "git diff --cached --stat": "read",
        # The {config_dir} definition's echo: echo is on no read-only list, so it counts.
        'echo "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"': "counted",
    },
    "OR": {
        "claude --agent PACT:pact-orchestrator": "counted",
        'python3 "{plugin_root}/skills/pact-memory/scripts/cli.py" project-file': "read",
        "claude --resume": "counted",
        "git branch -d": "counted",
        "SHA=<head>": "counted",  # first line of the watcher loop, armed in the background
        "git worktree list": "read",
        "test -e '<path>' -o -L '<path>' && echo PRESENT || echo ABSENT": "read",
        "find '<folder>/' -maxdepth 1 -name '<file name>'": "read",
        # The stand-ins for a missing Glob or Grep; awk is on no read-only list, so it counts.
        "find '<folder>/' -maxdepth 1 ! -type d -name '<file name>'": "read",
        "find '<path>/' -maxdepth 0": "read",
        "find -H '<file>' -maxdepth 0 -type d": "read",
        "awk '/<pattern>/{n++} END{print n+0}' '<file>'": "counted",
        "cat " + _TASK_FILE + '{team_name}/{taskId}.json" | jq .metadata.<key>': "read",
        "gh pr list": "read",
        "gh issue create": "counted",
        "git push": "counted",
        "git tag": "read",  # as written it lists tags; creating one names it
        "git checkout -- <file>": "counted",
        "cat " + _TASK_FILE + '{team_name}/{taskId}.json" \\| jq .metadata.handoff': "read",
        "date -u +%Y-%m-%dT%H:%M:%S+00:00": "read",
        "cat " + _TASK_FILE + '{team}/{taskId}.json" | jq .metadata.intentional_wait': "read",
        "for i in $(seq 1 30); do": "counted",
        "OUT=$(gh api repos/{owner}/{repo}/commits/$SHA/check-runs \\": "counted",
        "--jq '.check_runs[]|\"\\(.name): \\(.status)/\\(.conclusion // \"-\")\"')": "counted",
        "PENDING=$(printf '%s\\n' \"$OUT\" | grep -c 'in_progress\\|queued')": "counted",
        "if [ \"$PENDING\" -eq 0 ]; then": "counted",
        "echo \"ALL CHECKS COMPLETE after $((i-1)) minutes\"; printf '%s\\n' \"$OUT\"": "counted",
        "# ... report the findings surface too, not just completion": "counted",
        "exit 0": "counted",
        "fi": "counted",
        "sleep 60": "counted",
        "done": "counted",
        "echo \"TIMED OUT after 30 minutes — still pending:\"; printf '%s\\n' \"$OUT\"; exit 1": "counted",
        # Named by the file-probe rule as a form not to probe with, and a form
        # to keep; the placeholder reads as a redirect, so as written it counts.
        "grep -c": "read",
        "grep -q": "read",
        "wc -l": "read",
        "cat <task file> | jq ...": "counted",
        # The completion-marker form the file-probe rule tells an agent to run a
        # background command with; it writes files, so it counts.
        "<command> > out 2>&1; echo rc=$? > out.done": "counted",
        # The {config_dir} definition's echo: echo is on no read-only list, so it counts.
        'echo "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"': "counted",
    },
}
# Commands the lead files named before their git and gh lists moved into
# the gate and its tests; each keeps its verdict through the hook.
RETIRED_COMMANDS = {
    "gh api graphql": "counted",
    "gh api": "counted",
    "gh browse": "counted",
    "gh status": "read",
    "git -c": "counted",
    "git blame": "read",
    "git cat-file --filters": "counted",
    "git diff": "read",
    "git fetch": "counted",
    "git fsck --lost-found": "counted",
    "git grep -O": "counted",
    "git help": "counted",
    "git log -p": "read",
    "git ls-remote --upload-pack": "counted",
    "git show": "read",
    "git worktree add": "counted",
}
NOT_SHELL = {
    "CA": frozenset({
        "ToolSearch \"select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage\"",
        "run_in_background: false",  # an Agent argument, not a command
        "{config_dir}/pact-sessions/<project>/<session id>",  # the path {session_dir} has, not a command
        "TaskUpdate(taskId, status=\"completed\")",
        "SendMessage(to=\"<teammate>\", \"[team-lead→<teammate>] Task #<id> accept…",
        "Task #<id>",
        "TaskUpdate(taskId, metadata={\"teachback_rejection\": {...}})",
        "TaskUpdate(taskId, metadata={\"handoff_rejection\": {...}})",
        "{reason, corrections, since, revision_number}",
        "SendMessage(to=\"<teammate>\", \"[team-lead→<teammate>] Rejected on Task …",
        "metadata.completion_type == \"signal\"",
        "metadata.type ∈ {\"blocker\", \"algedonic\"}",
        "secretary: deliver session briefing",
        "is_self_complete_exempt(task, team_name)",
        "metadata.terminated == true",
        "TaskUpdate(status=\"completed\", metadata={\"terminated\": true, \"reason\": \"...\"})",
        "subject=\"<role>: TEACHBACK for <feature>\"",
        "subject=\"<role>: <primary mission>\"",
        "blockedBy=[<Task A id>]",
        "TaskUpdate(A_id, metadata={\"teachback_resolution\": {",
        "\"conditions_met\": true,",
        "\"resolution_comment\": \"<optional one-line rationale>\"",
        "}})",
        "TaskUpdate(A_id, status=\"completed\")",
        "SendMessage(",
        "to=\"<teammate>\",",
        "message=(",
        "\"[team-lead→<teammate>] Teachback accepted on Task #<A_id>. \"",
        "\"Task B (#<B_id>) is now claimable.\"",
        "),",
        "summary=\"Teachback accepted; Task B claimable\"",
        ")",
        "boundary-drain: inbox empty",
        "TaskUpdate(A_id, metadata={\"teachback_rejection\": {",
        "\"reason\": \"<one-line summary>\",",
        "\"corrections\": [\"<correction 1>\", \"<correction 2>\", ...],",
        "\"since\": \"<canonical_since() output>\",",
        "\"revision_number\": <the revision being rejected: the teammate's curren…",
        "\"[team-lead→<teammate>] Teachback rejected on Task #<A_id>. \"",
        "\"REJECTION-PAYLOAD-BEGIN \"",
        "\"reason: <one-line summary> \"",
        "\"corrections: [<correction 1>, <correction 2>, ...] \"",
        "\"since: <canonical_since() output> \"",
        "\"revision_number: <the revision being rejected> \"",
        "\"REJECTION-PAYLOAD-END \"",
        "\"The payload is a verbatim copy of metadata.teachback_rejection. Revise and re-submit. \"",
        "\"Task A remains in_progress.\"",
        "summary=\"Teachback rejected; revise\"",
        "TaskUpdate(B_id, metadata={\"handoff_rejection\": {",
        "\"reason\": \"...\",",
        "\"corrections\": [...],",
        "\"[team-lead→<teammate>] HANDOFF rejected on Task #<B_id>. \"",
        "\"The payload is a verbatim copy of metadata.handoff_rejection. Revise.\"",
        "summary=\"HANDOFF rejected; revise\"",
        # Subcommands named after `git` or `gh` in the free-form lists.
    }),
    "OR": frozenset({
        "WITHOUT duplicate protection",
        "{config_dir}/pact-sessions/<project>/<session id>",  # the path {session_dir} has, not a command
        "by path only",
        "Project memory file:",
        "secretary: deliver session briefing",
        "member.name == \"secretary\"",
        "run_in_background: true",
        # Key and flag spans of the no-handle expiry procedure, not shell commands.
        "PACT-WAIT-EXPIRY team=<team> task=<id> predicate=<predicate>",
        "recurring: false",
        "durable: false",
        "pact-agent-teams/SKILL.md::Wait Discipline for Self-Started Work",
        "LOCK UNAVAILABLE",
        "\"source\": \"wrap-up\"",
        "\"pr_state\": \"MERGED\"",
        "Agent(name=..., team_name=\"{team_name}\", subagent_type=..., description=..., run_in_background: false, prompt=...)",
        "run_in_background: false",  # an Agent argument, not a command
        # A placeholder, options and an error name in the stand-in for a missing Glob.
        "<file name>",
        "-maxdepth 1",
        "-mindepth <n> -maxdepth <n>",
        "Directory does not exist",
        "TaskCreate(subject=\"{name}: TEACHBACK for {topic}\", description=\"<teac…",
        "TaskCreate(subject=\"{name}: {primary work subject}\", description=\"<ful…",
        "TaskUpdate(A_id, owner=\"{name}\", addBlocks=[B_id])",
        "TaskUpdate(B_id, owner=\"{name}\", addBlockedBy=[A_id])",
        "Agent(name=\"{name}\", team_name=\"{team_name}\", subagent_type=\"pact-{typ…",
        ". As your FIRST action, Invoke Skill(\\\"PACT:pact-team-registration\\\") …",
        "for tasks assigned to you.\")",
        "task list",
        "tasks assigned",
        "check your tasks",
        "ToolSearch \"select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage\"",
        "permissionDecision: deny",
        "\"Follow-up task: {X}. You already have context from {Y}.\"",
        "in_progress = [t for t in TaskList() if t[\"status\"] == \"in_progress\" and t[\"owner\"]]",
        "for task in in_progress:",
        "SendMessage(",
        "to=task[\"owner\"],",
        "message=f\"[team-lead→{task['owner']}] ⚠️ HALT: {category}. Stop all wo…",
        "summary=f\"HALT: {category}\",",
        ")",
        "TaskUpdate(A, owner=name, addBlocks=[B])",
        "TaskUpdate(B, owner=name, addBlockedBy=[A])",
        "TaskUpdate(taskId, status=\"in_progress\")",
        "TaskUpdate(taskId, status=\"completed\")",
        "TaskCreate(subject: \"BLOCKER: ...\", metadata={\"type\": \"blocker\"})",
        "TaskUpdate(agent_taskId, addBlockedBy: [blocker_taskId])",
        "metadata.type in (\"blocker\", \"algedonic\")",
        "TaskCreate(subject: \"[HALT\\|ALERT]: ...\", metadata={\"type\": \"algedonic…",
        "[sender→team-lead] Progress: {done}/{remaining}, {status}",
        "SendMessage(to=<teammate>, \"[team-lead→<teammate>] Task #<id> accepted…",
        "TaskUpdate(taskId, metadata={\"teachback_rejection\": {...}})",
        "metadata={\"handoff_rejection\": {...}}",
        "{reason, corrections, since, revision_number}",
        "SendMessage(to=<teammate>, \"[team-lead→<teammate>] Rejected on Task #<…",
        "metadata.completion_type == \"signal\"",
        "metadata.type ∈ {\"blocker\", \"algedonic\"}",
        "is_self_complete_exempt(task, team_name)",
        "metadata.terminated == true",
        "completion_type: \"signal\"",
        "WITHHELD: ignorance-dependent dispatch",
        "ORPHAN_TOKEN_MAX_AGE_SECONDS = 86400",
        "TOKEN_TTL × 24 ≈ 24 hours",
        "boundary-drain: ...",
        "pact-agent-teams/SKILL.md::Intentional Waiting",
        "# auto memory",
        "SendMessage(to=\"secretary\",",
        "message=\"[team-lead→secretary] Query: {specific question}\",",
        "summary=\"Query: {topic}\")",
        "Then propagate the store into the Working Memory block.",
        "SendMessage(to=\"secretary\", message=\"[team-lead→secretary] Save: {what…",
        # Subcommands named after `git` or `gh` in the free-form lists.
    }),
}
PINS = {
    "CA-15": "c027e999965074ea",
    "CA-17/respawn": "92d50cd84fa3c537",
    "CA-17/shell": "92d50cd84fa3c537",
    "CA-22": "7601c38af84c7486",
    "CA-27": "429c4d7e8e4abde8",
    "CA-28": "2e84aeb2f9ad97dd",
    "CA-30": "6b412356f663b6ba",
    "CA-36": "d0be445d8b8b91f6",
    "CA-36s": "d0be445d8b8b91f6",
    "CA-37": "d137cf9a9279d0ea",
    "CA-56a": "fa07de66ca06962f",
    "CA-56b": "fa07de66ca06962f",
    "CA-61/cat": "01800cae929fbbea",
    "CA-61/documented": "01800cae929fbbea",
    "CA-61/read": "01800cae929fbbea",
    "CA-64a": "ff8df9bcad119713",
    "CA-64b": "ff8df9bcad119713",
    "CA-90": "e0a65dd9c58aa5df",
    "CA-111": "98500b1e98dd475a",
    "CA-117": "0537fef6875c249a",
    "CA-150/create": "0aa18e085562658b",
    "CA-150/wire": "0aa18e085562658b",
    "CA-150/spawn": "0aa18e085562658b",
    "CA-160/cat": "d0fbe0767a8851c5",
    "CA-160/read": "d0fbe0767a8851c5",
    "CA-169": "f967a578f90852f5",
    "CA-176": "67719c0859e9001f",
    "CA-181": "09c30273490e1312",
    "CA-211": "cb10048097544c80",
    "CA-224/write": "d441896c52f1ebb4",
    "CA-224/message": "d441896c52f1ebb4",
    "CA-229": "2a311b56bff72599",
    "CA-312": "b97872976fddb44e",
    "CA-314": "4a19e3fa863c4f75",
    "OR-53": "c9290aed2601863e",
    "OR-85": "b020c1d120f071dd",
    "OR-145/shell": "b2ff4514942324f2",
    "OR-145/sleep": "b2ff4514942324f2",
    "OR-145/poll": "b2ff4514942324f2",
    "OR-wrap/REPL": "b0eccc28a0ee0874",
    "OR-wrap/Poll": "b0eccc28a0ee0874",
    "OR-151/arm": "bc068ca405b07cbf",
    "OR-179": "9c53006aca1f3fd6",
    "OR-177": "04183930d5e86eb2",
    "OR-151/retire": "bc068ca405b07cbf",
    "OR-189/worktrees": "2ce0c8f4a4605c84",
    "OR-189/journal": "8280329a1da22168",
    "OR-189/list": "0c02677eb62e1049",
    "OR-189/get": "60c2ad0795808378",
    "OR-189/file": "60c2ad0795808378",
    "OR-214/read": "31d314e56cc42327",
    "OR-214/message": "31d314e56cc42327",
    "OR-296/write": "f29e35f4803a7cdd",
    "OR-296/edit": "f29e35f4803a7cdd",
    "OR-466": "6babc3f50cc98b4c",
    "OR-489a": "7005bbac82c2ae0a",
    "OR-489b": "16d75cb06af54872",
    "OR-503": "7f556441e852aede",
    "OR-503b/plan": "7f556441e852aede",
    "OR-503b/announce": "7f556441e852aede",
    "OR-519/create": "e76751aa8166d582",
    "OR-519/block": "e76751aa8166d582",
    "OR-520/create": "6630e0410108e245",
    "OR-520/block": "6630e0410108e245",
    "OR-520/blocks": "6630e0410108e245",
    "OR-520/other-edge": "6630e0410108e245",
    "OR-520/close": "6630e0410108e245",
    "OR-564": "e0a04d2511fc0fe1",
    "OR-577/write": "097ab1c3c1b4862c",
    "OR-577/keys": "26ee37ce81cc8351",
    "OR-592": "43e64c3b24a003cd",
    "OR-610/reject": "c2bf7ad55ef0ad59",
    "OR-610/wake": "c2bf7ad55ef0ad59",
    "OR-637": "674843409b0c6ae1",
    "OR-647": "2c178e812bba7c91",
    "CA-32/MultiEdit": "4546dfa3ccffcd86",
    "CA-32/Task": "4546dfa3ccffcd86",
    "CA-32/NotebookEdit": "4546dfa3ccffcd86",
    "CA-32/CronDelete": "4546dfa3ccffcd86",
    "CA-32/Workflow": "4546dfa3ccffcd86",
    "CA-32/RemoteTrigger": "4546dfa3ccffcd86",
    "CA-32/EnterWorktree": "4546dfa3ccffcd86",
    "CA-32/ExitWorktree": "4546dfa3ccffcd86",
    "CA-32/KillShell": "4546dfa3ccffcd86",
    "CA-32/unlisted/TaskOutput": "ade585391fd9ef2c",
    "CA-32/unlisted/BashOutput": "ade585391fd9ef2c",
    "CA-32/unlisted/LSP": "ade585391fd9ef2c",
    "CA-32/unlisted/NotebookRead": "ade585391fd9ef2c",
    "CA-32/unlisted/CronList": "ade585391fd9ef2c",
    "CA-32/unlisted/ListAgents": "ade585391fd9ef2c",
    "CA-32/unlisted/Monitor": "ade585391fd9ef2c",
    "CA-32/unlisted/EnterPlanMode": "ade585391fd9ef2c",
    "CA-32/unlisted/ExitPlanMode": "ade585391fd9ef2c",
    "CA-32/unlisted/TodoWrite": "ade585391fd9ef2c",
    "CA-32/unlisted/ListMcpResourcesTool": "ade585391fd9ef2c",
    "CA-32/unlisted/ReadMcpResourceTool": "ade585391fd9ef2c",
    "CA-32/unlisted/Grep": "ade585391fd9ef2c",
    "CA-32/unlisted/Glob": "ade585391fd9ef2c",
    "CA-32/unlisted/WebFetch": "ade585391fd9ef2c",
    "CA-32/unlisted/WebSearch": "ade585391fd9ef2c",
    "CA-32/unlisted/mcp__github__get_issue": "ade585391fd9ef2c",
    "CA-32/unlisted/mcp__github__create_issue": "ade585391fd9ef2c",
    "CA-32/unlisted/ToolNobodyHasHeardOf": "ade585391fd9ef2c",
    "CA-32/read": "025fcebafada5bf6",
    "CA-32/redirect": "025fcebafada5bf6",
    "CA-32/substitution": "025fcebafada5bf6",
    "CA-32/background": "025fcebafada5bf6",
    "CA-32/wrapper": "c30c75ad564d0e70",
    "CA-32/first-two": "07d181d597628e48",
    "CA-32/graded": "770226cae695ff0c",
    "CA-32/accept": "6b5b38d81db4585b",
    "CA-32/delete": "6b5b38d81db4585b",
    "CA-32/metadata": "6b5b38d81db4585b",
    "CA-32/pending-edit": "6b5b38d81db4585b",
    "CA-32/wake": "6b5b38d81db4585b",
    "CA-32/stop": "6b5b38d81db4585b",
    "CA-32/shutdown": "6b5b38d81db4585b",
    "CA-32/halt": "6b5b38d81db4585b",
    "CA-32/signal": "6b5b38d81db4585b",
    "CA-32/edge": "6b5b38d81db4585b",
    "CA-32/close": "6b5b38d81db4585b",
    "CA-32/notice": "43fb7dc746af1fb6",
    "CA-32/retry": "c90afc1b5d722e45",
    "CA-32/unlanded": "4ed51489e59d86a8",
    "CA-32/other-message": "e8741ddac2e792ee",
    "CA-32/nudge": "a5cddcbcd82412dc",
    "CA-32/dispatch": "a5cddcbcd82412dc",
    "CA-32/watcher": "a5cddcbcd82412dc",
    "CA-32/halt-first": "597fce63fa7ba979",
    "CA-32/halt-signal": "597fce63fa7ba979",
    "CA-32/halt-edge": "597fce63fa7ba979",
    "CA-32/halt-close": "597fce63fa7ba979",
    "CA-32/decide": "b8c32eb4d8bac2a0",
    "CA-32/read-file": "b4651e3379db71cf",
    "CA-32/latch": "c37844ffad0aa5c7",
    "CA-32/unreadable": "8fcb8e5eff0b9308",
    "OR-149/read": "fe3986ed4b70f8be",
    "OR-149/other": "fe3986ed4b70f8be",
    "OR-149/decide": "412c6effeeaf61e6",
    "OR-149/wake": "412c6effeeaf61e6",
    "OR-149/notice": "b0eccc28a0ee0874",
    "OR-149/confirm": "b0eccc28a0ee0874",
    "OR-149/nudge": "b0eccc28a0ee0874",
    "OR-149/dispatch": "b0eccc28a0ee0874",
    "OR-149/watcher": "b0eccc28a0ee0874",
    "OR-149/halt": "412c6effeeaf61e6",
    "OR-149/signal": "412c6effeeaf61e6",
    "OR-149/edge": "412c6effeeaf61e6",
    "OR-149/close": "412c6effeeaf61e6",
    "OR-149/metadata": "d10402d973ace67f",
    "OR-149/stop": "d10402d973ace67f",
    "CA-106": "9c946415fce7fb5a",
    "CA-158/read": "645c3fd51816c250",
    "CA-158/cat": "645c3fd51816c250",
    "OR-642": "ae58616d3b869ce9",
    "CA-32/never-decides": "b57bc4234ddcab90",
    "CA-32/stop-text": "b57bc4234ddcab90",
    "OR-149/stop-text": "08d1fa4296c1b569",
    "OR-149/never-decides": "7784f61b2c87e94c",
    "CA-32/batch": "c6d2915ee0c9ba95",
    "CA-32/git-program": "64965b1315fbdee9",
    "CA-32/git-config": "025fcebafada5bf6",
    "CA-32/gh-browse": "64965b1315fbdee9",
    "CA-32/git-output": "64965b1315fbdee9",
    "CA-32/git-free": "025fcebafada5bf6",
    "CA-32/git-list": "025fcebafada5bf6",
    "CA-32/git-other": "64965b1315fbdee9",
    "CA-32/git-c": "64965b1315fbdee9",
    "CA-32/git-porcelain": "64965b1315fbdee9",
    "CA-32/gh-free": "025fcebafada5bf6",
    "CA-32/gh-method": "025fcebafada5bf6",
    "CA-32/gh-method-long": "025fcebafada5bf6",
    "CA-32/gh-post": "64965b1315fbdee9",
    "CA-32/gh-field": "64965b1315fbdee9",
    "CA-32/gh-graphql": "025fcebafada5bf6",
    "CA-32/gh-mutation": "64965b1315fbdee9",
    "CA-32/gh-query-file": "64965b1315fbdee9",
    "CA-32/gh-other": "64965b1315fbdee9",
    "OR-149/git-free": "fe3986ed4b70f8be",
    "OR-149/git-other": "41fbc84a09abbb67",
    "OR-149/gh-free": "fe3986ed4b70f8be",
    "OR-149/gh-other": "41fbc84a09abbb67",
    "OR-149/git-program": "41fbc84a09abbb67",
    "OR-149/git-config": "fe3986ed4b70f8be",
    "OR-149/turn": "41fbc84a09abbb67",
    "OR-149/early-read": "432890c6fde6ea6c",
    "CA-32/early-read": "3221dc3a00318a30",
}
_FILLED = {
    "{plugin_root}": str(PLUGIN), "{team_name}": TEAM, "{team}": TEAM, "{taskId}": "205",
    "{A_id}": "101", "<key>": "handoff", "<file>": "notes.md", "\\|": "|",
}
_FENCE = re.compile(r"\s*(`{3,}|~{3,})")
_SPAN = re.compile(r"(`+)(.+?)\1(?!`)")
_INDENTED = re.compile(r"(?: {4,}|\t)(?![-*+] |\d+\. )\S")
_ASSIGNMENT = re.compile(r"[A-Z_][A-Z0-9_]*=")
_COMMAND_WORDS = PROGRAMS | {"sudo", "nohup", "watch"}
_QUOTE = re.compile(r"\s*(?:>\s?)+")
_PRE_OPEN = re.compile(r"<pre\b[^>]*>", re.IGNORECASE)
_PRE_CLOSE = re.compile(r"</pre\s*>", re.IGNORECASE)
_CODE_TAG = re.compile(r"</?code\b[^>]*>", re.IGNORECASE)


def _code(document: str) -> list:
    """Every piece of code the file shows: each non-blank line of each fenced
    block (in a blockquote too), each line of each <pre> block, each line
    indented as a code block, and each inline code span of two or more
    words."""
    found, fence, quoted_fence, pre = [], None, False, False
    for line in DOCS[document].read_text(encoding="utf-8").splitlines():
        quote = _QUOTE.match(line)
        if quote and (fence is None or quoted_fence):
            line = line[quote.end():]
        opening = None if fence else _PRE_OPEN.search(line)
        if pre or opening:
            body = line[opening.end():] if opening else line
            close = _PRE_CLOSE.search(body)
            pre = close is None
            body = html.unescape(_CODE_TAG.sub("", body[:close.start()] if close else body))
            found += [body.strip()] if body.strip() else []
            continue
        mark = _FENCE.match(line)
        if mark and fence in (None, mark.group(1)[0]):
            quoted_fence = bool(quote) and not fence
            fence = None if fence else mark.group(1)[0]
        elif fence or _INDENTED.match(line):
            found += [line.strip()] if line.strip() else []
        else:
            found += [
                span.strip() for _, span in _SPAN.findall(line) if len(span.split()) > 1
            ]
    return found


def _command_shaped(code: str) -> bool:
    return code.split()[0] in _COMMAND_WORDS or bool(_ASSIGNMENT.match(code))


def _not_shell(code: str, entries: frozenset) -> bool:
    return code in entries or any(
        entry.endswith("…") and code.startswith(entry[:-1]) for entry in entries
    )


def _filled(command: str) -> str:
    for placeholder, value in _FILLED.items():
        command = command.replace(placeholder, value)
    return command


@pytest.mark.parametrize("document", list(DOCS))
def test_every_piece_of_code_the_lead_files_show_has_a_verdict(document):
    shown = set(_code(document))
    assert shown
    listed, others = set(SHELL_COMMANDS[document]), NOT_SHELL[document]
    unlisted = sorted(code for code in shown - listed if not _not_shell(code, others))
    assert unlisted == [], "code with no verdict that is not listed as no shell command"
    assert sorted(listed - shown) == [], "a verdict for a command that is gone"
    stale = sorted(
        entry for entry in others if not any(_not_shell(code, frozenset({entry})) for code in shown)
    )
    assert stale == [], "a NOT_SHELL entry for code that is gone"
    assert sorted(code for code in listed if _not_shell(code, others)) == []
    assert sorted(entry for entry in others if _command_shaped(entry)) == [], (
        "a command listed as no shell command"
    )


VERDICTS = {**SHELL_COMMANDS, "retired": RETIRED_COMMANDS}


@pytest.mark.parametrize(
    "document, command",
    [(document, command) for document in VERDICTS for command in VERDICTS[document]],
)
def test_read_only_command_the_lead_files_show_is_never_counted(seam, document, command):
    from acceptance_stall_gate import read_only_command

    reads = VERDICTS[document][command] == "read"
    assert read_only_command(_filled(command)) is reads
    # Through the hook itself, pending and under the stop.
    base._allow(seam.invoke("Bash", {"command": _filled(command)}))
    assert seam.count() == (0 if reads else 1)
    seam.seed_stopped()
    proc = seam.invoke("Bash", {"command": _filled(command)})
    if reads:
        base._allow(proc)
    else:
        base._terminal(proc, ended=False)


def test_code_extraction_reaches_every_fenced_line_indented_line_and_span(tmp_path, monkeypatch):
    sample = tmp_path / "sample.md"
    sample.write_text(
        "Run `git status`, not `metadata.handoff`; `git` alone names a tool.\n"
        "Or ``FOO=1 git push`` and `status=\"done\", owner`.\n"
        "```bash\nN=<count>\nfor i in 1 2; do\n\n  sleep 1\ndone\n```\n"
        "```\nTaskUpdate(taskId)\nrm x\n```\n"
        "~~~\ncat x | jq .\n```\ngit push --force\n~~~\n"
        "- item\n    - nested `sudo rm x` item\n\n    watch gh pr checks 5\n"
        "\nText.\n<pre>\ngit push origin main\n<code>rm -rf x &amp;&amp; ls</code>\n</pre>\n"
        "<PRE class=\"x\">gh pr merge 5</pre>\n"
        "> Quoted:\n> ```bash\n> git reset --hard\n>\n> cat a > b\n> ```\n> after `kill 1` quote\n",
        encoding="utf-8",
    )
    monkeypatch.setitem(DOCS, "sample", sample)
    assert _code("sample") == [
        "git status", "FOO=1 git push", 'status="done", owner',
        "N=<count>", "for i in 1 2; do", "sleep 1", "done",
        "TaskUpdate(taskId)", "rm x",
        "cat x | jq .", "```", "git push --force",
        "sudo rm x", "watch gh pr checks 5",
        "git push origin main", "rm -rf x && ls", "gh pr merge 5",
        "git reset --hard", "cat a > b", "kill 1",
    ]


@pytest.mark.parametrize(
    "code, shaped",
    [("git push", True), ("FOO=1 git push", True), ("sudo rm -rf x", True),
     ("nohup sleep 600 &", True), ("watch gh pr checks 5", True), ("done", False),
     ('metadata={"type": "blocker"}', False), ("TaskUpdate(taskId, status)", False)],
)
def test_command_shaped_code_cannot_be_listed_as_no_shell_command(code, shaped):
    assert _command_shaped(code) is shaped
    assert _not_shell("TaskCreate(subject, description)", frozenset({"TaskCreate(…"}))
    assert not _not_shell("git push", frozenset({"TaskCreate(…", "git"}))


def test_every_counted_tool_has_a_counted_row_and_no_other_tool_has():
    from acceptance_stall_gate import _COUNTED_TOOLS

    assert COUNTED_TOOLS == _COUNTED_TOOLS
    counted = {entry["tool"] for entry in ENTRIES if entry["kind"] == "counted"}
    assert counted == set(COUNTED_TOOLS)
    for tool in sorted(COUNTED_TOOLS):
        assert f"`{tool}`" in _sentence(DOCS["CA"].read_text(encoding="utf-8"), _LISTED), tool


def test_census_names_every_row_once_per_call():
    assert len(IDS) == len(set(IDS))
    kinds = collections.Counter(entry["kind"] for entry in ENTRIES)
    assert set(kinds) == set(KINDS)
    for entry in ENTRIES:
        assert (entry["landing"] is not None) == (entry["kind"] == "free"), entry["row"]
    # The measured number of entries, and of bound arms among them.
    assert dict(kinds) == KINDS
    assert len(BOUNDED_ENTRIES) == sum(KINDS[kind] for kind in BOUNDED)


@pytest.mark.parametrize("entry", ENTRIES, ids=IDS)
def test_census_row_while_pending(seam, entry):
    _set_up(seam, entry)
    assert seam.count() == 0
    store = _store(seam)
    proc = _invoke(seam, entry)
    base._allow(proc)
    assert _store(seam) == store
    assert seam.count() == (1 if entry["kind"] == "counted" else 0)


@pytest.mark.parametrize("entry", ENTRIES, ids=IDS)
def test_census_row_while_stopped(seam, entry):
    seam.seed_stopped()
    _set_up(seam, entry)
    stopped = _stop(seam)
    store = _store(seam)
    proc = _invoke(seam, entry)
    if entry["kind"] == "counted":
        _denied(seam, proc, stopped)
        for _ in range(2):
            before = _stop(seam)
            _denied(seam, _invoke(seam, entry), before)
        assert _store(seam) == store
        return
    assert _store(seam) == store
    if entry["kind"] == "wrapper":
        assert base._context(proc).startswith(base.WRAPPER_STOPPED_PREFIX)
    else:
        base._allow(proc)
    assert _stop(seam) == stopped


@pytest.mark.parametrize("entry", BOUNDED_ENTRIES)
def test_census_row_is_bounded(seam, entry):
    if entry["kind"] == "wake":
        # A denied message is never sent, so the bound of a wake is shown
        # before the stop: one text is uncounted for three sends in all.
        _set_up(seam, entry)
        sent = sum(1 for step in entry["setup"] if step[1] == "SendMessage")
        for _ in range(3 - sent):
            base._allow(_invoke(seam, entry))
        assert seam.count() == 0
        base._allow(_invoke(seam, entry))
        assert seam.count() == 1
        return
    seam.seed_stopped()
    _set_up(seam, entry)
    stopped = _stop(seam)
    if entry["kind"] == "once":
        base._allow(_invoke(seam, entry))
        assert _stop(seam) == stopped
        _denied(seam, _invoke(seam, entry), stopped)
        return
    # A decision that does not land is uncounted three times per state of the
    # task's file; once it landed, the same call decides nothing.
    for _ in range(3):
        base._allow(_invoke(seam, entry))
    assert _stop(seam) == stopped
    _denied(seam, _invoke(seam, entry), stopped, spent=entry["input"]["taskId"])
    _land(seam, entry)
    before = _stop(seam)
    _counted(seam, _invoke(seam, entry), before)


# --- arms outside the table ---------------------------------------------------


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _wakes(seam: base.Seam) -> dict:
    return seam.section().get("acceptance_wakes", {})


def _ledger_keys(seam: base.Seam, kind: str = "") -> list:
    """The keys drawn so far (those of one kind), each with its attempt index."""
    keys = seam.section()["acceptance_ledger"]["keys"]
    return [key for key in keys if not kind or key[0] == kind]


def test_one_message_settles_every_decided_task_it_names(seam):
    for task_id in ("105", "205"):
        base._allow(seam.invoke("TaskUpdate", seam.accept_input(task_id)))
    both = _message("Task #105 and Task #205 accepted.")
    for _ in range(2):  # the wake, then its identical retry
        base._allow(seam.invoke("SendMessage", both))
    assert seam.count() == 0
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
    assert seam.count() == 0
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
    assert _ledger_keys(seam, "write") == [["write", "205", 0]]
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
    assert _ledger_keys(seam) == [["write", "204", 0]]


def test_another_decision_on_the_task_replaces_its_credit(seam):
    base._allow(seam.invoke(*REJECT_205[1:]))
    rejection = _message("Rejected on Task #205.")
    base._allow(seam.invoke("SendMessage", rejection))
    held = _wakes(seam)["205"]
    assert (held["decision"], held["sends"]) == ("rejected", 1)
    # The same decision again keeps the credit and the send drawn from it.
    base._allow(seam.invoke(*REJECT_205[1:]))
    assert _wakes(seam)["205"] == held
    # Another decision is another credit: its own wake, with its own sends.
    base._allow(seam.invoke(*ACCEPT_205[1:]))
    credit = _wakes(seam)["205"]
    assert credit["decision"] == "accepted"
    assert "sends" not in credit and "message_sha256" not in credit
    base._allow(seam.invoke("SendMessage", WAKE_205))
    assert seam.count() == 0


def test_forced_completion_leaves_no_wake_credit(seam):
    base._allow(seam.invoke("TaskStop", {"task_id": "coder-5"}))
    forced = {"taskId": "205", "status": "completed", "metadata": {"terminated": True}}
    base._allow(seam.invoke("TaskUpdate", forced))
    assert _wakes(seam) == {} and seam.count() == 0
    # So a later message to the stopped teammate draws no unsent-wake notice.
    base._allow(seam.invoke("SendMessage", _message("closing your task")))
    assert seam.stall()["count"] == 1


def test_unreadable_decided_file_does_not_contradict_the_decision(seam):
    seam.seed_stopped()
    stopped = _stop(seam)
    base._allow(seam.invoke(*ACCEPT_205[1:]))
    (seam.tasks_dir / "205.json").write_bytes(b"{")
    base._allow(seam.invoke("SendMessage", WAKE_205))
    assert _stop(seam) == stopped


def test_decided_task_whose_file_is_gone_has_no_wake_unless_it_was_deleted(seam):
    seam.seed_stopped()
    stopped = _stop(seam)
    base._allow(seam.invoke(*ACCEPT_205[1:]))
    (seam.tasks_dir / "205.json").unlink()
    _denied(seam, seam.invoke("SendMessage", WAKE_205), stopped)
    denied = _stop(seam)
    base._allow(seam.invoke("TaskUpdate", seam.delete_input("101")))
    (seam.tasks_dir / "101.json").unlink()
    base._allow(seam.invoke("SendMessage", _message("Task #101 deleted.", "coder-1")))
    assert _stop(seam) == denied


@pytest.mark.parametrize(
    "restored_owner, recipient, free",
    [(None, "coder-5", False), (None, "coder-4", False), (None, " ", False),
     ("coder-5", "coder-5", True),
     ("coder-5", "coder-4", False), ("team-lead", "team-lead", False),
     ("", "coder-5", False)],
    ids=["still-unreadable", "still-unreadable-any-recipient",
         "still-unreadable-no-recipient", "reads-as-the-owners",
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
    if not free:
        # A wake whose owner nobody can name is a counted message to whoever
        # it goes to, and it draws nothing from the credit.
        denial = base._output(seam.invoke("SendMessage", wake))
        assert denial["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert _wakes(seam)["205"]["owner"] == ""
        assert "sends" not in _wakes(seam)["205"]
        if restored_owner is None:
            # The owner's own wake is still uncounted when the file reads again.
            seam.write_task(whole)
            base._allow(seam.invoke("SendMessage", _message("Task #205 accepted.")))
            assert _wakes(seam)["205"]["owner"] == "coder-5"
            base._terminal(
                seam.invoke("SendMessage", _message("Task #205 accepted.", "coder-4"))
            )
        return
    base._allow(seam.invoke("SendMessage", wake))
    credit = _wakes(seam)["205"]
    assert (credit["owner"], credit["sends"]) == (restored_owner, 1)
    assert "message_sha256" in credit


def test_rejection_of_an_unreadable_file_is_credited_as_a_rejection(seam):
    (seam.tasks_dir / "205.json").write_bytes(b"")
    base._allow(seam.invoke(*REJECT_205[1:]))
    assert _wakes(seam)["205"]["decision"] == "rejected"
    # A metadata write that decides nothing leaves no credit, readable or not.
    (seam.tasks_dir / "204.json").write_bytes(b"")
    base._allow(seam.invoke("TaskUpdate", {"taskId": "204", "metadata": {"note": "x"}}))
    base._allow(seam.invoke("TaskUpdate", {"taskId": "203", "metadata": {"note": "x"}}))
    assert list(_wakes(seam)) == ["205"] and seam.count() == 0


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
    assert _wakes(seam) == {} and seam.count() == 0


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


def test_call_that_names_nobody_is_no_stop_of_a_member_without_an_agent_id(seam):
    config = seam.config / "teams" / TEAM / "config.json"
    listed = json.loads(config.read_text(encoding="utf-8"))
    listed["members"].append({"name": "ghost", "agentId": "", "agentType": "pact-backend-coder"})
    config.write_text(json.dumps(listed), encoding="utf-8")
    seam.seed_stopped()
    base._terminal(seam.invoke("TaskCreate", {"subject": "x"}))
    base._terminal(seam.invoke("TaskStop", {}))
    base._terminal(seam.invoke("TaskStop", {"task_id": ""}))
    assert not seam.section().get("acceptance_ledger", {}).get("keys")
    base._allow(seam.invoke("TaskStop", {"task_id": "ghost"}))


def test_teammate_is_stopped_free_once_whatever_the_spelling(seam):
    seam.seed_stopped()
    signature = _stop(seam)[0]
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
    assert _ledger_keys(seam) == [
        ["stop", "coder-5", 0], ["stop", "coder-4", 0], ["stop", "coder-3", 0],
    ]
    assert _stop(seam) == (signature, 5, True)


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


def test_damaged_task_file_is_read_as_often_as_the_lead_likes(seam):
    stopped = base._stop_by_calls(seam)
    for task_id in ("101", "205"):
        path = seam.tasks_dir / f"{task_id}.json"
        path.write_bytes(b"{")
        for _ in range(3):
            base._allow(seam.invoke("Read", {"file_path": str(path)}))
            base._allow(seam.invoke("Bash", {"command": f'cat "{path}" | jq .metadata'}))
    assert seam.stall() == stopped


def test_damaged_pending_gate_can_be_written_once_and_deleted_once(seam):
    base._stop_by_calls(seam)
    (seam.tasks_dir / "101.json").write_bytes(b"{")
    note = {"taskId": "101", "metadata": {"note": "x"}}
    base._allow(seam.invoke("TaskUpdate", note))
    base._terminal(seam.invoke("TaskUpdate", note))
    # The delete is not the write: a lead that used the one write can still
    # remove the damaged gate.
    base._allow(seam.invoke("TaskUpdate", seam.delete_input("101")))
    again = seam.invoke("TaskUpdate", seam.delete_input("101"))
    base._terminal(again, _spent(again, "101"))
    assert _ledger_keys(seam) == [["write", "101", 0], ["delete", "101", 0]]


def test_delete_of_a_damaged_file_that_is_no_pending_gate_is_its_one_write(seam):
    base._stop_by_calls(seam)
    (seam.tasks_dir / "205.json").write_bytes(b"{")
    base._allow(seam.invoke("TaskUpdate", seam.delete_input("205")))
    assert _wakes(seam) == {}
    base._terminal(seam.invoke("TaskUpdate", {"taskId": "205", "metadata": {"note": "x"}}))
    assert _ledger_keys(seam) == [["write", "205", 0]]


def test_halt_is_free_once_for_each_teammate(seam):
    seam.seed_stopped()
    stopped = _stop(seam)
    for recipient in ("coder-1", "coder-3", "cold-reviewer"):
        base._allow(seam.invoke("SendMessage", dict(HALT, to=recipient)))
    assert _stop(seam) == stopped
    base._terminal(seam.invoke("SendMessage", dict(HALT, to="coder-3")))
    base._terminal(seam.invoke("SendMessage", dict(HALT, to=f"coder-3@{TEAM}")))
    base._terminal(seam.invoke("SendMessage", dict(HALT, to="cold-reviewer")))
    assert _ledger_keys(seam) == [
        ["halt", "coder-1", 0], ["halt", "coder-3", 0], ["halt-other", "cold-reviewer", 0],
    ]


def test_halt_bookkeeping_runs_after_four_counted_calls(seam):
    """The HALT steps in the order the orchestrator file gives them: the
    signal task, its block edge, then the message to each teammate."""
    for _ in range(4):
        seam.invoke()
    stopped = _stop(seam)
    assert stopped[1:] == (4, True)
    signal = {"type": "algedonic", "level": "halt", "category": "SECURITY"}
    base._allow(seam.invoke("TaskCreate", {"subject": "[HALT]: SECURITY", "metadata": signal}))
    seam.write_task({
        "id": "901", "subject": "[HALT]: SECURITY", "status": "pending",
        "owner": "team-lead", "metadata": signal,
    })
    base._allow(seam.invoke("TaskUpdate", {"taskId": "301", "addBlockedBy": ["901"]}))
    for recipient in ("coder-1", "coder-3"):
        base._allow(seam.invoke("SendMessage", dict(HALT, to=recipient)))
    assert _stop(seam) == stopped
    # A task that is no signal task is still the fifth counted call.
    _denied(seam, seam.invoke("TaskCreate", {"subject": "unrelated work"}), stopped)


@pytest.mark.parametrize("recipient", ["team-lead", "main", f"team-lead@{TEAM}", "", "  "])
def test_halt_to_the_lead_or_to_nobody_is_an_ordinary_message(seam, recipient):
    base._allow(seam.invoke("SendMessage", dict(HALT, to=recipient)))
    assert seam.count() == 1
    assert not seam.section().get("acceptance_ledger", {}).get("keys")


def test_halt_to_a_recipient_that_is_no_teammate_is_free_eight_times_per_pending_set(seam):
    names = [f"guest-{number}" for number in range(9)]
    # Keys of another kind are no part of the eight.
    base._allow(seam.invoke("TaskStop", {"task_id": "coder-5"}))
    base._allow(seam.invoke("SendMessage", dict(HALT, to="coder-3")))
    for name in names[:8]:
        base._allow(seam.invoke("SendMessage", dict(HALT, to=name)))
    assert seam.count() == 0
    # The ninth is counted, and so is every one after it; a teammate's own
    # HALT is no part of that number.
    base._allow(seam.invoke("SendMessage", dict(HALT, to=names[8])))
    assert seam.count() == 1
    base._allow(seam.invoke("SendMessage", dict(HALT, to="coder-2")))
    assert seam.count() == 1
    assert len(_ledger_keys(seam, "halt-other")) == 8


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
    base._allow(seam.invoke("TaskCreate", dict(WAKE_205, subject="x")))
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
    keys = [["write", str(number), 0] for number in range(taken)]
    seam.write_state({base.LEAD_TYPE: {"acceptance_ledger": {
        "signature": seam.pending_signature(), "keys": keys,
    }}})
    base._allow(seam.invoke("TaskStop", {"task_id": "coder-5"}))
    if free:
        assert seam.count() == 0
        assert _ledger_keys(seam)[:-1] == keys and len(_ledger_keys(seam)) == 256
    else:
        assert seam.stall()["count"] == 1
        assert _ledger_keys(seam) == keys


@pytest.mark.parametrize("damaged", [7, "halt-other", None, {"halt-other": 1}, []])
def test_ledger_entry_that_is_no_key_is_kept_and_counts_for_nothing(seam, damaged):
    seam.write_state({base.LEAD_TYPE: {"acceptance_ledger": {
        "signature": seam.pending_signature(), "keys": [damaged],
    }}})
    base._allow(seam.invoke("SendMessage", dict(HALT, to="guest")))
    assert _ledger_keys(seam) == [damaged, ["halt-other", "guest", 0]]
    assert seam.count() == 0


def test_ledger_of_another_pending_set_is_emptied(seam):
    seam.write_state({base.LEAD_TYPE: {"acceptance_ledger": {
        "signature": "[]", "keys": [["stop", "coder-5", 0]],
    }}})
    base._allow(seam.invoke("TaskStop", {"task_id": "coder-5"}))
    assert seam.section()["acceptance_ledger"] == {
        "signature": seam.pending_signature(), "keys": [["stop", "coder-5", 0]],
    }
    assert seam.count() == 0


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
        ("TaskCreate", {"subject": "unrelated work"}),
        ("Bash", {"command": "touch marker"}),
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
    frame = seam.frame("TaskCreate", {"subject": "x"}, extra=dict(_NAMED))
    del frame[key]
    return frame


def _frame_of_session(seam: base.Seam, session_id: object) -> dict:
    return seam.frame("TaskCreate", {}, extra=dict(_NAMED, session_id=session_id))


_UNUSABLE = {
    "not-json": lambda seam: b"{bad",
    "empty": lambda seam: b"",
    "not-text": lambda seam: b"\xff\xfe{}",
    "a-list": lambda seam: b"[]",
    "a-number": lambda seam: b"7",
    "nested-too-deep": lambda seam: b"[" * 100_000,
    "tool-input-null": lambda seam: seam.frame("TaskCreate", None),
    "tool-input-missing": lambda seam: _frame_without(seam, "tool_input"),
    "tool-input-a-list": lambda seam: seam.frame("TaskStop", ["coder-1"]),
    "tool-input-text": lambda seam: seam.frame("SendMessage", "Task #101 accepted"),
    "shell-input-text": lambda seam: seam.frame("Bash", "ls"),
    "shell-input-null": lambda seam: seam.frame("Bash", None),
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
        [CHILD_PYTHON, str(HOOK)], input=stdin, capture_output=True,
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
        ["/bin/sh", "-c", 'exec "$0" "$1" <&-', CHILD_PYTHON, str(HOOK)],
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
        [CHILD_PYTHON, str(HOOK)],
        input=json.dumps(seam.frame("TaskCreate", {"subject": "x"})),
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
    # Run from the hooks directory: -c puts the working directory first on
    # the import path, so the probe needs no path line of its own.
    probe = (
        "import io, sys\n"
        "import acceptance_stall_gate as gate\n"
        "sys.stdin = io.StringIO(sys.argv[1])\n"
        "gate.main()\n"
        "import shared\n"
        "print(getattr(shared, '__file__', None), file=sys.stderr)\n"
    )
    frame = json.dumps(seam.frame("TaskCreate", {"subject": "x"}))
    proc = subprocess.run(
        [CHILD_PYTHON, "-c", probe, frame], cwd=str(HOOK.parent),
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


def test_untyped_frame_resolves_no_team_without_a_sessions_directory(tmp_path, monkeypatch):
    from acceptance_stall_gate import may_resolve_a_team

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    frame = {"session_id": "aaaaaaaa-0000-4000-8000-000000000999"}
    assert may_resolve_a_team(frame) is False
    (tmp_path / "pact-sessions").mkdir()
    assert may_resolve_a_team(frame) is False


# The free git and gh forms live in the gate's tables and are written out
# once more here, so a form the gate gains or drops fails until this list is
# changed with it; each form is also run through read_only_command. The lead
# files name only examples and the rule.
_GIT_READS = {
    "blame", "cat-file", "check-ignore", "cherry", "count-objects", "describe", "diff",
    "for-each-ref", "grep", "log", "ls-files", "ls-tree", "merge-base", "name-rev",
    "range-diff", "rev-list", "rev-parse", "shortlog", "show", "show-ref", "status", "version",
}
_GIT_LIST_FLAGS = {
    "branch": {"--all", "--list", "--remotes", "--show-current", "-a", "-l", "-r", "-v", "-vv"},
    "tag": {"--list", "-l"},
}
_GIT_FILTERS = {
    "--contains", "--forked", "--merged", "--no-contains", "--no-merged", "--points-at",
    "--with", "--without",
}
_GIT_CONFIG_MODES = {"--get", "--get-all", "--get-regexp", "--list", "-l"}
_GIT_CONFIG_FLAGS = {
    "--all", "--bool", "--bool-or-int", "--bool-or-str", "--expiry-date", "--fixed-value",
    "--global", "--includes", "--int", "--local", "--name-only", "--no-includes", "--null",
    "--path", "--regexp", "--show-names", "--show-origin", "--show-scope", "--system",
    "--worktree", "-z",
}
_GIT_CONFIG_VALUES = {"--blob", "--default", "--file", "--type", "--url", "--value", "-f"}
_GH_READS = {
    "auth": {"status"}, "cache": {"list"}, "codespace": {"list", "view"},
    "extension": {"list"}, "gist": {"list", "view"}, "issue": {"list", "status", "view"},
    "label": {"list"}, "org": {"list"}, "pr": {"checks", "diff", "list", "status", "view"},
    "project": {"list", "view"}, "release": {"list", "view"}, "repo": {"list", "view"},
    "ruleset": {"list", "view"}, "run": {"list", "view"},
    "search": {"code", "commits", "issues", "prs", "repos"}, "secret": {"list"},
    "variable": {"get", "list"}, "workflow": {"list", "view"},
}
_GH_GROUP_ALIASES = {"cs": "codespace", "ext": "extension", "extensions": "extension", "rs": "ruleset"}
_GH_API_OPTIONS = {"-X", "--method", "-f", "-F", "--field", "--raw-field", "--input"}
# gh api options that change no method and send no body: each stays a read.
_GH_API_READ_OPTIONS = (
    "--jq .x", "-q .x", "-H Accept:x", "--header Accept:x", "--paginate",
    "--slurp", "-i", "--include", "--silent", "--cache 1h", "--hostname h",
    "-t {{.x}}", "--template {{.x}}", "-p p", "--preview p", "--verbose",
)


def test_free_git_and_gh_forms_match_the_gate():
    import acceptance_stall_gate as gate

    assert set(gate._GIT_READS) == _GIT_READS
    assert {k: set(v) for k, v in gate._GIT_LIST_FLAGS.items()} == _GIT_LIST_FLAGS
    assert set(gate._GIT_FILTERS) == _GIT_FILTERS
    assert set(gate._GIT_CONFIG_MODES) == _GIT_CONFIG_MODES
    assert set(gate._GIT_CONFIG_FLAGS) == _GIT_CONFIG_FLAGS
    assert set(gate._GIT_CONFIG_VALUES) == _GIT_CONFIG_VALUES
    assert {k: set(v) for k, v in gate._GH_READS.items()} == _GH_READS
    assert dict(gate._GH_GROUP_ALIASES) == _GH_GROUP_ALIASES
    for sub in ("config get", "config list"):
        named = {option.rstrip("=") for option in gate._GIT_OPTIONS[sub][0] if not option.startswith("--no-")}
        assert named <= _GIT_CONFIG_FLAGS | _GIT_CONFIG_VALUES, sub
    for verb in sorted(_GIT_READS):
        for prefix in ("", "-C dir ", "--no-pager "):
            assert gate.read_only_command(f"git {prefix}{verb}"), (prefix, verb)
    for command, flags in _GIT_LIST_FLAGS.items():
        for flag in sorted(flags):
            assert gate.read_only_command(f"git {command} {flag}"), (command, flag)
        for flag in sorted(_GIT_FILTERS - ({"--forked"} if command == "tag" else set())):
            assert gate.read_only_command(f"git {command} {flag} HEAD"), (command, flag)
    for mode in sorted(_GIT_CONFIG_MODES):
        key = " user.name" if mode.startswith("--get") else ""
        assert gate.read_only_command(f"git config {mode}{key}"), mode
    for form in ("branch", "tag", "remote", "remote -v", "remote --verbose", "remote get-url origin",
                 "remote get-url --push origin", "remote get-url --all origin", "worktree list",
                 "worktree list --porcelain", "stash list", "stash show", "config get user.name",
                 "config list", "tag -n", "ls-remote", "notes --ref x list", "notes --no-ref show",
                 "notes get-ref", "reflog show", "reflog list", "reflog exists HEAD", "reflog HEAD",
                 "symbolic-ref HEAD", "symbolic-ref -q --quiet --short --recurse --no-delete HEAD",
                 "fsck", "var -l", "var GIT_EDITOR"):
        assert gate.read_only_command(f"git {form}"), form
    for group, verbs in _GH_READS.items():
        for verb in sorted(verbs):
            assert gate.read_only_command(f"gh {group} {verb}"), (group, verb)
            assert not gate.read_only_command(f"gh {group} {verb} --web"), (group, verb)
    for alias, group in _GH_GROUP_ALIASES.items():
        verb = sorted(_GH_READS[group])[0]
        assert gate.read_only_command(f"gh {alias} {verb}"), alias
    assert gate.read_only_command("gh status")
    for form in ("gh api repos/o/r", "gh api -X GET repos/o/r", "gh api --method get repos/o/r",
                 "gh api -X HEAD repos/o/r", "gh api graphql -f query='{ viewer { login } }'"):
        assert gate.read_only_command(form), form
    for form in ("gh browse", "gh issue create", "gh api graphql -f query='mutation { a }'",
                 "git fetch", "git -c k=v log", "git diff --ext-diff", "git log --show-signature",
                 "git diff --output=x.patch", "git fsck --lost-found", "git cat-file --filters",
                 "git ls-remote --upload-pack x", "git grep -O x"):
        assert not gate.read_only_command(form), form


@pytest.mark.parametrize("option", sorted(_GH_API_OPTIONS))
def test_each_gh_api_option_the_lead_files_name_is_counted(option):
    from acceptance_stall_gate import read_only_command

    assert read_only_command("gh api repos/o/r") is True
    assert read_only_command(f"gh api repos/o/r {option} x") is False


@pytest.mark.parametrize("option", _GH_API_READ_OPTIONS)
def test_a_gh_api_option_the_lead_files_do_not_name_stays_a_read(option):
    from acceptance_stall_gate import read_only_command

    assert read_only_command(f"gh api repos/o/r {option}") is True


# Each command whose options the gate reads from _GIT_OPTIONS, with a form
# that puts one of its options, or one of its subcommands, where that word
# alone decides the verdict.
_GIT_OPTION_FORMS = {
    "ls-remote": "git ls-remote {} .", "notes": "git notes {} list",
    "symbolic-ref": "git symbolic-ref {} HEAD", "worktree list": "git worktree list {}",
    "stash show": "git stash show {}", "config get": "git config get {} user.name",
    "config list": "git config list {}", "branch": "git branch --list {}",
    "tag": "git tag -l {}", "remote": "git remote {}",
    "remote get-url": "git remote get-url {} origin", "range-diff": "git range-diff {} a...b",
}
_GIT_SUBCOMMAND_FORMS = {
    "notes": "git notes {}", "reflog": "git reflog {}", "config": "git config {} user.name",
    "remote": "git remote {} origin",
}


def _git_option_cases(command: str, reads: frozenset, counted: frozenset):
    """(command line, verdict) for each option of command: whole, with its
    value attached and as the next word, and each abbreviation git takes,
    which is counted when it could name a counted option."""
    form = _GIT_OPTION_FORMS.get(command, f"git {command} {{}}")
    longs = sorted(option for option in reads | counted if option.startswith("--"))
    for option in longs:
        name = option.rstrip("=")
        yield form.format(name + "=v" if option.endswith("=") else name), option in reads
        if option.endswith("="):
            yield form.format(name + " v"), option in reads
        for end in range(3, len(name)):
            prefix = name[:end]
            found = [other for other in longs if other.startswith(prefix)]
            if any(other.rstrip("=") == prefix for other in found):
                continue
            value = "=v" if all(other.endswith("=") for other in found) else ""
            yield form.format(prefix + value), not any(other in counted for other in found)
    for word in sorted(word for word in reads | counted if not word.startswith("-")):
        line = "git config list" if (command, word) == ("config", "list") else _GIT_SUBCOMMAND_FORMS[command].format(word)
        yield line, word in reads


def _gate_options():
    import acceptance_stall_gate as gate

    return gate._GIT_OPTIONS


@pytest.mark.parametrize("command", sorted(_gate_options()))
def test_every_option_the_git_completion_helper_prints_is_classified(command, tmp_path):
    """Every long option and subcommand that `git <command>
    --git-completion-helper-all` prints is a read or counted in the gate's
    table, and the gate gives each one, and each abbreviation git takes,
    that verdict."""
    import shutil

    import acceptance_stall_gate as gate

    git = shutil.which("git")
    if git is None:
        pytest.skip("git is absent")
    subprocess.run([git, "init", "-q", str(tmp_path)], check=True)
    printed = subprocess.run(
        [git, "-C", str(tmp_path), *command.split(), "--git-completion-helper-all"],
        capture_output=True, text=True,
    )
    if printed.returncode != 0 or not printed.stdout.split():
        pytest.skip(f"git {command} has no completion helper")
    reads, counted = gate._GIT_OPTIONS[command]
    assert not reads & counted
    assert set(printed.stdout.split()) - {"--"} - reads - counted == set()
    wrong = [line for line, verdict in _git_option_cases(command, reads, counted)
             if gate.read_only_command(line) is not verdict]
    assert wrong == []


# The flags that `gh <group> <subcommand> --help` prints (gh 2.100.0) for
# each gh read, as (reads, counted): a short name before the comma, "=" for
# a flag that takes a value.
_GH_FLAGS = {
    "status": (
        "-e,--exclude= -o,--org=",
        "",
    ),
    "pr view": (
        "-c,--comments -q,--jq= --json= -t,--template=",
        "-w,--web",
    ),
    "pr list": (
        "--app= -a,--assignee= -A,--author= -B,--base= -d,--draft -H,--head= "
        "-q,--jq= --json= -l,--label= -L,--limit= -S,--search= -s,--state= "
        "-t,--template=",
        "-w,--web",
    ),
    "pr checks": (
        "--fail-fast -i,--interval= -q,--jq= --json= --required -t,--template=",
        "--watch -w,--web",
    ),
    "pr diff": (
        "--allow-escape-sequences --color= -e,--exclude= --name-only --patch",
        "-w,--web",
    ),
    "pr status": (
        "-c,--conflict-status -q,--jq= --json= -t,--template=",
        "",
    ),
    "issue view": (
        "-c,--comments -q,--jq= --json= -t,--template=",
        "-w,--web",
    ),
    "issue list": (
        "--app= -a,--assignee= -A,--author= -q,--jq= --json= -l,--label= "
        "-L,--limit= --mention= -m,--milestone= -S,--search= -s,--state= "
        "-t,--template= --type=",
        "-w,--web",
    ),
    "issue status": (
        "-q,--jq= --json= -t,--template=",
        "",
    ),
    "run view": (
        "-a,--attempt= --exit-status -j,--job= -q,--jq= --json= --log "
        "--log-failed -t,--template= -v,--verbose",
        "-w,--web",
    ),
    "run list": (
        "-a,--all -b,--branch= -c,--commit= --created= -e,--event= -q,--jq= "
        "--json= -L,--limit= -s,--status= -t,--template= -u,--user= "
        "-w,--workflow=",
        "",
    ),
    "release view": (
        "-q,--jq= --json= -t,--template=",
        "-w,--web",
    ),
    "release list": (
        "--exclude-drafts --exclude-pre-releases -q,--jq= --json= -L,--limit= "
        "-O,--order= -t,--template=",
        "",
    ),
    "repo view": (
        "-b,--branch= -q,--jq= --json= -t,--template=",
        "-w,--web",
    ),
    "repo list": (
        "--archived --fork -q,--jq= --json= -l,--language= -L,--limit= "
        "--no-archived --source -t,--template= --topic= --visibility=",
        "",
    ),
    "auth status": (
        "-a,--active -h,--hostname= --jq= --json= --no-refresh -t,--show-token --template=",
        "",
    ),
    "workflow view": (
        "-r,--ref= -y,--yaml",
        "-w,--web",
    ),
    "workflow list": (
        "-a,--all -q,--jq= --json= -L,--limit= -t,--template=",
        "",
    ),
    "label list": (
        "-q,--jq= --json= -L,--limit= --order= -S,--search= --sort= "
        "-t,--template=",
        "-w,--web",
    ),
    "search issues": (
        "--app= --archived --assignee= --author= --closed= --commenter= "
        "--comments= --created= --include-prs --interactions= --involves= "
        "-q,--jq= --json= --label= --language= -L,--limit= --locked --match= "
        "--mentions= --milestone= --no-assignee --no-label --no-milestone "
        "--no-project --order= --owner= --project= --reactions= -R,--repo= "
        "--search-type= --sort= --state= --team-mentions= -t,--template= "
        "--updated= --visibility=",
        "-w,--web",
    ),
    "search prs": (
        "--app= --archived --assignee= --author= -B,--base= --checks= "
        "--closed= --commenter= --comments= --created= --draft -H,--head= "
        "--interactions= --involves= -q,--jq= --json= --label= --language= "
        "-L,--limit= --locked --match= --mentions= --merged --merged-at= "
        "--milestone= --no-assignee --no-label --no-milestone --no-project "
        "--order= --owner= --project= --reactions= -R,--repo= --review= "
        "--review-requested= --reviewed-by= --sort= --state= --team-mentions= "
        "-t,--template= --updated= --visibility=",
        "-w,--web",
    ),
    "search repos": (
        "--archived --created= --followers= --forks= --good-first-issues= "
        "--help-wanted-issues= --include-forks= -q,--jq= --json= --language= "
        "--license= -L,--limit= --match= --number-topics= --order= --owner= "
        "--size= --sort= --stars= -t,--template= --topic= --updated= "
        "--visibility=",
        "-w,--web",
    ),
    "search code": (
        "--extension= --filename= -q,--jq= --json= --language= -L,--limit= "
        "--match= --owner= -R,--repo= --size= -t,--template=",
        "-w,--web",
    ),
    "search commits": (
        "--author= --author-date= --author-email= --author-name= --committer= "
        "--committer-date= --committer-email= --committer-name= --hash= "
        "-q,--jq= --json= -L,--limit= --merge --order= --owner= --parent= "
        "-R,--repo= --sort= -t,--template= --tree= --visibility=",
        "-w,--web",
    ),
    "gist view": (
        "--allow-escape-sequences -f,--filename= --files -r,--raw",
        "-w,--web",
    ),
    "gist list": (
        "--filter= --include-content -L,--limit= --public --secret",
        "",
    ),
    "cache list": (
        "-q,--jq= --json= -k,--key= -L,--limit= -O,--order= -r,--ref= "
        "-S,--sort= -t,--template=",
        "",
    ),
    "variable get": (
        "-e,--env= -q,--jq= --json= -o,--org= -t,--template=",
        "",
    ),
    "variable list": (
        "-e,--env= -q,--jq= --json= -o,--org= -t,--template=",
        "",
    ),
    "secret list": (
        "-a,--app= -e,--env= -q,--jq= --json= -o,--org= -t,--template= "
        "-u,--user",
        "",
    ),
    "ruleset view": (
        "-o,--org= -p,--parents",
        "-w,--web",
    ),
    "ruleset list": (
        "-L,--limit= -o,--org= -p,--parents",
        "-w,--web",
    ),
    "org list": (
        "-L,--limit=",
        "",
    ),
    "project view": (
        "--format= -q,--jq= --owner= -t,--template=",
        "-w,--web",
    ),
    "project list": (
        "--closed --format= -q,--jq= -L,--limit= --owner= -t,--template=",
        "-w,--web",
    ),
    "codespace view": (
        "-c,--codespace= -q,--jq= --json= -R,--repo= --repo-owner= "
        "-t,--template=",
        "",
    ),
    "codespace list": (
        "-q,--jq= --json= -L,--limit= -o,--org= -R,--repo= -t,--template= "
        "-u,--user=",
        "-w,--web",
    ),
    "extension list": (
        "",
        "",
    ),
}


def test_the_gh_flag_table_names_every_gh_read():
    import acceptance_stall_gate as gate

    assert set(_GH_FLAGS) == {"status"} | {
        f"{group} {verb}" for group, verbs in gate._GH_READS.items() for verb in verbs
    }


@pytest.mark.parametrize("read", sorted(_GH_FLAGS))
def test_each_flag_of_a_gh_read_has_the_verdict_its_table_gives(read):
    """Each flag, long and short, with its value, keeps a gh read free, and
    each counted flag is counted."""
    from acceptance_stall_gate import read_only_command

    reads, counted = _GH_FLAGS[read]
    cases = [(flag, True) for flag in reads.split()] + [(flag, False) for flag in counted.split()]
    wrong = []
    for flag, verdict in cases:
        names, value = flag.rstrip("="), " x" if flag.endswith("=") else ""
        for name in names.split(","):
            line = f"gh {read} {name}{value}"
            if read_only_command(line) is not verdict:
                wrong.append(line)
    assert read_only_command(f"gh {read}") is True
    assert wrong == []


# A pflag flag line: "  -x, --name" or "      --name", then a boolean's
# "[=true|false]" (pflag 1.1.0 and later) or a value word, then the usage. Any
# FLAGS line that starts with whitespace and "-" must read as one.
_GH_HELP_FLAG_START = re.compile(r"^\s+-")
_GH_HELP_FLAG = re.compile(
    r"^(?:  (-\w), |      )(--[\w-]+)(\[=true\|false\])?( [^\s\[]+)?(?:\[=\S*\])?(?:\s{2,}|$)"
)


def _gh_help_text_flags(text: str) -> set:
    """The flags in the FLAGS section of a `gh <read> --help` text, written
    as _GH_FLAGS writes them; inherited flags are left out. A flag line the
    pattern cannot read fails, so a new help shape cannot drop a flag."""
    flags, in_section = set(), False
    for line in text.splitlines():
        if not line[:1].isspace():
            in_section = line.strip() == "FLAGS"
            continue
        if not in_section or not _GH_HELP_FLAG_START.match(line):
            continue
        match = _GH_HELP_FLAG.match(line)
        assert match, f"unread gh help flag line: {line!r}"
        short, name, _boolean, value = match.groups()
        flags.add((f"{short}," if short else "") + name + ("=" if value else ""))
    return flags


def _gh_help_flags(gh: str, read: str) -> set:
    """The flags the installed `gh <read> --help` prints in its FLAGS section."""
    printed = subprocess.run([gh, *read.split(), "--help"], capture_output=True, text=True)
    return _gh_help_text_flags(printed.stdout)


@pytest.mark.parametrize(
    "boolean",
    ["", "[=true|false]"],
    ids=["pflag-1.0", "pflag-1.1"],
)
def test_the_gh_help_reader_reads_every_flag_line_shape(boolean):
    """Both pflag help shapes read the same flags: a boolean bare or with
    "[=true|false]", a value flag with its value word, a long-only flag, and
    a wrapped usage line that is not a flag."""
    text = (
        "FLAGS\n"
        f"  -c, --comments{boolean}          View comments\n"
        "  -q, --jq expression     Filter JSON output\n"
        "      --json fields       Output JSON\n"
        "                          with the specified fields\n"
        f"      --no-refresh{boolean}        Do not refresh\n"
        f"  -w, --web{boolean}               Open in the browser\n"
        "\n"
        "INHERITED FLAGS\n"
        "      --help              Show help for command\n"
    )
    assert _gh_help_text_flags(text) == {
        "-c,--comments",
        "-q,--jq=",
        "--json=",
        "--no-refresh",
        "-w,--web",
    }
    with pytest.raises(AssertionError, match="unread gh help flag line"):
        _gh_help_text_flags("FLAGS\n  -w, --web{true}  Open\n")


@pytest.mark.parametrize("line", ["   -w, --web   Open", "\t--web   Open", " --web   Open"])
def test_the_gh_help_reader_fails_on_a_flag_line_of_any_other_indent(line):
    with pytest.raises(AssertionError, match="unread gh help flag line"):
        _gh_help_text_flags(f"FLAGS\n{line}\n")


# The FLAGS section of `gh auth status --help` as gh 2.106.0 prints it.
_GH_2_106_AUTH_STATUS_HELP = (
    "FLAGS\n"
    "  -a, --active[=true|false]       Display the active account only\n"
    "  -h, --hostname string           Check only a specific hostname's auth status\n"
    "      --jq expression             Filter JSON output using a jq expression\n"
    "      --json fields               Output JSON with the specified fields\n"
    "      --no-refresh[=true|false]   Do not automatically refresh expired tokens\n"
    "  -t, --show-token[=true|false]   Display the auth token\n"
    "      --template string           Format JSON output using a Go template; "
    "see \"gh help formatting\"\n"
)


def test_the_auth_status_row_holds_every_flag_gh_2_106_prints():
    """Pinned on every installed gh: a row that loses --no-refresh fails here
    even where the installed gh is older than the flag."""
    reads, counted = _GH_FLAGS["auth status"]
    printed = _gh_help_text_flags(_GH_2_106_AUTH_STATUS_HELP)
    assert "--no-refresh" in printed
    assert printed - set(reads.split()) - set(counted.split()) == set()


@pytest.mark.parametrize("read", sorted(_GH_FLAGS))
def test_every_flag_the_installed_gh_prints_for_a_read_is_in_the_flag_table(read):
    """Each flag that the installed `gh <read> --help` prints is in the
    read's row of _GH_FLAGS, so a gh that adds a flag, or a row that loses
    one, fails here."""
    import shutil

    gh = shutil.which("gh")
    if gh is None:
        pytest.skip("gh is absent")
    reads, counted = _GH_FLAGS[read]
    assert _gh_help_flags(gh, "pr view") >= {"-w,--web", "--json="}
    assert _gh_help_flags(gh, read) - set(reads.split()) - set(counted.split()) == set()
