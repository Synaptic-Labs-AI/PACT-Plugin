"""Structural pins for the secretary's host session-retrieval guidance.

Location: pact-plugin/tests/test_secretary_session_retrieval_pin.py
Summary: pins the `### Host Session-Retrieval (When Available)` subsection to
         Role B of `agents/pact-secretary.md`, and pins its three load-bearing
         clauses: check your own tool list before declaring evidence lost; a
         hit is a session/event pointer cited by session/event id, not a
         memory; and a failed or unavailable search is reported as a search
         that could not be completed, never as an absence, with a plain
         no-tool statement and a fallback.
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

NORMALISATION. Backticks are stripped, a spaced em dash collapses to a space,
and whitespace runs collapse, so a re-wrap or an inline-code change passes
while a re-word fails. The em-dash rule is load-bearing for the failure
clause: its live form is "could not be completed -- never as an absence of
evidence", and the inversion "could not be completed -- as an absence of
evidence" must remain distinguishable after normalisation.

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
    """Strip backticks, collapse a spaced em dash to a space, collapse runs."""
    return " ".join(text.replace("`", "").replace(" — ", " ").split())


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