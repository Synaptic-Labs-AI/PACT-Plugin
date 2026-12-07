"""
Agent-facing prose that must agree with what the pact-memory code emits.

Location: pact-plugin/tests/test_memory_skill_prose_agreement.py

The pact-memory SKILL.md and the secretary's agent file are loaded into agent
sessions as instructions. When they describe an envelope field or an exit code
the code does not produce, an agent looks for a key that is not there or reads
a failure as something else. Each arm here binds one load-bearing clause.

HOW THE ARMS READ THE PROSE. Markdown heading lines are dropped before any
search, so a heading cannot satisfy its own clause. Backticks are removed and
whitespace is collapsed on both sides, so a re-wrap or a backtick change does
not red an arm. Each pin is a substring: an arm reds when its pinned text
is deleted or changed. A change to the same sentence outside the pinned text
(a negation placed before it, a qualifier after it) is not seen, so a pin
starts at its sentence's subject wherever the sentence is the claim. A
negative pin (`not in`) catches only the retired wording it spells out; any
other rewording of the same claim passes it.
"""

import re
from helpers import CHILD_PYTHON
from pathlib import Path

import pytest

from scripts.project_identity import DECLINE_REASONS

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL = PLUGIN_ROOT / "skills" / "pact-memory" / "SKILL.md"
SECRETARY = PLUGIN_ROOT / "agents" / "pact-secretary.md"
SCRIPTS = PLUGIN_ROOT / "skills" / "pact-memory" / "scripts"

# The decline causes `project-id show` and `status` can carry in
# `decline_reason.reason`, taken from the code's own registry so a cause
# added there reds the row pin until SKILL.md names it.
DECLINE_TOKENS = tuple(sorted(DECLINE_REASONS))


def _flatten(text: str) -> str:
    """Backticks removed and whitespace collapsed."""
    return re.sub(r"\s+", " ", text.replace("`", "")).strip()


def _body_lines(path: Path) -> list:
    """The file's lines with every markdown heading line removed
    (`_text_body_lines`)."""
    return _text_body_lines(path.read_text(encoding="utf-8"))


def _text_body_lines(text: str) -> list:
    """The lines of `text` with every markdown heading line removed. A heading
    is a `#` run indented by at most three spaces: deeper is an indented code
    line. A line inside a code fence (``` or ~~~) is kept whatever it starts
    with: a `#` there is a shell comment, not a heading. A fence closes only
    on a line of its own marker with nothing after it: the other marker, or
    its own marker followed by a word, is fence content."""
    lines, fence = [], None
    for line in text.splitlines():
        stripped = line.lstrip()
        marker = next((m for m in ("```", "~~~") if stripped.startswith(m)), None)
        if fence is None and marker is not None:
            fence = marker
        elif fence is not None and marker == fence and not stripped.strip(marker[0] + " \t"):
            fence = None
        elif fence is None and len(line) - len(stripped) <= 3 and re.match(r"#{1,6}(\s|$)", stripped):
            continue
        lines.append(line)
    return lines


def test_body_lines_reads_headings_and_fences_as_markdown_does(tmp_path):
    """The one control for `_body_lines`. RED WHEN a heading outside a fence
    is kept, a `#` line inside either fence is dropped, a fence is closed by
    the other marker or by its own marker followed by a word, a `#word` or a
    four-space `#` line is read as a heading, or a heading indented by three
    spaces is kept."""
    page = tmp_path / "page.md"
    page.write_text(
        "# Title\nProse.\n```bash\n# a shell comment\n~~~\n```python\n# still inside\n```\n"
        "~~~\n# b\n```\n~~~\n## Section\n#hashtag\n    # indented code\n   # Indented heading\ntext\n",
        encoding="utf-8",
    )
    assert _body_lines(page) == [
        "Prose.", "```bash", "# a shell comment", "~~~", "```python", "# still inside", "```",
        "~~~", "# b", "```", "~~~", "#hashtag", "    # indented code", "text",
    ]


def _git_failing_the_origin_read(folder: Path, real_git: str) -> Path:
    """`folder`, holding a `git` that fails only `config --get-all
    remote.origin.url` and hands every other call to the real git. No layout
    makes that read fail while `rev-parse` succeeds, so this is the one way
    to reach that cause."""
    import os

    folder.mkdir()
    (folder / "git").write_text(
        "#!/bin/sh\n"
        'case "$*" in *"--get-all remote.origin.url"*) exit 2;; esac\n'
        f'exec "{real_git}" "$@"\n',
        encoding="utf-8",
    )
    os.chmod(folder / "git", 0o755)
    return folder


def _table_row(path: Path, first_cell: str) -> str:
    """The one table row whose first cell is `first_cell`, flattened."""
    rows = [
        line
        for line in _body_lines(path)
        if line.startswith("|")
        and _flatten(line.split("|")[1]) == first_cell
    ]
    assert len(rows) == 1, (
        f"expected exactly one table row whose first cell is {first_cell!r}, "
        f"found {len(rows)}"
    )
    return _flatten(rows[0])


def _body(path: Path) -> str:
    return _flatten("\n".join(_body_lines(path)))


def _section(path: Path, start: str, end: str) -> str:
    """The flattened body from the line `start` to the line `end`."""
    body = _body(path)
    assert body.count(start) == 1, f"expected one {start!r} in {path.name}"
    at = body.index(start)
    return body[at:body.index(end, at)]


def _show_fields() -> str:
    """The `project-id show` field list that follows the CLI table."""
    return _section(SKILL, "project-id show fields:", "project-id rekey rules:")


def _rekey_rules() -> str:
    """The `project-id rekey` rule list that follows the CLI table."""
    return _section(SKILL, "project-id rekey rules:", "Decline remedies.")


class TestDeclineReasonIsDocumentedAsEmitted:
    """The `project-id show` row names the shape and every cause."""

    def test_the_row_states_the_emitted_shape(self):
        row = _show_fields()
        assert (
            "decline_reason is {source, reason, override_path} whenever "
            "resolution declined for a named cause, and null otherwise"
        ) in row

    def test_the_retired_shape_is_gone(self):
        assert "{source, reason, override_path}" in _body(SKILL)
        assert "{reason, override}" not in _body(SKILL).lower()

    @pytest.mark.parametrize("token", DECLINE_TOKENS)
    def test_each_cause_is_named_in_the_field_list(self, token):
        assert token in _show_fields()

    REASON_LIST_START = "reason is one of "
    REASON_LIST_END = ", and override_path is"

    def _documented_reasons(self) -> set:
        row = _show_fields()
        start = row.index(self.REASON_LIST_START) + len(self.REASON_LIST_START)
        listed = row[start:row.index(self.REASON_LIST_END, start)]
        return {n.strip() for n in listed.replace(" or ", ", ").split(",") if n.strip()}

    def test_the_documented_causes_are_the_code_registry(self):
        """The row's list is exactly the registry: a stale or extra name reds."""
        assert self._documented_reasons() == set(DECLINE_REASONS)


class TestExitCodeThreeCoversBothVerbs:
    def test_row_three_names_project_file_and_rekey(self):
        row = _table_row(SKILL, "3")
        assert "project-file: this session's project memory file is unavailable" in row
        assert "project-id rekey: an operational failure; nothing was moved" in row

    def test_the_rekey_one_and_two_meanings_are_stated(self):
        rules = _rekey_rules()
        assert (
            "Exit codes: 0 clean plan or applied move, 1 refused (REKEY_REFUSED; "
            "PROJECT_IDENTITY_UNRESOLVED when no canonical identity resolves; "
            "DB_PATH_NOT_FOUND when --db-path names a store that is not present, "
            "and nothing is created), 2 bad input"
        ) in rules
        assert (
            "An omitted --to is accepted only when --from is this checkout's own "
            "legacy candidate and the bucket is verified"
        ) in rules


class TestExitCodeTableMatchesTheCli:
    """A real CLI run returns the documented exit code for the cases run
    here: success, an absent `--db-path` store, an unknown field, bad args,
    a missing or non-object payload, a missing or invalid `project-id`
    option, and a store fault. For those, a row that drifts from the CLI, or
    a CLI that moves the case to another code, fails here.

    NOT RUN HERE, and checked here against the table's text only: the
    refusals of row 1 (run in test_memory_cli_refusal_reporting.py) and a
    save whose read-back found no row (run in test_memory_cli.py)."""

    CLI = SCRIPTS / "cli.py"

    def _run(self, tmp_path, *args, test_process=False):
        import os
        import subprocess

        env = dict(os.environ)
        env.pop("PYTEST_CURRENT_TEST", None)
        if test_process:
            env["PYTEST_CURRENT_TEST"] = "exit-code-table (call)"
        env["PACT_TEST_MEMORY_DIR"] = str(tmp_path / "memory-home")
        project = tmp_path / "project"
        (project / ".claude").mkdir(parents=True, exist_ok=True)
        env["CLAUDE_PROJECT_DIR"] = str(project)
        return subprocess.run(
            [CHILD_PYTHON, str(self.CLI), *args],
            capture_output=True, text=True, timeout=120, env=env, cwd=project,
        )

    @staticmethod
    def _store(tmp_path):
        from scripts.database import db_connection, ensure_initialized

        store = tmp_path / "store.db"
        with db_connection(store) as conn:
            ensure_initialized(conn)
        return store

    def test_zero_is_success(self, tmp_path):
        store = self._store(tmp_path)
        result = self._run(tmp_path, "list", "--db-path", str(store))
        assert result.returncode == 0, result.stderr
        assert "| 0 | Success |" in SKILL.read_text(encoding="utf-8")

    def test_one_is_an_absent_db_path_store(self, tmp_path):
        result = self._run(tmp_path, "list", "--db-path", str(tmp_path / "absent.db"))
        assert result.returncode == 1, result.stderr
        assert "a --db-path store that is not present" in _table_row(SKILL, "1")

    def test_two_is_an_unknown_field(self, tmp_path):
        store = self._store(tmp_path)
        result = self._run(tmp_path, "save", '{"foo": 1}', "--db-path", str(store))
        assert result.returncode == 2, result.stderr
        assert "unknown field name" in _table_row(SKILL, "2")

    def test_two_is_bad_args_and_a_missing_or_non_object_payload(self, tmp_path):
        """RED WHEN 'bad args' moves back to row 1, or row 2 stops naming a
        missing payload or a payload that is not a JSON object."""
        store = self._store(tmp_path)
        for args in (
            ("save", "--db-path", str(store)),
            ("save", "[1]", "--db-path", str(store)),
            ("list", "--no-such-flag"),
        ):
            result = self._run(tmp_path, *args)
            assert result.returncode == 2, (args, result.stderr)
        row_one, row_two = _table_row(SKILL, "1"), _table_row(SKILL, "2")
        assert "bad args" not in row_one, row_one
        assert "a usage error (bad args, or no command)" in row_two, row_two
        assert "with no payload (MISSING_INPUT)" in row_two, row_two
        assert "a payload that is not a JSON object (INVALID_INPUT)" in row_two, row_two

    def test_two_is_a_missing_or_invalid_project_id_option(self, tmp_path):
        """RED WHEN a rekey with no `--from`, an empty `--to` or both
        postures stops exiting 2, or row 2 stops naming the case."""
        store = self._store(tmp_path)
        for args in (
            ("project-id", "rekey"),
            ("project-id", "rekey", "--from=a", "--to="),
            ("project-id", "rekey", "--from=a", "--dry-run", "--apply"),
        ):
            result = self._run(tmp_path, *args, "--db-path", str(store))
            assert result.returncode == 2, (args, result.stdout, result.stderr)
            assert "INVALID_INPUT" in result.stderr + result.stdout, (args, result.stderr)
        assert "or a missing or invalid project-id option" in _table_row(SKILL, "2")

    def test_two_is_a_test_process_opening_the_default_store(self, tmp_path):
        """The CLI's test-only refusal exits 2; the agent-facing table does
        not describe it (agents never run under pytest)."""
        result = self._run(tmp_path, "list", test_process=True)
        assert result.returncode == 2, result.stderr
        assert "UNSCOPED_TEST_DB" in result.stderr
        assert "PYTEST_CURRENT_TEST" not in _table_row(SKILL, "2")
        assert "or a missing or invalid project-id option" in _table_row(SKILL, "2")

    @pytest.mark.parametrize(
        "verb",
        (
            ("list",),
            ("search", "x"),
            ("get", "a" * 32),
            ("save", '{"context": "c"}'),
            ("update", "a" * 32, '{"context": "c"}'),
            ("delete", "a" * 32),
            ("status",),
            ("sync",),
        ),
        ids=lambda verb: verb[0],
    )
    def test_three_is_a_store_fault_on_any_verb(self, tmp_path, verb):
        store = tmp_path / "corrupt.db"
        store.write_bytes(b"this is not a sqlite database" * 64)
        result = self._run(tmp_path, *verb, "--db-path", str(store))
        assert result.returncode == 3, (verb, result.stdout, result.stderr)
        row = _table_row(SKILL, "3")
        assert (
            "Operational fault on any verb: the store cannot be opened, read or "
            "written"
        ) in row
        assert "an unexpected internal error" in row

    def test_a_failed_save_read_back_is_exit_three(self):
        body = _body(SKILL)
        assert "If verification fails (exit code 3, error type SYSTEM_ERROR)" in body
        assert "exit code 2, error type SYSTEM_ERROR" not in body


class TestCliReadEffectOnTheStore:
    """What SKILL.md says a CLI read does to the store is what a real read
    does: an existing store keeps its journal mode, and the first read of an
    absent default store creates it."""

    _cli = TestExitCodeTableMatchesTheCli()

    def test_a_read_keeps_an_existing_stores_journal_mode(self, tmp_path):
        from scripts.database import sqlite3

        store = self._cli._store(tmp_path)
        conn = sqlite3.connect(store)
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.close()
        result = self._cli._run(tmp_path, "list", "--db-path", str(store))
        assert result.returncode == 0, result.stderr
        conn = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
        try:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        finally:
            conn.close()
        body = _body(SKILL)
        assert "a read can add vector rows" in body
        assert "journal_mode=WAL" not in body

    def test_the_first_read_of_an_absent_default_store_creates_it(self, tmp_path):
        result = self._cli._run(tmp_path, "list")
        assert result.returncode == 0, result.stderr
        assert (tmp_path / "memory-home" / "memory.db").exists()
        assert "the first read of an absent default store creates it" in _body(SKILL)


class TestSecretaryProjectionKey:
    """The secretary's Working Memory step reads the projection by its
    `read_scope` and sends a decline to `project-id show` instead of
    restating the resolver. The resolver cases the step used to restate are
    still run on real layouts here, so the identities agents see stay pinned."""

    _CANONICAL = "github.com/acme/widget"
    _OVERRIDE = "override.example.com/team/pinned"

    @staticmethod
    def _layout(case, root, monkeypatch):
        """Build `case` under `root`, enter it, and return the folder whose
        name a folder-name key would use."""
        import subprocess

        from fixtures.identity_git import make_repo, write_common_dir_override

        canonical = "https://github.com/acme/widget.git"
        checkout = root / "checkout"
        if case == "override file":
            write_common_dir_override(make_repo(checkout, remote=canonical),
                                      TestSecretaryProjectionKey._OVERRIDE)
        elif case == "origin remote":
            make_repo(checkout, remote=canonical)
        elif case == "no origin":
            make_repo(checkout)
        elif case == "local-path origin":
            make_repo(checkout, remote=str(root / "elsewhere"))
        elif case == "no repository":
            (checkout / ".claude").mkdir(parents=True)
        elif case == "submodule":
            source = make_repo(root / "source")
            make_repo(root / "super")
            added = subprocess.run(
                ["git", "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "sub"],
                cwd=root / "super", capture_output=True, text=True, timeout=60, check=False,
            )
            assert added.returncode == 0, added.stderr
            checkout = root / "super" / "sub"
        elif case == "unrepresentable origin":
            make_repo(checkout, remote="https://host/owner/re%po")
        elif case == "broken .git":
            checkout.mkdir()
            (checkout / ".git").write_text("not a gitdir line\n", encoding="utf-8")
        elif case == "bare .git":
            checkout.mkdir()
            subprocess.run(["git", "init", "-q", "--bare", str(checkout / ".git")], check=True, timeout=30)
        elif case in ("home checkout", "home checkout git cannot see"):
            make_repo(checkout, remote=canonical)
            monkeypatch.setattr(Path, "home", classmethod(lambda cls: checkout))
            if case == "home checkout git cannot see":
                monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(checkout))
                (checkout / "sub").mkdir()
                monkeypatch.chdir(checkout / "sub")
                return checkout
        else:
            raise AssertionError(case)
        monkeypatch.chdir(checkout)
        return checkout

    # (case, a user setting, declared, the identity it resolves to: a
    # literal, "folder" for the folder's name, or None for a decline)
    CASES = [
        ("override file", None, False, _OVERRIDE),
        ("origin remote", None, False, _CANONICAL),
        ("no origin", None, False, "folder"),
        ("local-path origin", None, False, "folder"),
        ("no repository", None, False, "folder"),
        ("submodule", None, False, None),
        ("home checkout", None, False, "folder"),
        ("home checkout", "my-setting", False, "folder"),
        ("home checkout", None, True, "folder"),
        ("no repository", "my-setting", False,
         "my-setting"),
        ("no repository", "my-setting", True,
         "folder"),
        ("home checkout git cannot see", "my-setting", False,
         "my-setting"),
        ("home checkout git cannot see", None, False, "folder"),
        ("unrepresentable origin", None, False, None),
        ("broken .git", None, False, None),
        ("bare .git", None, False, None),
    ]

    @pytest.mark.parametrize("case, setting, declared, stated", CASES)
    def test_each_resolver_case_resolves_as_stated(
            self, tmp_path, monkeypatch, case, setting, declared, stated):
        import json
        import os

        from fixtures.identity_git import assert_outside_repository
        from scripts.memory_api import PACTMemory

        assert_outside_repository(tmp_path)
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
        monkeypatch.delenv("GIT_CEILING_DIRECTORIES", raising=False)
        folder = self._layout(case, tmp_path, monkeypatch)
        if setting is not None:
            memory_dir = Path(os.environ["PACT_TEST_MEMORY_DIR"])
            memory_dir.mkdir(parents=True, exist_ok=True)
            (memory_dir / "config.json").write_text(
                json.dumps({"project_id": setting}), encoding="utf-8")
        if declared:
            monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(folder))
        project_id, _source = PACTMemory._detect_project_id_with_source()
        assert project_id == (folder.name if stated == "folder" else stated), (case, project_id)

    def test_the_step_reads_the_projection_by_its_read_scope(self):
        assert (
            "The projection reads every id in the envelope's read_scope, which "
            "can include this checkout's legacy folder-name bucket"
        ) in _body(SECRETARY)

    def test_a_null_project_id_sends_the_secretary_to_show(self):
        assert (
            "A null project_id means no project identity resolved: run the "
            "pact-memory project-id show command and put its decline_reason "
            "in the briefing."
        ) in _body(SECRETARY)

    def test_a_hidden_bucket_on_sync_is_reported_to_the_lead(self):
        assert (
            "When sync shows projected: 0, report that to the team-lead. When "
            "its output carries a legacy_scope or an earlier_ids list beside "
            "result, report that entry and the rekey command it names to the "
            "team-lead; do not run that command yourself."
        ) in _body(SECRETARY)

    def test_the_resolver_restatement_is_gone(self):
        """The rule lives in SKILL.md and the code; a copy here drifts."""
        body = _body(SECRETARY)
        assert "The projection reads every id in the envelope's read_scope" in body
        assert "The projection is keyed by" not in body
        assert "An admitted bucket is shared with every checkout" not in body

    @pytest.mark.parametrize("launched_in, counts", [("", True), ("sub", False)], ids=["root", "subfolder"])
    def test_the_legacy_bucket_is_read_only_on_evidence(self, tmp_path, monkeypatch, launched_in, counts):
        """A session that wrote into the legacy bucket counts as evidence
        when it was launched at the repository's root, and not when it was
        launched in a subfolder, as SKILL.md's included bullet states."""
        from datetime import datetime, timezone

        from fixtures.identity_git import make_repo, seed_session_evidence
        from scripts.database import db_connection, ensure_initialized

        from scripts import memory_api

        # An empty index for this test alone, restored afterwards, so the
        # census built here leaks into no later test.
        monkeypatch.setattr(memory_api, "_PRUNED_SESSION_INDEX", {})
        repo = make_repo(tmp_path / "proj", remote="https://github.com/o/proj.git")
        (repo / "sub").mkdir()
        store = tmp_path / "store.db"
        now = datetime.now(timezone.utc).isoformat()
        with db_connection(store) as conn:
            ensure_initialized(conn)
            conn.execute("INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
                         "VALUES (?, 'x', 'proj', 'writer', ?, ?)", ("a" * 32, now, now))
            conn.commit()
        seed_session_evidence(tmp_path / "home" / ".claude", repo / launched_in if launched_in else repo, "writer")
        with db_connection(store) as conn:
            census = memory_api._legacy_session_census(conn, "proj", [str(repo)], repo / ".git")
            assert (census["here"] > 0) is counts
        # The bullet this arm measures, so a SKILL.md that drops or inverts it fails.
        assert (
            "included_unverified means no file row places it but a session recorded "
            "at the root of this repository or of one of its linked worktrees wrote into it"
        ) in _body(SKILL)

    def test_the_retired_folder_name_key_is_gone(self):
        assert "The projection reads every id in the envelope's read_scope" in _body(SECRETARY)
        assert "keyed by the basename of the project root" not in _body(SECRETARY).lower()


class TestOverrideAcceptsCanonicalIdsOnly:
    """The override bullet states the canonical-only rule the reader enforces."""

    def test_only_a_canonical_id_is_accepted(self):
        assert (
            "only a canonical host/owner/repo id is accepted: a folder-name "
            "value is reported as override_ignored with reason not_canonical"
        ) in _body(SKILL)

    def test_the_retired_folder_name_pin_is_gone(self):
        assert "only a canonical host/owner/repo id is accepted" in _body(SKILL)
        assert "legacy folder name are both accepted" not in _body(SKILL).lower()

    def test_the_documented_reason_is_one_the_reader_emits(self, tmp_path):
        """The reader reports a folder-name pin as not_canonical and keeps
        none of it; a canonical pin beside it is kept (control)."""
        from scripts.project_identity import read_override

        (tmp_path / "pact-project-id").write_text("proj\n", encoding="utf-8")
        assert (read_override(tmp_path).value, read_override(tmp_path).reason) == (None, "not_canonical")
        (tmp_path / "pact-project-id").write_text("github.com/o/proj\n", encoding="utf-8")
        assert (read_override(tmp_path).value, read_override(tmp_path).reason) == ("github.com/o/proj", None)


class TestCanonicaliserSpellings:
    """The one instruction SKILL.md gives about spellings (the first two
    arms read SKILL.md), and the percent-encoded, Azure DevOps and case forms
    the canonicaliser produces, measured on the code (the rest; SKILL.md
    does not list them)."""

    # One Azure DevOps repository's id, the one every Azure spelling below
    # gives; SKILL.md names no Azure example.
    EXAMPLE = "dev.azure.com/fabrikam/My%20Project/_git/repo"

    def test_two_spellings_are_joined_by_an_approved_rekey(self):
        assert (
            "Two spellings of one repository can resolve to two ids, as can an origin "
            "that was renamed or transferred; the bucket under the earlier id is not "
            "read. project-id show lists such a bucket as earlier_id, with a rekey "
            "command into this checkout's id, when it can place the bucket here; any "
            "other is an other row with no command. When one repository shows under "
            "two ids, suggest the pin to the user, which joins them for later reads, "
            "and move the rows already under the earlier id with the row's printed "
            "rekey command, run with --apply only with the user's explicit approval. "
            "An other row, an earlier_id row with a file row in one of this "
            "checkout's submodules, an earlier_id row that only sessions "
            "recorded at this checkout place (no file row here), and an earlier_id "
            "or case_variant row while the cut-ledger gate above holds for one of its "
            "memories have rekey null and no safe move: do not build a rekey command for them. Tell the user; such "
            "a bucket moves only with --from-another-repository, passed only with the "
            "user's explicit approval that its rows are this repository's."
        ) in _body(SKILL)

    def test_the_canonicaliser_limit_notes_are_not_in_the_skill(self):
        """Limits no agent acts on live in the release notes, not here."""
        body = _body(SKILL)
        assert "Two spellings of one repository can resolve to two ids" in body
        for gone in ("keeps its remote's percent-encoding",
                     "On every other host the path keeps its case",
                     "on one plain ssh server share a bucket",
                     "The login is dropped too"):
            assert gone not in body, gone

    def test_the_example_is_a_canonical_id(self):
        from scripts.project_identity import is_canonical

        assert is_canonical(self.EXAMPLE)

    def test_the_path_case_split_is_measured(self):
        from scripts.project_identity import normalize_remote_url

        github = {normalize_remote_url("https://GitHub.com/Owner/Repo"),
                  normalize_remote_url("https://github.com/owner/repo")}
        assert github == {"github.com/owner/repo"}
        other = normalize_remote_url("https://gitlab.com/Owner/Repo")
        assert other == "gitlab.com/Owner/Repo"
        assert other != normalize_remote_url("https://gitlab.com/owner/repo")

    def test_the_scp_relative_absolute_collision_is_measured(self):
        from scripts.project_identity import normalize_remote_url

        assert normalize_remote_url("git@host:srv/repo") == "host/srv/repo"
        assert normalize_remote_url("git@host:/srv/repo") == "host/srv/repo"

    def test_the_login_strip_collision_is_measured(self):
        from scripts.project_identity import normalize_remote_url

        assert normalize_remote_url("alice@host:repo") == "host/repo"
        assert normalize_remote_url("bob@host:repo") == "host/repo"

    @pytest.mark.parametrize(
        "url",
        (
            "https://dev.azure.com/fabrikam/My%20Project/_git/repo",
            "git@ssh.dev.azure.com:v3/fabrikam/My%20Project/repo",
            "https://fabrikam.visualstudio.com/My%20Project/_git/repo",
        ),
    )
    def test_each_azure_spelling_canonicalises_to_one_id(self, url):
        from scripts.project_identity import normalize_remote_url

        assert normalize_remote_url(url) == self.EXAMPLE


class TestOverridePathIsNullWhenNoPinCanRemedy:
    """The `override_path` clause and the redirect remedy beside it."""

    def _clause(self) -> str:
        """The override_path clause of the show row plus the decline-remedy
        paragraph that follows the table."""
        row = _show_fields()
        body = _body(SKILL)
        remedies = body[body.index("Decline remedies."):body.index("WHEN A PROJECT RETURNS NO MEMORIES")]
        return row[row.index("override_path is the"):] + " " + remedies

    def test_null_means_no_override_file_can_remedy(self):
        assert (
            "or null in two cases. First, when no override file can remedy the "
            "decline"
        ) in self._clause()

    def test_the_retired_condition_is_gone(self):
        assert "It is null when no identity resolves" in _body(SKILL)
        assert "null when no repository was found" not in _body(SKILL).lower()

    def test_the_show_row_is_bare_and_the_remedies_follow_the_table(self):
        row = _table_row(SKILL, "project-id show")
        assert "because" not in row and "For gitfile_redirect:" not in row
        assert "Its fields, then the decline remedies, follow the table" in row
        assert "Decline remedies. For gitfile_redirect, the CLI prints: " in _body(SKILL)

    def test_the_redirect_remedy_is_the_one_the_cli_prints(self, null_rig):
        """The remedy the skill quotes is compared with a real decline:
        `project-id show` run in a folder whose `.git` file names another
        repository's git directory. RED WHEN the CLI prints another remedy
        for that decline than the one the skill quotes."""
        cwd, declared, shimmed = null_rig.layouts[("gitfile_redirect", "redirect")]
        shown = null_rig.run(["project-id", "show"], cwd, declared, shimmed)
        assert '"reason": "gitfile_redirect"' in shown.stdout, (shown.stdout, shown.stderr)
        clause = self._clause()
        opening = 'For gitfile_redirect, the CLI prints: "'
        quoted = clause[clause.index(opening) + len(opening):]
        quoted = quoted[:quoted.index('"')]
        assert quoted.startswith("Check that git can answer for this checkout"), quoted  # control
        assert quoted.endswith("see the pact-memory skill."), quoted  # control: the whole remedy
        assert quoted in _flatten(shown.stderr), shown.stderr
        assert "In this skill, that is the next sentence" not in _body(SKILL)

    def test_only_the_user_writes_the_separate_git_dir_pin(self):
        clause = self._clause()
        assert (
            "For such a layout: it is recovered by a pin at <dir>/.git/pact-project-id, "
            "in the git directory its .git file names, but only the user writes "
            "it, after confirming that directory is theirs."
        ) in clause

    def test_an_agent_asks_the_user_instead_of_writing_the_pin(self):
        clause = self._clause()
        assert (
            "An agent never writes this pin and asks the user instead: a forged "
            ".git file naming another repository's git directory has the same "
            "shape, and the pin would re-pin that repository."
        ) in clause
        assert "write its canonical id to <dir>/.git/pact-project-id instead" not in clause


class TestLegacyScopeStatesAreDocumented:
    """The `legacy_scope` key set and its three exclusive states."""

    def test_an_absent_store_reports_a_null_legacy_scope(self, tmp_path):
        """A canonical id with no store yet answers null, as the sentence
        states, and the read creates no store."""
        import json
        import os
        import subprocess

        from fixtures.identity_git import make_repo

        assert "when the store does not exist yet" in _body(SKILL)
        assert "it creates and changes no store" in _body(SKILL)
        repo = make_repo(tmp_path / "proj", remote="https://github.com/o/proj.git")
        home = tmp_path / "memory-home"
        env = dict(os.environ, PACT_TEST_MEMORY_DIR=str(home), CLAUDE_PROJECT_DIR=str(repo))
        env.pop("PYTEST_CURRENT_TEST", None)
        result = subprocess.run(
            [CHILD_PYTHON, str(SCRIPTS / "cli.py"), "project-id", "show"],
            capture_output=True, text=True, timeout=120, env=env, cwd=repo,
        )
        assert result.returncode == 0, result.stderr
        envelope = json.loads(result.stdout)
        payload = envelope.get("result", envelope)
        assert payload["project_id"] == "github.com/o/proj", payload
        assert payload["legacy_scope"] is None, payload["legacy_scope"]
        assert not (home / "memory.db").exists()

    def test_exactly_one_state_is_true_when_a_candidate_is_set(self):
        assert (
            "When candidate is set, exactly one of included, excluded and "
            "unproven is true"
        ) in _body(SKILL)

    def test_included_unverified_rests_on_session_evidence(self):
        assert (
            "included_unverified means no file row places it but a session recorded "
            "at the root of this repository or of one of its linked worktrees wrote "
            "into it (session_evidence is true)"
        ) in _body(SKILL)

    def test_an_unverified_read_is_reviewed_before_it_is_trusted(self):
        assert (
            "Rows read from an included_unverified bucket can belong to another "
            "checkout that shares the folder name: review them before treating them "
            "as this repository's."
        ) in _body(SKILL)

    def test_excluded_needs_evidence_of_another_owner(self):
        body = _body(SKILL)
        assert (
            "excluded: evidence places it elsewhere and nothing places it here. It "
            "is not read and no rekey command is printed anywhere"
        ) in body
        assert "excluded: its absolute file rows place it in another repository" not in body

    def test_no_unproven_cause_says_so_before_the_template_does(self):
        """The read warning and the rekey refusal append ", so it is ..." to
        every cause clause, so a clause with its own "so" reads doubled.
        RED WHEN any cause clause, filled with counts, holds a "so"."""
        import re

        from scripts.memory_api import _UNPROVEN_CAUSES, _unproven_cause

        base = {"contained_rows": 1, "foreign_rows": 1, "elsewhere": 1, "here": 1}
        # Each kind of rival the foreign-rows clause names: a checkout, a
        # marked project folder, and both.
        variants = [{"foreign_checkout_rows": 1}, {"foreign_folder_rows": 1},
                    {"foreign_checkout_rows": 1, "foreign_folder_rows": 1}]
        clauses = set()
        for variant in variants:
            for reason in [*_UNPROVEN_CAUSES, "foreign_rows"]:
                clause = _unproven_cause(reason, {**base, **variant}, "proj")
                clauses.add(clause)
                assert not re.search(r"\bso\b", clause), (reason, clause)
        # Every count here is 1, so the verb is singular.
        foreign = {clause for clause in clauses if "file rows lies in" in clause}
        assert len(foreign) == 3, foreign  # control: every branch of the foreign-rows clause ran

    def test_unproven_is_not_read_and_names_its_command(self):
        assert (
            "unproven: it is not read, and it is named once per process with the "
            "cause and its rekey: the whole-bucket command, or, when its rows include "
            "another checkout's or the cut-ledger gate holds for it, the "
            "--only-placed-here command, or null when that would move nothing."
        ) in _body(SKILL)
        assert (
            "That line goes to stderr; list, search and sync also put the bucket's "
            "legacy_scope record on stdout, beside result, whenever a bucket is left out, "
            "and an earlier_ids list (id, rekey) for a bucket of this repository under an "
            "earlier canonical id."
        ) in _body(SKILL)

    def test_an_unattributed_row_is_read_with_a_warning(self):
        assert (
            "A bucket holding memories no recorded session wrote "
            "(sessions.unattributed) is read with a warning (included_unverified) "
            "or an informational line (verified), once per process."
        ) in _body(SKILL)

    def test_a_folder_name_legacy_candidate_moves_only_with_apply(self):
        assert (
            "Move its rows with project-id rekey --from=<old> --to=<this "
            "folder-name id> and --apply, with the user's approval; that explicit "
            "--to is the one non-canonical target a rekey accepts."
        ) in _body(SKILL)

    def test_legacy_scope_null_and_null_candidate_are_distinguished(self):
        body = _body(SKILL)
        assert (
            "It is null when no identity resolves, when the store does not exist "
            "yet, when the id is supplied, or when this checkout has no "
            "old folder name that differs from its id"
        ) in body
        assert (
            "Otherwise it is an object, and its candidate is null when no bucket "
            "in the store matches that old folder name"
        ) in body
        assert "when this checkout has no legacy candidate to report" not in body

    def test_the_pin_is_written_as_show_reports_it(self):
        body = _body(SKILL)
        assert (
            "Write the pin as the id project-id show reports for the remote "
            "(github.com/owner/repo, with no .git)."
        ) in body
        assert "earlier mixed-case spelling" not in body

    def test_the_plain_ssh_collapse_and_its_pin_remedy_are_stated(self):
        # The ~ and no-~ spellings of one home get two ids; the CHANGELOG's
        # sentence for it is pinned in test_release_notes.py.
        body = _body(SKILL)
        assert (
            "These spellings of one repository get different ids, and a pin naming one "
            "id joins them:"
        ) in body
        assert "and a plain ssh path written with and without ~." in body
        assert (
            "On a plain ssh server (not a forge), alice@box:proj, bob@box:proj and "
            "box:/proj all give box/proj though they can be three repositories; a "
            "pin gives each its own id."
        ) in body

    def test_an_alias_id_is_shared_only_by_clones_using_that_alias(self):
        assert (
            "These spellings of one repository get different ids, and a pin naming one "
            "id joins them: an ssh host alias, a git insteadOf alias,"
        ) in _body(SKILL)

    def test_a_github_id_is_folded_in_one_place(self):
        body = _body(SKILL)
        assert (
            "a github.com id is folded as a pin is (see Choosing a Project Identity) "
            "and refused when it is not owner/repo"
        ) in _table_row(SKILL, "project_id")
        assert (
            "A github.com pin, payload id or remote is folded alike (default ports "
            "dropped, www.github.com and ssh.github.com with no port named github.com, "
            "owner and repository lower-cased, one trailing .git dropped)."
        ) in body

    def test_the_rekey_dry_run_states_what_it_leaves(self):
        body = _body(SKILL)
        assert "The dry run, the default, does not write the store." in body
        assert "The dry run, the default, changes nothing." not in body

    def test_a_dry_run_that_cannot_write_its_copy_names_the_remedy(self):
        assert (
            "When the dry run cannot write its temporary copy of the store (no usable temporary folder, "
            "or a full one), it fails as REKEY_FAILED (exit 3) naming the folder; "
            "set TMPDIR to a writable folder with room for a copy of the store and "
            "run it again."
        ) in _body(SKILL)

    def test_update_may_move_one_row_into_another_repository(self):
        assert (
            "An update whose payload project_id names another repository's "
            "canonical id does move that one row there; only a whole-bucket "
            "rekey needs --into-another-repository."
        ) in _body(SKILL)

    def test_a_folder_name_id_is_not_judged(self):
        """Folder-name ids keep the pre-change shared bucket; the removed
        gate's refusal, pins and folder-name rekey target are gone."""
        body = _body(SKILL)
        assert (
            "A session whose project id is a folder name (project-id show reports its "
            "source; for a remote-helper, unusable or loopback origin, identity_detail "
            "names the remedy) reads and saves its "
            "same-name bucket, shared with every folder of the same name and every "
            "--separate-git-dir repository whose git dir has that name."
        ) in body
        for gone in ("FOLDER_NAME_BUCKET_REFUSED", "local.invalid/<digest>",
                     "Clones of a local-only repository", "local-pin remedy"):
            assert gone not in body, gone

    def test_the_suppression_reason_is_not_a_decline_reason(self):
        from scripts import memory_api
        from scripts.project_identity import DECLINE_REASONS

        assert (
            "or when the candidate is withheld (suppressed, for a submodule checkout)"
        ) in _body(SKILL)
        assert memory_api._suppression_record()["reason"] not in DECLINE_REASONS

    def test_the_retired_unverified_admission_is_gone(self):
        assert "included_unverified means no file row places it" in _body(SKILL)
        assert "the gate includes the bucket as unverified" not in _body(SKILL).lower()


class TestRekeyRemediesNameTheirTarget:
    """The rekey rules an agent must follow before an irreversible move."""

    def test_apply_needs_explicit_approval_and_never_crosses_projects(self):
        assert (
            "Run that command with --apply ONLY with the user's explicit "
            "approval, and NEVER for an excluded bucket or for another "
            "repository's canonical id"
        ) in _body(SKILL)

    def test_the_documented_command_names_its_target(self):
        body = _body(SKILL)
        assert "project-id rekey --from=<id> --to=<canonical>), with --db-path=<store> when the store is not the default one." in body
        assert "is the store the CLI resolved" not in body

    def test_the_documented_command_form_is_the_rendered_form(self):
        from scripts.memory_api import render_rekey_command

        rendered = render_rekey_command("OLD", "host/o/r", db_path="/s.db")
        assert "--from=OLD" in rendered and "--to=host/o/r" in rendered
        assert "--db-path=/s.db" in rendered
        # The command the SKILL documents spells each flag as the rendered
        # one does, with its placeholder in place of the value.
        documented = _body(SKILL)
        for flag, placeholder in (("--from=", "<id>"), ("--to=", "<canonical>"), ("--db-path=", "<store>")):
            assert f"{flag}{placeholder}" in documented, (flag, placeholder)

    def test_a_printed_command_carries_db_path_only_for_a_store_not_the_default(self, monkeypatch):
        """--db-path is hidden from --help, so a printed command names it only
        when the store is not the one a bare command finds; the default store
        is left out, and a store passed by path is kept. RED WHEN the default
        store's path is printed."""
        from scripts import memory_api
        from scripts.memory_api import render_rekey_command, runnable_rekey_command

        monkeypatch.setattr(memory_api, "home_default_db_path", lambda: Path("/home/u/.claude/pact-memory/memory.db"))
        default = "/home/u/.claude/pact-memory/memory.db"
        assert "--db-path" not in render_rekey_command("OLD", "host/o/r", db_path=default)
        assert "--db-path" not in runnable_rekey_command("OLD", "host/o/r", db_path=default)
        assert "--db-path=/tmp/x.db" in render_rekey_command("OLD", "host/o/r", db_path="/tmp/x.db")
        # Inside a --db-path run the scoped resolver answers the passed path;
        # that path is still not the default store, so it is kept.
        from scripts.config import store_scope

        with store_scope(Path("/tmp/x.db")):
            assert "--db-path=/tmp/x.db" in render_rekey_command("OLD", "host/o/r", db_path="/tmp/x.db")
        # A relocated default (the test variable) is never left out.
        monkeypatch.setattr(memory_api, "home_default_db_path", lambda: None)
        assert "--db-path=" + default in render_rekey_command("OLD", "host/o/r", db_path=default)

    def test_the_home_default_store_is_the_unscoped_home_path(self, monkeypatch, tmp_path):
        """home_default_db_path answers the home store with no test variable,
        None with one, and ignores a bound store scope."""
        from scripts import config

        monkeypatch.delenv(config.MEMORY_DIR_ENV, raising=False)
        with config.store_scope(tmp_path / "other.db"):
            assert config.home_default_db_path() == Path.home() / ".claude" / "pact-memory" / "memory.db"
        monkeypatch.setenv(config.MEMORY_DIR_ENV, str(tmp_path / "t"))
        assert config.home_default_db_path() is None

    def test_no_targetless_command_form_remains(self):
        body = _body(SKILL)
        assert "project-id rekey --from=<id> --to=<canonical>" in body
        assert "rekey --from <id>" not in body
        assert "follow the candidate it names" not in body.lower()

    def test_the_census_row_shape_and_which_rows_carry_a_command(self):
        row = _show_fields()
        assert (
            "Each candidate row is {id, memory_count, relation, rekey}, relation "
            "one of current, legacy_candidate, case_variant, earlier_id or other; "
            "rekey is null on a row no move is safe for."
        ) in row

    def test_a_defaulted_target_is_only_for_the_own_candidate(self):
        assert (
            "An omitted --to is accepted only when --from is this checkout's "
            "own legacy candidate and the bucket is verified (a file row places "
            "it here); any other bucket needs an explicit --to, or the move is "
            "refused with REKEY_REFUSED"
        ) in _body(SKILL)

    def test_a_named_absent_store_is_refused_not_reported_absent(self):
        row = _rekey_rules()
        assert (
            "DB_PATH_NOT_FOUND when --db-path names a store that is not "
            "present, and nothing is created"
        ) in row
        assert "A store path that does not exist answers store_absent" not in row

    def test_the_row_names_the_foreign_source_refusal(self):
        row = _rekey_rules()
        assert (
            "A move into this checkout's own id from a bucket excluded here, from "
            "a canonical id that is neither this checkout's nor an earlier id of "
            "it, or from an earlier id or case variant whose rekey is null, is refused with "
            "REKEY_REFUSED, the dry run included, unless --from-another-repository "
            "is passed."
        ) in row

    def test_each_documented_envelope_field_is_one_the_cli_emits(self, tmp_path, monkeypatch, capfd):
        """`project-id rekey` against a store that does not exist answers
        store_absent and from_bucket_empty, and against a present store with
        an empty --from bucket answers from_bucket_empty; both carry
        target_defaulted and legacy_verdict."""
        import json

        from fixtures.identity_git import assert_outside_repository
        from scripts.cli import main
        from scripts.config import resolve_db_path
        from scripts.database import db_connection, ensure_initialized

        assert_outside_repository(tmp_path)
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
        monkeypatch.setenv("PACT_TEST_MEMORY_DIR", str(tmp_path / "memory"))
        (tmp_path / "memory").mkdir()
        monkeypatch.chdir(tmp_path)

        def rekey():
            with pytest.raises(SystemExit) as exit_info:
                main(["project-id", "rekey", "--from=github.com/o/old", "--to=github.com/o/new"])
            captured = capfd.readouterr()
            assert exit_info.value.code == 0, captured
            return json.loads(captured.out)["result"]

        absent = rekey()
        assert not resolve_db_path().exists()
        # The present store is built by the store's own initialiser, so the
        # fields compared below are the ones a real store answers with.
        with db_connection(resolve_db_path()) as conn:
            ensure_initialized(conn)
        present = rekey()
        assert {key: absent.get(key) for key in ("store_absent", "from_bucket_empty")} == {
            "store_absent": True, "from_bucket_empty": True,
        }, absent
        assert (present.get("store_absent"), present.get("from_bucket_empty")) == (None, True), present
        for result in (absent, present):
            assert {"target_defaulted", "legacy_verdict"} <= set(result), result
        # Every field the SKILL row's example envelope shows is one a present
        # store's rekey emits.
        row = _table_row(SKILL, _flatten(
            "project-id rekey --from=<id> [--to=<canonical>] [--dry-run] [--apply] [--into-another-repository] "
            "[--from-another-repository] [--only-placed-here], or project-id rekey --candidates alone"))
        # To the row's LAST brace: the example is the row's last cell, and a
        # cut at the first one would drop every key after a nested object.
        example = row[row.index('{"from":'):row.rindex("}")]
        documented = set(re.findall(r'"([a-z_]+)":', example))
        assert {"from", "vectors_moved", "legacy_verdict"} <= documented, documented  # control
        assert documented <= set(present), sorted(documented - set(present))

    def test_the_skill_does_not_describe_links_repointed(self):
        """The skill names the rekey counters it explains and leaves
        `links_repointed` to the envelope, so it cannot misdescribe it. RED
        WHEN the skill starts describing the counter: point this arm at the
        code's definition then."""
        row = _rekey_rules()
        assert "REKEY_REFUSED" in row  # control: the rekey rules were read
        assert "links_repointed" not in _body(SKILL)


class TestRepositorySessionsNeverWriteAFolderNameBucket:
    """The write rule that keeps a legacy bucket's evidence from being made."""

    def test_the_rule_names_both_refused_writes(self):
        assert (
            "A session whose detected project id is a repository identity, or "
            "whose identity declined at a live repository (not a declared "
            "directory that is gone), never writes into a folder-name "
            "bucket: save and update refuse a "
            "payload project_id that is not a canonical host/owner/repo id, "
            "and update refuses a session_id change on a row stored under a "
            "folder-name bucket. Both fail with LEGACY_BUCKET_WRITE_REFUSED, "
            "exit 1 and write nothing."
        ) in _body(SKILL)

    def test_a_rekey_into_another_repository_needs_the_flag(self):
        body = _body(SKILL)
        assert (
            "The CLI refuses an --apply into another repository's id unless "
            "--into-another-repository is passed, which an agent passes only with "
            "the user's explicit approval."
        ) in body
        assert (
            "An --apply whose canonical --to is not this checkout's own id is "
            "refused (REKEY_REFUSED, exit 1); a dry run still plans it."
        ) in body

    def test_get_and_an_in_place_update_still_reach_a_hidden_row(self):
        assert (
            "get by its full id, and an update that changes neither project_id nor "
            "session_id, still work on a row in a bucket the read scope does not cover."
        ) in _body(SKILL)

    def test_the_exit_code_table_lists_the_legacy_write_refusal(self):
        body = _body(SKILL)
        table = body[body.index("| Code | Meaning |"):body.index("| 3 | Operational fault")]
        cells = [cell.strip() for cell in table.split("|")]
        refusal = next((cell for cell in cells if cell.startswith("User error or refusal")), None)
        bad_input = next((cell for cell in cells if cell.startswith("Bad input")), None)
        assert refusal is not None, f"the exit-code table has no refusal row: {table!r}"
        assert bad_input is not None, f"the exit-code table has no Bad input row: {table!r}"
        assert "LEGACY_BUCKET_WRITE_REFUSED" in refusal
        # A refusal is not bad input: the payload is well formed.
        assert "LEGACY_BUCKET_WRITE_REFUSED" not in bad_input

    def test_the_remedy_is_the_one_the_refusal_prints(self, tmp_path, monkeypatch):
        from fixtures.identity_git import assert_outside_repository, make_repo
        from scripts.database import db_connection, ensure_initialized
        from scripts.memory_api import PACTMemory

        assert_outside_repository(tmp_path)
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
        monkeypatch.chdir(make_repo(tmp_path / "proj", remote="https://github.com/o/proj.git"))
        store = tmp_path / "store.db"
        with db_connection(store) as conn:
            ensure_initialized(conn)
        with pytest.raises(ValueError) as refusal:
            PACTMemory(session_id="s", db_path=store).save(
                {"context": "x", "project_id": "proj"}, sync_to_claude=False
            )
        printed = str(refusal.value).replace("`", "")
        remedy = "project-id rekey --from=FOLDER_NAME --to=host/owner/repo"
        assert (
            "To move rows, preview the move with " + remedy + ", with the "
            "folder-name bucket and the canonical id filled in, and add --apply, "
            "with the user's approval, to perform it; to write a folder-name "
            "bucket, save from a folder whose project id is that name "
            "(project-id show reports it)."
        ) in _body(SKILL)
        assert "save from that non-repository folder" not in _body(SKILL)
        assert "To move rows, run " not in _body(SKILL)
        assert "preview the move with " + remedy + " and add --apply, with the user's approval, to perform it" in printed, printed
        assert "--to=<canonical id>" not in printed


class TestCalibrationCountReadsTheWholeScope:
    """The secretary's gate count binds every id `sync` read under."""

    def _sql_block(self) -> str:
        text = SECRETARY.read_text(encoding="utf-8")
        blocks = re.findall(r"```sql\n(.*?)```", text, flags=re.S)
        matches = [b for b in blocks if "json_each(COALESCE" in b]
        assert len(matches) == 1, "expected exactly one calibration SQL block"
        return _flatten(matches[0])

    def test_the_count_binds_the_scope_array(self):
        assert (
            "project_id IN (SELECT value FROM json_each(:scope))"
        ) in self._sql_block()
        assert (
            "OR (project_id = :unverified AND session_id IN "
            "(SELECT value FROM json_each(:sessions))))"
        ) in self._sql_block()

    def test_the_single_id_binding_is_gone(self):
        block = self._sql_block()
        assert "project_id = ?2" not in block
        assert "project_id = :scope" not in block
        assert "?1" not in block and "?2" not in block

    BINDING_LEAD = "bind a mapping, not a tuple:"

    def _binding_literal(self) -> str:
        text = SECRETARY.read_text(encoding="utf-8")
        start = text.index(self.BINDING_LEAD) + len(self.BINDING_LEAD)
        literal = re.search(r"`(\{[^`]*\})`", text[start:start + 200])
        assert literal, "no backticked binding mapping after the binding lead"
        return literal.group(1)

    @staticmethod
    def _build_binding(
        literal: str, read_scope: list, unverified: str = "", sessions: tuple = ()
    ) -> dict:
        """The prose's mapping, built from its AST without evaluating code.

        Each value must be a string constant, the name `unverified`, or
        `json.dumps` of `read_scope` or `sessions`; any other shape fails
        the arm, so the binding the prose shows is the binding executed.
        """
        import ast
        import json

        dumped = {"read_scope": list(read_scope), "sessions": list(sessions)}
        node = ast.parse(literal, mode="eval").body
        assert isinstance(node, ast.Dict), "the binding is not a mapping"
        binding = {}
        for key, value in zip(node.keys, node.values):
            assert isinstance(key, ast.Constant) and isinstance(key.value, str)
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                binding[key.value] = value.value
            elif isinstance(value, ast.Name) and value.id == "unverified":
                binding[key.value] = unverified
            elif (
                isinstance(value, ast.Call)
                and ast.unparse(value.func) == "json.dumps"
                and len(value.args) == 1
                and ast.unparse(value.args[0]) in dumped
                and not value.keywords
            ):
                binding[key.value] = json.dumps(dumped[ast.unparse(value.args[0])])
            else:
                raise AssertionError(
                    f"unsupported binding value {ast.unparse(value)!r}"
                )
        return binding

    def test_the_binding_is_a_mapping_over_the_show_read_scope(self):
        assert (
            "Run it with Python's sqlite3 module and bind a mapping, not a "
            "tuple: {\"name\": \"orchestration_calibration\", \"scope\": "
            "json.dumps(read_scope), \"unverified\": unverified, \"sessions\": "
            "json.dumps(sessions)}, where read_scope is the array from that "
            "project-id show output."
        ) in _body(SECRETARY)

    def test_the_documented_sql_and_binding_count_both_buckets(self, tmp_path):
        """Executes the prose's SQL with the prose's own binding (a mapping,
        as `_build_binding` requires) against a store with the production
        schema."""
        import json
        from scripts.database import db_connection, ensure_initialized, sqlite3

        store = tmp_path / "memory.db"
        with db_connection(store) as conn:
            ensure_initialized(conn)
            conn.commit()
        conn = sqlite3.connect(store)
        conn.executemany(
            "INSERT INTO memories (id, project_id, entities, created_at, updated_at) "
            "VALUES (?, ?, ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
            [
                ("a", "github.com/o/r",
                 json.dumps([{"name": "orchestration_calibration"}])),
                ("b", "legacy", json.dumps(["orchestration_calibration"])),
                ("c", "legacy", json.dumps([{"name": "other"}])),
                ("d", "unrelated",
                 json.dumps([{"name": "orchestration_calibration"}])),
            ],
        )
        conn.commit()
        conn.close()

        read_scope = ["github.com/o/r", "legacy"]
        binding = self._build_binding(self._binding_literal(), read_scope)
        sql = [
            block
            for block in re.findall(
                r"```sql\n(.*?)```",
                SECRETARY.read_text(encoding="utf-8"),
                flags=re.S,
            )
            if "json_each(COALESCE" in block
        ][0]
        ro = sqlite3.connect(f"file:{store}?mode=ro&immutable=1", uri=True)
        try:
            counted = ro.execute(sql, binding).fetchone()[0]
        finally:
            ro.close()
        assert counted == 2

    def test_an_unverified_bucket_counts_only_its_sessions_recorded_here(self, tmp_path):
        """Executes the prose's SQL with an included_unverified bucket bound
        as `unverified`: its records count only from the listed sessions, as
        `sync` projects them. RED WHEN the bucket counts whole or not at all."""
        import json
        from scripts.database import db_connection, ensure_initialized, sqlite3

        store = tmp_path / "memory.db"
        with db_connection(store) as conn:
            ensure_initialized(conn)
            conn.commit()
        conn = sqlite3.connect(store)
        entity = json.dumps([{"name": "orchestration_calibration"}])
        conn.executemany(
            "INSERT INTO memories (id, project_id, session_id, entities, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
            [
                ("a", "github.com/o/r", "s0", entity),
                ("b", "legacy", "here", entity),
                ("c", "legacy", "elsewhere", entity),
            ],
        )
        conn.commit()
        conn.close()
        binding = self._build_binding(
            self._binding_literal(), ["github.com/o/r"], unverified="legacy", sessions=("here",)
        )
        sql = [
            block
            for block in re.findall(
                r"```sql\n(.*?)```", SECRETARY.read_text(encoding="utf-8"), flags=re.S,
            )
            if "json_each(COALESCE" in block
        ][0]
        ro = sqlite3.connect(f"file:{store}?mode=ro&immutable=1", uri=True)
        try:
            counted = ro.execute(sql, binding).fetchone()[0]
        finally:
            ro.close()
        assert counted == 2

    def test_the_count_step_obeys_the_store_access_bar(self):
        """The show call is named as the bar's one exception, and the sidecar
        check and the open are one command against one path, as the bar
        requires; the retired order (check, then a CLI verb, then open) is
        gone."""
        body = _body(SECRETARY)
        assert (
            "This is the one CLI verb this step runs, and it is an exception to "
            "the STORE ACCESS rule against CLI verbs"
        ) in body
        assert (
            "in ONE command against ONE resolved path: check that memory.db-wal "
            "and memory.db-shm are both absent by their full names, then open "
            "the store with mode=ro and immutable=1 and run this count."
        ) in body
        assert "If the two sidecar files are absent, run the pact-memory" not in body
        show = body.index("First run the pact-memory project-id show command")
        check = body.index("in ONE command against ONE resolved path")
        assert show < check

    def test_an_unverified_bucket_is_bound_apart_from_the_read_scope(self):
        """RED WHEN the calibration count is taken over the whole of an
        included_unverified bucket, which step 1 says can hold another
        project's records: it is counted from its listed sessions only."""
        body = _body(SECRETARY)
        assert (
            "If its legacy_scope has included_unverified true, remove that "
            "legacy_scope's candidate from read_scope and take it as unverified, "
            "and take the output's sessions_recorded_here as sessions"
        ) in body

    def test_no_scope_means_not_determined(self):
        body = _body(SECRETARY)
        clause = (
            "If it fails, or its read_scope is empty, do not inspect the store "
            "and report the gate state not determined."
        )
        assert clause in body
        # Said once: the step used to repeat it after the SQL block.
        assert body.count("read_scope is empty") == 1

    def test_the_sync_row_documents_read_scope(self):
        row = _table_row(SKILL, "sync")
        assert '"read_scope": [...]' in row
        assert (
            "read_scope lists every project id the records were read under, "
            "and is [] when no identity resolves"
        ) in row


class TestUserSettingIsReadFromTheUserScope:
    """The user `project_id` setting lives in the user memory directory."""

    def test_the_bullet_names_the_user_directory_and_not_the_store(self):
        assert (
            "config.json \u2192 \"project_id\" in the user memory directory, the "
            "directory that holds the default memory.db named under Storage, is a "
            "USER-scoped setting, read there whatever store a command names."
        ) in _body(SKILL)

    def test_the_store_relative_location_is_gone(self):
        assert 'config.json \u2192 "project_id" in the user memory directory' in _body(SKILL)
        assert "<memory_dir>/config.json" not in _body(SKILL)

    def test_only_the_user_sets_the_user_setting(self):
        assert (
            "Only the user sets it: an agent asks the user instead of writing it."
        ) in _body(SKILL)

    def test_only_the_user_writes_the_repository_pin(self):
        assert (
            "a REPOSITORY-scoped pin, shared by every checkout of the repository. "
            "Only the user writes it: an agent that meets a remedy naming this file "
            "asks the user for the id instead of writing it."
        ) in _body(SKILL)

    def test_only_the_user_runs_a_safe_directory_remedy(self):
        """safe.directory is git's guard against acting on a repository
        another user owns, so an agent never runs a remedy naming it. RED
        WHEN the clause is deleted or negated."""
        body = _body(SKILL)
        assert "When a remedy names safe.directory, the user runs it, not an agent." in body
        assert "safe.directory, an agent runs it" not in body

    def test_the_code_reads_the_user_directory_under_a_store_scope(
        self, monkeypatch, tmp_path
    ):
        from pathlib import Path as _Path

        from scripts import config

        monkeypatch.delenv("PACT_TEST_MEMORY_DIR", raising=False)
        with config.store_scope(tmp_path / "elsewhere" / "memory.db"):
            assert config.get_user_memory_dir() == (
                _Path.home() / ".claude" / "pact-memory"
            )


class TestUpdateCascadeQuarantineIsDocumented:
    """A re-key that cannot move a link reports it instead of aborting."""

    def test_the_quarantine_sentence_is_present(self):
        assert (
            "A file link whose recorded path cannot be re-tracked stays on the "
            "old project, is counted in the update envelope's "
            "last_cascade_skipped, and does not stop the rest of the re-key."
        ) in _body(SKILL)

    def test_the_field_is_on_the_update_envelope(self, monkeypatch, capsys):
        """`update` puts the memory's `last_cascade_skipped` on its envelope,
        whatever the value; the memory here is a stand-in, so what the store
        leaves behind is not measured."""
        import json
        from types import SimpleNamespace

        from scripts import cli

        memory = SimpleNamespace(
            update=lambda memory_id, updates, replace=False: "a" * 32,
            last_cascade_skipped=3, last_embedding_status=None,
        )
        monkeypatch.setattr(cli, "PACTMemory", lambda db_path=None: memory)
        args = cli.build_parser().parse_args(["update", "a" * 32, '{"context": "c"}'])
        with pytest.raises(SystemExit) as exit_info:
            cli.cmd_update(args)
        assert exit_info.value.code == 0
        assert json.loads(capsys.readouterr().out)["result"]["last_cascade_skipped"] == 3

    def test_a_real_update_carries_the_field(self, tmp_path, monkeypatch, capfd):
        """`update` run by the CLI on a real memory in a real store carries
        `last_cascade_skipped`: 0 when no file link was left behind. RED WHEN
        the envelope drops the field or the update aborts."""
        import json

        from fixtures.identity_git import assert_outside_repository, make_repo
        from scripts.cli import main
        from scripts.database import db_connection, ensure_initialized
        from scripts.memory_api import PACTMemory

        assert_outside_repository(tmp_path)
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
        monkeypatch.chdir(make_repo(tmp_path / "proj", remote="https://github.com/o/proj.git"))
        store = tmp_path / "store.db"
        with db_connection(store) as conn:
            ensure_initialized(conn)
        memory_id = PACTMemory(session_id="s", db_path=store).save({"context": "x"}, sync_to_claude=False)
        with pytest.raises(SystemExit) as exit_info:
            main(["update", memory_id, '{"context": "y"}', "--db-path", str(store)])
        captured = capfd.readouterr()
        assert exit_info.value.code == 0, captured
        assert json.loads(captured.out)["result"]["last_cascade_skipped"] == 0, captured.out


@pytest.fixture(scope="module")
def null_rig(tmp_path_factory):
    """The layout cells of `TestNullOverridePathIsMeasured`, built once, with
    the CLI runner, the origin-read shim and git's outside-store measurement.
    """
    import os
    import types
    import shutil
    import subprocess

    base = tmp_path_factory.mktemp("null_override_matrix")
    home, mem = base / "home", base / "mem"
    home.mkdir()
    mem.mkdir()
    store = mem / "memory.db"
    real_git = shutil.which("git")
    shim = _git_failing_the_origin_read(base / "shim", real_git)
    cli_path = SCRIPTS / "cli.py"
    plain_path = os.pathsep.join((os.path.dirname(real_git), "/usr/bin", "/bin"))

    def run(argv, cwd, declared, shimmed):
        env = {
            "PATH": (str(shim) + os.pathsep + plain_path) if shimmed else plain_path,
            "HOME": str(home),
            "PACT_TEST_MEMORY_DIR": str(mem),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        if declared is not None:
            env["CLAUDE_PROJECT_DIR"] = str(declared)
        return subprocess.run(
            [CHILD_PYTHON, str(cli_path), *argv, "--db-path", str(store)],
            cwd=cwd, env=env, capture_output=True, text=True, timeout=60,
        )

    def points_at_outside_store(cwd):
        """Whether the checkout's `.git` names a git dir outside the checkout
        that is neither a linked worktree's nor a submodule's admin dir.

        Measured by git itself: the git dir lies outside the checkout, it is
        its own common dir (a linked worktree's admin dir is not), and the
        checkout has no superproject (a submodule's admin dir has one).
        """
        out = subprocess.run(
            [
                real_git, "-C", str(cwd), "rev-parse", "--absolute-git-dir",
                "--path-format=absolute", "--git-common-dir",
                "--show-superproject-working-tree",
            ],
            capture_output=True, text=True, timeout=30,
            env={"PATH": plain_path, "HOME": str(home)},
        )
        if out.returncode != 0:
            return False
        lines = out.stdout.splitlines()
        git_dir = os.path.realpath(lines[0])
        common = os.path.realpath(lines[1])
        superproject = lines[2] if len(lines) > 2 else ""
        root = os.path.realpath(cwd)
        outside = os.path.commonpath([git_dir, root]) != root
        return outside and git_dir == common and not superproject

    setup = run(["setup"], base, None, False)
    assert setup.returncode == 0, setup.stderr
    layouts = TestNullOverridePathIsMeasured._layouts(base)
    return types.SimpleNamespace(
        base=base, home=home, run=run, layouts=layouts,
        shim_path=str(shim) + os.pathsep + plain_path,
        outside={cell: points_at_outside_store(cwd) for cell, (cwd, _, _) in layouts.items()},
    )


@pytest.fixture(scope="module")
def matrix(null_rig):
    """{(cause, layout): (emitted reason, emitted override_path, outside)},
    from the `project-id show` envelope with CLAUDE_PROJECT_DIR set."""
    import json

    result = {}
    for (cause, layout), (cwd, declared, shimmed) in null_rig.layouts.items():
        out = null_rig.run(["project-id", "show"], cwd, cwd if declared is None else declared, shimmed)
        record = json.loads(out.stdout)["result"]["decline_reason"] or {}
        result[(cause, layout)] = (
            record.get("reason"), record.get("override_path"), null_rig.outside[(cause, layout)],
        )
    return result


@pytest.fixture(scope="module")
def routed_matrix(null_rig):
    """{(cause, layout, route): (reason, override_path, outside)} for every
    resolver route that reaches the cell, measured in-process.

    Every route in `identity_routes.ROUTES` is pointed at every cell. A route
    reaches a cell when its own rung answered. A declaration cell names a
    missing directory, so a route that must enter it cannot address it and is
    recorded in `skipped`. Any other raise is recorded in `errors`, a route whose rung did
    not answer in `unreached`, and a reached route that bound instead of
    declining in `bound`, with whether git, run as the route ran it, finds no
    repository (the route then cannot see the cause it was pointed at).
    """
    import os
    import subprocess

    from fixtures import identity_routes as routes

    cells, errors, unreached, bound, skipped = {}, {}, {}, {}, set()
    runs = 0
    for (cause, layout), (cwd, declared, shimmed) in null_rig.layouts.items():
        target = cwd if declared is None else declared
        if declared is None:
            (target / "sub").mkdir(exist_ok=True)
        for route, (fn, sources) in routes.ROUTES.items():
            runs += 1
            elsewhere = null_rig.base / "elsewhere" / f"r{runs}"
            elsewhere.mkdir(parents=True)
            with pytest.MonkeyPatch.context() as mp:
                routes._clear(mp)
                mp.setenv("HOME", str(null_rig.home))
                if shimmed:
                    mp.setenv("PATH", null_rig.shim_path)
                try:
                    detected = fn(mp, target, elsewhere)
                except Exception as exc:  # recorded and asserted on, not hidden
                    unaddressable = isinstance(exc, FileNotFoundError) and not os.path.exists(target)
                    if declared is not None and unaddressable:
                        skipped.add((cause, layout, route))
                    else:
                        errors[(cause, layout, route)] = repr(exc)
                    continue
                # Ask git where the route was pointed: its cwd, unless the
                # route left for `elsewhere` to declare the target, where git
                # finds nothing and would excuse any bind.
                here = os.getcwd()
                pointed = str(target) if os.path.commonpath([here, str(elsewhere)]) == str(elsewhere) else here
                looked = subprocess.run(
                    ["git", "rev-parse", "--git-dir"], cwd=pointed if os.path.isdir(pointed) else here,
                    env=dict(os.environ), capture_output=True, text=True, timeout=30,
                )
            _, rung = routes._answer(detected)
            if rung not in sources:
                unreached[(cause, layout, route)] = rung
                continue
            record = detected.decline_reason or {}
            if not record:
                bound[(cause, layout, route)] = (
                    not os.path.exists(target) or looked.returncode != 0
                )
                continue
            cells[(cause, layout, route)] = (
                record.get("reason"), record.get("override_path"),
                null_rig.outside[(cause, layout)],
            )
    return {"cells": cells, "errors": errors, "unreached": unreached, "bound": bound, "skipped": skipped}


@pytest.fixture(scope="module")
def null_cells(routed_matrix):
    return routed_matrix["cells"]


class TestNullOverridePathIsMeasured:
    """When `override_path` is null is MEASURED, never restated.

    Every cause the code defines (`DECLINE_REASONS`) is produced in each
    layout `_layouts` builds for it (`ONE_LAYOUT_CAUSES` have a single
    layout, so "null in every cell" is one layout's evidence for them), and
    every resolver route in
    `identity_routes.ROUTES` is pointed at each cell. The detected decline
    decides: a cause that is null in every cell belongs in the SKILL's cause
    list, and a cell that nulls a cause which elsewhere carries a path is a
    location route the SKILL clause must name. A new null route, a new cause,
    or a dropped route therefore reds an arm here without anyone editing a
    list, and a route added to `ROUTES` is measured here without an edit. A
    resolver rung added without a route reds the rung-parity test's call-site
    census; a route input added without a route (an environment variable, a
    record reader) reds TestEveryRouteEntryConditionIsARoute. The `project-id
    show` envelope anchors the in-process measurement on the
    CLAUDE_PROJECT_DIR route.
    """

    BAD_ORIGIN = "https://host/own%ZZr/repo.git"

    # The causes `_layouts` builds in one layout only.
    ONE_LAYOUT_CAUSES = {"broken_git_marker", "declaration_unresolved", "submodule_checkout"}

    # The SKILL clause states the location route as a PROPERTY of the cell,
    # measured per cell by git (see `points_at_outside_store`).
    OUTSIDE_PHRASE = (
        "when the checkout's .git points at a git directory outside it that is "
        "neither a linked worktree's nor a submodule's admin directory"
    )

    CLAUSE_START = (
        "First, when no override file can remedy the decline: that is the case for"
    )

    @staticmethod
    def _git(*args, cwd=None):
        import subprocess

        subprocess.run(
            [
                "git", "-c", "protocol.file.allow=always", "-c", "user.name=x",
                "-c", "user.email=x@x", *args,
            ],
            cwd=cwd, check=True, capture_output=True, timeout=30,
        )

    @classmethod
    def _repo(cls, path, origin=None, commit=False, bare=False):
        cls._git("init", "-q", *(["--bare"] if bare else []), str(path))
        if origin:
            cls._git("-C", str(path), "remote", "add", "origin", origin)
        if commit:
            cls._git("-C", str(path), "commit", "-q", "--allow-empty", "-m", "i")
        return path

    @classmethod
    def _layouts(cls, base):
        """{(cause, layout): (cwd, declared_dir, shim_origin_read_failure)}."""
        cells = {}
        bad = cls.BAD_ORIGIN
        good = "https://github.com/acme/{}.git"
        own = base / "own"
        own.mkdir()
        cells[("origin_unrepresentable", "own")] = (cls._repo(own / "o1", bad), None, False)
        cells[("origin_unreadable", "own")] = (
            cls._repo(own / "o2", good.format("o2")), None, True,
        )
        (own / "o3").mkdir()
        (own / "o3" / ".git").write_text("garbage\n", encoding="utf-8")
        cells[("broken_git_marker", "own")] = (own / "o3", None, False)
        cells[("no_working_tree", "own")] = (
            cls._repo(own / "o4.git", good.format("o4"), bare=True), None, False,
        )
        (own / "cwd").mkdir()
        cells[("declaration_unresolved", "own")] = (own / "cwd", own / "missing", False)

        wt = base / "wt"
        wt.mkdir()
        main = cls._repo(wt / "main", bad, commit=True)
        cls._git("-C", str(main), "worktree", "add", "-q", str(wt / "linked"))
        cells[("origin_unrepresentable", "worktree")] = (wt / "linked", None, False)
        main2 = cls._repo(wt / "main2", good.format("w2"), commit=True)
        cls._git("-C", str(main2), "worktree", "add", "-q", str(wt / "linked2"))
        cells[("origin_unreadable", "worktree")] = (wt / "linked2", None, True)

        sub = base / "sub"
        sub.mkdir()
        for name, origin, shim, cause in (
            ("s1", None, False, "submodule_checkout"),
            ("s2", bad, False, "origin_unrepresentable"),
            ("s3", good.format("s3"), True, "origin_unreadable"),
        ):
            source = cls._repo(sub / f"{name}src", None, commit=True)
            superproject = cls._repo(sub / name, good.format(name), commit=True)
            cls._git("-C", str(superproject), "submodule", "add", "-q", str(source), "mod")
            if origin:
                cls._git("-C", str(superproject / "mod"), "remote", "set-url", "origin", origin)
            cells[(cause, "submodule")] = (superproject / "mod", None, shim)

        red = base / "redirect"
        red.mkdir()
        victim = cls._repo(red / "victim", good.format("victim"))
        (red / "forged").mkdir()
        (red / "forged" / ".git").write_text(f"gitdir: {victim / '.git'}\n", encoding="utf-8")
        cells[("gitfile_redirect", "redirect")] = (red / "forged", None, False)

        ext = base / "external"
        (ext / "stores").mkdir(parents=True)
        for name, origin, shim, cause in (
            ("e1", bad, False, "origin_unrepresentable"),
            ("e2", good.format("e2"), True, "origin_unreadable"),
        ):
            cls._git("init", "-q", f"--separate-git-dir={ext / 'stores' / (name + '.git')}", str(ext / name))
            cls._git("-C", str(ext / name), "remote", "add", "origin", origin)
            cells[(cause, "external")] = (ext / name, None, shim)
        cls._repo(ext / "stores" / "e3.git", good.format("e3"), bare=True)
        (ext / "e3").mkdir()
        (ext / "e3" / ".git").write_text(
            f"gitdir: {ext / 'stores' / 'e3.git'}\n", encoding="utf-8"
        )
        cells[("no_working_tree", "external")] = (ext / "e3", None, False)

        sym = base / "symlink"
        (sym / "stores").mkdir(parents=True)
        for name, origin, shim, cause in (
            ("y1", bad, False, "origin_unrepresentable"),
            ("y2", good.format("y2"), True, "origin_unreadable"),
        ):
            cls._repo(sym / name, origin)
            (sym / name / ".git").rename(sym / "stores" / f"{name}.git")
            (sym / name / ".git").symlink_to(sym / "stores" / f"{name}.git")
            cells[(cause, "symlink")] = (sym / name, None, shim)
        victim2 = cls._repo(sym / "victim", good.format("victim2"))
        (sym / "linked").mkdir()
        (sym / "linked" / ".git").symlink_to(victim2 / ".git")
        cells[("gitfile_redirect", "symlink")] = (sym / "linked", None, False)

        swt = base / "sepworktree"
        (swt / "stores").mkdir(parents=True)
        for name, origin, shim, cause in (
            ("w1", bad, False, "origin_unrepresentable"),
            ("w2", good.format("sw2"), True, "origin_unreadable"),
        ):
            cls._git("init", "-q", f"--separate-git-dir={swt / 'stores' / (name + '.git')}", str(swt / name))
            cls._git("-C", str(swt / name), "remote", "add", "origin", origin)
            cls._git("-C", str(swt / name), "commit", "-q", "--allow-empty", "-m", "i")
            cls._git("-C", str(swt / name), "worktree", "add", "-q", str(swt / f"{name}-linked"))
            cells[(cause, "sepworktree")] = (swt / f"{name}-linked", None, shim)
        return cells

    def _clause(self) -> str:
        row = _show_fields()
        return row[row.index("override_path is the"):]

    def _documented_causes(self) -> set:
        clause = self._clause()
        start = clause.index(self.CLAUSE_START) + len(self.CLAUSE_START)
        listed = clause[start:clause.index(".", start)]
        return {n.strip() for n in listed.replace(" and ", ", ").split(",") if n.strip()}

    @staticmethod
    def _always_null(matrix) -> set:
        """The causes whose override path is null in every cell built for
        them: for a cause in `ONE_LAYOUT_CAUSES` that is one layout."""
        causes = {cell[0] for cell in matrix}
        return {
            cause for cause in causes
            if all(path is None for cell, (_, path, _) in matrix.items() if cell[0] == cause)
        }

    def _location_nulls(self, matrix) -> dict:
        """Cells nulled by location: a cause that is pathed elsewhere."""
        always = self._always_null(matrix)
        return {
            cell: outside for cell, (_, path, outside) in matrix.items()
            if path is None and cell[0] not in always
        }

    def _location_routes(self, matrix) -> set:
        return {cell[1] for cell in self._location_nulls(matrix)}

    def test_no_route_raises_on_any_cell(self, routed_matrix):
        assert routed_matrix["errors"] == {}

    def test_every_route_reaches_every_cell(self, routed_matrix):
        """A route whose rung does not answer measures nothing here."""
        assert routed_matrix["unreached"] == {}

    # The reached cells that bind instead of declining, each with why: a
    # bind anywhere else is a dropped decline, whether or not git can see a
    # repository there.
    # A declared directory that is gone cannot be entered, so a route that
    # must start inside it has no cell. The record route never enters it.
    EXPECTED_SKIPS = {
        ("declaration_unresolved", "own", route) for route in (
            "cwd marker",
            "cwd marker (ceiling one level down)",
            "git root",
            "git root (subdirectory)",
            "git root (via symlinked cwd)",
            "user setting over a cwd marker (forced)",
        )
    }

    EXPECTED_BINDS = {
        # A bare repository holds no .git marker, so the walk under the
        # ceiling finds none.
        ("no_working_tree", "own", "cwd marker"),
        ("no_working_tree", "own", "cwd marker (ceiling one level down)"),
        # The walk finds no marker in the bare repository, so the user
        # setting answers.
        ("no_working_tree", "own", "user setting over a cwd marker (forced)"),
        # The forced record check names the plain folder the declaration
        # missed.
        ("declaration_unresolved", "own", "worktree identity record (forced)"),
    }

    def test_a_route_binds_only_where_git_finds_no_repository(self, routed_matrix):
        """A reached route that binds instead of declining is judged only
        where the route cannot see the repository it was pointed at, and only
        at the cells `EXPECTED_BINDS` names: a cause whose layout git never
        finds (a broken `.git`, an unresolved declaration) would otherwise
        excuse any bind there."""
        seen = {cell for cell, hidden in routed_matrix["bound"].items() if not hidden}
        assert seen == set(), f"bound although git finds the repository: {seen}"
        assert set(routed_matrix["bound"]) == self.EXPECTED_BINDS, sorted(routed_matrix["bound"])

    def test_only_the_named_routes_cannot_address_a_missing_declaration(self, routed_matrix):
        """RED WHEN a route that used to answer for a declared directory that
        is gone starts raising `FileNotFoundError` there, or one of the
        routes that must enter the directory stops raising: either way the
        set of cells nothing measured has changed."""
        assert routed_matrix["skipped"] == self.EXPECTED_SKIPS, sorted(routed_matrix["skipped"])

    def test_every_route_and_every_cell_is_measured(self, null_rig, null_cells):
        from fixtures import identity_routes as routes

        assert {cell[2] for cell in null_cells} == set(routes.ROUTES)
        assert {cell[:2] for cell in null_cells} == set(null_rig.layouts)

    def test_the_envelope_reports_what_the_detection_set(self, matrix, null_cells):
        detected = {cell[:2]: value for cell, value in null_cells.items() if cell[2] == "CLAUDE_PROJECT_DIR"}
        assert matrix == detected

    def test_each_cell_declines_for_the_cause_it_was_built_for(self, null_cells):
        wrong = {cell: got for cell, (got, _, _) in null_cells.items() if got != cell[0]}
        assert wrong == {}, f"a layout builder produced another cause: {wrong}"

    def test_every_cause_the_code_defines_is_measured(self, null_cells):
        from scripts.project_identity import DECLINE_REASONS

        assert {cell[0] for cell in null_cells} == set(DECLINE_REASONS)

    def test_the_causes_built_in_one_layout_are_the_named_ones(self, null_rig):
        """RED WHEN a cause is measured on a single layout and the class text
        does not say so. It compares this module's layout table with
        `ONE_LAYOUT_CAUSES`, both test-side: no change to production code
        can red it."""
        layouts = {}
        for cause, layout in null_rig.layouts:
            layouts.setdefault(cause, set()).add(layout)
        assert {cause for cause, built in layouts.items() if len(built) == 1} == self.ONE_LAYOUT_CAUSES

    def test_the_documented_causes_are_the_always_null_causes(self, null_cells):
        assert self._documented_causes() == self._always_null(null_cells)

    def test_every_location_route_is_named(self, null_cells):
        """Every location null is a cell that points at an outside store, and
        the clause names that route."""
        nulls = self._location_nulls(null_cells)
        unnamed = {cell for cell, outside in nulls.items() if not outside}
        assert unnamed == set(), f"override_path is null by a route the SKILL does not name: {unnamed}"
        if nulls:
            assert self.OUTSIDE_PHRASE in self._clause()

    def test_the_outside_clause_holds_in_every_outside_cell(self, null_cells):
        """The clause claims EVERY outside-store cell is null for a pathed
        cause; such a cell that prints a path falsifies it."""
        if self.OUTSIDE_PHRASE not in self._clause():
            # No claim to check is right only when no cell is nulled by
            # location; a clause dropped while such cells exist fails here.
            assert not self._location_nulls(null_cells), "the outside-store clause is gone"
            return
        always = self._always_null(null_cells)
        printed = {
            cell: path for cell, (_, path, outside) in null_cells.items()
            if outside and cell[0] not in always and path is not None
        }
        assert printed == {}, f"outside store, yet a path is printed: {printed}"

    def test_no_unmeasured_location_route_is_claimed(self, null_cells):
        assert "override_path is the <git-common-dir>/pact-project-id file" in self._clause()
        if not self._location_nulls(null_cells):
            assert self.OUTSIDE_PHRASE not in self._clause(), "documented but measures no null"

    def test_the_withheld_path_is_the_users_decision(self):
        """The row states the null case bare; the decline remedies say who
        writes a pin for the withheld path, and the old rationale is gone."""
        body = _body(SKILL)
        assert "because a forged pointer looks the same" not in body
        remedies = body[body.index("Decline remedies."):body.index("WHEN A PROJECT RETURNS NO MEMORIES")]
        assert (
            "When override_path is null because the checkout's .git points at an "
            "outside git directory, a pin in that git directory may remedy the "
            "decline; only the user writes it, as above."
        ) in remedies

    def test_the_show_row_names_the_remote_helper_source(self):
        assert (
            "identity_detail names the remedy when source is remote helper (a "
            "folder-name id from a remote-helper or ftp origin), unusable origin "
            "(a folder-name id from an origin git cannot use) or loopback origin (a "
            "folder-name id from an origin whose host is this machine), or when source is origin "
            "remote and the origin is an ssh or scp url whose host looks like an ssh "
            "host alias (no dot, or a name in which github.com is followed by a "
            "character other than a dot, such as github.com-work) or a url (ssh://, "
            "https://, http:// or git://) whose id keeps a port that is not its "
            "scheme's default; else null."
        ) in _show_fields()

    def test_the_show_fields_name_every_source_the_code_discloses(self):
        """The show field list names each `source` value the resolver can
        disclose (a literal `source`, `label` or `decline_label`, a declared
        rung's label, the recorded label, and `_disclosed_source`'s returns),
        and the JSON example carries the field. RED WHEN a source the code
        emits is undocumented, or the list names one it never emits.

        WHAT IS READ: a value written at one of those sites as a string
        literal, or as a module-level name bound to one. NOT READ: a value
        computed any other way (a local variable, a call, a name imported
        from another module); a source emitted only that way is outside this
        arm."""
        import ast
        import re

        tree = ast.parse((SKILL.parent / "scripts" / "memory_api.py").read_text(encoding="utf-8"))
        named = {
            target.id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            for target in node.targets if isinstance(target, ast.Name)
        }

        def text(value):
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
            if isinstance(value, ast.Name):
                return named.get(value.id)
            return None

        emitted = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    values = kw.value.values if isinstance(kw.value, ast.BoolOp) else [kw.value]
                    if kw.arg in ("source", "label", "decline_label"):
                        emitted |= {text(v) for v in values} - {None}
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "_declared_dir_identity":
                    # `source` by position or by keyword; a call that passes neither fails here.
                    given = node.args[1] if len(node.args) > 1 else next(
                        (kw.value for kw in node.keywords if kw.arg == "source"), None)
                    assert given is not None, ast.unparse(node)
                    if text(given) is not None:
                        emitted.add(text(given))
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and any(
                isinstance(t, ast.Name) and t.id == "recorded_label" for t in node.targets
            ):
                emitted.add(node.value.value)
            if isinstance(node, ast.FunctionDef) and node.name == "_disclosed_source":
                emitted |= {
                    text(r.value) for r in ast.walk(node) if isinstance(r, ast.Return)
                } - {None}
        assert {"origin remote", "remote helper", "unusable origin", "unresolved"} <= emitted, emitted
        raw = SKILL.read_text(encoding="utf-8")
        bullet = next(line for line in raw.splitlines() if line.startswith("- `source` says how the id was decided: "))
        documented = set(re.findall(r"`([^`]+)`", bullet)) - {"source", "<git-common-dir>/pact-project-id", "project_id"}
        assert documented == emitted, (documented ^ emitted)
        row = next(line for line in raw.splitlines() if line.startswith("| `project-id show` |"))
        assert '"source": "origin remote"' in row

    def test_the_show_row_says_process_repo_root_is_the_main_checkout(self):
        assert (
            "process_repo_root is the root of the process's repository, the main "
            "checkout from a linked worktree."
        ) in _show_fields()

    def test_the_show_row_names_what_repo_root_is(self):
        assert (
            "repo_root is the identity root;"
        ) in _show_fields()

    DOC_LEAD = "It is None for "

    def test_the_decline_record_docstring_lists_the_always_null_causes(self, null_cells):
        from scripts.project_identity import decline_record

        doc = _flatten(decline_record.__doc__ or "")
        assert doc.count(self.DOC_LEAD) == 1, "the null-cause sentence must appear once"
        start = doc.index(self.DOC_LEAD) + len(self.DOC_LEAD)
        listed = doc[start:doc.index(".", start)]
        names = {n.strip() for n in listed.replace(" and ", ", ").split(",") if n.strip()}
        assert names == self._always_null(null_cells)
        assert "when no repository was found" not in doc

    DOC_LOCATION = (
        "It is also None for every other cause when the checkout's .git "
        "points at a git directory outside the checkout"
    )

    def test_the_decline_record_docstring_names_the_location_route(self, null_cells):
        from scripts.project_identity import decline_record

        doc = _flatten(decline_record.__doc__ or "")
        # Keyed on the measured cells a location nulls, whichever layouts
        # they are, not on one layout's name.
        assert (self.DOC_LOCATION in doc) is bool(self._location_nulls(null_cells)), (
            sorted(self._location_routes(null_cells)))

    def test_a_redirect_decline_can_never_carry_a_path(self):
        from scripts.project_identity import decline_record

        with pytest.raises(ValueError):
            decline_record("gitfile_redirect", "/r/.git/pact-project-id")


@pytest.fixture(scope="module")
def override_read_matrix(tmp_path_factory):
    """{(shape, route): cell} for every shape x every resolver route.

    The routes and the hostile shapes come from `fixtures.identity_routes`,
    which the rung-parity test checks against the code's rung call sites and
    TestEveryRouteEntryConditionIsARoute checks against the resolver's route
    inputs, so a route or shape added there is measured here without an edit. The shapes
    below add the outcomes the skill sentence also covers: resolved
    checkouts, decline causes, a home-directory root and a no-working-tree
    repository. Each cell plants an UNUSABLE override at the common dir git
    reports for the target, runs the route in-process, and records:
    `reached` (the route's own rung answered, by the route's source set),
    `read` (an `override_ignored` record was set), and the never-read
    properties measured by git and the environment on the same target. A
    shared shape that documents a HOME (`identity_routes.home_for`) runs with
    HOME set to it, and its cells record the HOME they ran with (`home`), the
    one the shape documents (`home_expected`) and the target.
    """
    import os
    import shutil
    import subprocess

    from fixtures import identity_routes as routes

    T = TestNullOverridePathIsMeasured
    base_root = tmp_path_factory.mktemp("override_read_matrix")
    real_git = shutil.which("git")
    shim = _git_failing_the_origin_read(base_root / "shim", real_git)
    good = "https://github.com/acme/{}.git"

    def with_sub(target):
        (target / "sub").mkdir(exist_ok=True)
        return target

    def own_unrepresentable(base):
        return with_sub(T._repo(base / "target", T.BAD_ORIGIN))

    def own_origin_unreadable(base):
        return with_sub(T._repo(base / "target", good.format("unreadable")))

    def own_symlinked_store(base):
        T._repo(base / "target", good.format("symstore"))
        (base / "target" / ".git").rename(base / "symstore.git")
        (base / "target" / ".git").symlink_to(base / "symstore.git")
        return with_sub(base / "target")

    def own_external_store(base):
        T._git("init", "-q", f"--separate-git-dir={base / 'store.git'}", str(base / "target"))
        T._git("-C", str(base / "target"), "remote", "add", "origin", good.format("extstore"))
        return with_sub(base / "target")

    def own_external_unrepresentable(base):
        T._git("init", "-q", f"--separate-git-dir={base / 'store.git'}", str(base / "target"))
        T._git("-C", str(base / "target"), "remote", "add", "origin", T.BAD_ORIGIN)
        return with_sub(base / "target")

    def own_store_worktree(base):
        T._git("init", "-q", f"--separate-git-dir={base / 'store.git'}", str(base / "main"))
        T._git("-C", str(base / "main"), "remote", "add", "origin", good.format("storewt"))
        T._git("-C", str(base / "main"), "commit", "-q", "--allow-empty", "-m", "i")
        T._git("-C", str(base / "main"), "worktree", "add", "-q", str(base / "target"))
        return with_sub(base / "target")

    def own_store_named_dotgit(base):
        (base / "store").mkdir()
        T._git("init", "-q", f"--separate-git-dir={base / 'store' / '.git'}", str(base / "target"))
        T._git("-C", str(base / "target"), "remote", "add", "origin", good.format("dotgit"))
        return with_sub(base / "target")

    def own_submodule_local_origin(base):
        src = T._repo(base / "src", None, commit=True)
        sup = T._repo(base / "super", good.format("super"), commit=True)
        T._git("-C", str(sup), "submodule", "add", "-q", str(src), "mod")
        return with_sub(sup / "mod")

    def own_bare_repository(base):
        return with_sub(T._repo(base / "target.git", good.format("bare"), bare=True))

    def home_root(base):
        return with_sub(T._repo(base / "target", good.format("home")))

    # name -> (builder, environment the cell runs under, given the target)
    extra = {
        "own_unrepresentable": (own_unrepresentable, None),
        "own_origin_unreadable": (
            own_origin_unreadable, lambda target: {"PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"},
        ),
        "own_symlinked_store": (own_symlinked_store, None),
        "own_external_store": (own_external_store, None),
        "own_external_unrepresentable": (own_external_unrepresentable, None),
        "own_store_worktree": (own_store_worktree, None),
        "own_store_named_dotgit": (own_store_named_dotgit, None),
        "own_submodule_local_origin": (own_submodule_local_origin, None),
        "own_bare_repository": (own_bare_repository, None),
        "home_root": (home_root, lambda target: {"HOME": str(target)}),
    }

    def home_env(name):
        """The environment a shared shape runs under: its documented HOME."""
        if getattr(routes.SHAPES[name], "home", None) is None:
            return None
        return lambda target: {"HOME": str(routes.home_for(name, target))}

    shapes = {name: (build, home_env(name)) for name, build in routes.SHAPES.items()}
    replaced = set(shapes) & set(extra)
    assert not replaced, f"an extra shape takes a shared shape's name: {sorted(replaced)}"
    shapes.update(extra)

    def git_out(target, *args):
        out = subprocess.run(
            [real_git, "-C", str(target), *args], capture_output=True, text=True, timeout=30,
        )
        return out.stdout.strip() if out.returncode == 0 else None

    def raw_git(where, *args):
        """git's answer with only its line end removed: a path may end in a space."""
        out = subprocess.run([real_git, "-C", where, *args], capture_output=True, timeout=30)
        return os.fsdecode(out.stdout[:-1]) if out.returncode == 0 and out.stdout else None

    def work_tree_elsewhere(target):
        toplevel = raw_git(str(target), "rev-parse", "--show-toplevel")
        git_dir = raw_git(str(target), "rev-parse", "--absolute-git-dir")
        if not toplevel or not git_dir:
            return False
        there = raw_git(toplevel, "rev-parse", "--absolute-git-dir")
        if os.path.realpath(there or os.sep) != os.path.realpath(git_dir):
            return True
        # Or the git dir records a work tree (`core.worktree`) and it is
        # not the folder holding this `.git`: a pointer at a submodule's
        # git dir written in another folder.
        recorded = raw_git(str(target), "config", "--get", "core.worktree")
        return recorded is not None and os.path.realpath(toplevel) != os.path.realpath(target)

    def properties(target, home):
        common = git_out(target, "rev-parse", "--path-format=absolute", "--git-common-dir")
        git_dir = git_out(target, "rev-parse", "--absolute-git-dir")
        unlinked_admin = False
        if common and git_dir and os.path.realpath(git_dir) != os.path.realpath(common):
            back = os.path.join(git_dir, "gitdir")
            linked = Path(back).read_text(encoding="utf-8").strip() if os.path.isfile(back) else ""
            unlinked_admin = os.path.realpath(linked) != os.path.realpath(os.path.join(target, ".git"))
        toplevel = git_out(target, "rev-parse", "--show-toplevel")
        # The session's checkout is HOME when the target is, or when git's
        # worktree toplevel for it is (a stray `.git` git skips).
        return {
            "bare": git_out(target, "rev-parse", "--is-bare-repository") == "true",
            "unlinked_admin": unlinked_admin,
            "home_root": os.path.realpath(target) == os.path.realpath(home) or (
                toplevel is not None and os.path.realpath(toplevel) == os.path.realpath(home)
            ),
            # git, asked at the top level it names, answers another git dir or
            # none; or the git dir records a work tree that is not the target.
            "work_tree_elsewhere": work_tree_elsewhere(target),
        }

    cells = {}
    for shape, (build, env_for) in shapes.items():
        for route, (run, sources) in routes.ROUTES.items():
            base = base_root / f"c{len(cells)}"
            base.mkdir()
            target = build(base)
            elsewhere = base / "elsewhere"
            elsewhere.mkdir()
            pin = routes.plant_unusable_pin(target)
            env = env_for(target) if env_for else {}
            with pytest.MonkeyPatch.context() as mp:
                routes._clear(mp)
                for key, value in env.items():
                    mp.setenv(key, value)
                try:
                    detected = run(mp, target, elsewhere)
                except Exception as exc:  # noqa: BLE001 - a raising route is a result
                    cells[(shape, route)] = {"reached": False, "error": repr(exc)}
                    continue
                home = os.environ["HOME"]
            _answer, rung = routes._answer(detected)
            documented = routes.home_for(shape, target) if shape in routes.SHAPES else None
            toplevel = git_out(target, "rev-parse", "--show-toplevel")
            cells[(shape, route)] = {
                "error": None,
                "reached": rung in sources,
                "placeable": pin is not None,
                "home": os.path.realpath(home),
                "home_expected": os.path.realpath(documented) if documented else None,
                "target": os.path.realpath(target),
                "toplevel": os.path.realpath(toplevel) if toplevel else None,
                "read": routes._override(detected) is not None,
                **properties(target, home),
            }
    # The one decline that is a property of the route, not of a shape.
    base = base_root / "declaration_unresolved"
    (base / "elsewhere").mkdir(parents=True)
    with pytest.MonkeyPatch.context() as mp:
        routes._clear(mp)
        mp.chdir(base / "elsewhere")
        mp.setenv("CLAUDE_PROJECT_DIR", str(base / "missing"))
        detected = routes._detect()
        home = os.environ["HOME"]
    # Its properties are measured on the declared target as every other
    # cell's are, not assumed: the declared rung answers, and git reports no
    # common dir to plant a pin in.
    _answer, rung = routes._answer(detected)
    cells[("declaration_unresolved", "CLAUDE_PROJECT_DIR")] = {
        "error": None, "reached": rung in routes.ROUTES["CLAUDE_PROJECT_DIR"][1],
        "placeable": routes.plant_unusable_pin(base / "missing") is not None,
        "read": routes._override(detected) is not None,
        **properties(base / "missing", home),
    }
    return cells


@pytest.fixture(scope="module")
def override_cli_anchors(tmp_path_factory):
    """{route: (in-process override, CLI-envelope override)} for the five
    routes of the `plain` table below, each reached by a subprocess given only
    a working directory and environment, on one read shape and one never-read
    shape. The other routes of `identity_routes.ROUTES` need an in-process
    patch and are not run through the CLI here."""
    import json
    import os
    import subprocess

    from fixtures import identity_routes as routes

    base_root = tmp_path_factory.mktemp("override_cli_anchors")
    mem = base_root / "mem"
    mem.mkdir()
    store = mem / "memory.db"
    env0 = {"PATH": os.environ["PATH"], "HOME": str(base_root), "PACT_TEST_MEMORY_DIR": str(mem),
            "GIT_CONFIG_NOSYSTEM": "1"}
    setup = subprocess.run([CHILD_PYTHON, str(SCRIPTS / "cli.py"), "setup", "--db-path", str(store)],
                           cwd=base_root, env=env0, capture_output=True, text=True, timeout=60)
    assert setup.returncode == 0, setup.stderr
    # route -> (cwd, CLAUDE_PROJECT_DIR, GIT_CEILING_DIRECTORIES), given target/elsewhere
    plain = {
        "git root": lambda t, e: (t, None, None),
        "git root (subdirectory)": lambda t, e: (t / "sub", None, None),
        "CLAUDE_PROJECT_DIR": lambda t, e: (e, t, None),
        "CLAUDE_PROJECT_DIR (subdirectory)": lambda t, e: (e, t / "sub", None),
        "cwd marker": lambda t, e: (t / "sub", None, t),
    }
    anchors = {}
    for shape in ("foreign_external_store", "bare_target"):
        for route, place in plain.items():
            run, _sources = routes.ROUTES[route]
            base = base_root / f"{shape}-{len(anchors)}"
            base.mkdir()
            target = routes.SHAPES[shape](base)
            elsewhere = base / "elsewhere"
            elsewhere.mkdir()
            routes.plant_unusable_pin(target)
            with pytest.MonkeyPatch.context() as mp:
                routes._clear(mp)
                inproc = routes._override(run(mp, target, elsewhere))
            cwd, declared, ceiling = place(target, elsewhere)
            env = dict(env0)
            if declared is not None:
                env["CLAUDE_PROJECT_DIR"] = str(declared)
            if ceiling is not None:
                env["GIT_CEILING_DIRECTORIES"] = str(ceiling)
            out = subprocess.run(
                [CHILD_PYTHON, str(SCRIPTS / "cli.py"), "project-id", "show", "--db-path", str(store)],
                cwd=cwd, env=env, capture_output=True, text=True, timeout=60,
            )
            ignored = json.loads(out.stdout)["result"].get("override_ignored")
            cli = (ignored.get("reason"), ignored.get("path") is None) if ignored else None
            anchors[(shape, route)] = (inproc, cli)
    return anchors


class TestOverrideIsReadOnEveryRouteItIsSaidToBe:
    """Where an unusable override file is READ (and so reported) is measured,
    over every shape x every resolver route.

    `read` is whether the detection set `override_ignored`; the properties
    that name each never-read route are measured by git and the environment
    on the same target. Only cells whose own rung answered are judged (a route
    that hands a shape to another rung measures that rung, not itself). Every
    reached placeable cell that is not read must carry a property the SKILL
    names, every reached cell carrying one must not be read, the SKILL names
    a property exactly when some reached cell measures it, and every route
    and every shape is reached somewhere. Cross-route AGREEMENT of the
    override disclosure is the rung-parity test's assertion; this class owns
    the skill sentence.
    """

    # Each measured property and the SKILL phrase that names its route.
    NEVER_READ = {
        "bare": "when git gives no working tree for the repository",
        "unlinked_admin": (
            "when the checkout's .git names a linked worktree's admin directory "
            "that does not link back to it"
        ),
        "home_root": (
            "when the checkout the session is in is the user's home directory "
            "(a linked worktree included)"
        ),
        "work_tree_elsewhere": (
            "when the repository's core.worktree names a folder other than "
            "the one holding its .git"
        ),
    }
    NO_GIT_DIR = (
        "or when no git directory is found (a broken .git marker or a "
        "declaration that cannot be resolved)"
    )

    def _sentence(self) -> str:
        body = _body(SKILL)
        start = body.index("The file is never read, so nothing is reported,")
        return body[start:body.index(".", body.index("resolved)", start)) + 1]

    @staticmethod
    def _named(cell) -> set:
        return {prop for prop in TestOverrideIsReadOnEveryRouteItIsSaidToBe.NEVER_READ if cell[prop]}

    @staticmethod
    def _reached(matrix) -> dict:
        return {key: cell for key, cell in matrix.items() if cell["reached"]}

    def test_no_route_raises_on_any_shape(self, override_read_matrix):
        raised = {key: cell["error"] for key, cell in override_read_matrix.items() if cell["error"]}
        assert raised == {}, f"a resolver route raised instead of answering: {raised}"

    def test_every_route_and_every_shape_is_reached(self, override_read_matrix):
        from fixtures.identity_routes import ROUTES

        reached = self._reached(override_read_matrix)
        routes = {route for _shape, route in reached}
        shapes = {shape for shape, _route in override_read_matrix}
        assert set(ROUTES) <= routes, f"a resolver route no cell reaches: {set(ROUTES) - routes}"
        unreached = shapes - {shape for shape, _route in reached}
        assert unreached == set(), f"a shape no route reaches: {unreached}"

    def test_every_unread_placeable_cell_is_on_a_named_route(self, override_read_matrix):
        unnamed = {
            key for key, cell in self._reached(override_read_matrix).items()
            if cell["placeable"] and not cell["read"] and not self._named(cell)
        }
        assert unnamed == set(), f"an unusable override is silently not read on: {unnamed}"

    def test_no_named_route_reads_the_file(self, override_read_matrix):
        read_anyway = {
            key: sorted(self._named(cell))
            for key, cell in self._reached(override_read_matrix).items()
            if cell["placeable"] and cell["read"] and self._named(cell)
        }
        assert read_anyway == {}, f"a route the SKILL calls never-read reads the file: {read_anyway}"

    def test_each_home_shape_is_measured_at_its_home(self, override_read_matrix):
        """A shared shape that documents a HOME runs every route at it, and
        answers as the skill says: where the checkout git names for the
        target (`--show-toplevel`) IS that HOME, a linked worktree and a stray
        `.git` at HOME included, the cell is a home-directory root and never
        reads the file, the user-setting route included; where it is a
        worktree outside a home main checkout, it is not one and reads the
        file; where the repository's `core.worktree` names a folder inside
        that HOME, it is not one and never reads the file. The expected verdict is derived from the shape's own documented
        HOME, not typed per shape, and the population holds a cell of each
        kind: the target at HOME, only git's checkout at HOME, and neither."""
        from fixtures import identity_routes as routes

        home_shapes = {
            name for name, build in routes.SHAPES.items() if getattr(build, "home", None) is not None
        }
        assert home_shapes, "the shared fixture documents no home shape"
        cells = {key: cell for key, cell in override_read_matrix.items() if key[0] in home_shapes}
        assert {shape for shape, _route in cells} == home_shapes
        not_at_home = {
            key: (cell.get("error"), cell.get("home"), cell.get("home_expected"))
            for key, cell in cells.items()
            if cell.get("error") or cell["home"] != cell["home_expected"]
        }
        assert not_at_home == {}, f"a home shape ran away from its documented HOME: {not_at_home}"
        wrong = {}
        for key, cell in cells.items():
            expected = (
                (True, False) if cell["toplevel"] == cell["home_expected"]
                else (False, False) if cell["work_tree_elsewhere"]
                else (False, True)
            )
            if (cell["home_root"], cell["read"]) != expected or not cell["reached"]:
                wrong[key] = {"home_root": cell["home_root"], "read": cell["read"], "reached": cell["reached"]}
        assert wrong == {}, f"a home shape's verdict differs from the skill's: {wrong}"
        kinds = {
            (cell["target"] == cell["home_expected"], cell["toplevel"] == cell["home_expected"])
            for cell in cells.values()
        }
        assert kinds == {(True, True), (False, True), (False, False)}, kinds

    def test_the_skill_names_exactly_the_measured_routes(self, override_read_matrix):
        sentence = self._sentence()
        reached = self._reached(override_read_matrix).values()
        for prop, phrase in self.NEVER_READ.items():
            measured = any(cell[prop] and cell["placeable"] for cell in reached)
            assert (phrase in sentence) == measured, prop

    def test_the_no_git_dir_route_is_named_when_measured(self, override_read_matrix):
        unplaceable = [
            key for key, cell in self._reached(override_read_matrix).items()
            if not cell["placeable"]
        ]
        assert unplaceable, "no cell measures a decline that finds no git directory"
        assert self.NO_GIT_DIR in self._sentence()

    def test_the_cli_envelope_reports_what_the_detection_set(self, override_cli_anchors):
        """The in-process value is the one `project-id show` emits, on the five
        routes the fixture runs through the CLI, for a read and a never-read
        shape. RED WHEN the CLI envelope stops copying `override_ignored`
        from the detection."""
        assert {route for _shape, route in override_cli_anchors} == {
            "git root", "git root (subdirectory)", "CLAUDE_PROJECT_DIR",
            "CLAUDE_PROJECT_DIR (subdirectory)", "cwd marker",
        }
        differ = {key: pair for key, pair in override_cli_anchors.items() if pair[0] != pair[1]}
        assert differ == {}, f"the CLI envelope and the detection disagree: {differ}"
        assert any(pair[0] is not None for pair in override_cli_anchors.values())
        assert any(pair[0] is None for pair in override_cli_anchors.values())

    def test_the_read_rule_is_stated(self):
        assert (
            "an unusable file is reported as override_ignored and resolution "
            "continues without it."
        ) in _body(SKILL)


class TestTheCutLedgerGateNamesItsScopeAndItsRead:
    """The cut-ledger gate's read rule and its reach. RED WHEN SKILL.md again
    says a hidden bucket stays hidden under the gate (a bucket held out only
    because a session was recorded at another folder is read once that
    session is past the ledger's tail), or widens the gate to every project
    on the machine (it reaches the projects recorded under one Claude config
    folder)."""

    def test_the_session_records_folder_is_named(self):
        assert (
            "Session records sit in pact-sessions under the Claude config folder "
            "(CLAUDE_CONFIG_DIR, or ~/.claude when it is unset)."
        ) in _body(SKILL)

    def test_a_bucket_held_out_by_an_unrecorded_session_is_read(self):
        assert (
            "a memory from a session found in no session record counts like one "
            "with no recorded session when its bucket's read is decided: a bucket "
            "held out only because that session was recorded at another folder is "
            "read once the session is found in no session record."
        ) in _body(SKILL)
        assert "reads hide stays hidden" not in _body(SKILL)

    def test_the_gate_reaches_the_config_folder_not_the_machine(self):
        assert (
            "This gate covers every project whose sessions are recorded under that "
            "config folder, not only the one whose ledger was cut."
        ) in _body(SKILL)
        assert "every project on this machine" not in _body(SKILL)


_KEPT_TEXT_PINS = {
    "TestNullOverridePathIsMeasured.test_the_decline_record_docstring_lists_the_always_null_causes": (
        "the docstring's null-cause sentence is the subject: the causes it lists are compared with the "
        "causes the matrix measures as always null, and `DOC_LEAD` only finds the sentence"
    ),
    "TestNullOverridePathIsMeasured.test_the_decline_record_docstring_names_the_location_route": (
        "the docstring must state the outside-git-directory route exactly when a measured cell takes it"
    ),
}


def test_each_kept_text_pin_names_a_pin_here():
    """Every function here that pins Python source or docstring text is in
    `_KEPT_TEXT_PINS` with a reason, and every function listed there still
    pins it, so the table and the module cannot drift apart. A row that
    names a data table rather than a function is checked for existence and
    a reason only."""
    import sys

    from fixtures.code_readers import kept_pin_mismatch

    assert kept_pin_mismatch(sys.modules[__name__], _KEPT_TEXT_PINS) == {"unlisted": [], "stale": []}
