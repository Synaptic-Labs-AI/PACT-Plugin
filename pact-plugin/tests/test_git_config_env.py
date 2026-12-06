"""
Location: pact-plugin/tests/test_git_config_env.py
Summary: Every `git config --local` read the identity and the project-root
         check make still answers with GIT_CONFIG set in the environment:
         git refuses `--local` beside GIT_CONFIG (exit 129), so each read
         drops it. Covers the core.bare reads in project_identity and
         project_scope and the submodule core.worktree read.
Used by: pytest; real git, real files, no network.

Where an arm compares an answer with git's (the git-directory HEAD rows), it
asks the git installed where the suite runs. The rows were measured with git
2.56.1; no other version was tried, and a git that judges a row another way
fails that row.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from scripts import project_identity as pi
from shared import project_scope


def _git(*args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    # An explicit identity: a runner whose hostname has no domain gives git
    # none to guess, and `commit` exits 128.
    env.update(
        GIT_AUTHOR_NAME="Identity Test", GIT_AUTHOR_EMAIL="identity-test@example.invalid",
        GIT_COMMITTER_NAME="Identity Test", GIT_COMMITTER_EMAIL="identity-test@example.invalid",
    )
    subprocess.run(["git", *args], check=True, capture_output=True, env=env)


@pytest.fixture
def git_config_set(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG", os.devnull)


def test_git_refuses_local_beside_git_config(tmp_path, git_config_set):
    """The premise: with GIT_CONFIG set, `git config --local` exits 129."""
    _git("init", "-q", str(tmp_path / "r"))
    result = subprocess.run(
        ["git", "--git-dir", str(tmp_path / "r" / ".git"), "config", "--local", "--get", "core.bare"],
        capture_output=True,
    )
    assert result.returncode == 129, result


def test_the_identity_bare_read_answers_with_git_config_set(tmp_path, git_config_set):
    """A separate-git-dir checkout reads not bare, and a bare repository
    bare. RED WHEN GIT_CONFIG reaches the `--local` read (None)."""
    _git("init", "-q", "--separate-git-dir", str(tmp_path / "store.git"), str(tmp_path / "work"))
    _git("init", "-q", "--bare", str(tmp_path / "hub.git"))
    assert pi._git_dir_is_bare(tmp_path / "store.git") is False
    assert pi._git_dir_is_bare(tmp_path / "hub.git") is True


@pytest.fixture(scope="module")
def git_version() -> tuple:
    """(major, minor) of the installed git, asked once for the module and
    only when a test needs it."""
    out = subprocess.run(["git", "--version"], capture_output=True, text=True, check=True).stdout
    return tuple(int(part) for part in re.findall(r"\d+", out)[:2])


def test_the_root_check_takes_a_bare_repository_with_git_config_set(tmp_path, git_config_set, git_version):
    """A linked worktree of a bare repository is a real checkout: its common
    dir reads bare, asked directly and through the common dir git reports
    from the worktree. RED WHEN GIT_CONFIG reaches the `--local` read. The
    worktree's memory root is pinned too; it holds even then, because git
    lists the worktree and a listed one is its own root."""
    if git_version < (2, 42):
        pytest.skip("git worktree add --orphan needs git 2.42 or later; the installed git is older")
    hub = tmp_path / "hub.git"
    worktree = tmp_path / "wt"
    _git("init", "-q", "--bare", str(hub))
    _git("--git-dir", str(hub), "worktree", "add", "-q", "--orphan", str(worktree))
    common = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True, check=True,
        env={k: v for k, v in os.environ.items() if k != "GIT_CONFIG"},
    ).stdout.strip()
    assert Path(common).resolve() == hub.resolve()
    assert project_scope._repository_is_bare(hub) is True
    assert project_scope._repository_is_bare(Path(common)) is True
    assert project_scope._project_memory_root_cause(worktree) == (worktree, project_scope.ROOT_CAUSE_OK)


def test_the_submodule_worktree_read_answers_with_git_config_set(tmp_path, git_config_set):
    """A submodule admin dir whose core.worktree names the checkout is
    accepted. RED WHEN GIT_CONFIG reaches the `--local` read (unread)."""
    admin = tmp_path / "super" / ".git" / "modules" / "sub"
    checkout = tmp_path / "super" / "sub"
    admin.parent.mkdir(parents=True)
    _git("init", "-q", "--separate-git-dir", str(admin), str(checkout))
    _git("--git-dir", str(admin), "config", "core.worktree", "../../../sub")
    assert pi._admin_dir_refusal(admin, checkout) is None


def test_a_fifo_config_does_not_hang_the_bare_file_read(tmp_path):
    """A git dir whose `config` is a FIFO: the core.bare file reader and the
    folder-name read on top of it return at once with no answer. RED WHEN
    the file is opened blocking (the read waits for a writer forever)."""
    import threading

    from scripts.database import core_bare_answer, own_folder_name

    common = tmp_path / "store.git"
    _git("init", "-q", "--separate-git-dir", str(common), str(tmp_path / "work"))
    (common / "config").unlink()
    os.mkfifo(common / "config")
    answers = {}

    def read():
        answers["bare"] = core_bare_answer(str(common))
        answers["name"] = own_folder_name(str(tmp_path / "work"))

    # A daemon thread, so a read that blocks fails the test instead of
    # hanging the run.
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout=5)
    assert not reader.is_alive(), "the core.bare read blocked on a FIFO"
    assert answers == {"bare": None, "name": "store"}


def test_a_commondir_with_blanks_resolves_as_git_and_the_marker_walk_read_it(tmp_path):
    """A worktree admin dir's commondir naming '<dir>/alt ' (a trailing
    space, an existing common dir): git, the store's common-dir read and
    project_identity's git-directory check all take the path with the
    space. RED WHEN the store's read strips blanks."""
    from scripts import database

    main = tmp_path / "main"
    _git("init", "-q", str(main))
    _git("-C", str(main), "commit", "-q", "--allow-empty", "-m", "x")
    _git("-C", str(main), "worktree", "add", "-q", str(tmp_path / "wt"))
    alt = tmp_path / "alt "
    _git("init", "-q", "--bare", str(alt))
    admin = main / ".git" / "worktrees" / "wt"
    (admin / "commondir").write_text(str(alt) + "\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    git = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=tmp_path / "wt", capture_output=True, text=True, env=env,
    )
    assert git.stdout.rstrip("\n") == str(alt), git
    assert database._read_common_dir(str(tmp_path / "wt")) == os.path.realpath(alt)
    assert pi._is_git_directory(admin) is True
    # The git-directory check takes the common dir with its space, and the
    # same path without it is no git directory.
    assert pi._is_git_directory(alt) is True
    # A real directory at the spelling without the space, so the False below
    # is the check refusing a plain directory, not a path that is absent.
    (tmp_path / "alt").mkdir()
    assert pi._is_git_directory(tmp_path / "alt") is False


@pytest.mark.parametrize("target", ["device", "junk_file"])
def test_a_git_symlink_to_a_non_directory_has_no_common_dir(tmp_path, target):
    """A checkout whose `.git` is a symlink to /dev/zero, or to a regular
    file that is no gitfile, is one git refuses: the store's common-dir read
    and the folder-name id built on it give no answer. A dangling link keeps
    its target's name (test_pre_change_name_dangling). RED WHEN the link is
    followed without checking what it names."""
    from scripts.database import UNKNOWN_NAME, _read_common_dir, own_folder_name

    checkout = tmp_path / "proj"
    checkout.mkdir()
    if target == "device":
        (checkout / ".git").symlink_to("/dev/zero")
    else:
        (tmp_path / "junk").write_text("not a gitfile\n", encoding="utf-8")
        (checkout / ".git").symlink_to(tmp_path / "junk")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(tmp_path)
    git = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=checkout, capture_output=True, env=env)
    assert git.returncode != 0, git
    assert _read_common_dir(str(checkout)) is UNKNOWN_NAME
    assert own_folder_name(str(checkout)) is UNKNOWN_NAME


def test_a_git_symlink_to_a_gitfile_reads_it_as_git_does(tmp_path):
    """The control: a `.git` symlink to a regular gitfile names its git dir."""
    from scripts.database import _read_common_dir

    _git("init", "-q", "--separate-git-dir", str(tmp_path / "store.git"), str(tmp_path / "work"))
    checkout = tmp_path / "proj"
    checkout.mkdir()
    (checkout / ".git").symlink_to(tmp_path / "work" / ".git")
    assert _read_common_dir(str(checkout)) == os.path.realpath(tmp_path / "store.git")


def test_a_git_symlink_to_a_plain_folder_has_no_common_dir(tmp_path):
    """A `.git` symlinked to a folder that is no git directory: git refuses
    the checkout, and the store's common-dir read gives no answer. RED WHEN
    the link's folder is named."""
    from scripts.database import UNKNOWN_NAME, _read_common_dir

    (tmp_path / "plain").mkdir()
    checkout = tmp_path / "proj"
    checkout.mkdir()
    (checkout / ".git").symlink_to(tmp_path / "plain")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(tmp_path)
    git = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=checkout, capture_output=True, env=env)
    assert git.returncode != 0, git
    assert _read_common_dir(str(checkout)) is UNKNOWN_NAME


def test_a_git_symlink_to_a_worktree_admin_dir_follows_its_commondir(tmp_path):
    """A `.git` symlinked to a linked worktree's admin dir: git uses the
    admin dir's commondir, the main checkout's `.git`, and so does the
    store's read (not the admin dir's own 'wt'). RED WHEN the admin dir is
    named."""
    from scripts.database import _read_common_dir

    main = tmp_path / "main"
    _git("init", "-q", str(main))
    _git("-C", str(main), "commit", "-q", "--allow-empty", "-m", "x")
    _git("-C", str(main), "worktree", "add", "-q", str(tmp_path / "wt"))
    checkout = tmp_path / "proj"
    checkout.mkdir()
    (checkout / ".git").symlink_to(main / ".git" / "worktrees" / "wt")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    git = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=checkout, capture_output=True, text=True, env=env,
    )
    assert git.returncode == 0 and git.stdout.strip() == os.path.realpath(main / ".git"), git
    assert _read_common_dir(str(checkout)) == os.path.realpath(main / ".git")


def _admin_copy(tmp_path, name, commondir):
    """A copy of a linked worktree's admin dir whose commondir names
    `commondir`, and the main checkout it was copied from."""
    import shutil

    main = tmp_path / "main"
    if not main.exists():
        _git("init", "-q", str(main))
        _git("-C", str(main), "commit", "-q", "--allow-empty", "-m", "x")
        _git("-C", str(main), "worktree", "add", "-q", str(tmp_path / "wt"))
    admin = tmp_path / name
    shutil.copytree(main / ".git" / "worktrees" / "wt", admin)
    (admin / "commondir").write_text(str(commondir) + "\n", encoding="utf-8")
    return main, admin


def _git_common_dir(checkout):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    # Git stops at the checkout's parent, so an enclosing repository (a
    # temp dir inside a checkout) cannot answer for it.
    env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(os.path.abspath(checkout))
    return subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=checkout, capture_output=True, text=True, env=env,
    )


@pytest.mark.parametrize("layout", ["symlink", "gitfile", "folder"])
def test_a_commondir_naming_a_non_git_folder_has_no_common_dir(tmp_path, layout):
    """A worktree git dir (reached through a symlinked .git, a gitfile, or
    as the .git folder itself) whose commondir names an existing folder that
    is no git directory: git refuses the checkout, and so does the store's
    read. RED WHEN the commondir's target is named unchecked."""
    from scripts.database import UNKNOWN_NAME, _read_common_dir

    (tmp_path / "plain").mkdir()
    _main, admin = _admin_copy(tmp_path, "admin", tmp_path / "plain")
    checkout = tmp_path / "proj"
    checkout.mkdir()
    if layout == "symlink":
        (checkout / ".git").symlink_to(admin)
    elif layout == "gitfile":
        (checkout / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
    else:
        admin.rename(checkout / ".git")
    assert _git_common_dir(checkout).returncode != 0
    assert _read_common_dir(str(checkout)) is UNKNOWN_NAME


def test_a_git_folder_holding_a_commondir_follows_it_as_git_does(tmp_path):
    """The parity control: a .git folder that is a worktree git dir (it
    holds a commondir naming the main .git) has the main .git as its common
    dir, for git and for the store's read. RED WHEN the folder itself is
    named."""
    from scripts.database import _read_common_dir

    main, admin = _admin_copy(tmp_path, "admin", tmp_path / "main" / ".git")
    checkout = tmp_path / "proj"
    checkout.mkdir()
    admin.rename(checkout / ".git")
    git = _git_common_dir(checkout)
    assert git.returncode == 0 and git.stdout.strip() == os.path.realpath(main / ".git"), git
    assert _read_common_dir(str(checkout)) == os.path.realpath(main / ".git")


_SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize("head, git_takes_it", [
    (b"ref: refs/heads/main\n", True),
    (b"ref:refs/heads/main\n", True),
    (b"ref:\trefs/heads/main\n", True),
    (b"ref:\r\nrefs/heads/main\n", True),
    (b"ref: refs/heads/main\0junk", True),
    (_SHA.encode() + b"\n", True),
    (_SHA.upper().encode() + b"\n", True),
    (_SHA.encode() + b"xyz\n", True),
    (b"ref:\vrefs/heads/main\n", False),
    (b"ref:\frefs/heads/main\n", False),
    (b" ref: refs/heads/main\n", False),
    (b"ref: heads/main\n", False),
    (b"ref: \0refs/heads/main", False),
    (_SHA[:16].encode() + b"\n", False),
    (b"", False),
    (b"hello\n", False),
    ("link:refs/heads/main", True),
    ("link:../x", False),
    ("dir", False),
])
def test_a_git_dir_head_is_judged_as_git_judges_it(tmp_path, head, git_takes_it):
    """A `.git` symlinked to a folder with objects/, refs/ and the given
    HEAD: the store names the folder exactly when git takes it as a git
    directory (git's validate_headref). RED WHEN HEAD is only required to
    exist, or any accepted shape is refused."""
    from scripts.database import UNKNOWN_NAME, _read_common_dir

    gitdir = tmp_path / "g"
    (gitdir / "objects").mkdir(parents=True)
    (gitdir / "refs").mkdir()
    if head == "dir":
        (gitdir / "HEAD").mkdir()
    elif isinstance(head, str):
        (gitdir / "HEAD").symlink_to(head[len("link:"):])
    else:
        (gitdir / "HEAD").write_bytes(head)
    checkout = tmp_path / "proj"
    checkout.mkdir()
    (checkout / ".git").symlink_to(gitdir)
    assert (_git_common_dir(checkout).returncode == 0) is git_takes_it
    expected = os.path.realpath(gitdir) if git_takes_it else UNKNOWN_NAME
    assert _read_common_dir(str(checkout)) == expected


def test_a_commondir_is_judged_by_the_admin_head_and_the_common_objects(tmp_path):
    """git reads HEAD from the worktree git dir and objects/ and refs/ from
    its common dir: an admin dir with a bad HEAD is refused though its
    common dir is a repository, and a common dir with no HEAD of its own is
    taken. RED WHEN HEAD is looked for in the common dir, or not at all."""
    from scripts.database import UNKNOWN_NAME, _read_common_dir

    _main, bad = _admin_copy(tmp_path, "bad", tmp_path / "main" / ".git")
    (bad / "HEAD").write_text("junk\n", encoding="utf-8")
    common = tmp_path / "cm"
    (common / "objects").mkdir(parents=True)
    (common / "refs").mkdir()
    _main, headless = _admin_copy(tmp_path, "headless", common)
    for admin, expected in ((bad, UNKNOWN_NAME), (headless, os.path.realpath(common))):
        checkout = tmp_path / ("proj_" + admin.name)
        checkout.mkdir()
        (checkout / ".git").symlink_to(admin)
        git = _git_common_dir(checkout)
        assert (git.returncode == 0) is (expected is not UNKNOWN_NAME), git
        assert _read_common_dir(str(checkout)) == expected
