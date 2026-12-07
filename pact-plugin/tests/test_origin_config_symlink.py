"""The origin is read only from a repository's own, regular config file.

A checkout whose `.git/config` is a symbolic link to another repository's
config must not take that repository's id: the read declines, names the pin
as the remedy, and the pin still binds.
"""

from __future__ import annotations

import os

import pytest
from fixtures.identity_git import (
    assert_outside_repository,
    common_dir,
    make_repo,
    write_common_dir_override,
)
from scripts import project_identity


@pytest.fixture
def linked(tmp_path, monkeypatch):
    """A checkout whose config file is a link to another repository's."""
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    make_repo(tmp_path / "other", remote="https://example.com/secret/other.git")
    checkout = make_repo(tmp_path / "checkout")
    config = checkout / ".git" / "config"
    config.unlink()
    os.symlink(os.path.join("..", "..", "other", ".git", "config"), config)
    return checkout


def test_a_linked_config_file_gives_no_origin(linked):
    read = project_identity.read_origin(common_dir(linked))
    assert read.state == project_identity.ORIGIN_CONFIG_LINKED
    assert read.value is None


def test_a_linked_config_file_declines_and_names_the_pin(linked):
    identity = project_identity.detect_id_for_root(linked, common_dir(linked))
    assert identity.project_id is None
    assert identity.decline_reason["reason"] == "origin_unrepresentable"
    assert identity.decline_reason["override_path"] == str(
        common_dir(linked) / "pact-project-id"
    )
    assert "pact-project-id" in identity.detail
    assert "secret" not in repr(identity)


def test_the_pin_still_binds_a_checkout_with_a_linked_config_file(linked):
    write_common_dir_override(linked, "example.com/mine/checkout")
    identity = project_identity.detect_id_for_root(linked, common_dir(linked))
    assert identity.project_id == "example.com/mine/checkout"


def test_a_regular_config_file_still_gives_its_origin(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    repo = make_repo(tmp_path / "plain", remote="https://example.com/acme/plain.git")
    identity = project_identity.detect_id_for_root(repo, common_dir(repo))
    assert identity.project_id == "example.com/acme/plain"
