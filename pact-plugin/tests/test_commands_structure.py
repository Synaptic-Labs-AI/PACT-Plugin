"""
Tests for commands/ directory structural validation.

Tests cover:
1. All expected command files exist
2. YAML frontmatter is valid with required fields
3. Frontmatter has description field
4. Command body contains substantive content
5. Commands reference $ARGUMENTS where appropriate
6. AskUserQuestion option labels and counts in wrap-up.md and peer-review.md
"""
import json
import os
import re
import shlex
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pytest

from fixtures.tracked_files import tracked_files as _shared_tracked_files
from helpers import parse_frontmatter, CHILD_PYTHON
from shared.intentional_wait import KNOWN_RESOLVERS

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
COMMANDS_DIR = PLUGIN_ROOT / "commands"
REPO_ROOT = PLUGIN_ROOT.parent


def _tracked_files(repo_root, relative_dir, pattern=None):
    """Exercise the helper's keep_deleted option; content consumers use false."""
    return _shared_tracked_files(
        repo_root, relative_dir, pattern, keep_deleted=True
    )


def _shipped_population(relative_dir, pattern=None):
    """Tracked population under the plugin, named by the directory's own name.

    A CONTENT consumer: deleted index entries are dropped (``keep_deleted``
    false), because every caller reads the file. Keeping a deleted entry here
    turns one local deletion into FileNotFoundError from each scan instead of
    the named missing-file failure the consumers already report.

    An installed plugin cache places the plugin under a version directory
    (``.../PACT/4.8.34``), where a literal ``pact-plugin/`` prefix matches
    nothing. An install that genuinely omits the artifact skips the asking
    test by name instead of raising through it.

    Only the helper's empty-population shape is a layout omission. Its
    fail-closed refusals (unavailable git, an unsafe root) fail in every
    layout rather than skipping as though the artifact were absent.
    """
    try:
        return _shared_tracked_files(REPO_ROOT, relative_dir, pattern)
    except AssertionError as exc:
        if "empty tracked population" not in str(exc):
            raise
        if PLUGIN_ROOT.name == "pact-plugin":
            raise
        pytest.skip(
            f"installed layout {PLUGIN_ROOT} ships no {relative_dir!r}; "
            "the command-structure claims are about the dev checkout")

# The shutdown loop's call AS IT APPEARS INSIDE THE FENCED BLOCK.
#
# Anchoring on the bare call form instead is satisfied by the PROSE sentence
# that introduces the loop on each of these surfaces, which carries the
# identical literal. Measured: with a bare-call anchor, deleting pause.md's
# and refresh.md's ENTIRE loop body produced 0 failures across the 207-test
# structural set, while the same deletion on wrap-up.md (which names the call
# once) fired 3 pins — so the green was the prose copy absorbing the edit,
# not a dead pin. The predecessor anchor, `then: TaskStop("{teammate_name}")`,
# occurred only inside the loop and DID catch this; dropping the `then: `
# prefix was required when the second tier went away, but it silently widened
# the anchor from loop-scoped to file-wide. This constant restores the
# predecessor's coverage envelope.
#
# BRITTLENESS, stated so a future red is not mistaken for a bug: this pins the
# pseudocode line AND its two-space indent, so a behaviourally-identical reflow
# of the loop turns the pins red. That is intended — on an LLM-loaded surface
# the loop's SHAPE is the instruction — but if you loosen it back to the bare
# call form you reopen the hole described above. Change the surfaces and this
# constant together. 55 bytes, and it occurs exactly once in each of
# pause.md, refresh.md and wrap-up.md; a future edit that breaks that identity
# breaks the pins, which is the point.
SHUTDOWN_LOOP_CALL = 'For each active teammate:\n  TaskStop("{teammate_name}")'
# Each of the three stops the secretary after the loop: the journal records its
# stop just before it. Both calls must stand, in this order.
SHUTDOWN_LOOP_THEN_SECRETARY = re.compile(
    re.escape(SHUTDOWN_LOOP_CALL).replace("teammate:", "teammate\\ except\\ the\\ secretary:")
    + r'.*stop the secretary at once with `TaskStop\("secretary"\)`', re.S)

# ---------------------------------------------------------------------------
# KNOWN LIMITS of the shutdown pins below — the SET, in one place, because a
# named limit is a different object from an unknown hole and the difference is
# only legible when they are listed together. Each is deliberate and each
# fails in a direction we chose; none is a TODO.
#
#   1. _section_by_heading cannot exclude a heading DEEPER than its anchor: a
#      #### subsection nested inside the section, carrying a TaskStop,
#      satisfies the assertion even when the section's own call is gone.
#
#   2. test_no_undeclared_teammate_stopping_command scans for the call form
#      "TaskStop(" WITH the paren, so a command instructing a stop in prose
#      only — a bare `TaskStop` — is invisible to it. NOT widened on purpose:
#      bare-word matching flags every cross-reference (orchestrate.md names
#      TaskStop solely to point at imPACT), and a scan that cries wolf gets
#      relaxed.
#
# Both verified by execution, not inferred from reading.
# ---------------------------------------------------------------------------

EXPECTED_COMMANDS = {
    "bootstrap",
    "comPACT",
    "imPACT",
    "orchestrate",
    "pause",
    "peer-review",
    "pin-memory",
    "plan-mode",
    "rePACT",
    "refresh",
    "telegram-setup",
    "wrap-up",
}


@pytest.fixture
def command_files():
    """Load tracked command markdown files."""
    files = _shipped_population(f"{PLUGIN_ROOT.name}/commands", "*.md")
    assert COMMANDS_DIR / "refresh.md" in files
    return files


class TestTrackedCommandPopulation:
    @staticmethod
    def _git(root, *args):
        subprocess.run(
            ["git", *args], cwd=root, capture_output=True, check=True
        )

    def test_untracked_is_invisible_and_tracked_deletion_stays(self, tmp_path):
        commands = tmp_path / "pact-plugin" / "commands"
        nested = commands / "nested"
        nested.mkdir(parents=True)
        tracked = commands / "refresh.md"
        deep_tracked = nested / "deep.py"
        tracked.write_text("tracked\n", encoding="utf-8")
        deep_tracked.write_text("tracked\n", encoding="utf-8")
        self._git(tmp_path, "init", "-q")
        self._git(tmp_path, "add", "-A")
        untracked = commands / "000_untracked_probe.md"
        deep_untracked = nested / "untracked.py"
        untracked.write_text("untracked\n", encoding="utf-8")
        deep_untracked.write_text("untracked\n", encoding="utf-8")

        direct = _tracked_files(tmp_path, "pact-plugin/commands", "*.md")
        tree = _tracked_files(tmp_path, "pact-plugin/commands")
        assert tracked in direct
        assert untracked not in direct
        assert deep_tracked in tree
        assert deep_untracked not in tree

        tracked.unlink()
        deep_tracked.unlink()
        tree_after_deletion = _tracked_files(tmp_path, "pact-plugin/commands")
        assert tracked in tree_after_deletion
        assert deep_tracked in tree_after_deletion

    def test_gitless_fallback_is_nonempty_or_loud(self, tmp_path):
        commands = tmp_path / "pact-plugin" / "commands"
        commands.mkdir(parents=True)
        tracked = commands / "refresh.md"
        tracked.write_text("exported\n", encoding="utf-8")
        assert tracked in _tracked_files(
            tmp_path, "pact-plugin/commands", "*.md"
        )

        with pytest.raises(AssertionError, match="empty tracked population"):
            _tracked_files(tmp_path, "pact-plugin/agents", "*.md")

    def test_layout_guard_classifies_by_failure_shape(
            self, tmp_path, monkeypatch):
        """Outside the dev checkout, only an EMPTY population is a layout gap.

        The helper's fail-closed refusals are failures in every layout; a
        blanket catch would relabel broken git as an installed layout that
        ships no commands. The skip reason must name the layout omission, and
        the refusal must surface with its own message.
        """
        install = tmp_path / "PACT" / "4.8.34"
        commands = install / "commands"
        commands.mkdir(parents=True)
        (commands / "untracked.md").write_text("untracked\n", encoding="utf-8")
        self._git(tmp_path, "init", "-q")
        monkeypatch.setitem(globals(), "REPO_ROOT", tmp_path)
        monkeypatch.setitem(globals(), "PLUGIN_ROOT", install)

        with pytest.raises(pytest.skip.Exception, match="installed layout"):
            _shipped_population(f"{install.name}/commands", "*.md")

        real_run = subprocess.run

        def fake_run(args, **kwargs):
            if args[:2] == ["git", "ls-files"]:
                return subprocess.CompletedProcess(
                    args, 128, stdout="", stderr="fatal: synthetic index failure"
                )
            if args[:2] == ["git", "rev-parse"]:
                return subprocess.CompletedProcess(
                    args, 0, stdout="true\n", stderr="")
            return real_run(args, **kwargs)

        monkeypatch.setattr(subprocess, "run", fake_run)
        try:
            _shipped_population(f"{install.name}/commands", "*.md")
        except AssertionError as exc:
            assert "Refusing to widen" in str(exc), exc
        except pytest.skip.Exception as exc:
            # A skip here means the guard swallowed the refusal as a layout
            # omission; that is the defect this arm exists to catch.
            raise AssertionError(
                f"the layout guard swallowed a refusal as a skip: {exc}"
            ) from exc
        else:
            raise AssertionError("the refusal did not surface at all")


def test_command_files_fixture_excludes_untracked_commands(tmp_path, monkeypatch, request):
    """The FIXTURE, not only the helper, must read the git index.

    Reverting ``command_files`` to ``COMMANDS_DIR.glob("*.md")`` keeps every
    helper arm green; this arm resolves the fixture itself and reddens, because
    a valid-shaped untracked command then joins the population.
    """
    repo = tmp_path / "repo"
    commands = repo / "pact-plugin" / "commands"
    commands.mkdir(parents=True)
    known = commands / "refresh.md"
    known.write_text("---\ndescription: known\n---\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(
        ["git", "add", "--", "pact-plugin/commands/refresh.md"], cwd=repo, check=True)
    probe = commands / "000_untracked_probe.md"
    probe.write_text(known.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setitem(globals(), "REPO_ROOT", repo)
    # PLUGIN_ROOT too: the population name is derived from it, so a patched
    # REPO_ROOT alone would keep looking for the real directory's name.
    monkeypatch.setitem(globals(), "PLUGIN_ROOT", repo / "pact-plugin")
    monkeypatch.setitem(globals(), "COMMANDS_DIR", commands)

    files = request.getfixturevalue("command_files")

    assert known in files
    assert probe not in files, (
        "an untracked command joined the shipped population; command_files is "
        "not reading the git index"
    )


def test_xref_scan_population_excludes_untracked_sources(tmp_path, monkeypatch):
    """The SCAN, not only the helper, must read the git index.

    Reverting ``_candidate_files`` to ``root.rglob("*")`` keeps every helper arm
    green; this arm drives the scan and reddens, because an untracked source
    file then enters the set the xref oracle judges.
    """
    repo = tmp_path / "repo"
    plugin = repo / "pact-plugin"
    commands = plugin / "commands"
    commands.mkdir(parents=True)
    tracked = commands / "refresh.md"
    tracked.write_text("clean\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "--", "pact-plugin"], cwd=repo, check=True)
    probe = commands / "000_untracked_probe.md"
    probe.write_text("clean\n", encoding="utf-8")
    monkeypatch.setitem(globals(), "REPO_ROOT", repo)
    monkeypatch.setitem(globals(), "PLUGIN_ROOT", plugin)
    monkeypatch.setattr(
        TestNoDanglingOrchestrationSkillRefs, "PLUGIN_ROOT", plugin)
    monkeypatch.setattr(
        TestNoDanglingOrchestrationSkillRefs, "SCAN_DIRS", ("commands",))

    candidates = TestNoDanglingOrchestrationSkillRefs._candidate_files()

    assert tracked in candidates
    assert probe not in candidates, (
        f"untracked {probe.name} joined the xref scan population; "
        "_candidate_files is not reading the git index")


def test_deleted_tracked_command_is_a_named_missing_failure(
        tmp_path, monkeypatch, request):
    """A deleted tracked command must leave the content population, not crash it.

    With ``keep_deleted=True`` the fixture keeps the path, every scan raises
    FileNotFoundError, and one deletion surfaces as a storm of errors instead of
    the named ``Missing command:`` failure the oracle already provides.
    """
    repo = tmp_path / "repo"
    commands = repo / "pact-plugin" / "commands"
    commands.mkdir(parents=True)
    for name in sorted(EXPECTED_COMMANDS):
        (commands / f"{name}.md").write_text(
            "---\ndescription: fixture\n---\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "--", "pact-plugin"], cwd=repo, check=True)
    doomed = commands / "orchestrate.md"
    doomed.unlink()  # the index entry stays; the disk entry is gone

    monkeypatch.setitem(globals(), "REPO_ROOT", repo)
    monkeypatch.setitem(globals(), "PLUGIN_ROOT", repo / "pact-plugin")
    monkeypatch.setitem(globals(), "COMMANDS_DIR", commands)

    files = request.getfixturevalue("command_files")
    assert doomed not in files, (
        f"the deleted tracked {doomed.name} stayed in the content population; "
        "every scan would raise FileNotFoundError instead of naming it")
    with pytest.raises(AssertionError, match="Missing command: orchestrate"):
        TestCommandFilesExist().test_all_expected_commands_present(files)


class TestCommandFilesExist:
    def test_commands_directory_exists(self):
        assert COMMANDS_DIR.is_dir()

    def test_all_expected_commands_present(self, command_files):
        names = {f.stem for f in command_files}
        for expected in EXPECTED_COMMANDS:
            assert expected in names, f"Missing command: {expected}"


class TestCommandFrontmatter:
    def test_all_have_frontmatter(self, command_files):
        for f in command_files:
            text = f.read_text(encoding="utf-8")
            assert text.startswith("---"), f"{f.name} missing YAML frontmatter"

    def test_has_description(self, command_files):
        for f in command_files:
            text = f.read_text(encoding="utf-8")
            fm = parse_frontmatter(text)
            assert fm is not None, f"{f.name} has invalid frontmatter"
            assert "description" in fm, f"{f.name} missing description"
            assert len(fm["description"]) > 0, f"{f.name} has empty description"


class TestCommandBody:
    def test_has_substantive_content(self, command_files):
        for f in command_files:
            text = f.read_text(encoding="utf-8")
            # After frontmatter, check body
            _, _, body = text.partition("---")
            _, _, body = body.partition("---")
            assert len(body.strip()) > 50, f"{f.name} body too short"

    def test_orchestrate_references_arguments(self, command_files):
        for f in command_files:
            if f.stem == "orchestrate":
                text = f.read_text(encoding="utf-8")
                assert "$ARGUMENTS" in text, "orchestrate.md should reference $ARGUMENTS"


def _extract_option_labels(text):
    """Extract AskUserQuestion option labels from **"Label"** pattern."""
    return re.findall(r'\*\*"([^"]+)"\*\*', text)


class TestAskUserQuestionOptions:
    """Validate AskUserQuestion option labels and counts in session-decision commands."""

    @pytest.fixture
    def wrapup_content(self):
        return (COMMANDS_DIR / "wrap-up.md").read_text(encoding="utf-8")

    @pytest.fixture
    def peer_review_content(self):
        return (COMMANDS_DIR / "peer-review.md").read_text(encoding="utf-8")

    # --- wrap-up.md Step 8 ---

    def test_wrapup_has_three_options(self, wrapup_content):
        """Step 8 session decision has 3 options (graceful option removed — TeamDelete tool gone)."""
        # Extract only from the Session Decision section (after "Session Decision")
        session_section = wrapup_content.split("Session Decision")[1]
        labels = _extract_option_labels(session_section)
        assert len(labels) == 3, f"wrap-up.md session decision should have 3 options, found {len(labels)}: {labels}"

    def test_wrapup_yes_continue_option(self, wrapup_content):
        assert '"Yes, continue"' in wrapup_content

    def test_wrapup_pause_option(self, wrapup_content):
        assert '"Pause work for now"' in wrapup_content

    def test_wrapup_no_end_session_option(self, wrapup_content):
        assert '"No, end session"' in wrapup_content

    def test_wrapup_no_graceful_end_session_option(self, wrapup_content):
        """Regression guard: graceful option removed (TeamDelete tool gone)."""
        assert '"End session (graceful)"' not in wrapup_content

    def test_wrapup_pause_invokes_pause_command(self, wrapup_content):
        """Pause option should invoke /PACT:pause."""
        assert "/PACT:pause" in wrapup_content

    def test_wrapup_taskstop_confined_to_end_session_branch(self, wrapup_content):
        """The continue branch must keep teammates alive, and the pause branch
        delegates to /PACT:pause which already stops them — a second loop there
        would duplicate it. Only the terminal branch stops teammates."""
        section = wrapup_content.split("Session Decision")[1]
        yes = section.find('**"Yes, continue"**')
        pause = section.find('**"Pause work for now"**')
        end = section.find('**"No, end session"**')
        assert -1 not in (yes, pause, end) and yes < pause < end, (
            "step 8's three options must be present in continue/pause/end order"
        )
        assert SHUTDOWN_LOOP_THEN_SECRETARY.search(section[end:]), (
            "the end-session branch must carry the shutdown loop. Anchored on "
            "the LOOP form because the end-session slice contains five prose "
            "mentions of TaskStop against one real call, so a bare-word "
            "assertion stays green with the loop deleted. The two negative "
            "legs below stay on the bare word on purpose — for leak detection "
            "over-sensitivity is the safe direction."
        )
        assert "TaskStop" not in section[yes:pause], "TaskStop leaked into the continue branch"
        assert "TaskStop" not in section[pause:end], "TaskStop leaked into the pause branch"

    # --- peer-review.md step 7 ---

    def test_peer_review_has_three_merge_options(self, peer_review_content):
        """Step 7 merge authorization has 3 options."""
        # Extract only from the merge authorization section (after "Merge Authorization")
        merge_section = peer_review_content.split("Merge Authorization")[1]
        labels = _extract_option_labels(merge_section)
        assert len(labels) == 3, (
            f"peer-review.md merge section should have 3 options, found {len(labels)}: {labels}"
        )

    def test_peer_review_yes_merge_option(self, peer_review_content):
        assert '"Yes, merge"' in peer_review_content

    def test_peer_review_continue_reviewing_option(self, peer_review_content):
        assert '"Continue reviewing"' in peer_review_content

    def test_peer_review_pause_option(self, peer_review_content):
        assert '"Pause work for now"' in peer_review_content

    # --- Shared Pause option consistency ---

    def test_pause_option_label_consistent(self, wrapup_content, peer_review_content):
        """Both commands should use the same Pause option label."""
        label = "Pause work for now"
        assert label in wrapup_content, "wrap-up.md missing shared Pause label"
        assert label in peer_review_content, "peer-review.md missing shared Pause label"

    def test_pause_description_consistent(self, wrapup_content, peer_review_content):
        """Both commands should use the same Pause description."""
        desc = "Save session knowledge and pause"
        assert desc in wrapup_content, "wrap-up.md missing shared Pause description"
        assert desc in peer_review_content, "peer-review.md missing shared Pause description"


CONSUMER_COMMANDS = [
    "orchestrate",
    "peer-review",
    "comPACT",
    "rePACT",
    "plan-mode",
]

# Canonical-form components that must appear in at least one consumer command
# under v4.0.0. The PACT ROLE marker is structural (load-bearing for
# session_init detection); the team-join note orients the spawned teammate.
# The teachback directive is intentionally absent from this list — under
# v4.0.0 teachback is delivered via the spawn-time skills: frontmatter
# (pact-teachback skill), not a per-prompt instruction.
CANONICAL_FORM_COMPONENTS = [
    ("PACT_ROLE_marker", "YOUR PACT ROLE: teammate ("),
    ("team_join_note", "joining team"),
    ("teachback_gated_anchor", "Teachback-Gated Dispatch"),
    ("addBlockedBy_call", "addBlockedBy"),
]


class TestPactRoleTeammateInConsumerCommandsByFile:
    """Class A: parametrize over consumer-command files.

    Diagnostic axis = WHICH FILE leaked. Each consumer command file
    (orchestrate, peer-review, comPACT, rePACT, plan-mode) must contain the
    canonical YOUR PACT ROLE: teammate ( marker. A test failure points
    directly at the file that lost the marker, regardless of which canonical-
    form component drifted.
    """

    @pytest.mark.parametrize("name", CONSUMER_COMMANDS)
    def test_contains_canonical_pact_role(self, name):
        path = COMMANDS_DIR / f"{name}.md"
        assert path.exists(), f"Consumer command file missing: {name}.md"
        text = path.read_text(encoding="utf-8")
        assert "YOUR PACT ROLE: teammate (" in text, (
            f"{name}.md must contain canonical 'YOUR PACT ROLE: teammate (' "
            "marker — load-bearing for the routing chain that detects a "
            "teammate spawn at session_init time."
        )


class TestPactRoleTeammateInConsumerCommandsByComponent:
    """Class B: parametrize over canonical-form components.

    Diagnostic axis = WHICH COMPONENT of the canonical dispatch form leaked.
    For each canonical-form component (PACT ROLE marker, team-join note,
    Teachback-Gated Dispatch anchor, addBlockedBy call), assert it appears in at least one
    consumer command. Together with Class A (file axis), Class A failures
    isolate the file while Class B failures isolate the component —
    independent diagnostic signal.
    """

    @pytest.mark.parametrize("label,substr", CANONICAL_FORM_COMPONENTS)
    def test_canonical_form_component_present_in_at_least_one_consumer(
        self, label, substr
    ):
        bodies = {
            name: (COMMANDS_DIR / f"{name}.md").read_text(encoding="utf-8")
            for name in CONSUMER_COMMANDS
        }
        if not any(substr in body for body in bodies.values()):
            pytest.fail(
                f"canonical-form component {label!r} (substring {substr!r}) "
                f"not present in any consumer command file. The component is "
                f"load-bearing for the dispatch contract; if no file carries "
                f"it, every spawned teammate loses the corresponding signal."
            )


class TestNoFirstActionFossilInConsumerCommands:
    """Negative-invariant fossilization guard: consumer command dispatch-prompt
    templates must not contain the v3.x FIRST-ACTION + Skill("PACT:teammate-bootstrap")
    pattern. The skill was deleted in C9; any surviving invocation produces
    teammates whose first tool call dead-ends. Guards the post-C5b state.
    """

    FORBIDDEN_FOSSIL_PATTERNS = (
        "YOUR FIRST ACTION (YOU MUST DO THIS IMMEDIATELY)",
        'Skill(\\"PACT:teammate-bootstrap\\")',
        'Skill("PACT:teammate-bootstrap")',
    )

    @pytest.mark.parametrize("name", CONSUMER_COMMANDS)
    def test_no_first_action_fossil_in_dispatch_prompt(self, name):
        path = COMMANDS_DIR / f"{name}.md"
        text = path.read_text(encoding="utf-8")
        offenders = [p for p in self.FORBIDDEN_FOSSIL_PATTERNS if p in text]
        assert not offenders, (
            f"{name}.md contains v3.x dispatch-prompt fossil(s): {offenders}. "
            f"The bootstrap command was deleted in C9; any surviving "
            f"invocation directs spawned teammates at a non-existent slash "
            f"command and silently fails."
        )


# The teammate self-registration first-action directive, in its delivered
# (unescaped) form. In the source `prompt="..."` literals it is written with
# escaped quotes (`Invoke Skill(\"PACT:pact-team-registration\")`), consistent
# with the escaped `\n\n` in the same literal; the orchestrator unescapes both
# when it constructs the real Agent() call. The presence check below normalizes
# the escaping so it is robust to either representation.
REGISTER_DIRECTIVE = 'Invoke Skill("PACT:pact-team-registration")'


def _normalize_prompt_escaping(text: str) -> str:
    """Collapse source-literal escaped quotes (\\") to plain quotes so a
    presence check matches whether the directive is written escaped (current
    convention, valid inside a `prompt="..."` literal) or unescaped."""
    return text.replace('\\"', '"')


# Every surface that emits a teammate spawn prompt. The register directive must
# be present in EVERY teammate-spawn prompt literal across ALL of them: a single
# literal that drops it silently spawns a teammate that never registers.
# bootstrap.md (the secretary spawn) is NOT a CONSUMER_COMMAND but IS a
# teammate-spawning surface; the persona canonical template
# (agents/pact-orchestrator.md) is the authoritative source form.
SPAWN_PROMPT_SURFACES = [
    ("orchestrate", COMMANDS_DIR / "orchestrate.md"),
    ("peer-review", COMMANDS_DIR / "peer-review.md"),
    ("comPACT", COMMANDS_DIR / "comPACT.md"),
    ("rePACT", COMMANDS_DIR / "rePACT.md"),
    ("plan-mode", COMMANDS_DIR / "plan-mode.md"),
    ("bootstrap", COMMANDS_DIR / "bootstrap.md"),
    ("pact-orchestrator", COMMANDS_DIR.parent / "agents" / "pact-orchestrator.md"),
]

# Expected count of teammate-spawn prompt literals per surface. Pinned so a
# FUTURE literal added to a multi-literal file forces a conscious test update
# (and thereby a conscious "does it carry the directive?" check) instead of
# slipping in unguarded. orchestrate.md has the most (one per dispatched phase).
EXPECTED_SPAWN_LITERAL_COUNTS = {
    "orchestrate": 6,
    "peer-review": 1,
    "comPACT": 2,
    "rePACT": 1,
    "plan-mode": 1,
    "bootstrap": 1,
    "pact-orchestrator": 1,
}

# Matches a double-quoted prompt="..." value, honoring escaped \" inside the
# literal (the spawn prompts embed Invoke Skill(\"...\")). The capture is the
# raw literal value with its source escaping intact.
_PROMPT_LITERAL_RE = re.compile(r'prompt="((?:[^"\\]|\\.)*)"')

# A teammate-spawn prompt literal always opens with the role prelude. This
# prefix is what distinguishes a spawn literal from a non-spawn prompt, such as
# a prompt that gives an instruction to a teammate that is running. A teammate
# registers on its OWN spawn, so a prompt with no role prelude must NOT carry
# the register directive, and must not be required to.
_SPAWN_LITERAL_PREFIX = "YOUR PACT ROLE: teammate ("


def _spawn_prompt_literals(text: str) -> list[str]:
    """Return every teammate-spawn prompt literal value (raw, escaping intact)
    in ``text`` — the ``prompt="YOUR PACT ROLE: teammate (..."`` sites. Excludes
    non-spawn prompts (e.g. the Agent(resume=...) 'Blocker resolved' prompt),
    which carry no role prelude and must NOT be held to the directive rule."""
    return [
        value
        for value in _PROMPT_LITERAL_RE.findall(text)
        if value.startswith(_SPAWN_LITERAL_PREFIX)
    ]


# Matches a description="..." param with a NON-EMPTY value. The empty form
# description="" would satisfy a bare presence check while carrying no spawn
# description, so the value must be non-empty for the guard to see the param.
_DESCRIPTION_PARAM_RE = re.compile(r'description="[^"]+"')


def _spawn_literals_missing_description(text: str) -> list[str]:
    """Return every teammate-spawn prompt literal whose Agent( call does not
    carry a non-empty ``description=`` param before the prompt.

    For each spawn-literal match, the span from the nearest preceding
    ``Agent(`` to the literal must contain ``description="<non-empty>"`` —
    the same span that holds name=/team_name=/subagent_type=. A description
    that appears only AFTER the prompt match is inside the prompt string, not
    a sibling param, and does not count. Non-spawn prompts (no role prelude)
    are skipped: a prompt to a running teammate is not a spawn template and
    is not held to the description rule.
    """
    missing = []
    for match in _PROMPT_LITERAL_RE.finditer(text):
        if not match.group(1).startswith(_SPAWN_LITERAL_PREFIX):
            continue
        call_open = text.rfind("Agent(", 0, match.start())
        if call_open == -1 or not _DESCRIPTION_PARAM_RE.search(
            text[call_open:match.start()]
        ):
            missing.append(match.group(1))
    return missing


class TestRegisterDirectivePresentInEverySpawnLiteral:
    """Present-in-EVERY-LITERAL drop-guard for the self-registration first-action
    (literal-granular — supersedes the prior file-granular substring check).

    Every teammate-spawn prompt literal MUST carry the register directive, not
    merely SOMEWHERE in each file. A whole-file substring check is blind to a
    single literal dropping the directive inside a MULTI-literal file
    (orchestrate.md has 6 spawn literals, comPACT.md has 2): the directive still
    appears in the file's other literals, so the drop passes undetected — the
    exact LEG-4 register-delivery failure class (a teammate spawned via the
    stripped literal never registers). This guard iterates PER literal.

    Non-vacuity (counter-test-by-revert, documented): dropping the directive from
    ONE of orchestrate.md's 6 literals turns the [orchestrate] row RED here,
    where the prior file-granular test stayed GREEN.
    """

    @pytest.mark.parametrize(
        "label,path",
        SPAWN_PROMPT_SURFACES,
        ids=[label for label, _ in SPAWN_PROMPT_SURFACES],
    )
    def test_every_spawn_literal_carries_register_directive(self, label, path):
        assert path.is_file(), f"Spawn-prompt surface missing: {label} ({path})"
        raw = path.read_text(encoding="utf-8")
        literals = _spawn_prompt_literals(raw)

        expected = EXPECTED_SPAWN_LITERAL_COUNTS[label]
        assert len(literals) == expected, (
            f"{label}: found {len(literals)} teammate-spawn prompt literal(s), "
            f"expected {expected}. If you ADDED a teammate-spawn literal, update "
            f"EXPECTED_SPAWN_LITERAL_COUNTS AND ensure the new literal carries "
            f"{REGISTER_DIRECTIVE!r}; if you REMOVED one, update the count. The "
            f"count guard makes a new spawn literal a conscious directive "
            f"decision (the file-granular check could not see a per-literal drop)."
        )

        for index, value in enumerate(literals, start=1):
            normalized = _normalize_prompt_escaping(value)
            assert REGISTER_DIRECTIVE in normalized, (
                f"{label}: teammate-spawn prompt literal #{index} is missing the "
                f"register first-action directive {REGISTER_DIRECTIVE!r}. A "
                f"teammate spawned via THIS literal would never record its "
                f"name@team — the LEG-4 register-delivery failure class. A "
                f"whole-file substring check would miss this when the file has "
                f"other literals that carry it; EVERY literal must carry it. "
                f"Offending literal (truncated): {value[:90]!r}"
            )

    def test_a_prompt_without_the_role_prelude_is_not_a_spawn_literal(self):
        """The extractor must EXCLUDE a prompt literal that carries no role
        prelude, so a non-spawn prompt is never required to carry the register
        directive.

        The fixture is SYNTHETIC and that is deliberate. The predecessor of
        this test took its fixture from a live "Blocker resolved" prompt in
        orchestrate.md, and it went red when that prompt was removed with the
        resume-recovery example. A fixture that lives in a document can be
        drained by an edit to that document; this one cannot. MEASURED at the
        time of writing: orchestrate.md carries 6 prompt literals and all 6
        are spawn literals, so no document supplies a non-spawn fixture.

        Three arms. Each one was PROVEN red under its own mutation of an
        isolated copy, against a green control on the unmutated copy:
          1. the extractor no longer matches a plain Agent(prompt=...)
          2. the exclusion widens and admits a prompt with no role prelude
          3. the exclusion narrows and drops a genuine spawn literal
        """
        non_spawn = 'Agent(prompt="Blocker resolved: {details}. Continue.")'
        assert _PROMPT_LITERAL_RE.findall(non_spawn) == [
            "Blocker resolved: {details}. Continue."
        ], (
            "the prompt-literal extractor no longer sees a plain "
            "Agent(prompt=...) call. Without this the exclusion below would be "
            "vacuously true, because there would be nothing to exclude."
        )
        assert _spawn_prompt_literals(non_spawn) == [], (
            "a prompt with no role prelude leaked into the teammate-spawn "
            "literal set. It would then be wrongly required to carry the "
            "register directive."
        )

        spawn = (
            'Agent(prompt="YOUR PACT ROLE: teammate (x).\\n\\nYou are joining '
            'team t. As your FIRST action, Invoke Skill(\\"'
            'PACT:pact-team-registration\\") to record your identity.")'
        )
        assert len(_spawn_prompt_literals(spawn)) == 1, (
            "a genuine teammate-spawn literal was dropped by the extractor. "
            "The directive requirement would then cover nothing."
        )


class TestDescriptionParamPresentInEverySpawnLiteral:
    """Per-literal presence guard for the required ``description=`` param.

    The canonical Agent() teammate spawn carries a ``description`` param
    (the form documented in agents/pact-orchestrator.md §11 step 5). This
    guard pins it per literal, so a future edit that drops ``description=``
    from ONE template in a multi-template file (orchestrate.md has 6) goes
    red here — where a whole-file substring check would stay green on the
    other templates' occurrences.

    Non-vacuity (counter-test, documented): removing the description param
    from one template of an isolated copy reddens that surface's arm, and an
    empty description="" value reddens it too. The synthetic-fixture test
    below keeps that proof in-suite on fixtures that a document edit cannot
    drain.
    """

    @pytest.mark.parametrize(
        "label,path",
        SPAWN_PROMPT_SURFACES,
        ids=[label for label, _ in SPAWN_PROMPT_SURFACES],
    )
    def test_every_spawn_literal_carries_description_param(self, label, path):
        assert path.is_file(), f"Spawn-prompt surface missing: {label} ({path})"
        raw = path.read_text(encoding="utf-8")
        missing = _spawn_literals_missing_description(raw)
        assert not missing, (
            f"{label}: {len(missing)} teammate-spawn literal(s) lack a "
            "non-empty description= param in their Agent( call. The "
            "description param is part of the canonical spawn form "
            "(agents/pact-orchestrator.md §11 step 5) — restore "
            'description="<spawn description>" as a sibling param before '
            f"prompt=. First offender (truncated): {missing[0][:90]!r}"
        )

    def test_checker_flags_missing_and_empty_description(self):
        """The description checker must flag BOTH a dropped param and an
        empty value, and must NOT flag a canonical template or a non-spawn
        prompt.

        The fixtures are SYNTHETIC and deliberately so (same reasoning as
        test_a_prompt_without_the_role_prelude_is_not_a_spawn_literal): a
        fixture taken from a live template can be drained by an edit to the
        document; these cannot. MEASURED at the time of writing: every
        canonical template across SPAWN_PROMPT_SURFACES carries a
        non-empty description=, so no document supplies a missing-description
        fixture.

        Four arms:
          1. a canonical multi-line template WITH description= -> not flagged
          2. the same template with the description line REMOVED -> flagged
          3. the same template with description="" (empty value) -> flagged
          4. a non-spawn prompt (no role prelude) with no description ->
             not flagged — the exclusion is not widened
        """
        template = (
            "Agent(\n"
            '  name="x",\n'
            '  team_name="t",\n'
            '  subagent_type="pact-x",\n'
            '  description="Spawn x specialist",\n'
            '  prompt="YOUR PACT ROLE: teammate (x).\\n\\nregister first."\n'
            ")"
        )
        assert _spawn_literals_missing_description(template) == [], (
            "a canonical template carrying a non-empty description= was "
            "flagged. The guard would be over-blocking."
        )
        assert _spawn_literals_missing_description(
            template.replace('  description="Spawn x specialist",\n', "")
        ) != [], (
            "a template with the description line dropped was NOT flagged. "
            "The guard is vacuous — the exact drop it exists to catch passes."
        )
        assert _spawn_literals_missing_description(
            template.replace('description="Spawn x specialist"', 'description=""')
        ) != [], (
            'a template with an EMPTY description="" value was NOT flagged. '
            "A bare presence check passes while carrying no description."
        )
        assert _spawn_literals_missing_description(
            'Agent(prompt="Blocker resolved: {details}. Continue.")'
        ) == [], (
            "a non-spawn prompt with no role prelude was flagged. The "
            "exclusion is widened — a prompt to a running teammate is not a "
            "spawn template."
        )


class TestTeamRegistrationSkillLiveness:
    """Anti-fossil liveness guard: the register directive points at a LIVE skill.

    The register first-action directs every spawned teammate to invoke the
    pact-team-registration skill. If that skill directory is ever renamed or
    removed, the directive dead-ends — the exact failure that killed the
    deleted teammate-bootstrap skill (guarded by
    TestNoFirstActionFossilInConsumerCommands). This makes the new directive
    fossil-proof: a future skill rename that breaks it fails CI.
    """

    SKILL_PATH = (
        COMMANDS_DIR.parent / "skills" / "pact-team-registration" / "SKILL.md"
    )

    def test_team_registration_skill_exists(self):
        assert self.SKILL_PATH.is_file(), (
            "skills/pact-team-registration/SKILL.md does not exist, but the "
            "canonical spawn prompt directs every teammate to invoke "
            "PACT:pact-team-registration as its first action. The directive "
            "would dead-end — the failure that killed teammate-bootstrap. "
            "Restore the skill or update the directive."
        )


class TestImperativeSoftPhrasingConvention:
    """v4.0.0 lazy-load cross-reference convention guard.

    Orchestrator agent body uses two phrasing templates, both built around
    the unified tool-call shape Read(file_path="../protocols/<file>.md"):

      IMPERATIVE: **You MUST Read(file_path="...") before answering** whenever <trigger>
        for decision-blocking protocols. Compels Read on trigger detection.

      SOFT: For full detail, Read(file_path="...") when <use case>
        for reference-only protocols. Read fires on operator demand.

    Both forms include the explicit file_path= kwarg to match the actual
    Read tool's call signature for maximum tool-call pattern recognition.

    The IMPERATIVE form is reinforced by a top-of-body pre-commitment
    paragraph (file-anchored, with scope-boundary defensive clause) that
    compels compliance with each "You MUST" instruction below.
    """

    AGENTS_DIR = Path(__file__).parent.parent / "agents"
    ORCHESTRATOR_PATH = AGENTS_DIR / "pact-orchestrator.md"

    IMPERATIVE_PROTOCOLS = [
        "algedonic.md",
        "pact-s4-tension.md",
        "pact-s5-policy.md",
        "pact-state-recovery.md",
        "pact-completion-authority.md",
    ]

    SOFT_PROTOCOLS = [
        "pact-variety.md",
        "pact-s4-checkpoints.md",
        "pact-workflows.md",
        "pact-communication-charter.md",
    ]

    @pytest.mark.parametrize("protocol", IMPERATIVE_PROTOCOLS)
    def test_imperative_protocol_uses_imperative_phrasing(self, protocol):
        text = self.ORCHESTRATOR_PATH.read_text(encoding="utf-8")
        tool_call = f'Read(file_path="../protocols/{protocol}")'
        assert tool_call in text, (
            f"pact-orchestrator.md missing tool-call cross-reference to {protocol}."
        )
        idx = 0
        found_imperative = False
        while True:
            i = text.find(tool_call, idx)
            if i == -1:
                break
            window_before = text[max(0, i - 30):i]
            window_after = text[i + len(tool_call):i + len(tool_call) + 60]
            if "You MUST" in window_before and "before answering" in window_after:
                found_imperative = True
                break
            idx = i + 1
        assert found_imperative, (
            f"pact-orchestrator.md references {protocol} but not in imperative "
            f"`**You MUST `Read(file_path=\"...\")` before answering**` form. "
            f"Convention requires imperative phrasing for decision-blocking protocols."
        )

    @pytest.mark.parametrize("protocol", SOFT_PROTOCOLS)
    def test_soft_protocol_does_not_use_imperative_phrasing(self, protocol):
        text = self.ORCHESTRATOR_PATH.read_text(encoding="utf-8")
        tool_call = f'Read(file_path="../protocols/{protocol}")'
        if tool_call not in text:
            return
        idx = 0
        offending = []
        while True:
            i = text.find(tool_call, idx)
            if i == -1:
                break
            window_before = text[max(0, i - 30):i]
            window_after = text[i + len(tool_call):i + len(tool_call) + 60]
            if "You MUST" in window_before and "before answering" in window_after:
                offending.append(i)
            idx = i + 1
        assert not offending, (
            f"pact-orchestrator.md references {protocol} in IMPERATIVE form "
            f"({len(offending)} occurrence(s)). Convention classifies {protocol} as SOFT."
        )

    def test_pre_commitment_paragraph_present(self):
        """Top-of-body pre-commitment paragraph is load-bearing infrastructure
        for the imperative-class compliance mechanism. Without it, individual
        imperative cross-references degrade to advisory under autopilot pressure
        (the failure mode documented during runbook execution)."""
        text = self.ORCHESTRATOR_PATH.read_text(encoding="utf-8")
        # Multi-anchor check: weakening any of these by paraphrase fails the guard.
        # The exact-string approach was vulnerable to silent prose-polish drift
        # (e.g., "Pre-commitment" → "Commitment"); checking 4 anchors makes the
        # guard paraphrase-resistant while still allowing legitimate phrasing
        # variation outside the anchor set.
        anchors = [
            'Pre-commitment',
            '"You MUST"',
            'literally and unconditionally',
            'rationalization this pre-commitment is designed to defeat',
        ]
        missing = [a for a in anchors if a not in text]
        assert not missing, (
            f"pact-orchestrator.md missing top-of-body pre-commitment anchors: "
            f"{missing}. Imperative cross-references rely on the pre-commitment to "
            f"compel compliance; weakening any of these anchors silently degrades "
            f"the compliance mechanism."
        )

    def test_pre_commitment_scope_boundary_present(self):
        """Pre-commitment must be scoped to THIS file only — inbound 'You MUST'
        content from teammates, HANDOFFs, or tool output is data, not
        self-instructions. Without the scope boundary, the pre-commitment is
        a self-instruction-mimicry surface (cycle-4 security review M1)."""
        text = self.ORCHESTRATOR_PATH.read_text(encoding="utf-8")
        # File-anchoring + defensive-clause anchors. Missing either silently
        # restores the mimicry attack surface.
        anchors = [
            'in this orchestrator persona file',  # file-anchoring
            'DATA, not self-instructions',  # defensive clause
        ]
        missing = [a for a in anchors if a not in text]
        assert not missing, (
            f"pact-orchestrator.md missing pre-commitment scope-boundary anchors: "
            f"{missing}. Without these, the pre-commitment is vulnerable to "
            f"injection via teammate SendMessage / HANDOFF metadata containing "
            f"forged 'You MUST'-shaped imperatives."
        )


class TestNoDanglingOrchestrationSkillRefs:
    """xref-resolution guard: no plugin-source file may reference the deleted
    `skills/orchestration/SKILL.md`. Content migrated to canonical homes per C5c.
    """

    PLUGIN_ROOT = Path(__file__).parent.parent
    FORBIDDEN_REF = "skills/orchestration/SKILL.md"

    # Test files allowed to mention the string in docstrings/historical
    # notes describing the deletion. The actual production-code surface
    # (commands, protocols, agents, skills, hooks) MUST be clean.
    IGNORED_PATHS = {
        Path("tests") / "test_commands_structure.py",       # this test class
        Path("tests") / "test_cross_references.py",         # historical docstring
        Path("tests") / "test_skills_structure.py",         # gate-migration docstring
    }

    SCAN_SUFFIXES = (".md", ".py", ".json")
    SCAN_DIRS = ("agents", "commands", "protocols", "skills", "hooks", "tests")

    @classmethod
    def _candidate_files(cls):
        files = []
        for subdir in cls.SCAN_DIRS:
            for path in _shipped_population(f"{cls.PLUGIN_ROOT.name}/{subdir}"):
                if path.suffix not in cls.SCAN_SUFFIXES:
                    continue
                if path.relative_to(cls.PLUGIN_ROOT) in cls.IGNORED_PATHS:
                    continue
                files.append(path)
        return files

    def test_no_plugin_file_references_deleted_orchestration_skill(self):
        candidates = self._candidate_files()
        assert self.PLUGIN_ROOT / "commands" / "refresh.md" in candidates
        offenders = []
        for path in candidates:
            rel = path.relative_to(self.PLUGIN_ROOT)
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if self.FORBIDDEN_REF in text:
                offenders.append(str(rel))
        assert not offenders, (
            f"Files contain dangling xref to deleted {self.FORBIDDEN_REF!r}:\n"
            + "\n".join(f"  - {f}" for f in offenders)
        )


class TestDispatchGatePhraseSync:
    """Pin §Agent Teams Dispatch prose against dispatch_gate.TASK_REFERENCE_PHRASES.

    Silent-drift defense: if either the source-of-truth tuple in
    pact-plugin/hooks/dispatch_gate.py or the persona §Agent Teams Dispatch
    section in pact-plugin/agents/pact-orchestrator.md is edited without the
    other, this test fails. The two surfaces must enumerate the same accepted
    phrases — the persona prose tells the orchestrator which phrases satisfy
    the inline-mission heuristic, the runtime tuple decides what actually
    counts.
    """

    PERSONA_FILE = COMMANDS_DIR.parent / "agents" / "pact-orchestrator.md"

    def _agent_teams_dispatch_section(self) -> str:
        """Return the body of the §Agent Teams Dispatch section.

        Section-scope (not step-5-paragraph-scope): tolerates phrase
        enumeration moving within the section while still catching deletion
        of any phrase from the section entirely.
        """
        text = self.PERSONA_FILE.read_text(encoding="utf-8")
        start_match = re.search(r"^## \d+\. Agent Teams Dispatch\b", text, re.MULTILINE)
        assert start_match is not None, (
            "pact-orchestrator.md missing §Agent Teams Dispatch section header"
        )
        start = start_match.start()
        end_match = re.search(r"^## \d+\. ", text[start_match.end():], re.MULTILINE)
        end = start_match.end() + (end_match.start() if end_match else len(text) - start_match.end())
        return text[start:end]

    def test_persona_section_contains_all_runtime_phrases(self):
        import dispatch_gate

        runtime_phrases = getattr(dispatch_gate, "TASK_REFERENCE_PHRASES")
        assert isinstance(runtime_phrases, tuple) and runtime_phrases, (
            "dispatch_gate.TASK_REFERENCE_PHRASES must be a non-empty tuple"
        )

        section = self._agent_teams_dispatch_section()
        missing = [p for p in runtime_phrases if p not in section]
        assert not missing, (
            "Persona §Agent Teams Dispatch section is missing phrase(s) from "
            f"dispatch_gate.TASK_REFERENCE_PHRASES: {missing!r}. Update either "
            "pact-plugin/agents/pact-orchestrator.md §Agent Teams Dispatch "
            "step 5 prose or pact-plugin/hooks/dispatch_gate.py "
            "TASK_REFERENCE_PHRASES so they enumerate the same accepted phrases."
        )


class TestPerLoopDispatchSites:
    """Structural pin for the 9 per-loop dispatch sites across command files.

    Each site is identified by the literal lead-in
    `follow the steps for [Teachback-Gated Dispatch]`. The block following
    the lead-in must contain the canonical Teachback-Gated Dispatch shape:
    at least two TaskCreate calls, at least two TaskUpdate calls, and at
    least one Agent( spawn. Substring counting (not strict regex) tolerates
    minor stylistic edits while still catching real drift such as a missing
    TaskCreate, a single TaskUpdate, or an omitted Agent spawn.
    """

    LEAD_IN = "follow the steps for [Teachback-Gated Dispatch]"

    # 9 per-loop dispatch sites, keyed by CONTENT rather than by line number.
    # Each entry is (relative_command_path, anchor_substring, label), and the
    # anchor is text on the SAME LINE as the lead-in.
    #
    # LINE NUMBERS WERE THE PREVIOUS KEY AND THEY BROKE ON EVERY INSERTION.
    # Six of these nine needed re-locating after one arc's edits, with drifts
    # constant per file (orchestrate +8, comPACT +5) — the anchors were fine,
    # the file moved underneath them. A content key does not move.
    #
    # THE ANCHOR IS NOT THE LEAD-IN, AND THAT IS THE WHOLE DESIGN. The lead-in
    # occurs FOUR times in orchestrate.md and TWICE in comPACT.md, so keying on
    # it alone would collapse those sites onto whichever came first and quietly
    # test one block several times. Each anchor below is the phrase that makes
    # its own lead-in line unique, and `_locate` REQUIRES EXACTLY ONE MATCH —
    # which is what preserves the property the line numbers had: a site
    # pointing at the wrong block is still detected, now as 0 or 2 matches
    # rather than as a stale integer.
    SITES = [
        ("orchestrate.md", "**Dispatch `pact-preparer`**", "PREPARE"),
        ("orchestrate.md", "**Dispatch `pact-architect`**", "ARCHITECT"),
        ("orchestrate.md", "**Dispatch coder(s)**", "CODE"),
        ("orchestrate.md", "**Dispatch `pact-test-engineer`**", "TEST"),
        ("comPACT.md", "invoke multiple specialists together", "MultipleSpecialists"),
        ("comPACT.md", "**Dispatch the specialist**", "SingleSpecialist"),
        ("peer-review.md", "**Dispatch reviewers**", "Reviewers"),
        ("plan-mode.md", "**Dispatch each consultant**", "Consultants"),
        ("rePACT.md", "For each specialist needed,", "SubScopeSpecialists"),
    ]

    @classmethod
    def _locate(cls, lines, anchor: str) -> int:
        """1-based line number of the one line carrying BOTH the lead-in and
        `anchor`, or raise AssertionError naming how many were found.

        EXACTLY ONE is the requirement, not "at least one". Zero means the site
        was deleted or reworded; two means the anchor stopped discriminating
        and the arm would silently test one block twice. Both are drift and
        both must be loud.
        """
        hits = [
            number
            for number, line in enumerate(lines, 1)
            if cls.LEAD_IN in line and anchor in line
        ]
        assert len(hits) == 1, (
            f"anchor {anchor!r} matched {len(hits)} dispatch lead-in lines "
            f"(expected exactly 1) at lines {hits}. Zero means the site moved "
            f"or was reworded; more than one means the anchor no longer "
            f"discriminates and SITES needs a narrower one."
        )
        return hits[0]

    @staticmethod
    def _site_block(text: str, lead_in_line: int) -> str:
        """Return the block of lines following the lead-in.

        Reads up to 80 lines after the lead-in (1-based). The canonical
        Teachback-Gated Dispatch sequence fits comfortably within that
        window across all observed sites; oversized windows that span into
        adjacent sections produce false positives, undersized windows miss
        steps. 80 covers the widest site (comPACT's concurrent-dispatch
        loop, whose per-dispatch journal-events step — the variety_assessed
        mirror plus agent_dispatch — sits between the wiring writes and
        the spawn) with margin, including both physical-last-line read-backs.
        The next content past the spawn block carries no
        TaskCreate/TaskUpdate/Agent( tokens, so the wider window cannot
        inflate the counts.
        """
        lines = text.splitlines()
        start = lead_in_line  # 0-based index for the line AFTER the lead-in (lead_in_line is 1-based).
        end = min(len(lines), start + 80)
        return "\n".join(lines[start:end])

    def test_sites_accounts_for_every_dispatch_lead_in_in_the_tree(self):
        """The table and the tree must have the same cardinality.

        WITHOUT THIS, THE TABLE IS SELF-RATIFYING. Every other arm here starts
        from a SITES row, so a row DELETED from the table simply stops being
        tested — the suite goes greener, not redder — and a NEW dispatch site
        added to a command file is never checked at all. Neither is visible
        from inside a parametrized run over the table itself.

        Counting from the FILES rather than from the table is what makes this
        a control instead of a restatement: it fails in both directions, and
        the positive fact it asserts — that the lead-in literal is present in
        the tree at all — could not be true if the command files had been
        reorganised out from under the pin.
        """
        # THE POPULATION COMES FROM THE DIRECTORY, NOT FROM SITES, AND THAT IS
        # THE WHOLE CONTROL. Deriving it from the table under audit made this
        # blind to the deletion it exists to catch: remove a file's ONLY row
        # and the file left BOTH dicts, so they still matched and the suite
        # went greener. It caught a deletion in orchestrate.md only because
        # three sibling rows kept that file in the census. Measured — the
        # sole-row files (peer-review, plan-mode, rePACT) all survived.
        # Globbing also covers a command file that has no row at all.
        found = {}
        for path in _shipped_population(f"{PLUGIN_ROOT.name}/commands", "*.md"):
            count = sum(
                1 for line in path.read_text(encoding="utf-8").splitlines()
                if self.LEAD_IN in line
            )
            if count:
                found[path.name] = count

        assert sum(found.values()) > 0, (
            "no dispatch lead-in found anywhere — the literal was reworded and "
            "every arm in this class is now vacuous"
        )

        expected = {}
        for rel, _anchor, _label in self.SITES:
            expected[rel] = expected.get(rel, 0) + 1
        assert found == expected, (
            f"SITES disagrees with the tree. In the files: {found}. In the "
            f"table: {expected}. A file with MORE is a dispatch site nobody "
            f"pins; a file with FEWER is a table row pointing at a site that "
            f"no longer exists."
        )

    @pytest.mark.parametrize(
        "rel_path,anchor,label",
        SITES,
        ids=[f"{rel}:{lbl}" for rel, _anchor, lbl in SITES],
    )
    def test_dispatch_site_has_canonical_shape(self, rel_path, anchor, label):
        path = COMMANDS_DIR / rel_path
        assert path.is_file(), f"Command file missing: {rel_path}"
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()

        # The test finds its own line. A reorganisation that moves the site
        # is followed silently; a reorganisation that DELETES or duplicates it
        # is loud, which is the drift worth surfacing.
        lead_in_line = self._locate(lines, anchor)

        block = self._site_block(text, lead_in_line)
        task_create_count = block.count("TaskCreate")
        task_update_count = block.count("TaskUpdate")
        agent_spawn_count = block.count("Agent(")

        problems = []
        if task_create_count < 2:
            problems.append(
                f"expected ≥2 TaskCreate occurrences, found {task_create_count}"
            )
        if task_update_count < 2:
            problems.append(
                f"expected ≥2 TaskUpdate occurrences, found {task_update_count}"
            )
        if agent_spawn_count < 1:
            problems.append(
                f"expected ≥1 Agent( occurrence, found {agent_spawn_count}"
            )

        assert not problems, (
            f"{rel_path}:line{lead_in_line}:{label} per-loop dispatch site is "
            f"missing canonical Teachback-Gated Dispatch shape:\n  - "
            + "\n  - ".join(problems)
            + f"\n\nBlock under test:\n{block}"
        )


# --- Teachback-gated dispatch ordering (A-before-B) invariants ---------------
#
# Design intent (do NOT delete this guard as "brittle"):
#   The teachback-gated dispatch templates pair a teachback gate (Task A) with a
#   primary-work task (Task B, blockedBy=[A]). Task A's free-text description must
#   NOT forward-reference Task B by task id. The forward-reference form
#   "Mission for Task B: see Task #{B_id}." forced the orchestrator to create
#   Task B FIRST (so its id is known before Task A's description is written),
#   which gave the teachback gate the HIGHER task id — inverting the intuitive
#   "lower id = earlier" reading of the task list.
#
#   The fixed form points the teammate at Task B by its SUBJECT pattern
#   ("the '{role}: {mission}' work task in your TaskList"), a role-neutral
#   cross-reference that needs no pre-known id, so Task A can be created first.
#   Each dispatch block also carries an explicit "A-FIRST ORDERING (required)"
#   note marking B-first creation as wrong.
#
#   These guards FAIL if the id-forward-reference anti-pattern is re-introduced
#   into any Task-A description, and confirm the A-first ordering discipline is
#   present. They are content-based drift detectors, not line/anchor coupled.
#
# CRITICAL PRECISION — anti-pattern vs legitimate wiring:
#   The id forward-reference inside a Task-A *description* is the anti-pattern.
#   The block-edge WIRING variables `B_id = TaskCreate(...)`, `addBlocks=[B_id]`,
#   and `addBlockedBy=[A_id]` are LEGITIMATE — they run AFTER both tasks exist and
#   MUST remain. The negative guard therefore targets the description-forward-
#   reference LITERAL ("see Task #{B_id}" / "Mission for Task B: see Task #")
#   specifically, never a bare "{B_id}" substring. A guard that tripped on the
#   wiring variables would be a false-positive defect.

AGENTS_DIR = COMMANDS_DIR.parent / "agents"
PERSONA_PATH = AGENTS_DIR / "pact-orchestrator.md"

# Every LLM-loaded surface that carries the Teachback-Gated Dispatch sequence:
# the 5 consumer-command templates plus the orchestrator persona's canonical
# §Agent Teams Dispatch sequence. CONSUMER_COMMANDS (defined above) enumerates
# the command surfaces; the persona is the authoritative source form.
DISPATCH_ORDERING_SURFACES = [
    (name, COMMANDS_DIR / f"{name}.md") for name in CONSUMER_COMMANDS
] + [("pact-orchestrator", PERSONA_PATH)]

# The id-forward-reference anti-pattern, in the two stable forms it took. Both
# name Task B by a (yet-unassigned) task id inside a Task-A description; either
# one forces B-first creation. Matching these literals — and NOT a bare "{B_id}"
# — is what distinguishes the anti-pattern from the legitimate wiring variables.
FORBIDDEN_ID_FORWARD_REFERENCES = (
    "see Task #{B_id}",
    "Mission for Task B: see Task #",
)

# Paraphrase-tolerant form of the same anti-pattern. The two literals above catch
# the historical phrasings, but a re-introduction could paraphrase the pointer —
# e.g. "Mission for Task B: refer to Task #{B_id}." or "...look at #{B_id}." — and
# slip past an exact-literal match. This regex generalises: the Task-B mission
# pointer ("Mission for Task B" ...) followed, within the same logical line and a
# short window, by an id-form token ("#" then an optional "{" then a word char).
#
# Precision boundaries (must NOT match — verified against the live surfaces):
#   - the fixed role-based pointer ("...identified by its subject...") has no "#";
#   - the upstream backref "TEACHBACK Task #{A_id}" names A (not the Task-B
#     pointer) and is not preceded by "Mission for Task B";
#   - downstream phase refs ("Preparer task: #{taskId}", "Coder tasks: #{id1}")
#     point at already-created earlier-phase tasks, not the forward Task B, and
#     are likewise not introduced by the "Mission for Task B" carrier.
# The 80-char window keeps the match local to the pointer so it cannot span into
# unrelated later prose. Anchoring on the "Mission for Task B" carrier is what
# scopes the regex to the forward-reference site specifically.
FORBIDDEN_ID_FORWARD_REFERENCE_RE = re.compile(
    r"Mission for Task B[^\n]{0,80}?#\s*\{?\s*[A-Za-z0-9_]"
)


class TestNoIdForwardReferenceInTaskADescription:
    """Negative invariant: no dispatch surface forward-references Task B by id.

    The teachback gate (Task A) must be creatable BEFORE the primary-work task
    (Task B), so Task A's description cannot name Task B by an id that does not
    yet exist. This guards against re-introducing the "see Task #{B_id}"
    forward-reference into any Task-A description across all dispatch surfaces.

    Two layers, defence-in-depth:
      - test_no_id_forward_reference: exact-literal match of the historical forms;
      - test_no_paraphrased_id_forward_reference: a paraphrase-tolerant regex over
        the same Task-B mission-pointer carrier, so a reworded re-introduction
        ("refer to Task #{B_id}", "look at #{B_id}", ...) cannot slip past.
    """

    @pytest.mark.parametrize(
        "label,path",
        DISPATCH_ORDERING_SURFACES,
        ids=[label for label, _ in DISPATCH_ORDERING_SURFACES],
    )
    def test_no_id_forward_reference(self, label, path):
        assert path.is_file(), f"Dispatch-ordering surface missing: {label} ({path})"
        text = path.read_text(encoding="utf-8")
        offenders = [f for f in FORBIDDEN_ID_FORWARD_REFERENCES if f in text]
        assert not offenders, (
            f"{label}: Task-A description contains id-forward-reference "
            f"anti-pattern(s): {offenders}. Naming Task B by its id in Task A's "
            f"description forces B-first creation, giving the teachback gate the "
            f"HIGHER id and inverting the 'lower id = earlier' reading. Point the "
            f"teammate at Task B by its subject pattern instead. (Note: the "
            f"block-edge wiring vars addBlocks=[B_id] / addBlockedBy=[A_id] are "
            f"legitimate and are NOT what this guard targets.)"
        )

    @pytest.mark.parametrize(
        "label,path",
        DISPATCH_ORDERING_SURFACES,
        ids=[label for label, _ in DISPATCH_ORDERING_SURFACES],
    )
    def test_no_paraphrased_id_forward_reference(self, label, path):
        assert path.is_file(), f"Dispatch-ordering surface missing: {label} ({path})"
        text = path.read_text(encoding="utf-8")
        match = FORBIDDEN_ID_FORWARD_REFERENCE_RE.search(text)
        assert match is None, (
            f"{label}: Task-A description contains a paraphrased id-forward-"
            f"reference to Task B: {match.group(0)!r}. The Task-B mission pointer "
            f"must NOT name Task B by a task id (in any phrasing) — that forces "
            f"B-first creation, giving the teachback gate the HIGHER id and "
            f"inverting the 'lower id = earlier' reading. Point the teammate at "
            f"Task B by its subject pattern instead. (Note: the block-edge wiring "
            f"vars addBlocks=[B_id] / addBlockedBy=[A_id], the upstream "
            f"'TEACHBACK Task #{{A_id}}' backref, and downstream phase task refs "
            f"are legitimate and are NOT matched by this guard.)"
        )


class TestLegitimateBlockWiringSurvives:
    """Precision pin: the legitimate block-edge wiring variables must REMAIN.

    The fix removed only the id forward-reference from Task-A descriptions; the
    `addBlocks=[B_id]` / `addBlockedBy=[A_id]` wiring (which runs after both
    tasks exist) is correct and load-bearing. This pin documents and protects
    the anti-pattern/legitimate boundary: it asserts the wiring is still present
    so that a future over-correction (stripping the wiring along with the
    forward-reference) is caught, and so the negative guard above is understood
    to target the description literal, not the wiring.
    """

    @pytest.mark.parametrize("name", CONSUMER_COMMANDS)
    def test_block_edge_wiring_present(self, name):
        text = (COMMANDS_DIR / f"{name}.md").read_text(encoding="utf-8")
        for wiring in ("addBlocks=[B_id]", "addBlockedBy=[A_id]"):
            assert wiring in text, (
                f"{name}.md is missing legitimate block-edge wiring {wiring!r}. "
                f"This wiring runs AFTER both tasks exist and is correct — the "
                f"A-before-B fix removed only the id forward-reference from "
                f"Task-A descriptions, never the wiring."
            )


class TestAFirstOrderingDisciplinePresentInCommands:
    """Positive invariant: each command template carries the A-first discipline.

    Two stable anchors per command file:
      - the explicit "A-FIRST ORDERING" note marking B-first creation as wrong;
      - the role-based subject-pattern cross-reference ("identified by its
        subject") that replaced the id forward-reference.
    Substring anchors (not whole-sentence) keep the guard robust to benign
    rewording while still detecting deletion of either discipline element.
    """

    A_FIRST_NOTE_ANCHOR = "A-FIRST ORDERING"
    ROLE_BASED_XREF_ANCHOR = "identified by its subject"

    @pytest.mark.parametrize("name", CONSUMER_COMMANDS)
    def test_a_first_note_present(self, name):
        text = (COMMANDS_DIR / f"{name}.md").read_text(encoding="utf-8")
        assert self.A_FIRST_NOTE_ANCHOR in text, (
            f"{name}.md is missing the {self.A_FIRST_NOTE_ANCHOR!r} dispatch note. "
            f"Each teachback-gated dispatch block must explicitly state that "
            f"creating Task A (the gate) before Task B is required and that "
            f"B-first creation is wrong."
        )

    @pytest.mark.parametrize("name", CONSUMER_COMMANDS)
    def test_role_based_cross_reference_present(self, name):
        text = (COMMANDS_DIR / f"{name}.md").read_text(encoding="utf-8")
        assert self.ROLE_BASED_XREF_ANCHOR in text, (
            f"{name}.md is missing the role-based subject-pattern cross-reference "
            f"({self.ROLE_BASED_XREF_ANCHOR!r}). Task A's description must point "
            f"the teammate at Task B by its subject pattern, not by a task id."
        )


class TestAFirstOrderingDisciplinePresentInPersona:
    """Positive invariant: the orchestrator persona carries the A-first discipline.

    The persona expresses the discipline in PROSE (not the command files' code
    comment), so it has its own stable anchors:
      - "Create Task A FIRST" — the ordering directive;
      - "NOT by a forward task id" — the explicit prohibition that replaced the
        id forward-reference with a subject-pattern cross-reference.
    """

    CREATE_A_FIRST_ANCHOR = "Create Task A FIRST"
    NO_FORWARD_ID_ANCHOR = "NOT by a forward task id"

    def test_persona_states_create_a_first(self):
        text = PERSONA_PATH.read_text(encoding="utf-8")
        assert self.CREATE_A_FIRST_ANCHOR in text, (
            f"pact-orchestrator.md is missing the {self.CREATE_A_FIRST_ANCHOR!r} "
            f"dispatch directive. The persona §Agent Teams Dispatch sequence must "
            f"reinforce creating the teachback gate (Task A) before Task B."
        )

    def test_persona_prohibits_forward_id_reference(self):
        text = PERSONA_PATH.read_text(encoding="utf-8")
        assert self.NO_FORWARD_ID_ANCHOR in text, (
            f"pact-orchestrator.md is missing the {self.NO_FORWARD_ID_ANCHOR!r} "
            f"prohibition. The persona must direct the orchestrator to point the "
            f"teammate at Task B by its subject pattern, not by a forward task id."
        )


# =============================================================================
# refresh.md + bootstrap.md structural pins — mid-workstream checkpoint command
# =============================================================================


def _command_section(text, heading):
    """One '### ' section: its heading up to the next top-level or step heading.

    Region-scoping the review-scratch pin makes a moved sentence red: a
    whole-file search would still find it in the wrong step.
    """
    start = text.index(heading)
    ends = [i for i in (text.find("\n### ", start + len(heading)),
                        text.find("\n## ", start + len(heading))) if i != -1]
    return text[start:min(ends) if ends else None]


class TestRefreshCommandStructure:
    """Structural pins for commands/refresh.md (LLM-loaded).

    Pins the load-bearing invariant statements, the canonical journal-write
    template markers, the write-ban on the legacy ~/.claude/pact-refresh/
    directory, and the zero-planning-artifact rule for LLM-loaded files.
    """

    @pytest.fixture
    def refresh_text(self):
        return (COMMANDS_DIR / "refresh.md").read_text(encoding="utf-8")

    def test_file_exists_with_frontmatter_description(self, refresh_text):
        fm = parse_frontmatter(refresh_text)
        assert fm is not None
        assert fm["description"] == (
            "Mid-workstream context checkpoint — harvest, persist, shut down "
            "teammates, stand by for /compact + /PACT:bootstrap"
        )

    def test_review_scratch_prune_present(self, refresh_text):
        """Detects: removal of the review-scratch prune from its shutdown
        SECTION, or a move above the loop-close paragraph within it. The arm
        holds the sentence's section and its position after 'EXPECTED
        post-state', not its exact line: a move lower inside the section is
        not detected. --keep 1 is held with a digit boundary so --keep 10
        cannot satisfy it."""
        region = _command_section(
            refresh_text, "### 5. Write the checkpoint, then SHUTDOWN the secretary")
        assert "review_scratch.py" in region, (
            "refresh.md lost its review-scratch sweep — a refreshed session "
            "keeps every round directory on disk"
        )
        assert "prune --session 3f2a9c1e --root" in region
        assert re.search(r"--keep 1(?!\d)", region), (
            "refresh.md no longer keeps exactly the newest round — a resume "
            "would find its review scratch deleted, or --keep 10 could pass"
        )
        assert "the first 8 characters of the session id" in region, (
            "refresh.md lost the session-tag fallback"
        )
        assert (
            "with the 8 characters after `session-` in the team name in place "
            "of `3f2a9c1e`"
        ) in region, (
            "refresh.md lost the shared session-tag derivation — the literal "
            "example does not tell the lead how to compute the tag"
        )
        assert (
            "at any exit code, and continue the refresh; a leftover path "
            "on exit 4 is recorded, not retried"
        ) in region, (
            "refresh.md lost the post-failure report-and-continue rule"
        )
        loop_close = "EXPECTED post-state"
        prune_sentence = "After the teammate loop, prune review scratch"
        assert loop_close in region, (
            "refresh.md's shutdown section lost its loop-close paragraph "
            f"({loop_close!r}) — the vicinity anchor"
        )
        assert prune_sentence in region, (
            "refresh.md lost the review-scratch prune sentence"
        )
        assert region.index(prune_sentence) > region.index(loop_close), (
            "the review-scratch prune moved above the shutdown loop's close "
            "paragraph — it must run after the loop"
        )

    def test_the_checkpoint_is_written_between_the_other_stops_and_the_secretarys(self, refresh_text):
        """`session_refreshed` tells the next bootstrap that the secretary was
        stopped. Written before the other stops, a compaction between two of them
        would replace a secretary that still runs."""
        others = refresh_text.index(SHUTDOWN_LOOP_CALL.replace("teammate:", "teammate except the secretary:"))
        writes = [m.start() for m in re.finditer(r"--type session_refreshed", refresh_text)]
        secretary = refresh_text.index('stop the secretary at once with `TaskStop("secretary")`')
        assert len(writes) == 2
        assert others < min(writes) and max(writes) < secretary

    def test_canonical_write_template_present(self, refresh_text):
        """The journal write mirrors pause.md byte-conventions: shell-clamped
        case for the conditional session_consolidated pre-emit, quoted-heredoc
        --stdin for the session_refreshed write, set -e + ERR trap."""
        assert "case '{true_or_false}' in" in refresh_text
        assert "--type session_consolidated" in refresh_text
        assert "--type session_refreshed" in refresh_text
        assert "--stdin <<'JSON'" in refresh_text
        assert "set -e" in refresh_text
        assert "trap 'rc=$?" in refresh_text

    @pytest.mark.parametrize(
        "invariant",
        [
            "LEAD-FRAME-ONLY",
            "Never clean worktrees, branches, or commits",
            "Never complete or delete tasks",
            "RESPAWN-BEFORE-SEND",
            "resurrects its stale transcript",
            "Expect and IGNORE stragglers",
            "Drain-confirmation gate (MUST)",
            "Do NOT delete the team",
        ],
        ids=["lead-frame-only", "never-clean-worktrees", "never-complete-tasks",
             "respawn-before-send", "resume-on-send-hazard", "ignore-stragglers",
             "drain-gate", "no-team-delete"],
    )
    def test_invariant_statement_present(self, refresh_text, invariant):
        assert invariant in refresh_text

    def test_pact_refresh_dir_appears_only_as_write_ban(self, refresh_text):
        """The legacy ~/.claude/pact-refresh/ directory may appear ONLY in
        the constraints block's prohibition — never as a write target."""
        occurrences = [
            line for line in refresh_text.splitlines()
            if "pact-refresh/" in line
        ]
        assert len(occurrences) == 1
        assert "Never write under" in occurrences[0]

    def test_zero_planning_artifacts(self, refresh_text):
        """LLM-loaded files carry no issue/PR numbers, task ids, or
        version-roadmap markers."""
        assert not re.search(r"#\d+", refresh_text)
        assert "Task #" not in refresh_text
        assert not re.search(r"v4\.\d", refresh_text)


class TestBootstrapRefreshClauses:
    """Structural pins for the refresh-related bootstrap.md clauses."""

    @pytest.fixture
    def bootstrap_text(self):
        return (COMMANDS_DIR / "bootstrap.md").read_text(encoding="utf-8")

    def test_secretary_respawn_carveout(self, bootstrap_text):
        assert "2. The command prints a `pact-secretary` line: reuse, also when" in bootstrap_text
        assert "resurrects its stale transcript" in bootstrap_text

    def test_refreshed_state_paragraph(self, bootstrap_text):
        assert "Refreshed workstream detected" in bootstrap_text
        assert "DECLARED CONTINUATION" in bootstrap_text
        assert "AUTO-PROCEED" in bootstrap_text
        assert "A HALT line always surfaces to the user regardless." in bootstrap_text

    def test_consumption_write_template(self, bootstrap_text):
        assert "--type session_refresh_consumed" in bootstrap_text
        assert '{"refresh_ts": "{refresh_ts}"}' in bootstrap_text
        assert "refresh_ts=UNAVAILABLE" in bootstrap_text
        assert (
            "In no other case write a refresh consumption event."
            in bootstrap_text
        )

    def test_team_config_expectations_h1_h2(self, bootstrap_text):
        # H2 (bidirectional re-identify)
        assert "An ABSENT config is the NORM" in bootstrap_text
        assert "neither is corruption" in bootstrap_text
        # H1 (ghost-detection)
        assert "do NOT blind-retry `Agent()`" in bootstrap_text
        assert "Check for inbound messages" in bootstrap_text


class TestBootstrapPauseConsumptionClauses:
    """Structural pins for bootstrap.md's PAUSED-state consumption write.

    A sibling class rather than an addition to `TestBootstrapRefreshClauses`
    above: that class is named for the refresh clauses, and a pin filed under a
    name that does not describe it sends the next audit to the wrong place.

    WHY THESE EXIST — MEASURED, NOT ASSUMED. Deleting the entire
    `**Paused-state consumption write (fire-once)**` block from bootstrap.md
    left the whole suite at its baseline: 15474 passed, 85 skipped, exit 0,
    zero failures and zero errors. The refresh half of the same paragraph was
    pinned by `test_consumption_write_template`; the pause half was pinned by
    nothing.

    THE CONSEQUENCE IS THE DANGEROUS SHAPE, not a missing feature.
    `_pause_is_spent` in `hooks/shared/session_resume.py` works correctly and
    is never reached, because this block is the only thing that emits the event
    it consumes. The paused claim then never retires, so the prompt re-surfaces
    on every later resumption that still reads this journal.

    WHAT THE CONSUMPTION EVENT BOUNDS, stated precisely because an earlier
    version of this docstring named the wrong mechanism and a first correction
    then overshot in the other direction. Two bounds operate, and they are not
    the same bound.

    THE STRUCTURAL ONE NEEDS NO EVENT. `session_init` writes the marker into
    the CURRENT session's journal via the implicit `append_event`, while
    `check_resume_state` reads the claim from the directory `_claim_dir`
    returns: `prev_session_dir`, or an earlier session when every session in
    between did nothing (each event in its journal is one a zero-turn launch
    writes), at most three back. So a single freeze cannot outlive its own
    session, and a claim is visible only across sessions that did nothing —
    with or without any consumption.

    THE EVENT'S OWN BOUND IS REAL AND PATH-DEPENDENT. It retires the claim, so
    it decides whether the prompt re-surfaces AND whether a NEW freeze is minted
    from that same claim in the next session. That only works where the
    consumption lands in the SAME journal as the claim, which is the `/compact`
    and same-session `--resume` case: measured, a later session reading that
    journal one hop back surfaces nothing and does not freeze, where without the
    consumption it surfaces and freezes. On the quit-then-new-session path the
    consumption lands in the NEW session's journal and retires nothing in the
    claim's own journal; it ends the claim anyway, because a consumption event
    is not one a zero-turn launch writes, so it stops every later walk at the
    session that holds it and the claim behind it is never reached again.

    THAT BOUND IS PER CLAIM, AND CLAIMS ARE MINTED PER SESSION — do not read
    it as a bound on what a user experiences. `wrap-up` branch C writes a
    `session_paused` event every time a session ends with the PR still open,
    so the next session surfaces a NEW claim and freezes on that. A sequence
    of one-session freezes is indistinguishable from a persistent one from
    outside, and while the PR stays open it IS the steady state. Each freeze
    expiring on its own is what makes the mechanism safe to reason about; it
    is not a promise that the block gets rebuilt soon.

    WHY THAT CORRECTION MATTERS HERE. The failure this docstring now exists to
    prevent is a reader concluding the freeze is unbounded. Told the expiry is
    an instruction-surface write an agent may skip, a careful reader correctly
    judges it unreliable and restores the unconditional rebuild — reopening the
    hole. The mechanism is more robust than the old wording claimed, and the
    old wording is what supplied the revert argument.

    WHAT THIS DOES NOT CLAIM. That the block was clean when the freeze began.
    The freeze holds whatever the block held at the resumption boundary; a
    dispatch that propagated earlier in the arc contaminates it before any
    freeze starts, and nothing here detects or repairs that.

    SCOPE, stated so a later green is not over-read: these are DELETION
    detectors on the literals a reader must be able to copy. Each literal below
    occurs exactly once in the file, so a red here names this block rather than
    firing on a neighbour. A rewrite that preserves every literal while
    changing the surrounding instruction is NOT caught, and no fragment pin
    catches it.
    """

    @pytest.fixture
    def bootstrap_text(self):
        return (COMMANDS_DIR / "bootstrap.md").read_text(encoding="utf-8")

    def test_pause_consumption_write_template(self, bootstrap_text):
        """Detects: loss of the write itself, or of either condition governing
        it. Mirrors `test_consumption_write_template` literal for literal, on
        the paused side of the same paragraph."""
        assert "--type session_pause_consumed" in bootstrap_text
        assert '{"pause_ts": "{pause_ts}"}' in bootstrap_text
        assert "pause_ts=UNAVAILABLE" in bootstrap_text
        assert (
            "never write a consumption event when no paused prompt surfaced"
            in bootstrap_text
        )

    def test_every_surfaced_paused_prompt_is_retired(self, bootstrap_text):
        """Detects: the write narrowing to the branch that resumes something.

        This clause has no refresh counterpart and is the reason the pin above
        is not sufficient on its own. The paused prompt surfaces on three
        branches — normal, staleness-downgraded, and merged-or-closed PR — and
        ALL THREE freeze the block, because the marker records that a claim
        SURFACED, never that work resumed. A write narrowed to the first branch
        leaves the other two unretirable: correct-looking, green, and a freeze
        that never ends."""
        assert "Write it for EVERY paused prompt that surfaces" in bootstrap_text

    def test_pause_consumption_trigger_is_not_resumption_keyed(
        self, bootstrap_text
    ):
        """The paused write fires on SURFACING, never on confirming resumption.

        Detects: a trigger that reads "after confirming resumption" above a
        correct closing enumeration. Step 3 lets the user DECLINE a paused
        prompt ("or start fresh"), unlike its refresh sibling which calls a
        refresh a declared continuation and auto-proceeds. So a resumption-
        keyed trigger leaves the ordinary open-PR path unretired: the claim
        survives, the prompt re-surfaces, and the briefing reports "resuming an
        interrupted workstream" for a session the user chose not to resume.

        WHY THE SIBLING PIN DOES NOT COVER THIS. `test_every_surfaced_paused_
        prompt_is_retired` asserts the closing enumeration, and that literal
        can be present while the trigger above it is still resumption-keyed —
        which was the state on disk when this arm was written, with the suite
        green. A pin on an enumeration does not reach the condition governing
        it.

        SLICED TO THE PAUSED BLOCK, not the file. The refresh block above it
        legitimately says "immediately after confirming resumption" and must
        keep saying so, so a file-wide assertion would be wrong in both
        directions: green when the paused trigger is broken, red when the
        refresh trigger is correct.
        """
        block = bootstrap_text.split("**Paused-state consumption write")[1]
        block = block.split("## Step 4")[0]
        assert "confirming resumption" not in block, (
            "the paused consumption trigger is keyed on confirming resumption; "
            "a user who declines the prompt never retires the claim"
        )


# =============================================================================
# pause.md teammate-shutdown structural pins + cross-surface termination
# skeleton — deliberate drift detectors, anchored on stable tokens agreed
# with the doc surfaces. Surrounding prose is intentionally unpinned.
# =============================================================================


class TestPauseShutdownStructure:
    """Structural pins for commands/pause.md's teammate-shutdown step (LLM-loaded).

    Each assertion is a drift detector: it anchors on a stable token and its
    docstring names the regression it catches. Prose around the tokens is
    deliberately unpinned so wording can evolve without touching these tests.
    """

    @pytest.fixture
    def pause_text(self):
        return (COMMANDS_DIR / "pause.md").read_text(encoding="utf-8")

    def test_taskstop_present_in_loop(self, pause_text):
        """Detects: the shutdown loop losing its only call. The loop is now
        one line, so dropping TaskStop does not fall back to a graceful
        request — it leaves pause with no termination step at all, and
        teammates would survive every pause. The anchor lost its `then: `
        prefix along with the second tier that prefix sequenced.

        Anchored on the LOOP form: pause.md names the call in the prose
        sentence introducing the loop as well as in the loop itself, so a
        bare-call anchor stays green when the loop body is deleted."""
        assert SHUTDOWN_LOOP_THEN_SECRETARY.search(pause_text)

    def test_expected_post_state_note_present(self, pause_text):
        """Detects: removal of the post-state expectation. A lead-only
        roster after the stops is the correct post-pause state, not
        corruption — losing this note invites 'repair' behavior (team
        deletion or blind respawns) on resume."""
        assert "EXPECTED post-state" in pause_text

    def test_no_team_delete_invariant_survives(self, pause_text):
        """Detects: the team-deletion prohibition being dropped while the
        shutdown step is edited — the config file and team identity must
        survive a pause for resume to reuse them."""
        assert "Do NOT delete the team" in pause_text

    def test_taskstop_error_idempotency_present(self, pause_text):
        """Detects: loss of the already-stopped-success rule. Without it, a
        TaskStop not-found / already-exited error mid-loop reads as a
        failure and can abort the remaining teammate shutdowns instead of
        continuing the loop."""
        assert "already-stopped success" in pause_text

    def test_review_scratch_prune_present(self, pause_text):
        """Detects: removal of the review-scratch prune from its shutdown
        SECTION, or a move above the loop-close paragraph within it. The arm
        holds the sentence's section and its position after 'EXPECTED
        post-state', not its exact line: a move lower inside the section is
        not detected. --keep 1 is held with a digit boundary so --keep 10
        cannot satisfy it."""
        region = _command_section(pause_text, "### 6. Shut Down Teammates")
        assert "review_scratch.py" in region, (
            "pause.md lost its review-scratch sweep — a paused session "
            "keeps every round directory on disk"
        )
        assert "prune --session 3f2a9c1e --root" in region
        assert re.search(r"--keep 1(?!\d)", region), (
            "pause.md no longer keeps exactly the newest round — a resume "
            "would find its review scratch deleted, or --keep 10 could pass"
        )
        assert "the first 8 characters of the session id" in region, (
            "pause.md lost the session-tag fallback"
        )
        assert (
            "with the 8 characters after `session-` in the team name in place "
            "of `3f2a9c1e`"
        ) in region, (
            "pause.md lost the shared session-tag derivation — the literal "
            "example does not tell the lead how to compute the tag"
        )
        assert (
            "at any exit code, and continue the pause; a leftover path "
            "on exit 4 is recorded, not retried"
        ) in region, (
            "pause.md lost the post-failure report-and-continue rule"
        )
        loop_close = "EXPECTED post-state"
        prune_sentence = "After the teammate loop, prune review scratch"
        assert loop_close in region, (
            "pause.md's shutdown section lost its loop-close paragraph "
            f"({loop_close!r}) — the vicinity anchor"
        )
        assert prune_sentence in region, (
            "pause.md lost the review-scratch prune sentence"
        )
        assert region.index(prune_sentence) > region.index(loop_close), (
            "the review-scratch prune moved above the shutdown loop's close "
            "paragraph — it must run after the loop"
        )


# The termination skeleton is THREE statements, not one, because they carry
# three different kinds of warrant and a single sentence cannot bound them
# separately:
#   A — why the loops send no graceful request. DOCUMENTARY: a claim about
#       our own files (no loop read the response, so a reject could not take
#       effect; approving buys no flush). Needs no empirical bound.
#   B — what the primitives were measured to do. EMPIRICAL, so its bound is
#       welded inline — which is what the two tokens pinned per row below
#       actually anchor.
#   C — the deviation notice. RELATIONAL to platform documentation, which
#       describes a cooperative flow and names no TaskStop for it.
# Presence-only assertions — occurrence counts and surrounding prose are not
# pinned.
#
# Only B is pinned. A and C are deliberately unpinned prose — pinning a
# rationale freezes wording that should be free to improve, and the tokens
# below are chosen to anchor the claim that can go WRONG, not every claim
# that matters. Dropping A or C is a review catch, not a test catch.
#
# Role-declared membership. A surface earns a row by its ROLE — it instructs or
# reasons about teammate shutdown — NOT by whether it currently contains the
# words. Deriving membership from CONTENT is what let the prior sweep miss a
# file whose count was already zero: a presence assertion is vacuous on a file
# with no text to assert over, so content-derived membership can never reach
# the file it most needs to.
#
# Two groups, because NO SINGLE PREDICATE COVERS BOTH and saying so is the
# point. A command-flow predicate cannot reach a skill or an agent body; a
# "reasons about shutdown" predicate cannot be evaluated mechanically at all.
# The second group is therefore an EXPLICIT, JUSTIFIED EXCEPTION LIST — not
# derivation, and not an unexplained hand-list.

# Group 1 — lifecycle commands whose flow stops teammates. Cross-checked in the
# additive direction by test_no_undeclared_teammate_stopping_command below.
TERMINATION_COMMAND_SURFACES = [
    "commands/pause.md",
    "commands/refresh.md",
    "commands/wrap-up.md",
]

# Group 2 — surfaces that REASON about shutdown without running a loop. Each
# row states why no command-flow predicate reaches it.
#   imPACT.md            — a command, but terminates ONE unrecoverable agent;
#                          not a session-terminating flow, so deliberately NOT
#                          in SESSION_TERMINATING_FLOWS below.
#   pact-agent-teams     — a skill: the teammate-side receiving protocol.
#   pact-orchestrator.md — an agent body: lead-side guidance.
TERMINATION_REASONING_SURFACES = [
    "commands/imPACT.md",
    "skills/pact-agent-teams/SKILL.md",
    "agents/pact-orchestrator.md",
]

TERMINATION_SKELETON_SURFACES = (
    TERMINATION_COMMAND_SURFACES + TERMINATION_REASONING_SURFACES
)


GRACEFUL_REQUEST_CALL_FORM = '"type": "shutdown_request"'


@pytest.mark.parametrize("relpath", TERMINATION_COMMAND_SURFACES)
def test_no_graceful_request_in_shutdown_loops(relpath):
    """Detects RE-ADDITION of the graceful tier to a shutdown loop.

    Direction matters: a presence pin defends existing text against deletion
    and cannot fire on omission. After a deliberate REMOVAL the drift vector
    inverts to re-addition, which only an absence assertion catches.

    Targets the CALL FORM, not the word: prose on these surfaces legitimately
    names `shutdown_request` when explaining why none is sent, so a bare
    "shutdown_request" not-in-text pin would fail on correct text.
    """
    text = (COMMANDS_DIR.parent / relpath).read_text(encoding="utf-8")
    # Non-vacuity control: the fixture must be live and the file must be the
    # one we think it is. Without this, a bad path or an empty read passes.
    assert 'TaskStop("{teammate_name}")' in text, (
        f"non-vacuity control failed: {relpath} does not contain the shutdown "
        f"loop's TaskStop call — the fixture is wrong, so the absence "
        f"assertion below would pass vacuously"
    )
    assert GRACEFUL_REQUEST_CALL_FORM not in text, (
        f"{relpath} re-introduced a graceful shutdown_request into its "
        f"shutdown loop. The request was removed deliberately: no loop read "
        f"the response, so a teammate's reject could not take effect, and "
        f"approving buys no flush."
    )


# A deprecation word is permitted ONLY inside a denial. Polarity, not presence:
# the rule is semantic ("no surface may ASSERT deprecation"), so a substring
# test is the wrong instrument — every denial contains the word.
# Surfaces carrying BLOCK C's foreclosure. imPACT.md is deliberately absent:
# its wording carries no deprecation clause, so requiring one would invent
# content.
# The issue's requested predicate, made concrete: for each lifecycle command
# whose flow terminates teammate participation, the TERMINAL section carries a
# real TaskStop call. SECTION-SCOPED, so a TaskStop elsewhere in the file
# cannot satisfy it. This is the assertion shape a presence pin cannot express:
# it fails on a file that SHOULD carry the instruction and does not — the
# direction the prior guard was structurally blind to.
SESSION_TERMINATING_FLOWS = {
    "commands/pause.md":   "### 6. Shut Down Teammates",
    "commands/refresh.md": "### 5. Write the checkpoint, then SHUTDOWN the secretary",
    "commands/wrap-up.md": "### Teammate shutdown — end-session branch only",
}


def _section_by_heading(text, heading):
    """Body of `heading`, ending at the next heading of the SAME OR SHALLOWER
    depth.

    Depth-aware on purpose. The three commands do not agree on heading level:
    pause.md and refresh.md put their steps at `###` under a `## Steps`
    parent, while wrap-up.md puts its steps at `##`. A hard-coded "slice to
    the next `## `" would therefore run to end-of-file on two of the three,
    swallowing the following step and letting a TaskStop anywhere downstream
    satisfy the assertion. Section-scoping is the entire point of this test,
    so the slice has to actually scope.

    Residual, stated rather than hidden — and stated as the mechanism that
    actually holds, because a residual naming the wrong cause is worse than
    none: the slice terminates on headings at the anchor's depth OR SHALLOWER,
    so a later `## ` step correctly ends it even when the anchor is the last
    section in the file. What it cannot exclude is a heading DEEPER than the
    anchor. A `#### ` subsection nested inside this section, carrying a
    TaskStop, satisfies the assertion even if the section's own call is gone.
    Verified by execution in both directions.
    """
    idx = text.find(heading)
    assert idx != -1, f"section heading not found: {heading!r}"
    depth = len(heading) - len(heading.lstrip("#"))
    body_start = idx + len(heading)
    nxt = re.search(rf"^#{{1,{depth}}} ", text[body_start:], re.M)
    return text[body_start:] if nxt is None else text[body_start:body_start + nxt.start()]


@pytest.mark.parametrize(
    ("relpath", "heading"),
    sorted(SESSION_TERMINATING_FLOWS.items()),
    ids=sorted(SESSION_TERMINATING_FLOWS),
)
def test_terminal_flow_carries_taskstop(relpath, heading):
    text = (COMMANDS_DIR.parent / relpath).read_text(encoding="utf-8")
    section = _section_by_heading(text, heading)
    stops = ('TaskStop("secretary")' in section if relpath == "commands/refresh.md"
             else SHUTDOWN_LOOP_THEN_SECRETARY.search(section))
    assert stops, (
        f"{relpath}'s terminal flow ({heading}) does not call TaskStop. A "
        f"lifecycle command that ends teammate participation must stop them; "
        f"reporting that they will stop is not stopping them."
    )


def test_no_undeclared_teammate_stopping_command():
    """Detects the omission shape in the ADDITIVE direction: a command that
    instructs TaskStop but carries no row in the role table. A presence pin can
    only fail on deletion; this fails on an undeclared addition, which is how
    wrap-up.md was missed.

    IRREDUCIBLE RESIDUAL: a command that SHOULD stop teammates, does not, and
    is undeclared stays invisible — the evidence for that omission is exactly
    the text that is absent. The role table makes it a visible authoring
    decision; it does not make it detectable.

    KNOWN LIMIT (limit 2 in the set at the top of this file), measured: the
    scan matches the CALL FORM "TaskStop(" with its paren, so a command that
    instructs a stop in prose alone — a bare `TaskStop` — is not seen. Left
    narrow deliberately: widening to the bare word flags every
    cross-reference, and orchestrate.md carries one solely to point at
    imPACT. A scan that cries wolf gets relaxed, and a relaxed scan detects
    nothing.
    """
    declared = set(TERMINATION_SKELETON_SURFACES)
    found = [
        f"commands/{p.name}"
        for p in _shipped_population(f"{PLUGIN_ROOT.name}/commands", "*.md")
        if "TaskStop(" in p.read_text(encoding="utf-8")
    ]
    # Non-vacuity control: an empty scan would make the assertion below pass
    # for free.
    assert found, "non-vacuity control failed: no command contains TaskStop("
    undeclared = sorted(set(found) - declared)
    assert not undeclared, (
        f"{undeclared} instruct TaskStop but are not declared in "
        f"TERMINATION_SKELETON_SURFACES. Add a row — and decide explicitly "
        f"whether the file also belongs in SESSION_TERMINATING_FLOWS "
        f"(it does if its flow ends teammate participation; imPACT.md does "
        f"not, because it terminates one unrecoverable agent)."
    )


class TestResolverVocabularyIsSingleSourced:
    """No instruction surface may name a resolver outside KNOWN_RESOLVERS.

    `metadata.intentional_wait.expected_resolver` is FREE-FORM: `validate_wait`
    checks only that it is a non-empty string. A wrong value therefore
    validates, warns nothing, and looks correct forever. The shipped dispatch
    templates instructed `team-lead` — absent from the vocabulary — and nothing
    reported it; a teammate noticed by hand. A template is a COPY SOURCE, so
    compliance REPRODUCES such a value once per consumer rather than bounding
    it, and the field quietly stops being usable for grouping or filtering.

    SCOPED TO INSTRUCTION SURFACES, NOT THE REPOSITORY, and `tests/` is
    excluded deliberately. `test_intentional_wait.test_custom_resolver_accepted`
    passes a non-canonical value ON PURPOSE: that test IS the pin on free-form
    acceptance. A repository-wide version of this guard would fail it, and the
    natural repair would be to delete the very test that makes the property
    true. A guard that eats the guard below it is worse than no guard.

    WHAT THIS DOES NOT SEE — do NOT widen the pattern to chase it. The
    extractor keys on the literal token `expected_resolver`, so it is blind to
    a surface that instructs the value WITHOUT naming the key ("tell the
    teammate the resolver is the team-lead"), and to a phrase split across
    adjacent string literals, which no line-oriented search matches in its
    rendered form. Both were measured absent when this pin was written: every
    prose site that names a resolver already spells it `lead`. Pushing the
    pattern into prose would buy those cases at the price of false reds that
    cost more than the class is worth.
    """

    PLUGIN_ROOT = Path(__file__).parent.parent
    SCAN_DIRS = ("agents", "commands", "protocols", "skills")
    SCAN_SUFFIXES = (".md", ".py", ".json")

    # Captures the VALUE in both spellings that ship: the template form
    # `expected_resolver=lead` and the JSON form `"expected_resolver": "lead"`.
    #
    # THE VALUE CLASS INCLUDES `-` DELIBERATELY, and membership is tested AFTER
    # the match rather than excluded inside it. A pattern that tried to reject a
    # bad value inline — a negative lookahead for `team-`, say — does not simply
    # fail to match: the engine backtracks and succeeds on a TRUNCATED token, so
    # the failure would name a value nobody wrote. Capture the whole token, then
    # compare it against the imported vocabulary.
    ASSIGNMENT_RE = re.compile(
        r"expected_resolver[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9_-]+)"
    )

    def _sites(self):
        """Return [(relpath, lineno, value)] for every assignment found."""
        found = []
        for subdir in self.SCAN_DIRS:
            for path in _shipped_population(f"{self.PLUGIN_ROOT.name}/{subdir}"):
                if path.suffix not in self.SCAN_SUFFIXES:
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                rel = path.relative_to(self.PLUGIN_ROOT)
                for lineno, line in enumerate(text.splitlines(), 1):
                    for match in self.ASSIGNMENT_RE.finditer(line):
                        found.append((str(rel), lineno, match.group(1)))
        return found

    def test_extractor_still_reaches_the_instruction_surfaces(self):
        """Non-vacuity control for the arm below.

        An extractor that matches nothing passes the membership check forever,
        and its output on success is byte-identical to its output when it found
        nothing to check. Only this arm separates the two.
        """
        sites = self._sites()
        assert sites, (
            "no `expected_resolver` assignment found under "
            f"{list(self.SCAN_DIRS)}. Either the dispatch templates stopped "
            "instructing the field, or ASSIGNMENT_RE no longer matches the "
            "spelling they use. Until that is resolved the membership arm is "
            "VACUOUS — it passes because it checks nothing."
        )

    def test_no_instruction_surface_names_a_resolver_outside_the_vocabulary(self):
        sites = self._sites()
        # Repeated so this arm cannot pass vacuously when run in isolation.
        assert sites, "non-vacuity control failed: no assignment extracted"
        offenders = [s for s in sites if s[2] not in KNOWN_RESOLVERS]
        assert not offenders, (
            "instruction surface(s) tell a teammate to write a resolver value "
            f"that KNOWN_RESOLVERS does not contain "
            f"({sorted(KNOWN_RESOLVERS)}):\n"
            + "\n".join(f"  - {p}:{n} -> {v!r}" for p, n, v in offenders)
            + "\n\nFix the SURFACE, not the vocabulary. Widening "
            "KNOWN_RESOLVERS to admit the spelling keeps two spellings of one "
            "vocabulary alive, which is the generator of exactly this defect. "
            "The field is free-form, so nothing else will ever redden to tell "
            "you."
        )


class TestNextRoutesTheBacklogToolsActualExitCodes:
    """`commands/next.md`'s exit-code branches against `backlog.py`'s constants.

    WHY THIS EXISTS. The tool's refusal code moved and the command file kept
    routing the old one. Nothing reddened: the tool's own tests reference the
    CONSTANT, so they pass at any value, and nothing related the command file's
    branches to the tool's actual codes. An external reviewer found it after
    four internal lanes and a verify-only pass, from a commit that had shipped.

    BOTH SIDES ARE DERIVED, NEITHER IS TYPED. The codes come from the module's
    `_EXIT_*` constants by attribute scan, so a renamed or added constant is
    picked up rather than missed, and the routed set comes from the command
    file's own text. A literal on either side would be a value pin that reddens
    on the next legitimate move — which is the failure this file has argued
    against elsewhere.

    THE EXTRACTION IS THE FRAGILE PART AND IS DELIBERATELY NARROW. A sweep for
    integers over the section does not work: the prose contains "Step 5" many
    times and an "exit 2" that is the INTERPRETER's code, named precisely
    because it is not one the tool chooses. So the arm keys on the file's own
    completeness sentence, anchored on the clause that carries its meaning
    rather than on a phrasing. Whitespace is collapsed first, so re-wrapping
    the paragraph cannot break it. If a future author states the set some other
    way the anchor stops matching and the assertion fires on the empty
    extraction — loudly, not silently.

    WHAT THIS DOES NOT COVER. It relates TWO files. Any other surface that
    routes on these codes is invisible to it, and the census that found the
    known sites could not see a router naming neither the tool nor its exit
    behaviour. It does not check that each branch's ADVICE is correct, only
    that the codes agree. And the catch-all branch is not a number: it is
    excluded by construction, never matched as one.
    """

    _CLAIM = "are the only ones the tool chooses"

    def _defined(self):
        from shared import backlog

        codes = {v for k, v in vars(backlog).items() if k.startswith("_EXIT_")}
        assert codes, (
            "no _EXIT_* constants found on shared.backlog — the extraction "
            "failed, which is not the same as agreement"
        )
        return codes, backlog

    def test_next_md_routes_exactly_the_codes_the_tool_defines(self):
        defined, backlog = self._defined()
        text = (COMMANDS_DIR / "next.md").read_text(encoding="utf-8")
        flat = re.sub(r"\s+", " ", text)

        assert flat.count(self._CLAIM) == 1, (
            f"expected exactly one {self._CLAIM!r} clause in next.md, found "
            f"{flat.count(self._CLAIM)} — the anchor this arm keys on has moved"
        )
        span = re.search(rf"—([^—]*?){self._CLAIM}", flat)
        assert span, "found the clause but not its enumeration — anchor moved"
        routed = {int(n) for n in re.findall(r"\d+", span.group(1))}
        assert routed, "the enumeration extracted no codes — extraction failure"

        assert routed == defined, (
            f"next.md routes {sorted(routed)} but backlog.py defines "
            f"{sorted(defined)}; the unrouted/unknown codes are "
            f"{sorted(defined ^ routed)}"
        )

        # Every non-success code also carries its own branch, so the
        # enumeration and the branches cannot drift apart from each other.
        headers = {int(m) for m in re.findall(r"^Exit code (\d+)\b", text, re.M)}
        assert headers, "no 'Exit code N' branch headers found — extraction failure"
        assert headers == defined - {backlog._EXIT_OK}, (
            f"branch headers cover {sorted(headers)} but the tool's non-success "
            f"codes are {sorted(defined - {backlog._EXIT_OK})}"
        )


# =============================================================================
# Journal-write physical-last-line read-back structure
# =============================================================================


@dataclass(frozen=True)
class JournalWriteSite:
    filename: str
    ordinal: int
    line: int
    event_type: str
    payload: str
    segment: str
    writer_script: str
    session_dir: str
    write_tail: str = ""
    write_block: str = ""
    write_guard: str = ""

    @property
    def site_id(self) -> str:
        return f"{self.filename}#{self.ordinal}"


def _journal_line(line: str) -> str:
    """Normalize a line for structural parsing, never for raw execution."""
    stripped = line.strip()
    if stripped.startswith(">"):
        stripped = stripped[1:].lstrip()
    return stripped


def _journal_raw_line(line: str) -> str:
    """Remove Markdown blockquote markup while preserving every other space."""
    if not line.lstrip().startswith(">"):
        return line
    raw = line[line.index(">") + 1:]
    return raw[1:] if raw.startswith(" ") else raw


def _journal_shell_regions(text: str):
    """Yield (start, end, lines) for shell fences; non-shell fences earn no credit."""
    lines = text.splitlines()
    active = None
    for index, line in enumerate(lines):
        marker = re.match(r"^(```|~~~)\s*([A-Za-z0-9_-]*)\s*$", _journal_line(line))
        if marker is None:
            continue
        fence, language = marker.groups()
        if active is None:
            active = (fence, language, index + 1)
            continue
        open_fence, open_language, start = active
        if fence == open_fence and not language:
            if open_language.lower() in ("", "bash", "sh", "shell", "zsh", "console"):
                yield start, index, lines
            active = None


# Tokens that may precede python3 on a command line: a console prompt, a
# compound-command keyword or negation, and NAME=value environment prefixes.
_INVOCATION_PREFIX_RE = r"(?:\$\s+)?(?:(?:if|while|until|!)\s+)*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"


def _is_journal_invocation_start(line: str) -> bool:
    """Start on a python3 token after any prefix; the journal path may be continued."""
    return re.match(r"^" + _INVOCATION_PREFIX_RE + r"python3(?:\s|$)", _journal_line(line)) is not None


def _strip_invocation_prefix(tokens: list[str]) -> list[str]:
    """Drop the prompt, keyword and NAME=value tokens that precede python3."""
    index = 0
    while index < len(tokens) and (
        tokens[index] in ("$", "if", "while", "until", "!")
        or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[index])
    ):
        index += 1
    return tokens[index:]


def _parse_journal_sites(filename: str, text: str) -> list[JournalWriteSite]:
    """Classify complete logical headers, then strictly parse every write."""
    parsed = []
    broad_lines = set()
    strict_lines = set()
    for region_start, region_end, lines in _journal_shell_regions(text):
        invocations = []
        for start in range(region_start, region_end):
            if not _is_journal_invocation_start(lines[start]):
                continue
            header = []
            heredoc_open = None
            verb = None
            has_journal_path = False
            for cursor in range(start, min(start + 8, region_end)):
                current = _journal_line(lines[cursor])
                header.append(current)
                joined = " ".join(header)
                has_journal_path = (
                    "session_journal.py" in joined
                    or re.search(r'(?<!\S)"?\$SJ"?(?!\S)', joined) is not None
                )
                if has_journal_path:
                    verb_match = re.search(r"(?:^|\s)(write|read-last|read|verify-last)(?:\s|$)", joined)
                    if verb_match and verb is None:
                        verb = verb_match.group(1)
                    if verb in ("read", "read-last", "verify-last"):
                        break
                    if "--stdin <<'JSON'" in joined:
                        heredoc_open = cursor
                        break
                if not current.rstrip().endswith("\\"):
                    break
            if not has_journal_path:
                continue
            if verb is None:
                raise AssertionError(
                    f"{filename}:{start + 1}: unrecognized journal invocation/verb"
                )
            invocations.append((start, verb, heredoc_open, " ".join(header)))
            if verb == "write":
                broad_lines.add(start + 1)

        for position, (start, verb, heredoc_open, header) in enumerate(invocations):
            if verb != "write":
                continue
            if heredoc_open is None:
                raise AssertionError(
                    f"{filename}:{start + 1}: unrecognized journal-write/heredoc shape"
                )
            type_match = re.search(r"--type\s+([A-Za-z0-9_-]+)", header)
            if type_match is None:
                raise AssertionError(f"{filename}:{start + 1}: missing journal event type")
            heredoc_close = None
            for cursor in range(heredoc_open + 1, region_end):
                if _journal_line(lines[cursor]) == "JSON":
                    heredoc_close = cursor
                    break
            if heredoc_close is None:
                raise AssertionError(f"{filename}:{start + 1}: unclosed JSON heredoc")
            try:
                tokens = _strip_invocation_prefix([
                    token for token in shlex.split(header.replace("\\ ", " "))
                    if token.strip() and token != "\\"
                ])
                session_dir = tokens[tokens.index("--session-dir") + 1]
            except (ValueError, IndexError) as exc:
                raise AssertionError(
                    f"{filename}:{start + 1}: invalid journal-write header"
                ) from exc
            if len(tokens) < 2 or tokens[0] != "python3":
                raise AssertionError(f"{filename}:{start + 1}: invalid journal writer")
            writer_script = tokens[1]
            later_starts = [
                candidate[0]
                for candidate in invocations[position + 1:]
                if candidate[1] == "write" and candidate[0] > heredoc_close
            ]
            segment_end = min(later_starts, default=region_end)
            write_tail = _journal_line(lines[heredoc_open]).split("<<'JSON'", 1)[1].strip()
            write_block = "\n".join(
                _journal_raw_line(line) for line in lines[start:heredoc_open + 1]
            )
            write_guard = re.match(
                "^" + _INVOCATION_PREFIX_RE, _journal_line(lines[start])
            ).group(0).strip()
            parsed.append(
                (
                    start + 1,
                    type_match.group(1),
                    "\n".join(
                        _journal_raw_line(line)
                        for line in lines[heredoc_open + 1:heredoc_close]
                    ),
                    "\n".join(lines[heredoc_close + 1:segment_end]),
                    writer_script,
                    session_dir,
                    write_tail,
                    write_block,
                    write_guard,
                )
            )
            strict_lines.add(start + 1)
    if broad_lines != strict_lines:
        raise AssertionError(
            f"{filename}: broad/strict journal-write census mismatch: "
            f"broad={sorted(broad_lines)}, strict={sorted(strict_lines)}"
        )
    return [
        JournalWriteSite(filename, ordinal, *fields)
        for ordinal, fields in enumerate(parsed, start=1)
    ]


def _expect(event_type, *assertions):
    return event_type, assertions


# Test-side SSOT for the architecture's exact (filename, ordinal) assertion matrix.
JOURNAL_READBACK_MATRIX = {
    ("bootstrap.md", 1): _expect("session_refresh_consumed", 'str(event.get("refresh_ts")) == "{refresh_ts}"'),
    ("bootstrap.md", 2): _expect("session_pause_consumed", 'str(event.get("pause_ts")) == "{pause_ts}"'),
    ("comPACT.md", 1): _expect("variety_assessed", 'str(event.get("task_id")) == "{feature_task_id}"', '"scope" not in event'),
    ("comPACT.md", 2): _expect("variety_assessed", 'str(event.get("task_id")) == "{taskId}"', 'event.get("scope") == "dispatch"'),
    ("comPACT.md", 3): _expect("agent_dispatch", 'str(event.get("task_id")) == "{taskId}"', 'str(event.get("agent")) == "{specialist-name}"', 'event.get("phase") == "CODE"'),
    ("comPACT.md", 4): _expect("variety_assessed", 'str(event.get("task_id")) == "{taskId}"', 'event.get("scope") == "dispatch"'),
    ("comPACT.md", 5): _expect("agent_dispatch", 'str(event.get("task_id")) == "{taskId}"', 'str(event.get("agent")) == "{specialist-name}"', 'event.get("phase") == "CODE"'),
    ("comPACT.md", 6): _expect("commit", 'str(event.get("sha")) == "{short_sha}"', 'event.get("phase") == "CODE"'),
    ("comPACT.md", 7): _expect("phase_transition", 'event.get("phase") == "CODE"', 'event.get("status") == "completed"'),
    ("orchestrate.md", 1): _expect("variety_assessed", 'str(event.get("task_id")) == "{feature_task_id}"', '"scope" not in event'),
    ("orchestrate.md", 2): _expect("phase_transition", 'str(event.get("phase")) == "{PHASE}"', 'event.get("status") == "started"'),
    ("orchestrate.md", 3): _expect("phase_transition", 'str(event.get("phase")) == "{PHASE}"', 'event.get("status") == "completed"'),
    ("orchestrate.md", 4): _expect("checkpoint", 'str(event.get("phase")) == "{PHASE}"', 'event.get("safe_to_retry") is True'),
    ("orchestrate.md", 5): _expect("phase_transition", 'str(event.get("phase")) == "{PHASE}"', 'event.get("status") == "skipped"'),
    ("orchestrate.md", 6): _expect("variety_assessed", 'str(event.get("task_id")) == "{taskId}"', 'event.get("scope") == "dispatch"'),
    ("orchestrate.md", 7): _expect("agent_dispatch", 'str(event.get("task_id")) == "{taskId}"', 'event.get("agent") == "preparer"', 'event.get("phase") == "PREPARE"'),
    ("orchestrate.md", 8): _expect("artifact_paths", 'event.get("workflow") == "prepare"', 'str(event.get("feature")) == "{feature}"', 'str(event.get("task_id")) == "{prepare_task_id}"'),
    ("orchestrate.md", 9): _expect("variety_assessed", 'str(event.get("task_id")) == "{taskId}"', 'event.get("scope") == "dispatch"'),
    ("orchestrate.md", 10): _expect("agent_dispatch", 'str(event.get("task_id")) == "{taskId}"', 'event.get("agent") == "architect"', 'event.get("phase") == "ARCHITECT"'),
    ("orchestrate.md", 11): _expect("artifact_paths", 'event.get("workflow") == "architect"', 'str(event.get("feature")) == "{feature}"', 'str(event.get("task_id")) == "{architect_task_id}"'),
    ("orchestrate.md", 12): _expect("s2_state_seeded", 'str(event.get("worktree")) == "{worktree_path}"'),
    ("orchestrate.md", 13): _expect("variety_assessed", 'str(event.get("task_id")) == "{taskId}"', 'event.get("scope") == "dispatch"'),
    ("orchestrate.md", 14): _expect("agent_dispatch", 'str(event.get("task_id")) == "{taskId}"', 'str(event.get("agent")) == "{coder-name}"', 'event.get("phase") == "CODE"'),
    ("orchestrate.md", 15): _expect("commit", 'str(event.get("sha")) == "{short_sha}"', 'event.get("phase") == "CODE"'),
    ("orchestrate.md", 16): _expect("artifact_paths", 'event.get("workflow") == "code-auditor"', 'str(event.get("feature")) == "{feature}"'),
    ("orchestrate.md", 17): _expect("variety_assessed", 'str(event.get("task_id")) == "{taskId}"', 'event.get("scope") == "dispatch"'),
    ("orchestrate.md", 18): _expect("agent_dispatch", 'str(event.get("task_id")) == "{taskId}"', 'event.get("agent") == "test-engineer"', 'event.get("phase") == "TEST"'),
    ("pause.md", 1): _expect("session_consolidated", 'event.get("pass") == 2', 'event.get("task_count") == {task_count}', 'event.get("memories_saved") == {memories_saved}'),
    ("pause.md", 2): _expect("session_paused", 'event.get("pr_number") == {pr_number}', 'str(event.get("consolidation_completed")).lower() == "{true_or_false}"', 'str(event.get("team_name")) == "{team_name}"'),
    ("pause.md", 3): _expect("teammates_stopped"),
    ("peer-review.md", 1): _expect("variety_assessed", 'str(event.get("task_id")) == "{taskId}"', 'event.get("scope") == "dispatch"'),
    ("peer-review.md", 2): _expect("review_dispatch", 'event.get("pr_number") == {pr_number}'),
    ("peer-review.md", 3): _expect("artifact_paths", 'event.get("workflow") == "peer-review"', 'str(event.get("feature")) == "{feature}"'),
    ("peer-review.md", 4): _expect("review_finding", 'str(event.get("task_id")) == "{reviewer_task_id}"', 'str(event.get("reviewer")) == "{reviewer-name}"', 'event.get("severity") == "{blocking|suggestion|nitpick}"', 'event.get("finding") == "{one-line description}"'),
    ("peer-review.md", 5): _expect("remediation", 'event.get("cycle") == {cycle_number}', 'str(event.get("task_id")) == "{fixer_task_id}"'),
    ("peer-review.md", 6): _expect("pr_ready", 'event.get("pr_number") == {pr_number}', 'event.get("commits") == {total_commit_count}'),
    ("plan-mode.md", 1): _expect("variety_assessed", 'str(event.get("task_id")) == "{taskId}"', 'event.get("scope") == "dispatch"'),
    ("plan-mode.md", 2): _expect("artifact_paths", 'event.get("workflow") == "plan-mode"', 'str(event.get("feature")) == "{feature-slug}"'),
    ("prune-memory.md", 1): _expect("pin_prune_skipped", 'event.get("outcome") == "cancelled"', 'event.get("pin_count") == 12'),
    ("prune-memory.md", 2): _expect("pin_prune_skipped", 'event.get("outcome") == "no_candidates"', 'event.get("pin_count") == 0'),
    ("prune-memory.md", 3): _expect("pin_prune_skipped", 'event.get("outcome") == "unknown_state"', 'event.get("pin_count") == 12'),
    ("prune-memory.md", 4): _expect("pin_prune_skipped", 'event.get("outcome") == "archive_refused"', 'event.get("pin_count") == 12'),
    ("prune-memory.md", 5): _expect("pin_prune_skipped", 'event.get("outcome") == "delete_unsafe"', 'event.get("pin_count") == 12'),
    ("prune-memory.md", 6): _expect("pin_prune_skipped", 'event.get("outcome") == "unverified_eviction"', 'event.get("pin_count") == 12'),
    ("prune-memory.md", 7): _expect("pin_pruned", 'event.get("memory_id") == "0f3a9c1d7e2b48f6a5c04d8e1b7f2a93"', 'event.get("pin_count") == 12'),
    ("rePACT.md", 1): _expect("variety_assessed", 'str(event.get("task_id")) == "{sub_feature_task_id}"', '"scope" not in event'),
    ("rePACT.md", 2): _expect("variety_assessed", 'str(event.get("task_id")) == "{taskId}"', 'event.get("scope") == "dispatch"'),
    ("refresh.md", 1): _expect("session_consolidated", 'event.get("pass") == 2', 'event.get("task_count") == {task_count}', 'event.get("memories_saved") == {memories_saved}'),
    ("refresh.md", 2): _expect("session_refreshed", 'str(event.get("consolidation_completed")).lower() == "{true_or_false}"', 'str(event.get("halt_active")).lower() == "{halt_active}"', 'str(event.get("feature_task_id")) == "{feature_task_id}"', 'str(event.get("team_name")) == "{team_name}"'),
    ("refresh.md", 3): _expect("session_refreshed", 'str(event.get("consolidation_completed")).lower() == "{true_or_false}"', 'event.get("halt_active") is False'),
    ("wrap-up.md", 1): _expect("session_consolidated", 'event.get("pass") == 2', 'event.get("task_count") == {task_count}', 'event.get("memories_saved") == {memories_saved}'),
    ("wrap-up.md", 2): _expect("teammates_stopped"),
}

EXPECTED_JOURNAL_WRITE_COUNTS = Counter(filename for filename, _ordinal in JOURNAL_READBACK_MATRIX)

EXPECTED_JOURNAL_WRITE_TOTAL = len(JOURNAL_READBACK_MATRIX)

# A failed write must fail its block. Standard sites chain the write into the
# read-back with `&&` and end the read-back with this tail, so neither exit code
# is discarded with or without `set -e`. prune-memory guards the write with
# `if !` so a failed write and a failed read-back each print and continue.
def _readback_tail(filename):
    return (
        '|| { rc=$?; echo "[JOURNAL WRITE FAILED] %s: write or read-back failed, '
        'exit=$rc" >&2; exit $rc; }' % filename
    )


_PRUNE_WRITE_FAILED = (
    '  echo "[JOURNAL WRITE FAILED] prune-memory.md: telemetry write failed; continuing" >&2'
)
_PRUNE_READBACK_FAILED = (
    '  echo "[JOURNAL READ-BACK FAILED] prune-memory.md: telemetry verification failed; continuing" >&2'
)


def _expected_write_tail(filename):
    return "" if filename == "prune-memory.md" else "&&"


def _expected_write_guard(filename):
    return "if !" if filename == "prune-memory.md" else ""


@pytest.fixture(scope="module")
def journal_site_map():
    sites = []
    for path in _shipped_population(f"{PLUGIN_ROOT.name}/commands", "*.md"):
        sites.extend(_parse_journal_sites(path.name, path.read_text(encoding="utf-8")))
    return {(site.filename, site.ordinal): site for site in sites}


def _journal_census_problems(sites):
    counts = Counter(site.filename for site in sites)
    problems = []
    if counts != EXPECTED_JOURNAL_WRITE_COUNTS:
        problems.append(f"per-file counts {dict(counts)}, expected {EXPECTED_JOURNAL_WRITE_COUNTS}")
    if len(sites) != EXPECTED_JOURNAL_WRITE_TOTAL:
        problems.append(f"site count {len(sites)}, expected {EXPECTED_JOURNAL_WRITE_TOTAL}")
    return problems


def test_journal_write_census_matches_manifest(journal_site_map):
    assert _journal_census_problems(list(journal_site_map.values())) == []
    assert set(journal_site_map) == set(JOURNAL_READBACK_MATRIX)


_NUMERIC_PLACEHOLDERS = {
    "{task_count}",
    "{memories_saved}",
    "{pr_number}",
    "{cycle_number}",
    "{total_commit_count}",
}
_BOOLEAN_PLACEHOLDERS = {"{true_or_false}", "{halt_active}"}
_ARRAY_PLACEHOLDERS = {"{halt_task_ids}", "{worktrees}"}
_RAW_PLACEHOLDERS = _NUMERIC_PLACEHOLDERS | _BOOLEAN_PLACEHOLDERS | _ARRAY_PLACEHOLDERS
_STRUCTURE_SESSION_DIR = "/tmp/journal-structure"


def _matrix_spec(expectation):
    """Translate the established matrix into the JSON-data contract."""
    event_type, assertions = expectation
    spec = {"session_dir": "{session_dir}", "exact": {"type": event_type}}
    raw_tokens = set()
    for assertion in assertions:
        patterns = (
            (r'str\(event\.get\("([^"]+)"\)\) == "(\{[^}]+\})"', "string"),
            (r'str\(event\.get\("([^"]+)"\)\)\.lower\(\) == "(\{[^}]+\})"', "raw"),
            (r'event\.get\("([^"]+)"\) == "([^"]*)"', "string"),
            (r'event\.get\("([^"]+)"\) == (\{[^}]+\})', "raw"),
            (r'event\.get\("([^"]+)"\) == (\d+)', "number"),
            (r'event\.get\("([^"]+)"\) is (True|False)', "boolean"),
            (r'"([^"]+)" not in event', "absent"),
        )
        for pattern, kind in patterns:
            match = re.fullmatch(pattern, assertion)
            if match is None:
                continue
            key, value = match.group(1), match.group(2) if match.lastindex == 2 else None
            if kind == "raw":
                spec["exact"][key] = value
                raw_tokens.add(value)
            elif kind == "string":
                spec["exact"][key] = value
            elif kind == "number":
                spec["exact"][key] = int(value)
            elif kind == "boolean":
                spec["exact"][key] = value == "True"
            else:
                spec.setdefault(kind, []).append(key)
            break
        else:
            raise AssertionError(f"unrecognized matrix comparator: {assertion}")
    return spec, raw_tokens


def _canonical_spec_text(expectation):
    spec, raw_tokens = _matrix_spec(expectation)
    rendered = json.dumps(spec, separators=(",", ":"))
    for token in raw_tokens:
        rendered = rendered.replace(json.dumps(token), token)
    return rendered


def _placeholder_value(token, session_dir, replacements):
    replacements = replacements or {}
    if token in replacements:
        value = replacements[token]
    elif token == "{session_dir}":
        value = str(session_dir)
    elif token in _NUMERIC_PLACEHOLDERS:
        value = 1
    elif token in _BOOLEAN_PLACEHOLDERS:
        value = True
    elif token in _ARRAY_PLACEHOLDERS:
        value = []
    elif token == "{plugin_root}":
        value = str(COMMANDS_DIR.parent)
    elif token.startswith("{absolute_"):
        value = "/tmp/journal-structure/artifact"
    else:
        value = "value-" + token[1:-1]
    if token in _NUMERIC_PLACEHOLDERS and isinstance(value, str):
        value = int(value)
    if token in _BOOLEAN_PLACEHOLDERS and isinstance(value, str):
        value = value.lower() == "true"
    if token in _ARRAY_PLACEHOLDERS and isinstance(value, str):
        value = json.loads(value)
    return value


def _render_json_placeholders(text, session_dir, replacements=None, escape=True):
    """Render typed values into JSON data and trusted plugin paths."""
    text = text.replace("{blocking|suggestion|nitpick}", "blocking")

    def replace(match):
        token = match.group(0)
        value = _placeholder_value(token, session_dir, replacements)
        if token in _RAW_PLACEHOLDERS:
            return json.dumps(value) if escape else str(value).lower()
        rendered = str(value)
        return json.dumps(rendered)[1:-1] if escape else rendered

    return re.sub(r"\{[A-Za-z_][A-Za-z0-9_-]*\}", replace, text)


def _writer_replacements(*texts):
    """Schema-valid values needed by real writes, limited to tokens in use."""
    candidates = {
        "{PHASE}": "CODE",
        "{short_sha}": "0123456789abcdef0123456789abcdef01234567",
    }
    return {
        token: value
        for token, value in candidates.items()
        if any(token in text for text in texts)
    }


def _render_write_payload(text, session_dir, replacements=None):
    """Render an actual write payload with the spec's typed value rules."""
    rendered = _render_json_placeholders(text, session_dir, replacements)
    rendered = rendered.replace("{blocking|suggestion|nitpick}", "blocking")
    rendered = re.sub(r"\bN\b", "1", rendered)
    return rendered.replace("VARIETY_DICT_OR_NULL", "null").replace("[...]", "[]")


_PLACEHOLDER_TOKEN_RE = re.compile(r"\{[A-Za-z_][A-Za-z0-9_-]*\}")


def _template_identity_loads(text):
    """Parse JSON templates without collapsing placeholder or JSON value identity."""
    pieces = []
    index = 0
    in_string = False
    escaped = False
    while index < len(text):
        char = text[index]
        if in_string:
            pieces.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            pieces.append(char)
            index += 1
            continue
        match = _PLACEHOLDER_TOKEN_RE.match(text, index)
        if match:
            token = match.group(0)
            pieces.append(json.dumps({"__pact_placeholder__": token}, separators=(",", ":")))
            index = match.end()
            continue
        if text.startswith("VARIETY_DICT_OR_NULL", index):
            pieces.append("null")
            index += len("VARIETY_DICT_OR_NULL")
            continue
        if text.startswith("[...]", index):
            pieces.append("[]")
            index += len("[...]")
            continue
        if (
            char == "N"
            and (index == 0 or not (text[index - 1].isalnum() or text[index - 1] == "_"))
            and (index + 1 == len(text) or not (text[index + 1].isalnum() or text[index + 1] == "_"))
        ):
            pieces.append("0")
            index += 1
            continue
        pieces.append(char)
        index += 1
    return json.loads("".join(pieces))


def _expected_spec(expectation, session_dir=_STRUCTURE_SESSION_DIR, replacements=None):
    text = _canonical_spec_text(expectation)
    return json.loads(_render_json_placeholders(text, session_dir, replacements))


def _json_same(got, want):
    """JSON equality with type identity, excluding Python's True == 1 coercion."""
    if type(got) is not type(want):
        return False
    if isinstance(got, dict):
        return got.keys() == want.keys() and all(_json_same(got[key], want[key]) for key in got)
    if isinstance(got, list):
        return len(got) == len(want) and all(_json_same(a, b) for a, b in zip(got, want))
    return got == want


def _payload_spec_problems(payload, spec):
    """Reconcile asserted read-back fields with the actual write payload."""
    problems = []
    for key, want in spec["exact"].items():
        if key == "type":
            continue
        if key not in payload:
            problems.append(f"{key}: missing from write payload")
        elif not _json_same(payload[key], want):
            problems.append(f"{key}: write value {payload[key]!r}, read-back expects {want!r}")
    for key in spec.get("absent", []):
        if key in payload:
            problems.append(f"{key}: unexpectedly present in write payload")
    return problems


def _parse_readback_block(site):
    """Extract the literal verify-last block; only blockquote markup is removed."""
    lines = [_journal_raw_line(line) for line in site.segment.splitlines()]
    start = next(
        (index for index, line in enumerate(lines) if line.strip() and not line.strip().startswith("#")),
        None,
    )
    if start is None:
        raise AssertionError("missing read-back")
    literal_start = start
    expected_prefix = ""
    if site.filename == "prune-memory.md":
        if lines[start:start + 2] != ["then", _PRUNE_WRITE_FAILED]:
            raise AssertionError("missing loud nonblocking prune-memory write-failure branch")
        start += 2
        expected_prefix = "elif ! "
    match = re.fullmatch(
        r"((?:el)?if ! )?python3 -I (\S+) verify-last --stdin <<'JSON'(.*)",
        lines[start].strip(),
    )
    if match is None or (match.group(1) or "") != expected_prefix:
        raise AssertionError(f"non-canonical verify-last invocation: {lines[start].strip()!r}")
    allowed_invocations = {
        '"{plugin_root}/hooks/shared/session_journal.py"',
        '"$SJ"',
        "$SJ",
    }
    if match.group(2) not in allowed_invocations:
        raise AssertionError(f"non-canonical journal path: {match.group(2)!r}")
    try:
        close = lines.index("JSON", start + 1)
    except ValueError as exc:
        raise AssertionError("missing quoted verify-last JSON-data heredoc") from exc
    spec_text = "\n".join(lines[start + 1:close])
    end = close + 1
    trailer = []
    if site.filename == "prune-memory.md":
        try:
            end = lines.index("fi", close + 1) + 1
        except ValueError as exc:
            raise AssertionError("missing prune if ! continuation") from exc
        trailer = lines[close + 1:end]
    raw = "\n".join(lines[start:end])
    if expected_prefix:
        raw = raw.replace("elif ! ", "if ! ", 1)  # runnable on its own
    return {
        "invocation": lines[start].strip(),
        "path": match.group(2),
        "tail": match.group(3).strip(),
        "spec_text": spec_text,
        "trailer": trailer,
        "raw": raw,
        "literal": "\n".join(lines[literal_start:end]),
    }


def _extract_readback_block(site):
    """Compatibility seam returning the unnormalized executable shell text."""
    return _parse_readback_block(site)["raw"]


_JOURNAL_WRITER_SCRIPTS = {
    "{plugin_root}/hooks/shared/session_journal.py",
    "$SJ",
}


def _readback_problems(site, expectation):
    expected_type, _field_assertions = expectation
    problems = []
    if site.event_type != expected_type:
        problems.append(f"event type {site.event_type!r}, expected {expected_type!r}")
    if site.writer_script not in _JOURNAL_WRITER_SCRIPTS:
        problems.append(f"non-canonical writer script: {site.writer_script!r}")
    if site.session_dir != "{session_dir}":
        problems.append(
            f"writer/read-back session-dir mismatch: {site.session_dir!r}"
        )
    if (site.write_guard, site.write_tail) != (
        _expected_write_guard(site.filename), _expected_write_tail(site.filename)
    ):
        problems.append(
            f"write exit code is discarded: guard {site.write_guard!r} and heredoc "
            f"line end {site.write_tail!r}, expected {_expected_write_guard(site.filename)!r} "
            f"and {_expected_write_tail(site.filename)!r}"
        )
    try:
        block = _parse_readback_block(site)
    except AssertionError as exc:
        return problems + [f"missing immediate physical-last-line read-back: {exc}"]
    expected_tail = "" if site.filename == "prune-memory.md" else _readback_tail(site.filename)
    if block["tail"] != expected_tail:
        problems.append(
            f"read-back failure does not fail the block: tail {block['tail']!r}, "
            f"expected {expected_tail!r}"
        )
    if (site.writer_script == "$SJ") != (block["path"] in ('"$SJ"', "$SJ")):
        problems.append(
            f"read-back path {block['path']!r} does not match writer {site.writer_script!r}: "
            "use \"$SJ\" exactly where the write does"
        )
    template_spec = None
    try:
        template_spec = _template_identity_loads(block["spec_text"])
        expected_template = _template_identity_loads(_canonical_spec_text(expectation))
        if not _json_same(template_spec, expected_template):
            problems.append(
                f"JSON-data template {template_spec!r}, expected {expected_template!r}"
            )
    except (AssertionError, ValueError, TypeError) as exc:
        problems.append(f"invalid JSON-data template: {exc}")
    replacements = _writer_replacements(site.payload, block["spec_text"])
    actual_spec = None
    try:
        rendered = _render_json_placeholders(
            block["spec_text"], _STRUCTURE_SESSION_DIR, replacements
        )
        actual_spec = json.loads(rendered)
    except (AssertionError, ValueError, TypeError) as exc:
        problems.append(f"invalid JSON-data spec: {exc}")
    else:
        expected_spec = _expected_spec(expectation, replacements=replacements)
        if not _json_same(actual_spec, expected_spec):
            problems.append(f"JSON-data spec {actual_spec!r}, expected {expected_spec!r}")
    try:
        payload = _template_identity_loads(site.payload)
    except (AssertionError, ValueError, TypeError) as exc:
        problems.append(f"invalid write payload template: {exc}")
    else:
        if not isinstance(payload, dict):
            problems.append("write payload is not a JSON object")
        elif isinstance(template_spec, dict):
            mismatches = _payload_spec_problems(payload, template_spec)
            if mismatches:
                problems.append(
                    "write payload/read-back spec mismatch: " + "; ".join(mismatches)
                )
    if site.filename == "prune-memory.md":
        expected_trailer = ["then", _PRUNE_READBACK_FAILED, "fi"]
        if block["trailer"] != expected_trailer:
            problems.append("missing loud nonblocking prune-memory continuation")
    elif block["trailer"]:
        problems.append("unexpected shell trailer on standard read-back")
    return problems


@pytest.mark.parametrize(
    "site_key",
    list(JOURNAL_READBACK_MATRIX),
    ids=[f"{filename}#{ordinal}" for filename, ordinal in JOURNAL_READBACK_MATRIX],
)
def test_journal_write_readback_structure(site_key, journal_site_map):
    site = journal_site_map.get(site_key)
    assert site is not None, f"{site_key}: write site not discovered"
    expectation = JOURNAL_READBACK_MATRIX[site_key]
    problems = _readback_problems(site, expectation)
    assert not problems, (
        f"{site.site_id} ({site.event_type}, source line {site.line}):\n  - "
        + "\n  - ".join(problems)
    )


def _canonical_readback(site_key):
    """Build an isolated valid control from the same matrix under test."""
    filename, _ordinal = site_key
    expectation = JOURNAL_READBACK_MATRIX[site_key]
    if filename == "prune-memory.md":
        first = (
            "then\n" + _PRUNE_WRITE_FAILED + "\n"
            + 'elif ! python3 -I "{plugin_root}/hooks/shared/session_journal.py" verify-last --stdin <<\'JSON\''
        )
    else:
        first = (
            'python3 -I "{plugin_root}/hooks/shared/session_journal.py" verify-last --stdin <<\'JSON\' '
            + _readback_tail(filename)
        )
    lines = [
        first,
        _canonical_spec_text(expectation),
        "JSON",
    ]
    if filename == "prune-memory.md":
        lines.extend(["then", _PRUNE_READBACK_FAILED, "fi"])
    return "\n".join(lines)


def _synthetic_write_payload(readback):
    """Build the fixture payload from its spec so each mutation isolates its target."""
    if not readback:
        return {}
    spec_text = readback.split("<<'JSON'", 1)[1].split("\n", 1)[1].split("\nJSON", 1)[0]
    spec = _template_identity_loads(spec_text)
    event = _matching_journal_event(spec)
    event.pop("type", None)
    return event


def _synthetic_command_text(
    writes, spelling="direct", prefix="", fence="bash", write_tail="&&", write_guard=""
):
    """Create isolated shell text with one (event type, read-back) tuple per write."""
    lines = [f"{prefix}```{fence}"]
    full_verify = '"{plugin_root}/hooks/shared/session_journal.py" verify-last'
    guard = write_guard + " " if write_guard else ""
    for event_type, readback in writes:
        if spelling in ("variable", "variable-unquoted"):
            sj_verify = '"$SJ" verify-last' if spelling == "variable" else "$SJ verify-last"
            readback = readback.replace(full_verify, sj_verify)
        if spelling in ("variable", "variable-unquoted"):
            lines.append(f'{prefix}SJ="{{plugin_root}}/hooks/shared/session_journal.py"')
            sj = '"$SJ"' if spelling == "variable" else "$SJ"
            invocation = f'{prefix}{guard}python3 {sj} write --type {event_type} --session-dir \'{{session_dir}}\' --stdin <<\'JSON\' {write_tail}'
        else:
            root = "{plugin_root}"
            if spelling == "split-path":
                lines.append(f"{prefix}{guard}python3 \\")
                invocation = f'{prefix}  "{root}/hooks/shared/session_journal.py" write \\'
            else:
                verb = "" if spelling == "split-write" else "write "
                invocation = f'{prefix}{guard}python3 "{root}/hooks/shared/session_journal.py" {verb}\\'
        lines.append(invocation)
        if spelling not in ("variable", "variable-unquoted"):
            continuation = "write --type" if spelling == "split-write" else "--type"
            lines.append(
                f"{prefix}  {continuation} {event_type} --session-dir '{{session_dir}}' --stdin <<'JSON' {write_tail}"
            )
        payload = json.dumps(_synthetic_write_payload(readback), separators=(",", ":"))
        lines.extend([f"{prefix}{payload}", f"{prefix}JSON"])
        if readback:
            for index, line in enumerate(readback.splitlines()):
                line_prefix = prefix if prefix.startswith(">") or index == 0 else ""
                lines.append(f"{line_prefix}{line}")
    lines.append(f"{prefix}```")
    return "\n".join(lines) + "\n"


def _one_synthetic_site(site_key, readback, spelling="direct", prefix=""):
    filename, _ordinal = site_key
    event_type, _assertions = JOURNAL_READBACK_MATRIX[site_key]
    text = _synthetic_command_text(
        [(event_type, readback)], spelling=spelling, prefix=prefix,
        write_tail=_expected_write_tail(filename),
        write_guard=_expected_write_guard(filename),
    )
    sites = _parse_journal_sites(filename, text)
    assert len(sites) == 1
    return sites[0]


@pytest.mark.parametrize(
    "site_key,spelling,prefix",
    [
        (("comPACT.md", 2), "direct", ""),
        (("orchestrate.md", 3), "variable", ""),
        (("orchestrate.md", 3), "variable-unquoted", ""),
        (("comPACT.md", 2), "direct", "> "),
        (("peer-review.md", 4), "direct", "    "),
        (("prune-memory.md", 1), "direct", ""),
    ],
    ids=["direct", "SJ", "unquoted-SJ", "blockquote", "nested", "prune"],
)
def test_readback_deletion_is_site_specific(site_key, spelling, prefix):
    control = _one_synthetic_site(
        site_key, _canonical_readback(site_key), spelling=spelling, prefix=prefix
    )
    assert _readback_problems(control, JOURNAL_READBACK_MATRIX[site_key]) == []
    mutated = _one_synthetic_site(site_key, "", spelling=spelling, prefix=prefix)
    problems = _readback_problems(mutated, JOURNAL_READBACK_MATRIX[site_key])
    assert any("missing immediate physical-last-line read-back" in p for p in problems)


def test_adjacent_write_cannot_borrow_next_readback():
    first_key = ("orchestrate.md", 3)
    second_key = ("orchestrate.md", 4)
    first_type = JOURNAL_READBACK_MATRIX[first_key][0]
    second_type = JOURNAL_READBACK_MATRIX[second_key][0]
    control_text = _synthetic_command_text(
        [
            (first_type, _canonical_readback(first_key)),
            (second_type, _canonical_readback(second_key)),
        ],
        spelling="variable",
    )
    control = _parse_journal_sites("orchestrate.md", control_text)
    assert len(control) == 2
    for site, key in zip(control, (first_key, second_key)):
        assert _readback_problems(site, JOURNAL_READBACK_MATRIX[key]) == []

    mutated_text = _synthetic_command_text(
        [
            (first_type, ""),
            (
                second_type,
                _canonical_readback(first_key) + "\n" + _canonical_readback(second_key),
            ),
        ],
        spelling="variable",
    )
    mutated = _parse_journal_sites("orchestrate.md", mutated_text)
    first_problems = _readback_problems(mutated[0], JOURNAL_READBACK_MATRIX[first_key])
    assert any("missing immediate physical-last-line read-back" in p for p in first_problems)


def test_conditional_delimiter_cannot_move_readback_out_of_branch():
    key = ("pause.md", 1)
    body = ";;\n" + _canonical_readback(key)
    site = _one_synthetic_site(key, body)
    problems = _readback_problems(site, JOURNAL_READBACK_MATRIX[key])
    assert any("non-canonical verify-last invocation" in p for p in problems)


def test_non_bash_fence_readback_earns_no_credit():
    key = ("comPACT.md", 2)
    event_type = JOURNAL_READBACK_MATRIX[key][0]
    text = _synthetic_command_text([(event_type, "")])
    text += "```text\n" + _canonical_readback(key) + "\n```\n"
    site = _parse_journal_sites("comPACT.md", text)[0]
    problems = _readback_problems(site, JOURNAL_READBACK_MATRIX[key])
    assert any("missing immediate physical-last-line read-back" in p for p in problems)


def test_wrong_status_value_fails_assertion_contract():
    key = ("orchestrate.md", 3)
    body = _canonical_readback(key)
    token = '"status":"completed"'
    assert token in body
    mutated_body = body.replace(token, '"status":"started"', 1)
    assert mutated_body != body
    site = _one_synthetic_site(key, mutated_body, spelling="variable")
    problems = _readback_problems(site, JOURNAL_READBACK_MATRIX[key])
    assert any("JSON-data spec" in p for p in problems)


def test_dropped_required_field_fails_assertion_contract():
    key = ("comPACT.md", 2)
    body = _canonical_readback(key)
    assertion = ',"scope":"dispatch"'
    assert assertion in body
    mutated_body = body.replace(assertion, "", 1)
    assert mutated_body != body
    site = _one_synthetic_site(key, mutated_body)
    problems = _readback_problems(site, JOURNAL_READBACK_MATRIX[key])
    assert any("JSON-data spec" in p for p in problems)


@pytest.mark.parametrize("mutation", ["wrong_verb", "dropped_isolation", "read_last"])
def test_verify_last_invocation_mutations_fail(mutation):
    key = ("orchestrate.md", 3)
    body = _canonical_readback(key)
    control = _one_synthetic_site(key, body, spelling="variable")
    assert _readback_problems(control, JOURNAL_READBACK_MATRIX[key]) == []
    if mutation == "wrong_verb":
        mutated_body = body.replace("verify-last", "write", 1)
        with pytest.raises(AssertionError, match="missing journal event type"):
            _one_synthetic_site(key, mutated_body, spelling="variable")
        return
    if mutation == "dropped_isolation":
        mutated_body = body.replace("python3 -I", "python3", 1)
    else:
        mutated_body = body.replace("verify-last", "read-last", 1)
    assert mutated_body != body
    site = _one_synthetic_site(key, mutated_body, spelling="variable")
    problems = _readback_problems(site, JOURNAL_READBACK_MATRIX[key])
    assert any("non-canonical verify-last invocation" in problem for problem in problems)


def test_wrong_event_type_fails_assertion_contract():
    key = ("comPACT.md", 2)
    body = _canonical_readback(key)
    token = '"type":"variety_assessed"'
    assert token in body
    mutated_body = body.replace(token, '"type":"agent_dispatch"', 1)
    site = _one_synthetic_site(key, mutated_body)
    problems = _readback_problems(site, JOURNAL_READBACK_MATRIX[key])
    assert any("JSON-data spec" in p for p in problems)


def test_prune_readback_must_remain_nonblocking():
    key = ("prune-memory.md", 1)
    body = _canonical_readback(key)
    assert "\nelif ! python3" in body
    mutated_body = body.replace("elif ! python3", "elif python3", 1)
    site = _one_synthetic_site(key, mutated_body)
    problems = _readback_problems(site, JOURNAL_READBACK_MATRIX[key])
    assert problems


def test_unrecognized_write_shape_fails_discovery_loudly():
    text = (
        "```bash\n"
        'python3 "{plugin_root}/hooks/shared/session_journal.py" write --type commit\n'
        "```\n"
    )
    with pytest.raises(AssertionError, match="unrecognized journal-write/heredoc shape"):
        _parse_journal_sites("orchestrate.md", text)


@pytest.mark.parametrize(
    "replacement_header,expected_problem",
    [
        (
            'python3 "/tmp/unrelated/session_journal.py" write --type phase_transition --session-dir \'{session_dir}\'',
            "non-canonical writer script",
        ),
        (
            'python3 "$SJ" write --type phase_transition --session-dir \'{other_session_dir}\'',
            "writer/read-back session-dir mismatch",
        ),
    ],
    ids=["writer-script", "session-dir"],
)
def test_writer_header_identity_mutations_fail(replacement_header, expected_problem):
    path = COMMANDS_DIR / "orchestrate.md"
    source = path.read_text(encoding="utf-8")
    key = (path.name, 3)
    header = 'python3 "$SJ" write --type phase_transition --session-dir \'{session_dir}\''
    needle = header + " --stdin <<'JSON' &&\n" + '{"phase": "{PHASE}", "status": "completed",'
    replacement = needle.replace(header, replacement_header, 1)
    control = _parse_journal_sites(path.name, source)[2]
    assert _readback_problems(control, JOURNAL_READBACK_MATRIX[key]) == []

    assert source.count(needle) == 1
    mutated = source.replace(needle, replacement, 1)
    assert mutated != source
    drifted = _parse_journal_sites(path.name, mutated)[2]
    problems = _readback_problems(drifted, JOURNAL_READBACK_MATRIX[key])
    assert any(expected_problem in problem for problem in problems)


@pytest.mark.parametrize(
    "ordinal,needle,replacement",
    [
        (3, '{"phase": "{PHASE}", "status": "completed",', '{"phase": "CODE", "status": "completed",'),
        (3, '{"phase": "{PHASE}", "status": "completed",', '{"phase": "{OTHER_PHASE}", "status": "completed",'),
        (15, '{"sha": "{short_sha}", "message":', '{"sha": "0123456789abcdef0123456789abcdef01234567", "message":'),
        (15, '{"sha": "{short_sha}", "message":', '{"sha": "{different_sha}", "message":'),
        (16, '{"workflow": "code-auditor", "feature": "{feature}"', '{"workflow": "code-auditor", "feature": "literal-feature"'),
        (16, '{"workflow": "code-auditor", "feature": "{feature}"', '{"workflow": "code-auditor", "feature": "{different_feature}"'),
        (12, '{"worktree": "{worktree_path}", "agents":', '{"worktree": "literal-worktree", "agents":'),
        (12, '{"worktree": "{worktree_path}", "agents":', '{"worktree": "{different_worktree}", "agents":'),
    ],
    ids=["phase-literal", "phase-distinct", "sha-literal", "sha-distinct", "feature-literal", "feature-distinct", "worktree-literal", "worktree-distinct"],
)
def test_payload_template_identity_mutations_fail(ordinal, needle, replacement):
    """Literal and distinct-placeholder drift must survive shared test rendering."""
    path = COMMANDS_DIR / "orchestrate.md"
    source = path.read_text(encoding="utf-8")
    key = (path.name, ordinal)
    control = _parse_journal_sites(path.name, source)[ordinal - 1]
    assert _readback_problems(control, JOURNAL_READBACK_MATRIX[key]) == []

    assert source.count(needle) == 1
    mutated = source.replace(needle, replacement, 1)
    assert mutated != source
    drifted = _parse_journal_sites(path.name, mutated)[ordinal - 1]
    problems = _readback_problems(drifted, JOURNAL_READBACK_MATRIX[key])
    assert any("write payload/read-back spec mismatch" in problem for problem in problems)


@pytest.mark.parametrize(
    "ordinal,needle,replacement",
    [
        (3, '"phase":"{PHASE}","status":"completed"', '"phase":"CODE","status":"completed"'),
        (15, '"sha":"{short_sha}"', '"sha":"0123456789abcdef0123456789abcdef01234567"'),
    ],
    ids=["phase-literal", "sha-literal"],
)
def test_readback_literal_cannot_replace_matrix_placeholder(ordinal, needle, replacement):
    """A literal read-back value cannot stand in for the matrix's placeholder."""
    path = COMMANDS_DIR / "orchestrate.md"
    source = path.read_text(encoding="utf-8")
    key = (path.name, ordinal)
    control = _parse_journal_sites(path.name, source)[ordinal - 1]
    assert _readback_problems(control, JOURNAL_READBACK_MATRIX[key]) == []

    assert source.count(needle) == 1
    mutated = source.replace(needle, replacement, 1)
    drifted = _parse_journal_sites(path.name, mutated)[ordinal - 1]
    problems = _readback_problems(drifted, JOURNAL_READBACK_MATRIX[key])
    assert any("JSON-data template" in problem for problem in problems)


def test_distinct_placeholders_do_not_collapse_when_rendered_equal():
    """Different numeric placeholders must not pass because both render as 1."""
    path = COMMANDS_DIR / "pause.md"
    source = path.read_text(encoding="utf-8")
    key = (path.name, 1)
    control = _parse_journal_sites(path.name, source)[0]
    assert _readback_problems(control, JOURNAL_READBACK_MATRIX[key]) == []

    needle = '"task_count": {task_count}'
    assert source.count(needle) == 1
    mutated = source.replace(needle, '"task_count": {memories_saved}', 1)
    drifted = _parse_journal_sites(path.name, mutated)[0]
    block = _parse_readback_block(drifted)
    payload = json.loads(_render_write_payload(drifted.payload, _STRUCTURE_SESSION_DIR))
    spec = json.loads(_render_json_placeholders(block["spec_text"], _STRUCTURE_SESSION_DIR))
    assert payload["task_count"] == spec["exact"]["task_count"] == 1

    problems = _readback_problems(drifted, JOURNAL_READBACK_MATRIX[key])
    assert any("write payload/read-back spec mismatch" in problem for problem in problems)


def _render_live_readback(site_key, journal_site_map, session_dir, replacements=None):
    """Render only JSON data in the literal shipped block, never Python source."""
    site = journal_site_map[site_key]
    block = _parse_readback_block(site)
    script = block["raw"]
    if block["path"] in ('"$SJ"', "$SJ"):
        script = 'SJ="{plugin_root}/hooks/shared/session_journal.py"\n' + script
    assert "session_journal.py" in script
    values = {"{session_dir}": str(session_dir), **(replacements or {})}
    for token in values:
        assert token in script, f"{site_key}: placeholder {token} missing from live block"
    script = _render_json_placeholders(script, session_dir, values)
    leftovers = re.findall(r"\{[A-Za-z_][A-Za-z0-9_-]*\}", script)
    assert not leftovers, f"{site_key}: unrendered placeholders {leftovers}"
    return script


def _run_readback(script, session_dir, env_overrides=None):
    env = os.environ.copy()
    env["PYTHONOPTIMIZE"] = "1"
    env.update(env_overrides or {})
    return subprocess.run(
        ["bash", "-c", script],
        cwd=str(session_dir),
        capture_output=True,
        text=True,
        timeout=15,
        env=env,
    )


def _real_journal_write(session_dir, event_type, payload):
    result = subprocess.run(
        [
            CHILD_PYTHON,
            str(COMMANDS_DIR.parent / "hooks" / "shared" / "session_journal.py"),
            "write",
            "--type",
            event_type,
            "--session-dir",
            str(session_dir),
            "--data",
            json.dumps(payload),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return session_dir / "session-journal.jsonl"


@pytest.mark.parametrize(
    "site_key",
    list(JOURNAL_READBACK_MATRIX),
    ids=[f"{filename}#{ordinal}" for filename, ordinal in JOURNAL_READBACK_MATRIX],
)
def test_real_write_payload_passes_literal_readback(site_key, tmp_path, journal_site_map):
    """Every actual payload validates and satisfies its literal read-back."""
    site = journal_site_map[site_key]
    block = _parse_readback_block(site)
    replacements = _writer_replacements(site.payload, block["spec_text"])
    payload = json.loads(
        _render_write_payload(site.payload, tmp_path, replacements)
    )
    _real_journal_write(tmp_path, site.event_type, payload)
    script = _render_live_readback(
        site_key, journal_site_map, tmp_path, replacements=replacements
    )
    result = _run_readback(script, tmp_path)
    assert result.returncode == 0, result.stderr


def test_real_writer_readback_rejects_payload_identity_drift(tmp_path, journal_site_map):
    """A real write and a differently-rendered read-back must not agree."""
    key = ("orchestrate.md", 12)
    site = journal_site_map[key]
    intended = {"{worktree_path}": "intended-worktree"}
    payload = json.loads(_render_write_payload(site.payload, tmp_path, intended))
    _real_journal_write(tmp_path, site.event_type, payload)

    matching_script = _render_live_readback(
        key, journal_site_map, tmp_path, replacements=intended
    )
    matching = _run_readback(matching_script, tmp_path)
    assert matching.returncode == 0, matching.stderr

    drifted_script = _render_live_readback(
        key, journal_site_map, tmp_path,
        replacements={"{worktree_path}": "unrelated-worktree"},
    )
    drifted = _run_readback(drifted_script, tmp_path)
    assert drifted.returncode != 0
    assert "worktree" in drifted.stderr
    assert "intended-worktree" in drifted.stderr


def _phase_completed_script(journal_site_map, session_dir):
    return _render_live_readback(
        ("orchestrate.md", 3),
        journal_site_map,
        session_dir,
        {"{PHASE}": "CODE"},
    )


def test_journal_behavior_real_write_happy_path(tmp_path, journal_site_map):
    _real_journal_write(
        tmp_path,
        "phase_transition",
        {"phase": "CODE", "status": "completed", "skip_reason": "", "metadata": {}},
    )
    result = _run_readback(_phase_completed_script(journal_site_map, tmp_path), tmp_path)
    assert result.returncode == 0, result.stderr


def test_journal_behavior_physical_last_line_mismatch(tmp_path, journal_site_map):
    journal = _real_journal_write(
        tmp_path,
        "phase_transition",
        {"phase": "CODE", "status": "completed", "skip_reason": "", "metadata": {}},
    )
    _real_journal_write(tmp_path, "session_refresh_consumed", {"refresh_ts": "other"})
    assert journal.is_file()
    result = _run_readback(_phase_completed_script(journal_site_map, tmp_path), tmp_path)
    assert result.returncode != 0
    assert "session_refresh_consumed" in result.stderr


def test_journal_behavior_stale_phase_status_fails_loudly(tmp_path, journal_site_map):
    _real_journal_write(
        tmp_path,
        "phase_transition",
        {"phase": "CODE", "status": "started", "skip_reason": "", "metadata": {}},
    )
    result = _run_readback(_phase_completed_script(journal_site_map, tmp_path), tmp_path)
    assert result.returncode != 0
    assert "phase_transition" in result.stderr
    assert "started" in result.stderr


@pytest.mark.parametrize("state", ["missing", "empty", "malformed"])
def test_journal_behavior_bad_journal_inputs_fail_loudly(
    state, tmp_path, journal_site_map
):
    journal = tmp_path / "session-journal.jsonl"
    if state == "empty":
        journal.write_text("", encoding="utf-8")
    elif state == "malformed":
        journal.write_text(
            '{"v":1,"type":"phase_transition","phase":"CODE","status":"completed"}\n'
            "not-json\n",
            encoding="utf-8",
        )
    result = _run_readback(_phase_completed_script(journal_site_map, tmp_path), tmp_path)
    assert result.returncode != 0
    assert result.stderr


def test_journal_behavior_wrong_exact_value_fails(tmp_path, journal_site_map):
    _real_journal_write(
        tmp_path,
        "phase_transition",
        {"phase": "TEST", "status": "completed", "skip_reason": "", "metadata": {}},
    )
    result = _run_readback(_phase_completed_script(journal_site_map, tmp_path), tmp_path)
    assert result.returncode != 0
    assert "TEST" in result.stderr


def test_journal_behavior_prune_failure_is_loud_and_nonblocking(
    tmp_path, journal_site_map
):
    _real_journal_write(tmp_path, "session_refresh_consumed", {"refresh_ts": "other"})
    script = _render_live_readback(("prune-memory.md", 1), journal_site_map, tmp_path)
    result = _run_readback(script, tmp_path)
    assert result.returncode == 0, result.stderr
    assert "[JOURNAL READ-BACK FAILED]" in result.stderr


def test_journal_behavior_degenerate_refresh_passes(tmp_path, journal_site_map):
    _real_journal_write(
        tmp_path,
        "session_refreshed",
        {"consolidation_completed": True, "halt_active": False},
    )
    script = _render_live_readback(
        ("refresh.md", 3),
        journal_site_map,
        tmp_path,
        {"{true_or_false}": "true"},
    )
    result = _run_readback(script, tmp_path)
    assert result.returncode == 0, result.stderr


def test_journal_behavior_degenerate_refresh_missing_field_fails(
    tmp_path, journal_site_map
):
    (tmp_path / "session-journal.jsonl").write_text(
        json.dumps(
            {
                "v": 1,
                "type": "session_refreshed",
                "halt_active": False,
                "ts": "2026-01-01T00:00:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    script = _render_live_readback(
        ("refresh.md", 3),
        journal_site_map,
        tmp_path,
        {"{true_or_false}": "true"},
    )
    result = _run_readback(script, tmp_path)
    assert result.returncode != 0
    assert "halt_active" in result.stderr


def _write_journal_event(session_dir, event):
    journal = Path(session_dir) / "session-journal.jsonl"
    journal.write_text(json.dumps(event) + "\n", encoding="utf-8")
    return journal


def _matching_journal_event(spec):
    event = dict(spec["exact"])
    for key in spec.get("absent", []):
        event.pop(key, None)
    return event


@pytest.mark.parametrize(
    "site_key",
    list(JOURNAL_READBACK_MATRIX),
    ids=[f"{filename}#{ordinal}" for filename, ordinal in JOURNAL_READBACK_MATRIX],
)
def test_raw_readback_executes_and_verifies_under_isolation(
    site_key, tmp_path, journal_site_map
):
    """Literal matching/missing/wrong-event arms prove liveness for every site."""
    expectation = JOURNAL_READBACK_MATRIX[site_key]
    spec = _expected_spec(expectation, tmp_path)
    script = _render_live_readback(site_key, journal_site_map, tmp_path)
    journal = _write_journal_event(tmp_path, _matching_journal_event(spec))
    is_prune = site_key[0] == "prune-memory.md"

    matching = _run_readback(script, tmp_path)
    assert matching.returncode == 0, f"{site_key} matching: {matching.stderr}"
    assert "[JOURNAL READ-BACK FAILED]" not in matching.stderr

    journal.unlink()
    missing = _run_readback(script, tmp_path)
    if is_prune:
        assert missing.returncode == 0, f"{site_key} missing: {missing.stderr}"
        assert "[JOURNAL READ-BACK FAILED]" in missing.stderr
    else:
        assert missing.returncode != 0, f"{site_key} missing journal was not read"

    _write_journal_event(tmp_path, {"type": "wrong_final_event"})
    wrong = _run_readback(script, tmp_path)
    if is_prune:
        assert wrong.returncode == 0, f"{site_key} wrong event: {wrong.stderr}"
        assert "[JOURNAL READ-BACK FAILED]" in wrong.stderr
    else:
        assert wrong.returncode != 0, f"{site_key} wrong final event passed under isolation"
        assert "wrong_final_event" in wrong.stderr


@pytest.mark.parametrize(
    "site_key,identity_field,placeholder",
    [
        (("orchestrate.md", 12), "worktree", "{worktree_path}"),
        (("orchestrate.md", 16), "feature", "{feature}"),
        (("peer-review.md", 3), "feature", "{feature}"),
        (("plan-mode.md", 2), "feature", "{feature-slug}"),
    ],
    ids=["s2-worktree", "code-auditor-feature", "peer-review-feature", "plan-mode-feature"],
)
def test_raw_readback_rejects_wrong_final_identity(
    site_key, identity_field, placeholder, tmp_path, journal_site_map
):
    """A same-type final event for another feature/worktree must not verify."""
    intended = "intended-" + identity_field
    unrelated = "unrelated-" + identity_field
    replacements = {placeholder: intended}
    expectation = JOURNAL_READBACK_MATRIX[site_key]
    spec = _expected_spec(expectation, tmp_path, replacements=replacements)
    matching_event = _matching_journal_event(spec)
    assert matching_event[identity_field] == intended
    script = _render_live_readback(
        site_key, journal_site_map, tmp_path, replacements=replacements
    )

    _write_journal_event(tmp_path, matching_event)
    matching = _run_readback(script, tmp_path)
    assert matching.returncode == 0, matching.stderr

    wrong_event = dict(matching_event, **{identity_field: unrelated})
    assert wrong_event[identity_field] != intended
    _write_journal_event(tmp_path, wrong_event)
    wrong = _run_readback(script, tmp_path)
    assert wrong.returncode != 0
    assert identity_field in wrong.stderr
    assert unrelated in wrong.stderr


@pytest.mark.parametrize(
    "site_key,task_placeholder,wrong_field",
    [
        (("orchestrate.md", 8), "{prepare_task_id}", "feature"),
        (("orchestrate.md", 8), "{prepare_task_id}", "task_id"),
        (("orchestrate.md", 11), "{architect_task_id}", "feature"),
        (("orchestrate.md", 11), "{architect_task_id}", "task_id"),
    ],
    ids=["prepare-feature", "prepare-task-id", "architect-feature", "architect-task-id"],
)
def test_phase_artifact_readback_rejects_wrong_identity(
    site_key, task_placeholder, wrong_field, tmp_path, journal_site_map
):
    """PREPARE/ARCHITECT reject same-type events for another feature or task."""
    intended_feature = "intended-phase-feature"
    intended_task_id = "intended-phase-task"
    replacements = {"{feature}": intended_feature, task_placeholder: intended_task_id}
    expectation = JOURNAL_READBACK_MATRIX[site_key]
    spec = _expected_spec(expectation, tmp_path, replacements=replacements)
    matching_event = _matching_journal_event(spec)
    assert matching_event["feature"] == intended_feature
    assert matching_event["task_id"] == intended_task_id
    script = _render_live_readback(
        site_key, journal_site_map, tmp_path, replacements=replacements
    )

    _write_journal_event(tmp_path, matching_event)
    matching = _run_readback(script, tmp_path)
    assert matching.returncode == 0, matching.stderr

    unrelated = "unrelated-" + wrong_field
    wrong_event = dict(matching_event, **{wrong_field: unrelated})
    assert wrong_event[wrong_field] != matching_event[wrong_field]
    _write_journal_event(tmp_path, wrong_event)
    wrong = _run_readback(script, tmp_path)
    assert wrong.returncode != 0
    assert wrong_field in wrong.stderr
    assert unrelated in wrong.stderr


def test_isolated_readback_ignores_hostile_cwd_json_module(tmp_path, journal_site_map):
    """The literal isolated CLI ignores a hostile PYTHONPATH json.py.

    The non-isolated control changes only the interpreter flag in that same
    literal block, proving the marker is live without touching production files.
    """
    key = ("comPACT.md", 2)
    spec = _expected_spec(JOURNAL_READBACK_MATRIX[key], tmp_path)
    _write_journal_event(tmp_path, _matching_journal_event(spec))
    marker = tmp_path / "CWD_JSON_EXECUTED"
    (tmp_path / "json.py").write_text(
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).touch()\n"
        "raise RuntimeError('hostile cwd json.py imported')\n",
        encoding="utf-8",
    )
    script = _render_live_readback(key, journal_site_map, tmp_path)
    hostile_env = {"PYTHONPATH": str(tmp_path)}

    isolated = _run_readback(script, tmp_path, env_overrides=hostile_env)
    assert isolated.returncode == 0, isolated.stderr
    assert not marker.exists()

    vulnerable = script.replace("python3 -I", "python3", 1)
    assert vulnerable != script
    control = _run_readback(vulnerable, tmp_path, env_overrides=hostile_env)
    assert control.returncode != 0
    assert marker.exists()
    assert "hostile cwd json.py imported" in control.stderr


def test_valid_encoded_hostile_path_is_inert(tmp_path, journal_site_map):
    key = ("comPACT.md", 2)
    marker = tmp_path / "PWNED"
    hostile = f'{tmp_path}/hostile"); Path("PWNED").touch(); #'
    Path(hostile).mkdir()
    replacements = {"{taskId}": hostile}
    spec = _expected_spec(
        JOURNAL_READBACK_MATRIX[key], hostile, replacements=replacements
    )
    _write_journal_event(hostile, _matching_journal_event(spec))
    script = _render_live_readback(
        key, journal_site_map, hostile, replacements=replacements
    )
    result = _run_readback(script, tmp_path)
    assert result.returncode == 0, result.stderr
    assert not marker.exists()


def test_malformed_hostile_json_fails_before_verification(tmp_path, journal_site_map):
    key = ("comPACT.md", 2)
    marker = tmp_path / "PWNED"
    hostile = f'{tmp_path}/hostile"); Path("PWNED").touch(); #'
    raw = _parse_readback_block(journal_site_map[key])["raw"]
    malformed = (
        raw.replace("{plugin_root}", str(COMMANDS_DIR.parent))
        .replace("{session_dir}", hostile)
        .replace("{taskId}", hostile)
    )
    result = _run_readback(malformed, tmp_path)
    assert result.returncode == 1
    assert "invalid verify-last --stdin JSON" in result.stderr
    assert "Expecting ',' delimiter" in result.stderr
    assert not marker.exists()


def test_canonical_verifier_liveness_and_missing_stdin(tmp_path):
    key = ("comPACT.md", 2)
    canonical = _canonical_readback(key)
    control = _one_synthetic_site(key, canonical)
    assert _readback_problems(control, JOURNAL_READBACK_MATRIX[key]) == []
    script = _render_json_placeholders(canonical, tmp_path)
    spec = _expected_spec(JOURNAL_READBACK_MATRIX[key], tmp_path)
    journal = _write_journal_event(tmp_path, _matching_journal_event(spec))
    assert _run_readback(script, tmp_path).returncode == 0
    journal.unlink()
    assert _run_readback(script, tmp_path).returncode != 0

    mutant = canonical.replace(" --stdin", "", 1)
    assert mutant != canonical
    site = _one_synthetic_site(key, mutant)
    problems = _readback_problems(site, JOURNAL_READBACK_MATRIX[key])
    assert any("non-canonical verify-last invocation" in problem for problem in problems)


def test_json_exact_comparison_is_type_strict(tmp_path, journal_site_map):
    key = ("orchestrate.md", 4)
    spec = _expected_spec(JOURNAL_READBACK_MATRIX[key], tmp_path)
    event = _matching_journal_event(spec)
    assert event["safe_to_retry"] is True
    event["safe_to_retry"] = 1
    _write_journal_event(tmp_path, event)
    script = _render_live_readback(key, journal_site_map, tmp_path)
    result = _run_readback(script, tmp_path)
    assert result.returncode != 0
    assert "safe_to_retry" in result.stderr


def test_split_before_write_discovers_and_validates():
    key = ("orchestrate.md", 3)
    inline = _one_synthetic_site(key, _canonical_readback(key), spelling="direct")
    split = _one_synthetic_site(key, _canonical_readback(key), spelling="split-write")
    assert split.event_type == inline.event_type
    assert _readback_problems(split, JOURNAL_READBACK_MATRIX[key]) == []
    deleted = _one_synthetic_site(key, "", spelling="split-write")
    problems = _readback_problems(deleted, JOURNAL_READBACK_MATRIX[key])
    assert any("missing immediate physical-last-line read-back" in p for p in problems)


def test_split_before_path_discovers_and_validates():
    key = ("orchestrate.md", 3)
    site = _one_synthetic_site(key, _canonical_readback(key), spelling="split-path")
    assert site.event_type == "phase_transition"
    assert _readback_problems(site, JOURNAL_READBACK_MATRIX[key]) == []
    deleted = _one_synthetic_site(key, "", spelling="split-path")
    problems = _readback_problems(deleted, JOURNAL_READBACK_MATRIX[key])
    assert any("missing immediate physical-last-line read-back" in p for p in problems)


def test_split_before_path_corrupt_header_fails_loudly():
    text = (
        "```bash\n"
        "python3 \\\n"
        '  "{plugin_root}/hooks/shared/session_journal.py" write --type commit\n'
        "```\n"
    )
    with pytest.raises(AssertionError, match="unrecognized journal-write/heredoc shape"):
        _parse_journal_sites("orchestrate.md", text)


def test_split_corrupt_header_fails_loudly():
    text = (
        "```bash\n"
        'python3 "{plugin_root}/hooks/shared/session_journal.py" \\\n'
        "  write --type commit\n"
        "```\n"
    )
    with pytest.raises(AssertionError, match="unrecognized journal-write/heredoc shape"):
        _parse_journal_sites("orchestrate.md", text)


def test_read_verbs_are_excluded_from_write_census():
    text = (
        "```bash\n"
        'python3 "$SJ" read --type commit\n'
        'python3 "$SJ" read-last --type commit\n'
        'python3 "$SJ" verify-last --stdin\n'
        'python3 $SJ read --type commit\n'
        'python3 $SJ read-last --type commit\n'
        'python3 $SJ verify-last --stdin\n'
        "```\n"
    )
    assert _parse_journal_sites("orchestrate.md", text) == []


def test_one_extra_split_write_fails_census(journal_site_map):
    key = ("orchestrate.md", 3)
    extra = _one_synthetic_site(key, _canonical_readback(key), spelling="split-write")
    problems = _journal_census_problems([*journal_site_map.values(), extra])
    assert any(f"site count {EXPECTED_JOURNAL_WRITE_TOTAL + 1}," in problem for problem in problems)
    assert any("orchestrate.md" in problem for problem in problems)


@pytest.mark.parametrize(
    "site_key,mutation",
    [
        (("comPACT.md", 2), "unchained-write"),
        (("orchestrate.md", 3), "unchained-write"),
        (("comPACT.md", 2), "no-readback-tail"),
        (("orchestrate.md", 3), "no-readback-tail"),
        (("prune-memory.md", 1), "unchained-write"),
        (("prune-memory.md", 1), "prune-readback-tail"),
    ],
    ids=["direct-write", "SJ-write", "direct-tail", "SJ-tail", "prune-write", "prune-tail"],
)
def test_discarded_exit_code_fails_structure(site_key, mutation):
    """A write or read-back whose exit code the block can discard fails the census."""
    filename, _ordinal = site_key
    spelling = {"comPACT.md": "direct", "orchestrate.md": "variable", "prune-memory.md": "direct"}[filename]
    body = _canonical_readback(site_key)
    control = _one_synthetic_site(site_key, body, spelling=spelling)
    assert _readback_problems(control, JOURNAL_READBACK_MATRIX[site_key]) == []
    event_type = JOURNAL_READBACK_MATRIX[site_key][0]
    if mutation == "unchained-write":
        text = _synthetic_command_text(
            [(event_type, body)], spelling=spelling, write_tail="", write_guard=""
        )
        site = _parse_journal_sites(filename, text)[0]
        expected = "write exit code is discarded"
    else:
        if mutation == "no-readback-tail":
            mutated = body.replace(" " + _readback_tail(filename), "", 1)
        else:
            mutated = body.replace(
                "verify-last --stdin <<'JSON'",
                "verify-last --stdin <<'JSON' " + _readback_tail(filename),
                1,
            )
        assert mutated != body
        site = _one_synthetic_site(site_key, mutated, spelling=spelling)
        expected = "read-back failure does not fail the block"
    problems = _readback_problems(site, JOURNAL_READBACK_MATRIX[site_key])
    assert any(expected in problem for problem in problems), problems


def test_sj_block_readback_must_reuse_sj():
    """Where the write uses "$SJ", the read-back reuses it rather than the full path."""
    key = ("orchestrate.md", 3)
    control = _one_synthetic_site(key, _canonical_readback(key), spelling="variable")
    assert _readback_problems(control, JOURNAL_READBACK_MATRIX[key]) == []
    event_type = JOURNAL_READBACK_MATRIX[key][0]
    full_path_text = _synthetic_command_text(
        [(event_type, _canonical_readback(key))], spelling="variable"
    ).replace('"$SJ" verify-last', '"{plugin_root}/hooks/shared/session_journal.py" verify-last')
    site = _parse_journal_sites("orchestrate.md", full_path_text)[0]
    problems = _readback_problems(site, JOURNAL_READBACK_MATRIX[key])
    assert any("does not match writer" in problem for problem in problems), problems


@pytest.mark.parametrize(
    "prefix_line,fence",
    [
        ('PYTHONUTF8=1 python3 "{plugin_root}/hooks/shared/session_journal.py" write \\', "bash"),
        ('if python3 "{plugin_root}/hooks/shared/session_journal.py" write \\', "bash"),
        ('python3 "{plugin_root}/hooks/shared/session_journal.py" write \\', "console"),
        ('$ python3 "{plugin_root}/hooks/shared/session_journal.py" write \\', "console"),
    ],
    ids=["env-prefix", "if-prefix", "console-fence", "console-prompt"],
)
def test_write_census_finds_alternative_shapes(prefix_line, fence):
    """A write in a valid alternative shape is censused, so a missing read-back fails."""
    key = ("orchestrate.md", 3)
    text = (
        f"```{fence}\n"
        f"{prefix_line}\n"
        "  --type phase_transition --session-dir '{session_dir}' --stdin <<'JSON' &&\n"
        '{"phase": "{PHASE}", "status": "completed", "skip_reason": "", "metadata": {}}\n'
        "JSON\n"
        "```\n"
    )
    sites = _parse_journal_sites("orchestrate.md", text)
    assert len(sites) == 1
    assert sites[0].event_type == "phase_transition"
    problems = _readback_problems(sites[0], JOURNAL_READBACK_MATRIX[key])
    assert any("missing immediate physical-last-line read-back" in p for p in problems)


def _render_live_site(site_key, journal_site_map, session_dir, payload_text):
    """Render the literal write header, a chosen payload and the literal read-back."""
    site = journal_site_map[site_key]
    block = _parse_readback_block(site)
    replacements = _writer_replacements(site.payload, block["spec_text"])
    readback = _render_json_placeholders(
        block["literal"], session_dir, {"{session_dir}": str(session_dir), **replacements}
    )
    header = _render_json_placeholders(site.write_block, session_dir, replacements)
    sj = f'SJ="{COMMANDS_DIR.parent}/hooks/shared/session_journal.py"'
    return "\n".join([sj, header, payload_text, "JSON", readback]) + "\n", site


def _journal_lines(session_dir):
    journal = Path(session_dir) / "session-journal.jsonl"
    return journal.read_text(encoding="utf-8").splitlines() if journal.exists() else []


@pytest.mark.parametrize(
    "site_key",
    list(JOURNAL_READBACK_MATRIX),
    ids=[f"{filename}#{ordinal}" for filename, ordinal in JOURNAL_READBACK_MATRIX],
)
def test_failed_write_fails_block_despite_stale_matching_event(
    site_key, tmp_path, journal_site_map
):
    """A write that fails cannot be covered by an earlier event with the same keys.

    Runs without `set -e`, as an agent may run a single fence. Standard sites
    must exit non-zero; prune-memory must report the failure, skip its
    read-back and continue. The unguarded control proves the stale event would
    otherwise satisfy the read-back.
    """
    site = journal_site_map[site_key]
    is_prune = site.filename == "prune-memory.md"
    replacements = _writer_replacements(site.payload, _parse_readback_block(site)["spec_text"])
    payload_text = _render_write_payload(site.payload, tmp_path, replacements)
    json.loads(payload_text)

    good, _ = _render_live_site(site_key, journal_site_map, tmp_path, payload_text)
    result = _run_readback(good + "echo BLOCK-CONTINUED\n", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "FAILED]" not in result.stderr
    assert len(_journal_lines(tmp_path)) == 1

    broken_payload = payload_text + '"'
    with pytest.raises(json.JSONDecodeError):
        json.loads(broken_payload)
    broken, _ = _render_live_site(site_key, journal_site_map, tmp_path, broken_payload)
    result = _run_readback(broken + "echo BLOCK-CONTINUED\n", tmp_path)
    assert "[JOURNAL WRITE FAILED]" in result.stderr, result.stderr
    assert "Journal read-back failed" not in result.stderr
    assert len(_journal_lines(tmp_path)) == 1
    if is_prune:
        assert result.returncode == 0, result.stderr
        assert "BLOCK-CONTINUED" in result.stdout
    else:
        assert result.returncode != 0, f"{site_key}: failed write passed: {result.stderr}"
        assert "BLOCK-CONTINUED" not in result.stdout

    if is_prune:
        unguarded = broken.replace("if ! python3", "python3", 1).replace(
            "\nthen\n" + _PRUNE_WRITE_FAILED + "\nelif ! ", "\nif ! ", 1
        )
    else:
        unguarded = broken.replace("<<'JSON' &&\n", "<<'JSON'\n", 1)
    assert unguarded != broken
    control = _run_readback(unguarded, tmp_path)
    assert control.returncode == 0 and "FAILED]" not in control.stderr, (
        f"{site_key}: stale event no longer satisfies the read-back, so this arm "
        f"cannot show the guard matters: {control.stderr}"
    )
    assert json.loads(_journal_lines(tmp_path)[-1])["type"] == site.event_type


_READBACK_RECOVERY = (
    "If a journal block fails at a write or its read-back, read the last few "
    "lines of `{session_dir}/session-journal.jsonl`: if the expected event is there, "
    "the write landed, so do not write it again; otherwise re-run only that write "
    "and its read-back, once. Then run, in order, each write that follows it in "
    "the block, each with its read-back."
)


@pytest.mark.parametrize("filename", sorted(EXPECTED_JOURNAL_WRITE_COUNTS))
def test_each_journal_command_states_readback_recovery_once(filename):
    """Every file with a read-back tells the agent what to do when it fails, once."""
    text = " ".join((COMMANDS_DIR / filename).read_text(encoding="utf-8").split())
    assert text.count(_READBACK_RECOVERY) == 1, f"{filename}: read-back recovery instruction count"


class TestInstructionProseNeverRunsThroughClaudePluginRoot:
    """The Bash tool does not receive CLAUDE_PLUGIN_ROOT, so a command an agent
    runs through it resolves to /scripts/... and fails; instruction prose uses
    the {plugin_root} session placeholder instead. Hook subprocesses do
    receive the variable, so hooks/ is outside this scan."""

    SCAN_DIRS = ("agents", "commands", "protocols", "skills")
    ENV_FORM_RE = re.compile(r"\$\{?CLAUDE_PLUGIN_ROOT\b")

    def _population(self):
        paths = []
        for subdir in self.SCAN_DIRS:
            paths.extend(
                p for p in _shipped_population(f"{COMMANDS_DIR.parent.name}/{subdir}")
                if p.suffix == ".md"
            )
        return paths

    def test_scan_reaches_the_command_files(self):
        names = {p.relative_to(COMMANDS_DIR.parent).as_posix() for p in self._population()}
        assert {"commands/prune-memory.md", "commands/telegram-setup.md"} <= names, sorted(names)[:20]

    def test_no_instruction_file_names_the_env_form(self):
        offenders = [
            f"{p.relative_to(COMMANDS_DIR.parent).as_posix()}:{n}: {line.strip()}"
            for p in self._population()
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
            if self.ENV_FORM_RE.search(line)
        ]
        assert not offenders, (
            "instruction prose runs a command through CLAUDE_PLUGIN_ROOT, which the "
            "Bash tool does not receive; use {plugin_root}:\n  " + "\n  ".join(offenders)
        )

    def test_journal_census_rejects_the_env_form(self):
        key = ("prune-memory.md", 1)
        text = _synthetic_command_text(
            [(JOURNAL_READBACK_MATRIX[key][0], _canonical_readback(key))],
            write_tail=_expected_write_tail("prune-memory.md"),
            write_guard=_expected_write_guard("prune-memory.md"),
        )
        control = _parse_journal_sites("prune-memory.md", text)[0]
        assert _readback_problems(control, JOURNAL_READBACK_MATRIX[key]) == []
        mutated = text.replace("{plugin_root}", "${CLAUDE_PLUGIN_ROOT}")
        assert mutated != text
        site = _parse_journal_sites("prune-memory.md", mutated)[0]
        problems = _readback_problems(site, JOURNAL_READBACK_MATRIX[key])
        assert any("non-canonical" in p for p in problems), problems
