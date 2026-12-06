"""Structural pins for the secretary's host session-retrieval guidance.

Location: pact-plugin/tests/test_secretary_session_retrieval_pin.py
Summary: pins the `### Host Session-Retrieval (When Available)` subsection to
         Role B of `agents/pact-secretary.md`, pins its three load-bearing
         clauses: check your own tool list before declaring evidence lost; a
         hit is a session/event pointer cited by session/event id, not a
         memory; and a failed or unavailable search is reported as a search
         that could not be completed, never as an absence, with a plain
         no-tool statement and a fallback. It also pins the carrier, citation,
         backstop and guard sites across the whole file, the disclosure and
         no-tool-branch populations, and the subsection's scope and stale/thin
         clauses, so reverting a supporting site cannot stay green.
Used by: the suite. No module-level sys.path.insert -- path setup is
         conftest-owned; see tests/test_path_setup_pin.py.

WHY STRUCTURAL ARMS AND NOT A RUNTIME TEST. The change is prose in an
LLM-loaded agent body: it adds no executable path, so static structure is the
only observable. A bare token or the heading alone stays green through the
rewordings that matter, so each clause is pinned as its full load-bearing
sentence fragments.

EACH CLAUSE HAS A DELETION ARM AND AN INVERSION ARM. The deletion arm removes
the clause and expects a `missing` problem. The inversion arm keeps the
clause's positive core and flips its meaning in place, so a naive substring
pin stays green while this pin reports `inverted` -- an inversion is not a
deletion with extra words.

CALL SITES READ THE WHOLE FILE. An agent copying a template reads the carrier
sentence, not the subsection, so a pin that sliced only the subsection stayed
green when the session-briefing carrier was reverted to its old wording. Each
CALL_SITES entry is therefore asserted over the whole file and has a deletion
arm. The entries are not all one kind of rule: most repeat the precondition at
a no-result surface, while others pin the citation shape (the unified
specialist bullet and the two citation sentences), the failure-branch
fallback, the normative backstop that extends the rule to every no-result
answer (including its terminal clause), and the no-copy guard for credentials
and personal data. The disclosure sentence is pinned to exactly five
occurrences (session briefing, Specialist Queries rule, S4 fallback,
unknown-topic row, Specialist Response Format) with a deletion arm that
removes one occurrence and expects a count failure. The no-tool branch is
pinned to its measured four occurrences the same way, and the subsection's
scope and stale/thin clauses have their own presence and deletion arms.

NORMALISATION. Backticks are stripped, every em dash collapses to a space
independently of the whitespace around it, and whitespace runs collapse, so a
re-wrap at the dash or an inline-code change passes while a re-word fails.
The em-dash rule is load-bearing for the failure clause: its live form is
"could not be completed -- never as an absence of evidence", and the inversion
"could not be completed -- as an absence of evidence" must remain
distinguishable after normalisation. A spaced-only rule left "completed --\n
never" un-normalised and reddened the failure clause with no word changed.

COUNTER-TEST BY REVERT (the in-module arms are the same mutations applied in
memory, so the detector is proven live without touching the prose file):
delete any clause and its presence arm fails; replace a positive core with
its negation and its inversion arm fails. If the wording changes on purpose,
update this pin with it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
SECRETARY = PLUGIN / "agents" / "pact-secretary.md"

ROLE_B = "## Role B: Research Assistant"
HEADING = "### Host Session-Retrieval (When Available)"
NEXT_H1 = "# ERROR HANDLING"


@dataclass(frozen=True)
class Clause:
    """One load-bearing clause of the subsection.

    `required` are the positive fragments that must all be present; `forbidden`
    are the inverted forms that must not be. `deletion` is the phrase the
    deletion arm removes. `inversion` is the (needle, replacement) pair the
    inversion arm applies in place, leaving every `required` fragment intact.
    """

    name: str
    required: tuple[str, ...]
    forbidden: tuple[str, ...]
    deletion: str
    inversion: tuple[str, str]


CLAUSES = (
    Clause(
        name="check-before-lost",
        required=(
            "Before you tell an asker that evidence is lost",
            "check your own tool list for a host session-retrieval tool",
            "search this project's prior sessions",
        ),
        forbidden=(
            "do not check your own tool list",
            "never check your own tool list",
            "do not search this project's prior sessions",
            "never search this project's prior sessions",
        ),
        deletion="check your own tool list for a host session-retrieval tool",
        inversion=(
            "check your own tool list for a host session-retrieval tool",
            "do not check your own tool list for a host session-retrieval tool",
        ),
    ),
    Clause(
        name="pointer-not-memory",
        required=(
            "A hit is a pointer to a session or event",
            "cite session <session_id> / event <event_id> (searched: <query>)",
        ),
        forbidden=(
            "pointer to a session or event, and also a saved memory",
            "present a hit as a memory",
            "report a hit as a memory",
            "cite a hit as a memory ID",
        ),
        deletion="cite session <session_id> / event <event_id> (searched: <query>)",
        inversion=(
            "not a saved memory",
            "and also a saved memory",
        ),
    ),
    Clause(
        name="failure-not-absence",
        required=(
            "report that the search could not be completed",
            "say that this agent has no session-retrieval tool",
            "fall back to pact-memory and the session journal",
        ),
        forbidden=(
            "report that the search could not be completed as an absence of evidence",
            "do not say that this agent has no session-retrieval tool",
            "never say that this agent has no session-retrieval tool",
            "do not fall back to pact-memory",
        ),
        deletion="report that the search could not be completed",
        inversion=(
            "never as an absence of evidence",
            "as an absence of evidence",
        ),
    ),
)


def _normalise(text: str) -> str:
    """Strip backticks, collapse every em dash to a space, collapse runs."""
    return " ".join(text.replace("`", "").replace("—", " ").split())


def _text() -> str:
    return SECRETARY.read_text(encoding="utf-8")


def _subsection_text() -> str:
    """The live subsection, sliced between its own heading and the next H1."""
    text = _text()
    role_b = text.find(ROLE_B)
    heading = text.find(HEADING)
    end = text.find(NEXT_H1)
    assert role_b != -1, f"{SECRETARY.name}: lost the anchor {ROLE_B!r}"
    assert heading != -1, f"{SECRETARY.name}: lost the subsection heading {HEADING!r}"
    assert end != -1, f"{SECRETARY.name}: lost the anchor {NEXT_H1!r}"
    assert role_b < heading < end, (
        f"{SECRETARY.name}: the session-retrieval subsection must sit under "
        f"Role B and before {NEXT_H1!r}; found role_b={role_b}, "
        f"heading={heading}, end={end}"
    )
    return text[heading:end]


def _normalised_subsection() -> str:
    return _normalise(_subsection_text())


def _normalised_file() -> str:
    return _normalise(_text())


def _problems(normalised: str) -> list[tuple[str, str, tuple[str, ...]]]:
    """(clause, kind, detail) for every clause absent or inverted.

    `kind` is "missing" when a required fragment is absent and "inverted" when
    every required fragment is present but a forbidden form is. The caller
    asserts on the kind, so the two failure shapes stay distinguishable.
    """
    found: list[tuple[str, str, tuple[str, ...]]] = []
    lowered = normalised.lower()
    for clause in CLAUSES:
        missing = tuple(p for p in clause.required if p not in normalised)
        if missing:
            found.append((clause.name, "missing", missing))
            continue
        inverted = tuple(p for p in clause.forbidden if p.lower() in lowered)
        if inverted:
            found.append((clause.name, "inverted", inverted))
    return found


def test_the_subsection_sits_under_role_b_before_error_handling():
    """Placement is part of the contract: the guidance belongs to the Research
    Assistant role, and a copy moved under Role A or after ERROR HANDLING
    would still satisfy a bare presence check.

    The heading is pinned as a whole line so a renamed heading that merely
    contains this text does not pass.
    """
    text = _text()
    lines = [line.strip() for line in text.splitlines()]
    assert lines.count(HEADING) == 1, (
        f"{SECRETARY.name}: expected exactly one line {HEADING!r}, found "
        f"{lines.count(HEADING)}. A duplicate could satisfy the ordering arm "
        "while the live subsection sits elsewhere."
    )
    _subsection_text()  # asserts Role B < heading < ERROR HANDLING


@pytest.mark.parametrize("clause", CLAUSES, ids=lambda c: c.name)
def test_the_clause_is_present_where_the_secretary_reads_it(clause):
    named = [p for p in _problems(_normalised_subsection()) if p[0] == clause.name]
    assert named == [], (
        f"{SECRETARY.name}: clause {clause.name!r} is not intact in the "
        f"Host Session-Retrieval subsection: {named}. An agent acts on this "
        "instruction before it reports evidence lost, so a dropped or "
        "reworded clause changes behaviour silently. If the wording changed "
        "on purpose, update this pin with it."
    )


@pytest.mark.parametrize("clause", CLAUSES, ids=lambda c: c.name)
def test_deletion_arm_the_clause_is_detected_when_removed(clause):
    """DELETION ARM: remove the phrase and the pin must report `missing`.

    The count precondition is part of the arm: a needle that occurs twice
    would delete only the first occurrence and leave the clause satisfied,
    proving nothing.
    """
    normalised = _normalised_subsection()
    assert normalised.count(clause.deletion) == 1, (
        f"{SECRETARY.name}: deletion needle for {clause.name!r} occurs "
        f"{normalised.count(clause.deletion)} times, expected exactly 1; the "
        "deletion arm would not bind."
    )
    deleted = normalised.replace(clause.deletion, "", 1)
    named = [p for p in _problems(deleted) if p[0] == clause.name]
    assert named and named[0][1] == "missing", (
        f"{SECRETARY.name}: deleting {clause.deletion!r} did not make the "
        f"clause-region report missing for {clause.name!r}: {named}."
    )


@pytest.mark.parametrize("clause", CLAUSES, ids=lambda c: c.name)
def test_inversion_arm_the_clause_is_detected_when_its_meaning_is_flipped(clause):
    """INVERSION ARM: keep the positive core, flip the meaning in place, and the
    pin must report `inverted`.

    The naive-presence assertion below is the point of the arm: the required
    fragments survive, so a substring pin would stay green and only the
    forbidden-form check catches the drift.
    """
    normalised = _normalised_subsection()
    needle, replacement = clause.inversion
    assert normalised.count(needle) == 1, (
        f"{SECRETARY.name}: inversion needle for {clause.name!r} occurs "
        f"{normalised.count(needle)} times, expected exactly 1; the inversion "
        "arm would not bind."
    )
    inverted = normalised.replace(needle, replacement, 1)
    assert all(fragment in inverted for fragment in clause.required), (
        f"{SECRETARY.name}: the inversion for {clause.name!r} removed a "
        "required fragment, so this arm would be a deletion arm in disguise "
        "and would not prove the forbidden-form check."
    )
    named = [p for p in _problems(inverted) if p[0] == clause.name]
    assert named and named[0][1] == "inverted", (
        f"{SECRETARY.name}: flipping {needle!r} to {replacement!r} was not "
        f"reported as an inversion for {clause.name!r}: {named}. A naive "
        "presence pin stays green on this text."
    )


# ---------------------------------------------------------------------------
# Call sites: supporting rules outside the subsection
# ---------------------------------------------------------------------------

# Whole-file phrases, each unique in the file at pinning time. Most repeat the
# precondition at a no-result surface; the rest pin the two citation
# sentences, the failure-branch fallback, the normative backstop, the unified
# specialist bullet and the no-copy guard. The group reads the WHOLE file
# because an agent copying a template reads the carrier sentence, not the
# Host Session-Retrieval subsection.
CALL_SITES = (
    ("session-briefing",
     "If no memories are found, check host session retrieval first"),
    ("orchestrator-query-step",
     "Before reporting a gap, search host session retrieval when the tool is present"),
    ("specialist-query",
     "A hit from host session retrieval is listed under a Session hits: line"),
    ("s4-fallback",
     "If no patterns found, check host session retrieval for calibration evidence first"),
    ("unknown-topic-row",
     "Check host session retrieval before answering"),
    ("specialist-response-format",
     "check host session retrieval first (see **Host Session-Retrieval**); if it yields nothing"),
    ("alert-meta-block",
     "when a session-retrieval tool is present, check it first"),
    ("domain-blockers-bullet",
     "Check host session retrieval first (see **Host Session-Retrieval**), then report"),
    ("specialist-step-1",
     "when pact-memory does not settle the query, check your own tool list for a host session-retrieval tool"),
    ("specialist-rule",
     "Before responding with a no-result or thin answer, check your own tool list for a host session-retrieval tool"),
    ("handoff-single-missing",
     "Before saying it is missing, check host session retrieval"),
    ("handoff-multiple-missing",
     "Before alerting, check host session retrieval for the missing HANDOFFs"),
    ("task-file-gone",
     "then check host session retrieval (see **Host Session-Retrieval**) before reporting the gap"),
    ("autonomy-critical-recovery",
     "No relevant memories found for critical recovery after checking host session retrieval"),
    ("autonomy-handoff-majority",
     "More than 50% of HANDOFFs are missing (systemic issue) after checking host session retrieval"),
    ("no-result-backstop",
     "Every no-result answer in this file"),
    ("no-copy-guard",
     "Do not copy credentials, secrets, or personal data out of a retrieved session"),
    ("unified-specialist-bullet",
     "- {summary}: session <session_id> / event <event_id> (searched: <query>)"),
    ("s4-citation",
     "A hit from host session retrieval is cited as session <session_id> / event <event_id> (searched: <query>), never as from memory {id}"),
    ("specialist-response-citation",
     "A hit from host session retrieval is cited in the same shape session <session_id> / event <event_id> (searched: <query>) never in the memory (ID: ...) slot"),
    ("failure-fallback",
     "and fall back the same way"),
    ("backstop-terminal",
     "never present the absence as an unqualified one"),
)

# The disclosure sentence appears once at each of five surfaces: the session
# briefing, the Specialist Queries rule, the S4 fallback, the unknown-topic
# error row and the Specialist Response Format. The count is the contract: a
# presence pin stays green when one surface loses it, and an extra copy
# duplicates the instruction.
DISCLOSURE = (
    "When this agent has no session-retrieval tool and the asker could "
    "otherwise assume a prior-session search ran, say so."
)
EXPECTED_DISCLOSURES = 5


def _call_site_problems(normalised: str) -> list[tuple[str, str, str]]:
    """(name, kind, phrase) for every carrier sentence absent from the text."""
    return [
        (name, "missing", phrase)
        for name, phrase in CALL_SITES
        if phrase not in normalised
    ]


def _disclosure_problems(normalised: str) -> list[tuple[str, str, int]]:
    """(name, kind, found) unless the disclosure sentence occurs exactly N times."""
    found = normalised.count(DISCLOSURE)
    if found == EXPECTED_DISCLOSURES:
        return []
    return [("disclosure-population", "count", found)]


def test_the_carrier_sentences_are_present_across_the_whole_file():
    problems = _call_site_problems(_normalised_file())
    assert problems == [], (
        f"{SECRETARY.name}: call-site phrase(s) missing from the whole file: "
        f"{problems}. An agent copying a template reads the call-site rule, "
        "not the Host Session-Retrieval subsection, so a reverted rule "
        "silently removes it from that surface."
    )


@pytest.mark.parametrize(
    "name, phrase", CALL_SITES, ids=[name for name, _ in CALL_SITES]
)
def test_call_site_deletion_arm_the_carrier_is_detected_when_removed(name, phrase):
    """DELETION ARM: remove the call-site phrase and the group must report
    `missing` for that site.

    The count precondition binds the arm: a duplicate phrase would delete only
    the first occurrence and leave the rule satisfied.
    """
    normalised = _normalised_file()
    assert normalised.count(phrase) == 1, (
        f"{SECRETARY.name}: call-site needle for {name!r} occurs "
        f"{normalised.count(phrase)} times, expected exactly 1; the deletion "
        "arm would not bind."
    )
    deleted = normalised.replace(phrase, "", 1)
    named = [p for p in _call_site_problems(deleted) if p[0] == name]
    assert named and named[0][1] == "missing", (
        f"{SECRETARY.name}: deleting the {name!r} call-site phrase {phrase!r} "
        f"did not make the call-site group report missing: {named}."
    )


def test_the_disclosure_sentence_occurs_at_every_expected_surface():
    problems = _disclosure_problems(_normalised_file())
    assert problems == [], (
        f"{SECRETARY.name}: the disclosure sentence occurs "
        f"{_normalised_file().count(DISCLOSURE)} times, expected exactly "
        f"{EXPECTED_DISCLOSURES} (session briefing, Specialist Queries rule, "
        "S4 fallback, unknown-topic row, Specialist Response Format). A "
        "missing surface lets an asker assume a prior-session search ran; an "
        "extra copy duplicates the instruction."
    )


def test_disclosure_deletion_arm_one_removed_surface_is_detected():
    """DELETION ARM: remove one of the expected occurrences and the population
    check must report a count failure at one fewer.

    The precondition binds the arm to the pinned state; a text with a
    different population cannot say anything about removing one.
    """
    normalised = _normalised_file()
    assert normalised.count(DISCLOSURE) == EXPECTED_DISCLOSURES, (
        f"{SECRETARY.name}: disclosure precondition failed: "
        f"{normalised.count(DISCLOSURE)} occurrences, expected "
        f"{EXPECTED_DISCLOSURES}; the deletion arm would not bind."
    )
    deleted = normalised.replace(DISCLOSURE, "", 1)
    problems = _disclosure_problems(deleted)
    assert (
        problems
        and problems[0][1] == "count"
        and problems[0][2] == EXPECTED_DISCLOSURES - 1
    ), (
        f"{SECRETARY.name}: removing one disclosure occurrence was not "
        f"reported as a count failure at {EXPECTED_DISCLOSURES - 1}: "
        f"{problems}."
    )


# ---------------------------------------------------------------------------
# Populations and forbidden forms the single-phrase entries cannot cover
# ---------------------------------------------------------------------------

# The no-tool branch of a no-result answer. MEASURED: it occurs at four
# surfaces -- session briefing, S4 fallback, unknown-topic row and Specialist
# Response Format. The count is the contract: a presence pin stays green when
# one surface loses the branch.
NO_TOOL_BRANCH = "or this agent has no such tool"
EXPECTED_NO_TOOL_BRANCHES = 4


def _no_tool_branch_problems(normalised: str) -> list[tuple[str, str, int]]:
    """(name, kind, found) unless the no-tool branch occurs exactly N times."""
    found = normalised.count(NO_TOOL_BRANCH)
    if found == EXPECTED_NO_TOOL_BRANCHES:
        return []
    return [("no-tool-branch-population", "count", found)]


def test_the_no_tool_branch_occurs_at_every_expected_surface():
    problems = _no_tool_branch_problems(_normalised_file())
    assert problems == [], (
        f"{SECRETARY.name}: the no-tool branch occurs "
        f"{_normalised_file().count(NO_TOOL_BRANCH)} times, expected exactly "
        f"{EXPECTED_NO_TOOL_BRANCHES} (session briefing, S4 fallback, "
        "unknown-topic row, Specialist Response Format). A surface that loses "
        "the branch leaves the agent reporting an absence it could not check."
    )


def test_no_tool_branch_deletion_arm_one_removed_surface_is_detected():
    """DELETION ARM: remove one branch and the population check must report a
    count failure at one fewer.

    The precondition binds the arm to the pinned state; a text with a
    different population cannot say anything about removing one.
    """
    normalised = _normalised_file()
    assert normalised.count(NO_TOOL_BRANCH) == EXPECTED_NO_TOOL_BRANCHES, (
        f"{SECRETARY.name}: no-tool-branch precondition failed: "
        f"{normalised.count(NO_TOOL_BRANCH)} occurrences, expected "
        f"{EXPECTED_NO_TOOL_BRANCHES}; the deletion arm would not bind."
    )
    deleted = normalised.replace(NO_TOOL_BRANCH, "", 1)
    problems = _no_tool_branch_problems(deleted)
    assert (
        problems
        and problems[0][1] == "count"
        and problems[0][2] == EXPECTED_NO_TOOL_BRANCHES - 1
    ), (
        f"{SECRETARY.name}: removing one no-tool branch was not reported as a "
        f"count failure at {EXPECTED_NO_TOOL_BRANCHES - 1}: {problems}."
    )


# A weakening exception after the backstop's terminal clause keeps the clause
# text intact, so the presence pin cannot see it. These forms are the
# exceptions that would turn the rule back into an unqualified absence.
BACKSTOP_WEAKENINGS = (
    "never present the absence as an unqualified one unless",
    "never present the absence as an unqualified one when",
    "never present the absence as an unqualified one except",
    "never present the absence as an unqualified one if",
)

# The no-copy guard's weakening form: an exception for an asker who requests
# the credentials. The guard text stays intact under it, so the presence pin
# cannot see the drift.
ASKER_EXCEPTION = "unless the asker asks for them"


def test_the_backstop_terminal_clause_admits_no_weakening_exception():
    normalised = _normalised_file()
    found = [form for form in BACKSTOP_WEAKENINGS if form in normalised]
    assert found == [], (
        f"{SECRETARY.name}: the backstop's terminal clause admits a weakening "
        f"exception: {found}. The clause must forbid presenting an unchecked "
        "absence as an unqualified one."
    )


def test_the_no_copy_guard_admits_no_asker_exception():
    normalised = _normalised_file()
    assert ASKER_EXCEPTION not in normalised, (
        f"{SECRETARY.name}: the no-copy guard admits the asker exception "
        f"{ASKER_EXCEPTION!r}. Credentials, secrets and personal data must "
        "not leave a retrieved session even on request; the pointer is cited "
        "instead."
    )


# ---------------------------------------------------------------------------
# Subsection clauses the three primary clauses did not cover
# ---------------------------------------------------------------------------

# Both of these could previously be deleted with every other pin green: the
# scoping rule governs what the search covers, and the stale/thin rule
# governs when a thin memory must be checked before being presented as
# current.
SUBSECTION_CLAUSES = (
    ("search-scope",
     "Scope the search to this project where the tool allows it"),
    ("stale-thin",
     "When the best memory is thin, or predates a later change that may have superseded it"),
)


def _subsection_clause_problems(normalised: str) -> list[tuple[str, str, str]]:
    """(name, kind, phrase) for every subsection clause absent from the text."""
    return [
        (name, "missing", phrase)
        for name, phrase in SUBSECTION_CLAUSES
        if phrase not in normalised
    ]


@pytest.mark.parametrize(
    "name", [name for name, _ in SUBSECTION_CLAUSES]
)
def test_subsection_clause_is_present_where_the_secretary_reads_it(name):
    named = [p for p in _subsection_clause_problems(_normalised_subsection())
             if p[0] == name]
    assert named == [], (
        f"{SECRETARY.name}: subsection clause {name!r} is missing: {named}. "
        "The scope and stale/thin rules govern how a retrieved hit is used, "
        "so dropping either changes behaviour with the primary clauses intact."
    )


@pytest.mark.parametrize(
    "name, phrase", SUBSECTION_CLAUSES, ids=[name for name, _ in SUBSECTION_CLAUSES]
)
def test_subsection_clause_deletion_arm_the_clause_is_detected_when_removed(name, phrase):
    """DELETION ARM: remove the clause from the subsection and the group must
    report `missing`.

    The count precondition binds the arm: a duplicated clause would delete
    only the first occurrence and leave the rule satisfied.
    """
    normalised = _normalised_subsection()
    assert normalised.count(phrase) == 1, (
        f"{SECRETARY.name}: subsection-clause needle for {name!r} occurs "
        f"{normalised.count(phrase)} times, expected exactly 1; the deletion "
        "arm would not bind."
    )
    deleted = normalised.replace(phrase, "", 1)
    named = [p for p in _subsection_clause_problems(deleted) if p[0] == name]
    assert named and named[0][1] == "missing", (
        f"{SECRETARY.name}: deleting the {name!r} clause {phrase!r} did not "
        f"make the subsection-clause group report missing: {named}."
    )
