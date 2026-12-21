"""The ledger read contract: the existence count, and the union rule's three sites.

Properties of `skills/pact-handoff-harvest/SKILL.md`, each of which can be
reverted today without reddening anything else in the suite. Checked when the
third class was added: deleting any one of them leaves the other two green.

1. `TestExistenceCountSurvivesTruncation` — the section-existence decision is a
   COUNT OVER HEADER LINES, whose answer is complete by construction at any file
   size, and not a search of whatever prefix a read returned. One arm pins the
   whole of Step 8 to an expected text, so no parameter that limits the read can
   be added in any spelling; the others EXTRACT the `Grep` pattern from Step 8
   and apply it to a ledger larger than the read cut with the target section
   past that cut. The contrast against a
   search-what-you-read strategy on the SAME fixture is what makes the property
   measured rather than asserted: the count answers 1 where the prefix search
   answers 0.

2. `TestUnionRuleIsCoupledAcrossItsThreeSites` — the union rule lives at one
   write site and two reader sites with nothing coupling them. Change the write
   side alone and both readers go stale silently, under-reporting the processed
   set with no other test able to see it.

3. `TestEverySiteUsingTheLedgerObeysItsRule` — the rule lives at Step 8 and
   five other places read or write the same ledger. A site that neither states
   the rule nor cites it is one an agent executes from memory, which is how the
   Standard harvest's own population read went five specialist reviews without
   obeying the discipline it defines. The site set is derived from the file
   rather than listed here: a site cannot instruct anyone to touch the ledger
   without naming it.

WHY THE EXTRACTION RATHER THAN A PHRASE PIN: these arms fail if the mechanism is
removed OR reworded away, because they consume the pattern rather than matching
prose around it, and the whole-text pin reds on any rewording with the changed
words in its message. A phrase pin over the same text disarms silently when the text
is correctly reworded, which is a green check that has stopped checking.
"""

import difflib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SKILL_FILE = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "pact-handoff-harvest"
    / "SKILL.md"
)

# The `Read` tool's default line budget. THIS IS A MODEL OF THE READ CUT, NOT
# THE TOOL: the arms below simulate truncation as a first-N-lines prefix, so
# they measure the property (a header count is complete regardless of file
# size) and not the tool's own truncation behaviour.
READ_CUT = 2000

# Narrative padding in the decoy section, in lines. IT MUST EXCEED `READ_CUT`
# ON ITS OWN, so the target section that follows it lands past the cut.
# SHRINKING THIS BELOW `READ_CUT` DOES NOT REDDEN ANYTHING BY ITSELF — the
# count would still be 1 and the arm would still pass, while testing nothing,
# because the failure only exists past the boundary. `test_fixture_exceeds_the_
# read_cut` is what turns that silent retirement into a red.
PAD_LINES = 2200

TARGET_TEAM = "session-abcd1234"
TARGET_HEADER = f"## team={TARGET_TEAM} (someproject, session 11111111-2222-3333-4444-555555555555)"
DECOY_HEADER = "## team=session-0decoy00 (otherproject, session 99999999-8888-7777-6666-555555555555)"

# The union rule's shared literal. Unlike the three sites' CANNOT-OBSERVE
# wording — which shares no token across the three artifacts — this phrase IS
# common to all three ledger sites, so one anchor is legitimate here.
UNION_ANCHOR = "UNION of every `Processed task IDs` line"

# Base rate over the WHOLE file: one hit per coupled site and no others.
# Raising this is a deliberate act — a fourth site carrying the rule must be
# added here, which is the point of a coupling pin.
UNION_SITES = 3

# The Grep call Step 8 names: its `pattern` value, which the arms below count
# with. Extracting it from the shipped text rather than restating it here is
# what makes a reworded or removed count red instead of silently passing.
_GREP_PATTERN = re.compile(r"`pattern` `(\^## team=[^`]+)`")


# The whole of Step 8, from after its heading to the Step 9 heading, as shipped.
# test_the_shipped_call_counts_over_the_whole_file compares Step 8 to it exactly.
STEP8_TEXT = (
    ': Update Processed Task Tracking\n'
    '\n'
    "**Save the processed unit tokens to your team's section in agent memory.** Multiple "
    'secretary instances (one per concurrent team) share this single file; each owns exactly '
    'its own `## team={your team_id}` section, and **whether yours already exists is decided '
    'by a count, never by searching what you read** — see **Section semantics** below for '
    "that count and for the boundary rule on other teams' sections. Append this pass's unit "
    'tokens to your section in `session_processed_tasks.md`, in the agent-memory directory '
    'the platform gave you, as a new `Processed task IDs` line, never rewriting the lines '
    'already there. **Write the unit tokens Step 3 recorded, from both sections, on this '
    "team's line.** A from-team token carries its `{from}/` prefix, so it never matches a "
    "token of this team's task of the same number.\n"
    '\n'
    'This file is **namespaced by team** so that concurrent secretary instances (one per '
    "active team, all sharing this single user-scope file) never clobber each other's "
    'processed-task baselines. The file-format contract:\n'
    '\n'
    'File: `session_processed_tasks.md`, in the agent-memory directory the platform gave '
    'you. Use the path you are given; never build one from your agent type.\n'
    '```markdown\n'
    '---\n'
    'name: session_processed_tasks\n'
    'description: Work-unit tokens processed per team for dedup on incremental passes. '
    'NAMESPACED by team to avoid cross-secretary collision (single-file user-scope).\n'
    'type: reference\n'
    '---\n'
    '\n'
    '# Per-team processed-tasks log (NAMESPACED — multiple concurrent secretary instances '
    'write here)\n'
    '\n'
    '## team={team_id} ({project}, session {session_id})\n'
    '\n'
    '{optional one-line session note}\n'
    '\n'
    'Processed task IDs (this team): {comma-separated unit tokens}\n'
    'Last processed (this team): {timestamp}\n'
    '\n'
    '## team={other_team_id} ({project}, session {session_id})\n'
    '\n'
    '...\n'
    '```\n'
    '\n'
    'Write each `Processed task IDs` line at column 0, exactly as the template shows; never '
    'place tokens inside a note. `Last processed` is for a human reader; no step compares '
    'it.\n'
    '\n'
    '**Section semantics:**\n'
    '- The section key is your own `{team_id}` (your spawn `session-XXXXXXXX`). The '
    'parenthetical `({project}, session {session_id})` carries the exact on-disk names of '
    'the `pact-sessions/{project}/{session_id}` directory, taken from your own '
    '`pact-session-context.json` through the `pact_harvest.py resolve-session-dir` '
    'subcommand named at Step 0; Consolidation Step 3 reads them as a filesystem path, so '
    'write them verbatim, never a paraphrase or a display name.\n'
    "- Touch only your own team's section — never modify, overwrite, or remove another "
    "team's `## team=` section, and on a Standard or Incremental pass do not read one "
    "either; only the Consolidation Step 3 prune touches other teams' sections. **Within "
    'your own section every write is still APPEND-ONLY — see the next bullet.**\n'
    '- Within your own `## team=` section every write is **APPEND-ONLY**, on Standard and '
    'Incremental passes alike: add a new `Processed task IDs` line and a new `Last '
    'processed` line, and never rewrite the existing ones. **Readers of this ledger take the '
    'UNION of every `Processed task IDs` line in the section.** So you never need to have '
    'read the section you are writing to — which is what makes the write safe, because a '
    'truncated read looks exactly like a complete one.\n'
    '- **Decide whether your section exists with a count, never by searching what you '
    'read.** First check that the ledger exists with the `Glob` tool: `path` the '
    'agent-memory directory the platform gave you, the directory `{ledger path}` sits in and '
    'never one built from your agent type, and `pattern` `./session_processed_tasks.md`. When '
    "`Glob` returns nothing, run one standalone `find '<the agent-memory directory Glob "
    "searched>/' -maxdepth 1 -name session_processed_tasks.md` before acting on it. At a step "
    'that only reads the ledger, take the first of these three that applies: if `Glob` returns '
    'nothing and the `find` prints nothing, or `Glob` errors with `Directory does not exist` '
    'for that platform-given directory itself, your processed set is empty, so write nothing '
    'and skip the count; on any other `Glob` error, a `find` error, or an error on any other '
    'path, refuse and report; if `Glob` returns the ledger or the `find` prints its path, count '
    'and extract as (d) below says. At this step, take the first of these four branches that '
    'applies. (a) If `Glob` returns nothing and the `find` prints nothing, the ledger is '
    'absent: write it with the `Write` tool, the frontmatter and title of the file-format '
    'contract above followed by your section, and skip the count. (b) If `Glob` errors with '
    '`Directory does not exist` for that platform-given directory itself, the ledger is absent '
    'too: write it the same way with the `Write` tool, which creates the directory. If the '
    '`Write` in (a) or (b) errors, stop: write nothing else to the ledger, report the error to '
    'the team-lead, and never retry under another file name. (c) **Any other `Glob` error, a '
    '`find` error, or an error on any other path, is NOT absence: refuse and report, and never '
    'write a new ledger on it.** (d) If `Glob` returns the ledger or the `find` prints its '
    'path, count with the '
    '`Grep` tool: `path` `{ledger path}`, `pattern` `^## team={your team_id}`, `output_mode` '
    "`count`. The file can exceed a read's line cap, and a section past the cut is invisible "
    'while the file is intact — so a search of what you received answers "not found" for a '
    "section that is there. `1`: it exists — extract it with `awk 'f&&/^## team=/{exit} /^## "
    'team={your team_id}/{f=1} f\' "{ledger path}"`, which reads **the FIRST matching section '
    'only and stops before the next `## team=` header**. **An `awk` error, or an '
    'extract with no `## team={your team_id}` header line after `Grep` counted `1`, is NOT an '
    'empty processed set: refuse and report to the team-lead, quoting the `awk` error or stating '
    'that the extract had no header line.** Otherwise, append. `0` (`Grep` reports no matches): '
    'it genuinely does not exist — create it (append a new section at the end of '
    'the file); never recreate the file from scratch. `2` or more: refuse and report — '
    'duplicates mean an earlier pass already created a second section from a truncated read, '
    'so do not add a third. **A `Grep` call that returns an error is NOT `0`: refuse and '
    "report.** **Do not substitute a `sed` range for the extraction above.** `sed -n '/^## "
    "team={id}/,/^## team=/p'` fails twice over: it RESTARTS after its end pattern, so a "
    'duplicated team returns both its sections, and its end line is INCLUSIVE, so the next '
    "team's header lands inside your extract — and appending after that extract writes under "
    "another team's header.\n"
    '\n'
)


def _word_diff(expected, actual):
    """The words that differ between two texts, each with a few words of context."""
    a, b = re.split(r"(\s+)", expected), re.split(r"(\s+)", actual)
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            context = "".join(a[max(0, i1 - 12):i1])
            out.append(f"...{context}[-{''.join(a[i1:i2])}-][+{''.join(b[j1:j2])}+]")
    return "Step 8 differs from STEP8_TEXT:\n" + "\n".join(out)


def region(text, start_heading, end_heading):
    """The slice from `start_heading` up to `end_heading`, exclusive.

    Deliberately NOT a slice to the next `## `: Step 8 contains a `## team=`
    file-format example, so a `## `-terminated slice of it stops inside the
    example and every absence read out of it would be an absence from a
    fragment. Callers assert the slice is non-empty before reading it.
    """
    start = text.find(start_heading)
    if start == -1:
        return ""
    rest = text[start + len(start_heading):]
    end = rest.find(end_heading)
    return rest if end == -1 else rest[:end]


def extract_existence_pattern(skill_text, team_id):
    """The `Grep` count pattern Step 8 names, with its placeholder substituted.

    Returns `None` when Step 8 carries no count pattern — which is the pre-fix
    state, where existence was decided by searching what had been read. Every
    arm below fails on `None` rather than skipping, so a revert to that state
    reddens instead of quietly passing.
    """
    step8 = region(skill_text, "### Step 8", "### Step 9")
    if not step8:
        return None
    found = _GREP_PATTERN.findall(step8)
    # A SECOND count pattern would make `search` silently pick whichever came
    # first, and the arms would then measure a command nobody meant to test.
    # Ambiguity is a failure, not a fallback — measured on the sibling arm in
    # this stage, where a looser pattern fell through to a different command
    # and every assertion stayed green.
    assert len(found) <= 1, (
        f"{len(found)} count patterns in a {len(step8)}-char Step 8: {found}"
    )
    if not found:
        return None
    return found[0].replace("{your team_id}", team_id)


def count_matches(pattern, text):
    """Lines of `text` matching `pattern`, as the Grep tool's count mode counts them.

    Python `re` stands in for ripgrep, the engine behind the Grep tool, and
    counts the same only while the pattern is a leading `^` and plain text;
    `test_extracted_pattern_is_portable` pins that precondition. Where rg is
    on PATH, an arm below also counts the pattern with ripgrep; CI has no rg.
    """
    return len(re.findall(pattern, text, flags=re.MULTILINE))


def build_oversized_ledger(path, headers):
    """A ledger whose `headers` all sit PAST `READ_CUT`. Returns its line count."""
    # The target header quoted mid-line: an unanchored count reads it as a section.
    lines = ["# Session Processed Tasks", "", DECOY_HEADER, f"- quoting {TARGET_HEADER}"]
    lines += [f"- decoy narrative line {i}" for i in range(PAD_LINES)]
    for header in headers:
        lines += [header, "Processed task IDs: 1, 2, 3", "Last processed: 2026-09-07", ""]
    path.write_text("\n".join(lines) + "\n")
    return len(lines)


@pytest.fixture
def skill_text():
    return SKILL_FILE.read_text()


@pytest.fixture
def pattern(skill_text):
    found = extract_existence_pattern(skill_text, TARGET_TEAM)
    assert found is not None, (
        "Step 8 names no `Grep` existence count. The section-existence "
        "decision has reverted to a search of what was read, which answers "
        "'not found' for a section that is there but past the read cut."
    )
    return found


class TestExistenceCountSurvivesTruncation:
    """G4 — the count is complete by construction at any file size."""

    def test_extracted_pattern_is_portable(self, pattern):
        # Bounds the Python/grep equivalence the other arms rely on, and pins
        # that the pattern is ANCHORED — an unanchored `## team=` would also
        # match the header quoted inside prose, inflating the count.
        assert pattern.startswith("^## team="), pattern
        # Not skipped without rg: where rg is absent (CI) the count rests on the
        # Python stand-in, which is exact only while the text after ^ is plain.
        assert re.fullmatch(r"\^[^.^$*+?()\[\]{}|\\]+", pattern), (
            f"pattern carries a regex metacharacter after its ^, so the Python "
            f"stand-in no longer counts it as the Grep tool would: {pattern!r}"
        )

    def test_fixture_exceeds_the_read_cut(self, tmp_path):
        # THE FIXTURE MUST EXCEED THE READ CUT OR EVERY ARM BELOW IS VACUOUS.
        # The failure this file exists for only occurs past line READ_CUT, so a
        # fixture that shrinks below it leaves arms that pass while testing
        # nothing. This arm is what makes that shrink RED instead of silent.
        ledger = tmp_path / "session_processed_tasks.md"
        total = build_oversized_ledger(ledger, [TARGET_HEADER])
        assert total > READ_CUT, f"fixture is {total} lines, read cut is {READ_CUT}"

        body = ledger.read_text().splitlines()
        header_line = body.index(TARGET_HEADER) + 1
        assert header_line > READ_CUT, (
            f"target section starts at line {header_line}, which is inside the "
            f"first {READ_CUT} lines — the truncation case is not reproduced"
        )

    def test_count_is_one_where_a_prefix_search_finds_nothing(self, tmp_path, pattern):
        """The measured contrast. Same file, same pattern, two strategies."""
        ledger = tmp_path / "session_processed_tasks.md"
        build_oversized_ledger(ledger, [TARGET_HEADER])
        whole = ledger.read_text()
        prefix = "\n".join(whole.splitlines()[:READ_CUT])

        # What an agent that searches what it read would conclude: absent.
        # Region size stated beside the zero, so an empty input is
        # distinguishable from a real zero.
        assert len(prefix.splitlines()) == READ_CUT
        assert count_matches(pattern, prefix) == 0

        # What the shipped mechanism concludes: present. This is the branch
        # that stops `create-if-missing` firing on a prefix and producing a
        # duplicate section with the dedup baseline lost.
        assert count_matches(pattern, whole) == 1

    def test_two_headers_are_reported_as_two(self, tmp_path, pattern):
        # `2` or more routes to refuse-and-report. The arm asserts the COUNT,
        # not the verdict: a verdict assertion passes trivially on any fixture.
        ledger = tmp_path / "session_processed_tasks.md"
        build_oversized_ledger(ledger, [TARGET_HEADER, TARGET_HEADER])
        assert count_matches(pattern, ledger.read_text()) == 2

    def test_zero_headers_stay_zero(self, tmp_path, pattern):
        # First-harvest bootstrap. This arm must pass, or the fix breaks
        # section creation for a team that genuinely has none.
        ledger = tmp_path / "session_processed_tasks.md"
        build_oversized_ledger(ledger, [])
        assert count_matches(pattern, ledger.read_text()) == 0

    def test_each_count_routes_to_its_own_action(self, skill_text):
        """The count-to-action mapping, which the count arms above cannot see.

        HONEST LABEL: this is a PROSE PIN, and it is the only part of Half B
        that is not mechanisable — the counts are executed above, the routing
        is a sentence an agent reads. It is here because the command surviving
        while its routing inverts is a real regression that every other arm in
        this file stays green through. It is keyed on CLAUSE POSITION rather
        than on wording, so rewording the surrounding prose leaves it armed and
        swapping two branches reddens it.
        """
        step8 = region(skill_text, "### Step 8", "### Step 9")
        assert step8, "Step 8 region is empty — nothing was read"
        routing = step8[step8.find("`1`:"):]
        one, rest = routing.split("`0` (", 1)
        zero, two_plus = rest.split("`2` or more:", 1)

        # ASSERT WHAT EACH BRANCH ADMITS, NOT WHICH TOKENS IT MENTIONS. A
        # routing clause fails by GAINING a permission, and a token-presence
        # check only ever catches one that LOSES a token. Measured: inserting
        # "creating a fresh section first if the extract comes back empty"
        # into the exists branch left every arm in this file green, because
        # "creating" does not contain "create".
        creates = re.compile(r"creat", re.IGNORECASE)

        # 1 → the section exists: extract and APPEND. Creation in any word
        # form is the widening this branch must never admit.
        assert "append" in one
        assert not creates.search(one), (
            f"the exists branch admits creating a section, which duplicates a "
            f"section whose dedup baseline is then split: {one!r}"
        )
        # 0 → genuinely absent: create. The only creating branch.
        assert "create it" in zero
        # 2+ → refuse. NOT checked for writing verbs: this slice runs to the
        # end of Step 8 and swallows unrelated prose, so `creat` matches the
        # clause explaining how a duplicate AROSE and `append` matches the
        # `sed` warning below it. Both are descriptions, not permissions, and
        # asserting over them fails on correct text.
        assert "refuse and report" in two_plus

    def _ledger_and_prefix(self, tmp_path):
        ledger = tmp_path / "session_processed_tasks.md"
        build_oversized_ledger(ledger, [TARGET_HEADER])
        prefix = tmp_path / "prefix.md"
        prefix.write_text("\n".join(ledger.read_text().splitlines()[:READ_CUT]) + "\n")
        return ledger, prefix

    def test_a_plain_pattern_counts_the_same_in_python_re(self, tmp_path, pattern):
        """Runs everywhere, CI included: the pattern is a `^` anchor and literal
        text, so Python `re` counts it as the ripgrep-backed `Grep` tool would.
        This checks that precondition and the known answers; it does not run
        ripgrep. The real-ripgrep test below is skipped wherever rg is not
        installed, CI included, so CI checks the pattern only through this
        Python stand-in, which holds only as far as the fullmatch precondition."""
        # The plain-text precondition is pinned once, in test_extracted_pattern_is_portable.
        ledger, prefix = self._ledger_and_prefix(tmp_path)

        def count(path):
            # The pattern as the Grep tool takes it, not an escaped copy.
            return count_matches(pattern, path.read_text())

        assert count(ledger) == 1
        assert count(prefix) == 0

    @pytest.mark.skipif(shutil.which("rg") is None, reason="no rg on PATH; CI runners ship none")
    def test_ripgrep_counts_the_pattern_as_the_grep_tool_would(self, tmp_path, pattern):
        """Where ripgrep exists, the engine behind the `Grep` tool counts the
        extracted pattern over the same files."""
        ledger, prefix = self._ledger_and_prefix(tmp_path)

        def count(path):
            # `rg -c` prints nothing and exits 1 on zero matches; that is a
            # count, not an error. The skipif guarantees "rg" resolves on PATH.
            done = subprocess.run(
                ["rg", "-c", pattern, str(path)], capture_output=True, text=True)
            assert done.returncode in (0, 1), done.stderr
            return int(done.stdout.strip() or 0)

        assert count(ledger) == 1
        assert count(prefix) == 0

    def test_the_shipped_call_counts_over_the_whole_file(self, skill_text):
        """THE THESIS OF THIS FILE, checked on the shipped text: the Step 8 call
        counts over the whole ledger.

        Every other arm applies the extracted PATTERN to a file the arm chose.
        A call that limits its own input carries an identical pattern and is
        invisible to them, so this arm pins the whole of Step 8 to STEP8_TEXT:
        any added, removed or changed word, in any spelling, anywhere in Step 8
        reds, and the message shows the changed words. Change Step 8 and
        STEP8_TEXT together, after checking that the call still counts over the
        whole file with no parameter that reads only part of it.
        """
        step8 = region(skill_text, "### Step 8", "### Step 9")
        assert step8, "Step 8 region is empty — nothing was read"
        assert step8 == STEP8_TEXT, _word_diff(STEP8_TEXT, step8)

    def test_the_step8_grep_call_carries_no_limiting_parameter(self, skill_text):
        # Runs where rg is absent (CI): the call itself, read as parameters.
        step8 = region(skill_text, "### Step 8", "### Step 9")
        assert step8, "Step 8 region is empty — nothing was read"
        head = "count with the `Grep` tool: "
        start = step8.find(head)
        assert start != -1, f"no {head!r} call in Step 8"
        call = step8[start + len(head):step8.find(". ", start)]
        assert re.fullmatch(r"`[^`]+` `[^`]+`(?:, `[^`]+` `[^`]+`)*", call), (
            f"the Step 8 Grep call holds text other than its parameters; the count "
            f"must read the whole file, so it takes no limit in any form: {call!r}"
        )
        params = dict(re.findall(r"`([^`]+)` `([^`]+)`", call))
        assert sorted(params) == ["output_mode", "path", "pattern"], (
            f"the Step 8 Grep call takes {sorted(params)}; the count must read the "
            f"whole file, so it takes no head_limit, offset or other limiting parameter"
        )
        assert params["output_mode"] == "count", params

    def test_absent_ledger_is_written_before_the_count_routes(self, skill_text):
        # The absent-ledger branch precedes the count, so it sits before the
        # first routing clause and is never read as part of the exists branch.
        step8 = region(skill_text, "### Step 8", "### Step 9")
        assert step8, "Step 8 region is empty — nothing was read"
        first_route = step8.find("`1`:")
        assert first_route != -1, "no `1`: routing clause in Step 8"
        before = step8[:first_route].replace("`", "")
        assert "pattern ./session_processed_tasks.md" in before
        # The branch, from its condition to "skip the count", must write the
        # ledger and carry no refusal or negation: a bare "write it" token is
        # also satisfied by "do not write it".
        head = "(a) If Glob returns nothing and the find prints nothing, the ledger is absent:"
        start = before.find(head)
        assert start != -1, f"no {head!r} clause before the count routes"
        end = before.find("skip the count", start)
        assert end != -1, "the absent-ledger branch does not end at 'skip the count'"
        branch = before[start + len(head):end]
        assert branch.lstrip().startswith("write it with the Write tool,"), branch
        assert not re.search(r"\b(?:refuse|never|not|no|don't)\b", branch, re.I), branch

    def test_a_read_only_step_takes_an_absent_ledger_as_an_empty_set(self, skill_text):
        # The read-only rule: absence (nothing, or the platform-given directory
        # missing) is an empty set and writes nothing; any other error refuses.
        step8 = region(skill_text, "### Step 8", "### Step 9")
        assert step8, "Step 8 region is empty — nothing was read"
        plain = step8.replace("`", "")
        head = "At a step that only reads the ledger, take the first of these three that applies:"
        start = plain.find(head)
        assert start != -1, f"no {head!r} clause in Step 8"
        rule = plain[start:plain.find("At this step,", start)]
        assert ("if Glob returns nothing and the find prints nothing, or Glob errors with Directory does not "
                "exist for that platform-given directory itself, your processed set is empty, so write nothing "
                "and skip the count;") in rule, rule
        assert "on any other Glob error, a find error, or an error on any other path, refuse and report;" in rule, rule
        assert "if Glob returns the ledger or the find prints its path, count and extract as (d) below says." in rule, rule

    def test_a_missing_memory_directory_is_absence_and_any_other_glob_error_refuses(self, skill_text):
        step8 = region(skill_text, "### Step 8", "### Step 9")
        assert step8, "Step 8 region is empty — nothing was read"
        plain = step8.replace("`", "")
        assert ("(b) If Glob errors with Directory does not exist for that platform-given directory "
                "itself, the ledger is absent too: write it the same way with the Write tool") in plain
        # The refusal arm: the sentence that opens on any other Glob error must
        # refuse and never write, so a version that drops either reddens.
        head = "(c) **Any other Glob error, a find error, or an error on any other path,"
        start = plain.find(head)
        assert start != -1, f"no {head!r} sentence in Step 8"
        sentence = plain[start:plain.find(".", start) + 1]
        assert "is NOT absence: refuse and report" in sentence, sentence
        assert "never write a new ledger on it" in sentence, sentence

    def test_a_ledger_creating_write_error_stops_and_reports(self, skill_text):
        # Write refuses to overwrite an unread file, which happens when Glob
        # wrongly reported the ledger absent: the pass must stop, not retry.
        step8 = region(skill_text, "### Step 8", "### Step 9")
        assert step8, "Step 8 region is empty — nothing was read"
        plain = step8.replace("`", "")
        head = "If the Write in (a) or (b) errors,"
        start = plain.find(head)
        assert start != -1, f"no {head!r} sentence in Step 8"
        assert plain.find("(b) If Glob errors") < start < plain.find("(c) **Any other Glob error"), start
        sentence = plain[start:plain.find(".", start) + 1]
        assert sentence == (
            "If the Write in (a) or (b) errors, stop: write nothing else to the ledger, "
            "report the error to the team-lead, and never retry under another file name."), sentence

    def test_the_four_ledger_branches_run_in_order_before_the_count_routes(self, skill_text):
        step8 = region(skill_text, "### Step 8", "### Step 9")
        assert step8, "Step 8 region is empty — nothing was read"
        plain = step8.replace("`", "")
        markers = (
            "At a step that only reads the ledger, take the first of these three that applies:",
            "At this step, take the first of these four branches that applies.",
            "(a) If Glob returns nothing and the find prints nothing, the ledger is absent:",
            "(b) If Glob errors with Directory does not exist",
            "(c) **Any other Glob error",
            "(d) If Glob returns the ledger or the find prints its path, count with the Grep tool",
            "1:",
        )
        positions = [plain.find(m) for m in markers]
        assert -1 not in positions, dict(zip(markers, positions))
        assert positions == sorted(positions), dict(zip(markers, positions))

    def test_a_grep_error_is_refused_after_the_counts(self, skill_text):
        step8 = region(skill_text, "### Step 8", "### Step 9")
        assert step8, "Step 8 region is empty — nothing was read"
        two_plus = step8.find("`2` or more:")
        assert two_plus != -1, "no `2` or more: routing clause in Step 8"
        assert "A `Grep` call that returns an error is NOT `0`: refuse and report" in step8[two_plus:]

    def _awk_refusal(self, skill_text):
        step8 = region(skill_text, "### Step 8", "### Step 9")
        assert step8, "Step 8 region is empty — nothing was read"
        plain = step8.replace("`", "")
        head = "**An awk error"
        start = plain.find(head)
        assert start != -1, f"no {head!r} sentence in Step 8"
        return plain, start, plain[start:plain.find(".", start) + 1]

    def test_an_awk_error_after_a_count_of_one_refuses(self, skill_text):
        _, _, sentence = self._awk_refusal(skill_text)
        assert sentence.startswith("**An awk error,"), sentence
        assert "is NOT an empty processed set: refuse and report to the team-lead," in sentence, sentence
        assert "team-lead, quoting the awk error" in sentence, sentence

    def test_an_extract_with_no_header_after_a_count_of_one_refuses(self, skill_text):
        _, _, sentence = self._awk_refusal(skill_text)
        assert ("or an extract with no ## team={your team_id} header line after Grep counted 1, "
                "is NOT an empty processed set") in sentence, sentence
        assert "processed set: refuse and report" in sentence, sentence
        assert "or stating that the extract had no header line." in sentence, sentence

    def test_the_awk_refusal_sits_in_the_count_of_one_branch(self, skill_text):
        plain, start, _ = self._awk_refusal(skill_text)
        extract = plain.find("extract it with awk")
        zero = plain.find("0 (Grep reports no matches)")
        assert -1 not in (extract, zero), (extract, zero)
        assert extract < start < zero, (extract, start, zero)

    def test_the_refusal_comes_before_the_append_in_the_count_of_one_branch(self, skill_text):
        """The count-of-one branch names its refusals before it says to append, so an agent reading in
        order meets them first: nothing between the extract and the refusal says append, and
        "Otherwise, append." follows the refusal directly."""
        plain, start, sentence = self._awk_refusal(skill_text)
        extract = plain.find("extract it with awk")
        assert extract != -1, "no extract in Step 8's count-of-one branch"
        assert "append" not in plain[extract:start], (
            f"the count-of-one branch says append before its refusal: {plain[extract:start]!r}")
        after = plain[start + len(sentence):]
        assert after.startswith("** Otherwise, append."), (
            f"'Otherwise, append.' does not follow the refusal directly: {after[:80]!r}")


class TestUnionRuleIsCoupledAcrossItsThreeSites:
    """The union rule at its write site and both reader sites.

    Nothing else couples them. A change to the write clause alone leaves both
    readers taking the newest `Processed task IDs` line, which under-reports
    the processed set and silently reprocesses work already done.
    """

    SITES = (
        ("write clause", "### Step 8", "### Step 9"),
        ("standard reader", "### Step 2", "### Step 3"),
        ("incremental reader", "## Incremental Harvest Workflow", "## Consolidation Harvest Workflow"),
    )

    @pytest.mark.parametrize("name,start,end", SITES, ids=[s[0] for s in SITES])
    def test_each_site_states_the_union_rule(self, skill_text, name, start, end):
        block = region(skill_text, start, end)
        assert block, f"{name}: region {start!r}..{end!r} is empty — nothing was read"
        assert block.count(UNION_ANCHOR) == 1, (
            f"{name}: {block.count(UNION_ANCHOR)} hits in a {len(block)}-char "
            f"region; expected exactly 1"
        )

    def test_base_rate_over_the_whole_file(self, skill_text):
        # Stated beside the per-region results: the three hits above are three
        # DIFFERENT sites and not three hits inside one of them.
        assert skill_text.count(UNION_ANCHOR) == UNION_SITES


class TestEverySiteUsingTheLedgerObeysItsRule:
    """Every site that touches the ledger states the read rule or cites it.

    The rule lives at Step 8. Five other places in this file read or write the
    same ledger, and a site that neither states the rule nor points at it is
    one an agent will execute from memory -- which is how the Standard
    harvest's own population read at the top of the file went five specialist
    reviews without obeying the discipline it defines.

    HOW THE SITE SET IS DERIVED, and it is not a hand-maintained list: a site
    cannot instruct anyone to touch the ledger without naming it, so the
    filename enumerates the sites. Fenced blocks are excluded because a format
    template is not an instruction -- that exclusion is structural, so a future
    template inside a fence drops out on its own.

    WHAT THIS CANNOT CATCH. A site that refers to the ledger without naming it
    ("the processed task list", "that file") is invisible here, and so is one
    naming it only as a path fragment. The filename is a coupling, not a
    guarantee: it enumerates sites only where sites spell it the same way. The
    bare token is matched deliberately rather than `session_processed_tasks.md`
    so that dropping the extension does not hide a site. And a site added
    INSIDE the Step 8 region is exempt, because that region is where the rule
    is stated -- measured, by inserting an uncited site at Step 8.5 and
    watching this stay green. Outside the region the same insertion reddens.
    """

    LEDGER = "session_processed_tasks"
    _STATES_RULE = re.compile(r"grep -[cn] '")

    @staticmethod
    def _strip_fences(skill_text):
        """Drop fenced blocks by SCANNING, not by pairing ```...``` with a regex.

        Measured: a non-greedy `re.sub` over the whole document mis-pairs the
        moment a fence is added or removed anywhere above, silently swallowing
        prose between two markers that were never a pair -- which hid a `Step
        8` citation and turned a correct file red. A line scanner cannot
        mis-pair, because it decides one line at a time.
        """
        out, fenced = [], False
        for line in skill_text.splitlines():
            if line.lstrip().startswith("```"):
                fenced = not fenced
                continue
            out.append("" if fenced else line)
        return "\n".join(out)

    def _sites(self, skill_text):
        """Ledger-naming blocks, paired with whether each sits inside Step 8."""
        unfenced = self._strip_fences(skill_text)
        start = unfenced.find("### Step 8")
        end = unfenced.find("### Step 9")
        assert -1 < start < end, "Step 8 region not found -- the parser is blind"
        sites, offset = [], 0
        for block in unfenced.split("\n\n"):
            if self.LEDGER in block:
                sites.append((block, start <= offset < end))
            offset += len(block) + 2
        return sites

    def test_the_site_census_is_not_empty(self, skill_text):
        # A zero here would make every assertion below vacuously true.
        sites = self._sites(skill_text)
        assert len(sites) >= 5, (
            f"only {len(sites)} ledger sites found; the filename has stopped "
            f"enumerating them and the arm below is measuring nothing"
        )
        assert any(defines for _, defines in sites), "no site inside Step 8"

    def test_every_site_states_the_rule_or_cites_it(self, skill_text):
        for block, defines in self._sites(skill_text):
            if defines or self._STATES_RULE.search(block):
                continue  # this site IS the rule, or restates it inline
            assert "Step 8" in block, (
                f"a site touching the ledger neither states the read rule nor "
                f"cites Step 8, so an agent reaching it has nothing to follow "
                f"but memory: {block.strip()[:200]!r}"
            )
