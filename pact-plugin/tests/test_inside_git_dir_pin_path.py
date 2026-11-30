"""
Location: pact-plugin/tests/test_inside_git_dir_pin_path.py
Summary: A checkout whose `.git` file names a git dir inside it (`gitdir:
./.bare`) is not said to have a git dir outside it, and a decline there
names its pin path.
Used by: the test suite; no production code imports it.
"""

import subprocess

from fixtures.identity_git import assert_outside_repository

from scripts import project_identity as pi


def _layout(tmp_path, inside):
    proj = tmp_path / "proj"
    proj.mkdir()
    store = proj / ".bare" if inside else tmp_path / "store.git"
    subprocess.run(["git", "init", "-q", "--bare", str(store)], check=True)
    subprocess.run(
        ["git", "--git-dir", str(store), "config", "remote.origin.url", "https://host.example/o/r?x=1"],
        check=True,
    )
    target = "./.bare" if inside else str(store)
    (proj / ".git").write_text(f"gitdir: {target}\n", encoding="utf-8")
    return proj


def test_a_git_dir_inside_the_checkout_is_not_external(tmp_path):
    """RED WHEN a .git naming ./.bare is read as a git dir outside it."""
    assert_outside_repository(tmp_path)
    assert pi._marker_names_external_git_dir(_layout(tmp_path, True)) is False


def test_a_subfolder_of_the_checkout_sees_the_same_inside_git_dir(tmp_path):
    """Asked from a subfolder, the marker's checkout is still the folder the
    git dir sits in. RED WHEN containment is judged against the asked dir."""
    assert_outside_repository(tmp_path)
    proj = _layout(tmp_path, True)
    sub = proj / "sub"
    sub.mkdir()
    assert pi._marker_names_external_git_dir(sub) is False


def test_control_a_git_dir_outside_is_external(tmp_path):
    assert_outside_repository(tmp_path)
    assert pi._marker_names_external_git_dir(_layout(tmp_path, False)) is True
