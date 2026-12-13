"""
Pins for peer-to-peer communication prose: roster discovery, the split
between capped updates and uncapped questions, who-to-ask routing, and peer
naming on every dispatch.

Each test binds a whole load-bearing phrase, never a bare word, so deleting a
clause or inverting it (a dropped "not", "must" turned into "may", "every"
removed) turns that test red. Reading strips heading lines and backticks and
collapses whitespace, so a phrase wrapped across prose lines or rendered with
tool-name backticks is still found, and a heading cannot satisfy a phrase on
its own.

The routing-table test derives its population from agents/*.md, so shipping
a new agent without a routing row turns it red. Only the orchestrator is
exempt: the team-lead row covers it.

Traceability: Synaptic-Labs-AI/PACT-Plugin#1757.
"""

import re
from pathlib import Path

import pytest

from fixtures.tracked_files import tracked_files as _shared_tracked_files

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL_PATH = PLUGIN_ROOT / "skills" / "pact-agent-teams" / "SKILL.md"
CHARTER_PATH = PLUGIN_ROOT / "protocols" / "pact-communication-charter.md"
ORCHESTRATOR_PATH = PLUGIN_ROOT / "agents" / "pact-orchestrator.md"
AGENTS_DIR = PLUGIN_ROOT / "agents"
AGENT_LOADED_DIRS = ("agents", "commands", "skills", "protocols")

PEER_SECTION = "## Peer Communication"
PROMPTING_SECTION = "### Recommended Agent Prompting Structure"

OLD_CAP_SENTENCE = "Message each peer at most once per task"
CONDITIONAL_PEER_NAMING = re.compile(
    r"peer names? if concurrent|dispatched concurrently, include peer",
    re.IGNORECASE,
)
COMMAND_PEER_LINE = (
    'Name the peers per the orchestrator\'s Recommended Agent Prompting '
    'Structure (§13): "Your peers: {teammate-names} — idle peers stay '
    'consultable."'
)
# Every command Task B template that dispatches specialists. The cold
# reviewer has no Task B and is forbidden from messaging, so it is not here.
COMMAND_PEER_LINE_SITES = {
    "orchestrate.md": 4,   # PREPARE, ARCHITECT, CODE, TEST
    "comPACT.md": 2,       # concurrent and single dispatch
    "plan-mode.md": 1,     # consultation
    "peer-review.md": 1,   # warm reviewers
    "rePACT.md": 1,        # nested implementation
}

SPAWN_LITERAL = 'subagent_type="pact-'
PEER_LINE_LEAD_IN = (
    "Name the peers per the orchestrator's Recommended Agent Prompting "
    "Structure")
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


def _peer_section():
    return _normalize("\n".join(_raw_section(SKILL_PATH, PEER_SECTION)))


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
        "When the platform names no roster, the team-lead puts the "
        "team-config path in every spawn prompt or task description",
        "Peer Communication")


def test_teammate_without_roster_asks_team_lead():
    _assert_phrase(
        _peer_section(),
        "ask the team-lead for the path before you treat the team-lead as "
        "your only route to a peer",
        "Peer Communication")


# C and D. Roster reading is by name, shape-free, and names can be stale.

def test_roster_read_by_members_shape_free():
    section = _peer_section()
    _assert_phrase(section, "Resolve names from the config's members[]",
                   "Peer Communication")
    _assert_phrase(section, "Assume no fixed shape, count, or size",
                   "Peer Communication")


def test_listed_member_is_not_proof_of_live_process():
    _assert_phrase(
        _peer_section(),
        "A name can outlive its agent, so a listed member is not proof of a "
        "live process",
        "Peer Communication")


# E. The cap is split: updates capped, question exchanges not.

def test_old_cap_sentence_absent_everywhere():
    files = _tracked_markdown(AGENT_LOADED_DIRS)
    corpus = {p: _normalize(p.read_text(encoding="utf-8")) for p in files}
    # Positive control: the same reader over the same corpus finds a phrase
    # known to be present, so an empty or broken walk cannot pass.
    assert any("Peer messaging starts with discovery" in t
               for t in corpus.values()), "control phrase not found"
    hits = [str(p.relative_to(PLUGIN_ROOT)) for p, t in corpus.items()
            if OLD_CAP_SENTENCE in t]
    assert not hits, f"old one-message cap sentence still in: {hits}"


def test_message_kinds_and_update_cap():
    section = _peer_section()
    _assert_phrase(
        section, "start every peer message with question: or update:",
        "Peer Communication")
    _assert_phrase(
        section,
        "update: — output or news the peer did not ask for. At most one per "
        "peer per task",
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


# F. Routing covers every shipped role, and a missing answer escalates.

def _routing_roles():
    rows = [ln for ln in _raw_section(SKILL_PATH, PEER_SECTION)
            if ln.lstrip().startswith("|")]
    body = [r for r in rows[2:]]  # drop header and separator
    assert len(body) >= 2, "routing table not found in Peer Communication"
    roles = set()
    for row in body:
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        roles.update(re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", cells[-1]))
    return roles


def _shipped_roles():
    stems = sorted(p.stem for p in AGENTS_DIR.glob("pact-*.md"))
    assert stems, "no agents found"
    return {s[len("pact-"):] for s in stems}


def _missing_roles(table_roles, shipped):
    return sorted(r for r in shipped
                  if r not in ROUTING_EXEMPT and r not in table_roles)


def test_routing_table_covers_every_shipped_role():
    assert _missing_roles(_routing_roles(), _shipped_roles()) == []


def test_routing_table_has_team_lead_fallback():
    assert "team-lead" in _routing_roles()


def test_routing_population_is_derived_not_hardcoded():
    # A role the table cannot know about must be reported missing. Membership,
    # not equality, so a real missing row reds only the coverage test.
    shipped = _shipped_roles() | {"synthetic-role"}
    assert "synthetic-role" in _missing_roles(_routing_roles(), shipped)


def test_routing_exemptions_are_shipped_roles():
    assert set(ROUTING_EXEMPT) <= _shipped_roles()


def test_unanswered_question_escalates_to_team_lead():
    _assert_phrase(
        _peer_section(),
        "If you wake and the answer has not arrived, send the question to "
        "the team-lead — never drop it, and never re-send it to the peer",
        "Peer Communication")


# G. Peer naming is unconditional on every dispatch.

def test_no_conditional_peer_naming_in_agents_or_commands():
    files = _tracked_markdown(("agents", "commands"))
    corpus = {p: _normalize(p.read_text(encoding="utf-8")) for p in files}
    assert any("idle peers stay consultable" in t for t in corpus.values()), (
        "control phrase not found")
    hits = [str(p.relative_to(PLUGIN_ROOT)) for p, t in corpus.items()
            if CONDITIONAL_PEER_NAMING.search(t)]
    assert not hits, f"peer naming conditioned on concurrency in: {hits}"


def test_prompting_structure_names_peers_on_every_dispatch():
    text = _normalize("\n".join(
        _raw_section(ORCHESTRATOR_PATH, PROMPTING_SECTION)))
    _assert_phrase(text, 'Peers, on every dispatch: "Your peers:',
                   "Recommended Agent Prompting Structure")
    _assert_phrase(
        text, "Name each teammate this agent may consult, concurrent or not",
        "Recommended Agent Prompting Structure")
    _assert_phrase(
        text,
        'When the platform names no roster in a teammate\'s context, add '
        '"Team config: {path}", taken from your own context, never '
        'hardcoded',
        "Recommended Agent Prompting Structure")


def test_missing_peers_is_a_lead_defect():
    text = _normalize("\n".join(
        _raw_section(ORCHESTRATOR_PATH, PROMPTING_SECTION)))
    _assert_phrase(
        text,
        "A dispatch that names no peers, or that omits the roster path where "
        "the platform names none, is a lead defect",
        "Recommended Agent Prompting Structure")


@pytest.mark.parametrize(
    "command,expected", sorted(COMMAND_PEER_LINE_SITES.items()))
def test_command_dispatch_templates_carry_peer_line(command, expected):
    text = _normalize(
        (PLUGIN_ROOT / "commands" / command).read_text(encoding="utf-8"))
    count = text.count(_normalize(COMMAND_PEER_LINE))
    assert count == expected, (
        f"commands/{command}: expected the peer line {expected} time(s), "
        f"found {count}")


def _spawning_commands():
    """Command files containing a PACT specialist spawn literal, derived from
    the filesystem so a new dispatching command joins the population."""
    found = {p.name: p for p in sorted((PLUGIN_ROOT / "commands").glob("*.md"))
             if SPAWN_LITERAL in p.read_text(encoding="utf-8")}
    assert found, "no command contains a specialist spawn literal"
    return found


def test_every_spawning_command_carries_peer_line():
    missing = sorted(
        name for name, path in _spawning_commands().items()
        if name not in PEER_LINE_EXEMPT
        and PEER_LINE_LEAD_IN not in _normalize(
            path.read_text(encoding="utf-8")))
    assert missing == [], (
        f"commands that spawn specialists but name no peers: {missing}")


def test_peer_line_exemptions_are_spawning_commands():
    stale = sorted(set(PEER_LINE_EXEMPT) - set(_spawning_commands()))
    assert stale == [], f"exemptions that no longer spawn specialists: {stale}"


# H. No adapter-specific roster path in the protocol text.

@pytest.mark.parametrize("surface", ["skill-section", "charter"])
def test_no_adapter_roster_path(surface):
    if surface == "skill-section":
        text = _peer_section()
        assert "Team config:" in text, "control phrase not found"
    else:
        text = _normalize(CHARTER_PATH.read_text(encoding="utf-8"))
        assert "Peer Communication" in text, "control phrase not found"
    leaked = [t for t in ADAPTER_PATH_TOKENS if t in text]
    assert not leaked, f"{surface}: adapter roster path tokens {leaked}"
