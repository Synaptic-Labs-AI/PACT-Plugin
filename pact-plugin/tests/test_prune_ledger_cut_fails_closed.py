"""A bucket whose writing session may lie in a cut prune ledger is read, but not moved without approval.

The ledger is read from its end only (`memory_api._ledger_read_offset`: the last
`memory_api._PRUNE_LEDGER_TAIL_BYTES` and the byte before them),
and a compaction drops its older lines, leaving a cut marker beside it
(`session_end.PRUNE_LEDGER_CUT_NAME`). A named session found in no live
record and in no ledger window, while some ledger is longer than that window
or carries the marker, may have been recorded at another folder in a line no
read reaches. Reads and moves are two switches. For reading, such a session
counts as found nowhere, so a bucket hidden only because that session was
recorded at another folder is read once the session's ledger line lies past
the part read or is compacted away. The bucket gets no defaulted rekey and no
whole-bucket command, and a rekey without --from-another-repository is
refused.
"""

from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest
import session_end
from fixtures.identity_git import assert_outside_repository, make_repo, seed_session_evidence

from scripts import memory_api
from scripts.cli import main
from scripts.database import db_connection
from scripts.memory_api import PACTMemory
from shared.pact_context import PRUNE_LEDGER_NAME
from test_identity_resolver import REMOTE, _config_root, _fresh_scope_state, _seed

OWN = "github.com/o/proj"
# The gate's reach: the session records the census reads sit under one Claude
# config folder, so the words name that folder, not the machine.
GATE_SCOPE = "every project with sessions recorded in this Claude config folder"


def _reap(context: Path) -> Path:
    """Record the session in its slug's prune ledger with the real writer,
    remove its folder as the reaper does, and return the ledger."""
    session_end._record_pruned_session(context.parent.parent, context.parent)
    shutil.rmtree(context.parent)
    return context.parent.parent / PRUNE_LEDGER_NAME


def _pad_past_the_tail(ledger: Path) -> None:
    filler = '{"session_id": "filler", "project_dir": "/nowhere", "started_at": "x"}\n'
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(filler * (memory_api._PRUNE_LEDGER_TAIL_BYTES // len(filler) + 10))


def _bucket(env: Path, monkeypatch, contained: bool, foreign_recorded: bool):
    """Bucket 'proj': one memory by a session recorded here, and one by a
    session that, when `foreign_recorded`, is recorded at another existing
    folder and then reaped into that folder's prune ledger. With
    `contained`, the here-memory's file row lies in the checkout."""
    assert_outside_repository(env)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    _fresh_scope_state()
    repo = make_repo(env / "proj", remote=REMOTE)
    monkeypatch.chdir(repo)
    store = env / "store.db"
    if contained:
        (repo / "own.py").write_text("x")
        _seed(store, "proj", session_id="here-session", memory_id="here0001", path=str(repo / "own.py"))
    else:
        _seed(store, "proj", session_id="here-session", memory_id="here0001", path="src/own.py")
    _seed(store, "proj", session_id="foreign-session", memory_id="foreign0001", path="src/foreign.py")
    seed_session_evidence(_config_root(env), repo, "here-session")
    other = env / "other"
    other.mkdir()
    if foreign_recorded:
        context = seed_session_evidence(
            _config_root(env), other, "foreign-session",
            started_at=datetime.now(timezone.utc).isoformat(),
        )
        return _reap(context)
    # No record of the foreign session anywhere; a different folder's
    # ledger is the one that grows past the tail.
    context = seed_session_evidence(
        _config_root(env), other, "unrelated-session",
        started_at=datetime.now(timezone.utc).isoformat(),
    )
    return _reap(context)


def _memory(env: Path):
    _fresh_scope_state()
    memory = PACTMemory(session_id="s", db_path=env / "store.db")
    scopes = memory._read_project_scopes()
    return scopes, memory


def _compact(ledger: Path) -> None:
    """Grow the ledger past the writer's compaction size and append one line
    with the real writer, which compacts it."""
    filler = '{"session_id": "filler", "project_dir": "/nowhere", "started_at": "x"}\n'
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(filler * ((session_end._PRUNE_LEDGER_COMPACT_BYTES - ledger.stat().st_size) // len(filler) + 1))
    assert session_end._append_ledger_line(
        ledger.parent, '{"session_id": "late", "project_dir": "/nowhere", "started_at": "x"}',
    )


def _assert_read_and_gated(scopes, memory, state_name: str) -> None:
    state, verdict = memory._legacy_scope_state, memory._legacy_verdict
    assert "proj" in scopes and state[state_name], state
    assert verdict.moves_gated and not verdict.rekey_default, verdict
    assert state["unproven_reason"] is None, state
    # No whole-bucket command: only the placed-only move, or none.
    assert state["rekey"] is None or "--only-placed-here" in state["rekey"], state


@pytest.mark.parametrize("contained", [False, True], ids=["session evidence", "file row"])
def test_a_session_past_the_tail_reads_the_bucket_but_gates_its_moves(tmp_path, monkeypatch, contained):
    """RED WHEN a session whose record lies past a ledger's tail hides the
    bucket, or lets it be moved without approval."""
    ledger = _bucket(tmp_path, monkeypatch, contained, foreign_recorded=True)
    scopes, memory = _memory(tmp_path)
    # control: inside the tail the foreign session keeps the bucket out
    assert memory._legacy_scope_state["unproven_reason"] == "recorded_elsewhere" and "proj" not in scopes
    _pad_past_the_tail(ledger)
    scopes, memory = _memory(tmp_path)
    assert memory._legacy_scope_state["sessions"]["elsewhere"] == 0  # control: the line is past the tail
    assert memory._legacy_scope_state["sessions"]["past_ledger_tail"] == 1
    _assert_read_and_gated(scopes, memory, "verified" if contained else "included_unverified")


@pytest.mark.parametrize("contained", [False, True], ids=["session evidence", "file row"])
def test_a_compacted_ledger_keeps_the_bucket_move_gated(tmp_path, monkeypatch, contained):
    """The foreign session's line is padded past the tail, then the ledger is
    grown past the compaction size and compacted by the real writer, which
    drops that line for good. RED WHEN the bucket then comes back with a
    defaulted rekey (the dropped line is forgotten with the cut)."""
    ledger = _bucket(tmp_path, monkeypatch, contained, foreign_recorded=True)
    _pad_past_the_tail(ledger)
    _compact(ledger)
    assert ledger.stat().st_size <= memory_api._PRUNE_LEDGER_TAIL_BYTES  # control: compacted
    assert (ledger.parent / session_end.PRUNE_LEDGER_CUT_NAME).is_file()
    scopes, memory = _memory(tmp_path)
    _assert_read_and_gated(scopes, memory, "verified" if contained else "included_unverified")


def test_a_verified_bucket_stays_read_across_a_cut_and_a_compaction(tmp_path, monkeypatch):
    """A bucket its file rows place here, with one session found nowhere,
    while an unrelated folder's ledger grows past the tail and is then
    compacted. RED WHEN the read flips with that ledger (it must stay read),
    or the move stops being gated once the compaction shrinks the ledger."""
    ledger = _bucket(tmp_path, monkeypatch, contained=True, foreign_recorded=False)
    scopes, memory = _memory(tmp_path)
    assert "proj" in scopes and memory._legacy_verdict.rekey_default  # control: no cut, no gate
    _pad_past_the_tail(ledger)
    scopes, memory = _memory(tmp_path)
    _assert_read_and_gated(scopes, memory, "verified")
    _compact(ledger)
    scopes, memory = _memory(tmp_path)
    _assert_read_and_gated(scopes, memory, "verified")


def test_the_marker_alone_gates_a_short_ledger(tmp_path, monkeypatch):
    """A ledger within the tail that carries the cut marker has lost lines.
    RED WHEN only the size is asked."""
    ledger = _bucket(tmp_path, monkeypatch, contained=True, foreign_recorded=False)
    (ledger.parent / session_end.PRUNE_LEDGER_CUT_NAME).write_bytes(b"")
    scopes, memory = _memory(tmp_path)
    _assert_read_and_gated(scopes, memory, "verified")


def test_a_compaction_that_cannot_leave_its_marker_drops_no_line(tmp_path, monkeypatch):
    """The marker goes on disk before a line is dropped. RED WHEN a marker
    that cannot be made lets the compaction drop lines anyway."""
    ledger = _bucket(tmp_path, monkeypatch, contained=True, foreign_recorded=True)

    def refused(_ledger):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(session_end, "_mark_ledger_cut", refused)
    _compact(ledger)
    assert ledger.stat().st_size > session_end._PRUNE_LEDGER_COMPACT_BYTES
    assert b'"foreign-session"' in ledger.read_bytes()


def test_an_entry_planted_at_the_markers_name_still_gates(tmp_path, monkeypatch):
    """A symlink at the marker's name is not followed, and the compaction
    goes ahead: the reader counts any entry by that name as a cut. RED WHEN
    a planted entry stops the gate or sends the writer through the link."""
    ledger = _bucket(tmp_path, monkeypatch, contained=True, foreign_recorded=True)
    target = tmp_path / "elsewhere"
    (ledger.parent / session_end.PRUNE_LEDGER_CUT_NAME).symlink_to(target)
    _pad_past_the_tail(ledger)
    _compact(ledger)
    assert not target.exists()
    assert ledger.stat().st_size <= memory_api._PRUNE_LEDGER_TAIL_BYTES
    scopes, memory = _memory(tmp_path)
    _assert_read_and_gated(scopes, memory, "verified")


@pytest.mark.parametrize("contained", [False, True], ids=["session evidence", "file row"])
def test_an_unfound_session_with_no_cut_ledger_reads_as_before(tmp_path, monkeypatch, contained):
    """Control: with every ledger read whole, a session found nowhere leaves
    its rows unattributed and the bucket is read as before, with its notice."""
    _bucket(tmp_path, monkeypatch, contained, foreign_recorded=False)
    scopes, memory = _memory(tmp_path)
    state = memory._legacy_scope_state
    assert "proj" in scopes, state
    assert state["sessions"]["unattributed"] == 1, state
    assert state["verified" if contained else "included_unverified"], state
    assert not memory._legacy_verdict.moves_gated


def test_rows_with_no_session_id_are_not_gated_by_a_cut_ledger(tmp_path, monkeypatch):
    """Rows no session id names cannot lie in any ledger: a cut ledger
    leaves them unattributed and the bucket's moves ungated."""
    _bucket(tmp_path, monkeypatch, contained=False, foreign_recorded=False)
    with db_connection(tmp_path / "store.db") as conn:
        conn.execute("UPDATE memories SET session_id = NULL WHERE id = 'foreign0001'")
        conn.commit()
    for ledger in (_config_root(tmp_path)).rglob(PRUNE_LEDGER_NAME):
        _pad_past_the_tail(ledger)
    scopes, memory = _memory(tmp_path)
    state = memory._legacy_scope_state
    assert "proj" in scopes and state["included_unverified"], state
    assert state["sessions"]["unattributed"] == 1, state
    assert not memory._legacy_verdict.moves_gated


def _rekey(capfd, env: Path, *argv):
    _fresh_scope_state()
    with pytest.raises(SystemExit) as exit_info:
        main(["project-id", "rekey", "--from=proj", *argv, "--db-path", str(env / "store.db")])
    captured = capfd.readouterr()
    return exit_info.value.code, json.loads(captured.out or captured.err)


def _own_rows(env: Path) -> int:
    with db_connection(env / "store.db") as conn:
        return conn.execute("SELECT COUNT(*) FROM memories WHERE project_id = ?", (OWN,)).fetchone()[0]


def test_the_gated_notice_names_the_config_folder_as_the_gate_reach():
    """The read notice's sentence for a gated bucket says how far the gate
    reaches. RED WHEN it names every project on the machine, wider than the
    one Claude config folder whose session records the census reads."""
    clause = memory_api._gated_move_clause(1, 0, "this repository's", "proj", OWN, None)
    assert f"This gate applies to {GATE_SCOPE}" in clause and "machine" not in clause, clause


def test_a_gated_bucket_moves_only_with_the_flag(tmp_path, monkeypatch, capfd):
    """A verified bucket whose moves are gated: a defaulted rekey, an
    explicit --to and --apply are each refused with the
    --from-another-repository remedy, in words that say the rows MAY be
    another's; --only-placed-here moves the placed memory; the flag moves
    the rest, and its note counts the session found nowhere. RED WHEN any
    flagless whole-bucket move runs."""
    ledger = _bucket(tmp_path, monkeypatch, contained=True, foreign_recorded=False)
    _pad_past_the_tail(ledger)
    for argv in ([], [f"--to={OWN}"], [f"--to={OWN}", "--apply"]):
        code, refused = _rekey(capfd, tmp_path, *argv)
        assert code == 1 and refused["error"] == "REKEY_REFUSED", (argv, refused)
        assert "--from-another-repository" in refused["message"], refused
        assert "may hold rows written at another folder" in refused["message"], refused
        assert "may merge another repository's rows" in refused["message"], refused
        assert GATE_SCOPE in refused["message"] and "machine" not in refused["message"], refused
        assert _own_rows(tmp_path) == 0
    code, placed = _rekey(capfd, tmp_path, f"--to={OWN}", "--only-placed-here", "--apply")
    assert code == 0, placed
    assert _own_rows(tmp_path) == 1
    code, applied = _rekey(capfd, tmp_path, f"--to={OWN}", "--from-another-repository", "--apply")
    assert code == 0, applied
    assert _own_rows(tmp_path) == 2


def test_the_census_sentence_counts_the_sessions_found_nowhere(tmp_path, monkeypatch, capfd):
    """A bucket read on session evidence alone refuses a defaulted --to with
    its census. RED WHEN the census leaves out the session found nowhere, so
    its counts do not add up to the bucket's memories."""
    ledger = _bucket(tmp_path, monkeypatch, contained=False, foreign_recorded=False)
    _pad_past_the_tail(ledger)
    code, refused = _rekey(capfd, tmp_path)
    assert code == 1 and refused["error"] == "REKEY_REFUSED", refused
    assert (
        "1 from sessions found in no record while a prune ledger is longer than "
        "the part read or has lost lines"
        in refused["message"]
    ), refused
    assert "and 0 from no recorded session" in refused["message"], refused


@pytest.mark.parametrize("shape", ["gated, read on session evidence alone", "gated, unproven", "shared", "excluded"])
def test_a_defaulted_target_refusal_names_the_flag_its_explicit_move_needs(tmp_path, monkeypatch, capfd, shape):
    """A bucket whose move into this checkout's id needs
    --from-another-repository (its moves are gated, it holds another
    checkout's rows, or it was excluded) refuses a defaulted --to with advice
    that names the flag beside an explicit --to, so following it once
    succeeds. RED WHEN the advice says only to pass --to explicitly, which
    the explicit-target gate then refuses."""
    if shape == "gated, read on session evidence alone":
        _pad_past_the_tail(_bucket(tmp_path, monkeypatch, contained=False, foreign_recorded=False))
    elif shape == "shared":
        _bucket(tmp_path, monkeypatch, contained=False, foreign_recorded=True)
    else:
        assert_outside_repository(tmp_path)
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
        _fresh_scope_state()
        monkeypatch.chdir(make_repo(tmp_path / "proj", remote=REMOTE))
        _seed(tmp_path / "store.db", "proj", session_id="lost-session", memory_id="lost0001", path="src/lost.py")
        if shape == "excluded":
            # Recorded only at a same-named folder elsewhere.
            elsewhere = tmp_path / "delivered" / "proj"
            elsewhere.mkdir(parents=True)
            seed_session_evidence(_config_root(tmp_path), elsewhere, "lost-session")
        else:
            other = tmp_path / "other"
            other.mkdir()
            _pad_past_the_tail(_reap(seed_session_evidence(
                _config_root(tmp_path), other, "unrelated-session",
                started_at=datetime.now(timezone.utc).isoformat(),
            )))
    _scopes, memory = _memory(tmp_path)
    state = memory._legacy_scope_state
    expected = {
        "gated, read on session evidence alone": state["included_unverified"],
        "gated, unproven": state["unproven"],
        "shared": state["unproven"] and state["unproven_reason"] == "recorded_elsewhere",
        "excluded": state["excluded"],
    }[shape]
    assert expected and memory._legacy_verdict.moves_gated == shape.startswith("gated"), state  # control
    code, refused = _rekey(capfd, tmp_path)
    assert code == 1 and refused["error"] == "REKEY_REFUSED", refused
    assert refused["message"].endswith(
        " Pass --to explicitly with --from-another-repository after confirming "
        "the rows belong here. Nothing was moved."
    ), refused
    code, moved = _rekey(capfd, tmp_path, f"--to={OWN}", "--from-another-repository")
    assert code == 0, moved


def test_a_gated_bucket_with_no_unattributed_row_states_its_count_once(tmp_path, monkeypatch, capfd, caplog):
    """An unproven bucket whose only memory came from a session found nowhere
    while a ledger is cut: the read's notice states that count, so a dry run
    with --from-another-repository prints no rekey note repeating it. RED WHEN
    the notice records no disclosure key for a gated bucket with no
    unattributed row, and the note is printed again."""
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    _fresh_scope_state()
    repo = make_repo(tmp_path / "proj", remote=REMOTE)
    monkeypatch.chdir(repo)
    _seed(tmp_path / "store.db", "proj", session_id="lost-session", memory_id="lost0001", path="src/lost.py")
    other = tmp_path / "other"
    other.mkdir()
    context = seed_session_evidence(
        _config_root(tmp_path), other, "unrelated-session",
        started_at=datetime.now(timezone.utc).isoformat(),
    )
    _pad_past_the_tail(_reap(context))
    _scopes, memory = _memory(tmp_path)
    state = memory._legacy_scope_state
    assert state["unproven"] and memory._legacy_verdict.moves_gated, state  # control
    assert (state["sessions"]["past_ledger_tail"], state["sessions"]["unattributed"]) == (1, 0), state  # control
    _fresh_scope_state()
    caplog.clear()
    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as exit_info:
        main([
            "project-id", "rekey", "--from=proj", f"--to={OWN}", "--from-another-repository",
            "--db-path", str(tmp_path / "store.db"),
        ])
    captured = capfd.readouterr()
    assert exit_info.value.code == 0, captured
    assert "found in no session record" in caplog.text, caplog.text  # control: the read disclosed it
    assert "note: " not in captured.err, captured.err


@pytest.mark.parametrize("sessionless", [False, True], ids=["ledger cause only", "both causes"])
def test_the_rekey_note_names_the_cut_ledger_for_a_session_found_nowhere(tmp_path, monkeypatch, capfd, sessionless):
    """An applied move of a gated bucket whose only memory came from a session
    found nowhere while a ledger is cut: its note (quiet read, so the rekey
    prints it) and its `warnings` entry give the cut ledger as the cause, not
    "no recorded session"; a memory with no session id beside it keeps that
    clause, and each count names its own cause. RED WHEN the note calls the
    ledger's memories sessionless."""
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    _fresh_scope_state()
    repo = make_repo(tmp_path / "proj", remote=REMOTE)
    monkeypatch.chdir(repo)
    _seed(tmp_path / "store.db", "proj", session_id="lost-session", memory_id="lost0001", path="src/lost.py")
    if sessionless:
        with db_connection(tmp_path / "store.db") as conn:
            conn.execute(
                "INSERT INTO memories (id, context, project_id, session_id, created_at, updated_at) "
                "VALUES ('nosess01', 'c', 'proj', NULL, ?, ?)",
                (datetime.now(timezone.utc).isoformat(),) * 2,
            )
            conn.commit()
    other = tmp_path / "other"
    other.mkdir()
    context = seed_session_evidence(
        _config_root(tmp_path), other, "unrelated-session",
        started_at=datetime.now(timezone.utc).isoformat(),
    )
    _pad_past_the_tail(_reap(context))
    _fresh_scope_state()
    with pytest.raises(SystemExit) as exit_info:
        main([
            "project-id", "rekey", "--from=proj", f"--to={OWN}", "--from-another-repository", "--apply",
            "--db-path", str(tmp_path / "store.db"),
        ])
    captured = capfd.readouterr()
    assert exit_info.value.code == 0, captured
    ledger = (
        "came from sessions found in no session record while a prune ledger is "
        "longer than the part read or has lost lines, so they may have been "
        "recorded at another folder; this rekey moved them with the bucket."
    )
    note = (
        "1 of the memories in --from=proj came from no recorded session, so a "
        "different checkout with the same folder name may have written them; 1 " + ledger
        if sessionless
        else "1 of the memories in --from=proj " + ledger
    )
    assert f"note: {note}" in captured.err, captured.err
    assert note in json.loads(captured.out)["result"]["warnings"], captured.out
    assert captured.err.count("no recorded session") == int(sessionless), captured.err


@pytest.mark.parametrize("shape", ["regular", "symlink", "directory"])
def test_a_ledger_that_is_not_a_regular_file_counts_as_cut(tmp_path, monkeypatch, shape):
    """The reader refuses a ledger that is not a regular file and reads
    nothing from it, so the gate counts it as cut: a session found nowhere
    then counts `past_ledger_tail`. A short regular ledger is the control.
    RED WHEN a ledger the reader cannot read reads as whole."""
    ledger = _bucket(tmp_path, monkeypatch, contained=False, foreign_recorded=False)
    if shape == "symlink":
        target = ledger.with_name("elsewhere.jsonl")
        ledger.rename(target)
        ledger.symlink_to(target)
    elif shape == "directory":
        ledger.unlink()
        ledger.mkdir()
    _scopes, memory = _memory(tmp_path)
    sessions = memory._legacy_scope_state["sessions"]
    gated = shape != "regular"
    assert (sessions["past_ledger_tail"], sessions["unattributed"]) == ((1, 0) if gated else (0, 1)), sessions
    assert memory._legacy_verdict.moves_gated is gated, memory._legacy_verdict
