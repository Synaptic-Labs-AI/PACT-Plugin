"""
Pins for peer-to-peer communication prose: roster discovery, the split
between capped updates and uncapped questions, who-to-ask routing, waiting
on a peer, the drain report when no roster path exists, and peer naming on
every dispatch.

Each test binds a whole load-bearing phrase, never a bare word, so deleting a
clause or inverting it (a dropped "not", "must" turned into "may", "every"
removed) turns that test red. Reading strips heading lines and backticks and
collapses whitespace, so a phrase wrapped across prose lines or rendered with
tool-name backticks is still found, and a heading cannot satisfy a phrase on
its own.

Populations are derived, not listed: the routing test reads shipped roles
from agents/*.md, and the dispatch test reads every TaskCreate-to-spawn block
from commands/*.md, so a new agent without a routing row, or a new dispatch
without a peer line, turns a test red. A block holding more than one
specialist dispatch fails, so a dispatch whose spawn literal goes missing
cannot hide inside its neighbour's block.
"""

import re
from pathlib import Path

import pytest

from fixtures.tracked_files import tracked_files as _shared_tracked_files
from shared.intentional_wait import KNOWN_REASONS, KNOWN_RESOLVERS

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL_PATH = PLUGIN_ROOT / "skills" / "pact-agent-teams" / "SKILL.md"
TEACHBACK_SKILL_PATH = PLUGIN_ROOT / "skills" / "pact-teachback" / "SKILL.md"
CHARTER_PATH = PLUGIN_ROOT / "protocols" / "pact-communication-charter.md"
ORCHESTRATOR_PATH = PLUGIN_ROOT / "agents" / "pact-orchestrator.md"
AGENTS_DIR = PLUGIN_ROOT / "agents"
AGENT_LOADED_DIRS = ("agents", "commands", "skills", "protocols")

PEER_SECTION = "## Peer Communication"
DRAIN_SECTION = "## Boundary-Drain Rule"
PROMPTING_SECTION = "### Recommended Agent Prompting Structure"

OLD_CAP_SENTENCE = "Message each peer at most once per task"
CONDITIONAL_PEER_NAMING = re.compile(
    r"peer names? if concurrent|dispatched concurrently, include peer",
    re.IGNORECASE,
)

SPAWN_LITERAL = 'subagent_type="pact-'
TASK_CREATE_LITERAL = "TaskCreate(subject="
PEER_LINE_CORE = (
    "the peers line per the orchestrator's Recommended Agent Prompting "
    "Structure (§13)")
PEER_LINE_CORE_ORCHESTRATE = (
    "Name the peers per the orchestrator's Recommended Agent Prompting "
    "Structure (§13)")
# Where each dispatch puts the line: into the text the teammate reads.
PEER_LINE_PLACEMENTS = (
    "Add to Task B's description the peers line",  # comPACT, plan-mode, ...
    "Include: the peers line",                     # auditor include list
    "plan reference]. Name the peers per",         # orchestrate CONTEXT
    "plan sections (if any)]. Name the peers per",
    "paste their content into the task description.) Name the peers per",
)
CONSULTABLE_PEERS = '"Your peers: {teammate-names} — idle peers stay consultable."'
REVIEW_COMMAND = "peer-review.md"
REVIEW_PEER_RULES = (
    "naming only this round's other warm reviewers: \"Your peers: "
    "{other-reviewer-names} — consult no teammate other than these and the "
    "team-lead.\"",
    "Never name the teammate that wrote, prepared or designed the work, the "
    "secretary, or any teammate from an earlier phase",
)
# Commands that spawn a PACT specialist but owe no peer line.
PEER_LINE_EXEMPT = {
    "bootstrap.md": "spawns only the secretary at session start, before any "
                    "peer exists",
}

ADAPTER_PATH_TOKENS = ("CLAUDE_CONFIG_DIR", "teams/<", "/config.json", ".pact/")

ROUTING_EXEMPT = {
    "orchestrator": "the orchestrator is the team-lead, covered by the "
                    "team-lead row",
}
# Topic cell prefix -> roles the row must name, exactly.
ROUTING_MAP = {
    "Design, interfaces, contracts, trade-offs": {"architect"},
    "Research, external docs, API or library behaviour": {"preparer"},
    "Test strategy, coverage, flaky tests": {"test-engineer"},
    "Implementation detail in a domain": {
        "backend-coder", "frontend-coder", "database-engineer", "n8n"},
    "Runtime behaviour of the running app": {"qa-engineer"},
    "Security-sensitive code, auth, credentials": {"security-engineer"},
    "Whether in-flight code matches the design": {"auditor"},
    "Release, CI, packaging, build scripts, infrastructure": {"devops-engineer"},
    "Session history, memory, past decisions, HANDOFFs": {"secretary"},
    "None of these, cross-cutting, or above your authority": {"team-lead"},
}

DRAIN_SLOT = (
    "boundary-drain: [inbox empty | reconciled <n> directive(s) — <one-line "
    "summary> | unavailable — <reason>]")


def _normalize(text):
    """Drop heading lines and backticks, collapse whitespace."""
    kept = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    return re.sub(r"\s+", " ", "\n".join(kept).replace("`", "")).strip()


def _raw_section(path, heading):
    """Lines from heading (exclusive) up to the next heading of equal or
    higher level. Fails if the heading is missing or not unique."""
    lines = path.read_text(encoding="utf-8").splitlines()
    level = len(heading) - len(heading.lstrip("#"))
    starts = [i for i, ln in enumerate(lines) if ln.strip() == heading]
    assert len(starts) == 1, (
        f"{path.name}: expected exactly one {heading!r}, found {len(starts)}")
    body = []
    for ln in lines[starts[0] + 1:]:
        m = re.match(r"^(#+) ", ln)
        if m and len(m.group(1)) <= level:
            break
        body.append(ln)
    assert body, f"{path.name}: {heading!r} section is empty"
    return body


def _section(path, heading):
    return _normalize("\n".join(_raw_section(path, heading)))


def _peer_section():
    return _section(SKILL_PATH, PEER_SECTION)


def _tracked_markdown(directories):
    files = []
    for directory in directories:
        files.extend(
            p for p in _shared_tracked_files(
                PLUGIN_ROOT.parent, f"{PLUGIN_ROOT.name}/{directory}")
            if p.suffix == ".md")
    assert files, f"no tracked markdown under {directories}"
    return sorted(files)


def _assert_phrase(text, phrase, where):
    assert phrase in text, f"{where} must contain: {phrase!r}"


# A. Discovery is a platform requirement, with four roster sources.

def test_platform_must_make_roster_reachable():
    _assert_phrase(
        _peer_section(),
        "The platform must make the roster reachable from your context",
        "Peer Communication")


def test_roster_sources_are_named():
    section = _peer_section()
    _assert_phrase(
        section,
        "a Team config: path, a roster tool, or a teammate list injected "
        "at spawn",
        "Peer Communication")
    _assert_phrase(
        section, "The peer names in your dispatch are a fourth source",
        "Peer Communication")


# B. The fallback has an owner, and a teammate with no roster asks.

def test_team_lead_owns_roster_fallback():
    _assert_phrase(
        _peer_section(),
        "When a team config exists, the team-lead puts the team-config path in "
        "every spawn prompt or task description, even when the platform injects "
        "a roster; when no team config exists, the peer names in your dispatch "
        "are your roster.",
        "Peer Communication")


def test_config_less_roster_falls_back_to_dispatch_peers():
    _assert_phrase(
        _peer_section(),
        "when no team config exists, the peer names in your dispatch are your "
        "roster",
        "Peer Communication")


def test_teammate_without_roster_asks_team_lead():
    _assert_phrase(
        _peer_section(),
        "ask the team-lead for the path before you treat the team-lead as "
        "your only route to a peer",
        "Peer Communication")


# C and D. Roster reading is by name, per source, shape-free; names go stale.

def test_roster_read_by_name_per_source():
    section = _peer_section()
    _assert_phrase(
        section,
        "From the team config file, resolve names from its members[]; from a "
        "roster tool or an injected list, take the names from its own output",
        "Peer Communication")


def test_roster_assumes_no_shape_and_spawn_list_is_snapshot():
    _assert_phrase(
        _peer_section(),
        "Assume no fixed shape, count, or size: the roster changes as "
        "teammates start and stop, and a list injected at spawn is a snapshot",
        "Peer Communication")


def test_listed_member_is_not_proof_of_live_process():
    _assert_phrase(
        _peer_section(),
        "A name can outlive its agent, so a listed member is not proof of a "
        "live process",
        "Peer Communication")


# E. The cap is split: updates capped, question exchanges not.

def test_old_cap_sentence_absent_everywhere():
    """Matches the old sentence VERBATIM only. A reworded cap ("message a
    peer only once per task") elsewhere passes this test; it guards against
    the old sentence returning, not against every restatement of a cap."""
    files = _tracked_markdown(AGENT_LOADED_DIRS)
    corpus = {p: _normalize(p.read_text(encoding="utf-8")) for p in files}
    # Positive control: the same reader over the same corpus finds a phrase
    # known to be present, so an empty or broken walk cannot pass.
    assert any("Peer messaging starts with discovery" in t
               for t in corpus.values()), "control phrase not found"
    hits = [str(p.relative_to(PLUGIN_ROOT)) for p, t in corpus.items()
            if OLD_CAP_SENTENCE in t]
    assert not hits, f"old one-message cap sentence still in: {hits}"


def test_every_peer_message_carries_a_kind():
    _assert_phrase(
        _peer_section(),
        "start every peer message with question: or update:",
        "Peer Communication")


def test_team_lead_messages_keep_forms_except_blocked_question():
    _assert_phrase(
        _peer_section(),
        "Messages to the team-lead keep their own forms, except the blocked "
        "question in **Waiting on an answer**",
        "Peer Communication")


def test_a_blocked_question_to_the_team_lead_carries_the_drain_line():
    _assert_phrase(
        _peer_section(),
        "saying it is for the team-lead. That question starts a wait the "
        "team-lead resolves, so end it with your boundary-drain: line.",
        "Peer Communication")


def test_secretary_messages_keep_their_own_forms():
    _assert_phrase(
        _peer_section(),
        "messages to and from the secretary (Query:, Save:, and the "
        "secretary's replies) keep their own forms too",
        "Peer Communication")


def test_a_blocked_question_to_the_secretary_is_sent_as_a_query():
    _assert_phrase(
        _peer_section(),
        "When that peer is the secretary, send it as Query: instead; the "
        "team-lead's copy still starts question:.",
        "Peer Communication")


def test_a_dispatch_consult_limit_overrides_the_roster():
    _assert_phrase(
        _peer_section(),
        "If your dispatch limits whom you may consult, that limit overrides "
        "the roster and the table below; it does not change your inbox drain.",
        "Peer Communication")


def test_update_is_capped_and_carries_output_not_progress():
    _assert_phrase(
        _peer_section(),
        "update: — output or news the peer did not ask for. At most one per "
        "peer per task: share output when complete, not progress",
        "Peer Communication")


def test_question_exchange_is_not_capped():
    section = _peer_section()
    _assert_phrase(
        section,
        "question: — a question, its answer, and clarifying follow-ups on "
        "that same question",
        "Peer Communication")
    _assert_phrase(
        section,
        "A question exchange does not count against the update limit",
        "Peer Communication")


def test_answer_replies_under_question():
    _assert_phrase(
        _peer_section(), "The answer replies under question:",
        "Peer Communication")


def test_ongoing_back_and_forth_routes_through_team_lead():
    _assert_phrase(
        _peer_section(),
        "Ongoing back-and-forth that is not one question routes through the "
        "team-lead",
        "Peer Communication")


# F. Routing covers every shipped role, maps each topic, and falls back.

def _routing_rows():
    rows = [ln for ln in _raw_section(SKILL_PATH, PEER_SECTION)
            if ln.lstrip().startswith("|")]
    body = rows[2:]  # drop header and separator
    assert len(body) >= 2, "routing table not found in Peer Communication"
    parsed = {}
    for row in body:
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        parsed[cells[0]] = _cell_roles(cells[-1])
    return parsed


def _cell_roles(cell):
    """Roles in an Ask cell: the comma list after a colon when there is one
    ("that domain's coder: a, b"), else the whole cell as one role. Prose
    words before the colon are never roles."""
    listed = cell.split(":", 1)[1] if ":" in cell else cell
    return {r.strip() for r in listed.split(",") if r.strip()}


def _routing_roles():
    return set().union(*_routing_rows().values())


def _shipped_roles():
    stems = sorted(p.stem for p in AGENTS_DIR.glob("pact-*.md"))
    assert stems, "no agents found"
    return {s[len("pact-"):] for s in stems}


def _missing_roles(table_roles, shipped):
    return sorted(r for r in shipped
                  if r not in ROUTING_EXEMPT and r not in table_roles)


def test_routing_table_covers_every_shipped_role():
    assert _missing_roles(_routing_roles(), _shipped_roles()) == []


def test_routing_table_maps_each_topic_to_its_roles():
    assert _routing_rows() == ROUTING_MAP


def test_routing_parser_ignores_prose_before_colon():
    assert _cell_roles("that domain's coder: a-b, c") == {"a-b", "c"}


def test_routing_population_is_derived_not_hardcoded():
    # A role the table cannot know about must be reported missing. Membership,
    # not equality, so a real missing row reds only the coverage test.
    shipped = _shipped_roles() | {"synthetic-role"}
    assert "synthetic-role" in _missing_roles(_routing_roles(), shipped)


def test_incidental_ask_words_are_not_roles():
    # Prose in an Ask cell (that domain's coder) must not satisfy coverage for
    # a new agent whose stem happens to match one of its words.
    incidental = {"that", "domain", "coder", "s"}
    shipped = _shipped_roles() | incidental
    assert incidental <= set(_missing_roles(_routing_roles(), shipped))


def test_staleness_safeguard_lists_the_single_peer_wait_surface():
    _assert_phrase(
        _section(SKILL_PATH, "### Staleness safeguard"),
        "a single wait on awaiting_peer_response with expected_resolver peer or "
        "lead past 30 minutes from "
        "covers_since (or from since when covers_since is absent or invalid) "
        "that is not already in such a pair, and a wait with no valid "
        "covers_since that covers a background launch. No hook surfaces any "
        "other stale wait",
        "Staleness safeguard")


def test_warm_reviewer_dispatch_is_excepted_from_the_lead_defect():
    _assert_phrase(
        _normalize(ORCHESTRATOR_PATH.read_text(encoding="utf-8")),
        "is a lead defect: the teammate cannot reach a peer except through "
        "you. A dispatch made when no other teammate exists, such as the "
        "secretary spawn at session start, names no peers; it still carries "
        "the roster path when a team config exists. The warm-reviewer "
        "dispatch in /PACT:peer-review is excepted from naming every teammate "
        "it may reach: its peers line names only the round's other warm "
        "reviewers, or none, and it still carries the roster path when a team "
        "config exists.",
        "pact-orchestrator.md §13")


def test_warm_reviewer_round_gets_team_config_and_may_name_no_peers():
    _assert_phrase(
        _normalize((PLUGIN_ROOT / "commands" / REVIEW_COMMAND).read_text(
            encoding="utf-8")),
        "When no other warm reviewer is in the round, write \"Your peers: "
        "none — consult only the team-lead.\" Add the \"Team config: {path}\" "
        "line when §13 calls for it: the consult limit, not a withheld path, "
        "keeps the work's author out of reach.",
        REVIEW_COMMAND)


def test_a_withheld_roster_path_rule_is_gone():
    # Warm reviewers get the Team config line again, so no instruction may
    # still tell a teammate that dispatch peer names replace the path.
    text = _normalize(SKILL_PATH.read_text(encoding="utf-8"))
    assert "those names are your roster; do not ask for the path" not in text


def test_routing_exemptions_are_shipped_roles():
    assert set(ROUTING_EXEMPT) <= _shipped_roles()


def test_unheld_role_falls_back_to_team_lead():
    _assert_phrase(
        _peer_section(),
        "Send to the roster name of the teammate holding the role; if no "
        "teammate holds it, ask the team-lead",
        "Peer Communication")


# F (wait). Waiting on a peer is bounded by the team-lead, not by re-sends.

def test_idle_peer_wakes_busy_peer_reads_at_boundary():
    _assert_phrase(
        _peer_section(),
        "An idle peer wakes on your message; a busy peer reads it at its "
        "next idle boundary",
        "Peer Communication")


def test_blocked_teammate_sends_question_to_team_lead_and_waits():
    _assert_phrase(
        _peer_section(),
        "If you cannot continue without the answer, first SET "
        "intentional_wait{reason=awaiting_peer_response, expected_resolver=peer, "
        "since=<canonical_since() output>, covers_since=<the same value as "
        "since>}, then send the peer your question:, then send the team-lead a "
        "copy, starting question: and naming the peer you asked. SET the wait "
        "before you send, so no one reads your question while no wait is set.",
        "Peer Communication")


def test_a_question_for_the_team_lead_records_the_lead_resolver():
    _assert_phrase(
        _peer_section(),
        "If the question is for the team-lead itself, as in the routing table's "
        "last row, ask no peer: SET the same wait with expected_resolver=lead, "
        "then send the team-lead the question, starting question: and saying it "
        "is for the team-lead.",
        "Peer Communication")


def test_scan_surfaces_a_missed_peer_wait_from_covers_since():
    _assert_phrase(
        _peer_section(),
        "If the team-lead misses it, the missed-wake scan surfaces your wait at "
        "the team-lead's next prompt or session start after 30 minutes from its "
        "covers_since, so a re-SET does not restart that clock",
        "Peer Communication")


def test_peer_wait_keeps_peer_resolver_not_deliverable_exception():
    _assert_phrase(
        _peer_section(),
        "A peer's answer is not another teammate's deliverable, so the "
        "exception for a wait on another teammate's deliverable does not "
        "apply: keep expected_resolver=peer",
        "Peer Communication")


def test_team_lead_answers_or_routes_the_question():
    _assert_phrase(
        _peer_section(),
        "On its next turn the team-lead answers it or routes it to a teammate "
        "who can answer.",
        "Peer Communication")


def test_wake_without_answer_resets_wait_and_never_resends():
    _assert_phrase(
        _peer_section(),
        "If you wake and the answer has not arrived, re-SET the wait with a "
        "fresh since and covers_since carried forward unchanged; never "
        "re-send the question, to the team-lead or to the peer",
        "Peer Communication")


def test_unneeded_unanswered_question_goes_in_handoff():
    _assert_phrase(
        _peer_section(),
        "A question you did not need to continue, still unanswered when you "
        "write your HANDOFF, goes in the HANDOFF's open_questions",
        "Peer Communication")


def test_peer_wait_vocabulary_is_known():
    assert "awaiting_peer_response" in KNOWN_REASONS
    assert "peer" in KNOWN_RESOLVERS


def _reason_row():
    text = SKILL_PATH.read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if line.startswith("| `reason` |")]
    assert len(rows) == 1, rows
    return _normalize(rows[0])


def test_reason_row_reserves_peer_response_for_a_sent_question():
    _assert_phrase(
        _reason_row(),
        "Use awaiting_peer_response only while you are blocked on the answer to a "
        "question: you sent, with expected_resolver peer, or lead when the question "
        "is for the team-lead. A wait on another teammate's deliverable uses "
        "awaiting_blocker_resolution.",
        "SKILL.md reason row")


def test_reason_row_names_every_known_reason():
    row = _reason_row()
    missing = [r for r in sorted(KNOWN_REASONS) if r not in row]
    assert not missing, f"SKILL.md reason row omits KNOWN_REASONS {missing}"


def test_a_deliverable_wait_never_uses_peer_response():
    _assert_phrase(
        _normalize(SKILL_PATH.read_text(encoding="utf-8")),
        "A wait on another teammate's deliverable uses the reason "
        "awaiting_blocker_resolution, never awaiting_peer_response.",
        "SKILL.md")


def test_orchestrator_treats_peer_question_as_blocked_teammate():
    _assert_phrase(
        _normalize(ORCHESTRATOR_PATH.read_text(encoding="utf-8")),
        "**A teammate's question: means a blocked teammate.** It names the peer "
        "it asked, or says the question is for you. The teammate SETs "
        "intentional_wait on awaiting_peer_response before it sends the question "
        "and will not re-send. On your next turn, answer it or route it to a "
        "teammate who can answer. For a warm reviewer in /PACT:peer-review, "
        "answer it yourself or route it only to that round's other warm "
        "reviewers, never to the teammate that wrote, prepared or designed the "
        "work.",
        "pact-orchestrator.md")

RETIRED_QUESTION_CONDITIONS = (
    "only once the wait is stale",
    "routes it only if your wait goes stale",
    "one short nudge",
    "sends the peer one nudge",
    "which means the answer already arrived",
)


@pytest.mark.parametrize("surface", ["orchestrator", "skill-section"])
def test_lead_answers_or_routes_with_no_staleness_or_nudge(surface):
    """The lead answers or routes a question: on its next turn, never after the
    wait goes stale or after a nudge: a stopped peer with nothing waking the
    lead would leave the teammate blocked."""
    if surface == "orchestrator":
        text = _normalize(ORCHESTRATOR_PATH.read_text(encoding="utf-8"))
        assert "means a blocked teammate" in text, "control phrase not found"
    else:
        text = _peer_section()
        assert "Waiting on an answer." in text, "control phrase not found"
    back = [p for p in RETIRED_QUESTION_CONDITIONS if p in text]
    assert not back, f"{surface}: retired question condition {back}"


def test_orchestrator_checks_wait_before_answering():
    _assert_phrase(
        _normalize(ORCHESTRATOR_PATH.read_text(encoding="utf-8")),
        "Skip it only when that wait is gone or names a different reason and the "
        "teammate's messages show the answer arrived (read the wait as the "
        "flag-reading bullet below shows); otherwise answer it or route it, and "
        "never treat it as FYI.",
        "pact-orchestrator.md")


def test_changelog_states_when_the_alert_shows_and_the_mutual_age():
    text = _normalize((PLUGIN_ROOT.parent / "CHANGELOG.md").read_text(encoding="utf-8"))
    for phrase in (
            "the mutual-wait alarm shows each waiter's age and marks each teammate "
            "that asked one",
            "the alert shows at the team-lead's next prompt or session start "
            "(startup, resume or compaction)"):
        _assert_phrase(text, phrase, "CHANGELOG.md")


def test_orchestrator_scan_surfaces_a_single_peer_wait_from_covers_since():
    _assert_phrase(
        _normalize(ORCHESTRATOR_PATH.read_text(encoding="utf-8")),
        "a single wait on awaiting_peer_response with expected_resolver peer or "
        "lead past 30 min from covers_since "
        "(or from since when covers_since is absent or invalid) that is not "
        "already in such a pair",
        "pact-orchestrator.md")


def test_warm_reviewer_is_excepted_from_secretary_query_line():
    _assert_phrase(
        _normalize(ORCHESTRATOR_PATH.read_text(encoding="utf-8")),
        "Exception: a warm reviewer in /PACT:peer-review consults only the "
        "peers its dispatch names and the team-lead",
        "pact-orchestrator.md")


def test_charter_says_question_is_not_cc_summary():
    _assert_phrase(
        _normalize(CHARTER_PATH.read_text(encoding="utf-8")),
        "A question: message to the team-lead is not a CC-summary: its sender "
        "is blocked on it, and it needs an answer or a routing",
        "pact-communication-charter.md")


def test_charter_points_at_peer_communication():
    _assert_phrase(
        _normalize(CHARTER_PATH.read_text(encoding="utf-8")),
        "For who answers what, the question:/update: message kinds, and "
        "waiting on a peer, see [Peer Communication]"
        "(../skills/pact-agent-teams/SKILL.md#peer-communication)",
        "pact-communication-charter.md")


# Drain: no roster path means the drain reports unavailable, never skips.

def test_drain_without_team_config_reports_unavailable():
    _assert_phrase(
        _section(SKILL_PATH, DRAIN_SECTION),
        "If you have no Team config: path, the drain cannot run: report it as "
        "unavailable (below) rather than skipping it silently",
        "Boundary-Drain Rule")


def test_drain_failure_modes_proceed_never_block():
    _assert_phrase(
        _section(SKILL_PATH, DRAIN_SECTION),
        "a read error, a missing file, or no Team config: path means \"report "
        "the drain as unavailable and proceed\", never \"block\"",
        "Boundary-Drain Rule")


def test_drain_unavailable_form_and_reasons():
    _assert_phrase(
        _section(SKILL_PATH, DRAIN_SECTION),
        "boundary-drain: unavailable — <reason>, where the reason is no team "
        "config path, missing file, or read error",
        "Boundary-Drain Rule")


@pytest.mark.parametrize(
    "path", [SKILL_PATH, TEACHBACK_SKILL_PATH], ids=lambda p: p.parent.name)
def test_notify_templates_offer_unavailable_drain(path):
    _assert_phrase(
        _normalize(path.read_text(encoding="utf-8")), DRAIN_SLOT, path.name)


# G. Peer naming is unconditional on every dispatch.

def test_no_conditional_peer_naming_in_agents_or_commands():
    files = _tracked_markdown(("agents", "commands"))
    corpus = {p: _normalize(p.read_text(encoding="utf-8")) for p in files}
    assert any("idle peers stay consultable" in t for t in corpus.values()), (
        "control phrase not found")
    hits = [str(p.relative_to(PLUGIN_ROOT)) for p, t in corpus.items()
            if CONDITIONAL_PEER_NAMING.search(t)]
    assert not hits, f"peer naming conditioned on concurrency in: {hits}"


def _prompting_section():
    return _section(ORCHESTRATOR_PATH, PROMPTING_SECTION)


def test_prompting_structure_names_peers_on_every_dispatch():
    text = _prompting_section()
    _assert_phrase(text, 'Peers, on every dispatch: "Your peers:',
                   "Recommended Agent Prompting Structure")
    _assert_phrase(
        text, "Name each teammate this agent may consult, concurrent or not",
        "Recommended Agent Prompting Structure")


def test_prompting_structure_adds_team_config_path_never_hardcoded():
    _assert_phrase(
        _prompting_section(),
        "When a team config exists, add \"Team config: {path}\", the team "
        "config path from §2, never hardcoded, even when the platform injects a "
        "roster: the teammate's inbox drain reads that path's directory. When no "
        "team config exists, the peer names in the dispatch are the teammate's "
        "roster.",
        "Recommended Agent Prompting Structure")


def test_prompting_structure_config_less_roster_is_dispatch_peers():
    _assert_phrase(
        _prompting_section(),
        "When no team config exists, the peer names in the dispatch are the "
        "teammate's roster",
        "Recommended Agent Prompting Structure")


def test_missing_peers_is_a_lead_defect():
    _assert_phrase(
        _prompting_section(),
        "A dispatch that names no peers while another teammate exists, or "
        "that omits the roster path while a team config exists, is a lead defect",
        "Recommended Agent Prompting Structure")


def test_dispatch_with_no_other_teammate_names_none():
    _assert_phrase(
        _prompting_section(),
        "A dispatch made when no other teammate exists, such as the secretary "
        "spawn at session start, names no peers; it still carries the roster "
        "path when a team config exists.",
        "Recommended Agent Prompting Structure")


BOOTSTRAP_PATH = PLUGIN_ROOT / "commands" / "bootstrap.md"


def test_secretary_spawn_prompt_carries_the_team_config_line():
    _assert_phrase(
        _normalize(BOOTSTRAP_PATH.read_text(encoding="utf-8")),
        "Send messages for your lead to {lead_address}. Team config: "
        "{team_config_path}.",
        "bootstrap.md")


def test_secretary_team_config_path_is_filled_never_hardcoded():
    _assert_phrase(
        _normalize(BOOTSTRAP_PATH.read_text(encoding="utf-8")),
        "Fill {team_config_path} with the team config path from the orchestrator "
        "persona's §2, never hardcoded; the secretary's inbox drain reads that "
        "path's directory. When no team config exists, drop the Team config: "
        "{team_config_path}. sentence.",
        "bootstrap.md")


def test_bootstrap_placeholder_list_names_team_config_path():
    _assert_phrase(
        _normalize(BOOTSTRAP_PATH.read_text(encoding="utf-8")),
        "Command files use {team_name}, {session_dir}, {plugin_root}, "
        "{lead_address}, {config_dir}, and {team_config_path} as literal "
        "brace-wrapped placeholders.",
        "bootstrap.md Session Placeholder Variables")


def test_bootstrap_placeholder_table_row_for_team_config_path():
    _assert_phrase(
        _normalize(BOOTSTRAP_PATH.read_text(encoding="utf-8")),
        "| {team_config_path} | — | — | Team config path from the orchestrator "
        "persona's §2; present only when a team config exists |",
        "bootstrap.md Session Placeholder Variables")


def test_bootstrap_team_config_path_dropped_without_a_team_config():
    _assert_phrase(
        _normalize(BOOTSTRAP_PATH.read_text(encoding="utf-8")),
        "It exists only when a team config exists; when none does, drop every "
        "sentence that uses it.",
        "bootstrap.md Session Placeholder Variables")


def _dispatch_blocks():
    """(command, spawn line number, block text) for every specialist dispatch
    in commands/*.md. A block runs from the line after the previous spawn
    literal in the same file to its own spawn literal, and is a dispatch only
    when it contains a TaskCreate; a spawn with no TaskCreate before it (the
    canonical Agent() form) is a template, not a dispatch."""
    blocks = []
    for path in sorted((PLUGIN_ROOT / "commands").glob("*.md")):
        if path.name in PEER_LINE_EXEMPT:
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        prev = -1
        for i, line in enumerate(lines):
            if SPAWN_LITERAL not in line:
                continue
            span = lines[prev + 1:i]
            prev = i
            if any(TASK_CREATE_LITERAL in ln for ln in span):
                blocks.append((path.name, i + 1, _normalize("\n".join(span))))
    assert blocks, "no dispatch block found in commands/"
    return blocks


def _block_id(block):
    return f"{block[0]}:{block[1]}"


_SUBJECT = re.compile(r'TaskCreate\(subject="([^"]*)"')


def _merged_dispatches(text):
    """Problems that mean one block holds more than one specialist dispatch:
    more than one TEACHBACK TaskCreate, or more than one role-subject
    TaskCreate that is not a teachback ("role: work"). Secretary subjects are
    excluded: a block may create a secretary task without spawning it."""
    subjects = _SUBJECT.findall(text)
    teachbacks = [s for s in subjects if ": TEACHBACK for" in s]
    work = [s for s in subjects
            if ": " in s and ": TEACHBACK for" not in s
            and not s.startswith("secretary:")]
    problems = []
    if len(teachbacks) > 1:
        problems.append(f"{len(teachbacks)} TEACHBACK TaskCreates")
    if len(work) > 1:
        problems.append(f"{len(work)} specialist work TaskCreates: {work}")
    return problems


TEAM_CONFIG_CLAUSE = (
    'idle peers stay consultable.", plus the "Team config: {path}" line '
    'when §13 calls for it')


@pytest.mark.parametrize(
    "block", [b for b in _dispatch_blocks() if b[0] != REVIEW_COMMAND],
    ids=_block_id)
def test_each_one_line_peer_instruction_carries_team_config_clause(block):
    """The copyable line carries the Team config addition itself, not only by
    reference to §13. The warm-reviewer line in peer-review names its own
    peers and is out of scope."""
    command, line, text = block
    _assert_phrase(text, TEAM_CONFIG_CLAUSE, f"{command}:{line}")


@pytest.mark.parametrize("block", _dispatch_blocks(), ids=_block_id)
def test_each_dispatch_block_holds_one_dispatch(block):
    command, line, text = block
    assert _merged_dispatches(text) == [], (
        f"commands/{command}: the block spawned at line {line} merges "
        f"dispatches: {_merged_dispatches(text)}")


def test_merged_block_guard_fires_on_synthetic_merge():
    merged = (
        'TaskCreate(subject="auditor: concurrent quality observation") '
        'TaskCreate(subject="test-engineer: TEACHBACK for {feature}") '
        'TaskCreate(subject="test-engineer: test {feature}") '
        'TaskCreate(subject="architect: TEACHBACK for {feature}")')
    assert len(_merged_dispatches(merged)) == 2
    single = (
        'TaskCreate(subject="secretary: harvest pending HANDOFFs") '
        'TaskCreate(subject="test-engineer: TEACHBACK for {feature}") '
        'TaskCreate(subject="test-engineer: test {feature}")')
    assert _merged_dispatches(single) == []


@pytest.mark.parametrize("block", _dispatch_blocks(), ids=_block_id)
def test_every_dispatch_block_carries_peer_line(block):
    command, line, text = block
    assert PEER_LINE_CORE in text or PEER_LINE_CORE_ORCHESTRATE in text, (
        f"commands/{command}: the dispatch spawned at line {line} names no "
        f"peers between its TaskCreate and its spawn")
    assert any(p in text for p in PEER_LINE_PLACEMENTS), (
        f"commands/{command}: the dispatch spawned at line {line} does not "
        f"place the peers line in the text the teammate reads")
    if command == REVIEW_COMMAND:
        for rule in REVIEW_PEER_RULES:
            _assert_phrase(text, rule, f"commands/{command}:{line}")
        assert CONSULTABLE_PEERS not in text, (
            f"commands/{command}: warm reviewers must not get the open peer "
            f"line")
    else:
        _assert_phrase(text, CONSULTABLE_PEERS, f"commands/{command}:{line}")


def _spawning_commands():
    """Command files containing a PACT specialist spawn literal, derived from
    the filesystem so a new dispatching command joins the population."""
    found = {p.name: p for p in sorted((PLUGIN_ROOT / "commands").glob("*.md"))
             if SPAWN_LITERAL in p.read_text(encoding="utf-8")}
    assert found, "no command contains a specialist spawn literal"
    return found


def test_dispatch_blocks_cover_every_spawning_command():
    # Population control: every non-exempt command with a spawn literal
    # yields at least one dispatch block, so a parser that finds nothing in
    # a file cannot pass by vacuity.
    covered = {b[0] for b in _dispatch_blocks()}
    assert covered == set(_spawning_commands()) - set(PEER_LINE_EXEMPT)


def test_auditor_dispatch_is_a_block():
    assert any("auditor: concurrent quality observation" in b[2]
               for b in _dispatch_blocks()), (
        "the auditor dispatch is not parsed as a dispatch block")


def test_peer_line_exemptions_are_spawning_commands():
    stale = sorted(set(PEER_LINE_EXEMPT) - set(_spawning_commands()))
    assert stale == [], f"exemptions that no longer spawn specialists: {stale}"


# H. No adapter-specific roster path in the skill section or the charter.
# The orchestrator's prompting structure names the team config path on
# purpose, so it is outside this check.

@pytest.mark.parametrize("surface", ["skill-section", "charter"])
def test_no_adapter_roster_path_in_skill_or_charter(surface):
    if surface == "skill-section":
        text = _peer_section()
        assert "Team config:" in text, "control phrase not found"
    else:
        text = _normalize(CHARTER_PATH.read_text(encoding="utf-8"))
        assert "Pre-Send Self-Check" in text, "control phrase not found"
    leaked = [t for t in ADAPTER_PATH_TOKENS if t in text]
    assert not leaked, f"{surface}: adapter roster path tokens {leaked}"


# I. Every roster-path site carries the team-config condition. Population: each
# sentence in agents/, commands/, skills/ and protocols/ that names the roster
# path (Team config, roster path, {team_config_path}). Each one states that a
# team config exists, defers to §13, fills a {team_config_path} placeholder
# whose fill rule in the same file says to drop it when no team config
# exists, or is a read-side
# sentence on the explicit allowlist below. A config-less session has no file
# at that path, so an unconditional site sends a path to a missing file.

# Two limits of a sentence-level scan: two sentences merged into one let a
# condition in one cover the other, and a condition in another clause of the
# same sentence counts for the whole sentence. The phrase pins above bind the
# exact clauses at the sites that exist. The token also skips wordings no
# shipped site uses, such as "path to the team config" and "team config file".
ROSTER_PATH_TOKEN = re.compile(
    r"Team config|(?i:team config:)|roster path|\{team_config_path\}"
    r"|(?i:team[- ]config path)")
TEAM_CONFIG_CONDITION = re.compile(
    r"\b(?:when|whenever|while|if|where) a team config exists\b", re.IGNORECASE)
SECTION_13_DEFERRAL = "when §13 calls for it"
PLACEHOLDER = "{team_config_path}"
PLACEHOLDER_DROP_RULE = re.compile(
    r"\bwhen no team config exists, drop\b", re.IGNORECASE)
# Read-side sentences: they read a path the teammate was given, or list where
# a roster can come from; neither tells the lead to send one.
ROSTER_PATH_READ_SIDE = (
    ("skills/pact-agent-teams/SKILL.md", "you MUST drain your inbox: read"),
    ("skills/pact-agent-teams/SKILL.md",
     "If you have no Team config: path, the drain cannot run"),
    ("skills/pact-agent-teams/SKILL.md", "Best-effort, fail-safe."),
    ("skills/pact-agent-teams/SKILL.md",
     "The platform must make the roster reachable from your context"),
    ("skills/pact-agent-teams/SKILL.md",
     "State the drain in the boundary message."),
)


def _sentences(text):
    """Sentences of a markdown file: headings dropped, list items and blank
    lines are boundaries, backticks stripped, whitespace collapsed."""
    out = []
    for block in re.split(r"\n\s*\n|\n(?=\s*(?:[-*]|\d+\.)\s)", text):
        lines = [ln for ln in block.splitlines()
                 if not ln.lstrip().startswith("#")]
        flat = re.sub(r"\s+", " ", " ".join(lines).replace("`", "")).strip()
        out += [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\"*(\[])", flat) if s]
    return out


def _roster_path_sites(root=PLUGIN_ROOT):
    sites = []
    for top in AGENT_LOADED_DIRS:
        for path in sorted((root / top).rglob("*.md")):
            rel = path.relative_to(root).as_posix()
            for s in _sentences(path.read_text(encoding="utf-8")):
                if ROSTER_PATH_TOKEN.search(s):
                    sites.append((rel, s))
    return sites


def _unconditional_roster_path_sites(root=PLUGIN_ROOT):
    sites = _roster_path_sites(root)
    governed = {rel for rel, s in sites
                if PLACEHOLDER in s and PLACEHOLDER_DROP_RULE.search(s)}
    bad = []
    for rel, s in sites:
        if TEAM_CONFIG_CONDITION.search(s) or SECTION_13_DEFERRAL in s:
            continue
        if PLACEHOLDER in s and rel in governed:
            continue
        if any(rel == f and a in s for f, a in ROSTER_PATH_READ_SIDE):
            continue
        bad.append(f"{rel}: {s[:160]}")
    return bad


def test_every_roster_path_site_states_the_team_config_condition():
    assert len(_roster_path_sites()) >= 10, "population control: too few sites"
    bad = _unconditional_roster_path_sites()
    assert bad == [], "roster-path sites with no team-config condition:\n" + (
        "\n".join(bad))


@pytest.mark.parametrize("entry", ROSTER_PATH_READ_SIDE,
                         ids=[a for _, a in ROSTER_PATH_READ_SIDE])
def test_each_read_side_exemption_matches_one_site(entry):
    f, anchor = entry
    hits = [s for rel, s in _roster_path_sites() if rel == f and anchor in s]
    assert len(hits) == 1, f"{f}: {anchor!r} matches {len(hits)} sites"
