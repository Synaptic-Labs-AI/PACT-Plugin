"""
Location: pact-plugin/tests/test_root_check_ownership_remedy.py
Summary: The backlog writer's refusal (`root_check_refusal`) gives the same
dubious-ownership cause and safe.directory fix that the memory skill's own
decline (`_root_guard`) gives for a repository git refuses for its owner.
Used by: the test suite; no production code imports it.
"""

import logging

from fixtures.identity_git import assert_outside_repository

from scripts import memory_api
from scripts import project_identity


def test_the_backlog_refusal_names_the_safe_directory_fix(tmp_path, monkeypatch, caplog):
    """RED WHEN root_check_refusal gives the generic remedy for a repository
    git refuses as owned by another user."""
    assert_outside_repository(tmp_path)
    (tmp_path / ".git").mkdir()  # git cannot answer for an empty .git
    monkeypatch.setattr(project_identity, "git_refuses_ownership", lambda folder: True)
    with caplog.at_level(logging.WARNING):
        memory_api._root_guard(tmp_path, None, "probe", root=tmp_path)
    assert "safe.directory" in caplog.text  # control: the memory decline names the fix
    cause, remedy = memory_api.root_check_refusal(tmp_path, None)
    assert "dubious ownership" in cause, cause
    assert "safe.directory" in cause and remedy is None, (cause, remedy)


def test_control_a_repository_git_does_not_refuse_keeps_the_generic_remedy(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(project_identity, "git_refuses_ownership", lambda folder: False)
    cause, remedy = memory_api.root_check_refusal(tmp_path, None)
    assert remedy and "safe.directory" not in cause + remedy, (cause, remedy)
