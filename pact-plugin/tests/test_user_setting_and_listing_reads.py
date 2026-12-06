"""
Location: pact-plugin/tests/test_user_setting_and_listing_reads.py
Summary: The user-scope `config.json` is read like the other identity inputs
(a regular file only, never through a FIFO or a symlink, size-capped), and the
directory-listing and prune-ledger memos notice a change that leaves the mtime
unchanged. The listing keys on mtime, ctime, size and inode, so an entry added
while the mtime is held still is seen through the key: through the ctime, and
on a filesystem where a folder's size follows its entries through the size
too, so this arm does not single out the ctime. On a filesystem whose ctime
is as coarse as its mtime and whose folder size stays put, an entry added
within that one tick is a known limit.
Used by: pytest; exercises project_identity.read_user_setting,
memory_api._listing and memory_api._pruned_session_index on real files.
"""

from __future__ import annotations

import json
import os
import signal
import time

import pytest

from scripts import memory_api
from scripts import project_identity as pi

ID = "github.com/me/proj"


@pytest.fixture
def alarm():
    """Fail rather than hang when a read blocks. `pytest.fail` raises an
    exception no `except OSError` in the reader can swallow."""
    def expire(signum, frame):
        pytest.fail("the read blocked on the FIFO")

    previous = signal.signal(signal.SIGALRM, expire)
    signal.alarm(5)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


def test_a_regular_config_is_read(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"project_id": ID}), encoding="utf-8")
    assert pi.read_user_setting(config) == ID


def test_a_fifo_config_is_refused_without_blocking(tmp_path, alarm):
    config = tmp_path / "config.json"
    os.mkfifo(config)
    assert pi.read_user_setting(config) is None


def test_a_symlinked_config_is_refused(tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"project_id": ID}), encoding="utf-8")
    (tmp_path / "config.json").symlink_to(target)
    assert pi.read_user_setting(tmp_path / "config.json") is None


def test_an_oversized_config_is_refused(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"project_id": ID, "pad": "x" * (2 << 20)}), encoding="utf-8")
    assert pi.read_user_setting(config) is None


@pytest.mark.parametrize("value, expected", [
    ("github.com/Acme/Widget", "github.com/acme/widget"),
    ("GitHub.com/Acme/Widget.git", "github.com/acme/widget"),
    ("GitLab.com/Acme/Widget", "gitlab.com/Acme/Widget"),
    ("myfolder", "myfolder"),
    ("my;folder", "my;folder"),
])
def test_a_setting_is_folded_as_a_pin_is(tmp_path, value, expected):
    """A value holding a '/' is an id and takes a pin's fold; a folder name
    is used as written. RED WHEN the setting is taken verbatim."""
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"project_id": value}), encoding="utf-8")
    assert pi.read_user_setting(config) == expected


@pytest.mark.parametrize("value, reason", [
    ("github.com/Acme/Widget;tok", "path_parameter"),
    ("h.example;tok/o/r", "path_parameter"),
    ("github.com/Acme", "not_canonical"),
    ("h.example/a b", "not_canonical"),
    ("#x/y", "not_canonical"),
])
def test_a_setting_a_pin_would_ignore_is_ignored_with_its_reason(tmp_path, value, reason):
    """RED WHEN a value a pin would ignore becomes the id."""
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"project_id": value}), encoding="utf-8")
    ignored: list = []
    assert pi.read_user_setting(config, ignored) is None
    assert ignored == [{"path": str(config), "reason": reason}]


def test_an_ignored_setting_is_disclosed_and_resolution_continues(tmp_path, monkeypatch):
    """The ignored setting is reported as override_ignored with its path,
    and the id falls to the folder, as if no setting were present."""
    from fixtures.identity_git import assert_outside_repository

    assert_outside_repository(tmp_path)
    memory_dir = tmp_path / "memdir"
    memory_dir.mkdir()
    config = memory_dir / "config.json"
    config.write_text(json.dumps({"project_id": "github.com/Acme/Widget;tok"}), encoding="utf-8")
    folder = tmp_path / "plain"
    folder.mkdir()
    monkeypatch.setattr(memory_api, "get_user_memory_dir", lambda: memory_dir)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(folder)
    detected = memory_api.PACTMemory._detect_project_identity_with_legacy()
    assert detected.source != "user setting" and "/" not in detected.project_id
    assert detected.override_ignored == {"path": str(config), "reason": "path_parameter"}
    config.write_text(json.dumps({"project_id": "github.com/Acme/Widget"}), encoding="utf-8")
    detected = memory_api.PACTMemory._detect_project_identity_with_legacy()
    assert (detected.project_id, detected.source, detected.override_ignored) == (
        "github.com/acme/widget", "user setting", None,
    )


def test_a_supplied_project_id_takes_the_payload_fold(tmp_path):
    """RED WHEN PACTMemory keeps a supplied github.com id or ';' verbatim."""
    db = tmp_path / "m.db"
    assert memory_api.PACTMemory(project_id="GitHub.com/Acme/Widget", db_path=db)._project_id == "github.com/acme/widget"
    with pytest.raises(ValueError):
        memory_api.PACTMemory(project_id="h.example/o/r;tok", db_path=db)
    with pytest.raises(ValueError, match="names no GitHub repository"):
        memory_api.PACTMemory(project_id="github.com/Acme", db_path=db)
    assert memory_api.PACTMemory(project_id="my;folder", db_path=db)._project_id == "my;folder"


NESTED = '{"project_id": ' + "[" * 100_000 + "]" * 100_000 + "}"


def test_a_deeply_nested_config_is_skipped(tmp_path):
    """A config whose JSON nests past Python's recursion limit is skipped,
    as the setting promises (never raises). RED WHEN json.loads's
    RecursionError escapes and every resolution reaching the setting fails."""
    config = tmp_path / "config.json"
    config.write_text(NESTED, encoding="utf-8")
    assert pi.read_user_setting(config) is None


def test_a_deeply_nested_session_record_reads_as_empty(tmp_path, monkeypatch):
    """The session record reader (worktree identity, session context) answers
    {} for a record nested past the recursion limit. RED WHEN the
    RecursionError escapes."""
    from shared import project_scope

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    record = tmp_path / "pact-sessions" / "proj" / "sess" / "pact-session-context.json"
    record.parent.mkdir(parents=True)
    record.write_text(NESTED, encoding="utf-8")
    assert project_scope._session_record_on_disk("sess", "pact-session-context.json") == {}


def test_the_ledger_index_sees_a_same_size_file_renamed_over_it(tmp_path, monkeypatch):
    """A compaction renames a new file over the ledger; one of the same size
    whose mtime lands in the old tick must not be served the old index."""
    monkeypatch.setattr(memory_api, "_PRUNED_SESSION_INDEX", {})
    ledger = tmp_path / "ledger"
    ledger.write_text('{"session_id": "a1"}\n', encoding="utf-8")
    before = os.stat(ledger)
    assert set(memory_api._pruned_session_index(ledger)) == {"a1"}
    replacement = tmp_path / "ledger.new"
    replacement.write_text('{"session_id": "b2"}\n', encoding="utf-8")
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(replacement, ledger)
    after = os.stat(ledger)
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns), "precondition"
    assert set(memory_api._pruned_session_index(ledger)) == {"b2"}


def test_the_listing_sees_an_entry_added_within_one_mtime_tick(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_api, "_DIR_LISTINGS", {})
    folder = tmp_path / "sessions"
    folder.mkdir()
    (folder / "a").mkdir()
    before = os.stat(folder)
    assert memory_api._listing(folder) == {"a"}
    (folder / "b").mkdir()
    # The add lands in the same mtime tick. Restoring the mtime moves the
    # ctime, one member of the key the listing then sees it through (the
    # size is another where it follows the entries). A ctime as coarse as the
    # mtime (the module docstring's limit) can leave it in the old tick, so
    # the restore repeats until the ctime has moved, as a later write would.
    deadline = time.monotonic() + 5
    while True:
        os.utime(folder, ns=(before.st_atime_ns, before.st_mtime_ns))
        if os.stat(folder).st_ctime_ns != before.st_ctime_ns or time.monotonic() > deadline:
            break
        time.sleep(0.01)
    after = os.stat(folder)
    assert after.st_mtime_ns == before.st_mtime_ns, "precondition"
    assert after.st_ctime_ns != before.st_ctime_ns, "precondition: the ctime never left its tick"
    assert memory_api._listing(folder) == {"a", "b"}
