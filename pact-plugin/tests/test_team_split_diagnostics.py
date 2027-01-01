"""
PACT says why it cannot decide the session's team.

When the recorded team's config is gone and the census cannot pick one live
team, PACT used to fall back silently to the recorded name. It now names the
recorded team, says its config is absent, and lists each live candidate with
whether it matches this session: in the lead's SessionStart context, in the
dispatch gate's "no Task assigned" denial, and on every lead prompt while two
or more candidates match. The explanation is built from the census's own
candidate list, so it cannot disagree with the decision. Where the census did
decide, or nothing is wrong, nothing is said.

Real path derivations throughout (tests/fixtures/team_split.py); the hooks'
main() runs in process with nothing stubbed.

A cloud team never has a config.json, so there the notice needs more: it stays
silent only for the session's own team with a started agent in its roster.

Counter-tests, measured by source-only mutation in a scratch copy
(cardinality of this file's run, 13 cases without the cloud ones):
  drop session_init's line -> 2 failed
  the describer: drop its team-activity check -> 3 failed; its
    config-present check -> 1 failed; its one-match silence -> 1 failed;
    the zero-candidate instruction -> 1 failed
  drop the ambiguity notice -> 1 failed
  the dispatch denial: an empty detail -> 1 failed (each part of the
    explanation is asserted on its own); no bare-sentence fallback ->
    1 failed; the diagnosis on a team whose config exists -> 1 failed
  the cloud rule (25 cases): drop it -> 4 failed; its team-name check ->
    2 failed; its roster check -> 3 failed; accept an intent alone ->
    1 failed; let it outrank matching teams -> 2 failed; answer yes on an
    error -> 1 failed; drop the denial's use of it -> 1 failed; use it there
    without checking that nothing is left to explain -> 1 failed
"""

import io
import json
from unittest.mock import patch

import pytest

from fixtures.role_frames import (
    captured_compaction_lead_sessionstart,
    captured_lead_userpromptsubmit_qualified,
)
from fixtures.team_split import (
    FOREIGN_TEAM,
    NEW_TEAM,
    OLD_SID,
    OLD_TEAM,
    SECOND_TEAM,
    read_journal,
    reset_context_module,
    split_world,
)

_NO_CONFIG = "has no config"
_AMBIGUOUS = "cannot tell which team is this session's"
_OWNER = "tester"


def _run_main(monkeypatch, world, module, frame):
    monkeypatch.chdir(world.project_dir)
    reset_context_module()
    with patch("sys.stdin", io.StringIO(json.dumps(frame))), \
         patch("sys.stdout", new_callable=io.StringIO) as out:
        try:
            module.main()
        except SystemExit:
            pass
    reset_context_module()
    text = out.getvalue().strip()
    return json.loads(text) if text else {}


def _session_start_context(monkeypatch, world, source="resume"):
    import session_init
    frame = captured_compaction_lead_sessionstart()
    frame.update(session_id=OLD_SID, cwd=str(world.project_dir), source=source)
    out = _run_main(monkeypatch, world, session_init, frame)
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


def _deny_reason(monkeypatch, world):
    import dispatch_gate
    frame = {
        "hook_event_name": "PreToolUse", "session_id": OLD_SID,
        "agent_type": "PACT:pact-orchestrator", "tool_name": "Agent",
        "tool_input": {"subagent_type": "pact-architect", "name": _OWNER,
                       "prompt": "Check TaskList for tasks assigned to you."},
    }
    out = _run_main(monkeypatch, world, dispatch_gate, frame)
    return out.get("hookSpecificOutput", {}).get("permissionDecisionReason", "")


def _prompt_notice(monkeypatch, world):
    import bootstrap_marker_writer
    frame = captured_lead_userpromptsubmit_qualified()
    frame.update(session_id=OLD_SID, cwd=str(world.project_dir))
    out = _run_main(monkeypatch, world, bootstrap_marker_writer, frame)
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


# -- SessionStart -------------------------------------------------------------


def test_an_undecided_launch_names_the_recorded_team_and_each_candidate(
        tmp_path, monkeypatch):
    """Two live teams both match: the lead's SessionStart context names the
    recorded team, says its config is absent, and lists both candidates."""
    world = split_world(tmp_path, monkeypatch, second_corroborated=True,
                        claude_md=True)
    context = _session_start_context(monkeypatch, world)
    assert _NO_CONFIG in context
    assert OLD_TEAM in context
    assert NEW_TEAM in context and SECOND_TEAM in context


def test_a_launch_lists_a_foreign_candidate_as_not_matching(tmp_path,
                                                            monkeypatch):
    """No team matches and another project's session is live: it is listed,
    and marked as not matching."""
    world = split_world(tmp_path, monkeypatch, live_team=None,
                        foreign="foreign-cwd", claude_md=True)
    context = _session_start_context(monkeypatch, world)
    assert _NO_CONFIG in context
    line = next(l for l in context.splitlines() if _NO_CONFIG in l)
    assert FOREIGN_TEAM in line and "does not match" in line


@pytest.mark.parametrize("world_kind", ["decided", "config-present", "fresh"])
def test_a_launch_says_nothing_when_there_is_nothing_to_explain(
        tmp_path, monkeypatch, world_kind):
    """The census decided (one match beside a foreign session); or the
    recorded team's config exists; or the session never lived as a team
    (no team activity in its journal). No diagnostic line."""
    kwargs = {
        "decided": dict(foreign="foreign-cwd"),
        "config-present": dict(old_config=True, live_team=None),
        "fresh": dict(second_corroborated=True, journal=("variety_assessed",)),
    }[world_kind]
    world = split_world(tmp_path, monkeypatch, claude_md=True, **kwargs)
    assert _NO_CONFIG not in _session_start_context(monkeypatch, world)


def test_the_explanation_is_empty_while_one_team_matches(tmp_path, monkeypatch):
    """Read directly, before any writer has moved the record: the recorded
    team's config is gone but exactly one live team matches, so the census
    has decided and there is nothing to explain. Every hook caller reaches
    the explanation only after the record moved, so this is the one place
    the rule is visible."""
    import shared.pact_context as ctx_module
    split_world(tmp_path, monkeypatch, foreign="foreign-cwd")
    reset_context_module()
    ctx_module.init({"session_id": OLD_SID})
    assert ctx_module.get_pact_context()["team_name"] == OLD_TEAM
    result = ctx_module.describe_team_alignment()
    assert (result.state, result.text) == ("resolved", "")


def test_no_live_candidate_gets_the_recovery_instruction(tmp_path, monkeypatch):
    """The recorded team's config is gone and no live team exists at all:
    the explanation says so and tells the lead what to do, rather than
    leaving the state with no instruction."""
    import shared.pact_context as ctx_module
    split_world(tmp_path, monkeypatch, live_team=None)
    reset_context_module()
    ctx_module.init({"session_id": OLD_SID})
    result = ctx_module.describe_team_alignment()
    assert result.state == "no_candidates"
    assert _NO_CONFIG in result.text and "No live candidate teams" in result.text
    assert "team-split recovery" in result.text


# -- dispatch denial ----------------------------------------------------------


_FALLBACK = f"teams/{OLD_TEAM}/config.json` is absent."


def test_a_denial_for_a_team_without_config_says_so(tmp_path, monkeypatch):
    """Two live teams match, so the gate stays on the recorded team and
    denies. The denial explains it before the generic causes: the recorded
    team has no config, and each live candidate team is named. The bare
    fallback sentence is not used when there is an explanation. The
    journaled reason stays the base text."""
    world = split_world(tmp_path, monkeypatch, second_corroborated=True)
    reason = _deny_reason(monkeypatch, world)
    head = reason[:reason.find("KNOWN CAUSES")]
    assert "no Task assigned" in reason
    assert _NO_CONFIG in head
    assert NEW_TEAM in head and SECOND_TEAM in head
    assert _FALLBACK not in reason
    decisions = [e for e in read_journal(world.session_dir)
                 if e.get("type") == "dispatch_decision"]
    assert decisions and _NO_CONFIG not in json.dumps(decisions[-1])


def test_a_denial_with_nothing_to_explain_still_names_the_absent_config(
        tmp_path, monkeypatch):
    """The recorded team's config is gone but the session never lived as a
    team, so there is no explanation to give: the denial still says the
    config is absent, in one bare sentence."""
    world = split_world(tmp_path, monkeypatch, second_corroborated=True,
                        journal=("variety_assessed",))
    reason = _deny_reason(monkeypatch, world)
    assert "no Task assigned" in reason
    assert _FALLBACK in reason[:reason.find("KNOWN CAUSES")]
    assert _NO_CONFIG not in reason


def test_a_denial_for_a_team_with_config_adds_nothing(tmp_path, monkeypatch):
    """Control: the recorded team's config exists, so the denial is the
    plain one."""
    world = split_world(tmp_path, monkeypatch, old_config=True, live_team=None)
    reason = _deny_reason(monkeypatch, world)
    assert "no Task assigned" in reason
    assert _NO_CONFIG not in reason
    assert "config.json` is absent" not in reason


# -- lead prompt --------------------------------------------------------------


def test_every_lead_prompt_warns_while_two_teams_match(tmp_path, monkeypatch):
    world = split_world(tmp_path, monkeypatch, second_corroborated=True)
    notice = _prompt_notice(monkeypatch, world)
    assert _AMBIGUOUS in notice
    assert NEW_TEAM in notice and SECOND_TEAM in notice
    assert _AMBIGUOUS in _prompt_notice(monkeypatch, world)


def test_a_fresh_session_gets_no_ambiguity_warning(tmp_path, monkeypatch):
    """A session that never lived as a team (no team activity in its
    journal): its recorded config is absent and two same-project teams are
    live and match, but it is not a split, so it is never told not to
    spawn."""
    world = split_world(tmp_path, monkeypatch, second_corroborated=True,
                        journal=("variety_assessed",))
    assert _AMBIGUOUS not in _prompt_notice(monkeypatch, world)


def test_one_matching_team_gives_no_ambiguity_warning(tmp_path, monkeypatch):
    """Control: one match realigns instead; no ambiguity notice."""
    world = split_world(tmp_path, monkeypatch, foreign="foreign-cwd")
    assert _AMBIGUOUS not in _prompt_notice(monkeypatch, world)


# -- cloud session ------------------------------------------------------------


def _cloud_world(tmp_path, monkeypatch, *, saved_team=OLD_SID,
                 records=("intent", "bind"), cloud=True, **kwargs):
    """A resumed session on a config-less team named by the full session id,
    the platform's cloud shape. ``records`` are the roster rows written for
    one lead spawn, through the real writer; () writes no roster."""
    from shared import cloud_roster
    if cloud:
        monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    kwargs.setdefault("live_team", None)
    world = split_world(tmp_path, monkeypatch, saved_team=saved_team,
                        claude_md=True, **kwargs)
    (world.teams / saved_team / "inboxes").mkdir(parents=True)
    rows = {
        "intent": {"name": "secretary"},
        "bind": {"aid": "a0123456789abcdef", "via": "type",
                 "meta_present": False},
        "confirm": {"aid": "a0123456789abcdef"},
    }
    for kind in records:
        assert cloud_roster.append_record(saved_team, {
            "k": kind, "tu": "toolu_01cloudspawn", "type": "pact-secretary",
            **rows[kind]})
    return world


@pytest.mark.parametrize("records", [("intent", "bind"), ("intent", "confirm")])
def test_a_restarted_cloud_session_is_not_told_its_team_has_no_config(
        tmp_path, monkeypatch, records):
    """A cloud team never has a config.json. Once a lead spawn has started an
    agent there, the missing file is normal, so a restart says nothing."""
    world = _cloud_world(tmp_path, monkeypatch, records=records)
    context = _session_start_context(monkeypatch, world)
    assert OLD_SID in context
    assert _NO_CONFIG not in context


def test_another_projects_live_team_does_not_bring_the_cloud_notice_back(
        tmp_path, monkeypatch):
    world = _cloud_world(tmp_path, monkeypatch, foreign="foreign-cwd")
    assert _NO_CONFIG not in _session_start_context(monkeypatch, world)


@pytest.mark.parametrize("case", ["no-roster", "intent-only", "other-name",
                                  "not-cloud"])
def test_a_cloud_team_without_proof_of_use_is_still_reported(
        tmp_path, monkeypatch, case):
    """The signal needs the platform's cloud team name AND a started agent.
    An unused team, a refused spawn, a recorded team with another name, and a
    local session whose team lost its config all stay reported."""
    import shared.pact_context as ctx_module
    _cloud_world(tmp_path, monkeypatch, **{
        "no-roster": dict(records=()),
        "intent-only": dict(records=("intent",)),
        "other-name": dict(saved_team=OLD_TEAM),
        "not-cloud": dict(cloud=False),
    }[case])
    reset_context_module()
    ctx_module.init({"session_id": OLD_SID})
    result = ctx_module.describe_team_alignment()
    assert result.state == "no_candidates"
    assert _NO_CONFIG in result.text


def test_two_matching_teams_are_still_reported_in_a_cloud_session(
        tmp_path, monkeypatch):
    """Live teams that match this session are evidence of a split, and they
    outrank the roster."""
    import shared.pact_context as ctx_module
    _cloud_world(tmp_path, monkeypatch, live_team=NEW_TEAM,
                 second_corroborated=True)
    reset_context_module()
    ctx_module.init({"session_id": OLD_SID})
    assert ctx_module.describe_team_alignment().state == "ambiguous"


def test_a_cloud_denial_still_explains_two_matching_teams(tmp_path, monkeypatch):
    """The denial stays plain only when there is nothing to explain."""
    world = _cloud_world(tmp_path, monkeypatch, live_team=NEW_TEAM,
                         second_corroborated=True)
    reason = _deny_reason(monkeypatch, world)
    head = reason[:reason.find("KNOWN CAUSES")]
    assert "no Task assigned" in reason
    assert _NO_CONFIG in head
    assert NEW_TEAM in head and SECOND_TEAM in head


def test_a_roster_read_that_fails_keeps_the_cloud_notice(tmp_path, monkeypatch):
    from shared import cloud_roster
    world = _cloud_world(tmp_path, monkeypatch)

    def fail(*_args, **_kwargs):
        raise OSError("unreadable")

    monkeypatch.setattr(cloud_roster, "load_roster", fail)
    assert _NO_CONFIG in _session_start_context(monkeypatch, world)


@pytest.mark.parametrize("records,said", [(("intent", "bind"), False), ((), True)])
def test_a_cloud_denial_names_the_absent_config_only_for_an_unused_team(
        tmp_path, monkeypatch, records, said):
    world = _cloud_world(tmp_path, monkeypatch, records=records)
    reason = _deny_reason(monkeypatch, world)
    assert "no Task assigned" in reason
    assert (_NO_CONFIG in reason) is said
    assert "config.json` is absent" not in reason
