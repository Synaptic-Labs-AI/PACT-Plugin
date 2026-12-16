"""The ledger read contract: the existence count, and the union rule's three sites.

Properties of `skills/pact-handoff-harvest/SKILL.md`, each of which can be
reverted today without reddening anything else in the suite. Checked when the
third class was added: deleting any one of them leaves the other two green.

1. `TestExistenceCountSurvivesTruncation` — the section-existence decision is a
   COUNT OVER HEADER LINES, whose answer is complete by construction at any file
   size, and not a search of whatever prefix a read returned. The arms EXTRACT
   the `Grep` call from Step 8, check its text names the whole ledger and no
   parameter that limits the read, and apply its pattern to a ledger larger
   than the read cut with the target section past that cut. The contrast against a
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
removed OR reworded away, because they consume the call rather than matching
prose around it. A phrase pin over the same text disarms silently when the text
is correctly reworded, which is a green check that has stopped checking.
"""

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

# A count limiter is code, so only code is scanned for the word `head`: every
# fenced block (an unclosed fence runs to the end of the text), then every
# inline code span in what remains. Prose is never scanned, so "the head" or
# "{head count}" there passes, and `head` behind any wrapper inside code reds.
# Word-bounded, so `head_limit` does not match.
_FENCE = re.compile(r"^(`{3,}|~{3,})[^\n]*\n.*?(?:^\1[ \t]*$|\Z)", re.M | re.S)
_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.S)
HEAD_WORD = re.compile(r"\bhead\b")


def code_text(text):
    """Every fenced block, then every inline code span outside them."""
    rest = _FENCE.sub("\n", text)
    return [m.group(0) for m in _FENCE.finditer(text)] + [
        m.group(2) for m in _SPAN.finditer(rest)]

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
# A code span whose first token is any flag (`-A`, `-U`, `--context=3`,
# `--ignore-case`) or a Grep-only parameter name in any case or with a space
# for its underscore, with any joined or following value. `Glob` is the tool,
# so glob is matched in lower case only.
_GREP_ONLY_NAMES = r"output[_ ]mode|context|type|head[_ ]limit|offset|multiline"
_GREP_ONLY_SPAN = re.compile(
    rf"(?:-{{1,2}}[A-Za-z]|glob(?![\w-])|(?i:{_GREP_ONLY_NAMES})(?![\w-]))")
# The sentence that carries the Grep call, from its tool name to its end.
_GREP_CALL = re.compile(r"count with the `Grep` tool:[^\n]*?\.(?=\s)")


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


def extract_grep_call(skill_text):
    """The Step 8 sentence that names the `Grep` count, backticks stripped.

    Returns `None` when Step 8 names no such call. Ambiguity is a failure:
    two calls would let the arms measure whichever came first.
    """
    step8 = region(skill_text, "### Step 8", "### Step 9")
    if not step8:
        return None
    found = _GREP_CALL.findall(step8)
    assert len(found) <= 1, (
        f"{len(found)} `Grep` count calls in a {len(step8)}-char Step 8: {found}"
    )
    if not found:
        return None
    return found[0].replace("`", "")


def count_matches(pattern, text):
    """`grep -c` semantics in Python: lines matching `pattern`.

    Equivalent to the extracted command only while the pattern uses no BRE
    metacharacter beyond a leading `^`; `test_extracted_pattern_is_portable`
    pins that precondition. Where rg is on PATH, an arm below also counts the
    pattern with ripgrep, the engine behind the `Grep` tool; CI has no rg.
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
            # count, not an error.
            done = subprocess.run(
                [shutil.which("rg"), "-c", pattern, str(path)], capture_output=True, text=True)
            assert done.returncode in (0, 1), done.stderr
            return int(done.stdout.strip() or 0)

        assert count(ledger) == 1
        assert count(prefix) == 0

    def test_the_shipped_call_counts_over_the_whole_file(self, skill_text):
        """THE THESIS OF THIS FILE, checked on the shipped text: the Step 8 call
        counts over the whole ledger.

        Every other arm applies the extracted PATTERN to a file the arm chose.
        A call that limits its own input carries an identical pattern and is
        invisible to them, so this arm reads the call's text: it must name the
        ledger path and count mode, and Step 8 must name none of the parameters
        that read only part of a file. It is a text check; nothing is run.
        """
        call = extract_grep_call(skill_text)
        assert call is not None, (
            "Step 8 names no `Grep` count call; the section-existence decision "
            "has reverted to a search of what was read"
        )
        # Allow-list: the call is exactly these three parameters with exactly these
        # values, and its pattern is the one every other arm counts with, so a
        # renamed, added, dropped or re-valued parameter reds.
        step8 = region(skill_text, "### Step 8", "### Step 9")
        raw = _GREP_CALL.findall(step8)[0]
        params = raw.split("tool:", 1)[1].strip()
        assert re.fullmatch(r"`[\w-]+` `[^`]+`(?:, `[\w-]+` `[^`]+`)*\.", params), params
        assert re.findall(r"`([\w-]+)` `([^`]+)`", params) == [
            ("path", "{ledger path}"), ("pattern", _GREP_PATTERN.findall(step8)[0]),
            ("output_mode", "count")], params
        # Fail closed outside the call too: a Grep parameter that Step 8's Glob call
        # does not also use may not appear anywhere else in Step 8, as a code span
        # or as a bare word, so a later sentence cannot add one to the count.
        rest = step8.replace(raw, "")
        # A span is banned when its first token is a Grep-only parameter, alone or
        # with its value joined or following (`-A 3`, `-C2`, `-i true`).
        assert not [c for c in code_text(rest) if _GREP_ONLY_SPAN.match(c.strip())], rest
        # -n and type stay legal as bare words: Step 8 says `sed -n` and "agent type".
        # glob stays case-sensitive: `Glob` is the tool.
        bare = re.compile(
            r"(?<![\w-])(?:glob|(?i:output[_ ]mode|context|head[_ ]limit|offset|multiline))(?![\w-])"
            r"|(?<![\w-])(?:-[ABCiU]|--[A-Za-z][\w-]*)(?![A-Za-z-])")
        assert not bare.findall(rest), f"Grep parameters outside the Step 8 call: {bare.findall(rest)}"
        code = code_text(step8)
        # Non-empty control: Step 8 carries the Grep call in code spans, so an
        # empty list means the scan is broken, not that the text is clean.
        assert any("Grep" in c for c in code), "no code span found in Step 8"
        assert not [c for c in code if HEAD_WORD.search(c)], "head limits the count in Step 8"

    @pytest.mark.parametrize("text, flagged", [
        ("`head -5 \"{ledger path}\"`", True),
        ("`grep x f | head -20`", True),
        ("`sudo -u root head f`", True),
        ("`env LC_ALL=C nice -n 5 head f`", True),
        ("`find . | xargs -n 1 head -1`", True),
        ("`{ head f; }`", True),
        ("``a ` head``", True),
        ("```bash\ncat f\nhead -n 3 f\n```", True),
        ("```\nhead f", True),
        ("``x`head`", True),
        ("the section head stays", False),
        ("a `## team=` header", False),
        ("`head_limit` 0", False),
        ("{head count} of `Grep`", False),
        ("sudo -u root head f", False),
        ("`cat` the head of `f`", False),
        ("```\ncat f\n```\nthe head stays", False),
        ("~~~\necho `\n~~~\nthe head `x`", False),
        ("`head``", False),
    ])
    def test_head_is_banned_in_code_not_in_prose(self, text, flagged):
        assert any(HEAD_WORD.search(c) for c in code_text(text)) is flagged, text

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
        head = "(a) If Glob returns nothing, the ledger is absent:"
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
        assert ("if Glob returns nothing, or errors with Directory does not exist for that "
                "platform-given directory itself, your processed set is empty, so write nothing "
                "and skip the count;") in rule, rule
        assert "on any other Glob error, or an error on any other path, refuse and report;" in rule, rule
        assert "if Glob returns the ledger, count and extract as (d) below says." in rule, rule

    def test_a_missing_memory_directory_is_absence_and_any_other_glob_error_refuses(self, skill_text):
        step8 = region(skill_text, "### Step 8", "### Step 9")
        assert step8, "Step 8 region is empty — nothing was read"
        plain = step8.replace("`", "")
        assert ("(b) If Glob errors with Directory does not exist for that platform-given directory "
                "itself, the ledger is absent too: write it the same way with the Write tool") in plain
        # The refusal arm: the sentence that opens on any other Glob error must
        # refuse and never write, so a version that drops either reddens.
        head = "(c) **Any other Glob error, or an error on any other path,"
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
            "(a) If Glob returns nothing, the ledger is absent:",
            "(b) If Glob errors with Directory does not exist",
            "(c) **Any other Glob error",
            "(d) If Glob returns the ledger, count with the Grep tool",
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
