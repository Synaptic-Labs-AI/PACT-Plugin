"""The edges of the prune-ledger cut that its main module does not pin.

`test_prune_ledger_cut_fails_closed.py` pins the read-but-gated contract on a
padded or compacted ledger and the CLI refusals for a verified bucket. This
module pins further edges of the same census: a ledger up to one byte longer
than the window is read whole, two bytes longer is cut; a ledger that cannot
be measured counts as cut; a sessions root that cannot be listed counts as
cut, and one that is absent is no cut; a session whose record names a folder
that is gone stays unattributed even while a ledger is cut; and a bucket read
on session evidence alone, whose moves are gated, refuses a flagless rekey to
an explicit target.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone

import pytest
from fixtures.identity_git import seed_session_evidence
from test_identity_resolver import _config_root
from test_prune_ledger_cut_fails_closed import OWN, _bucket, _memory, _own_rows

from scripts import memory_api
from scripts.cli import main


def _fill_to(ledger, size: int) -> None:
    """Append whole JSON lines until the ledger is exactly `size` bytes."""
    line = '{"session_id": "filler", "project_dir": "/nowhere", "started_at": "x"}\n'
    current = ledger.stat().st_size
    count = (size - current) // len(line) - 1
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(line * count)
    rest = size - ledger.stat().st_size
    head = '{"session_id": "filler", "pad": "'
    tail = '"}\n'
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(head + "x" * (rest - len(head) - len(tail)) + tail)
    assert ledger.stat().st_size == size


@pytest.mark.parametrize(
    ("extra", "gated"),
    [(0, False), (1, False), (2, True)],
    ids=["exactly the window", "the window and the byte before it", "two bytes more"],
)
def test_a_ledger_is_cut_only_past_the_part_read(tmp_path, monkeypatch, extra, gated):
    """The reader reads the last `_PRUNE_LEDGER_TAIL_BYTES` and the byte
    before them, so a ledger of up to one byte more than the window is read
    whole: a session found nowhere is unattributed and the bucket's moves are
    not gated. Two bytes more and the reader drops a line, which may have
    placed the session elsewhere. RED WHEN the gate and the reader disagree
    on that size, either way."""
    ledger = _bucket(tmp_path, monkeypatch, contained=False, foreign_recorded=False)
    _fill_to(ledger, memory_api._PRUNE_LEDGER_TAIL_BYTES + extra)
    _scopes, memory = _memory(tmp_path)
    sessions = memory._legacy_scope_state["sessions"]
    assert (sessions["past_ledger_tail"], sessions["unattributed"]) == ((1, 0) if gated else (0, 1)), sessions
    assert memory._legacy_verdict.moves_gated is gated, memory._legacy_verdict


@pytest.mark.requires_non_root
def test_a_ledger_that_cannot_be_measured_counts_as_cut(tmp_path, monkeypatch):
    """The slug folder lists its names but cannot be searched, so the ledger
    cannot be measured: it may be longer than the part read. RED WHEN that
    fault is skipped and the session found nowhere reads as unattributed,
    leaving the bucket's moves ungated."""
    ledger = _bucket(tmp_path, monkeypatch, contained=False, foreign_recorded=False)
    slug = ledger.parent
    slug.chmod(0o600)
    try:
        _scopes, memory = _memory(tmp_path)
    finally:
        slug.chmod(0o700)
    assert memory._legacy_scope_state["sessions"]["past_ledger_tail"] == 1, memory._legacy_scope_state
    assert memory._legacy_verdict.moves_gated, memory._legacy_verdict


def test_a_session_recorded_at_a_folder_that_is_gone_stays_unattributed(tmp_path, monkeypatch):
    """The foreign session HAS a live record, at a folder since deleted, while
    a ledger is cut. A record was found, so the session is not one a cut line
    may hide: it stays unattributed, as a gone folder places a session
    nowhere. RED WHEN the census counts every unplaced session as possibly
    past the tail, gating a bucket whose session was found."""
    ledger = _bucket(tmp_path, monkeypatch, contained=False, foreign_recorded=False)
    gone = tmp_path / "gone"
    gone.mkdir()
    seed_session_evidence(
        _config_root(tmp_path), gone, "foreign-session", started_at=datetime.now(timezone.utc).isoformat(),
    )
    shutil.rmtree(gone)
    _fill_to(ledger, memory_api._PRUNE_LEDGER_TAIL_BYTES + 1)
    _scopes, memory = _memory(tmp_path)
    sessions = memory._legacy_scope_state["sessions"]
    assert (sessions["past_ledger_tail"], sessions["unattributed"]) == (0, 1), sessions
    assert not memory._legacy_verdict.moves_gated, memory._legacy_verdict


def test_a_session_read_gated_bucket_refuses_a_flagless_move_to_an_explicit_target(tmp_path, monkeypatch, capfd):
    """A bucket read on session evidence alone (no file row here) whose moves
    are gated: `project-id rekey --to=<own id>`, dry run and --apply, is
    refused with the gate's words and moves nothing; the flag moves both rows.
    RED WHEN the gate refuses only a verified bucket and an explicit target
    moves the rows of a session found nowhere."""
    ledger = _bucket(tmp_path, monkeypatch, contained=False, foreign_recorded=False)
    _fill_to(ledger, memory_api._PRUNE_LEDGER_TAIL_BYTES + 2)
    _scopes, memory = _memory(tmp_path)
    assert memory._legacy_scope_state["included_unverified"] and memory._legacy_verdict.moves_gated  # control

    def rekey(*argv):
        with pytest.raises(SystemExit) as exit_info:
            main(["project-id", "rekey", "--from=proj", f"--to={OWN}", *argv, "--db-path", str(tmp_path / "store.db")])
        captured = capfd.readouterr()
        return exit_info.value.code, json.loads(captured.out or captured.err)

    for argv in ([], ["--apply"]):
        code, refused = rekey(*argv)
        assert code == 1 and refused["error"] == "REKEY_REFUSED", (argv, refused)
        assert "may hold rows written at another folder" in refused["message"], refused
        assert "--from-another-repository" in refused["message"], refused
        assert _own_rows(tmp_path) == 0
    code, applied = rekey("--from-another-repository", "--apply")
    assert code == 0, applied
    assert _own_rows(tmp_path) == 2


@pytest.mark.requires_non_root
def test_an_unreadable_sessions_root_counts_as_cut(tmp_path, monkeypatch):
    """The sessions root cannot be listed, so no record and no ledger can be
    read: a ledger there may hold the lines that place each named session. As
    a ledger that cannot be measured counts as cut, every named session found
    nowhere counts past the tail and the bucket's moves are gated. RED WHEN
    the unreadable root is taken as absent, every session reads as
    unattributed and the bucket can be moved without approval."""
    ledger = _bucket(tmp_path, monkeypatch, contained=True, foreign_recorded=False)
    root = ledger.parent.parent
    root.chmod(0o000)
    try:
        _scopes, memory = _memory(tmp_path)
    finally:
        root.chmod(0o700)
    sessions = memory._legacy_scope_state["sessions"]
    assert (sessions["past_ledger_tail"], sessions["unattributed"]) == (2, 0), sessions
    assert memory._legacy_verdict.moves_gated, memory._legacy_verdict


def test_an_absent_sessions_root_is_no_cut(tmp_path, monkeypatch):
    """Control: with no sessions root at all there is no ledger to cut, so a
    session found nowhere stays unattributed and moves are not gated."""
    ledger = _bucket(tmp_path, monkeypatch, contained=True, foreign_recorded=False)
    shutil.rmtree(ledger.parent.parent)
    _scopes, memory = _memory(tmp_path)
    sessions = memory._legacy_scope_state["sessions"]
    assert (sessions["past_ledger_tail"], sessions["unattributed"]) == (0, 2), sessions
    assert not memory._legacy_verdict.moves_gated, memory._legacy_verdict


@pytest.mark.parametrize("extra", [0, 1, 2])
def test_the_gate_and_the_reader_agree_on_a_whole_read(tmp_path, extra):
    """The first line of a ledger is read exactly when the gate calls the
    ledger whole. RED WHEN the two size rules drift apart."""
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text('{"session_id": "first", "project_dir": "/x"}\n', encoding="utf-8")
    _fill_to(ledger, memory_api._PRUNE_LEDGER_TAIL_BYTES + extra)
    first_read = any(
        record.get("session_id") == "first"
        for record in memory_api._pruned_session_records(ledger)
    )
    assert first_read is (memory_api._ledger_read_offset(ledger.stat().st_size) == 0) is (extra < 2)
