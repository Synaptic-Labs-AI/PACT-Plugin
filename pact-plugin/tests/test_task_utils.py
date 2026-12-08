"""
Tests for shared/task_utils.py — Task system integration utilities.

Tests cover:
1. get_task_list: filesystem reading, session ID resolution, error handling
2. find_feature_task: top-level task identification, phase prefix exclusion
3. find_current_phase: active phase detection
4. find_active_agents: agent task filtering by prefix and status
5. find_blockers: blocker/algedonic task detection
"""
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "hooks" / "shared"))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def write_task(tasks_dir, task_id, task_data):
    """Write a task JSON file to the tasks directory."""
    task_file = tasks_dir / f"{task_id}.json"
    task_data.setdefault("id", task_id)
    task_file.write_text(json.dumps(task_data), encoding="utf-8")


# ---------------------------------------------------------------------------
# get_task_list
# ---------------------------------------------------------------------------

class TestGetTaskList:
    """Tests for get_task_list() — filesystem-based task reading."""

    def test_returns_none_when_no_session_id(self, monkeypatch, pact_context):
        # SOLO context (team_name="") so this exercises the REAL solo no-id
        # guard, not a vacuous pass via the team-branch short-circuit.
        from task_utils import get_task_list
        pact_context(session_id="", team_name="")  # No session ID, no team
        monkeypatch.delenv("CLAUDE_CODE_TASK_LIST_ID", raising=False)
        result = get_task_list()
        assert result is None

    def test_returns_none_when_tasks_dir_missing(self, tmp_path, monkeypatch, pact_context):
        from task_utils import get_task_list
        pact_context(session_id="test-session")
        monkeypatch.delenv("CLAUDE_CODE_TASK_LIST_ID", raising=False)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        result = get_task_list()
        assert result is None

    def test_reads_tasks_from_filesystem(self, tmp_path, monkeypatch, pact_context):
        # TEAM branch: the pact_context fixture defaults team_name="test-team",
        # so a team session resolves tasks under {team_name}, not {session_id}.
        from task_utils import get_task_list
        pact_context(session_id="test-session")
        monkeypatch.delenv("CLAUDE_CODE_TASK_LIST_ID", raising=False)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        tasks_dir = tmp_path / ".claude" / "tasks" / "test-team"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        write_task(tasks_dir, "1", {"subject": "Test task", "status": "pending"})
        write_task(tasks_dir, "2", {"subject": "Another task", "status": "in_progress"})

        result = get_task_list()
        assert result is not None
        assert len(result) == 2

    def test_prefers_task_list_id_over_session_id(self, tmp_path, monkeypatch, pact_context):
        # SOLO context (team_name=""): CLAUDE_CODE_TASK_LIST_ID is honored only
        # in the solo branch (the team branch resolves by team_name and ignores
        # the env var). Verifies the preserved solo env-var precedence + gives
        # the solo branch positive real-resolver coverage.
        from task_utils import get_task_list
        pact_context(session_id="session-id", team_name="")
        monkeypatch.setenv("CLAUDE_CODE_TASK_LIST_ID", "task-list-id")
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        # Create tasks under task-list-id, not session-id
        tasks_dir = tmp_path / ".claude" / "tasks" / "task-list-id"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        write_task(tasks_dir, "1", {"subject": "Task", "status": "pending"})

        result = get_task_list()
        assert result is not None
        assert len(result) == 1

    def test_returns_none_for_empty_dir(self, tmp_path, monkeypatch, pact_context):
        # SOLO context (team_name="") so the empty-dir->None path is exercised
        # through the REAL solo resolver (session_id dir), not vacuously via the
        # team-branch short-circuit.
        from task_utils import get_task_list
        pact_context(session_id="test-session", team_name="")
        monkeypatch.delenv("CLAUDE_CODE_TASK_LIST_ID", raising=False)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        tasks_dir = tmp_path / ".claude" / "tasks" / "test-session"
        tasks_dir.mkdir(parents=True, exist_ok=True)

        result = get_task_list()
        assert result is None

    def test_skips_invalid_json_files(self, tmp_path, monkeypatch, pact_context):
        # TEAM branch (default team_name="test-team"). iter_team_task_jsons
        # skips the unparseable file the same way the solo glob did.
        from task_utils import get_task_list
        pact_context(session_id="test-session")
        monkeypatch.delenv("CLAUDE_CODE_TASK_LIST_ID", raising=False)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        tasks_dir = tmp_path / ".claude" / "tasks" / "test-team"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        (tasks_dir / "bad.json").write_text("not json", encoding="utf-8")
        write_task(tasks_dir, "1", {"subject": "Good task", "status": "pending"})

        result = get_task_list()
        assert result is not None
        assert len(result) == 1

    def test_returns_none_on_exception(self, tmp_path, monkeypatch, pact_context):
        # SOLO context (team_name="") so the glob raises inside the solo
        # branch's own try/except — the path this test targets. Under a team
        # context the team branch would short-circuit before the patched glob,
        # making the assertion vacuous.
        from task_utils import get_task_list
        pact_context(session_id="test-session", team_name="")
        monkeypatch.delenv("CLAUDE_CODE_TASK_LIST_ID", raising=False)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        tasks_dir = tmp_path / ".claude" / "tasks" / "test-session"
        tasks_dir.mkdir(parents=True, exist_ok=True)

        with patch.object(Path, "glob", side_effect=PermissionError("denied")):
            result = get_task_list()
        assert result is None

    def test_solo_resolves_tasks_by_session_id(self, tmp_path, monkeypatch, pact_context):
        # Positive real-resolver coverage of the SOLO branch's bare-session_id
        # path (no CLAUDE_CODE_TASK_LIST_ID): team_name="" routes to the solo
        # branch, which must resolve ~/.claude/tasks/{session_id}/ and read it.
        # Guards the preserved solo path the team-dir fix must NOT regress, and
        # is non-vacuous (a team context would short-circuit before this path).
        from task_utils import get_task_list
        pact_context(session_id="solo-session", team_name="")
        monkeypatch.delenv("CLAUDE_CODE_TASK_LIST_ID", raising=False)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)

        tasks_dir = tmp_path / ".claude" / "tasks" / "solo-session"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        write_task(tasks_dir, "1", {"subject": "Solo task", "status": "in_progress"})

        result = get_task_list()
        assert result is not None
        assert len(result) == 1
        assert result[0]["subject"] == "Solo task"

    def test_solo_rejects_traversal_task_list_id(self, tmp_path, monkeypatch, pact_context):
        # F2 (security): a user-controlled CLAUDE_CODE_TASK_LIST_ID that is not a
        # safe single path component must be rejected (-> None) BEFORE the
        # path-join, so it cannot escape the tasks base and read *.json outside.
        # Solo context (team_name="") — the env var is consulted only there.
        # NON-VACUOUS: a *.json is planted at the traversal target, so WITHOUT
        # the is_safe_path_component guard get_task_list would resolve
        # base/"../escape" -> the planted dir and return the LEAKED task
        # (non-None). The guard makes it None. (Revert the guard -> this FAILS.)
        from task_utils import get_task_list
        pact_context(session_id="session-id", team_name="")
        base = tmp_path / "tasks"
        base.mkdir(parents=True, exist_ok=True)
        escape = tmp_path / "escape"
        escape.mkdir()
        (escape / "secret.json").write_text(
            json.dumps({"id": "x", "subject": "LEAKED"}), encoding="utf-8"
        )
        for hostile in ("../escape", "../../etc", "..", "a/b", "foo/../bar"):
            monkeypatch.setenv("CLAUDE_CODE_TASK_LIST_ID", hostile)
            assert get_task_list(tasks_base_dir=str(base)) is None, (
                f"unsafe task_list_id {hostile!r} must be rejected before the "
                f"path-join — must NOT resolve out-of-base and read the planted "
                f"secret (that is the F2 traversal-read vector)"
            )

    def test_solo_accepts_legit_task_list_id(self, tmp_path, monkeypatch, pact_context):
        # Guardrail: a legitimate single-component task-list id (pact-<slug> /
        # UUID / multi-session pointer) still passes is_safe_path_component and
        # resolves — proves the F2 validation adds NO solo regression.
        from task_utils import get_task_list
        pact_context(session_id="session-id", team_name="")
        monkeypatch.setenv("CLAUDE_CODE_TASK_LIST_ID", "pact-abcd1234")
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        tasks_dir = tmp_path / ".claude" / "tasks" / "pact-abcd1234"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        write_task(tasks_dir, "1", {"subject": "Legit", "status": "in_progress"})
        result = get_task_list()
        assert result is not None and len(result) == 1
        assert result[0]["subject"] == "Legit"

    def test_solo_skips_symlinked_json_file(self, tmp_path, monkeypatch, pact_context):
        # R3 (security): a *.json INSIDE the (legit) tasks dir that is a SYMLINK
        # to a file OUTSIDE the base must be SKIPPED, not followed-and-read.
        # NON-VACUOUS: the symlink targets a planted out-of-base secret; WITHOUT
        # the per-file is_symlink skip the glob follows it and reads LEAKED. The
        # defense skips it; only the real (regular-file) task is returned.
        from task_utils import get_task_list
        pact_context(session_id="session-id", team_name="")
        base = tmp_path / "tasks"
        tdir = base / "solo-x"
        tdir.mkdir(parents=True, exist_ok=True)
        secret = tmp_path / "secret.json"  # OUTSIDE base
        secret.write_text(json.dumps({"id": "leak", "subject": "LEAKED"}), encoding="utf-8")
        write_task(tdir, "1", {"subject": "Real", "status": "in_progress"})
        (tdir / "leak.json").symlink_to(secret)
        monkeypatch.setenv("CLAUDE_CODE_TASK_LIST_ID", "solo-x")
        result = get_task_list(tasks_base_dir=str(base))
        subjects = {t["subject"] for t in (result or [])}
        assert "LEAKED" not in subjects, (
            "a symlinked *.json pointing outside the base must be SKIPPED, not "
            "read — without the is_symlink skip the glob follows it -> LEAKED"
        )
        assert subjects == {"Real"}

    def test_solo_rejects_symlink_dir_escaping_base(self, tmp_path, monkeypatch, pact_context):
        # R3 (security): a {task_list_id} dir that is itself a SYMLINK escaping
        # the base must yield None — the resolve/relative_to anchor rejects it.
        # The NAME passes is_safe_path_component (safe component); the escape is
        # via the symlink TARGET. NON-VACUOUS: without the anchor, exists()
        # follows the symlink and the glob reads the planted out-of-base secret.
        from task_utils import get_task_list
        pact_context(session_id="session-id", team_name="")
        base = tmp_path / "tasks"
        base.mkdir(parents=True, exist_ok=True)
        outside = tmp_path / "escapedir"  # OUTSIDE base
        outside.mkdir()
        (outside / "secret.json").write_text(
            json.dumps({"id": "leak", "subject": "LEAKED"}), encoding="utf-8"
        )
        (base / "evil-link").symlink_to(outside, target_is_directory=True)
        monkeypatch.setenv("CLAUDE_CODE_TASK_LIST_ID", "evil-link")
        result = get_task_list(tasks_base_dir=str(base))
        assert result is None, (
            "a {task_list_id} dir that is a symlink escaping the base must be "
            "rejected by the resolve/relative_to anchor -> None (without it, "
            "exists() follows the symlink and the glob reads the out-of-base secret)"
        )

    def test_solo_skips_dotfile_json(self, tmp_path, monkeypatch, pact_context):
        # R4 (content-hygiene parity): a dotfile-prefixed *.json in the solo
        # tasks dir must be SKIPPED, mirroring the team branch. NON-VACUOUS:
        # pathlib glob('*.json') INCLUDES '.evil.json', so WITHOUT the
        # dotfile-skip get_task_list reads it (count inflation). (Revert the
        # dotfile-skip -> DOTFILE-INJECTED appears -> this FAILS.)
        from task_utils import get_task_list
        pact_context(session_id="session-id", team_name="")
        base = tmp_path / "tasks"
        tdir = base / "solo-x"
        tdir.mkdir(parents=True, exist_ok=True)
        write_task(tdir, "1", {"subject": "Real", "status": "in_progress"})
        (tdir / ".evil.json").write_text(
            json.dumps({"id": "e", "subject": "DOTFILE-INJECTED"}), encoding="utf-8"
        )
        monkeypatch.setenv("CLAUDE_CODE_TASK_LIST_ID", "solo-x")
        result = get_task_list(tasks_base_dir=str(base))
        subjects = {t["subject"] for t in (result or [])}
        assert "DOTFILE-INJECTED" not in subjects, (
            "a dotfile-prefixed *.json must be skipped (pathlib glob includes "
            "it; without the dotfile-skip it is read)"
        )
        assert subjects == {"Real"}

    def test_solo_skips_non_dict_json(self, tmp_path, monkeypatch, pact_context):
        # R4 (content-hygiene parity): a malformed-but-valid JSON that parses to
        # a NON-dict (list/int/str) must be SKIPPED, not appended, mirroring the
        # team branch's isinstance(dict) guard. NON-VACUOUS: without the guard
        # the non-dict is appended AND a downstream reader (find_feature_task)
        # calls .get() on it -> AttributeError. (Revert the guard -> this FAILS,
        # either the all-dict assert or the find_feature_task crash.)
        from task_utils import get_task_list, find_feature_task
        pact_context(session_id="session-id", team_name="")
        base = tmp_path / "tasks"
        tdir = base / "solo-x"
        tdir.mkdir(parents=True, exist_ok=True)
        write_task(tdir, "1", {"subject": "Real", "status": "in_progress"})
        (tdir / "bad.json").write_text(json.dumps([1, 2, 3]), encoding="utf-8")  # valid JSON, non-dict
        monkeypatch.setenv("CLAUDE_CODE_TASK_LIST_ID", "solo-x")
        result = get_task_list(tasks_base_dir=str(base))
        assert result is not None
        assert all(isinstance(t, dict) for t in result), (
            "a non-dict parse ([1,2,3]) must be skipped, not appended"
        )
        assert {t["subject"] for t in result} == {"Real"}
        # Downstream consumer must not crash on the returned list.
        find_feature_task(result)  # raises AttributeError if a non-dict leaked through

    def test_solo_r1_unique_nonallowlisted_in_base_name(self, tmp_path, monkeypatch, pact_context):
        # R2-F3 (R1-UNIQUENESS pin, spec'd by test-engineer): a non-allowlisted
        # but IN-BASE task_list_id must be rejected by is_safe_path_component
        # (R1) BEFORE the path-join. "a b" (space ∉ [A-Za-z0-9_-]) is rejected by
        # R1, but base/"a b" resolves UNDER base so R3's resolve/relative_to
        # anchor PASSES it — only R1 catches it. NON-VACUOUS vs R1 ALONE: revert
        # ONLY the is_safe_path_component guard (R3 intact) -> base/"a b" passes
        # the anchor + exists -> the planted task is read -> non-None -> this
        # FAILS. (NUL / "../escape" would NOT prove this — R3 masks them:
        # resolve() raises ValueError / escapes base, so both R1+R3 catch them.)
        from task_utils import get_task_list
        pact_context(session_id="session-id", team_name="")
        base = tmp_path / "tasks"
        d = base / "a b"
        d.mkdir(parents=True, exist_ok=True)
        (d / "1.json").write_text(
            json.dumps({"id": "1", "subject": "NONALLOWLISTED"}), encoding="utf-8"
        )
        monkeypatch.setenv("CLAUDE_CODE_TASK_LIST_ID", "a b")
        assert get_task_list(tasks_base_dir=str(base)) is None, (
            "a non-allowlisted in-base task_list_id must be rejected by "
            "is_safe_path_component (R1) BEFORE the path-join — R3's anchor "
            "passes it (in-base), so this is the R1-UNIQUE case proving the "
            "guard is load-bearing"
        )


# ---------------------------------------------------------------------------
# find_feature_task
# ---------------------------------------------------------------------------

class TestFindFeatureTask:
    """Tests for find_feature_task() — top-level task identification."""

    def test_finds_feature_task(self):
        from task_utils import find_feature_task
        tasks = [
            {"id": "1", "subject": "Implement auth system", "status": "in_progress"},
            {"id": "2", "subject": "PREPARE: auth", "status": "completed",
             "blockedBy": ["1"]},
        ]
        result = find_feature_task(tasks)
        assert result is not None
        assert result["id"] == "1"

    def test_skips_phase_tasks(self):
        from task_utils import find_feature_task
        tasks = [
            {"id": "1", "subject": "PREPARE: feature", "status": "in_progress"},
            {"id": "2", "subject": "CODE: feature", "status": "pending",
             "blockedBy": ["1"]},
        ]
        result = find_feature_task(tasks)
        assert result is None

    def test_skips_blocked_tasks(self):
        from task_utils import find_feature_task
        tasks = [
            {"id": "1", "subject": "Feature A", "status": "in_progress",
             "blockedBy": ["99"]},
        ]
        result = find_feature_task(tasks)
        assert result is None

    def test_returns_none_for_empty_list(self):
        from task_utils import find_feature_task
        result = find_feature_task([])
        assert result is None

    def test_skips_completed_tasks(self):
        from task_utils import find_feature_task
        tasks = [
            {"id": "1", "subject": "Old feature", "status": "completed"},
        ]
        result = find_feature_task(tasks)
        assert result is None

    def test_finds_pending_feature_task(self):
        from task_utils import find_feature_task
        tasks = [
            {"id": "1", "subject": "New feature", "status": "pending"},
        ]
        result = find_feature_task(tasks)
        assert result is not None
        assert result["id"] == "1"

    def test_skips_review_phase_tasks(self):
        from task_utils import find_feature_task
        tasks = [
            {"id": "1", "subject": "Review: auth PR", "status": "in_progress"},
        ]
        result = find_feature_task(tasks)
        assert result is None

    def test_handles_missing_id(self):
        from task_utils import find_feature_task
        tasks = [
            {"subject": "No ID task", "status": "in_progress"},
        ]
        result = find_feature_task(tasks)
        assert result is None


# ---------------------------------------------------------------------------
# find_current_phase
# ---------------------------------------------------------------------------

class TestFindCurrentPhase:
    """Tests for find_current_phase() — active phase detection."""

    def test_finds_active_phase(self):
        from task_utils import find_current_phase
        tasks = [
            {"id": "1", "subject": "Feature", "status": "in_progress"},
            {"id": "2", "subject": "PREPARE: feature", "status": "completed"},
            {"id": "3", "subject": "CODE: feature", "status": "in_progress"},
        ]
        result = find_current_phase(tasks)
        assert result is not None
        assert result["subject"] == "CODE: feature"

    def test_returns_none_when_no_active_phase(self):
        from task_utils import find_current_phase
        tasks = [
            {"id": "1", "subject": "PREPARE: feature", "status": "completed"},
            {"id": "2", "subject": "CODE: feature", "status": "pending"},
        ]
        result = find_current_phase(tasks)
        assert result is None

    def test_returns_none_for_empty_list(self):
        from task_utils import find_current_phase
        result = find_current_phase([])
        assert result is None

    def test_detects_all_phase_types(self):
        from task_utils import find_current_phase
        for phase in ["PREPARE:", "ARCHITECT:", "CODE:", "TEST:"]:
            tasks = [{"id": "1", "subject": f"{phase} feature", "status": "in_progress"}]
            result = find_current_phase(tasks)
            assert result is not None, f"Failed to detect {phase} phase"

    def test_ignores_non_phase_tasks(self):
        from task_utils import find_current_phase
        tasks = [
            {"id": "1", "subject": "Implement auth", "status": "in_progress"},
        ]
        result = find_current_phase(tasks)
        assert result is None


# ---------------------------------------------------------------------------
# find_active_agents
# ---------------------------------------------------------------------------

class TestFindActiveAgents:
    """Tests for find_active_agents() — agent task filtering."""

    def test_finds_active_agents(self):
        from task_utils import find_active_agents
        tasks = [
            {"id": "1", "subject": "backend-coder: implement auth",
             "status": "in_progress"},
            {"id": "2", "subject": "test-engineer: write tests",
             "status": "in_progress"},
        ]
        result = find_active_agents(tasks)
        assert len(result) == 2

    def test_excludes_completed_agents(self):
        from task_utils import find_active_agents
        tasks = [
            {"id": "1", "subject": "backend-coder: implement auth",
             "status": "completed"},
        ]
        result = find_active_agents(tasks)
        assert result == []

    def test_excludes_non_agent_tasks(self):
        from task_utils import find_active_agents
        tasks = [
            {"id": "1", "subject": "Feature task", "status": "in_progress"},
            {"id": "2", "subject": "CODE: feature", "status": "in_progress"},
        ]
        result = find_active_agents(tasks)
        assert result == []

    def test_returns_empty_for_empty_list(self):
        from task_utils import find_active_agents
        result = find_active_agents([])
        assert result == []

    def test_detects_all_agent_types(self):
        from task_utils import find_active_agents
        agent_types = [
            "preparer", "architect", "backend-coder",
            "frontend-coder", "database-engineer",
            "devops-engineer", "n8n", "test-engineer",
            "security-engineer", "qa-engineer", "secretary",
        ]
        tasks = [
            {"id": str(i), "subject": f"{agent}: task {i}",
             "status": "in_progress"}
            for i, agent in enumerate(agent_types)
        ]
        result = find_active_agents(tasks)
        assert len(result) == len(agent_types)

    def test_case_insensitive_matching(self):
        from task_utils import find_active_agents
        tasks = [
            {"id": "1", "subject": "Backend-Coder: task",
             "status": "in_progress"},
        ]
        result = find_active_agents(tasks)
        assert len(result) == 1


# ---------------------------------------------------------------------------
# find_blockers
# ---------------------------------------------------------------------------

class TestFindBlockers:
    """Tests for find_blockers() — blocker/algedonic task detection."""

    def test_finds_blocker_tasks(self):
        from task_utils import find_blockers
        tasks = [
            {"id": "1", "subject": "BLOCKER: missing API",
             "status": "pending",
             "metadata": {"type": "blocker"}},
        ]
        result = find_blockers(tasks)
        assert len(result) == 1

    def test_finds_algedonic_tasks(self):
        from task_utils import find_blockers
        tasks = [
            {"id": "1", "subject": "HALT: security issue",
             "status": "pending",
             "metadata": {"type": "algedonic"}},
        ]
        result = find_blockers(tasks)
        assert len(result) == 1

    def test_excludes_completed_blockers(self):
        from task_utils import find_blockers
        tasks = [
            {"id": "1", "subject": "BLOCKER: resolved",
             "status": "completed",
             "metadata": {"type": "blocker"}},
        ]
        result = find_blockers(tasks)
        assert result == []

    def test_excludes_normal_tasks(self):
        from task_utils import find_blockers
        tasks = [
            {"id": "1", "subject": "Regular task", "status": "pending",
             "metadata": {}},
        ]
        result = find_blockers(tasks)
        assert result == []

    def test_handles_missing_metadata(self):
        from task_utils import find_blockers
        tasks = [
            {"id": "1", "subject": "Task without metadata", "status": "pending"},
        ]
        result = find_blockers(tasks)
        assert result == []

    def test_returns_empty_for_empty_list(self):
        from task_utils import find_blockers
        result = find_blockers([])
        assert result == []

    def test_multiple_blockers(self):
        from task_utils import find_blockers
        tasks = [
            {"id": "1", "subject": "BLOCKER: A", "status": "pending",
             "metadata": {"type": "blocker"}},
            {"id": "2", "subject": "HALT: B", "status": "in_progress",
             "metadata": {"type": "algedonic"}},
            {"id": "3", "subject": "BLOCKER: resolved", "status": "completed",
             "metadata": {"type": "blocker"}},
        ]
        result = find_blockers(tasks)
        assert len(result) == 2


# ---------------------------------------------------------------------------
# read_task_json — M2 NUL-byte advisory-suppression DoS regression
# ---------------------------------------------------------------------------

class TestReadTaskJsonNulByteSafety:
    """M2 (security #38): read_task_json must NOT propagate a ValueError from the
    task-file stat (exists() raises 'embedded null byte' on a NUL-containing
    path). Uncaught, it propagates to a caller's catch-all — in the lifecycle
    gate it skips rule enforcement for the turn (advisory-suppression DoS). The
    fix catches ValueError and degrades to the fail-open {}.

    NOTE: exists()'s NUL behavior is Python-VERSION-DEPENDENT — CPython 3.14's
    exists() returns False on a NUL path (open()/read_text() is the raiser
    there), while other/platform Pythons raise ValueError from exists() itself.
    The monkeypatch test FORCES the raising behavior so the catch is exercised
    DETERMINISTICALLY regardless of the runner's Python; the plain-input test is
    version-tolerant (never-raises either way).
    """

    def test_value_error_from_stat_degrades_to_empty(self, tmp_path, monkeypatch):
        from task_utils import read_task_json
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        # Force the vulnerable-platform behavior, but CONDITIONALLY — raise only
        # for the target task file (path contains the sentinel task_id), leaving
        # pytest's own Path.exists() calls intact. A global always-raise breaks
        # the test runner itself; a clean RED-on-revert needs this narrow scope.
        _real_exists = Path.exists

        def _raise_for_task_file(self):
            if "m2-sentinel-task" in str(self):
                raise ValueError("embedded null byte")
            return _real_exists(self)

        monkeypatch.setattr(Path, "exists", _raise_for_task_file)
        result = read_task_json("m2-sentinel-task", "test-team")
        assert result == {}, (
            "a ValueError from the task-file stat must degrade to {} (fail-open) "
            "rather than propagate — else the lifecycle gate's rule enforcement "
            "is suppressed for the turn (advisory-suppression DoS)"
        )

    def test_nul_byte_task_id_never_raises(self, tmp_path, monkeypatch):
        # Version-tolerant smoke: on a Python whose exists() raises on NUL the
        # catch returns {}; on 3.14 (exists() returns False) the loop falls
        # through to {} naturally. Either way read_task_json never raises.
        from task_utils import read_task_json
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        assert read_task_json("12\x00bad", "test-team") == {}
        assert read_task_json("\x00", "team", tasks_base_dir=str(tmp_path)) == {}


# ---------------------------------------------------------------------------
# read_task_json — bounded containment parity (team_name guards 1+2)
# ---------------------------------------------------------------------------

class TestReadTaskJsonContainmentParity:
    """read_task_json gains the 2-of-5 sibling-reader guards that apply to a
    single-named-file reader: (1) is_safe_path_component(team_name) and (2)
    resolve()+relative_to(base) containment. The glob-result hygiene guards
    (per-file is_symlink / dotfile skip / isinstance(dict)) are correctly
    ABSENT — read_task_json reads ONE named file, it never globs.
    """

    def test_legit_team_dir_still_read(self, tmp_path):
        # Happy path preserved: a legit team_name + real dir is read unchanged.
        from task_utils import read_task_json
        base = tmp_path / "tasks"
        tdir = base / "pact-legit-team"
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "5.json").write_text(
            json.dumps({"id": "5", "subject": "Real"}), encoding="utf-8"
        )
        result = read_task_json("5", "pact-legit-team", tasks_base_dir=str(base))
        assert result.get("subject") == "Real"

    def test_symlink_team_dir_escaping_base_rejected(self, tmp_path):
        # Guard (2): a safe-NAMED team dir that is a SYMLINK escaping the base
        # must be rejected by resolve()/relative_to -> falls through to bare
        # base -> {}. NON-VACUOUS: without the guard, exists() follows the
        # symlink and reads the planted out-of-base secret.
        from task_utils import read_task_json
        base = tmp_path / "tasks"
        base.mkdir(parents=True, exist_ok=True)
        outside = tmp_path / "escapedir"
        outside.mkdir()
        (outside / "7.json").write_text(
            json.dumps({"id": "7", "subject": "LEAKED"}), encoding="utf-8"
        )
        (base / "evil-team").symlink_to(outside, target_is_directory=True)
        result = read_task_json("7", "evil-team", tasks_base_dir=str(base))
        assert result == {}, (
            "a team dir that is a symlink escaping the base must be rejected by "
            "the resolve()/relative_to containment (without it, exists() follows "
            "the symlink and reads the out-of-base secret -> LEAKED)"
        )

    def test_unsafe_team_name_falls_through_to_bare_base(self, tmp_path):
        # Guard (1): an is_safe_path_component-failing team_name (here a slash
        # name that stays UNDER base, so guard (2) alone would NOT catch it)
        # must skip the team dir and fall through to the bare-base read.
        # NON-VACUOUS for guard (1) specifically: without it, base/"sub/evil" is
        # under base (guard 2 passes) and read_task_json reads NESTED.
        from task_utils import read_task_json
        base = tmp_path / "tasks"
        nested = base / "sub" / "evil"
        nested.mkdir(parents=True, exist_ok=True)
        (nested / "3.json").write_text(
            json.dumps({"id": "3", "subject": "NESTED"}), encoding="utf-8"
        )
        # bare base has no 3.json -> guard (1) skip -> fall-through yields {}
        result = read_task_json("3", "sub/evil", tasks_base_dir=str(base))
        assert result == {}, (
            "an unsafe (multi-segment) team_name must be rejected by "
            "is_safe_path_component and skip the team dir -> bare-base fall-through"
        )

    def test_mixed_case_team_name_resolves_under_lowercased_dir(self, tmp_path):
        # Case-fold convergence: read_task_json lowercases team_name BEFORE the
        # safe-path check + path join, so a mixed-case team_name resolves the
        # task under the LOWERCASED team dir — matching the marker SSOT
        # (agent_handoff_marker._resolve_marker_target), which also lowercases.
        # The on-disk dir is the lowercased name; the lookup uses the mixed-case
        # form and must still find the task.
        #
        # NON-VACUITY: without the .lower() the lookup targets the mixed-case dir
        # name, which does not exist on a case-sensitive filesystem -> the team
        # dir is skipped -> fall-through to the bare base (no task file there) ->
        # {}. Reverting the case-fold flips this RED. (Verified by revert.)
        #
        # CASE-SENSITIVITY GUARD: on a case-INSENSITIVE filesystem (macOS APFS
        # default), the OS itself bridges "Session-..." -> "session-..." on disk,
        # so the regression is unobservable there (the test would false-green
        # even with the .lower() removed). Skip unless the tmp filesystem is
        # genuinely case-sensitive, so the assertion is coupled to the case-fold
        # rather than to OS path semantics. Linux CI is case-sensitive.
        from task_utils import read_task_json
        probe_lower = tmp_path / "casefs_probe"
        probe_lower.mkdir()
        if (tmp_path / "CASEFS_PROBE").exists():
            pytest.skip(
                "case-insensitive filesystem (e.g. macOS APFS) cannot observe "
                "the case-fold regression — the OS bridges the case difference"
            )
        base = tmp_path / "tasks"
        lowered_dir = base / "session-deadbeef"
        lowered_dir.mkdir(parents=True, exist_ok=True)
        (lowered_dir / "5.json").write_text(
            json.dumps({"id": "5", "subject": "CaseFolded"}), encoding="utf-8"
        )
        result = read_task_json(
            "5", "Session-DEADBEEF", tasks_base_dir=str(base)
        )
        assert result.get("subject") == "CaseFolded", (
            "a mixed-case team_name must resolve under the lowercased team dir "
            "(read_task_json .lower()s before the join, converging with the "
            "marker SSOT). Without the case-fold the lookup targets the "
            "mixed-case dir name, misses on a case-sensitive FS, and falls "
            "through to the bare base -> {}."
        )


class TestReadTaskJsonResolverEnvSet:
    """#926 remediation (was F2/Future, folded in): read_task_json's
    tasks_base_dir=None resolver-derivation must resolve under a non-default
    CLAUDE_CONFIG_DIR (get_claude_config_dir()/"tasks"). The containment-parity
    tests inject tasks_base_dir= (correct -- they test the defense); the existing
    no-base tests run env-UNSET. This covers the env-SET resolver path.

    NON-VACUITY: Path.home is redirected to a SEPARATE EMPTY dir, so a revert of
    the resolver call (back to Path.home()/".claude"/"tasks") reads the empty home
    -> file absent -> {} -> the positive assertion FAILS behaviorally.
    """

    def test_resolves_task_under_relocated_config(self, tmp_path, monkeypatch):
        from task_utils import read_task_json

        config_dir = tmp_path / "config"
        team_dir = config_dir / "tasks" / "pact-relocated"
        team_dir.mkdir(parents=True, exist_ok=True)
        (team_dir / "7.json").write_text(
            json.dumps({"id": "7", "subject": "relocated task"}), encoding="utf-8")
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))

        # tasks_base_dir=None -> exercises get_claude_config_dir()/"tasks".
        assert read_task_json("7", "pact-relocated").get("subject") == "relocated task"

    def test_absent_task_under_relocated_config_returns_empty(self, tmp_path, monkeypatch):
        # Complement so the positive isn't trivially always-truthy.
        from task_utils import read_task_json

        config_dir = tmp_path / "config"
        (config_dir / "tasks" / "pact-relocated").mkdir(parents=True, exist_ok=True)
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: fake_home)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))

        assert read_task_json("999", "pact-relocated") == {}


class TestReadTaskJsonBaseFallback:
    """`base_fallback=False` confines the read to the named store: a file at
    the bare base directory is never returned for a named team. The default
    keeps the bare-base fallback for every existing caller."""

    def _bare_base_only(self, tmp_path):
        base = tmp_path / "tasks"
        (base / "team-a").mkdir(parents=True)
        (base / "5.json").write_text(
            json.dumps({"id": "5", "subject": "BARE"}), encoding="utf-8"
        )
        return base

    def test_default_still_reads_the_bare_base(self, tmp_path):
        from task_utils import read_task_json
        base = self._bare_base_only(tmp_path)
        result = read_task_json("5", "team-a", tasks_base_dir=str(base))
        assert result.get("subject") == "BARE"

    def test_no_fallback_returns_empty_for_a_named_store(self, tmp_path):
        from task_utils import read_task_json
        base = self._bare_base_only(tmp_path)
        result = read_task_json(
            "5", "team-a", tasks_base_dir=str(base), base_fallback=False
        )
        assert result == {}

    def test_no_fallback_still_reads_the_named_store(self, tmp_path):
        from task_utils import read_task_json
        base = self._bare_base_only(tmp_path)
        (base / "team-a" / "5.json").write_text(
            json.dumps({"id": "5", "subject": "OWN"}), encoding="utf-8"
        )
        result = read_task_json(
            "5", "team-a", tasks_base_dir=str(base), base_fallback=False
        )
        assert result.get("subject") == "OWN"


@pytest.mark.parametrize("body", ["[1]", '"text"', "7", "null", "true"])
def test_read_task_json_returns_empty_for_a_non_object_file(tmp_path, body):
    """A task file holding valid JSON that is not an object reads as no task
    ({}), the same as a missing or malformed file, so a caller's .get()
    never meets a list or a scalar."""
    from task_utils import read_task_json

    team_dir = tmp_path / "team-a"
    team_dir.mkdir()
    (team_dir / "7.json").write_text(body, encoding="utf-8")
    assert read_task_json("7", "team-a", tasks_base_dir=str(tmp_path)) == {}


# --- shared blocker reachability -------------------------------------------


def _evaluate_blockers(task, base, *, added=None, done=frozenset()):
    from task_utils import open_blocker_ids

    return open_blocker_ids(
        task,
        "team-a",
        added=added,
        done=done,
        tasks_base_dir=str(base),
    )


def test_blockers_distinguish_open_completed_and_drained_missing(tmp_path):
    team = tmp_path / "team-a"
    team.mkdir()
    (team / "1.json").write_text(json.dumps({"status": "in_progress"}))
    (team / "2.json").write_text(json.dumps({"status": "completed"}))
    result = _evaluate_blockers({"blockedBy": [1, "2", "3", "1"]}, tmp_path)
    assert result.open_ids == ("1",)
    assert result.unknown_ids == ()


def test_added_missing_blocker_is_closed_like_an_existing_one(tmp_path):
    """A blocker with no task file is closed whether it came through
    addBlockedBy or was already in blockedBy, so the lifecycle gate (which
    passes the added list) and the watcher (which does not) agree."""
    team = tmp_path / "team-a"
    team.mkdir()
    for task, added in (({}, ["9"]), ({"blockedBy": ["9"]}, None)):
        result = _evaluate_blockers(task, tmp_path, added=added)
        assert result.open_ids == ()
        assert result.unknown_ids == ()
    (team / "9.json").write_text("{torn", encoding="utf-8")
    result = _evaluate_blockers({}, tmp_path, added=["9"])
    assert result.unknown_ids == ("9",)


def test_corrupt_or_non_object_existing_blocker_is_unknown(tmp_path):
    team = tmp_path / "team-a"
    team.mkdir()
    (team / "1.json").write_text("{bad", encoding="utf-8")
    (team / "2.json").write_text("[]", encoding="utf-8")
    result = _evaluate_blockers({"blockedBy": ["1", "2"]}, tmp_path)
    assert result.open_ids == ()
    assert result.unknown_ids == ("1", "2")


def test_symlinked_blocker_is_unknown_without_reading_its_target(tmp_path):
    team = tmp_path / "team-a"
    team.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"status": "completed"}), encoding="utf-8")
    (team / "1.json").symlink_to(outside)
    result = _evaluate_blockers({"blockedBy": ["1"]}, tmp_path)
    assert result.open_ids == ()
    assert result.unknown_ids == ("1",)


def test_unsafe_store_path_makes_every_blocker_unknown(tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (tmp_path / "team-a").symlink_to(outside, target_is_directory=True)
    result = _evaluate_blockers(
        {"blockedBy": ["1"]}, tmp_path, added=["2"]
    )
    assert result.open_ids == ()
    assert result.unknown_ids == ("1", "2")


def test_large_valid_blocker_is_read(tmp_path):
    team = tmp_path / "team-a"
    team.mkdir()
    (team / "1.json").write_text(
        json.dumps(
            {"status": "in_progress", "padding": "x" * (2 * 1024 * 1024)}
        ),
        encoding="utf-8",
    )

    result = _evaluate_blockers({"blockedBy": ["1"]}, tmp_path)

    assert result.open_ids == ("1",)
    assert result.unknown_ids == ()


def test_oversized_blocker_is_unknown(tmp_path, monkeypatch):
    import task_utils

    monkeypatch.setattr(task_utils, "TASK_FILE_MAX_BYTES", 1024 * 1024)
    team = tmp_path / "team-a"
    team.mkdir()
    (team / "1.json").write_text(
        json.dumps({"status": "in_progress", "padding": "x" * (1024 * 1024)}),
        encoding="utf-8",
    )

    result = _evaluate_blockers({"blockedBy": ["1"]}, tmp_path)

    assert result.open_ids == ()
    assert result.unknown_ids == ("1",)


@pytest.mark.parametrize("blocker_id", ["..", "/", "\\"])
def test_blocker_id_that_sanitizes_to_empty_is_unknown(tmp_path, blocker_id):
    """An id made only of separators and ".." segments sanitizes to nothing,
    so no file can be looked up for it: it is unknown, never read as
    drained-missing."""
    (tmp_path / "team-a").mkdir()
    result = _evaluate_blockers({"blockedBy": [blocker_id]}, tmp_path)
    assert result.open_ids == ()
    assert result.unknown_ids == (blocker_id,)


def test_blocker_path_that_is_a_directory_is_unknown(tmp_path):
    """The reader returns no bytes for a directory where the blocker file
    should be, and no bytes is unknown, never drained-missing (closed)."""
    team = tmp_path / "team-a"
    team.mkdir()
    (team / "1.json").mkdir()
    result = _evaluate_blockers({"blockedBy": ["1"]}, tmp_path)
    assert result.open_ids == ()
    assert result.unknown_ids == ("1",)


@pytest.mark.parametrize(
    "status,open_ids",
    [("deleted", ()), ("completed", ()), ("pending", ("1",)), ("in_progress", ("1",))],
)
def test_deleted_blocker_record_is_closed(tmp_path, status, open_ids):
    """A blocker record that still exists with status deleted gates nothing,
    like a completed one; a live one stays open."""
    import json
    from task_utils import open_blocker_ids

    team = tmp_path / "team-a"
    team.mkdir()
    (team / "1.json").write_text(json.dumps({"id": "1", "status": status}))
    evaluation = open_blocker_ids(
        {"blockedBy": ["1"]}, "team-a", tasks_base_dir=str(tmp_path)
    )
    assert evaluation.open_ids == open_ids
    assert evaluation.unknown_ids == ()


def test_one_task_id_normaliser_serves_the_evaluator_and_the_lifecycle_gate():
    import task_lifecycle_gate
    import task_utils
    from shared.task_utils import normalize_task_id

    assert task_lifecycle_gate._norm_id is normalize_task_id
    assert not hasattr(task_utils, "_blocker_id")
    assert [normalize_task_id(v) for v in (7, " 7 ", True, None, "")] == [
        "7", "7", "", "", "",
    ]


# Nested far past what the JSON parser will descend: json.loads raises
# RecursionError on it, which is not a ValueError.
_TOO_DEEP_JSON = '{"a":' * 100_000 + "1" + "}" * 100_000


def test_team_task_iteration_skips_a_file_nested_too_deep_to_parse(tmp_path):
    """One such file is skipped like an unparseable one; the other tasks in
    the directory are still yielded and nothing raises into the caller."""
    import json
    from task_utils import iter_team_task_jsons

    team = tmp_path / "team-a"
    team.mkdir()
    for name in ("1", "3"):
        (team / f"{name}.json").write_text(json.dumps({"id": name}))
    (team / "2.json").write_text(_TOO_DEEP_JSON)
    with pytest.raises(RecursionError):
        json.loads(_TOO_DEEP_JSON)
    found = iter_team_task_jsons("team-a", tasks_base_dir=str(tmp_path))
    assert sorted(task["id"] for task in found) == ["1", "3"]


def test_read_task_json_reads_a_file_nested_too_deep_as_no_task(tmp_path):
    from task_utils import read_task_json

    team = tmp_path / "team-a"
    team.mkdir()
    (team / "2.json").write_text(_TOO_DEEP_JSON)
    assert read_task_json("2", "team-a", tasks_base_dir=str(tmp_path)) == {}


def test_solo_task_list_skips_a_file_nested_too_deep_to_parse(
    tmp_path, monkeypatch, pact_context
):
    """The solo-session listing keeps its other tasks; one such file must
    not turn the whole list into None."""
    from task_utils import get_task_list

    pact_context(session_id="test-session", team_name="")
    monkeypatch.delenv("CLAUDE_CODE_TASK_LIST_ID", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    tasks_dir = tmp_path / ".claude" / "tasks" / "test-session"
    tasks_dir.mkdir(parents=True)
    write_task(tasks_dir, "1", {"subject": "Good task", "status": "pending"})
    (tasks_dir / "2.json").write_text(_TOO_DEEP_JSON)
    (tasks_dir / "3.json").write_bytes(b"\x00\xff")
    result = get_task_list()
    assert result is not None and [task["id"] for task in result] == ["1"]


def _mixed_team_dir(tmp_path):
    """One team directory holding every kind of task file the iterator must
    tell apart. Returns (team dir, {stem: bytes} of the files it must yield)."""
    team = tmp_path / "team-a"
    team.mkdir()
    yielded = {
        "1": json.dumps({"id": "1"}).encode(),
        "2": json.dumps({"id": "2", "status": "pending"}).encode(),
        "cut": b'{"id": "cut", "sta',
        "empty": b"",
        "bytes": b"\x00\xff",
        "list": b"[1, 2, 3]",
        "deep": _TOO_DEEP_JSON.encode(),
    }
    for stem, raw in yielded.items():
        (team / f"{stem}.json").write_bytes(raw)
    (team / ".hidden.json").write_text(json.dumps({"id": "hidden"}))
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"id": "outside"}))
    (team / "link.json").symlink_to(outside)
    (team / "notes.txt").write_text("not a task file")
    return team, yielded


def test_task_file_iteration_yields_each_file_once_with_its_raw_bytes(
    tmp_path, monkeypatch
):
    """Every regular *.json file is opened once and yielded as (stem, bytes),
    parseable or not; a dotfile, a symlink and a non-JSON name are not."""
    import task_utils
    from task_utils import iter_team_task_files

    team, yielded = _mixed_team_dir(tmp_path)
    opened = []
    real_read = task_utils.read_regular_bytes

    def counting(path, root, **kwargs):
        opened.append(Path(path).name)
        return real_read(path, root, **kwargs)

    monkeypatch.setattr(task_utils, "read_regular_bytes", counting)
    found = list(iter_team_task_files("team-a", tasks_base_dir=str(tmp_path)))
    assert dict(found) == yielded
    assert len(found) == len(yielded)
    assert sorted(opened) == sorted(f"{stem}.json" for stem in yielded)


@pytest.mark.parametrize(
    "raw",
    [None, b"", b'{"id": "cut", "sta', b"\x00\xff", b'{"id": "\xff"}', b"[1, 2, 3]",
     b'"text"', b"7", _TOO_DEEP_JSON.encode()],
    ids=["none", "empty", "cut-short", "not-utf8", "object-with-a-non-utf8-byte",
         "list", "string", "number", "too-deep"],
)
def test_parse_task_bytes_reads_anything_but_a_json_object_as_no_task(raw):
    from task_utils import parse_task_bytes

    assert parse_task_bytes(raw) is None


def test_parse_task_bytes_returns_the_task_object():
    from task_utils import parse_task_bytes

    assert parse_task_bytes('{"id": "7", "subject": "é"}'.encode()) == {
        "id": "7", "subject": "é",
    }
    assert parse_task_bytes(b"{}") == {}


def test_task_file_that_cannot_be_read_is_yielded_as_present_without_bytes(
    tmp_path, monkeypatch
):
    """A read error other than not-found yields (stem, None): present and
    unreadable. It does not end the iteration or hide the file."""
    import task_utils
    from task_utils import iter_team_task_files, iter_team_task_jsons

    team = tmp_path / "team-a"
    team.mkdir()
    for name in ("1", "2", "3"):
        (team / f"{name}.json").write_text(json.dumps({"id": name}))
    real_read = task_utils.read_regular_bytes

    def denied(path, root, **kwargs):
        if Path(path).name == "2.json":
            raise PermissionError(13, "denied")
        return real_read(path, root, **kwargs)

    monkeypatch.setattr(task_utils, "read_regular_bytes", denied)
    found = dict(iter_team_task_files("team-a", tasks_base_dir=str(tmp_path)))
    assert set(found) == {"1", "2", "3"}
    assert found["2"] is None and found["1"] is not None
    tasks = iter_team_task_jsons("team-a", tasks_base_dir=str(tmp_path))
    assert sorted(task["id"] for task in tasks) == ["1", "3"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
def test_task_file_without_read_permission_is_yielded_without_bytes(tmp_path):
    """The same through the real filesystem: a mode-000 task file."""
    from task_utils import iter_team_task_files

    team = tmp_path / "team-a"
    team.mkdir()
    (team / "1.json").write_text(json.dumps({"id": "1"}))
    locked = team / "2.json"
    locked.write_text(json.dumps({"id": "2"}))
    locked.chmod(0)
    try:
        found = dict(iter_team_task_files("team-a", tasks_base_dir=str(tmp_path)))
    finally:
        locked.chmod(0o600)
    assert found == {"1": json.dumps({"id": "1"}).encode(), "2": None}


def test_task_file_gone_before_it_is_read_is_not_yielded(tmp_path, monkeypatch):
    """A file deleted between the listing and the read is a deleted task."""
    from task_utils import iter_team_task_files

    team = tmp_path / "team-a"
    team.mkdir()
    for name in ("1", "2"):
        (team / f"{name}.json").write_text(json.dumps({"id": name}))
    import task_utils

    real_read = task_utils.read_regular_bytes

    def vanish(path, root, **kwargs):
        if Path(path).name == "2.json":
            Path(path).unlink()
        return real_read(path, root, **kwargs)

    monkeypatch.setattr(task_utils, "read_regular_bytes", vanish)
    found = dict(iter_team_task_files("team-a", tasks_base_dir=str(tmp_path)))
    assert set(found) == {"1"}


def test_task_file_that_is_no_regular_file_is_yielded_without_bytes(tmp_path):
    """A FIFO is never opened for reading, so it cannot hold the caller; it
    and a directory named like a task file are present and unreadable."""
    from task_utils import iter_team_task_files

    team = tmp_path / "team-a"
    team.mkdir()
    (team / "1.json").write_text(json.dumps({"id": "1"}))
    os.mkfifo(team / "2.json")
    (team / "3.json").mkdir()
    found = dict(iter_team_task_files("team-a", tasks_base_dir=str(tmp_path)))
    assert found == {"1": json.dumps({"id": "1"}).encode(), "2": None, "3": None}


def test_task_file_over_the_read_bound_is_yielded_without_bytes(tmp_path, monkeypatch):
    """The bound the watcher uses: a file one byte over it is present and
    unreadable, a file exactly at it is read whole."""
    import task_utils
    from task_utils import iter_team_task_files

    team = tmp_path / "team-a"
    team.mkdir()
    (team / "1.json").write_bytes(b"x" * 16)
    (team / "2.json").write_bytes(b"x" * 17)
    monkeypatch.setattr(task_utils, "TASK_FILE_MAX_BYTES", 16)
    found = dict(iter_team_task_files("team-a", tasks_base_dir=str(tmp_path)))
    assert found == {"1": b"x" * 16, "2": None}
    assert task_utils.TASK_FILE_MAX_BYTES == 16


def test_task_file_read_bound_is_the_watchers():
    import task_utils

    assert task_utils.TASK_FILE_MAX_BYTES == 64 * 1024 * 1024


def test_regular_file_bytes_are_returned_undecoded(tmp_path):
    """read_regular_bytes hands back the bytes as they are; read_regular_file
    is the same read decoded, and refuses bytes that are not UTF-8."""
    from task_utils import read_regular_bytes, read_regular_file

    (tmp_path / "a").write_bytes(b"\x00\xff")
    (tmp_path / "b").write_bytes("é".encode())
    os.mkfifo(tmp_path / "c")
    assert read_regular_bytes(tmp_path / "a", tmp_path) == b"\x00\xff"
    assert read_regular_bytes(tmp_path / "b", tmp_path, max_bytes=2) == "é".encode()
    assert read_regular_bytes(tmp_path / "c", tmp_path) is None
    assert read_regular_file(tmp_path / "b", tmp_path) == "é"
    assert read_regular_file(tmp_path / "c", tmp_path) is None
    with pytest.raises(ValueError):
        read_regular_file(tmp_path / "a", tmp_path)
    with pytest.raises(ValueError):
        read_regular_bytes(tmp_path / "b", tmp_path, max_bytes=1)


def test_task_file_iteration_yields_nothing_for_an_unsafe_or_missing_team(tmp_path):
    from task_utils import iter_team_task_files

    (tmp_path / "team-a").mkdir()
    for team in ("../team-a", "no-such-team", "", None):
        assert list(iter_team_task_files(team, tasks_base_dir=str(tmp_path))) == []


def test_team_task_jsons_yield_the_parseable_objects_of_a_mixed_directory(tmp_path):
    """iter_team_task_jsons over the same directory: exactly the task
    objects, with every other file skipped."""
    from task_utils import iter_team_task_jsons

    _mixed_team_dir(tmp_path)
    tasks = list(iter_team_task_jsons("team-a", tasks_base_dir=str(tmp_path)))
    assert sorted(tasks, key=lambda task: task["id"]) == [
        {"id": "1"}, {"id": "2", "status": "pending"},
    ]


def test_team_task_iteration_skips_a_file_that_is_not_utf8(tmp_path):
    """One undecodable file is skipped like an unparseable one; it does not
    end the iteration or raise into the hook that called it."""
    import json
    from task_utils import iter_team_task_jsons

    team = tmp_path / "team-a"
    team.mkdir()
    for name in ("1", "3"):
        (team / f"{name}.json").write_text(json.dumps({"id": name}))
    (team / "2.json").write_bytes(b"\x00\xff")
    found = iter_team_task_jsons("team-a", tasks_base_dir=str(tmp_path))
    assert sorted(task["id"] for task in found) == ["1", "3"]
