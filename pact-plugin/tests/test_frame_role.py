"""
Location: pact-plugin/tests/test_frame_role.py
Summary: Unit tests for hooks/shared/frame_role.py, the frame classifier and
deferral report the two agent_handoff emit paths share when a fire arrives
before the session context is persisted.
"""

import json

import pytest

from shared.failure_log import read_failures
import shared.pact_context as pact_context
from shared.frame_role import (
    DEFERRAL_CLASSIFICATION,
    FRAME_LEAD,
    FRAME_TEAMMATE,
    FRAME_UNKNOWN,
    REASON_SESSION_CONTEXT_MISSING,
    REASON_SESSION_CONTEXT_NO_PROJECT_DIR,
    classify_frame,
    deferral_line,
    is_pact_specialist_type,
    note_deferral,
    unavailable_reason,
)
from shared.paths import get_claude_config_dir

SID = "aaaaaaaa-1111-2222-3333-444444444444"


def _seed_team_config(lead_session_id: str) -> None:
    team = get_claude_config_dir() / "teams" / "session-frame"
    team.mkdir(parents=True)
    (team / "config.json").write_text(
        json.dumps({"leadSessionId": lead_session_id}), encoding="utf-8"
    )


class TestClassifyFrame:
    def test_lead_agent_type_is_lead(self):
        assert classify_frame({"agent_type": "PACT:pact-orchestrator"}) == FRAME_LEAD

    @pytest.mark.parametrize(
        "agent_type", [" pact-orchestrator ", "PACT:pact-orchestrator\n"]
    )
    def test_padded_lead_agent_type_is_lead(self, agent_type):
        """A lead spelling with surrounding whitespace is a lead, not a
        teammate: is_pact_specialist_type strips it and would otherwise
        match the pact- prefix."""
        assert classify_frame({"agent_type": agent_type}) == FRAME_LEAD

    def test_session_matching_a_team_lead_is_lead(self):
        _seed_team_config(SID)
        assert classify_frame({"session_id": SID, "teammate_name": "x"}) == FRAME_LEAD

    @pytest.mark.parametrize("agent_type", ["architect", "pact-architect"])
    def test_non_lead_agent_type_is_teammate_even_when_the_team_scan_matches(
            self, agent_type):
        """An in-process teammate (member name) or a separate-process one
        (pact-<specialist>) is a teammate, though its session_id is the team's
        leadSessionId: the agent_type check runs before the team scan."""
        _seed_team_config(SID)
        frame = {"agent_type": agent_type, "session_id": SID, "teammate_name": "x"}
        assert classify_frame(frame) == FRAME_TEAMMATE

    @pytest.mark.parametrize("agent_type", ["Explore", "general-purpose"])
    def test_non_pact_agent_type_without_teammate_name_is_unknown(self, agent_type):
        """A non-PACT Agent-tool subagent in a plain session is no PACT frame;
        a team-scan match does not make it one either."""
        assert classify_frame({"agent_type": agent_type}) == FRAME_UNKNOWN
        _seed_team_config(SID)
        assert classify_frame({"agent_type": agent_type, "session_id": SID}) == FRAME_UNKNOWN

    @pytest.mark.parametrize(
        "agent_type", ["pact-architect", "PACT:pact-architect", "pact-test-engineer"]
    )
    def test_pact_specialist_agent_type_alone_is_teammate(self, agent_type):
        assert classify_frame({"agent_type": agent_type}) == FRAME_TEAMMATE

    @pytest.mark.parametrize("agent_type", ["other:pact-x", "a:b:pact-x"])
    def test_foreign_qualified_pact_name_without_teammate_name_is_unknown(
            self, agent_type):
        """Only a bare pact-<name> or PACT:pact-<name> names a PACT
        specialist; another plugin's pact-<name> agent is no PACT frame."""
        assert classify_frame({"agent_type": agent_type}) == FRAME_UNKNOWN

    def test_non_pact_agent_type_with_teammate_name_is_teammate(self):
        """An in-process teammate's agent_type is its member name; its
        teammate_name marks it, though its session matches the team's lead."""
        _seed_team_config(SID)
        frame = {"agent_type": "preparer", "teammate_name": "preparer", "session_id": SID}
        assert classify_frame(frame) == FRAME_TEAMMATE

    def test_blank_agent_type_falls_through_to_the_team_scan(self):
        _seed_team_config(SID)
        assert classify_frame({"agent_type": "  ", "session_id": SID}) == FRAME_LEAD

    def test_session_matching_no_team_with_teammate_name_is_teammate(self):
        _seed_team_config("some-other-session")
        assert classify_frame({"session_id": SID, "teammate_name": "x"}) == FRAME_TEAMMATE

    def test_blank_teammate_name_and_no_lead_signal_is_unknown(self):
        assert classify_frame({"session_id": SID, "teammate_name": "  "}) == FRAME_UNKNOWN

    def test_hostile_input_never_raises(self):
        assert classify_frame(None) == FRAME_UNKNOWN  # type: ignore[arg-type]
        assert classify_frame({"agent_type": ["list"], "session_id": 5}) == FRAME_UNKNOWN


class TestIsPactSpecialistType:
    @pytest.mark.parametrize(
        "agent_type", ["pact-architect", "PACT:pact-architect", " pact-x "]
    )
    def test_bare_or_pact_qualified_name_is_a_specialist(self, agent_type):
        assert is_pact_specialist_type(agent_type) is True

    @pytest.mark.parametrize("agent_type", [
        "other:pact-x", "a:b:pact-x", "pact:pact-x", "PACT:a:pact-x",
        "pact-x:y", "PACT:pact-x:y",
        "PACT:architect", "architect", "", None, 5,
    ])
    def test_other_qualifiers_and_names_are_not(self, agent_type):
        assert is_pact_specialist_type(agent_type) is False


def _cached_context(monkeypatch, **fields):
    context = {"team_name": "", "session_id": "", "project_dir": ""}
    context.update(fields)
    monkeypatch.setattr(pact_context, "_cache", context)


class TestUnavailableReason:
    def test_no_context_loaded_is_missing(self, monkeypatch):
        _cached_context(monkeypatch)
        assert unavailable_reason() == REASON_SESSION_CONTEXT_MISSING

    def test_loaded_context_without_project_dir_is_no_project_dir(self, monkeypatch):
        _cached_context(monkeypatch, team_name="t", session_id=SID)
        assert unavailable_reason() == REASON_SESSION_CONTEXT_NO_PROJECT_DIR

    def test_loaded_context_with_project_dir_is_missing(self, monkeypatch):
        """Only a harness that patches the journal path reaches this state."""
        _cached_context(monkeypatch, session_id=SID, project_dir="/p")
        assert unavailable_reason() == REASON_SESSION_CONTEXT_MISSING

    def test_project_dir_with_a_blank_session_id_is_missing(self, monkeypatch):
        """A file with project_dir but no session_id has no journal; the
        reason reads missing, because project_dir is set."""
        _cached_context(monkeypatch, team_name="t", project_dir="/p")
        assert unavailable_reason() == REASON_SESSION_CONTEXT_MISSING

    def test_values_without_session_id_or_project_dir_is_no_project_dir(self, monkeypatch):
        """Any loaded value with a blank project_dir reads no_project_dir,
        whatever session_id holds."""
        _cached_context(monkeypatch, team_name="t")
        assert unavailable_reason() == REASON_SESSION_CONTEXT_NO_PROJECT_DIR

    def test_session_id_alone_without_project_dir_is_no_project_dir(self, monkeypatch):
        """A file whose only value is session_id loaded a value, so a blank
        project_dir reads no_project_dir."""
        _cached_context(monkeypatch, session_id=SID)
        assert unavailable_reason() == REASON_SESSION_CONTEXT_NO_PROJECT_DIR

    def test_a_raising_context_read_is_missing(self, monkeypatch):
        def boom():
            raise RuntimeError("x")
        monkeypatch.setattr(pact_context, "get_pact_context", boom)
        assert unavailable_reason() == REASON_SESSION_CONTEXT_MISSING


class TestDeferralLine:
    def test_exact_format(self, monkeypatch):
        _cached_context(monkeypatch)
        assert deferral_line("agent_handoff_emitter", FRAME_LEAD, "7") == (
            "PACT handoff emit deferred: reason=session_context_missing "
            "frame=lead source=agent_handoff_emitter task_id=7"
        )

    def test_exact_format_without_project_dir(self, monkeypatch):
        _cached_context(monkeypatch, team_name="t", session_id=SID)
        assert deferral_line("task_lifecycle_gate", FRAME_LEAD, "7") == (
            "PACT handoff emit deferred: reason=session_context_no_project_dir "
            "frame=lead source=task_lifecycle_gate task_id=7"
        )

    def test_task_id_cannot_split_the_line(self):
        line = deferral_line("s", FRAME_LEAD, "7\nPACT forged")
        assert "\n" not in line and line.endswith("task_id=7PACT forged")

    @pytest.mark.parametrize("task_id", [None, ""])
    def test_missing_task_id_reads_unknown(self, task_id):
        assert deferral_line("s", FRAME_LEAD, task_id).endswith("task_id=unknown")

    def test_falsy_task_id_is_rendered(self):
        assert deferral_line("s", FRAME_LEAD, 0).endswith("task_id=0")

    @pytest.mark.parametrize("task_id", [False, [], {}])
    def test_falsy_non_integer_task_id_is_unknown(self, task_id):
        assert deferral_line("s", FRAME_LEAD, task_id).endswith("task_id=unknown")

    @pytest.mark.parametrize("task_id, rendered", [
        ("../7", "7"), ("a/b", "ab"), ("./.", ".."), ("../", "unknown"),
        # Only characters report_safe drops: unknown, never an empty task_id.
        ("\x7f", "unknown"), ("\u200b", "unknown"), ("\u2028", "unknown"),
    ])
    def test_task_id_is_rendered_in_its_journal_form(self, task_id, rendered):
        """One sanitize pass over the raw id; an id that sanitises to nothing
        reads unknown."""
        assert deferral_line("s", FRAME_LEAD, task_id).endswith(f"task_id={rendered}")


class TestNoteDeferral:
    def test_lead_frame_writes_one_entry(self):
        note_deferral("task_lifecycle_gate", FRAME_LEAD, "7", "/w")
        entries = read_failures()
        # source is the failure log's session source, so it stays unset; the
        # hook name is in the error text.
        assert [(e["classification"], e["source"], e["cwd"]) for e in entries] == [
            (DEFERRAL_CLASSIFICATION, None, "/w")
        ]
        assert entries[0]["error"] == deferral_line("task_lifecycle_gate", FRAME_LEAD, "7")

    def test_teammate_and_unknown_frames_write_nothing(self):
        note_deferral("task_lifecycle_gate", FRAME_TEAMMATE, "7")
        note_deferral("task_lifecycle_gate", FRAME_UNKNOWN, "7")
        assert read_failures() == []
