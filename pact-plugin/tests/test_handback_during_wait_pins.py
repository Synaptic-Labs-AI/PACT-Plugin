"""
Pins for a report the platform makes a teammate deliver while it waits.

A run can end with such a report while the task is still in progress. The
teammate must label it a wait report, and the lead must not read it as a
completion, a failure or a stall.

Each pin compares a whole passage, never a phrase, so a clause that is
deleted, inverted or contradicted inside the passage turns that pin red. A
change of wording needs the same change here. Only line wrapping is ignored.
"""

import re
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL_PATH = PLUGIN_ROOT / "skills" / "pact-agent-teams" / "SKILL.md"
ORCHESTRATOR_PATH = PLUGIN_ROOT / "agents" / "pact-orchestrator.md"
STALL_PATHS = [
    PLUGIN_ROOT / "protocols" / "pact-agent-stall.md",
    PLUGIN_ROOT / "protocols" / "pact-protocols.md",
]

TEAMMATE_RULE = """
If the platform makes you deliver a report, for example with `SubagentHandback`,
while you hold an `intentional_wait` or are waiting for a message, deliver a wait
report, not a final report. The one exception is in the last paragraph of this
section: you own no open task and wait only for your own background job. Deliver a
wait report also when you could not SET `intentional_wait`, for example because you
lack the Task tools:

- Start it with `WAIT REPORT, not a final report.`
- Next, repeat in full any blocker, HALT or ALERT that you have not sent with
  `SendMessage`.
- Name the task id, the wait `reason` and who resolves it. If you could not SET the
  wait, say so.
- Say what is already stored in the task and what is unfinished or not started.
- Do not present the task as completed or failed. Leave its status and the
  `intentional_wait` as they are.

Deliver this report even though [§Idle Discipline](#idle-discipline) says to emit
nothing and the wait rules above say not to narrate a wait. Your run may end with
it. The team-lead's next `SendMessage` resumes you: follow
[§On Wake: Disk-First Re-Read](#on-wake-disk-first-re-read-seam-agnostic) then.

If you are made to report when you own no open task and are not waiting, or wait only
for your own background job, do not deliver a wait report. First, repeat in full any
blocker, HALT or ALERT that you have not sent with `SendMessage`. Then say in one line
that you have no open task and no new result, and name each background job of yours
that still runs.
"""

HANDOFF_EXCEPTION = """
End every response with a structured HANDOFF, except a wait report and the one-line
report of a teammate with no open task
([§Hand-back during a wait](#hand-back-during-a-wait) defines both). This is mandatory.
This HANDOFF must ALSO be stored in task metadata (see On Completion Step 1 above).
The `validate_handoff` hook checks the prose version only for a PACT agent that is
not a teammate; the metadata version enables chain-read by downstream agents.

These are PROSE labels.
"""

LEAD_RULE = """
- **A hand-back during a wait is not a result.** A teammate's run can end with a
report while its task is still `in_progress`. Before you act on such a report,
read the task file. If the report says that the teammate could not SET its wait,
write that `intentional_wait` to the task yourself first, and clear it when you
resolve the wait. If the task carries an
`intentional_wait`, stale or not, treat the report as a wait notice, even when it says that work is unfinished or not started: it shows
neither completion nor failure. Do not re-dispatch, respawn, reject, complete the
task or run `/PACT:imPACT` because of it. If you can resolve the wait, do so,
stale or not, as you would for an idle teammate; the resolving message, sent to it by
name, resumes it. If you cannot and the wait is stale, ask once whether the teammate
still waits. A reply or a new wait report is an answer: do not ask again about that
wait. Go on to stall diagnosis only when neither comes. One exception: handle a blocker, a HALT or an ALERT in the report
as if it had come by `SendMessage`.
"""

LEAD_HANDOFF_CHECK = """
The `validate_handoff` hook refuses a stop whose closing prose is missing the
HANDOFF elements only for a PACT specialist that is not a teammate, such as one
spawned without a name or by another agent. It does not check a teammate's closing
prose: read a teammate's HANDOFF from its notify and `metadata.handoff`. If an
agent's work ends without a proper HANDOFF, extract available context from its
response and update the task. Never do this with a report handed back during a
wait: handle that report as
[Intentional Waiting](#intentional-waiting-orchestrator-responsibilities) says.
On receipt, **wait for teammate's wake-signal `SendMessage`**
"""

STALL_INDICATORS = """
- TeammateIdle event received but no completion message or blocker was sent via `SendMessage`
- Task status in `TaskList` shows `in_progress` but no `SendMessage` activity from the teammate
- Teammate process terminated without sending a completion message or blocker via
`SendMessage`, and its task carries no `intentional_wait`, stale or not
"""

STALL_EXCEPTION = """
yet), or the task carries an `intentional_wait`, stale or not: those idles are
delivery-ordering artifacts, not stalls. Discriminate by direction in
[pact-completion-authority.md](pact-completion-authority.md#crossed-wake-idles-discriminate-by-timestamp-direction)
— a predating tick takes no action, a postdating tick gets the
one-redundant-confirm rule — and escalate to stall diagnosis only on
task-file-mtime plus sustained-silence evidence.
A run that ended with a report is not a stall either when its task carries an
`intentional_wait`, stale or not: the teammate is waiting, and your next
`SendMessage` resumes it. If you can resolve the wait, do so, stale or not. If you
cannot and the wait is stale, ask once whether the teammate still waits. A reply or a
new wait report is an answer: do not ask again about that wait. Go on to stall
diagnosis only when neither comes.
"""

SILENT_WAKE = """
A wake that resolves nothing (a crossed or redundant message, a peer ping) gets no
reply — return to idle silently per §Idle Discipline and §Counter-Confirm Suppression.
One exception: when the team-lead asks whether you still wait, answer with
`SendMessage` and re-SET the wait with a fresh `since` and `covers_since` unchanged.
If the wake ASSERTS a resolution
"""


def _flat(text):
    return re.sub(r"\s+", " ", text).strip()


def _between(path, start, end):
    """The text after the only line equal to `start`, up to the next line that
    starts with `end`."""
    lines = path.read_text(encoding="utf-8").splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip() == start]
    assert len(starts) == 1, f"{path.name}: {start!r} found {len(starts)} times"
    body = lines[starts[0] + 1:]
    stops = [i for i, line in enumerate(body) if line.startswith(end)]
    assert stops, f"{path.name}: no {end!r} after {start!r}"
    return "\n".join(body[:stops[0]])


def test_teammate_hands_back_a_wait_report():
    waiting = _between(SKILL_PATH, "## Intentional Waiting", "## ")
    assert "\n### Hand-back during a wait\n" in waiting
    rule = _between(SKILL_PATH, "### Hand-back during a wait", "### ")
    assert _flat(rule) == _flat(TEAMMATE_RULE)


def test_teammate_answers_the_question_whether_it_still_waits():
    on_wake = _between(SKILL_PATH, "### On Wake: Disk-First Re-Read (Seam-Agnostic)", "### ")
    assert _flat(SILENT_WAKE) in _flat(on_wake)


def test_wait_report_is_exempt_from_the_handoff_ending():
    handoff = _between(SKILL_PATH, "### HANDOFF Format", "## ")
    assert _flat(handoff).startswith(_flat(HANDOFF_EXCEPTION))


def test_lead_never_makes_a_handoff_from_a_wait_report():
    section = _flat(_between(ORCHESTRATOR_PATH, "#### Expected Agent HANDOFF Format", "####"))
    assert "for the full schema. " + _flat(LEAD_HANDOFF_CHECK) in section


def test_lead_does_not_act_on_a_handback_during_a_wait():
    duties = _between(
        ORCHESTRATOR_PATH,
        "### Intentional Waiting (orchestrator responsibilities)", "---")
    bullets = [line for line in duties.splitlines()
               if line.startswith("- **A hand-back during a wait")]
    assert [_flat(b) for b in bullets] == [_flat(LEAD_RULE)]


@pytest.mark.parametrize("path", STALL_PATHS, ids=lambda p: p.name)
def test_a_waiting_teammate_is_not_a_stall(path):
    indicators = _between(
        path, "**Stalled indicators** (Agent Teams model):", "Detection is")
    assert _flat(indicators) == _flat(STALL_INDICATORS)
    detection = _between(
        path, "**Stalled indicators** (Agent Teams model):",
        "**Relationship to agent state model**")
    assert _flat(detection).endswith(_flat(STALL_EXCEPTION))
