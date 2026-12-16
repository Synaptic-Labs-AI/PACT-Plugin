"""
pact-plugin/skills/pact-handoff-harvest/test_skill_loading_harvest.py

Tests for verifying the pact-handoff-harvest skill file structure and content.
Ensures SKILL.md exists, has valid YAML frontmatter, includes all three workflow
variants, supporting sections, keyword routing, and critical protocol references.
"""

import re

import pytest
from pathlib import Path
import yaml


SKILL_DIR = Path(__file__).parent
SKILL_FILE = SKILL_DIR / "SKILL.md"
AGENTS_DIR = SKILL_DIR.parent.parent / "agents"
SECRETARY_FILE = AGENTS_DIR / "pact-secretary.md"

ORPHAN_HEADING = "## Orphaned Handoff Recovery"

# A known sentence of the Orphaned Handoff Recovery section, used as the
# anchor of the non-vacuity guard. It must sit in that section and in no
# other.
ORPHAN_ANCHOR = "Layer 4 fallback"

# The population rule's opening phrase. It must appear ONCE: the ordering arm
# locates the rule with `find`, which returns the FIRST occurrence, so a
# second mention placed earlier would let the block itself sit anywhere.
RULE_PHRASE = "DISCARD ANY SCOPE YOU ARRIVED WITH"

# The two sweeping entry points. Each must POINT AT the population rule.
# NOT `## Standard Harvest Workflow`: see `section` on why it cannot be sliced.
SWEEPING_HEADINGS = (
    "## Incremental Harvest Workflow",
    "## Consolidation Harvest Workflow",
)

# The reference each sweeping section must carry. Deliberately NOT the pointer
# sentence: the property under test is that the section REFERS to the rule, so
# a reworded pointer must stay green and an INLINED COPY of the rule must fail.
# Deliberately NOT "Standard Harvest rule" either — "Standard Harvest Step"
# already appears in both sections, so that shorter phrase is one reword of
# existing text away from being satisfied with no pointer present.
POINTER_ANCHOR = "Standard Harvest population rule"

# Call spellings that remove a file from disk. THIS LIST IS A FLOOR AND NOT
# A PROOF OF ABSENCE: prose can authorise a removal in words no list
# anticipates. The POSITIVE assertion carries the contract. This list catches
# the machine-shaped forms an editor pastes back in.
REMOVAL_CALL_TOKENS = ("unlink", "shutil.rmtree", "os.remove", "os.rmdir", "rm -")


def section(content, heading):
    """Return the slice of `content` running from `heading` to the next `## `.

    Runs to the end of the file when that section is the last one. THE SLICE
    RULE IS THE PARAMETER OF EVERY ARM THAT USES IT, so each arm asserts the
    slice terminated correctly before it reads anything out of it.

    DO NOT SLICE `## Standard Harvest Workflow` WITH THIS. That slice
    terminates on the `## team={team_id}` file-format example inside Step 8
    and never reaches Steps 9 or 10, so an absence read out of it would be an
    absence from two thirds of a section. The Incremental and Consolidation
    sections carry no interior `## ` and slice cleanly, which is why only
    those two are sliced here.
    """
    start = content.find(heading)
    if start == -1:
        return ""
    rest = content[start + len(heading):]
    end = rest.find("\n## ")
    return rest if end == -1 else rest[:end]


@pytest.fixture
def skill_content():
    """Load the skill file content."""
    return SKILL_FILE.read_text()


@pytest.fixture
def secretary_content():
    """Load the secretary agent definition."""
    return SECRETARY_FILE.read_text()


class TestPopulationPrecedence:
    """The dispatch-is-a-hint rule, and that it arrives before Step 1.

    A secretary that reads the rule only AFTER constructing the population has
    already mis-scoped, so presence alone is not enough: the rule must sit
    ahead of Step 1."""

    def test_rule_present(self, skill_content):
        assert "DISCARD ANY SCOPE YOU ARRIVED WITH" in skill_content
        # NOT the whole sentence. The sentence carries an EXAMPLE LIST, and a
        # list is meant to grow: pinning it verbatim turns every future
        # widening into a red that forces a same-commit test edit, which is
        # how an editor learns to update pins without reading them. This
        # substring is the AXIS the list exists to close — a dispatch can hand
        # you a scope that names no task at all — and its removal is the
        # regression. The general opener is pinned above and carries the claim.
        assert "a subset of this workflow's steps" in skill_content
        assert "never the population" in skill_content
        # Verbatim IS right here: this is the load-bearing clause, it is short,
        # and rewording it IS the regression. "anything" and not "a dispatch":
        # a rule claiming precedence over one channel leaves a second channel
        # free to contradict it, which is the defect one layer up.
        assert "outranks anything that contradicts it" in skill_content

    def test_ledger_settles_the_population(self, skill_content):
        """Step 1 constructs the population; the ledger settles it. A reader
        can run the census and still trim to a dispatch range, so Step 2
        carries its own refusal."""
        # LIMB-NEUTRAL ON PURPOSE. The earlier wording named a task set, and a
        # reminder that asserts one limb of a two-limb rule can drop the other
        # — which is how five sites came to cover only the task case. A
        # reminder asserting NO limb cannot contradict the full statement,
        # whichever limb the reader is holding.
        assert "A dispatch does not narrow this list." in skill_content

    def test_workflow_selection_is_not_scope_authority(self, secretary_content):
        """The persona sentence a secretary holds BEFORE it opens the skill
        must not read as authority over what is in scope. Limb-neutral for the
        same reason as the ledger sentence above."""
        assert "never what is in scope" in secretary_content
        assert "workflow as directed by task descriptions" not in secretary_content

    def test_rule_precedes_every_workflow_section(self, skill_content):
        """The rule must sit ahead of ALL THREE workflow sections, not just
        Step 1 of the first one.

        It used to live at the end of Standard Step 0. The Incremental and
        Consolidation sections route to Standard Step 1 and never to Step 0,
        so the only statement carrying the step-subset limb sat off the path
        of the two SWEEPING readers — the ones most likely to be handed a
        step-subset scope. Placing it in the shared preamble puts it on every
        reader's path whichever variant they run, which is what lets the later
        reminders stay short without any of them having to carry both limbs.
        """
        rule = skill_content.find(RULE_PHRASE)
        assert rule != -1
        for heading in ("## Standard Harvest Workflow",) + SWEEPING_HEADINGS:
            section_start = skill_content.find(heading)
            assert section_start != -1, f"{heading!r} is absent"
            assert rule < section_start, (
                f"The population rule sits after {heading!r}, so a reader "
                f"entering there builds a population without meeting it."
            )

    def test_address_is_distinguished_from_scope(self, skill_content):
        """A scope is discarded; an address is kept. Stated as a TEST rather
        than a list, because a list of addresses can drop a member exactly the
        way the abbreviations dropped a limb."""
        assert "AN ADDRESS SAYS WHERE TO LOOK" in skill_content
        assert "dropping it would make you read MORE" in skill_content

    def test_rule_precedes_step_1(self, skill_content):
        # THE GUARD RUNS BEFORE THE OFFSET COMPARE, AND IT IS WHAT MAKES THE
        # COMPARE MEAN ANYTHING. `find` returns the FIRST occurrence, so with
        # the phrase present twice this arm tracks the earliest MENTION rather
        # than the block. A forward pointer or a table of contents carrying
        # the phrase ahead of Step 1 then satisfies the compare while the real
        # block sits after Step 1 — the exact placement this arm forbids.
        assert skill_content.count(RULE_PHRASE) == 1, (
            f"{RULE_PHRASE!r} appears {skill_content.count(RULE_PHRASE)} "
            f"times. The compare below uses `find`, which takes the FIRST "
            f"occurrence, so a second mention placed earlier would let the "
            f"rule block itself sit anywhere. State the rule once."
        )
        rule = skill_content.find(RULE_PHRASE)
        step1 = skill_content.find("### Step 1: Task Discovery")
        assert rule != -1 and step1 != -1
        assert rule < step1, "the rule must arrive before the population is built"

    @pytest.mark.parametrize("heading", SWEEPING_HEADINGS)
    def test_sweeping_workflow_points_at_the_rule(self, skill_content, heading):
        """Both sweeping entry points must POINT AT the population rule.

        The rule lives under `## Standard Harvest Workflow`, but Incremental
        and Consolidation are reader entry points of their own and each is a
        SWEEPING pass, so a reader arriving at either builds a population
        without ever meeting the rule.

        THE ASSERTION IS SECTION-SCOPED, AND THAT IS THE WHOLE ARM. A
        file-wide `in skill_content` check is green whenever the text sits
        anywhere at all — including inside Standard, where the rule already
        lives — so it would pass on a file with neither pointer present and
        measure nothing.

        AND IT NAMES THE REFERENCE, NOT THE POINTER SENTENCE. The property
        under test is that the section REFERS to the rule rather than
        restating it: a reworded pointer must stay green, and an inlined
        second copy of the rule must fail, because a second copy is the drift
        the pointer exists to avoid.
        """
        body = section(skill_content, heading)

        # --- NON-VACUITY. A runaway slice could find the OTHER section's
        # --- pointer and pass while this section carries none.
        assert body.strip(), (
            f"The {heading!r} section is empty or absent, so this arm would "
            f"report on a section that is not there."
        )
        assert "\n## " not in body, (
            f"The {heading!r} slice contains a later heading, so it did not "
            f"terminate at the section boundary and may be reading another "
            f"section's pointer."
        )

        assert POINTER_ANCHOR in body, (
            f"The {heading!r} section does not refer to the "
            f"{POINTER_ANCHOR!r}. This section is a reader entry point and a "
            f"sweeping pass, so a reader who starts here builds a population "
            f"without meeting the rule. Add a pointer, do NOT restate the "
            f"rule here — a second copy drifts."
        )


class TestArtifactLoopShape:
    """Step 3.5 must READ inside the per-feature loop, not after it.

    THIS PINS SHAPE, NOT BEHAVIOUR, AND THE DISTINCTION IS THE POINT. The
    skill describes a shell pipeline in prose; nothing here executes it, so
    these arms cannot prove the pipeline works. They catch the exact
    regression that shipped once: the read instruction sitting AFTER the
    loop, where `$ARTIFACTS` holds only the last feature.

    Behaviour was verified ONCE, by running the pipeline against a
    two-feature journal. That was a one-time proof; this is the standing
    guard, and it watches the instruction's structure alone.
    """

    LOOP_OPEN = 'while IFS= read -r FEATURE; do'
    LOOP_CLOSE = 'done <<< "$FEATURES"'
    READ_MARKER = "READ the paths HERE"

    def test_read_instruction_is_inside_the_loop(self, skill_content):
        for token in (self.LOOP_OPEN, self.LOOP_CLOSE, self.READ_MARKER):
            assert skill_content.count(token) == 1, (
                f"{token!r} appears {skill_content.count(token)} times; the "
                f"offset comparison below needs each to be unambiguous."
            )
        opened = skill_content.find(self.LOOP_OPEN)
        read = skill_content.find(self.READ_MARKER)
        closed = skill_content.find(self.LOOP_CLOSE)
        assert opened < read < closed, (
            "The artifact READ instruction must sit INSIDE the per-feature "
            "loop. $ARTIFACTS is overwritten each iteration, so a read placed "
            "after the loop harvests the last feature only, discards every "
            "other, and reports success."
        )

    def test_merge_prohibition_is_stated(self, skill_content):
        # Load-bearing clause, so pinned verbatim: the resolved object is
        # keyed by workflow alone, and every feature runs the same phases, so
        # merging drops most paths while looking well-formed.
        assert "DO NOT MERGE THE PER-FEATURE OBJECTS INTO ONE" in skill_content
        assert "keyed by `workflow` ALONE" in skill_content


class TestSkillFileExists:
    """Test that the skill file exists."""

    def test_skill_md_exists(self):
        """SKILL.md file must exist in the skill directory."""
        assert SKILL_FILE.exists(), f"SKILL.md not found at {SKILL_FILE}"

    def test_skill_md_is_file(self):
        """SKILL.md must be a regular file, not a directory."""
        assert SKILL_FILE.is_file(), f"{SKILL_FILE} exists but is not a file"


class TestYamlFrontmatter:
    """Test that YAML frontmatter is valid and has required fields."""

    @pytest.fixture
    def frontmatter(self, skill_content):
        """Extract and parse YAML frontmatter from skill file."""
        if not skill_content.startswith("---"):
            pytest.fail("SKILL.md must start with YAML frontmatter (---)")

        end_marker = skill_content.find("---", 3)
        if end_marker == -1:
            pytest.fail("SKILL.md has unclosed YAML frontmatter")

        yaml_content = skill_content[3:end_marker].strip()
        return yaml.safe_load(yaml_content)

    def test_has_name_field(self, frontmatter):
        """Frontmatter must include 'name' field."""
        assert "name" in frontmatter, "YAML frontmatter must include 'name' field"
        assert frontmatter["name"], "'name' field must not be empty"

    def test_has_description_field(self, frontmatter):
        """Frontmatter must include 'description' field."""
        assert "description" in frontmatter, "YAML frontmatter must include 'description' field"
        assert frontmatter["description"], "'description' field must not be empty"

    def test_name_matches_directory(self, frontmatter):
        """Skill name should match the directory name."""
        expected_name = SKILL_DIR.name
        assert frontmatter["name"] == expected_name, (
            f"Skill name '{frontmatter['name']}' should match directory name '{expected_name}'"
        )


class TestWorkflowSections:
    """Test that all three workflow variants are present."""

    def test_has_standard_harvest(self, skill_content):
        """Skill must include Standard Harvest Workflow section."""
        assert "## Standard Harvest Workflow" in skill_content

    def test_has_incremental_harvest(self, skill_content):
        """Skill must include Incremental Harvest Workflow section."""
        assert "## Incremental Harvest Workflow" in skill_content

    def test_has_consolidation_harvest(self, skill_content):
        """Skill must include Consolidation Harvest Workflow section."""
        assert "## Consolidation Harvest Workflow" in skill_content

    def test_section_ordering(self, skill_content):
        """Workflows must be ordered: Standard → Incremental → Consolidation."""
        standard_pos = skill_content.index("## Standard Harvest Workflow")
        incremental_pos = skill_content.index("## Incremental Harvest Workflow")
        consolidation_pos = skill_content.index("## Consolidation Harvest Workflow")
        assert standard_pos < incremental_pos < consolidation_pos, (
            "Workflow ordering must be Standard → Incremental → Consolidation"
        )


class TestSupportingSections:
    """Test that supporting sections are present."""

    def test_has_knowledge_extraction_guide(self, skill_content):
        """Skill must include Knowledge Extraction Guide section."""
        assert "## Knowledge Extraction Guide" in skill_content

    def test_has_investigation_protocol(self, skill_content):
        """Skill must include Investigation Protocol section."""
        assert "## Investigation Protocol" in skill_content

    def test_has_ad_hoc_saves(self, skill_content):
        """Skill must include Ad-Hoc Save Requests section."""
        assert "## Ad-Hoc Save Requests" in skill_content

    def test_has_orphaned_handoff_recovery(self, skill_content):
        """Skill must include Orphaned Handoff Recovery section."""
        assert "## Orphaned Handoff Recovery" in skill_content


class TestKeywordRouting:
    """Test that keyword routing maps trigger keywords to correct workflow variants."""

    @staticmethod
    def _routing_lines(content):
        """Extract lines from the keyword routing paragraph (near top of skill)."""
        return [line for line in content.splitlines() if "→" in line]

    def test_routes_harvest_keyword(self, skill_content):
        """Routing must map 'harvest' to Standard Harvest on the same line."""
        lines = self._routing_lines(skill_content)
        assert any('"harvest"' in line and "Standard Harvest" in line for line in lines), (
            "No routing line maps \'harvest\' to Standard Harvest"
        )

    def test_routes_incremental_keyword(self, skill_content):
        """Routing must map 'incremental' to Incremental Harvest on the same line."""
        lines = self._routing_lines(skill_content)
        assert any('"incremental"' in line and "Incremental Harvest" in line for line in lines), (
            "No routing line maps \'incremental\' to Incremental Harvest"
        )

    def test_routes_consolidation_keyword(self, skill_content):
        """Routing must map 'consolidation' to Consolidation Harvest on the same line."""
        lines = self._routing_lines(skill_content)
        assert any('"consolidation"' in line and "Consolidation Harvest" in line for line in lines), (
            "No routing line maps \'consolidation\' to Consolidation Harvest"
        )

    def test_routes_process_handoffs_keyword(self, skill_content):
        """Routing must map 'process HANDOFFs' to Standard Harvest on the same line."""
        lines = self._routing_lines(skill_content)
        assert any("process HANDOFF" in line and "Standard Harvest" in line for line in lines), (
            "No routing line maps \'process HANDOFFs\' to Standard Harvest"
        )

    def test_routes_remediation_keyword(self, skill_content):
        """Routing must map 'remediation' to Incremental Harvest on the same line."""
        lines = self._routing_lines(skill_content)
        assert any('"remediation"' in line and "Incremental Harvest" in line for line in lines), (
            "No routing line maps \'remediation\' to Incremental Harvest"
        )


class TestSecretaryIntegration:
    """Test that the secretary agent definition loads this skill."""

    def test_secretary_frontmatter_includes_skill(self, secretary_content):
        """Secretary frontmatter skills list must include pact-handoff-harvest."""
        assert "pact-handoff-harvest" in secretary_content, (
            "pact-secretary.md must list pact-handoff-harvest in frontmatter skills"
        )


class TestCriticalProtocolReferences:
    """Test that critical protocol references are present in the skill."""

    def test_has_calibration_record_reference(self, skill_content):
        """Skill must reference CalibrationRecord for variety scoring feedback."""
        assert "CalibrationRecord" in skill_content

    def test_orphan_recovery_records_and_removes_nothing(self, skill_content):
        """The recovery step must RECORD the processed ids and remove no file.

        THIS ARM REPLACES A PIN ON THE OPPOSITE CONTRACT. It used to assert
        that the skill referenced `Path.unlink`, because step 4 told the
        agent how to remove the files it had read. Either of the two file
        classes that step reads can be the ONLY carrier of a HANDOFF, so the
        step was changed to record the ids into the Step 8 ledger and to
        remove nothing. A pin demanding the removed instruction is a pin on
        a defect.

        Deleting the assertion was the other option and it is worse. This
        class is colocated with the skill, so it is the arm a reader of the
        skill directory meets, and a member that asserts nothing reads as
        coverage while it gives none.

        THE THREE PARTS RUN IN THIS ORDER AND THE ORDER IS LOAD-BEARING.
        The non-vacuity guard runs FIRST: a negative assertion on an empty
        or mis-sliced section passes forever while it measures nothing.
        Then the positive assertion carries the contract. Then the negative
        assertion catches a machine-shaped removal pasted back in.

        WHAT THIS CANNOT CATCH: the token list is a FLOOR. An instruction
        that says erase the file in plain words passes the negative part.
        The positive part is what pins the contract itself.

        A sibling arm, `TestOrphanRecoveryCarrierGuard` in
        `tests/test_skills_structure.py`, pins three carrier-test phrases of
        the same section. This arm deliberately does NOT repeat them. It
        carries the SECTION-SCOPED ABSENCE term, which no other arm covers.
        """
        body = section(skill_content, ORPHAN_HEADING)

        # --- NON-VACUITY GUARD. Four checks, and each must pass before the
        # --- assertions below can mean anything.
        assert body.strip(), (
            f"The {ORPHAN_HEADING!r} section is empty or absent, so the "
            f"assertions below would pass while measuring nothing. Either "
            f"the section was removed from the skill, or the slice rule in "
            f"`section` no longer finds its heading."
        )
        assert len(body) < len(skill_content), (
            "The section slice is the whole file, so the scope of this arm "
            "ran away and the absence check below covers text it must not."
        )
        assert ORPHAN_ANCHOR in body, (
            f"The section slice does not contain {ORPHAN_ANCHOR!r}, so it is "
            f"not the section this arm targets. Update ORPHAN_ANCHOR only "
            f"after checking the sentence moved rather than the slice."
        )
        assert "\n## " not in body, (
            "The section slice contains a later heading, so it did not "
            "terminate at the section boundary."
        )

        # --- POSITIVE. The contract the step carries now.
        assert "Do NOT remove the files you read them from" in body, (
            "The Orphaned Handoff Recovery step must tell the agent to "
            "record the processed ids and to remove no file. Its absence "
            "means the step could have reverted to a removal, and either "
            "file class it reads can be the ONLY carrier of a recovered "
            "HANDOFF. If a deliberate rewording changed the phrase, update "
            "it here and state in the update that the step removes nothing."
        )

        # --- NEGATIVE. A floor, not a proof of absence.
        for token in REMOVAL_CALL_TOKENS:
            assert token not in body, (
                f"The Orphaned Handoff Recovery step contains {token!r}, "
                f"which removes a file. That step reads the session journal "
                f"and the task files, and either can be the only carrier of "
                f"a HANDOFF, so it must record the ids and remove nothing. "
                f"REMOVAL_CALL_TOKENS is a floor: seeing one is proof of a "
                f"regression, and seeing none is not proof of safety."
            )

    def test_has_processed_tasks_tracking(self, skill_content):
        """Skill must reference processed task tracking for dedup."""
        assert "processed_tasks" in skill_content or "session_processed_tasks" in skill_content, (
            "Skill must reference processed task tracking for incremental dedup"
        )


def _prune_bullet(content: str) -> str:
    """The Step 3 prune block: the one head bullet that authorises removing
    another team's section, plus its indented sub-items, up to the next
    top-level bullet or heading."""
    step = section(content, "### Step 3: Consolidate and Prune")
    assert step, "Step 3 heading not found"
    lines = step.splitlines()
    heads = [i for i, ln in enumerate(lines) if "`## team=` sections" in ln]
    assert len(heads) == 1, "expected exactly one prune bullet in Step 3"
    block = [lines[heads[0]]]
    for ln in lines[heads[0] + 1:]:
        if ln.strip() and not ln[0].isspace():
            break
        block.append(ln)
    return "\n".join(block)


class TestLedgerPruneRulings:
    """The ledger is shared by every secretary across every project, so the
    prune bullet is the one instruction that can delete another instance's
    records. Each arm pins a phrase one ruling needs; removing the phrase
    reopens the deletion it closed."""

    def test_undated_section_is_unjudgeable_not_stale(self, skill_content):
        bullet = _prune_bullet(skill_content)
        assert "unjudgeable, not stale" in bullet
        # The SAME phrase as the secretary's Working Memory guard, so one grep
        # finds both three-state sites.
        assert "a criterion that cannot be evaluated never does" in bullet

    def test_guard_phrase_is_shared_with_secretary(self, skill_content, secretary_content):
        phrase = "a criterion that cannot be evaluated never does"
        assert phrase in skill_content
        assert phrase in secretary_content

    def test_age_never_prunes_and_completion_is_verified(self, skill_content):
        bullet = _prune_bullet(skill_content)
        assert "Age never prunes" in bullet
        assert "30 days" not in bullet
        assert "VERIFIED" in bullet
        # The verification names WHERE the journal is and WHICH events count.
        assert "{config_dir}/pact-sessions/{project}/{session_id}" in bullet
        assert "read-last" in bullet
        assert "--type session_end" in bullet
        assert "--type session_paused" in bullet
        assert "session-journal.jsonl` does not exist" in bullet
        # A close that was later resumed is not a completion: the newest
        # completion event must postdate the newest session_start.
        assert "--type session_start" in bullet
        assert "later than the `ts` of the `session_start` event" in bullet
        assert "the team is live and the section stays" in bullet
        # The deviation clause that stops "paused might resume, so keep it",
        # stated against the ordering rule: speculation never keeps, an
        # observed later start does.
        assert "speculation that the session might resume never keeps a section" in bullet
        assert "only an observed `session_start` later than the completion event does" in bullet

    def test_report_precedes_removal(self, skill_content):
        bullet = _prune_bullet(skill_content)
        report = bullet.find("Before removing anything, report what you would remove")
        assert report != -1
        assert "each section header with its byte size" in bullet
        assert "its ground (verified by journal, or team-wide sibling)" in bullet
        assert "the section count and byte total" in bullet
        remove = bullet.find("Then REPLACE each of those sections with its tombstone")
        assert remove != -1
        assert report < remove
        # The removal IS the record — item 7 substitutes a tombstone rather
        # than deleting. A rewrite back to write-then-remove, where an agent
        # can skip the write and still perform a complete-looking removal,
        # must red here.
        assert "The record IS the removal" in bullet

    # The arms above pin the INGREDIENTS of the verification (paths, event
    # types). A rewrite that keeps every ingredient and flips the CONSEQUENCE
    # ("cannot verify, so remove it") kept them all green. The arms below pin
    # the consequences. They are still substrings: an added exception clause
    # ("skip the report when...", "unless older than a month") is invisible
    # to every arm in this class, and only a reader catches it.

    def test_failed_verification_keeps_the_section(self, skill_content):
        bullet = _prune_bullet(skill_content)
        # Pinned whole: a present directory with no journal is could-not-verify,
        # and an ABSENT directory is could-not-verify too. Absence under the
        # reader's config root cannot separate "reaped under mine" from "alive
        # under another", so neither branch licenses a removal.
        assert (
            "If the directory exists but `{that dir}/session-journal.jsonl` "
            "does not exist, the team cannot be verified from that section: "
            "it stays."
        ) in bullet
        assert (
            "If the session directory does not exist under `{config_dir}`, "
            "the section cannot be verified from this root: it stays."
        ) in bullet
        # An id-less header resolves by prefix find only on exactly one line.
        assert ("two or more lines, a line whose project folder is not a project by the shape above, "
                "or a non-zero exit mean the section cannot be verified: it stays") in bullet
        assert "A `{team_id}` of any other shape with no project or session id cannot be resolved: the section stays" in bullet
        assert "In every other verification outcome, the section stays" in bullet
        # A null start is could-not-verify, never complete: the CLI prints the
        # same null for a missing event, a missing journal and a mistyped type.
        assert "the `session_start` read is non-null" in bullet
        assert "could not verify" in bullet
        # Pinned from its subject, so "is not later than" reddens.
        assert "the later of their `ts` values is later than the `ts`" in bullet
        # Pins this wording of the age rule; an age clause added ELSEWHERE in
        # the bullet is not caught.
        assert "however old, is not a ground for removal" in bullet

    def test_single_ground_is_verified_completion(self, skill_content):
        bullet = _prune_bullet(skill_content)
        assert "exactly one ground and no other" in bullet
        assert (
            "you have VERIFIED that its team is complete by reading that "
            "session's journal"
        ) in bullet
        # The dropped own-team ground must not come back under any wording.
        assert "your own team's section" not in bullet
        assert "never removes your own section" not in bullet
        assert "wrap-up" not in bullet

    def test_completion_is_per_team_and_ids_are_read_off_the_whole_line(self, skill_content):
        bullet = _prune_bullet(skill_content)
        assert "Completion is a property of the team" in bullet
        assert "including siblings whose header carries no project or session id" in bullet
        # Item 5 marks; only item 7 removes.
        assert "is marked for removal" in bullet
        assert "read the ids wherever they sit on that line" in bullet
        assert (
            "A session id is five lowercase-hex groups of 8-4-4-4-12 characters "
            "joined by hyphens, the shape the session-directory reaper accepts; "
            "any other shape counts as no session id"
        ) in bullet

    def test_reaped_directory_is_not_a_ground(self, skill_content):
        bullet = _prune_bullet(skill_content)
        # INVERTED. This arm used to pin the reaped-directory ground in the two
        # places that stated it. That ground is deleted: PACT reaps only under
        # the ending session's own config root and no section records which root
        # its session ran under, so "reaped under mine" and "alive under another"
        # produce identical bytes and the ground could never be soundly checked.
        # Pinned as an ABSENCE rather than removed, because deleting the arm
        # would leave nothing to red if the branch were reinstated.
        assert "has reaped" not in bullet
        # Pins the CONSEQUENCE too, so a reinstatement worded differently from
        # the original still reds: nothing may route to the team-wide
        # escalation except a journal verification.
        assert "the team is complete, go to item 5" not in bullet

    def test_id_less_header_resolves_only_on_exactly_one_match(self, skill_content):
        bullet = _prune_bullet(skill_content)
        assert "-name 'XXXXXXXX-*'" in bullet
        assert "exactly one line is the session directory, continue with it as if the header had named it" in bullet
        assert "no line means the session cannot be located from this config root: it stays" in bullet

    def test_a_project_name_outside_the_shape_counts_as_no_project(self, skill_content):
        bullet = _prune_bullet(skill_content)
        head, tail = "A project is a run of letters, digits, ", "; any other shape counts as no project."
        start = bullet.find(head)
        assert start != -1, f"no {head!r} sentence in the prune bullet"
        end = bullet.find(tail, start)
        assert end != -1, bullet[start:start + 200]
        extra = re.findall(r"`([^`]+)`", bullet[start + len(head):end])
        # The session-dir builder writes only these characters into the project
        # folder, so a wider set admits names that never reach disk, such as #h,
        # which an unanchored Glob pattern reads as matching every project.
        assert sorted(extra) == ["-", "_"], extra
        shape = re.compile("[A-Za-z0-9%s]+" % re.escape("".join(extra)))
        for name in ("example_com", "a-b", "PACT-prompt"):
            assert shape.fullmatch(name), name
        for name in ("example.com", "#h", ".", "..", "", "my app", "a/b"):
            assert not shape.fullmatch(name), name

    def test_a_find_line_with_a_session_folder_outside_the_shape_stays_and_is_reported(self, skill_content):
        bullet = _prune_bullet(skill_content)
        head = "A line whose session folder name holds any character other than letters, digits, "
        tail = " cannot be verified either: the section stays; report that line to the team-lead."
        start = bullet.find(head)
        assert start != -1, f"no {head!r} sentence in the prune bullet"
        end = bullet.find(tail, start)
        assert end != -1, bullet[start:start + 200]
        extra = re.findall(r"`([^`]+)`", bullet[start + len(head):end])
        # The same character set as the project rule: a session folder name
        # with _ is accepted, and anything else outside it stays and is reported.
        assert sorted(extra) == ["-", "_"], extra
        shape = re.compile("[A-Za-z0-9%s]+" % re.escape("".join(extra)))
        for name in ("0123abcd-0000-4000-8000-0123456789ab", "a_b", "a-b_c"):
            assert shape.fullmatch(name), name
        for name in ("a.b", "a b", "#h", ".", "..", "", "a/b"):
            assert not shape.fullmatch(name), name

    def test_equal_ts_is_not_later(self, skill_content):
        bullet = _prune_bullet(skill_content)
        assert "Equal `ts` values are not later: a tie means not complete, the section stays" in bullet

    def test_sub_items_run_in_execution_order(self, skill_content):
        bullet = _prune_bullet(skill_content)
        heads = ["Address.", "Existence.", "Reads.", "Ordering.",
                 "Team-wide removal.", "Report.", "Replace with a tombstone."]
        positions = [bullet.find(f"**{h}**") for h in heads]
        assert -1 not in positions, positions
        assert positions == sorted(positions), positions

    def test_step_8_header_carries_the_on_disk_names(self, skill_content):
        # Step 8 writes the header Step 3 later reads as a filesystem path.
        start = skill_content.find("### Step 8: Update Processed Task Tracking")
        assert start != -1
        end = skill_content.find("\n### Step 9", start)
        assert end != -1
        step8 = skill_content[start:end]
        assert "exact on-disk names" in step8
        assert "resolve-session-dir" in step8


class TestWorkingMemoryIsAViewOfTheStore:
    """Harvests write the store; the Working Memory section is rebuilt from it
    by `sync`, and only when the dispatch says so. Each arm pins a phrase the
    quiet-harvest rule needs; removing it reopens a hand edit or a silent
    block write."""

    PROPAGATE_SENTENCE = "Then propagate the store into the Working Memory block."

    def _step_4(self, skill_content):
        start = skill_content.find("### Step 4: Reconcile Working Memory")
        assert start != -1
        end = skill_content.find("\n### Step 5", start)
        assert end != -1
        return skill_content[start:end]

    def test_consolidation_step_4_rebuilds_with_sync_and_never_by_hand(self, skill_content):
        step4 = self._step_4(skill_content)
        assert "`sync`" in step4
        assert "No command syncs Working Memory" not in step4
        assert "rewrite the Working Memory section directly" not in step4
        assert "exceeds the budget" not in step4

    def test_preamble_states_the_propagation_rule(self, skill_content):
        preamble = skill_content[:skill_content.find("## Standard Harvest Workflow")]
        assert preamble, "the Standard Harvest heading moved; the preamble slice is empty"
        assert self.PROPAGATE_SENTENCE in preamble
        assert "--no-sync" in preamble

    def test_propagate_step_sits_between_save_and_tracking(self, skill_content):
        step7 = skill_content.find("### Step 7: Save to pact-memory")
        step75 = skill_content.find("### Step 7.5: Propagate (only when dispatched)")
        step8 = skill_content.find("### Step 8: Update Processed Task Tracking")
        assert -1 not in (step7, step75, step8), (step7, step75, step8)
        assert step7 < step75 < step8, (step7, step75, step8)

    def test_secretary_rebuilds_at_spawn_instead_of_rewriting(self, secretary_content):
        start = secretary_content.find("1. **Rebuild Working Memory from the store**")
        assert start != -1
        end = secretary_content.find("\n2. **Search pact-memory**", start)
        assert end != -1
        spawn_step = secretary_content[start:end]
        assert "`sync`" in spawn_step
        # The rebuild is skipped on a declared resumption so the arc's later
        # agents judge from the same baseline as its earlier ones. An editor who
        # removes the condition and makes the rebuild unconditional again hands
        # the post-resumption cohort this arc's own conclusions, which is the
        # contamination the condition exists to prevent. The block being older
        # than the store on such a session is deliberate and has a named expiry;
        # neglect has none. Two SEPARATE assertions, because one pin covering
        # both goes green while half the behaviour is gone and cannot say which
        # half regressed.
        # The condition: the fact the step reads to decide.
        assert "session_resumption_surfaced" in spawn_step
        # The report: a skip nobody can see is indistinguishable from a rebuild
        # that failed, so an unreported skip is the failure, not the feature.
        assert "Working Memory: not rebuilt" in spawn_step
        assert "Remove stale entries by rewriting the Working Memory section" not in secretary_content
        assert "derived view" in secretary_content
