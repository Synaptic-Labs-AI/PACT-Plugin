"""
Location: pact-plugin/tests/test_earlier_id_ledger_gate.py
Summary: The cut-ledger move gate covers every kind of canonical bucket a read
names for a move into this checkout's id: an earlier id placed by file rows,
the bucket this checkout's own origin names under a pin, placed by file
rows, and a bucket that differs from this checkout's folder name only by case. While a prune ledger is cut, such a bucket holding memories from
sessions found in no session record is named with no rekey command, and a
flagless `project-id rekey` of it is refused; with no ledger cut it keeps
its command (control).
Used by: pytest; drives PACTMemory._read_project_scopes and the CLI's
`project-id rekey` on a real repository and store.
"""

from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime, timedelta, timezone

import pytest
import session_end
from fixtures.identity_git import (
    assert_outside_repository,
    make_repo,
    run_git,
    seed_session_evidence,
    write_common_dir_override,
)

from scripts import memory_api
from scripts.cli import main
from scripts.database import db_connection, ensure_initialized
from scripts.memory_api import PACTMemory
from shared.pact_context import PRUNE_LEDGER_NAME

OLD = "github.com/acme/widget"
NEW = "github.com/acme/renamed"
PINNED = "example.org/team/pinned"
LOST = 5
GATE_SCOPE = "every project with sessions recorded in this Claude config folder"


def _later() -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()


def _fresh(monkeypatch, repo):
    monkeypatch.chdir(repo)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    for name in ("_LEGACY_SCOPE_CACHE", "_EARLIER_CANONICAL", "_EARLIER_CANONICAL_WARNED"):
        getattr(memory_api, name).clear()


def _store(tmp_path, repo, bucket):
    """One memory linked to a file in the checkout, saved after the clone,
    and LOST memories written by a session no record holds."""
    store = tmp_path / "store.db"
    with db_connection(store) as conn:
        ensure_initialized(conn)
        stamp = _later()
        conn.execute(
            "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
            "VALUES ('placed', 'c', ?, NULL, ?, ?)", (bucket, stamp, stamp),
        )
        conn.execute(
            "INSERT INTO files (id, path, project_id) VALUES ('f1', ?, ?)",
            (str(repo / "src" / "a.py"), bucket),
        )
        conn.execute("INSERT INTO memory_files (memory_id, file_id) VALUES ('placed', 'f1')")
        for index in range(LOST):
            conn.execute(
                "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
                "VALUES (?, 'c', ?, 's-gone', ?, ?)", (f"lost{index}", bucket, stamp, stamp),
            )
        conn.commit()
    return store


def _ledger(tmp_path, cut: bool) -> None:
    """An unrelated folder's prune ledger, padded past the part read when cut."""
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    context = seed_session_evidence(tmp_path / "home" / ".claude", unrelated, "s-unrelated")
    session_end._record_pruned_session(context.parent.parent, context.parent)
    shutil.rmtree(context.parent)
    if cut:
        filler = '{"session_id": "filler", "project_dir": "/nowhere", "started_at": "x"}\n'
        with (context.parent.parent / PRUNE_LEDGER_NAME).open("a", encoding="utf-8") as handle:
            handle.write(filler * (memory_api._PRUNE_LEDGER_TAIL_BYTES // len(filler) + 10))


def _checkout(tmp_path, pinned: bool):
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "widget", remote=f"https://{OLD}.git")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("x\n", encoding="utf-8")
    if pinned:
        write_common_dir_override(repo, PINNED)
    return repo


def _rekey(monkeypatch, capfd, repo, store, target, *extra):
    _fresh(monkeypatch, repo)
    source = [arg for arg in extra if arg.startswith("--from=")] or [f"--from={OLD}"]
    rest = [arg for arg in extra if not arg.startswith("--from=")]
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", *source, f"--to={target}", *rest, "--db-path", str(store)])
    captured = capfd.readouterr()
    raw = (captured.out or captured.err).strip()
    return exit_info.value.code, json.loads(raw[raw.rfind("\n{") + 1:])


@pytest.mark.parametrize("cut", [False, True], ids=["no cut ledger", "cut ledger"])
@pytest.mark.parametrize("pinned", [False, True], ids=["earlier id by file rows", "pinned origin by file rows"])
def test_a_file_row_placed_bucket_is_move_gated_while_a_ledger_is_cut(
    tmp_path, monkeypatch, caplog, capfd, pinned, cut
):
    """RED WHEN a bucket placed by a file row keeps its rekey command while a
    ledger is cut and most of its memories came from a session found in no
    record, so a flagless rekey moves them all."""
    repo = _checkout(tmp_path, pinned)
    store = _store(tmp_path, repo, OLD)
    _ledger(tmp_path, cut)
    if not pinned:
        run_git("remote", "set-url", "origin", f"https://{NEW}.git", cwd=repo)
    target = PINNED if pinned else NEW
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        assert memory._read_project_scopes() == (target,)
    assert OLD in memory._earlier_canonical, memory._earlier_canonical  # control: named
    assert (memory._earlier_canonical[OLD] is None) is cut, memory._earlier_canonical
    (note,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith(f"project bucket {OLD!r}")]
    assert ("while a prune ledger is longer than the part read" in note) is cut, note
    assert (GATE_SCOPE in note) is cut and "machine" not in note, note
    code, envelope = _rekey(monkeypatch, capfd, repo, store, target)
    if cut:
        assert code == 1 and envelope["error"] == "REKEY_REFUSED", envelope
        assert "while a prune ledger is longer than the part read" in envelope["message"], envelope
        assert GATE_SCOPE in envelope["message"] and "machine" not in envelope["message"], envelope
        assert "submodule" not in envelope["message"], envelope
        assert ("own origin names" in envelope["message"]) is pinned, envelope
        code, envelope = _rekey(monkeypatch, capfd, repo, store, target, "--from-another-repository")
    assert code == 0 and envelope["result"]["memories"] == 1 + LOST, envelope


@pytest.mark.parametrize("cut", [False, True], ids=["no cut ledger", "cut ledger"])
def test_a_case_variant_is_move_gated_while_a_ledger_is_cut(tmp_path, monkeypatch, caplog, capfd, cut):
    """RED WHEN a bucket differing from this checkout's folder name only by
    case keeps its rekey command while a ledger is cut and most of its
    memories came from a session found in no record."""
    variant = "Widget"
    repo = _checkout(tmp_path, pinned=False)
    store = _store(tmp_path, repo, variant)
    _ledger(tmp_path, cut)
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        assert memory._read_project_scopes() == (OLD,)
    state = memory._legacy_scope_state
    assert state["case_variant"] == [variant], state  # control: named
    assert (state["case_variant_rekey"][0] is None) is cut, state
    (note,) = [r.getMessage() for r in caplog.records if "only by case" in r.getMessage()]
    assert (f"No rekey command is offered for {variant!r}" in note) is cut, note
    assert ("project-id rekey" in note) is not cut, note
    code, envelope = _rekey(monkeypatch, capfd, repo, store, OLD, f"--from={variant}")
    if cut:
        assert code == 1 and envelope["error"] == "REKEY_REFUSED", envelope
        assert "while a prune ledger is longer than the part read" in envelope["message"], envelope
        assert GATE_SCOPE in envelope["message"] and "machine" not in envelope["message"], envelope
        code, envelope = _rekey(
            monkeypatch, capfd, repo, store, OLD, f"--from={variant}", "--from-another-repository"
        )
    assert code == 0 and envelope["result"]["memories"] == 1 + LOST, envelope


def test_a_missing_command_is_not_read_as_a_cut_ledger(caplog):
    """A file-row earlier id named with no command and no recorded cause (the
    id fails the write rule, so `runnable_rekey_command` gives none) gets no
    cut-ledger sentence; with the ledger cause it does. RED WHEN a missing
    command alone brings the ledger words."""
    memory_api._EARLIER_CANONICAL_WARNED.clear()
    with caplog.at_level(logging.WARNING):
        memory_api._note_earlier_canonical("s.db", OLD, NEW, 3, 1, None)
        memory_api._note_earlier_canonical("t.db", OLD, NEW, 3, 1, None, causes=("ledger_cut",))
    plain, gated = [r.getMessage() for r in caplog.records]
    assert "prune ledger" not in plain, plain
    assert "fails the check every project id written to the store passes" in plain, plain
    assert "No rekey command is offered: some of its memories came from sessions found" in gated, gated


def _refusal(monkeypatch, capfd, repo, store, source, target):
    _fresh(monkeypatch, repo)
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", f"--from={source}", f"--to={target}", "--db-path", str(store)])
    captured = capfd.readouterr()
    raw = (captured.out or captured.err).strip()
    return exit_info.value.code, json.loads(raw[raw.rfind("\n{") + 1:])


@pytest.mark.parametrize("cut", [False, True], ids=["no cut ledger", "cut ledger"])
def test_a_sessions_alone_earlier_id_names_the_cut_ledger_too(tmp_path, monkeypatch, caplog, capfd, cut):
    """An earlier name placed by sessions recorded here alone, one of its
    memories from a session found in no record: under a cut ledger its read
    answer, notice and refusal name both causes. RED WHEN a sessions-alone
    bucket records only that cause while the ledger is cut."""
    from test_earlier_canonical_bucket import _session_store

    repo = make_repo(tmp_path / "widget", remote=f"https://{NEW}.git")
    store = _session_store(tmp_path, [("m0", OLD, "s-here"), ("g0", OLD, "s-gone")])
    seed_session_evidence(tmp_path / "home" / ".claude", repo, "s-here")
    _ledger(tmp_path, cut)
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        assert memory._read_project_scopes() == (NEW,)
    assert memory._earlier_no_command_cause[OLD] == (("sessions_alone", "ledger_cut") if cut else ("sessions_alone",))
    (note,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith(f"project bucket {OLD!r}")]
    assert "sessions alone cannot tell" in note, note  # control
    assert ("Also, some of its memories came from sessions found in no session record" in note) is cut, note
    code, envelope = _refusal(monkeypatch, capfd, repo, store, OLD, NEW)
    assert code == 1 and "only sessions recorded here place it" in envelope["message"], envelope
    assert ("while a prune ledger is longer than the part read" in envelope["message"]) is cut, envelope


@pytest.mark.parametrize("cut", [False, True], ids=["no cut ledger", "cut ledger"])
def test_a_submodule_bucket_notice_names_the_cut_ledger_too(tmp_path, monkeypatch, caplog, capfd, cut):
    """A file-row earlier id with a row in a submodule and memories from a
    session found in no record: under a cut ledger its notice names both
    causes, as its refusal does. RED WHEN the notice states only the
    submodule cause."""
    assert_outside_repository(tmp_path)
    upstream = make_repo(tmp_path / "libup", remote="https://github.com/acme/lib.git")
    (upstream / "x.py").write_text("x\n", encoding="utf-8")
    run_git("add", "x.py", cwd=upstream)
    run_git("commit", "-qm", "x", cwd=upstream)
    repo = make_repo(tmp_path / "widget", remote=f"https://{OLD}.git")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("x\n", encoding="utf-8")
    run_git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(upstream), "lib", cwd=repo)
    store = _store(tmp_path, repo, OLD)
    with db_connection(store) as conn:
        stamp = _later()
        conn.execute("INSERT INTO files (id, path, project_id) VALUES ('fx', ?, ?)", (str(repo / "lib" / "x.py"), OLD))
        conn.execute(
            "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
            "VALUES ('sub', 'c', ?, NULL, ?, ?)", (OLD, stamp, stamp),
        )
        conn.execute("INSERT INTO memory_files (memory_id, file_id) VALUES ('sub', 'fx')")
        conn.commit()
    _ledger(tmp_path, cut)
    run_git("remote", "set-url", "origin", f"https://{NEW}.git", cwd=repo)
    _fresh(monkeypatch, repo)
    with caplog.at_level(logging.WARNING):
        memory = PACTMemory(session_id="s", db_path=store)
        assert memory._read_project_scopes() == (NEW,)
    assert memory._earlier_no_command_cause[OLD] == (("submodule", "ledger_cut") if cut else ("submodule",))
    (note,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith(f"project bucket {OLD!r}")]
    assert "lies in a submodule of this checkout" in note, note  # control
    assert ("Also, some of its memories came from sessions found in no session record" in note) is cut, note
    code, envelope = _refusal(monkeypatch, capfd, repo, store, OLD, NEW)
    assert code == 1 and "submodule" in envelope["message"], envelope
    assert ("while a prune ledger is longer than the part read" in envelope["message"]) is cut, envelope
