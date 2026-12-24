"""Structural pins for the cold reviewer lane in commands/peer-review.md.

The cold lane is a prose-only feature: an anonymous `general-purpose`
subagent dispatched with an information diet instead of a narrative. Its
independence lives in WHAT the dispatch text says, so the pins are token
and phrase pins bound to the clause or paragraph that must carry them,
never file-wide; some pins span a whole sentence, where the rule is the
whole sentence or needs its closing words (an exemption list that must
name nothing more, say). Each
region ends at the next region of its kind, so a token living in a sibling
clause cannot satisfy an arm, and a rewording that keeps the load-bearing
phrases survives.

COVERED, and this list is the scope:
- the section anchor, its closing rule, and the warm-dispatch paragraph
  that follows it ('for each warm reviewer');
- the cold prompt: exactly one fenced block sent verbatim, its ordered
  clause labels, no backticks inside it, and every placeholder it uses
  defined in the placeholder list (and every defined placeholder used);
  the {base} and {head} definitions (one base for every round);
  the bar on adding to the prompt, with the re-check by resume only;
- each prompt clause's content, bound to its own label line: ARTIFACT's
  diff instruction and its bar on PR and commit-message surfaces; AVOID's
  named paths and stores; CHANNELS' messaging, task-tool and pact-memory
  prohibitions and its HALT instruction; DISREGARD's arrival surfaces,
  its operative verb, the advisory carve-out, the safety-rules exception
  and its precedence rule; READ-ONLY's worktree bar, cache exception,
  scratch-copy route, quoted-heredoc rule and guarded-command bar;
  OPERATIONAL FACTS' placeholder and use instruction, and the
  placeholder's own definition; QUESTION's phrase and replica clause;
  REPORT's diff-derived opening, severity enum, nothing-found lines,
  merge-block sentence, open questions, coverage boundary and blocker
  report;
- the spawn sentence: one inline Agent(subagent_type="general-purpose",
  description="Cold diff-only review", ...) reference carrying no name=,
  no team_name= and no role prelude,
  plus the prose that requires that shape (NO name=/team_name=/prelude,
  with every review, same parallel block, no teammate conversion, no
  tasks);
- the lifecycle: the per-round ordering lead-in, the ten step labels in
  order, a once guard that holds each listed rule's operative phrase to a
  single occurrence in its home (the lane, or step 5) and in the whole
  file (a paraphrased second copy evades it), and an absence check keeping the dropped machinery's terms out of
  the lane; each step's operative clauses, bound to its own step
  paragraph; the resume paragraph; the quoted re-check message; and the
  division of labour;
- the review-scratch lifecycle (`TestReviewScratchLifecycle`): the Dispatch
  paragraph's begin-before-spawn call, the begin failure contract, the
  whole-round end state and its paired end, and the warm **Review scratch.**
  paragraph (lane slug and reserved-name fallback, the Task B lane/lane_tmp
  handoff, the per-lane TMPDIR rule, the reviewer's write location, the lane
  registry and retained-round clearing rule, and the mid-round begin-failure
  routing); `TestReviewScratchCrossFile` binds the same root/session expression
  and the same `{plugin_root}` invocation across all four command files;
- the copy-paste guard: no warm dispatch-machinery token occurs in the
  section, with task-tool names allowed only inside CHANNELS;
- satellites: the always-included bullet, the example-tree [Subagent]
  label, the Reuse-table cold row, the warm-only completion check, and the
  clause-satisfaction paragraph after REVIEWER-MEMORY-CHANNEL;
- outside the section, in both files: each warm-scoping or cold-line
  phrase (overview steps 4-9, reviewer counts, journal cold line, dispatch
  template, warm spawn line, synthesis rows, the merge gate's cold
  conditions, persona waits, resume route, HALT and blocker exceptions),
  each asserted to occur once;
- the persona: the exception at the Agent-Teams checkpoint and in the
  dispatch-mandatory block, the cold row of its Reuse table, the HANDOFF
  exception and its reviewer-list bullet, each bound to its own region;
- three class guards (see TestClassGuards for what each cannot catch):
  every prompt placeholder in the section defined (the session `{plugin_root}`
  placeholder excepted: it is filled from the SessionStart "Plugin root:" line,
  as the journal blocks in the same files do) and no angle-bracket slots;
  each validity list naming every element its contract requires; and a
  census of reviewer paragraphs naming warm machinery, each qualified or
  inventoried against the sentence that scopes it.

ENUMERATION NOTE for the copy-paste guard: the warm template hands no
path literals — plan and contract paths are runtime-filled into Task B
descriptions. The enumerated set is the warm machinery's actual spawn and
task tokens, read off peer-review.md as written, plus warm-only words a
paraphrased warm brief would still carry. The cold section's own
legitimate avoid-list paths sit inside AVOID, which is why they are
pinned PRESENT there.

WHAT THIS DOES NOT CATCH: obedience, and paraphrase. Whether a dispatched
cold reviewer actually refrains from reading the avoid-list paths, reports
the required shape, or arrives without contaminated context is runtime
behavior no fixture observes — the first live peer-review dispatch under
this prose is the probe. A warm brief rewritten in words that avoid every
enumerated token passes the guard. The evasion ceiling is prose reworded into
uselessness while every pinned phrase survives. A second, distinct cost is
maintenance: the rows are exact substrings, so a punctuation-only edit inside a
pinned span (a semicolon replaced by a period, say) reds a row even though the
meaning is unchanged, and the row must be updated with the prose.
"""
import ast
import re
from pathlib import Path

import pytest

import review_scratch  # pyright: ignore[reportMissingImports]  # conftest adds scripts/ to sys.path

# The prose states the round-start budget; derived, so a changed constant reds the pins.
BUDGET = f"{review_scratch.SWEEP_BUDGET_SECONDS:g} s"
# And how long an aside must stay unchanged before begin takes it back ("1 hour").
_LEFTOVER_HOURS = review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600
LEFTOVER_AGE = f"{_LEFTOVER_HOURS:g} hour" + ("" if _LEFTOVER_HOURS == 1 else "s")

PLUGIN_ROOT = Path(__file__).parent.parent
PEER_REVIEW = PLUGIN_ROOT / "commands" / "peer-review.md"
PERSONA = PLUGIN_ROOT / "agents" / "pact-orchestrator.md"

SECTION_HEADING = "### Cold Reviewer Lane"
# The warm dispatch paragraph that follows the section. Its scoping word
# "warm" keeps the per-reviewer Teachback-Gated Dispatch steps off the
# cold lane, so it is both the section's end anchor and a pinned clause.
DISPATCH_REVIEWERS_LEAD = "**Dispatch reviewers**"
WARM_SCOPING = "for each warm reviewer"
PROMPT_FENCE_OPEN = "```text\n"
PROMPT_FENCE_CLOSE = "\n```"
# A prompt clause's label line. Every clause uses this one syntax, so the
# next match is the next clause whatever its name.
CLAUSE_LABEL_LINE = re.compile(r"^- \*\*(?P<label>[A-Z][^*\n]*)\*\*:", re.MULTILINE)
PROMPT_LABELS = (
    "ARTIFACT",
    "AVOID by path",
    "CHANNELS",
    "DISREGARD",
    "READ-ONLY",
    "OPERATIONAL FACTS",
    "QUESTION",
    "REPORT",
)
PLACEHOLDER = re.compile(r"\{[a-z_]+\}")
# `name=` as a parameter of its own: `team_name=` must not match it.
NAME_PARAM = re.compile(r"(?<![\w])name=")
# The persona names the exception at two sites whose lead-ins differ, so
# each site is bound by its own REGION: an occurrence of the fragment
# elsewhere in the persona (a reviewer-list bullet, the HANDOFF sentence)
# must not stand in for a dropped site.
PERSONA_EXCEPTION = "the peer-review cold reviewer"
PERSONA_NOT_SPECIALIST = "not a specialist dispatch"
PERSONA_CHECKPOINT_MARKER = (
    "Reaching for `Agent(subagent_type=...)` without `team_name`"
)
PERSONA_NEVER_MARKER = "for specialist agents"


def _strip_ticks(s: str) -> str:
    """Drop backticks so a vocabulary pin matches ticked and unticked forms."""
    return s.replace("`", "")


def _region(text: str, marker: str, what: str) -> str:
    """The paragraph containing `marker`, from its start to the next blank line.

    A blockquote block spans its `>` continuation lines, which are not blank,
    so a blockquote is one region.
    """
    hit = text.find(marker)
    assert hit != -1, f"{what} lost its {marker!r} marker"
    assert text.find(marker, hit + 1) == -1, (
        f"{what}: the {marker!r} marker now occurs more than once, so the "
        f"region it anchors is ambiguous"
    )
    start = text.rfind("\n\n", 0, hit)
    start = 0 if start == -1 else start + 2
    end = text.find("\n\n", hit)
    return text[start:end if end != -1 else None]


def _folded(text: str) -> str:
    """TEXT with whitespace collapsed and case folded, so an absence pin also
    catches a capitalized or line-wrapped copy of its phrase."""
    return " ".join(text.split()).casefold()


def _peer_review_text() -> str:
    return PEER_REVIEW.read_text(encoding="utf-8")


def _persona_text() -> str:
    return PERSONA.read_text(encoding="utf-8")


def _cold_section() -> str:
    """The Cold Reviewer Lane section alone: heading to the closing rule.

    The end is anchored on the warm dispatch paragraph that follows the
    section, and the closing rule must sit directly before it: if the rule
    is deleted or moved, the failure names the boundary instead of letting
    the section swallow the warm machinery and fail on its tokens.
    """
    text = _peer_review_text()
    start = text.find(SECTION_HEADING)
    assert start != -1, f"peer-review.md lost the {SECTION_HEADING!r} section"
    follower = text.find(DISPATCH_REVIEWERS_LEAD, start)
    assert follower != -1, (
        f"the cold lane section is no longer followed by the "
        f"{DISPATCH_REVIEWERS_LEAD!r} paragraph — the section boundary moved"
    )
    body = text[start:follower].rstrip()
    assert body.endswith("\n---"), (
        "the cold lane section no longer closes with a '---' rule directly "
        "before the warm dispatch paragraph — the section boundary moved"
    )
    return body[: -len("\n---")]


def _split_section() -> tuple[str, str, str]:
    """(text before the prompt fence, the fenced prompt, text after it)."""
    section = _cold_section()
    assert section.count(PROMPT_FENCE_OPEN) == 1, (
        f"expected exactly 1 {PROMPT_FENCE_OPEN.strip()!r} prompt fence in the "
        f"cold lane section, found {section.count(PROMPT_FENCE_OPEN)}"
    )
    open_at = section.find(PROMPT_FENCE_OPEN)
    body_at = open_at + len(PROMPT_FENCE_OPEN)
    close_at = section.find(PROMPT_FENCE_CLOSE, body_at - 1)
    assert close_at != -1, "the cold prompt fence is never closed"
    return section[:open_at], section[body_at:close_at + 1], section[close_at + len(PROMPT_FENCE_CLOSE):]


def _prompt() -> str:
    return _split_section()[1]


def _lead_prose() -> str:
    """The section's lead-facing prose: everything outside the prompt fence."""
    before, _, after = _split_section()
    return before + "\n\n" + after


def _clause(label: str) -> str:
    """One prompt clause: its label line up to the next label line.

    The end is the NEXT label line of any name, never a hardcoded
    neighbour, so inserting or reordering clauses cannot make one clause
    absorb another and let a sibling's tokens satisfy its arms.
    """
    prompt = _prompt()
    starts = [m for m in CLAUSE_LABEL_LINE.finditer(prompt) if m.group("label") == label]
    assert len(starts) == 1, (
        f"expected exactly 1 {label!r} clause line in the cold prompt, "
        f"found {len(starts)}"
    )
    nxt = CLAUSE_LABEL_LINE.search(prompt, starts[0].end())
    return prompt[starts[0].start():nxt.start() if nxt else None]


def _paragraph(marker: str) -> str:
    """The lead-facing paragraph of the section that contains `marker`."""
    return _region(_lead_prose(), marker, "the cold lane's lead-facing prose")


DISPATCH_SUBSTEPS = (
    "Dispatch: `begin` killed or in the background",
    "Dispatch: `begin` created its round",
    "Dispatch: running the sweep",
    "Dispatch: `begin` refused",
    "Dispatch: root moved",
    "Dispatch: root in use",
    "Dispatch: aside still there",
    "Dispatch: exit 3",
    "Dispatch: re-run limits",
    "Dispatch: round end",
)
REVIEW_SCRATCH_SUBSTEPS = (
    "Review scratch: refusals",
    "Review scratch: root moved",
    "Review scratch: aside still there",
    "Review scratch: round recreated",
    "Review scratch: lane paths",
)
BLOCK_LABEL_LINE = re.compile(r"^\*\*([^*\n]+)\.\*\* ", re.MULTILINE)


def _labelled_block(text: str, first: str, substeps: tuple[str, ...], end_marker: str, what: str) -> str:
    """A step and its labelled sub-step paragraphs: from the step's label to
    `end_marker`. The labels found must be exactly the step and its sub-steps,
    in order, so a lost, renamed or reordered sub-step fails here rather than
    letting a token search run over a narrowed block."""
    start = text.find(f"**{first}.** ")
    assert start != -1, f"{what} lost its **{first}.** label"
    assert text.find(f"**{first}.** ", start + 1) == -1, f"{what}: the **{first}.** label occurs twice"
    end = text.find(end_marker, start)
    assert end != -1, f"{what} is no longer followed by {end_marker!r}"
    block = text[start:end]
    labels = tuple(BLOCK_LABEL_LINE.findall(block))
    assert labels == (first, *substeps), f"{what}: expected labels {(first, *substeps)!r}, found {labels!r}"
    return block


def _dispatch_block() -> str:
    """The cold lane's **Dispatch.** step with its sub-step paragraphs."""
    return _labelled_block(
        _lead_prose(), "Dispatch", DISPATCH_SUBSTEPS, "Send the cold prompt below verbatim",
        "the cold lane's Dispatch step",
    )


def _review_scratch_block() -> str:
    """The warm **Review scratch.** step with its sub-step paragraphs."""
    return _labelled_block(
        _peer_review_text(), "Review scratch", REVIEW_SCRATCH_SUBSTEPS, "<!-- ANCHOR-STABLE: REVIEWER-FRESHNESS -->",
        "the warm Review scratch step",
    )


def _substep(block: str, label: str) -> str:
    """One labelled paragraph of a block, up to the next label line."""
    start = block.find(f"**{label}.** ")
    assert start != -1, f"the block lost its **{label}.** paragraph"
    nxt = BLOCK_LABEL_LINE.search(block, start + 1)
    return block[start:nxt.start() if nxt else None]


def _placeholder_list() -> str:
    """The placeholder definitions: the bullet list just before the fence."""
    before = _split_section()[0]
    start = before.find("Change only the placeholders")
    assert start != -1, (
        "the cold lane lost its 'Change only the placeholders' list — the "
        "prompt's placeholders are then undefined for the lead"
    )
    return before[start:]


def _spawn_reference() -> str:
    """The single inline Agent(...) call reference in the lead-facing prose.

    Exactly one is required: the spawn shape is the lane's defining
    constraint, so a second Agent( form is drift even if the first is
    correct.
    """
    refs = re.findall(r"Agent\(([^)]*)\)", _lead_prose())
    assert len(refs) == 1, (
        f"expected exactly 1 inline Agent(...) reference in the cold lane "
        f"section, found {len(refs)}: {refs!r}"
    )
    return refs[0]


def _standard_combination_block() -> str:
    """The always-included reviewer list, before the conditional list."""
    text = _peer_review_text()
    start = text.find("Standard reviewer combination (always included):")
    assert start != -1, "peer-review.md lost the standard reviewer combination list"
    end = text.find("Conditional reviewers", start)
    assert end != -1, "the standard list no longer precedes the conditional list"
    return text[start:end]


def _table_row(text: str, first_cell: str, what: str) -> str:
    """The one markdown table row whose first cell begins with `first_cell`."""
    rows = [ln for ln in text.splitlines() if ln.startswith(f"| {first_cell}")]
    assert len(rows) == 1, (
        f"{what}: expected exactly 1 table row starting {first_cell!r}, "
        f"found {len(rows)}"
    )
    return rows[0]


# The lane's lifecycle steps, in order: bold lead-ins "**Label.**".
STEP_LABEL_LINE = re.compile(r"^\*\*([A-Z][^*\n]*)\.\*\* ", re.MULTILINE)
LIFECYCLE_STEPS = (
    "Dispatch",
    *DISPATCH_SUBSTEPS,
    "Spawn result",
    "While it runs",
    "Return",
    "Validity",
    "No report or an invalid one",
    "Synthesis",
    "Remediation",
    "Re-check",
    "Failed cycle",
)
# Once guard: each lifecycle rule's operative phrase occurs exactly once in
# peer-review.md. Cross-references use the bold step label instead.
ONCE_RULES = (
    ("record the subagent's agentId", "the agentId record at spawn"),
    ("HALT` by its recorded agentId", "the HALT route"),
    ("the HALT lands at its next tool call", "the HALT timing"),
    ("Append every report verbatim to the record", "the verbatim record"),
    ("every other file of your own that would carry a finding or a disposition", "the hold's file-set extension"),
    ("is a blocker report when", "the blocker-report trigger"),
    ("is never valid", "the HALT and blocker invalidity rule"),
    ("A first-round cold report is valid only with", "the first-round validity list"),
    ("A re-check report is valid only with", "the re-check validity list"),
    ("run one fresh cold dispatch", "the no-report rule"),
    ("Each round gets that one fresh dispatch at most", "the per-round dispatch bound"),
    ("The status row carries no severity", "the did-not-run row's routing"),
    ("Send it no message other than a HALT, the re-check message, or the rebuild message", "the lead's message bar"),
    ("whichever report raised it", "the re-check list's scope"),
    ("ends in exactly one disposition", "the disposition rule"),
    ("verified invalid, when you find", "the verified-invalid disposition"),
    ("declined, when the user declines it at Step C", "the declined disposition"),
    ('answers "No" at Step A', "the Step A decline"),
    ("declines it at the merge-readiness question below", "the at-gate decline"),
    ("Record every disposition, resolved included", "the disposition record rule"),
    ("a finding has no disposition until that line exists", "the line-is-the-disposition rule"),
    ("List each verified-invalid blocking cold finding", "the user-visible invalidation"),
    ("ask one `AskUserQuestion` per finding", "the per-finding merge-readiness question"),
    ('"Run one more verify-only re-review round", described as', "the question's re-review option"),
    ("with every placeholder value it was dispatched with", "the full placeholder record at spawn"),
    ("in the changed code at `{head}`", "the evidence location for verified invalid"),
    ("resume its subagent once in the same round", "the one same-round re-check after the round's first-round review"),
    ("In each verify-only re-review, dispatch the cold prompt as a first-round review", "the re-review's unconditional first-round dispatch"),
    ("taken from the most recent line that changed that placeholder", "the per-placeholder use of corrected values in the re-review's first-round dispatch"),
    ("was written by the run itself", "the run-made change rule in the run receipt"),
    ("Decide each reproduced path on its own", "the per-path decision in the run receipt"),
    ("A same-round re-check resume that returns no report", "the re-check resume's exclusion from the no-report rule"),
    ("For any test result you report, with or without a status change", "the general per-test comparison with a merge-base clone"),
    ("or another reason, stated", "the REPORT reason set"),
    ("for any reason, or none, other than", "the blocker trigger's reason test"),
    ("routes it to a tracked GitHub issue there", "the tracked-issue decline"),
    ("The re-check message is the paragraph below", "the re-check message"),
    ("Use it in every round", "the fixed base"),
    ("still triages it", "the retry blocker's triage"),
    ("Cold findings count under the **Failed cycle** test", "the cold failed-cycle rule"),
    ("in the same parallel block as the warm reviewers", "the same-block spawn rule"),
    ("placeholder values `/PACT:imPACT` corrects", "the imPACT-correction record"),
    ("greedy-fix exclusion summary excludes it", "the greedy-fix decline"),
    ("as a status row with no severity, which step 4 does not route", "the verified-invalid status row"),
    ("However many findings choose it, run one such round", "the one-round bound on re-review answers"),
    ("filling each slot in angle brackets from that finding in the record", "the question's slot-filling rule"),
    ("the valid first-round report is the round's end state instead", "the same-round re-check fallback"),
    ("Choosing the second option starts that verify-only re-review round", "the re-review option's effect"),
    ("Never use the cold reviewer as a fixer and never reassign it", "the never-a-fixer rule"),
)
# Phrases a frozen literal legitimately repeats: the per-finding question's
# text names the re-review option, and the option label names it again, so
# the phrase occurs exactly twice in the lane and the file. A third copy (a
# restated rule) still fails.
EXACT_COUNT_RULES = (
    ("run one more verify-only re-review round", 2, "the re-review option, in the question text and the option label"),
)
# Once phrases whose home is step 5 (merge readiness), outside the lane: each
# occurs exactly once in step 5's own item and never in the lane.
STEP5_ONCE_RULES = (
    ("lacks a disposition", "the merge gate on undisposed blocking findings"),
    ("Name each verified-invalid blocking cold finding", "the merge statement's invalidation list"),
)

# Class guard (a): an angle-bracket slot is a placeholder the list does not define.
ANGLE_SLOT = re.compile(r"<[a-z]+(?:-[a-z]+)+>")

# Class guard (b): the report elements each validity list must name, in
# REPORT's own nouns. Two REPORT parts have no key here: the findings
# element (the ';' list's first entry, counted as the +1) and the opening,
# which precedes the ';' list and is handled by DIFF_CLAIMS_OPENING below.
# The REPORT element count is asserted against this map.
REPORT_ELEMENTS_KEYS = (
    "nothing-found line for each severity",
    "merge-block sentence",
    "no open questions",
    "coverage boundary with its receipt",
)
# The opening sits before REPORT's ';' list, so it is outside the count and
# segment checks; it is required in the first-round list only, because the
# re-check message replaces REPORT. (REPORT phrase, validity-list phrase.)
DIFF_CLAIMS_OPENING = ("open with what the diff claims to do", "the diff-claims opening")
# Per-finding elements of the re-check, bound with their quantifier so a
# rewrite to "a status for some findings" fails. (checklist, validity list)
RECHECK_QUANTIFIED = (
    ("For each finding, give its status", "a status for every listed finding"),
    ("For each new issue, give its severity", "the severity, file:line and failure scenario of each new issue"),
)
RECHECK_ELEMENTS = (
    "failure scenario",
    "merge-block sentence",
    "no open questions",
    "coverage boundary with its receipt",
)
FIRST_ROUND_VALIDITY = "A first-round cold report is valid only with"
RECHECK_VALIDITY = "A re-check report is valid only with"
# Stems of machinery the lane deliberately dropped; they must not return to
# it. Matched against the lowercased lane, so a capitalised or inflected
# form ('Superseded', 'restarts', 'ancestors') is caught too. Bare 'next
# round' is deliberately absent: the lane legitimately says what the next
# round does.
# A pointer that defers an artifact's definition: one of six verbs
# (described, defined, given, built, explained, shown) followed by below,
# next or later, or "see below". It does not ban a forward reference to a
# rule or a check ("the merge-base check below", "the rules below"): a rule
# may be named before it is stated, an artifact may not be used before it
# is defined. This is the one definition: test_skills_structure.py imports
# it for the teammate run receipt and pins that it keeps no copy.
FORWARD_POINTER = re.compile(
    r"\b(?:described|defined|given|built|explained|shown)\s+(?:below|next|later)\b|\bsee below\b",
    re.IGNORECASE)
RETIRED_LANE_STEMS = (
    "supersed",
    "restart",
    # A re-check base that moved off {base}. Only these spellings of that
    # wording are retired; the bare command name `git merge-base` is not,
    # because the run receipt's control clone legitimately runs
    # `git merge-base {base} {head}`. A moving base worded any other way is
    # not caught here.
    "merge-base of",
    "merge base of",
    "re-check base",
    "moved base",
    "new base",
    "newer base",
    "base moved",
    "ancestor",
    "latest round",
    "previous cold",
    "most recent cold round",
    "applies to the next round",
    "recorded skip",
    "no open cold findings",
    "skip the cold lane",
    "that no valid cold report has marked resolved",
    "alone holds merge readiness",
    # The old append-at-return timing, in full. The retained 'as soon as
    # `/PACT:imPACT` returns' is a different string and must not be matched.
    "as soon as it returns, before synthesizing",
    # The old stop valve that released on any imPACT outcome.
    "once it has handled that reviewer",
    # The release end that left a replaced reviewer holding forever.
    "calls for no replacement",
    # A fresh subagent sent the re-check message never read the PR, so it
    # reads only the listed hunks; a re-check goes only by resume.
    "followed by the re-check message",
    "for a re-check, the re-check message",
    "appends the re-check message",
    # The per-hunk trigger that chose between a first round and a re-check
    # alone; every verify-only round now runs a first-round review.
    "needs a first-round review",
    "a hunk you cannot attribute to one of those fixes",
    "only records that fix in the release notes",
    "even when the list is empty",
    "a resume other than a same-round re-check",
    # An archive export has no .git, so tests that need a checkout skip there
    # and a run-made path may not reappear; the receipt names only a clone.
    "git archive",
)
# Each validity list ends at its consequence clause.
VALIDITY_ENDS = ("; otherwise",)
VALIDITY_CONSEQUENCE = "; otherwise it is not valid."
# A word inside a validity list that turns a required element optional.
# Only the list span is scanned, so a negator elsewhere in the sentence
# (or a phrasing such as "is not needed" after the consequence) evades it.
VALIDITY_NEGATOR = re.compile(
    r"\b(?:without|except|excepting|optional|optionally|not|unless|may omit)\b",
    re.IGNORECASE,
)

# Class guard (c): reviewer paragraphs that name warm machinery without
# saying warm or cold, each scoped by a qualified sentence in its container.
# Key: the paragraph's first content line, first 60 characters.
REVIEWER_WORD = re.compile(r"reviewer", re.IGNORECASE)
WARM_MACHINERY = re.compile(
    r"TaskCreate|TaskUpdate|TaskList|TaskGet|\bTask [AB]\b|team_name|HANDOFF|open_questions|teachback|task_id|\breuse",
    re.IGNORECASE,
)
QUALIFIER = re.compile(r"\bwarm\b|\bcold\b", re.IGNORECASE)
_TGD_SCOPE = ("pr", "Each warm reviewer dispatch creates **two tasks**")
_DISPATCH_SCOPE = ("pr", WARM_SCOPING + ", follow the steps")
WARM_SCOPED_INVENTORY = {
    "> **Worktree scope reminder**: When reusing a reviewer as a ": (
        "pr", "When a warm reviewer's findings need fixing"),
    '- **Task A** — TEACHBACK gate. `subject = "{reviewer-type}: ': _TGD_SCOPE,
    "Both are created BEFORE the `Agent(...)` spawn call. The rev": _TGD_SCOPE,
    "# A-FIRST ORDERING (required): create Task A (the teachback ": _TGD_SCOPE,
    "6. **Journal event**: write one `variety_assessed` event per": _DISPATCH_SCOPE,
    "7. Spawn the reviewer with the canonical dispatch form. The ": _DISPATCH_SCOPE,
    "Agent(": _DISPATCH_SCOPE,
    "**HANDOFF review** (after every reviewer has reported — PRIM": (
        "pr", "The cold reviewer writes no HANDOFF"),
    "This is the **primary memory trigger** — fires unconditional": (
        "pr", "The cold reviewer writes no HANDOFF"),
    "**Mechanism**: The reviewer's understanding of the PR intent": (
        "pr", "Each warm reviewer should state"),
    "Monitor for blocker/algedonic signals via:": (
        "pr", "**`SendMessage`**: Teammates send blockers and algedonic signals directly to the team-lead"),
    "- After CODE phase specialists have reported → Standard Harv": (
        "persona", "Every agent except the peer-review cold reviewer delivers a structured HANDOFF"),
}
# Paragraphs the census passes only through an incidental "warm" inside
# them (the step 1-5 paragraph's peers sub-bullet), not through their own
# scope. Each must sit under its scope sentence: after it, with no heading
# or "---" rule between them, so the steps cannot leave the warm scope
# while the incidental word keeps the census green.
WARM_SCOPE_BOUND = {
    '1. `TaskCreate(subject="{reviewer-type}: TEACHBACK for revie': _DISPATCH_SCOPE,
}
SECTION_BREAK = re.compile(r"^(?:#{1,6} .*|---)$", re.MULTILINE)


def _validity_sentence(marker: str) -> str:
    """One validity list: its marker up to its consequence clause."""
    region = _paragraph(marker)
    start = region.find(marker)
    ends = [i for i in (region.find(e, start) for e in VALIDITY_ENDS) if i != -1]
    assert ends, f"the {marker!r} list lost its consequence clause"
    return region[start:min(ends)]


def _checklist_quote() -> str:
    """The quoted re-check paragraph the lead sends, quotes stripped."""
    region = _paragraph('"RE-REVIEW CHECKLIST:').strip()
    assert region.startswith('"') and region.endswith('"'), (
        "the re-check paragraph is no longer one quoted paragraph"
    )
    return region[1:-1]


def _step5_item() -> str:
    """Step 5 (merge readiness) of peer-review.md: its numbered line alone."""
    lines = [ln for ln in _peer_review_text().splitlines() if ln.startswith("5. State merge readiness")]
    assert len(lines) == 1, "peer-review.md lost its step-5 merge-readiness line"
    return lines[0]


def _step(label: str) -> str:
    """The lifecycle step paragraph that opens with **label.**"""
    return _strip_ticks(_paragraph(f"**{label}.**"))


def _unqualified_reviewer_paragraphs() -> list[str]:
    """Anchors of reviewer paragraphs naming warm machinery with no warm/cold word.

    The cold section itself is excluded: it is the cold rules.
    """
    pr = _peer_review_text()
    start = pr.find(SECTION_HEADING)
    end = pr.find(DISPATCH_REVIEWERS_LEAD, start)
    texts = [pr[:start] + pr[end:], _persona_text()]
    anchors = []
    for text in texts:
        for para in re.split(r"\n[ \t]*\n", text):
            lines = [ln.strip() for ln in para.splitlines()
                     if ln.strip() and not ln.strip().startswith("```")]
            if not lines or all(re.match(r"#{2,6} ", ln) for ln in lines):
                continue
            if (REVIEWER_WORD.search(para) and WARM_MACHINERY.search(para)
                    and not QUALIFIER.search(para)):
                anchors.append(lines[0][:60])
    return anchors


class TestSectionAnchor:
    def test_section_heading_present(self):
        assert SECTION_HEADING in _peer_review_text(), (
            "peer-review.md lost the Cold Reviewer Lane section heading"
        )

    def test_section_closes_before_warm_dispatch(self):
        assert len(_cold_section()) > 400, (
            "the cold lane section is too short to carry the dispatch "
            "contract — an edit truncated it"
        )


class TestWarmDispatchScoping:
    """The per-reviewer dispatch steps that follow the section are scoped to
    WARM reviewers. Without the scoping word, 'for each reviewer' sends the
    always-included cold lane through Task A + Task B and a named teammate
    spawn — the conversion the section exists to prevent."""

    def test_dispatch_steps_scoped_to_warm_reviewers(self):
        text = _peer_review_text()
        start = text.find(DISPATCH_REVIEWERS_LEAD)
        assert start != -1, (
            f"peer-review.md lost the {DISPATCH_REVIEWERS_LEAD!r} paragraph"
        )
        line = text[start:text.find("\n", start)]
        assert WARM_SCOPING in line, (
            f"the dispatch-reviewers lead-in no longer says {WARM_SCOPING!r} "
            f"— the Teachback-Gated Dispatch steps now read as applying to "
            f"the cold reviewer too: {line!r}"
        )

    def test_completion_check_skips_the_cold_reviewer(self):
        region = _region(
            _peer_review_text(), "**Verify agent task completion**",
            "peer-review.md",
        )
        assert "The cold reviewer owns no task" in region, (
            "the task-completion check no longer exempts the cold reviewer "
            "— a lead following it looks for a task the lane never had"
        )


class TestReviewScratchLifecycle:
    """The lead owns a review round's scratch directory: it creates the round
    with the helper before the cold spawn and removes it at the round's end
    state. The rule has ONE home in the Dispatch paragraph — a second copy in
    a lifecycle step would drift from it — so the absence arm below holds the
    script name to that paragraph alone."""

    @pytest.mark.parametrize("where, token, lost", [
        ("Dispatch", 'Before spawning, the lead runs `python3 "{plugin_root}/scripts/review_scratch.py" begin --session '
         "3f2a9c1e --root", (
         "the begin call, with the required session tag, before the spawn")),
        ("Dispatch", "--label r01", "the label argument, with its concrete first-round example"),
        ("Dispatch", "the 8 characters after `session-` in the team name in place of `3f2a9c1e`", (
         "the session-tag derivation for the root")),
        ("Dispatch", "or, when the team name carries no `session-` prefix, the first 8 "
         "characters of the session id", "the session-tag fallback"),
        ("Dispatch", "a label that rises by one each review round", "the never-reused label rule"),
        ("Dispatch", "Report every warning line `begin` prints to the user and continue, except the repeats that "
         "**Dispatch: `begin` created its round** says not to report.",
         "the rule to report every warning begin prints, and its exception for the repeats not reported"),
        ("Dispatch: `begin` refused", "`begin` exits 1 (such as a usage error, including a malformed session, label or lane, or a "
         "relative root, or a root it cannot create, including one it cannot open, such as an unreadable one), 2 (a refused "
         "root, such as one unsafe, misnamed, holding another session's marker, opened but not listable, which the message "
         "names as `cannot read root`, or moved by another session's sweep, which the message names as `root "
         "moved`; or a refused round, such as one unsafe, not a plain directory inside the root, partly deleted by another "
         "command and not removable, removed by another command while `begin` was creating it, or holding a `tmp` that "
         "is not a directory or cannot be inspected or a `.pact-review-begun` that is not a regular file or cannot "
         "be inspected) or 3 (free space below the threshold or unmeasurable) "
         "without creating a usable round and prints no JSON", (
         "the begin failure contract — no usable round and no JSON on 1/2/3")),
        ("Dispatch: `begin` refused", "usable round and prints no JSON: do not dispatch into the round and surface the refusal to the user.", (
         "the no-dispatch consequence and the surfacing duty of an exit 1, 2 or 3")),
        ("Dispatch: `begin` refused", "Exit 1 or 2 also covers a creation failure after the retention "
         "prune: its message names the rounds already pruned as "
         "`pruned=<labels>`, so treat them as gone before re-running", (
         "the exit-1/2 post-prune creation-failure disclosure")),
        ("Dispatch: `begin` refused", "A creation failure can leave a leftover only when the cleanup that "
         "follows it also fails: that exit message names the leftover path as "
         "`failed=\"<path>\": \"<error>\"`, with both the path and the error JSON-quoted, "
         "and the round still counts as not started — "
         "record the leftover path with the refusal", (
         "the usable-round creation-failure leftover sentence")),
        ("Dispatch: exit 3", "Exit 3 is the free-space stop. A refusal can come after `begin` has "
         "pruned retained rounds to make room, and the exit-3 message names "
         "every round it removed as `pruned=<labels>` and every leftover path "
         "as `failed=\"<path>\": \"<error>\"`, with both the path and the error JSON-quoted, so treat "
         "those rounds as gone before the retry", (
         "the exit-3 prune disclosure, its reporting, and the pruned rounds treated as gone")),
        ("Dispatch: `begin` created its round", "`begin` exits 4 only when a deletion failed while beginning the round: "
         "the round IS created and its JSON is valid", (
         "the exit-4 usable-round contract")),
        ("Dispatch: `begin` created its round", "the round IS created and its JSON is valid, so dispatch and continue with the leftover path recorded", (
         "the exit-4 dispatch-and-record consequence")),
        ("Dispatch: round end", "**Dispatch: round end.** The cold reviewer deletes nothing. The round's scratch end state is", (
         "the cold reviewer's delete bar")),
        ("Dispatch: round end", "The round's scratch end state is the only moment the lead runs the same script's `end`", (
         "the whole-round delete timing")),
        ("Dispatch: round end", 'a valid cold report or the "Cold lane did not run" line', (
         "the two cold end states the delete follows")),
        ("Dispatch: round end", "every warm reviewer of that round has been accepted or stopped", (
         "the warm-release half of the end state")),
        ("Dispatch: round end", "after any same-round re-check; never at spawn return, because the same-round re-check "
         "resumes against the clone inside `{scratch_dir}`, and never while", "the spawn-return prohibition"),
        ("Dispatch: round end", "the same script's `end` with the same session tag, root and label", (
         "the paired end call, with the session tag")),
        ("Dispatch", "and fills `{scratch_dir}` with the `scratch_dir` value it prints; run it with a shell timeout of at "
         "least 10 minutes", (
         "the round-start begin's shell timeout")),
        ("Dispatch: round end", "never while a warm reviewer of that round still runs probes in its lane. Run `end` with a shell timeout of "
         "at least 10 minutes and never stop it: if it is moved to the background at its shell timeout, wait for that "
         "background task to finish before the next `begin` with that root.", (
         "end's shell timeout and the wait for a backgrounded end, placed where the round's end state is defined")),
        ("Dispatch: round end", "before the next `begin` with that root. If it ended without finishing (stopped at its shell timeout), run "
         "the same `end` once more, and if that one also ends without finishing, continue. It was moved to the "
         "background when the tool result names a background task in place of `end`'s output, and it ended without "
         "finishing when the result reports the shell timeout, names no background task, and carries no "
         "`review-scratch: end` line. Whenever you end your turn to wait", (
         "how to tell that end was moved to the background or ended without finishing, and its run-once-more rule")),
        ("Dispatch: round end", "Whenever you end your turn to wait on the user while a round has not reached its end state, tell the user "
         "that a round with nothing written or changed under its root for the orphan age can be removed by another "
         "session's sweep, and that writes only to hard-linked files in it (such as git objects a clone shares with "
         "another checkout) do not keep it alive.", (
         "the open-round warning with the hard-link disclosure, placed where the round's end state is defined")),
        ("Dispatch: round end", "If `end` exits 4, record the leftover path it reports in the review doc and continue. If `end` "
         "warns that the root was moved aside or replaced during the end command, record that warning in the review "
         "doc, whatever its exit. If `end` is refused", (
         "the exit-4 non-fatal path, and the moved-root warning recorded on every exit")),
        ("Dispatch: round end", "If `end` exits 1 or 2 otherwise, or is refused the same way again, record the refusal and the round path in the "
         "review doc and continue; the refusal leaves the round in place", (
         "the end exit-1/2 record-and-continue rule")),
        ("Dispatch: round end", "`end` refuses on an untrusted root before it can report `absent=` — "
         "an unsafe root or a session marker that does not match; that "
         "fail-closed ordering is deliberate, so exit 2 is never evidence that "
         "the round is gone", (
         "the fail-closed absent= ordering")),
        ("Dispatch: round end", "The review doc, not the round directory, holds the verbatim cold record", (
         "the record's durable home")),
    ])
    def test_dispatch_lifecycle_clause_present(self, where, token, lost):
        assert token in _substep(_dispatch_block(), where), (
            f"the cold lane's **{where}.** paragraph lost {lost} ({token!r})"
        )

    @pytest.mark.parametrize("label, token, lost", [
        ("Dispatch: `begin` killed or in the background",
         "If `begin` keeps running in the background past the timeout, never stop it and do not re-run it: wait for "
         "that background task to finish and use its result. If `begin` is killed before it prints its JSON, in the "
         "background or not, re-run the same `begin` with the same label as **Dispatch: re-run limits** allows and use the "
         "round it prints; for a warm-lane `begin`, follow **Review scratch: round recreated** too. Never run `end` for that round while a `begin` of it still runs.",
         "the killed-begin re-run rule, the background-begin wait and the wait before end"),
        ("Dispatch: `begin` killed or in the background",
         "It keeps running in the background when the tool result names a background task in place of "
         "`begin`'s output.",
         "how to tell from the tool result that `begin` keeps running in the background"),
        ("Dispatch: `begin` created its round",
         f"Whenever a round-start `begin` that created its round (exit 0 or 4) prints `review-scratch: warning: sweep "
         f"stopped at its {BUDGET} time budget; left for the next sweep: \"<path>\", \"<path>\", ...`, `review-scratch: "
         "warning: sweep skipped roots whose walk overran an earlier begin's time budget; left for the sweep command: "
         "\"<path>\", \"<path>\", ...`, or "
         "`review-scratch: warning: sweep kept \"<path>\" without judging it: <reason>; run the sweep command, which "
         "has no entry limit, to judge it` with any `<reason>` that starts with `entry-limit` (`entry-limit` or "
         "`entry-limit after rename`, either one alone or followed by ` (cached)`), first dispatch the round's cold and "
         "warm reviewers, "
         "each warm one after its `--lane` `begin`, then run the sweep as **Dispatch: running the sweep** defines "
         "to reclaim that root.",
         "when any round-start begin's sweep leaves a root for the sweep command"),
        ("Dispatch: `begin` created its round",
         "Report each of these warnings to the user the first time in the session it names a given path: the "
         "time-budget and skipped-roots warnings each list every root left, so report such a line whenever it names a "
         "path not yet reported in the session, naming the new paths.",
         "to report each warning the first time it names a path, a list line whenever it names a new one"),
        ("Dispatch: `begin` created its round",
         'The same rule covers `review-scratch: warning: sweep kept "<path>" although it is stale: '
         '"<reason>"; an earlier sweep could not delete it, so remove "<path>" by hand once its session is dead`, '
         'where `<reason>` '
         "is `cannot delete: <error> (cached)` (an aside's line adds ` (the session root it came from: \"<root>\")` "
         "after its first path), keyed on the path it says to remove, and `review-scratch: warning: sweep kept "
         '"<path>" without judging it: cannot delete: <error> (cached); remove it by hand once its session is dead`.',
         "the cached cannot-delete warning under the same first-report rule, keyed on the path to remove"),
        ("Dispatch: `begin` created its round",
         "Treat the repeats of a path already reported in the session as expected and do not report them, and report "
         "them again in a new session.",
         "to treat a reported path's repeats as expected, and report them again in a new session"),
        ("Dispatch: `begin` created its round",
         "Report every `review-scratch: warning: sweep failed \"<path>\": \"<error>\"` line `begin` prints, every "
         "time, rename-back failures (`rename back failed, left as <path>: <error>`) included.",
         "to report every sweep failed line every time, rename-back failures included"),
        ("Dispatch: running the sweep",
         "Build each sweep this section calls for yourself: the same script's `sweep` with the same "
         "`--session` tag and `--parent` set to the directory that holds the root, plus the same "
         "`--orphan-hours` value when the round-start `begin` was given one (without one, the sweep reads "
         "the same `PACT_REVIEW_ORPHAN_HOURS` or default as `begin`), with a shell timeout of at least 10 "
         "minutes.",
         "the lead building the sweep from the session tag and the root's directory, with begin's orphan age"),
        ("Dispatch: running the sweep",
         "Never run a command copied from the output of `begin` or `sweep`: the sweep command `begin`'s exit-3 "
         "message prints after `to finish it run:` or `to re-check them run:` is for a person at a terminal, so build your own as this "
         "paragraph defines.",
         "the bar on running a command copied from the helper's output, and what the printed command is for"),
        ("Dispatch: running the sweep",
         "Report the sweep's exit and warning lines to the user.",
         "the sweep's report rule"),
        ("Dispatch: running the sweep",
         "Never stop that sweep: if it is moved to the background at its shell timeout, wait for that background "
         "task to finish.",
         "the never-stop rule for a backgrounded sweep"),
        ("Dispatch: running the sweep",
         "If it ended without finishing (stopped at its shell timeout), run the same sweep once more, and if that "
         "one also ends without finishing, continue.",
         "the run-once-more rule for a sweep stopped at its shell timeout"),
        ("Dispatch: running the sweep",
         "It was moved to the background when the tool result names a background task in place of the sweep's "
         "output, and it ended without finishing when the result reports the shell timeout, names no background "
         "task, and carries no `review-scratch: sweep parent=` summary line.",
         "how to tell a backgrounded sweep and one that ended without finishing from the tool result"),
        ("Dispatch: `begin` refused",
         "On exit 1 or 2, fix the flag, root, round, session, label or environment setting the message names and "
         "re-run as **Dispatch: re-run limits** allows, except that a `root moved` refusal follows **Dispatch: root moved** "
         "and an `another review-scratch command is working in root` refusal follows **Dispatch: root in use**.",
         "the re-run of an exit-1/2 refusal and its root-moved and root-in-use exceptions"),
        ("Dispatch: root moved", "Re-run the same `begin` with the same label as **Dispatch: re-run limits** allows;",
         "the cold root-moved re-run, with or without an aside path"),
        ("Dispatch: root moved",
         "before each re-run, when the refusal names an aside path, wait until that path is gone, up to 10 minutes.",
         "the cold wait for a named aside before each re-run"),
        ("Dispatch: aside still there",
         "If that path is still there after 10 minutes, do not re-run: tell the user the "
         f"aside path, that `begin` proceeds once the aside has been unchanged for {LEFTOVER_AGE} and then renames it back "
         "to the root's name, keeping its rounds unless a sweep has discarded the aside first, that if no sweep "
         "is running, renaming the aside back to the root's name keeps them, and that neither keeps a round the sweep "
         "had started to delete. When the refusal",
         "what to tell the user when the aside stays"),
        ("Dispatch: aside still there",
         "When the refusal says `begin will not rename it back`, tell the user instead the aside path, that `begin` "
         f"proceeds once the aside has been unchanged for {LEFTOVER_AGE} without renaming it back, and to copy what is "
         "needed out of it once no sweep is running. Then record",
         "what to tell the user when begin will not rename the aside back"),
        ("Dispatch: aside still there",
         "Then record the round as not started as **Dispatch: re-run limits** says.",
         "the record step when the aside stays"),
        ("Dispatch: exit 3",
         "When the exit-3 message says `to finish it run:` or `to re-check them run:`, and **Dispatch: re-run limits** "
         "leaves a retry after the sweep, run the sweep as **Dispatch: running the sweep** defines, then retry the same `begin` with the same label.",
         "the exit-3 sweep-then-retry step"),
        ("Dispatch: exit 3",
         "Otherwise, either retry the same `begin` with an explicit `--min-free-gb` override, when **Dispatch: re-run "
         "limits** leaves that retry, recording why the override is justified, or record the round as not started as that "
         "paragraph says;",
         "the exit-3 retry-or-record alternatives, only after the sweep retry"),
        ("Dispatch",
         "The cold call omits `--lane`.",
         "the cold call's lane rule"),
        ("Dispatch", "a new round never reuses an earlier round's label", "the cross-round label rule"),
        ("Dispatch", "and every `begin` of one round, including every re-run, uses that round's label", (
         "one label for every begin of a round, re-runs included")),
        ("Dispatch: round end",
         "`end` reports `absent=` (exit 0) whenever the round is missing under the root it was given: a wrong "
         "label, a wrong `--root` (for example a different `TMPDIR`), or a root another session's sweep moved "
         "aside.", "the three causes of absent="),
        ("Dispatch: round end",
         "If `end` reports `absent=` with a `root moved aside by a sweep` warning, record each aside path it names "
         "in the review doc and tell the user that an aside may still hold the round and that a sweep may still be "
         "deleting it;", "the absent round in a named aside"),
        ("Dispatch: round end",
         "when the warning says the root's path `holds a different root`, also tell the user to copy what is needed out "
         "of the asides once no sweep is running and never to rename one over the root;",
         "the copy-out advice when a different root holds the name"),
        ("Dispatch: round end",
         "otherwise tell the user that renaming one aside back to the root's name once no sweep is running keeps what "
         "it holds, except any round the sweep had started to delete, and that what is needed is copied out of "
         "any other, and out of any the warning says `begin will not rename back`.", "the rename-back advice when the root is absent"),
        ("Dispatch: round end",
         "If `end` reports `absent=` without that warning for a round you began and did not end, check the label "
         "and the root, record it in the review doc and tell the user the round is most likely gone to another "
         "session's sweep after it sat idle past the orphan age.", "the absent-round disclosure without an aside"),
        ("Dispatch: `begin` created its round",
         "Whenever a round-start `begin` prints `review-scratch: warning: sweep stopped: sweep parent must be owned "
         "by root or the current user and be sticky or not group/other-writable: \"<path>\"`, report it to the user "
         "once per session, whatever path it names, with its remedy: make that directory owned by you or root, and "
         "either sticky or without group and other write permission; or, if you "
         "cannot change it, point `TMPDIR` at a directory you own that is not group- or other-writable and start a "
         "new session. Report it again only if it returns after the user fixed the directory; treat its other "
         "repeats in that session as expected.", "the once-per-session report of the sweep's parent refusal, with its remedy"),
    ])
    def test_dispatch_substep_clause_present(self, label, token, lost):
        """Each rule sits in the sub-step paragraph that owns it."""
        assert token in _substep(_dispatch_block(), label), (
            f"the **{label}.** paragraph lost {lost} ({token!r})"
        )

    @pytest.mark.parametrize("label, gone, rule", [
        ("Dispatch: round end", "the aside holds the round",
         "an aside may still hold the round while a sweep may still be deleting it"),
        ("Dispatch: round end", "record the aside path it names",
         "one warning can name several asides, and each is recorded"),
        ("Dispatch: round end", "but it may reappear",
         "an absent round with no aside warning is most likely gone to another session's sweep"),
        ("Dispatch: round end", "which may move back",
         "an absent round's aside is recorded and reported to the user, never waited for"),
        ("Dispatch: round end", "when you leave a review open across a long break",
         "the lead warns the user whenever it ends its turn to wait on the user while a round is not at its end state"),
        ("Dispatch: `begin` created its round", "without judging it: entry-limit; run the sweep command",
         "the entry-limit warning is quoted with a <reason> that covers every entry-limit form"),
        ("Dispatch: `begin` created its round", "`entry-limit (cached)` once recorded",
         "the after-rename entry-limit keeps, fresh or cached, also send the lead to the sweep"),
        ("Dispatch: `begin` created its round", "and do not report them again",
         "the parent refusal is reported again when it returns after the user fixed the directory"),
        ("Dispatch: `begin` created its round", "and sticky or without group and other write permission; treat",
         "the parent-refusal remedy names sticky as the shared choice and offers the TMPDIR route"),
    ])
    def test_dispatch_substep_drops_a_replaced_clause(self, label, gone, rule):
        """No clause that breaks a rule still in force returns anywhere in the command
        file: not in the named Dispatch substep (round end, or `begin` created its
        round) that once held it, nor in a sibling paragraph or another step.
        Only a word-for-word return of the old wording (after folding) is caught."""
        assert _folded(gone) not in _folded(_peer_review_text()), (
            f"peer-review.md (once the **{label}.** paragraph) carries {gone!r}, against the rule that {rule}"
        )

    def test_no_instruction_runs_a_command_named_in_the_helper_output(self):
        """The lead builds every sweep itself: none of the three phrasings that once
        told it to run a command the exit-3 message or a warning line names returns in
        any command file. Only a word-for-word return (after folding) is caught."""
        for path in sorted(PEER_REVIEW.parent.glob("*.md")):
            flat = _folded(path.read_text(encoding="utf-8"))
            for gone in ("run that command", "the command the message names", "names a `sweep` command"):
                assert _folded(gone) not in flat, (
                    f"{path.name} tells the lead to {gone!r}; the lead builds every sweep itself and "
                    "never runs a command the helper's output names"
                )

    def test_command_files_drop_the_why_it_is_safe_clauses(self):
        """Clauses that only explained why an action is safe are gone from the
        command files; the CHANGELOG keeps the reasons.
        Only a word-for-word return of the old wording (after folding) is caught."""
        for path in sorted(PEER_REVIEW.parent.glob("*.md")):
            flat = _folded(path.read_text(encoding="utf-8"))
            for gone in (
                "never deletes a round in this session's root",
                "records end with the session that wrote them",
                "never stop it, as with the sweep below",
                "another session's sweep moved the root, so re-run",
            ):
                assert _folded(gone) not in flat, (
                    f"{path.name} carries the rationale clause {gone!r}; command files take bare "
                    "instructions and the CHANGELOG keeps the reasons"
                )

    @pytest.mark.parametrize("subject, rule", [
        ("the cold reviewer deletes", "the cold reviewer deletes nothing"),
        ("spawn return", "`end` never runs at spawn return"),
    ])
    def test_the_round_end_rule_is_stated_once(self, subject, rule):
        """A second sentence on the same subject could contradict the pinned rule."""
        round_end = _folded(_substep(_dispatch_block(), "Dispatch: round end"))
        assert round_end.count(subject) == 1, (
            f"the **Dispatch: round end.** paragraph says {subject!r} more than once or not at all; "
            f"it states once that {rule}"
        )

    def test_the_no_improvised_scratch_bar_ends_the_exit_3_paragraph(self):
        """The no-improvised-scratch bar is the paragraph's last clause, so nothing
        appended after it can narrow or reverse it."""
        exit3 = " ".join(_substep(_dispatch_block(), "Dispatch: exit 3").split())
        assert exit3.endswith(
            'or record the round as not started as that paragraph says; never improvise a scratch path outside the root.'
        ), (
            "the **Dispatch: exit 3.** paragraph no longer ends on its no-improvised-scratch bar"
        )

    def test_dispatch_drops_the_descriptive_records_sentence(self):
        """The one-session records rule is stated as an instruction, which
        test_dispatch_substep_clause_present pins; this checks only that the old
        descriptive sentence is gone. Only a word-for-word return of it (after
        folding) is caught."""
        assert _folded("The sweep's records last only for the session that wrote them") not in _folded(_dispatch_block()), (
            "the Dispatch paragraph describes the one-session records rule; it states it as an instruction"
        )

    def test_dispatch_drops_the_exit_wording_main_shipped(self):
        """peer-review.md carries none of the Dispatch paragraph's old exit-list and
        exit-3 retry wording, which breaks a rule still in force, anywhere.
        Only a word-for-word return of the old wording (after folding) is caught."""
        for old, rule in (
            ("2 (a refused root, session or label)", "a malformed session or label exits 1, never 2"),
            ("`begin` exits 1 (usage)",
             "exit 1 covers every usage error the list names, including a malformed session, label or lane"),
            ("before choosing the retry. Either retry the same `begin`",
             "on exit 3 the sweep the message names runs before any retry or override"),
        ):
            assert _folded(old) not in _folded(_peer_review_text()), (
                f"peer-review.md carries {old!r}, against the rule that {rule}"
            )

    def test_the_lane_name_mistake_is_not_called_a_refusal(self):
        """A bad lane name exits 1, so the warm paragraph no longer
        calls it a refusal.
        Only a word-for-word return of the old wording (after folding) is caught."""
        assert _folded("a lane-name refusal") not in _folded(_peer_review_text()), (
            "peer-review.md again calls a lane-name usage error a refusal"
        )

    def test_the_sweep_is_never_said_to_leave_this_sessions_root_untouched(self):
        """A sweep writes its record file into this session's own root, so
        peer-review.md must not say that it touches nothing there.
        Only the old wording is caught, in any case or line wrap."""
        assert _folded("never touches this session's own root") not in _folded(_peer_review_text()), (
            "peer-review.md says the sweep touches nothing in this session's root; it writes its "
            "record file there and deletes nothing"
        )

    def test_no_scratch_handoff_carries_the_hard_link_rule(self):
        """The hard-link rule is the sweep's, stated in its help, the CHANGELOG,
        pause, refresh and wrap-up; no Task B text or cold prompt in peer-review.md
        repeats it (the lead's own warning to the user may), and the Dispatch
        paragraph no longer lists what the sweep may spend before its shell timeout.
        Only a word-for-word return of the old wording (after folding) is caught."""
        text = _peer_review_text()
        handoffs = {
            "the Task B template": _region(text, "SCRATCH: your scratch path is", "peer-review.md"),
            "the Task B description step": _region(
                text, "- Task B's `description` carries the review mission", "peer-review.md"),
            "the cold prompt": _prompt(),
        }
        for where, handoff in handoffs.items():
            for gone in ("Writes only to hard-linked files", "do not keep a round alive past the orphan age"):
                assert _folded(gone) not in _folded(handoff), (
                    f"{where} carries {gone!r}; the hard-link rule has its home in the sweep's help"
                )
        for gone in ("sweep can take its", "a few fixed-size metadata reads"):
            assert _folded(gone) not in _folded(text), (
                f"peer-review.md carries {gone!r}; the Dispatch paragraph gives instructions, not the sweep's spending"
            )

    def test_script_named_only_in_the_dispatch_paragraph(self):
        """Absence arm: the script has one home. A copy in a lifecycle step
        gives the lead a second, divergent place to read the timing from."""
        section = _cold_section()
        assert section.count("review_scratch.py") == 1, (
            f"review_scratch.py occurs {section.count('review_scratch.py')} "
            f"times in the cold lane; it must occur exactly once, in the "
            f"Dispatch paragraph"
        )
        for step in LIFECYCLE_STEPS:
            if step == "Dispatch":
                continue  # the one home
            assert "review_scratch.py" not in _step(step), (
                f"the {step!r} lifecycle step names review_scratch.py — the "
                f"script's one home is the Dispatch paragraph"
            )

    def test_scratch_dir_definition_names_the_round_layout(self):
        lines = [ln for ln in _peer_review_text().splitlines()
                 if ln.startswith("- `{scratch_dir}`:")]
        assert len(lines) == 1, (
            f"peer-review.md must define {{scratch_dir}} on exactly one line, "
            f"found {len(lines)}"
        )
        for token, lost in (
            ("round", "the round directory"),
            ("label", "the round label that names it"),
            ("lane", "the lane directories inside it"),
            ("tmp", "the tmp/ directory inside it"),
        ):
            assert token in lines[0], (
                f"the {{scratch_dir}} definition lost {lost} ({token!r})"
            )

    def test_task_b_template_carries_the_scratch_handoff(self):
        """The paste-ready Task B template is what a lead copies; the lane and
        lane_tmp handoff must be on the template itself, not only in prose."""
        region = _region(
            _peer_review_text(),
            "SCRATCH: your scratch path is",
            "peer-review.md",
        )
        for token, lost in (
            ("the `lane` path the review-scratch helper's `begin --lane` "
             "prints (<scratch_dir>/<lane>)", "the lane path the helper prints"),
            ("the `lane_tmp` path it prints (<scratch_dir>/<lane>/tmp)", (
             "the lane_tmp path the helper prints")),
            ("Write probe copies and clones under your scratch path, never at "
             "the scratchpad root", "the reviewer's write location"),
            ("set TMPDIR to your temp directory for every test and lint "
             "command; never pass --basetemp", (
             "the per-lane TMPDIR rule and basetemp bar")),
        ):
            assert token in region, (
                f"the Task B creation template lost {lost} ({token!r})"
            )

    def test_numbered_step_two_requires_the_scratch_handoff(self):
        """The numbered Teachback-Gated Dispatch steps are the checklist a lead
        follows; step 2 must require the same lane/lane_tmp handoff."""
        region = _region(
            _peer_review_text(),
            "- Task B's `description` carries the review mission",
            "peer-review.md",
        )
        for token, lost in (
            ("the scratch handoff the Review scratch paragraphs above define", (
             "the reference to the Review scratch paragraphs")),
            ("the `<scratch_dir>/<lane>` path the `begin --lane` call printed "
             "as the reviewer's scratch path", "the lane path handoff"),
            ("the rule to write probe copies there and never at the scratchpad root", (
             "the write-location rule")),
            ("the `<scratch_dir>/<lane>/tmp` directory (the `lane_tmp` path the "
             "call prints) to set as `TMPDIR` for every test and lint command "
             "(never `--basetemp`)", "the lane_tmp TMPDIR handoff"),
        ):
            assert token in region, (
                f"numbered step 2 lost {lost} ({token!r})"
            )

    @pytest.mark.parametrize("token, lost", [
        ("TMPDIR", "the TMPDIR variable name"),
        ("{scratch_dir}/tmp", "the per-round temp directory"),
        ("do not pass --basetemp", "the --basetemp prohibition"),
    ])
    def test_operational_facts_tmpdir_rule_present(self, token, lost):
        assert token in _clause("OPERATIONAL FACTS"), (
            f"the cold prompt's OPERATIONAL FACTS clause lost {lost} ({token!r})"
        )

    def test_the_moved_root_advice_names_what_each_route_does_to_the_rounds(self):
        """The moved-root aside instruction says that the begin renames the aside back
        once it has been unchanged for the hour, keeping its rounds unless a sweep
        discarded it first, and that the rename-back keeps them, once, in the Dispatch
        step, which the warm lane's step points to; the wording that said the begin
        itself discards them, or that a sweep then discards them, is gone."""
        text = " ".join(_peer_review_text().split())
        step = " ".join(_substep(_dispatch_block(), "Dispatch: aside still there").split())
        warm = " ".join(_substep(_review_scratch_block(), "Review scratch: aside still there").split())
        assert "tell the user what **Dispatch: aside still there** says to tell them" in warm, warm
        for phrase in (
            "then renames it back to the root's name, keeping its rounds unless a sweep has discarded the aside first",
            "renaming the aside back to the root's name keeps them",
        ):
            found = step.count(phrase)
            assert found == 1, f"the **Dispatch: aside still there.** step states {phrase!r} {found} times, not once"
            found = text.count(phrase)
            assert found == 1, f"peer-review.md states {phrase!r} {found} times, not only in the Dispatch step"
        for gone in (
            "discard the rounds in the aside once it judges the aside idle",
            "a `begin` with `--lane` does not sweep but a later sweep can discard",
        ):
            assert _folded(gone) not in _folded(text), f"peer-review.md still says: {gone}"
        assert _folded("this `begin` discards the rounds in the aside") not in _folded(text), (
            "peer-review.md says the begin discards the aside's rounds; a sweep does, once it judges the aside idle"
        )

    def test_the_sweep_command_runs_after_the_reviewers_are_dispatched(self):
        """The sweep command that reclaims a root a round-start begin left comes after
        the round's reviewers are dispatched, in the Dispatch paragraph's order."""
        dispatch = " ".join(_dispatch_block().split())
        sweep = dispatch.index("then run the sweep as **Dispatch: running the sweep** defines")
        assert dispatch.index("first dispatch the round's cold and warm reviewers") < sweep

    def test_warm_review_scratch_paragraph_present(self):
        """Each rule sits in the Review scratch sub-step paragraph that owns it."""
        region = _review_scratch_block()
        for label, token, lost in (
            ("Review scratch", "Before dispatching a warm reviewer, the lead runs the review-scratch helper's `begin` with "
             "the round's session tag, root "
             "and label, `--lane` set to the reviewer's name", "the per-reviewer lane argument"),
            ("Review scratch", "lowercased with underscores replaced by dashes", (
             "the lane slug derivation")),
            ("Review scratch", "the lane must match `[a-z0-9][a-z0-9-]*` and must not be `tmp`, which "
             "is reserved for the round's own temp directory", (
             "the lane shape and the reserved-tmp rule")),
            ("Review scratch", "when the slug fails that shape or is reserved use `lane-1`, "
             "`lane-2`, … in dispatch order instead", "the lane slug fallback"),
            ("Review scratch", "a lane name with a bad shape or the reserved spelling is a usage error "
             "(exit 1), a naming problem to fix with that fallback, not a safety "
             "failure to stop the round for", "the lane-name naming carve-out"),
            ("Review scratch", "Run every `begin --lane`, each re-run included, with the same shell timeout as the "
             "round-start `begin`, and handle one that is killed or keeps running in the background as **Dispatch: `begin` "
             "killed or in the background** says. Report every", (
             "the warm-lane begin's shell timeout and its killed-run and background rule")),
            ("Review scratch", "Report every warning line a warm-lane `begin` prints to the user, and handle one that says "
             "`recreated it empty` as **Review scratch: round recreated** defines.",
             "the warm-lane duty to report every begin warning and to act on a recreated round"),
            ("Review scratch", "An exit-4 warm-lane `begin` is usable: dispatch that reviewer and "
             "record the leftover path it reports", "the warm exit-4 usable case"),
            ("Review scratch: refusals", "On exit 1 or 2, fix the lane flag or path and re-run that `begin` "
             "as **Dispatch: re-run limits** allows", "the warm exit-1/2 fix-and-retry rule"),
            ("Review scratch: refusals", "stop the remaining warm dispatches and record the refusal in the "
             "review doc", "the mid-round stop-and-record rule"),
            ("Review scratch: refusals", "— do not dispatch that reviewer or any later warm reviewer of the round, "
             "and leave the reviewers already dispatched to reach their own end state", (
             "the live-lane disposition")),
            ("Review scratch: refusals", "the round's scratch end state then covers every warm reviewer "
             "actually dispatched", "the mid-round end-state definition"),
            ("Review scratch: refusals", "rather than the lane's, do not re-run: stop the reviewers already running with `TaskStop` first and end "
             "the round at that end state", "the round-path refusal recovery"),
            ("Review scratch: root moved", "A `root moved` refusal is not the round's-own-path case above: re-run "
             "that `begin` as **Dispatch: re-run limits** allows;", (
             "the moved-root refusal re-runs begin instead of stopping the reviewers")),
            ("Review scratch: refusals", "Exit 3 is not this case: its free-space message names the root, "
             "but it keeps the exit-3 disposition above, so the reviewers "
             "already dispatched run to their own end state", (
             "the exit-3-is-not-the-round-path-refusal clarification")),
            ("Review scratch: refusals", "An `end` that refuses for the same path removes nothing:", (
             "the end-fallback lead-in")),
            ("Review scratch: refusals", "removes nothing: fix what the refusal names — make an unsafe path private and "
             "owned by the current user — and retry `end` once; if it still "
             "exits 2, or the refusal is a session marker mismatch that a "
             "permission change cannot fix, record the refusal and the round "
             "path in the review doc and continue, leaving the round on disk "
             "named in that record", "the end recovery fallback"),
            ("Review scratch: refusals", "A mid-round refusal is never the round-not-started case", (
             "the mid-round versus not-started distinction")),
            ("Review scratch: refusals", "When the cold `begin` used an explicit `--min-free-gb` (or the "
             "round was started under `PACT_REVIEW_MIN_FREE_GB`), carry the "
             "same threshold to every warm-lane `begin` for the round; without "
             "one, the default threshold applies and exit 3 stops the remaining "
             "warm dispatches as described above", (
             "the warm-lane free-space threshold carry rule")),
            ("Review scratch: lane paths", "The reviewer writes probe copies and clones under that lane "
             "directory", "the reviewer's write-location rule"),
            ("Review scratch: lane paths", "A later `begin` clears a retained round's `tmp/` and, only for a "
             "lane registered by its `.pact-review-lane-<lane>` marker, that "
             "lane's `tmp/`; a direct child with no marker — the cold "
             "reviewer's clone — is never cleared", (
             "the lane registry and retained-round clearing rule")),
            ("Review scratch: lane paths", "The lead passes `<scratch_dir>/<lane>`, the `lane` path `begin` "
             "prints, in the reviewer's Task B description as its scratch path", (
             "the lane path handoff into Task B")),
            ("Review scratch: lane paths", "together with the rule to set `TMPDIR` to the `lane_tmp` path `begin` prints", (
             "the per-lane TMPDIR handoff")),
            ("Review scratch: lane paths", "for every test and lint command and never to pass `--basetemp`", (
             "the per-lane TMPDIR rule and basetemp bar")),
            ("Review scratch: lane paths", "a child of the round directory", "the lane's place in the round"),
            ("Review scratch: lane paths", "For a reviewer reused by `SendMessage` in a verify-only re-review, "
             "the lead runs `begin` again under the new round's session tag, "
             "root and label with that reviewer's lane", (
             "the reused-reviewer lead actor and lane")),
            ("Review scratch: lane paths", "because `SendMessage` is not a dispatch", (
             "why the reused reviewer needs a new begin")),
            ("Review scratch: lane paths", "never creates a review directory at the scratchpad root", (
             "the bar on scratchpad-root review directories")),
            ("Review scratch: lane paths", "The round's scratch end state, defined in **Dispatch: round end**, removes "
             "every lane with the round.", "the lane's whole-round removal timing"),
        ):
            assert token in _substep(region, label), f"the warm **{label}.** paragraph lost {lost}"

    @pytest.mark.parametrize("label, token, lost", [
        ("Review scratch",
         "Run each warm reviewer's `begin --lane` only after the round-start `begin` (the cold call, without "
         "`--lane`) has printed its `scratch_dir`.",
         "the order of a warm lane begin after the round-start begin"),
        ("Review scratch: refusals",
         "On exit 1 or 2, fix the lane flag or path and re-run that `begin` as **Dispatch: re-run limits** allows, except "
         "that a `root moved` refusal follows **Review scratch: root moved** and an `another review-scratch command is "
         "working in root` refusal follows **Dispatch: root in use**; when it has no re-run left, or on exit 3 or 5, stop "
         "the remaining warm dispatches",
         "the root-moved and root-in-use exceptions to the warm re-run route, and its end"),
        ("Review scratch: refusals",
         "When an exit-2 refusal other than `root moved` or `another review-scratch command is working in root` "
         "names the round's own path — the root, the session marker "
         "or the round directory — rather than the lane's",
         "the exit-2 round-path qualifier, with root moved and root in use excluded"),
        ("Review scratch: refusals",
         "With no re-run left, a refusal that says `another command started to delete this round` is this case too, and so is "
         "one that says `another command removed this round` when `test -e '<scratch_dir>' -o -L '<scratch_dir>' && echo "
         "PRESENT || echo ABSENT` prints `ABSENT`; otherwise, treat either as any other exit-2 refusal.",
         "the re-run and the check of the round directory before a removed round stops the reviewers"),
        ("Review scratch: refusals",
         "and leave the reviewers already dispatched to reach their own end state, after what **Review scratch: root moved** "
         "and **Review scratch: round recreated** say for a `begin` that stops for good;",
         "the steps for the dispatched reviewers when a begin stops for good"),
        ("Review scratch: root moved",
         "When such a `begin` otherwise stops for good (exit 3 or 5, no re-run left, or an aside still there) and the round "
         "is not ended, stop its reviewer with `TaskStop`, record that in the review doc, and still send the rebuild message "
         "to every other reviewer already dispatched.",
         "the reviewer whose lane cannot be registered again, and the message to the others"),
        ("Review scratch: root moved",
         "re-run that `begin` as **Dispatch: re-run limits** allows; before each re-run, when the refusal names an aside path "
         "(`root moved aside by a sweep`), wait until that path is gone, up to 10 minutes. After a re-run succeeds,",
         "the warm root-moved re-run and the aside wait before each"),
        ("Review scratch: root moved",
         "After a re-run succeeds, re-run `begin` with the "
         "same label and `--lane` for every warm reviewer of the round already dispatched, then send every "
         "reviewer already dispatched the rebuild message `Check <path> and rebuild whatever is missing under it "
         "before you continue.`, with `<path>` the scratch path that reviewer was given (`{scratch_dir}` for "
         "the cold reviewer, its lane path for a warm one): each warm reviewer with `SendMessage`, and the cold "
         "reviewer, while it is still running, with `SendMessage` to its recorded agentId, as for a HALT. A cold "
         "reviewer that has already returned gets no message; if it is "
         "resumed for the same-round re-check, that re-check message starts with the rebuild message.",
         "the rebuild message after a moved-root re-run"),
        ("Review scratch: root moved", "Then, unless the remaining warm dispatches were stopped, dispatch the warm reviewer whose `--lane` "
         "`begin` was refused;", (
         "dispatching the refused reviewer after the root-moved recovery")),
        ("Review scratch: root moved", "a `recreated it empty` warning on that re-run is covered by this step.", (
         "the recreated warning on the re-run covered by root moved")),
        ("Review scratch: aside still there",
         "If the path is still there after 10 minutes, do not re-run: stop the remaining warm dispatches as **Review "
         "scratch: refusals** says and tell the user what **Dispatch: aside still there** says to tell them.",
         "what to tell the user when the aside stays, by the Dispatch step that states it"),
        ("Review scratch: round recreated", "When a warm-lane `begin` warns that it `recreated it empty`", (
         "the trigger for the recreated-round recovery")),
        ("Review scratch: round recreated",
         "`recreated it empty`, is killed, or exits 5 with a `made=` that names the round directory, then, once that `begin` "
         "succeeds, or stops for good without ending the round, re-run `begin` with the same label and `--lane` for every other warm reviewer of the "
         "round already "
         "dispatched", "the lane re-run for the other dispatched warm reviewers"),
        ("Review scratch: round recreated",
         "dispatched and send every reviewer already dispatched the rebuild message, each as **Review scratch: root "
         "moved** defines",
         "the rebuild message to every dispatched reviewer"),
        ("Review scratch: round recreated", "each as **Review scratch: root moved** defines, then dispatch this "
         "reviewer if it is not yet dispatched, its `begin` succeeded and the remaining warm dispatches were not stopped.", (
         "dispatching the reviewer whose begin recreated the round, after the rebuild messages")),
        ("Review scratch: round recreated",
         "A warning on the re-run after a `root moved` refusal follows **Review scratch: root moved** instead.",
         "the post-refusal warning routed to root moved"),
    ])
    def test_review_scratch_substep_clause_present(self, label, token, lost):
        """Each warm-lane rule sits in the sub-step paragraph that owns it."""
        assert token in _substep(_review_scratch_block(), label), (
            f"the **{label}.** paragraph lost {lost} ({token!r})"
        )

    def test_moved_root_rerun_drops_the_empty_lanes_claim(self):
        """The retired moved-root re-run claims return nowhere in the command file,
        not only in the Review scratch step that once held them."""
        flat = _folded(_peer_review_text())
        for old in ("with empty rounds and lanes at the same paths", "its scratch is gone"):
            assert _folded(old) not in flat, (
                f"the moved-root re-run still claims {old!r}; begin re-creates only the lane it is run for"
            )


class TestReviewScratchCrossFile:
    """One root/session expression, and one session-tag derivation, across the
    four call sites.

    The per-file count makes editing a single site's tag derivation red.
    """

    FILES = ("peer-review.md", "wrap-up.md", "pause.md", "refresh.md")
    INVOCATION = '--session 3f2a9c1e --root "${TMPDIR:-/tmp}/pact-review-3f2a9c1e"'
    DERIVATION = (
        "with the 8 characters after `session-` in the team name in place of "
        "`3f2a9c1e`"
    )
    FALLBACK = "the first 8 characters of the session id"
    PLUGIN_ROOT_INVOCATION = '"{plugin_root}/scripts/review_scratch.py"'

    @pytest.mark.parametrize("name", FILES)
    def test_each_site_shares_the_root_and_session_expression(self, name):
        text = (PLUGIN_ROOT / "commands" / name).read_text(encoding="utf-8")
        assert text.count(self.INVOCATION) == 1, (
            f"commands/{name} must carry the shared --session/--root invocation "
            f"exactly once; found {text.count(self.INVOCATION)}"
        )
        assert text.count(self.DERIVATION) == 1, (
            f"commands/{name} must carry the shared session-tag derivation "
            f"exactly once; found {text.count(self.DERIVATION)} — the literal "
            f"example alone does not tell the lead how to compute the tag"
        )
        assert text.count(self.FALLBACK) == 1, (
            f"commands/{name} must carry the session-tag fallback exactly once; "
            f"found {text.count(self.FALLBACK)}"
        )
        assert text.count(self.PLUGIN_ROOT_INVOCATION) == 1, (
            f"commands/{name} must resolve the helper through the session "
            f"placeholder {self.PLUGIN_ROOT_INVOCATION} exactly once; found "
            f"{text.count(self.PLUGIN_ROOT_INVOCATION)} — CLAUDE_PLUGIN_ROOT is "
            f"not set in the Bash tool"
        )
        assert "${CLAUDE_PLUGIN_ROOT}/scripts/review_scratch.py" not in text, (
            f"commands/{name} still binds the unset CLAUDE_PLUGIN_ROOT for the "
            f"review-scratch helper"
        )


class TestPromptShape:
    """The cold prompt is one fenced block sent verbatim. An ad-hoc prompt
    composed from bullets is unpinned by construction: the text actually
    sent would be whatever the lead wrote that day."""

    def test_prompt_is_sent_verbatim(self):
        before = _split_section()[0]
        assert "Send the cold prompt below verbatim" in before, (
            "the cold lane no longer tells the lead to send the prompt "
            "verbatim — the fence becomes an example the lead paraphrases"
        )

    def test_clause_labels_in_order(self):
        labels = tuple(m.group("label") for m in CLAUSE_LABEL_LINE.finditer(_prompt()))
        assert labels == PROMPT_LABELS, (
            f"the cold prompt's clause labels changed: expected "
            f"{PROMPT_LABELS!r}, found {labels!r}"
        )

    def test_re_check_append_is_bounded(self):
        before = _split_section()[0]
        assert "Change only the placeholders, and nothing else; the re-check message goes only by resume (see **Re-check**)" in before, (
            "the cold lane no longer bars adding anything to the verbatim "
            "prompt, or no longer routes the re-check message by resume only"
        )

    def test_prompt_has_no_backticks(self):
        assert "`" not in _prompt(), (
            "the cold prompt carries a backtick — the fence is pasted "
            "verbatim, and a backtick span in it reaches the subagent as "
            "markup or, in a shell, as command substitution"
        )

    def test_every_used_placeholder_is_defined(self):
        used = set(PLACEHOLDER.findall(_prompt()))
        defined = set(PLACEHOLDER.findall(_placeholder_list()))
        assert used, "the cold prompt carries no placeholders — the fence lost its slots"
        assert used == defined, (
            f"the cold prompt's placeholders and the lead's placeholder list "
            f"disagree: used only {sorted(used - defined)!r}, defined only "
            f"{sorted(defined - used)!r}"
        )


class TestArtifactClause:
    """The diff is the only artifact. A subagent with no team and no tasks
    can still reach the author's account through the PR surfaces and the
    commit-message bodies, so the bar is in the contract."""

    @pytest.mark.parametrize("token, lost", [
        ("git diff {base}...{head}", "the instruction to run the diff itself"),
        ("gh pr view", "the bar on reading the PR body"),
        ("gh api", "the bar on reading the PR comments"),
        ("commit-message bodies", "the bar on reading commit-message bodies"),
        ("commit-message subjects", ("the bar on commit subjects, which "
         "reach the reviewer through a one-line log")),
        ("any git log message text are barred, because", ("the operative "
         "verb with its left and right context — 'are not barred' fails, "
         "and without the verb the surfaces read as a list")),
    ])
    def test_artifact_token_present(self, token, lost):
        assert token in _clause("ARTIFACT"), (
            f"the cold prompt's ARTIFACT clause lost {lost} ({token!r})"
        )


class TestAvoidList:
    """The information diet, named by PATH (and store), not by concept:
    'do not read the author's plan' is easy to rationalise past when the
    path is handed over."""

    @pytest.mark.parametrize("token, lost", [
        ("docs/plans/", "the plan store"),
        ("docs/architecture/", "the architecture contract store"),
        ("docs/review/", "the review-doc store"),
        ("CLAUDE.md on disk", "the managed-block file — the whole file is off-list"),
        ("team task directory", ("the task store, where dispatches and "
         "HANDOFFs carry the narrative")),
        ("handoff files", "upstream narrative in file form"),
        ("pact-memory stores", "the shared per-project memory store"),
    ])
    def test_avoid_token_present(self, token, lost):
        assert token in _clause("AVOID by path"), (
            f"the cold prompt's AVOID clause no longer names {lost} "
            f"({token!r}) by its literal path/store"
        )


class TestChannelsClause:
    """The channel prohibitions. The subagent shape closes the team inbox
    by construction, but task tools and messaging remain loadable for a
    plain subagent — the bar is load-bearing because the construction does
    not reach them."""

    @pytest.mark.parametrize("token, lost", [
        ("do not use SendMessage", ("the bar on messaging reviewers, "
         "secretary, or lead about the work")),
        ("Do not load or use task tools", "the bar on the task tools"),
        ("TaskCreate", "the task write tools — creating a task joins the store"),
        ("TaskUpdate", "the task write tools — ditto"),
        ("TaskList", "the task read tools — the task store carries the narrative"),
        ("TaskGet", "the task read tools — ditto"),
        ("Do not query pact-memory", "the bar on pact-memory queries"),
        ("If the lead sends you HALT, stop at once and return your report so far, with its coverage boundary", (
         "the HALT instruction the lead's HALT route relies on")),
        ("If the lead tells you to check {scratch_dir} and rebuild whatever is missing under it, do that and "
         "continue.", "the rebuild instruction the lead's moved-root message relies on"),
    ])
    def test_channels_token_present(self, token, lost):
        assert token in _clause("CHANNELS"), (
            f"the cold prompt's CHANNELS clause lost {lost} ({token!r})"
        )


class TestDisregardClause:
    """What arrives anyway. The avoid list governs what the reviewer reads;
    this clause governs what the harness places in its context regardless,
    and it must keep the safety rules that arrive by the same route."""

    @pytest.mark.parametrize("token, lost", [
        ("CLAUDE.md sections", "the managed-block arrival surface"),
        ("auto-memory index", "the harness-placed memory index"),
        ("hook advisories", "the hook advisories (claim-a-task advice)"),
        ("harness notices", "the harness notices (the team roster)"),
        ("inadmissible", ("the operative verb — context may arrive, but "
         "relying on it must stay forbidden")),
        ("Advisories about tasks or teams do not apply to you", (
         "the carve-out that stops a task or roster advisory pulling the "
         "subagent into the team")),
        ("Safety and tool-use rules in those sections still apply", (
         "the safety exception — without it the disregard strips the "
         "shell-safety rules from a write-capable subagent")),
        ("where one conflicts with this prompt, this prompt wins", (
         "the precedence rule — without it a kept rule such as 'query the "
         "secretary' overrides the prompt's channel bars")),
        ("a listing of recent commits", ("the harness's recent-commits "
         "listing, which carries commit subjects")),
    ])
    def test_disregard_token_present(self, token, lost):
        assert token in _clause("DISREGARD"), (
            f"the cold prompt's DISREGARD clause lost {lost} ({token!r})"
        )

    def test_no_dispatch_only_guidance_rule(self):
        assert "admissible only from this dispatch" not in _cold_section(), (
            "the cold lane again says operational guidance is admissible "
            "only from the dispatch — that strips the safety rules the "
            "DISREGARD clause keeps"
        )


class TestReadOnlyClause:
    """The cold subagent can write and run shell commands in a checkout
    whose remote is real, and it disregards the instruction files that
    would otherwise carry the safety rules — so they are restated here."""

    @pytest.mark.parametrize("token, lost", [
        ("do not edit, stage, commit", "the bar on changing the worktree"),
        ("{scratch_dir}", "the scratch-copy route for mutation probes"),
        ("files that a test or lint run writes and git ignores", (
         "the cache exception's scope — without it the required test and "
         "lint runs violate the read-only rule")),
        (".ruff_cache, .hypothesis) are excepted", ("the exception's "
         "operative verb with its lint cache — 'are not excepted' fails")),
        ("quoted heredoc", "the quoted-heredoc rule for prose and command text"),
        ("never with an unquoted heredoc", "the unquoted-heredoc prohibition"),
        ("Never run a push, merge, close or branch-delete command", (
         "the guarded-command bar")),
    ])
    def test_read_only_token_present(self, token, lost):
        assert token in _clause("READ-ONLY"), (
            f"the cold prompt's READ-ONLY clause lost {lost} ({token!r})"
        )


class TestOperationalFactsClause:
    """A cold reviewer told to avoid the plan, review docs and CLAUDE.md
    cannot find the project's test and lint instructions there, so the
    prompt must carry them; without them its evidence shrinks to static
    tracing."""

    @pytest.mark.parametrize("token, lost", [
        ("{operational_facts}", "the slot the lead fills"),
        ("run the tests and the lint gate", "the instruction to use the facts"),
        ("Do not look for run instructions in the avoided paths", (
         "the bar on recovering run instructions from the avoided paths")),
        ("untracked docs/", "the path-convention fact (untracked docs/ is normal)"),
        ("When a re-run or the check below needs it, build the {head} clone: a clone of the worktree's local repository, made from its path and never from a remote URL, with its remote removed, under {scratch_dir}, checked out at {head}", (
         "the instruction to build the {head} clone, once, before both branches that use it")),
        ("If HEAD differs, re-run the same command once, with the same interpreter, by absolute path, in the {head} clone, never in the worktree, and do not report the worktree run: report that clone's run in its place", (
         "the moved-HEAD branch: one re-run in the {head} clone, never the worktree")),
        ("If the {head} clone cannot be built or the command cannot be run in it, on any run that needs it, report the result as unattributable because the worktree is not the {head} tree, naming HEAD or the paths that differ, not as a finding about the diff", (
         "unattributable only when the {head} clone cannot be built or run, on any run that needs it")),
        ("If only the status differs, re-run the same command with the same interpreter, by absolute path, in the {head} clone. Compare its status before and after", (
         "the status-only re-run in the {head} clone, same interpreter by absolute path")),
        ("After any run in the {head} clone, every path that differs between the {head} clone's status before and after its run is a reproduced path, and a path that changed in the worktree but does not change in the {head} clone came from outside the run and is not a finding about the diff", (
         "one reproduced-path rule for every run in the {head} clone: every path the clone's run changes")),
        ("If there is no reproduced path, the {head} clone's run stands for the diff. If there is any, run the same command the same way in a second such clone, checked out at the commit git merge-base {base} {head} prints in the worktree", (
         "the base-control run at the merge base, and no reproduced path leaves the clone's run standing")),
        ("Decide each reproduced path on its own. A reproduced path that also changes between that second clone's status before and after its run is a pre-existing defect: name it as pre-existing under the open questions, with the path and the command that wrote it, not as a finding about the diff", (
         "a base-reproduced write reported as pre-existing, not as a finding")),
        ("When every reproduced path is pre-existing, the {head} clone's run stands for the diff", (
         "the {head} clone's run as the result when every reproduced path is pre-existing")),
        ("For any test result you report, with or without a status change, a failing test is pre-existing only when the same test also fails, with the same command and interpreter, in a clone of the worktree's local repository, made from its path and never from a remote URL, with its remote removed, checked out at the commit git merge-base {base} {head} prints in the worktree: name each such test, with the command, under the open questions; any other failing test is a finding about the diff", (
         "the general per-test comparison with a merge-base clone, for every reported result")),
        ("A reproduced path that does not change in that second clone's run was written by the run itself, and it is a finding about the diff, whatever the other paths are", (
         "the change-only write reported as a finding about the diff, whatever the other paths are")),
    ])
    def test_operational_facts_token_present(self, token, lost):
        assert token in _clause("OPERATIONAL FACTS"), (
            f"the cold prompt's OPERATIONAL FACTS clause lost {lost} ({token!r})"
        )

    @pytest.mark.parametrize("text, banned", [
        ("build the clone described below", True),
        ("the clone defined later", True),
        ("see below for the clone", True),
        ("the merge-base check below", False),
        ("by the rules below for a run in that clone", False),
    ])
    def test_forward_pointer_scope(self, text, banned):
        # The pattern bans the deferring forms its comment lists and nothing else.
        assert bool(FORWARD_POINTER.search(text)) is banned, (
            f"FORWARD_POINTER {'missed' if banned else 'banned'} {text!r}; "
            "update the comment's list with the pattern"
        )

    def test_clones_are_made_from_the_local_repository(self):
        # A clone of the remote may lack the reviewed commit; every clone the
        # run receipt builds names the worktree's local repository.
        clause = _clause("OPERATIONAL FACTS")
        source = "a clone of the worktree's local repository, made from its path and never from a remote URL"
        assert clause.count(source) == 2, (
            "the cold prompt's {head} clone and merge-base clone must both be made "
            f"from the worktree's local repository ({source!r})"
        )
        assert "a clone of the repository with its remote removed" not in clause, (
            "the cold prompt names a clone without its source"
        )

    def test_tested_tree_is_checked_against_head_before_the_first_run(self):
        # Before and after a run can match while the worktree sits at another
        # commit or carries edits, so the tree is checked against {head} first.
        clause = _clause("OPERATIONAL FACTS")
        check = ("If, before the first test command you report, git rev-parse HEAD does not print {head} "
                 "or git status --porcelain --untracked-files=all shows anything other than an untracked docs/ directory, "
                 "run every test command you report in the {head} clone instead, with the same interpreter, by absolute path, "
                 "never in the worktree, and judge each such run by the rules below for a run in that clone.")
        assert check in clause, "the cold prompt no longer checks the tested tree against {head} before the first run"
        build = clause.find("build the {head} clone: a clone of the worktree's local repository")
        at = clause.find(check)
        moved = clause.find("If HEAD differs")
        assert -1 not in (build, at, moved) and build < at < moved, (
            "the tested-tree check must follow the {head} clone's definition and precede the moved-HEAD branch "
            f"(positions build={build}, check={at}, moved={moved})"
        )
        assert "An untracked docs/ directory is normal" in clause, (
            "the tested-tree check's docs/ allowance must match the prompt's own docs/ sentence"
        )

    def test_unbuildable_clone_exit_follows_both_branches(self):
        clause = _clause("OPERATIONAL FACTS")
        moved = clause.find("If HEAD differs")
        status_only = clause.find("If only the status differs")
        exit_ = clause.find("If the {head} clone cannot be built")
        assert -1 not in (moved, status_only, exit_) and moved < status_only < exit_, (
            "the cold prompt's unattributable exit must follow both the moved-HEAD "
            "and the status-only branches "
            f"(positions moved={moved}, status-only={status_only}, exit={exit_})"
        )
        assert "cannot be built" not in clause[moved:status_only], (
            "the cold prompt's unattributable exit sits inside the moved-HEAD "
            "branch, where the status-only re-run does not reach it"
        )

    def test_one_reproduced_path_rule_follows_both_branches(self):
        # Every run in the {head} clone (a re-run or an up-front clone run)
        # shares one rule for which paths are reproduced, placed
        # after both branches and the exit, so neither branch carries its own
        # rule that the other can override.
        clause = _clause("OPERATIONAL FACTS")
        moved = clause.find("If HEAD differs")
        exit_ = clause.find("If the {head} clone cannot be built")
        shared = clause.find("After any run in the {head} clone, every path that differs")
        decide = clause.find("Decide each reproduced path on its own")
        assert -1 not in (moved, exit_, shared, decide) and moved < exit_ < shared < decide, (
            "the cold prompt's reproduced-path rule must follow both branches "
            "and the unattributable exit, before the per-path decision "
            f"(positions moved={moved}, exit={exit_}, shared={shared}, decide={decide})"
        )
        branches = clause[moved:exit_]
        for stray in ("reproduced path", "outside the run", "also change there", "stands for the diff"):
            assert stray not in branches, (
                "the cold prompt's re-run branches carry their own "
                f"reproduced-path or outcome wording ({stray!r}); only the shared rule may"
            )
        assert clause.count("came from outside the run") == 1, (
            "the cold prompt must say once, in the shared rule, which paths "
            "came from outside the run"
        )

    def test_clone_rules_cover_every_run_in_the_clone(self):
        # The up-front check sends runs to the {head} clone that are not
        # re-runs, so the exit and the reproduced-path rule must name every
        # run in the clone, not the two re-run branches only.
        clause = _clause("OPERATIONAL FACTS")
        for phrase in ("cannot be run in it, on any run that needs it, report the result as unattributable because the worktree is not the {head} tree",
                       "After any run in the {head} clone, every path that differs"):
            assert phrase in clause, (
                f"the cold prompt's clone rules lost {phrase!r}"
            )
        for narrow in ("After either re-run", "after a moved HEAD or a status-only change alike"):
            assert narrow not in clause, (
                f"the cold prompt scopes a clone rule to re-runs only ({narrow!r}), "
                "so a run the up-front check sends to the clone is not covered"
            )

    def test_pre_existing_decision_reads_the_merge_base_run(self):
        # "Appears there" reads as "exists in that clone", and every tracked
        # file exists in a merge-base checkout; only a change during that
        # clone's own run makes a reproduced path pre-existing.
        clause = _clause("OPERATIONAL FACTS")
        decide = clause.find("Decide each reproduced path on its own")
        end = clause.find("For any test result you report", decide)
        assert -1 not in (decide, end), (
            "the cold prompt's per-path decision or the failing-test rule after it is missing"
        )
        decision = clause[decide:end]
        assert "appear" not in decision.lower(), (
            "the cold prompt's per-path decision says a path 'appears' in the "
            "merge-base clone; it must say the path changes during that clone's run"
        )
        for phrase in ("also changes between that second clone's status before and after its run",
                       "does not change in that second clone's run"):
            assert phrase in decision, (
                f"the cold prompt's per-path decision lost {phrase!r}"
            )

    def test_head_clone_defined_before_first_use(self):
        clause = _clause("OPERATIONAL FACTS")
        define = clause.find("build the {head} clone: a clone of the worktree's local repository")
        first_branch = clause.find("If HEAD differs")
        assert define != -1 and first_branch != -1 and define < first_branch, (
            "the cold prompt must define the {head} clone before the moved-HEAD "
            "branch, the first branch that uses it"
        )
        pointer = FORWARD_POINTER.search(clause)
        assert pointer is None, (
            "the cold prompt points forward to a clone it has not defined yet: "
            f"{pointer.group(0)!r}"
        )

    @pytest.mark.parametrize("token, lost", [
        ("run the project's tests", "how to run the project's tests"),
        ("venv", "the interpreter or venv form"),
        ("lint gate command", "the lint gate command"),
        ("path convention", "the path conventions"),
    ])
    def test_operational_facts_placeholder_defined(self, token, lost):
        lines = [ln for ln in _placeholder_list().splitlines() if "{operational_facts}" in ln]
        assert len(lines) == 1, "the {operational_facts} placeholder lost its definition line"
        assert token in lines[0], (
            f"the {{operational_facts}} definition lost {lost} ({token!r}) — "
            f"an under-equipped lane produces static-tracing evidence only"
        )


class TestQuestionClause:
    """The operative question. 'Does this diff implement the plan' is the
    warm lanes' question; the cold lane's value depends on asking the
    other one."""

    def test_question_phrase_present(self):
        assert '"what is wrong with this diff"' in _clause("QUESTION"), (
            "the cold prompt's QUESTION no longer asks 'what is wrong with "
            "this diff' — a drift toward the plan-conformance question "
            "would erase the frame break the lane exists to buy"
        )

    def test_question_names_replica_tests(self):
        assert "replica" in _clause("QUESTION"), (
            "the cold prompt's QUESTION lost its replica clause — tests that "
            "exercise a replica of production logic are where warm lanes "
            "agree with the story"
        )


class TestReportClause:
    """The REPORT shape that makes a null result legible."""

    @pytest.mark.parametrize("token, lost", [
        ("derived from the diff alone", ("the report's opening claim must "
         "come from the diff, never the PR description")),
        ("a nothing-found line for each severity", ("the per-severity explicit "
         "no-findings lines — absent findings and an absent review look "
         "identical without them")),
        ("a merge-block sentence, saying what would block a merge", ("the global merge judgement, required "
         "even when nothing would block")),
        ('or the line "no open questions"', ("the explicit none-form — "
         "without it an omitted element reads as 'none' and the merge gate "
         "passes vacuously")),
        ("the open questions you could not settle", ("the questions the diff could not settle — they "
         "get a disposition row like a HANDOFF's open_questions")),
        ("and each changed path whose diff hunk you did not read, with the reason: you could not read it, you judged it not review-relevant, or another reason, stated", ("the blocker report the "
         "persona's blocker exception relies on")),
        ("coverage boundary with its receipt", ("the required boundary — a partial review "
         "must be visible as partial")),
    ])
    def test_report_token_present(self, token, lost):
        assert token in _clause("REPORT"), (
            f"the cold prompt's REPORT clause lost {lost} ({token!r})"
        )

    @pytest.mark.parametrize("token", ["blocking", "suggestion", "nitpick"])
    def test_severity_enum_token_present(self, token):
        assert token in _clause("REPORT"), (
            f"the cold prompt's severity vocabulary lost {token!r} — the "
            f"review_finding journal event consumes this enum"
        )


class TestSpawnShape:
    """The spawn reference carries the anonymous-subagent shape, and the
    sentence around it requires that shape. A cold dispatch written by
    copying the warm template inherits name=/team_name=/the role prelude —
    a teammate spawn that joins the team and defeats the lane while every
    census stays green."""

    def test_subagent_type_is_general_purpose(self):
        ref = _spawn_reference()
        assert 'subagent_type="general-purpose"' in ref, (
            f"the cold spawn reference is not a general-purpose subagent: {ref!r}"
        )

    def test_spawn_description_is_the_fixed_literal(self):
        ref = _spawn_reference()
        assert 'description="Cold diff-only review"' in ref, (
            f"the cold spawn reference lost its fixed description literal — "
            f"the lead then invents one, and a warm-style description names "
            f"the reviewer as a specialist: {ref!r}"
        )

    def test_spawn_carries_description_and_prompt(self):
        ref = _spawn_reference()
        assert "description=" in ref and "prompt=" in ref, (
            f"the cold spawn reference lost its description/prompt params: {ref!r}"
        )

    def test_no_name_param(self):
        assert not NAME_PARAM.search(_spawn_reference()), (
            "the cold spawn reference carries name= — an anonymous "
            "subagent has none; naming it makes it addressable as a teammate"
        )

    def test_no_team_name_param(self):
        assert "team_name" not in _spawn_reference(), (
            "the cold spawn reference carries team_name= — that single "
            "param is what joins an agent to the team's task store and inbox"
        )

    def test_no_role_prelude(self):
        assert "YOUR PACT ROLE" not in _spawn_reference(), (
            "the cold spawn reference carries the teammate role prelude — "
            "the marker that routes a spawn into the teammate protocol"
        )

    @pytest.mark.parametrize("token, lost", [
        ("NO name=, NO team_name=, and NO teammate role prelude", (
         "the prohibition itself — the call literal alone is an example, "
         "not an instruction")),
        ("dispatched with every review, in the same parallel block as the warm reviewers", (
         "the always-dispatched, same-block rule — pinned with its left "
         "context so a negated 'not in the same parallel block' fails; "
         "dispatched after the warm reports, the lane inherits their "
         "findings as narrative")),
        ("Do not convert it to a teammate spawn", "the no-conversion rule"),
        ("do not create tasks for it", "the no-tasks rule"),
    ])
    def test_spawn_prose_present(self, token, lost):
        region = _strip_ticks(_paragraph("The cold reviewer is dispatched with"))
        assert token in region, (
            f"the cold spawn paragraph lost {lost} ({token!r})"
        )


class TestLifecycleOrder:
    """The lane runs as one ordered list of steps. The order arm holds the
    step labels' sequence; the once arm holds each listed rule's operative
    phrase to a single occurrence, case-insensitively, both in its home
    (the lane, or step 5's line) and in the whole file. A
    paraphrased second copy of a rule, or a rule absent from both lists,
    is not caught."""

    def test_lead_in_states_the_order_rule(self):
        assert "Run the cold lane once in each review round — the initial review, any later full review round, and each verify-only re-review — in the order below; each rule applies where it is written." in _lead_prose(), (
            "the lane lost its ordering lead-in"
        )

    def test_steps_in_order(self):
        labels = tuple(STEP_LABEL_LINE.findall(_lead_prose()))
        assert labels == LIFECYCLE_STEPS, (
            f"the cold lane's lifecycle steps changed: expected "
            f"{LIFECYCLE_STEPS!r}, found {labels!r}"
        )

    @pytest.mark.parametrize("term", RETIRED_LANE_STEMS)
    def test_retired_term_absent_from_lane(self, term):
        assert term not in _cold_section().lower(), (
            f"the cold lane again uses {term!r} — machinery the lane dropped "
            f"(restart, supersession, a moving re-check base, round "
            f"bookkeeping, the re-check skip, the old append-at-return "
            f"timing, the stop valve that released on any imPACT outcome, and "
            f"a fresh dispatch carrying the re-check message); "
            f"every round now reviews the whole PR with one retry, and a cold "
            f"report is held until every warm reviewer of its round is accepted "
            f"or stopped with TaskStop"
        )

    @pytest.mark.parametrize("text, retired", [
        ("the commit git merge-base {base} {head} prints in the worktree", False),
        ("the merge-base of the previous head", True),
        ("the merge base of the last round", True),
        ("the re-check base", True),
        ("against the moved base", True),
        ("against a new base", True),
        ("a newer base than {base}", True),
        ("when the base moved", True),
    ])
    def test_retired_stem_scope(self, text, retired):
        # The command name stays usable; each listed moving-base spelling is
        # refused, and the comment above says no other spelling is.
        hit = any(term in text.lower() for term in RETIRED_LANE_STEMS)
        assert hit is retired, (
            f"RETIRED_LANE_STEMS {'missed' if retired else 'refused'} {text!r}; "
            "update the comment's list with the stems"
        )

    def test_no_third_failure_term(self):
        assert "review-did-not-happen" not in _peer_review_text(), (
            "peer-review.md again uses 'review-did-not-happen' — a failure "
            "outcome nothing downstream reads; an incomplete report is 'not "
            "valid' and the lane's one failure outcome is 'did not run'"
        )

    @pytest.mark.parametrize("phrase, rule", ONCE_RULES)
    def test_rule_stated_once(self, phrase, rule):
        # Case-insensitive, so a copy that starts a sentence ('Ask one ...'
        # beside 'ask one ...') still counts. Once in the lane AND once in
        # the whole file: a verbatim copy pasted anywhere else (step 4, say)
        # is a second statement of the rule.
        in_lane = _cold_section().lower().count(phrase.lower())
        in_file = _peer_review_text().lower().count(phrase.lower())
        assert in_lane == 1 and in_file == 1, (
            f"{rule} must be stated once, in the cold lane ({phrase!r}): "
            f"the lane has {in_lane}, the file has {in_file} — a second copy "
            f"drifts from the first"
        )

    @pytest.mark.parametrize("phrase, expected, rule", EXACT_COUNT_RULES)
    def test_rule_stated_exact_count(self, phrase, expected, rule):
        in_lane = _cold_section().lower().count(phrase.lower())
        in_file = _peer_review_text().lower().count(phrase.lower())
        assert in_lane == expected and in_file == expected, (
            f"{rule} must occur exactly {expected} times, all in the cold "
            f"lane ({phrase!r}): the lane has {in_lane}, the file has {in_file}"
        )

    @pytest.mark.parametrize("phrase, rule", STEP5_ONCE_RULES)
    def test_step5_rule_stated_once_at_home(self, phrase, rule):
        home = _step5_item().lower().count(phrase.lower())
        in_file = _peer_review_text().lower().count(phrase.lower())
        assert home == 1 and in_file == 1, (
            f"{rule} must be stated once, in step 5 ({phrase!r}): step 5 "
            f"has {home}, the file has {in_file}"
        )


class TestLeadFacingRules:
    """Each lifecycle step's operative clauses, bound to its own step."""

    @pytest.mark.parametrize("step, token, lost", [
        ("Dispatch", "This lane skips the Task A + Task B sequence, the variety stamp, and the per-reviewer journal block", (
         "the skip sentence as one phrase — the per-reviewer procedure "
         "otherwise re-absorbs the cold lane")),
        ("Dispatch", 'reviewers array as the string "cold-reviewer"', (
         "the named review_dispatch string")),
        ("Spawn result", "record the subagent's agentId at once in the review doc's \"Cold report (verbatim)\" section", (
         "the agentId record at spawn — resume and HALT need it")),
        ("Spawn result", "with every placeholder value it was dispatched with", (
         "the full placeholder record — a fresh dispatch must reproduce every value")),
        ("Spawn result", "create the review doc with that section if it does not exist yet", (
         "the record's creation rule")),
        ("Spawn result", "keep it in a sibling file the review doc names; every mention of the record below means that file", (
         "the sibling-file rule")),
        ("While it runs", "SendMessage it HALT by its recorded agentId", "the HALT route"),
        ("While it runs", "the HALT lands at its next tool call, and it returns its report so far", (
         "the HALT timing and what comes back")),
        ("Return", "writes no HANDOFF and messages no one; its final report is its return", (
         "the return path")),
        ("Return", "Append every report verbatim to the record under its agentId", "the verbatim record"),
        ("Return", "while a warm reviewer of the report's round holds the release", (
         "the hold's trigger — a warm reviewer of the report's round holds the release")),
        ("Return", "hold the report in your own context and write it to no file", (
         "the hold and its write bar")),
        ("Return", "the review doc, a sibling file and a scratch file are the same leak", (
         "why no file is safe — a sibling or scratch file leaks like the review doc")),
        ("Return", "because a file this session writes reaches a live teammate's context when it changes", (
         "the causal clause — any file this session writes reaches a live teammate")),
        ("Return", "is one you dispatched in that round or reused in it by SendMessage", (
         "the holder set — dispatched in the round or reused in it by SendMessage")),
        ("Return", "until you accept a HANDOFF it delivered for that round", (
         "release end 1 — an accepted HANDOFF for that round")),
        # Closed by its semicolon: a condition appended after TaskStop (a
        # replacement's acceptance, say) would bring back the never-release.
        ("Return", "or until it is stopped with TaskStop;", (
         "release end 2 — any TaskStop, with nothing appended")),
        ("Return", "a replacement that /PACT:imPACT calls for holds the release from that moment", (
         "the replacement holds from the moment it is called for")),
        ("Return", "before you stop its predecessor or spawn it", (
         "the handover — the replacement holds before its predecessor's stop")),
        ("Return", "a TaskStop that reports the agent not found counts as stopped", (
         "a not-found TaskStop counts as stopped")),
        ("Return", "You accept a HANDOFF when you validate it, mark its task completed and send the acceptance SendMessage", (
         "the acceptance definition — validate, mark completed, send the acceptance")),
        ("Return", "a reviewer's task status is not a delivery", (
         "task status is not a delivery")),
        ("Return", "a task marked completed by termination, stall recovery or a redo is not an acceptance", (
         "a termination, stall or redo completion is not an acceptance")),
        ("Return", "Every other /PACT:imPACT outcome leaves the reviewer holding the release", (
         "every other imPACT outcome keeps the hold")),
        ("Return", "told to continue, augmented, escalated, sent to a redo or to /PACT:rePACT, or re-invoked", (
         "the enumerated imPACT outcomes that keep the hold")),
        ("Return", "and so does stall recovery that marks its task completed and spawns a new teammate without TaskStop", (
         "stall recovery without TaskStop keeps the hold")),
        ("Return", "until you stop the old teammate with TaskStop, which you do once the new teammate is spawned", (
         "the stall-recovery old teammate holds until stopped, once its successor is spawned")),
        ("Return", "that new teammate holds the release too", (
         "the stall-recovery teammate holds the release too")),
        ("Return", "The hold delays writes and messages only", (
         "the hold's scope — writes and messages")),
        ("Return", "does not delay triage", (
         "the write/decide boundary — triage is not delayed")),
        ("Return", "every other file of your own that would carry a finding or a disposition", (
         "the hold's file-set extension")),
        ("Return", "the synthesis included", (
         "the synthesis named in the hold's file set")),
        ("Return", "every review_finding journal write", (
         "the hold's journal-write extension")),
        ("Return", "It also covers what a reviewer that holds the release can read", (
         "the hold covers what a holder can read")),
        ("Return", "put no held cold finding in a SendMessage to that reviewer or to the secretary", (
         "the message bar — no held finding to a holder or the secretary")),
        ("Return", "in the subject, description or metadata of a task assigned to that reviewer or named in its task", (
         "the task-content bar — a holder's task and tasks named in it")),
        ("Return", "or in the subject, description or metadata of any task you create", (
         "the created-task bar — subject, description and metadata of any task you create")),
        # Closed by its period: the bare phrase is a prefix of the old
        # "every task's subject" reason and would survive its return.
        ("Return", "because every teammate can read every task.", (
         "why every task you create is barred — every teammate can read every task")),
        ("Return", "The hold does not cover the spawn-time agentId and placeholder record, which **Spawn result** requires at once.", (
         "the hold's one write exemption — the spawn record, and nothing else")),
        ("Return", "If you can no longer reproduce a held report verbatim", (
         "the unreproducible-report fallback trigger")),
        ("Return", "follow **No report or an invalid one** for a report other than a same-round re-check, treating it as no report", (
         "the non-re-check fallback route")),
        ("Return", 'bound may already be spent, in which case the round ends with the "Cold lane did not run" row and line', (
         "the spent-bound outcome — the round ends with the did-not-run row and line")),
        ("Return", "follow **Re-check** for a lost same-round re-check report, whose fallback makes the valid first-round report the round's end state, with no fresh dispatch", (
         "the lost same-round re-check fallback and its no-fresh-dispatch outcome")),
        ("Return", "Append the held report and write the held files", (
         "the release action — append the held report and write the held files")),
        ("Return", "when no warm reviewer of the report's round still holds the release", (
         "the release condition — no warm reviewer of the round still holds the release")),
        ("Return", "in every case before you write the synthesis", (
         "the append-before-synthesis-write ordering")),
        ("Return", "is making no progress counts as a stop", (
         "the progress state — a reviewer still working is not a stop")),
        ("Return", "has delivered no HANDOFF", (
         "the first clause — no HANDOFF delivered")),
        ("Return", "you rejected its HANDOFF and it has drawn no revised HANDOFF", (
         "the second clause's delivery half — no revised HANDOFF after a rejection")),
        ("Return", "run /PACT:imPACT on it", (
         "the stopped-reviewer action — run imPACT on the stop")),
        ("Return", "the stop itself releases nothing", (
         "the stop is not a release")),
        ("Return", "whose HANDOFF is delivered and awaiting your decision", (
         "the exclusion's subject — a delivered HANDOFF awaiting decision")),
        ("Return", "is not a stop, and it holds the release", (
         "the exclusion — a delivered HANDOFF awaiting decision is not a stop")),
        ("Return", "A reviewer that becomes live again in the round", (
         "the re-hold subject — a reviewer live again in the round")),
        ("Return", "its HANDOFF rejected and under revision", (
         "the re-hold trigger — a rejected HANDOFF under revision")),
        ("Return", "re-dispatched by /PACT:imPACT", (
         "the re-hold trigger — an imPACT re-dispatch")),
        ("Return", "sent new work by SendMessage", (
         "the re-hold trigger — new work by SendMessage")),
        ("Return", "or resumed after a TaskStop by any SendMessage to its name", (
         "the re-hold trigger — any message resumes a stopped reviewer")),
        # Closed by its period, for the same reason as release end 2.
        ("Return", "holds the release again until you accept its new HANDOFF or it is stopped with TaskStop.", (
         "the re-hold and its two ends, with nothing appended")),
        ("Return", "A report not cut short by a HALT is a blocker report when its coverage boundary names a changed path whose diff hunk it did not read for any reason, or none, other than that the path is not review-relevant", (
         "the blocker trigger with its HALT carve-out, matching REPORT's reasons")),
        ("Return", "or a path it judged not review-relevant that you judge clearly review-relevant", (
         "the lead's reclassification and its bound ('clearly')")),
        ("Return", "a skipped path that is not review-relevant (a version bump, a lockfile, a generated file) and a path read but whose tests did not run are coverage notes", (
         "the trigger's boundary — untested or irrelevant is not a blocker")),
        ("Return", "Record any placeholder values /PACT:imPACT corrects as a labelled lead line in the record, appended immediately after the report it corrects", (
         "the record of imPACT's corrections and its append position")),
        ("Return", "as soon as /PACT:imPACT returns when that report is already in the record", (
         "the correction line's in-record branch — append it when imPACT returns")),
        ("Return", "while that report is held, hold the line with it and append it immediately after the report at the release", (
         "the correction line's held branch — held with the report, appended after it at the release")),
        ("Return", "Run /PACT:imPACT on a blocker report, and do not synthesize the lane as clean", (
         "the blocker route and the bar on reading a blocked lane as clean")),
        ("Validity", "A report cut short by a HALT, or a blocker report, is never valid", (
         "the HALT and blocker invalidity rule")),
        ("Validity", "a severity, file:line and failure scenario for each finding", (
         "the per-finding fields, bound with their quantifier")),
        ("Validity", "; otherwise it is not valid", (
         "the validity consequence — an incomplete report is not valid, and the next step handles it")),
        ("No report or an invalid one", "When a first-round cold dispatch returns no report or a report that is not valid, run one fresh cold dispatch", (
         "the re-dispatch trigger, scoped to a first-round dispatch")),
        ("No report or an invalid one", "A same-round re-check resume that returns no report or a report that is not valid, or cannot be resumed, follows **Re-check** instead: the valid first-round report is the round's end state, with no fresh dispatch", (
         "the re-check resume's exclusion from the fresh dispatch")),
        ("No report or an invalid one", "after any HALT and any /PACT:imPACT are resolved", (
         "the re-dispatch timing")),
        ("No report or an invalid one", "as a first-round review with the placeholders as /PACT:imPACT corrected them; in a verify-only re-review it is the round's first-round review under **Re-check**, with that rule's one same-round re-check", (
         "the re-dispatch's shape — a first-round review, never a fresh re-check")),
        ("No report or an invalid one", "Each round gets that one fresh dispatch at most", (
         "the per-round bound — no retry loop")),
        ("No report or an invalid one", "If it also returns no valid report, or /PACT:imPACT does not resolve the blocker, the cold lane did not run for this round", (
         "the did-not-run outcome, both causes")),
        ("No report or an invalid one", 'add the status row "Cold lane did not run" to the recommendations table', (
         "the did-not-run table row")),
        ("No report or an invalid one", 'the line "Cold lane did not run." to the merge-readiness statement, each naming the blocker when there was one', (
         "the did-not-run merge line")),
        ("No report or an invalid one", "When that dispatch returned a blocker report, /PACT:imPACT still triages it, and its corrections apply when the next round fills the placeholders", (
         "the retry blocker's triage and its carry into the next round")),
        ("No report or an invalid one", "The status row carries no severity, so step 4 does not route it", (
         "the row's routing — the lead invents no severity")),
        ("No report or an invalid one", "Do not treat completion of the spawn as the review", (
         "the completion-is-not-review rule")),
        ("Synthesis", 'Wait for the round\'s end state — a valid cold report or the "Cold lane did not run" line — before synthesizing', (
         "the wait rule, naming both end states and requiring a valid report")),
        ("Synthesis", "While a warm reviewer of this round still holds the release", (
         "the synthesis hold's trigger — a warm reviewer of this round still holds the release")),
        ("Synthesis", "hold the synthesis in your own context", (
         "the synthesis hold while warm reviewers are live")),
        ("Synthesis", "write no file that carries a finding or a disposition", (
         "the synthesis hold's write bar — a finding or a disposition")),
        ("Synthesis", "the release **Return** gives", (
         "the synthesis hold's release — the one **Return** gives")),
        ("Synthesis", "Every cold finding in the record ends in exactly one disposition", (
         "the disposition rule — every finding closes, exactly once")),
        ("Synthesis", "resolved, when a valid cold report marks it so", "the resolved disposition"),
        ("Synthesis", "verified invalid, when you find file:line evidence in the changed code at {head} that the finding is wrong", (
         "the verified-invalid disposition and its evidence bar — changed code, not a plan or review doc")),
        ("Synthesis", 'or declined, when the user declines it at Step C, routes it to a tracked GitHub issue there, answers "No" at Step A, which declines every cold minor and future finding, or declines it at the merge-readiness question below, or, for a cold minor or future finding, when the greedy-fix exclusion summary excludes it from fixing', (
         "the declined disposition and its five routes, the greedy route scoped to minors and futures")),
        ("Synthesis", "Record every disposition, resolved included, as its own line in the record, labelled as yours, with the evidence for a verified-invalid finding, and never edit the verbatim reports", (
         "the record discipline — every disposition, resolved included, is a lead line")),
        ("Synthesis", "a finding has no disposition until that line exists, and the re-check list and the merge gate read these lines only", (
         "the line-is-the-disposition rule and its readers")),
        ("Synthesis", "List each verified-invalid blocking cold finding, with its evidence, in the recommendations table as a status row with no severity, which step 4 does not route", (
         "the user-visible invalidation, kept out of step 4's fixer routing")),
        ("Synthesis", "When only blocking cold findings with no disposition hold merge readiness, ask one AskUserQuestion per finding", (
         "the per-finding merge-readiness question and its trigger")),
        ("Synthesis", "filling each slot in angle brackets from that finding in the record", (
         "the question's slot-filling rule")),
        ("Synthesis", 'the question "Cold finding [<severity>] <file:line>: <finding text>. This blocking finding has no disposition. Decline it, or run one more verify-only re-review round?"', (
         "the question's literal text")),
        ("Synthesis", '"Decline it", described as "Record it as declined by you; it no longer holds merge readiness."', (
         "the decline option's description")),
        ("Synthesis", '"Run one more verify-only re-review round", described as "Run one verify-only re-review round in which the cold re-check checks it."', (
         "the re-review option's description")),
        ("Synthesis", "However many findings choose it, run one such round; it runs the cold lane only, per **Re-check**, whose re-check lists every finding still without a disposition", (
         "the one-round bound on re-review answers and its scope")),
        ("Synthesis", 'with the literal options "Decline it"', "the question's decline option"),
        ("Synthesis", '"Run one more verify-only re-review round"', "the question's re-review option"),
        ("Synthesis", "marking the recommended one with the (recommended) suffix and a one-line rationale as in C.2", (
         "the question's recommendation convention")),
        ("Synthesis", "Choosing the second option starts that verify-only re-review round, in which the cold re-check can mark the finding", (
         "what the re-review option does")),
        ("Synthesis", 'Append the synthesis to the review doc and leave the "Cold report (verbatim)" record intact', (
         "the bar on rewriting the verbatim record")),
        ("Synthesis", "Journal each cold finding per the review_finding journal step", (
         "the journal landing")),
        ("Synthesis", "Give each open question in a first-round or re-check cold report a row", (
         "the open-question rows")),
        ("Remediation", "Never use the cold reviewer as a fixer and never reassign it", "the never-a-fixer rule"),
        ("Remediation", "route its findings to warm fixers", "where its findings go"),
        ("Remediation", "Send it no message other than a HALT, the re-check message, or the rebuild message", (
         "the bar on any other message")),
        ("Remediation", "or the rebuild message **Review scratch: root moved** defines.", (
         "the sub-step that defines the rebuild message")),
        ("Re-check", "In each verify-only re-review, dispatch the cold prompt as a first-round review, with each placeholder value that a lead line of corrections in the record changed taken from the most recent line that changed that placeholder, except {base} and {head}, which follow their definitions", (
         "the unconditional first-round dispatch, filled from the latest corrections, with base and head always fresh")),
        ("Re-check", "when that review is valid and the record holds earlier findings with no disposition, resume its subagent once in the same round with the re-check message listing every one of them, whichever report raised it, and that re-check's report is the round's end state", (
         "the one same-round re-check of every earlier undisposed finding")),
        ("Re-check", "if that re-check is not valid or not possible, the valid first-round report is the round's end state instead, with no fresh dispatch, and the earlier findings keep no disposition until the next round's re-check", (
         "the same-round re-check's fallback — the valid first round stands, no retry")),
        ("Re-check", "The re-check message is the paragraph below followed by the listed findings", (
         "the message composition — checklist plus findings")),
        ("Re-check", "copied verbatim from the record, never from synthesized rows", (
         "the findings' source")),
        ("Re-check", "Do not describe the fixes", "the bar on narrating the fixes"),
        ("Re-check", "calls for the rebuild message, the re-check message starts with it", (
         "a same-round re-check after a moved root leads with the rebuild message")),
        ("Re-check", "When **Review scratch: root moved** calls for the rebuild message", (
         "the sub-step that calls for the rebuild message")),
        ("Failed cycle", "Cold findings count under the **Failed cycle** test exactly like any reviewer's", (
         "the link to the cycle test")),
    ])
    def test_step_clause_present(self, step, token, lost):
        assert token in _step(step), f"the {step!r} step lost {lost} ({token!r})"

    def test_no_reference_points_at_the_bare_dispatch_step(self):
        """Every bold reference to a sub-step, of any kind a sub-step heading uses
        (**Dispatch: ...**, **Review scratch: ...**), names one that exists: the rules
        once under the bare **Dispatch** step now live in its sub-steps."""
        text = _peer_review_text()
        assert "**Dispatch**" not in text, "peer-review.md points at the bare **Dispatch** step"
        # Only bold text that opens its paragraph is a heading; one inside a sentence is a reference.
        headings = set(re.findall(r"(?m)^\*\*([A-Z][^*:\n]*: [^*\n]+)\.\*\*", text))
        kinds = "|".join(sorted(re.escape(heading.split(": ", 1)[0]) for heading in headings))
        body = re.sub(r"(?m)^\*\*[A-Z][^*:\n]*: [^*\n]+\.\*\*", "", text)  # without the headings themselves
        references = set(re.findall(rf"\*\*((?:{kinds}): [^*\n]+?)[.:]?\*\*", body))
        assert {reference.split(": ", 1)[0] for reference in references} >= {"Dispatch", "Review scratch"}, references
        assert references <= headings, sorted(references - headings)

    @pytest.mark.parametrize("label, token", [
        ("Review scratch: refusals", "the round is ended as **Dispatch: round end** defines."),
        ("Review scratch: refusals", (
         "A mid-round refusal is never the round-not-started case **Dispatch: re-run limits** describes for the cold call.")),
    ])
    def test_warm_scratch_rules_point_at_the_dispatch_sub_step_holding_them(self, label, token):
        """Each warm scratch sub-step names the Dispatch sub-step that holds the rule
        it defers to: the round end and the refused round-start begin."""
        assert token in _substep(_review_scratch_block(), label), (label, token)

    @pytest.mark.parametrize("step, gone", [
        ("Remediation", "**Review scratch** defines"),
        ("Re-check", "When **Review scratch** calls"),
    ])
    def test_step_names_the_rebuild_message_sub_step(self, step, gone):
        """The rebuild message is defined in **Review scratch: root moved**, not the bare step."""
        assert gone not in _step(step), f"the {step!r} step points at the bare label ({gone!r})"

    @pytest.mark.parametrize("token, lost", [
        ("SendMessage to the agentId of the cold subagent that returned the most recent valid report", (
         "the resume target")),
        ("with the re-check message as the whole message", "the bar on adding anything to the resume"),
    ])
    def test_resume_paragraph_present(self, token, lost):
        region = _strip_ticks(_paragraph("Send the re-check message by resume"))
        assert token in region, f"the resume paragraph lost {lost} ({token!r})"

    @pytest.mark.parametrize("token, lost", [
        ("RE-REVIEW CHECKLIST:", "the checklist's literal lead-in"),
        ("This replaces REPORT for this review", "the re-check report shape"),
        ("git diff {base}...{head}", "the diff the re-check runs, in defined placeholders"),
        ("For each new issue, give its severity (blocking, suggestion or nitpick), file:line and a concrete failure scenario", (
         "the new-issue fields the Failed cycle test needs")),
    ])
    def test_re_check_message_present(self, token, lost):
        assert token in _checklist_quote(), f"the re-check message lost {lost} ({token!r})"

    @pytest.mark.parametrize("token, lost", [
        ("policy files", "the warm lanes' reading of project policy"),
        ("the architect lane owns project-policy conformance", "the named owner of policy conformance"),
        ("against itself", "the cold lane's frame — the code's own claims"),
    ])
    def test_division_token_present(self, token, lost):
        region = _paragraph("Division of labour")
        assert token in region, f"the division-of-labour sentence lost {lost} ({token!r})"


class TestCopyPasteGuard:
    """No warm dispatch-machinery token occurs in the section. The task-tool
    names are allowed inside CHANNELS, which bars them, and nowhere else."""

    @pytest.mark.parametrize("token, origin", [
        ("pact-{reviewer-type}", "the warm subagent_type placeholder"),
        ("{reviewer-name}", "the warm name/prompt placeholder"),
        ("{reviewer-type}", "the warm reviewer-type placeholder"),
        ("{feature}", "the warm task-subject placeholder"),
        ('team_name="{team_name}"', "the warm Agent call's team binding"),
        ("YOUR PACT ROLE", "the warm spawn literal's role prelude"),
        ("PACT:pact-team-registration", "the register first-action the warm literal mandates"),
        ("--type variety_assessed", "the per-reviewer journal write the cold lane skips"),
        ("{lead_address}", "the warm prompt's lead-routing line"),
        ("teachback", "the warm gate a paraphrased warm brief still names"),
        ("-plan.md", "a handed plan path"),
    ])
    def test_warm_token_absent_from_cold_section(self, token, origin):
        assert token not in _cold_section(), (
            f"the cold lane section contains {token!r} ({origin}) — the "
            f"copy-paste signature of a warm dispatch, which hands the "
            f"lane exactly the narrative it exists to avoid"
        )

    @pytest.mark.parametrize("token", ["TaskCreate", "TaskUpdate", "TaskList", "TaskGet"])
    def test_task_tool_named_only_in_channels(self, token):
        section = _cold_section()
        outside = section.replace(_clause("CHANNELS"), "")
        assert token not in outside, (
            f"the cold lane section names {token!r} outside the CHANNELS "
            f"clause — inside CHANNELS it is barred, anywhere else it is the "
            f"warm task machinery"
        )


class TestLanePlacement:
    """The lane's satellite surfaces in peer-review.md."""

    def test_cold_reviewer_in_always_included_list(self):
        assert "- **Cold reviewer**" in _standard_combination_block(), (
            "the cold reviewer is not in the always-included reviewer "
            "combination — the design decision is ALWAYS, not conditional"
        )

    def test_example_tree_labels_it_subagent(self):
        lines = [ln for ln in _peer_review_text().splitlines() if '"cold-reviewer' in ln and "──" in ln]
        assert len(lines) == 1, "the example tree lost its cold-reviewer row"
        assert "[Subagent]" in lines[0] and "not a task" in lines[0], (
            f"the example tree's cold row no longer reads as a [Subagent] "
            f"that is not a task: {lines[0]!r}"
        )

    def test_reuse_table_routes_cold_findings_away(self):
        row = _table_row(_peer_review_text(), "Cold reviewer", "peer-review.md Reuse table")
        assert "Never a fixer" in row, (
            f"the Reuse table's cold row no longer says the cold reviewer is "
            f"never a fixer: {row!r}"
        )

    @pytest.mark.parametrize("token, lost", [
        ("general-purpose", "the type carrying no PACT agent-memory store"),
        ("type comparison by construction", ("the scoped claim — only the type "
         "comparison is satisfied structurally")),
        ("no PACT agent-memory store", "the mechanism behind the claim"),
        ("closed by the cold prompt's DISREGARD instruction, not by construction", (
         "the honest bound — the memory index is closed by instruction")),
    ])
    def test_clause_satisfaction_paragraph(self, token, lost):
        region = _region(
            _peer_review_text(), "The cold reviewer lane satisfies",
            "the REVIEWER-MEMORY-CHANNEL clause",
        )
        assert token in region, f"the clause-satisfaction paragraph lost {lost} ({token!r})"


class TestOutsideSectionRules:
    """Rules elsewhere in the two files that scope warm-lane machinery away
    from the cold lane, or add the cold report to synthesis. Each phrase is
    specific enough to occur once, so a file-wide match is still site-bound;
    the uniqueness is asserted, not assumed."""

    @pytest.mark.parametrize("which, phrase, lost", [
        ("pr", "Each warm reviewer dispatch creates **two tasks**", (
         "the warm scoping of the two-task dispatch")),
        ("pr", "Spawn all warm reviewers in parallel (multiple `Agent` calls in one response); the cold reviewer's spawn joins that response per the Cold Reviewer Lane", (
         "the warm spawn line deferring the same-block rule to the lane")),
        ("pr", "Each warm reviewer should state", "the warm scoping of the intent statement"),
        ("pr", "takes the place of a teachback", "what stands in for the cold lane's teachback"),
        ("pr", "When a warm reviewer's findings need fixing", (
         "the warm scoping of reviewer-to-fixer reuse")),
        ("pr", "Warm: faster than the initial review; cold: a full first-round review each round, plus a re-check when **Re-check** calls for one", (
         "the Verify-Only duration row: the cold lane's full first round each round")),
        ("pr", "Warm: confirm each finding was addressed; cold: a first-round review, then one re-check by resume when that review is valid and earlier cold findings with no disposition remain, per **Re-check**", (
         "the Verify-Only depth row: a cold first round every round, then the conditional re-check")),
        ("pr", "Reuse the warm reviewer who found the issues; for the cold lane, dispatch a fresh cold subagent for the first-round review and resume that subagent for any re-check, per **Re-check**", (
         "the Verify-Only re-review routing: a fresh cold subagent each round, resumed for any re-check")),
        ("pr", "and per open question in each first-round or re-check cold report,", (
         "the synthesis row for each cold open question")),
        ("pr", "every cold open question carries a disposition", (
         "the merge gate on cold open questions — without it the gate "
         "passes vacuously for the lane")),
        ("pr", 'AND the cold lane\'s round ended in a valid cold report, or the statement carries the line "Cold lane did not run."', (
         "the merge gate on the cold lane's outcome — without it a "
         "did-not-happen lane merges silently")),
        ("pr", "AND no blocking cold finding in the record lacks a disposition; when only such findings hold it, use the per-finding question in **Synthesis** of the Cold Reviewer Lane)", (
         "the merge gate on undisposed blocking cold findings — scoped to "
         "blocking so a declined minor cannot hold the merge")),
        ("pr", "| **Scope** | Warm: only files changed during remediation; cold: the whole PR, per the Cold Reviewer Lane |", (
         "the Verify-Only scope split — the cold re-check reviews the whole PR")),
        ("pr", "Name each verified-invalid blocking cold finding, with its evidence, in that statement", (
         "the merge-readiness statement's invalidation list — the user sees each closure before merging")),
        ("pr", "Handle recommendations by severity (a status row with no severity from the Cold Reviewer Lane is not routed)", (
         "step 4's skip of status rows")),
        ("pr", "This summary is the decline route for each excluded cold minor or future finding (see **Synthesis** in the Cold Reviewer Lane)", (
         "the greedy-fix decline pointer")),
        ("pr", "this is the Step A decline of the cold minor and future findings (see **Synthesis** in the Cold Reviewer Lane)", (
         "the Step A decline pointer")),
        ("pr", "Warm verify-only reviewers see a narrow remediation diff", (
         "the new-issue verification note scoped to warm reviewers")),
        ("pr", "project-policy conformance of the changed files", (
         "the architect lane's policy-conformance mission")),
        ("pr", "Warm reviewer agent tasks (architect, test-engineer, domain specialists); the cold reviewer gets no task", (
         "the overview's task-creation step scoped to warm reviewers")),
        ("pr", "Review task addBlockedBy = [warm reviewer IDs]", "the overview's blocking step"),
        ("pr", "Monitor until the warm reviewers complete and the cold lane reaches its round's end state (see **Synthesis** in the Cold Reviewer Lane)", (
         "the overview's wait on the cold report — the parent task's "
         "blockers cannot hold it")),
        ("pr", 'Warm reviewer tasks status = "completed"', "the overview's completion step"),
        ("pr", 'Warm reviewer tasks status = "in_progress"', "the overview's start step"),
        ("pr", "Dispatch the warm reviewers and the cold reviewer in parallel", (
         "the overview's dispatch step naming both lanes")),
        ("pr", "Dispatch **at least 3 warm reviewers in parallel**, plus the cold reviewer", (
         "the reviewer count scoped to warm reviewers")),
        ("pr", '"reviewers": ["{reviewer1}", "{reviewer2}", "cold-reviewer"]', (
         "the review_dispatch template's cold entry")),
        ("pr", "For a cold reviewer finding, set `reviewer` to `cold-reviewer`", (
         "the journal step's cold line")),
        ("pr", "omit `task_id` from both the write and the read-back match", (
         "the journal step's task_id rule for a cold finding")),
        ("persona", ", and project-policy conformance of the changed files", (
         "the persona's architect mission")),
        ("persona", "Invoke **at least 3 warm reviewers in parallel**, plus the cold reviewer", (
         "the persona's reviewer count scoped to warm reviewers")),
        ("persona", "After the warm reviews complete and the cold lane reaches its round's end state (see the Cold Reviewer Lane in the `peer-review` command)", (
         "the persona's wait on the cold report")),
        ("persona", "Each message lands at the teammate's next idle boundary; this timing is for teammates, not the peer-review cold reviewer", (
         "the fan-out's idle-boundary timing scoped away from the cold reviewer")),
        ("persona", "teammate `SendMessage` communication", (
         "the NEVER rule's scope — teammate messaging, not every SendMessage")),
        ("persona", "that the lead still reaches by `SendMessage` to its agentId", (
         "the persona's resume route")),
        ("persona", "A running peer-review cold reviewer owns no task, so this loop does not reach it: HALT it as the Cold Reviewer Lane in the `peer-review` command says", (
         "the HALT route for a reviewer with no task")),
        ("persona", "The peer-review cold reviewer is the exception: its prompt is sent verbatim and already says how it reports a blocker", (
         "the blocker-protocol exception")),
        ("persona", "The peer-review cold reviewer's prompt is fixed by its command and takes none of it", (
         "the prompting-structure exception")),
    ])
    def test_outside_phrase_present_once(self, which, phrase, lost):
        text = _peer_review_text() if which == "pr" else _persona_text()
        count = text.count(phrase)
        assert count == 1, (
            f"{'peer-review.md' if which == 'pr' else 'the persona'} should carry "
            f"{lost} exactly once ({phrase!r}), found {count}"
        )


class TestPlaceholderDefinitions:
    """The two re-review-sensitive placeholders say exactly which ref to
    use, so the lead never invents one."""

    @pytest.mark.parametrize("name, token, lost", [
        ("{base}", "freshly fetched remote-tracking ref", (
         "the ref kind — a stale local base widens the triple-dot diff")),
        ("{base}", "or the commit of the freshly fetched base tip where no such ref exists", (
         "the base where no remote-tracking ref exists")),
        ("{base}", "Use it in every round, so the diff is always the whole PR", (
         "the fixed base — every round reviews the whole PR")),
        ("{head}", "the head commit of the PR.", "the head value"),
    ])
    def test_placeholder_definition(self, name, token, lost):
        lines = [ln for ln in _placeholder_list().splitlines() if ln.startswith(f"- `{name}`")]
        assert len(lines) == 1, f"the placeholder list lost its {name} line"
        assert token in lines[0], f"the {name} definition lost {lost} ({token!r})"


class TestClassGuards:
    """Mechanical guards for three defect classes, so a new member cannot
    join silently.

    (a) Every placeholder used anywhere in the section — the prompt, the
    routes and the re-review checklist — is defined in the placeholder
    list, and no angle-bracket slot (<old-head> style) stands in for one.
    CANNOT CATCH: a value the lead must supply that is written as plain
    words ('the old commit') instead of a slot.

    (b) Each validity list carries every element its report contract
    requires. The element keys are an explicit map, asserted to occur in
    the contract itself, and the contract's element count is asserted, so
    adding an element to REPORT fails here until the map and both lists
    follow. The count splits REPORT on ';', and that premise is itself
    asserted: each mapped element must sit in its own ';' segment. Each
    validity list must also carry no negator (without, except, optional,
    not, unless, may omit) between its marker and its consequence. The
    first-round list must also require the diff-claims opening, which sits
    outside REPORT's ';' list; the re-check's per-finding elements are bound
    with their quantifier ('every listed finding', 'each new issue').
    CANNOT CATCH: an element the lists name with a noun the contract does
    not use; an element added to REPORT inside an existing ';' segment; a
    negation phrased without those words or placed outside the list span;
    an element added to the re-check checklist (no count is kept there).

    (c) Every paragraph in either file that names reviewers alongside the
    warm machinery (TaskCreate, TaskUpdate, TaskList, TaskGet, Task A,
    Task B, team_name, HANDOFF, open_questions, teachback, task_id, reuse)
    says warm or cold in its own words, or sits in the inventory
    below, whose entries are scoped by a qualified sentence in their
    container. The inventory must match exactly, so a new unqualified
    paragraph fails, and so does an entry that stopped matching. Each
    paragraph in WARM_SCOPE_BOUND, which the census passes only through an
    incidental warm word inside it, must also sit under its scope sentence
    with no heading or '---' rule between them. CANNOT
    CATCH: whether a qualified paragraph is right about the cold lane — the
    census detects a candidate for a human to classify, it does not judge
    one; nor a warm-only rule worded without the trigger words.
    """

    def test_every_placeholder_in_the_section_is_defined(self):
        # {plugin_root} is the session-context placeholder the journal blocks in
        # the same command files use; the lead fills it from the SessionStart
        # "Plugin root:" line. The exemption is LEAD-FACING ONLY: inside the
        # fenced prompt the placeholder list is the only definition, so
        # {plugin_root} there is an undefined placeholder like any other.
        defined = set(PLACEHOLDER.findall(_placeholder_list()))
        prompt = _prompt()
        assert "{plugin_root}" not in prompt, (
            "the fenced cold prompt carries the session {plugin_root} "
            "placeholder; the prompt's placeholder list does not define it, and "
            "the session placeholder is for lead-facing prose only"
        )
        prompt_used = set(PLACEHOLDER.findall(prompt))
        assert prompt_used <= defined, (
            f"the cold prompt uses placeholders the lead is never told how to "
            f"fill: {sorted(prompt_used - defined)!r}"
        )
        lead_prose = _lead_prose().replace(_placeholder_list(), "")
        lead_used = set(PLACEHOLDER.findall(lead_prose)) - {"{plugin_root}"}
        assert lead_used <= defined, (
            f"the cold lane's lead-facing prose uses placeholders the lead is "
            f"never told how to fill: {sorted(lead_used - defined)!r}"
        )

    def test_no_angle_bracket_slots(self):
        slots = ANGLE_SLOT.findall(_cold_section())
        assert not slots, (
            f"the cold lane uses angle-bracket slots outside the placeholder "
            f"list, which the lead fills by inference: {slots!r}"
        )

    def test_report_element_count(self):
        tail = _clause("REPORT").split("Then give ", 1)
        assert len(tail) == 2, "the REPORT clause lost its 'Then give' element list"
        elements = [e for e in tail[1].split(";") if e.strip()]
        assert len(elements) == len(REPORT_ELEMENTS_KEYS) + 1, (
            f"the REPORT clause now lists {len(elements)} elements; the "
            f"validity map holds the findings plus {len(REPORT_ELEMENTS_KEYS)}. "
            f"Add the new element to REPORT_ELEMENTS_KEYS and to both validity "
            f"lists"
        )

    def test_report_elements_are_semicolon_separated(self):
        """The element count above splits on ';'. This holds that premise:
        each mapped element sits in its own ';' segment, so merging two
        elements into one comma list, or dropping the ';' between them,
        fails here instead of silently changing the count."""
        segments = _clause("REPORT").split("Then give ", 1)[-1].split(";")
        homes = {key: [i for i, s in enumerate(segments) if key in s] for key in REPORT_ELEMENTS_KEYS}
        assert all(len(h) == 1 for h in homes.values()), (
            f"a REPORT element is not in exactly one ';' segment: {homes!r}"
        )
        assert len({h[0] for h in homes.values()}) == len(REPORT_ELEMENTS_KEYS), (
            f"two REPORT elements share one ';' segment: {homes!r} — the "
            f"element count can no longer see an added element"
        )

    @pytest.mark.parametrize("marker", [FIRST_ROUND_VALIDITY, RECHECK_VALIDITY])
    def test_validity_list_ends_not_valid(self, marker):
        region = _paragraph(marker)
        span = _validity_sentence(marker)
        tail = region[region.find(span) + len(span):]
        assert tail.startswith(VALIDITY_CONSEQUENCE), (
            f"the list after {marker!r} no longer ends {VALIDITY_CONSEQUENCE!r} "
            f"— each list must carry its own consequence, or a flipped one "
            f"hides behind the other list's"
        )

    @pytest.mark.parametrize("marker", [FIRST_ROUND_VALIDITY, RECHECK_VALIDITY])
    def test_validity_list_has_no_negator(self, marker):
        span = _validity_sentence(marker)[len(marker):]
        hits = VALIDITY_NEGATOR.findall(span)
        assert not hits, (
            f"the validity list after {marker!r} carries {hits!r} — an element "
            f"named as optional or excepted still matches its key"
        )

    @pytest.mark.parametrize("key", REPORT_ELEMENTS_KEYS)
    def test_report_names_each_element(self, key):
        assert key in _clause("REPORT"), (
            f"the REPORT clause no longer names {key!r} — the validity map "
            f"is anchored on REPORT's own nouns"
        )

    def test_report_opening_required_in_first_round(self):
        report_phrase, validity_phrase = DIFF_CLAIMS_OPENING
        assert report_phrase in _clause("REPORT"), (
            "the REPORT clause lost its diff-claims opening"
        )
        assert validity_phrase in _validity_sentence(FIRST_ROUND_VALIDITY), (
            "the first-round validity list no longer requires the "
            "diff-claims opening — a report without it reads as valid"
        )

    @pytest.mark.parametrize("checklist_phrase, validity_phrase", RECHECK_QUANTIFIED)
    def test_recheck_quantified_element(self, checklist_phrase, validity_phrase):
        assert checklist_phrase in _checklist_quote(), (
            f"the re-check message lost {checklist_phrase!r} with its quantifier"
        )
        assert validity_phrase in _validity_sentence(RECHECK_VALIDITY), (
            f"the re-check validity list lost {validity_phrase!r} with its quantifier"
        )

    @pytest.mark.parametrize("key", REPORT_ELEMENTS_KEYS)
    def test_first_round_validity_names_each_element(self, key):
        assert key in _validity_sentence(FIRST_ROUND_VALIDITY), (
            f"the first-round validity list no longer requires {key!r} — a "
            f"report omitting it reads as clean"
        )

    @pytest.mark.parametrize("key", RECHECK_ELEMENTS)
    def test_checklist_names_each_element(self, key):
        assert key in _checklist_quote(), (
            f"the re-review checklist no longer asks for {key!r}"
        )

    @pytest.mark.parametrize("key", RECHECK_ELEMENTS)
    def test_recheck_validity_names_each_element(self, key):
        assert key in _validity_sentence(RECHECK_VALIDITY), (
            f"the re-check validity list no longer requires {key!r} — a "
            f"re-check omitting it counts as a review"
        )

    def test_warm_machinery_paragraphs_are_qualified_or_inventoried(self):
        found = _unqualified_reviewer_paragraphs()
        new = sorted(set(found) - set(WARM_SCOPED_INVENTORY))
        stale = sorted(set(WARM_SCOPED_INVENTORY) - set(found))
        assert not new, (
            f"paragraphs name reviewers with warm machinery but say neither "
            f"warm nor cold: {new!r}. Qualify each, or add it to "
            f"WARM_SCOPED_INVENTORY with the container sentence that scopes it"
        )
        assert not stale, (
            f"WARM_SCOPED_INVENTORY entries no longer match an unqualified "
            f"paragraph: {stale!r}. Remove them"
        )

    @pytest.mark.parametrize("anchor", sorted(WARM_SCOPED_INVENTORY))
    def test_inventory_scope_sentence_present(self, anchor):
        which, scope = WARM_SCOPED_INVENTORY[anchor]
        text = _peer_review_text() if which == "pr" else _persona_text()
        assert scope in text, (
            f"the inventoried paragraph {anchor!r} relied on {scope!r} to "
            f"scope it, and that sentence is gone"
        )

    @pytest.mark.parametrize("anchor", sorted(WARM_SCOPE_BOUND))
    def test_scope_bound_paragraph_sits_under_its_scope_sentence(self, anchor):
        which, scope = WARM_SCOPE_BOUND[anchor]
        text = _peer_review_text() if which == "pr" else _persona_text()
        at = text.find(anchor)
        assert at != -1 and text.find(anchor, at + 1) == -1, (
            f"the scope-bound paragraph {anchor!r} no longer occurs exactly once"
        )
        scope_at = text.rfind(scope, 0, at)
        assert scope_at != -1, (
            f"no {scope!r} precedes the paragraph {anchor!r}, so nothing scopes "
            f"its steps to warm reviewers"
        )
        breaks = SECTION_BREAK.findall(text, scope_at, at)
        assert not breaks, (
            f"{breaks!r} separates {scope!r} from the paragraph {anchor!r}: the "
            f"steps have left the warm scope, whatever words the paragraph keeps"
        )


class TestPersonaSites:
    """The persona's blanket sentences (specialists are MANDATORILY
    teammates; NEVER a plain subagent spawn) contradict the cold lane
    unless the carve-out sits beside them, and nothing else reddens on the
    contradiction. Each site is bound to its own region."""

    @pytest.mark.parametrize("marker, site", [
        (PERSONA_CHECKPOINT_MARKER, "the Agent-Teams checkpoint"),
        (PERSONA_NEVER_MARKER, "the dispatch-mandatory block"),
    ])
    def test_site_names_the_exception(self, marker, site):
        region = _region(_persona_text(), marker, "the persona")
        assert PERSONA_EXCEPTION in region and PERSONA_NOT_SPECIALIST in region, (
            f"{site} no longer says {PERSONA_EXCEPTION!r} is "
            f"{PERSONA_NOT_SPECIALIST!r} — the blanket teammates-only rule "
            f"reads as unqualified where a lead would 'correct' the cold spawn"
        )

    def test_persona_reuse_row_routes_cold_findings_away(self):
        row = _table_row(_persona_text(), "Cold reviewer", "the persona Reuse table")
        assert "Never a fixer and never reassigned" in row, (
            f"the persona's Reuse row no longer says the cold reviewer is "
            f"never a fixer: {row!r}"
        )

    def test_persona_handoff_rule_excepts_the_lane(self):
        assert "Every agent except the peer-review cold reviewer delivers a structured HANDOFF" in _persona_text(), (
            "the persona's HANDOFF rule no longer excepts the cold reviewer "
            "— a lead following it waits for a HANDOFF the lane never writes"
        )

    def test_persona_reviewer_list_names_the_lane(self):
        lines = [ln for ln in _persona_text().splitlines() if ln.startswith("- **Cold reviewer**")]
        assert len(lines) == 1, (
            "the persona's reviewer list no longer names the cold reviewer "
            "lane — the dispatch enumeration and the command must agree"
        )
        assert "always" in lines[0], (
            f"the persona's cold reviewer bullet no longer says always: {lines[0]!r}"
        )


class TestVerifyOnlyTableSplitsByLane:
    """Every verify-only table row other than the header names the warm and
    the cold lane, so no row reads as the cold lane's format or duty."""

    @pytest.mark.parametrize("aspect", ["Scope", "Depth", "Format", "Duration"])
    def test_row_names_both_lanes(self, aspect):
        row = _table_row(_peer_review_text(), f"**{aspect}**", f"the verify-only {aspect} row")
        cell = row.split("|")[2]
        assert "Warm:" in cell and "cold:" in cell, (
            f"the verify-only {aspect} row does not split warm from cold: {cell.strip()!r}"
        )

    def test_format_row_names_the_cold_report_formats(self):
        row = _table_row(_peer_review_text(), "**Format**", "the verify-only Format row")
        cell = row.split("|")[2]
        cold = cell[cell.index("cold:"):]
        assert "first-round report format" in cold and "RE-REVIEW CHECKLIST" in cold, (
            "the verify-only Format row's cold side must name the first-round "
            f"report format and the re-check's RE-REVIEW CHECKLIST: {cold!r}"
        )


class TestVerifyOnlyScopedToWarm:
    """The two sentences that call a re-review verify-only and not a fresh
    review must name the warm lane and point to the Cold Reviewer Lane, so
    neither can be read as excusing the cold first-round review that every
    verify-only round runs.

    Any other sentence, diagram or fenced line of peer-review.md that makes
    a verify-only claim about re-review must be scoped to the warm lane too.
    The matcher judges these shapes only: ticks and bold are stripped, the
    text is split on sentence ends, ";", newlines and table pipes, and a
    sentence is a claim when it holds a re-review word (re-review, re-reviews,
    re-reviewing, re-reviewed, rereview, or "re-run review", "re-run the
    review" and "re-run the <word> review") and one claim token in either
    order, case-insensitive. The claim tokens are: verify-only or verify only,
    only verif..., verif... only, verif... followed by one or two words and
    only ("verify fixes only"), limited to verif..., restricted to verif...,
    nothing but or nothing more than verif..., just verif..., merely verif...,
    and not a fresh or full review. A token directly followed by a re-review
    word is the noun phrase ("verify-only re-review") and is not a claim. A
    claim is scoped when "warm" sits directly before its re-review word, or
    when "warm" appears earlier in the sentence than its claim token with no
    "cold" between them.

    What it does not see, each pinned by a row below, so that a matcher
    change must update this list: a claim that names the review some other
    way ("the follow-up review is verify-only"); a claim worded outside the
    token list ("re-review checks only the fixes");
    and a contrast that names warm without scoping to it ("Unlike the warm
    lane, re-review is verify-only." passes). It also refuses two scoped
    forms: a scope in another sentence, and "cold" between the scope and the
    claim ("In the warm lane, unlike the cold one, re-review is verify-only.")."""

    SITES = (
        ("**Key rules**:", "warm re-review is verify-only (minimal scope), and the cold lane runs a full first-round review every round, per the Cold Reviewer Lane"),
        ("After remediation fixes are applied,", "warm re-review is **verify-only** — not a fresh review. The cold lane still runs a full first-round review every round, per the Cold Reviewer Lane:"),
    )

    @pytest.mark.parametrize("lead, scoped", SITES)
    def test_site_is_scoped_to_the_warm_lane(self, lead, scoped):
        text = _peer_review_text()
        lines = [line for line in text.splitlines() if line.startswith(lead)]
        assert len(lines) == 1, f"expected one line starting {lead!r}, found {len(lines)}"
        assert scoped in lines[0], (
            f"the line starting {lead!r} no longer scopes verify-only to the "
            f"warm lane with a pointer to the Cold Reviewer Lane ({scoped!r})"
        )

    def test_no_unscoped_verify_only_claim(self):
        claims = _verify_only_claims(_peer_review_text())
        assert len(claims) >= len(self.SITES), (
            f"the claim matcher found {len(claims)} verify-only claims in "
            f"peer-review.md, fewer than the {len(self.SITES)} scoped sites; "
            "it no longer reads the file"
        )
        unscoped = [sentence for sentence, scoped in claims if not scoped]
        assert not unscoped, (
            "a sentence says re-review is verify-only without scoping it to "
            f"the warm lane: {unscoped!r}"
        )

    @pytest.mark.parametrize("text", [
        "Re-review is verify-only for both lanes.",
        "Re-reviews are verify-only.",
        "All re-review rounds stay verify-only.",
        "├─ Cycle N: remediation tasks → re-review (verify-only) → check",
        "Verify-only applies to every re-review.",
        "Re-review is limited to verification.",
        "Re-reviews only verify the fixes.",
        "Re-review just verifies each finding.",
        "Re-review is not a fresh review.",
        "re-review is VERIFY ONLY.",
        "Re-review is verify-only for warm and cold lanes.",
        "In the warm and cold lanes, re-review is verify-only.",
        "Re-run review to verify fixes only.",
        "After all fixes complete, re-run review to verify fixes only (see Verify-Only Re-Review above)",
    ])
    def test_matcher_flags_an_unscoped_claim(self, text):
        claims = _verify_only_claims(text)
        assert claims and not all(scoped for _, scoped in claims), (
            f"the verify-only claim matcher did not flag {text!r}"
        )

    @pytest.mark.parametrize("text", [
        "warm re-review is verify-only (minimal scope), and the cold lane runs a full first-round review every round, per the Cold Reviewer Lane;",
        "After remediation fixes are applied, warm re-review is **verify-only** — not a fresh review.",
        "├─ Cycle N: remediation tasks → re-review (warm: verify-only; cold: first-round) → check",
        'This blocking finding has no disposition. Decline it, or run one more verify-only re-review round?", with the literal options "Decline it", described as "Record it as declined by you; it no longer holds merge readiness.", and "Run one more verify-only re-review round", described as "Run one verify-only re-review round in which the cold re-check checks it."',
        "a remediation cycle fails when its verify-only re-review leaves a blocking finding open",
        "In the warm lane, re-review is verify-only.",
        "For warm reviewers, a re-review is limited to verification.",
        "After all fixes complete, re-run the warm review to verify fixes only, and run the cold lane's first-round review, per the Cold Reviewer Lane (see Verify-Only Re-Review above)",
    ])
    def test_matcher_passes_a_scoped_claim_or_a_noun_use(self, text):
        claims = _verify_only_claims(text)
        assert all(scoped for _, scoped in claims), (
            f"the verify-only claim matcher flagged {text!r}: {claims!r}"
        )

    @pytest.mark.parametrize("text", [
        "The follow-up review is verify-only.",
        "Re-review checks only the fixes.",
        "Unlike the warm lane, re-review is verify-only.",
    ])
    def test_matcher_blind_spot_is_not_flagged(self, text):
        # Each row is a claim the matcher does not see, as the class
        # docstring lists; a matcher that starts flagging one must update it.
        claims = _verify_only_claims(text)
        assert all(scoped for _, scoped in claims), (
            f"the verify-only claim matcher now flags the listed blind spot "
            f"{text!r}; update the class docstring's list: {claims!r}"
        )

    @pytest.mark.parametrize("text", [
        "Warm reviewers only. Re-review is verify-only.",
        "In the warm lane, unlike the cold one, re-review is verify-only.",
    ])
    def test_matcher_refuses_a_listed_scoped_form(self, text):
        # Each row is scoped prose the matcher refuses, as the class
        # docstring lists; a matcher that starts passing one must update it.
        claims = _verify_only_claims(text)
        assert claims and not all(scoped for _, scoped in claims), (
            f"the verify-only claim matcher now passes the listed refused "
            f"form {text!r}; update the class docstring's list"
        )


_RE_REVIEW = r"(?:\bre-?review(?:s|ing|ed)?\b|\bre-?run (?:the )?(?:\w+ )?review\b)"
_VERIFY_ONLY = (
    r"(?:\bverify[- ]only\b|\bonly verif\w*|\bverif\w* only\b"
    r"|\blimited to verif\w*|\brestricted to verif\w*"
    r"|\bnothing (?:but|more than) verif\w*|\bjust verif\w*|\bmerely verif\w*"
    r"|\bnot a (?:fresh|full) review\b|\bverif\w* (?:\w+ ){1,2}only\b)"
)
# A claim names re-review and one claim token, in either order; a token
# directly followed by re-review is a noun phrase ("verify-only re-review"),
# not a claim, and is skipped in both orders.
_CLAIM_FORWARD = re.compile(
    rf"(?P<rr>{_RE_REVIEW})(?:(?!{_VERIFY_ONLY}).)*?(?P<vo>{_VERIFY_ONLY})(?!\s+re-?review)",
    re.IGNORECASE)
_CLAIM_BACKWARD = re.compile(
    rf"(?P<vo>{_VERIFY_ONLY})(?!\s+re-?review)(?:(?!{_VERIFY_ONLY}).)*?(?P<rr>{_RE_REVIEW})",
    re.IGNORECASE)
_SENTENCE_SPLIT = re.compile(r"(?<=[.;!?])\s+|\n|\|")
_WARM_BEFORE = re.compile(r"\bwarm:?\s+$", re.IGNORECASE)
_WARM = re.compile(r"\bwarm\b", re.IGNORECASE)
_COLD = re.compile(r"\bcold\b", re.IGNORECASE)


def _warm_scopes(sentence: str, claim_at: int) -> bool:
    """Whether "warm" appears before `claim_at` with no "cold" after it and
    before the claim."""
    warms = [m.end() for m in _WARM.finditer(sentence, 0, claim_at)]
    return bool(warms) and not _COLD.search(sentence, warms[-1], claim_at)


def _verify_only_claims(text: str) -> list[tuple[str, bool]]:
    """Each sentence that makes a verify-only claim about re-review, with
    whether it is scoped to the warm lane, by the shapes and scope rule the
    TestVerifyOnlyScopedToWarm docstring lists. Fenced and diagram lines are
    read like prose."""
    claims = []
    for sentence in _SENTENCE_SPLIT.split(_strip_ticks(text).replace("**", "")):
        for pattern in (_CLAIM_FORWARD, _CLAIM_BACKWARD):
            for m in pattern.finditer(sentence):
                scoped = bool(_WARM_BEFORE.search(sentence[:m.start("rr")])
                              or _warm_scopes(sentence, m.start("vo")))
                claims.append((sentence.strip(), scoped))
    return claims


class TestDuplicateColdFindingsMerge:
    """A still-open cold finding that a later first-round report raises again
    is synthesized as one finding: one merge line, one disposition, one
    merge-readiness question and one re-check item carrying both texts,
    resolved only when no report of its round raises it, with both verbatim
    reports kept. The rule is lead-side; the cold prompt never sees it."""

    SYNTHESIS_PHRASES = (
        "raises a finding that shares a class with an earlier finding still without a disposition",
        "one sentence names the behaviour that fails in both, as in **Failed cycle**",
        "record one merge line, labelled as yours, naming both by report and file:line and stating that they are one finding",
        "one disposition line covers both, the merge-readiness question asks about it once",
        "the re-check lists it as one item carrying both findings' text, severity and file:line verbatim",
        "It is resolved only when no report of the round that resolves it still raises either.",
        "Leave both verbatim reports as they are.",
    )

    @pytest.mark.parametrize("phrase", SYNTHESIS_PHRASES)
    def test_synthesis_merges_a_repeated_finding(self, phrase):
        assert phrase in _paragraph("**Synthesis.**"), (
            f"the cold lane's Synthesis rule lost the duplicate-finding merge ({phrase!r})"
        )

    def test_recheck_lists_a_merged_finding_as_one_item(self):
        assert "List two findings a merge line joins as one item, marked as one finding, with both texts." in _paragraph("**Re-check.**"), (
            "the cold lane's Re-check rule no longer lists two merged findings as one item with both texts"
        )

    def test_merge_rule_stays_out_of_the_cold_prompt(self):
        for name, text in (("cold prompt", _prompt()),
                           ("re-check message", _paragraph('"RE-REVIEW CHECKLIST:'))):
            assert "merge line" not in text, (
                f"the {name} names the lead's merge line; the cold reviewer must not see the synthesis rule"
            )


@pytest.mark.parametrize("old, lost", [
    ("by resume while it is still running", "a running cold reviewer gets the rebuild message by SendMessage, not resume"),
    ("this session's own root", "only this session's root at its own path is protected, not an aside with its tag"),
    ("an aside carrying this session's tag",
     "a sweep can delete an aside carrying this session's tag; only this session's root at its own path is spared"),
    ("wait for it to finish or stop it with `TaskStop`", "a reclaiming sweep is never stopped"),
    ("stop it with `TaskStop` or wait for it to finish before running `end`", "a backgrounded begin is never stopped"),
    ("Check your scratch path", "the rebuild message names the scratch path that reviewer was given"),
    ("the same-label re-runs below: a `begin` that was killed",
     "every `begin` of one round, re-runs included, uses that round's label"),
])
def test_review_scratch_drops_the_replaced_wording(old, lost):
    """peer-review.md carries no clause that breaks a rule still in force for the
    rebuild message, the labels, the protected root or a running sweep or begin.
    Only a word-for-word return of the old wording (after folding) is caught."""
    assert _folded(old) not in _folded(_peer_review_text()), f"peer-review.md still carries {old!r}: {lost}"


def test_no_command_file_documents_the_unquoted_failed_shape():
    """The leftover report quotes both its parts; no command file shows the old
    unquoted failed=<path>: <error> form, in any case or wrapping.
    Only a word-for-word return of the old wording (after folding) is caught."""
    for path in sorted(PEER_REVIEW.parent.glob("*.md")):
        assert _folded("failed=<path>: <error>") not in _folded(path.read_text(encoding="utf-8")), (
            f"{path.name} shows the leftover report unquoted; format_failures JSON-quotes the path and the error"
        )


def test_the_documented_failed_shape_is_what_the_helper_prints():
    """Each failed= form peer-review.md documents, filled with JSON-quoted values of a
    path holding a space, a newline, a non-ASCII character and the Unicode line
    separators NEL and U+2028 and an error holding a quote, is exactly what
    format_failures prints."""
    forms = re.findall(r"`(failed=[^`]*)`", _peer_review_text())
    assert len(forms) == 3, forms
    path, error = "/tmp/pact-review-3f2a9c1e/r01 cópy\nnext\x85nel\u2028ls", 'OSError: [Errno 16] "busy"'
    printed = review_scratch.format_failures([(path, error)])
    assert "\x85" not in printed and "\u2028" not in printed, "a line separator reached the line raw"
    for form in forms:
        filled = form.replace('"<path>"', review_scratch.quoted(path)).replace(
            '"<error>"', review_scratch.quoted(error))
        assert "<" not in filled, f"{form!r} keeps a placeholder outside quotes"
        assert printed == "; " + filled, (printed, form)


def _printed(marker: str) -> list[list[str]]:
    """The literal fragments, in order, of each distinct string expression
    review_scratch.py builds holding marker (an f-string, a + chain or a constant),
    a module string constant read as its value and any other formatted field taken
    as a cut, so rewording the helper's text changes them."""
    tree = ast.parse(Path(review_scratch.__file__).read_text(encoding="utf-8"))

    def render(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name) and isinstance(getattr(review_scratch, node.id, None), str):
            return getattr(review_scratch, node.id)
        if isinstance(node, ast.JoinedStr):
            return "".join(render(v.value) if isinstance(v, ast.FormattedValue) else render(v) for v in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return render(node.left) + render(node.right)
        return "\0"

    found, inside = [], set()
    for node in ast.walk(tree):  # outer expressions first, so a part of a match is not a match again
        if id(node) in inside or not isinstance(node, (ast.JoinedStr, ast.BinOp, ast.Constant)):
            continue
        text = render(node)
        if marker in text:
            inside |= {id(n) for n in ast.walk(node)}
            fragments = [fragment for fragment in text.split("\0") if fragment.strip()]
            if fragments not in found:
                found.append(fragments)
    assert found, f"review_scratch.py builds no text holding {marker!r}"
    return found


def _one_printed(marker: str) -> list[str]:
    [fragments] = _printed(marker)
    return fragments


@pytest.mark.parametrize("warning", [
    "time-budget", "skipped-roots", "entry-limit", "cannot-delete", "sweep-failed", "parent-refusal",
])
def test_each_sweep_warning_the_lead_reports_is_worded_as_the_helper_prints_it(warning):
    """The **Dispatch: `begin` created its round.** paragraph quotes each sweep
    warning in the words review_scratch.py prints it: the fixed parts taken below from the
    helper, in order inside one quoted line, so rewording one of those without the command
    file reds here. A part not taken below is not checked here."""
    stopped = {fragments[0] for fragments in _printed("review-scratch: warning: sweep stopped: ")}
    assert len(stopped) == 1, stopped
    [prefix] = stopped
    lines = {
        "time-budget": lambda: [_one_printed("time budget; left for the next sweep: ")],
        "skipped-roots": lambda: [_one_printed("sweep skipped roots")],
        "entry-limit": lambda: [
            [review_scratch.UNJUDGED_PREFIX, review_scratch.UNJUDGED_MARK, f"; {review_scratch.ENTRY_LIMIT_TAIL}"],
            [review_scratch.ENTRY_LIMIT_REASON],
        ],
        "cannot-delete": lambda: [
            _one_printed("could not delete it, so remove"), [f"{review_scratch.CANNOT_DELETE_REASON}: "],
        ],
        "sweep-failed": lambda: [_one_printed("review-scratch: warning: sweep failed ")],
        "parent-refusal": lambda: [[f"{prefix}{fragment}"] for fragment in _one_printed("sweep parent must be owned")],
    }[warning]()
    paragraph = _folded(_substep(_dispatch_block(), "Dispatch: `begin` created its round"))
    assert [
        line for line in lines if not re.search("[^`]*".join(re.escape(_folded(part)) for part in line), paragraph)
    ] == [], lines


def _peer_review_paragraph(marker: str) -> str:
    """The blank-line-delimited paragraph of peer-review.md holding marker, folded; a
    line of only spaces or tabs counts as blank."""
    text = _peer_review_text()
    hits = [block for block in re.split(r"\n[ \t]*\n", text) if marker in block]
    assert len(hits) == 1, f"peer-review.md has {len(hits)} paragraphs holding {marker!r}"
    return _folded(hits[0])


@pytest.mark.parametrize("marker, clause", [
    ("**Review scratch: refusals.**",
     "when it has no re-run left, or on exit 3 or 5, stop the remaining warm dispatches and record the refusal "
     "in the review doc — do not dispatch that reviewer or any later warm reviewer of the round,"),
    ("**Dispatch: re-run limits.**",
     "for a warm-lane `begin`, follow **Review scratch: refusals**."),
    ("If `end` exits 4,",
     ". if `end` exits 5, record the error and the round path in the review doc and continue."),
    ("**Dispatch: `begin` refused.**",
     "`begin` exits 5 when it stopped on an unexpected error, which the message names as "
     "`stopped on an unexpected error`: it prints no json either, so do not dispatch into the round and "
     "surface the error to the user."),
], ids=[
    "warm-begin-exit-3-or-5-stops-the-warm-dispatches", "warm-begin-with-no-re-run-left-follows-the-warm-refusals",
    "end-exit-5-is-recorded-and-the-round-goes-on",
    "cold-begin-exit-5-is-not-dispatched-into-and-is-surfaced",
])
def test_peer_review_says_what_the_lead_does_on_a_begin_or_end_exit_5(marker, clause):
    """A warm lane's begin that exits 3 or 5, or has no re-run left, stops the remaining warm dispatches,
    an end that exits 5 is recorded with the round path while the round goes on, and
    the cold lane's begin that exits 5 prints no JSON, is not dispatched into, and is
    surfaced to the user:
    each rule is bound from its sentence start through its action, so deleting the
    exit code, inverting the action or negating it reds here."""
    assert _folded(clause) in _peer_review_paragraph(marker), clause


RE_RUN_LIMITS = (
    "**Dispatch: re-run limits.** Each `begin` of a round, still the same one when re-run with a corrected label "
    "or lane, gets these re-runs: after a `root moved` refusal, two; after an `another review-scratch command is working in root` refusal, one; after any other exit 1 or "
    "2, one; after a kill, one; and, for the round-start `begin` only, after an exit 5, one; after the exit-3 sweep, one; "
    "with the exit-3 override, one. Count each of these on its own for the whole round, whatever came between. The "
    "`--lane` `begin` that **Review scratch: root moved** or **Review scratch: round recreated** runs for a reviewer "
    "already dispatched is not a re-run, but its own re-runs use that lane's counts. When the way `begin` just stopped has "
    "no re-run left: for the round-start `begin`, record the round as not started, as the \"Cold lane did not run\" line "
    "with the refusal or error named, and stop the round; for a warm-lane `begin`, follow **Review scratch: refusals**."
)
# The ways a sentence can say how often a begin is re-run.
RE_RUN_COUNT = re.compile(
    r"\b(?:re-?run|retr(?:y|ied))\b[^.;:]{0,60}?\b(?:once|twice|at most|again)\b(?! (?:the aside|no sweep))"
    r"|\b(?:one|two|second|third|last) (?:re-?runs?|retry|retries)\b"
    r"|\b(?:second|third) (?:`[^`]*` )?(?:refusal|exit|kill|time)\b"
    r"|\b(?:killed|refused|exits \d)\b[^.;:]{0,60}?\b(?:again|too|twice)\b"
    r"|\bfirst `begin`"
    r"|\bonce more\b"
    r"|\b(?:two|three|\d+) (?:more )?(?:times|attempts|tries|re-?runs|retries)\b"
    r"|\bre-?run it once\b",
    re.IGNORECASE,
)


def _begin_re_run_counts(text: str) -> list[str]:
    """Each count of a begin's re-runs in text, one paragraph at a time; a sentence about an `end` or the same sweep is
    skipped, any other is searched whether or not its paragraph names `begin`."""
    return [
        hit.group()
        for block in re.split(r"\n[ \t]*\n", text)
        for sentence in re.split(r"(?<=[.;:]) ", " ".join(block.split()))
        if "`end`" not in sentence and "same sweep" not in sentence
        for hit in RE_RUN_COUNT.finditer(sentence)
    ]


def test_the_limits_on_re_running_begin_stand_in_one_paragraph():
    """How often a begin is re-run is stated in **Dispatch: re-run limits** only: its
    text is bound whole, so a changed count reds here, and so does a count in any other
    paragraph of the cold or warm steps."""
    dispatch = _dispatch_block()
    limits = _substep(dispatch, "Dispatch: re-run limits")
    assert " ".join(limits.split()) == RE_RUN_LIMITS
    rest = dispatch.replace(limits, "\n\n") + "\n\n" + _review_scratch_block()
    assert _begin_re_run_counts(rest) == []


@pytest.mark.parametrize("old", [
    "re-run the same `begin` once with the same label",
    "if that one is killed too, record the round as not started when it was the round-start `begin`",
    "fix the flag the message names and re-run once, except that a `begin` refused with `root moved` waits",
    "Re-run the same `begin` and handle the re-run's exit as for a first `begin`",
    "On a second exit 5 of `begin`, record the round as not started",
    "Re-run the same `begin` with the same label, at most twice",
    "If this `begin` is refused with `root moved` a third time, no re-run is left",
    "re-run the same `begin`. If it is refused the same way again, record the round",
    "either retry the same `begin` once with an explicit `--min-free-gb` override",
    "when the override retry of `begin` exits 3 too, record that line",
    "if the last re-run left for a refused `begin` still fails",
    "A third `root moved` refusal of that `begin` stops them",
    "If it is still refused, run the same `begin` once more, then stop.",
    "Once the path is gone, re-run it once, then stop.",
    "Run the same `begin` up to three times.",
    "Run each `--lane` `begin` of this step no more than two times.",
    "Then run that `begin` once more if it is refused.",
])
def test_the_re_run_count_search_finds_each_earlier_or_likely_wording(old):
    """The search above is not blind: it finds each wording these limits had before and
    others a later edit could bring back."""
    assert _begin_re_run_counts(old) != [], old
