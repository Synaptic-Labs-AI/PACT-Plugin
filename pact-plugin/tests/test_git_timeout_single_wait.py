"""A git that ran out of time is not waited on again for the ownership question."""

from __future__ import annotations

import subprocess

from fixtures.identity_git import assert_outside_repository, make_repo
from scripts import memory_api, project_identity


def test_the_ownership_question_is_skipped_after_a_timeout_in_the_pass(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj")
    asked: list = []

    def never_answers(command, *args, **kwargs):
        asked.append(list(command))
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 5))

    monkeypatch.setattr(subprocess, "run", never_answers)
    assert project_identity.git_refuses_ownership(repo) is False
    assert len(asked) == 1  # control: outside a pass the question is asked

    with memory_api.detection_pass():
        asked.clear()
        assert memory_api.main_repo_common_dir(str(repo)) is None
        assert len(asked) == 1  # control: the common-dir question timed out
        asked.clear()
        assert project_identity.git_refuses_ownership(repo) is False
        assert asked == []
