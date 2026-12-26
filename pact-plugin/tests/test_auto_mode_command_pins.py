"""Structural and prose pins for commands/auto-mode.md.

The R18 answer table, the stop-before-merge clause, the never-merge section,
the argument-hint and the command's script surface are LLM-loaded instruction
prose: the only executable contract for them is a pin. Each of the 15 answer
rows is pinned separately against its own table row, so a literal that
survives only in a neighbouring row or in the preamble cannot satisfy it.
The mutation arms at the bottom delete or invert each row's anchor in memory
and assert THAT row's arm reds, so these pins fail when the clause they
protect is removed rather than merely when a token disappears from the file.
"""

from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_ROOT.parent
COMMAND = PLUGIN_ROOT / "commands" / "auto-mode.md"
SCRIPT = PLUGIN_ROOT / "scripts" / "auto_mode.py"

ANSWER_HEADER = ("#", "Workflow checkpoint", "Fixed auto-mode answer")

# Per-row contract: (checkpoint literals, answer literals, forbidden answer
# literals). Literals are exact substrings as they appear in the row's cell;
# they come from architecture section 7 and the shipped command text.
ROW_SPECS = {
    1: {
        "checkpoint": (
            "PENDING APPROVAL",
            "APPROVED",
            "IN_PROGRESS",
            "overwrite/rename/cancel",
        ),
        "answer": (
            "**Park**",
            "resumed job",
            "recorded plan path",
            "skips this question",
            "continues from the plan",
        ),
    },
    2: {
        "checkpoint": ("Open Questions > Require User Decision", "decision questions"),
        "answer": (
            "policy `rules`",
            "item's plan",
            "recorded owner answers",
            "otherwise **park**",
        ),
    },
    3: {
        "checkpoint": ('"await user approval or feedback"',),
        "answer": (
            "**Implicit approval of the plan plan-mode recommends**",
            "proceed to orchestrate/comPACT",
        ),
    },
    4: {
        "checkpoint": ("recommends an alternative command",),
        "answer": ("**Follow the recommendation**", "hand off to comPACT"),
    },
    5: {
        "checkpoint": (
            '"This task appears routine. Which workflow?"',
            '"comPACT (Recommended)"',
            '"Full orchestrate"',
        ),
        "answer": (
            '**"comPACT (Recommended)"**',
            "variety Low (4\u20136) \u2192 comPACT",
            "higher \u2192 orchestrate",
        ),
    },
    6: {
        "checkpoint": ('"Which specialist should handle this task?"',),
        "answer": ("**Park**", "do not guess a specialist"),
    },
    7: {
        "checkpoint": (
            '"Work committed. What next?"',
            '"Yes, create PR"',
            '"Continue working"',
            '"Pause work for now"',
        ),
        "answer": ('**"Yes, create PR"**', "invoke peer-review"),
    },
    8: {
        "checkpoint": (
            '"Would you like to review the minor and future recommendations?"',
            '"Yes" / "No"',
        ),
        "answer": ('**"Yes"**.',),
    },
    9: {
        "checkpoint": ('"Yes" / "No" / "More context"',),
        "answer": ('**"Yes"** (fix it).',),
    },
    10: {
        "checkpoint": (
            '"Create GitHub issue" / "Skip" / "Address now" / "More context"',
        ),
        "answer": ('**"Address now"** (fix it in this PR).',),
    },
    11: {
        "checkpoint": (
            '"Decline it" / "Run one more verify-only re-review round"',
        ),
        "answer": (
            '**"Run one more verify-only re-review round"**',
            "once per finding per review round",
            "**park**",
        ),
    },
    12: {
        "checkpoint": ("reviewer open_questions and cold open-questions rows",),
        "answer": (
            "Record a disposition from the plan, policy or evidence when settled",
            "otherwise **park**",
        ),
    },
    13: {
        "checkpoint": (
            "Step 7 Merge Authorization checkpoint",
            '"Yes, merge" / "Continue reviewing" / "Pause work for now"',
        ),
        "answer": (
            "**Do not ask; stop before the checkpoint.**",
            "Record the review verdict and run `gate`",
            "on `allow`, park the PR for the owner's merge",
            'Never choose "Yes, merge"',
        ),
        "forbidden_answer": (
            '**"Yes, merge"**',
            "Always choose",
        ),
    },
    14: {
        "checkpoint": ("worktree-setup branch-already-exists question",),
        "answer": (
            "Avoided by deterministic unique branch names (`auto-mode/<motion>-<slug>`)",
            "unexpected collision",
            "**park**",
        ),
    },
    15: {
        "checkpoint": ("Any other `AskUserQuestion`",),
        "answer": ("**Park**.",),
    },
}


def _split_cells(line: str) -> list[str]:
    parts = line.strip().split("|")
    if parts and parts[0].strip() == "":
        parts = parts[1:]
    if parts and parts[-1].strip() == "":
        parts = parts[:-1]
    return [cell.strip() for cell in parts]


def _answer_rows(text: str) -> dict[int, dict[str, str]]:
    """Parse the R18 answer table into {row number: {'checkpoint', 'answer'}}."""
    lines = text.splitlines()
    rows: dict[int, dict[str, str]] = {}
    in_table = False
    for line in lines:
        if not line.lstrip().startswith("|"):
            if in_table:
                break
            continue
        cells = _split_cells(line)
        if tuple(cells) == ANSWER_HEADER:
            in_table = True
            continue
        if not in_table:
            continue
        if all(set(cell) <= {"-", ":"} for cell in cells):
            continue
        if len(cells) != 3 or not cells[0].isdigit():
            raise AssertionError(f"malformed answer-table row: {line!r}")
        number = int(cells[0])
        if number in rows:
            raise AssertionError(f"duplicate answer-table row {number}")
        rows[number] = {"checkpoint": cells[1], "answer": cells[2]}
    return rows


def _row_violations(text: str, number: int) -> list[str]:
    spec = ROW_SPECS[number]
    rows = _answer_rows(text)
    if number not in rows:
        return [f"row {number}: missing from the answer table"]
    row = rows[number]
    problems: list[str] = []
    for literal in spec["checkpoint"]:
        if literal not in row["checkpoint"]:
            problems.append(
                f"row {number} checkpoint: missing literal {literal!r}"
            )
    for literal in spec["answer"]:
        if literal not in row["answer"]:
            problems.append(f"row {number} answer: missing literal {literal!r}")
    for literal in spec.get("forbidden_answer", ()):
        if literal in row["answer"]:
            problems.append(
                f"row {number} answer: forbidden literal {literal!r} present"
            )
    return problems


def _mutate_row(text: str, number: int, old: str, new: str) -> str:
    """Replace `old` with `new` only inside the line for answer row `number`."""
    lines = text.splitlines()
    changed = False
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("|"):
            continue
        cells = _split_cells(line)
        if len(cells) == 3 and cells[0].isdigit() and int(cells[0]) == number:
            if old not in line:
                raise AssertionError(f"row {number} does not contain {old!r}")
            lines[index] = line.replace(old, new)
            changed = True
            break
    if not changed:
        raise AssertionError(f"answer row {number} not found")
    out = "\n".join(lines)
    if text.endswith("\n"):
        out += "\n"
    return out


def _frontmatter(text: str) -> list[str]:
    lines = text.splitlines()
    assert lines and lines[0] == "---", "command must open with a YAML frontmatter delimiter"
    closing = [i for i in range(1, len(lines)) if lines[i] == "---"]
    assert closing, "command frontmatter must close with a --- delimiter"
    return lines[1 : closing[0]]


class TestCommandFrontmatter:
    def test_frontmatter_has_description_and_exact_argument_hint(self):
        text = COMMAND.read_text(encoding="utf-8")
        frontmatter = _frontmatter(text)
        descriptions = [
            line for line in frontmatter if line.startswith("description:")
        ]
        assert len(descriptions) == 1
        assert descriptions[0].split(":", 1)[1].strip()
        hints = [line for line in frontmatter if line.startswith("argument-hint:")]
        assert hints == ['argument-hint: "[status | dry-run | answer <item> <text>]"']
        hint_value = hints[0].split(":", 1)[1].strip().strip('"')
        assert "dry-run" in hint_value
        assert not hint_value.rstrip("]").rstrip().endswith("-")

    def test_hyphenated_command_name_and_underscored_script_path(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert COMMAND.name == "auto-mode.md"
        assert "auto-mode.py" not in text
        assert "auto_mode.md" not in text
        assert '{plugin_root}/scripts/auto_mode.py' in text


class TestArgumentModesAndScriptSurface:
    def test_reads_arguments_and_pins_the_three_argument_modes(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert "$ARGUMENTS" in text
        assert 'python3 "{plugin_root}/scripts/auto_mode.py" status' in text
        assert 'python3 "{plugin_root}/scripts/auto_mode.py" dry-run' in text
        assert (
            'python3 "{plugin_root}/scripts/auto_mode.py" answer --item <item> '
            '--text "<text>"'
        ) in text

    def test_run_loop_names_the_deterministic_subcommands(self):
        text = COMMAND.read_text(encoding="utf-8")
        for invocation in (
            'python3 "{plugin_root}/scripts/auto_mode.py" begin',
            'python3 "{plugin_root}/scripts/auto_mode.py" select',
            'python3 "{plugin_root}/scripts/auto_mode.py" job --token <t> --item <item_key>',
            'python3 "{plugin_root}/scripts/auto_mode.py" check --token <t> --pr <n>',
            'python3 "{plugin_root}/scripts/auto_mode.py" review --token <t> --pr <n>',
            'python3 "{plugin_root}/scripts/auto_mode.py" gate --token <t> --pr <n>',
            'python3 "{plugin_root}/scripts/auto_mode.py" park --token <t> --item <key>',
            'python3 "{plugin_root}/scripts/auto_mode.py" job-end --token <t> --job <job_id>',
            'python3 "{plugin_root}/scripts/auto_mode.py" digest',
            'python3 "{plugin_root}/scripts/auto_mode.py" end --token <t>',
        ):
            assert invocation in text, invocation

    def test_referenced_workflow_files_exist(self):
        text = COMMAND.read_text(encoding="utf-8")
        for relative in (
            "commands/plan-mode.md",
            "commands/orchestrate.md",
            "commands/comPACT.md",
            "commands/peer-review.md",
            "skills/worktree-setup/SKILL.md",
        ):
            assert f"{{plugin_root}}/{relative}" in text, relative
            assert (PLUGIN_ROOT / relative).is_file(), relative


class TestCommandProseContracts:
    def test_no_forbidden_placeholders_or_spawn_syntax(self):
        text = COMMAND.read_text(encoding="utf-8")
        for forbidden in (
            "~/.claude",
            "CLAUDE_PLUGIN_ROOT",
            "Agent(",
            "backlog.py",
            "follow the steps for [Teachback-Gated Dispatch]",
        ):
            assert forbidden not in text, forbidden
        assert "{plugin_root}" in text

    def test_loop_stops_before_merge_authorization_checkpoint(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert text.count("stopping before Step 7 (Merge Authorization)") == 1

    def test_never_merge_section_pins_the_destructive_boundaries(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert "## Never merge" in text
        for clause in (
            "Auto-mode never merges a PR, never pushes to the default branch, "
            "never closes a PR, and never deletes a branch.",
            "Never run a merge, never present or choose a merge-authorization prompt, "
            "and stop peer-review before its Merge Authorization checkpoint.",
            "A merge-ready PR stays open and is reported in the digest for the owner to merge.",
        ):
            assert clause in text, clause

    @pytest.mark.parametrize("target", [COMMAND, SCRIPT], ids=["command", "script"])
    def test_no_merge_or_remote_write_command_in_command_or_script(self, target):
        text = target.read_text(encoding="utf-8")
        for forbidden in (
            "gh pr merge",
            "gh pr close",
            "gh pr reopen",
            "gh pr edit",
            "git push",
            "enqueuePullRequest",
            "deleteBranchOnMerge",
            '"pr", "merge"',
            "'pr', 'merge'",
        ):
            assert forbidden not in text, (target.name, forbidden)


class TestAnswerTablePins:
    def test_answer_table_has_exactly_rows_1_through_15(self):
        rows = _answer_rows(COMMAND.read_text(encoding="utf-8"))
        assert sorted(rows) == list(range(1, 16))

    def test_preamble_parks_unlisted_and_undecidable_checkpoints(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert "Any checkpoint not listed here" in text
        assert "parks the item (`park --needs owner`) and ends the job" in text

    @pytest.mark.parametrize("number", sorted(ROW_SPECS))
    def test_answer_row_pin(self, number):
        problems = _row_violations(COMMAND.read_text(encoding="utf-8"), number)
        assert problems == []


class TestAnswerTableMutationArms:
    @pytest.mark.parametrize("number", sorted(ROW_SPECS))
    def test_deleting_row_anchor_reds_only_that_row(self, number):
        text = COMMAND.read_text(encoding="utf-8")
        baseline = {row: _row_violations(text, row) for row in ROW_SPECS}
        assert baseline[number] == [], (
            f"row {number} is already broken before the mutation, so a red "
            f"cannot be attributed to the deleted anchor: {baseline[number]}"
        )
        anchor = ROW_SPECS[number]["answer"][0]
        mutated = _mutate_row(text, number, anchor, "")
        assert _row_violations(mutated, number), (
            f"deleting {anchor!r} from row {number} did not red its arm"
        )
        for other in ROW_SPECS:
            if other == number:
                continue
            after = _row_violations(mutated, other)
            assert after == baseline[other], (
                f"row {number} mutation changed row {other}'s diagnostics "
                f"from {baseline[other]!r} to {after!r}; a non-empty baseline "
                f"means row {other} was already broken before this mutation "
                f"and the red must not be attributed to row {number}"
            )

    def test_row_13_stop_clause_reds_under_delete_and_invert(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _row_violations(text, 13) == [], (
            "row 13 is already broken before any mutation"
        )
        anchor = "**Do not ask; stop before the checkpoint.**"
        deleted = _mutate_row(text, 13, anchor, "")
        assert any("stop before the checkpoint" in p for p in _row_violations(deleted, 13))
        inverted = _mutate_row(text, 13, anchor, '**"Yes, merge"**')
        problems = _row_violations(inverted, 13)
        assert any("stop before the checkpoint" in p for p in problems)
        assert any("forbidden" in p for p in problems)
        never_choose = _mutate_row(text, 13, "Never choose", "Always choose")
        assert any("Never choose" in p for p in _row_violations(never_choose, 13))
