"""
Location: pact-plugin/tests/test_bare_repository_name.py
Summary: The one rule that names a repository with no portable origin whose
         git dir is bare (`database.bare_repository_name`), the store's
         reader of it (`own_folder_name`), and what the rival check makes of
         two bare repositories kept side by side in one folder.
Used by: pytest; real git in a temporary folder, no network.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

import pytest
from fixtures.identity_git import assert_outside_repository, make_repo, run_git

from scripts import database, memory_api
from scripts.database import (
    bare_repository_name,
    bucket_evidence,
    db_connection,
    ensure_initialized,
    own_folder_name,
    sqlite3,
)


@pytest.mark.parametrize("common, name", [
    ("/srv/repos/a.git", "a"),
    ("/srv/repos/b.git", "b"),
    ("/srv/proj/bare.git", "bare"),
    ("/srv/proj/hub", "hub"),
    ("/srv/proj/a.git.git", "a.git"),
    ("/srv/proj/a.GIT", "a.GIT"),
    ("/srv/proj/a.git.", "a.git."),
    ("/srv/proj/a.git ", "a.git "),
    ("/srv/proj/a.git/", "a"),
    ("/a.git", "a"),
])
def test_a_bare_directory_gives_its_own_name_without_one_trailing_git(common, name):
    """RED WHEN the bare directory's own name is not the answer, more or
    less than one exact `.git` is removed, or a name is trimmed."""
    assert bare_repository_name(common) == name


@pytest.mark.parametrize("common", [
    "/srv/proj/.bare", "/srv/proj/.git", "/srv/proj/..git", "/srv/proj/.git.git",
    "/srv/proj/.a.git", "/srv/proj/.repo",
])
def test_a_dot_led_or_empty_name_gives_the_holding_folders_name(common):
    """RED WHEN a bare directory named for its role (`.bare`, `.git`) names
    the project, or a name left empty by the strip is returned."""
    assert bare_repository_name(common) == "proj"


@pytest.mark.parametrize("common", [
    "/srv/proj/\t.git", "/srv/proj/a\tb.git", "/srv/proj/a\nb.git", "/srv/proj/a\x7f.git",
    "/srv/proj/a\x85b.git", "/srv/proj/a\x1fb", "/srv/proj/\udc80.git",
], ids=["tab-alone", "tab", "newline", "delete", "c1-control", "c0-no-suffix", "lone-surrogate"])
def test_a_name_no_id_may_be_gives_the_holding_folders_name(common):
    """A session under an id holding a control character or a lone surrogate
    reads nothing, so such a bare directory keeps the name it had before it
    was named by itself. RED WHEN the helper returns that name."""
    assert bare_repository_name(common) == "proj"


@pytest.mark.parametrize("common, name", [
    ("/srv/proj/ .git", " "),
    ("/srv/proj/-.git", "-"),
    ("/srv/proj/\u00a0.git", "\u00a0"),
    ("/srv/proj/\u200b.git", "\u200b"),
    ("/srv/proj/a b.git", "a b"),
    ("/srv/proj/\u00e9.git", "\u00e9"),
])
def test_control_a_name_with_no_visible_character_is_still_the_name(common, name):
    """A space, a hyphen, a no-break space and a zero-width space are names a
    plain checkout folder already files under, so a bare directory keeps
    them. RED WHEN the rule for unusable names reaches a usable one."""
    assert bare_repository_name(common) == name


def test_a_holding_folder_no_id_may_be_is_returned_as_before():
    """The holding folder's name is not checked: a bare directory there that
    falls back to it answers as it did before the rule, and one with a
    usable name of its own is named by itself. RED WHEN the helper swallows
    the holding folder's name or checks it."""
    assert bare_repository_name("/srv/pa\tr/\t.git") == "pa\tr"
    assert bare_repository_name("/srv/pa\tr/.bare") == "pa\tr"
    assert bare_repository_name("/srv/pa\tr/a.git") == "a"


@pytest.mark.parametrize("common", ["/.git", "/.bare", "/..git", "/", "/\t.git"])
def test_no_name_at_all_is_the_empty_answer_the_caller_replaces(common):
    """The holding folder has no name either. RED WHEN the helper invents
    one (the dot-led name, or `.git`)."""
    assert bare_repository_name(common) == ""


def _bare_with_worktree(folder: Path, bare_name: str, worktree: Path) -> Path:
    """A bare repository `folder/<bare_name>` with no remote and one linked
    worktree at `worktree`; returns the bare directory."""
    source = make_repo(folder / f"source-of-{worktree.name}")
    bare = folder / bare_name
    run_git("clone", "-q", "--bare", str(source), str(bare), cwd=folder)
    run_git("remote", "remove", "origin", cwd=bare)
    worktree.parent.mkdir(parents=True, exist_ok=True)
    run_git("worktree", "add", "-q", str(worktree), "-b", "lane", cwd=bare)
    return bare


@pytest.fixture
def layout(tmp_path, monkeypatch):
    assert_outside_repository(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    (tmp_path / "repos").mkdir()
    (tmp_path / "proj").mkdir()
    return tmp_path


def test_the_store_names_a_bare_repositorys_worktree_by_the_bare_directory(layout):
    """RED WHEN the store's reader gives a worktree of `repos/a.git` the
    name of the folder holding it or the worktree's own, gives two bare
    repositories in one folder one name, or names a worktree of
    `proj/.bare` anything but `proj`."""
    _bare_with_worktree(layout / "repos", "a.git", layout / "trees" / "tree-a")
    _bare_with_worktree(layout / "repos", "b.git", layout / "trees" / "tree-b")
    _bare_with_worktree(layout / "proj", ".bare", layout / "trees" / "tree-p")
    named = {
        tree: own_folder_name(str(layout / "trees" / tree))
        for tree in ("tree-a", "tree-b", "tree-p")
    }
    assert named == {"tree-a": "a", "tree-b": "b", "tree-p": "proj"}


def test_the_store_keeps_the_folders_name_for_a_bare_directory_named_with_a_tab(layout):
    """RED WHEN the store's reader names a worktree of `proj/a<TAB>b.git` by
    the tab-bearing name."""
    _bare_with_worktree(layout / "proj", "a\tb.git", layout / "trees" / "tree-t")
    assert own_folder_name(str(layout / "trees" / "tree-t")) == "proj"


def test_a_worktree_takes_its_own_name_when_the_rule_gives_none(layout, monkeypatch):
    """A bare directory in a folder with no name cannot be built here, so the
    holding folder's name is taken away instead. RED WHEN the store's reader
    returns the empty answer, or the dot-led name, as the id."""
    _bare_with_worktree(layout / "proj", ".bare", layout / "trees" / "tree-p")
    monkeypatch.setattr(database, "common_dir_parent_name", lambda common: "")
    assert own_folder_name(str(layout / "trees" / "tree-p")) == "tree-p"


def test_control_the_neighbours_of_a_bare_worktree_are_named_as_before(layout):
    """A repository whose `core.bare` cannot be read keeps its git dir's own
    name (the rival check adds the folder's), a `--separate-git-dir`
    checkout keeps its git dir's name, and a plain checkout its folder's.
    RED WHEN the bare rule reaches one of them."""
    bare = _bare_with_worktree(layout / "proj", ".bare", layout / "trees" / "tree-p")
    config = bare / "config"
    text = config.read_text()
    assert "bare = true" in text
    config.write_text(text.replace("bare = true", "bare = maybe"))
    assert own_folder_name(str(layout / "trees" / "tree-p")) == ".bare"
    plain = make_repo(layout / "plain")
    assert own_folder_name(str(plain)) == "plain"
    work = layout / "work"
    (layout / "stores").mkdir()
    run_git("init", "-q", "--separate-git-dir", str(layout / "stores" / "kept.git"), str(work), cwd=layout)
    assert own_folder_name(str(work)) == "kept"


def _foreign_rows(store: Path, bucket: str, row: Path, root: Path) -> int:
    """How many rows of `bucket` the rival check gives another checkout,
    for one file row at `row`, judged from the checkout at `root`."""
    with db_connection(store) as conn:
        ensure_initialized(conn)
        conn.execute(
            "INSERT INTO memories "
            "(id, context, project_id, session_id, created_at, updated_at) "
            "VALUES ('m', 'ctx', ?, 's', '2026-01-01T00:00:00+00:00', "
            "'2026-01-01T00:00:00+00:00')",
            (bucket,),
        )
        conn.execute(
            "INSERT INTO files (id, path, project_id) VALUES ('f', ?, ?)",
            (str(row), bucket),
        )
        conn.commit()
    with closing(sqlite3.connect(str(store))) as conn, conn:
        conn.row_factory = sqlite3.Row
        return bucket_evidence(
            conn, bucket, [str(root.resolve())],
            recorded_dirs=memory_api._recorded_project_dirs,
        )["foreign_checkout_rows"]


def test_the_folder_bucket_two_bare_repositories_wrote_is_judged_shared(layout):
    """Worktrees of `repos/a.git` and `repos/b.git` both filed under `repos`
    before each took its own name, so from a's worktree a row b's worktree
    wrote there is another checkout's: the bucket is not admitted whole.
    Each new name belongs to one repository only. RED WHEN a bare worktree's
    pre-change name stops being the name of the folder holding its bare
    directory, or the rival check credits it with its sibling's name or
    drops its own."""
    _bare_with_worktree(layout / "repos", "a.git", layout / "trees" / "tree-a")
    _bare_with_worktree(layout / "repos", "b.git", layout / "trees" / "tree-b")
    mine, theirs = layout / "trees" / "tree-a", layout / "trees" / "tree-b"
    (theirs / "f.py").write_text("x\n")
    found = {
        bucket: _foreign_rows(layout / f"{bucket}.db", bucket, theirs / "f.py", mine)
        for bucket in ("repos", "a", "b")
    }
    assert found == {"repos": 1, "a": 0, "b": 1}
