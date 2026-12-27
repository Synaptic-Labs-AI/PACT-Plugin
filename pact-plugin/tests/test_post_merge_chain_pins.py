"""
Pins on the workflow chain's instruction text: orchestrate or comPACT ->
peer-review -> merge -> wrap-up, with pause and refresh as interruptions.

Every pin reads the LLM-loaded markdown directly. Each docstring names the
mutation that reddens it.
"""
import re
import subprocess
from pathlib import Path

import pytest

from fixtures.tracked_files import tracked_glob as _shared_tracked_glob

PLUGIN = Path(__file__).parent.parent
REPO_ROOT = PLUGIN.parent
COMMANDS_DIR = PLUGIN / "commands"
PERSONA = PLUGIN / "agents" / "pact-orchestrator.md"


def _tracked_glob(repo: Path, pattern: str, known_member: str, *,
                  keep_deleted: bool = False) -> list[Path]:
    """Deleted index entries are opt-in; the default is the safe direction.

    A population read as TEXT must not keep deleted entries: every reader would
    raise FileNotFoundError on the deleted path instead of the named
    missing-population failure the checkpoints already report. Only a
    structural assertion that must still SEE a deleted member passes True.
    """
    return _shared_tracked_glob(
        repo, pattern, known_member, keep_deleted=keep_deleted
    )


def _command_files() -> list[Path]:
    # The plugin directory name is READ, not hardcoded: an installed cache
    # layout puts it under a version directory (.../PACT/4.8.34), where a
    # literal ``pact-plugin/`` prefix matches nothing.
    return _tracked_glob(
        REPO_ROOT, f"{PLUGIN.name}/commands/*.md",
        f"{PLUGIN.name}/commands/refresh.md", keep_deleted=False,
    )


_PACT_COMMAND_RE = re.compile(r"/PACT:[A-Za-z][A-Za-z-]*")
_EXPLICIT_RETURN_RE = re.compile(r"(?:return|go) to step \d+|stay in this workflow", re.IGNORECASE)
_OPTION_BULLET_RE = re.compile(r"^\s*- \*\*\"[^\"]+\"\*\*.*?On selection:(.*)$", re.MULTILINE)
_TOP_LEVEL_STEP_RE = re.compile(r"^(\d+)\. \*\*(.+?)\*\*", re.MULTILINE)


_STEP_7_ANCHOR = "7. ⚠️ **Merge Authorization Checkpoint**"
_STEP_8_HEADING = "Check the PR state after the merge decision."
_STEP_8_ANCHOR = f"8. **{_STEP_8_HEADING}**"
_STEP_8_END = "\n\n> ⚠️ **Do NOT shut down reviewers here.**"


def _step_8_bullets():
    """{first token of each step-8 bullet: bullet text}, read only inside
    peer-review step 8."""
    section = _section(_text("peer-review.md"), _STEP_8_ANCHOR, _STEP_8_END)
    bullets = {}
    for line in section.splitlines()[1:]:
        stripped = line.strip()
        if stripped.startswith("- "):
            head = stripped[2:].split("→", 1)[0].strip()
            bullets[head] = stripped
    return section, bullets


def _text(name):
    """A bare file name is a command; a path is relative to the plugin root."""
    base = PLUGIN if "/" in name else COMMANDS_DIR
    return (base / name).read_text(encoding="utf-8")


def _section(text, anchor, end):
    """The text from the single occurrence of `anchor` to the first `end`
    after it, or to the end of the text when `end` is None. An anchor that is
    missing or repeated fails, so a renamed or duplicated section cannot
    silently shrink the checked set."""
    count = text.count(anchor)
    assert count == 1, f"anchor {anchor!r} occurs {count} times, expected 1"
    start = text.index(anchor)
    if end is None:
        return text[start:]
    stop = text.find(end, start + len(anchor))
    assert stop != -1, f"end marker {end!r} not found after {anchor!r}"
    return text[start:stop]


def _next_top_level_step(text, offset):
    """The bold heading of the first top-level numbered step after `offset`."""
    m = _TOP_LEVEL_STEP_RE.search(text, offset)
    return m.group(2) if m else None


class TestTrackedPopulation:
    def test_untracked_is_excluded_and_deleted_tracked_stays_visible(self, tmp_path):
        repo = tmp_path / "repo"
        tracked = repo / "pact-plugin" / "commands" / "tracked.md"
        tracked.parent.mkdir(parents=True)
        tracked.write_text("tracked")
        (tracked.parent / "untracked.md").write_text("untracked")
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "add", "--", "pact-plugin/commands/tracked.md"], cwd=repo, check=True)
        pattern = "pact-plugin/commands/*.md"
        assert _tracked_glob(
            repo, pattern, "pact-plugin/commands/tracked.md",
            keep_deleted=True) == [tracked]
        tracked.unlink()
        assert _tracked_glob(
            repo, pattern, "pact-plugin/commands/tracked.md",
            keep_deleted=True) == [tracked]

    def test_nonzero_git_result_never_falls_back(self, tmp_path, monkeypatch):
        repo = tmp_path / "repo"
        tracked = repo / "pact-plugin" / "commands" / "untracked.md"
        tracked.parent.mkdir(parents=True)
        tracked.write_text("untracked")
        real_run = subprocess.run

        def fake_run(args, **kwargs):
            if args[:2] == ["git", "ls-files"]:
                return subprocess.CompletedProcess(
                    args, 128, stdout="", stderr="fatal: synthetic index failure"
                )
            if args[:2] == ["git", "rev-parse"]:
                return subprocess.CompletedProcess(args, 0, stdout="true\n", stderr="")
            return real_run(args, **kwargs)

        monkeypatch.setattr(subprocess, "run", fake_run)
        with pytest.raises(AssertionError, match="Refusing to widen"):
            _tracked_glob(repo, "pact-plugin/commands/*.md", "pact-plugin/commands/tracked.md")

    def test_known_member_must_be_present(self, tmp_path):
        repo = tmp_path / "repo"
        tracked = repo / "pact-plugin" / "commands" / "tracked.md"
        tracked.parent.mkdir(parents=True)
        tracked.write_text("tracked")
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "add", "--", "pact-plugin/commands/tracked.md"], cwd=repo, check=True)
        with pytest.raises(AssertionError, match="known member missing"):
            _tracked_glob(repo, "pact-plugin/commands/*.md", "pact-plugin/commands/missing.md")

    def test_empty_and_wrong_roots_refuse(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        with pytest.raises(AssertionError, match="empty tracked population"):
            _tracked_glob(repo, "pact-plugin/commands/*.md", "pact-plugin/commands/tracked.md")
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        with pytest.raises(AssertionError, match="empty tracked population"):
            _tracked_glob(repo, "pact-plugin/commands/*.md", "pact-plugin/commands/tracked.md")

    def test_the_command_census_reads_the_index_not_a_glob(self, tmp_path, monkeypatch):
        """The CONSUMER, not only the helper, must exclude untracked commands.

        Reverting ``_command_files`` to ``sorted(COMMANDS_DIR.glob("*.md"))``
        keeps every helper arm green; this arm drives ``_command_files`` itself
        and reddens, because the untracked command then joins the population.
        ``known in files`` is the positive control: without it the arm would
        pass on an empty population, which proves only that nothing is there.
        """
        repo = tmp_path / "repo"
        plugin = repo / "pact-plugin"
        commands = plugin / "commands"
        commands.mkdir(parents=True)
        known = commands / "refresh.md"
        known.write_text("---\ndescription: known\n---\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(
            ["git", "add", "--", "pact-plugin/commands/refresh.md"],
            cwd=repo, check=True,
        )
        probe = commands / "000_untracked_probe.md"
        probe.write_text(known.read_text(encoding="utf-8"), encoding="utf-8")
        monkeypatch.setitem(globals(), "REPO_ROOT", repo)
        monkeypatch.setitem(globals(), "PLUGIN", plugin)
        # COMMANDS_DIR is derived from PLUGIN at import, so a reverted
        # ``COMMANDS_DIR.glob`` would read the REAL tree and the mutual
        # assertion below would fail for the wrong reason.
        monkeypatch.setitem(globals(), "COMMANDS_DIR", commands)

        files = _command_files()

        assert known in files, (
            "the tracked command is missing from the population; the control "
            "failed, so the exclusion below would prove nothing"
        )
        assert probe not in files, (
            "an untracked command joined the shipped population; "
            "_command_files is not reading the git index"
        )

    def test_deleted_tracked_command_is_not_read_back(self, tmp_path, monkeypatch):
        """A locally deleted tracked command must leave the text population.

        With ``keep_deleted=True`` the deleted path stays in ``_command_files``
        and every pin that reads it raises FileNotFoundError; the checkpoints'
        named missing-command failure never gets to report it.
        """
        repo = tmp_path / "repo"
        plugin = repo / "pact-plugin"
        commands = plugin / "commands"
        commands.mkdir(parents=True)
        known = commands / "refresh.md"
        known.write_text("---\ndescription: known\n---\n", encoding="utf-8")
        doomed = commands / "wrap-up.md"
        doomed.write_text("---\ndescription: doomed\n---\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "add", "--", "pact-plugin/commands"],
                       cwd=repo, check=True)
        doomed.unlink()  # the index entry stays; the disk entry is gone
        monkeypatch.setitem(globals(), "REPO_ROOT", repo)
        monkeypatch.setitem(globals(), "PLUGIN", plugin)
        monkeypatch.setitem(globals(), "COMMANDS_DIR", commands)

        files = _command_files()

        assert known in files
        assert doomed not in files, (
            f"the deleted tracked {doomed.name} stayed in the text population; "
            "every pin that reads it would raise FileNotFoundError instead of "
            "the named missing-command failure")
        for path in files:  # the population is readable; that is the contract
            path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# End-of-flow checkpoints
# ---------------------------------------------------------------------------

def _option_clauses(section):
    return [m.group(1).strip() for m in _OPTION_BULLET_RE.finditer(section)]


def _arrow_clauses(section):
    return [
        line.split("→", 1)[1].strip()
        for line in section.splitlines()
        if line.lstrip().startswith("- ") and "→" in line
    ]


def _table_action_cells(section):
    rows = [ln for ln in section.splitlines() if ln.startswith("| **")]
    return [ln.strip().strip("|").split("|")[-1].strip() for ln in rows]


def _fenced_lines(section):
    m = re.search(r"```\n(.*?)\n```", section, re.DOTALL)
    return [m.group(1).strip()] if m else []


def _last_bullet(section):
    bullets = [ln.strip()[2:] for ln in section.splitlines() if ln.lstrip().startswith("- ")]
    return bullets[-1:]


# (file, anchor, end, extractor, terminal phrases accepted at this site).
# Terminal phrases are accepted only where the chain ends: wrap-up's session
# decision hands the session back to the user or ends it.
CHECKPOINTS = (
    ("peer-review.md", "**Merge Authorization Checkpoint**",
     "> Do not act on bare text", _option_clauses, ()),
    ("peer-review.md", _STEP_8_ANCHOR,
     "\n\n", _arrow_clauses, ()),
    ("comPACT.md", 'ask: "Work committed. What next?"',
     "**If blocker reported**", _table_action_cells, ()),
    ("wrap-up.md", "## 8. Session Decision",
     "### Teammate shutdown", _option_clauses,
     ('Report "Ready for next task."', "then report.")),
    ("pause.md", "### 7. Report", "If Telegram", _fenced_lines, ()),
    ("refresh.md", "### 6. STANDBY", "Until bootstrap runs", _fenced_lines, ()),
    ("protocols/pact-workflows.md",
     '**Next steps** — After commit, use `AskUserQuestion` to ask: "Work committed. What next?"',
     "**If blocker reported**", _arrow_clauses, ()),
    ("plan-mode.md", "4. Once all decision-requiring questions are resolved:",
     "**Do NOT exit plan mode**", _last_bullet, ()),
)

# Checkpoints whose clause is text the USER runs ("Resume with `/PACT:x`"),
# not a hand-off the lead performs. The hand-off verb pin skips them.
USER_FACING = {"pause.md", "refresh.md", "plan-mode.md"}

# Every other command, with the reason it has no end-of-flow checkpoint.
EXEMPT = {
    "auto-mode.md": "on-demand run loop; never merges and ends in a status/park/digest report, with no end-of-flow checkpoint",
    "bootstrap.md": "session-start ritual; hands control to the user's first request",
    "imPACT.md": "runs inside another workflow and returns to it",
    "next.md": "backlog report; the user's decision is recorded, no workflow follows",
    "orchestrate.md": "ends by invoking `/PACT:peer-review`, not at a user checkpoint",
    "pin-memory.md": "utility; edits pinned memory and returns",
    "prune-memory.md": "utility; prunes pins and returns",
    "rePACT.md": "nested cycle; returns to the parent workflow",
    "telegram-setup.md": "utility; configures notifications and returns",
}

# Option bullets across commands/*.md on the reference tree. A floor, never
# the definition: the checked set is CHECKPOINTS.
OPTION_BULLET_FLOOR = 10


class TestEndOfFlowCheckpoints:
    def test_every_command_is_classified(self):
        """Reddens when a command file is added without being listed in
        CHECKPOINTS or EXEMPT, or when one is listed in both."""
        on_disk = {p.name for p in _command_files()}
        checked = {c[0] for c in CHECKPOINTS if "/" not in c[0]}
        assert not checked & set(EXEMPT), sorted(checked & set(EXEMPT))
        assert on_disk == checked | set(EXEMPT), (
            sorted(on_disk - checked - set(EXEMPT)),
            sorted(checked | set(EXEMPT) - on_disk),
        )

    def test_option_bullet_count_is_at_least_the_floor(self):
        """Non-vacuity control: reddens when the option-bullet regex stops
        matching the command files."""
        total = sum(
            len(_OPTION_BULLET_RE.findall(p.read_text(encoding="utf-8")))
            for p in _command_files()
        )
        assert total >= OPTION_BULLET_FLOOR, total

    def test_every_checkpoint_names_a_successor_or_a_return(self):
        """Reddens when an end-of-flow option says only "do nothing", or when
        any checkpoint section loses its anchor. Mutation: restore peer-review's
        "Continue reviewing" clause to "do nothing — let the user continue
        their review"."""
        bad = []
        for name, anchor, end, extract, terminal in CHECKPOINTS:
            text = _text(name)
            if text.count(anchor) != 1:
                bad.append((name, anchor, f"anchor occurs {text.count(anchor)} times"))
                continue
            section = _section(text, anchor, end)
            clauses = extract(section)
            if not clauses:
                bad.append((name, anchor, "no clauses extracted"))
                continue
            next_step = _next_top_level_step(text, text.index(anchor) + len(section))
            for clause in clauses:
                if _PACT_COMMAND_RE.search(clause) or _EXPLICIT_RETURN_RE.search(clause):
                    continue
                if any(t in clause for t in terminal):
                    continue
                if ("gh pr merge" in clause and next_step == _STEP_8_HEADING
                        and "invoke `/PACT:wrap-up`" in _step_8_bullets()[1].get(_MERGED, "")):
                    continue
                bad.append((name, anchor, clause))
        assert not bad, bad


# ---------------------------------------------------------------------------
# Merge -> wrap-up
# ---------------------------------------------------------------------------

_READ_FAILED = "The read fails (non-zero exit or no output)"
_MERGED = "`merged` is true"
_QUEUED = ("`state` is `open` with `auto_merge` set, or the step-7 `gh pr merge <N>` output said the "
           "PR was added to a merge queue")
_OPEN = "`state` is `open` with no `auto_merge`"
_CLOSED = "`state` is `closed` and `merged` is false"


class TestStepEightStateGate:
    def test_step_8_reads_the_pr_state_over_rest_first(self):
        """Reddens when step 8 stops reading the PR state before it routes,
        reads it through GraphQL, which cloud sessions refuse, or puts a literal
        number in the read. Mutations: delete the read sentence; restore a
        `gh api graphql` read."""
        section, _ = _step_8_bullets()
        first = section.split("\n", 1)[0]
        assert "Run `gh api repos/{owner}/{repo}/pulls/<N> --jq '{state,merged,auto_merge}'`." in first, first
        assert "graphql" not in section.lower(), "step 8 reads through GraphQL again"
        digits = [ch for ch in first.split("`")[1] if ch.isdigit()]
        assert not digits, ("<N> must be the only number in the read", digits)

    def test_only_merged_invokes_wrap_up(self):
        """Reddens when a non-merged bullet invokes `/PACT:wrap-up`, or when the
        merged bullet stops creating the wrap-up task and invoking wrap-up.
        Mutation: change "`merged` is true →" to "Always →"."""
        _, bullets = _step_8_bullets()
        assert set(bullets) == {_READ_FAILED, _MERGED, _QUEUED, _OPEN, _CLOSED}, sorted(bullets)
        merged = bullets[_MERGED]
        assert '`TaskCreate` the "Invoke /PACT:wrap-up" task' in merged, merged
        assert "invoke `/PACT:wrap-up`" in merged, merged
        for head, text in bullets.items():
            if head != _MERGED:
                assert not _EDGE_RE.search(text), (head, text)

    def test_a_failed_read_never_returns_to_the_checkpoint_unasked(self):
        """Reddens when an unreadable PR state sends the lead back to the merge
        question before the user says whether the merge ran. Mutations: delete
        the read-failed bullet; replace it with "report and return to step 7"."""
        _, bullets = _step_8_bullets()
        failed = bullets.get(_READ_FAILED, "")
        assert "ask the user whether the merge completed" in failed, failed
        assert "If it did, follow the `merged` bullet" in failed, failed
        assert failed.rstrip().endswith("Do not return to step 7 before the user answers."), failed

    def test_a_queued_merge_is_not_reapproved(self):
        """Reddens when a pending auto-merge or a merge-queue add loops back to
        the approval step. Mutations: change the queued bullet's "return to step
        8" to "return to step 7"; drop the merge-queue output clause."""
        _, bullets = _step_8_bullets()
        queued = bullets[_QUEUED]
        assert "Do not ask for approval again." in queued, queued
        assert "return to step 8" in queued and "step 7" not in queued, queued

    def test_an_open_pr_asks_about_a_merge_queue_before_the_checkpoint(self):
        """Reddens when an open PR with no auto-merge returns to the merge
        question without asking whether it waits in a merge queue. Mutation:
        replace the open bullet with "report and return to step 7"."""
        _, bullets = _step_8_bullets()
        open_pr = bullets.get(_OPEN, "")
        assert "ask the user whether it is waiting in a merge queue" in open_pr, open_pr
        assert "If it is, follow the queued bullet" in open_pr, open_pr

    def test_a_closed_pr_returns_to_the_checkpoint(self):
        """Reddens when a PR closed without merging stops returning to step 7.
        Mutation: delete the closed bullet."""
        _, bullets = _step_8_bullets()
        assert bullets.get(_CLOSED, "").endswith("return to step 7."), bullets

    def test_continue_reviewing_reaches_the_state_check(self):
        """Reddens when "Continue reviewing" skips step 8, so a PR merged on
        GitHub meanwhile never reaches `/PACT:wrap-up`. Mutation: change "go to
        step 8" back to "return to step 7"."""
        step_7 = _section(_text("peer-review.md"), _STEP_7_ANCHOR, _STEP_8_ANCHOR)
        lines = [ln for ln in step_7.splitlines() if '**"Continue reviewing"**' in ln]
        assert len(lines) == 1, lines
        assert lines[0].rstrip().endswith("go to step 8"), lines[0]


class TestMergeHandsOffToWrapUp:
    def test_merge_option_ends_at_the_merge_and_the_next_step_names_wrap_up(self):
        """Reddens when an option that runs `gh pr merge` also names a
        `/PACT:` command, or when the next top-level step's heading does not
        name `/PACT:wrap-up`. Mutation: append ", then invoke `/PACT:wrap-up`"
        to the merge option, or delete peer-review step 8."""
        found = 0
        for path in sorted(_command_files()):
            text = path.read_text(encoding="utf-8")
            for m in _OPTION_BULLET_RE.finditer(text):
                clause = m.group(1)
                if "gh pr merge" not in clause:
                    continue
                found += 1
                assert not _PACT_COMMAND_RE.search(clause), (path.name, clause)
                assert path.name == "peer-review.md", path.name
                step_7 = _section(text, _STEP_7_ANCHOR, _STEP_8_ANCHOR)
                assert m.group(0) in step_7, "the merge option left step 7"
                heading = _next_top_level_step(text, m.end())
                assert heading == _STEP_8_HEADING, heading
                merged = _step_8_bullets()[1].get(_MERGED, "")
                assert "invoke `/PACT:wrap-up`" in merged, merged
        assert found, "no option runs `gh pr merge`; the extraction stopped matching"

    def test_review_hierarchy_creates_the_wrap_up_task_before_completing_review(self):
        """Reddens when peer-review's Task Hierarchy has no `TaskCreate` naming
        `/PACT:wrap-up`, or places it after the Review task completes.
        Mutation: delete hierarchy item 19."""
        text = _text("peer-review.md")
        block = _section(text, "## Task Hierarchy", "\n## ")
        lines = block.splitlines()
        create = [i for i, ln in enumerate(lines)
                  if "`TaskCreate`" in ln and "/PACT:wrap-up" in ln]
        complete = [i for i, ln in enumerate(lines)
                    if 'Review task status = "completed"' in ln]
        assert len(create) == 1, create
        assert complete, "hierarchy no longer completes the Review task"
        assert create[0] < complete[-1], (create, complete)

    def test_persona_recovery_routes_a_merged_pr_to_wrap_up(self):
        """Reddens when the persona's state-recovery next-action step stops
        routing a merged PR to `/PACT:wrap-up`, routes "all complete" to
        peer-review first, or moves out of the State Recovery section.
        Mutation: delete the merged-PR clause."""
        section = _section(PERSONA.read_text(encoding="utf-8"),
                           "## 6. State Recovery", "\n## ")
        lines = [ln for ln in section.splitlines() if ln.startswith("5. Next action:")]
        assert len(lines) == 1, lines
        line = lines[0]
        assert "merged PR" in line and "`/PACT:wrap-up`" in line, line
        assert line.index("`/PACT:wrap-up`") < line.index("all complete"), line

    def test_persona_keys_wrap_up_on_the_wrap_up_session_end(self):
        """Reddens when the persona decides "wrap-up has not run" from any
        signal other than a `session_end` with source wrap-up after the latest
        `review_dispatch`. Mutation: restore "no `session_consolidated` event
        in the journal"."""
        section = _section(PERSONA.read_text(encoding="utf-8"),
                           "## 6. State Recovery", "\n## ")
        line = next(ln for ln in section.splitlines() if ln.startswith("5. Next action:"))
        assert ('no `session_end` event with `"source": "wrap-up"`, `"pr_state": "MERGED"` '
                "and that PR's `pr_number`, at or after the latest `review_dispatch` event "
                "(at any time, when there is none)") in line, line
        assert "session_consolidated" not in line, line


# ---------------------------------------------------------------------------
# Teammate shutdown has one owner
# ---------------------------------------------------------------------------

_LLM_LOADED_GLOBS = ("commands/*.md", "agents/*.md", "protocols/*.md", "skills/*/SKILL.md")
_LLM_KNOWN_MEMBERS = {
    "commands/*.md": "commands/refresh.md",
    "agents/*.md": "agents/pact-orchestrator.md",
    "protocols/*.md": "protocols/pact-protocols.md",
    "skills/*/SKILL.md": "skills/pact-agent-teams/SKILL.md",
}


def _llm_loaded_files() -> list[Path]:
    return [
        path
        for pattern in _LLM_LOADED_GLOBS
        for path in _tracked_glob(
            REPO_ROOT, f"{PLUGIN.name}/{pattern}",
            f"{PLUGIN.name}/{_LLM_KNOWN_MEMBERS[pattern]}",
            keep_deleted=False,
        )
    ]


def test_deleted_tracked_llm_surface_is_not_read_back(tmp_path, monkeypatch):
    """The LLM-loaded population is read as text; a deleted member must drop.

    With ``keep_deleted=True`` the deleted path stays in ``_llm_loaded_files``
    and every pin that reads it raises FileNotFoundError.
    """
    repo = tmp_path / "repo"
    plugin = repo / "pact-plugin"
    commands = plugin / "commands"
    commands.mkdir(parents=True)
    known = commands / "refresh.md"
    known.write_text("known\n", encoding="utf-8")
    doomed = commands / "wrap-up.md"
    doomed.write_text("doomed\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "--", "pact-plugin"], cwd=repo, check=True)
    doomed.unlink()  # the index entry stays; the disk entry is gone
    monkeypatch.setitem(globals(), "REPO_ROOT", repo)
    monkeypatch.setitem(globals(), "PLUGIN", plugin)
    monkeypatch.setitem(globals(), "_LLM_LOADED_GLOBS", ("commands/*.md",))
    monkeypatch.setitem(globals(), "_LLM_KNOWN_MEMBERS",
                        {"commands/*.md": "commands/refresh.md"})

    files = _llm_loaded_files()

    assert known in files
    assert doomed not in files, (
        f"the deleted tracked {doomed.name} stayed in the LLM-loaded text "
        "population; every pin that reads it would raise FileNotFoundError")
    for path in files:  # the population is readable; that is the contract
        path.read_text(encoding="utf-8")


# A merge and `/PACT:wrap-up` joined by "or", in either order: the two offered
# as alternative end points ("until after PR merge or `/PACT:wrap-up`").
_MERGE_OR_WRAP_UP_RE = re.compile(
    r"\bmerge[a-z]*`?,?\s+or\s+(?:after\s+|until\s+|via\s+)?`?/PACT:wrap-up"
    r"|/PACT:wrap-up`?,?\s+or\s+(?:after\s+|until\s+)?(?:the\s+|a\s+|PR\s+|user\s+)*merge",
    re.IGNORECASE,
)


class TestShutdownOwner:
    def test_the_pattern_matches_the_alternative_form(self):
        """Non-vacuity control: reddens when the pattern stops matching the
        shape it exists to catch."""
        assert _MERGE_OR_WRAP_UP_RE.search("persist until after PR merge or `/PACT:wrap-up`.")
        assert _MERGE_OR_WRAP_UP_RE.search("run `/PACT:wrap-up` or merge the PR")

    def test_no_llm_loaded_sentence_offers_merge_or_wrap_up(self):
        """Reddens when any LLM-loaded file offers a merge and `/PACT:wrap-up`
        as alternatives. Mutation: restore the persona's "Teammates persist
        until after PR merge or `/PACT:wrap-up`."."""
        files = _llm_loaded_files()
        assert files, "no LLM-loaded files found"
        hits = []
        for path in files:
            text = path.read_text(encoding="utf-8")
            for m in _MERGE_OR_WRAP_UP_RE.finditer(text):
                hits.append((str(path.relative_to(PLUGIN)), text[:m.start()].count("\n") + 1, m.group(0)))
        assert not hits, hits


# A teammate-lifecycle verb whose end point is the merge alone: "Teammates
# persist until after user-authorized merge", "Shut down after ... user merge
# decision". Scanned per sentence and per table cell. "merge-ready" is a task
# state, not an end point.
_LIFECYCLE_KEYED_ON_MERGE_RE = re.compile(
    r"\b(?:shut(?:s|ting)?\s+(?:\w+\s+){0,3}?down|shutdown|persist(?:s|ed)?|"
    r"(?:keep|kept|stay|stays)\s+alive)\b"
    r"[^.|\n]*?\b(?:after|until|following)\b[^.|\n]*?\bmerge\b(?!-)",
    re.IGNORECASE,
)


def _sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+|\|", text) if s.strip()]


class TestTeammateLifecycleNotKeyedOnMerge:
    def test_the_pattern_matches_both_retired_shapes(self):
        """Non-vacuity control: the two sentences this pin retired, verbatim
        from the reference tree, must each match; the persist-state and
        merge-ready phrasings on the live tree must not."""
        for retired in (
            "Teammates persist until after user-authorized merge.",
            ("Shut down after all remediation complete + user merge decision "
             "(via `AskUserQuestion`)."),
        ):
            assert _LIFECYCLE_KEYED_ON_MERGE_RE.search(retired), retired
        for kept in (
            "Review task: in_progress (persists until merge-ready)",
            "Consolidate memory, persist state, shut down teammates",
        ):
            assert not _LIFECYCLE_KEYED_ON_MERGE_RE.search(kept), kept

    def test_no_llm_loaded_sentence_ends_teammates_at_the_merge(self):
        """Reddens when any LLM-loaded sentence or table cell shuts down, keeps
        alive or persists teammates until a merge without naming
        `/PACT:wrap-up` as the owner. Mutation: restore peer-review's "Teammates
        persist until after user-authorized merge."."""
        files = _llm_loaded_files()
        assert files, "no LLM-loaded files found"
        hits = []
        for path in files:
            for sentence in _sentences(path.read_text(encoding="utf-8")):
                if "/PACT:wrap-up" in sentence:
                    continue
                m = _LIFECYCLE_KEYED_ON_MERGE_RE.search(sentence)
                if m:
                    hits.append((str(path.relative_to(PLUGIN)), m.group(0)))
        assert not hits, hits


_COMPACT_NEXT_STEPS_START = "- [ ] **`TaskUpdate`**: Feature task status = \"completed\""
_COMPACT_NEXT_STEPS_END = "**If blocker reported**"


class TestComPACTEndOfFlow:
    def _block(self):
        return _section(_text("comPACT.md"), _COMPACT_NEXT_STEPS_START, _COMPACT_NEXT_STEPS_END)

    def test_the_caller_return_comes_before_the_shutdown_warning(self):
        """Reddens when comPACT tells the lead to ask before it tells a
        review-fixing comPACT to skip the question, or when the warning stops
        being conditional on asking. Mutation: restore "Ask first, then act."
        above the caller-return sentence."""
        block = self._block()
        caller = block.index("this comPACT is fixing review findings: skip the question below")
        warning = block.index("When you ask the question below, do not shut down specialists")
        question = block.index('"Work committed. What next?"')
        assert caller < warning < question, (caller, warning, question)
        assert "Ask first, then act." not in block, block

    def test_wrap_up_shuts_specialists_down_only_on_its_end_session_branch(self):
        """Reddens when the "Yes, create PR" row says `/PACT:wrap-up` shuts the
        specialists down without naming its end-session branch. Mutation:
        delete " on its end-session branch,"."""
        rows = [ln for ln in self._block().splitlines() if ln.startswith("| **Yes, create PR**")]
        assert len(rows) == 1, rows
        assert ("`/PACT:wrap-up` on its end-session branch, or `/PACT:pause`, shuts the "
                "specialists down later.") in rows[0], rows[0]


# ---------------------------------------------------------------------------
# The workflow chain
# ---------------------------------------------------------------------------

# An imperative hand-off: "invoke `/PACT:x`" or "**Invoke `/PACT:x`**". A
# mention ("happens during `/PACT:wrap-up`") or a "Run `/PACT:x`" is not an edge.
_EDGE_RE = re.compile(r"\b[Ii]nvoke\*{0,2}\s+`/PACT:([A-Za-z][A-Za-z-]*)`")
_WORKFLOWS = PLUGIN / "protocols" / "pact-workflows.md"
_CHAIN_RE = re.compile(r"^\*\*Chain\*\*: (.+?)\.(?: |$)", re.MULTILINE)


def _successor_graph():
    """{command stem: set of command stems it imperatively invokes}. A target
    that is a skill rather than a command (worktree-setup) is not a node."""
    stems = {p.stem for p in _command_files()}
    graph = {}
    for path in _command_files():
        targets = set(_EDGE_RE.findall(path.read_text(encoding="utf-8")))
        graph[path.stem] = targets & stems
    return graph


def _reaches(graph, start, goal, avoiding=frozenset()):
    seen, todo = set(), [start]
    while todo:
        node = todo.pop()
        if node == goal:
            return True
        if node in seen or node in avoiding:
            continue
        seen.add(node)
        todo.extend(graph.get(node, ()))
    return False


class TestWorkflowChain:
    def test_every_named_successor_exists(self):
        """Reddens when a command invokes `/PACT:x` and x is neither a command
        nor a skill. Mutation: rename a target to `/PACT:wrapup`."""
        stems = {p.stem for p in _command_files()}
        # THE POPULATION HERE IS DELIBERATELY THE WORKING TREE, not the git
        # index. The class closed in this file is SPURIOUS REDDENING: this
        # walk feeds a UNION, so an extra untracked member can only make the
        # assertion more permissive and can never turn it red from ambient
        # content. That is also its limit, and it is not the same property:
        # a permissive union can MASK a missing tracked successor (a
        # false-green), and masking is a separate concern this arm does not
        # claim. Do not "fix" it to tracked enumeration for the reddening
        # class; if masking is the concern, that needs its own arm.
        skills = {p.name for p in (PLUGIN / "skills").iterdir() if p.is_dir()}
        missing = []
        for path in _command_files():
            for target in _EDGE_RE.findall(path.read_text(encoding="utf-8")):
                if target not in stems | skills:
                    missing.append((path.name, target))
        assert not missing, missing

    def test_work_workflows_reach_wrap_up_only_through_peer_review(self):
        """Reddens when orchestrate or comPACT stops invoking peer-review,
        invokes wrap-up directly, or when peer-review stops invoking wrap-up.
        Mutation: change orchestrate's "**Invoke `/PACT:peer-review`**" to
        "**Run `/PACT:peer-review`**"."""
        graph = _successor_graph()
        assert "wrap-up" in graph["peer-review"], graph["peer-review"]
        for start in ("orchestrate", "comPACT"):
            assert "peer-review" in graph[start], (start, graph[start])
            assert _reaches(graph, start, "wrap-up"), (start, graph)
            assert not _reaches(graph, start, "wrap-up", avoiding={"peer-review"}), (
                start, graph)

    def test_the_chain_line_states_the_derived_chain(self):
        """Reddens when pact-workflows has no **Chain** line, or when the line's
        `/PACT:` sequence disagrees with the successor graph. Mutation: delete
        the Chain line, or swap peer-review and wrap-up in it."""
        family = _section(_WORKFLOWS.read_text(encoding="utf-8"), "## The PACT Workflow Family",
                          "### Lead-vs-Teammate")
        matches = _CHAIN_RE.findall(family)
        assert len(matches) == 1, matches
        stages = [s.strip() for s in matches[0].split("→")]
        named = [_PACT_COMMAND_RE.findall(s) for s in stages]
        assert [n for n in named if n] == [
            ["/PACT:orchestrate", "/PACT:comPACT"], ["/PACT:peer-review"], ["/PACT:wrap-up"],
        ], named
        graph = _successor_graph()
        for earlier, later in zip([n for n in named if n], [n for n in named if n][1:]):
            for a in earlier:
                for b in later:
                    assert b.split(":")[1] in graph[a.split(":")[1]], (a, b, graph)


# A verb other than "invoke" placed directly before a `/PACT:` command: the
# successor graph above counts only "invoke", so a hand-off worded this way
# drops its edge without reddening anything.
_OTHER_HANDOFF_VERB_RE = re.compile(
    r"\b(?:run|use|execute|call|start|launch|trigger|begin|switch\s+to|go\s+to|"
    r"proceed\s+(?:to|with)|continue\s+with|hand\s+off\s+to)\*{0,2}\s+`?/PACT:",
    re.IGNORECASE,
)

# The lead's own end-of-flow hand-offs outside CHECKPOINTS: orchestrate ends by
# invoking peer-review.
_LEAD_HANDOFF_STEPS = (
    ("orchestrate.md", "6. **Invoke `/PACT:peer-review`**", "\n"),
)


def _lead_handoff_clauses():
    out = []
    for name, anchor, end, extract, _terminal in CHECKPOINTS:
        if name in USER_FACING:
            continue
        for clause in extract(_section(_text(name), anchor, end)):
            out.append((name, clause))
    for name, anchor, end in _LEAD_HANDOFF_STEPS:
        out.append((name, _section(_text(name), anchor, end)))
    return out


class TestHandOffsUseInvoke:
    def test_the_pattern_matches_the_dropped_shapes(self):
        """Non-vacuity control: the shapes that would drop an edge match; the
        counted shape and a plain mention do not."""
        for dropped in ("Run `/PACT:peer-review`", "**Run `/PACT:peer-review`**",
                        "use `/PACT:pause`", "proceed to `/PACT:wrap-up`"):
            assert _OTHER_HANDOFF_VERB_RE.search(dropped), dropped
        for kept in ("Invoke `/PACT:peer-review`", "more work may follow via `/PACT:comPACT`"):
            assert not _OTHER_HANDOFF_VERB_RE.search(kept), kept

    def test_every_lead_handoff_clause_is_checked(self):
        """Non-vacuity control: reddens when the lead-facing set shrinks below
        one clause per lead-facing checkpoint plus orchestrate's final step."""
        names = {n for n, _ in _lead_handoff_clauses()}
        expected = {c[0] for c in CHECKPOINTS if c[0] not in USER_FACING} | {
            s[0] for s in _LEAD_HANDOFF_STEPS}
        assert names == expected, sorted(names ^ expected)

    def test_end_of_flow_handoffs_are_introduced_with_invoke(self):
        """Reddens when a lead-facing end-of-flow hand-off names its successor
        with a verb other than "invoke", which the successor graph would not
        count. Mutation: change peer-review's "invoke `/PACT:pause`" option to
        "run `/PACT:pause`"."""
        bad = [(n, c) for n, c in _lead_handoff_clauses() if _OTHER_HANDOFF_VERB_RE.search(c)]
        assert not bad, bad
        # Every lead-facing clause that names a successor at all names one edge.
        no_edge = [(n, c) for n, c in _lead_handoff_clauses()
                   if _PACT_COMMAND_RE.search(c) and not _EDGE_RE.search(c)
                   and not _EXPLICIT_RETURN_RE.search(c)]
        assert not no_edge, no_edge


# ---------------------------------------------------------------------------
# imPACT returns to its caller
# ---------------------------------------------------------------------------

class TestImpactReturnsToCaller:
    def test_every_outcome_resumes_the_invoking_workflow(self):
        """Reddens when the paragraph after imPACT's Outcomes table stops
        resuming the blocked workflow, or allows starting a new one. Mutation:
        delete the **Return to the caller** paragraph."""
        text = _text("imPACT.md")
        after_table = _section(text, "## Outcomes", "**When to consider rePACT**")
        paras = [p for p in after_table.split("\n\n") if p.startswith("**Return to the caller**")]
        assert len(paras) == 1, paras
        rule = paras[0]
        assert "After the chosen outcome" in rule, rule
        assert "resume the workflow whose task the blocker blocked" in rule, rule
        assert "Never start a new workflow from imPACT" in rule, rule

    def test_retry_continues_the_invoking_workflow(self):
        """Reddens when the retry step stops sending the lead back into the
        invoking workflow, or the step leaves the Phase Re-Entry section.
        Mutation: drop the appended clause."""
        section = _section(_text("imPACT.md"), "## Phase Re-Entry Task Protocol", None)
        lines = [ln for ln in section.splitlines() if "**Retry the current phase**" in ln]
        assert len(lines) == 1, lines
        assert lines[0].rstrip().endswith("then continue the invoking workflow from that phase"), lines[0]


# ---------------------------------------------------------------------------
# A reopened finding class fails the cycle
# ---------------------------------------------------------------------------

class TestFailedCycleRule:
    def test_failed_cycle_counts_a_reopened_class(self):
        """Reddens when peer-review's failed-cycle rule stops counting a finding
        in an already-closed class, or stops defining a class. Mutation: delete
        the clause "OR raises a finding in a class an earlier cycle already
        closed"."""
        section = _section(_text("peer-review.md"), "## Remediation Task State",
                           "### Verify-Only Re-Review")
        paras = [p for p in section.split("\n\n") if p.startswith("**Failed cycle**:")]
        assert len(paras) == 1, paras
        rule = paras[0]
        assert "leaves a blocking finding open" in rule, rule
        assert "raises a finding in a class an earlier cycle already closed" in rule, rule
        assert "A finding's class is one sentence naming the behaviour that fails" in rule, rule

    def test_closed_classes_persist_with_the_cycle_count(self):
        """Reddens when the closed finding classes stop being written in the
        same `TaskUpdate` as the cycle count, or stop being read back before a
        cycle is classified. Mutation: drop "closed_finding_classes" from the
        persist call."""
        section = _section(_text("peer-review.md"), "## Remediation Task State",
                           "### Verify-Only Re-Review")
        paras = [p for p in section.split("\n\n") if p.startswith("**Persist the cycle state**:")]
        assert len(paras) == 1, paras
        rule = paras[0]
        assert ('metadata={"remediation_cycle_count": N, "closed_finding_classes": [...]}'
                in rule), rule
        assert "read `remediation_cycle_count`" in rule and "`closed_finding_classes`" in rule, rule
        assert "Write the whole list each time." in rule, rule
        assert "Decide whether a cycle failed against that list." in rule, rule

    def test_termination_reads_through_the_definition(self):
        """Reddens when the remediation termination rule counts something other
        than failed cycles. Mutation: restore "If blocking items persist after 2
        fix-verify cycles"."""
        step = _section(_text("peer-review.md"), "4. Handle recommendations by severity",
                        "\n5. State merge readiness")
        lines = [ln for ln in step.splitlines() if "**Termination**:" in ln]
        assert len(lines) == 1, lines
        assert "After 2 failed cycles (see **Failed cycle** above)" in lines[0], lines[0]


# ---------------------------------------------------------------------------
# Wrap-up records the PR state its cleanup branch is chosen from
# ---------------------------------------------------------------------------

_WRAP_UP_RECORD = """python3 "{plugin_root}/hooks/shared/wrap_up_record.py" --session-dir '{session_dir}'"""


class TestWrapUpRecordsItsBranch:
    def _step(self, n, title, nxt):
        return _section(_text("wrap-up.md"), f"## {n}. {title}", f"## {nxt}")

    def test_the_record_is_written_whether_or_not_the_drain_confirmed(self):
        """Reddens when step 5 gates the wrap-up record on the secretary's
        confirmation. Mutation: delete "Then still run the journal block
        below." from item 3."""
        step = self._step(5, "Journal Drain-Before-Close", "6. Worktree Cleanup")
        items = [ln for ln in step.splitlines() if ln.startswith("3. **If secretary cannot confirm**")]
        assert len(items) == 1, items
        assert items[0].rstrip().endswith("Then still run the journal block below."), items[0]
        events = [p for p in step.split("\n\n") if p.startswith("**Journal events**:")]
        assert len(events) == 1, events
        assert "whether or not the secretary confirmed" in events[0], events[0]

    def test_step_5_reads_the_pr_state_once_and_before_the_consolidation_branch(self):
        """Reddens when the record write leaves step 5, appears twice, or
        moves inside the consolidation `case`. Mutation: move the CLI line below
        `case '{consolidation_ran}' in`."""
        step = self._step(5, "Journal Drain-Before-Close", "6. Worktree Cleanup")
        assert step.count(_WRAP_UP_RECORD) == 1, step.count(_WRAP_UP_RECORD)
        assert step.index(_WRAP_UP_RECORD) < step.index("case '{consolidation_ran}' in")
        assert "--type session_end" not in step, "a second session_end write is back"

    def test_step_6_reuses_the_recorded_state_and_never_reads_again(self):
        """Reddens when step 6 runs its own `gh pr view`, or branches on
        anything but the recorded `pr_state`. Mutation: restore step 6's
        `gh pr view --json state,...` block."""
        step = self._step(6, "Worktree Cleanup", "7. Task Audit")
        assert "gh pr view --json" not in step, step[:400]
        assert "do NOT run `gh pr view` again" in step
        heads = [ln.split("):", 1)[0] for ln in step.splitlines() if ln.startswith(("**A —", "**B —", "**C —", "**D —"))]
        assert heads == [
            '**A — PR is MERGED** (`pr_state == "MERGED"`',
            '**B — No PR exists** (`pr_state == "NONE"`',
            '**C — PR exists but is not merged** (`pr_state` is `"OPEN"` or `"CLOSED"`',
            '**D — PR state unreadable** (`pr_state == "UNKNOWN"`',
        ], heads

    def test_branch_c_keeps_its_own_paragraph_and_d_follows_it(self):
        """Reddens when a branch is inserted between branch C and C's
        no-propagate paragraph, when D leaves the end of the branch list, or
        when step 6 still counts three branches. Mutation: move branch D back
        above C's "Send NO propagate request" paragraph."""
        step = self._step(6, "Worktree Cleanup", "7. Task Audit")
        paras = step.split("\n\n")
        c = next(i for i, p in enumerate(paras) if p.startswith("**C — PR exists but is not merged**"))
        assert paras[c + 1].startswith("**Send NO propagate request on this branch"), paras[c + 1][:80]
        assert paras[c + 2].startswith("**D — PR state unreadable**"), paras[c + 2][:80]
        assert paras[c + 3].startswith("> **Non-mocked seam-integration-test gate"), paras[c + 3][:80]
        assert "three branches" not in step, "step 6 still counts three branches"

    def test_a_failed_record_takes_branch_d_without_a_new_read(self):
        """Reddens when step 6 stops routing a failed or silent step-5 block
        to branch D, or lets the lead re-read the PR to fill the gap. Mutation:
        delete the failed-block sentence from the step-6 opening."""
        intro = self._step(6, "Worktree Cleanup", "7. Task Audit").split("\n\n")[1]
        assert ("If the step-5 block failed (non-zero exit) or printed no `pr_state` line, "
                "take branch D and report that the wrap-up record was not written; do not run "
                "`gh pr view` to fill the gap.") in intro, intro

    def test_step_5_names_the_six_lines_with_pr_source(self):
        """Reddens when step 5 stops listing `pr_source` among the lines the
        record prints. Mutation: restore "five `key=value` lines"."""
        step = self._step(5, "Journal Drain-Before-Close", "6. Worktree Cleanup")
        assert ("six `key=value` lines (`pr_state`, `pr_number`, `branch`, `head_owner`, "
                "`head_repo`, `pr_source`)") in step

    def test_a_review_sourced_record_takes_no_branch(self):
        """Reddens when step 6 lets a record read from the review run a branch,
        asks for a full wrap-up re-run, or guesses a directory. Mutations:
        delete the review sentence; replace its continuation with "run
        /PACT:wrap-up again"; delete the no-worktree clause; delete the
        missing-`pr_source` clause; delete the second-review clause; drop
        `--porcelain` or the exact `branch refs/heads/<BRANCH>` match."""
        intro = self._step(6, "Worktree Cleanup", "7. Task Audit").split("\n\n")[1]
        for phrase in (
            "If it printed no `pr_source` line, take branch D.",
            "If `pr_source` is `review`, take no branch, whatever `pr_state` says",
            ("run `git worktree list --porcelain` and find the entry whose `branch` line is exactly "
             "`branch refs/heads/<BRANCH>`"),
            "`cd` into the path on that entry's `worktree` line",
            ("run step 5's `wrap_up_record.py` command there, and continue from step 6 with its output, "
             "in this same run: steps 1-4 are not repeated, and steps 7 and 8 run once, after that. "
             "If that output's `pr_source` is also `review`, take branch D."),
            "If no entry matches exactly, report that and take no branch.",
        ):
            assert phrase in intro, (phrase, intro)
        assert "/PACT:wrap-up again" not in intro, intro
        assert "in `git worktree list`" not in intro, "a non-exact worktree lookup is back"
        assert intro.index("take branch D and report") < intro.index("If `pr_source` is `review`"), intro

    def test_an_unreadable_state_touches_nothing(self):
        """Reddens when the UNKNOWN branch cleans up, deletes or pauses.
        Mutation: add "Invoke `/PACT:worktree-cleanup`." to branch D."""
        step = self._step(6, "Worktree Cleanup", "7. Task Audit")
        d = step[step.index("**D — PR state unreadable**"):]
        assert "run no cleanup and no delete, and write no `session_paused` event" in d, d
        for forbidden in ("/PACT:worktree-cleanup", "git branch -D", "--delete", "TaskStop"):
            assert forbidden not in d, (forbidden, d)


class TestStateRecoveryEventsTable:
    def _rows(self):
        text = _text("protocols/pact-state-recovery.md")
        return {ln.split("|")[1].strip(): ln for ln in text.splitlines()
                if ln.startswith("| `session_")}

    def test_session_end_documents_the_wrap_up_source(self):
        """Reddens when the events table stops naming the optional `source`
        fields, what a wrap-up `session_end` records, the no-review case, or the
        paused-claim retirement. Mutation: delete "(at any time, when there is
        none)" or the paused-claim clause."""
        row = self._rows()["`session_end`"]
        assert "`source`, `pr_state`, `pr_number`, `pr_source` (optional, wrap-up:" in row, row
        assert "and `cwd` when the current directory is that PR's worktree or `review` when the state came from the review record outside it)" in row, row
        assert ("A wrap-up `session_end` with `pr_state` `MERGED` and a PR's `pr_number`, at or "
                "after the latest `review_dispatch` (at any time, when there is none), records that "
                "wrap-up closed that merged PR") in row, row
        assert ("one at or after a `session_paused` event for that PR also retires that paused "
                "claim") in row, row

    def test_a_consolidation_never_silences_a_merged_pr(self):
        """Reddens when the table claims a consolidation silences SessionEnd
        regardless of PR state, or omits the unreadable-state case. Mutation:
        restore "regardless of PR state", or drop "or one whose state cannot be
        read"."""
        row = self._rows()["`session_consolidated`"]
        assert "regardless of PR state" not in row, row
        assert "for an open PR or one whose state cannot be read, never for a merged one" in row, row


# ---------------------------------------------------------------------------
# A caller check returns only to the review of the current branch
# ---------------------------------------------------------------------------

_CALLER_CHECK_SITES = (
    "commands/orchestrate.md",
    "commands/comPACT.md",
    "protocols/pact-workflows.md",
    "protocols/pact-protocols.md",
)
# (start, end) of the region each site's caller check must sit in.
_CALLER_CHECK_REGIONS = {
    "commands/orchestrate.md": ("## After All Phases Complete", None),
    "commands/comPACT.md": ('- [ ] **`TaskUpdate`**: Feature task status = "completed"',
                            "**If blocker reported**"),
    "protocols/pact-workflows.md": ("### After Specialist Completes", "**If blocker reported**"),
    "protocols/pact-protocols.md": ("### After Specialist Completes", "**If blocker reported**"),
}
_CURRENT_REVIEW = (
    "an `in_progress` Review task whose subject ends with `({branch})`, where "
    "{branch} is the output of `git branch --show-current`"
)


def _caller_checks(text):
    return [ln for ln in text.splitlines()
            if "Review task" in ln and "fixing review findings" in ln]


class TestCallerCheckNamesTheCurrentReview:
    def test_review_subject_carries_the_branch(self):
        """Reddens when peer-review's Review task subject stops naming the
        branch the caller checks match on. Mutation: restore the subject
        "Review: {feature}"."""
        block = _section(_text("peer-review.md"), "## Task Hierarchy", "\n## ")
        items = [ln for ln in block.splitlines() if "`TaskCreate`: Review task" in ln]
        assert len(items) == 1, items
        assert '"Review: {feature} ({branch})"' in items[0], items[0]
        assert "git branch --show-current" in items[0], items[0]

    def test_every_caller_check_names_the_current_branch_review(self):
        """Reddens when a site that returns to a calling review accepts any
        `in_progress` Review task, or when a site's check disappears.
        Mutation: replace "whose subject ends with `({branch})`" with "whose
        subject names the branch" at any one site."""
        bad = []
        for rel in _CALLER_CHECK_SITES:
            checks = _caller_checks(_section(_text(rel), *_CALLER_CHECK_REGIONS[rel]))
            if len(checks) != 1:
                bad.append((rel, f"{len(checks)} caller checks"))
            elif _CURRENT_REVIEW not in checks[0]:
                bad.append((rel, checks[0]))
        assert not bad, bad

    def test_no_other_file_carries_a_caller_check(self):
        """Reddens when a caller check appears outside the listed sites, so
        the per-site arm above cannot miss a new one."""
        found = set()
        for path in _llm_loaded_files():
            if _caller_checks(path.read_text(encoding="utf-8")):
                found.add(str(path.relative_to(PLUGIN)))
        assert found == set(_CALLER_CHECK_SITES), sorted(found ^ set(_CALLER_CHECK_SITES))
