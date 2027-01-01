"""
Every specialist dispatch leaves one dispatch_site row, seen through the real
hook processes.

On a local team the spawn gate forces one order: the task's owner is written
first, the Agent call follows, and only then is the teammate in config.json.
The owner write can therefore not tell what kind of agent the owner is, and
the row for a first dispatch has to come from the spawn itself. Fixtures that
start with the member already in the config cannot see that, so this module
builds every state in the forced order, from files on disk.

Each hook runs as a child process, on a scratch config root, task store and
journal. WHICH hooks run for an event is read from hooks.json, so a hook that
handles an event it is not registered for does not help a cell here. Two cells
in TestTheSpawnIsWired separate the two causes: one reads the registration
only, one runs the gate directly and reads the handling only.

A cell that expects no row has a control in the same world: the same input
with the tested property put right, which must then leave a row.
"""

import ast
import contextlib
import fcntl
import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import pytest
from helpers import CHILD_PYTHON

from shared.variety_divergence import extract_final_dispatch_coverage

PLUGIN = Path(__file__).resolve().parent.parent
HOOKS = PLUGIN / "hooks"

SID = "aaaa1111-2222-4333-8444-555566667777"
OTHER_SID = "bbbb1111-2222-4333-8444-555566667777"
TEAM = "session-aaaa1111"
LEAD = "PACT:pact-orchestrator"
CODER = "backend-coder"
CODER_TYPE = "pact-backend-coder"
RULE = "variety_missing_on_recorded_dispatch"

# The hooks whose behaviour this module is about. hooks.json decides which of
# them an event reaches; the other registered hooks are not started.
UNDER_TEST = {"dispatch_gate", "handoff_ordering_gate", "roster_writer",
              "task_lifecycle_gate"}

SPELLINGS = pytest.mark.parametrize("ns", ["", "PACT:"], ids=["bare", "prefixed"])

NUMBERS = {"novelty": 2, "scope": 2, "uncertainty": 2, "risk": 2, "total": 8}
RATIONALES = {f"{k}_rationale": f"why {k}" for k in
              ("novelty", "scope", "uncertainty", "risk")}
STAMP = {**NUMBERS, **RATIONALES}


def registered(event, tool):
    """The hook scripts hooks.json registers for this event and tool."""
    config = json.loads((HOOKS / "hooks.json").read_text(encoding="utf-8"))
    names = []
    for group in config["hooks"].get(event, []):
        matcher = group.get("matcher")
        if matcher in (None, "", "*") or re.fullmatch(matcher, tool):
            names += [re.search(r"/hooks/(\w+)\.py", h["command"]).group(1)
                      for h in group["hooks"]]
    return names


class Ran(NamedTuple):
    hook: str
    code: int
    out: dict

    @property
    def denied(self):
        decision = self.out.get("hookSpecificOutput", {}).get("permissionDecision")
        return self.code == 2 or decision == "deny"

    @property
    def context(self):
        return self.out.get("hookSpecificOutput", {}).get("additionalContext", "")


def refused(runs):
    return [r.hook for r in runs if r.denied]


class World:
    """A config root, project and task store that a live session leaves on disk.

    cloud=True leaves out config.json and sets the variable that marks a cloud
    session. store names the task directory when it differs from the team
    directory."""

    def __init__(self, root, *, cloud=False, store=TEAM):
        self.root, self.cloud = root, cloud
        self.project = root / "proj"
        self.config = root / "config"
        self.session = self.config / "pact-sessions" / "proj" / SID
        self.team = self.config / "teams" / TEAM
        self.store = self.config / "tasks" / store
        for path in (self.project, self.session, self.team, self.store):
            path.mkdir(parents=True)
        # Only a lead's session has this file. A teammate in its own process does
        # not, so OTHER_SID gets none.
        (self.session / "pact-session-context.json").write_text(json.dumps({
            "team_name": TEAM, "session_id": SID, "project_dir": str(self.project),
            "plugin_root": str(PLUGIN), "started_at": "2026-12-29T00:00:00Z",
        }), encoding="utf-8")
        self.members = [("team-lead", "team-lead")]
        self.save_members()
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("CLAUDE_", "PACT_", "PYTEST_"))}
        self.env.update(HOME=str(root), CLAUDE_CONFIG_DIR=str(self.config),
                        CLAUDE_PROJECT_DIR=str(self.project),
                        CLAUDE_PLUGIN_ROOT=str(PLUGIN))
        if cloud:
            self.env["CLAUDE_CODE_REMOTE"] = "true"
        self.calls = 0

    # --- disk state ---

    def save_members(self):
        if not self.cloud:
            (self.team / "config.json").write_text(json.dumps({
                "name": TEAM, "leadSessionId": SID,
                "members": [{"name": n, "agentType": t} for n, t in self.members],
            }), encoding="utf-8")

    def join(self, name, agent_type):
        self.members.append((name, agent_type))
        self.save_members()

    def leave(self, name):
        self.members = [m for m in self.members if m[0] != name]
        self.save_members()

    def task(self, task_id, *, owner="", subject="implement the parser",
             status="pending", metadata=None):
        self._save({"id": task_id, "subject": subject, "status": status,
                    "owner": owner, "blocks": [], "blockedBy": [],
                    "metadata": metadata or {}})

    def _save(self, record):
        (self.store / f"{record['id']}.json").write_text(
            json.dumps(record), encoding="utf-8")

    # --- events ---

    def run(self, hook, event, tool, tool_input, response=None, **frame):
        """Run one hook script. A frame value of None removes that field."""
        self.calls += 1
        data = {"hook_event_name": event, "tool_name": tool,
                "tool_input": tool_input, "session_id": SID, "agent_type": LEAD,
                "cwd": str(self.project),
                "tool_use_id": f"toolu_01Synthetic{self.calls:04d}", **frame}
        if response is not None:
            data["tool_response"] = response
        data = {k: v for k, v in data.items() if v is not None}
        proc = subprocess.run(
            [CHILD_PYTHON, str(HOOKS / f"{hook}.py")], input=json.dumps(data),
            capture_output=True, text=True, env=self.env, cwd=str(self.project),
            timeout=60)
        assert proc.returncode in (0, 2), (hook, proc.returncode, proc.stderr[-2000:])
        out = json.loads(proc.stdout) if proc.stdout.strip() else {}
        return Ran(hook, proc.returncode, out)

    def fire(self, event, tool, tool_input, response=None, **frame):
        return [self.run(hook, event, tool, tool_input, response, **frame)
                for hook in registered(event, tool) if hook in UNDER_TEST]

    def create(self, task_id, *, subject="implement the parser", metadata=None):
        """TaskCreate as the lead issues it: no owner yet."""
        self.task(task_id, subject=subject, metadata=metadata)
        return self.fire("PostToolUse", "TaskCreate",
                         {"subject": subject, "description": "d",
                          "metadata": metadata or {}},
                         {"task": {"id": task_id, "subject": subject}})

    def update(self, task_id, frame=None, **change):
        """TaskUpdate: the pre hooks, the write unless refused, the post hooks."""
        frame = frame or {}
        tool_input = {"taskId": task_id, **change}
        runs = self.fire("PreToolUse", "TaskUpdate", tool_input, **frame)
        if refused(runs):
            return runs
        record = json.loads((self.store / f"{task_id}.json").read_text("utf-8"))
        record["metadata"].update(change.get("metadata", {}))
        record["blockedBy"] += change.get("addBlockedBy", [])
        record["blocks"] += change.get("addBlocks", [])
        record.update({k: change[k] for k in ("owner", "status") if k in change})
        self._save(record)
        return runs + self.fire("PostToolUse", "TaskUpdate", tool_input,
                                {"success": True, "taskId": task_id}, **frame)

    def spawn(self, name=CODER, agent_type=CODER_TYPE, *, joins="before", **kw):
        """Agent: the pre hooks, the new member unless refused, the post hooks.
        joins="after" adds the member only once the post hooks are done."""
        call = {"tool_use_id": f"toolu_01Spawn{self.calls:04d}"}  # one id for the whole call
        runs = self.fire("PreToolUse", "Agent", spawn_input(name, agent_type), **call)
        if refused(runs):
            return runs
        if joins == "before":
            self.join(name, agent_type)
        kw["frame"] = {**call, **(kw.get("frame") or {})}
        runs += self.spawned(name, agent_type, **kw)
        if joins == "after":
            self.join(name, agent_type)
        return runs

    def spawned(self, name=CODER, agent_type=CODER_TYPE, response="default", *,
                frame=None):
        """Only the event after a successful Agent call. agent_type is the
        spawned type; the caller's own type goes in frame."""
        if response == "default":
            response = (cloud_response(agent_type, f"a{self.calls:016x}") if self.cloud
                        else local_response(name, agent_type))
        return self.fire("PostToolUse", "Agent", spawn_input(name, agent_type),
                         response, **(frame or {}))

    # --- what the journal holds ---

    @property
    def journal(self):
        return self.session / "session-journal.jsonl"

    def rows(self, kind):
        """Rows of one type from every journal under the config root, so that a
        row written for the wrong session is seen too."""
        return [row for path in self.config.rglob("session-journal.jsonl")
                if path.is_file()
                for row in map(json.loads, path.read_text("utf-8").splitlines())
                if row["type"] == kind]

    @property
    def sites(self):
        return [(row["task_id"], row.get("variety")) for row in self.rows("dispatch_site")]

    @property
    def recorded(self):
        return [task_id for task_id, _ in self.sites]

    @property
    def advice(self):
        return [text for row in self.rows("lifecycle_decision")
                for rule, text in zip(row["rules"], row["advisories"], strict=True)
                if rule == RULE]


def spawn_input(name, agent_type):
    """The Agent call's own fields. None leaves a field out."""
    fields = {"description": "Spawn specialist", "prompt": "Check TaskList.",
              "name": name, "subagent_type": agent_type}
    return {k: v for k, v in fields.items() if v is not None}


def local_response(name, agent_type):
    """The keys a stored local spawn result carries."""
    return {"status": "teammate_spawned", "agentId": f"a{name}-0123456789abcdef",
            "agent_id": f"a{name}-0123456789abcdef", "teammate_id": f"{name}@{TEAM}",
            "name": name, "agent_type": agent_type, "team_name": TEAM,
            "tmux_pane_id": "in-process", "is_splitpane": False}


def cloud_response(agent_type, agent_id):
    """A foreground cloud spawn: the event comes at the first hand-back."""
    return {"status": "completed", "agentId": agent_id,
            "agentType": agent_type, "content": [], "totalDurationMs": 1}


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


@pytest.fixture
def owned(world):
    """One stamped work task owned by a specialist that is not spawned yet."""
    world.task("4", owner=CODER, metadata={"variety": STAMP})
    return world


class TestTheSpawnIsWired:
    def test_hooks_json_sends_the_spawn_to_the_gate(self):
        """Registration alone."""
        assert "task_lifecycle_gate" in registered("PostToolUse", "Agent")

    def test_the_gate_records_a_spawn_it_is_handed(self, owned):
        """Handling alone: the script is run directly."""
        owned.run("task_lifecycle_gate", "PostToolUse", "Agent",
                  spawn_input(CODER, CODER_TYPE), local_response(CODER, CODER_TYPE))
        assert owned.sites == [("4", NUMBERS)]


class TestDocumentedOrder:
    @SPELLINGS
    def test_first_dispatch_and_follow_up_each_leave_one_row(self, world, ns):
        runs = world.create("3", subject=f"{CODER}: TEACHBACK for the parser")
        runs += world.create("4", metadata={"variety": STAMP})
        runs += world.update("3", owner=CODER, addBlocks=["4"])
        runs += world.update("4", owner=CODER, addBlockedBy=["3"])
        assert world.sites == [], "the owner is not a member yet"

        runs += world.spawn(CODER, ns + CODER_TYPE)
        assert world.sites == [("4", NUMBERS)]

        me = {"agent_type": CODER}
        runs += world.update("3", me, status="in_progress")
        runs += world.update("3", status="completed")
        runs += world.update("4", me, status="in_progress")
        runs += world.create("5", metadata={"variety": STAMP})
        runs += world.update("5", owner=CODER)
        assert world.sites == [("4", NUMBERS), ("5", NUMBERS)]
        assert refused(runs) == []
        assert world.advice == []

    @SPELLINGS
    def test_the_secretary_leaves_no_row(self, world, ns):
        world.task("4", owner="secretary")
        world.spawn("secretary", f"{ns}pact-secretary")
        world.task("5")
        world.update("5", owner="secretary")
        assert world.sites == []
        world.task("6", owner=CODER)
        world.spawn()
        assert world.recorded == ["6"]

    def test_the_record_does_not_need_the_member_in_the_config(self, owned):
        owned.spawn(joins="after")
        assert owned.recorded == ["4"]

    def test_a_refused_spawn_leaves_no_row(self, world):
        """The gate refuses a name that owns no task; the platform then sends
        no event after the call."""
        assert refused(world.spawn()) == ["dispatch_gate"]
        assert world.sites == []
        world.task("4", owner=CODER)
        assert refused(world.spawn()) == []
        assert world.recorded == ["4"]


class TestFrames:
    """Who issued the Agent call. Only a lead's spawn is a dispatch.

    The two rows with another session_id are held twice: such a session has no
    context file, so it finds no task store either. They state the outcome and
    stay green when the frame rule alone is broken."""

    @pytest.mark.parametrize("frame", [
        pytest.param({}, id="lead"),
        pytest.param({"agent_type": "pact-orchestrator"}, id="lead-bare-spelling"),
        pytest.param({"agent_id": "a0123456789abcdef"}, id="lead-with-agent-id"),
        pytest.param({"agent_type": None}, id="lead-without-agent-flag"),
    ])
    def test_recorded(self, owned, frame):
        owned.spawned(frame=frame)
        assert owned.recorded == ["4"]

    @pytest.mark.parametrize("frame", [
        pytest.param({"agent_type": "test-engineer"}, id="in-process-teammate"),
        pytest.param({"agent_type": "test-engineer",
                      "agent_id": "atest-engineer-0123456789abcdef"},
                     id="in-process-teammate-with-agent-id"),
        pytest.param({"agent_type": "general-purpose",
                      "agent_id": "a0123456789abcdef"}, id="subagent"),
        pytest.param({"agent_type": "PACT:pact-test-engineer",
                      "session_id": OTHER_SID}, id="tmux-teammate"),
        pytest.param({"agent_type": None, "session_id": OTHER_SID},
                     id="session-outside-the-team"),
        pytest.param({"agent_type": "some-other-agent"}, id="lead-as-another-agent"),
    ])
    def test_not_recorded(self, owned, frame):
        owned.join("test-engineer", "PACT:pact-test-engineer")
        owned.spawned(frame=frame)
        assert owned.sites == []
        owned.spawned()
        assert owned.recorded == ["4"]


class TestFilters:
    """What a lead's spawn does not record, each beside a recorded control."""

    @pytest.mark.parametrize("other", [
        pytest.param({"subject": f"{CODER}: TEACHBACK for the parser"}, id="teachback"),
        pytest.param({"status": "completed"}, id="completed"),
        pytest.param({"status": "deleted"}, id="deleted"),
        pytest.param({"owner": "test-engineer"}, id="another-owner"),
        pytest.param({"owner": "Backend-Coder"}, id="owner-in-other-case"),
        pytest.param({"owner": ""}, id="no-owner"),
    ])
    def test_task_not_recorded(self, owned, other):
        owned.task("5", **{"owner": CODER, **other})
        owned.spawned()
        assert owned.recorded == ["4"]

    def test_every_live_work_task_of_the_name_is_recorded(self, owned):
        owned.task("5", owner=CODER, status="in_progress")
        owned.spawned()
        assert sorted(owned.recorded) == ["4", "5"]

    @pytest.mark.parametrize("agent_type", [
        "general-purpose", "fork", "pact-secretary", "PACT:pact-secretary",
        "pact-orchestrator", "PACT:pact-orchestrator", "pact-no-such-agent",
        "other:pact-backend-coder", "PACT:PACT:pact-backend-coder", "", None, 7,
    ])
    def test_type_not_recorded(self, owned, agent_type):
        owned.spawned(CODER, agent_type, local_response(CODER, CODER_TYPE))
        assert owned.sites == []
        owned.spawned()
        assert owned.recorded == ["4"]

    @pytest.mark.parametrize("name", [None, "", 7])
    def test_name_not_recorded(self, owned, name):
        owned.task("5", owner="")
        owned.spawned(name, CODER_TYPE, local_response(CODER, CODER_TYPE))
        assert owned.sites == []
        owned.spawned()
        assert owned.recorded == ["4"]

    @pytest.mark.parametrize("agent_type", ["general-purpose", CODER_TYPE])
    def test_an_unnamed_subagent_writes_no_journal_row_at_all(self, owned, agent_type):
        owned.spawned(None, agent_type, {"status": "async_launched", "agentId": "a1"})
        assert not owned.journal.exists() or owned.journal.read_text("utf-8") == ""
        owned.spawned()
        assert owned.recorded == ["4"]

    def test_a_response_that_is_an_error_text_is_not_recorded(self, owned):
        owned.spawned(response="Error: the agent could not be started")
        assert owned.sites == []
        owned.spawned()
        assert owned.recorded == ["4"]

    @pytest.mark.parametrize("response", [
        pytest.param(None, id="missing"),
        pytest.param({}, id="empty-object"),
        pytest.param({"status": "teammate_spawned"}, id="no-agent-id"),
        pytest.param({"status": "async_launched", "agentId": "a1"}, id="background"),
        pytest.param({"status": "completed", "agentId": "a1"}, id="handed-back"),
        pytest.param({"status": "a-status-of-the-future"}, id="unknown-status"),
    ])
    def test_any_other_response_is_recorded(self, owned, response):
        owned.spawned(response=response)
        assert owned.recorded == ["4"]


class TestOneRowPerTask:
    """Two record points, one marker: orders in which both could fire."""

    @SPELLINGS
    def test_respawn_adds_nothing(self, owned, ns):
        owned.spawn(CODER, ns + CODER_TYPE)
        assert owned.recorded == ["4"]
        owned.leave(CODER)
        owned.spawn(CODER, ns + CODER_TYPE)
        assert owned.recorded == ["4"]

    def test_respawn_records_a_task_handed_over_while_the_name_was_gone(self, owned):
        owned.spawn()
        owned.leave(CODER)
        owned.task("5", metadata={"variety": STAMP})
        owned.update("5", owner=CODER)
        assert owned.recorded == ["4"]
        owned.spawn()
        assert owned.recorded == ["4", "5"]

    @SPELLINGS
    def test_later_owner_writes_add_nothing(self, owned, ns):
        """The lead repeats the owner, then the teammate claims the task and
        names itself."""
        owned.spawn(CODER, ns + CODER_TYPE)
        assert owned.recorded == ["4"]
        owned.update("4", owner=CODER)
        owned.update("4", {"agent_type": CODER}, status="in_progress", owner=CODER)
        assert owned.recorded == ["4"]

    @SPELLINGS
    def test_spawn_event_after_the_owner_write_was_recorded(self, world, ns):
        """Owner write and spawn in one message: the member is there when the
        owner write's hook runs, and the spawn's hook runs last."""
        world.join(CODER, ns + CODER_TYPE)
        world.task("4", metadata={"variety": STAMP})
        world.update("4", owner=CODER)
        assert world.recorded == ["4"]
        world.spawned(CODER, ns + CODER_TYPE)
        assert world.recorded == ["4"]

    def test_owner_changed_after_the_record_keeps_the_one_row(self, owned):
        owned.join("test-engineer", "pact-test-engineer")
        owned.spawn()
        assert owned.sites == [("4", NUMBERS)]
        owned.update("4", owner="test-engineer",
                     metadata={"variety": {**STAMP, "risk": 4, "total": 10}})
        assert owned.sites == [("4", NUMBERS)]

    def test_owner_changed_to_a_member_before_any_record(self, owned):
        owned.join("test-engineer", "pact-test-engineer")
        owned.update("4", owner="test-engineer")
        assert owned.recorded == ["4"]
        owned.task("5", owner=CODER)
        owned.spawn()
        assert owned.recorded == ["4", "5"]

    def test_owner_changed_to_an_unspawned_name_before_any_record(self, owned):
        owned.update("4", owner="test-engineer")
        owned.spawned()
        assert owned.sites == [], "the task no longer belongs to this name"
        owned.spawn("test-engineer", "pact-test-engineer")
        assert owned.recorded == ["4"]

    def test_a_failed_journal_write_gives_the_marker_back(self, owned):
        owned.journal.mkdir()
        owned.spawned()
        owned.journal.rmdir()
        assert owned.sites == []
        owned.spawned()
        assert owned.recorded == ["4"]

    def test_a_task_id_used_again_is_not_recorded_again(self, owned):
        """A known limit of the task-scoped marker, for both record points."""
        owned.spawn()
        assert owned.recorded == ["4"]
        (owned.store / "4.json").unlink()
        owned.task("4", subject="a later task")
        owned.update("4", owner=CODER)
        owned.spawned()
        assert owned.recorded == ["4"]


def advice_text(problem, *, tasks=("4",), owner=CODER, subject="implement the parser"):
    return listed_text(
        f"{', '.join(f'Task {t} ({subject!r})' for t in tasks)}: {problem}", owner)


def listed_text(listed, owner=CODER):
    return (
        f"PACT task_lifecycle_gate: dispatched to {owner!r} without a valid variety "
        f"stamp. {listed}. Write the whole metadata.variety block of each in one "
        "TaskUpdate: novelty, scope, uncertainty and risk (1-4), a rationale for "
        "each, and total (4-16). The dispatch is recorded and nothing is blocked. A "
        "stamp written now still counts.")


NO_STAMP = "it carries no metadata.variety stamp"
SCORE_ONLY = ("its total is only in metadata.variety_score, which the wiring gate "
              "accepts and the dispatch record does not read")


class TestMissingStampAdvice:
    @SPELLINGS
    def test_unstamped_first_dispatch_is_told_once(self, world, ns):
        world.task("3", owner=CODER, subject=f"{CODER}: TEACHBACK for the parser")
        world.task("4")
        runs = world.update("4", owner=CODER, addBlockedBy=["3"])
        spawn = world.spawn(CODER, ns + CODER_TYPE)
        assert refused(runs + spawn) == []
        assert world.sites == [("4", None)]
        assert world.advice == [advice_text(NO_STAMP)]
        assert [r.hook for r in spawn if advice_text(NO_STAMP) in r.context] == [
            "task_lifecycle_gate"], "the lead has to receive it"
        assert {r.code for r in spawn} == {0}
        world.spawned(CODER, ns + CODER_TYPE)
        assert len(world.advice) == 1

    @SPELLINGS
    def test_unstamped_follow_up_is_told_once_and_never_refused(self, world, ns):
        world.join(CODER, ns + CODER_TYPE)
        world.task("4")
        runs = world.update("4", owner=CODER)
        runs += world.update("4", owner=CODER)
        assert refused(runs) == []
        assert world.sites == [("4", None)]
        assert world.advice == [advice_text(NO_STAMP)]

    @SPELLINGS
    def test_stamped_dispatches_are_not_told(self, owned, ns):
        owned.spawn(CODER, ns + CODER_TYPE)
        owned.task("5", metadata={"variety": STAMP})
        owned.update("5", owner=CODER)
        assert owned.sites == [("4", NUMBERS), ("5", NUMBERS)]
        assert owned.advice == []

    def test_a_stamp_sent_with_the_owner_counts(self, world):
        world.join(CODER, CODER_TYPE)
        world.task("4")
        world.update("4", owner=CODER, metadata={"variety": STAMP})
        assert world.sites == [("4", NUMBERS)]
        assert world.advice == []

    def test_a_stamp_with_no_total_is_named_as_such(self, world):
        world.task("4", owner=CODER, metadata={"variety": RATIONALES})
        world.spawned()
        assert world.recorded == ["4"]
        assert world.advice == [
            advice_text("its metadata.variety stamp resolves to no total")]

    def test_an_invalid_stamp_carries_the_reason(self, world):
        world.task("4", owner=CODER, metadata={
            "variety": {k: v for k, v in STAMP.items() if k != "risk_rationale"}})
        world.spawned()
        assert world.sites == [("4", NUMBERS)]
        assert world.advice == [advice_text(
            "its metadata.variety stamp is not valid: missing required "
            "per-dimension rationales: risk_rationale")]

    def test_one_message_names_every_unstamped_task(self, world):
        world.task("4", owner=CODER)
        world.task("5", owner=CODER)
        world.task("6", owner=CODER, metadata={"variety": RATIONALES})
        world.spawned()
        [text] = world.advice
        assert f": {NO_STAMP}" in text
        assert "Task 6 ('implement the parser'): its metadata.variety stamp resolves to no total" in text
        assert {"Task 4 ", "Task 5 ", "Task 6 "} <= set(re.findall(r"Task \d ", text))
        assert text.count(NO_STAMP) == 1

    def test_the_message_is_bounded(self, world):
        for i in range(25):
            world.task(str(i + 1), owner=CODER, subject="s" * 400)
        world.spawned()
        [text] = world.advice
        assert len(world.recorded) == 25
        assert text.count("Task ") == 20 and "; and 5 more." in text
        assert "s" * 60 + "..." in text and "s" * 61 not in text
        assert len(text) < 2500

    @pytest.mark.parametrize("metadata, problem", [
        pytest.param({"variety": "8"}, "its metadata.variety is not an object", id="text"),
        pytest.param({"variety": []}, "its metadata.variety is not an object", id="list"),
        pytest.param({"variety_score": 8}, SCORE_ONLY, id="variety-score-only"),
        pytest.param({"variety": RATIONALES, "variety_score": 8}, SCORE_ONLY,
                     id="rationales-and-variety-score"),
        pytest.param({"variety_score": 99}, NO_STAMP, id="invalid-variety-score"),
    ])
    def test_a_stamp_in_the_wrong_shape_is_named_as_such(self, world, metadata, problem):
        world.task("4", owner=CODER, metadata=metadata)
        world.spawned()
        assert world.sites == [("4", None)]
        assert world.advice == [advice_text(problem)]

    def test_a_subject_that_is_no_text_does_not_lose_the_message(self, world):
        world.task("4", owner=CODER, subject=5)
        world.task("5", owner=CODER)
        world.spawned()
        [text] = world.advice
        assert "Task 4 ('5')" in text and "Task 5 ('implement the parser')" in text

    def test_a_teammates_own_write_records_without_advice(self, world):
        """Advice is for the lead. The marker is spent, so none follows."""
        world.join(CODER, CODER_TYPE)
        world.task("4", owner=CODER)
        world.update("4", {"agent_type": CODER}, status="in_progress", owner=CODER)
        assert world.recorded == ["4"]
        world.update("4", owner=CODER)
        world.spawned()
        assert world.recorded == ["4"]
        assert world.advice == []
        world.task("5")
        world.update("5", owner=CODER)
        assert world.advice == [advice_text(NO_STAMP, tasks=["5"])]

    def test_a_stamp_written_after_the_advice_reaches_the_journal(self, world):
        world.task("4", owner=CODER)
        world.spawn()
        assert len(world.advice) == 1
        world.update("4", metadata={"variety": STAMP})
        snapshots = [row for row in world.rows("task_metadata_snapshot")
                     if row["task_id"] == "4"]
        assert snapshots[-1]["metadata"]["variety"]["total"] == 8


class TestTheMessageFollowsTheMode:
    """PACT_DISPATCH_VARIETY_MODE is read by the wiring gate; the message for a
    recorded dispatch follows it."""

    @pytest.fixture(params=[None, "deny", "warn", "shadow", "no-such-mode"])
    def moded(self, request, world):
        if request.param:
            world.env["PACT_DISPATCH_VARIETY_MODE"] = request.param
        world.mode = request.param
        return world

    def test_a_first_dispatch(self, moded):
        moded.task("3", owner=CODER, subject=f"{CODER}: TEACHBACK for the parser")
        moded.task("4")
        runs = moded.update("4", owner=CODER, addBlockedBy=["3"])
        assert "dispatch-variety" not in "".join(r.context for r in runs)
        moded.spawn()
        assert moded.sites == [("4", None)]
        assert moded.advice == ([] if moded.mode == "shadow" else [advice_text(NO_STAMP)])

    def test_a_wiring_write_to_a_member(self, moded):
        """The gate refuses it, reports it, or stays silent. A write it reports is
        told a second time: the recorder cannot know what the gate saw."""
        moded.join(CODER, CODER_TYPE)
        moded.task("4")
        runs = moded.update("4", owner=CODER, addBlockedBy=["3"])
        denies = moded.mode in (None, "deny")
        assert bool(refused(runs)) is denies
        told = [r.hook for r in runs if "variety" in r.context]
        warns = moded.mode in ("warn", "no-such-mode")
        assert told == (["handoff_ordering_gate", "task_lifecycle_gate"] if warns else [])
        assert moded.sites == ([] if denies else [("4", None)])
        assert moded.advice == ([advice_text(NO_STAMP)] if warns else [])

    def test_a_member_who_joins_between_the_two_hooks(self, world):
        """Owner write and spawn in one message: the gate did not know the owner."""
        world.env["PACT_DISPATCH_VARIETY_MODE"] = "warn"
        write = {"taskId": "4", "owner": CODER, "addBlockedBy": ["3"]}
        world.task("4", owner=CODER)
        runs = world.fire("PreToolUse", "TaskUpdate", write)
        assert "variety" not in "".join(r.context for r in runs)
        world.join(CODER, CODER_TYPE)
        world.fire("PostToolUse", "TaskUpdate", write, {"success": True, "taskId": "4"})
        assert world.advice == [advice_text(NO_STAMP)]

    @pytest.mark.parametrize("change, metadata, problem", [
        pytest.param({}, {}, NO_STAMP, id="owner-only"),
        pytest.param({"addBlockedBy": ["3"]}, {"variety": NUMBERS},
                     "its metadata.variety stamp is not valid: missing required "
                     "per-dimension rationales: " + ", ".join(RATIONALES),
                     id="wiring-with-a-total-but-no-rationales"),
    ])
    def test_a_write_the_gate_does_not_report(self, moded, change, metadata, problem):
        moded.join(CODER, CODER_TYPE)
        moded.task("4", metadata=metadata)
        assert refused(moded.update("4", owner=CODER, **change)) == []
        assert moded.recorded == ["4"]
        assert moded.advice == ([] if moded.mode == "shadow" else [advice_text(problem)])


class TestSignalTasks:
    """The wiring gate exempts a blocker and an algedonic task, so the record
    leaves them out too, at both witnesses and at the claim."""

    @pytest.mark.parametrize("signal", [
        pytest.param({"completion_type": "signal", "type": "blocker"}, id="blocker"),
        pytest.param({"completion_type": "signal", "type": "algedonic"}, id="algedonic"),
        pytest.param({"type": "blocker"}, id="blocker-type-only"),
        pytest.param({"type": "algedonic", "level": "ALERT", "category": "QUALITY"},
                     id="algedonic-type-only"),
    ])
    def test_not_recorded_and_not_told(self, world, signal):
        world.task("4", owner=CODER, metadata=signal)
        world.spawn()
        world.task("5", metadata=signal)
        assert refused(world.update("5", owner=CODER, addBlockedBy=["3"])) == []
        world.update("5", {"agent_type": CODER}, status="in_progress")
        assert world.sites == [] and world.advice == []
        world.task("6", metadata={"completion_type": "signal"})
        world.update("6", owner=CODER)
        assert world.recorded == ["6"]


class TestTheClaimRecordsAMissedDispatch:
    ME = {"agent_type": CODER}

    @pytest.fixture
    def missed(self, owned):
        """The spawn found no owned task: the owner landed after its hook."""
        owned.join(CODER, CODER_TYPE)
        assert owned.sites == []
        return owned

    def test_a_claim_records_once(self, missed):
        missed.update("4", self.ME, status="in_progress")
        assert missed.sites == [("4", NUMBERS)]
        missed.update("4", self.ME, status="in_progress")
        missed.update("4", owner=CODER)
        missed.spawned()
        assert missed.recorded == ["4"]

    def test_a_failed_append_at_the_spawn_is_made_up_for(self, owned):
        owned.journal.mkdir()
        owned.spawn()
        owned.journal.rmdir()
        assert owned.sites == []
        owned.update("4", self.ME, status="in_progress")
        assert owned.sites == [("4", NUMBERS)]

    def test_only_the_lead_is_told(self, missed):
        for task_id in "56":
            missed.task(task_id, owner=CODER)
        missed.update("5", self.ME, status="in_progress")
        assert missed.recorded == ["5"] and missed.advice == []
        missed.update("6", status="in_progress")
        assert missed.advice == [advice_text(NO_STAMP, tasks=["6"])]

    @pytest.mark.parametrize("task, change, frame", [
        pytest.param({"subject": f"{CODER}: TEACHBACK for x"}, {"status": "in_progress"},
                     ME, id="teachback"),
        pytest.param({"owner": "team-lead"}, {"status": "in_progress"}, {}, id="lead-owned"),
        pytest.param({"owner": ""}, {"status": "in_progress"}, ME, id="no-owner"),
        pytest.param({}, {"status": "pending"}, ME, id="another-status"),
        pytest.param({}, {"metadata": {"progress": "x"}}, ME, id="no-status"),
        pytest.param({}, {"status": "in_progress", "owner": ""}, ME, id="owner-cleared"),
        pytest.param({}, {"status": "in_progress"}, {**ME, "session_id": OTHER_SID},
                     id="teammate-in-its-own-process"),
    ])
    def test_not_recorded(self, missed, task, change, frame):
        missed.task("5", **{"owner": CODER, **task})
        missed.update("5", frame, **change)
        assert missed.sites == []
        missed.update("4", self.ME, status="in_progress")
        assert missed.recorded == ["4"]


class TestATaskThatIsNotInTheStore:
    WRITES = [{"taskId": "4", "owner": CODER}, {"taskId": "4", "status": "in_progress"},
              {"taskId": "4", "owner": CODER, "status": "in_progress"}]

    @pytest.fixture
    def written(self, world):
        world.join(CODER, CODER_TYPE)
        for write in self.WRITES:
            world.fire("PostToolUse", "TaskUpdate", write)
        return world

    def test_a_write_for_it_is_no_dispatch(self, written):
        assert written.sites == []
        assert written.advice == []

    def test_a_real_task_that_gets_the_id_later_is_recorded(self, written):
        written.create("4", metadata={"variety": STAMP})
        written.update("4", owner=CODER)
        assert written.sites == [("4", NUMBERS)]


class TestTheResponseToTheWrite:
    @pytest.fixture(params=[{"owner": CODER}, {"status": "in_progress"}],
                    ids=["owner-write", "claim"])
    def answered(self, request, world):
        """The post event of a write for an unstamped task, with a given response."""
        world.join(CODER, CODER_TYPE)
        world.task("4", owner=CODER)

        def write(response):
            world.fire("PostToolUse", "TaskUpdate", {"taskId": "4", **request.param}, response)
            return world.recorded, len(world.advice)
        return write

    @pytest.mark.parametrize("failure", [
        pytest.param({"success": False, "taskId": "4", "error": "x"}, id="success-false"),
        pytest.param("Error: the task could not be updated", id="error-text"),
    ])
    def test_a_failed_write_is_no_dispatch(self, answered, failure):
        assert answered(failure) == ([], 0)
        assert answered({"success": True, "taskId": "4"}) == (["4"], 1)

    @pytest.mark.parametrize("response", [
        pytest.param({"success": True, "taskId": "4", "updatedFields": ["owner"]}, id="normal"),
        pytest.param(None, id="missing"),
        pytest.param({}, id="empty-object"),
        pytest.param({"status": "of-the-future"}, id="unknown"),
    ])
    def test_any_other_response_is_recorded(self, answered, response):
        assert answered(response) == (["4"], 1)


class TestAKilledRecorder:
    """The recorder holds a lock on its marker until its row is written. A killed
    one leaves the marker pending and not locked."""

    def path(self, world):
        return world.team / ".dispatch_site_emitted" / "4-dispatch_site"

    def marker(self, world, mark):
        path = self.path(world)
        path.parent.mkdir(exist_ok=True)
        path.write_text(mark)
        return path

    @contextlib.contextmanager
    def recorder_at_the_journal(self, world):
        """A real spawn hook that has claimed and now waits for the journal's
        lock. Its marker looks a day old, so no time limit can protect it."""
        world.journal.touch()
        data = {"hook_event_name": "PostToolUse", "tool_name": "Agent",
                "tool_input": spawn_input(CODER, CODER_TYPE), "session_id": SID,
                "agent_type": LEAD, "tool_response": local_response(CODER, CODER_TYPE)}
        with world.journal.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            hook = subprocess.Popen(
                [CHILD_PYTHON, str(HOOKS / "task_lifecycle_gate.py")],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                text=True, env=world.env, cwd=str(world.project))
            try:
                hook.stdin.write(json.dumps(data))
                hook.stdin.close()
                path, deadline = self.path(world), time.time() + 30
                while not (path.exists() and path.read_text()) and time.time() < deadline:
                    time.sleep(0.02)
                assert path.read_text() == "pending" and hook.poll() is None
                os.utime(path, (time.time() - 86400,) * 2)
                yield hook
            finally:
                fcntl.flock(held, fcntl.LOCK_UN)
                hook.wait(30)

    def test_a_claim_right_after_a_real_kill_records_it(self, owned):
        owned.join(CODER, CODER_TYPE)
        with self.recorder_at_the_journal(owned) as hook:
            hook.kill()
            hook.wait()
            os.utime(self.path(owned))
        assert owned.sites == []
        owned.update("4", {"agent_type": CODER}, status="in_progress")
        assert owned.sites == [("4", NUMBERS)]
        assert self.path(owned).read_text() == "done"

    def test_a_live_recorder_keeps_its_claim_however_long_it_waits(self, owned):
        with self.recorder_at_the_journal(owned):
            owned.spawned()
        assert owned.sites == [("4", NUMBERS)]
        assert self.path(owned).read_text() == "done"

    @pytest.mark.parametrize("mark", [
        pytest.param("done", id="done"),
        pytest.param("", id="from-an-older-version-or-without-a-lock"),
    ])
    def test_any_other_marker_stays_claimed(self, owned, mark):
        path = self.marker(owned, mark)
        owned.spawned()
        assert owned.sites == []
        path.write_text("pending")
        owned.spawned()
        assert owned.sites == [("4", NUMBERS)]

    def test_a_named_pipe_does_not_hold_the_hook(self, owned):
        path = self.marker(owned, "")
        path.unlink()
        os.mkfifo(path)
        owned.spawned()
        assert owned.sites == []

    def test_a_pending_marker_with_its_row_stays_claimed(self, owned):
        owned.spawned()
        self.marker(owned, "pending")
        owned.spawned()
        assert owned.recorded == ["4"]
        # A row from before the team field is this claim's row too.
        [row] = map(json.loads, owned.journal.read_text("utf-8").splitlines())
        assert row.pop("team") == TEAM
        owned.journal.write_text(json.dumps(row) + "\n", encoding="utf-8")
        owned.spawned()
        assert owned.recorded == ["4"]

    def test_a_row_of_another_team_is_not_this_claims_row(self, owned):
        """A resumed session goes on in the same journal with a new team, whose
        task ids start again."""
        owned.spawned()
        new = "session-cccc1111"
        for kind in ("teams", "tasks"):
            (owned.config / kind / new).mkdir()
        (owned.team / "config.json").rename(owned.config / "teams" / new / "config.json")
        (owned.store / "4.json").rename(owned.config / "tasks" / new / "4.json")
        owned.team = owned.config / "teams" / new
        self.marker(owned, "pending")
        owned.spawned()
        assert owned.recorded == ["4", "4"]
        assert [row["team"] for row in owned.rows("dispatch_site")] == [TEAM, new]

    @pytest.mark.parametrize("dead", [False, True], ids=["fresh", "dead-claim"])
    def test_eight_hooks_at_once_leave_one_row(self, owned, dead):
        if dead:
            self.marker(owned, "pending")
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda _: owned.spawned(), range(8)))
        assert owned.sites == [("4", NUMBERS)]


class TestAResumedSessionWithTwoStores:
    """The context file still names the old team, whose task folder is still there."""

    OLD = "session-00000000"

    @pytest.fixture
    def resumed(self, world):
        context = world.session / "pact-session-context.json"
        context.write_text(json.dumps(
            {**json.loads(context.read_text()), "team_name": self.OLD}))
        old = world.config / "tasks" / self.OLD
        old.mkdir()
        (old / "4.json").write_text(json.dumps(
            {"id": "4", "subject": "old work", "status": "pending", "owner": CODER,
             "metadata": {}}))
        return world

    def test_both_witnesses_record_in_the_team_of_this_session(self, resumed):
        resumed.task("7", owner=CODER, metadata={"variety": STAMP})
        assert refused(resumed.spawn()) == []
        assert resumed.recorded == ["7"]
        resumed.task("8", metadata={"variety": STAMP})
        resumed.update("8", owner=CODER)
        resumed.task("9", owner=CODER, metadata={"variety": STAMP})
        resumed.update("9", status="in_progress")
        assert resumed.recorded == ["7", "8", "9"]

    def test_a_teammates_claim_is_not_recorded(self, resumed):
        """Its frame counts only while the team in the context has a config."""
        resumed.join(CODER, CODER_TYPE)
        resumed.task("9", owner=CODER, metadata={"variety": STAMP})
        resumed.update("9", {"agent_type": CODER}, status="in_progress")
        assert resumed.sites == []
        resumed.update("9", status="in_progress")
        assert resumed.recorded == ["9"]

    def test_the_wrap_up_keeps_two_tasks_with_one_id_apart(self, owned):
        """A snapshot names no team while both task folders exist."""
        owned.spawned()
        owned.update("4", status="completed")
        new = "session-cccc1111"
        for kind in ("teams", "tasks"):
            (owned.config / kind / new).mkdir()
        (owned.team / "config.json").rename(owned.config / "teams" / new / "config.json")
        owned.store = owned.config / "tasks" / new
        late = {**STAMP, "novelty": 3, "scope": 3, "uncertainty": 3, "risk": 3, "total": 12}
        owned.create("4", metadata={"variety": late})
        owned.update("4", owner=CODER)
        owned.spawned()
        sites, snapshots = owned.rows("dispatch_site"), owned.rows("task_metadata_snapshot")
        assert [row["team"] for row in sites] == [TEAM, new]
        assert [row.get("team") for row in snapshots] == [TEAM, None]
        result = extract_final_dispatch_coverage(sites, snapshots)
        assert result["variety_totals"] == [8, 12]
        assert result["superseded"] == 0

    def test_a_context_without_a_team_records_nothing(self, world):
        """PACT refuses to guess a team there, though a config names this session."""
        world.task("4", owner=CODER, metadata={"variety": STAMP})
        path = world.session / "pact-session-context.json"
        context = path.read_text()
        path.write_text(json.dumps({**json.loads(context), "team_name": ""}))
        world.spawned()
        assert world.sites == []
        path.write_text(context)
        world.spawned()
        assert world.recorded == ["4"]

    def test_unclear_stores_record_nothing(self, tmp_path):
        """No config: a team folder named by the session id beside the one in
        the context file, and a task folder for each."""
        world = World(tmp_path, cloud=True, store=SID)
        world.task("4", owner=CODER)
        # inboxes: what makes the resolver take the folder for this session's team.
        (world.config / "teams" / SID / "inboxes").mkdir(parents=True)
        other = world.config / "tasks" / TEAM
        other.mkdir()
        world.spawned()
        assert world.sites == []
        other.rmdir()
        world.spawned()
        assert world.recorded == ["4"]


def shipped_auditor_metadata(path):
    """The metadata object that the shipped text gives the auditor's task, with
    its number placeholders filled in."""
    text = (PLUGIN / path).read_text(encoding="utf-8")
    key = text.index('"completion_type"')
    start = text.rindex("{", 0, key)
    depth = 0
    for end in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[end], 0)
        if depth == 0:
            break
    literal = re.sub(r'("total":\s*)N\b', r"\g<1>8", text[start:end + 1])
    return ast.literal_eval(re.sub(r"(:\s*)N\b", r"\g<1>2", literal))


class TestAuditor:
    @pytest.mark.parametrize("path", ["commands/orchestrate.md", "commands/comPACT.md",
                                      "protocols/pact-audit.md"])
    def test_the_shipped_task_leaves_one_row_and_no_advice(self, world, path):
        metadata = shipped_auditor_metadata(path)
        assert metadata["completion_type"] == "signal"
        assert "type" not in metadata
        world.create("4", subject="auditor: concurrent quality observation",
                     metadata=metadata)
        runs = world.update("4", owner="auditor")
        runs += world.spawn("auditor", "pact-auditor")
        assert refused(runs) == []
        assert world.sites == [("4", NUMBERS)]
        assert world.advice == []


class TestLeadOwnedTasks:
    @SPELLINGS
    def test_a_task_the_lead_owns_leaves_no_row(self, world, ns):
        world.join("boss", f"{ns}pact-orchestrator")
        world.join(CODER, CODER_TYPE)
        world.task("4", subject="Implement: the parser feature")
        world.task("5")
        world.update("4", owner="boss")
        assert world.sites == []
        world.update("5", owner=CODER)
        assert world.recorded == ["5"]


class TestWaitCommandOffer:
    """The gate hands the lead a wait command for a task it gives to a running
    specialist."""

    def offers(self, world, task_id, owner):
        runs = world.update(task_id, owner=owner)
        assert refused(runs) == []
        return re.findall(r"--task (\S+) --predicate \S+",
                          "".join(r.context for r in runs))

    @SPELLINGS
    def test_offered_for_a_specialist_and_not_for_the_lead(self, world, ns):
        world.join(CODER, ns + CODER_TYPE)
        world.join("boss", f"{ns}pact-orchestrator")
        world.task("4", metadata={"variety": STAMP})
        world.task("5", metadata={"variety": STAMP})
        assert self.offers(world, "5", "boss") == []
        assert self.offers(world, "4", CODER) == ["4"]


class TestBothSpellingsAnswerAlike:
    CODE = """
import json, sys
from shared.dispatch_helpers import is_pact_specialist_owner
from shared.intentional_wait import is_self_complete_exempt, is_teachback_exempt
print(json.dumps([is_pact_specialist_owner("x", sys.argv[1]),
                  is_teachback_exempt("x", sys.argv[1]),
                  is_self_complete_exempt({"owner": "x"}, sys.argv[1])]))
"""

    @SPELLINGS
    @pytest.mark.parametrize("agent_type, answers", [
        ("pact-backend-coder", [True, False, False]),
        ("pact-secretary", [True, True, True]),
        ("pact-orchestrator", [False, False, False]),
    ])
    def test_specialist_teachback_exempt_self_complete_exempt(
            self, world, ns, agent_type, answers):
        world.join("x", ns + agent_type)
        proc = subprocess.run(
            [CHILD_PYTHON, "-c", self.CODE, TEAM], capture_output=True, text=True,
            env={**world.env, "PYTHONPATH": str(HOOKS)}, cwd=str(world.project),
            timeout=60)
        assert proc.returncode == 0, proc.stderr[-2000:]
        assert json.loads(proc.stdout) == answers


class TestDenySet:
    """The wiring gate refuses exactly one thing: a lead that wires a member
    who is a specialist to a blocked work task without a stamp. Each cell
    changes one condition of that and must be allowed."""

    WIRING = {"owner": CODER, "addBlockedBy": ["3"]}

    @pytest.fixture
    def wiring(self, world):
        world.task("3", owner=CODER, subject=f"{CODER}: TEACHBACK for the parser")
        world.task("4")
        return world

    def gate(self, world, change, **frame):
        return refused(world.fire("PreToolUse", "TaskUpdate",
                                  {"taskId": "4", **change}, **frame))

    @SPELLINGS
    def test_refused(self, wiring, ns):
        wiring.join(CODER, ns + CODER_TYPE)
        assert self.gate(wiring, self.WIRING) == ["handoff_ordering_gate"]

    @SPELLINGS
    @pytest.mark.parametrize("change", [
        pytest.param({"owner": CODER}, id="owner-only"),
        pytest.param({"owner": CODER, "addBlockedBy": []}, id="no-blockers"),
        pytest.param({"addBlockedBy": ["3"]}, id="blockers-only"),
        pytest.param({**WIRING, "metadata": {"variety": STAMP}}, id="stamp-in-the-write"),
        pytest.param({**WIRING, "metadata": {"type": "blocker"}}, id="signal-type-in-the-write"),
    ])
    def test_another_write_is_allowed(self, wiring, ns, change):
        wiring.join(CODER, ns + CODER_TYPE)
        assert self.gate(wiring, change) == []
        assert self.gate(wiring, self.WIRING) == ["handoff_ordering_gate"]

    @SPELLINGS
    @pytest.mark.parametrize("task", [
        pytest.param({"metadata": {"variety": STAMP}}, id="stamp-on-the-task"),
        pytest.param({"subject": f"{CODER}: TEACHBACK for the parser"}, id="teachback"),
        pytest.param({"metadata": {"completion_type": "signal", "type": "blocker"}},
                     id="signal-task"),
        pytest.param({"metadata": {"type": "blocker"}}, id="signal-task-type-only"),
        pytest.param({"metadata": {"type": "algedonic"}}, id="algedonic-type-only"),
    ])
    def test_another_task_is_allowed(self, wiring, ns, task):
        wiring.join(CODER, ns + CODER_TYPE)
        wiring.task("4", **task)
        assert self.gate(wiring, self.WIRING) == []
        wiring.task("4")
        assert self.gate(wiring, self.WIRING) == ["handoff_ordering_gate"]

    @pytest.mark.parametrize("agent_type", [
        None, "general-purpose", "pact-secretary", "PACT:pact-secretary",
        "pact-orchestrator", "PACT:pact-orchestrator", "PACT:pact-no-such-agent",
    ])
    def test_another_owner_is_allowed(self, wiring, agent_type):
        """None: a name that is not in the config, as in every first dispatch."""
        if agent_type is not None:
            wiring.join(CODER, agent_type)
        assert self.gate(wiring, self.WIRING) == []
        wiring.leave(CODER)
        wiring.join(CODER, CODER_TYPE)
        assert self.gate(wiring, self.WIRING) == ["handoff_ordering_gate"]

    @SPELLINGS
    @pytest.mark.parametrize("mode", ["warn", "shadow"])
    def test_another_mode_is_allowed(self, wiring, ns, mode):
        wiring.join(CODER, ns + CODER_TYPE)
        wiring.env["PACT_DISPATCH_VARIETY_MODE"] = mode
        assert self.gate(wiring, self.WIRING) == []
        wiring.env["PACT_DISPATCH_VARIETY_MODE"] = "deny"
        assert self.gate(wiring, self.WIRING) == ["handoff_ordering_gate"]

    @SPELLINGS
    def test_a_frame_of_another_session_is_allowed(self, wiring, ns):
        wiring.join(CODER, ns + CODER_TYPE)
        assert self.gate(wiring, self.WIRING, agent_type="PACT:pact-test-engineer",
                         session_id=OTHER_SID) == []
        assert self.gate(wiring, self.WIRING) == ["handoff_ordering_gate"]


class TestTotalUnderAnotherKey:
    """A stamp whose total sits under "score" is accepted by the gate, so both
    journal events have to carry that total under its own name."""

    DIMENSIONS = {"novelty": 1, "scope": 1, "uncertainty": 1, "risk": 1}

    @pytest.mark.parametrize("numbers, expected", [
        pytest.param({**DIMENSIONS, "score": 4}, {**DIMENSIONS, "total": 4}, id="score"),
        pytest.param({**DIMENSIONS, "score": 12}, {**DIMENSIONS, "total": 12},
                     id="score-is-not-the-sum"),
        pytest.param(DIMENSIONS, {**DIMENSIONS, "total": 4}, id="dimensions-only"),
        pytest.param({**DIMENSIONS, "score": 12, "total": 99},
                     {**DIMENSIONS, "total": 99}, id="invalid-total-is-kept"),
        pytest.param({"novelty": 3, "score": "x"}, {"novelty": 3}, id="no-total-resolves"),
    ])
    def test_both_events(self, world, numbers, expected):
        """variety_score beside the stamp must not lend it a total."""
        world.join(CODER, CODER_TYPE)
        world.create("4", metadata={"variety": {**RATIONALES, **numbers},
                                    "variety_score": 9})
        world.update("4", owner=CODER)
        assert [row["variety"] for row in world.rows("dispatch_variety")] == [expected]
        assert world.sites == [("4", expected)]

    def test_at_the_spawn(self, world):
        world.task("4", owner=CODER, metadata={
            "variety": {**RATIONALES, **self.DIMENSIONS, "score": 12}})
        world.spawned()
        assert world.sites == [("4", {**self.DIMENSIONS, "total": 12})]
        assert world.advice == []


STORES = pytest.mark.parametrize("store", [TEAM, SID], ids=["one-name", "two-names"])


class TestCloudFirstDispatch:
    """No config.json. The type comes from the Agent call, so no roster is
    needed. The task store can carry the session id while the team directory
    carries the team name."""

    @STORES
    @SPELLINGS
    @pytest.mark.parametrize("background", [False, True])
    def test_recorded_once(self, tmp_path, store, ns, background):
        world = World(tmp_path, cloud=True, store=store)
        world.task("3", owner=CODER, status="in_progress",
                   subject=f"{CODER}: TEACHBACK for the parser")
        world.task("4", owner=CODER, metadata={"variety": STAMP})
        response = ({"status": "async_launched", "agentId": "a1", "isAsync": True}
                    if background else "default")
        assert refused(world.spawn(CODER, ns + CODER_TYPE, response=response)) == []
        assert world.sites == [("4", NUMBERS)]
        assert world.advice == []

    @STORES
    def test_recorded_with_no_config_outside_the_cloud(self, tmp_path, store):
        world = World(tmp_path, cloud=True, store=store)
        del world.env["CLAUDE_CODE_REMOTE"]
        world.task("4", owner=CODER, metadata={"variety": STAMP})
        assert refused(world.spawn()) == []
        assert world.sites == [("4", NUMBERS)]

    @STORES
    @SPELLINGS
    def test_unstamped_is_told_and_not_refused(self, tmp_path, store, ns):
        world = World(tmp_path, cloud=True, store=store)
        world.task("3", owner=CODER, subject=f"{CODER}: TEACHBACK for the parser")
        world.task("4")
        runs = world.update("4", owner=CODER, addBlockedBy=["3"])
        runs += world.spawn(CODER, ns + CODER_TYPE)
        assert refused(runs) == []
        assert world.sites == [("4", None)]
        assert world.advice == [advice_text(NO_STAMP)]

    @STORES
    @SPELLINGS
    def test_the_secretary_leaves_no_row(self, tmp_path, store, ns):
        world = World(tmp_path, cloud=True, store=store)
        world.task("4", owner="secretary")
        world.spawn("secretary", f"{ns}pact-secretary")
        assert world.sites == []
        world.task("5", owner=CODER)
        world.spawn()
        assert world.recorded == ["5"]

    @STORES
    def test_a_lead_without_the_agent_flag_is_not_recorded(self, tmp_path, store):
        """A known limit: with no config there is nothing to know the lead by."""
        world = World(tmp_path, cloud=True, store=store)
        world.task("4", owner=CODER)
        world.spawned(frame={"agent_type": None})
        assert world.sites == []
        world.spawned()
        assert world.recorded == ["4"]


class TestCloudFollowUps:
    """A further task for a teammate that is already running. No Agent event
    comes, so the owner's type has to come from the roster of the lead's own
    spawns. The type given to spawn() is what the roster records."""

    @pytest.fixture(params=[TEAM, SID], ids=["one-name", "two-names"])
    def cloud(self, request, tmp_path):
        return World(tmp_path, cloud=True, store=request.param)

    def spawn_with_task(self, world, name, agent_type, task_id):
        world.task(task_id, owner=name, metadata={"variety": STAMP})
        assert refused(world.spawn(name, agent_type)) == []

    def follow_up(self, world, name, task_id="9", **change):
        world.task(task_id, metadata={"variety": STAMP})
        assert refused(world.update(task_id, owner=name, **change)) == []
        return task_id in world.recorded

    @SPELLINGS
    def test_recorded_once(self, cloud, ns):
        self.spawn_with_task(cloud, CODER, ns + CODER_TYPE, "4")
        assert self.follow_up(cloud, CODER)
        cloud.update("9", owner=CODER)
        assert cloud.sites == [("4", NUMBERS), ("9", NUMBERS)]
        assert cloud.advice == []

    def test_recorded_with_no_config_outside_the_cloud(self, cloud):
        del cloud.env["CLAUDE_CODE_REMOTE"]
        self.spawn_with_task(cloud, CODER, CODER_TYPE, "4")
        assert self.follow_up(cloud, CODER)
        assert cloud.sites == [("4", NUMBERS), ("9", NUMBERS)]

    @SPELLINGS
    def test_unstamped_is_refused_with_blockers_and_else_told(self, cloud, ns):
        """As in a local session."""
        self.spawn_with_task(cloud, CODER, ns + CODER_TYPE, "4")
        cloud.task("8", owner=CODER, subject=f"{CODER}: TEACHBACK for more")
        cloud.task("9")
        assert refused(cloud.update("9", owner=CODER, addBlockedBy=["8"])) == [
            "handoff_ordering_gate"]
        assert cloud.sites == [("4", NUMBERS)]
        assert refused(cloud.update("9", owner=CODER)) == []
        assert cloud.sites == [("4", NUMBERS), ("9", None)]
        assert cloud.advice == [advice_text(NO_STAMP, tasks=["9"])]

    @pytest.mark.parametrize("agent_type", [
        "pact-secretary", "PACT:pact-secretary", "pact-orchestrator",
        "PACT:pact-orchestrator", "general-purpose",
    ])
    def test_another_type_is_not_recorded(self, cloud, agent_type):
        cloud.task("4", owner="other")
        cloud.spawn("other", agent_type)
        assert not self.follow_up(cloud, "other")
        self.spawn_with_task(cloud, CODER, CODER_TYPE, "5")
        assert self.follow_up(cloud, CODER, "10")

    def test_a_name_spawned_with_two_types_is_not_recorded(self, cloud):
        self.spawn_with_task(cloud, CODER, CODER_TYPE, "4")
        assert self.follow_up(cloud, CODER)
        self.spawn_with_task(cloud, CODER, "general-purpose", "5")
        assert not self.follow_up(cloud, CODER, "10")

    def test_a_name_spawned_twice_as_a_specialist_is_recorded(self, cloud):
        self.spawn_with_task(cloud, CODER, CODER_TYPE, "4")
        self.spawn_with_task(cloud, CODER, "PACT:pact-test-engineer", "5")
        assert self.follow_up(cloud, CODER)

    def test_a_spawn_that_started_no_agent_is_no_dispatch_until_one_does(self, cloud):
        """The owner write before the start is not lost: the spawn records it."""
        cloud.fire("PreToolUse", "Agent", spawn_input(CODER, CODER_TYPE))
        assert not self.follow_up(cloud, CODER)
        assert refused(cloud.spawn()) == []
        assert cloud.sites == [("9", NUMBERS)]

    def test_a_name_with_no_spawn_on_the_roster_is_not_recorded(self, cloud):
        self.spawn_with_task(cloud, CODER, CODER_TYPE, "4")
        assert not self.follow_up(cloud, "test-engineer")
        assert self.follow_up(cloud, CODER, "10")

    def test_a_bare_type_that_a_project_agent_shadows_is_not_recorded(self, cloud):
        agents = cloud.project / ".claude" / "agents"
        agents.mkdir(parents=True)
        (agents / f"{CODER_TYPE}.md").write_text(
            f"---\nname: {CODER_TYPE}\n---\n", encoding="utf-8")
        self.spawn_with_task(cloud, CODER, CODER_TYPE, "4")
        assert not self.follow_up(cloud, CODER)
        self.spawn_with_task(cloud, "coder-2", f"PACT:{CODER_TYPE}", "5")
        assert self.follow_up(cloud, "coder-2", "10")

    def test_a_local_team_does_not_read_a_roster(self, cloud):
        """The same roster with a config.json beside it that lacks the member."""
        self.spawn_with_task(cloud, CODER, CODER_TYPE, "4")
        assert self.follow_up(cloud, CODER)
        cloud.cloud = False
        cloud.members = [("team-lead", "team-lead")]
        cloud.save_members()
        assert not self.follow_up(cloud, CODER, "10")
