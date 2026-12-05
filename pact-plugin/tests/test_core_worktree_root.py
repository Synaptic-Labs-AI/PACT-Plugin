"""A checkout's own `core.worktree` never chooses the identity root.

A repository whose config names another directory as its working tree makes
git answer with that directory as the top level. The identity root, and with
it every judgment about which stored rows belong to this checkout, must not
follow it: the checkout declines, by every route, pinned or not.
"""

from __future__ import annotations

import pytest
from fixtures.identity_git import (
    assert_outside_repository,
    common_dir,
    make_repo,
    make_separate_git_dir_repo,
    make_worktree,
    run_git,
    write_common_dir_override,
)
from scripts import memory_api
from scripts.memory_api import PACTMemory

DETAIL = memory_api._REDIRECT_CAUSE_DETAILS.get("work_tree_elsewhere")


@pytest.fixture
def rig(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    victim = make_repo(tmp_path / "victim" / "proj", remote="https://example.com/v/proj.git")
    pointed = make_repo(tmp_path / "pointed" / "proj", remote="https://example.com/e/proj.git")
    control = make_repo(tmp_path / "control" / "proj", remote="https://example.com/e/proj.git")
    return victim, pointed, control


def _detect(monkeypatch, cwd):
    monkeypatch.chdir(cwd)
    return PACTMemory._detect_project_identity_with_legacy()


@pytest.mark.parametrize("spelling", ["absolute", "relative"])
def test_a_work_tree_named_elsewhere_gives_no_root(rig, spelling):
    victim, pointed, control = rig
    value = str(victim) if spelling == "absolute" else "../../../victim/proj"
    run_git("config", "core.worktree", value, cwd=pointed)
    assert memory_api.main_repo_root(str(control)) == control  # control
    assert memory_api.main_repo_root(str(pointed)) is None
    assert memory_api.root_check_refusal(pointed, common_dir(pointed))[0].endswith(
        f"{DETAIL} ({memory_api._MARKER_CLAUSE}{str(pointed / '.git')!r})"
    )


def test_the_process_checkout_declines_and_names_the_cause(rig, monkeypatch):
    victim, pointed, control = rig
    run_git("config", "core.worktree", str(victim), cwd=pointed)
    assert _detect(monkeypatch, control).project_id == "example.com/e/proj"  # control
    detected = _detect(monkeypatch, pointed)
    assert detected.project_id is None
    assert detected.decline_reason["reason"] == "gitfile_redirect"
    assert detected.decline_detail == DETAIL
    assert detected.identity_root != victim


def test_the_remedy_names_the_setting_and_not_the_marker(rig, monkeypatch, caplog):
    import logging

    victim, pointed, _control = rig
    run_git("config", "core.worktree", str(victim), cwd=pointed)
    with caplog.at_level(logging.WARNING):
        assert _detect(monkeypatch, pointed).project_id is None
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "`core.worktree` setting names that other folder" in text
    assert "`git config --unset core.worktree`" in text
    assert "the repository the `.git` points at" not in text


def test_a_pin_does_not_bring_the_other_root_back(rig, monkeypatch):
    victim, pointed, _control = rig
    run_git("config", "core.worktree", str(victim), cwd=pointed)
    write_common_dir_override(pointed, "example.com/e/pinned")
    detected = _detect(monkeypatch, pointed)
    assert detected.project_id is None
    assert detected.identity_root != victim


def test_a_declared_directory_declines_the_same_way(rig, monkeypatch, tmp_path):
    victim, pointed, _control = rig
    run_git("config", "core.worktree", str(victim), cwd=pointed)
    elsewhere = tmp_path / "plain"
    elsewhere.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(pointed))
    detected = _detect(monkeypatch, elsewhere)
    assert detected.project_id is None
    assert detected.decline_reason["reason"] == "gitfile_redirect"


def test_git_layouts_whose_work_tree_holds_the_marker_keep_their_root(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    main = make_repo(tmp_path / "main")
    linked = make_worktree(main, tmp_path / "linked")
    separate = make_separate_git_dir_repo(tmp_path / "sep", tmp_path / "stores" / "sep.git")
    (main / "sub").mkdir()
    assert memory_api.main_repo_root(str(main)) == main
    assert memory_api.main_repo_root(str(main / "sub")) == main
    assert memory_api.main_repo_root(str(linked)) == main
    assert memory_api.main_repo_root(str(separate)) == separate
