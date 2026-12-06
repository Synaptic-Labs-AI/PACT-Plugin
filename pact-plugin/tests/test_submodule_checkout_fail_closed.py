"""
Location: pact-plugin/tests/test_submodule_checkout_fail_closed.py
Summary: The submodule-checkout rule's third leg (the root's `.git` is a
file) fails closed: a `.git` that cannot be examined (a symlink loop, a
dangling link) refuses the folder name; only an absent `.git` or a `.git`
directory shows the leg false.
Used by: the test suite; no production code imports it.
"""

import subprocess

import pytest
from fixtures.identity_git import assert_outside_repository


@pytest.fixture
def admin(tmp_path):
    """A superproject's submodule admin dir, `super/.git/modules/lib`."""
    assert_outside_repository(tmp_path)
    common = tmp_path / "super" / ".git" / "modules" / "lib"
    common.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", str(common)], check=True)
    root = tmp_path / "lib"
    root.mkdir()
    return root, common


def _checkout(root, common):
    from scripts.project_identity import _submodule_admin_dir, _submodule_checkout

    assert _submodule_admin_dir(common)  # control: the admin-dir shape holds
    return _submodule_checkout(root, common, root)


def test_a_looped_git_marker_refuses(admin):
    """RED WHEN a looped `.git` reads as "not a file"."""
    root, common = admin
    (root / ".git").symlink_to(root / ".git")
    assert _checkout(root, common) is True


def test_a_dangling_git_link_refuses(admin):
    root, common = admin
    (root / ".git").symlink_to(root / "missing")
    assert _checkout(root, common) is True


def test_an_absent_git_marker_shows_the_leg_false(admin):
    root, common = admin
    assert _checkout(root, common) is False


def test_a_git_directory_shows_the_leg_false(admin):
    root, common = admin
    (root / ".git").mkdir()
    assert _checkout(root, common) is False
