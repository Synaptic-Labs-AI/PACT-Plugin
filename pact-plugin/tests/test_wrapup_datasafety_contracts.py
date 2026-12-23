"""Regression-protecting presence pins for two data-safety contracts newly
added to commands/wrap-up.md:

  * Step 6 post-merge branch cleanup — a three-way PR-state split (MERGED /
    no-PR / unmerged) where a branch delete must NEVER fire without a verified
    MERGED state, each delete is single-target/single-leg, the remote is
    resolved with no hardcoded remote, and the main sync is fast-forward-only.

  * The single-save retrospective handoff — the orchestrator hands its
    retrospective to the secretary's in-flight consolidation as ONE memory
    write (not a second save task), guarded by a mandatory-exactly-one-signal
    hold so the secretary can neither finalize early (losing the retrospective)
    nor hang (waiting for a retrospective that was skipped).

PROSE-VACUITY CEILING (documented residual, not a gap): wrap-up.md is an
LLM-loaded command body and these are prose-level contracts — honored by an
LLM orchestrator / recognized by the runtime merge-guard hook. These are
therefore STRUCTURAL (presence + placement) assertions: they detect REMOVAL,
reordering, or a delete literal migrating into the wrong PR-state branch, but
they cannot prove an LLM obeys the instruction at runtime. That runtime
obedience is the architect's accepted option-B residual (the change touches no
hook; the merge-guard — untouched — remains the enforcement boundary). Static
presence pins are the appropriate coverage for a prose-only change whose logic
is not extracted to code.

Each test carries a DESIGN-INTENT note naming the drift it detects, so a
placement/label pin is not later mislabeled brittle: the branch labels and the
delete-literal-per-branch placement ARE the data-safety contract, so pinning
them is a deliberate drift detector, not over-fitting to churny wording.
"""
import re
from pathlib import Path

import pytest

import review_scratch  # pyright: ignore[reportMissingImports]  # conftest adds scripts/ to sys.path

# The prose states the default orphan age; derived, so a changed constant reds the pins.
ORPHAN_AGE = f"{review_scratch.DEFAULT_ORPHAN_HOURS:g} h"
MIN_ORPHAN_AGE = f"{review_scratch.MIN_ORPHAN_HOURS:g} h"
ABOUT_DAYS = f"about {review_scratch.DEFAULT_ORPHAN_HOURS / 24:g} days"  # the plain-words default
FLOOR_DAYS = "a day" if review_scratch.MIN_ORPHAN_HOURS == 24 else f"{review_scratch.MIN_ORPHAN_HOURS / 24:g} days"


WRAPUP_PATH = Path(__file__).parent.parent / "commands" / "wrap-up.md"

# The three PR-state branch labels in step 6. These labels ARE the structural
# spine of the data-safety split — pinning them detects a dropped/renamed
# branch (e.g. an unmerged PR losing its dedicated no-delete handling).
BRANCH_A_LABEL = "**A — PR is MERGED**"
BRANCH_B_LABEL = "**B — No PR exists**"
BRANCH_C_LABEL = "**C — PR exists but is not merged**"

# The two minted delete commands, with their runtime placeholders. The real
# form uses <branch>/<remote>; the prose's pedagogical "never bundle" example
# uses X/R placeholders, so it is deliberately distinct from these literals.
LOCAL_DELETE = "git branch -D <branch>"
REMOTE_DELETE = "git push <remote> --delete <branch>"

# Placeholder-agnostic destructive-verb patterns. The exact-literal pins above
# catch a verbatim copy of a minted delete migrating into the wrong PR-state
# branch; these catch a REWORDED / RE-PLACEHOLDERED delete (a different
# placeholder, a shell var, the long `--delete --force` form, a hardcoded
# remote, or the `push <remote> :<branch>` colon-refspec form) that the exact
# literals would miss. Deliberately CASE-SENSITIVE on the local verb: it matches
# the FORCE delete (`-D` / `--delete`) but NOT the SAFE lowercase `git branch
# -d`, which branch B legitimately names as the correct non-destructive outcome
# (worktree-cleanup's `-d` declines a not-fully-merged branch).
LOCAL_DELETE_VERB = re.compile(r"git\s+branch\s+(?:-D|--delete)\b")
REMOTE_DELETE_VERB = re.compile(r"git\s+push\b[^\n]*?(?:--delete\b|\s:\S)")


def _folded(text):
    """TEXT with whitespace collapsed and case folded, so an absence pin also
    catches a capitalized or line-wrapped copy of its phrase."""
    return " ".join(text.split()).casefold()


def _keep1_paragraph(name):
    """The one blank-line-delimited paragraph of command NAME that holds `--keep 1`."""
    text = (WRAPUP_PATH.parent / name).read_text(encoding="utf-8")
    paragraphs = [p for p in re.split(r"\n[ \t]*\n", text) if "--keep 1" in p]
    assert len(paragraphs) == 1, f"{name} no longer has exactly one keep-1 paragraph"
    return paragraphs[0]


def _section(content, heading_prefix):
    """Return the body of the '## <heading_prefix>...' section, from the heading
    up to (but excluding) the next '## ' top-level heading.

    Asserting WITHIN a section localizes each contract to the step that owns it,
    so a delete literal migrating into the wrong step (or a signal-rule sliding
    out of step 4) trips — a whole-file grep would not."""
    marker = "## " + heading_prefix
    idx = content.find(marker)
    assert idx != -1, f"section heading not found: {marker!r}"
    body_start = idx + len(marker)
    nxt = content.find("\n## ", body_start)
    return content[body_start:] if nxt == -1 else content[body_start:nxt]


def _branch_slices(step6):
    """Split step 6 into its A/B/C PR-state branch slices.

    Raises if any branch label is missing or out of order — the three-way split
    IS the data-safety contract, so an absent branch is itself a failure."""
    a = step6.find(BRANCH_A_LABEL)
    b = step6.find(BRANCH_B_LABEL)
    c = step6.find(BRANCH_C_LABEL)
    assert a != -1 and b != -1 and c != -1, (
        "step 6 must contain all three PR-state branch labels (A merged / "
        "B no-PR / C unmerged)"
    )
    assert a < b < c, "PR-state branches must appear in A->B->C order"
    return step6[a:b], step6[b:c], step6[c:]


@pytest.fixture
def wrapup_content():
    return WRAPUP_PATH.read_text(encoding="utf-8")


@pytest.fixture
def step1(wrapup_content):
    return _section(wrapup_content, "1. Memory Consolidation")


@pytest.fixture
def step3(wrapup_content):
    return _section(wrapup_content, "3. Workspace Cleanup")


@pytest.fixture
def step4(wrapup_content):
    return _section(wrapup_content, "4. Orchestration Retrospective")


@pytest.fixture
def step5(wrapup_content):
    return _section(wrapup_content, "5. Journal Drain-Before-Close")


@pytest.fixture
def step6(wrapup_content):
    return _section(wrapup_content, "6. Worktree Cleanup")


@pytest.fixture
def branches(step6):
    return _branch_slices(step6)


@pytest.fixture
def branch_a(branches):
    return branches[0]


@pytest.fixture
def branch_b(branches):
    return branches[1]


@pytest.fixture
def branch_c(branches):
    return branches[2]


class TestStep3ReviewScratchSweep:
    """Step 3 workspace cleanup sweeps the review scratch root. The review
    scratch is not the data step 5's harvest reads (task files and journals),
    so the sweep is safe here; the pin holds the helper and its keep-0 bound
    inside the step-3 region."""

    def test_review_scratch_sweep_present(self, step3):
        # DESIGN-INTENT: detects removal of the only terminal sweep that
        # reclaims a review round's scratch directories after the session.
        assert "review_scratch.py" in step3, (
            "step 3 lost the review-scratch helper call — nothing then "
            "reclaims a round directory after the review ends"
        )
        assert "prune --session 3f2a9c1e --root" in step3
        assert re.search(r"--keep 0(?!\d)", step3), (
            "step 3 no longer prunes the review scratch root to zero rounds"
        )
        assert "the first 8 characters of the session id" in step3, (
            "step 3 lost the session-tag fallback"
        )
        assert (
            "with the 8 characters after `session-` in the team name in place "
            "of `3f2a9c1e`"
        ) in step3, (
            "step 3 lost the shared session-tag derivation — the literal "
            "example does not tell the lead how to compute the tag"
        )
        assert (
            "at any exit code, and continue the session; exit 4 names a "
            "leftover path"
        ) in step3, (
            "step 3 lost the post-failure report-and-continue rule"
        )
        assert (
            "That `--keep 0` prune runs only after every review round has reached "
            "its scratch end state as the peer-review command's Cold Reviewer Lane "
            "defines it"
        ) in step3, (
            "step 3 no longer gates the keep-0 prune on every round's scratch end "
            "state — a live round's clones and temp could be pruned"
        )
        assert (
            "while a round is still live, run the prune with `--keep 1` instead so a running reviewer's "
            "clones and temp survive"
        ) in step3, (
            "step 3 lost the live-round keep-1 fallback or what it keeps"
        )
        assert (
            "The sweep does not wait for the rounds to reach their scratch end state. Run the prune"
        ) in step3, (
            "step 3 no longer says the sweep runs whatever the state of this "
            "session's own rounds"
        )
        # The absence checks below catch only the old wording, in any case or line wrap.
        assert _folded("The sweep does not wait for this.") not in _folded(step3), (
            "step 3 says the sweep does not wait for 'this', which reads as the prune's wait"
        )
        assert _folded("moved-aside leftover") not in _folded(step3), (
            "step 3 uses the old name 'moved-aside leftover'; it calls these the asides a sweep that "
            "died partway through left behind"
        )
        assert (
            "the first 8 characters of the session id), with a shell timeout of "
            "at least 10 minutes; report a non-zero exit"
        ) in step3, (
            "step 3 lost the sweep's 10-minute shell timeout"
        )
        assert (
            "Never stop the sweep: if it is moved to the background at its shell timeout, "
            "wait for that background task to finish. If it ended without finishing "
            "(stopped at its shell timeout), run the same sweep once more, and if that one "
            "also ends without finishing, continue. It was moved to the background when the "
            "tool result names a background task in place of the sweep's output, and it ended "
            "without finishing when the result reports the shell timeout, names no background "
            "task, and carries no "
            "`review-scratch: sweep parent=` summary line. Never start the prune while a sweep "
            "is running. Then run the same script's `prune"
        ) in step3, (
            "step 3 lost the rule to never stop the sweep, to wait for a backgrounded one, "
            "to re-run only one that ended without finishing, how to tell those two outcomes "
            "from the tool result, and to never start the prune while a sweep is running"
        )
        for old, rule in (
            ("Run this only after every review round", "the sweep runs whatever the state of the review rounds"),
            ("TaskStop", "the sweep is never stopped"),
            ("this session's own root", "a sweep spares this session's root only at its own path, not an aside with its tag"),
            ("an aside carrying this session's tag",
             "a sweep can delete an aside carrying this session's tag; only this session's root at its own path is spared"),
            ("if a round is still live, prune with",
             "while a round is still live the prune keeps one round with `--keep 1`, never `--keep 0`"),
            ("run the same sweep again", "a sweep that ended without finishing is run once more, and then the session continues"),
            ("is cut off", "a sweep moved to the background at its shell timeout keeps running and is waited for"),
            ("also when it is moved to the background", "the sweep is never stopped; a backgrounded one is waited for"),
            ("if it does not finish", "the prune runs once the sweep, or its one re-run, has ended"),
            ("still running when its shell timeout ends", "no second sweep or prune starts while a sweep is running"),
        ):
            assert _folded(old) not in _folded(step3), f"step 3 carries {old!r}, against the rule that {rule}"
        assert (
            'run `python3 "{plugin_root}/scripts/review_scratch.py" sweep --session 3f2a9c1e '
            '--parent "${TMPDIR:-/tmp}"`'
        ) in step3, (
            "step 3 lost the dead-session sweep — roots of sessions that ended "
            "without wrap-up would never be reclaimed"
        )
        assert "Then run the same script's `prune --session 3f2a9c1e --root" in step3, (
            "step 3 no longer prunes after the sweep"
        )
        assert (
            '`prune --session 3f2a9c1e --root "${TMPDIR:-/tmp}/pact-review-3f2a9c1e" --keep 0`, with the same '
            "tag in place of `3f2a9c1e`. That"
        ) in step3, (
            "step 3 no longer says the prune after the sweep takes the sweep's session tag in place of "
            "the example one"
        )
        assert (
            "report a non-zero exit and every warning line the sweep prints, and "
            "continue the session"
        ) in step3, (
            "step 3 no longer tells the lead to report every warning the sweep "
            "prints — a kept root is never removed by any idle age"
        )

    def test_step3_tells_a_user_who_asks_what_the_sweep_removes(self, step3):
        # A user who asks gets what the sweep reaches, the orphan age and the hard-link
        # rule, in the step's own sentence: deleting the condition, the asides, the age or
        # the rule reds here.
        sentence = (
            "If the user asks what the sweep removes, give it: other sessions' review roots, and the asides a sweep "
            "that died partway through left behind (`.pact-review-sweeping-*`), with nothing "
            f"written under them for the orphan age (the sweeping session's `--orphan-hours` or "
            f"`PACT_REVIEW_ORPHAN_HOURS`, {ORPHAN_AGE} by default, and never under {MIN_ORPHAN_AGE} unless it is 0, "
            "which turns the sweep off), and writes only to hard-linked files in a root (such as git objects a "
            "clone shares with another checkout) do not keep it alive."
        )
        assert _folded(sentence) in _folded(step3), "step 3 lost what to tell a user who asks what the sweep removes"

    def test_a_refused_sweep_parent_is_reported_once_with_its_remedy(self, step3):
        # DESIGN-INTENT: a group-writable, non-sticky TMPDIR makes every wrap-up
        # sweep exit 2 on its parent; the lead gives the remedy and reports that
        # refusal once per session. test_review_scratch ties the quoted line to
        # the line the sweep prints.
        assert (
            "When the sweep exits 2 with `review-scratch: refused: sweep parent must be owned by root or the "
            "current user and be sticky or not group/other-writable: \"<path>\"`, give its remedy with that "
            "report: make that directory owned by you or root, and either sticky or without group and other "
            "write permission; or, if you cannot change it, point `TMPDIR` "
            "at a directory you own that is not group- or other-writable and start a new session. If this "
            "refusal was already reported earlier in the session, whatever path it named, do not report it "
            "again unless it returns after the user fixed the directory."
        ) in step3, "step 3 lost the remedy or the once-per-session report of the sweep's parent refusal"
        for gone, rule in (
            ("if that refusal was already reported earlier in the session, do not report it again.",
             "the refusal is reported again when it returns after the user fixed the directory"),
            ("and sticky or without group and other write permission; if",
             "the remedy names sticky as the shared choice and offers the TMPDIR route"),
        ):
            # This absence check catches only the old wording, in any case or line wrap.
            assert _folded(gone) not in _folded(step3), f"step 3 still says {gone!r}, against the rule that {rule}"

    @pytest.mark.parametrize(
        ("command", "what"), [("wrap-up.md", "session"), ("pause.md", "pause"), ("refresh.md", "refresh")]
    )
    def test_the_prune_is_never_stopped_and_every_warning_it_prints_is_reported(self, command, what):
        # DESIGN-INTENT: a prune can exit 0 with the only line that says a sweep moved
        # the root aside, what a later sweep does to a root it left, or that the root was
        # replaced; a prune stopped part-way leaves the root half removed.
        line = [
            line for line in (WRAPUP_PATH.parent / command).read_text(encoding="utf-8").splitlines()
            if "prune --session 3f2a9c1e" in line
        ]
        assert len(line) == 1, f"{command} no longer has exactly one prune line"
        assert (
            "Run the prune with a shell timeout of at least 10 minutes and never stop it: if it is moved to the "
            "background at its shell timeout, wait for that background task to finish. If it ended without finishing "
            "(stopped at its shell timeout), run the same prune once more, and if that one also ends without "
            "finishing, continue. It was moved to the background when the tool result names a background task in place "
            "of the prune's output, and it ended without finishing when the result reports the shell timeout, names no "
            "background task, and carries no `review-scratch: prune keep=` summary line. Report a non-zero exit and "
            f"every warning line the prune prints, at any exit code, and continue the {what};"
        ) in line[0], f"{command} lost the prune's shell-timeout rule or the report of every warning it prints"

    def test_the_sweep_runs_before_the_keep_0_prune(self, step3):
        # DESIGN-INTENT: the sweep reads its cannot-delete records from this
        # session's own root, which prune --keep 0 removes; pruning first would
        # make wrap-up's own sweep exit 4 on that undeletable root instead of
        # reporting the cached keep.
        sweep = step3.rfind(" sweep --session 3f2a9c1e")  # the last sweep, so none may follow the prune
        prune = step3.find('prune --session 3f2a9c1e --root "${TMPDIR:-/tmp}/pact-review-3f2a9c1e" --keep 0')
        assert sweep != -1 and prune != -1, "step 3 lost the sweep or the prune"
        assert sweep < prune, "step 3 prunes the session's own root before a sweep"

    def test_refresh_says_a_long_idle_session_can_lose_the_kept_round(self):
        # DESIGN-INTENT: the lead relays this to the user, who decides whether
        # to resume within the orphan age.
        lines = (WRAPUP_PATH.parent / "refresh.md").read_text(encoding="utf-8").splitlines()
        prune = [line for line in lines if "--keep 1" in line]
        assert len(prune) == 1, "refresh.md no longer has exactly one keep-1 prune line"
        assert (
            "When the prune's `kept=` names a round (anything but `kept=-`), tell the user in one sentence that a "
            f"session idle for more than {ABOUT_DAYS} (the default; it can be as little as {FLOOR_DAYS}) "
            "can lose its review scratch to another session's cleanup. If the user asks for detail, give it: "
        ) in prune[0], (
            "refresh.md no longer tells the user, in plain words, that a long idle spell can lose the review "
            "scratch, or no longer gives the detail only on request"
        )
        assert (
            "If the user asks for detail, give it: the age is the orphan age of the session that sweeps that temp "
            f"directory (its `--orphan-hours` or `PACT_REVIEW_ORPHAN_HOURS`, {ORPHAN_AGE} by default, and never under "
            f"{MIN_ORPHAN_AGE} unless it is 0, which turns the sweep off), the loss is that whole review root, its "
            "kept round and everything else in it, and writes only to hard-linked files in it (such as git objects a "
            "clone shares with another checkout) do not keep it alive."
        ) in prune[0], (
            "refresh.md lost the sentence that a long-idle session can lose its "
            "kept round to another session's sweep, or no longer names "
            "the sweeping session's orphan age"
        )
        paragraph = _keep1_paragraph("refresh.md")
        # The absence checks below catch only a word-for-word return of the old wording (after folding).
        assert _folded("Tell the user that a session idle longer than") not in _folded(paragraph), (
            "refresh.md still tells the user the internals in the one sentence meant for them"
        )
        assert _folded("`PACT_REVIEW_ORPHAN_HOURS` when it is set") not in _folded(paragraph), (
            "refresh.md quotes the lead's own orphan age; the age that applies is the sweeping session's"
        )
        assert _folded("by default and never under") not in _folded(paragraph), (
            "refresh.md gives an orphan-age floor with no exception; it is never under the minimum unless it is 0, "
            "which turns the sweep off"
        )

    def test_pause_says_a_long_pause_can_lose_the_kept_round(self):
        # DESIGN-INTENT: pause keeps one round the same way refresh does; both
        # warnings are guarded here, in one module.
        lines = (WRAPUP_PATH.parent / "pause.md").read_text(encoding="utf-8").splitlines()
        prune = [line for line in lines if "--keep 1" in line]
        assert len(prune) == 1, "pause.md no longer has exactly one keep-1 prune line"
        assert (
            "When the prune's `kept=` names a round (anything but `kept=-`), tell the user in one sentence that a "
            f"session paused for more than {ABOUT_DAYS} (the default; it can be as little as {FLOOR_DAYS}) "
            "can lose its review scratch to another session's cleanup. If the user asks for detail, give it: "
        ) in prune[0], (
            "pause.md no longer tells the user, in plain words, that a long pause can lose the review "
            "scratch, or no longer gives the detail only on request"
        )
        assert (
            "If the user asks for detail, give it: the age is the orphan age of the session that sweeps that temp "
            f"directory (its `--orphan-hours` or `PACT_REVIEW_ORPHAN_HOURS`, {ORPHAN_AGE} by default, and never under "
            f"{MIN_ORPHAN_AGE} unless it is 0, which turns the sweep off), the loss is that whole review root, its "
            "kept round and everything else in it, and writes only to hard-linked files in it (such as git objects a "
            "clone shares with another checkout) do not keep it alive."
        ) in prune[0], (
            "pause.md lost the sentence that a long pause can lose its kept round "
            "to another session's sweep, or no longer names "
            "the sweeping session's orphan age"
        )
        paragraph = _keep1_paragraph("pause.md")
        # The absence checks below catch only a word-for-word return of the old wording (after folding).
        assert _folded("Tell the user that a session paused longer than") not in _folded(paragraph), (
            "pause.md still tells the user the internals in the one sentence meant for them"
        )
        assert _folded("`PACT_REVIEW_ORPHAN_HOURS` when it is set") not in _folded(paragraph), (
            "pause.md quotes the lead's own orphan age; the age that applies is the sweeping session's"
        )
        assert _folded("by default and never under") not in _folded(paragraph), (
            "pause.md gives an orphan-age floor with no exception; it is never under the minimum unless it is 0, "
            "which turns the sweep off"
        )

    def test_step3_precedes_step4(self, wrapup_content):
        # DESIGN-INTENT: the sweep stays in workspace cleanup; moving it past
        # step 4 would reorder the runbook's terminal steps.
        assert wrapup_content.find("## 3. Workspace Cleanup") < wrapup_content.find(
            "## 4. Orchestration Retrospective"
        ), "workspace cleanup (step 3) must precede the retrospective (step 4)"


class TestStep6BranchCleanupDataSafety:
    """Step 6 post-merge branch cleanup: the merged-gated delete sequence and
    the no-delete branches that preserve unmerged work."""

    def test_all_three_pr_state_branches_present_and_ordered(self, step6):
        # DESIGN-INTENT: the three-way PR-state split IS the data-safety
        # contract. A dropped or reordered branch label means a PR state lost
        # its dedicated handling — e.g. an unmerged PR falling through to the
        # delete sequence. Detects removal/reorder of any branch.
        a = step6.find(BRANCH_A_LABEL)
        b = step6.find(BRANCH_B_LABEL)
        c = step6.find(BRANCH_C_LABEL)
        assert a != -1, "MERGED (A) branch label missing from step 6"
        assert b != -1, "no-PR (B) branch label missing from step 6"
        assert c != -1, "unmerged (C) branch label missing from step 6"
        assert a < b < c, "PR-state branches must appear in A->B->C order"

    def test_merged_is_hard_precondition_for_deletes(self, branch_a):
        # DESIGN-INTENT: detects weakening of the verified-MERGED gate — the
        # single precondition that authorizes any delete. If this is removed a
        # future edit could delete on an unverified / closed-unmerged PR.
        assert 'state == "MERGED"' in branch_a
        assert "hard precondition for every delete" in branch_a

    def test_delete_literals_confined_to_merged_branch(
        self, branch_a, branch_b, branch_c
    ):
        # DESIGN-INTENT (lead-confirmed STRONGER structural proxy; a deliberate
        # drift detector, NOT over-fitting): a branch delete must NEVER fire
        # without a verified MERGED. Encoded structurally — both minted delete
        # literals appear ONLY in the MERGED (A) slice and are ABSENT from the
        # no-PR (B) and unmerged (C) slices. A weaker "MERGED appears somewhere
        # in step 6" would pass even if a delete leaked into B or C, which is
        # exactly the data-loss regression (deleting a branch that may hold
        # unmerged local work) this pin exists to catch.
        assert LOCAL_DELETE in branch_a, "local delete literal must live under the MERGED gate"
        assert REMOTE_DELETE in branch_a, "remote delete literal must live under the MERGED gate"
        assert LOCAL_DELETE not in branch_b, "local delete leaked into the no-PR branch"
        assert REMOTE_DELETE not in branch_b, "remote delete leaked into the no-PR branch"
        assert LOCAL_DELETE not in branch_c, "local delete leaked into the unmerged branch"
        assert REMOTE_DELETE not in branch_c, "remote delete leaked into the unmerged branch"

        # DESIGN-INTENT (verb-family hardening, NOT over-fitting): the exact
        # literals above only catch a VERBATIM copy of a minted delete migrating
        # into B/C. The pin's stated contract is broader — "a delete must NEVER
        # fire without a verified MERGED" — so a REWORDED / RE-PLACEHOLDERED
        # destructive verb leaking into B/C (e.g. `git branch -D <local>`,
        # `git branch --delete --force <branch>`, `git push origin --delete
        # <branch>`, `git push origin :<branch>`) is the SAME data-loss
        # regression and must also trip. Positive control first so the
        # confinement assertions can't degrade into a vacuous no-op if the delete
        # machinery is ever removed from slice A.
        assert LOCAL_DELETE_VERB.search(branch_a), "positive control: a local force-delete verb must exist in the MERGED slice"
        assert REMOTE_DELETE_VERB.search(branch_a), "positive control: a remote-delete verb must exist in the MERGED slice"
        assert not LOCAL_DELETE_VERB.search(branch_b), "a local delete verb (any wording) leaked into the no-PR branch"
        assert not REMOTE_DELETE_VERB.search(branch_b), "a remote delete verb (any wording) leaked into the no-PR branch"
        assert not LOCAL_DELETE_VERB.search(branch_c), "a local delete verb (any wording) leaked into the unmerged branch"
        assert not REMOTE_DELETE_VERB.search(branch_c), "a remote delete verb (any wording) leaked into the unmerged branch"

    def test_cleanup_force_delete_is_superseded_not_quoted(self, branch_a):
        # DESIGN-INTENT: worktree-cleanup's own force-delete option is
        # superseded by the minted prompt, which is the single authorized path.
        # The line must REFERENCE that option, never QUOTE it: a quotation is a
        # cross-surface literal that drifts on the skill's next legitimate
        # reword (its branch-delete options line was reworded in this change,
        # orphaning the previous quotation). This pins the contract on wrap-up's
        # side only, so a skill reword cannot red it while the contract holds.
        assert "superseded" in branch_a, (
            "branch A no longer states that worktree-cleanup's force-delete "
            "option is superseded by the minted prompt"
        )
        assert "single authorized force-delete path" in branch_a, (
            "branch A no longer names the minted prompt as the single "
            "authorized force-delete path"
        )
        assert '"force delete:' not in branch_a.lower(), (
            "branch A quotes worktree-cleanup's options text again; the "
            "quotation drifted once already, so this reference must stay "
            "self-contained"
        )

    def test_no_bundled_compound_delete(self, step6):
        # DESIGN-INTENT: the merge-guard mints a single-target, single-leg
        # delete; bundling the two deletes into one approval is refused by the
        # guard (over-blocking a faithful click) or ships an unrecognized
        # compound. Assert the two REAL minted literals are never joined into
        # one command. The prose's pedagogical anti-pattern uses X/R
        # placeholders — distinct from the real <branch>/<remote> form — so it
        # is intentionally not matched here.
        assert f"{LOCAL_DELETE} && {REMOTE_DELETE}" not in step6, (
            "step 6 joins the two deletes with &&; each delete is its own single-leg approval"
        )
        assert f"{LOCAL_DELETE}; {REMOTE_DELETE}" not in step6, (
            "step 6 joins the two deletes with ;; each delete is its own single-leg approval"
        )

    def test_no_pr_branch_preserves_branch(self, branch_b):
        # DESIGN-INTENT: a worktree with no PR may hold UNMERGED local work, so
        # its branch must be preserved (worktree cleanup only, no delete).
        # Detects a future edit that drops the preservation guarantee. Delete
        # ABSENCE for branch B is asserted in the confinement test above.
        assert "preserved" in branch_b
        assert "/PACT:worktree-cleanup" in branch_b

    def test_unmerged_branch_pauses_and_preserves_worktree(self, branch_c):
        # DESIGN-INTENT: an open / closed-unmerged PR must NOT trigger cleanup;
        # it writes session_paused and preserves the worktree so in-review work
        # is not discarded. Detects a future edit that lets an unmerged PR fall
        # through to worktree teardown or a delete.
        assert "Skip worktree cleanup" in branch_c
        assert "session_paused" in branch_c

    def test_fork_resolution_uses_no_hardcoded_remote(self, branch_a):
        # DESIGN-INTENT: the remote is resolved by owner/repo-slug match against
        # `git remote -v`, never a hardcoded `origin` / fork. A hardcoded remote
        # could push --delete against the wrong remote or fail on a fork PR.
        # Also a SACROSANCT generic-consumer requirement (shipped command bodies
        # must not hardcode the maintainer's own remote).
        assert "git remote -v" in branch_a
        assert "no hardcoded remote name" in branch_a

    def test_ff_only_main_sync_refuses_non_fast_forward(self, branch_a):
        # DESIGN-INTENT: the post-delete main sync is --ff-only so a divergent
        # history surfaces as an anomaly instead of a silent auto-merge/rebase.
        # Detects removal of the --ff-only guard or its report-and-stop clause.
        # "anomaly" alone is churny wording; the load-bearing SAFETY behavior is
        # "never auto-merge or rebase" — pin that so a reword that keeps the word
        # "anomaly" but drops the no-auto-resolve guarantee still trips.
        assert "git pull --ff-only origin main" in branch_a
        assert "anomaly" in branch_a
        assert "never auto-merge or rebase" in branch_a

    def test_step6_gated_on_step5_drain(self, step6):
        # DESIGN-INTENT: the ENFORCEMENT-POINT half of the concurrency ordering
        # invariant. test_concurrent_gated_split... pins the invariant in step 1
        # (the note) and step 5 (the drain gate); THIS pins the step-6 side — the
        # destructive step must itself declare it is gated on the step-5 drain,
        # so a future edit can't drop step 6's own guard while leaving step 5's
        # wording intact and silently let worktree teardown run before the
        # harvest has read what it would destroy.
        assert "gated on the step-5 drain-confirmation" in step6


class TestSingleSaveSignalContract:
    """The single-save retrospective handoff: hold-until-signal, the mandatory
    exactly-one-signal rule, graceful degradation, and the concurrent/gated
    split that keeps destructive steps behind the drain gate."""

    def test_consolidation_task_holds_until_signal(self, step1):
        # DESIGN-INTENT: the secretary holds the single consolidation write until
        # it receives EITHER the retrospective payload OR the skip-marker.
        # Removing the hold reverts to the completion-ordering race (the harvest
        # finalizes before the retrospective arrives -> two saves, or the
        # retrospective is lost).
        assert "Hold finalization of that write" in step1
        assert "EITHER the retrospective payload OR" in step1

    def test_graceful_degradation_never_hang_never_drop(self, step1):
        # DESIGN-INTENT: the worst-case bound — if neither signal arrives the
        # secretary finalizes without the retrospective, and a late payload is
        # saved as a follow-up write. Guarantees the hold can never hang and the
        # retrospective can never be silently dropped.
        assert "Graceful degradation" in step1
        assert "never hang, never drop" in step1

    def test_mandatory_exactly_one_end_of_step4_signal(self, step4):
        # DESIGN-INTENT: step 4 ALWAYS emits exactly one signal (payload on the
        # normal path, skip-marker on the trivial path). This is what makes the
        # message-based hold both race-free and deadlock-free. Removing the rule
        # lets the secretary hang (no signal) or finalize early (loses the
        # retrospective).
        assert "Always send exactly one end-of-step-4 signal" in step4

    def test_skip_path_sends_release_marker(self, step4):
        # DESIGN-INTENT: the trivial-session skip path MUST send the "no
        # retrospective this session" marker; it is the signal that releases the
        # secretary's hold when there is no retrospective. Load-bearing, not
        # cosmetic — without it a trivial session hangs the secretary forever.
        assert "Skip when" in step4
        assert "no retrospective this session" in step4

    def test_single_save_via_sendmessage_not_second_task(self, step4):
        # DESIGN-INTENT: the retrospective is folded into the in-flight
        # consolidation via SendMessage as ONE write — NOT a second save task.
        # Detects a reversion to the eliminated two-save shape.
        assert "SendMessage" in step4
        assert "do NOT create a second save task" in step4

    def test_concurrent_gated_split_only_destructive_steps_wait(self, step1, step5):
        # DESIGN-INTENT: the concurrency win removes a false serialization —
        # steps 2-4 run while the harvest is in flight; ONLY the destructive
        # steps (6/7) wait on the step-5 drain. The correctness invariant (no
        # destructive step runs before the harvest reads what it would destroy)
        # must survive in both the step-1 note and the step-5 gate. Detects a
        # future edit that re-serializes, or moves a destructive step above the
        # drain gate.
        correctness = "no destructive step may run before the harvest has read what it would destroy"
        assert "Concurrent, not serialized" in step1
        assert correctness in step1
        assert correctness in step5
        # step 5 is the single drain-gate that the destructive steps 6/7 wait on
        assert "step 6" in step5
        assert "step 7" in step5
