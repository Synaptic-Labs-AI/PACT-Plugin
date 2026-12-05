"""
Location: pact-plugin/tests/test_healed_session_undated.py
Summary: A session whose SessionStart recorded no start (its journal's
first event is the `session_start` a prompt wrote, as after a heal of a
missing context file, or any other event) has no confirmed start, so `read_session_record`
gives it no `started_at` and it is never evidence for a legacy bucket.
Used by: the test suite; no production code imports it.
"""

import json

import pytest

from shared.pact_context import read_session_record

HEALED = "2026-06-01T12:00:00+00:00"
PROMPT = "2026-06-01T12:00:01+00:00"


def _folder(tmp_path, source):
    folder = tmp_path / "s1"
    folder.mkdir()
    (folder / "pact-session-context.json").write_text(
        json.dumps({"session_id": "s1", "project_dir": "/p", "started_at": HEALED}), encoding="utf-8",
    )
    event = {"v": 1, "type": "session_start", "ts": PROMPT}
    if source is not None:
        event["source"] = source
    (folder / "session-journal.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
    return folder


@pytest.mark.parametrize("source", ["prompt", "resume", "compact", "unknown"])
def test_a_start_that_is_not_a_first_start_dates_nothing(tmp_path, source):
    """Only a first start (startup, clear, fork, or no source) dates a
    session. RED WHEN the heal time, a prompt's start, or the time a session
    was resumed or compacted dates it."""
    record = read_session_record(_folder(tmp_path, source))
    assert record is not None and "started_at" not in record, record


@pytest.mark.parametrize("source", ["startup", "clear", "fork", None])
def test_control_a_session_start_record_still_dates_it(tmp_path, source):
    record = read_session_record(_folder(tmp_path, source))
    assert record["started_at"] == HEALED, record


@pytest.mark.parametrize("kind", ["agent_handoff", "session_end", "teachback_submitted"])
def test_a_first_event_sessionstart_did_not_write_dates_nothing(tmp_path, kind):
    """Any other event can land first when SessionStart's write failed, at a
    time later than the start. RED WHEN that event's time dates the
    session."""
    folder = _folder(tmp_path, "startup")
    (folder / "session-journal.jsonl").write_text(
        json.dumps({"v": 1, "type": kind, "ts": PROMPT}) + "\n", encoding="utf-8",
    )
    record = read_session_record(folder)
    assert record is not None and "started_at" not in record, record
