"""What the memory CLI says, and with which exit code, when it refuses.

Location: pact-plugin/tests/test_memory_cli_refusal_reporting.py

Covers the reporting contract of `skills/pact-memory/scripts/cli.py`:

- exit 2 is bad input only (malformed JSON included), and a write refused on
  the store's evidence exits 1;
- a wrong argument is named whether or not the `--db-path` store is present;
- a store fault names its cause: `setup` on a file that is not a store, a
  `--db-path` that names a directory, a lock met while a store is checked;
- an empty `--from` bucket and search vectors left behind by a rekey are
  stated in the envelope as well as on stderr;
- a read that covered nothing because no project id resolved says so on
  stdout, and so does a read a pin kept the origin-named bucket out of.

The arms drive `cli.main` in-process inside a throwaway repository.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fixtures.identity_git import (
    add_remote,
    assert_outside_repository,
    make_repo,
    write_common_dir_override,
)

from scripts import cli, memory_api
from scripts import database as store_database
from scripts.database import db_connection, ensure_initialized, sqlite3

NAME = "widget"
ORIGIN = "https://github.com/Acme/Widget.git"
CANONICAL = "github.com/acme/widget"


def _seed(store: Path, bucket: str, memory_id: str = "m1") -> None:
    with db_connection(store) as conn:
        ensure_initialized(conn)
        conn.execute(
            "INSERT INTO memories "
            "(id, context, project_id, session_id, created_at, updated_at) "
            "VALUES (?, 'ctx', ?, 's', '2026-01-01T00:00:00+00:00', "
            "'2026-01-01T00:00:00+00:00')",
            (memory_id, bucket),
        )
        conn.commit()


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A repository whose origin gives it a canonical id, and a store path."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / NAME, remote=ORIGIN)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    for cache in (memory_api._LEGACY_SCOPE_CACHE, memory_api._UNPROVEN_WARNED):
        cache.clear()
    yield repo, tmp_path / "store.db"
    for cache in (memory_api._LEGACY_SCOPE_CACHE, memory_api._UNPROVEN_WARNED):
        cache.clear()


def _run(argv, capfd):
    """(exit code, stdout text, stderr text) of one in-process CLI call."""
    with pytest.raises(SystemExit) as exit_info:
        cli.main([str(arg) for arg in argv])
    streams = capfd.readouterr()
    return exit_info.value.code, streams.out, streams.err


def _refusal(argv, capfd):
    """(exit code, error envelope): the envelope is stderr's last line."""
    code, _out, err = _run(argv, capfd)
    return code, json.loads(err.strip().splitlines()[-1])


# ---------------------------------------------------------------------------
# Exit codes: 2 is bad input, 1 is a refusal that depends on the store
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv", [["save", "{not json"], ["update", "a" * 32, "{not json"]], ids=["save", "update"]
)
def test_malformed_json_is_bad_input(checkout, capfd, argv):
    _repo, store = checkout
    _seed(store, CANONICAL)
    code, envelope = _refusal([*argv, "--db-path", store], capfd)
    assert envelope["error"] == "INVALID_JSON", envelope
    assert code == 2, envelope


def test_a_save_into_a_folder_name_bucket_is_a_refusal_not_bad_input(checkout, capfd):
    _repo, store = checkout
    _seed(store, CANONICAL)
    payload = json.dumps({"context": "c", "project_id": "folder"})
    code, envelope = _refusal(["save", payload, "--db-path", store], capfd)
    assert envelope["error"] == "LEGACY_BUCKET_WRITE_REFUSED", envelope
    assert code == 1, envelope


def test_an_update_into_a_folder_name_bucket_is_a_refusal_not_bad_input(checkout, capfd):
    _repo, store = checkout
    row_id = "a" * 32
    _seed(store, CANONICAL, memory_id=row_id)
    payload = json.dumps({"project_id": "folder"})
    code, envelope = _refusal(["update", row_id, payload, "--db-path", store], capfd)
    assert envelope["error"] == "LEGACY_BUCKET_WRITE_REFUSED", envelope
    assert code == 1, envelope


# ---------------------------------------------------------------------------
# A wrong argument is named whether or not the store is there
# ---------------------------------------------------------------------------

_WRONG_ARGUMENTS = {
    "save, empty payload": (["save", ""], "MISSING_INPUT"),
    "save, not an object": (["save", "[1]"], "INVALID_INPUT"),
    "save, not JSON": (["save", "{not json"], "INVALID_JSON"),
    "update, not JSON": (["update", "a" * 32, "{not json"], "INVALID_JSON"),
    "project-id, no action": (["project-id"], "MISSING_INPUT"),
    "rekey, no --from": (["project-id", "rekey"], "INVALID_INPUT"),
    "rekey, empty --to": (["project-id", "rekey", "--from=old", "--to="], "INVALID_INPUT"),
    "rekey, --dry-run with --apply": (
        ["project-id", "rekey", "--from=old", "--dry-run", "--apply"], "INVALID_INPUT",
    ),
    "rekey, --candidates with --apply": (
        ["project-id", "rekey", "--candidates", "--apply"], "INVALID_INPUT",
    ),
}


@pytest.mark.parametrize("present", [True, False], ids=["store present", "store absent"])
@pytest.mark.parametrize("case", sorted(_WRONG_ARGUMENTS))
def test_a_wrong_argument_is_named_with_or_without_the_store(checkout, capfd, case, present):
    _repo, store = checkout
    if present:
        _seed(store, CANONICAL)
    argv, error = _WRONG_ARGUMENTS[case]
    code, envelope = _refusal([*argv, "--db-path", store], capfd)
    assert (envelope["error"], code) == (error, 2), envelope
    assert store.exists() is present


@pytest.mark.parametrize(
    "argv",
    [
        ["save", '{"context": "x"}'],
        ["update", "a" * 32, '{"context": "x"}'],
        ["project-id", "show"],
        ["project-id", "rekey", "--from=old", "--to=" + CANONICAL],
        ["project-id", "rekey", "--candidates"],
    ],
    ids=["save", "update", "show", "rekey", "candidates"],
)
def test_usable_arguments_still_meet_the_absent_store_refusal(checkout, capfd, argv):
    """The control for the arm above: the argument checks pass and return, so
    the absent path is still refused and nothing is created."""
    _repo, store = checkout
    code, envelope = _refusal([*argv, "--db-path", store], capfd)
    assert (envelope["error"], code) == ("DB_PATH_NOT_FOUND", 1), envelope
    assert not store.exists()


# ---------------------------------------------------------------------------
# A store fault names its cause
# ---------------------------------------------------------------------------


def test_setup_on_a_file_that_is_not_a_store_names_the_cause(checkout, capfd):
    _repo, store = checkout
    store.write_bytes(b"this is not a sqlite database, only text\n" * 40)
    code, envelope = _refusal(["setup", "--db-path", store], capfd)
    assert (envelope["error"], code) == ("SETUP_FAILED", 3), envelope
    assert str(store) in envelope["message"], envelope
    assert "PACT memory store" in envelope["message"], envelope


def test_setup_on_a_store_it_cannot_write_names_the_cause(checkout, capfd):
    """The file opens and reads as an empty database, so only the write that
    setup makes meets the fault."""
    if os.geteuid() == 0:
        pytest.skip("root writes a read-only file, so the fault cannot be produced")
    _repo, store = checkout
    store.write_bytes(b"")
    store.chmod(0o444)
    try:
        code, envelope = _refusal(["setup", "--db-path", store], capfd)
    finally:
        store.chmod(0o644)
    assert (envelope["error"], code) == ("SETUP_FAILED", 3), envelope
    assert "readonly" in envelope["message"], envelope
    assert store.read_bytes() == b""


def test_setup_names_any_store_error_its_initialization_meets(checkout, capfd, monkeypatch):
    _repo, store = checkout

    def damaged(_path=None):
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(store_database, "initialize_database", damaged)
    code, envelope = _refusal(["setup", "--db-path", store], capfd)
    assert (envelope["error"], code) == ("SETUP_FAILED", 3), envelope
    assert "database disk image is malformed" in envelope["message"], envelope


@pytest.mark.parametrize("argv", [["list"], ["status"], ["setup"]], ids=["list", "status", "setup"])
def test_a_store_path_that_is_a_directory_is_named_as_one(checkout, capfd, argv):
    _repo, store = checkout
    store.mkdir()
    code, envelope = _refusal([*argv, "--db-path", store], capfd)
    assert code == 3, envelope
    assert "is a directory, not a store file" in envelope["message"], envelope
    assert str(store) in envelope["message"], envelope
    assert list(store.iterdir()) == []


@pytest.mark.parametrize(
    "fault, verdict",
    [
        (sqlite3.OperationalError("database is locked"), None),
        (sqlite3.OperationalError("unable to open database file"), None),
        (sqlite3.DatabaseError("database disk image is malformed"), False),
    ],
    ids=["locked", "cannot open", "malformed"],
)
def test_only_a_page_fault_fails_the_integrity_check(checkout, monkeypatch, fault, verdict):
    """A store that is locked or cannot be opened was not read at all, so the
    check decides nothing; "its disk may be failing" is for a page fault."""
    _repo, store = checkout
    _seed(store, CANONICAL)

    def refuse(_path):
        raise fault

    monkeypatch.setattr(cli, "_read_only_connection", refuse)
    assert cli._store_reads_whole(store) is verdict


def test_an_unexpected_fault_in_the_integrity_check_is_not_read_as_a_bad_disk(
    checkout, monkeypatch
):
    _repo, store = checkout
    _seed(store, CANONICAL)

    def refuse(_path):
        raise RuntimeError("not a store error")

    monkeypatch.setattr(cli, "_read_only_connection", refuse)
    with pytest.raises(RuntimeError):
        cli._store_reads_whole(store)


def test_an_unexpected_error_is_echoed_inert(checkout, capfd, monkeypatch):
    _repo, store = checkout
    _seed(store, CANONICAL)

    def explode(_args, db_path=None):
        raise RuntimeError("boom \x1b[31m red \u202e flipped")

    monkeypatch.setitem(cli._COMMANDS, "list", explode)
    code, envelope = _refusal(["list", "--db-path", store], capfd)
    assert (envelope["error"], code) == ("SYSTEM_ERROR", 3), envelope
    assert "boom" in envelope["message"], envelope
    assert "\x1b" not in envelope["message"] and "\u202e" not in envelope["message"], envelope


# ---------------------------------------------------------------------------
# Rekey: an empty --from bucket, and vectors left behind, are stated
# ---------------------------------------------------------------------------


def test_a_mistyped_from_is_told_the_bucket_is_empty(checkout, capfd):
    _repo, store = checkout
    _seed(store, CANONICAL)
    code, envelope = _refusal(
        ["project-id", "rekey", "--from=wigdet-typo", "--db-path", store], capfd
    )
    assert (envelope["error"], code) == ("REKEY_REFUSED", 1), envelope
    assert "no rows are filed under --from='wigdet-typo'" in envelope["message"], envelope
    assert "pass --to explicitly" not in envelope["message"], envelope


def test_a_populated_foreign_bucket_still_needs_an_explicit_target(checkout, capfd):
    """The control: a bucket that holds rows keeps the candidate refusal."""
    _repo, store = checkout
    _seed(store, "someone-elses")
    code, envelope = _refusal(
        ["project-id", "rekey", "--from=someone-elses", "--db-path", store], capfd
    )
    assert (envelope["error"], code) == ("REKEY_REFUSED", 1), envelope
    assert "pass --to explicitly" in envelope["message"], envelope
    assert "no rows are filed" not in envelope["message"], envelope


@pytest.mark.parametrize("apply", [[], ["--apply"]], ids=["dry run", "apply"])
def test_an_empty_from_bucket_is_named_in_the_envelope(checkout, capfd, apply):
    _repo, store = checkout
    _seed(store, CANONICAL)
    code, out, err = _run(
        ["project-id", "rekey", "--from=wigdet-typo", "--to=" + CANONICAL, *apply,
         "--db-path", store],
        capfd,
    )
    result = json.loads(out)["result"]
    assert code == 0 and result["from_bucket_empty"] is True, (out, err)
    sentence = "no rows are filed under --from='wigdet-typo'; nothing to move"
    assert any(sentence in warning for warning in result["warnings"]), result
    assert sentence in err


def _counters(**changed):
    return {
        **{key: 0 for key in cli._REKEY_ZERO_COUNTERS},
        "from": "old", "to": CANONICAL, "dry_run": False, "from_bucket_empty": False,
        **changed,
    }


@pytest.mark.parametrize(
    "pending, unread, phrase",
    [
        (1, True, "Up to 1 moved memory kept its search vector"),
        (3, True, "Up to 3 moved memories kept their search vector"),
        (1, False, "1 moved memory kept its search vector under the old project id because its move failed"),
        (3, False, "3 moved memories kept their search vector under the old project id because their move failed"),
    ],
    ids=["unread-1", "unread-3", "exact-1", "exact-3"],
)
def test_an_applied_rekey_that_left_vectors_behind_says_so(
    checkout, capfd, monkeypatch, pending, unread, phrase
):
    """An unread vector table gives an upper bound ("Up to"); a count the
    move itself produced is stated exactly and never as "Up to"."""
    _repo, store = checkout
    _seed(store, "old")
    monkeypatch.setattr(
        store_database, "rekey_project",
        lambda *args, **kwargs: _counters(
            memories=pending, vectors_pending=pending, vectors_unread=unread
        ),
    )
    code, out, err = _run(
        ["project-id", "rekey", "--from=old", "--to=" + CANONICAL, "--apply",
         "--from-another-repository", "--db-path", store],
        capfd,
    )
    result = json.loads(out)["result"]
    assert code == 0, (out, err)
    (warning,) = result["warnings"]
    assert phrase in warning and phrase in err, (warning, err)
    assert "Semantic search will not find" in warning, warning
    assert warning.startswith("Up to") is unread, warning
    assert ("could not be opened" in warning) is unread, warning


def test_a_plan_against_an_absent_store_carries_every_vector_key(checkout, capfd, monkeypatch):
    """Reached in-process past the boundary refusal, as a library caller of
    the handler reaches it."""
    _repo, store = checkout
    args = cli.build_parser().parse_args(
        ["project-id", "rekey", "--from=old", "--to=" + CANONICAL, "--db-path", str(store)]
    )
    with pytest.raises(SystemExit) as exit_info:
        cli.cmd_project_id(args, db_path=store)
    streams = capfd.readouterr()
    result = json.loads(streams.out)["result"]
    assert exit_info.value.code == 0 and result["store_absent"] is True, result
    assert result["vectors_unread"] is False and result["vectors_pending"] == 0, result
    sentence = "no rows are filed under --from='old'; nothing to move"
    assert any(sentence in warning for warning in result["warnings"]), result
    assert "warning: " + sentence in streams.err, streams.err


def test_a_rekey_that_moved_its_vectors_carries_no_warning(checkout, capfd, monkeypatch):
    _repo, store = checkout
    _seed(store, "old")
    monkeypatch.setattr(
        store_database, "rekey_project",
        lambda *args, **kwargs: _counters(memories=2, vectors_moved=2),
    )
    code, out, err = _run(
        ["project-id", "rekey", "--from=old", "--to=" + CANONICAL, "--apply",
         "--from-another-repository", "--db-path", store],
        capfd,
    )
    assert code == 0, (out, err)
    assert "warnings" not in json.loads(out)["result"]
    assert "search vector" not in err


# ---------------------------------------------------------------------------
# A read with no project id says so on stdout
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("argv", [["list"], ["search", "ctx"]], ids=["list", "search"])
def test_a_read_with_a_declined_identity_reports_the_decline_on_stdout(
    tmp_path, monkeypatch, capfd, argv
):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    repo = make_repo(tmp_path / NAME)
    add_remote(repo, "https://example.com/")
    monkeypatch.chdir(repo)
    store = tmp_path / "store.db"
    _seed(store, NAME)
    code, out, err = _run([*argv, "--db-path", store], capfd)
    envelope = json.loads(out)
    assert code == 0 and envelope["result"] == [], (out, err)
    declined = envelope["identity_declined"]
    assert declined["decline_reason"]["reason"] == "origin_unrepresentable", declined
    assert (declined["folder_bucket"], declined["memory_count"]) == (NAME, 1), declined


@pytest.mark.parametrize("argv", [["list"], ["search", "ctx"]], ids=["list", "search"])
def test_a_read_a_pin_hides_the_origin_bucket_from_names_it_on_stdout(checkout, capfd, argv):
    """Rows under the id the origin names, which a pin leaves out and no
    session places here, are named with their count and no rekey command."""
    repo, store = checkout
    _seed(store, CANONICAL, "m1")
    _seed(store, CANONICAL, "m2")
    write_common_dir_override(repo, "example.com/zeta/pin")
    code, out, err = _run([*argv, "--db-path", store], capfd)
    envelope = json.loads(out)
    assert code == 0 and envelope["result"] == [], (out, err)
    assert envelope["pin_hidden_origin"] == {"id": CANONICAL, "memory_count": 2}, envelope
    assert "earlier_ids" not in envelope and "identity_declined" not in envelope, envelope


def test_a_sync_a_pin_hides_the_origin_bucket_from_names_it_on_stdout(checkout, tmp_path, capfd):
    """A sync that projects nothing because a pin left the origin-named bucket
    out says so beside its result, as `list` and `search` do."""
    repo, store = checkout
    _seed(store, CANONICAL, "m1")
    _seed(store, CANONICAL, "m2")
    write_common_dir_override(repo, "example.com/zeta/pin")
    root = tmp_path / "claude-md-root"
    root.mkdir()
    code, out, err = _run(["sync", "--claude-md-root", root, "--db-path", store], capfd)
    envelope = json.loads(out)
    assert code == 0 and envelope["result"]["projected"] == 0, (out, err)
    assert envelope["pin_hidden_origin"] == {"id": CANONICAL, "memory_count": 2}, envelope


def test_a_read_with_a_resolved_identity_reports_no_decline(checkout, capfd):
    _repo, store = checkout
    _seed(store, CANONICAL)
    code, out, err = _run(["list", "--db-path", store], capfd)
    envelope = json.loads(out)
    assert code == 0 and len(envelope["result"]) == 1, (out, err)
    assert "identity_declined" not in envelope and "pin_hidden_origin" not in envelope


# ---------------------------------------------------------------------------
# A set but unusable PACT_TEST_MEMORY_DIR is refused before anything opens
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value", ["relative/dir", ".", "~pact-no-such-user-for-this-test/x"],
    ids=["relative", "dot", "unknown-user"],
)
@pytest.mark.parametrize(
    "argv",
    [["list"], ["setup"], ["save", '{"context": "x"}'], ["project-file"], ["list", "--db-path", "STORE"]],
    ids=["list", "setup", "save", "project-file", "list with a store path"],
)
def test_an_unusable_memory_directory_variable_is_refused(
    checkout, capfd, monkeypatch, tmp_path, value, argv
):
    _repo, store = checkout
    _seed(store, CANONICAL)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PACT_TEST_MEMORY_DIR", value)
    code, envelope = _refusal([str(store) if arg == "STORE" else arg for arg in argv], capfd)
    assert (envelope["error"], code) == ("MEMORY_DIR_INVALID", 2), envelope
    assert "PACT_TEST_MEMORY_DIR=" in envelope["message"], envelope
    assert repr(value) in envelope["message"], envelope
    assert not home.exists(), sorted(home.rglob("*"))
    assert not (Path.cwd() / "relative").exists()


def test_an_empty_memory_directory_variable_is_unset(checkout, capfd, monkeypatch):
    _repo, store = checkout
    _seed(store, CANONICAL)
    monkeypatch.setenv("PACT_TEST_MEMORY_DIR", "")
    code, out, err = _run(["list", "--db-path", store], capfd)
    assert code == 0 and len(json.loads(out)["result"]) == 1, (out, err)


def test_the_module_docstring_does_not_claim_to_hold_no_logic():
    assert "zero" not in cli.__doc__ and "Thin" not in cli.__doc__
