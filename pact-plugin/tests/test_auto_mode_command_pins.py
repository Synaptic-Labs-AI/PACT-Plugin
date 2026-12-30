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

import re
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_ROOT.parent
COMMAND = PLUGIN_ROOT / "commands" / "auto-mode.md"
SCRIPT = PLUGIN_ROOT / "scripts" / "auto_mode.py"

ANSWER_HEADER = ("#", "Workflow checkpoint", "Fixed auto-mode answer")

# Tokens that would mean auto-mode is trying to merge, close, delete or
# force-write on the remote. Covers the gh verbs, the GraphQL merge mutations,
# local branch deletion and REST delete shapes.
FORBIDDEN_NO_MERGE_TOKENS = (
    "gh pr merge",
    "gh pr close",
    "gh pr reopen",
    "gh pr edit",
    "git push",
    "enqueuePullRequest",
    "deleteBranchOnMerge",
    '"pr", "merge"',
    "'pr', 'merge'",
    "mergePullRequest",
    "pullRequestMerge",
    "git branch -D",
    "git branch -d",
    "gh api -X DELETE",
    "-XDELETE",
    '-X", "DELETE"',
    "'-X', 'DELETE'",
)

# The command legitimately documents the step-8 publish push, so its arm
# applies the same list without the bare `git push` token and pins the exact
# allowed push invocations separately. The script keeps the full list.
FORBIDDEN_COMMAND_TOKENS = tuple(
    token for token in FORBIDDEN_NO_MERGE_TOKENS if token != "git push"
)
ALLOWED_COMMAND_PUSHES = (
    "git push -u origin auto-mode/<motion>-<item-slug>",
    'git push origin "HEAD:$head_ref"',
)
ROW1_OWNER_ANSWER_FIRST_LITERAL = "Apply the latest `owner_answer` first"
ROW14_SLUG_LITERAL = (
    "the slug appends an 8-hex SHA-256 of `item_key` to its readable form (step 4), "
    "so distinct item keys differ except on a low-probability 8-hex prefix collision, "
    "which lands here as an existing branch"
)
ROW14_CHECKOUT_LITERAL = (
    'when the question fires, run `status`, read `state_dir` from its JSON, and read `<state_dir>/ledger.jsonl` read-only (never write it): a ledger row with `event: "job"`, `item_key` equal to this item\'s key and recorded `branch` equal to `auto-mode/<motion>-<item-slug>` means the branch is this item\'s own prior auto-mode branch (a closed-unmerged retry whose worktree is gone) — answer **Check out existing branch** and continue; a ledger row with `event: "job"` naming this branch for a different `item_key` is an unexpected collision (including a slug collision) — **park**; with no ledger row naming this branch, the deterministic `auto-mode/<motion>-<item-slug>` branch (only auto-mode creates `auto-mode/` branches) is this item\'s own interrupted attempt from before the step-5 job row — answer **Check out existing branch** and continue.'
)
ROW1_STATE_OPTION_LITERALS = (
    "`PENDING APPROVAL` offers `Overwrite existing plan` / `Rename new plan` / `Cancel`",
    "`APPROVED` offers `Overwrite (plan not yet started)` / `Cancel`",
    "`IN_PROGRESS` offers `Overwrite anyway` / `Cancel` (a `SUPERSEDED` plan asks no question)",
)
STEP6_STATE_SPECIFIC_SENTENCE = (
    "At the existing-plan question, apply the latest `owner_answer` first when it "
    "unambiguously matches one of the question's state-specific options "
    "(`PENDING APPROVAL`: `Overwrite existing plan` / `Rename new plan` / `Cancel`; "
    "`APPROVED`: `Overwrite (plan not yet started)` / `Cancel`; "
    "`IN_PROGRESS`: `Overwrite anyway` / `Cancel`); otherwise, apply the reuse rule:"
)
STEP6_PLAN_LITERALS = (
    "record the existing plan file's path first with the same `job` call plus "
    '`--stage planned --plan-path=\'<path>\'` when one can be recorded',
    STEP6_STATE_SPECIFIC_SENTENCE,
    "an unanswered parked item is skipped by `select` until the owner answers, and the answered run applies that answer first (or reuses the recorded plan when the answer matches no option)",
    "park at row 1 at this checkpoint",
    "park without recording only when no plan path can be found",
)
ROUND17_ROW5_LITERALS = (
    '**"comPACT (Recommended)"** only when variety is Low (4\u20136) and the work is a single domain',
    'a Low (4\u20136) multi-domain task answers **"Full orchestrate"**',
)
ROUND17_STEP4_LITERAL = "or an `issue:<n>` item carrying an owned open PR"
ROUND17_STEP8_LITERALS = (
    "**First publish (new-PR items with no PR yet).** Before starting peer-review, push the job branch to origin from the job worktree with the job-branch push command shown under Publish first below, so peer-review's Step 2 creates the PR from the pushed branch.",
    "Step 8's order is: first publish, then peer-review, then Publish first for any later commits before the review that produces the verdict, then record `stage: reviewed` with the reviewed head and base, then `check`, `review` and `gate`.",
)
ROUND17_PROSE_LITERALS = (
    ROUND17_STEP4_LITERAL,
    *ROUND17_STEP8_LITERALS,
    *ROUND17_ROW5_LITERALS,
)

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
            "**Park** at this checkpoint when no owner answer decides the question: record the existing plan file's path first when one can be recorded, and park without recording only when no plan path can be found",
            "resumed job",
            "recorded plan path",
            "skips this question",
            "continues from the plan",
            "`plan_path` from a prior job",
            "record the existing plan file's path with the same `job` call (`--stage planned --plan-path='<path>'`) before parking",
            "the next run's `select` payload carries that `plan_path`",
            "when the latest `owner_answer` unambiguously matches one of the question's options, apply that answer instead of parking",
            ROW1_OWNER_ANSWER_FIRST_LITERAL,
            *ROW1_STATE_OPTION_LITERALS,
        ),
    },
    2: {
        "checkpoint": ("Open Questions > Require User Decision", "decision questions"),
        "answer": (
            "policy `rules`",
            "item's plan",
            "latest owner answer on the select item's `owner_answer` field",
            "or, on resume, the job view's `owner_answer` field",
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
        "answer": (
            "**Follow the actual recommendation**",
            "hand off to comPACT when plan-mode recommends comPACT",
            "continue with orchestrate when it recommends direct orchestrate",
        ),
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
            *ROUND17_ROW5_LITERALS,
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
        "answer": (
            '**"Yes, create PR"**',
            "continue at step 8; do not start peer-review from comPACT",
        ),
        "forbidden_answer": ("invoke peer-review",),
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
            "Avoided in practice by deterministic branch names (`auto-mode/<motion>-<slug>`)",
            ROW14_SLUG_LITERAL,
            "unexpected collision",
            "**park**",
            ROW14_CHECKOUT_LITERAL,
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
            'python3 "{plugin_root}/scripts/auto_mode.py" answer --item "<item>" '
            '--text "<text>"'
        ) not in text
        assert (
            'python3 "{plugin_root}/scripts/auto_mode.py" answer --item=\'<item>\' '
            '--text="$(cat <<\'PACT_AUTO_MODE_ANSWER_EOF\''
        ) in text

    def test_run_loop_names_the_deterministic_subcommands(self):
        text = COMMAND.read_text(encoding="utf-8")
        for invocation in (
            'python3 "{plugin_root}/scripts/auto_mode.py" begin',
            'python3 "{plugin_root}/scripts/auto_mode.py" select',
            'python3 "{plugin_root}/scripts/auto_mode.py" job --token <t> --item=\'<item_key>\'',
            'python3 "{plugin_root}/scripts/auto_mode.py" check --token <t> --pr <n>',
            'python3 "{plugin_root}/scripts/auto_mode.py" review --token <t> --pr <n>',
            'python3 "{plugin_root}/scripts/auto_mode.py" gate --token <t> --pr <n>',
            'python3 "{plugin_root}/scripts/auto_mode.py" park --token <t> --item=\'<key>\'',
            'python3 "{plugin_root}/scripts/auto_mode.py" park --token <t> --item=\'<key>\' --needs boundary --reason="<reasons>"',
            'python3 "{plugin_root}/scripts/auto_mode.py" park --token <t> --item=\'<key>\' --needs <boundary|owner|access>',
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
            "Pushing the job branch (new-PR item) or the PR head branch "
            "(PR-sourced item) during step 8's first publish (before peer-review "
            "starts) and step 8's publish step is allowed and required; no other "
            "push is.",
            "Never run a merge, never present or choose a merge-authorization prompt, "
            "and stop peer-review before its Merge Authorization checkpoint.",
            "A merge-ready PR stays open and is reported in the digest for the owner to merge.",
        ):
            assert clause in text, clause

    @pytest.mark.parametrize("target", [COMMAND, SCRIPT], ids=["command", "script"])
    def test_no_merge_or_remote_write_command_in_command_or_script(self, target):
        text = target.read_text(encoding="utf-8")
        present = (
            _forbidden_present(text)
            if target == SCRIPT
            else _command_forbidden_present(text)
        )
        assert present == [], (target.name, present)

    @pytest.mark.parametrize("token", FORBIDDEN_NO_MERGE_TOKENS)
    def test_each_no_merge_denylist_token_reds_the_script_pin(self, token):
        script_text = SCRIPT.read_text(encoding="utf-8")
        assert _forbidden_present(script_text) == []
        mutated = script_text + "\n# probe: " + token + "\n"
        assert token in _forbidden_present(mutated)

    def test_command_allows_only_the_two_publish_push_invocations(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert sorted(_command_push_invocations(text)) == sorted(
            ALLOWED_COMMAND_PUSHES
        )
        assert _command_push_violations(text) == []
        assert "git push origin HEAD:<headRefName>" not in text
        assert "HEAD:<headRefName>" not in text

    @pytest.mark.parametrize("separator", [" ", "  ", "\t"])
    def test_command_backticked_push_whitespace_variants_red_the_push_pin(
        self, separator
    ):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text + f"\nRun `git{separator}push origin main`.\n"
        assert _command_push_violations(mutated)
        assert sorted(_command_push_invocations(mutated)) != sorted(
            ALLOWED_COMMAND_PUSHES
        )

    def test_command_default_branch_push_reds_the_push_pin(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text + "\nRun `git push origin main`.\n"
        assert _command_push_violations(mutated)
        assert sorted(_command_push_invocations(mutated)) != sorted(
            ALLOWED_COMMAND_PUSHES
        )
        bare = text + "\nRun git push origin main.\n"
        assert "non-backticked git push mention" in " ".join(
            _command_push_violations(bare)
        )
        assert _command_push_invocations(bare) == _command_push_invocations(text)

    def test_command_gh_pr_merge_reds_the_forbidden_pin(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _command_forbidden_present(text) == []
        mutated = text + "\ngh pr merge 1\n"
        assert _command_forbidden_present(mutated) == ["gh pr merge"]

    def test_never_merge_push_allowance_and_default_branch_ban_red_on_inversion(self):
        text = COMMAND.read_text(encoding="utf-8")
        clause = (
            "Pushing the job branch (new-PR item) or the PR head branch "
            "(PR-sourced item) during step 8's first publish (before peer-review "
            "starts) and step 8's publish step is allowed and required; no other "
            "push is."
        )
        assert clause in text
        assert "never pushes to the default branch" in text
        inverted = text.replace(clause, "Pushing any branch at any time is allowed.", 1)
        assert inverted != text and clause not in inverted
        weakened = text.replace(
            "never pushes to the default branch", "may push the default branch", 1
        )
        assert weakened != text
        assert "never pushes to the default branch" not in weakened


def _forbidden_present(text: str) -> list[str]:
    return [token for token in FORBIDDEN_NO_MERGE_TOKENS if token in text]


def _command_forbidden_present(text: str) -> list[str]:
    return [token for token in FORBIDDEN_COMMAND_TOKENS if token in text]


def _command_push_invocations(text: str) -> list[str]:
    """Every backticked git-push invocation literal (whitespace variants included)."""
    return re.findall(r"`([^`]*git\s+push[^`]*)`", text)


def _non_backticked_push_mentions(text: str) -> list[str]:
    """Every `git push` mention outside inline code spans and fenced blocks."""
    mentions: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            if re.search(r"\bgit\s+push\b", line):
                mentions.append(line.strip())
            continue
        spans: list[tuple[int, int]] = []
        open_at = None
        for index, char in enumerate(line):
            if char != "`":
                continue
            if open_at is None:
                open_at = index
            else:
                spans.append((open_at, index))
                open_at = None
        for match in re.finditer(r"\bgit\s+push\b", line):
            if not any(start <= match.start() < end for start, end in spans):
                mentions.append(line[match.start() :].strip())
    return mentions


def _command_push_violations(text: str) -> list[str]:
    problems: list[str] = []
    for push in _command_push_invocations(text):
        if push not in ALLOWED_COMMAND_PUSHES:
            problems.append(f"unexpected push invocation: {push!r}")
        if re.search(r"\b(?:main|master)\b|--force|(?<!\w)-f\b", push):
            problems.append(f"push targets the default branch or forces: {push!r}")
    for mention in _non_backticked_push_mentions(text):
        problems.append(f"non-backticked git push mention: {mention!r}")
    return problems


def _numbered_step(text: str, number: int) -> str:
    """Text of one numbered run-loop step, from its heading to the next step."""
    lines = text.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if re.match(rf"^{number}\. \*\*", line)),
        None,
    )
    assert start is not None, f"run-loop step {number} not found"
    collected = []
    for line in lines[start:]:
        if collected and (re.match(r"^\d+\. \*\*", line) or line.startswith("## ")):
            break
        collected.append(line)
    return "\n".join(collected)


def _step8_call_order(text: str) -> list[str]:
    """Order of the publish/check/review/gate markers inside run-loop step 8."""
    block = _numbered_step(text, 8)
    markers = (
        ("publish", "**Publish first.**"),
        ("check", " check --token <t> --pr <n>"),
        ("review", " review --token <t> --pr <n> --head <reviewed-head>"),
        ("gate", " gate --token <t> --pr <n>"),
    )
    found = []
    for name, marker in markers:
        index = block.find(marker)
        assert index != -1, f"step 8 is missing the {name} marker"
        found.append((index, name))
    return [name for _, name in sorted(found)]


def _swap_step8_gate_before_checks(text: str) -> str:
    """In-memory mutation: move the step-8 gate invocation above check/review."""
    lines = text.splitlines()
    start = next(i for i, ln in enumerate(lines) if re.match(r"^8\. \*\*", ln))
    end = next(i for i, ln in enumerate(lines) if re.match(r"^9\. \*\*", ln))
    check_idx = gate_idx = None
    for i in range(start, end):
        if "check --token <t> --pr <n>" in lines[i]:
            check_idx = i
        if "gate --token <t> --pr <n>" in lines[i]:
            gate_idx = i
    assert check_idx is not None and gate_idx is not None and gate_idx > check_idx
    gate_line = lines.pop(gate_idx)
    lines.insert(check_idx, gate_line)
    return "\n".join(lines) + "\n"


def _move_step8_publish_after_check(text: str) -> str:
    """In-memory mutation: move the step-8 publish bullet below the check call."""
    lines = text.splitlines()
    start = next(i for i, ln in enumerate(lines) if re.match(r"^8\. \*\*", ln))
    end = next(i for i, ln in enumerate(lines) if re.match(r"^9\. \*\*", ln))
    pub_idx = check_idx = None
    for i in range(start, end):
        if "**Publish first.**" in lines[i]:
            pub_idx = i
        if "check --token <t> --pr <n>" in lines[i]:
            check_idx = i
    assert pub_idx is not None and check_idx is not None
    pub_line = lines.pop(pub_idx)
    if pub_idx < check_idx:
        check_idx -= 1
    lines.insert(check_idx + 1, pub_line)
    return "\n".join(lines) + "\n"


UNATTENDED_TEACHBACK_CLAUSE = (
    "The orchestrator still creates Task A and Task B for each specialist dispatch "
    "and performs the lead-side teachback acceptance and completion steps unattended, "
    "with no human prompts for PACT's own task machinery."
)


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

    def test_row_14_checkout_existing_branch_and_slug_red_on_delete(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _row_violations(text, 14) == []
        for literal in (ROW14_CHECKOUT_LITERAL, ROW14_SLUG_LITERAL):
            mutated = _mutate_row(text, 14, literal, "")
            assert mutated != text
            problems = _row_violations(mutated, 14)
            assert any("missing literal" in problem for problem in problems), literal


class TestRunLoopOrderAndUnattendedPins:
    def test_step8_publishes_then_check_review_gate(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _step8_call_order(text) == ["publish", "check", "review", "gate"]

    def test_swapping_gate_before_check_review_reds_the_order_pin(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = _swap_step8_gate_before_checks(text)
        assert _step8_call_order(mutated) == ["publish", "gate", "check", "review"]

    def test_moving_publish_after_check_reds_the_order_pin(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = _move_step8_publish_after_check(text)
        assert _step8_call_order(mutated) == ["check", "publish", "review", "gate"]

    def test_unattended_teachback_clause_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert UNATTENDED_TEACHBACK_CLAUSE in text
        inverted = text.replace(
            "with no human prompts for PACT's own task machinery.",
            "with a human prompt for every teachback gate.",
            1,
        )
        assert inverted != text
        assert UNATTENDED_TEACHBACK_CLAUSE not in inverted


class TestRound2CommandPins:
    def test_step3_pins_the_default_base_rule(self):
        block = _numbered_step(COMMAND.read_text(encoding="utf-8"), 3)
        assert (
            "Only PRs whose base is the repository's default branch are selectable in v1"
            in block
        )
        assert "skipped with reason `non_default_base`" in block

    def test_step4_pins_the_trusted_pr_head_fetch(self):
        block = _numbered_step(COMMAND.read_text(encoding="utf-8"), 4)
        assert "git fetch origin refs/pull/<n>/head" in block
        assert (
            "`check --pr` does not fetch a PR head and exits 3 "
            "`ref_unreadable` while the head commit is absent (only `gate` "
            "fetches a locally absent live PR head itself)"
        ) in block
        assert "reuse it — `git -C '<path>' checkout --detach <head_sha>`" in block

    def test_step6_pins_plan_path_reuse(self):
        block = _numbered_step(COMMAND.read_text(encoding="utf-8"), 6)
        assert (
            "When the `select` payload or the resume job view carries a `plan_path` "
            "for this item, reuse that plan and continue from it — skip the "
            "existing-plan question (answer table row 1)."
        ) in block

    def test_step8_pins_reviewed_head_flag_and_receiptless_refusal(self):
        block = _numbered_step(COMMAND.read_text(encoding="utf-8"), 8)
        assert (
            '--stage reviewed --pr <n> --head <reviewed-head> --base <reviewed-base> '
            '--review-doc=\'<path>\''
            in block
        )
        assert (
            "review --token <t> --pr <n> --head <reviewed-head> "
            "--base <reviewed-base> "
            '--verdict <merge-ready|changes-requested> --review-doc=\'<path>\''
        ) in block
        assert (
            "A `moved_head` or `moved_base` exit 1 means the live PR head or "
            "base tip is not the reviewed head: no receipt is written"
        ) in block

    def test_reading_output_pins_check_env_and_review_head_exit(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert (
            "`review --head` exit 1 with `moved_head` or `moved_base` writes no "
            "receipt"
        ) in text
        assert (
            "Policy checks run with `PACT_AUTO_MODE_BASE_SHA` and "
            "`PACT_AUTO_MODE_HEAD_SHA` set to the base and head commits under test"
        ) in text
        assert "instruction-tests" not in text
        assert (
            "the shipped `instruction-tests` check diffs against "
            "`PACT_AUTO_MODE_BASE_SHA` rather than a local branch ref"
        ) not in text
        assert (
            "For `check --main`, the base equals the tip, so the diff is empty and passes."
        ) not in text


ANSWER_HEREDOC_BLOCK = (
    'python3 "{plugin_root}/scripts/auto_mode.py" answer --item=\'<item>\' '
    '--text="$(cat <<\'PACT_AUTO_MODE_ANSWER_EOF\'\n'
    "<the owner answer, literally>\n"
    "PACT_AUTO_MODE_ANSWER_EOF\n"
    ')"'
)
ANSWER_MODE_LITERALS = (
    "the answer text is untrusted",
    "never write it inside double quotes or an unquoted expansion",
    "start from `PACT_AUTO_MODE_ANSWER_EOF` and while any answer line equals it, append a suffix until none does",
    "write the text to a file with a file tool",
    '`--text="$(cat \'<path>\')"` so the shell never parses it',
    ANSWER_HEREDOC_BLOCK,
)
STEP8_PUBLISH_LITERALS = (
    "**Publish first.**",
    "Pushing the job branch or the PR head branch is allowed and required here; never push the default branch, merge, close a PR, or delete a branch.",
    "git push -u origin auto-mode/<motion>-<item-slug>",
    'git push origin "HEAD:$head_ref"',
    "if the push fails, or the PR comes from a fork or you lack write access, park the item with `--needs access`",
    "Then read the live PR head (`gh pr view <n> --json headRefOid`) and confirm it equals the worktree HEAD",
    "The reviewed head is the live PR head commit the final review covered",
    "which equals the worktree HEAD after a successful push",
    "A local-only commit is not a reviewed head until it is published.",
)
STEP8_RECOVERY_LITERALS = (
    'when the worktree HEAD is a local commit not yet pushed (it differs from the live PR head), publish it as in step 8, re-run peer-review at the new head, and re-run `check` and `review`; when the live PR head is a commit the worktree lacks, fetch the live PR head as in step 4 (`git fetch origin refs/pull/<n>/head` or the PR\'s head ref); read the live PR head (`live_head=$(gh pr view <n> --json headRefOid --jq .headRefOid)`) and check `git merge-base --is-ancestor HEAD "$live_head"`: when it succeeds (the worktree HEAD is behind the live head; a fast-forward), for a new-PR item keep the job branch checked out and move it to the live head (`git -C \'<worktree>\' checkout auto-mode/<motion>-<item-slug>`, then `git -C \'<worktree>\' reset --hard <live_head>`), while for a PR-sourced item check out the detached worktree at the live head (`git -C \'<worktree>\' checkout --detach <live_head>`), then re-run peer-review\'s review at the live PR head and `check` and `review` again; when it fails (the histories diverged), do not reset --hard or discard local commits — park the item with `--needs owner`, or rebase/cherry-pick the local commits onto the fetched live head and re-run peer-review\'s review at the live PR head and `check` and `review` again',
    'When the worktree HEAD is a local commit the PR head lacks, publish it as above, re-run peer-review at the new head, and re-run `check` and `review`; when the live PR head is a commit the worktree lacks, fetch the live PR head as in step 4 (`git fetch origin refs/pull/<n>/head` or the PR\'s head ref); read the live PR head (`live_head=$(gh pr view <n> --json headRefOid --jq .headRefOid)`) and check `git merge-base --is-ancestor HEAD "$live_head"`: when it succeeds (the worktree HEAD is behind the live head; a fast-forward), for a new-PR item keep the job branch checked out and move it to the live head (`git -C \'<worktree>\' checkout auto-mode/<motion>-<item-slug>`, then `git -C \'<worktree>\' reset --hard <live_head>`), while for a PR-sourced item check out the detached worktree at the live head (`git -C \'<worktree>\' checkout --detach <live_head>`), then re-run peer-review at the live PR head and `check` and `review` again with the new reviewed head; when it fails (the histories diverged), do not reset --hard or discard local commits — park the item with `--needs owner`, or rebase/cherry-pick the local commits onto the fetched live head and re-run peer-review at the live PR head and `check` and `review` again with the new reviewed head',
    'publishing first as above: when the worktree HEAD is a local commit not yet on the PR head, push it and re-run peer-review at the new head; when the live PR head is a commit the worktree lacks, fetch the live PR head as in step 4 (`git fetch origin refs/pull/<n>/head` or the PR\'s head ref); read the live PR head (`live_head=$(gh pr view <n> --json headRefOid --jq .headRefOid)`) and check `git merge-base --is-ancestor HEAD "$live_head"`: when it succeeds (the worktree HEAD is behind the live head; a fast-forward), for a new-PR item keep the job branch checked out and move it to the live head (`git -C \'<worktree>\' checkout auto-mode/<motion>-<item-slug>`, then `git -C \'<worktree>\' reset --hard <live_head>`), while for a PR-sourced item check out the detached worktree at the live head (`git -C \'<worktree>\' checkout --detach <live_head>`), then re-run peer-review at the live PR head and publish any commits it makes; when it fails (the histories diverged), do not reset --hard or discard local commits — park the item with `--needs owner`, or rebase/cherry-pick the local commits onto the fetched live head and re-run peer-review at the live PR head and `check` and `review` again',
    'If the worktree HEAD is ahead of the live PR head (a local unpublished commit), publish it as in step 8, re-run peer-review at the new head, then `check` and `review`',
)


def _answer_mode_block(text: str) -> str:
    start = text.index("- **`answer <item> <text>`**")
    end = text.index("- Any other argument", start)
    return text[start:end]


def _answer_mode_violations(text: str) -> list[str]:
    block = _answer_mode_block(text)
    problems = [literal for literal in ANSWER_MODE_LITERALS if literal not in block]
    if 'answer --item "<item>" --text "<text>"' in block:
        problems.append("unsafe double-quoted answer form present")
    return problems


def _step8_publish_violations(text: str) -> list[str]:
    block = _numbered_step(text, 8)
    return [literal for literal in STEP8_PUBLISH_LITERALS if literal not in block]


def _step8_recovery_violations(text: str) -> list[str]:
    return [literal for literal in STEP8_RECOVERY_LITERALS if literal not in text]


class TestRound3CommandPins:
    def test_answer_mode_pins_quoted_heredoc_and_untrusted_text(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _answer_mode_violations(text) == []

    @pytest.mark.parametrize("literal", ANSWER_MODE_LITERALS)
    def test_deleting_answer_mode_literal_reds_the_pin(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _answer_mode_violations(mutated)

    def test_replacing_answer_heredoc_with_double_quoted_text_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(
            ANSWER_HEREDOC_BLOCK,
            'python3 "{plugin_root}/scripts/auto_mode.py" answer --item "<item>" '
            '--text "<text>"',
            1,
        )
        assert mutated != text
        assert "unsafe double-quoted answer form present" in _answer_mode_violations(
            mutated
        )

    def test_step8_publish_literals_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _step8_publish_violations(text) == []

    @pytest.mark.parametrize("literal", STEP8_PUBLISH_LITERALS)
    def test_deleting_step8_publish_literal_reds_the_pin(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _step8_publish_violations(mutated)

    def test_inverting_reviewed_head_to_local_commit_reds_the_pin(self):
        text = COMMAND.read_text(encoding="utf-8")
        clause = "The reviewed head is the live PR head commit the final review covered"
        mutated = text.replace(
            clause,
            "The reviewed head is the local worktree commit before any publish",
            1,
        )
        assert mutated != text
        assert clause in _step8_publish_violations(mutated)

    def test_moved_head_recovery_wording_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _step8_recovery_violations(text) == []

    @pytest.mark.parametrize("literal", STEP8_RECOVERY_LITERALS)
    def test_deleting_recovery_literal_reds_the_pin(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _step8_recovery_violations(mutated)

    def test_row1_plan_recording_and_owner_answer_red_on_delete(self):
        text = COMMAND.read_text(encoding="utf-8")
        for literal in (
            "record the existing plan file's path with the same `job` call (`--stage planned --plan-path='<path>'`) before parking",
            "when the latest `owner_answer` unambiguously matches one of the question's options, apply that answer instead of parking",
            ROW1_OWNER_ANSWER_FIRST_LITERAL,
            *ROW1_STATE_OPTION_LITERALS,
        ):
            assert literal in _answer_rows(text)[1]["answer"]
            mutated = _mutate_row(text, 1, literal, "")
            assert _row_violations(mutated, 1), literal

    def test_step6_pins_recording_existing_plan_before_parking(self):
        problems = _step6_plan_literal_violations(
            COMMAND.read_text(encoding="utf-8")
        )
        assert problems == []

    def test_round15_state_option_labels_are_unique_and_deletion_arms_red(self):
        text = COMMAND.read_text(encoding="utf-8")
        for literal in (*ROW1_STATE_OPTION_LITERALS, STEP6_STATE_SPECIFIC_SENTENCE):
            assert text.count(literal) == 1, literal
        for literal in ROW1_STATE_OPTION_LITERALS:
            mutated = _mutate_row(text, 1, literal, "")
            assert mutated != text
            assert _row_violations(mutated, 1), literal
        mutated = text.replace(STEP6_STATE_SPECIFIC_SENTENCE, "", 1)
        assert mutated != text
        assert STEP6_STATE_SPECIFIC_SENTENCE in _step6_plan_literal_violations(mutated)

    def test_deleting_step6_plan_recording_clause_reds_the_pin(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _step6_duplicate_violations(text) == []
        literal = (
            "record the existing plan file's path first with the same `job` call plus "
            '`--stage planned --plan-path=\'<path>\'` when one can be recorded'
        )
        assert literal in _numbered_step(text, 6)
        mutated = text.replace(literal, "", 1)
        problems = _step6_duplicate_violations(mutated)
        assert any("--plan-path count is not 2" in problem for problem in problems), (
            problems
        )


REVIEWED_BASE_LITERALS = (
    "Before starting peer-review, capture the reviewed base",
    "base_ref=$(gh pr view <n> --json baseRefName --jq .baseRefName)",
    "base_ref=$(gh repo view --json defaultBranchRef --jq .defaultBranchRef.name)",
    'gh api "repos/{owner}/{repo}/git/ref/heads/$base_ref" --jq .object.sha',
    "keep that SHA as `<reviewed-base>`",
    "The reviewed base is `<reviewed-base>`, the base branch tip captured before peer-review started",
    "`review --base <reviewed-base>` compares it with the live base tip and exits 1 `moved_base` when the base moved during the review.",
    "--head <reviewed-head> --base <reviewed-base>",
)
HEAD_REF_PUSH_LITERALS = (
    "head_ref=$(gh pr view <n> --json headRefName --jq .headRefName)",
    'git check-ref-format --branch "$head_ref"',
    "when it fails, park the item with `--needs access` and end the job",
    "gh pr view <n> --json headRepositoryOwner,headRepository",
    'git push origin "HEAD:$head_ref"',
)
ITEM_SLUG_LITERALS = (
    "Define `<item-slug>` deterministically from `item_key` with a safe charset",
    "lowercase, replace every run of characters outside `[a-z0-9]` with `-`, trim leading and trailing `-` (falling back to `item` when that leaves no characters)",
    "then append `-` and the first 8 lowercase hex characters of the SHA-256 of the raw `item_key` bytes (`printf '%s' \"$item_key\" | shasum -a 256 | cut -c1-8`, or `sha256sum` where `shasum` is unavailable) so distinct item keys get different slugs except on a low-probability 8-hex (32-bit) prefix collision (`issue:123` → `issue-123-<8hex>`, `pr:9` → `pr-9-<8hex>`, and `climb:perf_1` versus `climb:perf-1` get different 8-hex suffixes)",
    "— the branch name is never derived from the title.",
    "--branch auto-mode/<motion>-<item-slug> --worktree='<abs path>'",
    "`--opens-pr --stage planned --branch auto-mode/<motion>-<item-slug>`",
)
STEP4_BRANCH_EXISTS_LITERAL = (
    'A deterministic branch name per item means a retry reuses the prior attempt\'s branch: when branch `auto-mode/<motion>-<item-slug>` already exists, run `status`, read `state_dir` from its JSON, and read `<state_dir>/ledger.jsonl` read-only (never write it): a ledger row with `event: "job"`, `item_key` equal to this item\'s key and recorded `branch` equal to `auto-mode/<motion>-<item-slug>` means it is this item\'s own prior auto-mode branch (a closed-unmerged retry whose prior worktree is gone) — answer worktree-setup\'s branch-already-exists question with **Check out existing branch** and continue in the resulting worktree; a ledger row with `event: "job"` naming this branch for a different `item_key` is an unexpected collision — park the item (answer table row 14); with no ledger row naming this branch, the deterministic `auto-mode/<motion>-<item-slug>` branch (only auto-mode creates `auto-mode/` branches) is this item\'s own interrupted attempt from before the step-5 job row — answer worktree-setup\'s branch-already-exists question with **Check out existing branch** and continue.'
)
ORCHESTRATOR_AUTHORED_LITERALS = (
    "Text passed as an option value — `select --proposal=`, `park --tried=` and `park --recommendation=` — is orchestrator-authored",
    "write it yourself and never interpolate issue, PR, comment or other repository-derived text into it",
    "repository-derived text reaches the script only through the quoted-heredoc rules in Arguments and step 5",
)
MOVED_BASE_SUFFIX = (
    "when the base moved during the review (`moved_base`), capture the new base tip "
    "as `<reviewed-base>`, re-run peer-review against the new base tip, record the job "
    "again with `--stage reviewed --pr <n> --head <reviewed-head> --base "
    "<reviewed-base> --review-doc='<path>'`, then `check` and `review` again"
)
MOVED_BASE_DENY_CLAUSE = (
    "on a moved base, capture the new base tip as `<reviewed-base>`, re-run "
    "peer-review against the new base tip, record the job again with `--stage "
    "reviewed --pr <n> --head <reviewed-head> --base <reviewed-base> --review-doc="
    "'<path>'`, and re-run the review with `--base <reviewed-base>`"
)
RESUME_REVIEWED_BASE_POINTER = (
    "`<reviewed-base>` is the job's recorded `base_sha` (not a fresh read of the "
    "live base tip)"
)
RESUME_MOVED_BASE_CLAUSE = (
    "when the base moved — including when the job's recorded `base_sha` differs "
    "from the live base tip — treat it as `moved_base`: capture the new base tip as "
    "`<reviewed-base>`, re-run peer-review against the new base tip, record the job "
    "again with `--stage reviewed --pr <n> --head <reviewed-head> --base "
    "<reviewed-base> --review-doc='<path>'`, then re-run `check` and `review` "
    "passing `--base <reviewed-base>`"
)


def _line_containing(text: str, needle: str) -> str:
    for line in text.splitlines():
        if needle in line:
            return line
    return ""


def _reviewed_base_violations(text: str) -> list[str]:
    block = _numbered_step(text, 8)
    problems = [literal for literal in REVIEWED_BASE_LITERALS if literal not in block]
    if "git push origin HEAD:<headRefName>" in text:
        problems.append("old unquoted PR head push literal present")
    return problems


def _head_ref_push_violations(text: str) -> list[str]:
    block = _numbered_step(text, 8)
    problems = [literal for literal in HEAD_REF_PUSH_LITERALS if literal not in block]
    if "git push origin HEAD:<headRefName>" in text:
        problems.append("old unquoted PR head push literal present")
    return problems


def _moved_base_recovery_violations(text: str) -> list[str]:
    problems: list[str] = []
    output_line = _line_containing(text, "`review --head` exit 1 with `moved_head`")
    if MOVED_BASE_SUFFIX not in output_line:
        problems.append("reading-output moved_base recovery missing")
    review_line = _line_containing(
        text, "review --token <t> --pr <n> --head <reviewed-head>"
    )
    if MOVED_BASE_SUFFIX not in review_line:
        problems.append("step8 review moved_base recovery missing")
    deny_line = _line_containing(text, "`deny` whose `reasons` include `moved_head`")
    if MOVED_BASE_DENY_CLAUSE not in deny_line:
        problems.append("step8 deny moved_base recovery missing")
    resume_line = next(
        (line for line in text.splitlines() if line.startswith("- `reviewed` —")), ""
    )
    if RESUME_REVIEWED_BASE_POINTER not in resume_line:
        problems.append("resume reviewed-base pointer missing")
    if RESUME_MOVED_BASE_CLAUSE not in resume_line:
        problems.append("resume moved_base recovery missing")
    return problems


def _item_slug_violations(text: str) -> list[str]:
    problems: list[str] = []
    step4 = _numbered_step(text, 4)
    for literal in ITEM_SLUG_LITERALS[:4]:
        if literal not in step4:
            problems.append(f"step 4 missing item-slug literal: {literal!r}")
    if STEP4_BRANCH_EXISTS_LITERAL not in step4:
        problems.append(
            "step 4 missing Check out existing branch literal: "
            f"{STEP4_BRANCH_EXISTS_LITERAL!r}"
        )
    step5 = _numbered_step(text, 5)
    for literal in ITEM_SLUG_LITERALS[4:]:
        if literal not in step5:
            problems.append(f"step 5 missing item-slug literal: {literal!r}")
    if "--branch <branch>" in step5:
        problems.append("old --branch <branch> placeholder present in step 5")
    return problems


def _placeholder_rule_violations(text: str) -> list[str]:
    return [
        literal for literal in ORCHESTRATOR_AUTHORED_LITERALS if literal not in text
    ]


def _step6_duplicate_violations(text: str) -> list[str]:
    block = _numbered_step(text, 6).rstrip()
    problems: list[str] = []
    if not block.endswith("park without recording only when no plan path can be found."):
        problems.append("step 6 does not end at the row-1 parking sentence")
    if block.count('--stage planned --plan-path=\'<path>\'') != 2:
        problems.append("step 6 --plan-path count is not 2")
    if "Record the plan path with the same" in block:
        problems.append("duplicate step-6 sentence present")
    return problems


def _step6_plan_literal_violations(text: str) -> list[str]:
    block = _numbered_step(text, 6)
    return [literal for literal in STEP6_PLAN_LITERALS if literal not in block]


class TestRound4CommandPins:
    def test_reviewed_base_capture_and_review_flags_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _reviewed_base_violations(text) == []

    @pytest.mark.parametrize("literal", REVIEWED_BASE_LITERALS)
    def test_deleting_reviewed_base_literal_reds_the_pin(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "")
        assert mutated != text
        assert literal in _reviewed_base_violations(mutated)

    def test_head_ref_push_validation_and_quoting_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _head_ref_push_violations(text) == []

    @pytest.mark.parametrize("literal", HEAD_REF_PUSH_LITERALS)
    def test_deleting_head_ref_push_literal_reds_the_pin(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _head_ref_push_violations(mutated)

    def test_old_unquoted_head_ref_push_reds_the_pin(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text + "\nRun `git push origin HEAD:<headRefName>`.\n"
        assert "old unquoted PR head push literal present" in _head_ref_push_violations(
            mutated
        )

    def test_moved_base_recovery_wording_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _moved_base_recovery_violations(text) == []

    def test_deleting_moved_base_recovery_clauses_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        no_suffix = text.replace(MOVED_BASE_SUFFIX, "", 2)
        assert no_suffix != text
        problems = _moved_base_recovery_violations(no_suffix)
        assert "reading-output moved_base recovery missing" in problems
        assert "step8 review moved_base recovery missing" in problems
        no_deny = text.replace(MOVED_BASE_DENY_CLAUSE, "", 1)
        assert "step8 deny moved_base recovery missing" in _moved_base_recovery_violations(
            no_deny
        )
        no_resume = text.replace(RESUME_MOVED_BASE_CLAUSE, "", 1)
        assert "resume moved_base recovery missing" in _moved_base_recovery_violations(
            no_resume
        )
        no_pointer = text.replace(RESUME_REVIEWED_BASE_POINTER, "", 1)
        assert "resume reviewed-base pointer missing" in _moved_base_recovery_violations(
            no_pointer
        )

    def test_item_slug_definition_and_branch_use_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _item_slug_violations(text) == []

    def test_item_slug_definition_and_branch_inversion_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(
            "Define `<item-slug>` deterministically from `item_key` with a safe charset",
            "Define `<item-slug>` from the item title",
            1,
        )
        assert "step 4 missing item-slug literal" in " ".join(
            _item_slug_violations(mutated)
        )
        deleted_slug = text.replace(ITEM_SLUG_LITERALS[2], "", 1)
        assert deleted_slug != text
        assert any(
            "step 4 missing item-slug literal" in problem
            for problem in _item_slug_violations(deleted_slug)
        )
        deleted_branch = text.replace(STEP4_BRANCH_EXISTS_LITERAL, "", 1)
        assert deleted_branch != text
        assert any(
            "step 4 missing Check out existing branch literal" in problem
            for problem in _item_slug_violations(deleted_branch)
        )
        mutated = text.replace(
            "--branch auto-mode/<motion>-<item-slug> --worktree='<abs path>'",
            "--branch <branch> --worktree='<abs path>'",
            1,
        )
        problems = _item_slug_violations(mutated)
        assert "old --branch <branch> placeholder present in step 5" in problems

    def test_orchestrator_authored_placeholder_rule_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _placeholder_rule_violations(text) == []

    def test_inverting_placeholder_rule_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace("is orchestrator-authored", "is repository-derived", 1)
        assert ORCHESTRATOR_AUTHORED_LITERALS[0] in _placeholder_rule_violations(
            mutated
        )
        mutated2 = text.replace(ORCHESTRATOR_AUTHORED_LITERALS[1], "", 1)
        assert ORCHESTRATOR_AUTHORED_LITERALS[1] in _placeholder_rule_violations(
            mutated2
        )

    def test_step6_has_no_duplicate_plan_path_sentence(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _step6_duplicate_violations(text) == []

    def test_appending_duplicate_step6_sentence_reds_the_pin(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(
            "park without recording only when no plan path can be found.\n",
            "park without recording only when no plan path can be found. "
            "Record the plan path with the same `job` call plus "
            '`--stage planned --plan-path=\'<path>\'`.\n',
            1,
        )
        assert mutated != text
        assert _step6_duplicate_violations(mutated)


ORCHESTRATOR_TEXT_HEREDOC_BLOCK = (
    'python3 "{plugin_root}/scripts/auto_mode.py" park --token <t> --item=\'<key>\' '
    '--needs owner --tried="$(cat <<\'PACT_AUTO_MODE_TEXT_EOF\'\n'
    "<what was done, literally>\n"
    "PACT_AUTO_MODE_TEXT_EOF\n"
    ')" --recommendation="$(cat <<\'PACT_AUTO_MODE_TEXT_EOF\'\n'
    "<what a person should do, literally>\n"
    "PACT_AUTO_MODE_TEXT_EOF\n"
    ')"'
)
EQUALS_FORM_LITERALS = (
    'pass it in the equals form (`--flag="<text>"`) so text beginning with `-` is not parsed as an option',
    'Pass it in the equals form (`--text="$(...)"`), which is required so answer text beginning with `-` is not parsed as an option',
    'Pass `--title` in the equals form (`--title="$(...)"`), which is required so title text beginning with `-` is not parsed as an option',
    'pass that file through a quoted command substitution in the equals form (`--title="$(cat \'<path>\')"`) so the shell never parses the title',
    'answer --item=\'<item>\' --text="$(cat <<\'PACT_AUTO_MODE_ANSWER_EOF\'',
    'job --token <t> --item=\'<item_key>\' --motion <motion> --stage planned --title="$(cat <<\'PACT_AUTO_MODE_TITLE_EOF\'',
    'never as a plain double-quoted string — double quotes still expand backticks and `$(...)` and break on a literal quote; pass that text through a quoted heredoc or a file read (see step 3): pick a quoted delimiter line that does not occur in it (start from `PACT_AUTO_MODE_TEXT_EOF` and while any line equals it, append a suffix until none does)',
    'Orchestrator-authored option text — the `--proposal`, `--tried` and `--recommendation` values — is passed in the equals form as a quoted-heredoc or file-read substitution, never as a plain double-quoted string: choose a quoted delimiter line that does not occur in the text (start from `PACT_AUTO_MODE_TEXT_EOF` and while any line equals it, append a suffix until none does), or write the text to a file with a file tool and pass `--flag="$(cat \'<path>\')"`.',
    ORCHESTRATOR_TEXT_HEREDOC_BLOCK,
    'with `--tried` and `--recommendation` passed in the shell-safe equals form of the orchestrator-authored option-text rule (quoted heredoc or file read; use `--needs owner` when no `boundary:` reason is present)',
    'with `--tried` and `--recommendation` in the shell-safe equals form of the orchestrator-authored option-text rule (use `boundary` for a boundary refusal or boundary judgment, `access` for a fetch, fork or write-access failure, `owner` otherwise)',
    '--text="$(cat \'<path>\')"',
    '--title="$(cat \'<path>\')"',
)
FORBIDDEN_SEPARATE_TOKEN_FLAGS = (
    '--text "$(',
    '--title "$(',
    '--proposal "',
    '--tried "',
    '--recommendation "',
    '--reason "',
)
FORBIDDEN_PLAIN_QUOTED_TEXT_EXAMPLES = (
    '--proposal="<one-line idea>"',
    'select --proposal="<idea>"',
    '--tried="<what was done>"',
    '--recommendation="<what a person should do>"',
)
UNTRUSTED_TEXT_FLAG_RE = re.compile(
    r"--(text|title|proposal|tried|recommendation)(?![A-Za-z0-9_-])(.?)"
)
PUBLISH_BEFORE_VERDICT_LITERALS = (
    "its remediation commits (answer rows 8\u201310) are local, so publish the worktree HEAD to the PR head branch (Publish first below) after those commits and before the verify-only re-review round (row 11) or any review that produces the verdict, so the cold reviewer reviews the pushed head rather than an older live PR head",
    "The reviewed head is the live PR head commit the final review covered \u2014 the commit `gh pr view <n> --json headRefOid` returns after the publish, which equals the worktree HEAD after a successful push.",
)
OLD_REVIEWED_HEAD_CLAIM = "peer-review actually reviewed after the publish"
VERDICT_ORDER_CLAUSE = (
    "before the verify-only re-review round (row 11) or any review that produces the verdict"
)
PUBLISH_FIRST_ANCHOR = "**Publish first.**"
EXIT3_SENTENCE = (
    "On any stop after `begin` while a lease is held, release the lease with `end --token <t>` before stopping (where `<t>` is the `token` from `begin`; before `begin` there is no lease to release), unless the error is `state_unwritable`; `end` does not read policy, so it works even when the policy is malformed or unreadable. On any exit 3: report `error` and `detail` and stop."
)
LEASE_RENEWAL_SENTENCE = (
    "the review and gate calls refresh the lease as they write ledger rows, so the lease "
    "TTL does not bound the loop"
)
OLD_EXIT3_LEASE_LOST = "the error is not `lease_lost` or `state_unwritable`"
OLD_LEASE_ATTRIBUTION = "step 1's `heartbeat`"
QUOTED_PATH_LITERALS = (
    '--stage planned --plan-path=\'<path>\'',
    '--review-doc=\'<path>\'',
    "--worktree='<abs path>'",
    "--pr <n> --stage implemented --worktree='<abs path>'",
    "git -C '<path>' checkout --detach <head_sha>",
    "git worktree remove --force '<path>'",
    "git worktree add --detach '<path>' <head_sha>",
    "git worktree add --detach '<main-checkout>/.worktrees/auto-mode-pr-<n>' <head_sha>",
    "under the main checkout's `.worktrees/` directory as an absolute path",
    '--text="$(cat \'<path>\')"',
    '--title="$(cat \'<path>\')"',
)
UNQUOTED_PATH_FORMS = (
    "--stage planned --plan-path <path>",
    "--review-doc <path>",
    "--worktree <abs path>",
    "cat <path>",
    "git -C .worktrees/auto-mode-pr-<n>",
    "remove --force <path>",
)


def _equals_form_violations(text: str) -> list[str]:
    problems = [literal for literal in EQUALS_FORM_LITERALS if literal not in text]
    for token in FORBIDDEN_SEPARATE_TOKEN_FLAGS:
        if token in text:
            problems.append(f"separate-token flag form present: {token!r}")
    for match in UNTRUSTED_TEXT_FLAG_RE.finditer(text):
        if match.group(2) in ("=", "`", ""):
            continue
        problems.append(
            f"untrusted-text flag is not in the equals form: {match.group(0)!r}"
        )
    for example in FORBIDDEN_PLAIN_QUOTED_TEXT_EXAMPLES:
        if example in text:
            problems.append(
                f"old plain double-quoted option example present: {example!r}"
            )
    if text.count('--tried="$(cat <<\'PACT_AUTO_MODE_TEXT_EOF\'') != 1:
        problems.append("park --tried heredoc example is not present once")
    if text.count('--recommendation="$(cat <<\'PACT_AUTO_MODE_TEXT_EOF\'') != 1:
        problems.append("park --recommendation heredoc example is not present once")
    return problems


def _publish_before_verdict_violations(text: str) -> list[str]:
    problems = [
        literal for literal in PUBLISH_BEFORE_VERDICT_LITERALS if literal not in text
    ]
    if OLD_REVIEWED_HEAD_CLAIM in text:
        problems.append("old reviewed-head claim present")
    block = _numbered_step(text, 8)
    if VERDICT_ORDER_CLAUSE not in block or PUBLISH_FIRST_ANCHOR not in block:
        problems.append("step 8 is missing the verdict-order or publish anchor")
    elif block.index(VERDICT_ORDER_CLAUSE) > block.index(PUBLISH_FIRST_ANCHOR):
        problems.append("publish-before-verdict sentence does not precede the Publish first bullet")
    return problems


def _exit3_and_lease_violations(text: str) -> list[str]:
    problems: list[str] = []
    exit3 = _line_containing(text, "On any exit 3:")
    if EXIT3_SENTENCE not in exit3:
        problems.append(EXIT3_SENTENCE)
    if "lease_lost" in exit3:
        problems.append("exit-3 sentence names lease_lost")
    if OLD_EXIT3_LEASE_LOST in text:
        problems.append("old exit-3 lease_lost exclusion present")
    if "`state_unwritable`" not in exit3:
        problems.append("exit-3 state_unwritable exception missing")
    if "where `<t>` is the `token` from `begin`" not in exit3:
        problems.append("exit-3 does not explain <t>")
    if "before `begin` there is no lease to release" not in exit3:
        problems.append("exit-3 does not state the before-begin case")
    lease_line = _line_containing(text, "There is no automatic retry cap for this loop")
    if LEASE_RENEWAL_SENTENCE not in lease_line:
        problems.append(LEASE_RENEWAL_SENTENCE)
    if OLD_LEASE_ATTRIBUTION in text:
        problems.append("old step 1's heartbeat lease attribution present")
    return problems


def _quoted_path_violations(text: str) -> list[str]:
    problems = [literal for literal in QUOTED_PATH_LITERALS if literal not in text]
    for token in UNQUOTED_PATH_FORMS:
        if token in text:
            problems.append(f"unquoted path placeholder present: {token!r}")
    if text.count("--review-doc='<path>'") != 12:
        problems.append("--review-doc equals-form placeholder count is not 12")
    if text.count("--worktree='<abs path>'") != 3:
        problems.append("--worktree quoted placeholder count is not 2")
    if text.count("--stage planned --plan-path='<path>'") != 3:
        problems.append("--stage planned --plan-path equals-form count is not 3")
    if text.count("--plan-path='<path>'") != 5:
        problems.append("--plan-path equals-form placeholder count is not 5")
    for old in ("--review-doc '<path>'", "--plan-path '<path>'"):
        if old in text:
            problems.append(
                f"separated path-option placeholder present: {old!r}"
            )
    if '--review-doc "<path>"' in text:
        problems.append("old double-quoted --review-doc placeholder present")
    if '--stage planned --plan-path "<path>"' in text:
        problems.append("old double-quoted --plan-path placeholder present")
    return problems


class TestRound5CommandPins:
    def test_equals_form_requirement_and_flags_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _equals_form_violations(text) == []

    @pytest.mark.parametrize("literal", EQUALS_FORM_LITERALS)
    def test_deleting_equals_form_literal_reds_the_pin(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _equals_form_violations(mutated)

    def test_reintroducing_separate_token_flag_form_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text + '\nRun `select --proposal "<idea>"`.\n'
        assert mutated != text
        problems = _equals_form_violations(mutated)
        assert any("separate-token flag form present" in p for p in problems)
        assert any("not in the equals form" in p for p in problems)
        reintroduced = text + '\nRun `select --proposal="<idea>"`.\n'
        assert any(
            "old plain double-quoted option example present" in p
            for p in _equals_form_violations(reintroduced)
        )
        appended = text + '\nRun `answer --item issue:1 --text "$(cat <<\'EOF\'`.\n'
        assert any("separate-token flag form present" in p for p in _equals_form_violations(appended))
        assert any("not in the equals form" in p for p in _equals_form_violations(appended))
        bare_title = text.replace(
            '--title="$(cat <<\'PACT_AUTO_MODE_TITLE_EOF\'',
            '--title "$(cat <<\'PACT_AUTO_MODE_TITLE_EOF\'',
            1,
        )
        assert bare_title != text
        assert any(
            "not in the equals form" in p
            for p in _equals_form_violations(bare_title)
        )

    def test_publish_before_verdict_and_reviewed_head_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _publish_before_verdict_violations(text) == []

    @pytest.mark.parametrize("literal", PUBLISH_BEFORE_VERDICT_LITERALS)
    def test_deleting_publish_before_verdict_literal_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _publish_before_verdict_violations(mutated)

    def test_inverting_reviewed_head_and_verdict_order_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        old_claim = text.replace(
            "The reviewed head is the live PR head commit the final review covered",
            "The reviewed head is the live PR head commit peer-review actually reviewed after the publish",
            1,
        )
        assert old_claim != text
        problems = _publish_before_verdict_violations(old_claim)
        assert PUBLISH_BEFORE_VERDICT_LITERALS[1] in problems
        assert "old reviewed-head claim present" in problems
        sentence = PUBLISH_BEFORE_VERDICT_LITERALS[0]
        line = _line_containing(text, sentence)
        moved = text.replace(line, line.replace(sentence, ""), 1)
        lines = moved.splitlines()
        pub_idx = next(i for i, ln in enumerate(lines) if PUBLISH_FIRST_ANCHOR in ln)
        lines.insert(pub_idx + 1, sentence)
        reordered = "\n".join(lines) + "\n"
        assert any(
            "does not precede the Publish first bullet" in p
            for p in _publish_before_verdict_violations(reordered)
        )

    def test_exit3_and_lease_renewal_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _exit3_and_lease_violations(text) == []

    @pytest.mark.parametrize("literal", (EXIT3_SENTENCE, LEASE_RENEWAL_SENTENCE))
    def test_deleting_exit3_or_lease_sentence_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _exit3_and_lease_violations(mutated)

    def test_exit3_lease_lost_and_heartbeat_attribution_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        lease_lost = text.replace(
            "unless the error is `state_unwritable`",
            "unless the error is not `lease_lost` or `state_unwritable`",
            1,
        )
        assert lease_lost != text
        problems = _exit3_and_lease_violations(lease_lost)
        assert "exit-3 sentence names lease_lost" in problems
        assert "old exit-3 lease_lost exclusion present" in problems
        heartbeat = text.replace(
            LEASE_RENEWAL_SENTENCE,
            "step 1's `heartbeat` renews the lease, so the lease TTL does not bound the loop",
            1,
        )
        assert heartbeat != text
        problems = _exit3_and_lease_violations(heartbeat)
        assert LEASE_RENEWAL_SENTENCE in problems
        assert "old step 1's heartbeat lease attribution present" in problems
        unexplained = text.replace(
            "where `<t>` is the `token` from `begin`; before `begin` there is no lease to release",
            "when one is held",
            1,
        )
        assert unexplained != text
        problems = _exit3_and_lease_violations(unexplained)
        assert "exit-3 does not explain <t>" in problems
        assert "exit-3 does not state the before-begin case" in problems

    def test_quoted_path_placeholders_and_absolute_worktree_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _quoted_path_violations(text) == []

    @pytest.mark.parametrize("literal", QUOTED_PATH_LITERALS)
    def test_deleting_quoted_path_literal_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "")
        assert mutated != text
        assert literal in _quoted_path_violations(mutated)

    def test_unquoting_path_placeholders_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        unquoted_worktree = text.replace("--worktree='<abs path>'", "--worktree <abs path>")
        assert unquoted_worktree != text
        problems = _quoted_path_violations(unquoted_worktree)
        assert "--worktree='<abs path>'" in problems
        assert any("unquoted path placeholder present" in p for p in problems)
        relative_worktree = text.replace(
            "git worktree add --detach '<main-checkout>/.worktrees/auto-mode-pr-<n>' <head_sha>",
            "git -C .worktrees/auto-mode-pr-<n> checkout --detach <head_sha>",
            1,
        )
        problems = _quoted_path_violations(relative_worktree)
        assert (
            "git worktree add --detach '<main-checkout>/.worktrees/auto-mode-pr-<n>' <head_sha>"
            in problems
        )
        assert any("git -C .worktrees/auto-mode-pr-<n>" in p for p in problems)
        unquoted_cat = text.replace(
            '--title="$(cat \'<path>\')"',
            '--title="$(cat <path>)"',
            1,
        )
        assert unquoted_cat != text
        problems = _quoted_path_violations(unquoted_cat)
        assert '--title="$(cat \'<path>\')"' in problems
        assert any("cat <path>" in p for p in problems)
        unquoted_review_doc = text.replace('--review-doc=\'<path>\'', "--review-doc <path>")
        problems = _quoted_path_violations(unquoted_review_doc)
        assert '--review-doc=\'<path>\'' in problems
        assert any("unquoted path placeholder present" in p for p in problems)


RESUME_FALLBACK_BULLET = (
    "- No recognised `stage` — restart at plan-mode (step 6) in its worktree when one exists; "
    "otherwise re-run the job from selection."
)
OLD_RESUME_FALLBACK_POINTER = "No recorded pointer"


def _resume_section(text: str) -> str:
    start = text.index("## Resume")
    end = text.index("## Answer table", start)
    return text[start:end]


def _resume_fallback_violations(text: str) -> list[str]:
    problems: list[str] = []
    resume = _resume_section(text)
    bullets = [line for line in resume.splitlines() if line.startswith("- ")]
    if not bullets or bullets[-1] != RESUME_FALLBACK_BULLET:
        problems.append(RESUME_FALLBACK_BULLET)
    if OLD_RESUME_FALLBACK_POINTER in text:
        problems.append("old 'No recorded pointer' wording present")
    return problems


class TestRound8CommandPins:
    def test_resume_fallback_bullet_is_pinned_as_last_resume_bullet(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _resume_fallback_violations(text) == []

    def test_deleting_resume_fallback_bullet_reds_the_pin(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(RESUME_FALLBACK_BULLET, "", 1)
        assert mutated != text
        assert RESUME_FALLBACK_BULLET in _resume_fallback_violations(mutated)

    def test_reverting_resume_fallback_to_no_recorded_pointer_reds_the_pin(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace("No recognised `stage`", OLD_RESUME_FALLBACK_POINTER, 1)
        assert mutated != text
        problems = _resume_fallback_violations(mutated)
        assert RESUME_FALLBACK_BULLET in problems
        assert "old 'No recorded pointer' wording present" in problems

    def test_appending_no_recorded_pointer_wording_reds_the_pin(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text + "\n- No recorded pointer — restart at plan-mode (step 6).\n"
        assert "old 'No recorded pointer' wording present" in _resume_fallback_violations(
            mutated
        )

    def test_moving_resume_fallback_above_reviewed_reds_the_last_bullet_pin(self):
        text = COMMAND.read_text(encoding="utf-8")
        lines = text.splitlines()
        idx = lines.index(RESUME_FALLBACK_BULLET)
        bullet = lines.pop(idx)
        reviewed = next(
            i for i, line in enumerate(lines) if line.startswith("- `reviewed` —")
        )
        lines.insert(reviewed, bullet)
        mutated = "\n".join(lines) + "\n"
        assert mutated != text
        assert RESUME_FALLBACK_BULLET in _resume_fallback_violations(mutated)


ROUND9_STEP6_PRODUCED_LITERAL = (
    "When plan-mode produces a plan, record that plan file's path with the same "
    "`job` call plus `--stage planned --plan-path='<path>'` as soon as the plan "
    "exists, before continuing to step 7."
)
ROUND9_STEP8_RECORD_LITERAL = (
    "Record `stage: reviewed`, the PR number, the reviewed head, the reviewed base "
    "and the review document path with the same `job` call plus `--stage reviewed "
    "--pr <n> --head <reviewed-head> --base <reviewed-base> --review-doc='<path>'`."
)
ROUND9_STEP8_RECORD_RESUME_CLAUSE = (
    "so the recorded `head_sha`, `base_sha` and `review_doc` stay current for resume"
)
OLD_REVIEWED_RECORD_NO_BASE = (
    '--stage reviewed --pr <n> --head <reviewed-head> --review-doc \'<path>\''
)
ROUND9_RESUME_PLANNED_LITERAL = (
    "- `planned` — with a recorded `plan_path`, continue at step 7 with that plan; "
    "with no `plan_path`, run step 6 (do not skip plan-mode) and record the plan "
    "path when plan-mode produces one."
)
OLD_RESUME_PLANNED_LITERAL = "- `planned` — continue at step 7 with the recorded plan."
ROUND9_RESUME_REVIEWED_RECORD_LITERALS = (
    "record the new reviewed head and base with `job --stage reviewed --pr <n> "
    "--head <reviewed-head> --base <reviewed-base> --review-doc='<path>'`",
    "and record the review again with `job --stage reviewed --pr <n> --head "
    "<reviewed-head> --base <reviewed-base> --review-doc='<path>'`",
)
OLD_RESUME_REVIEWED_RECORD_LITERALS = (
    "record the new reviewed head with `job --stage reviewed --pr <n> "
    "--head <reviewed-head> --review-doc '<path>'`",
    "and record the review again with `job --stage reviewed --pr <n> "
    "--head <reviewed-head> --review-doc '<path>'`",
)
OLD_RESUME_REVIEWED_BASE_POINTER = (
    "`<reviewed-base>` is the base tip captured as in step 8"
)
OLD_RESUME_MOVED_BASE_CLAUSE = (
    "when the base moved, capture the new base tip as `<reviewed-base>`, re-run "
    "peer-review against the new base tip, then re-run `check` and `review` "
    "passing `--base <reviewed-base>`"
)
ROUND9_COMMAND_REMOVED_SENTENCES = (
    "the shipped `instruction-tests` check diffs against "
    "`PACT_AUTO_MODE_BASE_SHA` rather than a local branch ref",
    "For `check --main`, the base equals the tip, so the diff is empty and passes.",
)
ROUND9_CHANGELOG_INSTRUCTION_TESTS_LITERALS = (
    "The former `instruction-tests` check is removed",
    "removing it also drops the old check's non-`.md` fail-closed limitation",
)
ROUND9_CHANGELOG_POLICY_LITERALS = (
    "with one check, `lint-gate`",
    "`boundary_extra_paths` lists `docs/**` and `bench/**`",
)
OLD_CHANGELOG_INSTRUCTION_TESTS_CLAUSE = (
    "fail-closed NUL-delimited `instruction-tests` check"
)


def _round9_step6_produced_plan_violations(text: str) -> list[str]:
    if ROUND9_STEP6_PRODUCED_LITERAL in _numbered_step(text, 6):
        return []
    return ["step 6 produced-plan recording missing"]


def _round9_step8_record_violations(text: str) -> list[str]:
    block = _numbered_step(text, 8)
    problems: list[str] = []
    if ROUND9_STEP8_RECORD_LITERAL not in block:
        problems.append("step 8 reviewed-base record missing")
    if ROUND9_STEP8_RECORD_RESUME_CLAUSE not in block:
        problems.append("step 8 recorded-fields resume clause missing")
    if "Do this on every review, including a re-review" not in block:
        problems.append("step 8 re-review record clause missing")
    if OLD_REVIEWED_RECORD_NO_BASE in text:
        problems.append("old reviewed record without --base present")
    return problems


def _round9_resume_planned_violations(text: str) -> list[str]:
    problems: list[str] = []
    if ROUND9_RESUME_PLANNED_LITERAL not in _resume_section(text):
        problems.append("resume planned bullet missing")
    if OLD_RESUME_PLANNED_LITERAL in text:
        problems.append("old resume planned wording present")
    return problems


def _round9_resume_reviewed_violations(text: str) -> list[str]:
    line = next(
        (ln for ln in text.splitlines() if ln.startswith("- `reviewed` —")), ""
    )
    problems = [
        literal
        for literal in ROUND9_RESUME_REVIEWED_RECORD_LITERALS
        if literal not in line
    ]
    for old in OLD_RESUME_REVIEWED_RECORD_LITERALS:
        if old in text:
            problems.append(f"old resume reviewed record wording present: {old!r}")
    return problems


def _round9_command_removed_instruction_tests_violations(text: str) -> list[str]:
    problems: list[str] = []
    if "instruction-tests" in text:
        problems.append("instruction-tests wording present in command")
    for sentence in ROUND9_COMMAND_REMOVED_SENTENCES:
        if sentence in text:
            problems.append(
                f"removed instruction-tests sentence present: {sentence!r}"
            )
    return problems


def _round9_changelog_violations(text: str) -> list[str]:
    problems = [
        f"CHANGELOG missing instruction-tests removal clause: {literal!r}"
        for literal in ROUND9_CHANGELOG_INSTRUCTION_TESTS_LITERALS
        if literal not in text
    ]
    problems.extend(
        f"CHANGELOG missing policy clause: {literal!r}"
        for literal in ROUND9_CHANGELOG_POLICY_LITERALS
        if literal not in text
    )
    if OLD_CHANGELOG_INSTRUCTION_TESTS_CLAUSE in text:
        problems.append("old CHANGELOG instruction-tests check claim present")
    return problems


class TestRound9CommandPins:
    def test_step6_produced_plan_recording_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round9_step6_produced_plan_violations(text) == []
        deleted = text.replace(ROUND9_STEP6_PRODUCED_LITERAL, "", 1)
        assert deleted != text
        assert "step 6 produced-plan recording missing" in (
            _round9_step6_produced_plan_violations(deleted)
        )
        assert "step 6 --plan-path count is not 2" in _step6_duplicate_violations(
            deleted
        )

    def test_step8_reviewed_base_record_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round9_step8_record_violations(text) == []
        deleted = text.replace(ROUND9_STEP8_RECORD_LITERAL, "", 1)
        assert deleted != text
        assert "step 8 reviewed-base record missing" in _round9_step8_record_violations(
            deleted
        )
        old_form = text + "\n" + OLD_REVIEWED_RECORD_NO_BASE + "\n"
        assert "old reviewed record without --base present" in (
            _round9_step8_record_violations(old_form)
        )
        no_base = text.replace(
            ROUND9_STEP8_RECORD_LITERAL,
            ROUND9_STEP8_RECORD_LITERAL.replace(" --base <reviewed-base>", ""),
            1,
        )
        assert no_base != text
        assert "step 8 reviewed-base record missing" in _round9_step8_record_violations(
            no_base
        )
        no_clause = text.replace(ROUND9_STEP8_RECORD_RESUME_CLAUSE, "", 1)
        assert no_clause != text
        assert "step 8 recorded-fields resume clause missing" in (
            _round9_step8_record_violations(no_clause)
        )

    def test_resume_planned_bullet_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round9_resume_planned_violations(text) == []
        deleted = text.replace(ROUND9_RESUME_PLANNED_LITERAL, "", 1)
        assert deleted != text
        assert "resume planned bullet missing" in _round9_resume_planned_violations(
            deleted
        )
        reverted = text.replace(
            ROUND9_RESUME_PLANNED_LITERAL, OLD_RESUME_PLANNED_LITERAL, 1
        )
        assert reverted != text
        problems = _round9_resume_planned_violations(reverted)
        assert "resume planned bullet missing" in problems
        assert "old resume planned wording present" in problems

    def test_resume_reviewed_recorded_base_and_moved_base_wording_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _moved_base_recovery_violations(text) == []
        assert _round9_resume_reviewed_violations(text) == []
        reverted_pointer = text.replace(
            RESUME_REVIEWED_BASE_POINTER, OLD_RESUME_REVIEWED_BASE_POINTER, 1
        )
        assert reverted_pointer != text
        assert "resume reviewed-base pointer missing" in (
            _moved_base_recovery_violations(reverted_pointer)
        )
        reverted_clause = text.replace(
            RESUME_MOVED_BASE_CLAUSE, OLD_RESUME_MOVED_BASE_CLAUSE, 1
        )
        assert reverted_clause != text
        assert "resume moved_base recovery missing" in (
            _moved_base_recovery_violations(reverted_clause)
        )
        for literal in ROUND9_RESUME_REVIEWED_RECORD_LITERALS:
            deleted = text.replace(literal, "", 1)
            assert deleted != text
            assert literal in _round9_resume_reviewed_violations(deleted)
        for old in OLD_RESUME_REVIEWED_RECORD_LITERALS:
            appended = text + "\n" + old + "\n"
            assert any(
                "old resume reviewed record wording present" in p
                for p in _round9_resume_reviewed_violations(appended)
            )

    def test_command_drops_instruction_tests_wording_and_removed_sentences(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round9_command_removed_instruction_tests_violations(text) == []
        policy_line = _line_containing(
            text, "Policy checks run with `PACT_AUTO_MODE_BASE_SHA`"
        )
        assert policy_line == (
            "Policy checks run with `PACT_AUTO_MODE_BASE_SHA` and "
            "`PACT_AUTO_MODE_HEAD_SHA` set to the base and head commits under test."
        )
        for sentence in ROUND9_COMMAND_REMOVED_SENTENCES:
            reverted = text + "\n" + sentence + "\n"
            assert sentence in reverted
            assert any(
                "removed instruction-tests sentence present" in p
                for p in _round9_command_removed_instruction_tests_violations(reverted)
            )
        revived = text + "\nRun the `instruction-tests` check.\n"
        assert (
            "instruction-tests wording present in command"
            in _round9_command_removed_instruction_tests_violations(revived)
        )

    def test_changelog_records_instruction_tests_removal_and_policy_facts(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round9_changelog_violations(changelog) == []
        for literal in (
            *ROUND9_CHANGELOG_INSTRUCTION_TESTS_LITERALS,
            *ROUND9_CHANGELOG_POLICY_LITERALS,
        ):
            mutated = changelog.replace(literal, "", 1)
            assert mutated != changelog
            problems = _round9_changelog_violations(mutated)
            assert any(literal in problem for problem in problems)
        old_claim = changelog + "\n- " + OLD_CHANGELOG_INSTRUCTION_TESTS_CLAUSE + "\n"
        assert (
            "old CHANGELOG instruction-tests check claim present"
            in _round9_changelog_violations(old_claim)
        )


ROUND16_RECORDED_BASE_STEP8_LITERALS = (
    "`check --pr` exit 1 with `moved_base` — the resolved recorded reviewed base differs from the live base tip, and no receipt is written: mirror the moved-base recovery — capture the new base tip as `<reviewed-base>`, re-run peer-review against the new base tip, record the job again with `--stage reviewed --pr <n> --head <reviewed-head> --base <reviewed-base> --review-doc='<path>'`, then re-run `check` and `review`.",
    "`check --pr` exit 1 with `missing_recorded_base` — the PR has job rows but no unambiguous valid 40-hex recorded base: capture the base branch's live tip as `<reviewed-base>` and record the job with `--stage reviewed --pr <n> --head <reviewed-head> --base <reviewed-base> --review-doc='<path>'` using the reviewed head from the last review, then re-run `check` and `review`; when no review has run yet, capture the base tip, run peer-review at the live PR head, then record the job and re-run `check` and `review`; when no valid base can be recorded (for example conflicting recorded bases across open jobs), park the item with `--needs owner` (see the park branch below).",
    "`review --head` exit 1 with `missing_recorded_base` — no receipt is written: record the reviewed base on the job — capture the base branch's live tip as `<reviewed-base>` and record the job with `--stage reviewed --pr <n> --head <reviewed-head> --base <reviewed-base> --review-doc='<path>'` using the reviewed head from the last review (when no review has run yet, capture the base tip, run peer-review at the live PR head, then record) — then re-run `check` and `review`; when no valid base can be recorded (for example conflicting recorded bases across open jobs), park the item with `--needs owner` (see the park branch below).",
)
ROUND16_RECORDED_BASE_OUTPUT_LITERALS = (
    "A `moved_base` or `missing_recorded_base` exit 1 writes no receipt: recover as in step 8 — capture or record the reviewed base on the job and re-run `check` and `review`, parking with `--needs owner` when no valid base can be recorded.",
    "A `missing_recorded_base` exit 1 writes no receipt too: record the reviewed base on the job and re-run `check` and `review` as in step 8.",
)
ROUND16_RECORDED_BASE_LITERALS = (
    *ROUND16_RECORDED_BASE_STEP8_LITERALS,
    *ROUND16_RECORDED_BASE_OUTPUT_LITERALS,
)


def _round16_recorded_base_violations(text: str) -> list[str]:
    problems: list[str] = []
    step8 = _numbered_step(text, 8)
    for literal in ROUND16_RECORDED_BASE_STEP8_LITERALS:
        if literal not in step8:
            problems.append(literal)
    check_output_line = _line_containing(
        text, "`check --pr` exit 1 with `check_failed` continues"
    )
    if ROUND16_RECORDED_BASE_OUTPUT_LITERALS[0] not in check_output_line:
        problems.append(ROUND16_RECORDED_BASE_OUTPUT_LITERALS[0])
    review_output_line = _line_containing(
        text, "`review --head` exit 1 with `moved_head`"
    )
    if ROUND16_RECORDED_BASE_OUTPUT_LITERALS[1] not in review_output_line:
        problems.append(ROUND16_RECORDED_BASE_OUTPUT_LITERALS[1])
    return problems


class TestRound16CommandPins:
    def test_recorded_base_recovery_wording_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        for literal in ROUND16_RECORDED_BASE_LITERALS:
            assert text.count(literal) == 1, literal
        assert _round16_recorded_base_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND16_RECORDED_BASE_LITERALS)
    def test_deleting_recorded_base_recovery_literal_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _round16_recorded_base_violations(mutated)


def _round17_prose_violations(text: str) -> list[str]:
    problems: list[str] = []
    step4 = _numbered_step(text, 4)
    if ROUND17_STEP4_LITERAL not in step4:
        problems.append(ROUND17_STEP4_LITERAL)
    step8 = _numbered_step(text, 8)
    for literal in ROUND17_STEP8_LITERALS:
        if literal not in step8:
            problems.append(literal)
    row5 = _answer_rows(text).get(5, {}).get("answer", "")
    for literal in ROUND17_ROW5_LITERALS:
        if literal not in row5:
            problems.append(literal)
    return problems


class TestRound17CommandPins:
    def test_first_publish_order_row5_and_step4_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        for literal in ROUND17_PROSE_LITERALS:
            assert text.count(literal) == 1, literal
        assert _round17_prose_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND17_PROSE_LITERALS)
    def test_deleting_round17_prose_literal_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _round17_prose_violations(mutated)


ROUND18_EQUAL_HEAD_LITERAL = (
    "When the worktree HEAD equals the live PR head (`gh pr view <n> --json headRefOid`), there is nothing to push: skip the fork and write-access check and continue read-only to record `stage: reviewed`, then run `check`, `review` and `gate`."
)
ROUND18_DIFFERS_HEAD_LITERAL = 'When the worktree HEAD differs from the live PR head, establish the ancestry direction before pushing: read the live PR head (`live_head=$(gh pr view <n> --json headRefOid --jq .headRefOid)`) and run `git merge-base --is-ancestor "$live_head" HEAD`. When that check fails (non-zero: the worktree lacks the live PR head, or the histories diverged), do not push; fetch the live PR head as in step 4 (`git fetch origin refs/pull/<n>/head` or the PR\'s head ref); run `git merge-base --is-ancestor HEAD "$live_head"`: when it succeeds (the worktree HEAD is behind the live head; a fast-forward), for a new-PR item keep the job branch checked out and move it to the live head (`git -C \'<worktree>\' checkout auto-mode/<motion>-<item-slug>`, then `git -C \'<worktree>\' reset --hard <live_head>`), while for a PR-sourced item check out the detached worktree at the live head (`git -C \'<worktree>\' checkout --detach <live_head>`), then re-run peer-review at the live PR head and `check` and `review` again with the new reviewed head; when it fails (the histories diverged), do not reset --hard or discard local commits — park the item with `--needs owner`, or rebase/cherry-pick the local commits onto the fetched live head and re-run peer-review at the live PR head and `check` and `review` again with the new reviewed head. Only when `git merge-base --is-ancestor "$live_head" HEAD` succeeds — the worktree HEAD is ahead of the live PR head, from local commits made during review — does the publish apply: for a new-PR item, push the job branch from the job worktree (the job-branch push command above) and create the PR if peer-review has not (peer-review Step 2); if that push fails, park the item with `--needs access` (see the park branch below) and end the job; for a PR-sourced item, read the PR head branch into a shell variable (`head_ref=$(gh pr view <n> --json headRefName --jq .headRefName)`) and validate it (`git check-ref-format --branch "$head_ref"`; when it fails, park the item with `--needs access` and end the job); reject before pushing a `head_ref` that equals the default branch name (`default_branch=$(gh repo view --json defaultBranchRef --jq .defaultBranchRef.name)`), is literally `HEAD`, or begins with `refs/` (a full ref such as `refs/heads/main` would make the refspec address the default branch), parking the item with `--needs access` and ending the job in each case; read the PR\'s head repository (`head_repo=$(gh pr view <n> --json headRepositoryOwner,headRepository --jq \'"\\(.headRepositoryOwner.login)/\\(.headRepository.name)"\')`) and compare it with the current repository\'s slug (`repo_slug=$(gh repo view --json nameWithOwner --jq .nameWithOwner)`): when `$head_repo` equals `$repo_slug`, the PR is from this repository — push the new commit to that branch with a quoted refspec, for example `git push origin "HEAD:$head_ref"`; if the push fails, or the PR comes from a fork or you lack write access, park the item with `--needs access` (see the park branch below) and end the job. Then read the live PR head (`gh pr view <n> --json headRefOid`) and confirm it equals the worktree HEAD; when it still differs (someone else pushed), fetch the live PR head as in step 4 (`git fetch origin refs/pull/<n>/head` or the PR\'s head ref); check `git merge-base --is-ancestor HEAD "$live_head"`: when it succeeds (the worktree HEAD is behind the live head; a fast-forward), for a new-PR item keep the job branch checked out and move it to the live head (`git -C \'<worktree>\' checkout auto-mode/<motion>-<item-slug>`, then `git -C \'<worktree>\' reset --hard <live_head>`), while for a PR-sourced item check out the detached worktree at the live head (`git -C \'<worktree>\' checkout --detach <live_head>`), then re-run peer-review at the live PR head; when it fails (the histories diverged), do not reset --hard or discard local commits — park the item with `--needs owner`, or rebase/cherry-pick the local commits onto the fetched live head and re-run peer-review at the live PR head.'
ROUND18_FORK_GATE_LITERALS = (
    ROUND18_EQUAL_HEAD_LITERAL,
    ROUND18_DIFFERS_HEAD_LITERAL,
)


def _round18_fork_gate_violations(text: str) -> list[str]:
    step8 = _numbered_step(text, 8)
    return [literal for literal in ROUND18_FORK_GATE_LITERALS if literal not in step8]


class TestRound18CommandPins:
    def test_equal_head_read_only_and_differs_gate_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        for literal in ROUND18_FORK_GATE_LITERALS:
            assert text.count(literal) == 1, literal
        assert _round18_fork_gate_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND18_FORK_GATE_LITERALS)
    def test_deleting_round18_fork_gate_literal_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _round18_fork_gate_violations(mutated)


ROUND19_ANCESTRY_LITERALS = (
    'When the worktree HEAD differs from the live PR head, establish the ancestry direction before pushing: read the live PR head (`live_head=$(gh pr view <n> --json headRefOid --jq .headRefOid)`) and run `git merge-base --is-ancestor "$live_head" HEAD`.',
    'When that check fails (non-zero: the worktree lacks the live PR head, or the histories diverged), do not push; fetch the live PR head as in step 4 (`git fetch origin refs/pull/<n>/head` or the PR\'s head ref); run `git merge-base --is-ancestor HEAD "$live_head"`: when it succeeds (the worktree HEAD is behind the live head; a fast-forward), for a new-PR item keep the job branch checked out and move it to the live head (`git -C \'<worktree>\' checkout auto-mode/<motion>-<item-slug>`, then `git -C \'<worktree>\' reset --hard <live_head>`), while for a PR-sourced item check out the detached worktree at the live head (`git -C \'<worktree>\' checkout --detach <live_head>`), then re-run peer-review at the live PR head and `check` and `review` again with the new reviewed head; when it fails (the histories diverged), do not reset --hard or discard local commits — park the item with `--needs owner`, or rebase/cherry-pick the local commits onto the fetched live head and re-run peer-review at the live PR head and `check` and `review` again with the new reviewed head.',
    'Only when `git merge-base --is-ancestor "$live_head" HEAD` succeeds — the worktree HEAD is ahead of the live PR head, from local commits made during review — does the publish apply:',
)
ROUND19_REFSPEC_LITERALS = (
    "default_branch=$(gh repo view --json defaultBranchRef --jq .defaultBranchRef.name)",
    "equals the default branch name",
    "is literally `HEAD`",
    "begins with `refs/`",
)
ROUND19_ORDER_LITERAL = "before the review that produces the verdict"
ROUND19_PUBLISH_LITERALS = (
    ROUND19_ORDER_LITERAL,
    *ROUND19_ANCESTRY_LITERALS,
    *ROUND19_REFSPEC_LITERALS,
)


def _round19_publish_violations(text: str) -> list[str]:
    step8 = _numbered_step(text, 8)
    return [literal for literal in ROUND19_PUBLISH_LITERALS if literal not in step8]


class TestRound19CommandPins:
    def test_ancestry_refspec_and_order_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        for literal in ROUND19_PUBLISH_LITERALS:
            assert text.count(literal) == 1, literal
        assert _round19_publish_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND19_PUBLISH_LITERALS)
    def test_deleting_round19_publish_literal_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _round19_publish_violations(mutated)


ROUND20_PREREQ_LITERALS = (
    "The repository must provide `.pact/auto-mode.toml` on its default branch: the subcommands that evaluate policy read it there, and for those subcommands a missing or unreadable file exits 3 `policy_unreadable`. Its schema: required `schema_version` (must be `1`), `motions`, `open_pr_cap`, `trusted_authors`, `checks`, `judges`, `boundary_extra_paths` and `rules`; optional `security_source`, `security_label`, `motion_labels`, `climb_targets` and `main_red_local_checks`; an unknown key or invalid value exits 1 `policy_malformed`. The `.pact/auto-mode.toml` in the PACT-Plugin repository is the shipped example of the exact shapes.",
    "For `policy_unreadable`, tell the owner the repository must provide that file on its default branch (schema: required `schema_version`, `motions`, `open_pr_cap`, `trusted_authors`, `checks`, `judges`, `boundary_extra_paths`, `rules`; optional `security_source`, `security_label`, `motion_labels`, `climb_targets`, `main_red_local_checks`; the PACT-Plugin repository's `.pact/auto-mode.toml` is the example).",
)
ROUND20_NEW_PR_ANCESTRY_LITERALS = (
    "For a new-PR item, when no PR exists yet, push the job branch from the job worktree — for example `git push -u origin auto-mode/<motion>-<item-slug>` — and create the PR if peer-review has not (peer-review Step 2).",
    "For a new-PR item whose PR already exists, and for a PR-sourced item (the worktree is detached at `head_sha`), check the live PR head before pushing.",
    'does the publish apply: for a new-PR item, push the job branch from the job worktree (the job-branch push command above) and create the PR if peer-review has not (peer-review Step 2); if that push fails, park the item with `--needs access` (see the park branch below) and end the job; for a PR-sourced item,',
)
ROUND20_PROSE_LITERALS = (
    *ROUND20_PREREQ_LITERALS,
    *ROUND20_NEW_PR_ANCESTRY_LITERALS,
)


def _round20_prose_violations(text: str) -> list[str]:
    problems: list[str] = []
    if ROUND20_PREREQ_LITERALS[0] not in text:
        problems.append(ROUND20_PREREQ_LITERALS[0])
    step1 = _numbered_step(text, 1)
    if ROUND20_PREREQ_LITERALS[1] not in step1:
        problems.append(ROUND20_PREREQ_LITERALS[1])
    step8 = _numbered_step(text, 8)
    for literal in ROUND20_NEW_PR_ANCESTRY_LITERALS:
        if literal not in step8:
            problems.append(literal)
    return problems


class TestRound20CommandPins:
    def test_prereq_doc_and_new_pr_ancestry_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        for literal in ROUND20_PROSE_LITERALS:
            assert text.count(literal) == 1, literal
        assert _round20_prose_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND20_PROSE_LITERALS)
    def test_deleting_round20_prose_literal_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _round20_prose_violations(mutated)


ROUND21_CHECK_MAIN_LITERALS = (
    "`check --main` exit 1 whose `reasons` include `check_failed` means the local main checks ran and are red: record it and continue the run.",
    "`check --main` exit 1 whose `reasons` include `lease_lost` or `policy_malformed` stops the run: report the detail, release the lease with `end --token <t>` when one is held, and stop.",
)
ROUND21_POLICY_UNREADABLE_LITERAL = "The `policy_unreadable` detail is the raw `gh` error: `.pact/auto-mode.toml` may be absent from the default branch or the token may lack access."
ROUND21_PROSE_LITERALS = (
    *ROUND21_CHECK_MAIN_LITERALS,
    ROUND21_POLICY_UNREADABLE_LITERAL,
)


def _round21_prose_violations(text: str) -> list[str]:
    problems: list[str] = []
    check_main_line = _line_containing(
        text, "`check --main` exit 1 whose `reasons` include "
    )
    for literal in ROUND21_CHECK_MAIN_LITERALS:
        if literal not in check_main_line:
            problems.append(literal)
    step1 = _numbered_step(text, 1)
    if ROUND21_POLICY_UNREADABLE_LITERAL not in step1:
        problems.append(ROUND21_POLICY_UNREADABLE_LITERAL)
    return problems


class TestRound21CommandPins:
    def test_check_main_and_policy_unreadable_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        for literal in ROUND21_PROSE_LITERALS:
            assert text.count(literal) == 1, literal
        assert _round21_prose_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND21_PROSE_LITERALS)
    def test_deleting_round21_prose_literal_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _round21_prose_violations(mutated)


ROUND22_EXIT1_POLICY_MALFORMED_LITERAL = "Any policy-reading subcommand can exit 1 with `reasons` containing `policy_malformed` (for example `select`, which then carries no `action`): report the detail, release the lease with `end --token <t>` when one is held, and stop."
ROUND22_EXIT1_LEASE_LOST_LITERAL = "Any token-holding subcommand can exit 1 with `reasons` containing `lease_lost` (`check --pr`, `check --head/--base`, `review`, `gate`, and the lease-token commands `job`, `park`, `job-end`, `heartbeat`, `end`; `check --main` has its own bullet below): a `lease_lost` exit 1 stops the run (a stopping limit: report the detail and stop)."
ROUND22_EXIT1_LITERALS = (
    ROUND22_EXIT1_POLICY_MALFORMED_LITERAL,
    ROUND22_EXIT1_LEASE_LOST_LITERAL,
)
ROUND22_OLD_EXIT1_LITERAL = "Any policy-reading subcommand can exit 1 with `reasons` containing `lease_lost` or `policy_malformed` (for example `select`, which then carries no `action`, `check --pr`, `review`, or `gate`): a `lease_lost` exit 1 stops the run (a stopping limit: report the detail and stop), and a `policy_malformed` exit 1 reports the detail and stops."
ROUND22_JOB_WEDGE_LITERALS = (
    "`job` exit 1 whose `reasons` include `motion_disabled` or `cap_reached` while updating an already-open job (a resumed job, or a recorded job getting a stage update) means a policy edit disabled the job's motion or lowered `open_pr_cap`: `select` would resume that job on every run.",
    'Run `park --token <t> --item=\'<item_key>\' --needs owner --reason="<reasons>"` with `--tried` and `--recommendation` in the shell-safe equals form, then `job-end --token <t> --job <job_id> --outcome parked --why "<reasons>"`, and loop back to step 3 to re-select instead of stopping — neither command reads policy.',
    "A new job refused with those reasons is reported and ends the run at step 9.",
)
ROUND22_STEP2_LITERALS = (
    "`check --main` exit 1 whose `reasons` include `check_failed` is local-check data (the checks ran and failed): record it and continue; the next `select` reads the recorded result.",
    "A `check --main` exit 1 with `lease_lost` or `policy_malformed` stops the run: report the detail, release the lease with `end --token <t>` when one is held, and stop.",
)
ROUND22_STEP5_LITERAL = "A refusal (`reasons`) — report it and go to step 9, except `motion_disabled` or `cap_reached` on an already-open job: park the item and `job-end` the job with the reason, then loop back to step 3 to re-select as the exit-1 rules say."
ROUND22_SLUG_LITERAL = 'an existing branch is resolved by answer table row 14 (a ledger row with `event: "job"` naming this branch for a different `item_key` parks as a collision; this item\'s own prior or interrupted attempt is checked out)'
ROUND22_PROSE_LITERALS = (
    *ROUND22_EXIT1_LITERALS,
    *ROUND22_JOB_WEDGE_LITERALS,
    *ROUND22_STEP2_LITERALS,
    ROUND22_STEP5_LITERAL,
    ROUND22_SLUG_LITERAL,
)


def _round22_prose_violations(text: str) -> list[str]:
    problems: list[str] = []
    exit1_line = _line_containing(text, "exit 1 with `reasons` containing")
    for literal in ROUND22_EXIT1_LITERALS:
        if literal not in exit1_line:
            problems.append(literal)
    if ROUND22_OLD_EXIT1_LITERAL in text:
        problems.append(ROUND22_OLD_EXIT1_LITERAL)
    for literal in ROUND22_JOB_WEDGE_LITERALS:
        if literal not in text:
            problems.append(literal)
    step2 = _numbered_step(text, 2)
    for literal in ROUND22_STEP2_LITERALS:
        if literal not in step2:
            problems.append(literal)
    step4 = _numbered_step(text, 4)
    if ROUND22_SLUG_LITERAL not in step4:
        problems.append(ROUND22_SLUG_LITERAL)
    step5 = _numbered_step(text, 5)
    if ROUND22_STEP5_LITERAL not in step5:
        problems.append(ROUND22_STEP5_LITERAL)
    return problems


class TestRound22CommandPins:
    def test_job_wedge_exit1_step2_and_slug_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        for literal in ROUND22_PROSE_LITERALS:
            assert text.count(literal) == 1, literal
        assert _round22_prose_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND22_PROSE_LITERALS)
    def test_deleting_round22_prose_literal_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert literal in _round22_prose_violations(mutated)

    def test_old_combined_exit1_claim_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(
            f"{ROUND22_EXIT1_POLICY_MALFORMED_LITERAL} "
            f"{ROUND22_EXIT1_LEASE_LOST_LITERAL}",
            ROUND22_OLD_EXIT1_LITERAL,
            1,
        )
        assert mutated != text
        assert ROUND22_OLD_EXIT1_LITERAL in _round22_prose_violations(mutated)


ROUND29_LEASE_RELEASE_LITERALS = (
    "- Any other argument, or a usage error (exit 2) — report the `detail`, release the lease with `end --token <t>` when one is held, and stop.",
    "- exit 2 — command-line misuse; `error: \"usage\"` and `detail`: report them, release the lease with `end --token <t>` when one is held, and stop.",
)
ROUND29_RESUME_FETCH_CHECKOUT_LITERAL = '- `reviewed` — continue at step 8 from the publish step, then `check`; the recorded `head_sha` is the reviewed head (the live PR head recorded at the last review) and `<reviewed-base>` is the job\'s recorded `base_sha` (not a fresh read of the live base tip). If the worktree HEAD is ahead of the live PR head (a local unpublished commit), publish it as in step 8, re-run peer-review at the new head, then `check` and `review`, then record the new reviewed head and base with `job --stage reviewed --pr <n> --head <reviewed-head> --base <reviewed-base> --review-doc=\'<path>\'`. When `review` must be re-run after a moved head or base: push a local unpublished worktree HEAD first, re-run peer-review at the new head, and re-run `check` and `review`; when the live PR head is a commit the worktree lacks, fetch the live PR head as in step 4 (`git fetch origin refs/pull/<n>/head` or the PR\'s head ref); read the live PR head (`live_head=$(gh pr view <n> --json headRefOid --jq .headRefOid)`) and check `git merge-base --is-ancestor HEAD "$live_head"`: when it succeeds (the worktree HEAD is behind the live head; a fast-forward), for a new-PR item keep the job branch checked out and move it to the live head (`git -C \'<worktree>\' checkout auto-mode/<motion>-<item-slug>`, then `git -C \'<worktree>\' reset --hard <live_head>`), while for a PR-sourced item check out the detached worktree at the live head (`git -C \'<worktree>\' checkout --detach <live_head>`), then re-run peer-review at the live PR head (publishing any commits it makes); when it fails (the histories diverged), do not reset --hard or discard local commits — park the item with `--needs owner`, or rebase/cherry-pick the local commits onto the fetched live head and re-run peer-review at the live PR head and `check` and `review` again; when the base moved — including when the job\'s recorded `base_sha` differs from the live base tip — treat it as `moved_base`: capture the new base tip as `<reviewed-base>`, re-run peer-review against the new base tip, record the job again with `--stage reviewed --pr <n> --head <reviewed-head> --base <reviewed-base> --review-doc=\'<path>\'`, then re-run `check` and `review` passing `--base <reviewed-base>`; reuse the review-doc path from the job\'s `review_doc` field unless peer-review writes a new document, and record the review again with `job --stage reviewed --pr <n> --head <reviewed-head> --base <reviewed-base> --review-doc=\'<path>\'`. Every reviewed-stage `job` record in this bullet omits `--opens-pr` and `--branch` (it updates the existing job and keeps its recorded `opens_pr`: true for a new-PR job, false for a PR-sourced job).'
ROUND29_LEASE_RELEASE_CLAUSE = "release the lease with `end --token <t>` when one is held"
ROUND29_FETCH_CHECKOUT_CLAUSE = 'fetch the live PR head as in step 4 (`git fetch origin refs/pull/<n>/head` or the PR\'s head ref); read the live PR head (`live_head=$(gh pr view <n> --json headRefOid --jq .headRefOid)`) and check `git merge-base --is-ancestor HEAD "$live_head"`: when it succeeds (the worktree HEAD is behind the live head; a fast-forward), for a new-PR item keep the job branch checked out and move it to the live head (`git -C \'<worktree>\' checkout auto-mode/<motion>-<item-slug>`, then `git -C \'<worktree>\' reset --hard <live_head>`), while for a PR-sourced item check out the detached worktree at the live head (`git -C \'<worktree>\' checkout --detach <live_head>`)'
ROUND29_FETCH_CHECKOUT_CLAUSE_RUN = 'fetch the live PR head as in step 4 (`git fetch origin refs/pull/<n>/head` or the PR\'s head ref); run `git merge-base --is-ancestor HEAD "$live_head"`: when it succeeds (the worktree HEAD is behind the live head; a fast-forward), for a new-PR item keep the job branch checked out and move it to the live head (`git -C \'<worktree>\' checkout auto-mode/<motion>-<item-slug>`, then `git -C \'<worktree>\' reset --hard <live_head>`), while for a PR-sourced item check out the detached worktree at the live head (`git -C \'<worktree>\' checkout --detach <live_head>`)'
ROUND29_FETCH_CLAUSE = "fetch the live PR head as in step 4 (`git fetch origin refs/pull/<n>/head` or the PR's head ref)"
ROUND29_NEW_PR_RECOVERY_CLAUSE = "for a new-PR item keep the job branch checked out and move it to the live head (`git -C '<worktree>' checkout auto-mode/<motion>-<item-slug>`, then `git -C '<worktree>' reset --hard <live_head>`)"
ROUND29_PR_SOURCED_RECOVERY_CLAUSE = "while for a PR-sourced item check out the detached worktree at the live head (`git -C '<worktree>' checkout --detach <live_head>`)"
ROUND29_LEASE_RELEASE_LINE_MARKERS = (
    "- Any other argument, or a usage error (exit 2)",
    "Any policy-reading subcommand can exit 1",
    "`check --main` exit 1 whose `reasons` include `lease_lost`",
    "- exit 2 — command-line misuse",
    "A `check --main` exit 1 with `lease_lost`",
)
ROUND29_FETCH_CHECKOUT_LINE_MARKERS = (
    "`review --head` exit 1 with `moved_head` or `moved_base` writes no receipt",
    "**Publish first.**",
    "review --token <t> --pr <n> --head <reviewed-head> --base <reviewed-base> --verdict",
    "`deny` whose `reasons` include `moved_head` or `moved_base`",
    "- `reviewed` — continue at step 8 from the publish step",
)


def _round29_lease_release_violations(text: str) -> list[str]:
    problems: list[str] = []
    for literal in ROUND29_LEASE_RELEASE_LITERALS:
        if text.count(literal) != 1:
            problems.append(f"lease-release bullet missing or repeated: {literal!r}")
    for marker in ROUND29_LEASE_RELEASE_LINE_MARKERS:
        line = _line_containing(text, marker)
        if ROUND29_LEASE_RELEASE_CLAUSE not in line:
            problems.append(f"lease-release clause missing on line: {marker!r}")
    stop_line = _line_containing(text, "On any stop after `begin`")
    if "release the lease with `end --token <t>` before stopping" not in stop_line:
        problems.append("stop-after-begin lease-release rule missing")
    return problems


def _round29_fetch_checkout_violations(text: str) -> list[str]:
    problems: list[str] = []
    if text.count(ROUND29_RESUME_FETCH_CHECKOUT_LITERAL) != 1:
        problems.append("resume reviewed fetch/checkout line missing or repeated")
    if text.count(ROUND29_FETCH_CHECKOUT_CLAUSE) != 4:
        problems.append("fetch/checkout clause count is not 4")
    if text.count(ROUND29_FETCH_CHECKOUT_CLAUSE_RUN) != 1:
        problems.append("fetch/checkout run clause count is not 1")
    for marker in ROUND29_FETCH_CHECKOUT_LINE_MARKERS:
        line = _line_containing(text, marker)
        for clause in (
            ROUND29_FETCH_CLAUSE,
            ROUND29_NEW_PR_RECOVERY_CLAUSE,
            ROUND29_PR_SOURCED_RECOVERY_CLAUSE,
        ):
            if clause not in line:
                problems.append(
                    f"recovery clause missing on line {marker!r}: {clause!r}"
                )
    return problems


class TestRound29CommandPins:
    def test_lease_release_and_fetch_checkout_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round29_lease_release_violations(text) == []
        assert _round29_fetch_checkout_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND29_LEASE_RELEASE_LITERALS)
    def test_deleting_round29_lease_release_literal_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert _round29_lease_release_violations(mutated)

    def test_deleting_round29_resume_fetch_literal_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND29_RESUME_FETCH_CHECKOUT_LITERAL, "", 1)
        assert mutated != text
        assert _round29_fetch_checkout_violations(mutated)

    def test_deleting_fetch_checkout_clause_from_any_recovery_line_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND29_FETCH_CHECKOUT_CLAUSE, "", 1)
        assert mutated != text
        assert _round29_fetch_checkout_violations(mutated)

    def test_deleting_run_fetch_checkout_clause_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND29_FETCH_CHECKOUT_CLAUSE_RUN, "", 1)
        assert mutated != text
        assert _round29_fetch_checkout_violations(mutated)

    @pytest.mark.parametrize(
        "clause",
        (
            ROUND29_FETCH_CLAUSE,
            ROUND29_NEW_PR_RECOVERY_CLAUSE,
            ROUND29_PR_SOURCED_RECOVERY_CLAUSE,
        ),
    )
    def test_deleting_round29_branch_clause_reds(self, clause):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(clause, "", 1)
        assert mutated != text
        assert _round29_fetch_checkout_violations(mutated)

    def test_deleting_lease_release_clause_from_any_stop_line_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND29_LEASE_RELEASE_CLAUSE, "", 1)
        assert mutated != text
        assert _round29_lease_release_violations(mutated)


ROUND36_STEP5_SAME_JOB_DEFINITION = (
    'Where a later step says "the same `job` call", it means the call\'s '
    "core fields (`--token`, `--item`, `--motion`, `--title`, `--worktree`) "
    "plus the stage flags given in that step."
)
ROUND36_STEP5_OMITS_FLAGS = (
    "All such calls update the existing job and omit `--opens-pr` and `--branch` (the job keeps its recorded `opens_pr`: true for a new-PR job, false for a PR-sourced job); `--opens-pr` on a PR-attached job update, `--opens-pr` on an update of a job that already records `opens_pr=true`, `--no-opens-pr` on a new-PR job update with no recorded PR, and `--opens-pr` with `--pr` exit 2; a reviewed-stage call (`--stage reviewed`) must omit `--opens-pr`."
)
ROUND36_REVIEWED_RECORD_OMITS = (
    "The reviewed record omits `--opens-pr` and `--branch` (it updates the "
    "existing job and keeps its recorded `opens_pr`: true for a new-PR job, "
    "false for a PR-sourced job)."
)
ROUND36_RESUME_REVIEWED_OMITS = (
    "Every reviewed-stage `job` record in this bullet omits `--opens-pr` and "
    "`--branch` (it updates the existing job and keeps its recorded "
    "`opens_pr`: true for a new-PR job, false for a PR-sourced job)."
)
ROUND36_REVIEWED_RECORD_LINE_MARKERS = (
    "`review --head` exit 1 with `moved_head` or `moved_base` writes no receipt",
    "Record `stage: reviewed`, the PR number, the reviewed head, the reviewed base",
    "`check --pr` exit 1 with `moved_base` —",
    "`check --pr` exit 1 with `missing_recorded_base` —",
    "Run `python3 \"{plugin_root}/scripts/auto_mode.py\" review --token <t> --pr <n> --head <reviewed-head>",
    "`review --head` exit 1 with `missing_recorded_base` —",
    "`deny` whose `reasons` include `moved_head` or `moved_base` —",
)


def _round36_command_violations(text: str) -> list[str]:
    problems: list[str] = []
    step5 = _numbered_step(text, 5)
    if ROUND36_STEP5_SAME_JOB_DEFINITION not in step5:
        problems.append("step 5 same-job definition missing")
    if ROUND36_STEP5_OMITS_FLAGS not in step5:
        problems.append("step 5 same-job flag omission missing")
    if text.count(ROUND36_REVIEWED_RECORD_OMITS) != 7:
        problems.append("reviewed-record omission sentence count is not 7")
    for marker in ROUND36_REVIEWED_RECORD_LINE_MARKERS:
        line = _line_containing(text, marker)
        if ROUND36_REVIEWED_RECORD_OMITS not in line:
            problems.append(
                f"reviewed-record omission missing on line: {marker!r}"
            )
    if text.count(ROUND36_RESUME_REVIEWED_OMITS) != 1:
        problems.append("resume reviewed omission sentence missing or repeated")
    resume_line = _line_containing(
        text, "- `reviewed` — continue at step 8 from the publish step"
    )
    if ROUND36_RESUME_REVIEWED_OMITS not in resume_line:
        problems.append("resume reviewed omission missing on reviewed bullet")
    return problems


class TestRound36CommandPins:
    def test_round36_command_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round36_command_violations(text) == []

    def test_deleting_round36_step5_definition_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND36_STEP5_SAME_JOB_DEFINITION, "", 1)
        assert mutated != text
        assert "step 5 same-job definition missing" in (
            _round36_command_violations(mutated)
        )

    def test_deleting_round36_step5_flag_omission_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND36_STEP5_OMITS_FLAGS, "", 1)
        assert mutated != text
        assert "step 5 same-job flag omission missing" in (
            _round36_command_violations(mutated)
        )

    def test_deleting_round36_reviewed_record_omission_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND36_REVIEWED_RECORD_OMITS, "", 1)
        assert mutated != text
        assert "reviewed-record omission sentence count is not 7" in (
            _round36_command_violations(mutated)
        )

    def test_deleting_round36_resume_omission_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND36_RESUME_REVIEWED_OMITS, "", 1)
        assert mutated != text
        assert "resume reviewed omission sentence missing or repeated" in (
            _round36_command_violations(mutated)
        )


ROUND50_STEP7_INTERCEPTION = (
    "Stop orchestrate or comPACT before any workflow backlog boundary write — skip the "
    "before-start and completion backlog writes, which target an item id auto-mode "
    "never defines, and continue the workflow — and stop before its terminal "
    "peer-review invocation; then continue at step 8: step 8 governs peer-review and "
    "the first publish."
)
ROUND50_STEP8_INTERCEPTION = (
    "**Step 8 owns peer-review and the first publish.** Never let orchestrate or "
    "comPACT start peer-review, and never run any workflow backlog boundary write."
)
ROUND50_ROW7_ANSWER = (
    '**"Yes, create PR"** → continue at step 8; do not start peer-review from comPACT.'
)
ROUND50_OLD_ROW7_ANSWER = "invoke peer-review"


def _round50_interception_violations(text: str) -> list[str]:
    problems: list[str] = []
    step7 = _numbered_step(text, 7)
    step8 = _numbered_step(text, 8)
    if ROUND50_STEP7_INTERCEPTION not in step7:
        problems.append("step 7 interception clause missing")
    if text.count(ROUND50_STEP7_INTERCEPTION) != 1:
        problems.append("step 7 interception clause missing or repeated")
    if ROUND50_STEP8_INTERCEPTION not in step8:
        problems.append("step 8 interception clause missing")
    if text.count(ROUND50_STEP8_INTERCEPTION) != 1:
        problems.append("step 8 interception clause missing or repeated")
    peer_review_read = "Read `{plugin_root}/commands/peer-review.md`"
    if (
        ROUND50_STEP8_INTERCEPTION in step8
        and peer_review_read in step8
        and step8.index(ROUND50_STEP8_INTERCEPTION)
        > step8.index(peer_review_read)
    ):
        problems.append(
            "step 8 interception clause does not precede the peer-review read"
        )
    rows = _answer_rows(text)
    row7 = rows.get(7)
    if row7 is None:
        problems.append("row 7 missing from the answer table")
    else:
        if ROUND50_ROW7_ANSWER not in row7["answer"]:
            problems.append("row 7 does not route to step 8 / forbid comPACT peer-review")
        if ROUND50_OLD_ROW7_ANSWER in row7["answer"]:
            problems.append("old row 7 invoke peer-review answer present")
    return problems


class TestRound50CommandPins:
    def test_round50_interception_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round50_interception_violations(text) == []

    def test_deleting_round50_step7_interception_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND50_STEP7_INTERCEPTION, "", 1)
        assert mutated != text
        assert "step 7 interception clause missing" in (
            _round50_interception_violations(mutated)
        )

    def test_deleting_round50_step8_interception_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND50_STEP8_INTERCEPTION, "", 1)
        assert mutated != text
        assert "step 8 interception clause missing" in (
            _round50_interception_violations(mutated)
        )

    def test_reordering_round50_step8_interception_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        moved = text.replace(ROUND50_STEP8_INTERCEPTION + " ", "", 1)
        assert moved != text
        marker = "Read `{plugin_root}/commands/peer-review.md`"
        mutated = moved.replace(marker, marker, 1)
        lines = mutated.splitlines()
        for index, line in enumerate(lines):
            if line.startswith("8. **peer-review, publish, then gate.**") and marker in line:
                lines[index] = line.replace(
                    marker, marker + " " + ROUND50_STEP8_INTERCEPTION, 1
                )
                break
        mutated = "\n".join(lines) + "\n"
        assert "step 8 interception clause does not precede the peer-review read" in (
            _round50_interception_violations(mutated)
        )

    def test_restoring_old_row7_answer_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(
            ROUND50_ROW7_ANSWER,
            '**"Yes, create PR"** → invoke peer-review.',
            1,
        )
        assert mutated != text
        problems = _round50_interception_violations(mutated)
        assert "row 7 does not route to step 8 / forbid comPACT peer-review" in problems
        assert "old row 7 invoke peer-review answer present" in problems


ROUND51_STEP6_HEARTBEAT = 'Run `python3 "{plugin_root}/scripts/auto_mode.py" heartbeat --token <t>` before starting plan-mode, at least every hour and between checkpoints while plan-mode runs (the lease expires 3 hours after its last refresh), and again after plan-mode finishes.'
ROUND51_STEP7_HEARTBEAT = 'Run `python3 "{plugin_root}/scripts/auto_mode.py" heartbeat --token <t>` before starting orchestrate or comPACT, at least every hour and between checkpoints while it runs (the lease expires 3 hours after its last refresh), and again after the workflow stops.'
ROUND51_STEP8_HEARTBEAT = 'Run `python3 "{plugin_root}/scripts/auto_mode.py" heartbeat --token <t>` before starting peer-review, at least every hour and between checkpoints while it runs (the lease expires 3 hours after its last refresh), and again after each peer-review run.'
ROUND51_OLD_STEP7_CLAUSES = (
    "stop orchestrate before its completion/backlog step",
    "whose backlog status write targets an item id auto-mode never defines",
)
ROUND51_OLD_STEP8_CLAUSE = "never run orchestrate's completion/backlog step"


def _round51_prose_violations(text: str) -> list[str]:
    problems: list[str] = []
    step6 = _numbered_step(text, 6)
    step7 = _numbered_step(text, 7)
    step8 = _numbered_step(text, 8)
    for label, sentence, block in (
        ("step 6 heartbeat", ROUND51_STEP6_HEARTBEAT, step6),
        ("step 7 heartbeat", ROUND51_STEP7_HEARTBEAT, step7),
        ("step 8 heartbeat", ROUND51_STEP8_HEARTBEAT, step8),
    ):
        if sentence not in block:
            problems.append(f"{label} sentence missing")
        if text.count(sentence) != 1:
            problems.append(f"{label} sentence missing or repeated")
    if (
        "Never let orchestrate or comPACT start peer-review, and never run any "
        "workflow backlog boundary write."
    ) not in step8:
        problems.append("step 8 all-workflow backlog boundary write ban missing")
    if "before any workflow backlog boundary write" not in step7:
        problems.append("step 7 all-workflow backlog boundary write stop missing")
    if "skip the before-start and completion backlog writes" not in step7:
        problems.append("step 7 before-start and completion backlog skip missing")
    for old in ROUND51_OLD_STEP7_CLAUSES:
        if old in text:
            problems.append("old step 7 completion/backlog wording present")
    if ROUND51_OLD_STEP8_CLAUSE in text:
        problems.append("old step 8 completion/backlog wording present")
    peer_review_read = "Read `{plugin_root}/commands/peer-review.md`"
    if (
        ROUND51_STEP8_HEARTBEAT in step8
        and peer_review_read in step8
        and step8.index(ROUND51_STEP8_HEARTBEAT)
        > step8.index(peer_review_read)
    ):
        problems.append(
            "step 8 heartbeat does not precede the peer-review read"
        )
    return problems


class TestRound51CommandPins:
    def test_round51_heartbeats_and_all_backlog_interception_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round51_prose_violations(text) == []

    def test_deleting_round51_step6_heartbeat_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND51_STEP6_HEARTBEAT, "", 1)
        assert mutated != text
        problems = _round51_prose_violations(mutated)
        assert "step 6 heartbeat sentence missing" in problems
        assert "step 6 heartbeat sentence missing or repeated" in problems

    def test_deleting_round51_step7_heartbeat_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND51_STEP7_HEARTBEAT, "", 1)
        assert mutated != text
        problems = _round51_prose_violations(mutated)
        assert "step 7 heartbeat sentence missing" in problems
        assert "step 7 heartbeat sentence missing or repeated" in problems

    def test_deleting_round51_step8_heartbeat_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND51_STEP8_HEARTBEAT, "", 1)
        assert mutated != text
        problems = _round51_prose_violations(mutated)
        assert "step 8 heartbeat sentence missing" in problems
        assert "step 8 heartbeat sentence missing or repeated" in problems

    def test_reordering_round51_step8_heartbeat_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        moved = text.replace(ROUND51_STEP8_HEARTBEAT + " ", "", 1)
        assert moved != text
        marker = "Read `{plugin_root}/commands/peer-review.md`"
        lines = moved.splitlines()
        for index, line in enumerate(lines):
            if line.startswith("8. **peer-review, publish, then gate.**") and marker in line:
                lines[index] = line.replace(
                    marker, marker + " " + ROUND51_STEP8_HEARTBEAT, 1
                )
                break
        mutated = "\n".join(lines) + "\n"
        assert "step 8 heartbeat does not precede the peer-review read" in (
            _round51_prose_violations(mutated)
        )

    def test_restoring_old_step8_completion_backlog_clause_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(
            "never run any workflow backlog boundary write",
            "never run orchestrate's completion/backlog step",
            1,
        )
        assert mutated != text
        problems = _round51_prose_violations(mutated)
        assert "step 8 all-workflow backlog boundary write ban missing" in problems
        assert "old step 8 completion/backlog wording present" in problems

    def test_deleting_round51_step7_backlog_interception_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(
            "Stop orchestrate or comPACT before any workflow backlog boundary write",
            "Stop orchestrate or comPACT before peer-review",
            1,
        )
        assert mutated != text
        problems = _round51_prose_violations(mutated)
        assert "step 7 all-workflow backlog boundary write stop missing" in problems
        assert "step 7 before-start and completion backlog skip missing" not in problems


ROUND56_GATE_EXIT3_SENTENCE = (
    "`gate` fetches a locally absent live PR head itself before deciding, so an "
    "unfetchable live head still exits 3 `ref_unreadable`."
)
ROUND56_STEP4_HEAD_SENTENCE = (
    "`check --pr` does not fetch a PR head and exits 3 `ref_unreadable` while the "
    "head commit is absent (only `gate` fetches a locally absent live PR head itself)"
)
ROUND56_STEP8_HEAD_SENTENCE = (
    "the gate fetches a locally absent live PR head itself (by SHA, then "
    "`refs/pull/<n>/head`) before deciding, so an unfetchable head is exit 3 "
    "`ref_unreadable` and stops under the exit-3 rule"
)
ROUND56_PARK_NEEDS_TOKEN = "--needs <boundary|owner|access>"
ROUND56_PARK_NEEDS_SENTENCE = (
    "(use `boundary` for a boundary refusal or boundary judgment, `access` for a "
    "fetch, fork or write-access failure, `owner` otherwise)"
)
ROUND56_PROSE_LITERALS = (
    ROUND56_GATE_EXIT3_SENTENCE,
    ROUND56_STEP4_HEAD_SENTENCE,
    ROUND56_STEP8_HEAD_SENTENCE,
    ROUND56_PARK_NEEDS_TOKEN,
    ROUND56_PARK_NEEDS_SENTENCE,
)


def _round56_command_violations(text: str) -> list[str]:
    problems: list[str] = []
    exit3_line = _line_containing(text, "A non-JSON exit 1 is unreadable too")
    if ROUND56_GATE_EXIT3_SENTENCE not in exit3_line:
        problems.append("exit 3 gate fetch sentence missing from exit-3 bullet")
    step4 = _numbered_step(text, 4)
    if ROUND56_STEP4_HEAD_SENTENCE not in step4:
        problems.append("step 4 check --pr head fetch sentence missing")
    deny_line = _line_containing(
        text, "`deny` whose `reasons` include `moved_head` or `moved_base`"
    )
    if ROUND56_STEP8_HEAD_SENTENCE not in deny_line:
        problems.append("step 8 moved-head gate fetch sentence missing")
    park_line = _line_containing(
        text, "a boundary you judge beyond auto-mode — run"
    )
    if ROUND56_PARK_NEEDS_TOKEN not in park_line:
        problems.append("park --needs token missing access")
    if ROUND56_PARK_NEEDS_SENTENCE not in park_line:
        problems.append("park --needs access explanation missing")
    if "never fetches a PR head" in text:
        problems.append("old gate-never-fetches prose present")
    if "--needs <boundary|owner>" in text:
        problems.append("old park --needs boundary|owner token present")
    return problems


class TestRound56CommandPins:
    def test_round56_command_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round56_command_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND56_PROSE_LITERALS)
    def test_deleting_round56_literal_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert _round56_command_violations(mutated)

    def test_restoring_old_never_fetches_and_owner_only_prose_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(
            ROUND56_STEP4_HEAD_SENTENCE,
            "the script never fetches a PR head, and `check --pr` exits 3 "
            "`ref_unreadable` while the head commit is absent",
            1,
        ).replace(
            ROUND56_PARK_NEEDS_TOKEN, "--needs <boundary|owner>", 1
        )
        assert mutated != text
        problems = _round56_command_violations(mutated)
        assert "step 4 check --pr head fetch sentence missing" in problems
        assert "park --needs token missing access" in problems
        assert "old gate-never-fetches prose present" in problems
        assert "old park --needs boundary|owner token present" in problems


ROUND57_OLD_GATE_EXIT3_SENTENCE = (
    "`gate` fetches a locally absent live PR head itself before deciding, so a "
    "`gate` exit 3 `ref_unreadable` means the live head could not be fetched at all."
)
ROUND57_CHANGELOG_CLAIMS = (
    'and any other `workspace` value (for example `workspace = false`) fails closed as `unclassified`',
    "where any changed peer's matching peer edge stays at the old version (a stale edge) fails closed as `unclassified`",
    'and a balanced flow or quoted value followed by trailing content or an unclosed quote (for example `[x] x`, `[x] \'unclosed` or `"x" y`) fails closed as `unclassified`',
    'trailing whitespace or a whitespace-separated `#` comment after a balanced flow or quoted value stays clean, except a package or snapshot metadata field-header flow map, an importer metadata entry flow map, or an importer inline metadata-header flow map with a trailing `#` comment (for example `dependenciesMeta: {bar: [x]} # c`, `resolution: {integrity: X} # c`, an importer entry `foo: {injected: true} # c` or an importer header `dependenciesMeta: {foo: {injected: true}} # c`) fails closed as `unclassified`, and a balanced importer inline flow metadata header with declared dependency entries without a trailing comment (for example `dependenciesMeta: {foo: {injected: true}}` with dependency `foo`) stays clean',
    'where a `[metadata.files]` key with no matching `[[package]]` fails closed as `unclassified`',
)
ROUND57_OLD_CHANGELOG_LITERALS = (
    'whose matching peer edge stays at the old version (a stale edge) fails closed as `unclassified`',
    'poetry `files` hashes (including the Poetry 1.x `[metadata.files]` table keyed by package name), uv.lock',
    'stay clean in those positions, and a balanced importer inline flow metadata header',
    '`gate` fetches a locally absent live PR head itself before deciding, so a `gate` exit 3 `ref_unreadable` means the live head could not be fetched at all.',
    '(trailing whitespace or a space-separated `#` comment after a balanced flow also stays clean)',
    'trailing whitespace or a space-separated `#` comment after a balanced flow or quoted value stays clean, except a package or snapshot metadata field-header flow map, an importer metadata entry flow map, or an importer inline metadata-header flow map with a trailing `#` comment (for example `dependenciesMeta: {bar: [x]} # c`, `resolution: {integrity: X} # c`, an importer entry `foo: {injected: true} # c` or an importer header `dependenciesMeta: {foo: {injected: true}} # c`) fails closed as `unclassified`, and a balanced importer inline flow metadata header with declared dependency entries without a trailing comment (for example `dependenciesMeta: {foo: {injected: true}}` with dependency `foo`) stays clean',
)


def _round57_changelog_violations(text: str) -> list[str]:
    problems = [
        f"R57 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND57_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]
    problems.extend(
        f"old R57 CHANGELOG literal present: {literal}"
        for literal in ROUND57_OLD_CHANGELOG_LITERALS
        if literal in text
    )
    return problems


class TestRound57CommandPins:
    def test_doc57_1_one_way_gate_exit3_wording_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert ROUND56_GATE_EXIT3_SENTENCE in text
        assert ROUND57_OLD_GATE_EXIT3_SENTENCE not in text
        exit3_line = _line_containing(text, "A non-JSON exit 1 is unreadable too")
        assert ROUND56_GATE_EXIT3_SENTENCE in exit3_line
        assert "means the live head could not be fetched at all" not in text

    def test_round57_changelog_claim_literals_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round57_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND57_CHANGELOG_CLAIMS)
    def test_deleting_round57_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round57_changelog_violations(mutated)
        )

    def test_restoring_old_round57_changelog_literal_reds(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        for old_literal in ROUND57_OLD_CHANGELOG_LITERALS:
            mutated = changelog + "\n" + old_literal + "\n"
            assert any(
                old_literal in problem
                for problem in _round57_changelog_violations(mutated)
            )


ROUND58_CHANGELOG_CLAIMS = (
    'and a stale merge-ready `pr:<n>` whose latest gate `allow` was invalidated by a moved head, moved base or policy change is re-admitted as `pr:<n>` for re-gate even when its non-issue origin item was park-answered while eligible, except when that park-answered eligible origin is an answered `create:<hash>` item, which keeps the `origin_answered` skip so the create origin re-selects with its open PR attached instead of a fresh `pr:<n>` job (a stale `gate_denied` row keeps the `origin_answered` skip);',
    'A non-blank, non-comment pnpm lockfile line whose leading whitespace contains a tab fails closed as `unclassified`, matching the workspace and yarn.lock parsers, while space-indented lines, tabs inside scalar content and comment lines stay clean.',
    'and quoted-key separator-plus-trailing-content forms (for example `\'a\': {b: 1} x`, `\'a\': [x] y`, `\'a\': {b: 1} {c: 2}`, `\'a\': "x" y`, `\'a\', y` or `"a": [x] x`) fail closed as `unclassified` while quoted-key separator forms such as `\'a\': [x]` or `"a": {b: 1}` and the benign tab gap after the comma (`\'a\': [x],` followed by a tab then `\'b\': 2`) stay clean; trailing whitespace or a whitespace-separated `#` comment after a balanced flow or quoted value stays clean',
    'An empty or whitespace-only `--token` is a usage error (exit 2, detail `--token must be non-empty`) on every token-taking subcommand (`check`, `review`, `gate`, `job`, `park`, `job-end`, `heartbeat`, `end`) before policy loading, lease and state checks, while a wrong or expired non-empty token stays exit 1 `lease_lost`',
    'while `job` fetches open PRs before taking the state lock only when a cap check needs them (a create with `--opens-pr` or `--pr`, or an update changing the recorded `pr` or turning `opens_pr` on; an unchanged update skips the fetch)',
)
ROUND58_OLD_CHANGELOG_LITERALS = (
    'while `job` fetches open PRs before taking the state lock when `--opens-pr` or `--pr` is supplied',
    'and a quoted key followed by a separator and a balanced flow or quoted value with trailing content (for example `\'a\': {b: 1} x`, `\'a\': [x] y`, `\'a\': {b: 1} {c: 2}`, `\'a\': "x" y` or `"a": [x] x`) fails closed as `unclassified` while quoted-key separator forms such as `\'a\': [x]` or `"a": {b: 1}` stay clean',
    'An empty or whitespace-only `--token` is a usage error (exit 2, detail `--token must be non-empty`) on every token-taking subcommand (`check`, `review`, `gate`, `job`, `park`, `job-end`, `heartbeat`, `end`) before policy loading, lease and state checks, while a wrong or expired non-empty token stays exit 1 `lease_lost`.',
    'and a stale merge-ready `pr:<n>` whose latest gate `allow` was invalidated by a moved head, moved base or policy change is re-admitted as `pr:<n>` for re-gate even when its non-issue origin item was park-answered while eligible (a stale `gate_denied` row keeps the `origin_answered` skip).',
    'and quoted-key separator-plus-trailing-content forms (for example `\'a\': {b: 1} x`, `\'a\': [x] y`, `\'a\': {b: 1} {c: 2}`, `\'a\': "x" y`, `\'a\', y` or `"a": [x] x`) fail closed as `unclassified` while quoted-key separator forms such as `\'a\': [x]` or `"a": {b: 1}` and the benign tab gap after the comma (`\'a\': [x],` followed by a tab then `\'b\': 2`) stay clean; trailing whitespace or a space-separated `#` comment after a balanced flow or quoted value stays clean',
)


def _round58_changelog_violations(text: str) -> list[str]:
    problems = [
        f"R58 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND58_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]
    problems.extend(
        f"old R58 CHANGELOG literal present: {literal}"
        for literal in ROUND58_OLD_CHANGELOG_LITERALS
        if literal in text
    )
    return problems


class TestRound58CommandPins:
    def test_round58_changelog_claim_literals_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round58_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND58_CHANGELOG_CLAIMS)
    def test_deleting_round58_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round58_changelog_violations(mutated)
        )

    def test_restoring_old_round58_changelog_literal_reds(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        for old_literal in ROUND58_OLD_CHANGELOG_LITERALS:
            mutated = changelog + "\n" + old_literal + "\n"
            assert any(
                old_literal in problem
                for problem in _round58_changelog_violations(mutated)
            )



ROUND59_CHANGELOG_CLAIMS = (
    'the ledger reader takes a shared `flock(LOCK_SH)` on `lock` (re-checking and retrying when a first writer creates it) and fails closed as exit 3 `state_unwritable` when opening or locking `lock` raises a non-ENOENT error instead of reading unlocked',
    'the depth-0 gap after a balanced token accepts only `:`/`,` separators that continue a valid key or value sequence or a whitespace-separated `#` comment, so dangling separators (`\'a\': [x]:`, `\'a\': {b: 1}:`, `a: [x]:`, `\'a\': [x]::`), colon-branch trailing content (`\'a\': {b: 1}: x`, `\'a\': [x]: [y]`, `\'a\': "x": "y"`), comma-branch `#` or `:` next tokens (`\'a\': [x], # c`, `\'a\': [x],: [y]`), and quoted-key separator-plus-trailing-content forms (for example `\'a\': {b: 1} x`, `\'a\': [x] y`, `\'a\': {b: 1} {c: 2}`, `\'a\': "x" y`, `\'a\', y` or `"a": [x] x`) fail closed as `unclassified` while quoted-key separator forms such as `\'a\': [x]` or `"a": {b: 1}` and the benign tab gap after the comma (`\'a\': [x],` followed by a tab then `\'b\': 2`) stay clean; trailing whitespace or a whitespace-separated `#` comment after a balanced flow or quoted value stays clean',
    'npm `lockfileVersion: 2` locks must carry both `packages` and `dependencies`, `lockfileVersion: 1` locks must carry `dependencies` and no `packages`, and `lockfileVersion: 3` locks must carry `packages` and no truthy top-level `dependencies`, so an empty v1 or v3 lock such as `{"lockfileVersion": 1}` or `{"lockfileVersion": 3}` (or a v1 lock with `packages`, or a v3 lock with `dependencies`) fails closed as `unclassified` while `{"lockfileVersion": 1, "dependencies": {}}` and `{"lockfileVersion": 3, "packages": {}}` stay clean',
    'option-like dependency entries (strings starting with `-`) in pyproject dependency lists are not accepted as requirements, so entries such as `--hash=bbb`, `-x` or `--flag` fail closed as `unclassified`',
    'a call with a rejected token (`end`, `heartbeat`, `park`, `job-end`) validates the lease read-only before taking the state lock, so it creates no state',
    'on create, `--opens-pr` with a `pr:` item (such as `--item pr:5`) exits 2 `usage` with detail `--opens-pr cannot be used with a pr: item; a PR-attached job opens no new PR` before policy loading or state changes',
)
ROUND59_OLD_CHANGELOG_LITERALS = (
    '(trailing whitespace or a space-separated `#` comment after a balanced flow also stays clean)',
    'and a quoted key followed by a separator and a balanced flow or quoted value with trailing content (for example `\'a\': {b: 1} x`, `\'a\': [x] y`, `\'a\': {b: 1} {c: 2}`, `\'a\': "x" y` or `"a": [x] x`) fails closed as `unclassified` while quoted-key separator forms such as `\'a\': [x]` or `"a": {b: 1}` stay clean',
    'An empty or whitespace-only `--token` is a usage error (exit 2, detail `--token must be non-empty`) on every token-taking subcommand (`check`, `review`, `gate`, `job`, `park`, `job-end`, `heartbeat`, `end`) before policy loading, lease and state checks, while a wrong or expired non-empty token stays exit 1 `lease_lost`.',
    'the depth-0 gap after a balanced token accepts only `:`/`,` separators that continue a valid key or value sequence or a space-separated `#` comment, so dangling separators (`\'a\': [x]:`, `\'a\': {b: 1}:`, `a: [x]:`, `\'a\': [x]::`), colon-branch trailing content (`\'a\': {b: 1}: x`, `\'a\': [x]: [y]`, `\'a\': "x": "y"`), comma-branch `#` or `:` next tokens (`\'a\': [x], # c`, `\'a\': [x],: [y]`), and quoted-key separator-plus-trailing-content forms (for example `\'a\': {b: 1} x`, `\'a\': [x] y`, `\'a\': {b: 1} {c: 2}`, `\'a\': "x" y`, `\'a\', y` or `"a": [x] x`) fail closed as `unclassified` while quoted-key separator forms such as `\'a\': [x]` or `"a": {b: 1}` and the benign tab gap after the comma (`\'a\': [x],` followed by a tab then `\'b\': 2`) stay clean; trailing whitespace or a space-separated `#` comment after a balanced flow or quoted value stays clean',
)


def _round59_changelog_violations(text: str) -> list[str]:
    problems = [
        f"R59 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND59_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]
    problems.extend(
        f"old R59 CHANGELOG literal present: {literal}"
        for literal in ROUND59_OLD_CHANGELOG_LITERALS
        if literal in text
    )
    return problems


class TestRound59ChangelogPins:
    def test_round59_changelog_claim_literals_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round59_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND59_CHANGELOG_CLAIMS)
    def test_deleting_round59_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round59_changelog_violations(mutated)
        )

    def test_restoring_old_round59_changelog_literal_reds(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        for old_literal in ROUND59_OLD_CHANGELOG_LITERALS:
            mutated = changelog + "\n" + old_literal + "\n"
            assert any(
                "old R59 CHANGELOG literal present" in problem
                for problem in _round59_changelog_violations(mutated)
            ), old_literal


ROUND59_LEASE_BOUND_LITERAL = '`heartbeat --token <t>` renews the lease for 3 hours from now; the lease expires 3 hours after its last refresh, and a token-holding call after expiry exits 1 `lease_lost` and stops the run. Run `heartbeat --token <t>` at least every hour and between checkpoints while any workflow step runs, not only before and after it.'
ROUND59_LEASE_CADENCE_LITERALS = (
    "at least every hour and between checkpoints while any workflow step runs, not only before and after it.",
    "at least every hour and between checkpoints while plan-mode runs (the lease expires 3 hours after its last refresh)",
    "at least every hour and between checkpoints while it runs (the lease expires 3 hours after its last refresh), and again after the workflow stops.",
    "at least every hour and between checkpoints while it runs (the lease expires 3 hours after its last refresh), and again after each peer-review run.",
)
ROUND59_ANCESTRY_FAST_FORWARD_CHECK = (
    'check `git merge-base --is-ancestor HEAD "$live_head"`: when it succeeds '
    "(the worktree HEAD is behind the live head; a fast-forward)"
)
ROUND59_ANCESTRY_FAST_FORWARD_RUN = (
    'run `git merge-base --is-ancestor HEAD "$live_head"`: when it succeeds '
    "(the worktree HEAD is behind the live head; a fast-forward)"
)
ROUND59_DIVERGED_LITERAL = (
    "when it fails (the histories diverged), do not reset --hard or discard "
    "local commits \u2014 park the item with `--needs owner`, or rebase/cherry-pick "
    "the local commits onto the fetched live head"
)
ROUND59_OLD_PROSE_LITERALS = (
    "so the 3-hour lease stays refreshed while",
    "before and after each peer-review run, so the",
    "while a long workflow step runs.",
    "When that check fails (non-zero: the worktree lacks the live PR head, or the histories diverged), do not push; fetch the live PR head as in step 4 (`git fetch origin refs/pull/<n>/head` or the PR's head ref); for a new-PR item",
)


def _round59_command_prose_violations(text: str) -> list[str]:
    problems: list[str] = []
    if text.count(ROUND59_LEASE_BOUND_LITERAL) != 1:
        problems.append("rounded lease bound sentence missing or repeated")
    for literal in ROUND59_LEASE_CADENCE_LITERALS:
        if text.count(literal) != 1:
            problems.append(
                f"heartbeat cadence literal missing or repeated: {literal!r}"
            )
    if text.count(ROUND59_ANCESTRY_FAST_FORWARD_CHECK) != 5:
        problems.append("fast-forward check gate count is not 5")
    if text.count(ROUND59_ANCESTRY_FAST_FORWARD_RUN) != 1:
        problems.append("fast-forward run gate count is not 1")
    if text.count(ROUND59_DIVERGED_LITERAL) != 6:
        problems.append("diverged-histories no-reset clause count is not 6")
    if "do not reset --hard or discard local commits" not in text:
        problems.append("diverged-histories no-reset wording missing")
    if "rebase/cherry-pick the local commits onto the fetched live head" not in text:
        problems.append("diverged-histories rebase/cherry-pick wording missing")
    for old in ROUND59_OLD_PROSE_LITERALS:
        if old in text:
            problems.append(f"old R59 prose literal present: {old!r}")
    return problems


class TestRound59CommandPins:
    def test_round59_lease_bound_and_diverged_histories_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round59_command_prose_violations(text) == []

    def test_deleting_round59_lease_bound_sentence_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND59_LEASE_BOUND_LITERAL, "", 1)
        assert mutated != text
        assert "rounded lease bound sentence missing or repeated" in (
            _round59_command_prose_violations(mutated)
        )

    @pytest.mark.parametrize("literal", ROUND59_LEASE_CADENCE_LITERALS)
    def test_deleting_round59_heartbeat_cadence_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            "heartbeat cadence literal missing or repeated" in problem
            for problem in _round59_command_prose_violations(mutated)
        )

    def test_deleting_round59_fast_forward_gate_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND59_ANCESTRY_FAST_FORWARD_CHECK, "", 1)
        assert mutated != text
        assert "fast-forward check gate count is not 5" in (
            _round59_command_prose_violations(mutated)
        )
        mutated = text.replace(ROUND59_ANCESTRY_FAST_FORWARD_RUN, "", 1)
        assert mutated != text
        assert "fast-forward run gate count is not 1" in (
            _round59_command_prose_violations(mutated)
        )

    def test_restoring_old_round59_diverged_or_lease_wording_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(
            "do not reset --hard or discard local commits",
            "reset --hard",
            1,
        )
        assert mutated != text
        problems = _round59_command_prose_violations(mutated)
        assert "diverged-histories no-reset clause count is not 6" in problems
        stripped = text.replace(
            "do not reset --hard or discard local commits", "reset --hard"
        )
        stripped_problems = _round59_command_prose_violations(stripped)
        assert "diverged-histories no-reset wording missing" in stripped_problems
        for old in ROUND59_OLD_PROSE_LITERALS:
            mutated = text + "\n" + old + "\n"
            assert any(
                "old R59 prose literal present" in problem
                for problem in _round59_command_prose_violations(mutated)
            ), old


ROUND60_SAFE_CHARSET_LITERAL = "Name plan and review files using only `[A-Za-z0-9._/-]` characters (replace any other character with `-`), and pass their paths single-quoted in the equals form (`--plan-path='<path>'`, `--review-doc='<path>'`)."

ROUND60_OLD_DOUBLE_QUOTED_PATH_LITERALS = (
    '--review-doc "<path>"',
    '--stage planned --plan-path "<path>"',
)

def _round60_command_violations(text: str) -> list[str]:
    problems: list[str] = []
    if text.count(ROUND60_SAFE_CHARSET_LITERAL) != 1:
        problems.append("round60 safe-charset sentence missing or repeated")
    if text.count("--review-doc='<path>'") != 12:
        problems.append("round60 --review-doc equals-form count is not 12")
    if text.count("--plan-path='<path>'") != 5:
        problems.append("round60 --plan-path equals-form count is not 5")
    if text.count("--stage planned --plan-path='<path>'") != 3:
        problems.append("round60 --stage planned plan-path count is not 3")
    for old in ("--review-doc '<path>'", "--plan-path '<path>'"):
        if old in text:
            problems.append(
                f"round60 separated path-option placeholder present: {old!r}"
            )
    if text.count("--worktree='<abs path>'") != 3:
        problems.append("round60 --worktree quoted placeholder count is not 2")
    for old in ROUND60_OLD_DOUBLE_QUOTED_PATH_LITERALS:
        if old in text:
            problems.append(
                f"old double-quoted path placeholder present: {old!r}"
            )
    return problems


class TestRound60CommandPins:
    def test_round60_safe_charset_and_path_literals_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round60_command_violations(text) == []

    def test_deleting_round60_safe_charset_sentence_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND60_SAFE_CHARSET_LITERAL, "", 1)
        assert mutated != text
        assert "round60 safe-charset sentence missing or repeated" in (
            _round60_command_violations(mutated)
        )

    @pytest.mark.parametrize("old", ROUND60_OLD_DOUBLE_QUOTED_PATH_LITERALS)
    def test_restoring_double_quoted_path_placeholder_reds(self, old):
        text = COMMAND.read_text(encoding="utf-8")
        if old.startswith("--review-doc"):
            mutated = text.replace("--review-doc='<path>'", old, 1)
        else:
            mutated = text.replace(
                "--stage planned --plan-path='<path>'", old, 1
            )
        assert mutated != text
        problems = _round60_command_violations(mutated)
        assert any(
            "old double-quoted path placeholder present" in p
            for p in problems
        )


ROUND60_CHANGELOG_CLAIMS = (
    "round 60 A makes the quote handling for identity-bearing pnpm metadata values quote-aware: only a matching outer quote pair is removed and inner content is not trimmed, while unmatched quote characters are preserved rather than stripped, so a block or scalar `patchedDependencies` path (lockfile or workspace), a simple-map `settings` value, a yarn `integrity` value or `lockfileVersion` that differs by an inner trailing space or an unmatched quote character parses as a distinct value and flags `major_updates` (or fails closed as `unclassified`) instead of staying clean (matched-quote equivalents such as `'x'` vs `x` stay clean; a leading unmatched `lockfileVersion` quote fails closed as `unclassified` while a trailing unmatched quote flags `major_updates`);",
    'round 60 A and round 61 A fail closed as `unclassified` on a `#` at nesting depth greater than zero inside a scanned pnpm flow collection when preceded by any whitespace (`isspace()`, including a space, a tab or a newline), a `{`, `[` or `,` delimiter, or a flow closer `]` or `}` immediately before `#` (for example `dependenciesMeta: {bar: [x] # c}`, `dependenciesMeta: {bar: [x]# c}`, `dependenciesMeta: {bar: {injected: {a: 1} # c}}`, an importer entry `foo: {injected: {a: 1} # c}` or an importer header `dependenciesMeta: {foo: {injected: {a: 1} # c}}`), while embedded-hash plain scalars such as `{a: 1# c}` and `{a:#c}`, quoted `#` and URL fragments stay clean and outer-brace comment behavior and the block-child `injected: {a: 1} # c` clean control stay as documented; round 62 A accepts trailing whitespace, including a tab, before a `#` comment after a balanced flow or quoted value while `#` with no preceding whitespace stays bad, and nested depth>0 tab-preceded `#` rejection and outer-comment exceptions stay unchanged)',
    'a `Pipfile` `[[source]]` table is recorded and compared when an empty `[packages]` or `[dev-packages]` section is present, so a source URL or `verify_ssl` change still flags `major_updates`, while a `[[source]]`-only `Pipfile` with neither section fails closed as `unclassified`',
    'the create-side check runs only when no open job exists for that `pr:` item, so an existing `pr:`-keyed job update with `--opens-pr` is checked on the update path after the read-only policy and lease checks with the update-path detail `--opens-pr cannot be used when updating a PR-attached job; a PR-attached job opens no new PR` (round 60 A)',
)
ROUND60_OLD_CHANGELOG_LITERALS = (
    'a `Pipfile` `[[source]]` table is recorded and compared even when there are no dependency entries, so a source URL or `verify_ssl` change still flags `major_updates`',
    'before policy loading or state changes.',
    'round 60 A and round 61 A fail closed as `unclassified` on a `#` at nesting depth greater than zero inside a scanned pnpm flow collection when preceded by any whitespace (space or tab), a `{`, `[` or `,` delimiter, or a flow closer `]` or `}` immediately before `#` (for example `dependenciesMeta: {bar: [x] # c}`, `dependenciesMeta: {bar: [x]# c}`, `dependenciesMeta: {bar: {injected: {a: 1} # c}}`, an importer entry `foo: {injected: {a: 1} # c}` or an importer header `dependenciesMeta: {foo: {injected: {a: 1} # c}}`), while embedded-hash plain scalars such as `{a: 1# c}` and `{a:#c}`, quoted `#` and URL fragments stay clean and outer-brace comment behavior and the block-child `injected: {a: 1} # c` clean control stay as documented)',
)


def _round60_changelog_violations(text: str) -> list[str]:
    problems = [
        f"R60 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND60_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]
    problems.extend(
        f"old R60 CHANGELOG literal present: {literal}"
        for literal in ROUND60_OLD_CHANGELOG_LITERALS
        if literal in text
    )
    return problems


class TestRound60ChangelogPins:
    def test_round60_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round60_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND60_CHANGELOG_CLAIMS)
    def test_deleting_round60_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round60_changelog_violations(mutated)
        )

    def test_restoring_old_round60_changelog_literal_reds(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        for old in ROUND60_OLD_CHANGELOG_LITERALS:
            mutated = changelog + "\n" + old + "\n"
            assert any(
                old in problem
                for problem in _round60_changelog_violations(mutated)
            ), old

ROUND61_COMMAND_CLAIMS = (
    "Then create the branch from that local tip instead of from the main checkout's current HEAD: pass `main_health.tip` as the start point to `git worktree add -b auto-mode/<motion>-<item-slug> '<main-checkout>/.worktrees/auto-mode/<motion>-<item-slug>' <default-tip>` (the worktree-setup Step 3 command with the start-point argument added), so unrelated commits in the main checkout never enter the fresh job branch or the gated PR diff.",
    'If the push fails, park the item with `--needs access` (see the park branch below) and end the job.',
    'if that push fails, park the item with `--needs access` (see the park branch below) and end the job;',
)
ROUND61_OLD_COMMAND_LITERALS = (
    'following the `worktree-setup` skill (`{plugin_root}/skills/worktree-setup/SKILL.md`), which resolves the main checkout from the common git dir: `git worktree add`, the `.venv` symlink, and the ignore entry.',
    'does the publish apply: for a new-PR item, push the job branch from the job worktree (the job-branch push command above) and create the PR if peer-review has not (peer-review Step 2); for a PR-sourced item,',
)


def _round61_command_violations(text: str) -> list[str]:
    problems = [
        f"R61 COMMAND claim missing or repeated: {literal}"
        for literal in ROUND61_COMMAND_CLAIMS
        if text.count(literal) != 1
    ]
    problems.extend(
        f"old R61 COMMAND literal present: {literal}"
        for literal in ROUND61_OLD_COMMAND_LITERALS
        if literal in text
    )
    step4 = _numbered_step(text, 4)
    if ROUND61_COMMAND_CLAIMS[0] not in step4:
        problems.append("R61 step 4 branch anchoring claim missing")
    step8 = _numbered_step(text, 8)
    for literal in ROUND61_COMMAND_CLAIMS[1:]:
        if literal not in step8:
            problems.append(f"R61 step 8 push-failure claim missing: {literal}")
    return problems


class TestRound61CommandPins:
    def test_round61_branch_anchoring_and_push_failure_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round61_command_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND61_COMMAND_CLAIMS)
    def test_deleting_round61_command_claim_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            literal in problem
            for problem in _round61_command_violations(mutated)
        )

    def test_restoring_old_round61_command_literal_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        for old in ROUND61_OLD_COMMAND_LITERALS:
            mutated = text + "\n" + old + "\n"
            assert any(
                old in problem
                for problem in _round61_command_violations(mutated)
            ), old


ROUND61_CHANGELOG_CLAIMS = (
    'round 60 A and round 61 A fail closed as `unclassified` on a `#` at nesting depth greater than zero inside a scanned pnpm flow collection when preceded by any whitespace (`isspace()`, including a space, a tab or a newline), a `{`, `[` or `,` delimiter, or a flow closer `]` or `}` immediately before `#` (for example `dependenciesMeta: {bar: [x] # c}`, `dependenciesMeta: {bar: [x]# c}`, `dependenciesMeta: {bar: {injected: {a: 1} # c}}`, an importer entry `foo: {injected: {a: 1} # c}` or an importer header `dependenciesMeta: {foo: {injected: {a: 1} # c}}`), while embedded-hash plain scalars such as `{a: 1# c}` and `{a:#c}`, quoted `#` and URL fragments stay clean and outer-brace comment behavior and the block-child `injected: {a: 1} # c` clean control stay as documented; round 62 A accepts trailing whitespace, including a tab, before a `#` comment after a balanced flow or quoted value while `#` with no preceding whitespace stays bad, and nested depth>0 tab-preceded `#` rejection and outer-comment exceptions stay unchanged)',
    'round 61 A resolves the early existing-job lookup without `gh repo view` via the `--state-dir` override or origin-URL-derived identity and treats an underivable state root (no `--state-dir` and no parseable, valid origin remote) as no existing job, so the `pr:` + `--opens-pr` argument error exits 2 `usage` with the create detail without a `gh repo view` call, while a corrupt ledger or unreadable lock from that early lookup falls through to the normal policy/lease path so pre-round-59 precedence applies (bogus policy exits 3 `policy_unreadable`; wrong token exits 1 `lease_lost`; valid token exits 3 `ledger_corrupt` or `state_unwritable`); the early `pr:` prefix test uses the raw `startswith("pr:")` form like `_reject_opens_pr_update`; round 62 A resolves the state root from a parseable, valid origin remote URL identity first (lowercased host/owner/repo, validation shared with `_remote_state_root_for` via `_origin_state_identity`) and falls back to `gh repo view` only when the origin remote is absent, unparseable or invalid, so the early `pr:` + `--opens-pr` existing-job lookup reads the same state root as the rest of the command whenever a gh-free root exists; the lock-time create branch (`existing is None` under the lock) also rejects `--opens-pr` with a raw `startswith("pr:")` item using the create detail so root divergence can never create a `pr:` job with `opens_pr: true`; when no gh-free root exists (no `--state-dir` and no parseable, valid origin remote) the early check still treats the job as creating and raises the create-side usage error without calling `gh repo view` (a `gh repo view`-derived root holding an existing job is not consulted for this pure argument error).',
)
ROUND61_OLD_CHANGELOG_LITERALS = (
    'round 60 A also fails closed as `unclassified` on a `#` at nesting depth greater than zero inside a scanned pnpm flow collection when preceded by a space or a `{`, `[` or `,` delimiter (for example `dependenciesMeta: {bar: [x] # c}`, `dependenciesMeta: {bar: {injected: {a: 1} # c}}`, an importer entry `foo: {injected: {a: 1} # c}` or an importer header `dependenciesMeta: {foo: {injected: {a: 1} # c}}`), while outer-brace comment behavior and the block-child `injected: {a: 1} # c` clean control stay as documented)',
    'the create-side check runs only when no open job exists for that `pr:` item, so an existing `pr:`-keyed job update with `--opens-pr` is checked on the update path after the read-only policy and lease checks with the update-path detail `--opens-pr cannot be used when updating a PR-attached job; a PR-attached job opens no new PR` (round 60 A).',
    'round 60 A and round 61 A fail closed as `unclassified` on a `#` at nesting depth greater than zero inside a scanned pnpm flow collection when preceded by any whitespace (space or tab), a `{`, `[` or `,` delimiter, or a flow closer `]` or `}` immediately before `#` (for example `dependenciesMeta: {bar: [x] # c}`, `dependenciesMeta: {bar: [x]# c}`, `dependenciesMeta: {bar: {injected: {a: 1} # c}}`, an importer entry `foo: {injected: {a: 1} # c}` or an importer header `dependenciesMeta: {foo: {injected: {a: 1} # c}}`), while embedded-hash plain scalars such as `{a: 1# c}` and `{a:#c}`, quoted `#` and URL fragments stay clean and outer-brace comment behavior and the block-child `injected: {a: 1} # c` clean control stay as documented)',
    'round 61 A resolves the early existing-job lookup without `gh repo view` via the `--state-dir` override or origin-URL-derived identity and treats an underivable state root (no `--state-dir` and no parseable origin remote) as no existing job, so the `pr:` + `--opens-pr` argument error exits 2 `usage` with the create detail without a `gh repo view` call, while a corrupt ledger or unreadable lock from that early lookup falls through to the normal policy/lease path so pre-round-59 precedence applies (bogus policy exits 3 `policy_unreadable`; wrong token exits 1 `lease_lost`; valid token exits 3 `ledger_corrupt` or `state_unwritable`); the early `pr:` prefix test uses the raw `startswith("pr:")` form like `_reject_opens_pr_update`.',
    'round 61 A resolves the early existing-job lookup without `gh repo view` via the `--state-dir` override or origin-URL-derived identity and treats an underivable state root (no `--state-dir` and no parseable origin remote) as no existing job, so the `pr:` + `--opens-pr` argument error exits 2 `usage` with the create detail without a `gh repo view` call, while a corrupt ledger or unreadable lock from that early lookup falls through to the normal policy/lease path so pre-round-59 precedence applies (bogus policy exits 3 `policy_unreadable`; wrong token exits 1 `lease_lost`; valid token exits 3 `ledger_corrupt` or `state_unwritable`); the early `pr:` prefix test uses the raw `startswith("pr:")` form like `_reject_opens_pr_update`; round 62 A resolves the state root from a parseable, valid origin remote URL identity first (lowercased host/owner/repo, validation shared with `_remote_state_root_for` via `_origin_state_identity`) and falls back to `gh repo view` only when the origin remote is absent, unparseable or invalid, so the early `pr:` + `--opens-pr` existing-job lookup reads the same state root as the rest of the command whenever a gh-free root exists; the lock-time create branch (`existing is None` under the lock) also rejects `--opens-pr` with a raw `startswith("pr:")` item using the create detail so root divergence can never create a `pr:` job with `opens_pr: true`; when no gh-free root exists (no `--state-dir` and no parseable origin remote) the early check still treats the job as creating and raises the create-side usage error without calling `gh repo view` (a `gh repo view`-derived root holding an existing job is not consulted for this pure argument error).',
)


def _round61_changelog_violations(text: str) -> list[str]:
    problems = [
        f"R61 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND61_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]
    problems.extend(
        f"old R61 CHANGELOG literal present: {literal}"
        for literal in ROUND61_OLD_CHANGELOG_LITERALS
        if literal in text
    )
    return problems


class TestRound61ChangelogPins:
    def test_round61_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round61_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND61_CHANGELOG_CLAIMS)
    def test_deleting_round61_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round61_changelog_violations(mutated)
        )

    def test_restoring_old_round61_changelog_literal_reds(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        for old in ROUND61_OLD_CHANGELOG_LITERALS:
            mutated = changelog + "\n" + old + "\n"
            assert any(
                old in problem
                for problem in _round61_changelog_violations(mutated)
            ), old


ROUND62_CHANGELOG_CLAIMS = (
    'a non-default-base owned open PR excludes every item type (`pr:`, `issue:`, `main-red:`, `climb:`, `create:` and `security:alert:`) with skip reason `non_default_base` recorded in `skipped`, and an in-flight job whose recorded PR is non-default base is skipped as `non_default_base` instead of resumed (round 62 A).',
    'round 61 A validates double-quoted yarn `integrity`/checksum values with `_pnpm_double_quoted_escapes_ok` so an invalid double-quote escape fails closed as `unclassified` rather than collapsing to the plain value and classifying clean (valid escaped-quote equivalence stays clean; distinct values flag `major_updates`);',
    'round 62 A fails closed as `unclassified` on malformed quoted yarn `integrity`/checksum values (a value starting with a quote that is unclosed or has trailing content after the closing quote) and on unknown child-indent lines inside a yarn package block (any line other than the recognized fields, including Berry `languageName`, `linkType` and `conditions`), while real classic and Berry fixtures stay clean;',
    'round 62 A accepts trailing whitespace, including a tab, before a `#` comment after a balanced flow or quoted value while `#` with no preceding whitespace stays bad, and nested depth>0 tab-preceded `#` rejection and outer-comment exceptions stay unchanged)',
    'round 62 A resolves the state root from a parseable, valid origin remote URL identity first (lowercased host/owner/repo, validation shared with `_remote_state_root_for` via `_origin_state_identity`) and falls back to `gh repo view` only when the origin remote is absent, unparseable or invalid, so the early `pr:` + `--opens-pr` existing-job lookup reads the same state root as the rest of the command whenever a gh-free root exists; the lock-time create branch (`existing is None` under the lock) also rejects `--opens-pr` with a raw `startswith("pr:")` item using the create detail so root divergence can never create a `pr:` job with `opens_pr: true`; when no gh-free root exists (no `--state-dir` and no parseable, valid origin remote) the early check still treats the job as creating and raises the create-side usage error without calling `gh repo view` (a `gh repo view`-derived root holding an existing job is not consulted for this pure argument error).',
)
ROUND62_OLD_CHANGELOG_LITERALS = (
    'round 60 A and round 61 A fail closed as `unclassified` on a `#` at nesting depth greater than zero inside a scanned pnpm flow collection when preceded by any whitespace (space or tab), a `{`, `[` or `,` delimiter, or a flow closer `]` or `}` immediately before `#` (for example `dependenciesMeta: {bar: [x] # c}`, `dependenciesMeta: {bar: [x]# c}`, `dependenciesMeta: {bar: {injected: {a: 1} # c}}`, an importer entry `foo: {injected: {a: 1} # c}` or an importer header `dependenciesMeta: {foo: {injected: {a: 1} # c}}`), while embedded-hash plain scalars such as `{a: 1# c}` and `{a:#c}`, quoted `#` and URL fragments stay clean and outer-brace comment behavior and the block-child `injected: {a: 1} # c` clean control stay as documented)',
    'round 61 A resolves the early existing-job lookup without `gh repo view` via the `--state-dir` override or origin-URL-derived identity and treats an underivable state root (no `--state-dir` and no parseable origin remote) as no existing job, so the `pr:` + `--opens-pr` argument error exits 2 `usage` with the create detail without a `gh repo view` call, while a corrupt ledger or unreadable lock from that early lookup falls through to the normal policy/lease path so pre-round-59 precedence applies (bogus policy exits 3 `policy_unreadable`; wrong token exits 1 `lease_lost`; valid token exits 3 `ledger_corrupt` or `state_unwritable`); the early `pr:` prefix test uses the raw `startswith("pr:")` form like `_reject_opens_pr_update`.',
    'trailing whitespace or a space-separated `#` comment after a balanced flow or quoted value stays clean, except a package or snapshot metadata field-header flow map, an importer metadata entry flow map, or an importer inline metadata-header flow map with a trailing `#` comment (for example `dependenciesMeta: {bar: [x]} # c`, `resolution: {integrity: X} # c`, an importer entry `foo: {injected: true} # c` or an importer header `dependenciesMeta: {foo: {injected: true}} # c`) fails closed as `unclassified`, and a balanced importer inline flow metadata header with declared dependency entries without a trailing comment (for example `dependenciesMeta: {foo: {injected: true}}` with dependency `foo`) stays clean',
    'and a stale merge-ready `pr:<n>` whose latest gate `allow` was invalidated by a moved head, moved base or policy change is re-admitted as `pr:<n>` for re-gate even when its non-issue origin item was park-answered while eligible (a stale `gate_denied` row keeps the `origin_answered` skip).',
    'and quoted-key separator-plus-trailing-content forms (for example `\'a\': {b: 1} x`, `\'a\': [x] y`, `\'a\': {b: 1} {c: 2}`, `\'a\': "x" y`, `\'a\', y` or `"a": [x] x`) fail closed as `unclassified` while quoted-key separator forms such as `\'a\': [x]` or `"a": {b: 1}` and the benign tab gap after the comma (`\'a\': [x],` followed by a tab then `\'b\': 2`) stay clean; trailing whitespace or a space-separated `#` comment after a balanced flow or quoted value stays clean',
    'the depth-0 gap after a balanced token accepts only `:`/`,` separators that continue a valid key or value sequence or a space-separated `#` comment, so dangling separators (`\'a\': [x]:`, `\'a\': {b: 1}:`, `a: [x]:`, `\'a\': [x]::`), colon-branch trailing content (`\'a\': {b: 1}: x`, `\'a\': [x]: [y]`, `\'a\': "x": "y"`), comma-branch `#` or `:` next tokens (`\'a\': [x], # c`, `\'a\': [x],: [y]`), and quoted-key separator-plus-trailing-content forms (for example `\'a\': {b: 1} x`, `\'a\': [x] y`, `\'a\': {b: 1} {c: 2}`, `\'a\': "x" y`, `\'a\', y` or `"a": [x] x`) fail closed as `unclassified` while quoted-key separator forms such as `\'a\': [x]` or `"a": {b: 1}` and the benign tab gap after the comma (`\'a\': [x],` followed by a tab then `\'b\': 2`) stay clean; trailing whitespace or a space-separated `#` comment after a balanced flow or quoted value stays clean',
    'round 62 A resolves the state root from a parseable, valid origin remote URL identity first (lowercased host/owner/repo, validation shared with `_remote_state_root_for` via `_origin_state_identity`) and falls back to `gh repo view` only when the origin remote is absent, unparseable or invalid, so the early `pr:` + `--opens-pr` existing-job lookup reads the same state root as the rest of the command whenever a gh-free root exists; the lock-time create branch (`existing is None` under the lock) also rejects `--opens-pr` with a raw `startswith("pr:")` item using the create detail so root divergence can never create a `pr:` job with `opens_pr: true`; when no gh-free root exists (no `--state-dir` and no parseable origin remote) the early check still treats the job as creating and raises the create-side usage error without calling `gh repo view` (a `gh repo view`-derived root holding an existing job is not consulted for this pure argument error).',
)


def _round62_changelog_violations(text: str) -> list[str]:
    problems = [
        f"R62 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND62_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]
    problems.extend(
        f"old R62 CHANGELOG literal present: {literal}"
        for literal in ROUND62_OLD_CHANGELOG_LITERALS
        if literal in text
    )
    return problems


class TestRound62ChangelogPins:
    def test_round62_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round62_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND62_CHANGELOG_CLAIMS)
    def test_deleting_round62_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round62_changelog_violations(mutated)
        )

    def test_restoring_old_round62_changelog_literal_reds(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        for old in ROUND62_OLD_CHANGELOG_LITERALS:
            mutated = changelog + "\n" + old + "\n"
            assert any(
                old in problem
                for problem in _round62_changelog_violations(mutated)
            ), old


ROUND63_CHANGELOG_CLAIMS = (
    "A re-selected non-issue origin item (`main-red:`, `climb:`, `create:`, `security:alert:`) with an attached owned open PR also carries that PR's lowercased `headRefOid` as `head_sha` (round 63 A), and an open PR entry whose `headRefOid` is missing, non-string or not a 40-hex SHA fails closed as exit 3 `gh_unreadable` (round 63 A).",
    'Stale merge-ready digest entries include the computed PR URL like fresh entries (round 63 A).',
    'round 63 A documents the accepted limit of origin-first resolution: the state root follows a parseable, valid origin remote URL identity even when gh resolves a different repository than the origin remote (for example an inherited `GH_REPO`, which retargets `gh pr list` observation in gh 2.100.0, or a non-origin gh default repository), while policy and observation follow gh, so keep the origin remote and the gh target aligned.',
    'treats an underivable state root (no `--state-dir` and no parseable, valid origin remote) as no existing job',
    'when no gh-free root exists (no `--state-dir` and no parseable, valid origin remote) the early check still treats the job as creating',
)
ROUND63_OLD_CHANGELOG_LITERALS = (
    'round 61 A resolves the early existing-job lookup without `gh repo view` via the `--state-dir` override or origin-URL-derived identity and treats an underivable state root (no `--state-dir` and no parseable origin remote) as no existing job, so the `pr:` + `--opens-pr` argument error exits 2 `usage` with the create detail without a `gh repo view` call, while a corrupt ledger or unreadable lock from that early lookup falls through to the normal policy/lease path so pre-round-59 precedence applies (bogus policy exits 3 `policy_unreadable`; wrong token exits 1 `lease_lost`; valid token exits 3 `ledger_corrupt` or `state_unwritable`); the early `pr:` prefix test uses the raw `startswith("pr:")` form like `_reject_opens_pr_update`; round 62 A resolves the state root from a parseable, valid origin remote URL identity first (lowercased host/owner/repo, validation shared with `_remote_state_root_for` via `_origin_state_identity`) and falls back to `gh repo view` only when the origin remote is absent, unparseable or invalid, so the early `pr:` + `--opens-pr` existing-job lookup reads the same state root as the rest of the command whenever a gh-free root exists; the lock-time create branch (`existing is None` under the lock) also rejects `--opens-pr` with a raw `startswith("pr:")` item using the create detail so root divergence can never create a `pr:` job with `opens_pr: true`; when no gh-free root exists (no `--state-dir` and no parseable origin remote) the early check still treats the job as creating and raises the create-side usage error without calling `gh repo view` (a `gh repo view`-derived root holding an existing job is not consulted for this pure argument error).',
    'round 62 A resolves the state root from a parseable, valid origin remote URL identity first (lowercased host/owner/repo, validation shared with `_remote_state_root_for` via `_origin_state_identity`) and falls back to `gh repo view` only when the origin remote is absent, unparseable or invalid, so the early `pr:` + `--opens-pr` existing-job lookup reads the same state root as the rest of the command whenever a gh-free root exists; the lock-time create branch (`existing is None` under the lock) also rejects `--opens-pr` with a raw `startswith("pr:")` item using the create detail so root divergence can never create a `pr:` job with `opens_pr: true`; when no gh-free root exists (no `--state-dir` and no parseable origin remote) the early check still treats the job as creating and raises the create-side usage error without calling `gh repo view` (a `gh repo view`-derived root holding an existing job is not consulted for this pure argument error).',
    "treats an underivable state root (no `--state-dir` and no parseable origin remote) as no existing job",
    "when no gh-free root exists (no `--state-dir` and no parseable origin remote) the early check still treats the job as creating",
)


def _round63_changelog_violations(text: str) -> list[str]:
    problems = [
        f"R63 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND63_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]
    problems.extend(
        f"old R63 CHANGELOG literal present: {literal}"
        for literal in ROUND63_OLD_CHANGELOG_LITERALS
        if literal in text
    )
    return problems


class TestRound63ChangelogPins:
    def test_round63_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round63_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND63_CHANGELOG_CLAIMS)
    def test_deleting_round63_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round63_changelog_violations(mutated)
        )

    def test_restoring_old_round63_changelog_literal_reds(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        for old in ROUND63_OLD_CHANGELOG_LITERALS:
            mutated = changelog + "\n" + old + "\n"
            assert any(
                old in problem
                for problem in _round63_changelog_violations(mutated)
            ), old


ROUND64_STEP4_LITERAL = (
    "or a re-selected non-issue origin item (`main-red:`, `climb:`, `create:`, "
    "`security:alert:`) carrying `pr_number` and `head_sha` from an owned open PR"
)
ROUND64_COMMAND_CLAIMS = (ROUND64_STEP4_LITERAL,)
# Round 66 N3 corrected the `.venv` precondition wording to require `ruff` on
# `PATH`; the round-64 precondition claim stays pinned on the current wording
# here and in the round-66 pins below.
ROUND64_README_VENV_LITERAL = (
    "The shipped `lint-gate` check needs `ruff` on `PATH`: the fresh detached check worktree symlinks the main checkout's `.venv` in when present, and the shipped `lint-gate` check's own run command prepends `.venv/bin` to `PATH`, so it works without a global `ruff`; with no `.venv` and no other `ruff` on `PATH`, `verify-local-lint-gate.sh` exits 2 (recorded as `check_failed`)."
)
ROUND64_POLICY_VENV_COMMENT_LINES = (
    "# Needs ruff on PATH: the main checkout's .venv is symlinked into the",
    "# fresh check worktree when present, and this check's own run command",
    '# prepends .venv/bin to PATH; with no .venv and no other ruff on PATH,',
    '# verify-local-lint-gate.sh exits 2 (recorded as check_failed).',
)
ROUND64_CHANGELOG_CLAIMS = (
    "A non-issue origin item (`main-red:`, `climb:`, `create:`, `security:alert:`) "
    "with an attached owned open PR whose author is not in `trusted_authors` is "
    "skipped as `untrusted_author` (recorded in `skipped`), like an `issue:<n>` item, "
    "after the `parked_skip` and `non_default_base` checks (round 64 A).",
    "Nested pytest config files under tests trees (`tests/**/pytest.ini`, "
    "`tests/**/.pytest.ini`, `tests/**/pytest.toml`, `tests/**/.pytest.toml`, "
    "`tests/**/tox.ini`, `tests/**/setup.cfg`, `tests/**/pyproject.toml`, and the "
    "`**/tests/**` equivalents), under `bench/tests/**`, and under "
    "`bench/tasks/*/hidden_tests/**` are boundary `ci_scripts_instructions` globs "
    "(round 64 A), so pytest 9.2 selecting a config found in a path argument (for "
    "example `tests/pytest.ini` or a pytest-options-only `tests/pyproject.toml`) "
    "parks the diff, while bench task `fixture/` roots stay clean.",
    "The shipped example policy's comment and both READMEs state this precondition "
    "(round 64 A).",
)
# Round 64's CHANGELOG clauses are additive: every round-63 sentence is retained,
# so there is no superseded round-64 wording to ban.


def _round64_command_violations(text: str) -> list[str]:
    problems = [
        f"R64 COMMAND claim missing or repeated: {literal}"
        for literal in ROUND64_COMMAND_CLAIMS
        if text.count(literal) != 1
    ]
    step4 = _numbered_step(text, 4)
    if ROUND64_STEP4_LITERAL not in step4:
        problems.append("R64 step 4 pr_number parenthetical missing")
    return problems


def _round64_readme_venv_violations(
    readme_text: str, plugin_readme_text: str, policy_text: str
) -> list[str]:
    problems: list[str] = []
    for label, text in (
        ("README.md", readme_text),
        ("pact-plugin/README.md", plugin_readme_text),
    ):
        if text.count(ROUND64_README_VENV_LITERAL) != 1:
            problems.append(
                f"R64 {label} .venv precondition missing or repeated"
            )
    for line in ROUND64_POLICY_VENV_COMMENT_LINES:
        if policy_text.count(line) != 1:
            problems.append(
                f"R64 .pact/auto-mode.toml .venv comment line missing: {line}"
            )
    return problems


def _round64_changelog_violations(text: str) -> list[str]:
    return [
        f"R64 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND64_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]


class TestRound64CommandPins:
    def test_round64_step4_pr_number_parenthetical_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round64_command_violations(text) == []

    def test_round64_readme_and_policy_venv_precondition_is_pinned(self):
        assert (
            _round64_readme_venv_violations(
                (REPO_ROOT / "README.md").read_text(encoding="utf-8"),
                (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8"),
                (REPO_ROOT / ".pact" / "auto-mode.toml").read_text(
                    encoding="utf-8"
                ),
            )
            == []
        )

    @pytest.mark.parametrize("literal", ROUND64_COMMAND_CLAIMS)
    def test_deleting_round64_command_claim_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            literal in problem
            for problem in _round64_command_violations(mutated)
        )

    def test_deleting_round64_readme_venv_literal_reds(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        mutated = readme.replace(ROUND64_README_VENV_LITERAL, "", 1)
        assert mutated != readme
        assert (
            _round64_readme_venv_violations(
                mutated,
                (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8"),
                (REPO_ROOT / ".pact" / "auto-mode.toml").read_text(
                    encoding="utf-8"
                ),
            )
            != []
        )

    def test_deleting_round64_policy_venv_comment_line_reds(self):
        policy = (REPO_ROOT / ".pact" / "auto-mode.toml").read_text(
            encoding="utf-8"
        )
        mutated = policy.replace(ROUND64_POLICY_VENV_COMMENT_LINES[0], "", 1)
        assert mutated != policy
        assert (
            _round64_readme_venv_violations(
                (REPO_ROOT / "README.md").read_text(encoding="utf-8"),
                (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8"),
                mutated,
            )
            != []
        )


class TestRound64ChangelogPins:
    def test_round64_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round64_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND64_CHANGELOG_CLAIMS)
    def test_deleting_round64_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round64_changelog_violations(mutated)
        )


ROUND65_CHANGELOG_CLAIMS = (
    "An owned open PR that is both non-default-base and untrusted records `non_default_base` in `skipped`, matching the `skip_reason` precedence `parked_skip` > `non_default_base` > `untrusted_author`, and candidates skipped for `parked_skip`, `non_default_base` or `untrusted_author` under `cap_blocked` with a stale merge-ready re-gate available are still recorded in `skipped` because the skip is recorded before the cap filter while a blocked selection still returns `reason: \"cap_reached\"` and starts nothing (round 65 A).",
    "`gate` reads the PR `state` and denies a non-OPEN PR with reason `pr_not_open` before writing any gate row, while a missing or unreadable state fails closed as exit 3 `gh_unreadable` (round 65 A).",
    "Boundary `ci_scripts_instructions` globs for pytest config files stay scoped to the root, tests trees, `pact-plugin` and the bench test trees (unchanged in round 65); an ancestor-directory pytest config outside those trees (for example `pkg/pytest.ini` above `pkg/tests/`) is not a boundary glob, consistent with the bounded-glob scope and the pinned non-boundary `services/api/conftest.py`, and a consumer check running a subdirectory path can list that file in policy `boundary_extra_paths` (classified `policy_extra`) (an accepted limit, round 65 C).",
    "A supplied blank or whitespace-only `--motion` on `job` create or update is a usage error (exit 2, detail `--motion must be non-empty`) checked before policy loading and lease checks, like `--branch`, `--worktree` and `--plan-path` (round 65 A).",
)


def _round65_changelog_violations(text: str) -> list[str]:
    return [
        f"R65 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND65_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]


class TestRound65ChangelogPins:
    def test_round65_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round65_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND65_CHANGELOG_CLAIMS)
    def test_deleting_round65_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round65_changelog_violations(mutated)
        )



ROUND66_CHANGELOG_CLAIMS = (
    'Round 66 A requires a job\'s recorded positive-integer `pr` for `job-end --outcome merge-ready`: a job with no recorded `pr` is refused with exit 1, `reasons: ["missing_recorded_pr"]`, payload `job_id` and `detail` `merge-ready requires a recorded PR on the job`, appending no row; `merge_ready_prs_by_item` ignores merge-ready jobs with no recorded `pr`, and `select_next` no longer treats an empty `merge_prs` list as settled, so an item whose only merge-ready job has `pr: null` stays selectable; `missing_recorded_pr` joins the module docstring exit-1 reasons.',
    'Round 66 A makes `_pr_item_key_map` pick the newest job mapping the PR (ledger job rows are walked in order, so a later job row for the same PR overwrites an earlier one) for `status`/`digest` PR-to-item lookups.',
    "Round 66 A extends structural dependency-edge comparison to the non-pnpm lockfiles: npm `package-lock.json` v2/v3 package entries (`dependencies`, `optionalDependencies`, `peerDependencies`) and v1 plus v2 legacy `dependencies` tree `requires` maps (on v2 the legacy-tree edges merge with the package-entry edges into one edge map, so a change that alters that merged edge map flags `major_updates` and moving an identical edge between the two v2 mirrors classifies clean; v1 protocol-version entries such as `file:`, `link:`, `portal:`, `workspace:*`, `git+https:`, `https:` and `github:` record their `requires` edges keyed on the trimmed raw version string), `Cargo.lock` `[[package]]` `dependencies`, `yarn.lock` package-block dependency maps (classic and Berry), `poetry.lock` `package.dependencies` and `uv.lock` package dependency tables (`dependencies`, `optional-dependencies` and `dev-dependencies`) are recorded as dependency-name/constraint maps per package (dependency names normalized per ecosystem), where `uv.lock` group-table entries record their table kind and group in the dependency constraint so moving an entry between `optional-dependencies` and `dev-dependencies` at the same group name flags `major_updates` and item-level malformed or extra `group` or `table` fields in group-table entries fail closed as `unclassified`, and `Pipfile.lock` records per-version package names; a dependency-edge map change for the same package version, between the paired versions of a bump, or for a duplicate version added beside retained versions or removed while other versions remain (its edge map compared with the newest retained version's edge map), including a same-version v1 or v2 legacy `requires` change or rename that changes the compared edge map or a protocol-version entry's `requires` change or rename, flags `major_updates`, a `Pipfile.lock` package rename (a removed name paired with a different added name) flags `major_updates`, including when the versions differ, as long as the overall versioned-name sets still overlap (a wholly disjoint versioned-name set fails closed as `unclassified`), malformed or unparsed edge entries fail closed as `unclassified`, and unchanged edges on ordinary patch or minor bumps stay clean.",
    'Round 66 A also makes the major-version check symmetric: a major-version change in either direction (upgrade or downgrade, for example `2.0.0` → `1.9.0`) flags `major_updates`, while same-major patch and minor changes stay clean (`_version_major_increases` and `_versions_have_major_increase` are renamed `_version_major_changes` and `_versions_have_major_change`);',
    "round 66 A also strips inline YAML comments quote-aware, so `lockfileVersion: '9.0' # pinned` parses clean while `#` inside quoted scalars stays content and an unterminated quoted scalar, a comment on a block-header line, or a flow-bracket line keeps the existing fail-closed behavior",
    "The shipped `lint-gate` check needs `ruff` on `PATH`: the main checkout's `.venv` is symlinked into the fresh detached check worktree when present, and the shipped `lint-gate` check's own run command prepends `.venv/bin` to `PATH`, so it works without a global `ruff`; with no `.venv` and no other `ruff` on `PATH`, `verify-local-lint-gate.sh` exits 2 (recorded as `check_failed`; round 66 C; round 68 C).",
)
ROUND66_COMMAND_CLAIMS = (
    "When that path already exists (a stale re-gate), first check whether it is a registered worktree of this repository and whether it is this item's own `auto-mode-pr-<n>` path: for a registered worktree, reuse it — `git -C '<path>' checkout --detach <head_sha>` (or remove and re-add it: `git worktree remove --force '<path>'` then `git worktree add --detach '<path>' <head_sha>`); for an unregistered leftover at this item's own `auto-mode-pr-<n>` path (for example a leftover directory with a missing or stale `.git` link), run `git worktree prune`, remove the leftover directory, then create the worktree with `git worktree add --detach '<path>' <head_sha>`; if the leftover cannot be removed, park the item with `--needs owner` (or `--needs access` when a permission or access error prevents removing it), and never clobber a path that is not this item's own worktree directory.",
)
ROUND66_README_RUFF_LITERAL = (
    "The shipped `lint-gate` check needs `ruff` on `PATH`: the fresh detached check worktree symlinks the main checkout's `.venv` in when present, and the shipped `lint-gate` check's own run command prepends `.venv/bin` to `PATH`, so it works without a global `ruff`; with no `.venv` and no other `ruff` on `PATH`, `verify-local-lint-gate.sh` exits 2 (recorded as `check_failed`)."
)
ROUND66_POLICY_RUFF_COMMENT_LINES = (
    "# Needs ruff on PATH: the main checkout's .venv is symlinked into the",
    "# fresh check worktree when present, and this check's own run command",
    '# prepends .venv/bin to PATH; with no .venv and no other ruff on PATH,',
    '# verify-local-lint-gate.sh exits 2 (recorded as check_failed).',
)


def _round66_command_violations(text: str) -> list[str]:
    problems = [
        f"R66 COMMAND claim missing or repeated: {literal}"
        for literal in ROUND66_COMMAND_CLAIMS
        if text.count(literal) != 1
    ]
    step4 = _numbered_step(text, 4)
    for literal in ROUND66_COMMAND_CLAIMS:
        if literal not in step4:
            problems.append("R66 step 4 leftover-worktree claim missing")
    return problems


def _round66_readme_ruff_violations(
    readme_text: str, plugin_readme_text: str, policy_text: str
) -> list[str]:
    problems: list[str] = []
    for label, text in (
        ("README.md", readme_text),
        ("pact-plugin/README.md", plugin_readme_text),
    ):
        if text.count(ROUND66_README_RUFF_LITERAL) != 1:
            problems.append(
                f"R66 {label} ruff precondition missing or repeated"
            )
    for line in ROUND66_POLICY_RUFF_COMMENT_LINES:
        if policy_text.count(line) != 1:
            problems.append(
                f"R66 .pact/auto-mode.toml ruff comment line missing: {line}"
            )
    return problems


def _round66_changelog_violations(text: str) -> list[str]:
    return [
        f"R66 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND66_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]


class TestRound66CommandPins:
    def test_round66_step4_leftover_worktree_claim_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round66_command_violations(text) == []

    def test_round66_readme_and_policy_ruff_wording_is_pinned(self):
        assert (
            _round66_readme_ruff_violations(
                (REPO_ROOT / "README.md").read_text(encoding="utf-8"),
                (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8"),
                (REPO_ROOT / ".pact" / "auto-mode.toml").read_text(
                    encoding="utf-8"
                ),
            )
            == []
        )

    @pytest.mark.parametrize("literal", ROUND66_COMMAND_CLAIMS)
    def test_deleting_round66_command_claim_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            literal in problem
            for problem in _round66_command_violations(mutated)
        )

    def test_deleting_round66_readme_ruff_literal_reds(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        mutated = readme.replace(ROUND66_README_RUFF_LITERAL, "", 1)
        assert mutated != readme
        assert (
            _round66_readme_ruff_violations(
                mutated,
                (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8"),
                (REPO_ROOT / ".pact" / "auto-mode.toml").read_text(
                    encoding="utf-8"
                ),
            )
            != []
        )

    def test_deleting_round66_policy_comment_line_reds(self):
        policy = (REPO_ROOT / ".pact" / "auto-mode.toml").read_text(
            encoding="utf-8"
        )
        mutated = policy.replace(ROUND66_POLICY_RUFF_COMMENT_LINES[0], "", 1)
        assert mutated != policy
        assert (
            _round66_readme_ruff_violations(
                (REPO_ROOT / "README.md").read_text(encoding="utf-8"),
                (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8"),
                mutated,
            )
            != []
        )


class TestRound66ChangelogPins:
    def test_round66_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round66_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND66_CHANGELOG_CLAIMS)
    def test_deleting_round66_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round66_changelog_violations(mutated)
        )


ROUND67_COMMAND_CLAIMS = (
    "Pass the item single-quoted in the equals form (`--item='<item>'`, like `--plan-path='<path>'`), never inside a double-quoted string, so a quote, backtick or `$(...)` is not shell-expanded and a leading `-` is not parsed as an option.",
    'python3 "{plugin_root}/scripts/auto_mode.py" answer --item=\'<item>\' --text="$(cat <<\'PACT_AUTO_MODE_ANSWER_EOF\'',
    'which leaves a merge-ready `issue:<n>` item unsettled and retryable rather than denying while a non-issue merge-ready item (`main-red:`, `climb:`, `create:`, `security:alert:`) stays settled on `UNKNOWN` and is released only by an explicit `CLOSED` state.',
)
ROUND67_CHANGELOG_CLAIMS = (
    'Round 67 A adds `merge_ready_job_item_keys` (item keys whose latest `job-end` outcome is `merge-ready`, with or without a recorded `pr`) and uses it for the `all_job_keys` veto in the `climb` and `create` loops, so an item whose only merge-ready job has `pr: null` stays selectable across item kinds; the settled branch still requires a recorded positive-integer `pr`.',
    "Round 67 A records two accepted limits (corrected round 68 C): non-Pipfile lockfiles compare dependency-edge maps and versions by package name, so a same-version package identity rename reads as a removal plus an addition and classifies clean for yarn, Cargo.lock (when no dependency edge changes), poetry, uv and pnpm when the versioned-name sets still overlap, while npm `package-lock.json`/`npm-shrinkwrap.json` are strict-identity and an unpaired same-version package identity rename (overlapping or lone) classifies `unclassified`, and a wholly disjoint versioned-name set fails closed as `unclassified` for every lockfile kind; `Pipfile.lock` is the only lockfile comparing per-version name sets, where overlapping versioned-name sets with a removed name paired with a different added name flag `major_updates`; and npm/yarn package edge maps merge `dependencies`, `optionalDependencies` and `peerDependencies` into one normalized name→constraint map per package, so moving an identical edge between those sections classifies clean. The reverse direction is an accepted limit: a lockfile reduced to its valid empty stub and restored to a populated one classifies clean for `Cargo.lock`, `Pipfile.lock` and `Pipfile` (parser-not-found normalization, unchanged in round 68; round 69 C).",
)


def _round67_command_violations(text: str) -> list[str]:
    problems = [
        f"R67 COMMAND claim missing or repeated: {literal}"
        for literal in ROUND67_COMMAND_CLAIMS
        if text.count(literal) != 1
    ]
    if '--item "<item>"' in _answer_mode_block(text):
        problems.append("R67 double-quoted answer item present")
    return problems


def _round67_changelog_violations(text: str) -> list[str]:
    return [
        f"R67 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND67_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]


class TestRound67CommandPins:
    def test_round67_answer_item_and_exit3_wording_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round67_command_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND67_COMMAND_CLAIMS)
    def test_deleting_round67_command_claim_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            literal in problem
            for problem in _round67_command_violations(mutated)
        )

    def test_round67_double_quoted_answer_item_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(
            "answer --item='<item>'", 'answer --item "<item>"', 1
        )
        assert mutated != text
        assert "R67 double-quoted answer item present" in (
            _round67_command_violations(mutated)
        )


class TestRound67ChangelogPins:
    def test_round67_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round67_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND67_CHANGELOG_CLAIMS)
    def test_deleting_round67_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round67_changelog_violations(mutated)
        )

ROUND68_COMMAND_CLAIMS = (
    'which leaves a merge-ready `issue:<n>` item unsettled and retryable rather than denying while a non-issue merge-ready item (`main-red:`, `climb:`, `create:`, `security:alert:`) stays settled on `UNKNOWN` and is released only by an explicit `CLOSED` state.',
    'A deterministic branch name per item means a retry reuses the prior attempt\'s branch: when branch `auto-mode/<motion>-<item-slug>` already exists, run `status`, read `state_dir` from its JSON, and read `<state_dir>/ledger.jsonl` read-only (never write it): a ledger row with `event: "job"`, `item_key` equal to this item\'s key and recorded `branch` equal to `auto-mode/<motion>-<item-slug>` means it is this item\'s own prior auto-mode branch (a closed-unmerged retry whose prior worktree is gone) — answer worktree-setup\'s branch-already-exists question with **Check out existing branch** and continue in the resulting worktree; a ledger row with `event: "job"` naming this branch for a different `item_key` is an unexpected collision — park the item (answer table row 14); with no ledger row naming this branch, the deterministic `auto-mode/<motion>-<item-slug>` branch (only auto-mode creates `auto-mode/` branches) is this item\'s own interrupted attempt from before the step-5 job row — answer worktree-setup\'s branch-already-exists question with **Check out existing branch** and continue.',
    '| 14 | worktree-setup branch-already-exists question | Avoided in practice by deterministic branch names (`auto-mode/<motion>-<slug>`) — the slug appends an 8-hex SHA-256 of `item_key` to its readable form (step 4), so distinct item keys differ except on a low-probability 8-hex prefix collision, which lands here as an existing branch — for a new item; when the question fires, run `status`, read `state_dir` from its JSON, and read `<state_dir>/ledger.jsonl` read-only (never write it): a ledger row with `event: "job"`, `item_key` equal to this item\'s key and recorded `branch` equal to `auto-mode/<motion>-<item-slug>` means the branch is this item\'s own prior auto-mode branch (a closed-unmerged retry whose worktree is gone) — answer **Check out existing branch** and continue; a ledger row with `event: "job"` naming this branch for a different `item_key` is an unexpected collision (including a slug collision) — **park**; with no ledger row naming this branch, the deterministic `auto-mode/<motion>-<item-slug>` branch (only auto-mode creates `auto-mode/` branches) is this item\'s own interrupted attempt from before the step-5 job row — answer **Check out existing branch** and continue. |',
)
ROUND68_CHANGELOG_CLAIMS = (
    'Round 67 A records two accepted limits (corrected round 68 C): non-Pipfile lockfiles compare dependency-edge maps and versions by package name, so a same-version package identity rename reads as a removal plus an addition and classifies clean for yarn, Cargo.lock (when no dependency edge changes), poetry, uv and pnpm when the versioned-name sets still overlap, while npm `package-lock.json`/`npm-shrinkwrap.json` are strict-identity and an unpaired same-version package identity rename (overlapping or lone) classifies `unclassified`, and a wholly disjoint versioned-name set fails closed as `unclassified` for every lockfile kind; `Pipfile.lock` is the only lockfile comparing per-version name sets, where overlapping versioned-name sets with a removed name paired with a different added name flag `major_updates`; and npm/yarn package edge maps merge `dependencies`, `optionalDependencies` and `peerDependencies` into one normalized name→constraint map per package, so moving an identical edge between those sections classifies clean. The reverse direction is an accepted limit: a lockfile reduced to its valid empty stub and restored to a populated one classifies clean for `Cargo.lock`, `Pipfile.lock` and `Pipfile` (parser-not-found normalization, unchanged in round 68; round 69 C).',
    "pip-compile per-requirement trailing options (`--hash=sha256:...` repeated, `--global-option=...` or `--global-option <value>`, `--install-option=...` or `--install-option <value>`) are accepted and ignored for version comparison, option-like dependency entries (strings starting with `-`) in pyproject dependency lists are not accepted as requirements, so entries such as `--hash=bbb`, `-x` or `--flag` fail closed as `unclassified`, while standalone option lines in a requirements file — known or unknown well-formed syntax (for example `--flag`, `-x`, `--hash sha256:abc`, a bare `--global-option`, or `--no-binary=:all:`) — are recorded as `requirements.options` tokens, so any added, removed or changed option line flags `major_updates`, and a brand-new requirements file carrying options classifies both `major_updates` and `unclassified` (fails closed as `unclassified`); backslash-wrapped continuation lines are joined per pip semantics before validation and parse so wrapped options validate like same-line options and a patch bump with a refreshed hash stays clean, while standalone malformed option lines (such as a bare `--`, `--flag=`, `--hash=`, or a known value-taking option with no value, for example `--index-url`) and unknown or malformed trailing options (such as `--hash sha256:abc`, a bare `--global-option`, or extra trailing text), including malformed option-shaped text after a `;` environment marker (such as `; python_version >= '3.8' --hash=` or `--no-binary=:all:`), fail closed as `unclassified` while legitimate marker text and valid trailing options stay accepted, and line-based manifests strip only one leading UTF-8 BOM so a double leading BOM fails closed as `unclassified`;",
    'Emptied or comment-only `yarn.lock`, `pnpm-workspace.yaml`, requirements files, `go.mod`, `go.sum`, `Cargo.toml`, `Cargo.lock`, `Pipfile.lock` and `Pipfile` fail closed as `unclassified`, including an emptied lockfile reduced to a valid empty stub for `Cargo.lock`, `Pipfile.lock` and `Pipfile` (round 68 C; npm `package-lock.json` v3 `{"lockfileVersion":3,"packages":{}}` and v1 `{"lockfileVersion":1,"dependencies":{}}` empty stubs stay clean per the round-59 rule; a `package.json` reduced to `{}` stays clean as a removal-clean valid manifest with no dependencies);',
    "The shipped `lint-gate` check needs `ruff` on `PATH`: the main checkout's `.venv` is symlinked into the fresh detached check worktree when present, and the shipped `lint-gate` check's own run command prepends `.venv/bin` to `PATH`, so it works without a global `ruff`; with no `.venv` and no other `ruff` on `PATH`, `verify-local-lint-gate.sh` exits 2 (recorded as `check_failed`; round 66 C; round 68 C).",
)
ROUND68_README_VENV_LITERAL = (
    "The shipped `lint-gate` check needs `ruff` on `PATH`: the fresh detached check worktree symlinks the main checkout's `.venv` in when present, and the shipped `lint-gate` check's own run command prepends `.venv/bin` to `PATH`, so it works without a global `ruff`; with no `.venv` and no other `ruff` on `PATH`, `verify-local-lint-gate.sh` exits 2 (recorded as `check_failed`)."
)
ROUND68_POLICY_VENV_COMMENT_LINES = (
    "# Needs ruff on PATH: the main checkout's .venv is symlinked into the",
    "# fresh check worktree when present, and this check's own run command",
    '# prepends .venv/bin to PATH; with no .venv and no other ruff on PATH,',
    '# verify-local-lint-gate.sh exits 2 (recorded as check_failed).',
)


def _round68_command_violations(text: str) -> list[str]:
    problems = [
        f"R68 COMMAND claim missing or repeated: {literal}"
        for literal in ROUND68_COMMAND_CLAIMS
        if text.count(literal) != 1
    ]
    if ROUND68_COMMAND_CLAIMS[1] not in _numbered_step(text, 4):
        problems.append("R68 step 4 prior-branch decision sentence missing")
    return problems


def _round68_changelog_violations(text: str) -> list[str]:
    return [
        f"R68 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND68_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]


def _round68_readme_venv_violations(
    readme_text: str, plugin_readme_text: str, policy_text: str
) -> list[str]:
    problems: list[str] = []
    for label, text in (
        ("README.md", readme_text),
        ("pact-plugin/README.md", plugin_readme_text),
    ):
        if text.count(ROUND68_README_VENV_LITERAL) != 1:
            problems.append(
                f"R68 {label} .venv run-command wording missing or repeated"
            )
    for line in ROUND68_POLICY_VENV_COMMENT_LINES:
        if policy_text.count(line) != 1:
            problems.append(
                f"R68 .pact/auto-mode.toml comment line missing: {line}"
            )
    return problems


class TestRound68CommandPins:
    def test_round68_command_readme_and_policy_wording_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round68_command_violations(text) == []
        assert (
            _round68_readme_venv_violations(
                (REPO_ROOT / "README.md").read_text(encoding="utf-8"),
                (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8"),
                (REPO_ROOT / ".pact" / "auto-mode.toml").read_text(
                    encoding="utf-8"
                ),
            )
            == []
        )

    @pytest.mark.parametrize("literal", ROUND68_COMMAND_CLAIMS)
    def test_deleting_round68_command_claim_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            literal in problem
            for problem in _round68_command_violations(mutated)
        )

    def test_deleting_round68_readme_venv_literal_reds(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        mutated = readme.replace(ROUND68_README_VENV_LITERAL, "", 1)
        assert mutated != readme
        assert (
            _round68_readme_venv_violations(
                mutated,
                (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8"),
                (REPO_ROOT / ".pact" / "auto-mode.toml").read_text(
                    encoding="utf-8"
                ),
            )
            != []
        )

    def test_deleting_round68_policy_comment_line_reds(self):
        policy = (REPO_ROOT / ".pact" / "auto-mode.toml").read_text(
            encoding="utf-8"
        )
        mutated = policy.replace(ROUND68_POLICY_VENV_COMMENT_LINES[0], "", 1)
        assert mutated != policy
        assert (
            _round68_readme_venv_violations(
                (REPO_ROOT / "README.md").read_text(encoding="utf-8"),
                (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8"),
                mutated,
            )
            != []
        )


class TestRound68ChangelogPins:
    def test_round68_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round68_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND68_CHANGELOG_CLAIMS)
    def test_deleting_round68_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round68_changelog_violations(mutated)
        )


ROUND69_COMMAND_CLAIMS = (
    "All such calls update the existing job and omit `--opens-pr` and `--branch` (the job keeps its recorded `opens_pr`: true for a new-PR job, false for a PR-sourced job); `--opens-pr` on a PR-attached job update, `--opens-pr` on an update of a job that already records `opens_pr=true`, `--no-opens-pr` on a new-PR job update with no recorded PR, and `--opens-pr` with `--pr` exit 2; a reviewed-stage call (`--stage reviewed`) must omit `--opens-pr`.",
)
ROUND69_CHANGELOG_CLAIMS = (
    "Round 66 A extends structural dependency-edge comparison to the non-pnpm lockfiles: npm `package-lock.json` v2/v3 package entries (`dependencies`, `optionalDependencies`, `peerDependencies`) and v1 plus v2 legacy `dependencies` tree `requires` maps (on v2 the legacy-tree edges merge with the package-entry edges into one edge map, so a change that alters that merged edge map flags `major_updates` and moving an identical edge between the two v2 mirrors classifies clean; v1 protocol-version entries such as `file:`, `link:`, `portal:`, `workspace:*`, `git+https:`, `https:` and `github:` record their `requires` edges keyed on the trimmed raw version string), `Cargo.lock` `[[package]]` `dependencies`, `yarn.lock` package-block dependency maps (classic and Berry), `poetry.lock` `package.dependencies` and `uv.lock` package dependency tables (`dependencies`, `optional-dependencies` and `dev-dependencies`) are recorded as dependency-name/constraint maps per package (dependency names normalized per ecosystem), where `uv.lock` group-table entries record their table kind and group in the dependency constraint so moving an entry between `optional-dependencies` and `dev-dependencies` at the same group name flags `major_updates` and item-level malformed or extra `group` or `table` fields in group-table entries fail closed as `unclassified`, and `Pipfile.lock` records per-version package names; a dependency-edge map change for the same package version, between the paired versions of a bump, or for a duplicate version added beside retained versions or removed while other versions remain (its edge map compared with the newest retained version's edge map), including a same-version v1 or v2 legacy `requires` change or rename that changes the compared edge map or a protocol-version entry's `requires` change or rename, flags `major_updates`, a `Pipfile.lock` package rename (a removed name paired with a different added name) flags `major_updates`, including when the versions differ, as long as the overall versioned-name sets still overlap (a wholly disjoint versioned-name set fails closed as `unclassified`), malformed or unparsed edge entries fail closed as `unclassified`, and unchanged edges on ordinary patch or minor bumps stay clean.",
    'Round 67 A records two accepted limits (corrected round 68 C): non-Pipfile lockfiles compare dependency-edge maps and versions by package name, so a same-version package identity rename reads as a removal plus an addition and classifies clean for yarn, Cargo.lock (when no dependency edge changes), poetry, uv and pnpm when the versioned-name sets still overlap, while npm `package-lock.json`/`npm-shrinkwrap.json` are strict-identity and an unpaired same-version package identity rename (overlapping or lone) classifies `unclassified`, and a wholly disjoint versioned-name set fails closed as `unclassified` for every lockfile kind; `Pipfile.lock` is the only lockfile comparing per-version name sets, where overlapping versioned-name sets with a removed name paired with a different added name flag `major_updates`; and npm/yarn package edge maps merge `dependencies`, `optionalDependencies` and `peerDependencies` into one normalized name→constraint map per package, so moving an identical edge between those sections classifies clean. The reverse direction is an accepted limit: a lockfile reduced to its valid empty stub and restored to a populated one classifies clean for `Cargo.lock`, `Pipfile.lock` and `Pipfile` (parser-not-found normalization, unchanged in round 68; round 69 C).',
    "pip-compile per-requirement trailing options (`--hash=sha256:...` repeated, `--global-option=...` or `--global-option <value>`, `--install-option=...` or `--install-option <value>`) are accepted and ignored for version comparison, option-like dependency entries (strings starting with `-`) in pyproject dependency lists are not accepted as requirements, so entries such as `--hash=bbb`, `-x` or `--flag` fail closed as `unclassified`, while standalone option lines in a requirements file — known or unknown well-formed syntax (for example `--flag`, `-x`, `--hash sha256:abc`, a bare `--global-option`, or `--no-binary=:all:`) — are recorded as `requirements.options` tokens, so any added, removed or changed option line flags `major_updates`, and a brand-new requirements file carrying options classifies both `major_updates` and `unclassified` (fails closed as `unclassified`); backslash-wrapped continuation lines are joined per pip semantics before validation and parse so wrapped options validate like same-line options and a patch bump with a refreshed hash stays clean, while standalone malformed option lines (such as a bare `--`, `--flag=`, `--hash=`, or a known value-taking option with no value, for example `--index-url`) and unknown or malformed trailing options (such as `--hash sha256:abc`, a bare `--global-option`, or extra trailing text), including malformed option-shaped text after a `;` environment marker (such as `; python_version >= '3.8' --hash=` or `--no-binary=:all:`), fail closed as `unclassified` while legitimate marker text and valid trailing options stay accepted, and line-based manifests strip only one leading UTF-8 BOM so a double leading BOM fails closed as `unclassified`;",
    "The script's git calls, its `gh` subprocess and its policy-check environment all run location-free: they pass the environment from `git_env_without_location()` (removing inherited `GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR` and `GIT_OBJECT_DIRECTORY`; the policy-check environment also carries `PACT_AUTO_MODE_BASE_SHA` and `PACT_AUTO_MODE_HEAD_SHA`), so an exported git location override cannot retarget repository reads, `gh` observation or policy checks, and `scripts/auto_mode.py` is listed with a reason in the resolver-git-env module census (its four direct git calls, `gh` subprocess and policy-check environment all run with that stripped environment).",
    'the reverse direction is an accepted limit: an emptied lockfile reduced to its valid empty stub (`version = 3`, `{"default":{},"develop":{}}` or `[packages]`) and then restored to a populated one classifies clean for `Cargo.lock`, `Pipfile.lock` and `Pipfile` (parser-not-found normalization, unchanged in round 68; round 69 C);',
)


def _round69_command_violations(text: str) -> list[str]:
    return [
        f"R69 COMMAND claim missing or repeated: {literal}"
        for literal in ROUND69_COMMAND_CLAIMS
        if text.count(literal) != 1
    ]


def _round69_changelog_violations(text: str) -> list[str]:
    return [
        f"R69 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND69_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]


class TestRound69CommandPins:
    def test_round69_command_claim_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round69_command_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND69_COMMAND_CLAIMS)
    def test_deleting_round69_command_claim_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            literal in problem
            for problem in _round69_command_violations(mutated)
        )


class TestRound69ChangelogPins:
    def test_round69_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round69_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND69_CHANGELOG_CLAIMS)
    def test_deleting_round69_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round69_changelog_violations(mutated)
        )


ROUND70_COMMAND_CLAIMS = (
    "with the `.venv` symlink: create the symlink directly with `ln -s '<main-checkout>/.venv' '<worktree>/.venv'` when `<main-checkout>/.venv` exists (worktree-setup Step 4's venv link skips a detached HEAD), and write the `/.venv` ignore entry in the worktree's `info/exclude` (`git -C '<worktree>' rev-parse --git-path info/exclude`; append `/.venv` only when `grep -qxF '/.venv'` does not already match the file, first terminating the file with a newline when it is non-empty and lacks a trailing newline) so `git add -A` cannot commit it.",
)
ROUND70_CHANGELOG_CLAIMS = (
    "The script's git calls, its `gh` subprocess and its policy-check environment all run location-free: they pass the environment from `git_env_without_location()` (removing inherited `GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR` and `GIT_OBJECT_DIRECTORY`; the policy-check environment also carries `PACT_AUTO_MODE_BASE_SHA` and `PACT_AUTO_MODE_HEAD_SHA`), so an exported git location override cannot retarget repository reads, `gh` observation or policy checks, and `scripts/auto_mode.py` is listed with a reason in the resolver-git-env module census (its four direct git calls, `gh` subprocess and policy-check environment all run with that stripped environment).",
    'npm `package-lock.json` v2/v3 package entries (`dependencies`, `optionalDependencies`, `peerDependencies`) and v1 plus v2 legacy `dependencies` tree `requires` maps (on v2 the legacy-tree edges merge with the package-entry edges into one edge map, so a change that alters that merged edge map flags `major_updates` and moving an identical edge between the two v2 mirrors classifies clean; v1 protocol-version entries such as `file:`, `link:`, `portal:`, `workspace:*`, `git+https:`, `https:` and `github:` record their `requires` edges keyed on the trimmed raw version string), `Cargo.lock` `[[package]]` `dependencies`',
    "including a same-version v1 or v2 legacy `requires` change or rename that changes the compared edge map or a protocol-version entry's `requires` change or rename, flags `major_updates`",
)


def _round70_command_violations(text: str) -> list[str]:
    return [
        f"R70 COMMAND claim missing or repeated: {literal}"
        for literal in ROUND70_COMMAND_CLAIMS
        if text.count(literal) != 1
    ]


def _round70_changelog_violations(text: str) -> list[str]:
    return [
        f"R70 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND70_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]


class TestRound70CommandPins:
    def test_round70_command_claim_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round70_command_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND70_COMMAND_CLAIMS)
    def test_deleting_round70_command_claim_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            literal in problem
            for problem in _round70_command_violations(mutated)
        )


class TestRound70ChangelogPins:
    def test_round70_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round70_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND70_CHANGELOG_CLAIMS)
    def test_deleting_round70_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round70_changelog_violations(mutated)
        )


ROUND71_COMMAND_CLAIMS = (
    "append `/.venv` only when `grep -qxF '/.venv'` does not already match the file, first terminating the file with a newline when it is non-empty and lacks a trailing newline",
)
ROUND71_CHANGELOG_CLAIMS = (
    "package.json `overrides`, `resolutions` and `pnpm.overrides` tables and Cargo.toml `[patch]`/`[replace]` tables are recorded and compared so any added, removed or changed entry flags `major_updates` even for a package not declared in the dependency lists, while an empty `[patch.<source>]` source sub-table and an empty nested override dict equal absent at the source-table level (a nested empty Cargo patch entry naming a declared dependency, `[patch.crates-io.<declared-dep>]`, still classifies `major_updates` from the dependency pairs, for example `{'foo': ['1.0.0', None]}`, pre-existing and conservative) and reordered entries stay clean",
    'Emptied or comment-only `yarn.lock`, `pnpm-workspace.yaml`, requirements files, `go.mod`, `go.sum`, `Cargo.toml`, `Cargo.lock`, `Pipfile.lock` and `Pipfile` fail closed as `unclassified`',
    'even when gh resolves a different repository than the origin remote (for example an inherited `GH_REPO`, which retargets `gh pr list` observation in gh 2.100.0, or a non-origin gh default repository), while policy and observation follow gh',
)


def _round71_command_violations(text: str) -> list[str]:
    return [
        f"R71 COMMAND claim missing or repeated: {literal}"
        for literal in ROUND71_COMMAND_CLAIMS
        if text.count(literal) != 1
    ]


def _round71_changelog_violations(text: str) -> list[str]:
    return [
        f"R71 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND71_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]


class TestRound71CommandPins:
    def test_round71_command_claim_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round71_command_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND71_COMMAND_CLAIMS)
    def test_deleting_round71_command_claim_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            literal in problem
            for problem in _round71_command_violations(mutated)
        )


class TestRound71ChangelogPins:
    def test_round71_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round71_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND71_CHANGELOG_CLAIMS)
    def test_deleting_round71_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round71_changelog_violations(mutated)
        )

ROUND72_FETCH_LITERAL = (
    "first fetch the live default-branch tip that `select` returns (`main_health.tip`) so it is local: run `git -C '<main-checkout>' fetch origin HEAD` and confirm `git -C '<main-checkout>' rev-parse FETCH_HEAD` equals `main_health.tip`; if the fetch fails, park the item with `--needs access`; if `FETCH_HEAD` differs (a commit landed after `select`), re-run `select` to refresh the item and follow the refreshed action."
)

ROUND72_SLUG_RULE_LITERAL = (
    'an existing branch is resolved by answer table row 14 (a ledger row with `event: "job"` naming this branch for a different `item_key` parks as a collision; this item\'s own prior or interrupted attempt is checked out)'
)

ROUND72_STEP4_COLLISION_LITERAL = (
    'a ledger row with `event: "job"` naming this branch for a different `item_key` is an unexpected collision — park the item (answer table row 14)'
)

ROUND72_STEP4_INTERRUPTED_LITERAL = (
    "with no ledger row naming this branch, the deterministic `auto-mode/<motion>-<item-slug>` branch (only auto-mode creates `auto-mode/` branches) is this item's own interrupted attempt from before the step-5 job row — answer worktree-setup's branch-already-exists question with **Check out existing branch** and continue."
)

ROUND72_ROW4_LITERAL = (
    '**Follow the actual recommendation**: hand off to comPACT when plan-mode recommends comPACT, or continue with orchestrate when it recommends direct orchestrate.'
)

ROUND72_ROW14_COLLISION_LITERAL = (
    'a ledger row with `event: "job"` naming this branch for a different `item_key` is an unexpected collision (including a slug collision) — **park**'
)

ROUND72_ROW14_INTERRUPTED_LITERAL = (
    "with no ledger row naming this branch, the deterministic `auto-mode/<motion>-<item-slug>` branch (only auto-mode creates `auto-mode/` branches) is this item's own interrupted attempt from before the step-5 job row — answer **Check out existing branch** and continue."
)


ROUND72_COMMAND_CLAIMS = (
    ROUND72_FETCH_LITERAL,
    ROUND72_SLUG_RULE_LITERAL,
    ROUND72_STEP4_COLLISION_LITERAL,
    ROUND72_STEP4_INTERRUPTED_LITERAL,
    ROUND72_ROW4_LITERAL,
    ROUND72_ROW14_COLLISION_LITERAL,
    ROUND72_ROW14_INTERRUPTED_LITERAL,
)
ROUND72_README_CAVEAT_LITERAL = (
    "The `.pact/auto-mode.toml` in the PACT-Plugin repository is the example; its shipped PACT-Plugin policy is conservative — nearly every tracked path is boundary-classified (built-in boundary classes such as `secrets`, `data_deletion_or_migration`, `permissions`, `billing`, `ci_scripts_instructions` and `releases`, plus policy `judges` and `policy_extra`/`boundary_extra_paths`), so `lint-gate`'s PR-side paths are effectively inert for existing tracked paths (only a newly added path outside the covered classes can reach it, and it still runs under `check --main`); consumers write their own policy for a permissive setup."
)


ROUND72_CHANGELOG_CLAIMS = (
    'Before creating a new-PR worktree branch, step 4 fetches the live default-branch tip so it is local (`git -C "<main-checkout>" fetch origin HEAD`), confirms `git -C "<main-checkout>" rev-parse FETCH_HEAD` equals `main_health.tip`, parks the item with `--needs access` if the fetch fails, and re-runs `select` (following the refreshed action) when `FETCH_HEAD` differs because a commit landed after `select`; the new branch is then created from that local tip.',
    "An existing deterministic `auto-mode/<motion>-<item-slug>` worktree branch is checked out and reused as this item's own prior attempt when a ledger `job` row records this item's key and branch, or as this item's own interrupted attempt when no ledger row names the branch (the step-5 `job` row had not been written; only auto-mode creates `auto-mode/` branches); a ledger `job` row naming the branch for a different `item_key` is an unexpected collision and parks the item at answer-table row 14.",
    "Answer-table row 4 follows plan-mode's actual alternative-command recommendation: it hands off to comPACT when plan-mode recommends comPACT, and continues with orchestrate when plan-mode recommends direct orchestrate.",
    'The alerts observation is fetched only when `security_source == "alerts"` and the `security` motion is enabled; with the security motion disabled `alerts` stays `[]` and an unreadable alerts API does not stop `select`, `status`, `dry-run` or `digest`.',
    'Canonical source-table recording prunes empty dict sub-tables at any depth before serializing, so an empty `[patch.<source>]` sub-table and an empty nested override dict compare equal to absent, while scalar values (including empty strings) and lists are kept and a top-level empty table records nothing.',
    'Rule 4 states that a plugin version bump lands with its change in the same PR (the five release files: the marketplace and plugin manifests, both READMEs, and CHANGELOG.md with a CHANGELOG section) and that release-file and version-bump changes are `boundary:releases` and always parked for the owner, never auto-merged;',
    "Both READMEs state that the shipped PACT-Plugin policy is conservative — nearly every tracked path is boundary-classified (built-in boundary classes such as `secrets`, `data_deletion_or_migration`, `permissions`, `billing`, `ci_scripts_instructions` and `releases`, plus policy `judges` and `policy_extra`/`boundary_extra_paths`), so `lint-gate`'s PR-side paths are effectively inert for existing tracked paths (only a newly added path outside the covered classes can reach it, and it still runs under `check --main`); consumers write their own policy for a permissive setup.",
    "The store-access-bar exemption covers the script's boundary-classifier paths and `gh` data globs by role, and the test suite covers the command prose, policy validation, parsers, classifier and CLI harness. Pin tests freeze exact `CHANGELOG` prose including round labels, and round-labelled test class names are historical identifiers kept to locate a round's changes (accepted limit: changing them would break the pin regression contract and churn tests with no behavioural value; no code or test change).",
)


def _round72_command_violations(text: str) -> list[str]:
    problems = [
        f"R72 COMMAND claim missing or repeated: {literal}"
        for literal in ROUND72_COMMAND_CLAIMS
        if text.count(literal) != 1
    ]
    step4 = _numbered_step(text, 4)
    for literal in (
        ROUND72_FETCH_LITERAL,
        ROUND72_SLUG_RULE_LITERAL,
        ROUND72_STEP4_COLLISION_LITERAL,
        ROUND72_STEP4_INTERRUPTED_LITERAL,
    ):
        if literal not in step4:
            problems.append(f"R72 step 4 claim missing: {literal!r}")
    rows = _answer_rows(text)
    row4 = rows.get(4, {}).get("answer", "")
    if ROUND72_ROW4_LITERAL not in row4:
        problems.append("R72 row 4 answer missing")
    row14 = rows.get(14, {}).get("answer", "")
    for literal in (
        ROUND72_ROW14_COLLISION_LITERAL,
        ROUND72_ROW14_INTERRUPTED_LITERAL,
    ):
        if literal not in row14:
            problems.append(f"R72 row 14 answer missing: {literal!r}")
    return problems


def _round72_readme_violations(
    readme_text: str, plugin_readme_text: str
) -> list[str]:
    problems: list[str] = []
    for label, text in (
        ("README.md", readme_text),
        ("pact-plugin/README.md", plugin_readme_text),
    ):
        if text.count(ROUND72_README_CAVEAT_LITERAL) != 1:
            problems.append(
                f"R72 {label} shipped-policy caveat missing or repeated"
            )
    return problems


def _round72_changelog_violations(text: str) -> list[str]:
    return [
        f"R72 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND72_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]


class TestRound72CommandPins:
    def test_round72_command_claims_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round72_command_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND72_COMMAND_CLAIMS)
    def test_deleting_round72_command_claim_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            literal in problem
            for problem in _round72_command_violations(mutated)
        )


class TestRound72ChangelogPins:
    def test_round72_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round72_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND72_CHANGELOG_CLAIMS)
    def test_deleting_round72_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round72_changelog_violations(mutated)
        )


class TestRound72ReadmePins:
    def test_round72_readme_caveat_is_pinned(self):
        assert (
            _round72_readme_violations(
                (REPO_ROOT / "README.md").read_text(encoding="utf-8"),
                (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8"),
            )
            == []
        )

    @pytest.mark.parametrize("path", ("README.md", "pact-plugin/README.md"))
    def test_deleting_round72_readme_caveat_reds(self, path):
        readme = (REPO_ROOT / path).read_text(encoding="utf-8")
        mutated = readme.replace(ROUND72_README_CAVEAT_LITERAL, "", 1)
        assert mutated != readme
        if path == "README.md":
            assert (
                _round72_readme_violations(
                    mutated,
                    (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8"),
                )
                != []
            )
        else:
            assert (
                _round72_readme_violations(
                    (REPO_ROOT / "README.md").read_text(encoding="utf-8"),
                    mutated,
                )
                != []
            )


ROUND73_STEP4_REVPARSE_LITERAL = (
    "run `git -C '<main-checkout>' fetch origin HEAD` and confirm "
    "`git -C '<main-checkout>' rev-parse FETCH_HEAD` equals `main_health.tip`"
)
ROUND73_PATH_FORMS_LITERAL = (
    "pass their paths single-quoted in the equals form "
    "(`--plan-path='<path>'`, `--review-doc='<path>'`)"
)
ROUND73_COMMAND_CLAIMS = (
    ROUND73_STEP4_REVPARSE_LITERAL,
    ROUND73_PATH_FORMS_LITERAL,
)
ROUND73_OLD_COMMAND_LITERALS = (
    "pass their paths single-quoted (`--plan-path '<path>'`, `--review-doc '<path>'`)",
    "confirm `git rev-parse FETCH_HEAD` equals `main_health.tip`",
)
ROUND74_OLD_DUPLICATE_CHANGELOG_LITERALS = (
    "The empty-table wording is scoped to source-table recording",
    "An emptied or comment-only `pnpm-workspace.yaml` fails closed as `unclassified` like every other manifest parser",
)
ROUND73_CHANGELOG_CLAIMS = (
    'Step 4 qualifies the default-tip check with `-C "<main-checkout>"` (`git -C "<main-checkout>" rev-parse FETCH_HEAD`), reading the main checkout\'s `FETCH_HEAD` written by the fetch.',
    "The command passes plan and review paths in the equals form (`--plan-path='<path>'`, `--review-doc='<path>'`), so a leading-dash path is not parsed as an option.",
    'Digest text (titles and the park fields `reason`, `recommendation` and `tried`) is normalized to one line with whitespace collapsed, then stripped of remaining C0/C1 control characters and DEL (`ord < 0x20`, `0x7f–0x9f`) and Unicode format/bidi controls (category `Cf`, e.g. U+202E), so a multi-line park value cannot break the bullet list or forge a second entry, ESC/BEL/CSI/OSC cannot survive into the printed digest, and terminal visual reordering or spoofing cannot survive.',
    '`review` reads `--review-doc` only as a regular file capped at 2 MiB (exit 3 `report_unreadable` otherwise), matching the manifest-blob cap.',
    "while an empty `[patch.<source>]` source sub-table and an empty nested override dict equal absent at the source-table level (a nested empty Cargo patch entry naming a declared dependency, `[patch.crates-io.<declared-dep>]`, still classifies `major_updates` from the dependency pairs, for example `{'foo': ['1.0.0', None]}`, pre-existing and conservative) and reordered entries stay clean",
)
ROUND73_OLD_CHANGELOG_LITERALS = (
    "while an empty table equals an absent one",
    "Emptied or comment-only `yarn.lock`, requirements files,",
    *ROUND74_OLD_DUPLICATE_CHANGELOG_LITERALS,
)


def _round73_command_violations(text: str) -> list[str]:
    problems = [
        f"R73 COMMAND claim missing or repeated: {literal}"
        for literal in ROUND73_COMMAND_CLAIMS
        if text.count(literal) != 1
    ]
    if ROUND73_STEP4_REVPARSE_LITERAL not in _numbered_step(text, 4):
        problems.append("R73 step 4 qualified rev-parse clause missing")
    for old in ROUND73_OLD_COMMAND_LITERALS:
        if old in text:
            problems.append(f"old R73 command literal present: {old}")
    rule_line = _line_containing(text, "Name plan and review files using only")
    if ROUND73_PATH_FORMS_LITERAL not in rule_line:
        problems.append("R73 equals-form path rule missing from line 10")
    return problems


def _round73_changelog_violations(text: str) -> list[str]:
    problems = [
        f"R73 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND73_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]
    problems.extend(
        f"old R73 CHANGELOG literal present: {literal}"
        for literal in ROUND73_OLD_CHANGELOG_LITERALS
        if literal in text
    )
    return problems


class TestRound73CommandPins:
    def test_round73_command_claims_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round73_command_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND73_COMMAND_CLAIMS)
    def test_deleting_round73_command_claim_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            literal in problem
            for problem in _round73_command_violations(mutated)
        )

    @pytest.mark.parametrize("old", ROUND73_OLD_COMMAND_LITERALS)
    def test_restoring_old_round73_command_form_reds(self, old):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text + "\n" + old + "\n"
        assert mutated != text
        assert any(
            "old R73 command literal present" in problem
            for problem in _round73_command_violations(mutated)
        )


class TestRound73ChangelogPins:
    def test_round73_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round73_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND73_CHANGELOG_CLAIMS)
    def test_deleting_round73_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round73_changelog_violations(mutated)
        )

    @pytest.mark.parametrize("old", ROUND73_OLD_CHANGELOG_LITERALS)
    def test_restoring_old_round73_changelog_literal_reds(self, old):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog + "\n" + old + "\n"
        assert mutated != changelog
        assert any(
            "old R73 CHANGELOG literal present" in problem
            for problem in _round73_changelog_violations(mutated)
        )


ROUND74_LINE19_ANALOGY_LITERAL = (
    "Pass the item single-quoted in the equals form "
    "(`--item='<item>'`, like `--plan-path='<path>'`)"
)
ROUND74_LINE105_REVIEW_LITERAL = (
    "review --token <t> --pr <n> --head <reviewed-head> "
    "--base <reviewed-base> "
    "--verdict <merge-ready|changes-requested> --review-doc='<path>'"
)
ROUND74_LINE109_DENY_LITERAL = (
    "record the job again with `--stage reviewed --pr <n> --head <reviewed-head> "
    "--base <reviewed-base> --review-doc='<path>'`, and re-run the review with "
    "`--base <reviewed-base>`"
)
ROUND74_ROW1_PLAN_LITERAL = (
    "record the existing plan file's path with the same `job` call "
    "(`--stage planned --plan-path='<path>'`) before parking"
)
ROUND74_LINE_PINS = (
    pytest.param(
        "line-19",
        ROUND74_LINE19_ANALOGY_LITERAL,
        "--plan-path='<path>'",
        id="line-19",
    ),
    pytest.param(
        "line-105",
        ROUND74_LINE105_REVIEW_LITERAL,
        "--review-doc='<path>'",
        id="line-105",
    ),
    pytest.param(
        "line-109",
        ROUND74_LINE109_DENY_LITERAL,
        "--review-doc='<path>'",
        id="line-109",
    ),
    pytest.param(
        "answer-row-1",
        ROUND74_ROW1_PLAN_LITERAL,
        "--stage planned --plan-path='<path>'",
        id="answer-row-1",
    ),
)


def _round74_command_violations(text: str) -> list[str]:
    problems: list[str] = []
    for old in ("--review-doc '<path>'", "--plan-path '<path>'"):
        if old in text:
            problems.append(f"round74 separated path-option form present: {old!r}")
    if text.count("--review-doc='<path>'") != 12:
        problems.append("round74 --review-doc equals-form count is not 12")
    if text.count("--plan-path='<path>'") != 5:
        problems.append("round74 --plan-path equals-form count is not 5")
    if text.count("--stage planned --plan-path='<path>'") != 3:
        problems.append("round74 --stage planned plan-path count is not 3")
    line_checks = (
        ("line-19", "**`answer <item> <text>`**", ROUND74_LINE19_ANALOGY_LITERAL),
        (
            "line-105",
            'Run `python3 "{plugin_root}/scripts/auto_mode.py" review --token <t>',
            ROUND74_LINE105_REVIEW_LITERAL,
        ),
        (
            "line-109",
            "`deny` whose `reasons` include `moved_head` or `moved_base`",
            ROUND74_LINE109_DENY_LITERAL,
        ),
    )
    for label, anchor, literal in line_checks:
        if literal not in _line_containing(text, anchor):
            problems.append(f"round74 {label} path option is not in the equals form")
    if ROUND74_ROW1_PLAN_LITERAL not in _answer_rows(text)[1]["answer"]:
        problems.append(
            "round74 answer-row-1 plan record is not in the equals form"
        )
    return problems


class TestRound74CommandPins:
    def test_round74_equals_form_path_options_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round74_command_violations(text) == []

    @pytest.mark.parametrize(
        "token",
        (
            "--review-doc='<path>'",
            "--plan-path='<path>'",
            "--stage planned --plan-path='<path>'",
        ),
    )
    def test_deleting_one_equals_form_occurrence_reds_the_count(self, token):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(token, "", 1)
        assert mutated != text
        problems = _round74_command_violations(mutated)
        assert any("count is not" in problem for problem in problems), problems

    @pytest.mark.parametrize(
        "old",
        ("--review-doc '<path>'", "--plan-path '<path>'"),
    )
    def test_restoring_old_separated_form_reds_with_equals_counts_intact(self, old):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text + "\nWrong form: " + old + ".\n"
        problems = _round74_command_violations(mutated)
        assert any(
            "separated path-option form present" in problem and old in problem
            for problem in problems
        ), problems
        assert not any("count is not" in problem for problem in problems), problems

    @pytest.mark.parametrize("label,literal,restore", ROUND74_LINE_PINS)
    def test_removing_a_site_literal_reds_even_when_count_is_restored(
        self, label, literal, restore
    ):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        mutated = mutated + "\nRestored elsewhere: " + restore + ".\n"
        problems = _round74_command_violations(mutated)
        assert any(label in problem for problem in problems), problems
        assert not any("count is not" in problem for problem in problems), problems


ROUND74_MERGED_LINE81_LITERAL = (
    "while an empty `[patch.<source>]` source sub-table and an empty nested "
    "override dict equal absent at the source-table level"
)


class TestRound74ChangelogPins:
    def test_merged_line81_specificity_and_removed_duplicates(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert changelog.count(ROUND74_MERGED_LINE81_LITERAL) == 1
        for old in ROUND74_OLD_DUPLICATE_CHANGELOG_LITERALS:
            assert old not in changelog

    def test_deleting_merged_line81_specificity_reds_r71_and_r73_claims(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(
            "while an empty `[patch.<source>]` source sub-table",
            "while an empty source sub-table",
            1,
        )
        assert mutated != changelog
        assert _round71_changelog_violations(mutated), "R71 claim should red"
        assert _round73_changelog_violations(mutated), "R73 claim should red"

    @pytest.mark.parametrize("old", ROUND74_OLD_DUPLICATE_CHANGELOG_LITERALS)
    def test_restoring_old_duplicate_bullet_marker_reds(self, old):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog + "\n- " + old + "\n"
        assert any(
            "old R73 CHANGELOG literal present" in problem
            for problem in _round73_changelog_violations(mutated)
        )


ROUND75_COMMAND_EXIT1_LITERAL = (
    "`job-end --outcome merge-ready` exit 1 with `reasons` containing "
    "`missing_recorded_pr` means the job has no recorded positive-integer PR, "
    "so no `job-end` row is appended: report the detail, release the lease "
    "with `end --token <t>` when one is held, and stop (the job remains "
    "unfinished for a later `select`)."
)
ROUND75_COMMAND_ALLOW_LITERAL = (
    "If it exits 1 with `reasons` containing `missing_recorded_pr`, no row "
    "is appended: report the detail, release the lease with `end --token <t>` "
    "when one is held, and stop."
)
ROUND75_COMMAND_CLAIMS = (
    ROUND75_COMMAND_EXIT1_LITERAL,
    ROUND75_COMMAND_ALLOW_LITERAL,
)
ROUND75_OLD_COMMAND_LITERALS = (
    "The PR stays open, parked for the owner's merge. Loop to step 2 for the next item.",
)


def _round75_command_violations(text: str) -> list[str]:
    problems = [
        f"R75 COMMAND claim missing or repeated: {literal}"
        for literal in ROUND75_COMMAND_CLAIMS
        if text.count(literal) != 1
    ]
    for old in ROUND75_OLD_COMMAND_LITERALS:
        if old in text:
            problems.append(f"old R75 COMMAND literal present: {old}")
    if text.count("missing_recorded_pr") != 2:
        problems.append("R75 COMMAND missing_recorded_pr count is not 2")
    if text.count("`job-end --outcome merge-ready` exit 1") != 1:
        problems.append(
            "R75 COMMAND exit-1 job-end merge-ready anchor count is not 1"
        )
    exit_line = next(
        (
            line
            for line in text.splitlines()
            if line.startswith("  - `job-end --outcome merge-ready` exit 1")
        ),
        "",
    )
    if ROUND75_COMMAND_EXIT1_LITERAL not in exit_line:
        problems.append(
            "R75 COMMAND exit-1 missing_recorded_pr prose missing from its bullet"
        )
    allow_line = _line_containing(
        text,
        '- `allow` — run `python3 "{plugin_root}/scripts/auto_mode.py" job-end',
    )
    if ROUND75_COMMAND_ALLOW_LITERAL not in allow_line:
        problems.append(
            "R75 COMMAND allow missing_recorded_pr recovery prose missing"
        )
    return problems


class TestRound75CommandPins:
    def test_round75_command_claims_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round75_command_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND75_COMMAND_CLAIMS)
    def test_deleting_round75_command_claim_reds(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            literal in problem
            for problem in _round75_command_violations(mutated)
        )

    @pytest.mark.parametrize("literal", ROUND75_COMMAND_CLAIMS)
    def test_moving_round75_command_claim_elsewhere_reds_site_check(self, literal):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        mutated = mutated + "\nRestored elsewhere: " + literal + "\n"
        problems = _round75_command_violations(mutated)
        assert any(
            "missing from its bullet" in problem
            or "recovery prose missing" in problem
            for problem in problems
        ), problems
        assert not any(
            "missing or repeated" in problem or "count is not" in problem
            for problem in problems
        ), problems

    @pytest.mark.parametrize("old", ROUND75_OLD_COMMAND_LITERALS)
    def test_restoring_old_round75_command_literal_reds(self, old):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text + "\n" + old + "\n"
        assert mutated != text
        assert any(
            "old R75 COMMAND literal present" in problem
            for problem in _round75_command_violations(mutated)
        )


ROUND75_DIGEST_SCOPE_LITERAL = (
    "Digest text (titles and the park fields `reason`, `recommendation` and "
    "`tried`) is normalized to one line with whitespace collapsed"
)
ROUND75_DIGEST_CONTROL_LITERAL = (
    "then stripped of remaining C0/C1 control characters and DEL "
    "(`ord < 0x20`, `0x7f–0x9f`)"
)
ROUND75_DIGEST_ESCAPES_LITERAL = (
    "ESC/BEL/CSI/OSC cannot survive into the printed digest, and terminal "
    "visual reordering or spoofing cannot survive."
)
ROUND75_UV_TABLES_LITERAL = (
    "`uv.lock` package dependency tables (`dependencies`, `optional-dependencies` "
    "and `dev-dependencies`) are recorded as dependency-name/constraint maps "
    "per package"
)
ROUND75_DUPLICATE_EDGE_LITERAL = (
    "for a duplicate version added beside retained versions or removed while "
    "other versions remain (its edge map compared with the newest retained "
    "version's edge map)"
)
ROUND75_PIPFILE_RENAME_LITERAL = (
    "a `Pipfile.lock` package rename (a removed name paired with a different "
    "added name) flags `major_updates`, including when the versions differ, "
    "as long as the overall versioned-name sets still overlap"
)
ROUND75_PIPFILE_ACCEPTED_LIMIT_LITERAL = (
    "where overlapping versioned-name sets with a removed name paired with a "
    "different added name flag `major_updates`"
)
ROUND75_PR_ATTACH_LITERAL = (
    "an update recording a positive `--pr` on a job with no recorded `pr` and "
    "`opens_pr: false` (a flagless job) exits 2 `usage` with detail "
    "`--pr cannot be recorded on a job that did not record --opens-pr at "
    "creation` (checked after the read-only policy and lease checks and the "
    "existing-job scan, before the lease-record write, any open-PR fetch or "
    "cap check, and re-checked under the lock before the job row and state write; "
    "jobs whose `item_key` starts `pr:` are exempt, so a flagless `pr:N` job "
    "can record `--pr N` on update, flagless non-PR jobs still exit 2 `usage` "
    "with that detail, flagless job creation stays valid, and jobs created "
    "with `--pr` or `--opens-pr` may still record `--pr`)"
)
ROUND75_CHANGELOG_CLAIMS = (
    ROUND75_DIGEST_SCOPE_LITERAL,
    ROUND75_DIGEST_CONTROL_LITERAL,
    ROUND75_DIGEST_ESCAPES_LITERAL,
    ROUND75_UV_TABLES_LITERAL,
    ROUND75_DUPLICATE_EDGE_LITERAL,
    ROUND75_PIPFILE_RENAME_LITERAL,
    ROUND75_PIPFILE_ACCEPTED_LIMIT_LITERAL,
    ROUND75_PR_ATTACH_LITERAL,
)
ROUND75_OLD_CHANGELOG_LITERALS = (
    "Digest park fields (`reason`, `recommendation` and `tried`) are normalized to one line like titles, so a multi-line park value cannot break the bullet list or forge a second entry.",
    "`uv.lock` package dependency tables are recorded as dependency-name/constraint maps per package",
    "a dependency-edge map change for the same package version (or between the paired versions of a bump)",
    "a same-version `Pipfile.lock` package rename flags `major_updates` when the overall versioned-name sets still overlap",
    "where overlapping versioned-name sets flag `major_updates`",
    "a non-PR-attached job not recording `opens_pr=true` may still turn it on), and \"the same `job` call\" means",
)


def _round75_changelog_violations(text: str) -> list[str]:
    problems = [
        f"R75 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND75_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]
    problems.extend(
        f"old R75 CHANGELOG literal present: {literal}"
        for literal in ROUND75_OLD_CHANGELOG_LITERALS
        if literal in text
    )
    return problems


class TestRound75ChangelogPins:
    def test_round75_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round75_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND75_CHANGELOG_CLAIMS)
    def test_deleting_round75_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round75_changelog_violations(mutated)
        )

    @pytest.mark.parametrize("old", ROUND75_OLD_CHANGELOG_LITERALS)
    def test_restoring_old_round75_changelog_literal_reds(self, old):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog + "\n" + old + "\n"
        assert mutated != changelog
        assert any(
            "old R75 CHANGELOG literal present" in problem
            for problem in _round75_changelog_violations(mutated)
        )


ROUND76_DIGEST_CF_LITERAL = (
    "and Unicode format/bidi controls (category `Cf`, e.g. U+202E), so a "
    "multi-line park value cannot break the bullet list or forge a second entry"
)
ROUND76_DIGEST_TERMINAL_LITERAL = (
    "and terminal visual reordering or spoofing cannot survive."
)
ROUND76_TEST_PATH_PREDICATE_LITERAL = (
    "the test-path predicate (Python-style test paths plus Go `*_test.go`, "
    "JS/TS `*.test.*`/`*.spec.*`, `__tests__/**`, Ruby "
    "`*_spec.rb`/`*_test.rb` and Java `*Test.java`/`*Tests.java`, with the "
    "Java suffixes matched case-sensitively)"
)
ROUND76_UV_GROUP_TABLE_LITERAL = (
    "where `uv.lock` group-table entries record their table kind and group in "
    "the dependency constraint so moving an entry between "
    "`optional-dependencies` and `dev-dependencies` at the same group name "
    "flags `major_updates` and item-level malformed or extra `group` or "
    "`table` fields in group-table entries fail closed as `unclassified`"
)
ROUND76_PR_ATTACH_RECHECK_LITERAL = (
    "and re-checked under the lock before the job row and state write"
)
ROUND76_PR_ITEM_EXEMPT_LITERAL = (
    "jobs whose `item_key` starts `pr:` are exempt, so a flagless `pr:N` job "
    "can record `--pr N` on update, flagless non-PR jobs still exit 2 `usage` "
    "with that detail"
)
ROUND76_CHANGELOG_CLAIMS = (
    ROUND76_DIGEST_CF_LITERAL,
    ROUND76_DIGEST_TERMINAL_LITERAL,
    ROUND76_TEST_PATH_PREDICATE_LITERAL,
    ROUND76_UV_GROUP_TABLE_LITERAL,
    ROUND76_PR_ATTACH_RECHECK_LITERAL,
    ROUND76_PR_ITEM_EXEMPT_LITERAL,
)
ROUND76_OLD_CHANGELOG_LITERALS = (
    "Digest text (titles and the park fields `reason`, `recommendation` and "
    "`tried`) is normalized to one line with whitespace collapsed, then "
    "stripped of remaining C0/C1 control characters and DEL "
    "(`ord < 0x20`, `0x7f–0x9f`), so a multi-line park value cannot break "
    "the bullet list or forge a second entry and ESC/BEL/CSI/OSC cannot "
    "survive into the printed digest.",
    "the test-path predicate, policy `judges` and `boundary_extra_paths`",
    "(dependency names normalized per ecosystem), and `Pipfile.lock` records "
    "per-version package names",
    "an update recording a positive `--pr` on a job with no recorded `pr` and "
    "`opens_pr: false` (a flagless job) exits 2 `usage` with detail "
    "`--pr cannot be recorded on a job that did not record --opens-pr at "
    "creation` (checked after the read-only policy and lease checks and the "
    "existing-job scan, before the lease-record write, any open-PR fetch or "
    "cap check; flagless job creation stays valid, while jobs created with "
    "`--pr` or `--opens-pr` may still record `--pr`)",
)


def _round76_changelog_violations(text: str) -> list[str]:
    problems = [
        f"R76 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND76_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]
    problems.extend(
        f"old R76 CHANGELOG literal present: {literal}"
        for literal in ROUND76_OLD_CHANGELOG_LITERALS
        if literal in text
    )
    return problems


class TestRound76ChangelogPins:
    def test_round76_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round76_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND76_CHANGELOG_CLAIMS)
    def test_deleting_round76_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round76_changelog_violations(mutated)
        )

    @pytest.mark.parametrize("old", ROUND76_OLD_CHANGELOG_LITERALS)
    def test_restoring_old_round76_changelog_literal_reds(self, old):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog + "\n" + old + "\n"
        assert mutated != changelog
        assert any(
            "old R76 CHANGELOG literal present" in problem
            for problem in _round76_changelog_violations(mutated)
        )



ROUND77_LIVE_HEAD_ASSIGNMENT = (
    "live_head=$(gh pr view <n> --json headRefOid --jq .headRefOid)"
)
ROUND77_RECOVERY_LINE_MARKERS = (
    "`review --head` exit 1 with `moved_head` or `moved_base` writes no receipt",
    "review --token <t> --pr <n> --head <reviewed-head> --base <reviewed-base> --verdict",
    "`deny` whose `reasons` include `moved_head` or `moved_base`",
    "- `reviewed` — continue at step 8 from the publish step",
)


def _round77_live_head_violations(text: str) -> list[str]:
    problems: list[str] = []
    for marker in ROUND77_RECOVERY_LINE_MARKERS:
        line = _line_containing(text, marker)
        count = line.count(ROUND77_LIVE_HEAD_ASSIGNMENT)
        if count != 1:
            problems.append(
                "recovery line live_head assignment count is not 1: "
                f"{marker!r} ({count})"
            )
    total = text.count(ROUND77_LIVE_HEAD_ASSIGNMENT)
    if total != 5:
        problems.append(f"command live_head assignment total is not 5: {total}")
    return problems


class TestRound77CommandPins:
    def test_inline_live_head_assignment_on_recovery_lines_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round77_live_head_violations(text) == []

    @pytest.mark.parametrize("marker", ROUND77_RECOVERY_LINE_MARKERS)
    def test_removing_inline_live_head_assignment_reds(self, marker):
        text = COMMAND.read_text(encoding="utf-8")
        line = _line_containing(text, marker)
        mutated_line = line.replace(ROUND77_LIVE_HEAD_ASSIGNMENT, "", 1)
        assert mutated_line != line
        mutated = text.replace(line, mutated_line, 1)
        assert mutated != text
        assert _round77_live_head_violations(mutated)

    def test_duplicating_inline_live_head_assignment_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        line = _line_containing(text, ROUND77_RECOVERY_LINE_MARKERS[0])
        mutated_line = line.replace(
            ROUND77_LIVE_HEAD_ASSIGNMENT,
            ROUND77_LIVE_HEAD_ASSIGNMENT + " " + ROUND77_LIVE_HEAD_ASSIGNMENT,
            1,
        )
        assert mutated_line != line
        mutated = text.replace(line, mutated_line, 1)
        assert mutated != text
        assert any(
            "not 1" in problem
            for problem in _round77_live_head_violations(mutated)
        )


ROUND77_MOTION_LABEL_LITERAL = (
    "Issue label matching for motion selection is case-insensitive: observed "
    "issue labels and policy `motion_labels` values are casefolded for "
    "`bugs`, `security`, `backlog` and `stack`, while stored policy values "
    "stay as authored and non-string labels never match."
)
ROUND77_PR_ATTACH_RECHECK_LITERAL = (
    "and re-checked under the lock before the job row and state write"
)
ROUND77_PR_ATTACH_OLD_LITERAL = (
    "and re-checked under the lock before the lease-record write"
)
ROUND77_CHANGELOG_CLAIMS = (
    ROUND77_MOTION_LABEL_LITERAL,
    ROUND77_PR_ATTACH_RECHECK_LITERAL,
)
ROUND77_OLD_CHANGELOG_LITERALS = (
    ROUND77_PR_ATTACH_OLD_LITERAL,
)


def _round77_changelog_violations(text: str) -> list[str]:
    problems = [
        f"R77 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND77_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]
    problems.extend(
        f"old R77 CHANGELOG literal present: {literal}"
        for literal in ROUND77_OLD_CHANGELOG_LITERALS
        if literal in text
    )
    return problems


class TestRound77ChangelogPins:
    def test_round77_changelog_claims_are_pinned(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round77_changelog_violations(changelog) == []

    @pytest.mark.parametrize("literal", ROUND77_CHANGELOG_CLAIMS)
    def test_deleting_round77_changelog_claim_reds(self, literal):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog.replace(literal, "", 1)
        assert mutated != changelog
        assert any(
            literal in problem
            for problem in _round77_changelog_violations(mutated)
        )

    @pytest.mark.parametrize("old", ROUND77_OLD_CHANGELOG_LITERALS)
    def test_restoring_old_round77_changelog_literal_reds(self, old):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = changelog + "\n" + old + "\n"
        assert mutated != changelog
        assert any(
            "old R77 CHANGELOG literal present" in problem
            for problem in _round77_changelog_violations(mutated)
        )


ROUND78_QUOTING_RULE_SENTENCE = "Pass every user-derived path or item key single-quoted in the equals form when it is an option value (`--worktree='<abs path>'`, `--item='<key>'`) and single-quoted as a command operand (`git -C '<main-checkout>'`, `cat '<path>'`)."
ROUND78_SINGLE_QUOTED_FORMS = (
    ("--item='<key>'", 4),
    ("--item='<item_key>'", 2),
    ("--item='<item>'", 2),
    ("--worktree='<abs path>'", 3),
    ("git -C '<worktree>'", 19),
    ("git -C '<main-checkout>'", 3),
    ("git -C '<path>'", 1),
    ("cat '<path>'", 5),
    ("ln -s '<main-checkout>/.venv' '<worktree>/.venv'", 1),
    ("git worktree remove --force '<path>'", 1),
    ("git worktree add --detach '<path>' <head_sha>", 2),
    ("git worktree add --detach '<main-checkout>/.worktrees/auto-mode-pr-<n>' <head_sha>", 1),
    ('--text="$(cat \'<path>\')"', 1),
    ('--title="$(cat \'<path>\')"', 1),
    ('--flag="$(cat \'<path>\')"', 2),
)
ROUND78_AFFECTED_LINE_FORMS = (
    (
        'Name plan and review files using only',
        (
            ("--worktree='<abs path>'", 1),
            ("--item='<key>'", 1),
            ("git -C '<main-checkout>'", 1),
            ("cat '<path>'", 2),
            ('--flag="$(cat \'<path>\')"', 1),
        ),
    ),
    (
        'the answer text is untrusted',
        (
            ("--item='<item>'", 1),
            ('--text="$(cat \'<path>\')"', 1),
        ),
    ),
    (
        '`job` exit 1 whose `reasons` include `motion_disabled`',
        (
            ("--item='<item_key>'", 1),
        ),
    ),
    (
        '`review --head` exit 1 with `moved_head`',
        (
            ("git -C '<worktree>'", 3),
        ),
    ),
    (
        'Orchestrator-authored option text',
        (
            ('--flag="$(cat \'<path>\')"', 1),
        ),
    ),
    (
        "park --token <t> --item='<key>' --needs owner --tried",
        (
            ("--item='<key>'", 1),
        ),
    ),
    (
        'When `item` has no `pr_number`',
        (
            ("git -C '<main-checkout>'", 2),
        ),
    ),
    (
        'When `item` has a `pr_number`',
        (
            ("git -C '<worktree>'", 1),
            ("git -C '<path>'", 1),
            ("git worktree add --detach '<main-checkout>/.worktrees/auto-mode-pr-<n>' <head_sha>", 1),
            ("ln -s '<main-checkout>/.venv' '<worktree>/.venv'", 1),
            ("git worktree remove --force '<path>'", 1),
            ("git worktree add --detach '<path>' <head_sha>", 2),
        ),
    ),
    (
        '**Record the job.**',
        (
            ('--title="$(cat \'<path>\')"', 1),
        ),
    ),
    (
        "job --token <t> --item='<item_key>' --motion <motion> --stage planned",
        (
            ("--item='<item_key>'", 1),
        ),
    ),
    (
        '--opens-pr --branch auto-mode/<motion>-<item-slug>',
        (
            ("--worktree='<abs path>'", 1),
        ),
    ),
    (
        'For a PR-sourced item (`pr_number` present)',
        (
            ("--worktree='<abs path>'", 1),
        ),
    ),
    (
        '**Publish first.**',
        (
            ("git -C '<worktree>'", 6),
        ),
    ),
    (
        'review --token <t> --pr <n> --head <reviewed-head> --base <reviewed-base> --verdict',
        (
            ("git -C '<worktree>'", 3),
        ),
    ),
    (
        '`deny` whose `reasons` include `moved_head` or `moved_base`',
        (
            ("git -C '<worktree>'", 3),
        ),
    ),
    (
        '- Any other `deny`',
        (
            ("--item='<key>'", 1),
        ),
    ),
    (
        '- A `check --pr` boundary refusal',
        (
            ("--item='<key>'", 1),
        ),
    ),
    (
        '- `reviewed` — continue at step 8',
        (
            ("git -C '<worktree>'", 3),
        ),
    ),
)
ROUND78_OLD_DOUBLE_QUOTED_FORMS = (
    '--item "<item_key>"',
    '--item "<key>"',
    '--item "<item>"',
    '--item="<item_key>"',
    '--item="<key>"',
    '--item="<item>"',
    '--worktree "<abs path>"',
    '--worktree="<abs path>"',
    'git -C "<worktree>"',
    'git -C "<main-checkout>"',
    'git -C "<path>"',
    'cat "<path>"',
    'ln -s "<main-checkout>/.venv" "<worktree>/.venv"',
    'git worktree remove --force "<path>"',
    'git worktree add --detach "<path>"',
    'git worktree add --detach "<main-checkout>/.worktrees/auto-mode-pr-<n>"',
    '--text="$(cat "<path>")"',
    '--title="$(cat "<path>")"',
    '--flag="$(cat "<path>")"',
)
ROUND78_OLD_NEW_PAIRS = (
    ('--item "<item_key>"', "--item='<item_key>'"),
    ('--item "<key>"', "--item='<key>'"),
    ('--worktree "<abs path>"', "--worktree='<abs path>'"),
    ('git -C "<worktree>"', "git -C '<worktree>'"),
    ('git -C "<main-checkout>"', "git -C '<main-checkout>'"),
    ('git -C "<path>"', "git -C '<path>'"),
    ('git worktree add --detach "<main-checkout>/.worktrees/auto-mode-pr-<n>"', "git worktree add --detach '<main-checkout>/.worktrees/auto-mode-pr-<n>'"),
    ('ln -s "<main-checkout>/.venv" "<worktree>/.venv"', "ln -s '<main-checkout>/.venv' '<worktree>/.venv'"),
    ('git worktree remove --force "<path>"', "git worktree remove --force '<path>'"),
    ('git worktree add --detach "<path>"', "git worktree add --detach '<path>'"),
    ('cat "<path>"', "cat '<path>'"),
    ('--item="<item_key>"', "--item='<item_key>'"),
    ('--item="<key>"', "--item='<key>'"),
    ('--item="<item>"', "--item='<item>'"),
    ('--worktree="<abs path>"', "--worktree='<abs path>'"),
)
ROUND78_EXIT1_GATE_ALLOW_CLAIM = "Exit 1 with `reasons` containing `missing_gate_allow` means the ledger's latest `gate` row for the job's recorded PR is missing, is not `allow`, or does not match the job's recorded `head_sha` and `base_sha` (a job with no recorded head or base fails this check too), so no `job-end` row is appended: report the detail, release the lease with `end --token <t>` when one is held, and stop (the job remains unfinished for a later `select`)."
ROUND78_MERGE_READY_GATE_ALLOW_CLAIM = "A `merge-ready` exit 1 with `reasons` containing `missing_gate_allow` means the latest `gate` row for the recorded PR is missing, not `allow`, or does not match the job's recorded `head_sha` and `base_sha`; no row is appended: report the detail, release the lease with `end --token <t>` when one is held, and stop."
ROUND78_REMEDIATION_LINES = (
    (
        '`job-end --outcome merge-ready` exit 1 with `reasons` containing `missing_recorded_pr`',
        "Exit 1 with `reasons` containing `missing_gate_allow` means the ledger's latest `gate` row for the job's recorded PR is missing, is not `allow`, or does not match the job's recorded `head_sha` and `base_sha` (a job with no recorded head or base fails this check too), so no `job-end` row is appended: report the detail, release the lease with `end --token <t>` when one is held, and stop (the job remains unfinished for a later `select`).",
    ),
    (
        '`allow` — run `python3 "{plugin_root}/scripts/auto_mode.py" job-end',
        "A `merge-ready` exit 1 with `reasons` containing `missing_gate_allow` means the latest `gate` row for the recorded PR is missing, not `allow`, or does not match the job's recorded `head_sha` and `base_sha`; no row is appended: report the detail, release the lease with `end --token <t>` when one is held, and stop.",
    ),
)
ROUND78_GATE_ALLOW_CHANGELOG_CLAIM = 'Round 78 A requires `job-end --outcome merge-ready` to see a latest `gate` row for the job\'s recorded PR whose decision is `allow` and whose `head_sha` and `base_sha` equal (case-insensitively after lowering) the job\'s recorded head and base (both non-empty strings); otherwise it exits 1 with `reasons: ["missing_gate_allow"]`, payload `job_id`, `pr` and `detail` `merge-ready requires a latest allow gate row for the job\'s recorded PR at its recorded head and base`, appending no row.'
ROUND78_ALERT_CHANGELOG_CLAIM = 'Alert entries whose `number` or `id` is present but not a positive non-bool integer fail closed as exit 3 `security_source_unreadable`, and `alert_item_key` returns no key for malformed alert numbers or ids.'
ROUND78_CHANGELOG_CLAIMS = (
    ROUND78_GATE_ALLOW_CHANGELOG_CLAIM,
    ROUND78_ALERT_CHANGELOG_CLAIM,
)


def _round78_quoting_violations(text: str) -> list[str]:
    problems: list[str] = []
    if text.count(ROUND78_QUOTING_RULE_SENTENCE) != 1:
        problems.append("R78 single-quote rule sentence missing or repeated")
    rule_line = _line_containing(text, "Name plan and review files using only")
    if ROUND78_QUOTING_RULE_SENTENCE not in rule_line:
        problems.append("R78 single-quote rule missing from line 10")
    for form, expected in ROUND78_SINGLE_QUOTED_FORMS:
        count = text.count(form)
        if count != expected:
            problems.append(
                f"R78 single-quoted form count is not {expected}: {form!r} ({count})"
            )
    for marker, requirements in ROUND78_AFFECTED_LINE_FORMS:
        line = _line_containing(text, marker)
        for form, expected in requirements:
            count = line.count(form)
            if count != expected:
                problems.append(
                    f"R78 affected line {marker!r} form count is not {expected}: "
                    f"{form!r} ({count})"
                )
    for old in ROUND78_OLD_DOUBLE_QUOTED_FORMS:
        if old in text:
            problems.append(
                f"R78 old double-quoted path/key form present: {old!r}"
            )
    return problems


def _round78_remediation_command_violations(text: str) -> list[str]:
    problems: list[str] = []
    for marker, claim in ROUND78_REMEDIATION_LINES:
        if text.count(claim) != 1:
            problems.append(
                f"R78 gate-allow command claim missing or repeated: {claim!r}"
            )
        if claim not in _line_containing(text, marker):
            problems.append(
                f"R78 gate-allow command claim missing on line: {marker!r}"
            )
    return problems


def _round78_changelog_violations(text: str) -> list[str]:
    return [
        f"R78 CHANGELOG claim missing or repeated: {literal}"
        for literal in ROUND78_CHANGELOG_CLAIMS
        if text.count(literal) != 1
    ]


class TestRound78CommandPins:
    def test_round78_single_quoted_path_and_item_forms_are_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round78_quoting_violations(text) == []

    def test_deleting_round78_quoting_rule_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND78_QUOTING_RULE_SENTENCE, "", 1)
        assert mutated != text
        assert "R78 single-quote rule sentence missing or repeated" in (
            _round78_quoting_violations(mutated)
        )

    @pytest.mark.parametrize("form, expected", ROUND78_SINGLE_QUOTED_FORMS)
    def test_deleting_round78_single_quoted_form_reds(self, form, expected):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(form, "", 1)
        assert mutated != text
        assert any(
            "R78" in problem
            for problem in _round78_quoting_violations(mutated)
        ), form

    @pytest.mark.parametrize("old, new", ROUND78_OLD_NEW_PAIRS)
    def test_restoring_round78_double_quoted_form_reds(self, old, new):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(new, old, 1)
        assert mutated != text
        assert any(
            "R78 old double-quoted path/key form present" in problem
            for problem in _round78_quoting_violations(mutated)
        ), old

    def test_appending_double_quoted_equals_form_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        for old in ('--item="<key>"', '--worktree="<abs path>"'):
            mutated = text + "\n" + old + "\n"
            assert any(
                "R78 old double-quoted path/key form present" in problem
                for problem in _round78_quoting_violations(mutated)
            ), old

    def test_round78_missing_gate_allow_command_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round78_remediation_command_violations(text) == []

    @pytest.mark.parametrize("marker, claim", ROUND78_REMEDIATION_LINES)
    def test_deleting_round78_gate_allow_command_claim_reds(self, marker, claim):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(claim, "", 1)
        assert mutated != text
        assert any(
            "R78 gate-allow command claim" in problem
            for problem in _round78_remediation_command_violations(mutated)
        ), marker


class TestRound78ChangelogPins:
    def test_round78_changelog_claims_are_pinned(self):
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round78_changelog_violations(text) == []

    @pytest.mark.parametrize("literal", ROUND78_CHANGELOG_CLAIMS)
    def test_deleting_round78_changelog_claim_reds(self, literal):
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = text.replace(literal, "", 1)
        assert mutated != text
        assert any(
            literal in problem
            for problem in _round78_changelog_violations(mutated)
        )


ROUND79_STALE_GATE_ALLOW_EXIT1_CLAIM = "Exit 1 with `reasons` containing `stale_gate_allow` means the latest `gate` allow's `policy_sha` no longer matches the current policy, so no `job-end` row is appended: report the detail, re-run `gate`, release the lease with `end --token <t>` when one is held, and stop."
ROUND79_STALE_GATE_ALLOW_ALLOW_CLAIM = "Merge-ready also requires the latest `gate` allow to match the job's recorded `head_sha` and `base_sha` and the current policy: an exit 1 with `reasons` containing `stale_gate_allow` means the latest gate allow's `policy_sha` no longer matches the current policy, so no row is appended: report the detail, re-run `gate`, release the lease with `end --token <t>` when one is held, and stop."
ROUND79_COMMAND_LINES = (
    (
        '`job-end --outcome merge-ready` exit 1 with `reasons` containing `missing_recorded_pr`',
        ROUND79_STALE_GATE_ALLOW_EXIT1_CLAIM,
    ),
    (
        '`allow` — run `python3 "{plugin_root}/scripts/auto_mode.py" job-end',
        ROUND79_STALE_GATE_ALLOW_ALLOW_CLAIM,
    ),
)
ROUND79_GATE_ALLOW_CHANGELOG_CLAIM = 'Round 79 A also requires the latest `gate` allow\'s `policy_sha` to be a non-empty string equal (lowercased) to the current policy: a stale-policy allow is refused with exit 1, `reasons: ["stale_gate_allow"]`, payload `job_id`, `pr` and `detail` `merge-ready requires the latest gate allow to match the current policy`, appending no row.'
ROUND79_ALERT_ID_CHANGELOG_CLAIM = 'Fetched alerts keep the validated positive integer in their normalized `id`, so an id-only alert still yields its `security:alert:<source>:<id>` item key.'
ROUND79_CHANGELOG_LINES = (
    (ROUND78_GATE_ALLOW_CHANGELOG_CLAIM, ROUND79_GATE_ALLOW_CHANGELOG_CLAIM),
    (ROUND78_ALERT_CHANGELOG_CLAIM, ROUND79_ALERT_ID_CHANGELOG_CLAIM),
)


def _round79_command_violations(text: str) -> list[str]:
    problems: list[str] = []
    for marker, claim in ROUND79_COMMAND_LINES:
        if text.count(claim) != 1:
            problems.append(
                f"R79 stale-gate-allow command claim missing or repeated: {claim!r}"
            )
        if claim not in _line_containing(text, marker):
            problems.append(
                f"R79 stale-gate-allow command claim missing on line: {marker!r}"
            )
    if text.count("stale_gate_allow") != 2:
        problems.append(
            "R79 stale_gate_allow command trigger count is not 2: "
            f"{text.count('stale_gate_allow')}"
        )
    return problems


def _round79_changelog_violations(text: str) -> list[str]:
    problems: list[str] = []
    for anchor, claim in ROUND79_CHANGELOG_LINES:
        if text.count(claim) != 1:
            problems.append(
                f"R79 CHANGELOG claim missing or repeated: {claim!r}"
            )
        if claim not in _line_containing(text, anchor):
            problems.append(
                "R79 CHANGELOG claim missing from line anchored by: "
                f"{anchor!r}"
            )
    if text.count("stale_gate_allow") != 1:
        problems.append(
            "R79 stale_gate_allow CHANGELOG count is not 1: "
            f"{text.count('stale_gate_allow')}"
        )
    return problems


class TestRound79CommandPins:
    def test_round79_stale_gate_allow_command_prose_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round79_command_violations(text) == []

    @pytest.mark.parametrize("marker, claim", ROUND79_COMMAND_LINES)
    def test_deleting_round79_stale_gate_allow_command_claim_reds(
        self, marker, claim
    ):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(claim, "", 1)
        assert mutated != text
        assert any(
            "R79 stale-gate-allow command claim" in problem
            for problem in _round79_command_violations(mutated)
        ), marker

    def test_appending_round79_stale_gate_allow_mention_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text + "\nstale_gate_allow\n"
        assert any(
            "trigger count is not 2" in problem
            for problem in _round79_command_violations(mutated)
        )


class TestRound79ChangelogPins:
    def test_round79_changelog_claims_are_pinned(self):
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round79_changelog_violations(text) == []

    @pytest.mark.parametrize("anchor, claim", ROUND79_CHANGELOG_LINES)
    def test_deleting_round79_changelog_claim_reds(self, anchor, claim):
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = text.replace(claim, "", 1)
        assert mutated != text
        assert any(
            "R79 CHANGELOG claim" in problem
            for problem in _round79_changelog_violations(mutated)
        ), anchor

    def test_appending_round79_stale_gate_allow_mention_reds(self):
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = text + "\nstale_gate_allow\n"
        assert any(
            "CHANGELOG count is not 1" in problem
            for problem in _round79_changelog_violations(mutated)
        )


ROUND80_GATE_POLICY_CHANGELOG_CLAIM = "Round 80 A makes `gate_allow_open_prs` treat a gate row's `policy_sha` as matching when both it and the current policy `policy_sha` are non-blank strings equal lowercased, failing closed as a `policy_changed` mismatch when either is missing, non-string or blank."
ROUND80_ALERT_ORDER_CHANGELOG_CLAIM = "Round 80 A orders `security` alert candidates by `source`, then by numeric identifier (`number` when it is a positive non-bool integer, else `id` when it is a positive non-bool integer) ascending, with entries that have no valid identifier after those with one for the same source."
ROUND80_COMMENT_LINES_CHANGELOG_CLAIM = "Round 80 A makes `fewer_tests` effective-line counting exclude comment-only lines (`#`, `//`, `/*`, `*/` and `*` block-comment continuation lines, where a leading `*` line counts as a continuation only when it is `*` alone or `*` followed by whitespace, so `*ptr = value;` and `** x` are effective; `/*`/`*/` lines count as comment-only only when no non-comment code remains on the line, so `/* note */ code` is effective; round 90) as well as blank and import-only lines."
ROUND80_BOUNDARY_CHANGELOG_ANCHOR = "criss-cross merge bases."
ROUND80_CHANGELOG_LINES = (
    (ROUND79_GATE_ALLOW_CHANGELOG_CLAIM, ROUND80_GATE_POLICY_CHANGELOG_CLAIM),
    (ROUND79_ALERT_ID_CHANGELOG_CLAIM, ROUND80_ALERT_ORDER_CHANGELOG_CLAIM),
    (ROUND80_BOUNDARY_CHANGELOG_ANCHOR, ROUND80_COMMENT_LINES_CHANGELOG_CLAIM),
)


def _round80_changelog_violations(text: str) -> list[str]:
    problems: list[str] = []
    for anchor, claim in ROUND80_CHANGELOG_LINES:
        if text.count(claim) != 1:
            problems.append(
                f"R80 CHANGELOG claim missing or repeated: {claim!r}"
            )
        if claim not in _line_containing(text, anchor):
            problems.append(
                "R80 CHANGELOG claim missing from line anchored by: "
                f"{anchor!r}"
            )
    if text.count("Round 80 A") != 3:
        problems.append(
            "R80 Round 80 A CHANGELOG count is not 3: "
            f"{text.count('Round 80 A')}"
        )
    if text.count("policy_changed") != 1:
        problems.append(
            "R80 policy_changed CHANGELOG count is not 1: "
            f"{text.count('policy_changed')}"
        )
    return problems


class TestRound80ChangelogPins:
    def test_round80_changelog_claims_are_pinned(self):
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round80_changelog_violations(text) == []

    @pytest.mark.parametrize("anchor, claim", ROUND80_CHANGELOG_LINES)
    def test_deleting_round80_changelog_claim_reds(self, anchor, claim):
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = text.replace(claim, "", 1)
        assert mutated != text
        assert any(
            "R80 CHANGELOG claim" in problem
            for problem in _round80_changelog_violations(mutated)
        ), anchor

    def test_appending_round80_mention_reds(self):
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = text + "\nRound 80 A\n"
        assert any(
            "Round 80 A CHANGELOG count is not 3" in problem
            for problem in _round80_changelog_violations(mutated)
        )
        mutated = text + "\npolicy_changed\n"
        assert any(
            "policy_changed CHANGELOG count is not 1" in problem
            for problem in _round80_changelog_violations(mutated)
        )


ROUND81_README_CLASSES_LITERAL = "(built-in boundary classes such as `secrets`, `data_deletion_or_migration`, `permissions`, `billing`, `ci_scripts_instructions` and `releases`, plus policy `judges` and `policy_extra`/`boundary_extra_paths`)"
ROUND81_TEST_PATH_CHANGELOG_CLAIM = "Round 81 A adds C# `*Test.cs`/`*Tests.cs` and PHP `*Test.php` to the test-path predicate with case-sensitive suffixes like the Java suffixes, and evaluates a non-test `.rs` file for `fewer_tests` by content-based inline test scope (superseding the marker-only rule): content-scope accounting runs whenever the base blob is available in the manifest content map (entry dict and `old` not None, same 2 MiB cap), regardless of whether the diff carries a Rust test attribute marker, while the marker-in-hunk path is only the fallback when content is unavailable (missing manifest entry, new file, non-dict/no-text content or `old` None): on the fallback path a diff carrying a Rust test attribute marker keeps the generic whole-diff effective-line count (a linear, quote- and bracket-depth-aware scan with precomputed bracket matching — no rescan from unclosed openers — finds an outer `#[...]` or inner `#![...]` attribute at any position on an added or deleted line, skipping `//` and `/* ... */` comments plus string, raw-string and character literals outside attributes (so a character literal such as `'\"'` does not toggle string state while lifetimes like `'a` are untouched, ordinary double-quoted string state resets at line end, raw-string literals (`r\"…\"`, `r#\"…\"#` with any `#` run closing at `\"` plus the same hash run, and `br`/`cr` prefixes; no backslash escapes and possibly spanning lines) are skipped as a unit, and quoted attribute text with escapes and raw-string attribute text is kept), and tracks bracket depth for `(`, `[` and `{` so `]` closes the attribute only at depth 0 outside a string (nested brackets consume a closer regardless of type and a non-`]` closer never closes the attribute; any attribute opener not matched under character-literal skipping is retried through a character-literal-blind bracket scan when a diff line contains a single quote, preserving the prior scanner's malformed-input closure results on bracket/word alphabets, while inputs carrying quote or character-literal artifacts intentionally differ (character-literal skipping and per-line double-quote reset inside attribute text)); after a closing `]` it keeps scanning the line for further attributes, including a trailing attribute on a multi-line attribute's closing line, accumulates a multi-line attribute across consecutive diff lines through its balanced close, and treats an unclosed attribute fragment as no marker without absorbing later lines; the attribute matches when its text contains the word `test`, for example `#[test]`, `#[tokio::test]` or `#[cfg(test)]`), and any `#[...]` / `#![...]` attribute line counts as effective by line shape on any path (also after a leading `/* ... */` or `*/` comment segment), so deleting only a test attribute or a one-line test flags `fewer_tests`; on the content-scope path the base and head blobs are split on `\"\\n\"` only (keeping `\\r` and other separator characters, so line indices align with the unified-diff parser for CRLF and other line-break characters) and are strictly parsed for brackets, comments and raw strings to assign test scope to lines from an outer attribute whose text contains `test` (for example `#[test]`, `#[tokio::test]` or `#[cfg(test)]`) through its attached item body and from an inner `#![...test...]` attribute through its enclosing block or the rest of the file; malformed Rust content (unbalanced brackets, an unclosed block comment or raw string) and unreadable content (`old_error`/`new_error`: blob over 2 MiB, non-UTF-8 or git error) fail closed as `unclassified`; each deleted diff line is mapped to its old-side line position from the unified diff (validated against the base blob; absent or inconsistent positions are mapped in order to unmatched old-side lines by a base/head sequence match) and each added diff line to its new-side position, and effective lines count only when their mapped position is in the base or head test scope, so a net decrease flags `fewer_tests` while production-code deletions outside test scope stay clean (a non-test `.rs` path with no marker and unavailable content stays outside `fewer_tests`; a `.rs` path matching the test-path predicate, for example under `tests/`, is still evaluated regardless of a marker). Round 92 A makes content-scope accounting run whenever the base blob is available regardless of a marker (marker-in-hunk only the fallback) and splits blobs on `\"\\n\"` only for CRLF and other line-break parity."
ROUND81_MAJOR_UPDATES_CHANGELOG_CLAIM = "Round 81 A flags `major_updates` when a new-only manifest dependency carries a non-registry source (git, file, direct URL, path, workspace or alias), while new plain registry dependencies stay clean and lockfile kinds are excluded; requirements and pyproject PEP 508 environment markers (whitespace-normalized) and extras sets (extras recorded per dependency as an order-insensitive marker token `extras:<comma-joined sorted PEP 503-normalized extras>`; absent or empty extras add no token and reordering stays clean), and Poetry inline dependency-table constraint tokens for accepted non-source inline keys — `markers`, `python`, `platform`, `extras` and other accepted non-source keys, recorded per dependency as field-named, type-distinguishing tokens (`<field>=<rendered>` with the TOML field spelling; strings whitespace-collapsed then JSON-quoted, booleans `true`/`false`, list values sorted JSON arrays, numbers and objects compact sorted-key JSON, and when JSON serialization and `repr` both fail (for example huge non-decimal integer literals) a deterministic fallback renders booleans `true`/`false`, integers as exact lowercase hex `0x…`, lists as `[...]` and tuples as `(...)` with recursively rendered members, and objects sorted by rendered key and value as `{key:value,...}`, with depth capped at 64 (`<type:depth>`) and unrepresentable leaves as `<type:unrepresentable>`) — are recorded per dependency and compared for shared dependency names so any change flags `major_updates`; Pipfile and Pipfile.lock inline dependency specs validate inline keys against their accepted sets (Pipfile.lock also accepts `hashes`), record `markers` and `extras` as field-named typed tokens compared for shared dependency names so any change flags `major_updates`, fail closed as `unclassified` on unknown inline keys, and keep `hashes` governed by version equality (a hash change on a version bump stays clean); package.json top-level `os`/`cpu` platform constraints are recorded and compared so any change flags `major_updates`, with malformed `os`/`cpu` values (not a list of non-empty strings) failing closed as `unclassified`. Diff collection passes `--ignore-submodules=none` to its `git diff` invocations so submodule pointer changes (gitlink mode `160000`) stay visible and fail closed as `unclassified` regardless of `.gitmodules` `ignore` settings or `diff.ignoreSubmodules` config."
ROUND81_INCLUDE_LINES_CHANGELOG_CLAIM = "include lines (`-r`/`-c`/`--requirement`/`--constraint`) are not option tokens, and a requirements file carrying one classifies `unclassified` on any edit (fail-closed);"
ROUND81_CHANGELOG_LINES = (
    (
        "with the Java suffixes matched case-sensitively",
        ROUND81_TEST_PATH_CHANGELOG_CLAIM,
    ),
    (
        "Round 66 A extends structural dependency-edge comparison to the non-pnpm lockfiles",
        ROUND81_MAJOR_UPDATES_CHANGELOG_CLAIM,
    ),
    (
        "pip-compile per-requirement trailing options",
        ROUND81_INCLUDE_LINES_CHANGELOG_CLAIM,
    ),
    (
        "Both READMEs state that the shipped PACT-Plugin policy is conservative",
        ROUND81_README_CLASSES_LITERAL,
    ),
)


def _round81_changelog_violations(text: str) -> list[str]:
    problems: list[str] = []
    for anchor, claim in ROUND81_CHANGELOG_LINES:
        if text.count(claim) != 1:
            problems.append(
                f"R81 CHANGELOG claim missing or repeated: {claim!r}"
            )
        if claim not in _line_containing(text, anchor):
            problems.append(
                "R81 CHANGELOG claim missing from line anchored by: "
                f"{anchor!r}"
            )
    if text.count("Round 81 A") != 2:
        problems.append(
            "R81 Round 81 A CHANGELOG count is not 2: "
            f"{text.count('Round 81 A')}"
        )
    return problems


class TestRound81ChangelogPins:
    def test_round81_changelog_claims_are_pinned(self):
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round81_changelog_violations(text) == []

    @pytest.mark.parametrize("anchor, claim", ROUND81_CHANGELOG_LINES)
    def test_deleting_round81_changelog_claim_reds(self, anchor, claim):
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = text.replace(claim, "", 1)
        assert mutated != text
        assert any(
            "R81 CHANGELOG claim" in problem
            for problem in _round81_changelog_violations(mutated)
        ), anchor

    def test_appending_round81_mention_reds(self):
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = text + "\nRound 81 A\n"
        assert any(
            "Round 81 A CHANGELOG count is not 2" in problem
            for problem in _round81_changelog_violations(mutated)
        )

    def test_round81_readme_classes_literal_pinned(self):
        for label, path in (
            ("README.md", REPO_ROOT / "README.md"),
            ("pact-plugin/README.md", REPO_ROOT / "pact-plugin/README.md"),
        ):
            text = path.read_text(encoding="utf-8")
            assert text.count(ROUND81_README_CLASSES_LITERAL) == 1, label


ROUND83_PROPOSAL_PLACEHOLDER = "<the new item to propose, literally>"
ROUND83_SELECT_PROPOSAL_HEREDOC_OPEN = (
    'select --proposal="$(cat <<\'PACT_AUTO_MODE_TEXT_EOF\''
)
ROUND83_SELECT_PROPOSAL_BLOCK = (
    'python3 "{plugin_root}/scripts/auto_mode.py" '
    f"{ROUND83_SELECT_PROPOSAL_HEREDOC_OPEN}\n"
    f"{ROUND83_PROPOSAL_PLACEHOLDER}\n"
    "PACT_AUTO_MODE_TEXT_EOF\n"
    ')"'
)
ROUND83_ORCHESTRATOR_TEXT_EXAMPLE_BLOCK = (
    "```\n"
    f"{ORCHESTRATOR_TEXT_HEREDOC_BLOCK}\n"
    "\n"
    f"{ROUND83_SELECT_PROPOSAL_BLOCK}\n"
    "```"
)
ROUND83_SELECT_PROPOSAL_LINES = (
    ROUND83_SELECT_PROPOSAL_HEREDOC_OPEN,
    ROUND83_PROPOSAL_PLACEHOLDER,
    "PACT_AUTO_MODE_TEXT_EOF",
    ')"',
)


def _round83_command_violations(text: str) -> list[str]:
    problems: list[str] = []
    example_block = ROUND83_ORCHESTRATOR_TEXT_EXAMPLE_BLOCK
    if text.count(example_block) != 1:
        problems.append(
            "R83 step-3 example fenced block (park block, blank line, "
            "select --proposal heredoc, closing fence) count is not 1: "
            f"{text.count(example_block)}"
        )
    if text.count(ORCHESTRATOR_TEXT_HEREDOC_BLOCK) != 1:
        problems.append(
            "R83 park heredoc block count is not 1: "
            f"{text.count(ORCHESTRATOR_TEXT_HEREDOC_BLOCK)}"
        )
    if text.count(ROUND83_SELECT_PROPOSAL_BLOCK) != 1:
        problems.append(
            "R83 select --proposal heredoc block count is not 1: "
            f"{text.count(ROUND83_SELECT_PROPOSAL_BLOCK)}"
        )
    if text.count(ROUND83_SELECT_PROPOSAL_HEREDOC_OPEN) != 1:
        problems.append(
            "R83 select --proposal heredoc open count is not 1: "
            f"{text.count(ROUND83_SELECT_PROPOSAL_HEREDOC_OPEN)}"
        )
    if text.count(ROUND83_PROPOSAL_PLACEHOLDER) != 1:
        problems.append(
            "R83 proposal placeholder count is not 1: "
            f"{text.count(ROUND83_PROPOSAL_PLACEHOLDER)}"
        )
    if text.count('--tried="$(cat <<\'PACT_AUTO_MODE_TEXT_EOF\'') != 1:
        problems.append("R83 park --tried heredoc example count is not 1")
    if text.count('--recommendation="$(cat <<\'PACT_AUTO_MODE_TEXT_EOF\'') != 1:
        problems.append("R83 park --recommendation heredoc example count is not 1")
    if example_block not in _numbered_step(text, 3):
        problems.append("R83 example fenced block is not inside step 3")
    return problems


class TestRound83CommandPins:
    def test_round83_orchestrator_text_example_block_is_pinned(self):
        text = COMMAND.read_text(encoding="utf-8")
        assert _round83_command_violations(text) == []

    @pytest.mark.parametrize("line", ROUND83_SELECT_PROPOSAL_LINES)
    def test_deleting_select_proposal_example_line_reds(self, line):
        text = COMMAND.read_text(encoding="utf-8")
        assert ROUND83_SELECT_PROPOSAL_BLOCK in text
        mutated_block = ROUND83_SELECT_PROPOSAL_BLOCK.replace(line, "", 1)
        assert mutated_block != ROUND83_SELECT_PROPOSAL_BLOCK
        mutated = text.replace(
            ROUND83_SELECT_PROPOSAL_BLOCK, mutated_block, 1
        )
        assert mutated != text
        assert any(
            "R83" in problem for problem in _round83_command_violations(mutated)
        ), line

    def test_deleting_select_proposal_block_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ROUND83_SELECT_PROPOSAL_BLOCK, "", 1)
        assert mutated != text
        problems = _round83_command_violations(mutated)
        assert any("step-3 example fenced block" in p for p in problems)
        assert any("select --proposal heredoc block count is not 1" in p for p in problems)

    def test_deleting_blank_line_before_select_proposal_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        joined = (
            ORCHESTRATOR_TEXT_HEREDOC_BLOCK + "\n" + ROUND83_SELECT_PROPOSAL_BLOCK
        )
        spaced = (
            ORCHESTRATOR_TEXT_HEREDOC_BLOCK
            + "\n\n"
            + ROUND83_SELECT_PROPOSAL_BLOCK
        )
        assert spaced in text
        mutated = text.replace(spaced, joined, 1)
        assert mutated != text
        assert any(
            "step-3 example fenced block" in p
            for p in _round83_command_violations(mutated)
        )

    def test_adding_blank_line_between_select_close_and_fence_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        closed = ROUND83_SELECT_PROPOSAL_BLOCK + "\n```"
        assert closed in text
        mutated = text.replace(
            closed, ROUND83_SELECT_PROPOSAL_BLOCK + "\n\n```", 1
        )
        assert mutated != text
        assert any(
            "step-3 example fenced block" in p
            for p in _round83_command_violations(mutated)
        )

    def test_duplicating_select_proposal_block_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(
            ROUND83_SELECT_PROPOSAL_BLOCK,
            ROUND83_SELECT_PROPOSAL_BLOCK + "\n" + ROUND83_SELECT_PROPOSAL_BLOCK,
            1,
        )
        assert mutated != text
        problems = _round83_command_violations(mutated)
        assert any(
            "select --proposal heredoc block count is not 1" in p
            for p in problems
        )

    def test_duplicating_proposal_placeholder_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text + f"\n{ROUND83_PROPOSAL_PLACEHOLDER}\n"
        assert mutated != text
        assert any(
            "proposal placeholder count is not 1" in p
            for p in _round83_command_violations(mutated)
        )

    def test_deleting_park_block_reds(self):
        text = COMMAND.read_text(encoding="utf-8")
        mutated = text.replace(ORCHESTRATOR_TEXT_HEREDOC_BLOCK, "", 1)
        assert mutated != text
        problems = _round83_command_violations(mutated)
        assert any("park heredoc block count is not 1" in p for p in problems)
        assert any("park --tried heredoc example count is not 1" in p for p in problems)
        assert any(
            "park --recommendation heredoc example count is not 1" in p
            for p in problems
        )


ROUND84_ROUND81_CHANGELOG_SUFFIXES = (
    (
        "with the Java suffixes matched case-sensitively",
        ROUND81_TEST_PATH_CHANGELOG_CLAIM,
        4451,
    ),
    (
        "Round 66 A extends structural dependency-edge comparison to the non-pnpm lockfiles",
        ROUND81_MAJOR_UPDATES_CHANGELOG_CLAIM,
        2391,
    ),
)


def _round84_round81_claim_suffix_violations(text: str) -> list[str]:
    problems: list[str] = []
    for anchor, claim, expected_len in ROUND84_ROUND81_CHANGELOG_SUFFIXES:
        line = _line_containing(text, anchor)
        if len(claim) != expected_len:
            problems.append(
                f"R84 R81 CHANGELOG claim length is not {expected_len}: "
                f"{len(claim)}"
            )
        if not line.endswith(claim):
            problems.append(
                "R84 R81 CHANGELOG claim is not the full suffix of the line "
                f"anchored by: {anchor!r}"
            )
    return problems


class TestRound84ChangelogPins:
    def test_round84_round81_claims_are_full_changelog_suffixes(self):
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        assert _round84_round81_claim_suffix_violations(text) == []

    @pytest.mark.parametrize(
        "anchor, claim, expected_len", ROUND84_ROUND81_CHANGELOG_SUFFIXES
    )
    def test_truncating_round81_changelog_claim_reds(
        self, anchor, claim, expected_len
    ):
        assert len(claim) == expected_len
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        mutated = text.replace(claim, claim[:-1], 1)
        assert mutated != text
        assert any(
            "R84 R81 CHANGELOG claim" in problem
            for problem in _round84_round81_claim_suffix_violations(mutated)
        ), anchor

    def test_stale_round81_major_updates_prefix_reds(self):
        claim = ROUND81_MAJOR_UPDATES_CHANGELOG_CLAIM
        old_prefix = claim[:-261]
        assert len(old_prefix) == 2130
        text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        line = _line_containing(
            text,
            "Round 66 A extends structural dependency-edge comparison to the non-pnpm lockfiles",
        )
        assert old_prefix in line
        mutated = text.replace(claim, old_prefix, 1)
        assert mutated != text
        assert any(
            "R84 R81 CHANGELOG claim" in problem
            for problem in _round84_round81_claim_suffix_violations(mutated)
        )
