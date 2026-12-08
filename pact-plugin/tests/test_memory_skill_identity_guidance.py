"""Agent-facing identity guidance in the pact-memory skill and its release notes.

Location: pact-plugin/tests/test_memory_skill_identity_guidance.py

The pact-memory SKILL.md is loaded into agent sessions as instructions, and
the release notes are what a user reads before upgrading. Each arm binds one
clause an agent or a user acts on, and where the clause describes the code,
the arm measures the code beside it.

Markdown heading lines are dropped, backticks are removed and whitespace is
collapsed before any search, so a heading cannot satisfy its own clause and a
re-wrap does not red an arm. A `#` line inside a code fence is a shell
comment and is kept. `_table_row` alone reads raw lines: it returns one line
that starts with `|`, which no heading does.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.test_memory_skill_prose_agreement import _body_lines, _text_body_lines

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = PLUGIN_ROOT / "skills" / "pact-memory"
SKILL = SKILL_DIR / "SKILL.md"
SECRETARY = PLUGIN_ROOT / "agents" / "pact-secretary.md"
CHANGELOG = PLUGIN_ROOT.parent / "CHANGELOG.md"


def _flatten(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("`", "")).strip()


def _body(path: Path) -> str:
    return _flatten("\n".join(_body_lines(path)))


def _between(path: Path, start: str, end: str) -> str:
    """The text between two anchors, which may themselves be headings, with
    the heading lines inside it dropped. Both anchors must sit outside a code
    fence, so the region opens outside one: an anchor inside a fence fails
    here."""
    text = path.read_text(encoding="utf-8")
    assert start in text and end in text, (start, end)
    before, rest = text.split(start, 1)
    region = rest.split(end, 1)[0]
    for anchor, lead in ((start, before), (end, before + start + region)):
        # A heading line is dropped outside a fence and kept inside one.
        assert _text_body_lines(lead + "\n# probe")[-1] != "# probe", f"{anchor!r} sits inside a code fence"
    return _flatten("\n".join(_text_body_lines(region)))


def _sets_key(script: str, key: str, source: str | None = None, beside: str | None = None) -> bool:
    """Whether the memory script `script` (or `source`, when given) sets
    `key`: a dict literal holds it as a key, or a statement assigns to
    `<name>["<key>"]`. The key inside a string, a comment or a docstring does
    not count, and neither does a read of it. With `beside`, only a dict
    literal that holds both keys counts, either of them directly or in a dict
    literal it spreads with `**` (either branch of a conditional spread
    included), so one result is told from another that sets the same key. A
    dict that is the value of a key is another result: its keys do not
    count."""
    if source is None:
        source = (SKILL_DIR / "scripts" / script).read_text(encoding="utf-8")
    tree = ast.parse(source)
    if beside is not None:
        def spread(expr: ast.expr):
            if isinstance(expr, ast.IfExp):
                yield from spread(expr.body)
                yield from spread(expr.orelse)
            elif isinstance(expr, ast.Dict):
                yield expr

        def held(node: ast.Dict) -> set:
            keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
            for k, value in zip(node.keys, node.values):
                if k is None:
                    for inner in spread(value):
                        keys |= held(inner)
            return keys

        return any(
            isinstance(node, ast.Dict) and {key, beside} <= held(node)
            for node in ast.walk(tree)
        )
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict) and any(
                isinstance(k, ast.Constant) and k.value == key for k in node.keys):
            return True
        if (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)
                and isinstance(node.slice, ast.Constant) and node.slice.value == key):
            return True
    return False


def _table_row(path: Path, first_cell: str) -> str:
    rows = [
        line for line in path.read_text(encoding="utf-8").splitlines()
        if _flatten(line).startswith(f"| {first_cell} |")
    ]
    assert len(rows) == 1, (first_cell, rows)
    return _flatten(rows[0])


# The release these notes belong to. Written out, not read from plugin.json:
# a later release must not move these arms onto its own section.
RELEASE = "4.9.0"


def _release_section(text: str | None = None) -> str:
    """The section of the release these notes belong to, chosen by its
    version: a later release's section above it is not read in its place."""
    if text is None:
        text = CHANGELOG.read_text(encoding="utf-8")
    sections = re.split(r"(?m)^(?=## v\d+\.\d+\.\d+)", text)
    own = [part for part in sections if re.match(rf"## v{re.escape(RELEASE)}(?!\d)", part)]
    assert len(own) == 1, f"expected one v{RELEASE} section, found {len(own)}"
    return _flatten("\n".join(_text_body_lines(own[0].split("\n", 1)[1])))


def test_no_region_reader_returns_a_heading(tmp_path):
    """RED WHEN a heading line inside the release section, inside a
    `_between` region or inside the store bar reaches a search, where it
    could satisfy the clause it names, or `_sets_key` takes a mention or a
    read of a key for setting it, or `_between` accepts an anchor inside a
    code fence, or `_sets_key` with `beside` credits one dict with a key
    another dict sets, or with a key of a dict that is a key's value. The
    control: the body line beside each heading is returned, and each of the
    two ways of setting a key is read."""
    assert _release_section(
        f"## v{RELEASE}: title\n### The clause\nThe body.\n## v0.0.1\nOlder.\n"
    ) == "The body."
    page = tmp_path / "page.md"
    begin, end = "<!-- PACT_STORE_BAR_" + "BEGIN -->", "<!-- PACT_STORE_BAR_" + "END -->"
    page.write_text(
        f"Start:\n## The clause\nBetween.\nStop.\n{begin}\n### The clause\nBar.\n{end}\n",
        encoding="utf-8",
    )
    assert _between(page, "Start:", "Stop.") == "Between."
    assert _between(page, "Start:\n## The clause", "Stop.") == "Between."
    assert _store_bar(page) == "Bar."
    assert _sets_key("", "k", source='result = {"k": 1}\n')
    assert _sets_key("", "k", source='result["k"] = 1\n')
    assert not _sets_key("", "k", source='"""The "k" key."""\n# "k"\nvalue = result["k"]\ntext = \'"k"\'\n')
    two = 'first = {"k": 1, "a": 2}\nsecond = {**({"k": 1} if w else {}), "b": 2}\n'
    assert _sets_key("", "k", source=two, beside="a") and _sets_key("", "k", source=two, beside="b")
    assert not _sets_key("", "k", source='first = {"k": 1, "a": 2}\nsecond = {"b": 2}\n', beside="b")
    assert not _sets_key("", "k", source='result = {"k": 1, "detail": {"a": 2}}\n', beside="a")
    fenced = tmp_path / "fenced.md"
    fenced.write_text("Start:\nBetween.\n```\nStop.\n```\nAfter.\n", encoding="utf-8")
    assert _between(fenced, "Start:", "After.") == "Between. Stop."
    for start, end in (("Start:", "Stop."), ("Stop.", "After.")):
        with pytest.raises(AssertionError, match="sits inside a code fence"):
            _between(fenced, start, end)


def test_the_release_section_is_chosen_by_version():
    """RED WHEN the notes are read from whichever section is newest."""
    text = "# Notes\n\n## v9.9.9: later\n\nlater words\n\n## v4.9.0: this\n\nown words\n\n## v4.8.0: old\n\nold words\n"
    assert _release_section(text) == "own words"



class TestNoWordingRelativeToAChange:
    def test_the_instruction_files_name_the_old_folder_name(self):
        """RED WHEN an instruction file names a state by the change that
        ended it: the reader cannot tell which change is meant."""
        for path in (SKILL, SECRETARY):
            assert "pre-change" not in _body(path).lower(), path.name
        assert "old folder name that differs from its id" in _body(SKILL)


class TestTheInspectionBarNamesItsOneCliException:
    def _rules(self) -> str:
        return _between(SKILL, "### What you must not do, and why",
                        "### Why the two flags")

    def test_the_rule_against_cli_verbs_excepts_project_id_show(self):
        """RED WHEN the bar forbids every CLI verb for a count while the same
        file tells the reader to run `project-id show` on an empty result."""
        rules = self._rules()
        assert "Do not run a pact-memory CLI verb to inspect the store" in rules
        assert (
            "The one exception is project-id show: it reports the read scope "
            "and each populated project id with its memory count, and it "
            "creates and changes no store."
        ) in rules

    def test_the_exception_is_the_verb_the_empty_result_rule_runs(self):
        assert "WHEN A PROJECT RETURNS NO MEMORIES, run project-id show" in _body(SKILL)


class TestIdShapeIsDocumented:
    def _bullet(self) -> str:
        fields = _between(SKILL, "`project-id show` fields:",
                          "`project-id rekey` rules:")
        found = [part for part in fields.split(" - ") if part.startswith("id_shape")]
        assert len(found) == 1, found
        return found[0]

    def test_each_value_the_code_emits_is_named(self):
        """RED WHEN the code emits an `id_shape` the skill does not define."""
        source = (SKILL_DIR / "scripts" / "memory_api.py").read_text(encoding="utf-8")
        # The assignment's own parenthesised value, to its closing line.
        block = re.split(r"\n\s*\)\n", source.split("self._project_id_shape = (", 1)[1], maxsplit=1)[0]
        emitted = set(re.findall(r'"(\w+)"', block))
        emitted |= set(re.findall(r'self\._project_id_shape = "(\w+)"', source))
        assert emitted == {"canonical", "basename", "caller"}, emitted
        bullet = self._bullet()
        for value in sorted(emitted) + ["null"]:
            assert re.search(rf"\b{value}\b", bullet), (value, bullet)

    def test_the_folder_name_shape_is_tied_to_its_value(self):
        bullet = self._bullet()
        assert "basename (a folder-name id)" in bullet
        assert "canonical (a host/owner/repo id)" in bullet


class TestAnIncludeSectionWithNoOriginDeclines:
    def test_the_code_declines_and_the_skill_and_notes_say_so(self, tmp_path):
        """RED WHEN a repository with no origin and an include section takes
        the folder name again, or when the documents stop stating the decline
        and its remedy."""
        from scripts import project_identity as pi

        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "config").write_text(
            "[core]\n\tbare = false\n[include]\n\tpath = extra.cfg\n",
            encoding="utf-8",
        )
        read = pi._absent_origin(str(git_dir))
        assert read.state == pi.ORIGIN_INCLUDE_ONLY
        assert read.state in pi._ORIGIN_DECLINE_DETAILS

        clause = (
            "A repository with no origin whose own .git/config holds an "
            "[include] or [includeIf] section declines with "
            "origin_unrepresentable and takes no folder-name id"
        )
        assert clause in _body(SKILL)
        # The remedy sentence is the second one after the clause, read whole.
        assert (
            clause + ": save is refused (PROJECT_IDENTITY_UNRESOLVED) and reads "
            "return empty results. To proceed, add an origin remote, or ask the "
            "user to write a canonical id to the file "
            "decline_reason.override_path names."
        ) in _body(SKILL)
        assert (
            "A repository with no origin whose own .git/config holds an include "
            "section refuses too, because an included file can set the origin on "
            "one branch and not another; add an origin remote or write the pin."
        ) in _release_section()


class TestAnUnusableOriginKeepsTheFolderName:
    def test_the_release_notes_list_it_with_the_folder_name_cases(self):
        """RED WHEN the notes list an origin git cannot use among the
        refusals: the code binds the folder name for it."""
        from scripts import project_identity as pi

        assert "so it uses its folder-name id" in _flatten(pi.UNUSABLE_ORIGIN_DETAIL)
        assert "so it uses its folder-name id" in _flatten(pi.LOOPBACK_ORIGIN_DETAIL)
        notes = _release_section()
        # The sentence that ends in the phrase, from its first word.
        kept = notes.split("keeps its folder name", 1)[0].rsplit(". ", 1)[-1]
        assert kept.startswith("A folder with no remote"), kept
        assert "an origin git cannot use" in kept, kept
        assert "an origin on this machine" in kept, kept


class TestStatusListsEveryPopulatedBucket:
    def test_the_status_row_and_the_notes_name_the_bucket_list(self):
        """RED WHEN `status` is described as counts for this project only:
        it lists every populated project id in the store."""
        source = (SKILL_DIR / "scripts" / "memory_api.py").read_text(encoding="utf-8")
        assert '"project_candidates": project_candidates,' in source
        row = _table_row(SKILL, "status")
        assert "project_candidates lists every populated project id in the store" in row
        notes = _release_section()
        assert re.search(r"status[^.]*every populated (bucket|project id)", notes), notes[:300]


class TestVectorsLeftBehindByARekeyAreDocumented:
    def test_the_rekey_rules_name_the_counter_and_what_not_to_do(self):
        """RED WHEN the rekey result carries a pending-vector count the skill
        does not explain: a reader re-runs the move, which changes nothing."""
        assert _sets_key("database.py", "vectors_pending")
        rules = _between(SKILL, "`project-id rekey` rules:", "Decline remedies.")
        assert (
            "vectors_pending counts the moved memories whose search vector "
            "stayed under the old id"
        ) in rules
        assert "Do not run the rekey again for it" in rules
        assert _sets_key("database.py", "vectors_unread")
        assert (
            "When vectors_unread is true the vector table could not be opened "
            "and the count is an upper bound"
        ) in rules


class TestTheExitCodeTableMatchesTheCli:
    def _codes(self, error: str) -> set:
        """The exit codes the CLI passes where it names `error`. Every call
        in cli.py that takes the name as a positional argument must pass a
        literal `exit_code=`: a call that leaves it out, or passes a
        variable, fails here rather than dropping out of the set. A name
        that reaches its call through a variable is not read."""
        import ast

        tree = ast.parse((SKILL_DIR / "scripts" / "cli.py").read_text(encoding="utf-8"))
        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and any(isinstance(arg, ast.Constant) and arg.value == error for arg in node.args)
        ]
        assert calls, error
        codes = [
            next((kw.value for kw in call.keywords if kw.arg == "exit_code"), None)
            for call in calls
        ]
        unread = [call.lineno for call, code in zip(calls, codes) if not isinstance(code, ast.Constant)]
        assert not unread, (error, unread)
        return {str(code.value) for code in codes}

    def test_text_that_is_not_json_is_bad_input(self):
        """RED WHEN the table files unparseable JSON under refusals while the
        CLI exits 2 for it, or the reverse."""
        assert self._codes("INVALID_JSON") == {"2"}
        assert "text that is not JSON (INVALID_JSON)" in _table_row(SKILL, "2")
        assert "invalid JSON" not in _table_row(SKILL, "1")

    def test_the_folder_name_bucket_write_refusal_is_a_refusal(self):
        """RED WHEN the table files the write refusal under bad input while
        the CLI exits 1 for it, or the reverse."""
        assert self._codes("LEGACY_BUCKET_WRITE_REFUSED") == {"1"}
        assert "LEGACY_BUCKET_WRITE_REFUSED" in _table_row(SKILL, "1")
        assert "LEGACY_BUCKET_WRITE_REFUSED" not in _table_row(SKILL, "2")
        assert "LEGACY_BUCKET_WRITE_REFUSED, exit 1 and write nothing" in _body(SKILL)
        notes = _release_section()
        assert "LEGACY_BUCKET_WRITE_REFUSED, exit 1" in notes
        assert "non-JSON input and" not in notes
        assert "an empty, non-JSON or non-object payload" in notes


class TestAPinThatHidesTheOriginNamedBucket:
    def test_the_skill_says_the_bucket_is_named_and_how_it_moves(self):
        """RED WHEN a pin written after memories exist leaves the bucket under
        the origin's own id unread and the skill does not say where it shows."""
        source = (SKILL_DIR / "scripts" / "memory_api.py").read_text(encoding="utf-8")
        # A fragment that sits inside one string literal of the warning.
        assert "own origin names. The pin gives this" in source
        body = _body(SKILL)
        clause = (
            "A pin that gives this checkout an id other than the one its own "
            "origin names leaves the bucket under the origin's id out of the "
            "read scope"
        )
        assert clause in body
        # What follows the clause, cut at the sentences that open each part
        # and at the sentence that opens the next subject.
        rest = body.split(clause + ". ", 1)[1]
        placed, unplaced_at = "When a file row here or a session recorded at this checkout places that bucket", "When nothing places it, a notice names it with no command"
        assert rest.startswith(placed), rest[:120]
        after = rest[:rest.index(unplaced_at)]
        unplaced = rest[rest.index(unplaced_at):rest.index("A populated bucket whose id differs")]
        assert "earlier_id" in after
        assert "only with the user's explicit approval" in after
        assert "Do not build a rekey command for it; tell the user" in unplaced
        assert "pass --from-another-repository only on the user's explicit approval" in unplaced
        cli = (SKILL_DIR / "scripts" / "cli.py").read_text(encoding="utf-8")
        assert '"pin_hidden_origin"' in cli
        assert (
            "list, search and sync carry it on stdout as pin_hidden_origin: "
            "{id, memory_count}"
        ) in unplaced

    def test_a_core_worktree_redirect_is_named_where_the_pin_is_not_read(self):
        """RED WHEN a checkout whose core.worktree names another folder gets
        no id and no pin read, and the skill's list of unread layouts omits it."""
        source = (SKILL_DIR / "scripts" / "memory_api.py").read_text(encoding="utf-8")
        assert "core.worktree names another folder" in source
        body = _body(SKILL)
        start = body.index("The file is never read, so nothing is reported,")
        sentence = body[start:body.index(".", body.index("resolved)", start)) + 1]
        assert (
            "when the repository's core.worktree names a folder other than the "
            "one holding its .git"
        ) in sentence


class TestADeclinedIdentityIsReportedOnStdout:
    def test_the_skill_names_the_key_each_verb_carries(self):
        """RED WHEN an empty result from a session with no project id carries
        a record the skill does not tell the reader to look for."""
        assert _sets_key("cli.py", "identity_declined")
        body = _body(SKILL)
        assert (
            "list, search and sync then carry identity_declined on stdout beside "
            "result: {decline_reason, folder_bucket, memory_count}"
        ) in body
        assert "folder_bucket is this checkout's folder-name bucket, which no read sees" in body

    def test_the_skill_says_when_the_folder_bucket_is_null(self, tmp_path):
        """RED WHEN the report's bucket can be null and the skill describes it
        only as a bucket name."""
        from scripts.database import db_connection, ensure_initialized
        from scripts.memory_api import PACTMemory

        # A real store with one memory filed under the folder name `widget`.
        store = tmp_path / "memory.db"
        with db_connection(store) as conn:
            ensure_initialized(conn)
            conn.execute(
                "INSERT INTO memories (context, project_id, created_at, updated_at) "
                "VALUES ('c', 'widget', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
            )
            conn.commit()
        pin = {"override_path": str(tmp_path / "pact-project-id")}
        memory = object.__new__(PACTMemory)
        memory._db_path = store
        memory._legacy_project_basename = "widget"
        # The control: a pin would remedy the decline and the bucket holds a
        # memory, so the bucket is named.
        memory._decline_reason = pin
        assert memory._declined_bucket_census()[0] == "widget"
        # No pin remedies the decline: null, though the bucket holds a memory.
        memory._decline_reason = {"override_path": None}
        assert memory._declined_bucket_census()[0] is None
        # A pin would remedy it, and the folder's bucket holds no memories.
        memory._decline_reason = pin
        memory._legacy_project_basename = "gadget"
        assert memory._declined_bucket_census()[0] is None
        source = (SKILL_DIR / "scripts" / "memory_api.py").read_text(encoding="utf-8")
        assert '"memory_count": census.get(bucket, 0) if bucket else 0' in source
        assert '"decline_reason": copy.deepcopy(self._decline_reason)' in source
        assert (
            "folder_bucket is null and memory_count is 0 when that bucket holds "
            "no memories or when decline_reason.override_path is null"
        ) in _body(SKILL)
        assert "decline_reason is null when no cause was recorded" in _body(SKILL)

    def test_the_rekey_rules_say_the_warnings_list_can_be_absent(self):
        """RED WHEN the result omits the key and the skill reads as if it
        were always there."""
        source = (SKILL_DIR / "scripts" / "cli.py").read_text(encoding="utf-8")
        assert 'if warnings else {}' in source
        rules = _between(SKILL, "`project-id rekey` rules:", "Decline remedies.")
        assert "The result has no warnings key when there is no warning." in rules

    def test_a_bucket_read_on_session_evidence_is_named_on_stdout(self):
        """RED WHEN a read returns rows another checkout may have written and
        the skill does not say which stdout record names their bucket."""
        source = (SKILL_DIR / "scripts" / "cli.py").read_text(encoding="utf-8")
        assert 'or (state or {}).get("included_unverified")' in source
        assert (
            "list, search and sync put the legacy_scope record of an "
            "included_unverified bucket on stdout, beside result; a verified "
            "bucket adds no key."
        ) in _body(SKILL)

    def test_the_rekey_rules_name_the_no_recorded_session_warning(self):
        source = (SKILL_DIR / "scripts" / "cli.py").read_text(encoding="utf-8")
        assert '"came from no recorded session"' in source
        assert '"sessions found in no session record while a prune ledger is "' in source
        assert "warnings.append(unattributed_note)" in source
        rules = _between(SKILL, "`project-id rekey` rules:", "Decline remedies.")
        assert (
            "When the rekey says that memories in --from came from no recorded "
            "session, or came from sessions found in no session record while a "
            "prune ledger is cut, that sentence is in warnings too"
        ) in rules

    def test_the_rekey_rules_name_the_warnings_list(self):
        """RED WHEN the rekey result that carries the moved counts stops
        setting a `warnings` key and the skill still sends the reader to it.
        `only_placed_here` is a key only that result sets; the result for an
        absent store sets `warnings` too and is not the one read here."""
        assert _sets_key("cli.py", "warnings", beside="only_placed_here")
        assert not _sets_key("cli.py", "store_absent", beside="only_placed_here")
        rules = _between(SKILL, "`project-id rekey` rules:", "Decline remedies.")
        assert "the result's warnings list" in rules

    def test_the_core_worktree_remedy_is_the_users(self):
        """RED WHEN the CLI tells the reader to unset core.worktree and the
        skill does not say who may run it."""
        assert "When a remedy names core.worktree, the user changes the setting, not an agent." in _body(SKILL)

class TestWhatAReadDoesToSearchVectors:
    def test_the_texts_name_every_vector_change_a_read_makes(self):
        """RED WHEN a read's catch-up changes the vector table in a way the
        release notes or the skill leave out."""
        source = (SKILL_DIR / "scripts" / "embedding_catchup.py").read_text(encoding="utf-8")
        assert "def _move_stranded_vectors(" in source
        assert "def _remove_vectors_without_memory(" in source
        # Each change is bounded to the projects the read covers.
        assert source.count("scope = catchup_projects_bound()") >= 3
        notes = _release_section()
        assert (
            "a read changes only search vectors, and only for its own projects: "
            "it adds missing ones, moves ones a rekey left under the old id and "
            "removes ones whose memory is gone"
        ) in notes
        assert "a read only adds missing vectors" not in notes
        assert (
            "a read can add vector rows, move them to a rekeyed id and remove "
            "ones whose memory is gone"
        ) in _body(SKILL)

HARVEST = PLUGIN_ROOT / "skills" / "pact-handoff-harvest" / "SKILL.md"


def _store_bar(path: Path) -> str:
    text = "\n".join(_body_lines(path))
    # Split, so this module does not itself hold a marker and read as a copy.
    begin, end = "<!-- PACT_STORE_BAR_" + "BEGIN -->", "<!-- PACT_STORE_BAR_" + "END -->"
    assert text.count(begin) == 1 and text.count(end) == 1, path.name
    return _flatten(text.split(begin, 1)[1].split(end, 1)[0])


class TestTheStoreBarNamesItsExceptions:
    def test_the_bar_allows_a_printed_rekey_command(self):
        """RED WHEN the bar forbids every --db-path and the section below it
        tells the reader to run a printed command that carries one."""
        assert (
            "its --db-path names the store the CLI resolved, so if you are told to "
            "run it, run it exactly as printed, its --db-path included. Never add "
            "--db-path to a command yourself."
        ) in _body(SKILL)
        assert (
            "The one exception is a project-id rekey command the CLI prints "
            "for you: if you are told to run it, run it exactly as printed, its "
            "--db-path included."
        ) in _store_bar(SKILL)

    def test_the_bar_allows_project_id_show(self):
        """RED WHEN the bar forbids every CLI verb and the section below it
        tells the reader to run one."""
        assert "The one exception is project-id show" in _body(SKILL)
        assert (
            "The one CLI verb outside this rule is project-id show: it "
            "creates and changes no store."
        ) in _store_bar(SKILL)


class TestTheHarvestSyncStepsReportWhatTheBriefingReports:
    PROJECTED_ZERO = "When sync shows projected: 0, report that to the team-lead."
    REPORT = (
        "When its output carries a legacy_scope or an earlier_ids list beside "
        "result, report that entry and the rekey command it names to the "
        "team-lead; do not run that command yourself."
    )
    NULL_ID = (
        "A null project_id means no project identity resolved: run the "
        "pact-memory project-id show command and"
    )

    def test_both_harvest_sync_steps_carry_the_briefing_instructions(self):
        """RED WHEN a sync run from a harvest step drops a report the same
        sync run from the briefing step makes."""
        briefing = _body(SECRETARY)
        assert self.REPORT in briefing and self.NULL_ID in briefing  # control
        harvest = _body(HARVEST)
        assert harvest.count("On empty, record the envelope's project_id beside sync_status") == 2
        assert harvest.count(self.REPORT) == 2
        # An empty projection is reported on its own: it can come with
        # neither list, and then there is no entry to report.
        assert briefing.count(self.PROJECTED_ZERO + " " + self.REPORT) == 1
        assert harvest.count(self.PROJECTED_ZERO + " " + self.REPORT) == 2
        assert harvest.count(self.NULL_ID) == 2

    COMMANDLESS = (
        "When its output carries identity_declined, pin_hidden_origin, "
        "setting_hidden_folder or case_variant_ids beside result, report that "
        "entry to the team-lead too; it names no command, so do not build one."
    )

    def test_every_sync_step_reports_each_record_a_sync_can_carry(self):
        """RED WHEN a sync can put a left-out bucket on stdout under a key a
        sync step does not tell its reader to report."""
        cli = (SKILL_DIR / "scripts" / "cli.py").read_text(encoding="utf-8")
        scope = cli.split("def _hidden_bucket_scope(", 1)[1].split("\ndef ", 1)[0]
        keys = set(re.findall(r'extra\["(\w+)"\]', scope)) | set(
            re.findall(r'\{"(\w+)": state\}', scope)
        )
        assert keys == {
            "legacy_scope",
            "earlier_ids",
            "identity_declined",
            "pin_hidden_origin",
            "setting_hidden_folder",
            "case_variant_ids",
        }
        assert _body(SECRETARY).count(self.COMMANDLESS) == 1
        assert _body(HARVEST).count(self.COMMANDLESS) == 2
        for key in keys:
            assert key in self.REPORT + self.COMMANDLESS, key

    def test_the_skill_and_the_notes_name_every_verb_that_carries_a_decline(self):
        """RED WHEN a verb puts identity_declined on stdout and the skill or
        the release notes leave that verb out."""
        cli = (SKILL_DIR / "scripts" / "cli.py").read_text(encoding="utf-8")
        # Every call of the helper, however its result reaches the envelope.
        assert len(re.findall(r"(?<!def )\b_hidden_bucket_scope\(memory\)", cli)) == 3  # list, search, sync
        assert "list, search and sync then carry identity_declined" in _body(SKILL)
        assert "list, search and sync add identity_declined" in _release_section()


class TestTheReleaseNotesListEveryFolderNameOrigin:
    def test_an_ftp_origin_is_listed(self):
        """RED WHEN an origin kind that keeps the folder name is missing from
        the release notes' list of them."""
        from scripts import project_identity

        for url in ("ftp://host.example/o/r.git", "ftps://host.example/o/r.git"):
            assert project_identity.classify_remote_origin(url)[0] == "no_portable_origin"
        assert "ftp origin" in _body(SKILL)  # control: the skill names it
        assert "an ftp:// or ftps:// remote" in _release_section()

class TestABucketThatDiffersOnlyByLetterCase:
    def test_the_skill_and_the_notes_name_the_record_and_the_remedy(self):
        """RED WHEN a read leaves out a bucket for its letter case and the
        reader is not told what the stdout record means or what to do."""
        cli = (SKILL_DIR / "scripts" / "cli.py").read_text(encoding="utf-8")
        api = (SKILL_DIR / "scripts" / "memory_api.py").read_text(encoding="utf-8")
        assert 'extra["case_variant_ids"] = variants' in cli
        assert "only by letter case, so it is NOT in this read scope" in api
        body = _body(SKILL)
        assert (
            "On a host other than github.com, a path whose letter case differs "
            "is another such spelling."
        ) in body
        assert (
            "list, search and sync carry it on stdout as case_variant_ids: a "
            "list of {id, memory_count}, absent when there is none."
        ) in body
        assert "No rekey command is offered for it; do not build one." in body
        notes = _release_section()
        assert "so two clones whose remotes differ only in case get different ids" in notes
        assert "in case_variant_ids (id, memory_count) on stdout for list, search and sync" in notes


class TestASavePrintsNoLeftOutBucketNotice:
    def test_the_skill_and_the_notes_say_where_a_save_carries_the_record(self):
        from scripts import memory_api

        assert hasattr(memory_api, "_LEGACY_NOTICES_QUIET")
        assert (
            "A save prints none of these lines; its envelope carries the "
            "record in project_scope.legacy_scope."
        ) in _body(SKILL)
        assert (
            "A save does not print these notices; its envelope carries the "
            "legacy_scope record."
        ) in _release_section()


class TestTheNotesStateWhatTheResolverTheStoreAndTheHooksDo:
    def test_loopback_names_and_ipv4_spellings(self):
        """RED WHEN the resolver treats a host name or an address spelling
        in a way the release notes do not state."""
        from scripts import project_identity

        assert project_identity.classify_remote_origin("https://ip6-localhost/o/r")[0] == "no_portable_origin"
        for url in ("https://0xc0.0xa8.1.1/o/r", "https://3232235777/o/r", "https://192.168.257/o/r"):
            assert project_identity.normalize_remote_url(url) == "192.168.1.1/o/r"
        notes = _release_section()
        assert "ip6-localhost" in notes
        assert "0xc0.0xa8.1.1, 3232235777 and 192.168.257 all give 192.168.1.1" in notes

    def test_a_pin_on_another_host_is_kept_as_written(self):
        """RED WHEN a pin off github.com is said, or left to be assumed, to
        fold as a remote does."""
        sentence = (
            "On any other host a pin is kept as written: a trailing .git or a "
            "numeric host spelling stays part of the id"
        )
        assert sentence + ", so it differs from the id the remote gives." in _body(SKILL)
        assert sentence in _release_section()

    def test_the_backlog_slug_shapes(self):
        """RED WHEN the backlog's slug for one of the remote shapes the notes
        name differs from what they say."""
        from shared.backlog import _slug_from_remote_url as slug

        assert slug("github.com:Own/Repo.git") == ("own", "repo")
        assert slug("https://www.github.com/Own/Repo") == ("own", "repo")
        for owner in ("a.b", "-own", "a" * 40):
            assert slug(f"https://github.com/{owner}/repo") is None, owner
        assert slug("https://github.com/" + "a" * 39 + "/repo") == ("a" * 39, "repo")
        assert (
            "A userless scp remote (github.com:owner/repo) and a www.github.com "
            "remote now give a slug; an owner that holds a ., starts with - or "
            "is longer than 39 characters gives none; and the owner and "
            "repository names come back lower-cased."
        ) in _release_section()

    def test_a_git_link_that_names_no_repository_is_passed_over(self):
        assert (
            "A .git link in a subfolder that points nowhere, or at a folder that "
            "is no git directory, is passed over, as git passes over it, and the "
            "checkout is judged by the .git above it."
        ) in _release_section()

    def test_a_bare_repository_has_no_claude_md_root_unless_it_is_a_folders_git(self, tmp_path):
        """RED WHEN a start inside a bare repository is given a project
        CLAUDE.md root, or the one kept at `<folder>/.git` stops answering
        `<folder>`. Real repositories, real git."""
        from shared import project_scope

        def git(*args):
            subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                check=True, capture_output=True, env=project_scope.git_env_without_location(),
            )

        source = tmp_path / "source"
        git("init", "-q", str(source))
        git("-C", str(source), "commit", "-q", "--allow-empty", "-m", "first")
        bare = tmp_path / "bare.git"
        git("clone", "-q", "--bare", str(source), str(bare))
        folder = tmp_path / "folder"
        folder.mkdir()
        git("clone", "-q", "--bare", str(source), str(folder / ".git"))
        assert project_scope.memory_root_of(bare) == (None, "unverified")
        assert project_scope.memory_root_of(folder / ".git") == (folder, None)
        assert (
            "A session started inside a bare repository, which has no working "
            "tree, gets no project CLAUDE.md root and reports unverified, except "
            "in a bare repository kept at <folder>/.git, where the root is <folder>."
        ) in _release_section()

    def test_only_a_first_start_dates_a_session(self):
        """RED WHEN a session start written at a resume or a compaction dates
        a session and the notes still call such a session evidence."""
        context = (PLUGIN_ROOT / "hooks" / "shared" / "pact_context.py").read_text(encoding="utf-8")
        assert '_FIRST_START_SOURCES = (None, "startup", "clear", "fork")' in context
        assert (
            "A session whose start SessionStart did not record (its journal "
            "begins with a prompt's record, as after a healed session record, "
            "with a resume or a compaction, or any other event) dates nothing "
            "and is not evidence."
        ) in _release_section()

    def test_the_cleanup_ledger_line_is_durable_before_the_folder_goes(self):
        notes = _release_section()
        # Each pin is a whole sentence, subject first: a fragment from the
        # middle stays present when the sentence is negated from its start.
        assert (
            "A line is flushed to disk before the folder is removed, and a line "
            "that cannot be flushed keeps the folder."
        ) in notes
        assert (
            "A project folder that cannot be examined keeps its line; an absent "
            "one, a drive that is not mounted included, drops it."
        ) in notes
        assert "A ledger replaced by something that is not a regular file is reported as a fault." in notes

    def test_the_telegram_check_names_the_variables_it_ignores(self):
        config = (PLUGIN_ROOT / "telegram" / "config.py").read_text(encoding="utf-8")
        names = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")
        assert f"_GIT_LOCATION_VARIABLES = {names!r}".replace("'", '"') in config
        notes = _release_section()
        for name in names:
            assert name in notes, name

    def test_store_faults_on_either_driver_and_a_setup_that_recovers(self):
        notes = _release_section()
        assert "A read's store-fault remedies are given on the standard-library sqlite driver too." in notes
        assert ". setup reports ready when the repeat it runs to name the cause succeeds." in notes

    def test_a_rekey_target_holding_a_control_character_is_refused(self):
        database = (SKILL_DIR / "scripts" / "database.py").read_text(encoding="utf-8")
        assert "holds a control character or a lone surrogate" in database
        assert (
            "A rekey --to GitHub id holding a control character or a lone "
            "surrogate is refused, exit 2, and nothing is moved."
        ) in _release_section()

    def test_the_catch_up_limit_and_its_unknown_answer(self):
        catchup = (SKILL_DIR / "scripts" / "embedding_catchup.py").read_text(encoding="utf-8")
        assert "limit: int = 20," in catchup and '"unembedded_unknown"' in catchup
        notes = _release_section()
        assert (
            "A pass embeds at most 20 memories, and a catch-up that cannot tell "
            "what is left reports that as unknown, not as no work."
        ) in notes

    def test_an_update_that_changes_the_project_prints_no_notice(self):
        assert "An update that changes project_id prints none of these lines." in _body(SKILL)
        assert "An update that changes project_id prints none either." in _release_section()

    def test_an_id_the_user_chose_claims_no_clone_by_origin(self):
        api = (SKILL_DIR / "scripts" / "memory_api.py").read_text(encoding="utf-8")
        assert 'self._project_id_source in ("supplied", "user setting")' in api
        assert (
            "A session whose id was supplied, or comes from the user-scope "
            "project_id setting, counts no other clone as its own by origin url."
        ) in _release_section()


class TestTheNotesStateTheRemoteWriteAndStoreEdges:
    """Each sentence is pinned whole, subject first; the behaviour it states
    is measured by the test module of the code that makes it true."""

    SENTENCES = (
        "On an ssh remote a ~ path is the login's home and keeps the login "
        "(alice@box:~/proj gives box/~alice/proj). The login is then part of the "
        "id and is shown wherever the id is shown; a pin gives the checkout "
        "another id.",
        "A host alias, an insteadOf alias or a non-default port on a host other "
        "than GitHub's also stays in the id, and project-id show names the pin "
        "that joins them, in a session too:",
        "A GitHub remote on a port GitHub serves nothing on binds no id of its "
        "own such as github.com:81/o/r; a pin written with such a port keeps "
        "its id.",
        "An empty remote.origin.url in an included config file is skipped, as "
        "every included value is; an empty url in the repository's own config "
        "declines.",
        "A user-scope project_id setting with no visible character (only "
        "whitespace, or invisible format characters such as a byte-order mark "
        "or a zero-width space) is refused and reported with the reason empty; "
        "a folder name that also holds such a character, or has spaces round "
        "it, is kept as written.",
        "A user-scope project_id setting that is a folder name other than the "
        "folder's own name leaves the folder's own bucket out of reads; when "
        "that bucket holds memories a read names it once on stderr with its "
        "count, and list, search and sync carry it on stdout as "
        "setting_hidden_folder (id, memory_count), with no rekey command.",
        "The folder's own bucket that a folder-name user-scope setting hides "
        "counts among those rows.",
        "A folder whose .git file names another checkout's .git directory is "
        "declined by the memory store and accepted by the backlog, on purpose: "
        "the backlog file holds no memory rows, and its key is the folder "
        "holding the git dir, so that folder and the checkout it names share "
        "one backlog file, as a git init --separate-git-dir pair does.",
        "A bare repository with no usable remote is filed under its bare "
        "directory's name without one trailing .git (a for repos/a.git), "
        "the same from every worktree and from the bare directory itself, "
        "so bare directories kept side by side in one folder each have "
        "their own id.",
        "A bare directory whose name is then empty, starts with a dot, or holds "
        "a control character or a byte that is not valid UTF-8 is named for "
        "the folder that holds it (proj for "
        "proj/.bare with "
        "worktrees proj/main and proj/feature), the same name as before "
        "this release, so its existing memories stay in view.",
        "No other name is read that way: proj/bare.git is filed under "
        "bare, as is every repository laid out so; a pin gives each its own "
        "id.",
        "Before this release a worktree of repos/a.git was filed under "
        "repos. That bucket is now its old folder-name bucket and is judged "
        "as one: when worktrees of a sibling repository wrote it too, it is "
        "not read, a whole-bucket move is refused without "
        "--from-another-repository, and where memories are placed in this "
        "worktree the notice gives the command that moves only those "
        "(--only-placed-here).",
        "With no recorded session and no file row placing it, it is not read "
        "and is named with the whole-bucket project-id rekey command and the "
        "warning that another checkout of the same folder name may have "
        "written it.",
        "The backlog file keeps the name released versions used, so worktrees "
        "of repos/a.git and repos/b.git still share one backlog file "
        "(repos.json) although their memory ids are now a and b.",
        "A GitHub id written with a second : before its path "
        "(github.com:22:22/o/r) is refused as naming no GitHub repository.",
        "So is one whose port is not a number (github.com:22a/o/r, or a "
        "userless scp-style remote typed as an id, github.com:Own/Repo), by "
        "save, update and project-id rekey, where it used to be written under "
        "that text.",
        "A numeric port in a supplied id is read by its number on every host: "
        "leading zeros are dropped (h.example:081/o/r is filed as "
        "h.example:81/o/r, and github.com:022/o/r as github.com/o/r, 22 being "
        "a default GitHub port), and port 0 or a number above 65535 is refused "
        "as bad input.",
        "A bracketed (IPv6) host's port is read the same way "
        "([2001:db8::1]:081/o/r is filed as [2001:db8::1]:81/o/r).",
        "An scp-style remote given as a project id is refused as a remote "
        "whatever its port (git@h.example:0/o/r), not for its port.",
        "The session-start test of the ledger removes a leftover "
        ".prune-ledger-trial.* file that an earlier process left in the "
        "project's session folder when it was killed mid-test.",
        "A bracketed scp host that is not closed, or has text after the closing "
        "bracket (git@[github.comX:owner/repo), gives no id: it is refused as a "
        "host that is not a valid host name.",
        "An scp remote whose path has ~ as its second character is read as git "
        "sends it, without its first character: git@host:x~/repo and "
        "git@host:~/repo give one id, and git@host:a~b/repo is the home of b "
        "(host/~b/repo), not the id of ssh://git@host/a~b/repo.",
        "A user config.json saved with a UTF-8 byte-order mark is read, where "
        "its project_id setting used to be ignored with no notice.",
        "A session whose root is / and that has no portable origin gets no id, "
        "where it used to get an empty one.",
        "A hand-written .git file that points at another checkout's submodule "
        "git directory (<super>/.git/modules/<name>) gives no id either while "
        "that directory's core.worktree names its own checkout, as git writes "
        "it: the pin there is not read, so the file cannot take that "
        "submodule's pinned id.",
        "Where that setting was removed by hand, the file still binds the pin.",
        "A real submodule checkout keeps its pin, at the cost of one more git "
        "call when its identity is detected.",
        "So is a host in square brackets that is no IPv6 address (a bracketed "
        "name, an unclosed bracket, text after the closing bracket), which used "
        "to be named as an IPv6 literal.",
        "The shared-bucket warning uses a singular verb for one row (1 of its "
        "file rows lies in another checkout).",
        "So does the recorded-elsewhere clause (1 of its memories was written "
        "by sessions recorded at another existing folder).",
        "Sessions recorded at the checkout place it there, whatever its name, "
        "and it is then named as the id this checkout's own origin names, "
        "which the pin overrides, with its project-id rekey command; it is "
        "not called an earlier id or an earlier name of this repository.",
        "An excluded bucket that holds a memory placed in this checkout (one "
        "linked only to file rows here that are filed under another bucket) "
        "has its placed-only preview command (--only-placed-here) on stderr "
        "as well as in legacy_scope.rekey, and its warning then says No "
        "whole-bucket rekey command is printed.",
        "In a folder git names no repository for (a canonical user-scope "
        "setting in a plain folder), the notice and the rekey refusal for a "
        "bucket that is not read speak of this folder, where they used to "
        "speak of this repository, its clone and its linked worktrees; where "
        "sessions recorded there wrote the bucket, they say that no session "
        "can be dated there.",
        "sync --help describes the kept status.",
        "An update that carries a row's own stored folder-name project_id, or "
        "its own stored session_id, is accepted as no change, so a row read "
        "and written back whole is accepted.",
        "An update that changes a row's session_id in a folder-name bucket is "
        "accepted when the same update moves the row to a canonical id.",
        "A prefix shorter than the minimum is refused (PREFIX_TOO_SHORT) on an "
        "empty store too.",
        "An abbreviated flag, such as --app for --apply, is a usage error (exit "
        "2) on every command: flags must be written out.",
        "Its three other store reads report REKEY_FAILED too, where they used "
        "to report SYSTEM_ERROR.",
        "When a store cannot be opened and a -wal file sits beside it, the "
        "remedy also names write access to the store's directory, where SQLite "
        "must create the -shm file.",
        "An applied rekey that leaves vectors behind clears the session's "
        "catch-up marker, so the next memory command in the same session moves "
        "them.",
        "When the marker cannot be removed the rekey still exits 0, and its "
        "warning, on stderr and in warnings, says that the first memory "
        "command of the next session moves them, that no memory command in "
        "this session does, and why the marker could not be removed.",
        "The move runs no model, so it runs on a low-RAM machine too; it is "
        "skipped for a store that fails its integrity check.",
        "An scp-style remote given as a project id "
        "(git@github.com:owner/repo.git) is refused the same way (a project id "
        "is not a remote), and the value is not echoed.",
        "A folder-name id keeps its leading and trailing spaces in save and "
        "project-id rekey, so a rekey into ' proj' writes the bucket that "
        "folder's sessions read; an id holding a / is still trimmed.",
        "The warning from project-id show and project-id rekey names the cause "
        "only; the sentence about the Working Memory section being left as it "
        "is comes from sync alone.",
        "A session folder created within one tick of a coarse filesystem clock "
        "is seen by the next read of the session folders.",
        "When the ledger is created by that line, its folder entry is flushed "
        "too, so a crash at that moment cannot lose both the session folder and "
        "the record that it was removed.",
    )

    @pytest.mark.parametrize("sentence", SENTENCES)
    def test_the_notes_state_it(self, sentence):
        assert sentence in _release_section()

    def test_a_bare_repository_is_named_as_the_notes_and_the_skill_say(self):
        """RED WHEN the name of a bare repository with no usable remote stops
        being the one the notes and the skill give for `repos/a.git`,
        `proj/.bare` or `proj/bare.git`, or the skill drops the remedy for
        the last."""
        from scripts import database

        for common, name in (("/x/repos/a.git", "a"), ("/x/proj/.bare", "proj"), ("/x/proj/bare.git", "bare"),
                             ("/x/proj/a\tb.git", "proj"), ("/x/proj/a b.git", "a b"),
                             (os.fsdecode(b"/x/proj/a\xffb.git"), "proj")):
            assert database.bare_repository_name(common) == name, common
        assert (
            "A bare repository without a portable origin has one folder-name id, "
            "from the bare directory and from every worktree: the bare "
            "directory's name without one trailing .git (a for repos/a.git), or, "
            "when that leaves nothing, a name that starts with a dot "
            "(proj/.bare) or a name that holds a control character or a byte "
            "that is not valid UTF-8, the name of the folder holding the bare "
            "directory "
            "(proj). A bare directory named bare.git gives the id bare, shared "
            "with every repository laid out that way: when project-id show "
            "reports such an id, ask the user to write a canonical id to "
            "<git-common-dir>/pact-project-id."
        ) in _body(SKILL)

    def test_the_remote_shapes_answer_as_the_notes_say(self):
        """RED WHEN the resolver answers one of the remote shapes the notes
        name in another way."""
        from scripts import project_identity as identity

        assert identity.normalize_remote_url("git@[github.comX:owner/repo") is None
        assert identity.unrepresentable_detail("git@[github.comX:owner/repo") == "its host is not a valid host name"
        assert identity.normalize_remote_url("git@[host:2222]:owner/repo") == "host:2222/owner/repo"
        assert (
            identity.normalize_remote_url("git@host:x~/repo")
            == identity.normalize_remote_url("git@host:~/repo")
        )
        assert identity.normalize_remote_url("alice@box:~/proj") == "box/~alice/proj"
        from scripts import database

        for url in ("https://github.com:81/o/r", "ssh://git@github.com:2222/o/r"):
            assert identity.normalize_remote_url(url) is None, url
            assert identity.unrepresentable_detail(url).startswith(
                "GitHub serves nothing on that transport and port"), url
        assert identity.normalize_remote_url("https://example.com:8443/o/r") == "example.com:8443/o/r"
        assert database.pin_file_value(b"github.com:81/o/r") == ("github.com:81/o/r", None)
        with pytest.raises(ValueError, match="names no GitHub repository: it holds a second ':'"):
            database.folded_github_id("github.com:22:22/o/r", "project_id")
        for unnumbered in ("github.com:22a/o/r", "github.com:Own/Repo"):
            with pytest.raises(ValueError, match="is not a port number"):
                database.folded_github_id(unnumbered, "project_id")
        assert database.folded_github_id("github.com:022/o/r", "project_id") == "github.com/o/r"
        assert database.folded_github_id("github.com:081/o/r", "project_id") == "github.com:81/o/r"
        assert database.folded_github_id("github.com:65535/o/r", "project_id") == "github.com:65535/o/r"
        assert database.folded_github_id("h.example:081/o/r", "project_id") == "h.example:81/o/r"
        for unserved in ("github.com:0/o/r", "github.com:65536/o/r", "h.example:0/o/r", "h.example:65536/o/r"):
            with pytest.raises(ValueError, match="names no repository: its port is not a number from 1 to 65535"):
                database.folded_github_id(unserved, "project_id")
        assert identity.normalize_remote_url("git@host:a~b/repo") == "host/~b/repo"
        assert identity.normalize_remote_url("ssh://git@host/a~b/repo") == "host/a~b/repo"

    def test_a_user_setting_with_no_visible_character_is_refused_as_empty(self, tmp_path):
        """RED WHEN a setting of only whitespace or format characters is used
        as an id, or a name that holds a visible character is trimmed or
        refused."""
        from scripts import project_identity

        config = tmp_path / "config.json"
        for blank in ("   ", "\ufeff", "\u200b", " \u200b\u00a0"):
            config.write_text(json.dumps({"project_id": blank}), encoding="utf-8")
            ignored = []
            assert project_identity.read_user_setting(config, ignored) is None, repr(blank)
            assert [entry["reason"] for entry in ignored] == ["empty"], (blank, ignored)
        for name in (" proj ", "\u200bproj"):
            config.write_text(json.dumps({"project_id": name}), encoding="utf-8")
            ignored = []
            assert project_identity.read_user_setting(config, ignored) == name
            assert ignored == []


class TestTheNotesStateTheLaterRefusalsAndReports:
    """Each sentence is pinned whole, from its subject, beside the behaviour
    or the code line that makes it true."""

    def test_the_remote_spellings_the_parser_reads_or_refuses(self):
        from scripts import project_identity as pi

        notes = _release_section()
        assert pi.normalize_remote_url("git@[host.example:2222]:o/r") == pi.normalize_remote_url(
            "ssh://git@host.example:2222/o/r"
        ) == "host.example:2222/o/r"
        assert pi.classify_remote_origin("git@[host.example:0]:o/r")[0] == "no_portable_origin"
        assert (
            "An scp remote spelled with a bracketed host "
            "(git@[host:2222]:owner/repo) gives the id of its ssh:// spelling, "
            "where it used to be refused as an IPv6 literal; a port there that "
            "git cannot connect to makes the origin one git cannot use."
        ) in notes
        for url, mark in (("ssh://host.example/o/r?x", "?"), ("git://host.example/o/r?x", "?"),
                          ("git@host.example:o/r?x", "?"), ("ssh://host.example/o/r#x", "#")):
            assert pi.normalize_remote_url(url) is None, url
            assert pi.unrepresentable_detail(url) == f"its path holds a '{mark}', which can carry a credential", url
        assert (
            "A ? or a # in an ssh, git:// or scp remote path refuses too (its "
            "path holds a '?', which can carry a credential), where it used to "
            "land in the id as %3F or %23."
        ) in notes
        assert pi.unrepresentable_detail("https://host:80:90/o/r") == "its host is not a valid host name"
        assert (
            "An authority with two ports, such as host:80:90, is named as a "
            "host that is not a valid host name."
        ) in notes

    def test_a_url_is_no_project_id_and_a_short_prefix_is_refused(self):
        import pytest

        from scripts import database

        notes = _release_section()
        for url in ("https://github.com/o/r", "ssh://host/o/r"):
            with pytest.raises(ValueError, match="a project id is not a url"):
                database.validate_project_id_for_write(url)
        database.validate_project_id_for_write("github.com/o/r")  # control: an id passes
        assert (
            "A project id given to save or update as a url (anything holding "
            "://) is refused as bad input (INVALID_INPUT, exit 2) from every "
            "checkout; give the id as host/owner/repo or a folder name."
        ) in notes
        assert database.MIN_PREFIX_LENGTH == 7
        assert (
            "get with a prefix shorter than 7 characters is refused "
            "(PREFIX_TOO_SHORT, exit 1) before any read, so it prints no bucket "
            "notices. update and delete given a prefix print none of the notices "
            "about buckets a read leaves out."
        ) in notes

    def test_the_reports_the_code_makes(self):
        scripts = SKILL_DIR / "scripts"
        identity = (scripts / "project_identity.py").read_text(encoding="utf-8")
        for reason in ("too_long", "control_chars", "not_regular"):
            assert f'refused("{reason}")' in identity, reason
        cli = (scripts / "cli.py").read_text(encoding="utf-8")
        assert '_exit_store_fault(exc, store, "REKEY_FAILED")' in cli
        assert "{'entry' if len(memory_ids) == 1 else 'entries'}; only this report of it failed.\"" in cli
        assert '"section holds an entry the sync may not clear and was kept as it was; "' in cli
        assert '"Memory section as it was; only this report of it failed."' in cli
        assert 'mover = "the first memory command of the next session"' in cli
        assert '" No memory command in this session moves "' in cli
        assert "hidden bucket holds), sync reports 'kept' and leaves the file \"" in cli
        api = (scripts / "memory_api.py").read_text(encoding="utf-8")
        assert '"whole-bucket " if placed_command else "",' in api
        assert '+ list((getattr(self, "_setting_hidden_folder", None) or ())[:1])' in api
        assert '"{elsewhere} of its memories {were} written by sessions recorded at "' in api
        assert "f\"It is the id this checkout's own origin names, and the pin gives \"" in api
        assert '"git names no repository for this folder, so no session can be dated "' in api
        assert 'sorted(_sessions_here_or_fail(memory, state["candidate"], "SYSTEM_ERROR"))' in cli
        catchup = (scripts / "embedding_catchup.py").read_text(encoding="utf-8")
        assert 'QUERY_FAILED = "query_failed"' in catchup
        telegram = (PLUGIN_ROOT / "telegram" / "config.py").read_text(encoding="utf-8")
        assert 'key != "GIT_CEILING_DIRECTORIES"' in telegram
        notes = _release_section()
        for sentence in (
            (
                "A user-scope project_id setting that is too long, holds a control "
                "character, or sits in a config.json that is not a regular file is "
                "reported in override_ignored with the reason too_long, "
                "control_chars or not_regular, where it used to be dropped with no "
                "notice."
            ),
            (
                "project-id rekey reports a store fault met while counting rows as "
                "REKEY_FAILED (exit 3), like its other store faults."
            ),
            (
                "When sync has finished and then meets a store fault while reading "
                "the records for its report, it exits 3 and the message says what the "
                "sync did to the section: written, with how many entries; kept as it "
                "was, because it holds an entry the sync may not clear; or left as it "
                "was. project-id show, status and "
                "project-id rekey --only-placed-here exit 3 with the reason when "
                "the session records cannot be read, where they used to answer as "
                "if no session were recorded."
            ),
            (
                "A catch-up whose wider look for unembedded memories fails reports "
                "that it could not look, not that there was no work, and status "
                "keeps a catch-up's real outcome when a later read in the same "
                "process skips its own."
            ),
            (
                "It ignores an inherited GIT_CEILING_DIRECTORIES too, so a "
                "credentials file inside a repository is refused even when a "
                "ceiling would hide that repository."
            ),
        ):
            assert sentence in notes, sentence

    def test_the_sentences_with_no_single_code_line(self):
        notes = _release_section()
        for sentence in (
            (
                "A session filed under a folder-name id is not told its own bucket "
                "is hidden, or offered a move onto itself, when an earlier name of "
                "it differs only by letter case."
            ),
            (
                "The report is dropped too when the project's session folder is "
                "gone."
            ),
            (
                "A tab or a carriage return inside a value of the repository's "
                "config is read as written, as git 2.45 and later reads it."
            ),
            (
                "A checkout whose pin path is a directory, a FIFO or too large to "
                "read is not counted as the same owner as this one. A file path "
                "stored as bytes no longer breaks the count of evidence for a bucket."
            ),
            (
                "The store rule carried by every instruction file says to run a "
                "printed project-id rekey command exactly as printed only if you "
                "are told to run it. The secretary's briefing step and both harvest "
                "sync steps report projected: 0 on its own, and report a "
                "legacy_scope or earlier_ids entry with its command when the output "
                "carries one."
            ),
        ):
            assert sentence in notes, sentence
        assert "if you are told to run it, run it exactly as printed" in _store_bar(SKILL)


# The exact-text pins this module keeps: a function here that reads Python
# source or a docstring and looks a literal up in it must be listed with why
# a behaviour check cannot stand in for it.
_TIED_TO_CODE = (
    "the arm checks a sentence of the skill, the secretary or the release notes; the code literal beside it "
    "is the line that makes the sentence true, so a change to either side fails here and is reread"
)
_KEPT_TEXT_PINS = dict.fromkeys((
    "TestABucketThatDiffersOnlyByLetterCase.test_the_skill_and_the_notes_name_the_record_and_the_remedy",
    "TestADeclinedIdentityIsReportedOnStdout.test_a_bucket_read_on_session_evidence_is_named_on_stdout",
    "TestADeclinedIdentityIsReportedOnStdout.test_the_rekey_rules_name_the_no_recorded_session_warning",
    "TestADeclinedIdentityIsReportedOnStdout.test_the_rekey_rules_say_the_warnings_list_can_be_absent",
    "TestADeclinedIdentityIsReportedOnStdout.test_the_skill_says_when_the_folder_bucket_is_null",
    "TestAPinThatHidesTheOriginNamedBucket.test_a_core_worktree_redirect_is_named_where_the_pin_is_not_read",
    "TestAPinThatHidesTheOriginNamedBucket.test_the_skill_says_the_bucket_is_named_and_how_it_moves",
    "TestIdShapeIsDocumented.test_each_value_the_code_emits_is_named",
    "TestStatusListsEveryPopulatedBucket.test_the_status_row_and_the_notes_name_the_bucket_list",
    "TestTheHarvestSyncStepsReportWhatTheBriefingReports.test_every_sync_step_reports_each_record_a_sync_can_carry",
    "TestTheHarvestSyncStepsReportWhatTheBriefingReports.test_the_skill_and_the_notes_name_every_verb_that_carries_a_decline",
    "TestTheNotesStateTheLaterRefusalsAndReports.test_the_reports_the_code_makes",
    "TestTheNotesStateWhatTheResolverTheStoreAndTheHooksDo.test_a_rekey_target_holding_a_control_character_is_refused",
    "TestTheNotesStateWhatTheResolverTheStoreAndTheHooksDo.test_an_id_the_user_chose_claims_no_clone_by_origin",
    "TestTheNotesStateWhatTheResolverTheStoreAndTheHooksDo.test_only_a_first_start_dates_a_session",
    "TestTheNotesStateWhatTheResolverTheStoreAndTheHooksDo.test_the_catch_up_limit_and_its_unknown_answer",
    "TestTheNotesStateWhatTheResolverTheStoreAndTheHooksDo.test_the_telegram_check_names_the_variables_it_ignores",
    "TestWhatAReadDoesToSearchVectors.test_the_texts_name_every_vector_change_a_read_makes",
), _TIED_TO_CODE)

def test_each_kept_text_pin_names_a_pin_here():
    """Every function here that pins Python source or docstring text is in
    `_KEPT_TEXT_PINS` with a reason, and every function listed there still
    pins it."""
    import sys

    from fixtures.code_readers import kept_pin_mismatch

    assert kept_pin_mismatch(sys.modules[__name__], _KEPT_TEXT_PINS) == {"unlisted": [], "stale": []}
