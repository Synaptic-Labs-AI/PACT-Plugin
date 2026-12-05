"""
Location: pact-plugin/tests/test_backlog_replay_once.py
Summary: The backlog's held identity warnings print once each when a
refusal replays them, though the backlog's own detection repeats a decline
a memory store the command opened already logged.
Used by: the test suite; no production code imports it.
"""

import logging

from fixtures.identity_git import assert_outside_repository

from scripts import memory_api, project_identity
from shared import backlog


def test_a_repeated_decline_is_replayed_once(tmp_path, monkeypatch, caplog):
    """RED WHEN replay prints a held decline once per time it was logged."""
    assert_outside_repository(tmp_path)
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(project_identity, "git_refuses_ownership", lambda folder: False)
    with caplog.at_level(logging.WARNING):
        with backlog._HeldWarnings() as held:
            memory_api._root_guard(tmp_path, None, "probe", root=tmp_path)
            memory_api._root_guard(tmp_path, None, "probe", root=tmp_path)
            assert len(held.records) == 2  # control: both were held
            held.replay()
    printed = [r for r in caplog.records if r.name == memory_api.logger.name]
    assert len(printed) == 1, [r.getMessage() for r in printed]
