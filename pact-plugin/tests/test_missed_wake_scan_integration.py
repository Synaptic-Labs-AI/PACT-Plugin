"""
Location: pact-plugin/tests/test_missed_wake_scan_integration.py
Summary: NON-MOCKED integration coverage for the get_task_list team-dir
         resolution fix — the one seam EVERY prior test stubbed, which let the
         missed-wake surfacer ship INERT through a fully-green unit suite. The
         sibling unit file (test_missed_wake_scan.py) pins the pure predicate /
         build / emit behavior with a mocked journal + synthetic task lists;
         THIS file drives the REAL get_team_name -> team-dir -> glob resolution
         end-to-end so a re-inert resolver can never again pass green.

Used by: the pact-plugin test suite (standing both-modes / inert-class merge gate).

================================ ANTI-MOCK INVARIANT ===========================
The tests here MUST NOT monkeypatch get_task_list / iter_team_task_jsons /
find_stale_missed_wakes. The real get_team_name -> team-dir -> glob resolution
IS the seam under test — mocking it reproduces the exact gap that shipped the
surfacer inert (a green suite over a dead feature). The ONLY test doubles
permitted are filesystem redirection (Path.home + the additive tasks_base_dir
seam) and the deterministic `since` offset. If a future edit stubs the
resolver here, it has re-opened the bug.

============================ NON-VACUITY (un-mock-then-revert) =================
The two disciplines are SEQUENTIAL, not redundant:
  1. UN-MOCK the seam (these tests already do) -> closes the integration-seam
     gap. (A revert on a still-MOCKED test catches NOTHING — that is the exact
     trap that shipped the surfacer inert through ~50 mocked tests.)
  2. THEN source-only revert the resolver fix and confirm the gate tests FAIL.

Procedure (run from the worktree pact-plugin/ dir):
    git checkout <fix-sha>^ -- hooks/shared/task_utils.py   # restore pre-fix resolver
    python -m pytest tests/test_missed_wake_scan_integration.py -k non_vacuity_gate
    #   EXPECTED: FAIL — pre-fix arg-less get_task_list() reads
    #   ~/.claude/tasks/{session_id}/ (absent under Agent Teams) -> None ->
    #   run_surface returns None / no journal event.
    git checkout <fix-sha> -- hooks/shared/task_utils.py     # restore the fix
    python -m pytest tests/test_missed_wake_scan_integration.py # all green again

Expected cardinality on the source-revert: the NON-VACUITY GATE SET
(TestRunSurfaceEndToEnd + TestForensicEmitRealJournal + the teammate_idle
smoke) FAILS; they drive the ARG-LESS get_task_list() via a Path.home redirect
and reference NO post-fix-only symbol, so the revert is a clean behavioral
failure (None), not a TypeError artifact. The tasks_base_dir-seam tests
(TestResolverMatrix, TestEmptyTeamDirInvariant, TestSoloBranchResolver) are
post-fix-coupled BY CONSTRUCTION (the param did not exist pre-fix) and are NOT
part of the revert set — the arg-less gate tests carry the non-vacuity proof.

assertion-vacuity = "right path, toothless check" -> caught by revert/mutation.
integration-seam gap (this case) = "real check, WRONG path — the mock bypassed
the broken wiring" -> caught by UN-MOCKING the seam, not by revert alone.
================================================================================
"""
import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from clock_shift.clock_shift_env import carry_clock_shift

import missed_wake_scan as mw  # noqa: E402
import teammate_idle  # noqa: E402
from shared import task_utils  # noqa: E402
from shared.session_journal import read_events  # noqa: E402
from fixtures.team_split import seed_team  # noqa: E402
from fixtures.role_frames import (  # noqa: E402
    captured_lead_userpromptsubmit_qualified,
    captured_plain_userpromptsubmit,
    captured_teammate_sessionstart,
)
from helpers import CHILD_PYTHON

# A valid Agent-Teams team name (pact-<slug>; lowercased by get_team_name,
# hyphen-safe per is_safe_path_component — mirrors the real pact-<uuid8> shape).
TEAM = "pact-testteam"
# Models the in-process topology: the lead's own session_id (== leadSessionId).
LEAD_SID = "aaaaaaaa-1111-2222-3333-444444444444"
# Models the tmux topology: a teammate session_id that != leadSessionId.
OTHER_SID = "bbbbbbbb-5555-6666-7777-888888888888"
PROJECT_DIR = "/test/project"

STALE = 60   # minutes past -> beyond the 30-min staleness threshold
FRESH = 5    # minutes past -> below the threshold


def _since(minutes_ago: int) -> str:
    """ISO-8601 UTC `since` at a fixed offset from real now (positive = past)."""
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


def _write_task(
    tasks_dir: Path,
    task_id: str = "42",
    owner: str = "test-engineer",
    subject: str = "do the thing",
    status: str = "in_progress",
    reason: str = "awaiting_lead_completion",
    minutes_ago: int = STALE,
    with_wait: bool = True,
) -> dict:
    """Write a REAL task JSON file into `tasks_dir` (created if absent). Mirrors
    the platform's task-file shape so the real resolver parses it verbatim."""
    tasks_dir.mkdir(parents=True, exist_ok=True)
    meta: dict = {}
    if with_wait:
        meta["intentional_wait"] = {
            "reason": reason,
            "expected_resolver": "lead",
            "since": _since(minutes_ago),
        }
    task = {
        "id": task_id,
        "owner": owner,
        "subject": subject,
        "status": status,
        "metadata": meta,
    }
    (tasks_dir / f"{task_id}.json").write_text(json.dumps(task), encoding="utf-8")
    return task


class _LiveEnv:
    """Handle returned by the live_task_env fixture. Exposes the redirected
    tasks root + a `configure` to (re)point the pact_context, with NO resolver
    mocked."""

    def __init__(self, home: Path, pact_context_factory):
        self.home = home
        self.tasks_root = home / ".claude" / "tasks"
        self._pact_context = pact_context_factory

    def configure(self, team_name: str = TEAM, session_id: str = LEAD_SID,
                  project_dir: str = PROJECT_DIR) -> None:
        """Point the real pact_context at this team/session. get_team_name() /
        get_session_id() resolve from here; the autouse reset clears the cache
        so a re-configure mid-test re-reads."""
        self._pact_context(team_name=team_name, session_id=session_id,
                           project_dir=project_dir)

    def dir_for(self, name: str) -> Path:
        return self.tasks_root / name


@pytest.fixture
def live_task_env(tmp_path, monkeypatch, pact_context):
    """Redirect Path.home -> a tmp home and expose a real-resolver task env.

    Path.home is the ONLY task-storage indirection production has (the arg-less
    get_task_list() / iter_team_task_jsons() resolve ~/.claude/tasks via
    Path.home, and the journal resolves ~/.claude/pact-sessions via Path.home),
    so redirecting it lets run_surface exercise the REAL resolver end-to-end
    with no stub. The conftest `pact_context` factory configures team_name /
    session_id / project_dir (patches _context_path directly, independent of
    Path.home). Defaults to a TEAM session; call .configure(...) to vary it.
    """
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    env = _LiveEnv(tmp_path, pact_context)
    env.configure()  # default team session
    return env


# ===========================================================================
# IT-1 — run_surface END-TO-END through the REAL team-dir resolver
#   NON-VACUITY GATE. Path.home redirect; arg-less get_task_list(); NO stub.
# ===========================================================================
class TestRunSurfaceEndToEnd:
    """The test that would have caught the inert surfacer: a real team-dir on
    disk -> run_surface drives the real get_team_name -> team-dir -> glob
    resolution and surfaces. FAILS against the pre-fix resolver (source-revert)
    because the arg-less get_task_list() reads the absent {session_id} dir."""

    def test_non_vacuity_gate_lead_stale_team_task_surfaces(self, live_task_env):
        _write_task(live_task_env.dir_for(TEAM), task_id="7", owner="architect",
                    subject="design X", minutes_ago=STALE)
        out = mw.run_surface(captured_lead_userpromptsubmit_qualified())
        assert out is not None, (
            "run_surface MUST surface a stale awaiting_lead_completion task that "
            "lives in the REAL team dir — None here is the inert-surfacer bug"
        )
        assert "missed-wake" in out.lower()
        assert "wake-SendMessage" in out, "must name the corrective action"
        assert "#7" in out and "architect" in out and "design X" in out

    def test_non_lead_frame_no_surface_even_with_stale_team_task(self, live_task_env):
        # is_lead gate holds end-to-end: a plain frame no-ops regardless of a
        # real stale team task (the resolver is reached only past the gate).
        _write_task(live_task_env.dir_for(TEAM), task_id="7")
        assert mw.run_surface(captured_plain_userpromptsubmit()) is None
        assert mw.run_surface(captured_teammate_sessionstart()) is None

    def test_fresh_team_task_below_threshold_no_surface(self, live_task_env):
        # Real resolver returns the task, but it is not yet stale -> no surface.
        _write_task(live_task_env.dir_for(TEAM), task_id="7", minutes_ago=FRESH)
        assert mw.run_surface(captured_lead_userpromptsubmit_qualified()) is None

    def test_no_team_tasks_no_surface(self, live_task_env):
        # Team dir exists but empty -> get_task_list None -> run_surface None.
        live_task_env.dir_for(TEAM).mkdir(parents=True, exist_ok=True)
        assert mw.run_surface(captured_lead_userpromptsubmit_qualified()) is None


# ===========================================================================
# IT-2 — forensic emit against the REAL session journal
#   NON-VACUITY GATE. Real append_event -> real read_events (no mock).
# ===========================================================================
class TestForensicEmitRealJournal:
    """run_surface writes a real `missed_wake` event to the real
    session-journal.jsonl (append_event mkdir -p's the session dir under the
    redirected home). Asserts exactly one event, with the real schema, read
    back via the real read_events. Pre-fix -> 0 events (resolver None)."""

    def test_non_vacuity_gate_emits_exactly_one_missed_wake_event(self, live_task_env):
        _write_task(live_task_env.dir_for(TEAM), task_id="7", owner="architect",
                    subject="design X", minutes_ago=STALE)
        out = mw.run_surface(captured_lead_userpromptsubmit_qualified())
        assert out is not None, "precondition: the surface fired"
        events = read_events("missed_wake")
        assert len(events) == 1, (
            "exactly one forensic missed_wake event must land in the REAL "
            "journal; got %d" % len(events)
        )
        ev = events[0]
        assert ev["type"] == "missed_wake"
        assert ev["task_id"] == "7" and ev["agent"] == "architect"
        assert ev["reason"] == "awaiting_lead_completion"
        assert ev["task_subject"] == "design X"

    def test_re_fire_while_stale_re_shows_but_no_second_event(self, live_task_env):
        # PERSISTENT-while-stale surface + once-per-(task,since) forensic dedup,
        # both driven through the REAL journal across two fires.
        _write_task(live_task_env.dir_for(TEAM), task_id="7", minutes_ago=STALE)
        out1 = mw.run_surface(captured_lead_userpromptsubmit_qualified())
        out2 = mw.run_surface(captured_lead_userpromptsubmit_qualified())
        assert out1 is not None and out2 is not None, "surface re-shows every fire while stale"
        assert len(read_events("missed_wake")) == 1, (
            "the forensic emit is once-per-(task_id,since) — the 2nd fire's "
            "journal-read dedup suppresses a 2nd event"
        )

    def test_auto_clears_when_task_resolved(self, live_task_env):
        # Stale -> surfaces + 1 event; then resolve (status flips) -> re-scan of
        # the REAL dir finds nothing -> None, no new event. THE auto-clear.
        team_dir = live_task_env.dir_for(TEAM)
        _write_task(team_dir, task_id="7", minutes_ago=STALE)
        assert mw.run_surface(captured_lead_userpromptsubmit_qualified()) is not None
        # Resolve the task in the real dir (overwrite the file, status completed).
        _write_task(team_dir, task_id="7", status="completed", with_wait=False)
        assert mw.run_surface(captured_lead_userpromptsubmit_qualified()) is None
        assert len(read_events("missed_wake")) == 1, "no new event after resolve"


# ===========================================================================
# IT-3 — 3-axis resolver matrix {mode} x {CLAUDE_CODE_TASK_LIST_ID}
#   Uses the additive tasks_base_dir seam at the RESOLVER level (§5.3).
# ===========================================================================
class TestResolverMatrix:
    """Design A (team-first additive): in a TEAM session team_name ALWAYS wins,
    so get_task_list returns the team dir's tasks regardless of session_id
    (mode-independence) AND regardless of CLAUDE_CODE_TASK_LIST_ID (it is
    consulted ONLY in the solo branch).

    Mask/unmask map (documented; the broken-code column is NOT executed — the
    tasks_base_dir param did not exist pre-fix):
        broken code fired ONLY at (CLAUDE_CODE_TASK_LIST_ID == TEAM) — every
        other cell read the absent {session_id} dir and returned None (inert).
        the FIX fires in ALL six team cells (team-first); TASK_LIST_ID is a
        no-op in a team session.
    """

    @pytest.mark.parametrize("session_id", [LEAD_SID, OTHER_SID],
                             ids=["in_process", "tmux"])
    @pytest.mark.parametrize("task_list_id", [None, TEAM, LEAD_SID],
                             ids=["TASK_LIST_ID_unset", "TASK_LIST_ID_eq_TEAM",
                                  "TASK_LIST_ID_eq_SID"])
    def test_team_session_always_resolves_team_dir(
        self, live_task_env, monkeypatch, session_id, task_list_id,
    ):
        live_task_env.configure(team_name=TEAM, session_id=session_id)
        # Real team task on disk.
        _write_task(live_task_env.dir_for(TEAM), task_id="7", minutes_ago=STALE)
        # A DECOY populated session_id dir — team-first must ignore it.
        _write_task(live_task_env.dir_for(session_id), task_id="999",
                    owner="decoy", minutes_ago=STALE)
        if task_list_id is None:
            monkeypatch.delenv("CLAUDE_CODE_TASK_LIST_ID", raising=False)
        else:
            monkeypatch.setenv("CLAUDE_CODE_TASK_LIST_ID", task_list_id)
        tasks = task_utils.get_task_list(tasks_base_dir=str(live_task_env.tasks_root))
        assert tasks is not None, "team session must resolve the team dir in every cell"
        ids = {t["id"] for t in tasks}
        assert ids == {"7"}, (
            "team-first wins: only the team dir's task; the decoy session_id "
            "task (#999) and TASK_LIST_ID=%r must NOT leak in. got %r"
            % (task_list_id, ids)
        )


# ===========================================================================
# IT-4 — empty-team-dir invariant (R4 correctness): NO fall-through
#   Uses the tasks_base_dir seam at the RESOLVER level.
# ===========================================================================
class TestEmptyTeamDirInvariant:
    """A team session (team_name truthy) whose team dir exists and is empty
    returns None: that dir is the live store, so no other dir may be read in
    its place. With NO team dir, the session's own session_id dir is not a
    foreign one: the platform can key the store by the session id, and then it
    is the live store. CLAUDE_CODE_TASK_LIST_ID is consulted in neither case,
    because the branch key is 'is this a team session?', not 'did the team dir
    have tasks?'."""

    def test_empty_team_dir_returns_none_not_the_session_id_dir(self, live_task_env):
        # Team dir EXISTS but empty.
        live_task_env.dir_for(TEAM).mkdir(parents=True, exist_ok=True)
        # POPULATED session_id dir that a fall-through would wrongly read.
        _write_task(live_task_env.dir_for(LEAD_SID), task_id="999", owner="stale")
        tasks = task_utils.get_task_list(tasks_base_dir=str(live_task_env.tasks_root))
        assert tasks is None, (
            "empty team dir -> None; MUST NOT fall through to the populated "
            "session_id dir (got %r)" % (tasks,)
        )

    @pytest.mark.parametrize("store, ids", [(LEAD_SID, ["7"]), (OTHER_SID, None)],
                             ids=["own_session", "foreign_session"])
    def test_absent_team_dir_reads_only_the_sessions_own_dir(
        self, live_task_env, monkeypatch, store, ids,
    ):
        live_task_env.dir_for(TEAM).rmdir()  # the context fixture makes it
        _write_task(live_task_env.dir_for(store), task_id="7")
        _write_task(live_task_env.dir_for("env-pointer-dir"), task_id="888", owner="envdecoy")
        monkeypatch.setenv("CLAUDE_CODE_TASK_LIST_ID", "env-pointer-dir")
        tasks = task_utils.get_task_list(tasks_base_dir=str(live_task_env.tasks_root))
        assert (tasks and [t["id"] for t in tasks]) == ids, (
            "absent team dir -> the session's own session_id dir, never another "
            "session's or the CLAUDE_CODE_TASK_LIST_ID dir (got %r)" % (tasks,)
        )

    @pytest.mark.parametrize("team_dir_exists, ids", [(True, None), (False, ["888"])],
                             ids=["team_dir_empty", "team_dir_absent"])
    def test_with_a_saved_name_dir_and_a_session_id_dir_no_dir_is_guessed(
        self, live_task_env, team_dir_exists, ids,
    ):
        """The team is the session id (what a config-less session aligns to)
        and the saved name is another. With a dir for each the resolver gives
        none, and the empty team dir is read, not the saved name's. Without the
        team dir, only the saved name's is left."""
        seed_team(live_task_env.home / ".claude", LEAD_SID, lead_sid=LEAD_SID,
                  corroborate=False, store=False)
        assert task_utils.get_team_name() == LEAD_SID, "precondition"
        _write_task(live_task_env.dir_for(TEAM), task_id="888")
        if team_dir_exists:
            live_task_env.dir_for(LEAD_SID).mkdir(parents=True)
        root = str(live_task_env.tasks_root)
        assert (task_utils.resolve_task_dir(root) is None) is team_dir_exists
        tasks = task_utils.get_task_list(tasks_base_dir=root)
        assert (tasks and [t["id"] for t in tasks]) == ids


# ===========================================================================
# IT-5 — solo branch (team_name == "") resolver-tier behavior
#   Asserts ONLY resolver behavior; does NOT assert any caller consumes solo
#   tasks (per §5.3 — the invariant means no caller does; that would be dead).
# ===========================================================================
class TestSoloBranchResolver:
    """When team_name=='' the existing solo body is preserved verbatim:
    CLAUDE_CODE_TASK_LIST_ID-or-session_id keys the dir. TASK_LIST_ID matters
    ONLY here. Resolver-tier assertions only."""

    def test_solo_resolves_by_session_id_when_no_env(self, live_task_env, monkeypatch):
        live_task_env.configure(team_name="", session_id=LEAD_SID)
        monkeypatch.delenv("CLAUDE_CODE_TASK_LIST_ID", raising=False)
        _write_task(live_task_env.dir_for(LEAD_SID), task_id="5", owner="solo")
        tasks = task_utils.get_task_list(tasks_base_dir=str(live_task_env.tasks_root))
        assert tasks is not None and {t["id"] for t in tasks} == {"5"}

    def test_solo_task_list_id_overrides_session_id(self, live_task_env, monkeypatch):
        live_task_env.configure(team_name="", session_id=LEAD_SID)
        monkeypatch.setenv("CLAUDE_CODE_TASK_LIST_ID", "multi-session-pointer")
        _write_task(live_task_env.dir_for("multi-session-pointer"), task_id="9", owner="ptr")
        _write_task(live_task_env.dir_for(LEAD_SID), task_id="5", owner="solo")
        tasks = task_utils.get_task_list(tasks_base_dir=str(live_task_env.tasks_root))
        assert tasks is not None and {t["id"] for t in tasks} == {"9"}, (
            "in a SOLO session CLAUDE_CODE_TASK_LIST_ID takes precedence over session_id"
        )


# ===========================================================================
# IT-6 — teammate_idle 2nd-bug smoke (the GLOBAL fix repairs it for free)
#   NON-VACUITY GATE (arg-less get_task_list via the shared resolver).
# ===========================================================================
class TestTeammateIdleResolvesTeamTasks:
    """teammate_idle.main() reads the team's tasks with
    iter_team_task_jsons(team) and guards `if not tasks: exit`. An empty read
    would no-op the whole hook (zombie cleanup and the auto-shutdown nudge dead),
    so this pins that the team directory resolves. This is a SMOKE on the shared
    reader as teammate_idle invokes it."""

    def test_non_vacuity_gate_teammate_idle_resolves_team_tasks(self, live_task_env):
        _write_task(live_task_env.dir_for(TEAM), task_id="3", owner="backend",
                    status="in_progress", with_wait=False)
        tasks = list(teammate_idle.iter_team_task_jsons(TEAM))
        assert tasks, (
            "teammate_idle's iter_team_task_jsons(team) must resolve the team dir; "
            "an empty read here means idle cleanup never runs"
        )
        assert {t["id"] for t in tasks} == {"3"}


# ===========================================================================
# IT-7 — teammate_idle inbox grace through the REAL hook process.
#   The unit tests drive wait_for_inbox_evidence with an injected root and
#   names, and the main()-level tests mock it, so neither covers the path
#   main() composes from the config dir to the inbox file. This runs the hook
#   the way hooks.json does, with nothing stubbed. The hold never emits a
#   decision, so each arm reads WHEN the hook returned: early on evidence, at
#   the deadline without it, and at once for a pane teammate.
# ===========================================================================
GRACE_HOOK = Path(__file__).resolve().parents[1] / "hooks" / "teammate_idle.py"
GRACE_TEAM = "pact-graceseam"
GRACE_SID = "cccccccc-1111-2222-3333-444444444444"
GRACE_MEMBER = "grace-coder"
GRACE_PROJECT = "/grace-seam/project"


def _grace_write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _grace_root(
    tmp_path: Path, age_seconds: float, backend: str = "in-process"
) -> tuple[Path, datetime]:
    """A real config root: team config, session context and one task owned by
    the teammate whose awaiting_lead_completion wait is age_seconds old. Only a
    member whose backendType is exactly "in-process" is held."""
    from shared.pact_context import project_slug

    config = tmp_path / ".claude"
    _grace_write(config / "teams" / GRACE_TEAM / "config.json", {
        "leadSessionId": GRACE_SID,
        "members": [{"name": GRACE_MEMBER,
                     "agentId": f"{GRACE_MEMBER}@{GRACE_TEAM}",
                     "agentType": "pact-backend-coder",
                     "backendType": backend}],
    })
    _grace_write(config / "pact-sessions" / project_slug(GRACE_PROJECT) / GRACE_SID
                 / "pact-session-context.json",
                 {"session_id": GRACE_SID, "project_dir": GRACE_PROJECT,
                  "team_name": GRACE_TEAM})
    since_at = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    since = since_at.isoformat()
    _grace_write(config / "tasks" / GRACE_TEAM / "7.json", {
        "id": "7", "owner": GRACE_MEMBER, "subject": "s", "status": "in_progress",
        "metadata": {"intentional_wait": {
            "reason": "awaiting_lead_completion", "expected_resolver": "lead",
            "since": since, "covers_since": since,
        }},
    })
    return config, since_at


def _grace_inbox(config: Path) -> Path:
    return config / "teams" / GRACE_TEAM / "inboxes" / f"{GRACE_MEMBER}.json"


def _idle_frame_and_env(config: Path) -> tuple[dict, dict]:
    frame = {
        "hook_event_name": "TeammateIdle",
        "session_id": GRACE_SID,
        "cwd": GRACE_PROJECT,
        "team_name": GRACE_TEAM,
        "teammate_name": GRACE_MEMBER,
    }
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(config.parent),
        "CLAUDE_CONFIG_DIR": str(config),
        "CLAUDE_PROJECT_DIR": GRACE_PROJECT,
    }
    return frame, carry_clock_shift(env)


def _start_idle_hook(config: Path) -> subprocess.Popen:
    """Launch the real TeammateIdle hook as a subprocess and feed its frame."""
    frame, env = _idle_frame_and_env(config)
    hook = subprocess.Popen(
        [CHILD_PYTHON, str(GRACE_HOOK)], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    hook.stdin.write(json.dumps(frame))
    hook.stdin.close()
    return hook


def _finish_idle_hook(hook: subprocess.Popen) -> dict:
    stdout = hook.stdout.read()
    stderr = hook.stderr.read()
    assert hook.wait(timeout=30) == 0, stderr
    return json.loads(stdout)


def _run_idle_hook(config: Path) -> tuple[dict, float]:
    """Run the real TeammateIdle hook to completion; return (stdout JSON, seconds)."""
    started = time.monotonic()
    output = _finish_idle_hook(_start_idle_hook(config))
    return output, time.monotonic() - started


def _deadline(since_at: datetime, early_by: float = 0.0) -> datetime:
    return since_at + timedelta(seconds=teammate_idle.GRACE_SECONDS - early_by)


# Each arm keeps about 8.5 s of the 10 s window and measures this machine's own
# hook start-up first. Its checks fall CHECK_AFTER seconds past that start-up, so
# a held run that starts up to about 2.5 s slower than its baseline still reads
# correctly; a runner too slow to leave that room fails loudly before any launch.
GRACE_AGE = 1.5
CHECK_AFTER = 3.0
# Arm A: the hook must return this soon after the message lands. Its wait is
# younger, and its room check adds this bound plus a second, so the deadline a
# hook that never reads the inbox holds to always falls well after the bound.
RETURN_BOUND = 2.0
GRACE_AGE_A = 0.5


def _startup_seconds(tmp_path: Path) -> float:
    """Wall time of the same real hook with a wait too old to hold: start-up only."""
    baseline, _since = _grace_root(tmp_path / "baseline", age_seconds=60)
    _output, elapsed = _run_idle_hook(baseline)
    return elapsed


def _require_room(startup: float, since_at: datetime, extra: float = 0.0) -> None:
    """Fail loudly, before any launch, when start-up leaves no room to observe the hold.

    `extra` is the time an arm still needs after its check point (arm A: the
    return bound), so a deadline inside that span can never pass for the hold.
    """
    remaining = (_deadline(since_at) - datetime.now(timezone.utc)).total_seconds()
    assert startup + CHECK_AFTER + extra + 1.0 < remaining, (
        f"runner too slow to observe the hold: hook start-up took {startup:.2f}s "
        f"with {remaining:.2f}s of the window left"
    )


class _Launched:
    """A started hook that is killed if the arm leaves before finishing it."""

    def __init__(self, config: Path):
        self.started = time.monotonic()
        self.hook = _start_idle_hook(config)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        if self.hook.poll() is None:
            self.hook.kill()
            self.hook.wait(timeout=30)
        return False


class TestTeammateIdleGraceThroughRealHook:
    def test_message_landing_during_the_hold_ends_it_early(self, tmp_path):
        """Arm A. The lead's message lands CHECK_AFTER seconds past this
        machine's measured hook start-up. The hook must still be running then
        and must end soon after the message lands, which proves it reached
        this inbox through the real config dir; one that cannot reach it holds
        to the deadline. Arm B is the deadline-based check that a hold runs at
        all."""
        startup = _startup_seconds(tmp_path)
        config, since_at = _grace_root(tmp_path, age_seconds=GRACE_AGE_A)
        inbox = _grace_inbox(config)
        inbox.parent.mkdir(parents=True, exist_ok=True)
        staged = inbox.with_name("staged.tmp")
        _require_room(startup, since_at, extra=RETURN_BOUND)

        with _Launched(config) as run:
            time.sleep(startup + CHECK_AFTER)
            staged.write_text(json.dumps([{
                "from": "team-lead", "text": "accepted", "read": False,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }]), encoding="utf-8")
            still_running = run.hook.poll() is None
            os.replace(staged, inbox)
            landed_at = datetime.now(timezone.utc)
            output = _finish_idle_hook(run.hook)
            returned_at = datetime.now(timezone.utc)

        assert output == {"suppressOutput": True}, "the hold never emits a decision"
        assert still_running, (
            f"the hook exited within {CHECK_AFTER:.1f}s of its {startup:.2f}s "
            "measured start-up, before the message landed"
        )
        assert (returned_at - landed_at).total_seconds() < RETURN_BOUND, (
            "the real hook did not see the message in the teammate's inbox "
            "under the config dir, so it kept holding after the message landed"
        )

    def test_no_queued_message_holds_to_the_original_deadline(self, tmp_path):
        """Arm B, the no-hold detector. The inbox is absent. The hook must still
        be running CHECK_AFTER seconds past this machine's measured start-up
        and must not return before the deadline less one poll interval. A hook
        that skipped the hold returns at start-up, before the deadline, however
        slow the machine is. Empty versus absent inboxes are covered by the
        unit tests."""
        startup = _startup_seconds(tmp_path)
        config, since_at = _grace_root(tmp_path, age_seconds=GRACE_AGE)
        _require_room(startup, since_at)

        with _Launched(config) as run:
            time.sleep(startup + CHECK_AFTER)
            still_running = run.hook.poll() is None
            output = _finish_idle_hook(run.hook)
            returned_at = datetime.now(timezone.utc)

        assert output == {"suppressOutput": True}
        assert still_running, (
            f"the hook exited within {CHECK_AFTER:.1f}s of its {startup:.2f}s "
            "measured start-up"
        )
        assert returned_at >= _deadline(since_at, early_by=teammate_idle.POLL_SECONDS), (
            "the hook returned before the grace deadline, so it never held "
            "the eligible wait"
        )

    def test_pane_teammate_is_never_held(self, tmp_path):
        """Arm C. A tmux member's idle notice is sent before this hook runs, so
        the same eligible wait with nothing queued returns about as soon as the
        hook has started, rather than at the deadline about 8.5 s away."""
        startup = _startup_seconds(tmp_path)
        config, since_at = _grace_root(tmp_path, age_seconds=GRACE_AGE, backend="tmux")
        _require_room(startup, since_at)

        with _Launched(config) as run:
            output = _finish_idle_hook(run.hook)
            elapsed = time.monotonic() - run.started

        assert "decision" not in output, output
        assert elapsed < startup + CHECK_AFTER, (
            f"the pane teammate's hook ran {elapsed:.2f}s against a {startup:.2f}s "
            "measured start-up: either its idle was held, or start-up varied by "
            f"more than {CHECK_AFTER:.1f}s between runs"
        )
