"""What stdout carries about an old folder-name bucket that is read.

Location: pact-plugin/tests/test_session_admitted_bucket_on_stdout.py

- A bucket read on session evidence alone can hold rows another checkout
  with the same folder name wrote, so `list`, `search` and `sync` put its
  `legacy_scope` record on stdout beside `result`, as they do for a bucket
  the read left out. A bucket placed by its file rows adds no key.
- A rekey that moved, or on a dry run would move, memories no recorded
  session wrote says so in the result's `warnings`, and once on stderr or in
  the read's own notice.

The arms drive `cli.main` in-process inside a throwaway repository; the
rekey-plan arms run the CLI as a child process, where no earlier read in the
same process has already made the disclosure.
"""

from __future__ import annotations

import json
from helpers import CHILD_PYTHON
import os
import subprocess
from pathlib import Path

import pytest
from fixtures.hf_cache import assert_no_model_download, hf_cache_env
from fixtures.identity_git import assert_outside_repository, make_repo, seed_session_evidence
from scripts.database import db_connection, ensure_initialized

from scripts import cli, memory_api

CREATED_AT = "2026-01-01T00:00:00+00:00"


@pytest.fixture
def checkout(monkeypatch, tmp_path):
    """A checkout named like its old bucket, its store, and its config root."""
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    caches = ("_LEGACY_SCOPE_CACHE", "_EXCLUSION_WARNED", "_UNPROVEN_WARNED")
    for name in caches:
        getattr(memory_api, name).clear()
    repo = make_repo(tmp_path / "proj", remote="https://github.com/o/proj.git")
    monkeypatch.chdir(repo)
    yield repo, tmp_path / "store.db", tmp_path / "home" / ".claude"
    for name in caches:
        getattr(memory_api, name).clear()


def _rows(store: Path, rows, file_path: str | None = None) -> None:
    """Memories in the `proj` bucket as (id, session id), and optionally one
    file row at an existing absolute path, which places the bucket."""
    with db_connection(store) as conn:
        ensure_initialized(conn)
        for memory_id, session_id in rows:
            conn.execute(
                "INSERT INTO memories "
                "(id, context, project_id, session_id, created_at, updated_at) "
                "VALUES (?, 'old memory', 'proj', ?, ?, ?)",
                (memory_id, session_id, CREATED_AT, CREATED_AT),
            )
        if file_path is not None:
            conn.execute(
                "INSERT INTO files (id, path, project_id) VALUES ('f1', ?, 'proj')", (file_path,)
            )
        conn.commit()
    if file_path is not None:
        Path(file_path).parent.mkdir(parents=True, exist_ok=True)
        Path(file_path).touch()


def _run(argv, capfd):
    with pytest.raises(SystemExit) as exit_info:
        cli.main([str(arg) for arg in argv])
    streams = capfd.readouterr()
    return exit_info.value.code, json.loads(streams.out), streams.err


@pytest.fixture
def session_admitted(checkout):
    """One row a session recorded here wrote, one row no session wrote."""
    repo, store, config = checkout
    _rows(store, [("m1", "here-1"), ("m2", None)])
    seed_session_evidence(config, repo, "here-1")
    return store


@pytest.mark.parametrize("argv", [["list"], ["search", "old"]], ids=["list", "search"])
def test_a_read_of_a_session_admitted_bucket_carries_its_record(session_admitted, capfd, argv):
    code, envelope, err = _run([*argv, "--db-path", session_admitted], capfd)
    assert code == 0, err
    assert sorted(row["id"] for row in envelope["result"]) == ["m1", "m2"], envelope
    scope = envelope["legacy_scope"]
    assert (scope["candidate"], scope["included_unverified"]) == ("proj", True), scope
    assert scope["included"] and not scope["verified"] and not scope["unproven"], scope
    assert scope["sessions"]["unattributed"] == 1, scope


def test_a_sync_of_a_session_admitted_bucket_carries_its_record(session_admitted, tmp_path, capfd):
    root = tmp_path / "claude-md-root"
    root.mkdir()
    code, envelope, err = _run(
        ["sync", "--claude-md-root", root, "--db-path", session_admitted], capfd
    )
    assert code == 0, err
    scope = envelope["legacy_scope"]
    assert (scope["candidate"], scope["included_unverified"]) == ("proj", True), scope


def test_a_read_of_a_bucket_its_file_rows_place_adds_no_key(checkout, capfd):
    repo, store, _config = checkout
    _rows(store, [("m1", None)], file_path=str(repo.resolve() / "src" / "a.py"))
    code, envelope, err = _run(["list", "--db-path", store], capfd)
    assert code == 0 and [row["id"] for row in envelope["result"]] == ["m1"], (envelope, err)
    assert "legacy_scope" not in envelope, envelope


def test_an_applied_rekey_of_rows_no_session_wrote_says_so_in_its_warnings(checkout, capfd):
    repo, store, _config = checkout
    _rows(store, [("m1", None), ("m2", None)], file_path=str(repo.resolve() / "src" / "a.py"))
    code, envelope, err = _run(
        ["project-id", "rekey", "--from=proj", "--apply", "--db-path", store], capfd
    )
    assert code == 0 and envelope["result"]["memories"] == 2, (envelope, err)
    note = (
        "2 of the memories in --from=proj came from no recorded session; this "
        "rekey moved them with the bucket."
    )
    assert envelope["result"]["warnings"] == [note], envelope
    assert err.count("came from no recorded session") == 1 and f"note: {note}" in err, err


def test_a_rekey_of_rows_their_sessions_wrote_has_no_such_warning(checkout, capfd):
    repo, store, config = checkout
    _rows(store, [("m1", "here-1")], file_path=str(repo.resolve() / "src" / "a.py"))
    seed_session_evidence(config, repo, "here-1")
    code, envelope, err = _run(
        ["project-id", "rekey", "--from=proj", "--apply", "--db-path", store], capfd
    )
    assert code == 0 and envelope["result"]["memories"] == 1, (envelope, err)
    assert "warnings" not in envelope["result"], envelope
    assert "came from no recorded session" not in err, err


CLI = Path(__file__).resolve().parent.parent / "skills" / "pact-memory" / "scripts" / "cli.py"


def _child(repo: Path, home: Path, argv: list) -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "PYTHONDONTWRITEBYTECODE": "1",
        # The child runs a memory verb: its embedding marker goes to this
        # test's marker folder, not the real /tmp.
        "PACT_TEST_MARKER_DIR": os.environ["PACT_TEST_MARKER_DIR"],
        # The home is new, so its model cache is empty: read the model from
        # the cache this run uses, and never from the network.
        **hf_cache_env(),
    }
    result = subprocess.run(
        [CHILD_PYTHON, str(CLI), *[str(arg) for arg in argv]],
        cwd=str(repo), env=env, capture_output=True, text=True, timeout=120,
    )
    assert_no_model_download(home)
    return result


def _file_rows_place_it(repo, store, config):
    _rows(store, [("m1", None), ("m2", None)], file_path=str(repo.resolve() / "src" / "a.py"))
    return [], 2, ""


def _a_session_admits_it(repo, store, config):
    _rows(store, [("m1", "here-1"), ("m2", None)])
    seed_session_evidence(config, repo, "here-1")
    return ["--to=github.com/o/proj"], 1, ""


def _nothing_places_it(repo, store, config):
    _rows(store, [("m1", None), ("m2", None)])
    return ["--to=github.com/o/proj"], 2, (
        ", so a different checkout with the same folder name may have written them"
    )


@pytest.mark.parametrize(
    "bucket", [_file_rows_place_it, _a_session_admits_it, _nothing_places_it],
    ids=["file rows place it", "a session admits it", "nothing places it"],
)
@pytest.mark.parametrize("apply", [False, True], ids=["plan", "apply"])
def test_a_rekey_in_its_own_process_warns_of_rows_no_session_wrote(checkout, bucket, apply):
    """A plan says it as an applied move does: the sentence is in `warnings`
    whether or not the read behind the plan printed its own notice."""
    repo, store, config = checkout
    target, unattributed, cause = bucket(repo, store, config)
    argv = ["project-id", "rekey", "--from=proj", *target, "--db-path", store]
    result = _child(repo, config.parent, argv + (["--apply"] if apply else []))
    assert result.returncode == 0, result.stderr
    note = (
        f"{unattributed} of the memories in --from=proj came from no recorded session"
        f"{cause}; this rekey {'moved' if apply else 'would move'} them with the bucket."
    )
    assert note in json.loads(result.stdout)["result"]["warnings"], result.stdout
    assert result.stderr.count("came from no recorded session") == 1, result.stderr
