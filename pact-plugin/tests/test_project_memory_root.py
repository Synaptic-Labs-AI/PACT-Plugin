"""Arms for the project-memory root classifier, `project_scope.memory_root_of` (#1653).

A lead's project memory belongs to the MAIN checkout when the session's
project dir is a linked worktree; every other layout -- a main checkout, a
subdirectory of one, a non-git directory, a submodule or `--separate-git-dir`
repository, a worktree of a bare repo, and any git failure -- returns the
input EXACTLY as given (no resolve, no absolutise).

Used by/with: hooks/shared/project_scope.py (`memory_root_of`, read here through
the `known_root` / `root_or_input` helpers in tests/helpers.py), consumed
by session_init, claude_md_manager, session_resume, staleness,
bootstrap_prompt_gate, bootstrap_marker_writer, realign_team and
pin_marker_writer.

Every repository lives under tmp_path. The arm set is A1-A8 from
docs/architecture/worktree-lead-claude-md.md §2.
"""
from __future__ import annotations

import os
import subprocess

import pytest

import shared.project_scope as project_scope
from helpers import known_root, root_or_input


def _git(*args, cwd):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    return subprocess.run(
        ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t",
         "-c", "init.defaultBranch=main", *args],
        cwd=str(cwd), env=env, capture_output=True, text=True,
        timeout=30, check=True,
    ).stdout


@pytest.fixture
def repo(tmp_path):
    main = tmp_path / "main"
    main.mkdir()
    _git("init", "-q", ".", cwd=main)
    (main / "README").write_text("seed\n")
    _git("add", ".", cwd=main)
    _git("commit", "-qm", "seed", cwd=main)
    return main


def _worktree(main, name):
    path = main / ".worktrees" / name
    _git("worktree", "add", "-q", str(path), "-b", name, cwd=main)
    return path


def test_a1_main_checkout_returns_input(repo):
    assert root_or_input(repo) == repo


def test_a2_linked_worktree_returns_main_checkout(repo):
    worktree = _worktree(repo, "wt-a2")
    assert root_or_input(worktree) == repo.resolve()


def test_a3_subdirectory_of_a_worktree_returns_main_checkout(repo):
    worktree = _worktree(repo, "wt-a3")
    subdir = worktree / "pkg"
    subdir.mkdir()
    assert root_or_input(subdir) == repo.resolve()


def test_a4_non_git_directory_returns_input(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert root_or_input(plain) == plain


def test_a5a_separate_git_dir_returns_input(tmp_path):
    """A submodule and a `--separate-git-dir` repo both have git-dir ==
    common-dir, so the discriminator never fires. This arm builds the
    separate-git-dir shape, which is the same topology."""
    checkout = tmp_path / "sep-checkout"
    checkout.mkdir()
    _git(
        "init", "-q", f"--separate-git-dir={tmp_path / 'sep.git'}", ".",
        cwd=checkout,
    )
    assert root_or_input(checkout) == checkout


def test_a5b_worktree_of_a_bare_repo_returns_input(tmp_path):
    """The discriminator fires (git-dir != common-dir) but the candidate is
    not a checkout root, so the verification refuses it."""
    src = tmp_path / "src"
    src.mkdir()
    _git("init", "-q", ".", cwd=src)
    (src / "README").write_text("seed\n")
    _git("add", ".", cwd=src)
    _git("commit", "-qm", "seed", cwd=src)
    bare = tmp_path / "bare.git"
    _git("clone", "-q", "--bare", str(src), str(bare), cwd=tmp_path)
    worktree = tmp_path / "bare-wt"
    _git("worktree", "add", "-q", str(worktree), cwd=bare)
    assert root_or_input(worktree) == worktree


@pytest.mark.parametrize("broken", [False, True], ids=["healthy", "head_removed"])
def test_a5c_a_bare_repository_as_the_anchor_has_no_project_root(tmp_path, broken):
    """A bare repository directory IS a git dir, with no checkout to defer
    to, so a healthy one has no project root: the project memory never lives
    inside a git dir. A broken one, which git cannot read, keeps the answer
    git can give no reason to change, the directory itself: the git-failure
    rule exists to stop a write moving to the wrong checkout, and there is
    none."""
    src = tmp_path / "src"
    src.mkdir()
    _git("init", "-q", ".", cwd=src)
    (src / "README").write_text("seed\n")
    _git("add", ".", cwd=src)
    _git("commit", "-qm", "seed", cwd=src)
    bare = tmp_path / "bare.git"
    _git("clone", "-q", "--bare", str(src), str(bare), cwd=tmp_path)
    if broken:
        (bare / "HEAD").unlink()
        failed = subprocess.run(
            ["git", "rev-parse", "--git-dir"], cwd=str(bare),
            capture_output=True, text=True, timeout=30,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )
        assert failed.returncode != 0, "FIXTURE INVALID: git still reads the repository"

    expected = (bare, None) if broken else (None, project_scope.ROOT_CAUSE_UNVERIFIED)
    assert project_scope.memory_root_of(bare) == expected


def test_a6_inherited_git_dir_is_stripped(repo, monkeypatch):
    """An inherited GIT_DIR makes every directory report one repository; the
    helper's git calls run without the location variables."""
    worktree = _worktree(repo, "wt-a6")
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    assert root_or_input(worktree) == repo.resolve()


def test_a7_git_failure_returns_input(repo, monkeypatch):
    worktree = _worktree(repo, "wt-a7")
    monkeypatch.setattr(project_scope, "run_git", lambda *args, **kwargs: None)
    assert root_or_input(worktree) == worktree


def test_a8_non_worktree_input_is_returned_exactly(tmp_path):
    """No resolve, no absolutise: the comparison the byte-identical guarantee
    makes is a string comparison."""
    given = str(tmp_path / "missing" / ".." / "also-missing")
    assert str(root_or_input(given)) == given


def test_a9_forged_gitfile_returns_input(repo, tmp_path):
    """SEC-1: a `.git` FILE naming another repo's worktree admin dir makes
    every git answer agree while the directory is not a checkout of it."""
    _worktree(repo, "wt-forged")
    admin = next((repo / ".git" / "worktrees").iterdir())
    forged = tmp_path / "forged"
    forged.mkdir()
    (forged / ".git").write_text(f"gitdir: {admin}\n")
    assert root_or_input(forged) == forged


def test_a9b_forged_gitfile_with_a_relative_path_returns_input(repo, tmp_path):
    """SEC-1, the relative spelling: git resolves the gitfile's path against
    the directory holding it, so the forged layout is identical."""
    _worktree(repo, "wt-forged-rel")
    admin = next((repo / ".git" / "worktrees").iterdir())
    forged = tmp_path / "forged-rel"
    forged.mkdir()
    (forged / ".git").write_text(
        f"gitdir: {os.path.relpath(admin, forged)}\n"
    )
    assert root_or_input(forged) == forged


def test_a10_a_repo_nested_in_a_worktree_returns_input(repo):
    """NON-REGRESSION GUARD, not a SEC-1 defect pin.

    A legitimate layout the listing check must not reject: a nested repository
    is its own main checkout, so it owns its own memory. It is labelled here
    because it CANNOT redden on the SEC-1 code it sits beside: a nested repo
    has git-dir == common-dir, so the classifier returns `given` at
    that discriminator before the listing check or the candidate line can
    run. MEASURED: removing the listing check leaves this arm green, and no
    single-site mutation was found that reddens it, because every
    implementation that returns either `given` or the nested candidate yields
    the same answer.

    What it does guard is a future refactor that anchors the listing check on
    the OUTER repository, or computes the candidate from the enclosing
    worktree: then a nested repo would resolve to its parent worktree and
    this arm reddens. A10 and A9/A9b therefore hold different properties --
    do not count this arm as coverage of the gitfile defence.
    """
    worktree = _worktree(repo, "wt-nested")
    nested = worktree / "nested"
    nested.mkdir()
    _git("init", "-q", ".", cwd=nested)
    assert root_or_input(nested) == nested


def test_a11_a_worktree_path_with_a_newline_redirects_to_main(repo, tmp_path):
    """A path containing a newline must survive the worktree listing.

    The line-based porcelain parser splits the record at the newline and
    truncates the path, so the membership guard refuses and the session falls
    back to writing the worktree. `-z` keeps the record whole.
    """
    path = tmp_path / "wt\nnl"
    _git("worktree", "add", "-q", str(path), "-b", "nl", cwd=repo)
    assert root_or_input(path) == repo.resolve()


def test_a11b_when_z_is_unsupported_the_admin_records_still_resolve(
    repo, monkeypatch
):
    """The fallback is decided by the `-z` call failing, not by a version
    string: an older git reads the admin `gitdir` records, which still
    resolve an ordinary path."""
    worktree = _worktree(repo, "wt-fallback")
    real = project_scope.run_git

    def fake_run_git(args, **kwargs):
        if "-z" in args:
            return subprocess.CompletedProcess(args, 129, "", "unknown option")
        return real(args, **kwargs)

    monkeypatch.setattr(project_scope, "run_git", fake_run_git)
    assert root_or_input(worktree) == repo.resolve()


def test_a11c_the_fallback_still_guards_forged_gitfiles(repo, tmp_path, monkeypatch):
    """The -z failure path must still apply the SEC-1 guard, not skip it.

    A fallback that returned an empty set (or skipped the membership test)
    would silently reopen the forged-gitfile hole on every git older than
    2.36. Under the forced failure, BOTH forged spellings must still return
    the started directory -- the admin records are doing the guarding.
    """
    _worktree(repo, "wt-fallback-guard")
    admin = next((repo / ".git" / "worktrees").iterdir())
    forged_absolute = tmp_path / "forged-fallback-abs"
    forged_absolute.mkdir()
    (forged_absolute / ".git").write_text(f"gitdir: {admin}\n")
    forged_relative = tmp_path / "forged-fallback-rel"
    forged_relative.mkdir()
    (forged_relative / ".git").write_text(
        f"gitdir: {os.path.relpath(admin, forged_relative)}\n"
    )

    real = project_scope.run_git

    def fake_run_git(args, **kwargs):
        if "-z" in args:
            return subprocess.CompletedProcess(args, 129, "", "unknown option")
        return real(args, **kwargs)

    monkeypatch.setattr(project_scope, "run_git", fake_run_git)

    assert root_or_input(forged_absolute) == forged_absolute
    assert root_or_input(forged_relative) == forged_relative


def test_a12_a_worktree_path_with_a_trailing_space_redirects_to_main(
    repo, tmp_path
):
    """R-3 false rejection: the listing preserves a trailing space, the
    stripped toplevel does not, so a legitimate worktree fell back to itself."""
    path = tmp_path / "wt-space "
    _git("worktree", "add", "-q", str(path), "-b", "space", cwd=repo)
    assert root_or_input(path) == repo.resolve()


def test_a12b_a_main_checkout_path_with_a_trailing_space_is_a_valid_root(
    tmp_path,
):
    """R-3 on the candidate side: a main root ending in a space must still
    verify as a checkout root, or every worktree under it falls back."""
    main = tmp_path / "main "
    main.mkdir()
    _git("init", "-q", ".", cwd=main)
    (main / "README").write_text("seed\n")
    _git("add", ".", cwd=main)
    _git("commit", "-qm", "seed", cwd=main)
    worktree = main / ".worktrees" / "wt"
    _git("worktree", "add", "-q", str(worktree), "-b", "sp-main", cwd=main)
    assert root_or_input(worktree) == main.resolve()


def test_a13_a_forged_path_one_space_away_is_not_admitted(repo):
    """R-3 false admission: a forged gitfile at the real worktree path plus a
    trailing space strips to a listed entry and returned the victim checkout."""
    real = _worktree(repo, "wt-real-13")
    admin = next((repo / ".git" / "worktrees").iterdir())
    forged = real.parent / (real.name + " ")
    forged.mkdir()
    (forged / ".git").write_text(f"gitdir: {admin}\n")
    assert root_or_input(forged) == forged


def test_a11d_a_newline_path_survives_a_forced_z_failure(repo, tmp_path, monkeypatch):
    """Item 2: when `-z` is unavailable, the admin `gitdir` enumeration still
    recovers a newline-containing path, so it redirects to MAIN.

    A line-based listing would truncate the path and fall back to the
    worktree. RED when the admin enumeration answers nothing.
    """
    path = tmp_path / "wt\nnl-fallback"
    _git("worktree", "add", "-q", str(path), "-b", "nlfb", cwd=repo)
    real = project_scope.run_git

    def fake_run_git(args, **kwargs):
        if "-z" in args:
            return subprocess.CompletedProcess(args, 129, "", "unknown option")
        return real(args, **kwargs)

    monkeypatch.setattr(project_scope, "run_git", fake_run_git)
    assert root_or_input(path) == repo.resolve()


def test_a14_a_git_failure_is_reported_unknown(repo, monkeypatch):
    """Item 4: `memory_root_of` reports no root when git cannot run;
    `root_or_input` folds that unknown root back to the input."""
    worktree = _worktree(repo, "wt-unknown")
    monkeypatch.setattr(project_scope, "run_git", lambda *args, **kwargs: None)
    assert known_root(worktree) is None
    assert root_or_input(worktree) == worktree


def test_f1_f_a_missing_directory_is_unknown_while_a_non_git_one_is_known(tmp_path):
    """A deleted project dir and an existing non-git dir both make `git -C`
    exit 128, differing ONLY in stderr. They are different answers: the
    missing one is could-not-run (UNKNOWN), the existing one is a known root.
    Before the fix both were KNOWN, so SessionStart created the missing
    directory and planted `.claude/CLAUDE.md` inside it."""
    missing = tmp_path / "deleted-project"
    present = tmp_path / "present"
    present.mkdir()

    assert not missing.exists()
    assert known_root(missing) is None
    assert known_root(present) == present, (
        "the control shape -- an existing non-git directory -- stopped being "
        "a known root"
    )


def test_a14b_a_non_git_directory_is_a_known_answer(tmp_path):
    """Item 4: "git answered: not a repository" is NOT "git could not answer";
    a plain project directory must keep its writers."""
    plain = tmp_path / "plain"
    plain.mkdir()
    assert known_root(plain) == plain


def test_a15_a_separate_git_dir_with_a_trailing_space_returns_input(tmp_path):
    """Item 5: the git-dir/common-dir reads keep a trailing space on the git
    dir path, compared like with like.

    NON-REGRESSION GUARD, not a RED pin: a separate-git-dir repo has
    git-dir == common-dir and returns the input before the candidate check, so
    the stripped read gave the same answer and no single-site ablation reddens
    this arm on git 2.43. It guards a future change that compares a stripped
    git dir against an unstripped one.
    """
    checkout = tmp_path / "sep-checkout"
    checkout.mkdir()
    _git("init", "-q", f"--separate-git-dir={tmp_path / 'sep.git '}", ".",
         cwd=checkout)
    assert root_or_input(checkout) == checkout


# --- F1 (#1653): undecodable path bytes must still classify -----------------
# Three decode sites, each armed below. `os.fsdecode` is how a Linux path with
# arbitrary bytes is carried as str; the helper must decode git's output the
# same way (surrogateescape), never via subprocess's locale decoding.

BAD_NAME = os.fsdecode(b"wt-\xff")


def _bad_worktree(main):
    """A linked worktree whose directory name is not valid UTF-8."""
    path = main / ".worktrees" / BAD_NAME
    _git("worktree", "add", "-q", str(path), "-b", "f1bad", cwd=main)
    return path


def test_f1_a_own_invalid_utf8_path_returns_main(repo):
    """Site 1: `_raw_rev_parse` decodes git's --git-dir/--git-common-dir."""
    worktree = _bad_worktree(repo)
    assert root_or_input(worktree) == repo.resolve()


def test_f1_b_an_ascii_worktree_beside_an_invalid_one_returns_main(repo):
    """Site 2: the worktree LISTING decodes every worktree path, so one bad
    sibling poisons all of them. Different function, different fixture from
    arm A -- an A-only fix leaves this red."""
    _bad_worktree(repo)
    worktree = _worktree(repo, "wt-f1b")
    assert root_or_input(worktree) == repo.resolve()


def test_f1_c_admin_gitdir_fallback_decodes(repo, monkeypatch):
    """Site 3: the admin `gitdir` file fallback, reached when the worktree
    list cannot answer. It reads raw bytes from disk, not subprocess output."""
    _bad_worktree(repo)
    worktree = _worktree(repo, "wt-f1c")
    real_run_git = project_scope.run_git

    def failing_list(args, **kwargs):
        if "worktree" in args and "list" in args:
            return subprocess.CompletedProcess(
                args, 1, stdout=b"", stderr=b"forced failure"
            )
        return real_run_git(args, **kwargs)

    monkeypatch.setattr(project_scope, "run_git", failing_list)
    assert root_or_input(worktree) == repo.resolve()


def test_d2_a_relative_admin_gitdir_record_resolves(repo, monkeypatch):
    """The `worktree.useRelativePaths` shape: the admin `gitdir` file holds
    the worktree's `.git` path RELATIVE to the admin dir that holds it. The
    fallback resolves it there; resolving it against the main root instead
    names a path that is not the worktree, and the classifier then refuses a
    legitimate worktree. `tests/test_admin_gitdir_relative_record.py` pins
    the same rule for a worktree outside the main checkout."""
    worktree = _worktree(repo, "d2-relative")
    admin = repo / ".git" / "worktrees" / "d2-relative"
    assert admin.is_dir(), "the admin record for the new worktree is missing"
    record = os.path.relpath(worktree / ".git", admin)
    (admin / "gitdir").write_text(record + "\n", encoding="utf-8")

    real_run_git = project_scope.run_git

    def failing_list(args, **kwargs):
        if "worktree" in args and "list" in args:
            return subprocess.CompletedProcess(
                args, 1, stdout=b"", stderr=b"forced failure"
            )
        return real_run_git(args, **kwargs)

    monkeypatch.setattr(project_scope, "run_git", failing_list)

    assert root_or_input(worktree) == repo.resolve(), (
        "the relative admin-gitdir record was not resolved against the main root"
    )


def test_the_admin_gitdir_read_preserves_a_carriage_return_path(repo, monkeypatch):
    """Copilot MEDIUM: `read_text` performs UNIVERSAL-NEWLINE translation, so
    a worktree named `wt\\rname` was read back as `wt\\nname`: the real
    worktree was rejected and a forged directory at the newline spelling
    passed the membership check and redirected writers. The admin file is now
    read as BYTES and filesystem-decoded, dropping only the record terminator.
    """
    worktrees = repo / ".worktrees"
    worktrees.mkdir(exist_ok=True)
    real = worktrees / "wt\rname"
    _git("worktree", "add", "-q", str(real), "-b", "crwt", cwd=repo)
    admin = next((repo / ".git" / "worktrees").iterdir())

    forged = worktrees / "wt\nname"
    forged.mkdir()
    (forged / ".git").write_text(f"gitdir: {admin}\n")

    # Force the `-z` listing to fail so the admin-gitdir fallback runs.
    real_run_git = project_scope.run_git

    def failing_list(args, **kwargs):
        if "worktree" in args and "list" in args:
            return subprocess.CompletedProcess(
                args, 1, stdout=b"", stderr=b"forced failure"
            )
        return real_run_git(args, **kwargs)

    monkeypatch.setattr(project_scope, "run_git", failing_list)

    assert root_or_input(real) == repo.resolve(), (
        "the real carriage-return worktree was rejected by the fallback"
    )
    assert known_root(forged) is None, (
        "a forged directory at the newline spelling was admitted"
    )


def test_r9_the_z_listing_is_the_only_source_that_keeps_a_newline_path(
    repo, monkeypatch
):
    """THE `-z` ARM, pinned by removing every fallback that could absorb it.

    The admin-gitdir fallback also preserves a newline, and it absorbed every
    existing fixture, so disabling `-z` reddened nothing. Here the fallback is
    unavailable and the path contains a newline: only the NUL-separated
    listing can produce a record that matches the resolved toplevel. Without
    `-z` there is no source left, so the listing has no answer.
    """
    worktrees = repo / ".worktrees"
    worktrees.mkdir(exist_ok=True)
    real = worktrees / "wt\nname"
    _git("worktree", "add", "-q", str(real), "-b", "r9wt", cwd=repo)

    monkeypatch.setattr(
        project_scope,
        "_worktree_paths_from_admin_gitdirs",
        lambda _checkout: None,
    )

    assert root_or_input(real) == repo.resolve()


def test_a_core_worktree_redirect_leaves_its_linked_worktree_unverified(tmp_path):
    """A git dir at `<a>/.git` whose `core.worktree` names `<b>`, with a
    linked worktree. The common dir's parent `<a>` is NOT a checkout: git
    reports `<b>` as the toplevel there. Every later check agrees with `<a>`
    (git reports the same common dir at `<a>`, and the listing holds the
    worktree), so only the toplevel-at-candidate check refuses it.

    Revert check: without that check the classifier answers KNOWN `<a>`, and
    every writer would plant `<a>/.claude/CLAUDE.md` in a directory that is no
    checkout at all.
    """
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    _git("init", "-q", "--separate-git-dir", str(a / ".git"), str(b), cwd=tmp_path)
    _git("commit", "-q", "--allow-empty", "-m", "seed", cwd=b)
    _git("--git-dir", str(a / ".git"), "config", "core.worktree", str(b), cwd=tmp_path)
    worktree = tmp_path / "wt"
    _git("worktree", "add", "-q", str(worktree), "-b", "corewt", cwd=b)
    # Control: the layout is what this arm claims -- `<a>` holds our common
    # dir but git names `<b>` as its toplevel.
    assert _git("rev-parse", "--show-toplevel", cwd=a).strip() == str(b.resolve())

    assert project_scope.memory_root_of(worktree) == (
        None, project_scope.ROOT_CAUSE_UNVERIFIED
    )


def test_a_worktree_listing_no_source_can_answer_is_unanswerable(repo, monkeypatch):
    """Every listing source fails -- `worktree list -z`, the admin `gitdir`
    records -- while rev-parse still answers. That is git
    failing to ENUMERATE, not a verified answer, so the root is UNKNOWN.

    Revert check: answering the candidate as KNOWN when the listing is None
    makes the classifier answer MAIN, and this goes red.
    """
    worktree = _worktree(repo, "wt-no-listing")
    real = project_scope.run_git

    def no_listing(args, **kwargs):
        if "worktree" in args and "list" in args:
            return subprocess.CompletedProcess(args, 1, b"", b"forced failure")
        return real(args, **kwargs)

    monkeypatch.setattr(project_scope, "run_git", no_listing)
    monkeypatch.setattr(
        project_scope, "_worktree_paths_from_admin_gitdirs", lambda _checkout: None
    )
    # Control: rev-parse still answers, so the listing is the only failure.
    assert project_scope._raw_rev_parse(worktree, "--git-common-dir")[1] is True

    assert project_scope.memory_root_of(worktree) == (
        None, project_scope.ROOT_CAUSE_UNANSWERABLE
    )


def test_a_record_whose_worktree_is_a_sibling_of_the_declaration_is_corrupt(repo):
    """A record for this declaration whose `worktree` field names ANOTHER
    worktree of the same repository. The record's other fields verify and its
    checkout contains the declaration, so only the `worktree` corroboration
    refuses it.

    Revert check: without that corroboration the record is CONTAINED and
    recovers MAIN, and this goes red.
    """
    declared = _worktree(repo, "wt-declared")
    sibling = _worktree(repo, "wt-sibling")
    identity = {
        "session_id": "s",
        "declared": os.path.realpath(declared),
        "worktree": os.path.realpath(sibling),
        "common_dir": os.path.realpath(repo / ".git"),
    }
    # Control: the same record naming the declaration itself is trusted.
    trusted = dict(identity, worktree=os.path.realpath(declared))
    assert project_scope.record_resolution(declared, trusted)[0] == (
        project_scope.RECORD_CONTAINED
    )

    assert project_scope.record_resolution(declared, identity) == (
        project_scope.RECORD_CORRUPT, None
    )


def test_project_file_from_a_bare_repository_at_a_folders_git_asks_each_question_once(repo, tmp_path):
    """A bare repository kept at `<folder>/.git` (`git clone --bare <url>
    <folder>/.git`): from `<folder>`, `--show-toplevel` refuses while a `.git`
    is there, so the root lookup asks `rev-parse --git-dir` of `<folder>` to
    tell a bare repository from one git cannot open, and the git-dir reader
    has asked that same question. `project-file` must run it once.

    Real repositories and git, the CLI as its own process with its own HOME
    and Claude config directory, and a `git` first on PATH that logs each
    command with the directory it ran in."""
    import shutil
    import sys
    from pathlib import Path

    folder = tmp_path / "bare-at-dot-git"
    folder.mkdir()
    _git("clone", "-q", "--bare", str(repo), str(folder / ".git"), cwd=tmp_path)
    log = tmp_path / "git.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "git").write_text(
        "#!/bin/sh\n"
        f"{{ printf '%s\\t' \"$PWD\" \"$@\"; printf '\\n'; }} >> '{log}'\n"
        f"exec '{shutil.which('git')}' \"$@\"\n",
        encoding="utf-8",
    )
    (bin_dir / "git").chmod(0o755)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "PACT_", "GIT_"))}
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}", HOME=str(home),
        CLAUDE_CONFIG_DIR=str(home / ".claude"), PACT_TEST_MEMORY_DIR=str(tmp_path / "memdir"),
        # The embedding-marker redirect, restored as the store-work rig does:
        # a child without it would write its markers under /tmp.
        PACT_TEST_MARKER_DIR=str(tmp_path / "markers"),
    )
    cli = Path(__file__).resolve().parent.parent / "skills" / "pact-memory" / "scripts" / "cli.py"
    documents = {p: p.read_bytes() for p in tmp_path.rglob("CLAUDE.md")}
    done = subprocess.run(
        [sys.executable, str(cli), "project-file"], env=env, cwd=str(folder),
        capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 0, done.stderr
    questions = []
    for line in log.read_text(encoding="utf-8").splitlines():
        where, *args = line.rstrip("\t").split("\t")
        while len(args) >= 2 and args[0] == "-C":
            where, args = os.path.join(where, args[1]), args[2:]
        questions.append((os.path.realpath(where), tuple(args)))
    # Control: the route reaches the git-dir question about the folder.
    assert (os.path.realpath(folder), ("rev-parse", "--git-dir")) in questions, questions
    assert sorted({q for q in questions if questions.count(q) > 1}) == [], questions
    # Control: the command wrote no CLAUDE.md.
    assert {p: p.read_bytes() for p in tmp_path.rglob("CLAUDE.md")} == documents
