"""
Tests for skills/ directory structural validation.

Tests cover:
1. All expected skill directories exist
2. Each skill has a SKILL.md file
3. SKILL.md has valid YAML frontmatter with required fields
4. Skill names and descriptions are present
5. SKILL.md body contains substantive content
6. The retired memory_saved flag stays absent from every tracked Markdown
   file across the six LLM-loaded instruction surfaces (strict token ban
   over normalized text, per-surface file control, real temporary-Git
   self-tests)
"""
import ast
import html
import os
import re
import shutil
import subprocess
import unicodedata
from html.entities import html5
from pathlib import Path

import pytest

from fixtures.tracked_files import LLM_LOADED_DIRECTORY_NAMES, SURFACE_GLOBS
from fixtures.tracked_files import _git as _shared_git
from fixtures.tracked_files import tracked_files as _shared_tracked_files
from helpers import parse_frontmatter
from test_peer_review_cold_lane_pin import FORWARD_POINTER

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = PLUGIN_ROOT / "skills"
REPO_ROOT = PLUGIN_ROOT.parent


def _tracked_files(repo_root, relative_dir, pattern=None):
    """Keep deleted index entries visible to the structural skill-directory oracle.

    Content consumers use ``_collection_population`` (keep_deleted false) so a
    deleted SKILL.md is reported once by name, not raised through every read.
    """
    return _shared_tracked_files(
        repo_root, relative_dir, pattern, keep_deleted=True
    )


def _collection_population(relative_dir, pattern):
    """A collection-time population, derived from the plugin directory's own name.

    A CONTENT consumer: deleted index entries are dropped (``keep_deleted``
    false), because collection-time readers open each file. Keeping a deleted
    entry here turns a local deletion into FileNotFoundError from every
    parametrized case instead of the named structural failure.

    The name is read rather than hardcoded because an installed plugin cache
    places the plugin under a version directory, where a literal
    ``pact-plugin/`` prefix matches nothing. A slim install that omits
    the artifact skips this module by name instead of aborting collection; a
    dev checkout whose population is empty still fails loudly.

    Only the helper's empty-population shape is a layout omission. Its
    fail-closed refusals (unavailable git, an unsafe root) fail in every
    layout rather than skipping as though the artifact were absent.

    ``relative_dir`` may name several directories. Each is asked on its own
    and the answers are returned sorted and without duplicates, so a
    directory that answers nothing is refused as it would be alone, never
    left out of the population.
    """
    try:
        if isinstance(relative_dir, str):
            return _shared_tracked_files(REPO_ROOT, relative_dir, pattern)
        return sorted({
            path
            for directory in relative_dir
            for path in _shared_tracked_files(REPO_ROOT, directory, pattern)
        })
    except AssertionError as exc:
        if "empty tracked population" not in str(exc):
            raise
        if PLUGIN_ROOT.name == "pact-plugin":
            raise
        # The refusal names the one directory that answered nothing; the
        # request may name six.
        pytest.skip(
            f"installed layout {PLUGIN_ROOT}: {exc}; "
            "the structural claims are about the dev checkout",
            allow_module_level=True,
        )


def _tracked_skill_dirs(plugin_root):
    """Return every tracked top-level skill directory, even without SKILL.md."""
    plugin_root = Path(plugin_root)
    files = _tracked_files(plugin_root.parent, f"{plugin_root.name}/skills")
    skills_dir = plugin_root / "skills"
    known = skills_dir / "pact-team-registration" / "SKILL.md"
    assert known in files
    directories = set()
    for path in files:
        relative = path.relative_to(skills_dir)
        if len(relative.parts) > 1:
            directories.add(skills_dir / relative.parts[0])
    return sorted(directories)


EXPECTED_SKILLS = {
    "pact-agent-teams",
    "pact-architecture-patterns",
    "pact-teachback",
    "pact-coding-standards",
    "pact-handoff-harvest",
    "pact-memory",
    "pact-prepare-research",
    "pact-security-patterns",
    "pact-team-registration",
    "pact-testing-strategies",
    "request-more-context",
    "worktree-cleanup",
    "worktree-setup",
}

# n8n skills are optional but expected
N8N_SKILLS = {
    "n8n-code-javascript",
    "n8n-code-python",
    "n8n-expression-syntax",
    "n8n-mcp-tools-expert",
    "n8n-node-configuration",
    "n8n-validation-expert",
    "n8n-workflow-patterns",
}


@pytest.fixture
def skill_dirs():
    """Get every tracked skill directory, including incomplete skills."""
    return _tracked_skill_dirs(PLUGIN_ROOT)


class TestSkillDirectoriesExist:
    def test_skills_directory_exists(self):
        assert SKILLS_DIR.is_dir()

    def test_core_skills_present(self, skill_dirs):
        names = {d.name for d in skill_dirs}
        for expected in EXPECTED_SKILLS:
            assert expected in names, f"Missing skill: {expected}"


class TestSkillMdFiles:
    def test_each_skill_has_skill_md(self, skill_dirs):
        for d in skill_dirs:
            skill_md = d / "SKILL.md"
            assert skill_md.is_file(), f"{d.name}/ missing SKILL.md"

    def test_skill_md_has_frontmatter(self, skill_dirs):
        for d in skill_dirs:
            skill_md = d / "SKILL.md"
            if not skill_md.is_file():
                continue
            text = skill_md.read_text(encoding="utf-8")
            assert text.startswith("---"), f"{d.name}/SKILL.md missing frontmatter"

    def test_frontmatter_has_name(self, skill_dirs):
        for d in skill_dirs:
            skill_md = d / "SKILL.md"
            if not skill_md.is_file():
                continue
            text = skill_md.read_text(encoding="utf-8")
            fm = parse_frontmatter(text)
            if fm is None:
                continue
            assert "name" in fm, f"{d.name}/SKILL.md missing name"

    def test_frontmatter_has_description(self, skill_dirs):
        for d in skill_dirs:
            skill_md = d / "SKILL.md"
            if not skill_md.is_file():
                continue
            text = skill_md.read_text(encoding="utf-8")
            fm = parse_frontmatter(text)
            if fm is None:
                continue
            assert "description" in fm, f"{d.name}/SKILL.md missing description"

    def test_skill_md_has_substantive_body(self, skill_dirs):
        for d in skill_dirs:
            skill_md = d / "SKILL.md"
            if not skill_md.is_file():
                continue
            text = skill_md.read_text(encoding="utf-8")
            _, _, body = text.partition("---")
            _, _, body = body.partition("---")
            assert len(body.strip()) > 100, f"{d.name}/SKILL.md body too short"


class TestPreResponseChannelCheckGate:
    """Both pact-agent-teams (teammate-side) and pact-orchestrator agent body
    (lead-side) carry the Pre-Response Channel Check gate (issue family:
    instruction-surface-leak).

    Under v4.0.0 the lead-side gate is in agents/pact-orchestrator.md
    (the orchestrator persona delivered via --agent flag); the teammate-side
    gate is in pact-agent-teams/SKILL.md.
    """

    AGENT_TEAMS_PATH = SKILLS_DIR / "pact-agent-teams" / "SKILL.md"
    ORCHESTRATION_PATH = (
        SKILLS_DIR.parent / "agents" / "pact-orchestrator.md"
    )

    INVARIANT_HEADER = "Pre-Response Channel Check"
    INVARIANT_USER_ADDRESSEE = "Addressee is **user**"
    INVARIANT_AGENT_ADDRESSEE = "Addressee is **team-lead or teammate**"
    INVARIANT_BOTH_ADDRESSEE = "Addressee is **both**"
    INVARIANT_FORMAT_CUE = "Format-cue hijack"
    INVARIANT_CANDOR = "Candor-question"
    INVARIANT_SENDMESSAGE_REQUIRED = "SendMessage is REQUIRED"
    INVARIANT_PLAIN_TEXT_INVISIBLE = "Plain text is invisible to other agents"
    INVARIANT_CHOOSE_BOTH_FALLBACK = "If you are unsure who the addressee is, choose **both**"
    # Teammate-side (pact-agent-teams/SKILL.md) is two levels deep; lead-side
    # (agents/pact-orchestrator.md) is one level deep — pin separate link
    # paths per surface.
    TEAMMATE_CHARTER_LINK = "../../protocols/pact-communication-charter.md#pre-send-self-check"
    LEAD_CHARTER_LINK = "../protocols/pact-communication-charter.md"
    LEAD_GRAY_AREA_PHRASE = "Lead-side gray-area trap"
    TEAMMATE_GRAY_AREA_PHRASE = "Teammate-side gray-area trap"

    @staticmethod
    def _gate_text(path):
        """Read with backticks stripped: gate phrases pin WORDS, not tool-
        name rendering (instruction-prose backtick convention)."""
        return path.read_text(encoding="utf-8").replace("`", "")

    def test_teammate_side_has_gate(self):
        text = self._gate_text(self.AGENT_TEAMS_PATH)
        for phrase in (
            self.INVARIANT_HEADER,
            self.INVARIANT_USER_ADDRESSEE,
            self.INVARIANT_AGENT_ADDRESSEE,
            self.INVARIANT_BOTH_ADDRESSEE,
            self.INVARIANT_FORMAT_CUE,
            self.INVARIANT_CANDOR,
            self.INVARIANT_SENDMESSAGE_REQUIRED,
            self.INVARIANT_PLAIN_TEXT_INVISIBLE,
            self.INVARIANT_CHOOSE_BOTH_FALLBACK,
            self.TEAMMATE_CHARTER_LINK,
        ):
            assert phrase in text, f"pact-agent-teams missing gate phrase: {phrase!r}"

    def test_lead_side_has_gate(self):
        text = self._gate_text(self.ORCHESTRATION_PATH)
        for phrase in (
            self.INVARIANT_HEADER,
            self.INVARIANT_USER_ADDRESSEE,
            self.INVARIANT_AGENT_ADDRESSEE,
            self.INVARIANT_BOTH_ADDRESSEE,
            self.INVARIANT_FORMAT_CUE,
            self.INVARIANT_CANDOR,
            self.INVARIANT_SENDMESSAGE_REQUIRED,
            self.INVARIANT_PLAIN_TEXT_INVISIBLE,
            self.INVARIANT_CHOOSE_BOTH_FALLBACK,
            self.LEAD_CHARTER_LINK,
        ):
            assert phrase in text, f"orchestrator agent body missing gate phrase: {phrase!r}"

    def test_lead_side_has_gray_area_addendum(self):
        text = self.ORCHESTRATION_PATH.read_text(encoding="utf-8")
        assert self.LEAD_GRAY_AREA_PHRASE in text, (
            "orchestration must include the lead-side gray-area trap addendum"
        )

    def test_teammate_side_does_not_have_lead_addendum(self):
        text = self.AGENT_TEAMS_PATH.read_text(encoding="utf-8")
        assert self.LEAD_GRAY_AREA_PHRASE not in text, (
            "lead-side gray-area trap belongs only in orchestration/SKILL.md"
        )

    def test_teammate_side_has_gray_area_addendum(self):
        text = self.AGENT_TEAMS_PATH.read_text(encoding="utf-8")
        assert self.TEAMMATE_GRAY_AREA_PHRASE in text, (
            "pact-agent-teams must include the teammate-side gray-area trap addendum"
        )

    def test_lead_side_does_not_have_teammate_addendum(self):
        text = self.ORCHESTRATION_PATH.read_text(encoding="utf-8")
        assert self.TEAMMATE_GRAY_AREA_PHRASE not in text, (
            "teammate-side gray-area trap belongs only in pact-agent-teams/SKILL.md"
        )

    def test_teammate_gate_appears_before_on_start(self):
        teammate = self.AGENT_TEAMS_PATH.read_text(encoding="utf-8")
        assert teammate.index("## Pre-Response Channel Check") < teammate.index("## On Start"), \
            "pact-agent-teams: gate must appear before On Start"

    def test_lead_gate_appears_before_communication(self):
        lead = self.ORCHESTRATION_PATH.read_text(encoding="utf-8")
        # Architect's §1-§13 numbered hierarchy: Pre-Response Channel Check
        # is §1; Communication is §7 (post #628 §2 Session-Start Ritual
        # insertion + §2-§12 → §3-§13 renumber). The pre-response gate
        # must precede the Communication section so the agent reads the
        # channel-check rules before reading the SendMessage discipline.
        assert lead.index("## 1. Pre-Response Channel Check") < lead.index("## 7. Communication"), \
            "pact-orchestrator agent body: Pre-Response Channel Check (§1) must appear before Communication (§7)"


def _skill_file_population():
    """The tracked SKILL.md population the collection-time constants read."""
    return _collection_population(f"{PLUGIN_ROOT.name}/skills", "*/SKILL.md")


def _pact_agent_file_population():
    """The tracked pact-*.md agent population the constants read."""
    return _collection_population(f"{PLUGIN_ROOT.name}/agents", "pact-*.md")


_ALL_SKILL_FILES = _skill_file_population()


# =============================================================================
# F20 — pact-*.md agent files must declare pact-agent-teams in skills frontmatter
# =============================================================================

# Per architect §6 / §7(b)+(f), every spawned PACT teammate must preload the
# pact-agent-teams skill so the team-protocol body is in the agent's context
# at first turn. pact-orchestrator is delivered via `claude --agent` rather
# than spawned, so its frontmatter shape differs (no `skills:` block) and is
# carved out.
PACT_AGENTS_DIR = SKILLS_DIR.parent / "agents"
F20_CARVE_OUT_FILES = frozenset({"pact-orchestrator"})
_PACT_AGENT_FILES = _pact_agent_file_population()


def test_collection_time_populations_have_known_members():
    assert SKILLS_DIR / "pact-team-registration" / "SKILL.md" in _ALL_SKILL_FILES
    assert PACT_AGENTS_DIR / "pact-devops-engineer.md" in _PACT_AGENT_FILES


def test_collection_population_builders_exclude_untracked_files(
        tmp_path, monkeypatch):
    """The BUILDERS behind the module constants must read the git index.

    Reverting either builder to ``sorted(SKILLS_DIR.glob(...))`` keeps every
    helper arm green; this arm drives the builders and reddens, because a
    valid-shaped untracked file then joins the collection-time population.
    """
    repo = tmp_path / "repo"
    plugin = repo / "pact-plugin"
    skills = plugin / "skills"
    skill = skills / "pact-team-registration" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: pact-team-registration\n---\n", encoding="utf-8")
    agent = plugin / "agents" / "pact-devops-engineer.md"
    agent.parent.mkdir(parents=True)
    agent.write_text("---\nname: pact-devops-engineer\n---\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "--", "pact-plugin"], cwd=repo, check=True)
    probe_skill = skills / "000_untracked_probe" / "SKILL.md"
    probe_skill.parent.mkdir()
    probe_skill.write_text(skill.read_text(encoding="utf-8"), encoding="utf-8")
    probe_agent = plugin / "agents" / "pact-000-probe.md"
    probe_agent.write_text(agent.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setitem(globals(), "REPO_ROOT", repo)
    monkeypatch.setitem(globals(), "PLUGIN_ROOT", plugin)
    monkeypatch.setitem(globals(), "SKILLS_DIR", skills)
    monkeypatch.setitem(globals(), "PACT_AGENTS_DIR", plugin / "agents")

    skill_files = _skill_file_population()
    assert skill in skill_files
    assert probe_skill not in skill_files, (
        f"untracked {probe_skill} joined the collection-time skill population")

    agent_files = _pact_agent_file_population()
    assert agent in agent_files
    assert probe_agent not in agent_files, (
        f"untracked {probe_agent} joined the collection-time agent population")


def test_collection_constants_are_built_from_their_builders():
    """AST pin: the constants may not bypass the builders.

    A constant rebound to ``sorted(SKILLS_DIR.glob(...))`` is invisible to any
    runtime arm in a clean checkout, because the two populations are identical
    until an untracked file exists. This pin reads the module's own assignment
    nodes, so the assertion text cannot satisfy the pattern it searches for.
    """
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    assigned = {
        target.id: node.value.func.id
        for node in tree.body if isinstance(node, ast.Assign)
        for target in node.targets if isinstance(target, ast.Name)
        if isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
    }
    assert assigned.get("_ALL_SKILL_FILES") == "_skill_file_population"
    assert assigned.get("_PACT_AGENT_FILES") == "_pact_agent_file_population"


def test_deleted_tracked_skill_md_is_named_by_the_structural_oracle(
        tmp_path, monkeypatch):
    """Deletion: content populations drop the entry, the structural one names it.

    With ``keep_deleted=True`` on the content population, deleting one tracked
    SKILL.md makes every parametrized case raise FileNotFoundError. The
    structural oracle keeps the directory and reports the one named failure.
    """
    repo = tmp_path / "repo"
    plugin = repo / "pact-plugin"
    skills = plugin / "skills"
    known = skills / "pact-team-registration" / "SKILL.md"
    known.parent.mkdir(parents=True)
    known.write_text("---\nname: pact-team-registration\n---\n", encoding="utf-8")
    doomed = skills / "pact-teachback" / "SKILL.md"
    doomed.parent.mkdir()
    doomed.write_text("---\nname: pact-teachback\n---\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "--", "pact-plugin"], cwd=repo, check=True)
    doomed.unlink()  # the index entry stays; the disk entry is gone

    monkeypatch.setitem(globals(), "REPO_ROOT", repo)
    monkeypatch.setitem(globals(), "PLUGIN_ROOT", plugin)
    monkeypatch.setitem(globals(), "SKILLS_DIR", skills)

    content = _skill_file_population()
    assert doomed not in content, (
        "the deleted tracked SKILL.md stayed in the content population; every "
        "parametrized case would raise FileNotFoundError")

    directories = _tracked_skill_dirs(plugin)
    assert doomed.parent in directories, (
        "the structural population dropped a tracked skill directory whose "
        "SKILL.md is deleted; the named missing-SKILL.md failure would vanish")
    with pytest.raises(AssertionError, match=r"pact-teachback/ missing SKILL.md"):
        TestSkillMdFiles().test_each_skill_has_skill_md(directories)


class TestTrackedSkillPopulation:
    @staticmethod
    def _git(root, *args):
        subprocess.run(
            ["git", *args], cwd=root, capture_output=True, check=True
        )

    def test_untracked_is_invisible_and_tracked_deletion_stays(self, tmp_path):
        skills = tmp_path / "pact-plugin" / "skills"
        tracked = skills / "pact-team-registration" / "SKILL.md"
        tracked.parent.mkdir(parents=True)
        tracked.write_text("tracked\n", encoding="utf-8")
        self._git(tmp_path, "init", "-q")
        self._git(tmp_path, "add", "-A")
        untracked = skills / "000_untracked_probe" / "SKILL.md"
        untracked.parent.mkdir()
        untracked.write_text("untracked\n", encoding="utf-8")

        files = _tracked_files(tmp_path, "pact-plugin/skills", "*/SKILL.md")
        assert tracked in files
        assert untracked not in files

        tracked.unlink()
        assert tracked in _tracked_files(
            tmp_path, "pact-plugin/skills", "*/SKILL.md"
        )

    def test_layout_guard_classifies_by_failure_shape(
            self, tmp_path, monkeypatch):
        """Outside the dev checkout, only an EMPTY population is a layout gap.

        The helper's fail-closed refusals are failures in every layout; a
        blanket catch would relabel broken git as an installed layout that
        ships no skills. The skip must name the layout omission, and the
        refusal must surface with its own message.
        """
        install = tmp_path / "PACT" / "installed"
        skills = install / "skills"
        skills.mkdir(parents=True)
        (skills / "untracked").mkdir()
        (skills / "untracked" / "SKILL.md").write_text(
            "untracked\n", encoding="utf-8")
        self._git(tmp_path, "init", "-q")
        monkeypatch.setitem(globals(), "REPO_ROOT", tmp_path)
        monkeypatch.setitem(globals(), "PLUGIN_ROOT", install)

        with pytest.raises(pytest.skip.Exception, match="installed layout"):
            _collection_population(f"{install.name}/skills", "*/SKILL.md")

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
            _collection_population(f"{install.name}/skills", "*/SKILL.md")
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

    def test_layout_skip_names_the_directory_that_is_missing(
            self, tmp_path, monkeypatch):
        """Five of the six instruction directories are tracked and one is not:
        the skip names that one, as the helper's refusal does, and no other.

        It printed the whole list, so a reader was told that agents, commands,
        protocols, reference, skills and templates were all missing.
        """
        install = tmp_path / "PACT" / "installed"
        for name in ("agents", "commands", "protocols", "reference", "skills"):
            (install / name).mkdir(parents=True)
            (install / name / "a.md").write_text("a\n", encoding="utf-8")
        self._git(tmp_path, "init", "-q")
        self._git(tmp_path, "add", "-A")
        # The population asks for "<plugin directory name>/<directory>", a path
        # under the repository root, so the root is the plugin's parent.
        monkeypatch.setitem(globals(), "REPO_ROOT", tmp_path / "PACT")
        monkeypatch.setitem(globals(), "PLUGIN_ROOT", install)

        with pytest.raises(pytest.skip.Exception) as skipped:
            _instruction_surface_population()
        reason = str(skipped.value)
        assert "installed/templates" in reason, reason
        for name in ("agents", "commands", "protocols", "reference", "skills"):
            assert f"installed/{name}" not in reason, reason

    def test_tracked_incomplete_skill_directory_still_fails(self, tmp_path):
        skills = tmp_path / "pact-plugin" / "skills"
        known = skills / "pact-team-registration" / "SKILL.md"
        incomplete = skills / "incomplete-skill" / "README.md"
        known.parent.mkdir(parents=True)
        incomplete.parent.mkdir(parents=True)
        known.write_text("known\n", encoding="utf-8")
        incomplete.write_text("incomplete\n", encoding="utf-8")
        self._git(tmp_path, "init", "-q")
        self._git(tmp_path, "add", "-A")

        directories = _tracked_skill_dirs(tmp_path / "pact-plugin")
        assert incomplete.parent in directories
        with pytest.raises(AssertionError, match="incomplete-skill/ missing SKILL.md"):
            TestSkillMdFiles().test_each_skill_has_skill_md(directories)

    def test_gitless_fallback_is_nonempty_or_loud(self, tmp_path):
        skills = tmp_path / "pact-plugin" / "skills"
        tracked = skills / "pact-team-registration" / "SKILL.md"
        tracked.parent.mkdir(parents=True)
        tracked.write_text("exported\n", encoding="utf-8")
        assert tracked in _tracked_files(
            tmp_path, "pact-plugin/skills", "*/SKILL.md"
        )

        with pytest.raises(AssertionError, match="empty tracked population"):
            _tracked_files(tmp_path, "pact-plugin/agents", "pact-*.md")


def test_skill_dirs_fixture_excludes_untracked_skill_directories(
        tmp_path, monkeypatch, request):
    """The FIXTURE, not only the helper, must read the git index.

    Reverting ``skill_dirs`` to ``[d for d in SKILLS_DIR.iterdir() if d.is_dir()]``
    keeps every helper arm green; this arm resolves the fixture itself and
    reddens, because a valid-shaped untracked skill directory then joins it.
    """
    repo = tmp_path / "repo"
    skills = repo / "pact-plugin" / "skills"
    known = skills / "pact-team-registration" / "SKILL.md"
    known.parent.mkdir(parents=True)
    known.write_text(
        "---\nname: pact-team-registration\ndescription: known\n---\n",
        encoding="utf-8",
    )
    probe = skills / "000-untracked-probe"
    probe.mkdir()
    (probe / "SKILL.md").write_text(known.read_text(encoding="utf-8"), encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(
        ["git", "add", "--", "pact-plugin/skills/pact-team-registration/SKILL.md"],
        cwd=repo, check=True,
    )
    monkeypatch.setitem(globals(), "PLUGIN_ROOT", repo / "pact-plugin")
    monkeypatch.setitem(globals(), "SKILLS_DIR", skills)

    directories = request.getfixturevalue("skill_dirs")

    assert known.parent in directories
    assert probe not in directories, (
        "an untracked skill directory joined the shipped population; "
        "skill_dirs is not reading the git index"
    )


@pytest.mark.parametrize(
    "agent_path",
    _PACT_AGENT_FILES,
    ids=[p.stem for p in _PACT_AGENT_FILES],
)
def test_f20_pact_agent_declares_pact_agent_teams_skill(agent_path):
    """F20 pre-merge audit: each pact-*.md teammate file must list
    `pact-agent-teams` under its skills: frontmatter block. Without the
    skill preload, spawned teammates never see TaskList / SendMessage /
    completion-authority protocol — the original #662 trigger surface.

    Carve-out: pact-orchestrator is delivered via `claude --agent` and has
    no skills: block at all. Documented in F20_CARVE_OUT_FILES.
    """
    if agent_path.stem in F20_CARVE_OUT_FILES:
        pytest.skip(
            f"{agent_path.stem} is carved out from F20 — orchestrator "
            "persona delivered via --agent flag, not spawn"
        )
    text = agent_path.read_text(encoding="utf-8")
    fm = parse_frontmatter(text)
    assert fm is not None, f"{agent_path.name} has no frontmatter"
    skills_value = fm.get("skills", "")
    assert "pact-agent-teams" in skills_value, (
        f"{agent_path.name} skills frontmatter missing pact-agent-teams. "
        "Spawned teammates would lack the team-protocol body — see #662 F20."
    )


class TestNoFirstActionFossilInSkillBodies:
    """Negative-invariant fossilization guard: skill bodies must not contain
    the v3.x FIRST-ACTION + Skill("PACT:teammate-bootstrap") + peer_inject
    delivery-mechanism prose. The mechanism and the bootstrap command were
    deleted; any surviving prose tells spawned teammates to look for content
    delivered by absent machinery.

    Symmetric to TestNoFirstActionFossilInConsumerCommands in
    test_commands_structure.py — that guard scans `commands/`; this one
    scans `skills/**/SKILL.md`. Skill bodies auto-load into every teammate
    spawn via `skills:` frontmatter preload, so a stale-mechanism reference
    here misroutes every teammate.
    """

    FORBIDDEN_FOSSIL_PATTERNS = (
        "YOUR FIRST ACTION (YOU MUST DO THIS IMMEDIATELY)",
        'Skill("PACT:teammate-bootstrap")',
        "Skill('PACT:teammate-bootstrap')",
        "/PACT:teammate-bootstrap",
        "/PACT:bootstrap",
        "peer_inject",
    )

    @pytest.mark.parametrize(
        "skill_path",
        _ALL_SKILL_FILES,
        ids=[p.parent.name for p in _ALL_SKILL_FILES],
    )
    def test_skill_body_has_no_v3x_delivery_fossil(self, skill_path):
        text = skill_path.read_text(encoding="utf-8")
        offenders = [p for p in self.FORBIDDEN_FOSSIL_PATTERNS if p in text]
        assert not offenders, (
            f"{skill_path.relative_to(SKILLS_DIR.parent)} contains v3.x "
            f"delivery-mechanism fossil(s): {offenders}. The bootstrap "
            f"command, peer_inject hook, and FIRST-ACTION prelude were all "
            f"removed; surviving prose describes machinery that no longer "
            f"exists and contradicts the current `skills:` frontmatter "
            f"preload model. Replace with current-state instructions."
        )


# Markdown delimiters the strip step removes. Named once: the characters the
# decoder accepts, the escape set and the strip all read it.
_SEPARATORS = "_-"
_DELIMITERS = "*~`"
# The characters a decoded reference may become. A backslash is not a
# separator, but decoding it matters: the unescape step runs after the
# decoder and consumes it as an escape introducer.
_FOLDABLE = _SEPARATORS + _DELIMITERS + "\\"

# Every code point with the Unicode Dash property, from PropList.txt for
# Unicode 15.0.0 (30 in total). Kept by hand: no standard-library module
# lists the property, and a name heuristic would miss HORIZONTAL BAR. Each
# reads as a hyphen, so each takes the ASCII hyphen's place and the raw,
# named and numeric spellings of a dash are caught alike.
_DASHES = (
    "\u002d",  # HYPHEN-MINUS
    "\u058a",  # ARMENIAN HYPHEN
    "\u05be",  # HEBREW PUNCTUATION MAQAF
    "\u1400",  # CANADIAN SYLLABICS HYPHEN
    "\u1806",  # MONGOLIAN TODO SOFT HYPHEN
    "\u2010",  # HYPHEN
    "\u2011",  # NON-BREAKING HYPHEN
    "\u2012",  # FIGURE DASH
    "\u2013",  # EN DASH
    "\u2014",  # EM DASH
    "\u2015",  # HORIZONTAL BAR
    "\u2053",  # SWUNG DASH
    "\u207b",  # SUPERSCRIPT MINUS
    "\u208b",  # SUBSCRIPT MINUS
    "\u2212",  # MINUS SIGN
    "\u2e17",  # DOUBLE OBLIQUE HYPHEN
    "\u2e1a",  # HYPHEN WITH DIAERESIS
    "\u2e3a",  # TWO-EM DASH
    "\u2e3b",  # THREE-EM DASH
    "\u2e40",  # DOUBLE HYPHEN
    "\u2e5d",  # OBLIQUE HYPHEN
    "\u301c",  # WAVE DASH
    "\u3030",  # WAVY DASH
    "\u30a0",  # KATAKANA-HIRAGANA DOUBLE HYPHEN
    "\ufe31",  # PRESENTATION FORM FOR VERTICAL EM DASH
    "\ufe32",  # PRESENTATION FORM FOR VERTICAL EN DASH
    "\ufe58",  # SMALL EM DASH
    "\ufe63",  # SMALL HYPHEN-MINUS
    "\uff0d",  # FULLWIDTH HYPHEN-MINUS
    "\U00010ead",  # YEZIDI HYPHENATION MARK
)
_FOLD = str.maketrans(dict.fromkeys(_DASHES, "-"))


def _is_dropped(char):
    """True for a control character a reader cannot see. Whitespace controls
    are not dropped: they read as the space they are."""
    return unicodedata.category(char) == "Cc" and not char.isspace()


def _reads_as_kept(char):
    """True for a character that reads as a separator: whitespace, or one
    that is or folds to one of the accepted characters."""
    return char.isspace() or char.translate(_FOLD) in _FOLDABLE


def _decoded_text(decoded):
    """What a reference leaves behind, or ``None`` when it must stay as
    written.

    The keep-rule decides every character of the decoded result, so no list
    of names or characters is needed beside it: a character that reads as a
    separator is kept as it is, a dropped control character is removed, and
    any other character means the whole reference stays as written.
    """
    kept = []
    for char in decoded:
        if _is_dropped(char):
            continue
        if not _reads_as_kept(char):
            return None
        kept.append(char)
    return "".join(kept)


def _foldable_entity(match):
    """Resolve one character reference by the keep-rule.

    ``html.unescape`` resolves the reference by the HTML5 rules, named and
    numeric alike, and returns nothing for the control characters and
    noncharacters browsers strip. A reference that decodes to whitespace
    only is decoded however many characters that takes; one that decodes to
    a stripped control character is removed; one that decodes to any other
    character stays as written.
    """
    reference = match.group(0)
    try:
        decoded = html.unescape(reference)
    except ValueError:
        # a numeric reference past int's digit limit, which raises
        return reference
    kept = _decoded_text(decoded)
    return reference if kept is None else kept


# Every HTML5 name the keep-rule decodes to something other than a
# backslash, read from the standard library's own table. A backslash is an
# escape introducer, so its form carries a separator after it.
_SEPARATOR_NAMES = tuple(
    name[:-1] for name, decoded in sorted(html5.items())
    if name.endswith(";") and "\\" not in decoded and _decoded_text(decoded) == decoded
)


# The census every instruction-surface pin shares: the six LLM-loaded
# directories, named once in the tracked-file fixture. The population below
# reads it.
SURFACE_DIRECTORIES = frozenset(LLM_LOADED_DIRECTORY_NAMES)
_MARKDOWN_SUFFIXES = (".md", ".markdown")

# The six instruction directories as this pin holds them: a literal, not
# the shared census. The census arm, the surface axis and the drift arm are
# each held to it, so a narrowed census reddens this module whether or not
# the surface axis narrows with it.
SIX_LOADED_DIRECTORIES = (
    "agents", "commands", "protocols", "reference", "skills", "templates",
)


def _instruction_surface_population():
    """Every tracked markdown file across the LLM-loaded surfaces.

    The directories come from SURFACE_DIRECTORIES, which the census arm
    holds to the six names; each is asked on its own and the answers joined.
    Built from the collection-time population so an untracked scratch
    file stays invisible and the installed-layout skip behavior matches the
    rest of the module.
    """
    directories = [
        f"{PLUGIN_ROOT.name}/{surface}" for surface in sorted(SURFACE_DIRECTORIES)
    ]
    files = _collection_population(directories, "**")
    return [p for p in files if p.suffix.lower() in _MARKDOWN_SUFFIXES]


@pytest.fixture(scope="module")
def _seeded_repository(tmp_path_factory):
    """One tracked repository holding the seven surface files, built once.

    Every arm that needs a tracked repository copies this one instead of
    running git init and git add for itself.
    """
    repo = tmp_path_factory.mktemp("seeded") / "repo"
    plugin = repo / "pact-plugin"
    for relative in TestMemorySavedRetiredFromInstructionSurfaces.SURFACE_FILES:
        path = plugin / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("clean\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "--", "pact-plugin"], cwd=repo, check=True)
    return repo


@pytest.fixture
def seeded_plugin(tmp_path, monkeypatch, _seeded_repository):
    """Point the pin at a private copy of the seeded repository.

    Each test gets its own copy, so a file one test writes never reaches the
    next. Copying a seven-file repository costs no subprocess.
    """
    repo = tmp_path / "repo"
    shutil.copytree(_seeded_repository, repo)
    monkeypatch.setitem(globals(), "REPO_ROOT", repo)
    monkeypatch.setitem(globals(), "PLUGIN_ROOT", repo / "pact-plugin")
    return repo / "pact-plugin"


class TestMemorySavedRetiredFromInstructionSurfaces:
    """The memory_saved flag was retired in v4.8.41: zero code readers,
    self-reported, unenforced — the "Confirm Memory Saved" checklist step
    in pact-agent-teams/SKILL.md and the emitter docstring caveat naming
    the flag were both deleted. Nothing else asserted that retirement, so
    a future reintroduction would land unpinned.

    Scoped to six LLM-loaded instruction surfaces (skills/, agents/,
    commands/, protocols/, reference/, templates/ — every tracked
    Markdown file, .md/.markdown/.MD extensions alike): a token an LLM
    loads as instruction re-teaches the retired flag wherever it appears.
    The repo-root CHANGELOG's retirement note legitimately names the flag
    and stays out of scope.

    The rule is a STRICT TOKEN BAN: after normalization, any match of
    "memory[-_ ]*saved" is an offender, with no context test. The
    normalization itself is stated once, at ``_normalize``.

    The cost is deliberate: ordinary English containing "memory saved"
    is an offender too and must be reworded, and the diagnostic says so
    — a retired token must not appear at all in text an LLM loads.

    A tracked file that is not valid UTF-8 is named by the pin rather
    than raising a bare decode error.

    WHAT THIS CANNOT CATCH, stated so that a green is read no wider than
    it is. Outside the scan altogether: files that are not Markdown inside
    the six directories; text that code emits to agents (hooks/, scripts/,
    bin/); and every file outside the six directories, the two READMEs and
    tests/ included. A population narrowed to a subset that
    still retains every surface file is refused here: the surface-file
    control guarantees member presence, and the count guarantees the rest.
    The population must equal, file for file, a second count of the tracked
    Markdown files under the six directories, taken by its own index query
    and not through the fixture's enumeration helpers, and the diagnostic
    names the files that differ. Both read the index rather than the
    directory tree, so an untracked scratch file moves nothing, and both
    read the directory tree of a checkout-free copy nested in a repository
    that tracks nothing under it. Both read the same index, so a checkout
    nested in a repository that tracks only part of it (the PARTIAL-overlap
    boundary of tests/fixtures/tracked_files.py) is not told apart: the
    surface-file control is what catches it there. The six-surface
    enumeration is a curated judgment, named once in that fixture: a new
    instruction-surface directory is not scanned until added to it. A
    census arm holds the shared census to a literal of the six names, a
    structural arm holds the surface axis to the same literal plus the
    nested-recursion member, a drift arm holds the scope census's
    directories to it too, and completeness beyond that is reviewed per
    change rather than machine-checked. Should the shared census and this
    pin's axis be narrowed together, with templates/ gone seven arms fail
    here: the census arm, the axis arm and the drift arm, by design; the
    scan-tail arm and the paragraph-break arm, incidentally, because each
    writes into a directory the seed no longer creates; the missing-directory
    arm's templates case, because it removes one; and the drop arm's
    one-file case, because the seed's index then holds nineteen files and its
    population drops none.

    Inside the Markdown, the decoder resolves a character reference by the
    HTML5 rules and then decides every character of the result, so no list
    of names is kept beside the rule. Whitespace, a dash, underscore,
    hyphen, a Markdown delimiter and a backslash are kept, each dash taking
    the hyphen's place. A control character that is not whitespace is
    dropped, because a reader sees nothing there, and a reference that
    decodes to nothing is removed the same way. Any other character leaves
    the reference as written. Caught between the words is therefore exactly
    what leaves whitespace, a dash or a separator there, or nothing at all;
    a lone backslash is decoded and caught only with a separator after it.

    References that stay as written follow from the rule: a reference to a
    letter, a symbol, a soft hyphen, a zero-width or other invisible
    character, or the replacement character an out-of-range reference
    gives; a numeric reference that is malformed or longer than the integer
    digit limit; a reference without its semicolon; a double-encoded
    reference; and a name that is not an HTML5 reference at all
    (&underbar;, &under;, &NBSP;).

    The rule is checked, not only stated. One arm runs every name in the
    standard library's table and every numeric reference from 0 to 0x10FFF
    through the pin, with hex spellings on a stride of 97 and the range
    above 0x10FFF on a stride of 251, and finds the decoder's output and the
    pin's answer equal to the rule's for each. Above 0x10FFF only the stride
    runs through the pin: no character the rule keeps lies above U+10EAD,
    and the arm asserts that as well. The grammar-level misses are rows
    beside the arm, and the raw text below is pinned as not caught.

    Raw text that stays as written: an invisible character between the
    words (zero-width space or joiner, soft hyphen, BOM, a variation
    selector); a look-alike separator (a combining low line, a fullwidth
    low line); a homoglyph letter; an escaped backslash before a separator;
    markup the strip does not flatten; and percent-encoding. Raw text is
    caught wherever whitespace is involved, non-ASCII whitespace included,
    and wherever a dash is raw, escaped, named or numeric. No general HTML
    or escape decode happens here.
    """

    # One pattern applied to normalized text, with no context test: the
    # separator class accepts underscore, hyphen and space in any run, so
    # an identifier, a hyphenated compound, an ordinary English phrase and
    # a zero-separator run all match the same rule.
    FORBIDDEN_PATTERN = re.compile(r"memory[-_ ]*saved")
    # A backslash before a separator, a delimiter or a line break is an
    # escape; any other backslash stays literal.
    _ESCAPABLE = _SEPARATORS + _DELIMITERS + " \n\r"
    _UNESCAPE = re.compile("\\\\([" + re.escape(_ESCAPABLE) + "])")
    # A name may carry digits (&emsp13;), so the named branch takes them.
    _ENTITY_REFERENCE = re.compile(
        r"&(#(?:[xX][0-9a-fA-F]+|\d+)|[A-Za-z][A-Za-z0-9]*);"
    )
    # A line break, a blank line and another line break: the end of one
    # block of text and the start of the next.
    _PARAGRAPH_BREAK = re.compile(r"\n[^\S\n]*\n")
    # The ONE surface axis: one tracked file per surface, plus the
    # nested-recursion member. Both the real-run control and every reject
    # arm read this constant; a narrower axis would leave whole directories
    # unscanned without any arm noticing. SIX_LOADED_DIRECTORIES is the
    # curated judgment the axis is checked against, independent of the
    # paths themselves.
    SURFACE_FILES = (
        "skills/pact-agent-teams/SKILL.md",
        "skills/pact-testing-strategies/references/test-pyramid.md",
        "agents/pact-orchestrator.md",
        "commands/orchestrate.md",
        "protocols/pact-protocols.md",
        "reference/config.md",
        "templates/environment-model.md",
    )
    # Spelling forms the normalization must fold into the banned token. Each
    # is seeded verbatim on all seven surfaces by the reject arm; a
    # normalization step that goes missing reds the forms it owns. The HTML5
    # names are generated from the standard library's table.
    PROHIBITED_FORMS = (
        "memory_saved",
        "memorySaved",
        "memory-saved",
        "memory saved",
        "memory\nsaved",
        "memory  saved",
        "memory\tsaved",
        "memory**_**saved",
        "memory`-`saved",
        "`memory_saved`",
        "**memory-saved**",
        "MEMORY_SAVED",
        "memory_\nsaved",
        "memory\n_saved",
        "memory  _  saved",
        "memory-\nsaved",
        "memory\n-saved",
        "memory__saved",
        "memory--saved",
        r"memory\_saved",
        r"memory\-saved",
        r"memory\*saved",
        r"memory\*\*saved",
        "memory\\`saved",
        "memory&#95;saved",
        "memory&#x2d;saved",
        "memory&#X2D;saved",
        "memory&#32;saved",
        "memory&#42;saved",
        "memory&#x2A;saved",
        "memory&#96;saved",
        "memory&#x60;saved",
        "memory&#126;saved",
        "memory&#9;saved",
        "memory&#10;saved",
        "memory&#13;saved",
        "memory&#160;saved",
        "memory&#8194;saved",
        "memory&#92;_saved",
        "memory&bsol;_saved",
        "memory&#92;&#95;saved",
        "memory&#92;~saved",
        r"memory\ saved",
        r"memory\~saved",
        "memory\\\nsaved",
        "memory\\\r\nsaved",
        r"memory\&#95;saved",
        "`memory saved`",
        "`memory *saved*`",
        "`memory **saved**`",
        "`memory ~~saved~~`",
        "memorysaved",
        "memory** **saved",
        # A dash takes the hyphen's place: raw, after a backslash, and as
        # the numeric reference the HTML5 rules remap from a Windows-1252
        # byte (151 is an em dash there)
        "memory\u2013saved",
        "memory\u2014saved",
        "memory\u2212saved",
        "memory\uff0dsaved",
        "memory&#151;saved",
        "memory\\\u2014saved",
        # A control character between the words reads as nothing: the
        # reference is removed and the words close up
        "memory&#11;saved",
        "memory&#129;saved",
        *(f"memory&{name};saved" for name in _SEPARATOR_NAMES),
    )

    def test_population_covers_every_surface_and_nested_skill_markdown(
            self, seeded_plugin):
        (seeded_plugin / "skills" / "untracked.md").write_text("memory_saved\n")

        assert {
            path.relative_to(seeded_plugin).as_posix()
            for path in _instruction_surface_population()
        } == set(self.SURFACE_FILES)

    def test_pin_rejects_case_and_markdown_extension_variants(
            self, seeded_plugin):
        """Uppercase and .markdown extensions are Markdown instruction files
        too; the population must not let them silently escape the pin."""
        (seeded_plugin / "skills" / "GUIDE.MD").write_text("memory_saved\n")
        (seeded_plugin / "agents" / "NOTES.markdown").write_text("memory-saved\n")
        subprocess.run(
            ["git", "add", "--", "pact-plugin/skills/GUIDE.MD",
             "pact-plugin/agents/NOTES.markdown"],
            cwd=seeded_plugin.parent, check=True,
        )

        with pytest.raises(AssertionError) as exc_info:
            self.test_no_memory_saved_in_any_llm_loaded_surface()
        message = str(exc_info.value)
        assert "pact-plugin/skills/GUIDE.MD" in message
        assert "pact-plugin/agents/NOTES.markdown" in message

    @classmethod
    def _decode_references(cls, text):
        """Resolve character references on the raw text."""
        return cls._ENTITY_REFERENCE.sub(_foldable_entity, text)

    @classmethod
    def _unescape(cls, text):
        """Resolve a backslash before a separator, delimiter, or line break."""
        return cls._UNESCAPE.sub(r"\1", text)

    @classmethod
    def _normalize(cls, text):
        """Decode references, fold the dash family, unescape backslashes,
        strip delimiters, collapse whitespace, casefold — in that order.

        The order is load-bearing: a reference that resolves to a
        backslash must exist before the unescape step runs, a
        backslash-escaped delimiter must be unescaped before the strip
        removes it (``memory\\*saved``), and a dash must be folded before
        the unescape step can read a backslash in front of it as an escape.
        """
        folded = cls._decode_references(text).translate(_FOLD)
        unescaped = cls._unescape(folded)
        stripped = "".join(char for char in unescaped if char not in _DELIMITERS)
        return " ".join(stripped.split()).casefold()

    @classmethod
    def _re_teaches_retired_flag(cls, text):
        """True when the normalized text carries the banned token anywhere.

        One rule with no context test: the token is retired, so its
        presence in an LLM-loaded surface is the offense.
        """
        return cls.FORBIDDEN_PATTERN.search(cls._normalize(text)) is not None

    @classmethod
    def _hits(cls, text):
        """Every hit's span in the raw text, as (start, end) index pairs.

        Normalization changes lengths, so a match's place in the normalized
        text says nothing about where it is on disk. Each span is found by
        bisection on the raw text itself: the first prefix that matches ends
        right after the hit, and the last start that still matches begins it.
        """
        hits = []
        base = 0
        while cls._re_teaches_retired_flag(text):
            low, high = 1, len(text)
            while low < high:
                middle = (low + high) // 2
                if cls._re_teaches_retired_flag(text[:middle]):
                    high = middle
                else:
                    low = middle + 1
            end = low
            low, high = 0, end - 1
            while low < high:
                middle = (low + high + 1) // 2
                if cls._re_teaches_retired_flag(text[middle:end]):
                    low = middle
                else:
                    high = middle - 1
            hits.append((base + low, base + end))
            text = text[end:]
            base += end
        return hits

    @pytest.mark.parametrize("form", PROHIBITED_FORMS)
    def test_pin_rejects_prohibited_form_on_every_surface(
            self, form, seeded_plugin):
        """Every prohibited form is rejected, and the scan names every
        offending surface, when all seven surfaces carry the form at once.

        One scan per form. Seeding every surface in that single scan is
        what binds the axis: a diagnostic that names only the first
        offender, or a scan that stops early, leaves the un-named surfaces
        unasserted.
        """
        for surface in self.SURFACE_FILES:
            (seeded_plugin / surface).write_text(form, encoding="utf-8")

        with pytest.raises(
                AssertionError, match="re-teach the retired") as exc_info:
            self.test_no_memory_saved_in_any_llm_loaded_surface()
        message = str(exc_info.value)
        for surface in self.SURFACE_FILES:
            assert f"pact-plugin/{surface}" in message, (
                f"the pin must name every offending surface; {surface!r} "
                f"is missing from: {message}"
            )

    def test_dash_family_is_the_unicode_dash_property(self):
        """Each dash tuple entry is the character its comment names, and
        PropList.txt 15.0.0 lists exactly these 30.

        No standard-library module lists the Dash property, so the tuple is
        kept by hand. A mistyped escape would fold an unrelated character
        while its comment still claimed a dash, so the comment is the oracle.
        """
        source = Path(__file__).read_text(encoding="utf-8")
        block = source.split("_DASHES = (\n", 1)[1].split("\n)", 1)[0]
        entries = re.findall(r'"(\\[uU][0-9a-fA-F]+)",\s+# (.+)$', block, re.M)
        assert len(entries) == 30
        for escape, claimed in entries:
            name = unicodedata.name(ast.literal_eval('"' + escape + '"'))
            assert name == claimed, f"{escape} is {name}, not {claimed}"

    @pytest.mark.parametrize(
        "dash", _DASHES, ids=[f"{ord(dash):04X}" for dash in _DASHES])
    def test_every_unicode_dash_is_caught_raw_and_numeric(self, dash):
        """A raw dash and its numeric reference each read as a hyphen."""
        assert self._re_teaches_retired_flag(f"memory{dash}saved")
        assert self._re_teaches_retired_flag(f"memory&#{ord(dash)};saved")

    def test_separator_name_forms_cover_every_character_class(self):
        """The generated name forms cover each character class the keep-rule
        decodes: underscore, dash, space, tab, line break, delimiter, a name
        that carries digits, and a name that decodes to more than one
        whitespace. Nothing else lists these names, so a narrowed derivation
        would drop their forms silently."""
        assert {
            "lowbar", "UnderBar", "hyphen", "ndash", "minus", "nbsp", "ensp",
            "hairsp", "MediumSpace", "ThickSpace", "Tab", "NewLine", "ast",
            "midast", "grave", "DiacriticalGrave", "emsp13",
        } <= set(_SEPARATOR_NAMES)

    # The census arm's sweep: every name, every numeric reference up to
    # 0x10FFF, and above that only a stride. The bound sits just above the
    # last dash, U+10EAD, the highest character the rule keeps. The arm
    # asserts that too, so a higher kept character reddens the arm until the
    # bound is raised.
    _NUMERIC_FULL_RANGE = 0x11000
    _NUMERIC_CEILING = 0x110000
    _HEX_STRIDE = 97
    _HIGH_STRIDE = 251
    _RANGE_EDGES = (0x10FFFF, 0x110000, 0x1FFFFF, 0x1000000)

    @staticmethod
    def _census(reference):
        """The keep-rule restated in one expression, apart from the decoder:
        what the reference leaves between the words, and whether the rule
        decides every character of it."""
        visible = "".join(
            char for char in html.unescape(reference)
            if not (unicodedata.category(char) == "Cc" and not char.isspace()))
        decided = reference.endswith(";") and all(
            char.isspace() or char in _DASHES or char in "_-*~`\\"
            for char in visible)
        return visible, decided

    def _census_references(self):
        """Every reference the census arm runs through the pin."""
        yield from ("&" + name for name in sorted(html5))
        yield from (f"&#{number};" for number in range(self._NUMERIC_FULL_RANGE))
        yield from (
            f"&#x{number:x};"
            for number in range(0, self._NUMERIC_FULL_RANGE, self._HEX_STRIDE))
        yield from (
            f"&#{number};"
            for number in range(
                self._NUMERIC_FULL_RANGE + self._HIGH_STRIDE,
                self._NUMERIC_CEILING, self._HIGH_STRIDE))
        yield from (f"&#{number};" for number in self._RANGE_EDGES)
        yield from ("&#X2D;", "&#XFFFD;", "&#x110000;")

    def test_miss_census_matches_the_rule_for_every_reference(self):
        """The census is checked, not only stated.

        A restatement of the keep-rule, written apart from the decoder,
        predicts for each reference what the decoder leaves between the
        words and whether the pin then flags the token. Every name in the
        standard library's table and every numeric reference up to 0x10FFF
        go through both, with hex spellings and the range above on strides.
        A reference that stays unflagged is therefore exactly one the rule
        says stays as written, and a change to either side shows here. Six
        literal verdicts anchor the restatement, which by itself cannot
        catch a rule that is wrong the same way in both places.

        One limit on the phrases: each is looked up in whitespace-normalized
        text, so a phrase that is present but belongs to another sentence
        still passes. Each occurs once in the class docstring today.
        """
        keepable = (
            {ord(char) for char in _DASHES}
            | {ord(char) for char in "_-*~`\\"}
            | {number for number in range(self._NUMERIC_CEILING)
               if chr(number).isspace()}
        )
        assert max(keepable) < self._NUMERIC_FULL_RANGE, (
            f"a character the rule keeps lies at U+{max(keepable):X}, above "
            f"the range this arm runs through the pin"
        )
        # Whitespace is collapsed first, so rewrapping the docstring is not
        # a change to what it says.
        census_text = " ".join(self.__doc__.split())
        last_run = f"0x{self._NUMERIC_FULL_RANGE - 1:X}"
        for stated in (
                f"from 0 to {last_run}", f"Above {last_run}",
                f"stride of {self._HEX_STRIDE}", f"stride of {self._HIGH_STRIDE}",
                f"U+{max(keepable):X}"):
            assert stated in census_text, (
                f"the class docstring does not say {stated!r}; the census "
                f"and the sweep have drifted apart"
            )
        swept = set(self._census_references())
        for required in (
                "&#0;", f"&#{max(keepable)};", f"&#{self._NUMERIC_FULL_RANGE - 1};",
                f"&#{self._NUMERIC_FULL_RANGE + self._HIGH_STRIDE};",
                f"&#x{self._HEX_STRIDE * 10:x};", "&ThickSpace;", "&nbsp"):
            assert required in swept, (
                f"the sweep does not run {required!r}, so the census states "
                f"more than the arm checks"
            )
        for reference, caught in (
                ("&ThickSpace;", True), ("&#11;", True), ("&#129;", True),
                ("&#151;", True), ("&copy;", False), ("&zwj;", False)):
            assert self._re_teaches_retired_flag(
                f"memory{reference}saved") is caught, reference
        wrong = []
        for reference in self._census_references():
            visible, decided = self._census(reference)
            text = f"memory{reference}saved"
            expected = f"memory{visible}saved" if decided else text
            if self._decode_references(text) != expected:
                wrong.append(("decoder", reference))
            elif self._re_teaches_retired_flag(text) is not (
                    decided and "\\" not in visible):
                wrong.append(("pin", reference))
        assert not wrong, (
            f"{len(wrong)} of the swept references are answered differently "
            f"from the rule; the first five are {wrong[:5]}"
        )

    # Raw text the normalization does not flatten. Each is a miss the class
    # docstring declares, so the census cannot drift from the code.
    _DECLARED_MISSES = (
        pytest.param("memory\u200bsaved", id="zero-width-space"),
        pytest.param("memory\u200dsaved", id="zero-width-joiner"),
        pytest.param("memory\u00adsaved", id="soft-hyphen"),
        pytest.param("memory\ufeffsaved", id="byte-order-mark"),
        pytest.param("memory\ufe0fsaved", id="variation-selector"),
        pytest.param("memory\u0332saved", id="combining-low-line"),
        pytest.param("memory\uff3fsaved", id="fullwidth-low-line"),
        pytest.param("m\N{CYRILLIC SMALL LETTER IE}mory_saved",
                     id="homoglyph-letter"),
        pytest.param("memory<br>saved", id="markup"),
        pytest.param(r"memory\\_saved", id="escaped-backslash"),
        pytest.param("memory%5Fsaved", id="percent-encoded"),
    )

    @pytest.mark.parametrize("content", _DECLARED_MISSES)
    def test_declared_miss_stays_a_miss(self, content):
        """The census is executable: each form the class docstring lists as
        not caught is not caught. One that starts being caught fails here,
        so the census moves with the code."""
        assert not self._re_teaches_retired_flag(content), ascii(content)

    def test_strict_ban_flags_ordinary_english_and_says_reword(
            self, seeded_plugin):
        """The ban's cost, pinned: plain English using the phrase is an
        offender and the diagnostic tells the author to reword.

        This is intended behaviour, not a false positive. A prose carve-out
        is the complexity this pin deliberately dropped, so an author who
        means the ordinary English phrase changes the words, not the pin.

        One hit inside one line keeps the wording of a line and a sentence;
        the blocks wording belongs to a hit that crosses a paragraph break.
        """
        (seeded_plugin / "agents" / "pact-orchestrator.md").write_text(
            "Your agent memory saved you a re-read.\n", encoding="utf-8"
        )

        with pytest.raises(AssertionError, match="Reword") as exc_info:
            self.test_no_memory_saved_in_any_llm_loaded_surface()
        message = str(exc_info.value)
        assert "  pact-plugin/agents/pact-orchestrator.md:1: 'memory saved'" in message
        assert "This line re-teaches the retired memory_saved flag" in message
        assert "Reword the sentence, and update this pin" in message

    def test_scan_visits_every_population_entry(self, seeded_plugin, monkeypatch):
        """A truncated scan must red.

        The offender is the LAST population entry, so a slice or an early
        break that drops the tail leaves it unscanned. The surface-file
        control cannot catch that: it checks list membership, not what the
        loop actually read. The offender is added to the index, so the count
        holds it with the population: left untracked, the count would refuse
        the population for holding a file it lacks, before the scan said
        anything."""
        offender = seeded_plugin / "templates" / "zz-last-entry.md"
        offender.write_text("memory_saved\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "--", "pact-plugin/templates/zz-last-entry.md"],
            cwd=seeded_plugin.parent, check=True)
        population = [
            seeded_plugin / relative for relative in self.SURFACE_FILES
        ]
        population.append(offender)
        monkeypatch.setitem(
            globals(), "_instruction_surface_population", lambda: population
        )

        with pytest.raises(
                AssertionError, match="retired memory_saved flag") as exc_info:
            self.test_no_memory_saved_in_any_llm_loaded_surface()
        assert "zz-last-entry.md" in str(exc_info.value)

    @staticmethod
    def _tracked_markdown():
        """The tracked Markdown files under the six directories, asked of the
        index through the fixture's git wrapper and not through its
        enumeration helpers, so a narrowing in those cannot narrow the count
        with it. Deleted entries are left out the way the population leaves
        them out.

        The count is also read from the directory tree in two cases. One is
        a tree the git binary cannot describe, because it is absent or
        ls-files fails: a gitless export's population comes from the tree as
        well, while a checkout's is refused by the fixture, so the pin stops
        at the population there. The other is a checkout-free copy nested in
        a repository that tracks nothing under it, for which ls-files
        succeeds and answers nothing; its population comes from the tree
        too. The copy is recognised here by the absence of a ``.git`` entry
        at the root and not by the fixture's own classifier: a checkout
        keeps that entry, so a checkout that tracks nothing under the six
        directories counts as empty while the fixture refuses its
        population, and the count never walks a checkout at the fixture's
        word."""
        directories = [
            f"{PLUGIN_ROOT.name}/{name}" for name in sorted(SURFACE_DIRECTORIES)
        ]
        listed = _shared_git(
            PLUGIN_ROOT.parent, "ls-files", "-z", "--", *directories)
        if (listed is None or listed.returncode != 0
                or (not listed.stdout
                    and not os.path.lexists(PLUGIN_ROOT.parent / ".git"))):
            return sorted(
                path
                for name in sorted(SURFACE_DIRECTORIES)
                for path in (PLUGIN_ROOT / name).rglob("*")
                if path.is_file() and path.suffix.lower() in _MARKDOWN_SUFFIXES
            )
        tracked = []
        for entry in listed.stdout.split("\0"):
            path = PLUGIN_ROOT.parent / entry
            if (entry and path.suffix.lower() in _MARKDOWN_SUFFIXES
                    and path.is_file()):
                tracked.append(path)
        return sorted(tracked)

    def _twenty_files(self, seeded_plugin):
        """The seven surface files and thirteen more Markdown files added to
        the index, so the index holds twenty."""
        extra = []
        for index in range(13):
            path = seeded_plugin / "commands" / f"extra-{index:02d}.md"
            path.write_text("clean\n", encoding="utf-8")
            extra.append(path)
        subprocess.run(
            ["git", "add", "--", "pact-plugin/commands"],
            cwd=seeded_plugin.parent, check=True, capture_output=True)
        return [
            seeded_plugin / relative for relative in self.SURFACE_FILES
        ] + extra

    @pytest.mark.parametrize("kept", [7, 17, 18, 19])
    def test_population_that_drops_a_tracked_file_is_refused(
            self, kept, seeded_plugin, monkeypatch):
        """A population that keeps every surface file but drops tracked
        Markdown files is refused, and the dropped files are named.

        The surface-file control is satisfied by the seven SURFACE_FILES
        alone, so it cannot see a population narrowed to exactly those
        seven: 7 is that world. 17 and 18 sit where a floor of nine files in
        ten drew its line, which 18 passed, and 19 drops one file.
        """
        population = self._twenty_files(seeded_plugin)
        monkeypatch.setitem(
            globals(), "_instruction_surface_population",
            lambda: population[:kept])

        with pytest.raises(
                AssertionError, match="only the count holds") as exc_info:
            self.test_no_memory_saved_in_any_llm_loaded_surface()
        named = re.search(r"only the count holds \[(.*)\];", str(exc_info.value))
        assert named, str(exc_info.value)
        assert named.group(1) == ", ".join(
            f"pact-plugin/commands/{path.name}" for path in population[kept:])

    def test_untracked_files_leave_the_count_equal_to_the_population(
            self, seeded_plugin):
        """Fourteen Markdown files that are on disk but not in the index leave
        the count equal to the population: the count is the index's. Read
        from the directory tree, they would stand in the count and not in the
        population, and a healthy tree would be refused."""
        self._twenty_files(seeded_plugin)
        for index in range(14):
            (seeded_plugin / "skills" / f"scratch-{index:02d}.md").write_text(
                "clean\n", encoding="utf-8")

        self.test_no_memory_saved_in_any_llm_loaded_surface()
        assert len(self._tracked_markdown()) == len(self.SURFACE_FILES) + 13

    def test_deleted_entries_leave_the_count_equal_to_the_population(
            self, seeded_plugin):
        """Three tracked files deleted from the work tree but still in the
        index leave the count equal to the population: the count leaves them
        out the way the population does. Counted, they would stand in the
        count and not in the population."""
        for path in self._twenty_files(seeded_plugin)[-3:]:
            path.unlink()

        self.test_no_memory_saved_in_any_llm_loaded_surface()
        assert len(self._tracked_markdown()) == len(self.SURFACE_FILES) + 10

    @pytest.mark.parametrize("how", ["absent", "failing"])
    def test_count_reads_the_directory_tree_when_git_cannot_describe_it(
            self, seeded_plugin, monkeypatch, how):
        """The walk branch. With the git binary absent, or ls-files failing,
        the count comes from the directory tree. The expectation is
        the surface axis itself: a walk that returned nothing, or read a
        directory outside the six, would fail here. A file that is not
        Markdown is put on disk beside the surface files, so a walk that
        counted it would fail here too, and so is a directory whose name
        ends like a Markdown file, so that a walk which skipped the
        existence filter would fail here.

        The tree is a checkout, and for a checkout whose git cannot answer
        the fixture refuses the population rather than walking it, so in the
        pin that refusal is what surfaces and this arm exercises the count's
        walk on its own. A tree whose population comes from the directory
        tree as well, a copy inside an unrelated repository, has its own
        arm below."""
        real_run = subprocess.run

        def cannot_answer(command, *args, **kwargs):
            if command and command[0] == "git":
                if how == "absent":
                    raise FileNotFoundError(
                        2, "No such file or directory", "git")
                return subprocess.CompletedProcess(
                    command, 128, "", "fatal: not a git repository")
            return real_run(command, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", cannot_answer)
        (seeded_plugin / "skills" / "notes.md").mkdir()
        (seeded_plugin / "skills" / "helper.py").write_text(
            "# not Markdown\n", encoding="utf-8")

        expected = sorted(
            seeded_plugin / relative for relative in self.SURFACE_FILES)
        assert self._tracked_markdown() == expected

    def test_count_reads_the_tree_under_a_copy_inside_an_unrelated_repository(
            self, seeded_plugin, monkeypatch):
        """A checkout-free copy nested in a repository that tracks nothing
        under it: ls-files succeeds and answers nothing, so the count is read
        from the directory tree, which is where the population of such a tree
        comes from too. Taken from the empty index answer alone, the count was
        no file at all."""
        repo = seeded_plugin.parent.parent / "outer" / "copy"
        outer = repo.parent
        outer.mkdir()
        (outer / "unrelated.txt").write_text("clean\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=outer, check=True)
        subprocess.run(
            ["git", "add", "--", "unrelated.txt"], cwd=outer, check=True)
        shutil.copytree(
            seeded_plugin.parent, repo, ignore=shutil.ignore_patterns(".git"))
        monkeypatch.setitem(globals(), "REPO_ROOT", repo)
        monkeypatch.setitem(globals(), "PLUGIN_ROOT", repo / "pact-plugin")
        expected = sorted(
            repo / "pact-plugin" / relative for relative in self.SURFACE_FILES)

        assert self._tracked_markdown() == expected
        self.test_no_memory_saved_in_any_llm_loaded_surface()

    def test_count_does_not_follow_the_fixture_into_walking_a_checkout(
            self, seeded_plugin, monkeypatch):
        """A checkout that tracks nothing under the six directories counts as
        empty: the count stays with the index, and the fixture refuses the
        population. Were the fixture to call that checkout a nested copy, the
        population would be walked from the tree; the count must not walk
        with it, or the two would agree on files nothing tracks. The run then
        fails and names those files."""
        subprocess.run(
            ["git", "rm", "-r", "-q", "--cached", "--", "pact-plugin"],
            cwd=seeded_plugin.parent, check=True)
        assert self._tracked_markdown() == []

        monkeypatch.setattr(
            "fixtures.tracked_files._copy_inside_unrelated_repository",
            lambda repo_root: True)
        with pytest.raises(
                AssertionError, match="only the population holds") as exc_info:
            self.test_no_memory_saved_in_any_llm_loaded_surface()
        assert "pact-plugin/agents/pact-orchestrator.md" in str(exc_info.value)

    def test_shared_census_names_the_six_directories(self):
        """The shared census is the six instruction directories.

        Held to a literal, so that narrowing the census reddens this module
        even when the surface axis is narrowed with it: the axis arm below
        compares the axis with the same literal, and every other arm trusts
        the axis.
        """
        assert LLM_LOADED_DIRECTORY_NAMES == SIX_LOADED_DIRECTORIES, (
            f"the shared census names {LLM_LOADED_DIRECTORY_NAMES!r}, not "
            f"the six instruction directories; this pin scans only what it "
            f"names"
        )

    def test_surface_axis_keeps_every_curated_surface(self):
        """A narrowed axis silently stops scanning whole directories.

        Every reject arm derives its expectations from SURFACE_FILES, so
        SURFACE_FILES[:1] otherwise leaves the suite green: the arms seed
        and assert only the surfaces the axis still names. The six directory
        names are the independent oracle, and the extra member is the
        nested-recursion file that keeps skills/** scanned."""
        assert {
            relative.split("/")[0] for relative in self.SURFACE_FILES
        } == set(SIX_LOADED_DIRECTORIES)
        assert len(self.SURFACE_FILES) == len(SIX_LOADED_DIRECTORIES) + 1

    def test_surface_censuses_agree(self):
        """The scope census covers the six instruction directories.

        The scope census's glob list is generated from the shared constant,
        and this pin's directories are too, so comparing them with each
        other holds whatever the constant said. The glob list is held to
        the literal instead: a directory that leaves the scope census, or
        joins it, reddens here.
        """
        scoped = {glob.split("/")[0] for glob in SURFACE_GLOBS}
        assert scoped == set(SIX_LOADED_DIRECTORIES), (
            f"the scope census covers {sorted(scoped)}; the six instruction "
            f"directories are {list(SIX_LOADED_DIRECTORIES)}"
        )

    def test_pin_names_non_utf8_surface(self, seeded_plugin):
        path = seeded_plugin / "agents" / "pact-orchestrator.md"
        path.write_bytes(b"\xff")

        with pytest.raises(AssertionError, match="is not valid UTF-8") as exc_info:
            self.test_no_memory_saved_in_any_llm_loaded_surface()
        assert "pact-plugin/agents/pact-orchestrator.md" in str(exc_info.value)

    def test_pin_names_offender_and_undecodable_together(self, seeded_plugin):
        (seeded_plugin / "skills" / "pact-agent-teams" / "SKILL.md").write_text(
            "memory_saved", encoding="utf-8"
        )
        (seeded_plugin / "agents" / "pact-orchestrator.md").write_bytes(b"\xff")

        with pytest.raises(AssertionError) as exc_info:
            self.test_no_memory_saved_in_any_llm_loaded_surface()
        message = str(exc_info.value)
        assert "pact-plugin/skills/pact-agent-teams/SKILL.md" in message
        assert "pact-plugin/agents/pact-orchestrator.md" in message

    def test_hit_is_reported_with_its_line_and_raw_text(self, seeded_plugin):
        """A hit is reported with its file, its 1-based line and the text as
        written, and every hit in a file is listed.

        The pin matches normalized text, so an encoded or line-wrapped hit is
        not what a search for the token finds on disk; the diagnostic carries
        what is there.
        """
        (seeded_plugin / "commands" / "orchestrate.md").write_text(
            "Intro line.\n"
            "Set `memory&#95;saved` once.\n"
            "Then memory_\n"
            "saved twice.\n"
            "Outro line.\n",
            encoding="utf-8",
        )

        with pytest.raises(AssertionError) as exc_info:
            self.test_no_memory_saved_in_any_llm_loaded_surface()
        message = str(exc_info.value)
        assert "pact-plugin/commands/orchestrate.md:2: 'memory&#95;saved'" in message
        assert "pact-plugin/commands/orchestrate.md:3: 'memory_\\nsaved'" in message
        # A line break inside one block, with no blank line, is still one
        # sentence: it is reported at its first line and reworded as a sentence.
        assert "Reword the sentence, and update this pin" in message

    def test_hit_across_a_paragraph_break_names_both_of_its_lines(
            self, seeded_plugin):
        """A heading that ends in the token's first word and a paragraph that
        starts with its second are one hit over two blocks. The diagnostic
        names the first and the last line of the hit and speaks of lines and
        blocks: the hit is not one line, and rewording a sentence does not
        remove it.

        Reported as the heading's line alone, it pointed at a heading holding
        half a token and told the author to reword a sentence that was not
        there.
        """
        (seeded_plugin / "templates" / "environment-model.md").write_text(
            "## What agent memory\n"
            "\n"
            "Saved notes stay on disk between sessions.\n"
            "\n"
            "Outro line.\n",
            encoding="utf-8",
        )

        with pytest.raises(AssertionError) as exc_info:
            self.test_no_memory_saved_in_any_llm_loaded_surface()
        message = str(exc_info.value)
        assert (
            "  pact-plugin/templates/environment-model.md:1-3: 'memory\\n\\nSaved'"
            in message)
        assert "These lines re-teach the retired memory_saved flag" in message
        assert "Reword the blocks, and update this pin" in message
        assert "This line re-teaches" not in message
        assert "Reword the sentence" not in message

    @pytest.mark.parametrize("form", PROHIBITED_FORMS)
    def test_every_hit_is_located_by_its_own_edges(self, form):
        """The span reported for a hit matches on its own and stops matching
        when either edge moves, for every prohibited form."""
        [hit] = self._hits(form)
        start, end = hit
        assert self._re_teaches_retired_flag(form[start:end])
        assert not self._re_teaches_retired_flag(form[start + 1:end])
        assert not self._re_teaches_retired_flag(form[start:end - 1])

    # References the decoder must leave as written: the grammar-level
    # boundaries of the keep-rule. Which characters stay as written is not
    # listed here; the census arm runs every reference.
    _LITERAL_REFERENCES = (
        # longer than int's digit limit, which html.unescape reports by raising
        pytest.param("memory&#" + "9" * 5000 + ";saved", id="over-long"),
        # decodes to the replacement character, which the rule does not decide
        pytest.param("memory&#99999999999;saved", id="over-range"),
        pytest.param("memory&#zz;saved", id="malformed-ref"),
        # a reference to a letter inside the word stays as written too:
        # decoding it would assemble the token
        pytest.param("mem&#111;ry_saved", id="entity-letter"),
        # without the semicolon nothing is decoded
        pytest.param("memory&#95saved", id="no-semicolon-numeric"),
        pytest.param("memory&nbsp_saved", id="no-semicolon-named"),
        pytest.param("memory&amp;#95;saved", id="double-encoded"),
        # spellings that are not HTML5 references at all
        pytest.param("memory&underbar;saved", id="not-a-reference-underbar"),
        pytest.param("memory&under;saved", id="not-a-reference-under"),
        pytest.param("memory&NBSP;saved", id="not-a-reference-nbsp"),
    )

    @pytest.mark.parametrize("content", _LITERAL_REFERENCES)
    def test_pin_passes_when_reference_stays_literal(
            self, content, seeded_plugin):
        """The file is clean because the decoder leaves the reference as
        written, and the decoder's own output shows that.

        A clean file alone cannot see the guard: a reference decoded into a
        character the pattern never matches leaves the file clean whether or
        not the guard rejected it.
        """
        assert self._decode_references(content) == content, (
            f"the decoder changed {ascii(content)}"
        )
        (seeded_plugin / "commands" / "orchestrate.md").write_text(
            content, encoding="utf-8"
        )
        self.test_no_memory_saved_in_any_llm_loaded_surface()

    def test_real_run_names_a_silently_narrowed_population(
            self, seeded_plugin, monkeypatch):
        """If the tracked-file fixture narrows to a strict subset (the
        documented PARTIAL-overlap boundary in tests/fixtures/tracked_files.py),
        the run must fail loudly instead of passing green over a narrowed
        world. The surface-file control is what refuses it, and its message
        names the files the population lost."""
        monkeypatch.setitem(
            globals(),
            "_instruction_surface_population",
            lambda: [seeded_plugin / "agents" / "pact-orchestrator.md"],
        )

        with pytest.raises(
                AssertionError,
                match="missing from the pin's enumerated population") as exc_info:
            self.test_no_memory_saved_in_any_llm_loaded_surface()
        assert "skills/pact-testing-strategies/references/test-pyramid.md" in str(
            exc_info.value)

    @pytest.mark.parametrize("missing", SIX_LOADED_DIRECTORIES)
    def test_population_builder_refuses_a_checkout_missing_a_directory(
            self, seeded_plugin, missing):
        """A checkout named ``pact-plugin`` that lacks one of the six
        directories gets no narrower population: the builder raises at that
        directory's own call and names it.

        Each directory is asked on its own. Answered empty, or passed over,
        the missing directory would leave five to be scanned as though they
        were the whole census. The installed-layout skip reads the plugin
        directory's name, so it does not apply here; a skip that escapes is
        reported as the narrowing it would hide.
        """
        # -f: the seed's files are staged and never committed, and git rm
        # refuses a staged file without it.
        subprocess.run(
            ["git", "rm", "-r", "-q", "-f", "--", f"pact-plugin/{missing}"],
            cwd=seeded_plugin.parent, check=True)

        try:
            _instruction_surface_population()
        except pytest.skip.Exception as exc:
            raise AssertionError(
                f"the builder skipped instead of raising for the missing "
                f"{missing}/: {exc}") from exc
        except AssertionError as exc:
            assert f"pact-plugin/{missing}/**" in str(exc), str(exc)
        else:
            raise AssertionError(
                f"the builder answered without {missing}/ instead of refusing")

    def test_control_fires_when_nested_recursion_member_missing(
            self, seeded_plugin, monkeypatch):
        """A narrowed world that retains the six per-surface members but
        loses the nested-recursion member must fire the control: recursion
        into nested skill directories is what keeps that file scanned. The
        directory tree holds twenty files and the population nineteen: the
        count would refuse it too, for dropping one file, but the control
        runs first and names the member."""
        nested = "skills/pact-testing-strategies/references/test-pyramid.md"
        population = [
            path for path in self._twenty_files(seeded_plugin)
            if path != seeded_plugin / nested
        ]
        monkeypatch.setitem(
            globals(), "_instruction_surface_population", lambda: population
        )

        with pytest.raises(AssertionError, match="test-pyramid"):
            self.test_no_memory_saved_in_any_llm_loaded_surface()

    def test_no_memory_saved_in_any_llm_loaded_surface(self):
        population = _instruction_surface_population()
        present = {p.relative_to(PLUGIN_ROOT).as_posix() for p in population}
        missing = [m for m in self.SURFACE_FILES if m not in present]
        assert not missing, (
            f"{missing} missing from the pin's enumerated population "
            f"({len(population)} files); the surface axis names one file per "
            f"surface, and the tracked-file fixture can answer a strict "
            f"subset (PARTIAL overlap, tests/fixtures/tracked_files.py), so "
            f"this run would go green vacuously over a narrowed world"
        )
        counted = set(self._tracked_markdown())
        uncounted = sorted(
            path.relative_to(PLUGIN_ROOT.parent).as_posix()
            for path in set(population) - counted)
        unscanned = sorted(
            path.relative_to(PLUGIN_ROOT.parent).as_posix()
            for path in counted - set(population))
        assert not uncounted and not unscanned, (
            f"the pin's population ({len(population)} files) and the count of "
            f"tracked Markdown files under the six directories ({len(counted)} "
            f"files) disagree; only the population holds "
            f"[{', '.join(uncounted)}]; only the count holds "
            f"[{', '.join(unscanned)}]; a narrowed enumeration that keeps "
            f"every surface file would go green over the files it drops"
        )
        offenders = []
        undecodable = []
        for path in population:
            try:
                text = path.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                undecodable.append(path)
                continue
            hits = self._hits(text)
            if hits:
                offenders.append((path, text, hits))
        diagnostics = []
        if offenders:
            found = []
            across_blocks = False
            for path, text, hits in offenders:
                name = path.relative_to(PLUGIN_ROOT.parent)
                for start, end in hits:
                    raw = text[start:end]
                    first = text[:start].count("\n") + 1
                    if self._PARAGRAPH_BREAK.search(raw):
                        # One hit over two blocks: a heading and the paragraph
                        # after it, or two paragraphs. It is not one line, and
                        # no single sentence carries it.
                        last = first + raw.count("\n")
                        found.append(f"  {name}:{first}-{last}: {raw!r}")
                        across_blocks = True
                    else:
                        found.append(f"  {name}:{first}: {raw!r}")
            if len(found) == 1 and not across_blocks:
                lead, unit = "This line re-teaches", "sentence"
            else:
                lead = "These lines re-teach"
                unit = "blocks" if across_blocks else "sentence"
            diagnostics.append(
                f"{lead} the retired memory_saved flag:\n"
                + "\n".join(found)
                + "\nThe flag was removed "
                "in v4.8.41 (zero code readers, unenforced — a task could "
                "attest a save no mechanism verified); reintroducing the token "
                "in an LLM-loaded surface revives a write-only signal. This "
                "pin enforces a strict token ban: after normalization a "
                "memory[-_ ]*saved spelling anywhere in the file is an "
                "offender, with no context test, so ordinary English that "
                "happens to use the phrase is flagged too. Reword the "
                f"{unit}, and update this pin deliberately if the flag ever "
                "returns with an enforcer."
            )
        if undecodable:
            names = ", ".join(
                str(p.relative_to(PLUGIN_ROOT.parent)) for p in undecodable
            )
            verb = "is" if len(undecodable) == 1 else "are"
            pronoun = "it" if len(undecodable) == 1 else "them"
            diagnostics.append(
                f"{names} {verb} not valid UTF-8, so this pin cannot read "
                f"{pronoun} to check for the retired memory_saved flag; "
                f"instruction surfaces must stay UTF-8."
            )
        assert not diagnostics, "\n".join(diagnostics)


class TestOrderingInvariantPhraseCount:
    """Count-invariant pin for the 'Ordering invariant' load-bearing concept.

    The metadata-write -> SendMessage -> intentional_wait ordering is restated
    at multiple sites across the two skills that govern teammate handoff and
    teachback. Each restatement is load-bearing for a distinct audience
    (On Start gate, On Completion HANDOFF block, Intentional Waiting lead-side
    mirror, pact-teachback skill body). Silent elision of any one of these
    sites was the exact failure mode that motivated #740/#742.

    The pin uses the loose concept-phrase 'Ordering invariant' (not the
    qualified '(audit anchor)' variant) so site-specific parenthetical
    meta-tags can evolve without false-RED, while the named concept itself
    cannot be elided without false-RED.
    """

    EXPECTED_COUNTS = {
        "pact-agent-teams/SKILL.md": 3,
        "pact-teachback/SKILL.md": 1,
    }

    @pytest.mark.parametrize(
        "rel_path,expected",
        list(EXPECTED_COUNTS.items()),
        ids=list(EXPECTED_COUNTS.keys()),
    )
    def test_ordering_invariant_phrase_count(self, rel_path, expected):
        skill_md = SKILLS_DIR / rel_path
        assert skill_md.is_file(), f"{rel_path} must exist"
        text = skill_md.read_text(encoding="utf-8")
        actual = text.count("Ordering invariant")
        assert actual == expected, (
            f"{rel_path} must contain the phrase 'Ordering invariant' exactly "
            f"{expected} time(s); found {actual}. Each restatement is load-bearing "
            f"for a distinct audience (see class docstring); silent elision of any "
            f"site was the failure mode that motivated #740/#742. If a deliberate "
            f"refactor changes the count, update EXPECTED_COUNTS with a comment "
            f"naming which site was added or removed and why."
        )


class TestHarvestPerTeamSectionDirective:
    """Content-presence pin for the agent-memory per-team-section SCOPE
    directive in the harvest skill's save step.

    The secretary's processed-tasks read-back file is shared by every concurrent
    same-named secretary instance (one per team). The load-bearing fix re-scopes
    the save step from a whole-file write to a per-``## team={team_id}``
    section write, so a secretary in team A cannot clobber team B's section.
    This pin is about WHICH section may be touched, never about how it is
    written: the write within your own section is append-only, and that is a
    separate rule the skill states at its Step 8 section semantics.
    Because every agent-memory write is LLM-driven prose (no runtime code path),
    this directive has no executable regression test of its own — a future edit
    could silently revert the save step to a whole-file write and nothing
    would fail. This pin closes that gap: it asserts the verbatim directive
    phrases survive, so the per-team scoping cannot be elided without a RED.

    Pin style mirrors the EXPECTED_COUNTS content-presence pattern above.
    """

    REL_PATH = "pact-handoff-harvest/SKILL.md"

    # Verbatim load-bearing substrings of the save-step directive. If a
    # deliberate rewording changes these, update them here with a comment
    # confirming the per-team-section scoping (not whole-file overwrite) is
    # still expressed.
    # Reworded deliberately: "Overwrite only your own team's section" became
    # "Touch only your own team's section". The per-team-section scoping is
    # STILL EXPRESSED, and by both phrases below exactly as before -- the only
    # change is that the scope rule no longer uses a MODE verb to state it.
    # "Overwrite" survived a regime change: it was written when overwriting
    # your own section was the instruction, and the write is now append-only,
    # so the verb described an operation the skill had come to forbid.
    REQUIRED_PHRASES = (
        "Touch only your own team's section",
        "never modify, overwrite, or remove another team's",
    )

    @pytest.mark.parametrize("phrase", REQUIRED_PHRASES, ids=lambda p: p[:32])
    def test_per_team_overwrite_directive_present(self, phrase):
        skill_md = SKILLS_DIR / self.REL_PATH
        assert skill_md.is_file(), f"{self.REL_PATH} must exist"
        text = skill_md.read_text(encoding="utf-8")
        assert phrase in text, (
            f"{self.REL_PATH} must contain the per-team-section overwrite "
            f"directive phrase {phrase!r}. Its absence means the save step may "
            f"have silently reverted to a whole-file overwrite, which lets a "
            f"secretary in one team clobber another team's section in the "
            f"shared processed-tasks file. If a deliberate rewording changed "
            f"the phrase, update REQUIRED_PHRASES — but confirm the per-team "
            f"scoping (not whole-file overwrite) is still expressed."
        )


class TestOrphanRecoveryCarrierGuard:
    """Content-presence pin for the carrier guard at Orphaned Handoff
    Recovery step 4 of the harvest skill.

    Step 4 used to instruct an unguarded removal of the files the recovery
    pass had read. Either of the two file classes it names can be the ONLY
    carrier of a given HANDOFF: the session journal holds the tasks that
    emitted an ``agent_handoff`` event, and the task files hold a quiescent
    completed task of which the key reached no journal. The repaired step
    removes nothing, and its carrier test gates the Step 5 report instead.

    That instruction is LLM-read prose with no runtime path, so no
    behavioural test reaches it. This pin closes that gap. Each of the three
    phrases pins a different property: the first pins the instruction, the
    second pins the processed-is-not-removable inference, and the third pins
    the carrier test. A single phrase lets two of the three go missing
    behind a green suite.

    WHAT THIS CANNOT CATCH, stated so that a green is read no wider than it
    is: a rewording that keeps a phrase and defeats it in the next
    paragraph, a contradicting instruction added elsewhere in the file, and
    a phrase moved into a section it does not govern. It also cannot
    separate a deliberate rewording from a regression.

    THIS PIN COVERS THE NON-EXECUTABLE HALF ONLY. The reaper guard in
    ``hooks/session_end.py`` is the executable half and carries its own arms
    in ``test_session_end.py``. The two gates do not cross-cover, so a green
    from one says nothing about the other.

    Pin style mirrors TestHarvestPerTeamSectionDirective above.
    """

    REL_PATH = "pact-handoff-harvest/SKILL.md"

    # Verbatim load-bearing substrings of the step 4 carrier guard. If a
    # deliberate rewording changes these, update them here with a comment
    # that states step 4 removes nothing and that the carrier test with its
    # un-evaluable row is expressed.
    REQUIRED_PHRASES = (
        "Do NOT remove the files you read them from",
        "It does not follow that you may remove them",
        "the journal is the ONLY carrier of what you recovered",
    )

    @pytest.mark.parametrize("phrase", REQUIRED_PHRASES, ids=lambda p: p[:32])
    def test_carrier_guard_phrase_present(self, phrase):
        skill_md = SKILLS_DIR / self.REL_PATH
        assert skill_md.is_file(), f"{self.REL_PATH} must exist"
        text = skill_md.read_text(encoding="utf-8")
        assert phrase in text, (
            f"{self.REL_PATH} must contain the Orphaned Handoff Recovery "
            f"carrier-guard phrase {phrase!r}. Its absence means step 4 "
            f"could have reverted to an unguarded removal of the files the "
            f"recovery pass read, and either of those file classes can be "
            f"the ONLY carrier of a recovered HANDOFF. A journal removed "
            f"once costs every HANDOFF, lifecycle event and snapshot that "
            f"only it held, and nothing regenerates them. If a deliberate "
            f"rewording changed the phrase, update REQUIRED_PHRASES, and "
            f"state in that update that step 4 removes nothing and that the "
            f"carrier test is expressed."
        )


class TestWorktreeSetupVenvLinkReportPins:
    """Content-presence pins for the non-executable half of the venv link step.

    Both strings are LLM-read or printed instructions with no runtime path, so
    no behavioural test reaches them. Measured: deleting either leaves the whole
    fence suite green. They are pinned HERE because test_skills_structure.py is
    the house content-pin module for instruction prose that no executable path
    covers (see TestOrphanRecoveryCarrierGuard).

    WHAT THIS CANNOT CATCH, stated so a green is read no wider than it is: a
    rewording that keeps a phrase and defeats it in the next sentence, a
    contradicting instruction added elsewhere in the file, and a phrase moved
    into a section it does not govern.
    """

    REL_PATH = "worktree-setup/SKILL.md"
    REQUIRED_PHRASES = (
        "(read-only, shared with the main checkout — do not install through it)",
        "<every line Step 4 printed, warnings included>",
    )

    @pytest.mark.parametrize("phrase", REQUIRED_PHRASES, ids=lambda p: p[:32])
    def test_report_phrase_present(self, phrase):
        skill_md = SKILLS_DIR / self.REL_PATH
        assert skill_md.is_file(), f"{self.REL_PATH} must exist"
        text = skill_md.read_text(encoding="utf-8")
        assert phrase in text, (
            f"{self.REL_PATH} must contain {phrase!r}. The first phrase is the "
            "printed advisory that environment-managing tools write through the "
            "shared link; without it an agent can run `pip install` or `uv sync` "
            "believing the worktree has its own environment. The second is the "
            "report instruction that carries every line Step 4 printed, "
            "warnings included; without it a skipped or failed link disappears "
            "from the setup report. If a deliberate rewording changed a phrase, "
            "update REQUIRED_PHRASES and confirm both properties are still "
            "expressed."
        )




@pytest.mark.parametrize("text, banned", [
    ("in the copy described below", True),
    ("the clone defined next", True),
    ("the recipe given later", True),
    ("a copy built below", True),
    ("Shown later in this bullet", True),
    ("see below for the copy", True),
    ("the failing-test rule below", False),
    ("the pre-existing and failure branches below", False),
    ("the pre-existing-failure rule at the end of this bullet", False),
])
def test_forward_pointer_scope(text, banned):
    # The pattern bans the deferring forms its comment lists and nothing else.
    assert bool(FORWARD_POINTER.search(text)) is banned, (
        f"FORWARD_POINTER {'missed' if banned else 'banned'} {text!r}; "
        "update the comment's list with the pattern"
    )


def test_forward_pointer_has_one_definition():
    # The pattern is defined once, in the cold-lane pin, so the two receipts
    # cannot drift apart; this module keeps no copy of its own.
    import test_peer_review_cold_lane_pin as cold
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    local = [node for node in ast.walk(tree)
             if isinstance(node, (ast.Assign, ast.AnnAssign))
             and any(isinstance(target, ast.Name) and target.id == "FORWARD_POINTER"
                     for target in (node.targets if isinstance(node, ast.Assign) else [node.target]))]
    assert not local, "test_skills_structure.py defines its own FORWARD_POINTER"
    assert FORWARD_POINTER is cold.FORWARD_POINTER, (
        "test_skills_structure.py's FORWARD_POINTER is not the cold-lane pin's"
    )


class TestRunReceiptAttribution:
    """The pact-agent-teams Step 0 run receipt, branch by branch.

    - Before each run, HEAD and the status are recorded and the staged change
      is saved to a file outside the worktree, scoped to the explicit paths
      the teammate stages by, so a peer's staged work on other paths never
      enters the change copy; a path shared with a peer is named in the
      HANDOFF, and a failure only a peer's hunk there explains is not the
      teammate's.
    - The whole change, new files included, is staged by explicit path before
      each reported run; a run that starts with an unstaged or untracked path
      of the change does not count and is run again after staging.
    - The isolated copy that holds the change is defined in its own
      sub-bullet before every run that uses it, with no forward pointer:
      a remote-less clone of the worktree's local repository (never a remote
      URL, which lacks unpushed commits) at the pre-run HEAD with the saved
      staged change applied.
    - When the worktree status before a run shows any path outside the
      teammate's own paths, the run goes to that copy instead of the
      worktree, so a peer's edit cannot mask the teammate's own break.
    - A moved HEAD is re-run once before the HANDOFF, in that copy, never
      in the worktree. That copy's run is the
      result; its own staged files are never read as written by the run.
    - If the copy cannot be built or the command cannot be run in it, on any
      run that needs it (its own sub-bullet after both branches), the
      teammate cannot tell whether a failure is its own, so it stops and
      sends the lead a BLOCKER naming the command, what moved and why; it
      never hands off past it. That exit
      never takes paths the change copy reproduces: on any run, those follow
      the pre-existing and failure branches.
    - A status-only change is re-run with the same interpreter, by absolute
      path, in the same copy, never the live index. That copy's run is the
      result, stated once per branch.
    - One baseline clone, defined in its own sub-bullet before every
      branch, serves both the reproduced-path check and the failing-test
      rule: a remote-less clone of the worktree's local repository at the
      HEAD recorded before the run, with no change applied. The teammate's subject is its own change, so a failure
      an earlier commit on the branch caused is pre-existing to it; the
      receipt names no merge base and no fetch.
    - One reproduced-path rule, its own sub-bullet after both branches and
      the unbuildable exit, serves every run in the copy: every path that differs
      between the copy's status before and after its run is reproduced,
      whatever the worktree status did, and a worktree path the copy does
      not change came from outside the run. With no reproduced path the
      copy's run stands; with any, the command is re-run in the baseline
      clone. Each reproduced path is decided on its own by the baseline
      clone's own run: one that also
      changes between that clone's status before and after its run is
      pre-existing and reported in the HANDOFF; one that does not is a
      failure of the teammate's own change whatever the other paths are, to
      fix, never re-run away. When every reproduced path is pre-existing,
      that copy's run decides: 0 is a pass, and its failing tests follow the
      general rule below.
    - For every reported run, with or without a status change, a failing
      test is a failure of the change only when the change copy fails it and
      the baseline clone passes it. A worktree run with failing tests is
      re-run once in the change copy with the same command, selection and
      flags, so an order dependence the change causes still shows; a test
      that passes there came from outside the change, and one the baseline clone also fails is pre-existing. Only
      then may the teammate hand off, naming those tests and the
      precondition unmet through them; any other failing test blocks it. The
      exit-code precondition names that one exception and no other, so an
      unbuildable copy never waives it.
    - No git archive export is named as the copy.

    Each arm is bound to the Step 0 receipt bullet, read through its
    indented continuation and sub-bullet lines up to the next sibling bullet
    or blank line, so the phrase cannot be satisfied from elsewhere in the
    skill and the rule may be laid out as sub-bullets.

    WHAT THIS CANNOT CATCH: a contradicting instruction added outside the
    bullet, and whether a teammate actually re-runs in an isolated copy or
    runs the baseline control.
    """

    REL_PATH = "pact-agent-teams/SKILL.md"
    BULLET_START = "- For each of those runs, record `git rev-parse HEAD`"
    REQUIRED_PHRASES = (
        ("Stage your whole change by explicit path, new files included, before each run you report. If an unstaged or untracked path of your change exists when a run starts, stage it and run again; that run does not count.",
         "the whole change staged before each reported run, so the saved diff is the change"),
        ("and immediately before it also save your staged change with `git diff --cached --binary -- <your paths>` to a file outside the worktree, such as one in your session scratch directory, where `<your paths>` are the explicit paths you stage your change by and list in your HANDOFF, new files included.",
         "the record step: only your own staged paths saved before the run, outside the worktree"),
        ("A peer's staged change to any other path is not part of your change and stays out of the saved file.",
         "a peer's staged change to another path stays out of the change copy"),
        ("A path you share with a peer carries the peer's staged hunks in that file too: name each such path in your HANDOFF, and a failure that a peer's hunk alone explains is reported, with the path, and is not a failure of your change.",
         "a shared path is named, and a failure a peer's hunk alone explains is not the teammate's"),
        ("If `HEAD` differs, the worktree moved during the run: re-run it once before you write the HANDOFF, in the isolated copy that holds your change, not in the worktree, and never report the moved run as a pass or a failure of your change.",
         "the moved-HEAD branch: one re-run, in the change copy, never the worktree"),
        ("never report the moved run as a pass or a failure of your change. That copy's run is your result.",
         "the moved-HEAD copy run as the result"),
        ("If the copy that holds your change cannot be built or the command cannot be run in it, on any run that needs the copy, you cannot tell whether a failure is yours: stop, do not hand off, and send the lead a BLOCKER as in [On Blocker](#on-blocker), naming the command, what moved (`HEAD` or the paths) and why the copy cannot be built or run.",
         "the stop: an unbuildable copy is a blocker, never a waiver of the exit-code precondition"),
        ("This exit never applies to paths the copy that holds your change reproduces; on any run, those follow the pre-existing and failure branches below.",
         "a reproduced write never reaches the blocker exit"),
        ("If, before a run you report, `git status --porcelain --untracked-files=all` shows any path that is not one of your paths, run the command in the isolated copy that holds your change instead of the worktree, with the same interpreter, by absolute path, and report that copy's run in place of a worktree run, judged by the rules below for a run in that copy.",
         "a worktree carrying any path outside the teammate's own paths sends the run to the change copy"),
        ("If only the status differs, re-run the same command with the same interpreter, by absolute path (for example the worktree's venv `python`), in the isolated copy that holds your change. Compare its status before and after. That copy's run is your result.",
         "the isolated-copy re-run, with the same interpreter by absolute path"),
        ("Every run below that leaves the worktree uses one isolated copy that holds your change: a clone of this worktree's local repository, made from its path and never from a remote URL, with its remote removed, checked out at the `HEAD` you recorded before the run, with the staged change you saved before the run applied by running `git apply --index` on that file in the clone.",
         "the recipe, defined once before every re-run: the pre-run HEAD plus the staged change saved before the run"),
        ("The reproduced-path check and the failing-test rule below both use one baseline clone: a clone of this worktree's local repository, made from its path and never from a remote URL, with its remote removed, checked out at the `HEAD` you recorded before the run, with no change applied.",
         "the one baseline clone both rules use: the recorded pre-run HEAD with no change applied"),
        ("After any run in the copy that holds your change, every path that differs between the status of that copy before and after its run is a reproduced path, and a path that changed in the worktree but does not change in that copy came from outside the run and is not a failure of your change.",
         "one reproduced-path rule for both re-runs: every path the copy's run changes"),
        ("If there is no reproduced path, that copy's run stands as your result. If there is any, run the same command the same way in the baseline clone.",
         "the reproduced-path check names the baseline clone, and no reproduced path leaves the copy's run standing"),
        ("Decide each reproduced path on its own. A reproduced path that also changes between the baseline clone's status before and after its run is a pre-existing defect: report it in your HANDOFF, with the path and the command that wrote it, and do not treat it as a failure of your change.",
         "a base-reproduced write reported as pre-existing"),
        ("When every reproduced path is pre-existing, exit code 0 counts as a pass, and failing tests follow the pre-existing-failure rule at the end of this bullet.",
         "the all-pre-existing branch defers failing tests to the general rule"),
        ("For any run whose result you report, with or without a status change, a failing test is a failure of your change only when it fails in the copy that holds your change and passes, with the same command and interpreter, in the baseline clone.",
         "a failing test counts only when the change copy fails it and the baseline clone passes it, for every reported run"),
        ("When the run you report is the worktree's and a test fails, re-run the same command, with the same test selection and flags, once in that copy, and no more: a test that fails in the worktree but passes in that copy's run came from outside your change, so report it with the command, and it does not block.",
         "a worktree failure is re-run once in the change copy, and one that passes there is reported, not blocking"),
        ("A failing test that also fails in the baseline clone is pre-existing.",
         "a failing test the baseline clone also fails is pre-existing"),
        ("When every failing test is pre-existing or from outside your change, you may hand off: name each such test, with the command, in your HANDOFF, and state there that the exit-code precondition above is unmet only through those tests.",
         "the pre-existing-failure hand-off, naming the tests and the unmet precondition"),
        ("Any other failing test is a failure of your change and blocks the HANDOFF.",
         "any other failing test still blocks the HANDOFF"),
        ("A reproduced path that does not change in the baseline clone's run was written by the run itself: treat it as a failure of your change, whatever the other paths are, fix it, and say so in your HANDOFF; never send it as a blocker or re-run it away.",
         "the change-only write treated as a failure of the change"),
    )

    def _bullet(self) -> str:
        text = (SKILLS_DIR / self.REL_PATH).read_text(encoding="utf-8")
        assert text.count(self.BULLET_START) == 1, (
            f"{self.REL_PATH} must carry exactly one Step 0 run-receipt bullet "
            f"starting {self.BULLET_START!r}"
        )
        # The bullet runs from its first line through every following
        # indented line (continuation and sub-bullet lines), and stops at the
        # first blank line or the first line at column 0 (the next sibling).
        lines = text[text.index(self.BULLET_START):].split("\n")
        extent = [lines[0]]
        for line in lines[1:]:
            if not line.strip() or not line[:1].isspace():
                break
            extent.append(line)
        return "\n".join(extent)

    @pytest.mark.parametrize("phrase, lost", REQUIRED_PHRASES, ids=lambda v: v[:32] if isinstance(v, str) else v)
    def test_receipt_branch_present(self, phrase, lost):
        assert phrase in self._bullet(), (
            f"the {self.REL_PATH} Step 0 run-receipt bullet lost {lost} ({phrase!r})"
        )

    def test_review_scratch_is_lead_owned(self):
        """Detects: the session-scratch bullet losing the lead-owned rule.
        Without it a teammate writes review scratch at the scratchpad root,
        outside the root the lead's lifecycle can prune, and may delete a
        round the lead still owns."""
        bullet = self._bullet()
        assert "session scratch directory" in bullet, (
            f"{self.REL_PATH} lost the session-scratch bullet this rule is "
            f"bound to"
        )
        for phrase, lost in (
            ("Scratch written for a review round is lead-owned", "the lead-owned rule"),
            ("write under the path the lead gives you", "the write-under-the-given-path rule"),
            ("never at the scratchpad root", "the bar on scratchpad-root writes"),
            ("leave its deletion to the lead", "the deletion-ownership rule"),
        ):
            assert phrase in bullet, (
                f"{self.REL_PATH} lost the operative clause {lost} "
                f"({phrase!r}) — a bare 'lead-owned' token is not the contract"
        )

    def test_precondition_names_its_one_receipt_exception(self):
        text = (SKILLS_DIR / self.REL_PATH).read_text(encoding="utf-8")
        line = (
            "- All relevant tests have been run with exit code 0, except failing tests "
            "that the next bullet finds pre-existing or from outside your change."
        )
        assert text.count(line) == 1, (
            f"the {self.REL_PATH} exit-code precondition must name its one "
            "exception, failing tests the run-receipt bullet finds pre-existing or "
            "from outside your change, so it does not contradict that bullet"
        )
        assert "unattributable" not in text, (
            f"the {self.REL_PATH} still names an unattributable run, which waived "
            "the exit-code precondition when the copy could not be built"
        )
        # "The next bullet" must be the receipt bullet: an inserted bullet reds.
        lines = text.split("\n")
        at = next(i for i, ln in enumerate(lines) if ln == line or ln.startswith(line))
        after = next(ln for ln in lines[at + 1:] if ln.startswith("- "))
        assert after.startswith(self.BULLET_START), (
            f"the {self.REL_PATH} exit-code precondition says 'the next bullet', "
            f"but the next bullet is not the run-receipt bullet: {after[:80]!r}"
        )

    def test_each_branch_states_its_result_once(self):
        # Once in the moved-HEAD branch and once in the status-only branch.
        count = self._bullet().count("copy's run is your result")
        assert count == 2, (
            f"the {self.REL_PATH} run-receipt bullet must state the copy's run as "
            f"the result once per branch (moved HEAD, status-only), found {count}"
        )

    def test_baseline_clone_is_defined_before_every_branch(self):
        # The definition must be its own sub-bullet ahead of the branches, so
        # neither rule that names "the baseline clone" reads it as conditional.
        bullet = self._bullet()
        define = bullet.find("both use one baseline clone")
        first_branch = bullet.find("  - If `HEAD` differs")
        assert define != -1 and first_branch != -1 and define < first_branch, (
            f"the {self.REL_PATH} run-receipt bullet must define the baseline "
            "clone in its own sub-bullet before the first branch"
        )
        assert bullet.count("the baseline clone") >= 3, (
            f"the {self.REL_PATH} reproduced-path check, per-path decision and "
            "failing-test rule must each name the baseline clone"
        )

    def test_baseline_is_the_recorded_head_without_the_change(self):
        # The teammate's subject is its own staged change, so its baseline is
        # the commit it ran on without that change; a merge base with the
        # target branch would charge it with failures earlier branch commits
        # caused, and a fetch would only serve that merge base.
        bullet = self._bullet()
        start = bullet.find("  - The reproduced-path check and the failing-test rule below both use one baseline clone")
        assert start != -1, f"the {self.REL_PATH} baseline definition sub-bullet is missing"
        end = bullet.find("\n", start)
        sub = bullet[start:end if end != -1 else None]
        assert "checked out at the `HEAD` you recorded before the run, with no change applied" in sub, (
            f"the {self.REL_PATH} baseline clone must sit at the recorded "
            f"pre-run HEAD with no change applied: {sub!r}"
        )
        lowered = bullet.lower()
        for stray in ("merge base", "merge-base", "fetch_head", "git fetch"):
            assert stray not in lowered, (
                f"the {self.REL_PATH} run receipt still names {stray!r}; the "
                "teammate's baseline is its recorded HEAD, not a merge base"
            )

    def test_unbuildable_copy_exit_follows_both_branches(self):
        # The exit sits in its own sub-bullet after the status-only branch, so
        # the moved-HEAD and status-only re-runs both reach it.
        bullet = self._bullet()
        moved = bullet.find("  - If `HEAD` differs")
        status_only = bullet.find("  - If only the status differs")
        exit_ = bullet.find("  - If the copy that holds your change cannot be built")
        assert -1 not in (moved, status_only, exit_) and moved < status_only < exit_, (
            f"the {self.REL_PATH} blocker exit must be its own sub-bullet "
            "after both the moved-HEAD and the status-only branches "
            f"(positions moved={moved}, status-only={status_only}, exit={exit_})"
        )
        moved_sub = bullet[moved:status_only]
        assert "cannot be built" not in moved_sub, (
            f"the {self.REL_PATH} blocker exit sits inside the moved-HEAD "
            "branch, where the status-only re-run does not reach it"
        )

    def test_one_reproduced_path_rule_follows_both_branches(self):
        # Both re-runs share one rule for which paths are reproduced, placed
        # after both branches and the exit, so neither branch carries its own
        # rule that the other can override.
        bullet = self._bullet()
        moved = bullet.find("  - If `HEAD` differs")
        exit_ = bullet.find("  - If the copy that holds your change cannot be built")
        shared = bullet.find("  - After any run in the copy that holds your change, every path that differs")
        decide = bullet.find("  - Decide each reproduced path on its own")
        assert -1 not in (moved, exit_, shared, decide) and moved < exit_ < shared < decide, (
            f"the {self.REL_PATH} reproduced-path rule must be one sub-bullet "
            "after both branches and the blocker exit, before the "
            f"per-path decision (positions moved={moved}, exit={exit_}, "
            f"shared={shared}, decide={decide})"
        )
        branches = bullet[moved:exit_]
        for stray in ("reproduced path", "outside the run", "also change there"):
            assert stray not in branches, (
                f"the {self.REL_PATH} re-run branches carry their own "
                f"reproduced-path wording ({stray!r}); only the shared rule may"
            )
        assert bullet.count("came from outside the run") == 1, (
            f"the {self.REL_PATH} receipt must say once, in the shared rule, "
            "which paths came from outside the run"
        )

    def test_pre_existing_decision_reads_the_baseline_run(self):
        # "Appears in the baseline clone" reads as "exists there", and every
        # tracked file exists in that checkout; only a change during that
        # clone's own run makes a reproduced path pre-existing.
        bullet = self._bullet()
        decide = bullet.find("  - Decide each reproduced path on its own")
        assert decide != -1, f"the {self.REL_PATH} per-path decision sub-bullet is missing"
        end = bullet.find("\n  - ", decide + 1)
        decision = bullet[decide:end if end != -1 else None]
        assert "appear" not in decision.lower(), (
            f"the {self.REL_PATH} per-path decision says a path 'appears' in the "
            "baseline clone; it must say the path changes during that clone's run"
        )
        for phrase in ("also changes between the baseline clone's status before and after its run",
                       "does not change in the baseline clone's run"):
            assert phrase in decision, (
                f"the {self.REL_PATH} per-path decision lost {phrase!r}"
            )

    def test_change_copy_holds_only_your_own_paths(self):
        # A shared index holds every teammate's staged work; a whole-index
        # diff would charge a peer's staged change to the teammate whose copy
        # it lands in.
        bullet = self._bullet()
        assert "`git diff --cached --binary -- <your paths>`" in bullet, (
            f"the {self.REL_PATH} record step must save the staged change scoped "
            "to the teammate's own paths"
        )
        assert "`git diff --cached --binary`" not in bullet, (
            f"the {self.REL_PATH} record step saves the whole shared index, so a "
            "peer's staged work lands in the change copy"
        )

    def test_a_worktree_failure_is_decided_in_the_change_copy(self):
        # A worktree run carries every peer's edits, so its failing test is
        # the teammate's only when the copy holding just the teammate's change
        # fails it too, after one bounded re-run of the same command there; a
        # re-run of the failing tests alone would excuse a failure the change
        # causes through test order.
        bullet = self._bullet()
        rule = bullet.find("  - For any run whose result you report")
        assert rule != -1, f"the {self.REL_PATH} failing-test rule is missing"
        end = bullet.find("\n  - ", rule + 1)
        text = bullet[rule:end if end != -1 else None]
        for phrase in ("fails in the copy that holds your change and passes",
                       "re-run the same command, with the same test selection and flags, once in that copy, and no more",
                       "came from outside your change"):
            assert phrase in text, (
                f"the {self.REL_PATH} failing-test rule lost {phrase!r}"
            )
        assert "re-run its failing tests" not in text, (
            f"the {self.REL_PATH} failing-test rule re-runs only the failing "
            "tests, which excuses a failure the change causes through test order"
        )
        assert "is pre-existing only when" not in text, (
            f"the {self.REL_PATH} failing-test rule still decides a failure by the "
            "baseline clone alone, charging a peer's worktree edits to the teammate"
        )

    def test_change_copy_defined_before_first_use(self):
        # An agent reads the receipt top-down: the copy's recipe must come
        # before the first branch that re-runs in it, and no sentence may
        # point forward to an artifact defined later.
        bullet = self._bullet()
        define = bullet.find("  - Every run below that leaves the worktree uses one isolated copy that holds your change: a clone of this worktree's local repository")
        baseline = bullet.find("  - The reproduced-path check and the failing-test rule below both use one baseline clone")
        first_use = bullet.find("  - If `HEAD` differs")
        assert -1 not in (define, baseline, first_use) and baseline < first_use and define < first_use, (
            f"the {self.REL_PATH} run receipt must define the baseline clone and "
            "the copy that holds your change before the moved-HEAD branch, the "
            f"first that uses them (positions baseline={baseline}, copy={define}, "
            f"first use={first_use})"
        )
        assert bullet.find("`git diff --cached --binary -- <your paths>`") < define, (
            f"the {self.REL_PATH} run receipt must save the staged change before "
            "the copy that applies it is defined"
        )
        pointer = FORWARD_POINTER.search(bullet)
        assert pointer is None, (
            f"the {self.REL_PATH} run receipt points forward to an artifact it "
            f"has not defined yet: {pointer.group(0)!r}"
        )

    def test_peer_paths_in_the_worktree_send_the_run_to_the_copy(self):
        # A peer's edit in the shared worktree can mask the teammate's own
        # break, so a worktree carrying any path outside the teammate's paths
        # is never the run that is reported.
        bullet = self._bullet()
        define = bullet.find("  - Every run below that leaves the worktree uses one isolated copy")
        trigger = bullet.find("  - If, before a run you report, `git status --porcelain --untracked-files=all` shows any path that is not one of your paths")
        moved = bullet.find("  - If `HEAD` differs")
        assert -1 not in (define, trigger, moved) and define < trigger < moved, (
            f"the {self.REL_PATH} peer-path trigger must follow the copy's "
            "definition and precede the moved-HEAD branch "
            f"(positions copy={define}, trigger={trigger}, moved={moved})"
        )

    def test_clones_are_made_from_the_local_repository(self):
        # A clone of the remote lacks the teammate's unpushed HEAD, so it
        # cannot be built; both clones name the worktree's local repository.
        bullet = self._bullet()
        source = "a clone of this worktree's local repository, made from its path and never from a remote URL"
        assert bullet.count(source) == 2, (
            f"the {self.REL_PATH} baseline clone and change copy must both be "
            f"made from the worktree's local repository ({source!r})"
        )
        assert "a clone of the repository with its remote removed" not in bullet, (
            f"the {self.REL_PATH} run receipt names a clone without its source"
        )

    def test_an_unbuildable_copy_is_a_blocker(self):
        bullet = self._bullet()
        exit_ = bullet.find("  - If the copy that holds your change cannot be built")
        end = bullet.find("\n  - ", exit_ + 1)
        text = bullet[exit_:end if end != -1 else None]
        for phrase in ("stop, do not hand off, and send the lead a BLOCKER",
                       "[On Blocker](#on-blocker)"):
            assert phrase in text, (
                f"the {self.REL_PATH} unbuildable-copy exit lost {phrase!r}"
            )
        assert "exit-code precondition" not in text, (
            f"the {self.REL_PATH} unbuildable-copy exit still speaks of the "
            "exit-code precondition, which it must never waive"
        )

    def test_receipt_names_no_archive_export(self):
        # An archive export holds neither the staged change nor .git, so the
        # run-made path may not reappear there; only a clone is named.
        assert "git archive" not in self._bullet(), (
            f"the {self.REL_PATH} Step 0 run-receipt bullet names a git archive "
            "export again; the isolated copy must be a remote-less clone with "
            "the staged change applied"
        )
