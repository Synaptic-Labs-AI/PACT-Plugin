"""Agent-facing identity guidance in the pact-memory skill and its release notes.

Location: pact-plugin/tests/test_memory_skill_identity_guidance.py

The pact-memory SKILL.md is loaded into agent sessions as instructions, and
the release notes are what a user reads before upgrading. Each arm binds one
clause an agent or a user acts on, and where the clause describes the code,
the arm measures the code beside it.

Markdown heading lines are dropped, backticks are removed and whitespace is
collapsed before any search, so a heading cannot satisfy its own clause and a
re-wrap does not red an arm.
"""

from __future__ import annotations

import re
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = PLUGIN_ROOT / "skills" / "pact-memory"
SKILL = SKILL_DIR / "SKILL.md"
SECRETARY = PLUGIN_ROOT / "agents" / "pact-secretary.md"
CHANGELOG = PLUGIN_ROOT.parent / "CHANGELOG.md"


def _flatten(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("`", "")).strip()


def _body(path: Path) -> str:
    lines = [
        line for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]
    return _flatten("\n".join(lines))


def _between(path: Path, start: str, end: str) -> str:
    text = path.read_text(encoding="utf-8")
    assert start in text and end in text, (start, end)
    return _flatten(text.split(start, 1)[1].split(end, 1)[0])


def _table_row(path: Path, first_cell: str) -> str:
    rows = [
        line for line in path.read_text(encoding="utf-8").splitlines()
        if _flatten(line).startswith(f"| {first_cell} |")
    ]
    assert len(rows) == 1, (first_cell, rows)
    return _flatten(rows[0])


def _release_section() -> str:
    """The newest release section: from the first version heading to the next."""
    text = CHANGELOG.read_text(encoding="utf-8")
    parts = re.split(r"(?m)^## v\d+\.\d+\.\d+", text)
    assert len(parts) > 2, "no release sections found"
    return _flatten(parts[1])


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
        block = source.split("self._project_id_shape = (", 1)[1][:300]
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
        after = _body(SKILL).split(clause, 1)[1][:400]
        assert "add an origin remote" in after
        assert "ask the user to write a canonical id" in after
        notes = _release_section()
        assert "include section" in notes
        assert "no origin" in notes.split("include section", 1)[0][-200:]


class TestAnUnusableOriginKeepsTheFolderName:
    def test_the_release_notes_list_it_with_the_folder_name_cases(self):
        """RED WHEN the notes list an origin git cannot use among the
        refusals: the code binds the folder name for it."""
        from scripts import project_identity as pi

        assert "so it uses its folder-name id" in _flatten(pi.UNUSABLE_ORIGIN_DETAIL)
        assert "so it uses its folder-name id" in _flatten(pi.LOOPBACK_ORIGIN_DETAIL)
        notes = _release_section()
        kept = notes.split("keeps its folder name", 1)[0][-420:]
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
        source = (SKILL_DIR / "scripts" / "database.py").read_text(encoding="utf-8")
        assert '"vectors_pending"' in source
        rules = _between(SKILL, "`project-id rekey` rules:", "Decline remedies.")
        assert (
            "vectors_pending counts the moved memories whose search vector "
            "stayed under the old id"
        ) in rules
        assert "Do not run the rekey again for it" in rules
        assert '"vectors_unread"' in source
        assert (
            "When vectors_unread is true the vector table could not be opened "
            "and the count is an upper bound"
        ) in rules


class TestTheExitCodeTableMatchesTheCli:
    def _codes(self, error: str) -> set:
        source = (SKILL_DIR / "scripts" / "cli.py").read_text(encoding="utf-8")
        found = re.findall(rf'"{error}",.{{0,200}}?exit_code=(\d)', source, flags=re.S)
        assert found, error
        return set(found)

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
        after = body.split(clause, 1)[1][:300]
        assert "earlier_id" in after
        assert "only with the user's explicit approval" in after
        unplaced = body.split(clause, 1)[1][:900]
        assert "When nothing places it, a notice names it with no command" in unplaced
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
    def test_the_skill_names_the_key_list_and_search_carry(self):
        """RED WHEN an empty result from a session with no project id carries
        a record the skill does not tell the reader to look for."""
        source = (SKILL_DIR / "scripts" / "cli.py").read_text(encoding="utf-8")
        assert '"identity_declined"' in source
        body = _body(SKILL)
        assert (
            "list and search then carry identity_declined on stdout beside "
            "result: {decline_reason, folder_bucket, memory_count}"
        ) in body
        assert "folder_bucket is this checkout's folder-name bucket, which no read sees" in body

    def test_the_skill_says_when_the_folder_bucket_is_null(self, tmp_path):
        """RED WHEN the report's bucket can be null and the skill describes it
        only as a bucket name."""
        from scripts.memory_api import PACTMemory

        memory = object.__new__(PACTMemory)
        memory._legacy_project_basename = "widget"
        memory._db_path = tmp_path / "memory.db"
        # No pin remedies the decline.
        memory._decline_reason = {"override_path": None}
        assert memory._declined_bucket_census()[0] is None
        # A pin would remedy it, and the bucket holds no memories.
        memory._decline_reason = {"override_path": str(tmp_path / "pact-project-id")}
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
        assert "warnings.append(unattributed_note)" in source
        rules = _between(SKILL, "`project-id rekey` rules:", "Decline remedies.")
        assert (
            "When the rekey says that memories in --from came from no recorded "
            "session, that sentence is in warnings too"
        ) in rules

    def test_the_rekey_rules_name_the_warnings_list(self):
        source = (SKILL_DIR / "scripts" / "cli.py").read_text(encoding="utf-8")
        assert '"warnings"' in source
        rules = _between(SKILL, "`project-id rekey` rules:", "Decline remedies.")
        assert "the result's warnings list" in rules

    def test_the_core_worktree_remedy_is_the_users(self):
        """RED WHEN the CLI tells the reader to unset core.worktree and the
        skill does not say who may run it."""
        assert "When a remedy names core.worktree, the user changes the setting, not an agent." in _body(SKILL)
