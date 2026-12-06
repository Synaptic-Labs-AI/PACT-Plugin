"""What an identity notice tells its reader is true for the state it names."""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

from fixtures.identity_git import assert_outside_repository, common_dir, make_repo
from scripts import memory_api, project_identity
from scripts.memory_api import PACTMemory


def _detect(monkeypatch, cwd, declared=None):
    if declared is None:
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(declared))
    monkeypatch.chdir(cwd)
    return PACTMemory._detect_project_identity_with_legacy()


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def test_an_over_long_id_is_named_as_too_long_and_the_pin_is_the_users(tmp_path, monkeypatch, caplog):
    assert_outside_repository(tmp_path)
    url = "https://example.com/acme/" + "a" * 300
    assert project_identity.normalize_remote_url("https://example.com/acme/" + "a" * 200)  # control
    assert project_identity.unrepresentable_detail("https://example.com/acme/") != (
        project_identity.unrepresentable_detail(url)
    )
    repo = make_repo(tmp_path / "proj", remote=url)
    with caplog.at_level(logging.WARNING):
        detected = _detect(monkeypatch, repo)
    assert detected.project_id is None
    assert detected.decline_reason["reason"] == "origin_unrepresentable"
    text = " ".join(_warnings(caplog))
    assert "the id it gives is longer than an id can hold" in text
    pin = str(common_dir(repo) / "pact-project-id")
    assert f"Ask the user to write a canonical id to {pin!r}." in text


def test_a_declined_origin_asks_the_user_for_the_pin(tmp_path, monkeypatch, caplog):
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj", remote="https://example.com/")
    with caplog.at_level(logging.WARNING):
        assert _detect(monkeypatch, repo).project_id is None
    pin = str(common_dir(repo) / "pact-project-id")
    assert f"Ask the user to write a canonical id to {pin!r}." in " ".join(_warnings(caplog))


def test_a_declaration_that_names_no_directory_says_the_cwd_is_asked_next(tmp_path, monkeypatch, caplog):
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj", remote="https://example.com/acme/widget.git")
    with caplog.at_level(logging.WARNING):
        detected = _detect(monkeypatch, repo, declared=tmp_path / "gone")
    assert detected.project_id == "example.com/acme/widget"
    declined = [m for m in _warnings(caplog) if "could not be resolved" in m]
    assert len(declined) == 1
    assert "so no project id was derived." in declined[0]
    assert declined[0].endswith(" The working directory is asked next.")


def test_the_home_warning_says_a_checkout_at_home_takes_no_repository_id(caplog):
    with caplog.at_level(logging.WARNING):
        memory_api._warn_home_landing(Path("/home/someone"))
    assert "A checkout whose root is the HOME directory itself takes no repository id." in _warnings(caplog)[0]


def test_a_canonical_id_found_from_the_cwd_discloses_its_remote(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    repo = make_repo(tmp_path / "proj", remote="https://example.com/acme/widget.git")
    (repo / "sub").mkdir()

    def git_finds_the_repository() -> bool:
        # The question the git-root rung asks, in this process's environment.
        return subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=repo / "sub",
            env=dict(os.environ), capture_output=True,
        ).returncode == 0

    assert git_finds_the_repository()  # control: here the git-root rung answers
    assert _detect(monkeypatch, repo / "sub").source == "origin remote"
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(repo))
    # The ceiling stops git below the root, so the git-root rung has no
    # answer and the id below comes from the walk up from the cwd.
    assert not git_finds_the_repository()
    detected = _detect(monkeypatch, repo / "sub")
    assert detected.project_id == "example.com/acme/widget"
    assert detected.source == "origin remote"
