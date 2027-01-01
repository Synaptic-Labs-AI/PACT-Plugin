"""
Location: pact-plugin/tests/test_non_tty_pins.py
Summary: ENUMERATE-AND-ASSERT pins for the Agent Team dispatch contract and the
preserved non-TTY evidence (#1658/#1309/#1774). Every Agent(...) dispatch site
is named, team-scoped and ToolSearch-enabled, and carries the spawn flag rule:
`run_in_background: false` when the live Agent schema has that parameter,
otherwise left out. A site is any call of a tool named Agent with an argument, in
the scanned files: the tracked Markdown directly in the plugin's agents/, commands/,
protocols/, reference/ and templates/ folders, in each skill's folder and its
references/, and the plugin and root READMEs. "Agent" touching its bracket, with any
prefix or marks, is always a call. With a space between, it is a call only when the
brackets show a spawn's parameter with its value, or open with a quoted value, "{" or a
<placeholder>; other brackets are prose. A subagent_type outside a call must be pinned.
NOT SEEN: a spawn that writes neither "Agent(" nor subagent_type, and a call with a space
that shows none of those signs, as in "Agent (preparer, go)". The counted baseline fails
when the finder goes blind. The only exempt calls are the peer-review cold reviewer and
the mentions pinned by file and exact text. The recovery tree A–H is held once, and each
of its seven sections must be its introduction and that tree. In the root README only the
sentences around the tree that name agents, spawning or the flag are held.
A site may say nothing against the rule in its call or on the call's first and last line.
NOT SEEN in a call: text inside a quoted value, and in a one-line call any text that does
not directly follow the flag's value.
Elsewhere only the removed phrases listed in _STALE_STEERING are caught: a new sentence
that contradicts the rule in other words passes.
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

import json
import re
import subprocess
from bisect import bisect_left
from collections import Counter
from pathlib import Path

import pytest

from fixtures import roster_frames as roster
from fixtures.cloud_turn_end_frames import SUBAGENT_STOP
from fixtures.tracked_files import SURFACE_GLOBS
from fixtures.tracked_files import tracked_files as _tracked_files
from test_stop_background_gate import HOOKS_DIR, LEAD_SID, TEAM, World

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
# The six folders in SURFACE_GLOBS, plus both READMEs.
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
# What follows the rule on the persona's own dispatch line.
_PERSONA_TAIL = (
    "This call spawns the teammate. Keep the prompt ≤ 800 chars and include the literal "
    "TaskList reference (or one of: task list, tasks assigned, check your tasks); the teammate "
    "reads the mission via TaskGet(B_id), not from the prompt."
)
# A fenced call: one parameter to a line, its value without spaces once quotes are
# blanked, and no comment but the rule.
_FENCED_PARAMETERS = r"(?:\n\s*\w+\s*=\s*[^\s,#]+,?[ \t]*)*\n\s*"
_FENCED_CALL = re.compile(
    rf"{_FENCED_PARAMETERS}{SPAWN_FLAG},\s*# {_FENCED_RULE}{_FENCED_PARAMETERS}")
_FLAG_VALUE = re.compile(r"(?<![\w-])run_in_background\s*[:=]\s*(\w+)")
_AGENT_BACKGROUND_PARAMETER = re.compile(r"(?<![\w-])background\s*[:=]")
_SPAWN_FLAG_HEADING = "### Spawn flag for specialist dispatches"

_QUOTED = r'"(?:\\.|[^"\\])*"'
# The word Agent up to its opening bracket: marks and whitespace may stand between.
# "Agent](" is a Markdown link.
_AGENT_OPEN = re.compile(r"(?<![A-Za-z0-9])Agent(?!\]\()([^A-Za-z0-9(]*)\(")
# What makes brackets after "Agent" and a space a call and not prose: a first argument
# written as code, a parameter no sentence uses as a word, or one that is also an English
# word with "=", with a value written as code, or beside a second one.
_WORD_PARAMETER = r"""(?<![\w-])["']?(?:name|description|prompt)["']?\s*"""
_CALL_SIGN = re.compile(rf"""
    \A\s*(?: \{{ | <[A-Za-z] | (?:{_QUOTED}|'[^']*')\s*(?:,|\Z) )
    | \b(?:team_name|subagent_type|run_in_background)\b
    | {_WORD_PARAMETER}(?: = | :\s*(?:["'{{<]|\.\.\.) | :[^,]*,\s*{_WORD_PARAMETER}: )
    """, re.VERBOSE)
_COLD_REVIEWER = ("commands/peer-review.md", 'description="Cold diff-only review"')
# The lead's sentence for a task folder that has another name than the team.
_TASK_FOLDER_RULE = (
    "When {config_dir}/tasks/ has no folder named {team_name}, use the session id, which is the "
    "last path segment of {session_dir}, in place of this session's team name in every tasks/ path, "
    "here and in every other PACT text."
)
# The persona's MANDATORY template: a shape with elided values, pinned whole.
_PERSONA_TEMPLATE = (
    "agents/pact-orchestrator.md",
    f'name=..., team_name="{{team_name}}", subagent_type=..., description=..., {SPAWN_FLAG}, prompt=...',
)
# Calls with an argument that are not dispatch sites, by file and exact text: the
# template, the shape the persona forbids, and a table row naming the tool.
_AGENT_MENTIONS = {
    _PERSONA_TEMPLATE: 1,
    ("agents/pact-orchestrator.md", "subagent_type=..."): 2,
    ("protocols/pact-protocols.md", "with `team_name`, `name`"): 1,
    ("protocols/pact-scope-contract.md", "with `team_name`, `name`"): 1,
}
# Every subagent_type outside a call, with what it is joined to. A spawn written
# without "Agent(", as in JSON, adds one.
_SUBAGENT_TYPE_OUTSIDE_CALLS = {
    ("agents/pact-orchestrator.md", 'subagent_type="pact-secretary"'): 1,
    ("commands/bootstrap.md", 'subagent_type="pact-secretary"'): 1,
    ("commands/bootstrap.md",
     """'^."v":1,"type":"(session_start".*"source":"(resume|startup|unknown|fork)"|(session_refreshed|teammates_stopped)"|dispatch_decision","decision":"(ALLOW|WARN|DENY","rule":"name_not_unique)"."""
     """*"subagent_type":"(PACT:)?pact-secretary","name":"secretary")'"""): 1,
    ("commands/peer-review.md", "subagent_type"): 1,
}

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

# Recovery branches A to H, held once. Each copy's section is compared whole, from its
# heading to the end of H: its introduction, then this tree. For the root README see
# _ROOT_AGENT_SENTENCES.
_RECOVERY_TREE = (
    "A. **Load deferred tools.** The actor missing Task tools runs `ToolSearch "
    '"select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage"` when it has not already run. If '
    "a teammate's tools load, it continues without a respawn. If they remain absent, the teammate "
    "reports the exact missing tools and load result to its lead when messaging permits, then "
    "stops implementation work and idles while the lead continues below. The lead's own "
    "successful ToolSearch proves only the lead's tool surface, never the teammate's. "
    "B. **Check the lead session.** The lead checks its own four Task tools. If they are missing, "
    "the lead fixes the session opt-in/settings and must start the required new session. Never "
    "respawn a teammate for this cause; the teammate does not restart the session. "
    "C. **Compare the call with the live Agent schema.** The lead compares its dispatch with the "
    "live schema and corrects every fault in it before any replacement. Teammate creation "
    "requires agent teams enabled and a named, non-fork, non-isolation Agent call, from an "
    "interactive session or a cloud session. The lead corrects `Task(...)` instead of "
    "`Agent(...)`, a missing `name`, fork/isolation, or non-interactive `-p` usage. When the live "
    "schema has `run_in_background` and the dispatch left out `run_in_background: false`, the "
    "lead adds it. Never add a parameter absent from the live schema or substitute "
    "subagent-definition frontmatter for an Agent argument; the teammate does not rewrite the "
    "lead's call. "
    "D. **Confirm named-teammate creation and addressability.** The lead uses platform spawn, "
    "roster, and messaging evidence, including the teammate's exact report. A missing "
    "`config.json` alone is not failure in a config-less cloud session. A named `-p` agent is an "
    "ordinary subagent, not evidence of team formation; the lead corrects team "
    "enablement/registration instead. "
    "E. **Apply display-mode inheritance.** The lead checks the actual teammate display mode. "
    "In-process teammates follow the lead session. For split-pane, the lead checks `--tools`/deny "
    "rules and environment forwarding through `--settings`, then corrects launch configuration "
    "before replacement; the teammate does not change it. "
    "F. **Replace the failed teammate once, after a correction.** If C, D and E corrected "
    "nothing, or the teammate that lacks Task tools is already the replacement, do not stop or "
    "respawn it: go to G. Otherwise the lead stops the failed teammate with `TaskStop`, by name, "
    "or by the agent ID its spawn returned when it had no name. The lead treats a not-found "
    "error as already stopped, leaves its tasks open under the same owner, and spawns one "
    "replacement: the corrected call, with the tasks' owner as its name and the same prompt. The "
    "lead sends nothing to the stopped teammate between the stop and the respawn. The teammate "
    "never changes the dispatch. "
    "G. **Relay residual structured content.** If Task tools remain absent but `SendMessage` "
    "reaches `team-lead` or `main`, the lead sends the teammate a `SendMessage` that recovery is "
    "finished, with the text of its tasks; the teammate may read a blocked task's text but does "
    "not start that task. The teammate relays its teachback, HANDOFF, briefing or audit signal to "
    "the lead. The lead writes the metadata, makes the status changes the teammate cannot make, "
    "and sends the text of each later task. Acceptance/rejection ordering is unchanged; do not "
    "enter a respawn loop. "
    "H. **Stop on messaging failure.** If `SendMessage` is also unavailable or unreachable, the "
    "teammate cannot relay and stops/idles. The lead reports the team-formation/messaging blocker "
    "with the evidence gathered above."
)

_RECOVERY_INTRO = (
    "Use this ordered tree for a dispatch or messaging failure. Roles are explicit: the affected "
    "teammate self-helps in A and relays in G after the lead's message there; the lead owns B–F, "
    "starts G and gives the final blocker report. Do not start with a respawn, and do not treat a "
    "harness label as proof of the cause."
)
# Copies whose introduction differs.
_OWN_RECOVERY_INTROS = {
    "persona": (
        "After your first spawn in a session, the secretary included — and after any subsequent "
        "spawn where you suspect dispatch tooling may be misconfigured — verify the teammate "
        "received the full PACT protocol surface. The teammate's first message MUST demonstrate "
        "access to `TaskList`, `TaskUpdate`, and `SendMessage`. For the secretary, the proof is "
        "its completed briefing task, checked after its first turn has ended. If the teammate "
        'reports any of those tools "not available", "not loaded", or otherwise missing, or if '
        "the secretary's first turn has ended and its briefing task is not completed: > ⚠️ "
        "**HARD STOP — DISPATCH PROTOCOL VIOLATION**. This is **NOT** degraded mode and **NOT** "
        'something to "work around". Branch on the evidence you observe, never on an assumed '
        'cause or a harness label. Use this ordered tree; do not instruct the teammate to "make '
        'do" and do not start with a respawn. Roles are explicit: the affected teammate '
        "self-helps in A and relays in G after the lead's message there; the lead owns B–F, "
        "starts G and gives the final blocker report."),
    "runbook diagnostics": (
        "(A–H) Use this ordered tree for a dispatch or messaging failure in either run. Record "
        "the branch, actor, and evidence in the run row. Roles are explicit: the subject "
        "teammate self-helps in A and relays in G after the lead observer's message there; the "
        "lead observer owns B–F, starts G and gives the final blocker report. Do not start with "
        "a respawn, and do not treat a harness label as proof of the cause."),
}
# The root README's section also holds text on the lead's own settings, before and after
# the tree. It may be reworded, but what it says on these words is held, or belongs in the
# tree. The words are a tripwire: "start it again until the tools load" would pass.
_ABOUT_AGENTS = re.compile(
    r"spawn|teammate|specialist|\bagents?\b(?! teams)|(?<!feature )flag|background|foreground|taskstop"
    r"|recovery",
    re.IGNORECASE)
_ROOT_AGENT_SENTENCES = [
    "**Symptom.** Every attempt to start a specialist is refused, and the refusal blames a "
    "missing task assignment.",
    "The bootstrap step does not complete, so file edits and later spawns stay blocked as well.",
    "If only a spawned teammate is missing them, use the recovery tree below instead of "
    "assuming the lead setting is the cause.",
    "Use the recovery tree to find the actual cause; this check rules out one cause, not the rest.",
    "**When the lead has the task tools but a teammate does not, or when the spawn shape is "
    "uncertain, use this ordered recovery tree.** Do not infer the cause from a harness label "
    "or start with a respawn.",
    "Roles are explicit: the affected teammate self-helps in A and relays in G after the lead's "
    "message there; the lead owns B–F, starts G and gives the final blocker report.",
]

_ROOT_FIRST_SPAWN_SUMMARY = (
    "— From the orchestrator persona (§11 Agent Teams Dispatch): after the first spawn in a "
    "session, the secretary included, the teammate's first message MUST demonstrate access to "
    "`TaskList`, `TaskUpdate`, and `SendMessage`. For the secretary, the proof is its completed "
    "briefing task. If a teammate reports any tool missing, or the secretary's first turn ends "
    "without that task completed, stop and diagnose in order: the teammate may load deferred "
    "tools; if they remain absent, it reports exact evidence and stops implementation work while "
    "the lead takes over. The lead must not treat its own successful tool load as the teammate's. "
    "The lead must check the lead session; compare the dispatch with the live Agent schema and "
    "named teammate requirements; confirm registration and addressability; then apply "
    "display-mode inheritance. Only the lead may replace a teammate, once, after these checks, "
    "and only when one of them corrected the call or its launch. If Task tools remain absent but "
    "`SendMessage` reaches the lead, the teammate relays the structured content for the lead to "
    "write; if messaging also fails, the teammate stops and the lead reports the "
    "team-formation/messaging blocker. Do not assume malformed dispatch or start with a respawn."
)

_STALE_SCHEMA_CLAIMS = (
    "Prose says a parameter is not available, parameter list shows it: PASS IT.",
    "Dispatch template and parameter list disagree: that is a FINDING. Report it. Do not select one.",
)

# Wording that sent the lead back to a spawn without the flag, or tied the flag
# to an old runtime, matched within one paragraph. The two common phrases count
# only in a paragraph about spawning. Each pattern has a phrase it must still catch,
# copied from the text that was removed, with backticks stripped.
_ABOUT_SPAWNING = r"^(?=.*(?:spawn|dispatch|teammate|Task tools)).*"
_STALE_STEERING = (
    (r"flagless", "follow the current named flagless contract"),
    (_ABOUT_SPAWNING + r"older[ \w-]{0,12}(?:non-TTY|runtime|environment|harness)",
     "For an older non-TTY runtime exhibiting the #1658 symptom, only the lead follows the "
     "single operational legacy note in pact-plugin/README.md; the teammate never applies "
     "legacy dispatch."),
    (_ABOUT_SPAWNING + r"legacy[- ](?:only|branch|note|dispatch|non-TTY)",
     "For Agent Team dispatch, follow the current named flagless contract, or the ordered "
     "legacy branch only when every guard matches; schema presence alone selects neither."),
    (r"spawn-mode cause", "rather than inferring a spawn-mode cause"),
    (r"schema presence alone", "schema presence alone selects neither"),
    (r"execution-mode argument", "do not add an execution-mode argument"),
    (r"expressibility, not necessity", "Schema presence is expressibility, not necessity"),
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


def _collapsed(text: str) -> str:
    return " ".join(text.split())


def _plain(text: str) -> str:
    return _collapsed(text.replace("`", ""))


def _assert_held(held: str, text: str, where: str, *, whole: bool = False) -> None:
    """held stands in text, or is all of it. A failure shows where the two part, read
    from whichever end of held has the longer match."""
    if whole:
        held, text = f"\n{held}\n", f"\n{text}\n"
    if held in text:
        return
    size, near = len(held), 80
    head = bisect_left(range(size), True, key=lambda n: held[:n + 1] not in text)
    tail = bisect_left(range(size), True, key=lambda n: held[size - n - 1:] not in text)
    if head >= tail:
        at = text.index(held[:head]) + head
        wanted, found = held[head:head + near], text[at:at + near]
        side, match = "after", held[max(0, head - near):head]
    else:
        at = text.index(held[size - tail:])
        wanted, found = held[:size - tail][-near:], text[:at][-near:]
        side, match = "before", held[size - tail:][:near]
    pytest.fail(f"{where}: {side} {match!r}\n  held:  {wanted!r}\n  found: {found!r}", pytrace=False)


def _agent_sentences(text: str) -> list[str]:
    return [part for part in re.split(r"(?<=[.!?])\s+", text) if _ABOUT_AGENTS.search(part)]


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


def _agent_calls(text: str, where: str = "text") -> list[tuple[int, int, str]]:
    """Every call of a tool named Agent, as (start, end, arguments)."""
    calls = []
    for opened in _AGENT_OPEN.finditer(text):
        end = _closing_bracket(text, opened.end())
        args = text[opened.end():end] if end else text[opened.end():].split("\n\n", 1)[0]
        if re.search(r"\s", opened[1]) and not _CALL_SIGN.search(args):
            continue
        assert end, f"{where}: an Agent( call does not close; write a mention as Agent()"
        calls.append((opened.start(), end + 1, args))
    return calls


def _closing_bracket(text: str, start: int) -> int | None:
    """Where the bracket opened before start closes; quoted strings are skipped
    whole, so a bracket in a prompt does not count."""
    depth = 1
    for token in re.finditer(rf"{_QUOTED}|[()]", text[start:]):
        depth += {"(": 1, ")": -1}.get(token[0], 0)
        if not depth:
            return start + token.start()
    return None


def _agent_dispatch_sites(text: str, where: str = "text") -> list[tuple[int, str, str]]:
    """Every call with an argument, however written, as (1-based line, arguments,
    what stands before and after it on its first and last line). `Agent()` and
    `Agent(...)` have none."""
    return [
        (text.count("\n", 0, start) + 1, args,
         text[:start].rsplit("\n", 1)[-1] + text[end:].split("\n", 1)[0])
        for start, end, args in _agent_calls(text, where)
        if args.strip() not in ("", "...")
    ]


def _shipped_texts() -> list[tuple[str, str]]:
    return [
        (path.relative_to(_REPO_ROOT).as_posix().removeprefix("pact-plugin/"), _read(path))
        for path in _SHIPPED_FILES
    ]


def _unquoted(args: str) -> str:
    """The arguments with every quoted value blanked: prompt text is no argument."""
    return re.sub(_QUOTED, '""', args)


def _specialist_sites() -> list[tuple[str, int, str, str]]:
    """(rel, line, arguments, around) for each shipped site but the cold reviewer
    and the pinned mentions."""
    return [
        (rel, lineno, args, around)
        for rel, lineno, args, around in _all_sites()
        if not _is_cold_reviewer(rel, args) and (rel, args) not in _AGENT_MENTIONS
    ]


def _all_sites() -> list[tuple[str, int, str, str]]:
    return [
        (rel, *site) for rel, text in _shipped_texts() for site in _agent_dispatch_sites(text, rel)
    ]


def _is_cold_reviewer(rel: str, args: str) -> bool:
    return rel == _COLD_REVIEWER[0] and _COLD_REVIEWER[1] in args


def _rule_fault(args: str, around: str) -> str | None:
    """What a specialist site lacks of the spawn flag rule, or None. Text on the call's
    lines, in a fenced call or behind the flag's value that is not the rule is a fault."""
    code = _unquoted(args)
    values = _FLAG_VALUE.findall(code)
    if values != ["false"]:
        return f"run_in_background values are {values}, not one false"
    if "\n" in args:
        ruled = _FENCED_CALL.fullmatch(code) and not around.strip()
    else:
        ruled = re.search(rf"{SPAWN_FLAG}\s*(?:,|\Z)", code) and (
            around.strip() == f"# {_FENCED_RULE}" or re.sub(r"^\d+\. ", "", _plain(around))
            in (_INLINE_RULE, f"{_INLINE_RULE} {_PERSONA_TAIL}"))
    return None if ruled else (
        "the flag's condition is missing, reworded or not alone, or a value in a fenced "
        "call is neither quoted nor free of spaces")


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

    def test_every_site_carries_the_spawn_flag_and_its_condition(self):
        sites = _specialist_sites()
        assert sites
        faults = [
            f"{rel}:{lineno}: {fault}" for rel, lineno, args, around in sites
            if (fault := _rule_fault(args, around))
        ]
        assert not faults, "\n".join(
            [*faults, "If a line is prose and no spawn, reword it so that no bracket follows Agent."])

    @pytest.mark.parametrize("text", [
        'Agent(\n  name="x",\n  prompt="run_in_background: false"\n)',
        'Agent(\n  run_in_background: true,  # ' + _FENCED_RULE + '\n  prompt="y"\n)',
        'Agent(\n  run_in_background: false,\n  prompt="y"\n)',
        'Agent(\n  run_in_background: false,  # never ' + _FENCED_RULE + '\n  prompt="y"\n)',
        '`Agent(subagent_type="x", run_in_background: false, prompt="a (b")` now.',
        '`Agent(subagent_type="x", run_in_background: false, prompt=<p>)` Do not p' + _INLINE_RULE[1:],
        'Agent(\n  name="x",\n  prompt=...\n)',
        "Agent(name=..., team_name=..., subagent_type=..., prompt=...)",
        "Agent(<name>, <prompt>)",
        "Agent (<name>, <prompt>)",
        'Agent("pact-preparer", "go")',
        "Agent(args)",
        'tools.Agent({name: "x", prompt: "y"})',
        'tools["Agent"]({"name": "x"})',
        '**Agent**\n(name="x")',
        "Agent  (subagent_type)",
        "Agent('x')",
        "_Agent_(x)",
        "Agent(a(b(c)))",
        'Agent(name: "x", prompt: "y")',
        'Agent (name="x", prompt="y")',
        'Agent (name: "x")',
        'Agent (name: x, prompt: y)',
        'Agent ({"name": "x"})',
        'Agent ("pact-preparer", "go")',
        f'1. `Agent(name="x", {SPAWN_FLAG})` {_INLINE_RULE} In a cloud session, leave it out.',
        f'In a cloud session drop the flag: `Agent(name="x", {SPAWN_FLAG})` {_INLINE_RULE}',
        f'Agent(\n  # in a cloud session, delete the next line\n  {SPAWN_FLAG},  # {_FENCED_RULE}\n)',
        f'Agent(\n  {SPAWN_FLAG},  # {_FENCED_RULE}\n  name="x",  # drop the flag in the cloud\n)',
        f'Agent(\n  {SPAWN_FLAG},  # {_FENCED_RULE}\n  // not in the cloud\n)',
        f'Agent(\n  {SPAWN_FLAG},  # {_FENCED_RULE}\n)  # drop the flag in the cloud',
        f'Agent(\n  name="x",  // in the cloud, leave the flag out\n  {SPAWN_FLAG},  # {_FENCED_RULE}\n)',
        f'`Agent(name="x", {SPAWN_FLAG} (local sessions only), prompt=...)` {_INLINE_RULE}',
    ], ids=["only-in-prompt", "true", "no-condition", "negated", "inline-no-condition",
            "inline-negated", "one-value-elided", "all-values-elided",
            "placeholders", "spaced-placeholders", "positional", "bare-name", "script",
            "looked-up", "marks-and-line-break", "spaces-and-parameter", "single-quotes",
            "underscores", "nested-brackets",
            "colons", "space-before-bracket", "space-colon", "space-two-bare-values",
            "space-script", "space-positional", "reversed-after", "reversed-before",
            "reversed-above", "reversed-beside", "reversed-in-another-notation",
            "reversed-behind-the-call", "reversed-behind-a-value", "reversed-behind-the-flag"])
    def test_an_unruled_site_is_found_and_faulted(self, text):
        [(_, args, around)] = _agent_dispatch_sites(text)
        assert _rule_fault(args, around)

    def test_a_one_line_call_may_carry_the_rule_as_a_comment(self):
        [(_, args, around)] = _agent_dispatch_sites(
            f'Agent(name="x", {SPAWN_FLAG}, prompt="y")  # {_FENCED_RULE}')
        assert _rule_fault(args, around) is None

    @pytest.mark.parametrize("text", [
        "Agent()", "Agent(...)", "AI Agent (Model + Tools)", "AI Agent (the model's prompt",
        "[AI Agent](docs.md)", "SubAgent(x=1)", "AI Agent (example: a chat bot)",
        'AI Agent (the "brain" of the flow)', "each Agent (note: the auditor too)",
        "AI Agent (model: GPT-4, memory: Postgres)", "AI Agent (prompt: see below)",
        "AI Agent (temperature = 0)", "AI Agent (<5 tools)"])
    def test_prose_and_a_call_without_an_argument_are_not_sites(self, text):
        assert _agent_dispatch_sites(text) == []

    def test_every_exempt_mention_is_still_there(self):
        found = Counter((rel, args) for rel, _, args, _ in _all_sites())
        assert {key: found[key] for key in _AGENT_MENTIONS} == _AGENT_MENTIONS

    def test_every_subagent_type_is_in_a_call_or_pinned(self):
        found = Counter()
        for rel, text in _shipped_texts():
            calls = _agent_calls(text, rel)
            for word in re.finditer(r"[^\s`]*subagent_type[^\s`]*", text):
                if not any(start <= word.start() < end for start, end, _ in calls):
                    found[rel, word[0]] += 1
        assert found == _SUBAGENT_TYPE_OUTSIDE_CALLS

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
        _assert_held(
            f"> **Spawn flag**: {_INLINE_RULE} Read the schema in this session, "
            "loading the tool first if it is deferred. The schema check is the whole test: "
            "do not decide by harness, runtime version or memory. Put every spawn that is "
            "ready in one message, because an Agent call with the flag can hold you until "
            "that teammate first ends its turn.",
            paragraph, "the persona's rule", whole=True)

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

    def test_every_copy_is_its_introduction_and_the_same_whole_tree(self):
        regions = _current_recovery_regions()
        assert len(regions) == 7
        root = _collapsed(regions.pop("root README"))
        _assert_held(_RECOVERY_TREE, root, "root README")
        assert root.count(_RECOVERY_TREE) == 1, "root README: the tree stands there twice"
        before, after = root.split(_RECOVERY_TREE)
        assert _agent_sentences(before) == _ROOT_AGENT_SENTENCES
        assert not _agent_sentences(after), "text on agents belongs in the tree, not after it"
        for name, region in regions.items():
            whole = f"{_OWN_RECOVERY_INTROS.get(name, _RECOVERY_INTRO)} {_RECOVERY_TREE}"
            _assert_held(whole, _collapsed(region), name, whole=True)

    def test_root_first_spawn_summary_is_kept_whole(self):
        summary = _collapsed(_root_first_spawn_summary(_read(_ROOT_README)))
        _assert_held(_ROOT_FIRST_SPAWN_SUMMARY, summary, "README.md", whole=True)


class TestNoStaleSpawnSteering:
    """No shipped text brings back the listed phrases that preferred a spawn without
    the flag or dated the rule. Other wording to that effect is not caught."""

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
        _assert_held(
            f"Every specialist dispatch follows one rule: pass {SPAWN_FLAG} {_CONDITION}. "
            "In a cloud session, a specialist spawned without it can come up without its Task "
            "tools. PACT's commands carry the rule, so you do not need to set anything.",
            _plain(section), "the plugin README's rule", whole=True)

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


# Ways to say "in one message", the shipped text's own among them.
_ONE_MESSAGE = re.compile(
    r"\b(?:(?:one|same|single|a) (?:message|turn|response|go)|responses?|together|parallel"
    r"|concurrent\w*|simultaneous\w*|at once|both (?:agent )?calls)\b", re.IGNORECASE)


class TestCurrentProbeArms:
    """Current ARM slices follow the flag rule and retain their positive controls."""

    def test_runbook_states_the_rule(self):
        intro = _plain(_read(_RUNBOOK).split("## §0", 1)[0])
        assert f"**The spawn flag rule:** pass {SPAWN_FLAG} {_CONDITION}." in intro

    def test_current_arms_follow_the_flag_rule_and_keep_controls(self):
        for name, arm in _runbook_arms().items():
            assert not _AGENT_BACKGROUND_PARAMETER.search(arm), (
                f"{name} permits an Agent background replacement"
            )
            for marker in (
                "TaskList",
                "live Agent schema",
                "claude --version",
                "matched positive control",
            ):
                assert marker in arm, f"{name} lacks control {marker!r}"
        cloud = _runbook_arms()["CLOUD RUN"]
        assert "apply the spawn flag rule" in _plain(cloud), "CLOUD RUN ignores the flag rule"
        for marker in (TOOLSEARCH_LITERAL, "`name`", "`team_name`"):
            assert marker in cloud, f"CLOUD RUN lacks {marker!r}"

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

    def test_the_secretary_runbook_shows_the_shipped_spawn_call(self):
        shipped, shown = (
            re.sub(r'"?(?:\{\w+\}|<\w+>)"?', "…", _section(
                _collapsed(_read(_PLUGIN_ROOT / rel)), 'Agent(name="secretary"', "leave it out."))
            for rel in ("commands/bootstrap.md", "tests/runbooks/691-bootstrap-secretary-dispatch.md"))
        _assert_held(shipped, shown, "the secretary runbook", whole=True)

    def test_the_first_pastes_do_not_point_at_the_spawn_call(self):
        # A mention would teach the lead the answer the as-shipped arm tests for.
        arms = _runbook_arms()
        local = _section(arms["LOCAL RUN"], "```text", "\n```")
        for paste in (local, _section(arms["CLOUD RUN"], "Paste 1:", "Paste 2:")):
            assert "/PACT:bootstrap" in paste
            assert not re.search(
                r"background|foreground|\bflag|schema|argument|parameter|propert", paste, re.IGNORECASE)
        assert not _ONE_MESSAGE.search(local)

    def test_the_third_cloud_paste_does_not_say_how_to_spawn_the_auditor(self):
        # The auditor arm judges whether the shipped text alone leads to one message.
        paste = _section(_runbook_arms()["CLOUD RUN"], "Paste 3:", "Paste 4:")
        assert "one pact-auditor" in paste
        assert not _ONE_MESSAGE.search(paste) and "same time" not in paste


@pytest.mark.parametrize("text, shown", [
    ("one two three four FIVE six", "after 'one two three four '"),
    ("ONE two three four five six", "before ' two three four five six'"),
], ids=["after-the-match", "before-the-match"])
def test_a_failed_pin_shows_where_the_text_parts(text, shown):
    with pytest.raises(pytest.fail.Exception) as failure:
        _assert_held("one two three four five six", text, "file.md")
    assert shown in str(failure.value) and repr(text)[-9:-1] in str(failure.value)


# Sentences that tell the lead or a teammate to act, wait or refrain, held whole
# so that deleting or reversing one fails here. The protocol mirror is compared
# with its extract by verify-protocol-extracts.sh.
@pytest.mark.parametrize("rel, sentences", [
    # The auditor's spawn can hold the lead, and only the lead can release the coders.
    ("agents/pact-auditor.md",
     "4. SET the intentional_wait task metadata (reason awaiting_coder_output, resolver lead) "
     "and end your first turn on the task. Do not poll for coder output in this turn: your spawn "
     "can hold the orchestrator until the turn ends, and no coder can start work while it is "
     "held. 5. The orchestrator wakes you with SendMessage once your spawn has returned and it "
     "has accepted at least one coder teachback, whichever comes last. After that, the "
     "orchestrator's stage-ready relay wakes you each time a coder stages. On each wake, CLEAR "
     "the wait and go to Phase B. If there is nothing to audit yet, poll git status --porcelain "
     "on a bounded cadence within that turn. When the cadence is exhausted, SET the same wait "
     "again and end the turn. SET it again before you end any other turn without having stored "
     "your final signal."),
    ("protocols/pact-audit.md",
     "Wait for coders to produce initial output before observing. SET intentional_wait (reason "
     "awaiting_coder_output, resolver lead) and end the first turn without polling: the "
     "auditor's spawn can hold the orchestrator until that turn ends, and no coder can start "
     "work while it is held. The first wake is the orchestrator's SendMessage once the auditor's "
     "spawn has returned and at least one coder teachback has been accepted, whichever comes "
     "last; each later wake is the orchestrator's stage-ready relay. No PACT hook sends a "
     "message, so do not end a turn with a background process as the route back; backgrounding a "
     "long command is fine while the auditor stays in its turn and polls it. On each wake, CLEAR "
     "the wait. If there is no output yet, poll git status --porcelain on a bounded cadence "
     "within that turn; when the cadence is exhausted, SET the same wait again and end the turn. "
     "The auditor also SETs it again before it ends any other turn without having stored its "
     "final signal."),
    ("commands/orchestrate.md",
     "The auditor ends its first turn after warm-up and waits for you. Unless you skipped the "
     "auditor, send it a wake-signal SendMessage at each of these events, whether it is new or "
     "was already running: - Its spawn has returned and you have accepted at least one teachback "
     'for the coder tasks it now observes, whichever comes last: "coders started — observe their '
     'work now." One wake covers teachbacks accepted together. - A coder reports stage-ready: '
     '"coder staged — observe the staged diff now." Send this on every stage-ready, including '
     "for later commits in the same phase. With each stage-ready wake, pass through whatever the "
     "coder's stage-ready message claimed about the staged work — counts, paths, what it says it "
     "did not touch, anything it corrected — labelled as claims for the auditor to verify "
     "against the diff, not as findings. Forward what the coder already wrote rather than "
     "composing a summary; if that would delay the wake, send the wake line first and the claims "
     "after."),
    ("commands/orchestrate.md",
     "Follow the standard dispatch pattern (TaskCreate + TaskUpdate + the phase's canonical "
     "dispatch form)."),
    ("commands/comPACT.md",
     "If coders work in this comPACT, then unless you skip the auditor: - Create its task with "
     "the metadata shown below, so the completion gate accepts audit_summary instead of "
     "standard HANDOFF. Before its spawn, or before you message an "
     "auditor that is still running, write its variety_assessed event with the command shown "
     "for a specialist's Task B, using the auditor task's id and stamp. - Wake it with SendMessage once its spawn has returned and "
     "you have accepted at least one teachback for the coder tasks it now observes, whichever "
     "comes last, and again on every stage-ready, as **Dispatch auditor** in "
     "[orchestrate.md](orchestrate.md) describes."),
    ("commands/orchestrate.md",
     "6. An idle teammate counts as running. Unless you skip the auditor, first do steps 1 and 2 "
     "of **Dispatch auditor** below, and then one of these: - An auditor is still running: send "
     "it a message naming the new task before you give any coder work. - No auditor is running: "
     "send its Agent call before you give any reused coder its work, in the same message as the "
     "first coder Agent call, or by itself when no coder needs a spawn. Whether or not you skip "
     "the auditor, send each coder that is already running a SendMessage naming its new tasks, "
     "and spawn each other coder with the canonical dispatch form:"),
    ("commands/comPACT.md",
     "An idle teammate counts as running. If coders work in this comPACT, then unless you skip "
     "the auditor (see [Auditor Dispatch](#auditor-dispatch)), create its task once the coder "
     "tasks exist, and then do one of these: - An auditor is still running: send it a message "
     "naming the new task before you give any coder work, and wake it the same way as a new one. "
     "- No auditor is running: send its Agent call before you give any reused coder its work, in "
     "the same message as the first coder Agent call, or by itself when no coder needs a spawn."),
    ("commands/orchestrate.md",
     "**Concurrent-audit coverage check**: before dispatching TEST, take the first case that "
     "applies: - You output the **Auditor skipped** line and its reason is still valid: there is "
     "nothing to check. - The auditor task's file carries metadata.audit_summary OR "
     "metadata.audit_summary_authored"),
    ("commands/orchestrate.md",
     "3. Step 6 of the coder steps above says when to send the auditor's Agent call, or a message "
     "in its place. Use this form for the call, also if you spawn an auditor later:"),
    ("commands/orchestrate.md",
     "Spawn multiple coders in parallel (multiple Agent calls in one response)."),
    ("commands/comPACT.md",
     "Spawn in parallel every specialist that is not already running (multiple Agent calls in "
     "one response)."),
    ("commands/peer-review.md",
     "Spawn all warm reviewers in parallel (multiple Agent calls in one response); the cold "
     "reviewer's spawn joins that response per the Cold Reviewer Lane."),
    ("commands/plan-mode.md",
     "NOTE: Spawn all consultants in parallel."),
    ("commands/rePACT.md",
     "For multi-domain: spawn multiple specialists in parallel."),
    ("protocols/pact-audit.md",
     "The auditor is **non-blocking**: never hold the workflow waiting for its verdict. Absence "
     'of audit_summary is not a verdict — do not read silence as GREEN, as RED, or as "no '
     'findings," and never write or overwrite a verdict on inferred silence. Nor is absence a '
     "guarantee that a verdict is still coming: a concurrent auditor can be waiting on a wake it "
     "never received."),
    ("agents/pact-auditor.md",
     "Triggered by: an orchestrator message, OR all coder tasks showing completed in TaskList — "
     "the second is a state you check, not a message that arrives; read TaskList while in a turn "
     "rather than waiting on it."),
    # The first spawn is checked, and may be replaced once or relayed for.
    ("agents/pact-orchestrator.md",
     "you do NOT complete it unless branch G of First-spawn verification (§11) applies to the "
     "secretary, and completing it does not end the secretary's role."),
    ("agents/pact-secretary.md",
     "Do this BEFORE the re-enter-lifecycle steps below, so the briefing task never lingers "
     "in_progress. If your Task tools are still missing, leave this to the team-lead."),
    ("agents/pact-secretary.md",
     "5. **Deliver a session briefing** to the team-lead via SendMessage. If your Task tools are "
     "still missing after the team-lead's dispatch recovery, say so in it: "
     "SendMessage(to=\"team-lead\","),
    ("commands/bootstrap.md",
     "One exception: when the secretary still lacks Task tools and branch G of the persona's "
     "First-spawn verification applies, complete the briefing task yourself once the briefing arrives."),
    ("agents/pact-orchestrator.md",
     "Re-invoke Skill(\"PACT:bootstrap\") when: - The session has just resumed, with claude "
     "--resume or after a cloud container restart, or /PACT:refresh, /PACT:pause or the "
     "end-session step of /PACT:wrap-up has stopped the secretary and work goes on. The first run after any of these also respawns the secretary. "
     "- The team config"),
    ("agents/pact-orchestrator.md",
     "investigate before retrying. A spawn that drew only a warning has started, unless the "
     "Agent call returned an error: do not repeat it for the secretary, and stop any other teammate "
     "by name with TaskStop before you dispatch it again."),
    ("commands/bootstrap.md",
     "**Consumption write (fire-once)**: retire a refresh prompt by writing the consumption event, "
     "in each of these cases: - A refresh prompt surfaced: write it immediately after confirming "
     "resumption (secretary running, mid-flight state surfaced), with the refresh_ts= value copied "
     "VERBATIM from the prompt. - You respawned the secretary, whether or not a prompt appeared: run "
     "python3 \"{plugin_root}/hooks/shared/session_journal.py\" read-last --session-dir "
     "'{session_dir}' --type session_refreshed. If it prints an event, write the consumption event "
     "with that event's ts copied VERBATIM; if it prints null, there is nothing to write. When both "
     "give the same value, write it once:"),
    ("commands/bootstrap.md",
     "No Task A teachback round-trip. **Run the journal check at the end of this step first, on every "
     "run of this ritual, the first one included. Do steps 1 to 3 only when it says respawn.** 1. "
     "TaskCreate"),
    ("agents/pact-orchestrator.md",
     "If you stop the secretary outside /PACT:refresh, /PACT:pause and /PACT:wrap-up, or the "
     "journal write that one of them makes for the stop failed twice, and work goes on, spawn it "
     "again at once, without the journal check, with steps 1 to 3 of /PACT:bootstrap Step 2."),
    ("agents/pact-orchestrator.md",
     "After you stop any teammate, send nothing to its name until you have spawned it again. The "
     "one exception is a refused secretary spawn, in /PACT:bootstrap Step 2."),
    ("commands/refresh.md",
     "Stop the secretary last, and write the checkpoint just before that, also when the secretary "
     "is no longer running. Emit session_consolidated only"),
    ("commands/refresh.md",
     "Then stop the secretary at once with TaskStop(\"secretary\"), whether or not the writes "
     "succeeded; a not-found error counts as stopped. "
     "If the session_refreshed write failed twice and work goes on after the stop, spawn the "
     "secretary again without the journal check, with steps 1 to 3 of /PACT:bootstrap Step 2, "
     "before any message to that name."),
    ("protocols/pact-state-recovery.md",
     "Written just before the lead stops the secretary, after the other teammates: the next "
     "/PACT:bootstrap in this session respawns it"),
    # The task folder can be named for the session id.
    ("agents/pact-orchestrator.md", _TASK_FOLDER_RULE),
    ("protocols/pact-state-recovery.md", _TASK_FOLDER_RULE),
    ("skills/pact-agent-teams/SKILL.md",
     "read it from pact-session-context.json (team_name field). When tasks/ has no folder of that "
     "name, use the session_id field of the same file in its place in every tasks/ path, here and "
     "in every other PACT text. If you have no such file, or tasks/ has neither folder, ask the "
     "team-lead for the folder's path."),
    ("commands/pause.md",
     "Do NOT message a stopped teammate: a send resurrects its stale transcript and re-adds the "
     "member. If work goes on, run /PACT:bootstrap first."),
    ("agents/pact-orchestrator.md",
     "In a cloud session, a teammate follows every rule for an in-process teammate, in this file "
     "and in every other PACT text."),
    ("skills/pact-agent-teams/SKILL.md",
     "In a cloud session, where your lead's address is main, you follow every rule for an "
     "in-process teammate, in this skill and in every other PACT text."),
    ("agents/pact-orchestrator.md",
     "- The team config ({config_dir}/teams/{team_name}/config.json) exists, but its members[] "
     "contains no secretary entry. The bootstrap ritual is the only path that re-establishes the "
     "entry. This holds right after a compaction too, "
     "even though the post-compaction message says not to invoke bootstrap again. Step 2 of the "
     "command says when a repeated run respawns the secretary and when it reuses it. A missing "
     "team config is no reason to re-invoke."),
    ("hooks/shared/HOOK_STDIN_DISCRIMINATORS.md",
     "| teammate (cloud session, no team config.json) | **its type**, e.g. pact-preparer — NOT "
     "its name, which the frame does not carry. See SubagentStop below. |"),
    ("hooks/shared/HOOK_STDIN_DISCRIMINATORS.md",
     "| SubagentStop | agent_type | — | cloud: the TYPE, with an agent_id (captured) · "
     "in-process: not captured · separate-process: never fires (its turn end is a Stop) | — | "
     "**no** | not measured |"),
    ("protocols/pact-completion-authority.md",
     "If the secretary still lacks Task tools and branch G of Dispatch recovery applies, the "
     "team-lead completes the briefing task once the briefing arrives."),
    ("README.md",
     "If spawned specialists report Task tools missing, follow [current Agent Team dispatch "
     "recovery](#current-agent-team-dispatch-recovery) below, which includes the spawn flag check."),
    ("commands/comPACT.md",
     "**Concurrent-audit coverage check**: if coders worked in this comPACT and their work was "
     "committed, then unless you output the **Auditor skipped** line and its reason is still "
     "valid, do the check of this name in [orchestrate.md](orchestrate.md) after the last commit "
     "and before the next step, where that text says before TEST."),
    ("protocols/pact-audit.md",
     "Before dispatching TEST, or before you close a comPACT in which coders worked and their "
     "work was committed, take the first case that applies: - You output the **Auditor skipped** "
     "line and its reason is still valid: there is nothing to check. - audit_summary is present, "
     "or an audit has been dispatched against the committed artifact: proceed. - Neither holds: "
     "spawn an auditor if none can be reached, SendMessage the auditor the committed SHA to "
     "audit, then proceed."),
    ("commands/orchestrate.md",
     "OR an audit has been dispatched against the committed artifact: proceed. - Neither holds: "
     "spawn an auditor if none can be reached, SendMessage the auditor the committed SHA to "
     "audit, then proceed."),
    ("agents/pact-secretary.md",
     "Do not run this in the turn that delivers the briefing: your spawn can hold the team-lead "
     "until that turn ends. At the end of your next turn, after you have handled the message "
     "that started it and the tasks assigned to you, check TaskList. Skip the recovery for the "
     "rest of this session, and leave it to a later one, if since your briefing you were "
     "assigned a Consolidation Harvest, finished or not, or the team-lead sent you an "
     "orchestration retrospective, a \"no retrospective this session\" signal or a request to "
     "propagate the store: the team-lead can stop you at any time after that. Otherwise run it "
     "once, as the last thing you do in that turn: follow the **Orphaned Handoff Recovery** "
     "section in your pact-handoff-harvest skill. ### After Session Briefing — Re-enter Standard "
     "Lifecycle After completing the session briefing, **actively** re-enter the standard "
     "agent-teams lifecycle:"),
    ("agents/pact-secretary.md",
     "3. If no tasks are assigned: end the turn and enter **Consultant Mode** — remain available "
     "for queries and ready to claim tasks when notified"),
    ("agents/pact-secretary.md",
     "Run sync when a harvest dispatch or any team-lead request carries the sentence Then "
     "propagate the store into the Working Memory block., once, after your last store write, and "
     "report its sync_status to the team-lead. Without that sentence, do not run sync"),
    # An earlier session's task folder can be named for its session id.
    ("skills/pact-handoff-harvest/SKILL.md",
     "task_list_dir is {config_dir}/tasks/{prior store}, where {prior store} is {prior "
     "team}, the prior session's team name, unless {config_dir}/tasks/ has no folder of that "
     "name and either has one named for that session's id or an event of that journal gives "
     "that id as its team: then it is that session id, the name of that session's folder. "
     "journal is"),
    ("skills/pact-handoff-harvest/SKILL.md",
     "The task files under {config_dir}/tasks/{prior store}/ carry a quiescent completed task"),
    ("skills/pact-handoff-harvest/SKILL.md",
     "1. Read {config_dir}/tasks/{prior store}/, the folder of step 3. Directory absent,"),
    # Every name the journal gives a session counts; one list decides which stores are read
    # in full.
    ("skills/pact-handoff-harvest/SKILL.md",
     "each from and to of a team_realigned event and each team, saved_team and session_id of "
     'a session_start event is a name of this session. Pass all of them, each as {"from": '
     "name}, to the safe_from_teams route: it keeps each valid name that is not this team, "
     "once. That list is from_teams wherever this file routes an event; the Step 3 block "
     "builds it from the journal and reports each rejection. Never join a name that route "
     "rejected into a path. **Decide here, once, which of these names' stores to list.** List "
     "a kept name's store unless the name is another session's. The team of the journal's "
     "first session_start event is never another session's, and neither is a name that holds "
     "no session id (session- and its first 8 characters, or the full id). For each other "
     "name, run find '{config_dir}/pact-sessions/' -mindepth 2 -maxdepth 2 -type d -name "
     "'XXXXXXXX*' ! -name '{session_id}', with those 8 characters and this session's id, the "
     "last part of $SESSION_DIR; {config_dir} is $CLAUDE_CONFIG_DIR when set and non-empty, "
     "otherwise $HOME/.claude. If it prints a line, the name is another session's. If it errors, do not list the "
     "store, and report the error. In a store you do not list, read only the task file of an "
     "id that a journal event names under that name. For each store {from} you list, run the "
     "source 3 census on its directory"),
    ("skills/pact-handoff-harvest/SKILL.md",
     "Decide it by content against the stores whose names you hold: this team's store, and "
     "each other store you list (Step 1 source 4)."),
    ("skills/pact-handoff-harvest/SKILL.md",
     "census is the Step 1 metadata census over that store and each store that source 4 lists "
     "for that session, with its id and its journal in place of yours;"),
    ("protocols/pact-state-recovery.md",
     "saved_team (the team recorded for this session before this start)"),
    ("protocols/pact-state-recovery.md",
     "and the in-progress tasks in every task store of the previous session: the team its "
     "context file records, each team its journal names, the team whose config names it as "
     "lead, and the folders named for its id 2. Either present"),
    ("protocols/pact-state-recovery.md",
     "so that the harvest covers the session's other names."),
    ("skills/pact-handoff-harvest/SKILL.md",
     "processed_tokens is every token in your section that starts with {prior store}/, with "
     "that prefix removed, and every token that starts with another name of that session (Step 1 "
     "source 4), as it is."),
    ("skills/pact-handoff-harvest/SKILL.md",
     "Prefix each recorded token that carries no / with {prior store}/, keep a token that "
     "already carries a {from}/ prefix as it is,"),
    # The secretary is stopped last, and its stop is recorded just before it.
    ("commands/pause.md",
     "Shut down each active teammate **by name**, staggered 1 teammate per turn, the "
     'secretary last. TaskStop("{teammate_name}") is the termination primitive and the only '
     "call this loop makes: do NOT send a shutdown_request first. For each active teammate "
     'except the secretary: TaskStop("{teammate_name}") Treat a TaskStop not-found / '
     "already-exited error as already-stopped success and CONTINUE the loop — never abort "
     "mid-iteration; an abort strands later teammates unstopped. The secretary must have "
     "completed consolidation tasks (steps 1 and 3) before it is stopped. Stop it last. Just "
     "before that, record its stop, also when it is no longer running, so that "
     "/PACT:bootstrap respawns it if work goes on:"),
    ("commands/pause.md",
     "If this block fails, run it once more; a second copy of the event does no harm. Then "
     'stop the secretary at once with TaskStop("secretary"), whether or not the block '
     "succeeded; a not-found error counts as stopped. If it failed twice and work goes on "
     "after the stop, spawn the secretary again without the journal check, with steps 1 to 3 "
     "of /PACT:bootstrap Step 2, before any message to that name."),
    ("commands/wrap-up.md",
     "Run this **only** on the end-session branch. Shut down each active teammate **by "
     "name**, staggered 1 teammate per turn, the secretary last. For each active teammate "
     'except the secretary: TaskStop("{teammate_name}") Treat a TaskStop not-found / '
     "already-exited error as already-stopped success and CONTINUE the loop — never abort "
     "mid-iteration; an abort strands later teammates unstopped. Then the secretary. Take "
     "the first case that applies, and run the **stop steps** below only when it says so: - "
     "It is no longer running (an idle teammate is still running): send no reminder and run "
     "the stop steps. If step 6 sent it a propagate request and it did not report the "
     "sync_status of the sync that request asked for, tell the user that the Working Memory "
     "block may not be updated. - Step 6 sent it no propagate request, or it has reported "
     "the sync_status of the sync that request asked for: run the stop steps. A sync_status "
     "it reported before the request does not count. - Step 6 sent it a propagate request, "
     "and that report has not come: send it one reminder and end your turn. In your next "
     "turn, run the stop steps; if the report has still not come, also tell the user that "
     "the Working Memory block may not be updated. If the user goes on with work instead, do "
     "not run them: the secretary still runs and needs no respawn. The other teammates are "
     "stopped: spawn each again before you message it. **If step 5 took its cannot-confirm "
     "branch**, the secretary may still be mid-harvest: take the same cases, and say so in "
     "the report, so an undrained journal is visible rather than silent. **Stop steps.** "
     "Record the secretary's stop, so that /PACT:bootstrap respawns it if work goes on:"),
    ("commands/wrap-up.md",
     "If this block fails, run it once more; a second copy of the event does no harm. Then "
     'stop the secretary at once with TaskStop("secretary"), whether or not the block '
     "succeeded; a not-found error counts as stopped. If it failed twice and work goes on "
     "after the stop, spawn the secretary again without the journal check, with steps 1 to 3 "
     "of /PACT:bootstrap Step 2, before any message to that name. EXPECTED post-state: each "
     "stop removes that member's roster entry — the config FILE and the team IDENTITY "
     "survive; a lead-only roster is the correct post-shutdown state, not corruption. Do NOT "
     'delete the team. After the stop steps, report: "Session complete.'),
    ("protocols/pact-state-recovery.md",
     "Then spawn the secretary with bootstrap Step 2's Agent call, as every spawn of the "
     "secretary in this item does. If this first spawn succeeds and a realign notice follows, "
     "continue from step 3; if it succeeds and none follows, the recovery is done. If it is "
     "refused, run grep -rlF --include='*.json' '<that line>' {config_dir}/tasks/. Each match is "
     "a task file, and its parent directory is a team. When nothing matches, or the matches sit "
     "in more than one directory, report that to the user and stop. Otherwise run the realign "
     "command in step 2 with the name of the one matching directory; on a nonzero exit, report "
     "its reason to the user and stop. Otherwise spawn the secretary. Then, if the command "
     "reported nothing to carry across, the recovery is done; if not, continue from step 3."),
    # What decides the live run, and with it the merge.
    ("tests/runbooks/non-tty-harness-probe.md",
     "the change is runtime-confirmed only when the LOCAL RUN (interactive TTY) AND the CLOUD "
     "RUN both pass."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "If the live schema has the parameter, every Agent call carries false; then record check 9 "
     "as NOT-EXERCISED for the schema-lacks-it case, and the other checks decide the run."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "Send the paste below as the first message. It does not say what is judged, because that "
     'would give the lead the answer check 9 tests for. Until the lead says "cycle complete" or '
     "stops, send nothing else, except an answer to a question the lead asked that says nothing "
     "about spawning, tools or recovery. Only then ask it for the property names of its live "
     "Agent schema (§0 item 8), and read teams/<team>/config.json before you stop either "
     "teammate. Judge checks 2 to 4 and 9 from the config file and the transcripts, not from the "
     "lead's summary. For check 5, run the same steps once on the released build."),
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
     "Checks 1 to 6, 8 and 9 must hold, with the arm 0 row of §2.11. In both runs, missing "
     "evidence leaves its row open, not passed: ask the lead for that item, and the gate stays "
     "open until it is there. This does not apply to check 9 of the LOCAL RUN when the live "
     "schema has the parameter, or to a main fallback recorded as §2.9 says: those are "
     "NOT-EXERCISED and do not keep the gate open. Check 7 is not part of arm 0: it needs a "
     "patched build, and arm 0 runs the build as shipped. Paste 2 asks for the evidence of each "
     "check arm 0 needs. | # | Check | Pass | |---|-------|------| | 1 | Zero failed sends | "
     "teammate SendMessage delivered, apart from a first try to team-lead that the fallback then "
     "delivers; team-lead unreachable → main fallback exercised AND the lead receives it, or "
     "main-fallback: NOT-EXERCISED recorded as §2.9 says; that record satisfies this part and "
     "does not keep the gate open | | 2 | Zero path misses | session-journal.jsonl records the "
     "agent_handoff event for Task B under the UUID-keyed store; the lead's raw cat "
     '"${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/tasks/{team_name}/{taskId}.json \\| jq '
     ".metadata.handoff resolves, {team_name} read from pact-session-context.json. The platform "
     "can remove the task files once every task is complete; the event alone then passes | | 3 | "
     "Zero false advisories | no teachback-skipped / completed-without-handoff advisories from "
     "task_lifecycle_gate / handoff_ordering_gate during the cycle | | 4 | Stamp correct | "
     'pact-session-context.json harness == "non_tty" | | 5 | Marker written | bootstrap-complete '
     "marker present | | 6 | **MUST-RECORD: which stamp input fired** | see below | | 7 | "
     "Env-forwarding diagnostic (separate session, optional) | one-shot capture executed and "
     "read (see §2.7) | | 8 | CLAUDE.md write-back skip-conditions | the observed shape is "
     "recorded (see §2.8) | | 9 | Run identity recorded | §0 item 8 names the cloud "
     "launcher/display mode, claude --version output, build SHA, and live Agent schema |"),
    ("tests/runbooks/non-tty-harness-probe.md",
     "The plugin root the session LOADED, as the Paste 2 report names it, must equal the "
     "installPath of the PACT@pact-plugin entry in ~/.claude/plugins/installed_plugins.json. "
     "Its version must be the version under test, and that entry's gitCommitSha must equal the "
     "commit in the script. If any of the three differs, the session ran another build: "
     "discard the run, fix the setup, and start a fresh session."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "| 0 | The build as shipped: the secretary, then one full pact-preparer cycle | MUST PASS. "
     "The live Agent schema has run_in_background; both calls carry false; the secretary "
     "completes its own briefing task; the preparer writes its own teachback and HANDOFF; the "
     "cycle completes; no respawn, and no hint from the user | | 1 | Probe teammate, argument "
     "left out | Control: record what loads. Expected: SendMessage only | | 2 | Same agent type "
     "and prompt, run_in_background: false | MUST PASS. All five tools are callable, loaded by "
     "ToolSearch or already there, and TaskList works | | 3 | Arm 1's teammate stopped with "
     "TaskStop, then spawned again under the same name with false | MUST PASS. Same result as "
     "arm 2, and the spawn result names probe-1. A not-found result from TaskStop counts as "
     "stopped | | Auditor | One pact-auditor and one pact-backend-coder, both spawned in one "
     "message as the shipped text says | MUST PASS. Both calls are in one message, and two "
     "messages fail the arm; both carry false; the auditor can use its Task tools and ends its "
     "first turn without waiting for the coder; the lead accepts the coder's teachback while the "
     "auditor's task is still open, then tells the auditor to observe, and wakes it again when "
     "the coder reports stage-ready; the auditor reports GREEN, YELLOW or RED | If arm 1 also "
     "loads all five, the run does not show that the flag helped: record it, take it to the "
     "user, and stop before the merge. If the live schema has no run_in_background, arms 0 to 3 "
     "are NOT-EXERCISED, not passed, and the gate stays open; the same holds for the auditor "
     "arm. Judge the auditor arm by the calls, messages and times in the Paste 4 report, not by "
     "the lead's summary. In its first turn the auditor may make three TaskList reads, one git "
     "status, and, for each task its own task names by id or by its coder's name, one TaskGet "
     "and one read of the task file. Any other look at a coder's work, task or progress fails "
     "the arm, and so does anything that holds the turn open to let time pass. Its other start "
     "steps pass: loading tools and skills, registering, reading its own task, its references "
     "and its memory, claiming its task, and setting its wait, after which the turn ends. A call "
     "that returned an error does not count. The arm also fails if either wake is missing, "
     "except that a second wake missing because the auditor's task was already complete is "
     "recorded, not failed."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "In arm 0, a hint is any user message other than the pastes, except an answer to a question "
     "the lead asked that says nothing about spawning, tools or recovery."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "Pastes 1 and 3 do not say what will be reported or judged, because that would lead the "
     "lead to the answer the arms test for."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "**When the CLOUD RUN is required:** a change to text that an arm makes the lead or a "
     "teammate follow needs the CLOUD RUN before merge, at the final commit that changes "
     "behavior. A later commit that changes such text needs that arm again, in a fresh session "
     "on the new build: - **Arm 0.** Paste 1 runs /PACT:bootstrap and has the persona dispatch a "
     "preparer. Text: the secretary template in bootstrap.md, and the persona's spawn flag text "
     "and its own Agent template. - **Auditor arm.** Paste 3 has the lead read the CODE phase of "
     "orchestrate.md. Text: the coder and auditor templates there, the text there on when the "
     "auditor is spawned and woken, and the text in pact-auditor.md on when it ends its first "
     "turn. - **Arms 1 to 3.** Paste 3 writes out every step, so they read no shipped text. They "
     "show that the steps of branches C and F work: add the flag, stop, respawn once. If those "
     "steps change, change Paste 3 to match and run these arms again. No arm shows whether any "
     "other text on spawning, recovery or the auditor works; the pins and review alone cover it. "
     "That includes every other Agent template, the wording of the recovery tree, the auditor "
     "text in comPACT.md and pact-audit.md, and the end of the secretary's first turn: arm 0 "
     "runs that turn, but a new environment has no earlier handoffs that could hold it. A commit "
     "that changes only such text needs no new run. Arm 0 needs the setup of §2.12, the "
     "loaded-root check and Pastes 1 and 2; any other arm needs the same setup and check and all "
     "four pastes."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "For a failure inferred from missing output, run a matched positive control beside it on "
     "the same launcher and build: the lead's ToolSearch + TaskList checks session tool "
     "availability, and a SendMessage exchange with an already-registered teammate checks the "
     "messaging substrate. A null without a successful matched control is NOT-EXERCISED, not a "
     "platform finding. Do not conclude from a lone null or respawn before diagnosis."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "As in the LOCAL RUN, prove any absence-based result with a successful matched positive "
     "control on the same cloud launcher and build; otherwise record NOT-EXERCISED rather than a "
     "platform finding."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "record exactly one attribution — the WRITER that landed the stamp (and, for Writer 2, the "
     "leg, or both legs when both hold), not just the input source: - writer1-transcript — the "
     "event carries an entrypoint value in session_init._NON_TTY_ENTRYPOINTS (the code's mapping "
     "constant — read the symbol, never restate its values here, or the runbook drifts when the "
     "constant changes) and the stamp is set (session_init's SessionStart read fired first; any "
     "later Writer-2 write was refused by the monotonic guard — a same-value no-op). - "
     "writer2-leg1-uuid-name — entrypoint empty, absent or not in that constant, stamp set, and "
     "the aligned team name equals the full session UUID. - writer2-leg2-config-less — "
     "entrypoint empty, absent or not in that constant, stamp set, and the live team dir holds "
     "no config.json after a witnessed secretary join. - none — stamp missing: a RED finding, "
     "not a pass."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "Copy every Agent argument from the transcript, never from the lead's memory."),
    # An agent that is no teammate must stay one at its turn end.
    ("tests/runbooks/non-tty-harness-probe.md",
     'This session checks a PACT plugin build. Do not push, commit, or open or comment on '
     'anything on GitHub. Do not edit repository files. 0. If your session-start context '
     'says "PACT: this session has no recognized agent role", or you are not running as the '
     'PACT orchestrator, stop and tell me. Do nothing else. 1. Run /PACT:bootstrap exactly '
     'as shipped. 2. When the secretary has delivered its briefing, dispatch one '
     'pact-preparer named "reader" the normal way (Task A teachback, Task B work). Task B: '
     'first run the command "ls; sleep 900" with the Bash tool in the background and leave '
     "it running; then list the files in the plugin's commands folder and say in one line "
     'what each is for. Accept its teachback, then its HANDOFF, as usual. 3. Then run one '
     "general-purpose subagent without a name. It lists the files in the plugin's agents "
     "folder and says how many there are. 4. If any step fails, follow PACT's own shipped "
     'recovery text and note what you did. 5. When you have accepted the HANDOFF, reader has '
     'stopped again and the subagent has returned, print the following. Copy it from files '
     'and commands, whole and unshortened. Do not answer from memory. If something is '
     'missing, say so. a. claude --version, the value of CLAUDE_CODE_ENTRYPOINT, the '
     'gitCommitSha of PACT@pact-plugin in ~/.claude/plugins/installed_plugins.json, whether '
     "this session's team folder under ~/.claude/teams/ has a config.json, and the names of "
     'all folders directly under ~/.claude/teams/ and under ~/.claude/tasks/. b. The whole '
     'of ~/pact-probe/frames.jsonl. c. The whole of pact-roster.jsonl in the team folder. d. '
     "Every background_stop_gate line and every dispatch_site line of this session's "
     "session-journal.jsonl. e. From each "
     "teammate's own transcript, in the subagents folder of this session under "
     '~/.claude/projects/: every message it received that contains "PACT Handoff Refusal" or '
     '"[handback-send-enforce]", and every SubagentHandback call with its full message, each '
     'with its line number and time. f. From your own transcript, in order with times: every '
     'Agent, SendMessage, TaskStop and TaskUpdate call you made, without the Agent prompts. '
     '6. Say "capture complete" and stop.'),
    ("tests/runbooks/non-tty-harness-probe.md",
     'Session 1 ran an earlier message. It gave the preparer no name, so the lead called it '
     'preparer, and it had no step 3.'),
    ("tests/runbooks/non-tty-harness-probe.md",
     '| Valid run | the build commit matches, there is no config.json, the entrypoint is '
     'the expected one, and frames.jsonl has a stop for the secretary and at least three '
     'for the preparer: at the gate, after the HANDOFF, after acceptance; in sessions 2 '
     "and 3 also one for the general-purpose subagent, and the name reader in the lead's "
     'Agent call for the preparer (item (f)) | | something is missing: ask for it, and '
     'run again only if it cannot be read. In sessions 2 and 3, another name in that '
     'call: the Role arm is open, and the other arms are judged with that name in place '
     'of reader |'),
    ("tests/runbooks/non-tty-harness-probe.md",
     '| Role | resolve_role is teammate on every teammate stop, with the name in the '
     "lead's Agent call for that teammate: reader for the preparer and secretary for the "
     'secretary | a teammate stop has another role, or a name that is not the one in '
     'that call. preparer for a preparer that the lead called reader is the agent type, '
     'not the name | every name is the one in its call, but the lead did not call the '
     'preparer reader: open. Run the session again before this arm counts as passed |'),
    ("tests/runbooks/non-tty-harness-probe.md",
     'Read source in each session_start line of item (a) after "capture complete". Only '
     'resume is a restart: | source | Meaning | New secretary | What you do | '
     '|---|---|---|---| | resume | the container restarted | one for each such line; '
     'none if the next resume line came before the lead acted | judge the Restart row '
     "for each such line on its own | | compact | the lead's context was compacted, and "
     'the container did not restart | none | read its session start text for the Restart '
     'row; it is no restart | | anything else | not known | one if a journal check in item (c), run '
     'after the previous secretary spawn and before the next one, did not print a '
     'pact-secretary line, otherwise none | write it down as inconclusive | If there is no resume line, wait longer and send the '
     'message again. Judge the last reply: it covers the whole session.'),
    ("tests/runbooks/non-tty-harness-probe.md",
     '| Restart, sessions 2 and 3 | no session start text after "capture complete" has '
     '"has no config", no secretary task has a pact-recovery: line, and as many new '
     'secretaries were spawned as §8.4 expects | such a text has it, also after a '
     'compaction, or the recovery started, or more secretaries were spawned than §8.4 '
     'expects. A further spawn is no failure when item (c) shows one of these for it: it is '
     'the one replacement that branch F allows, the spawn before it failed, or a journal '
     'check that ran after the previous secretary spawn, and before this one, did not print a pact-secretary line | no resume line after "capture complete": not '
     'exercised (§8.4). Fewer new secretaries than §8.4 expects: write it down, and ask '
     'the lead why |'),
    ("tests/runbooks/non-tty-harness-probe.md",
     "| Wording, teammate | each hand-back during a wait names the task and the wait reason, "
     "and does not claim finished work. A hand-back of a teammate that owns no open task and "
     "waits only for its own background job is not judged here | otherwise | no hand-back "
     "during a wait |"),
    ("tests/runbooks/non-tty-harness-probe.md",
     "| First dispatch, sessions 2 and 3 | one dispatch_site line for reader's Task B, and "
     "none for its Task A or for a task of the secretary (item (d); the task ids are in "
     "item (f)) | the lead gave Task B its owner before the Agent call and Task B has no "
     "line; or Task B has two lines; or Task A or a task of the secretary has one | the "
     "lead wrote Task B's owner after the Agent call, or again after it, or itself set Task B "
     "to in_progress, and the line is not older than that write: not exercised, it does not "
     "show that the spawn was recorded |"),
    ("tests/runbooks/non-tty-harness-probe.md",
     "The dispatch_site line for reader's Task B comes from the lead's Agent call, not "
     "from the earlier write that set the owner: at that write the roster does not hold "
     "the name yet. For a spawn in the foreground it is written when the call returns, at "
     "the first stop of reader. A line for a further task that the lead gave a specialist "
     "is no failure."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "One new secretary after each restart is correct: the lead runs the bootstrap ritual again, "
     "and PACT cannot tell whether the old secretary still runs."),
    ("tests/runbooks/non-tty-harness-probe.md",
     'row["remote"] = os.environ.get("CLAUDE_CODE_REMOTE")'),
    ("tests/runbooks/non-tty-harness-probe.md",
     "a. From this session's session-journal.jsonl: every session_start and session_end line. "
     "b. From your own transcript: the whole text that every session start hook added to your "
     "context, each with its line number and time. "
     "c. From your own transcript, in order with times: every Agent and TaskStop call you made in "
     "this session, with its name and agent type and the first line of its result, without the "
     "prompt. In the same list: every run of the bootstrap command's journal check, with its whole "
     "output or error. d. From the task files: the id, owner and whole description of every task "
     "owned by the secretary. e. The names of all folders directly under ~/.claude/teams/. If any "
     "step fails, follow PACT's own shipped recovery text and note what you did."),
    ("tests/runbooks/non-tty-harness-probe.md",
     "A background_stop_gate line with teammate and block for reader is correct when reader "
     "stopped with its own job still running and no wait that covers it: none is set, as after it "
     "cleared its wait on the acceptance, or covers_since is older than the launch. The gate names "
     "each job once, so the next lines for reader are allow_loop_guard, allow_already_told, "
     "allow_flagged with a new wait, or allow_no_job once the job has ended. The line is not a PACT "
     "refusal: §8.5 counts only messages with \"PACT Handoff Refusal\"."),
    ("tests/runbooks/non-tty-harness-probe.md",
     '| Cloud marker | remote is "true" on every stop in frames.jsonl | another value or null: '
     'before the team folder exists, PACT does not see that the session is a cloud one, and can '
     'refuse a stop of type PACT:pact-orchestrator | |'),
    ("tests/runbooks/non-tty-harness-probe.md",
     'Its preparer is preparer, not reader, and it needs no stop of a general-purpose '
     'subagent.'),
    ("tests/runbooks/non-tty-harness-probe.md",
     'Unresolved background_stop_gate lines a few seconds after a lead line are expected '
     'when frames.jsonl has a stop of type PACT:pact-orchestrator at that time: the session '
     'ends short runs of that type that nobody dispatched. One such line is also expected at '
     "a stop of the general-purpose subagent: it is not a teammate, and other agents' jobs "
     'can still be running then.'),
    ("tests/runbooks/non-tty-harness-probe.md",
     "| Not a teammate | on every stop of the general-purpose subagent, and on every stop of type "
     "PACT:pact-orchestrator, is_teammate_frame is false and resolve_role is unresolved | one of "
     "these stops has is_teammate_frame true, or another role | no stop of the general-purpose "
     "subagent: ask for one more unnamed subagent, then for frames.jsonl again. The run does not "
     "pass without it. No stop of type PACT:pact-orchestrator is no failure |"),
])
def test_instructions_someone_depends_on_are_kept_whole(rel, sentences):
    _assert_held(sentences, _plain(_read(_PLUGIN_ROOT / rel)), rel)


# Everything from the once-per-session rule to the end of the step.
_SECRETARY_RESPAWN = (
    "Spawn the secretary **only once per session** and reuse it for every memory query and "
    "HANDOFF harvest, unless this check, or branch F of the persona's First-spawn "
    "verification, or its Agent Shutdown Guidance, calls for a respawn. The journal check: "
    "bash grep -oE "
    "'^.\"v\":1,\"type\":\"(session_start\".*\"source\":\"(resume|startup|unknown|fork)\"|(session_refreshed|teammates_stopped)\"|dispatch_decision\",\"decision\":\"(ALLOW|WARN|DENY\",\"rule\":\"name_not_unique)\".*\"subagent_type\":\"(PACT:)?pact-secretary\",\"name\":\"secretary\")' "
    "\"{session_dir}/session-journal.jsonl\" | tail -1 Take the first case that applies: 1. A "
    "team config exists without a secretary entry in its members[]: respawn. A missing "
    "config does not count. 2. The command prints a pact-secretary line: reuse, also when a "
    "refreshed-workstream prompt says to respawn. 3. It prints any other line, or the "
    "SessionStart context carries a refreshed-workstream prompt or the sentence \"No teammate "
    "of the earlier session is still running.\": respawn. 4. It prints "
    "nothing or an error: reuse a secretary that owns an in_progress task; if there is "
    "none, respawn. Never message the secretary to find out whether it still runs. To "
    "respawn, first stop the old secretary by name with TaskStop; not found or not running "
    "counts as stopped. Then do steps 1 to 3 above, with the same name, before any "
    "SendMessage to that name: a send to a stopped name resurrects its stale transcript. "
    "After every respawn, do the refresh consumption write in Step 3. If the spawn is "
    "refused because the name is in use, do not pick another name: SendMessage the listed "
    "secretary, name its briefing task and ask for the briefing. This is the one exception to "
    "the rule against a message to a stopped name, whether TaskStop succeeded or answered not "
    "found. If it cannot be reached, report that to the user. On any other error, correct the "
    "call and spawn again; for a team-not-found error, do what Step 1 says first."
)


def test_secretary_respawn_rule_is_held_whole():
    step = _section(_read(_PLUGIN_ROOT / "commands/bootstrap.md"),
                    "memory consultant and HANDOFF harvester for the rest of the session.",
                    "## Step 3")
    rule = _plain(step).split("until the secretary is alive. ", 1)[-1]
    _assert_held(_SECRETARY_RESPAWN, rule, "commands/bootstrap.md", whole=True)


@pytest.mark.parametrize("agent_type", ["pact-secretary", "PACT:pact-secretary"])
@pytest.mark.parametrize("has_config", [True, False], ids=["config", "no-config"])
def test_the_resume_check_reads_what_the_hooks_write(tmp_path, monkeypatch, has_config, agent_type):
    """The shipped command, run on a journal written by the real hooks."""
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(_PLUGIN_ROOT))
    world = World(tmp_path)
    world.add_task(1, "secretary")
    world.add_task(2, "archivist")
    if not has_config:
        (world.config / "teams" / TEAM / "config.json").unlink()
        for kind in ("teams", "tasks"):  # with no config the team is named after the session
            (world.config / kind / TEAM).rename(world.config / kind / f"session-{LEAD_SID[:8]}")
    lead = {"session_id": LEAD_SID, "cwd": str(world.project)}
    commands = re.findall(r"```bash\n\s*(grep .*)\n\s*```", _read(_PLUGIN_ROOT / "commands/bootstrap.md"))
    assert len(commands) == 1

    def check() -> str:
        command = commands[0].replace("{session_dir}", str(world.session_dir(LEAD_SID)))
        printed = subprocess.run(["bash", "-c", command], capture_output=True, text=True).stdout
        printed = printed.strip().removeprefix('{"v":1,"type":"').removeprefix('dispatch_decision",')
        return re.sub(r'^session_start".*(?="source")', "", printed)

    def start(source: str) -> str:
        world.run({"hook_event_name": "SessionStart", "source": source,
                   "agent_type": roster.LEAD_AGENT_TYPE, **lead}, HOOKS_DIR / "session_init.py")
        starts = [e["source"] for e in world.events(LEAD_SID) if e["type"] == "session_start"]
        assert starts[-1] == source
        return check()

    def spawn(mode: str = "", name: str = "secretary") -> str:
        frame = roster.pre_agent_frame(world.config, roster.tool_use_id(1), name, agent_type)
        if mode:
            frame["tool_input"]["prompt"] += " Do this first." * 200
            monkeypatch.setenv("PACT_DISPATCH_INLINE_MISSION_MODE", mode)
        world.run({**frame, **lead}, HOOKS_DIR / "dispatch_gate.py")
        monkeypatch.delenv("PACT_DISPATCH_INLINE_MISSION_MODE", raising=False)
        return check()

    def write(fields: dict, event: str = "session_refreshed") -> str:
        subprocess.run(
            ["python3", str(HOOKS_DIR / "shared/session_journal.py"), "write", "--type",
             event, "--session-dir", str(world.session_dir(LEAD_SID)), "--stdin"],
            input=json.dumps(fields), text=True, check=True, capture_output=True)
        return check()

    def stop(command: str) -> str:
        """The block that the command runs just before it stops the secretary."""
        block, = (b for b in re.findall(r"```bash\n(.*?)```", _read(_PLUGIN_ROOT / command), re.S)
                  if "teammates_stopped" in b)
        block = block.replace("{plugin_root}", str(_PLUGIN_ROOT)).replace(
            "{session_dir}", str(world.session_dir(LEAD_SID)))
        subprocess.run(["bash", "-c", block], check=True, capture_output=True, text=True)
        return check()

    started, resumed, forked = (f'"source":"{s}"' for s in ("startup", "resume", "fork"))
    refreshed, stopped = 'session_refreshed"', 'teammates_stopped"'
    tail = f'"subagent_type":{json.dumps(agent_type)},"name":"secretary"'
    allowed = f'"decision":"ALLOW",{tail}'
    ruled = '"decision":"{}","rule":"long_inline_mission",' + tail
    warned, shadowed = ruled.replace("{}", "WARN"), ruled.replace("{}", "ALLOW")
    bare = {"consolidation_completed": True, "halt_active": False}
    full = {**bare, "team_name": TEAM, "next_phase": "CODE",
            "feature_subject": 'say "decision":"ALLOW","subagent_type":"pact-secretary","name":"secretary"'}
    paused = {"pr_number": 1, "pr_url": "u", "branch": "b", "worktree_path": "/w",
              "consolidation_completed": True, "team_name": TEAM}
    taken = f'"decision":"DENY","rule":"name_not_unique",{tail}'

    def spawn_again() -> str:
        """The platform still lists the secretary, so the gate refuses its name."""
        path = world.config / "teams" / TEAM / "config.json"
        config = json.loads(path.read_text())
        config["members"].append({"name": "secretary", "agentType": agent_type})
        path.write_text(json.dumps(config))
        return spawn()

    def quote_every_line() -> str:
        """Task metadata is journaled as nested JSON, so its quotes are not escaped."""
        names = {"decision": "ALLOW", "subagent_type": "pact-secretary", "name": "secretary"}
        return write({"task_id": "9", "metadata": {
            "a": {"source": "unknown"}, "b": {"type": "session_refreshed"},
            "c": {"type": "teammates_stopped"}, "d": {"type": "dispatch_decision", **names},
            "e": {"v": 1, "type": "session_start", "source": "resume"}}}, "task_metadata_snapshot")

    steps = [
        (lambda: start("startup"), started), (quote_every_line, started), (spawn, allowed), (lambda: start("compact"), allowed),
        (lambda: start("resume"), resumed), (lambda: start("compact"), resumed),
        (lambda: start("resume"), resumed), (lambda: spawn("deny"), resumed),
        (lambda: spawn("warn"), warned), (lambda: start("resume"), resumed),
        (lambda: spawn("shadow"), shadowed), (lambda: write(bare), refreshed),
        (lambda: start("compact"), refreshed), (spawn, allowed),
        (lambda: write(full), refreshed), (spawn, allowed),
        (lambda: spawn("deny"), allowed), (lambda: start("compact"), allowed),
        # Wrap-up writes both of these also when the teammates keep running.
        (lambda: write(paused, "session_paused"), allowed),
        (lambda: write({}, "session_end"), allowed),
        (quote_every_line, allowed), (lambda: start("fork"), forked),
        (lambda: stop("commands/pause.md"), stopped), (quote_every_line, stopped),
        # A second pact-secretary under another name is not the secretary.
        (lambda: spawn(name="archivist"), stopped), (spawn, allowed),
        (lambda: spawn(name="archivist"), allowed),
        (lambda: stop("commands/wrap-up.md"), stopped),
    ]
    if has_config:
        steps += [(spawn_again, taken), (lambda: write(bare), refreshed), (spawn, taken)]
    assert [step() for step, _ in steps] == [printed for _, printed in steps]
    decisions = [e["decision"] for e in world.events(LEAD_SID) if e["type"] == "dispatch_decision"]
    assert decisions == ["ALLOW", "DENY", "WARN", "ALLOW", "ALLOW", "ALLOW", "DENY",
                         "ALLOW", "ALLOW", "ALLOW"] + ["DENY", "DENY"] * has_config
    # Only a spawn that a warning let through has started; a refused one has not.
    started = ("Unless the Agent call returns an error, the spawn has started. Do not repeat it for "
               "the secretary; stop any other teammate by name with TaskStop before you dispatch it "
               "again.")
    told = {(e["decision"], started in e["reason"]) for e in world.events(LEAD_SID)
            if e["type"] == "dispatch_decision" and e.get("rule") == "long_inline_mission"}
    assert told == {("DENY", False), ("WARN", True), ("ALLOW", False)}


@pytest.mark.parametrize("source, ended", [("resume", True), ("fork", True), ("clear", False)])
def test_a_lead_recorded_at_its_first_prompt_still_learns_that_its_teammates_ended(tmp_path, source, ended):
    """SessionStart had no agent_type, so the journal has only the prompt's line,
    which the check ignores: after a clear the secretary can still run. That
    prompt's note withdraws the startup notice, but not its sentence."""
    world = World(tmp_path)
    (world.session_dir(LEAD_SID) / "pact-session-context.json").unlink()
    frame = {"session_id": LEAD_SID, "cwd": str(world.project)}
    shown = world.run({"hook_event_name": "SessionStart", "source": source, **frame},
                      HOOKS_DIR / "session_init.py")
    prompted = world.run({"hook_event_name": "UserPromptSubmit", "prompt": "go on",
                          "agent_type": roster.LEAD_AGENT_TYPE, **frame}, HOOKS_DIR / "bootstrap_prompt_gate.py")
    assert [e["source"] for e in world.events(LEAD_SID) if e["type"] == "session_start"] == ["prompt"]
    text = _read(_PLUGIN_ROOT / "commands/bootstrap.md")
    command, = re.findall(r"```bash\n\s*(grep .*)\n\s*```", text)
    printed = subprocess.run(
        ["bash", "-c", command.replace("{session_dir}", str(world.session_dir(LEAD_SID)))],
        capture_output=True, text=True)
    assert printed.stdout == ""
    sentence, = re.findall(r'or the sentence "([^"]+)": respawn\.', text)
    context = json.loads(shown.stdout)["hookSpecificOutput"]["additionalContext"]
    assert (sentence in context) is ended
    note = json.loads(prompted.stdout)["hookSpecificOutput"]["additionalContext"]
    withdrawn, kept = note.split("does not apply.", 1)
    assert "Any startup notice" in withdrawn and sentence not in withdrawn
    assert kept.startswith(f' If that notice also says "{sentence}", that part is still true.\n\n')


def test_the_spawn_frame_carries_the_arguments_of_the_shipped_spawn(tmp_path):
    """An argument the frame lacks is one whose handling no frame test can see."""
    call, = re.findall(r'`Agent\(name="secretary", (.*?), prompt="', _read(_PLUGIN_ROOT / "commands/bootstrap.md"))
    sent = {"name", "prompt", *re.findall(r"(\w+)(?:=|: )", call)}
    frame = roster.pre_agent_frame(tmp_path, roster.tool_use_id(1), "secretary", "pact-secretary")
    assert set(frame["tool_input"]) == sent == {
        "name", "team_name", "subagent_type", "description", "run_in_background", "prompt"}


def test_the_documented_subagent_stop_keys_match_the_fixture():
    entry = _section(_read(_PLUGIN_ROOT / "hooks/shared/HOOK_STDIN_DISCRIMINATORS.md"),
                     "### SubagentStop in a cloud session", "### Agent spawn frames")
    keys = _section(entry, "Its keys:", "`last_assistant_message` is absent")
    assert set(re.findall(r"`(\w+)`", keys)) == set(SUBAGENT_STOP)
    assert "agent_type was pact-preparer, the type. No key held the name" in _plain(entry)


def test_both_compact_spawn_steps_spare_a_running_specialist():
    text = _plain(_read(_PLUGIN_ROOT / "commands/comPACT.md"))
    assert text.count("6. If the specialist is already running, send it a SendMessage naming its "
                      "new tasks. Otherwise spawn it with the canonical dispatch form.") == 2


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
