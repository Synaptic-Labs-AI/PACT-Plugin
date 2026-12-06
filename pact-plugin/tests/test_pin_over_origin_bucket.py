"""A pin never silently hides the bucket this checkout's own origin names.

Rows saved before the pin sit under the origin's id. Sessions recorded at
this checkout place them here, and the bucket is then named with the command
that moves it. With nothing to place them, another clone of the same origin
may be using the bucket: it is named with no command and stays behind the
rekey flag.
"""

from __future__ import annotations

import logging

from fixtures.identity_git import (
    assert_outside_repository,
    make_repo,
    seed_session_evidence,
    write_common_dir_override,
)
from scripts.memory_api import PACTMemory

ORIGIN_ID = "example.com/acme/widget"
# Shares only the host with the origin's id, so no name rule places the bucket.
PINNED = "example.com/zeta/pin"


def _rig(tmp_path, monkeypatch, name="proj"):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    store = tmp_path / "store" / "memory.db"
    store.parent.mkdir(exist_ok=True)
    repo = make_repo(tmp_path / name, remote="https://example.com/acme/widget.git")
    monkeypatch.chdir(repo)
    return repo, store


def _origin_notices(caplog):
    return [r.getMessage() for r in caplog.records if "own origin names" in r.getMessage()]


def test_rows_nothing_places_here_are_named_with_no_command(tmp_path, monkeypatch, caplog):
    repo, store = _rig(tmp_path, monkeypatch)
    before = PACTMemory(db_path=store)
    before.save({"context": "one"})
    before.save({"context": "two"})
    assert [m.project_id for m in before.list()] == [ORIGIN_ID, ORIGIN_ID]  # control

    write_common_dir_override(repo, PINNED)
    pinned = PACTMemory(db_path=store)
    with caplog.at_level(logging.WARNING):
        assert pinned.list() == []
    notice = _origin_notices(caplog)
    assert len(notice) == 1
    assert f"project bucket {ORIGIN_ID!r} holds 2 memories" in notice[0]
    assert "no rekey command is offered" in notice[0]
    assert "--from-another-repository" in notice[0]
    assert "--apply" not in notice[0] and "--from=" not in notice[0]
    # Not an earlier id: the rekey gate keeps its flag for this bucket.
    assert not pinned._earlier_canonical
    assert pinned.unplaced_origin_bucket() == {"id": ORIGIN_ID, "memory_count": 2}
    rows = {row["id"]: row for row in pinned.get_status()["project_candidates"]}
    assert rows[ORIGIN_ID]["relation"] == "other"
    assert rows[ORIGIN_ID]["rekey"] is None


def test_a_pinned_clone_is_offered_no_move_of_the_bucket_its_sibling_uses(tmp_path, monkeypatch, caplog):
    sibling, store = _rig(tmp_path, monkeypatch, name="sibling")
    PACTMemory(db_path=store).save({"context": "the sibling clone's row"})
    pinned_repo = make_repo(tmp_path / "pinned", remote="https://example.com/acme/widget.git")
    write_common_dir_override(pinned_repo, PINNED)
    monkeypatch.chdir(pinned_repo)
    pinned = PACTMemory(db_path=store)
    with caplog.at_level(logging.WARNING):
        assert pinned.list() == []
    assert not pinned._earlier_canonical
    assert all("--from=" not in r.getMessage() for r in caplog.records)
    monkeypatch.chdir(sibling)
    assert len(PACTMemory(db_path=store).list()) == 1  # the sibling still reads its row


def test_rows_a_session_recorded_here_wrote_still_get_their_command(tmp_path, monkeypatch, caplog):
    repo, store = _rig(tmp_path, monkeypatch)
    seed_session_evidence(tmp_path / "home" / ".claude", repo, "here-1")
    PACTMemory(session_id="here-1", db_path=store).save({"context": "saved before the pin"})
    write_common_dir_override(repo, PINNED)
    pinned = PACTMemory(db_path=store)
    with caplog.at_level(logging.WARNING):
        assert pinned.list() == []
    assert list(pinned._earlier_canonical) == [ORIGIN_ID]
    command = pinned._earlier_canonical[ORIGIN_ID]
    assert f"--from={ORIGIN_ID}" in command and f"--to={PINNED}" in command
    # Named once, by its evidence and with its command; the notice for rows
    # nothing places here is not printed beside it.
    named = [r.getMessage() for r in caplog.records if r.getMessage().startswith(f"project bucket {ORIGIN_ID!r}")]
    assert len(named) == 1 and command in named[0], named
    assert "no rekey command is offered" not in named[0], named
    assert _origin_notices(caplog) == named  # the one notice says whose id the bucket is
    assert pinned.unplaced_origin_bucket() is None
    rows = {row["id"]: row for row in pinned.get_status()["project_candidates"]}
    assert rows[ORIGIN_ID]["relation"] == "earlier_id"
    assert rows[ORIGIN_ID]["rekey"] == command


def test_a_bucket_no_origin_of_this_checkout_names_stays_unnamed(tmp_path, monkeypatch, caplog):
    repo, store = _rig(tmp_path, monkeypatch)
    PACTMemory(db_path=store).save({"context": "this origin's row"})
    PACTMemory(project_id="example.com/other/thing", db_path=store).save({"context": "another's"})
    write_common_dir_override(repo, PINNED)
    pinned = PACTMemory(db_path=store)
    with caplog.at_level(logging.WARNING):
        pinned.list()
    assert len(_origin_notices(caplog)) == 1
    assert all(
        not r.getMessage().startswith("project bucket 'example.com/other/thing'")
        for r in caplog.records
    )


def test_an_unpinned_checkout_names_no_earlier_id_for_its_own_origin(tmp_path, monkeypatch, caplog):
    _repo, store = _rig(tmp_path, monkeypatch)
    memory = PACTMemory(db_path=store)
    memory.save({"context": "one"})
    with caplog.at_level(logging.WARNING):
        memory.list()
    assert not memory._earlier_canonical
    assert memory.unplaced_origin_bucket() is None
    assert _origin_notices(caplog) == []
