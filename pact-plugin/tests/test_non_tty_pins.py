"""
Location: pact-plugin/tests/test_non_tty_pins.py
Summary: ENUMERATE-AND-ASSERT pins for the Agent Team dispatch contract and the
preserved non-TTY evidence (#1658/#1309/#1774). Every Agent(...) dispatch site
is named, team-scoped and ToolSearch-enabled, and carries the spawn flag rule:
`run_in_background: false` when the live Agent schema has that parameter,
otherwise left out. Sites are found by call shape in every tracked file an
agent loads, so a new file with an unruled site fails; the counted baseline
fails when the finder goes blind. The peer-review cold reviewer is the one
exempt call; the persona's elided template has a pin of its own. Ordered A–H recovery guidance is pinned by branch-specific markers
inside stable structural regions, and no shipped text may steer the lead back
to a spawn without the flag or tie the flag to an old runtime.
Used by: the full-suite merge gate (`cd pact-plugin && python3 -m pytest -q`,
no path argument).

Census provenance (measured at HEAD 5c8f7941, 2026-12-27):
  Agent dispatch sites: 13 total — agents/pact-orchestrator.md 1,
    commands/bootstrap.md 1, commands/comPACT.md 2, commands/orchestrate.md 6,
    commands/peer-review.md 1, commands/plan-mode.md 1, commands/rePACT.md 1.
  Doc-path sites: 13 tasks/{team_name} sites across 8 non-SSOT files
    (persona 2, orchestrate 1, teachback SKILL 1, agent-teams SKILL 3,
    state-recovery 1, scope-phases 1, completion-authority 3, scope-contract 1)
    + 6 SSOT mirror sites in protocols/pact-protocols.md + 2 teams/{team_name}
    sites (persona, bootstrap). W2's census recorded "13 sites (9 files)";
    the site counts agree (13/6/2), the file count differs by one (8 measured
    here vs 9 recorded there) — flagged in the TEST-phase HANDOFF, pinned at
    the measured number.
"""

from __future__ import annotations

import re
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from fixtures.tracked_files import SURFACE_GLOBS
from fixtures.tracked_files import tracked_files as _tracked_files

_TESTS_DIR = Path(__file__).resolve().parent
_PLUGIN_ROOT = _TESTS_DIR.parent


def _tracked_surface(pattern):
    relative = _PLUGIN_ROOT.relative_to(_PLUGIN_ROOT.parent).as_posix()
    return sorted(
        path for path in _tracked_files(_PLUGIN_ROOT.parent, relative)
        if Path(path.relative_to(_PLUGIN_ROOT)).match(pattern))

# LLM-loaded surfaces the census enumerates (agents, commands, skills,
# protocols). The SSOT (pact-protocols.md) is enumerated SEPARATELY from its
# extracts so per-class counts stay legible.
_AGENT_SURFACE_FILES = [
    _PLUGIN_ROOT / "agents" / "pact-orchestrator.md",
    *_tracked_surface("commands/*.md"),
]
_DOC_SURFACE_FILES = [
    *_AGENT_SURFACE_FILES,
    *_tracked_surface("skills/*/SKILL.md"),
    *_tracked_surface("protocols/*.md"),
]
_SSOT = _PLUGIN_ROOT / "protocols" / "pact-protocols.md"
_REPO_ROOT = _PLUGIN_ROOT.parent
_PERSONA = _PLUGIN_ROOT / "agents" / "pact-orchestrator.md"
_PLUGIN_README = _PLUGIN_ROOT / "README.md"
_ROOT_README = _REPO_ROOT / "README.md"
_AGENT_TEAMS_SKILL = _PLUGIN_ROOT / "skills" / "pact-agent-teams" / "SKILL.md"
_COMPLETION_AUTHORITY = _PLUGIN_ROOT / "protocols" / "pact-completion-authority.md"
_RUNBOOK = _TESTS_DIR / "runbooks" / "non-tty-harness-probe.md"
_STATE_RECOVERY = _PLUGIN_ROOT / "protocols" / "pact-state-recovery.md"
# Everything shipped that an agent loads or opens, plus both READMEs.
_SHIPPED_FILES = sorted(
    {path for pattern in SURFACE_GLOBS for path in _tracked_surface(pattern)}
    | {_PLUGIN_README, _ROOT_README})

# The ToolSearch literal carries backslash-escaped quotes inside Agent(...)
# prompt parameters; documentation regions use the unescaped form.
TOOLSEARCH_LOAD = 'ToolSearch \\"select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage\\"'
TOOLSEARCH_LITERAL = 'ToolSearch "select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage"'
SPAWN_FLAG = "run_in_background: false"
# The condition, with backticks stripped. The pins compare the whole form at
# each site: the bare condition would also match "never pass when ...".
_CONDITION = "when the live Agent schema has this parameter, otherwise leave it out"
_FENCED_RULE = f"pass {_CONDITION}"
_INLINE_RULE = f"Pass {SPAWN_FLAG} {_CONDITION}."
_FLAG_VALUE = re.compile(r"(?<![\w-])run_in_background\s*[:=]\s*(\w+)")
_AGENT_BACKGROUND_PARAMETER = re.compile(r"(?<![\w-])background\s*[:=]")
_SPAWN_FLAG_HEADING = "### Spawn flag for specialist dispatches"

_QUOTED = r'"(?:\\.|[^"\\])*"'
_AGENT_OPEN = re.compile(r"(?<![\w.])Agent ?\(")
# An Agent argument that has a value. A call with none is a mention.
_AGENT_ARGUMENT = re.compile(
    r"(?<![\w-])(?:name|team_name|subagent_type|description|prompt|run_in_background)"
    r"\s*[=:]\s*(?!\.\.\.)\S")
# One call: quoted strings are skipped whole, so a bracket in a prompt does not
# end it; one level of unquoted brackets is allowed.
_AGENT_CALL = re.compile(
    _AGENT_OPEN.pattern + rf'((?:[^()"]|{_QUOTED}|\([^()]*\))*)\)')
_COLD_REVIEWER = ("commands/peer-review.md", 'description="Cold diff-only review"')
# The persona's MANDATORY template: a shape with elided values, pinned whole.
_PERSONA_TEMPLATE = (
    "agents/pact-orchestrator.md",
    f'name=..., team_name="{{team_name}}", subagent_type=..., description=..., {SPAWN_FLAG}, prompt=...',
)

# Measured per-file baseline of Agent dispatch sites (13 total).
EXPECTED_AGENT_SITES = {
    "agents/pact-orchestrator.md": 1,
    "commands/bootstrap.md": 1,
    "commands/comPACT.md": 2,
    "commands/orchestrate.md": 6,
    "commands/peer-review.md": 1,
    "commands/plan-mode.md": 1,
    "commands/rePACT.md": 1,
}

# Each branch has a stable heading and a positive control from its own contract,
# not a whole-paragraph snapshot shared by every documentation surface.
_RECOVERY_BRANCHES = (
    ("A. **Load deferred tools.**", TOOLSEARCH_LITERAL),
    ("B. **Check the lead session.**", "start the required new session"),
    ("C. **Compare the call with the live Agent schema.**", "the lead adds it."),
    ("D. **Confirm named-teammate creation and addressability.**", "ordinary subagent"),
    ("E. **Apply display-mode inheritance.**", "`--settings`"),
    ("F. **Replace the failed teammate once, after a correction.**", "do not respawn: go to G"),
    ("G. **Relay residual structured content.**", "`SendMessage` reaches `team-lead` or `main`"),
    ("H. **Stop on messaging failure.**", "team-formation/messaging"),
)

# Actor-local controls parallel to _RECOVERY_BRANCHES. Each pair is
# (required markers, role-confusion markers forbidden in that branch).
_RECOVERY_ROLE_CONTROLS = (
    ((
        "The actor missing Task tools runs",
        "the teammate reports the exact missing tools and load result",
        "then stops implementation work and idles",
        "The lead's own successful ToolSearch proves only the lead's tool surface, never the teammate's.",
    ), ()),
    ((
        "The lead checks its own four Task tools",
        "the lead fixes the session opt-in/settings and must start the required new session",
        "the teammate does not restart the session.",
    ), ("the teammate must restart the session", "the teammate restarts the session")),
    ((
        "The lead compares its dispatch with the live schema",
        "corrects every fault in it before any replacement.",
        "Teammate creation requires agent teams enabled and a named, non-fork, non-isolation "
        "Agent call, from an interactive session or a cloud session.",
        "The lead corrects `Task(...)`",
        "a missing `name`, fork/isolation, or non-interactive `-p` usage.",
        "When the live schema has `run_in_background` and the dispatch left out "
        "`run_in_background: false`, the lead adds it.",
        "Never add a parameter absent from the live schema or substitute "
        "subagent-definition frontmatter for an Agent argument; "
        "the teammate does not rewrite the lead's call.",
    ), ("the teammate rewrites the lead's call", "the teammate must rewrite the lead's call",
        "skip D and E")),
    ((
        "The lead uses platform spawn, roster, and messaging evidence",
        "the lead corrects team enablement/registration instead.",
    ), ()),
    ((
        "The lead checks the actual teammate display mode",
        "the lead checks `--tools`/deny rules and environment forwarding through `--settings`",
        "then corrects launch configuration before replacement; the teammate does not change it.",
    ), ("the teammate changes launch configuration", "the teammate must change launch configuration")),
    ((
        "Do this only when C, D or E corrected the call or its launch.",
        "The lead stops the failed teammate with `TaskStop`, by name, or by the agent ID "
        "its spawn returned when it had no name.",
        "The lead treats a not-found error as already stopped, leaves its tasks open under the same owner",
        "spawns one replacement: the corrected call, with the tasks' owner as its name "
        "and the same prompt.",
        "The lead sends nothing to the stopped teammate between the stop and the respawn.",
        "If C, D and E corrected nothing, or the replacement also lacks Task tools, "
        "do not respawn: go to G.",
        "The teammate never changes the dispatch.",
    ), ("the teammate changes the dispatch", "the teammate must change the dispatch")),
    ((
        "the lead sends the teammate a `SendMessage` that recovery is finished, with the text of "
        "its tasks; the teammate may read a blocked task's text but does not start that task.",
        "The teammate relays its teachback, HANDOFF, briefing or audit signal to the lead.",
        "The lead writes the metadata, makes the status changes the teammate cannot make, "
        "and sends the text of each later task.",
    ), ()),
    ((
        "the teammate cannot relay and stops/idles.",
        "The lead reports the team-formation/messaging blocker",
    ), ()),
)

_ROOT_ROLE_MARKERS = (
    "after the first spawn in a session, the secretary included, the teammate's first message "
    "MUST demonstrate access to `TaskList`, `TaskUpdate`, and `SendMessage`.",
    "the teammate may load deferred tools",
    "it reports exact evidence and stops implementation work while the lead takes over",
    "The lead must not treat its own successful tool load as the teammate's",
    "The lead must check the lead session",
    "compare the dispatch with the live Agent schema",
    "confirm registration and addressability",
    "then apply display-mode inheritance",
    "Only the lead may replace a teammate, once, after these checks, and only when "
    "one of them corrected the call or its launch.",
    "the teammate relays the structured content for the lead to write",
    "the teammate stops and the lead reports the team-formation/messaging blocker",
)

_STALE_SCHEMA_CLAIMS = (
    "Prose says a parameter is not available, parameter list shows it: PASS IT.",
    "Dispatch template and parameter list disagree: that is a FINDING. Report it. Do not select one.",
)

# Wording that sent the lead back to a spawn without the flag, or tied the flag
# to an old runtime, matched within one paragraph. The two common phrases count
# only in a paragraph about spawning. Each pattern has a removed phrase that it
# must still catch.
_ABOUT_SPAWNING = r"^(?=.*(?:spawn|dispatch|teammate|Task tools)).*"
_STALE_STEERING = (
    (r"flagless", "follow the current named flagless contract"),
    (_ABOUT_SPAWNING + r"older[ \w-]{0,12}(?:non-TTY|runtime|environment|harness)",
     "For an older non-TTY runtime, the teammate never applies it"),
    (_ABOUT_SPAWNING + r"legacy[- ](?:only|branch|note|dispatch|non-TTY)",
     "For Agent Team dispatch, the ordered legacy branch only when every guard matches"),
    (r"spawn-mode cause", "rather than inferring a spawn-mode cause"),
    (r"schema presence alone", "schema presence alone selects neither"),
    (r"execution-mode argument", "Do not add an execution-mode argument"),
    (r"expressibility, not necessity", "Schema presence is expressibility, not necessity"),
)

_STALE_FIRST_SPAWN_CLAIMS = (
    "the dispatch was malformed",
    "corrects the dispatch shape, and re-spawns",
)

# The realigned-name citation every documented raw-read path site must carry
# within +/-3 lines (same line, or the sentence that explains the segment).
CITATION = "pact-session-context.json"
_CITATION_WINDOW = 3

# Sites deliberately covered-adjacent (W2 disposition, lead-accepted): the
# Read-Trigger Precondition's ordering point re-embeds the same cat command
# whose citation sits 11 lines above in the same section (completion-authority
# extract + its byte-mirrored SSOT region). Keyed by 0-based per-file
# occurrence index of tasks/{team_name}, so line drift does not rot the pin.
_TASKS_PATH = re.compile(r"tasks/\{team_name\}")
_TEAMS_PATH = re.compile(r"teams/\{team_name\}")
_COVERED_ADJACENT = {
    ("protocols/pact-completion-authority.md", 2),
    ("protocols/pact-protocols.md", 4),
}


def _rel(path: Path) -> str:
    return str(path.relative_to(_PLUGIN_ROOT))


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _section(text: str, start: str, end: str) -> str:
    """Return a non-empty structural region; missing delimiters fail loudly."""
    assert text.count(start) == 1, f"expected one {start!r} delimiter"
    after_start = text.split(start, 1)[1]
    assert end in after_start, f"missing {end!r} after {start!r}"
    section = after_start.split(end, 1)[0]
    assert section.strip(), f"empty region between {start!r} and {end!r}"
    return section


def _current_recovery_regions() -> dict[str, str]:
    return {
        "persona": _section(
            _read(_PERSONA),
            "#### First-spawn verification (HARD-RULE)",
            "#### Hook WARN signals are STOP signals",
        ),
        "plugin README": _section(
            _read(_PLUGIN_README),
            "### Current Agent Team dispatch recovery",
            _SPAWN_FLAG_HEADING,
        ),
        "root README": _section(
            _read(_ROOT_README),
            "#### If specialist agents will not spawn",
            "### Optional dependencies",
        ),
        "agent-teams skill": _section(
            _read(_AGENT_TEAMS_SKILL), "## Dispatch recovery", "## Progress Reporting"
        ),
        "completion authority": _section(
            _read(_COMPLETION_AUTHORITY), "### Dispatch recovery", "### Acceptance —"
        ),
        "protocol SSOT": _section(
            _read(_SSOT), "### Dispatch recovery", "### Acceptance —"
        ),
        "runbook diagnostics": _section(
            _read(_RUNBOOK),
            "## §3 Current Agent Team dispatch diagnostics",
            "## §4 Historical evidence",
        ),
    }


def _recovery_branch_slices(name: str, region: str) -> dict[str, str]:
    positions = []
    for heading, _ in _RECOVERY_BRANCHES:
        assert region.count(heading) == 1, f"{name} does not have one {heading}"
        positions.append(region.index(heading))
    assert positions == sorted(positions), f"{name}: recovery branches are out of order"
    slices = {}
    for index, (heading, _) in enumerate(_RECOVERY_BRANCHES):
        start = positions[index] + len(heading)
        end = positions[index + 1] if index + 1 < len(positions) else len(region)
        slices[heading] = region[start:end]
    return slices


def _collapsed(text: str) -> str:
    return " ".join(text.split())


def _plain(text: str) -> str:
    return _collapsed(text.replace("`", ""))


def _root_first_spawn_summary(text: str) -> str:
    return _section(
        text,
        "**First-spawn HARD-STOP verification**",
        "**Structural verification discipline**",
    )


def _runbook_arms() -> dict[str, str]:
    text = _read(_RUNBOOK)
    return {
        "LOCAL RUN": _section(text, "## §1 LOCAL RUN", "## §2 CLOUD RUN"),
        "CLOUD RUN": _section(
            text, "## §2 CLOUD RUN", "## §3 Current Agent Team dispatch diagnostics"
        ),
    }


def _agent_dispatch_sites(text: str, where: str = "text") -> list[tuple[int, str, str]]:
    """Every Agent(...) call that gives at least one argument a value, as
    (1-based line, arguments, rest of the call's last line). `Agent()`,
    `Agent(...)` and calls whose every value is `...` are mentions, not sites."""
    calls = list(_AGENT_CALL.finditer(text))
    assert len(calls) == len(_AGENT_OPEN.findall(text)), (
        f"{where}: an Agent( call does not close; write a mention as Agent()")
    return [
        (text.count("\n", 0, call.start()) + 1, call[1], text[call.end():].split("\n", 1)[0])
        for call in calls
        if _AGENT_ARGUMENT.search(_unquoted(call[1]))
    ]


def _unquoted(args: str) -> str:
    """The arguments with every quoted value blanked: prompt text is no argument."""
    return re.sub(_QUOTED, '""', args)


def _specialist_sites() -> list[tuple[str, int, str, str]]:
    """(rel, line, arguments, rest) for each shipped site but the cold reviewer
    and the persona's elided template, which have pins of their own."""
    return [
        (rel, lineno, args, rest)
        for rel, lineno, args, rest in _all_sites()
        if not _is_cold_reviewer(rel, args) and (rel, args) != _PERSONA_TEMPLATE
    ]


def _all_sites() -> list[tuple[str, int, str, str]]:
    return [
        (rel, lineno, args, rest)
        for path in _SHIPPED_FILES
        for rel in [path.relative_to(_REPO_ROOT).as_posix().removeprefix("pact-plugin/")]
        for lineno, args, rest in _agent_dispatch_sites(_read(path), rel)
    ]


def _is_cold_reviewer(rel: str, args: str) -> bool:
    return rel == _COLD_REVIEWER[0] and _COLD_REVIEWER[1] in args


def _rule_fault(args: str, rest: str) -> str | None:
    """What a specialist site lacks of the spawn flag rule, or None."""
    code = _unquoted(args)
    values = _FLAG_VALUE.findall(code)
    if values != ["false"]:
        return f"run_in_background values are {values}, not one false"
    if "\n" in args:
        line = next(line for line in code.split("\n") if "run_in_background" in line)
        ruled = line.partition("#")[2].strip() == _FENCED_RULE
    else:
        ruled = _plain(rest).startswith(_INLINE_RULE) or rest.strip() == f"# {_FENCED_RULE}"
    return None if ruled else "the flag's condition is missing or reworded"


def _sites_with_citation(lines: list[str], pattern: re.Pattern) -> list[tuple[int, bool]]:
    """Per occurrence of the path pattern: (1-based line, cited-within-window)."""
    out: list[tuple[int, bool]] = []
    for n, line in enumerate(lines, start=1):
        if not pattern.search(line):
            continue
        lo, hi = max(0, n - 1 - _CITATION_WINDOW), min(len(lines), n + _CITATION_WINDOW)
        out.append((n, any(CITATION in lines[k] for k in range(lo, hi))))
    return out


class TestCurrentAgentDispatchContract:
    """Agent Team calls are named, ToolSearch-enabled and carry the flag rule."""

    def test_census_baseline_is_13_sites(self):
        assert Counter(rel for rel, *_ in _specialist_sites()) == EXPECTED_AGENT_SITES

    def test_inline_and_multiline_sites_are_both_scanned(self):
        assert {"\n" in args for _, _, args, _ in _specialist_sites()} == {True, False}

    def test_every_site_carries_the_spawn_flag_and_its_condition(self):
        sites = _specialist_sites()
        assert sites
        faults = [
            f"{rel}:{lineno}: {fault}" for rel, lineno, args, rest in sites
            if (fault := _rule_fault(args, rest))
        ]
        assert not faults, "\n".join(faults)

    @pytest.mark.parametrize("text", [
        'Agent(\n  name="x",\n  prompt="run_in_background: false"\n)',
        'Agent(\n  run_in_background: true,  # ' + _FENCED_RULE + '\n  prompt="y"\n)',
        'Agent(\n  run_in_background: false,\n  prompt="y"\n)',
        'Agent(\n  run_in_background: false,  # never ' + _FENCED_RULE + '\n  prompt="y"\n)',
        '`Agent(subagent_type="x", run_in_background: false, prompt="a (b")` now.',
        '`Agent(subagent_type="x", run_in_background: false, prompt=<p>)` Do not p' + _INLINE_RULE[1:],
        'Agent(\n  name="x",\n  prompt=...\n)',
        'Agent(name: "x", prompt: "y")',
        'Agent (name="x", prompt="y")',
    ], ids=["only-in-prompt", "true", "no-condition", "negated", "inline-no-condition",
            "inline-negated", "one-value-elided", "colons", "space-before-bracket"])
    def test_an_unruled_site_is_found_and_faulted(self, text):
        [(_, args, rest)] = _agent_dispatch_sites(text)
        assert _rule_fault(args, rest)

    def test_a_one_line_call_may_carry_the_rule_as_a_comment(self):
        [(_, args, rest)] = _agent_dispatch_sites(
            f'Agent(name="x", {SPAWN_FLAG}, prompt="y")  # {_FENCED_RULE}')
        assert _rule_fault(args, rest) is None

    @pytest.mark.parametrize("text", [
        "Agent()", "Agent(...)", "Agent(subagent_type=..., prompt=...)", "AI Agent (Model + Tools)"])
    def test_a_mention_is_not_a_site(self, text):
        assert _agent_dispatch_sites(text) == []

    def test_every_site_is_named_and_team_scoped(self):
        for rel, lineno, args, _ in _specialist_sites():
            assert re.search(r"(?<![\w-])name\s*[=:]", _unquoted(args)), (
                f"{rel}:{lineno} lacks an explicit name parameter"
            )
            assert re.search(r"team_name\s*[=:]", _unquoted(args)), f"{rel}:{lineno} lacks team_name"
            assert not _AGENT_BACKGROUND_PARAMETER.search(_unquoted(args)), (
                f"{rel}:{lineno} passes a frontmatter key as an Agent argument"
            )

    def test_every_site_teaches_the_toolsearch_load(self):
        for rel, lineno, args, _ in _specialist_sites():
            assert TOOLSEARCH_LOAD in args, f"{rel}:{lineno} lacks the load line"

    def test_the_cold_reviewer_is_the_one_exempt_site(self):
        cold = [args for rel, _, args, _ in _all_sites() if _is_cold_reviewer(rel, args)]
        assert len(cold) == 1
        assert not re.search(
            r"(?<![\w-])(?:name|team_name|run_in_background)\s*[:=]", _unquoted(cold[0]))
        assert (
            "Leave run_in_background out of this call even when the live Agent schema has it."
            in _plain(_read(_PLUGIN_ROOT / _COLD_REVIEWER[0]))
        )
        assert "no name=, no team_name=, no run_in_background," in _plain(_read(_PERSONA))

    def test_mandatory_agent_template_states_the_rule(self):
        region = _section(
            _read(_PERSONA), "## 11. Agent Teams Dispatch", "**Teachback-Gated Dispatch**"
        )
        assert f"Specialists are spawned as teammates via `Agent({_PERSONA_TEMPLATE[1]})`." in region
        assert not _AGENT_BACKGROUND_PARAMETER.search(region)
        # Compared whole: a sentence added here could reverse the rule.
        [paragraph] = [_plain(line) for line in region.split("\n") if "**Spawn flag**" in line]
        assert paragraph == (
            f"> **Spawn flag**: {_INLINE_RULE} Read the schema in this session, "
            "loading the tool first if it is deferred. The schema check is the whole test: "
            "do not decide by harness, runtime version or memory. Put every spawn that is "
            "ready in one message, because an Agent call with the flag can hold you until "
            "that teammate first ends its turn."
        )

    def test_schema_disagreement_names_the_spawn_flag_as_the_settled_case(self):
        region = _section(
            _read(_PERSONA), "#### Which signal governs a tool call", "#### First-spawn verification"
        )
        for marker in (
            "parameter is expressible, not required",
            "never pass it merely because it appears in the schema",
            "when the parameter list has `run_in_background`, a specialist dispatch passes `false`.",
            "FINDING to diagnose, not a prohibition on choosing",
            "when the parameter list lacks `run_in_background`, leave it out and report nothing.",
        ):
            assert marker in region, f"schema-selection contract lacks {marker!r}"
        for stale in _STALE_SCHEMA_CLAIMS:
            assert stale not in region, f"schema-selection contract retains {stale!r}"

    @pytest.mark.parametrize("path", [_STATE_RECOVERY, _SSOT], ids=lambda path: path.name)
    def test_team_split_recovery_spawns_the_secretary_with_the_ruled_call(self, path):
        assert (
            "spawn the secretary with bootstrap Step 2's Agent call, as every spawn "
            "of the secretary in this item does" in _plain(_read(path))
        )


class TestNoTouchSurfacesSurvive:
    """Pre-decided dispositions (spec §6) pinned affirmatively."""

    def test_persona_bash_watcher_flag_survives_exactly_twice(self):
        # Two canonical homes: the watcher-launch instruction in §5
        # "Instrument the wait", and the teammate-deliverable arming sentence
        # appended to that same paragraph. The dispatch pins hold every Agent
        # site to false.
        assert _read(_PERSONA).count("run_in_background: true") == 2


class TestCurrentRecoveryContract:
    """Every recovery surface carries the same ordered, diagnosable tree."""

    def test_branch_markers_are_present_and_ordered(self):
        for name, region in _current_recovery_regions().items():
            branches = _recovery_branch_slices(name, region)
            for heading, control in _RECOVERY_BRANCHES:
                assert control in _collapsed(branches[heading]), (
                    f"{name} {heading} lacks its own control {control!r}"
                )

    def test_recovery_roles_are_actor_local(self):
        assert len(_RECOVERY_BRANCHES) == len(_RECOVERY_ROLE_CONTROLS), (
            f"role-control cardinality mismatch: {len(_RECOVERY_BRANCHES)} branches vs "
            f"{len(_RECOVERY_ROLE_CONTROLS)} control sets"
        )
        for name, region in _current_recovery_regions().items():
            branches = _recovery_branch_slices(name, region)
            for (heading, _), (required, forbidden) in zip(
                _RECOVERY_BRANCHES, _RECOVERY_ROLE_CONTROLS
            ):
                branch = _collapsed(branches[heading])
                for marker in required:
                    assert marker in branch, f"{name} {heading} lacks role marker {marker!r}"
                for marker in forbidden:
                    assert marker not in branch, f"{name} {heading} has role confusion {marker!r}"

    def test_branches_c_and_f_read_the_same_in_every_copy(self):
        # The persona's branch C alone names the right call beside the wrong one.
        persona_only = " instead of `Agent(...)` as the malformed spawn shape"
        for heading in (_RECOVERY_BRANCHES[2][0], _RECOVERY_BRANCHES[5][0]):
            copies = {
                name: _collapsed(_recovery_branch_slices(name, region)[heading]).replace(persona_only, "")
                for name, region in _current_recovery_regions().items()
            }
            assert len(copies) == 7
            assert len(set(copies.values())) == 1, f"{heading} differs between copies: {copies}"

    def test_root_first_spawn_summary_uses_ordered_recovery(self):
        summary = _root_first_spawn_summary(_read(_ROOT_README))
        ordered = (
            "load deferred tools",
            "check the lead session",
            "live Agent schema",
            "named teammate requirements",
            "registration and addressability",
            "display-mode inheritance",
            "Only the lead may replace a teammate, once",
            "`SendMessage` reaches the lead",
            "messaging also fails",
        )
        positions = []
        for marker in ordered:
            assert marker in summary, f"first-spawn summary lacks {marker!r}"
            positions.append(summary.index(marker))
        assert positions == sorted(positions), "first-spawn recovery is out of order"
        for stale in _STALE_FIRST_SPAWN_CLAIMS:
            assert stale not in summary, f"first-spawn summary retains {stale!r}"

    def test_root_first_spawn_summary_assigns_actor_roles(self):
        summary = _collapsed(_root_first_spawn_summary(_read(_ROOT_README)))
        positions = []
        for marker in _ROOT_ROLE_MARKERS:
            assert marker in summary, f"first-spawn summary lacks role marker {marker!r}"
            positions.append(summary.index(marker))
        assert positions == sorted(positions), "first-spawn actor roles are out of order"
        for _, forbidden in _RECOVERY_ROLE_CONTROLS:
            for marker in forbidden:
                assert marker not in summary, f"first-spawn summary has role confusion {marker!r}"

    def test_recovery_regions_offer_no_other_flag_value(self):
        for name, region in _current_recovery_regions().items():
            assert set(_FLAG_VALUE.findall(region)) == {"false"}, name
            assert not _AGENT_BACKGROUND_PARAMETER.search(region), (
                f"{name} permits an Agent background replacement"
            )


class TestNoStaleSpawnSteering:
    """No shipped text prefers a spawn without the flag or dates the rule."""

    @staticmethod
    def _scanned():
        texts = {path: _read(path) for path in _SHIPPED_FILES}
        runbook = _read(_RUNBOOK)
        history = _section(runbook, "## §4 Historical evidence", "## §5 Desktop arm")
        texts[_RUNBOOK] = runbook.replace(history, "")
        return texts

    def test_no_shipped_text_carries_stale_steering(self):
        texts = self._scanned()
        assert {_PERSONA, _SSOT, _AGENT_TEAMS_SKILL, _PLUGIN_README, _ROOT_README} <= set(texts)
        stale = [
            f"{path.relative_to(_REPO_ROOT)}: {hit[0][-80:]!r}"
            for path, text in texts.items()
            for paragraph in re.split(r"\n\s*\n", text)
            for pattern, _ in _STALE_STEERING
            for hit in re.finditer(pattern, _plain(paragraph), re.IGNORECASE)
        ]
        assert not stale, "\n".join(stale)

    @pytest.mark.parametrize("pattern, removed", _STALE_STEERING)
    def test_each_stale_pattern_catches_the_phrase_it_replaced(self, pattern, removed):
        assert re.search(pattern, removed, re.IGNORECASE)

    @pytest.mark.parametrize("text", [
        "Older n8n environments lack this node.", "Delete the legacy branch first."])
    def test_wording_that_is_not_about_spawning_is_left_alone(self, text):
        assert not [pattern for pattern, _ in _STALE_STEERING if re.search(pattern, text, re.IGNORECASE)]

    def test_plugin_readme_states_the_rule(self):
        section = _section(_read(_PLUGIN_README), _SPAWN_FLAG_HEADING, "## What You Get")
        assert _plain(section) == (
            f"Every specialist dispatch follows one rule: pass {SPAWN_FLAG} {_CONDITION}. "
            "In a cloud session, a specialist spawned without it can come up without its Task "
            "tools. PACT's commands carry the rule, so you do not need to set anything."
        )

    def test_runbook_history_is_dated_and_not_current_guidance(self):
        history = _section(
            _read(_RUNBOOK), "## §4 Historical evidence", "## §5 Desktop arm"
        )
        for marker in (
            "#1658",
            "2.1.303",
            SPAWN_FLAG,
            "not current dispatch guidance",
        ):
            assert marker in history, f"historical region lacks {marker!r}"
        assert not _AGENT_BACKGROUND_PARAMETER.search(history)


class TestCurrentProbeArms:
    """Current ARM slices follow the flag rule and retain their positive controls."""

    def test_runbook_states_the_rule_and_when_the_cloud_arm_is_required(self):
        intro = _plain(_read(_RUNBOOK).split("## §0", 1)[0])
        assert f"**The spawn flag rule:** pass {SPAWN_FLAG} {_CONDITION}." in intro
        assert "A later commit that touches the dispatch shape needs arm 0 again" in intro
        assert "needs the CLOUD RUN before merge, at the final commit that changes behavior." in intro

    def test_current_arms_follow_the_flag_rule_and_keep_controls(self):
        for name, arm in _runbook_arms().items():
            assert "apply the spawn flag rule" in _plain(arm), f"{name} ignores the flag rule"
            assert not _AGENT_BACKGROUND_PARAMETER.search(arm), (
                f"{name} permits an Agent background replacement"
            )
            for marker in (
                TOOLSEARCH_LITERAL,
                "TaskList",
                "`name`",
                "`team_name`",
                "live Agent schema",
                "claude --version",
                "matched positive control",
            ):
                assert marker in arm, f"{name} lacks control {marker!r}"

    def test_cloud_arm_keeps_the_full_ceremony(self):
        arm = _runbook_arms()["CLOUD RUN"]
        for marker in ("full teachback", "`metadata.handoff`", "lead accepts and completes"):
            assert marker in arm, f"CLOUD RUN lacks ceremony marker {marker!r}"

    def test_cloud_arm_reads_a_missing_control_as_no_evidence(self):
        arm = _plain(_runbook_arms()["CLOUD RUN"])
        for marker in (
            "If arm 1 also loads all five, the run does not show that the flag helped",
            "arms 0 to 3 are NOT-EXERCISED, not passed",
        ):
            assert marker in arm, f"CLOUD RUN lacks reading {marker!r}"

    def test_the_first_cloud_paste_does_not_point_at_the_spawn_call(self):
        # A mention would teach the lead the answer the as-shipped arm tests for.
        paste = _section(_runbook_arms()["CLOUD RUN"], "Paste 1:", "Paste 2:")
        assert "/PACT:bootstrap" in paste
        assert not re.search(
            r"background|foreground|\bflag|schema|argument|parameter|propert", paste, re.IGNORECASE)


# Sentences that tell the lead or a teammate to act, wait or refrain, held whole
# so that deleting or reversing one fails here. The protocol mirror is compared
# with its extract by verify-protocol-extracts.sh.
@pytest.mark.parametrize("rel, sentences", [
    # The auditor's spawn can hold the lead, and only the lead can release the coders.
    ("agents/pact-auditor.md",
     "4. SET the intentional_wait task metadata (reason awaiting_coder_output, resolver lead) "
     "and end your first turn. Do not poll for coder output in this turn: your spawn can hold "
     "the orchestrator until the turn ends, and no coder can start work while it is held. "
     "5. The orchestrator wakes you with SendMessage when coders start work, or as soon as "
     "your spawn returns when a coder was already working. After that, the orchestrator's "
     "stage-ready relay wakes you each time a coder stages. On each wake, CLEAR the wait and go "
     "to Phase B. If there is nothing to audit yet, poll git status --porcelain on a bounded "
     "cadence within that turn. When the cadence is exhausted, SET the same wait again and end "
     "the turn."),
    ("protocols/pact-audit.md",
     "SET intentional_wait (reason awaiting_coder_output, resolver lead) and end the first turn "
     "without polling: the auditor's spawn can hold the orchestrator until that turn ends, and "
     "no coder can start work while it is held. The first wake is the orchestrator's SendMessage "
     "after it accepts a coder's teachback, or as soon as the auditor's spawn returns when a coder "
     "was already working; each later wake is the orchestrator's stage-ready relay. No PACT hook "
     "sends a message, so do not end a turn with a background process as the route back; "
     "backgrounding a long command is fine while the auditor stays in its turn and polls it. "
     "On each wake, CLEAR the wait. If there is no output yet, poll git status --porcelain on a "
     "bounded cadence within that turn; when the cadence is exhausted, SET the same wait again "
     "and end the turn."),
    ("commands/orchestrate.md",
     "The auditor ends its first turn after warm-up and waits for you. Once you accept the first "
     "coder teachback, send it a wake-signal SendMessage: \"coders started — observe their work "
     "now.\" One wake covers teachbacks accepted together. If a coder was already working when you "
     "spawned the auditor, send this wake as soon as the spawn returns."),
    ("commands/orchestrate.md",
     "Follow the standard dispatch pattern (TaskCreate + TaskUpdate + the phase's canonical "
     "dispatch form)."),
    ("commands/comPACT.md",
     "Wake it with SendMessage once you accept the first coder teachback, or as soon as its spawn "
     "returns when a coder was already working, and again on every stage-ready, as **Dispatch "
     "auditor** in [orchestrate.md](orchestrate.md) describes."),
    # The first spawn is checked, and may be replaced once or relayed for.
    ("agents/pact-orchestrator.md",
     "you do NOT complete it unless branch G of First-spawn verification (§11) applies to the "
     "secretary, and completing it does not end the secretary's role."),
    ("agents/pact-orchestrator.md",
     "After your first spawn in a session, the secretary included — and after any subsequent spawn"),
    ("agents/pact-secretary.md",
     "If your Task tools are still missing after the team-lead's dispatch recovery, say so in the "
     "briefing SendMessage; the team-lead then completes this task for you."),
    ("commands/bootstrap.md",
     "One exception: when the secretary still lacks Task tools and branch G of the persona's "
     "First-spawn verification applies, complete the briefing task yourself once the briefing arrives."),
    ("commands/bootstrap.md",
     "Spawn the secretary **only once per session**, except for the one replacement that branch F "
     "of the persona's First-spawn verification allows —"),
    ("protocols/pact-completion-authority.md",
     "If the secretary still lacks Task tools and branch G of Dispatch recovery applies, the "
     "team-lead completes the briefing task once the briefing arrives."),
    ("README.md",
     "If spawned specialists report Task tools missing, follow [current Agent Team dispatch "
     "recovery](#current-agent-team-dispatch-recovery) below, which includes the spawn flag check."),
    ("commands/comPACT.md",
     "**Concurrent-audit coverage check**: when you dispatched an auditor, do the check of "
     "this name in [orchestrate.md](orchestrate.md) after the last commit and before the next "
     "step, where that text says before TEST."),
    ("protocols/pact-audit.md",
     "Before dispatching TEST, or before you close a comPACT, confirm one of: audit_summary is "
     "present, or an audit has been dispatched against the committed artifact."),
    # What decides the live run, and with it the merge.
    ("tests/runbooks/non-tty-harness-probe.md",
     "the change is runtime-confirmed only when the LOCAL RUN (interactive TTY) AND the CLOUD "
     "RUN both pass."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "If the live schema has the parameter, every Agent call carries false; then record check "
     "9 as NOT-EXERCISED for the schema-lacks-it case, and the other checks decide the run."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "| 1 | Registration unchanged | teams/<team>/config.json members[] contains team-lead, "
     "secretary, t1, t2 | | 2 | Concurrency unchanged | both teammates join/start within ~5s "
     "of each other, by joinedAt in teams/<team>/config.json | | 3 | Task tools load | all "
     "four are callable after one ToolSearch select, loaded by it or already there; TaskList "
     'works after | | 4 | Sends delivered | both SendMessage(to="team-lead") reach the lead | '
     "| 5 | Zero NEW hook advisories | compare hook stderr/warnings against the released-build "
     "session | | 6 | Misstamp guard LIVE | pact-session-context.json has a harness key, and "
     'it is "" (or transcript-mapped CLI) — NOT non_tty | | 7 | No name split | the '
     "SessionStart prose team name == context team_name (a realigned short name in TTY) | | 8 "
     "| Run identity recorded | §0 item 8 names the launcher/display mode, claude --version "
     "output, build SHA, and live Agent schema | | 9 | Flag follows the schema | the live "
     "schema lacks run_in_background; every Agent call, copied from the transcript, leaves it "
     "out; no call is refused for leaving it out |"),
    ("tests/runbooks/non-tty-harness-probe.md",
     "Checks 1 to 6, 8 and 9 must hold, with the arm 0 row of §2.11. In both runs, a row whose "
     "evidence is missing from the report is NOT-EXERCISED, not passed: ask the lead for that "
     "item, and the gate stays open until it is there. Check 7 is not part of arm 0: it needs "
     "a patched build, and arm 0 runs the build as shipped. Paste 2 asks for the evidence of "
     "each check arm 0 needs. | # | Check | Pass | |---|-------|------| | 1 | Zero failed "
     "sends | teammate SendMessage delivered, apart from a first try to team-lead that the "
     "fallback then delivers; team-lead unreachable → main fallback exercised AND the lead "
     "receives it (sanctioned construction + NOT-EXERCISED recording: §2.9) | | 2 | Zero path "
     "misses | session-journal.jsonl records the agent_handoff event for Task B under the "
     "UUID-keyed store; the lead's raw cat "
     '"${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/tasks/{team_name}/{taskId}.json \\| jq '
     ".metadata.handoff resolves, {team_name} read from pact-session-context.json. The "
     "platform can remove the task files once every task is complete; the event alone then "
     "passes | | 3 | Zero false advisories | no teachback-skipped / completed-without-handoff "
     "advisories from task_lifecycle_gate / handoff_ordering_gate during the cycle | | 4 | "
     'Stamp correct | pact-session-context.json harness == "non_tty" | | 5 | Marker written | '
     "bootstrap-complete marker present | | 6 | **MUST-RECORD: which stamp input fired** | see "
     "below | | 7 | Env-forwarding diagnostic (separate session, optional) | one-shot capture "
     "executed and read (see §2.7) | | 8 | CLAUDE.md write-back skip-conditions | the "
     "observed shape is recorded (see §2.8) | | 9 | Run identity recorded | §0 item 8 names "
     "the cloud launcher/display mode, claude --version output, build SHA, and live Agent "
     "schema |"),
    ("tests/runbooks/non-tty-harness-probe.md",
     "The plugin root the session LOADED, as the Paste 2 report names it, must equal the "
     "installPath of the PACT@pact-plugin entry in ~/.claude/plugins/installed_plugins.json. "
     "Its version must be the version under test, and that entry's gitCommitSha must equal the "
     "commit in the script. If any of the three differs, the session ran another build: "
     "discard the run, fix the setup, and start a fresh session."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "| 0 | The build as shipped: the secretary, then one full pact-preparer cycle | MUST "
     "PASS. The live Agent schema has run_in_background; both calls carry false; the secretary "
     "completes its own briefing task; the preparer writes its own teachback and HANDOFF; the "
     "cycle completes; no respawn, and no hint from the user | | 1 | Probe teammate, argument "
     "left out | Control: record what loads. Expected: SendMessage only | | 2 | Same agent "
     "type and prompt, run_in_background: false | MUST PASS. All five tools are callable, "
     "loaded by ToolSearch or already there, and TaskList works | | 3 | Arm 1's teammate "
     "stopped with TaskStop, then spawned again under the same name with false | MUST PASS. "
     "Same result as arm 2, and the spawn result names probe-1. A not-found result from "
     "TaskStop counts as stopped | | Auditor | One pact-auditor and one pact-backend-coder, "
     "both spawned in one message as the shipped text says | MUST PASS. Both calls carry "
     "false; the auditor can use its Task tools and ends its first turn without waiting for "
     "the coder; the lead accepts the coder's teachback while the auditor's task is still "
     "open, then tells the auditor to observe, and wakes it again when the coder reports "
     "stage-ready; the auditor reports GREEN, YELLOW or RED | If arm 1 also loads all five, "
     "the run does not show that the flag helped: record it, take it to the user, and stop "
     "before the merge. If the live schema has no run_in_background, arms 0 to 3 are "
     "NOT-EXERCISED, not passed, and the gate stays open; the same holds for the auditor arm. "
     "Judge the auditor arm by the calls, messages and times in the Paste 4 report, not by the "
     "lead's summary. It fails if the auditor polled or waited for the coder's output in its "
     "first turn, however briefly. A poll is a third TaskList, a TaskList after it has set its "
     "wait, a second git status, a look at the coder's file, or any sleep or wait. Two "
     "TaskList reads, on arrival and for the assignments, and one git status are not. It also "
     "fails if either wake is missing, except that a second wake missing because the auditor's "
     "task was already complete is recorded, not failed."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "In arm 0, a hint is a message about spawning, tools or recovery; an answer to another "
     "question is not."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "Pastes 1 and 3 do not say what will be reported or judged, because that would lead the "
     "lead to the answer the arms test for."),
])
def test_instructions_someone_depends_on_are_kept_whole(rel, sentences):
    assert sentences in _plain(_read(_PLUGIN_ROOT / rel))


class TestDocPathSitesCiteTheRealignedName:
    """Each documented raw-read path names its team-name source: the session
    context, not the prose-minted short name."""

    def test_non_ssot_tasks_path_sites(self):
        total = 0
        for path in _DOC_SURFACE_FILES:
            if path == _SSOT:
                continue
            lines = path.read_text(encoding="utf-8").split("\n")
            for idx, (lineno, cited) in enumerate(
                _sites_with_citation(lines, _TASKS_PATH)
            ):
                total += 1
                assert cited or (_rel(path), idx) in _COVERED_ADJACENT, (
                    f"{_rel(path)}:{lineno} (tasks-site #{idx}) cites no name source"
                )
        assert total == 13

    def test_ssot_mirror_sites(self):
        lines = _SSOT.read_text(encoding="utf-8").split("\n")
        sites = _sites_with_citation(lines, _TASKS_PATH)
        assert len(sites) == 6
        for idx, (lineno, cited) in enumerate(sites):
            assert cited or (_rel(_SSOT), idx) in _COVERED_ADJACENT, (
                f"{_rel(_SSOT)}:{lineno} (mirror-site #{idx}) cites no name source"
            )

    def test_teams_path_sites(self):
        # Keyed by per-file occurrence INDEX, not line number (the same
        # discipline as _COVERED_ADJACENT), so prose drift above a site does
        # not rot the pin — only a site's appearance or citation can.
        found = []
        for path in _DOC_SURFACE_FILES:
            lines = path.read_text(encoding="utf-8").split("\n")
            for idx, (lineno, cited) in enumerate(
                _sites_with_citation(lines, _TEAMS_PATH)
            ):
                found.append((_rel(path), idx))
                assert cited, (
                    f"{_rel(path)}:{lineno} (teams-site #{idx}) cites no "
                    "name source"
                )
        assert found == [
            ("agents/pact-orchestrator.md", 0),
            ("commands/bootstrap.md", 0),
        ]


def _command_task_a_tails():
    """Each tracked command line that waits on the lead, with its ending proof."""
    tails = []
    for path in _tracked_surface("commands/*.md"):
        for n, line in enumerate(
            path.read_text(encoding="utf-8").split("\n"), start=1
        ):
            if "intentional_wait{reason=awaiting_lead_completion" in line:
                tails.append((_rel(path), n, "End the turn (idle)." in line))
    return tails


def _skill_collapsed_form_hits():
    """The collapsed idle form across every tracked skill body."""
    return sum(
        path.read_text(encoding="utf-8").count("End the turn (idle)")
        for path in _tracked_surface("skills/*/SKILL.md")
    )


class TestCollapsedWaitWording:
    """Harness-agnostic idle semantics: ending the turn IS idling, the
    main-fallback covers the unreachable lead, the relay is the sanctioned
    escape for the one case prevention cannot reach."""

    def test_every_command_task_a_tail_ends_the_turn(self):
        tails = _command_task_a_tails()
        assert len(tails) == 6
        for rel, n, ends in tails:
            assert ends, f"{rel}:{n} Task A tail does not end the turn"

    def test_skills_carry_the_collapsed_form_three_times(self):
        assert _skill_collapsed_form_hits() == 3  # agent-teams canonical bullet + rejection tail, teachback post-store

    def test_agent_teams_canonical_bullet_has_full_collapsed_form(self):
        skill = (_PLUGIN_ROOT / "skills" / "pact-agent-teams" / "SKILL.md").read_text(
            encoding="utf-8")
        bullet = next(
            line for line in skill.split("\n") if "Awaiting lead completion?" in line
        )
        assert "if `team-lead` is unreachable, send it to `main`" in bullet
        assert "END THE TURN (idle)" in bullet
        assert "ending the turn IS idling" in bullet

    def test_teachback_notify_note_carries_main_fallback(self):
        skill = (_PLUGIN_ROOT / "skills" / "pact-teachback" / "SKILL.md").read_text(
            encoding="utf-8")
        assert "If `team-lead` is unreachable, send the notify to `main`." in skill


def test_tracked_doc_surface_population_controls_untracked_files(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    plugin = repo / "pact-plugin"
    known_members = (
        ("commands/*.md", "commands/orchestrate.md"),
        ("skills/*/SKILL.md", "skills/pact-handoff-harvest/SKILL.md"),
        ("protocols/*.md", "protocols/pact-protocols.md"),
    )
    for _, known in known_members:
        path = plugin / known
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    subprocess.run(
        ["git", "init", "--quiet", str(repo)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "add", "--", "pact-plugin"],
        check=True, capture_output=True)
    monkeypatch.setitem(globals(), "_PLUGIN_ROOT", plugin)

    for pattern, known in known_members:
        assert plugin / known in _tracked_surface(pattern)
    before = _tracked_surface("protocols/*.md")
    stray = plugin / "protocols" / "000_backend_non_tty_issue1714_probe.md"
    stray.write_text("tasks/{team_name}\n", encoding="utf-8")
    try:
        assert _tracked_surface("protocols/*.md") == before
    finally:
        stray.unlink()


def test_tracked_protocol_population_omits_a_deleted_member(monkeypatch):
    known = _PLUGIN_ROOT / "protocols" / "pact-protocols.md"
    is_file = Path.is_file
    monkeypatch.setattr(
        Path, "is_file", lambda path: False if path == known else is_file(path))
    assert known not in _tracked_surface("protocols/*.md")


def test_wait_wording_oracles_ignore_untracked_content(tmp_path, monkeypatch):
    """The probes carry the phrase, so an untracked carrier would move the count."""
    repo = tmp_path / "repo"
    plugin = repo / "pact-plugin"
    command = plugin / "commands" / "orchestrate.md"
    command.parent.mkdir(parents=True)
    command.write_text(
        "End the turn (idle).\n"
        "intentional_wait{reason=awaiting_lead_completion\n",
        encoding="utf-8",
    )
    skill = plugin / "skills" / "known" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("End the turn (idle)\n", encoding="utf-8")
    subprocess.run(
        ["git", "init", "--quiet", str(repo)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "add", "--", "pact-plugin"],
        check=True, capture_output=True)
    monkeypatch.setitem(globals(), "_PLUGIN_ROOT", plugin)

    assert command in _tracked_surface("commands/*.md")
    assert skill in _tracked_surface("skills/*/SKILL.md")
    tails_before = _command_task_a_tails()
    hits_before = _skill_collapsed_form_hits()
    assert len(tails_before) == 1 and hits_before == 1

    stray_command = plugin / "commands" / "000_issue1714_probe.md"
    stray_command.write_text(
        "End the turn (idle).\n"
        "intentional_wait{reason=awaiting_lead_completion\n",
        encoding="utf-8",
    )
    stray_skill = plugin / "skills" / "000_issue1714_probe" / "SKILL.md"
    stray_skill.parent.mkdir()
    stray_skill.write_text("End the turn (idle)\n" * 3, encoding="utf-8")
    try:
        assert stray_command not in _tracked_surface("commands/*.md")
        assert stray_skill not in _tracked_surface("skills/*/SKILL.md")
        assert _command_task_a_tails() == tails_before
        assert _skill_collapsed_form_hits() == hits_before
    finally:
        stray_command.unlink()
        stray_skill.unlink()
        stray_skill.parent.rmdir()
