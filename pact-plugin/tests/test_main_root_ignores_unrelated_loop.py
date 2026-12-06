"""
Location: pact-plugin/tests/test_main_root_ignores_unrelated_loop.py
Summary: `main_repo_root` resolves `<common parent>/.git` only for a
linked worktree, so a symlink loop there does not decline a valid
`--separate-git-dir` checkout, which never reads it.
Used by: the test suite; no production code imports it.
"""

import subprocess

from fixtures.identity_git import assert_outside_repository

from scripts import memory_api


def test_a_loop_beside_a_separate_git_dir_does_not_decline_its_checkout(tmp_path):
    """RED WHEN the root resolves <common parent>/.git for every repository."""
    assert_outside_repository(tmp_path)
    work, ext = tmp_path / "work", tmp_path / "ext"
    ext.mkdir()
    subprocess.run(["git", "init", "-q", f"--separate-git-dir={ext / 'sep.git'}", str(work)], check=True)
    assert memory_api.main_repo_root(str(work)) == work.resolve()  # control
    (ext / ".git").symlink_to(ext / ".git")
    assert memory_api.main_repo_root(str(work)) == work.resolve()
