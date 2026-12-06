"""The memory CLI against a store whose folder this process may not search.

Location: pact-plugin/tests/test_memory_cli_unreachable_store_folder.py

A store that is there but sits in a folder with no search permission is a
store fault, not an absent store and not a crash: `list`, `status`,
`search` and `project-id show` exit 3 with the error envelope and the
store's remedy, with `--db-path` and against the default store alike, and so
do a write to the default store and a rekey plan. A wrong argument is still
named first.

Every arm runs `skills/pact-memory/scripts/cli.py` as a child process against
a real folder with its permission bits cleared.
"""

from __future__ import annotations

import json
from helpers import CHILD_PYTHON
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from fixtures.hf_cache import assert_no_model_download, hf_cache_env
from fixtures.identity_git import assert_outside_repository, make_repo

CLI = Path(__file__).resolve().parent.parent / "skills" / "pact-memory" / "scripts" / "cli.py"

pytestmark = [
    # The superuser searches a folder whatever its permission bits.
    pytest.mark.requires_non_root,
    # The stores are built by saving one memory through the real CLI, which
    # loads the embedding model.
    pytest.mark.requires_embedding_backend,
]

READS = {
    "list": (["list"], []),
    "status": (["status"], []),
    "search": (["search"], ["anything"]),
    "project-id show": (["project-id"], ["show"]),
}


def _cli(repo: Path, home: Path, argv: list) -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "PYTHONDONTWRITEBYTECODE": "1",
        # The home is new, so its model cache is empty: read the model from
        # the cache this run uses, and never from the network.
        **hf_cache_env(),
    }
    result = subprocess.run(
        [CHILD_PYTHON, str(CLI), *argv],
        cwd=str(repo), env=env, capture_output=True, text=True, timeout=120,
    )
    assert_no_model_download(home)
    return result


@pytest.fixture(scope="module")
def built_stores(tmp_path_factory):
    """A folder holding a home with the default store and an `elsewhere`
    folder with a caller's store, each set up and given one memory by the
    real CLI. Built once for the module (four CLI children, each loading the
    embedding model); `rig` hands every test its own copy."""
    built = tmp_path_factory.mktemp("built-stores")
    assert_outside_repository(built)
    repo = make_repo(built / "widget", remote="https://example.com/acme/widget.git")
    home = built / "home"
    home.mkdir()
    caller_store = built / "elsewhere" / "memory.db"
    caller_store.parent.mkdir()
    for flag in ([], ["--db-path", str(caller_store)]):
        assert _cli(repo, home, ["setup", *flag]).returncode == 0
        saved = _cli(repo, home, ["save", *flag, "--no-sync", '{"context": "one"}'])
        assert saved.returncode == 0, saved.stderr
    return built


@pytest.fixture
def rig(tmp_path, built_stores):
    """(repository, home, default store, caller store), each store holding one
    memory, and a way to clear a store folder's permission bits for the test.
    The repository is this test's own; the home and the caller's store folder
    are copies of the module's built ones."""
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote="https://example.com/acme/widget.git")
    home = tmp_path / "home"
    default_store = home / ".claude" / "pact-memory" / "memory.db"
    caller_store = tmp_path / "elsewhere" / "memory.db"
    shutil.copytree(built_stores / "home", home, symlinks=True)
    shutil.copytree(built_stores / "elsewhere", caller_store.parent, symlinks=True)
    assert default_store.is_file() and caller_store.is_file()
    locked = []

    def lock(store: Path) -> None:
        store.parent.chmod(0o000)
        locked.append(store.parent)

    yield repo, home, default_store, caller_store, lock
    for folder in locked:
        folder.chmod(0o700)


def _store_fault(result: subprocess.CompletedProcess, shown: str) -> dict:
    """The exit-3 envelope, naming the store as the CLI shows it."""
    assert "Traceback" not in result.stderr, result.stderr
    assert result.stdout == "", result.stdout
    envelope = json.loads(result.stderr.strip().splitlines()[-1])
    assert (result.returncode, envelope["ok"]) == (3, False), (result.returncode, envelope)
    message = envelope["message"]
    assert f"the store at {shown!r} cannot be reached" in message, message
    assert "traverse its parent directory" in message, message
    return envelope


@pytest.mark.parametrize("read", sorted(READS))
def test_a_read_with_a_store_path_in_an_unsearchable_folder_is_a_store_fault(rig, read):
    repo, home, _default, caller_store, lock = rig
    head, tail = READS[read]
    argv = [*head, "--db-path", str(caller_store), *tail]
    assert _cli(repo, home, argv).returncode == 0  # control: the same call reads the store
    lock(caller_store)
    _store_fault(_cli(repo, home, argv), str(caller_store))


@pytest.mark.parametrize("read", sorted(READS))
def test_a_read_of_the_default_store_in_an_unsearchable_folder_is_a_store_fault(rig, read):
    repo, home, default_store, _caller, lock = rig
    head, tail = READS[read]
    assert _cli(repo, home, [*head, *tail]).returncode == 0  # control
    lock(default_store)
    # The home directory is shown as `~` on this surface.
    _store_fault(_cli(repo, home, [*head, *tail]), "~/.claude/pact-memory/memory.db")


WRITES = {
    "save": ["save", "--no-sync", '{"context": "two"}'],
    "update": ["update", "0123456789abcdef0123456789abcdef", '{"goal": "g"}'],
    "delete": ["delete", "0123456789abcdef0123456789abcdef"],
}


@pytest.mark.parametrize("write", sorted(WRITES))
def test_a_write_to_the_default_store_in_an_unsearchable_folder_is_a_store_fault(rig, write):
    repo, home, default_store, _caller, lock = rig
    lock(default_store)
    _store_fault(_cli(repo, home, WRITES[write]), "~/.claude/pact-memory/memory.db")


@pytest.mark.parametrize("flag", [False, True], ids=["default store", "store path"])
def test_setup_against_an_unsearchable_folder_is_a_store_fault(rig, flag):
    repo, home, default_store, caller_store, lock = rig
    store = caller_store if flag else default_store
    lock(store)
    result = _cli(repo, home, ["setup", *(["--db-path", str(store)] if flag else [])])
    shown = str(store) if flag else "~/.claude/pact-memory/memory.db"
    assert _store_fault(result, shown)["error"] == "SETUP_FAILED", result.stderr


def test_a_wrong_argument_is_named_before_the_unsearchable_folder(rig):
    repo, home, _default, caller_store, lock = rig
    lock(caller_store)
    result = _cli(repo, home, ["save", "--db-path", str(caller_store), "--no-sync", "{not json"])
    envelope = json.loads(result.stderr.strip().splitlines()[-1])
    assert (result.returncode, envelope["error"]) == (2, "INVALID_JSON"), (result.returncode, envelope)


def test_a_rekey_plan_against_an_unsearchable_folder_is_a_store_fault(rig):
    repo, home, _default, caller_store, lock = rig
    lock(caller_store)
    result = _cli(repo, home, [
        "project-id", "--db-path", str(caller_store), "rekey",
        "--from=widget", "--to=example.com/acme/widget",
    ])
    _store_fault(result, str(caller_store))
