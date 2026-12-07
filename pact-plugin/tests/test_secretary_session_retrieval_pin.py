"""Structural pins for the secretary's host session-retrieval guidance.

Location: pact-plugin/tests/test_secretary_session_retrieval_pin.py
Summary: pins the `### Host Session-Retrieval (When Available)` subsection to
         Role B of `agents/pact-secretary.md`; pins its three load-bearing
         clauses: check your own tool list before declaring evidence lost; a
         hit is a session/event pointer cited by session/event id, not a
         memory; a failed or unavailable search is reported as a search that
         could not be completed, never as an absence; pins whole operative
         sentences -- the backstop, the stale/thin obligation, the capability
         definition, the read-only instruction, the check-before-lost sentence
         and the disclosure sentence -- so the operative middle cannot change
         while a fragment survives; pins each disclosure and no-tool surface by
         slice with its own end boundary, not only by a total count; pins
         paragraph boundaries so an appended exception sentence cannot weaken
         a rule it leaves textually intact; and forbids contradiction forms
         anywhere in the file, including carrier sites.
Used by: the suite. No module-level sys.path.insert -- path setup is
         conftest-owned; see tests/test_path_setup_pin.py.

WHY STRUCTURAL ARMS AND NOT A RUNTIME TEST. The change is prose in an
LLM-loaded agent body: it adds no executable path, so static structure is the
only observable. A bare token or the heading alone stays green through the
rewordings that matter, so each clause is pinned as its full load-bearing
sentence fragments.

ONLY THE THREE PRIMARY CLAUSES CARRY AN INVERSION ARM. Each of them has a
deletion arm, which removes the clause and expects a `missing` problem, and an
inversion arm, which keeps the clause's positive core and flips its meaning in
place so this pin reports `inverted` -- an inversion is not a deletion with
extra words. The whole-sentence binders, the call-site entries and the surface
populations have deletion arms only: their load-bearing form is a single
sentence, so the check that matters is that it is still there.

CALL SITES READ THE WHOLE FILE. An agent copying a template reads the carrier
sentence, not the subsection, so a pin that sliced only the subsection stayed
green when the session-briefing carrier was reverted to its old wording. Each
CALL_SITES entry is therefore asserted over the whole file and has a deletion
arm. The entries are not all one kind of rule: most repeat the precondition at
a no-result surface, while others pin the citation shape (the two citation
sentences), the failure-branch fallback, the normative backstop that extends
the rule to every no-result answer (including its terminal clause), and the
no-copy guard for credentials and personal data. The unified Specialist
bullet is NOT a CALL_SITES entry: it recurs at two surfaces, so it is pinned
to the Specialist Queries slice as a slice test of its own.

WHOLE SENTENCES, NOT FRAGMENTS. The backstop, the stale/thin obligation, the
capability definition, the read-only instruction, the check-before-lost
sentence and the disclosure sentence are pinned as their full sentences. A
fragment pin lets the operative middle change while the pinned edges survive;
these binders put the middle inside the unit, and each has a deletion arm.
The disclosure recurs at every surface, so its whole-sentence arm carries the
surface-list population as its expected count and deletes every copy.

PER-SURFACE, NOT A TOTAL. A total count stays green when a sentence moves from
one surface to another. The disclosure and no-tool populations are therefore
pinned per surface: each named surface has a unique anchor and its own end
marker (the next numbered step, heading or section), the sentence must occur
once inside that slice, and each surface has a deletion arm. A slice that ran
only to the next surface's anchor would still contain a sentence moved into
any intervening section; the per-surface end marker is what refuses that move.

PARAGRAPH BOUNDARIES. The backstop sentence and its terminal clause must end
their paragraph (the next content is a heading). The no-copy guard must be
followed by the proposal sentence, the proposal sentence by the stale/thin
sentence, and the stale/thin sentence by the addition sentence. The Host
subsection's first and third paragraphs are pinned to their next paragraphs.
An exception sentence appended after any of them reds even when the rule's own
text is intact.

FORBIDDEN CONTRADICTIONS. The clause-level forbidden lists cover the
subsection only, so the whole file is also scanned for contradiction forms
that would cancel the rule at a carrier site; any hit reds.

NORMALISATION. Backticks are stripped; every em dash, en dash and the double
hyphen "--" collapses to a space independently of the whitespace around it;
and whitespace runs collapse. A re-wrap at a dash, a different dash spelling,
or an inline-code change therefore passes while a re-word fails. The dash rule
is load-bearing for the failure clause: its live form is "could not be
completed -- never as an absence of evidence", and the inversion "could not be
completed -- as an absence of evidence" must remain distinguishable after
normalisation. A spaced-only rule left "completed --\n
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
            "so before you tell an asker that evidence is lost",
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
    """Strip backticks, collapse em/en dashes and -- to a space, collapse runs."""
    for dash in ("—", "–", "--"):
        text = text.replace(dash, " ")
    return " ".join(text.replace("`", "").split())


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
    role_b = text.find(ROLE_B)
    heading_index = text.find(HEADING)
    next_h2 = text.find("\n## ", role_b + len(ROLE_B))
    assert next_h2 == -1 or next_h2 >= heading_index, (
        f"{SECRETARY.name}: a '## ' heading sits between Role B and the "
        f"Host Session-Retrieval subsection (offset {next_h2}, before the "
        f"subsection at {heading_index}). The subsection must stay under "
        "Role B, not be moved into a new role section."
    )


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
     "check host session retrieval first (see **Host Session-Retrieval**); if a completed search yields nothing"),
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
     "Report the gap only if neither the journal nor host session retrieval"),
    ("autonomy-critical-recovery",
     "No relevant memories found for critical recovery after checking host session retrieval"),
    ("autonomy-handoff-majority",
     "More than 50% of HANDOFFs are missing (systemic issue) after checking host session retrieval"),
    ("no-result-backstop",
     "Every no-result answer in this file"),
    ("no-copy-guard",
     "Do not copy credentials, secrets, or personal data out of a retrieved session"),
    ("briefing-hit-branch",
     "If the host session search returns a hit, report it under a Session hits: line"),
    ("s4-citation",
     "A hit from host session retrieval is cited as session <session_id> / event <event_id> (searched: <query>), never as from memory {id}"),
    ("specialist-response-citation",
     "A hit from host session retrieval is cited in the same shape session <session_id> / event <event_id> (searched: <query>) never in the memory (ID: ...) slot"),
    ("failure-fallback",
     "and fall back the same way"),
    ("backstop-terminal",
     "never present the absence as an unqualified one"),
)

# The disclosure sentence appears once at each named surface. The total count
# is kept as an extra assertion, but the per-surface slices below are what
# refuse a move: a total count is unchanged when one surface loses the
# sentence and another gains it.
DISCLOSURE = "When this agent has no session-retrieval tool, say so with the answer."

# Surface entries are (name, anchor, end marker), in document order. Each
# anchor and end marker is unique. A slice runs from its anchor to its OWN end
# marker -- the next numbered step, heading or section -- not to the next
# surface's anchor, so a sentence moved into any intervening section leaves
# the slice even while the whole-file total is unchanged.
DISCLOSURE_SURFACES = (
    ("session-briefing",
     "If no memories are found, check host session retrieval first",
     "6. **Self-complete the briefing task**"),
    ("specialist-queries",
     "Before responding with a no-result or thin answer, check your own tool list for a host session-retrieval tool",
     "**Boundaries**"),
    ("s4-fallback",
     "If no patterns found, check host session retrieval for calibration evidence first",
     "### Host Session-Retrieval (When Available)"),
    ("unknown-topic-row",
     "| Specialist query about unknown topic |",
     "# WORKING MEMORY SYNC"),
    ("specialist-response-format",
     "A hit from host session retrieval is cited in the same shape",
     "# AUTONOMY CHARTER"),
)
# The population IS the surface list: a count cannot be bumped without the
# surface that carries it.
EXPECTED_DISCLOSURES = len(DISCLOSURE_SURFACES)

NO_TOOL_SURFACES = (
    ("session-briefing",
     "If no memories are found, check host session retrieval first",
     "6. **Self-complete the briefing task**"),
    ("s4-fallback",
     "If no patterns found, check host session retrieval for calibration evidence first",
     "### Host Session-Retrieval (When Available)"),
    ("unknown-topic-row",
     "| Specialist query about unknown topic |",
     "# WORKING MEMORY SYNC"),
    ("specialist-response-format",
     "{If no results: check host session retrieval first",
     "# AUTONOMY CHARTER"),
)
EXPECTED_NO_TOOL_BRANCHES = len(NO_TOOL_SURFACES)


def _call_site_problems(normalised: str) -> list[tuple[str, str, str]]:
    """(name, kind, phrase) for every carrier sentence absent from the text."""
    return [
        (name, "missing", phrase)
        for name, phrase in CALL_SITES
        if phrase not in normalised
    ]


def _surface_slices(normalised: str, surfaces):
    """(name, start, end, slice) per surface, ending at its own boundary.

    The anchor and the end marker must each be unique, and the end marker must
    follow the anchor. Ending at the surface's own boundary is what refuses a
    move into an intervening section: an anchor-to-next-anchor slice would
    still contain the sentence there.
    """
    slices = []
    for name, anchor, end_marker in surfaces:
        found = normalised.count(anchor)
        assert found == 1, (
            f"surface anchor for {name!r} occurs {found} times, expected "
            "exactly 1; the slice would not bind"
        )
        found_end = normalised.count(end_marker)
        assert found_end == 1, (
            f"end marker for {name!r} occurs {found_end} times, expected "
            "exactly 1; the slice would not bind"
        )
        start = normalised.find(anchor)
        end = normalised.find(end_marker, start)
        assert end != -1, f"lost the end marker {end_marker!r} for {name!r}"
        assert end > start, f"surface {name!r} slice is empty"
        slices.append((name, start, end, normalised[start:end]))
    return slices


def _surface_problems(
        normalised: str, surfaces, sentence: str,
) -> list[tuple[str, str, int]]:
    """(name, kind, found) for every surface whose slice does not hold one."""
    return [
        (name, "count", slice_text.count(sentence))
        for name, _start, _end, slice_text
        in _surface_slices(normalised, surfaces)
        if slice_text.count(sentence) != 1
    ]


def _without_one_in_surface(
        normalised: str, surfaces, sentence: str, name: str,
) -> str:
    """Delete the sentence from one surface's slice, leaving the rest intact."""
    for surface_name, start, end, slice_text in _surface_slices(
            normalised, surfaces):
        if surface_name != name:
            continue
        assert slice_text.count(sentence) == 1, (
            f"surface {name!r} holds {slice_text.count(sentence)} copies of "
            "the sentence; the deletion arm would not bind"
        )
        return (
            normalised[:start]
            + slice_text.replace(sentence, "", 1)
            + normalised[end:]
        )
    raise AssertionError(f"unknown surface {name!r}")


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


# The unified Specialist bullet now occurs at the Specialist Queries surface
# and again in the briefing hit branch, which is its own CALL_SITES entry.
# Pinned per surface so each copy is checked where it is read.
UNIFIED_BULLET = (
    "- {summary}: session <session_id> / event <event_id> (searched: <query>)"
)
SPECIALIST_QUERIES_ANCHOR = (
    "Before responding with a no-result or thin answer, check your own tool "
    "list for a host session-retrieval tool"
)
SPECIALIST_QUERIES_END = "**Boundaries**"


def _bounded_slice(normalised: str, anchor: str, end_marker: str) -> str:
    start = normalised.find(anchor)
    assert start != -1, f"lost the anchor {anchor!r}"
    end = normalised.find(end_marker, start)
    assert end > start, f"lost the end marker {end_marker!r}"
    return normalised[start:end]


def _specialist_queries_slice(normalised: str) -> str:
    return _bounded_slice(
        normalised, SPECIALIST_QUERIES_ANCHOR, SPECIALIST_QUERIES_END)


def test_the_unified_specialist_bullet_is_in_the_specialist_queries_slice():
    found = _specialist_queries_slice(_normalised_file()).count(UNIFIED_BULLET)
    assert found == 1, (
        f"{SECRETARY.name}: the Specialist Queries slice holds {found} "
        "copies of the unified bullet, expected exactly 1. The same bullet "
        "also serves the briefing hit branch, so a whole-file count would "
        "not pin either surface."
    )


def test_unified_specialist_bullet_deletion_arm_each_surface_is_detected():
    """DELETION ARM: remove the bullet from the Specialist Queries slice and
    that slice must report zero copies even though the briefing branch keeps
    the whole-file count at one."""
    normalised = _normalised_file()
    slice_text = _specialist_queries_slice(normalised)
    assert slice_text.count(UNIFIED_BULLET) == 1, (
        f"{SECRETARY.name}: the Specialist Queries slice holds "
        f"{slice_text.count(UNIFIED_BULLET)} copies of the unified bullet; "
        "the deletion arm would not bind."
    )
    start = normalised.find(SPECIALIST_QUERIES_ANCHOR)
    end = normalised.find(SPECIALIST_QUERIES_END, start)
    deleted = (
        normalised[:start]
        + slice_text.replace(UNIFIED_BULLET, "", 1)
        + normalised[end:]
    )
    found = _specialist_queries_slice(deleted).count(UNIFIED_BULLET)
    assert found == 0, (
        f"{SECRETARY.name}: removing the unified bullet from the Specialist "
        f"Queries slice left {found} copies, expected 0."
    )


def test_the_disclosure_sentence_total_matches_the_surface_list():
    found = _normalised_file().count(DISCLOSURE)
    assert found == EXPECTED_DISCLOSURES, (
        f"{SECRETARY.name}: the disclosure sentence occurs {found} times in "
        f"the whole file, expected exactly {EXPECTED_DISCLOSURES}."
    )


def test_the_disclosure_sentence_occurs_on_every_expected_surface():
    problems = _surface_problems(
        _normalised_file(), DISCLOSURE_SURFACES, DISCLOSURE)
    assert problems == [], (
        f"{SECRETARY.name}: disclosure surface(s) not holding exactly one "
        f"copy: {problems}. A total count stays green when the sentence moves "
        "between surfaces, so each surface is pinned in its own slice."
    )


@pytest.mark.parametrize(
    "name", [name for name, _anchor, _end in DISCLOSURE_SURFACES],
    ids=[name for name, _anchor, _end in DISCLOSURE_SURFACES],
)
def test_disclosure_deletion_arm_each_surface_is_detected(name):
    """DELETION ARM: remove the sentence from one surface's slice and that
    surface must report zero copies even though the whole-file total falls."""
    normalised = _normalised_file()
    deleted = _without_one_in_surface(
        normalised, DISCLOSURE_SURFACES, DISCLOSURE, name)
    named = [
        p for p in _surface_problems(
            deleted, DISCLOSURE_SURFACES, DISCLOSURE)
        if p[0] == name
    ]
    assert named and named[0][1] == "count" and named[0][2] == 0, (
        f"{SECRETARY.name}: removing the disclosure sentence from the "
        f"{name!r} surface was not reported as a slice count of 0: {named}."
    )


# ---------------------------------------------------------------------------
# Populations and forbidden forms the single-phrase entries cannot cover
# ---------------------------------------------------------------------------

# The no-tool branch of a no-result answer, pinned per surface for the same
# reason as the disclosure sentence.
NO_TOOL_BRANCH = "or this agent has no such tool"


def test_the_no_tool_branch_total_matches_the_surface_list():
    found = _normalised_file().count(NO_TOOL_BRANCH)
    assert found == EXPECTED_NO_TOOL_BRANCHES, (
        f"{SECRETARY.name}: the no-tool branch occurs {found} times in the "
        f"whole file, expected exactly {EXPECTED_NO_TOOL_BRANCHES}."
    )


def test_the_no_tool_branch_occurs_on_every_expected_surface():
    problems = _surface_problems(
        _normalised_file(), NO_TOOL_SURFACES, NO_TOOL_BRANCH)
    assert problems == [], (
        f"{SECRETARY.name}: no-tool surface(s) not holding exactly one copy: "
        f"{problems}. A surface that loses the branch leaves the agent "
        "reporting an absence it could not check."
    )


@pytest.mark.parametrize(
    "name", [name for name, _anchor, _end in NO_TOOL_SURFACES],
    ids=[name for name, _anchor, _end in NO_TOOL_SURFACES],
)
def test_no_tool_branch_deletion_arm_each_surface_is_detected(name):
    """DELETION ARM: remove the branch from one surface's slice and that
    surface must report zero copies even though the whole-file total falls."""
    normalised = _normalised_file()
    deleted = _without_one_in_surface(
        normalised, NO_TOOL_SURFACES, NO_TOOL_BRANCH, name)
    named = [
        p for p in _surface_problems(
            deleted, NO_TOOL_SURFACES, NO_TOOL_BRANCH)
        if p[0] == name
    ]
    assert named and named[0][1] == "count" and named[0][2] == 0, (
        f"{SECRETARY.name}: removing the no-tool branch from the {name!r} "
        f"surface was not reported as a slice count of 0: {named}."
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


# ---------------------------------------------------------------------------
# Whole operative sentences
# ---------------------------------------------------------------------------

# A fragment pin lets the operative middle change while the pinned edges
# survive. These are the full sentences, normalised; each has a deletion arm.
BACKSTOP_SENTENCE = (
    "Every no-result answer in this file any sentence that reports no memories, "
    "no matches, no patterns, no evidence, a missing HANDOFF, or a memory-only "
    "escalation is a no-result answer under this rule: run this check before "
    "producing it, and when the tool is absent or fails, say so alongside the "
    "answer never present the absence as an unqualified one."
)
STALE_THIN_SENTENCE = (
    "When the best memory is thin, or predates a later change that may have "
    "superseded it, say the coverage is thin and check host session retrieval "
    "before presenting it as current."
)
CAPABILITY_SENTENCE = (
    "A host session-retrieval tool is a host-provided tool whose stated "
    "purpose is structured search over prior sessions or events: some hosts "
    "expose them (for example DSH exposes session_search, "
    "session_event_search, session_event_read and session_event_trace) and "
    "another host may name them differently, so recognise the tool by that "
    "stated purpose, not by a memorised name."
)

CHECK_BEFORE_LOST_SENTENCE = (
    "PACT's memory holds what was saved, not everything a session saw, so "
    "before you tell an asker that evidence is lost no memory matches, no "
    "HANDOFF, no journal line check your own tool list for a host "
    "session-retrieval tool and, when one is there, search this project's "
    "prior sessions for it."
)

BRIEFING_HIT_SENTENCE = (
    "If the host session search returns a hit, report it under a Session "
    "hits: line as - {summary}: session <session_id> / event <event_id> "
    "(searched: <query>) never in the memory (ID: ...) slot."
)
SEARCH_SCOPE_SENTENCE = (
    "Scope the search to this project where the tool allows it, say whether "
    "it covered prior sessions only or also the current one, and say so when "
    "it cannot be scoped."
)

# (name, normalised sentence, expected occurrences). A sentence that recurs at
# several surfaces carries its derived population as the expectation, so the
# deletion arm removes every copy rather than leaving one surface green.
WHOLE_SENTENCES = (
    ("backstop", BACKSTOP_SENTENCE, 1),
    ("stale-thin", STALE_THIN_SENTENCE, 1),
    ("capability-definition", CAPABILITY_SENTENCE, 1),
    ("read-only", "Use those tools read-only.", 1),
    ("check-before-lost", CHECK_BEFORE_LOST_SENTENCE, 1),
    ("briefing-hit-line", BRIEFING_HIT_SENTENCE, 1),
    ("search-scope", SEARCH_SCOPE_SENTENCE, 1),
    ("disclosure", DISCLOSURE, len(DISCLOSURE_SURFACES)),
)


def _whole_sentence_problems(normalised: str) -> list[tuple[str, str, int]]:
    """(name, kind, found) for every whole sentence absent or duplicated."""
    problems = []
    for name, sentence, expected in WHOLE_SENTENCES:
        found = normalised.count(sentence)
        if found < expected:
            problems.append((name, "missing", found))
        elif found > expected:
            problems.append((name, "duplicate", found))
    return problems


def test_the_whole_operative_sentences_are_present():
    problems = _whole_sentence_problems(_normalised_file())
    assert problems == [], (
        f"{SECRETARY.name}: whole operative sentence(s) missing or "
        f"duplicated: {problems}. A fragment pin would stay green while the "
        "operative middle changed; the middle is inside these units."
    )


@pytest.mark.parametrize(
    "name, sentence, expected", WHOLE_SENTENCES,
    ids=[name for name, _, _ in WHOLE_SENTENCES],
)
def test_whole_sentence_deletion_arm_each_sentence_is_detected(
        name, sentence, expected):
    """DELETION ARM: remove every occurrence of the sentence and the group
    must report `missing`.

    The expected count binds the arm. A sentence that recurs at several
    surfaces is deleted everywhere: leaving one copy would keep the presence
    pin green while a surface lost it.
    """
    normalised = _normalised_file()
    assert normalised.count(sentence) == expected, (
        f"{SECRETARY.name}: whole-sentence needle for {name!r} occurs "
        f"{normalised.count(sentence)} times, expected {expected}; the "
        "deletion arm would not bind."
    )
    deleted = normalised.replace(sentence, "")
    named = [p for p in _whole_sentence_problems(deleted) if p[0] == name]
    assert named and named[0][1] == "missing", (
        f"{SECRETARY.name}: deleting the {name!r} sentence {sentence!r} did "
        f"not make the group report missing: {named}."
    )


def test_the_capability_definition_stays_in_the_host_subsection():
    subsection = _normalised_subsection()
    found = subsection.count(CAPABILITY_SENTENCE)
    assert found == 1, (
        f"{SECRETARY.name}: the capability definition occurs {found} times "
        "in the Host subsection, expected exactly 1. It defines the tool the "
        "whole rule turns on, so it must stay inside the subsection."
    )


# ---------------------------------------------------------------------------
# Paragraph boundaries
# ---------------------------------------------------------------------------

# What follows each normative sentence. The backstop and its terminal clause
# must end their paragraph (the next content is the next heading). The
# no-copy guard must be followed by the proposal sentence, the proposal
# sentence by the stale/thin sentence, and the stale/thin sentence by the
# addition sentence. The Host subsection's first and third paragraphs are
# pinned to their next paragraphs. An exception appended as a separate
# sentence reds here even when the rule's own text is intact.
NO_COPY_GUARD_SENTENCE = (
    "Do not copy credentials, secrets, or personal data out of a retrieved "
    "session; cite the pointer and let the reader open the trace."
)
TRACE_PROPOSAL_SENTENCE = (
    "Do not present a proposal or discussion from the trace as a decision."
)
HOST_FIRST_PARAGRAPH_END = (
    "Do not count your own file reads, grep, or pact-memory's own search as "
    "that capability they are the fallback below, not the tool."
)
HOST_THIRD_PARAGRAPH_END = (
    "Do not imply a search you could not run, and do not report a capability "
    "this agent does not have."
)

PARAGRAPH_BOUNDARIES = (
    ("briefing-disclosure", DISCLOSURE,
     "If the host session search returns a hit"),
    ("host-first-paragraph", HOST_FIRST_PARAGRAPH_END,
     "Use those tools read-only."),
    ("no-copy-guard", NO_COPY_GUARD_SENTENCE, TRACE_PROPOSAL_SENTENCE),
    ("trace-proposal", TRACE_PROPOSAL_SENTENCE, "When the best memory is thin"),
    ("stale-thin", STALE_THIN_SENTENCE, "This is an addition, not a replacement"),
    ("host-third-paragraph", HOST_THIRD_PARAGRAPH_END,
     "Every no-result answer in this file"),
    ("backstop", BACKSTOP_SENTENCE, NEXT_H1),
)


def _boundary_problems(normalised: str) -> list[tuple[str, str, str]]:
    """(name, kind, following text) for every sentence followed by anything
    other than its pinned boundary."""
    problems = []
    for name, sentence, expected_next in PARAGRAPH_BOUNDARIES:
        index = normalised.find(sentence)
        if index == -1:
            problems.append((name, "missing", sentence))
            continue
        following = normalised[index + len(sentence):].lstrip()
        if not following.startswith(expected_next):
            problems.append((name, "boundary", following[:60]))
    return problems


@pytest.mark.parametrize(
    "name", [name for name, _, _ in PARAGRAPH_BOUNDARIES],
    ids=[name for name, _, _ in PARAGRAPH_BOUNDARIES],
)
def test_the_normative_sentence_is_followed_only_by_its_pinned_boundary(name):
    named = [p for p in _boundary_problems(_normalised_file()) if p[0] == name]
    assert named == [], (
        f"{SECRETARY.name}: {name!r} is followed by content that is not its "
        f"pinned boundary: {named}. An appended exception sentence weakens "
        "the rule even when the rule's own text is intact."
    )


# ---------------------------------------------------------------------------
# Contradiction forms: the clause lists cover the subsection, this covers all
# ---------------------------------------------------------------------------

# Forms that cancel the rule. The clause-level forbidden lists only see the
# subsection slice, so a contradiction inserted at a carrier site would
# otherwise stay green.
FORBIDDEN_CALL_SITE_FORMS = (
    "do not check your own tool list",
    "never check your own tool list",
    "do not search this project's prior sessions",
    "never search this project's prior sessions",
    "skip the check",
    "prior session search is optional",
    "do not bother",
    "do not search prior sessions",
)


def _forbidden_call_site_problems(
        normalised: str,
) -> list[tuple[str, str, str]]:
    """(name, kind, form) for every contradiction form present in the text."""
    lowered = normalised.lower()
    return [
        ("forbidden-call-site", "present", form)
        for form in FORBIDDEN_CALL_SITE_FORMS
        if form in lowered
    ]


def test_no_contradiction_form_appears_anywhere_in_the_file():
    problems = _forbidden_call_site_problems(_normalised_file())
    assert problems == [], (
        f"{SECRETARY.name}: contradiction form(s) present in the whole file: "
        f"{problems}. A carrier site that tells the agent not to run the "
        "check cancels the rule even while every presence pin stays green."
    )
