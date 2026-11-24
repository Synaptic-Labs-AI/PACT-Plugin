"""Regression arms for fixtures/tracked_files.py population selection.

The helper's only unsafe branch is the filesystem fallback: it must serve a
gitless export and must refuse when the absence of git hides a real checkout.

The union query, which answers for several directories from one index query,
keeps each per-directory refusal, refuses an escaping directory or pattern and
an empty request before it asks git, and falls back to one query per directory
for a tree git cannot describe. Every entry point refuses a directory or
pattern that is blank or not a string before it asks git; ``.`` stays the
request for a repository's root.
"""

import io
import os
from pathlib import Path
import subprocess
import tarfile

import pytest

from fixtures.tracked_files import tracked_files, tracked_glob, tracked_union


def _repo(root):
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    (root / "tracked.md").write_text("tracked\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "tracked.md"],
                   check=True, capture_output=True)
    return root


def _git_absent(monkeypatch):
    real_run = subprocess.run

    def fake_run(command, *args, **kwargs):
        if command and command[0] == "git":
            raise FileNotFoundError(2, "No such file or directory", "git")
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)


def test_gitless_worktree_refuses_the_filesystem_fallback(tmp_path, monkeypatch):
    root = _repo(tmp_path / "repo")
    (root / "untracked.md").write_text("untracked\n", encoding="utf-8")
    _git_absent(monkeypatch)
    with pytest.raises(AssertionError, match="refusing the filesystem fallback"):
        tracked_files(root, ".", "*.md")


def test_gitless_export_still_uses_the_filesystem_fallback(tmp_path, monkeypatch):
    export = tmp_path / "export"
    export.mkdir()
    (export / "a.md").write_text("a\n", encoding="utf-8")
    _git_absent(monkeypatch)
    assert tracked_files(export, ".", "*.md") == [export / "a.md"]


def test_absolute_known_member_matches_a_relative_root(tmp_path, monkeypatch):
    root = _repo(tmp_path / "relative-repo")
    monkeypatch.chdir(tmp_path)
    relative = root.relative_to(tmp_path)
    # The root is made absolute before use, so returned paths are absolute and
    # the injected member stays comparable to them.
    assert tracked_files(relative, ".", "*.md",
                         known_member=str(root / "tracked.md")) == [
                             root / "tracked.md"]


def test_relative_root_below_a_checkout_still_refuses(tmp_path, monkeypatch):
    """A relative root's parents stop at the process cwd, so the .git marker
    walk must see the real checkout root: the root is made absolute first."""
    root = _repo(tmp_path / "repo")
    sub = root / "sub"
    sub.mkdir()
    (sub / "untracked.md").write_text("x\n", encoding="utf-8")
    _git_absent(monkeypatch)
    monkeypatch.chdir(sub)
    with pytest.raises(AssertionError, match="refusing the filesystem fallback"):
        tracked_files(Path("."), ".", "*.md")


def test_broken_git_dir_with_git_present_refuses(tmp_path):
    """git spawns but cannot answer for a broken .git directory: the marker
    still gates the fallback, so the population refuses rather than widening
    to untracked files."""
    root = tmp_path / "broken"
    (root / "agents").mkdir(parents=True)
    (root / "agents" / "a.md").write_text("x\n", encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="refusing the filesystem fallback"):
        tracked_files(root, "agents", "*.md")


def test_unreadable_index_refuses_to_widen(tmp_path):
    """rev-parse succeeds but ls-files errors on a corrupt index: the
    population is refused, never widened to the filesystem."""
    root = _repo(tmp_path / "repo")
    (root / "untracked.md").write_text("u\n", encoding="utf-8")
    (root / ".git" / "index").write_bytes(b"\x00corrupt")
    with pytest.raises(AssertionError, match="Refusing to widen"):
        tracked_files(root, ".", "*.md")


def test_copy_inside_an_unrelated_repository_uses_the_fallback(tmp_path):
    """The supported install shape: a checkout-free copy with no .git inside a
    dotfiles-style repo. git ls-files succeeds against the OUTER index and
    finds nothing under the copy, which must not read as an empty checkout."""
    home = tmp_path / "home"
    subprocess.run(["git", "init", "-q", str(home)], check=True,
                   capture_output=True)
    copy = home / ".claude" / "plugins" / "cache" / "PACT" / "installed"
    (copy / "agents").mkdir(parents=True)
    (copy / "agents" / "x.md").write_text("x\n", encoding="utf-8")
    assert tracked_files(copy, "agents", "*.md") == [copy / "agents" / "x.md"]


def test_tracked_subdirectory_keeps_its_index_answer(tmp_path):
    """Only a root the enclosing repository tracks NOTHING under may fall back.
    A tracked subdirectory whose query matches nothing stays an empty index
    population, so an untracked needle cannot join."""
    root = _repo(tmp_path / "repo")
    sub = root / "sub"
    sub.mkdir()
    (sub / "tracked.md").write_text("t\n", encoding="utf-8")
    (sub / "untracked.py").write_text("u\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "sub/tracked.md"],
                   check=True, capture_output=True)
    with pytest.raises(AssertionError, match="empty tracked population"):
        tracked_files(sub, ".", "*.py")


def test_missing_root_is_an_assertion_error(tmp_path):
    with pytest.raises(AssertionError, match="not a directory"):
        tracked_files(tmp_path / "missing", ".", "*.md")


def test_gitless_export_locates_a_bare_double_star_population(tmp_path):
    """Path.glob("**") yields only directories, so bare ** must use rglob.

    A real ``git archive`` export, not a monkeypatched missing binary: git is
    present and positively reports no repository, which is the measured shape.
    """
    source = _repo(tmp_path / "repo")
    (source / "pkg" / "sub").mkdir(parents=True)
    (source / "pkg" / "a.md").write_text("a\n", encoding="utf-8")
    (source / "pkg" / "sub" / "b.md").write_text("b\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(source), "add", "-A"],
                   check=True, capture_output=True)
    tree = subprocess.run(["git", "-C", str(source), "write-tree"],
                          check=True, capture_output=True, text=True).stdout.strip()
    archive = subprocess.run(
        ["git", "-C", str(source), "archive", "--format=tar", tree],
        check=True, capture_output=True).stdout
    export = tmp_path / "export"
    export.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as payload:
        payload.extractall(export, filter="data")
    assert not (export / ".git").exists()
    assert tracked_glob(export, "pkg/**") == [
        export / "pkg" / "a.md", export / "pkg" / "sub" / "b.md"]


def test_non_utf8_tracked_filename_is_enumerated(tmp_path):
    root = _repo(tmp_path / "repo")
    name = os.fsdecode(b"caf\xe9.md")
    (root / name).write_bytes(b"x")
    subprocess.run(["git", "-C", str(root), "add", "-A"],
                   check=True, capture_output=True)
    assert root / name in tracked_files(root, ".", "*.md")


def test_known_member_control_does_not_follow_symlinks(tmp_path):
    """An untracked symlink to a tracked file must not satisfy the control."""
    root = _repo(tmp_path / "repo")
    (root / "link.md").symlink_to("tracked.md")
    with pytest.raises(AssertionError, match="known member missing"):
        tracked_files(root, ".", "*.md", known_member="link.md")


def test_literal_directory_with_glob_characters_is_not_a_pattern(tmp_path):
    root = tmp_path / "repo"
    (root / "star*dir").mkdir(parents=True)
    (root / "starsXdir").mkdir()
    (root / "star*dir" / "a.md").write_text("a\n", encoding="utf-8")
    (root / "starsXdir" / "b.md").write_text("b\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"],
                   check=True, capture_output=True)
    assert tracked_files(root, "star*dir", "*.md") == [root / "star*dir" / "a.md"]
    assert tracked_files(root, "star*dir") == [root / "star*dir" / "a.md"]


def test_dangling_git_entry_refuses_the_filesystem_fallback(tmp_path, monkeypatch):
    """A broken .git symlink is still a checkout marker, not a gitless export."""
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / ".git").symlink_to(tmp_path / "missing-gitdir")
    (broken / "untracked.md").write_text("x\n", encoding="utf-8")
    _git_absent(monkeypatch)
    with pytest.raises(AssertionError, match="refusing the filesystem fallback"):
        tracked_files(broken, ".", "*.md")


def test_in_root_symlinks_still_enumerate(tmp_path):
    """Containment must not drop legitimate in-root symlinks: only a target
    that resolves outside the export is refused."""
    export = tmp_path / "export"
    real = export / "real"
    real.mkdir(parents=True)
    (real / "a.md").write_text("a\n", encoding="utf-8")
    (export / "alias").symlink_to(real, target_is_directory=True)
    assert tracked_files(export, "alias", "*.md") == [
        export / "alias" / "a.md"]


def test_symlinked_scan_root_must_stay_inside_the_export(tmp_path):
    export = tmp_path / "export"
    outside = tmp_path / "outside"
    export.mkdir()
    outside.mkdir()
    (outside / "secret.md").write_text("secret\n", encoding="utf-8")
    (export / "pkg").symlink_to(outside, target_is_directory=True)
    with pytest.raises(AssertionError, match="escapes the repository"):
        tracked_files(export, "pkg", "*.md")


def test_file_symlink_escaping_the_export_is_refused(tmp_path):
    export = tmp_path / "export"
    outside = tmp_path / "outside"
    export.mkdir()
    outside.mkdir()
    (outside / "secret.md").write_text("secret\n", encoding="utf-8")
    (export / "link.md").symlink_to(outside / "secret.md")
    (export / "a.md").write_text("a\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="outside the repository root"):
        tracked_files(export, ".", "*.md")


_POPULATED = ["pact-plugin/agents", "pact-plugin/skills", "pact-plugin/templates"]


def _union_repo(root):
    """A plugin directory with tracked Markdown in three directories, one of
    them nested, and an empty fourth one."""
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    for name in ("agents", "skills/pact-memory", "templates"):
        directory = root / "pact-plugin" / name
        directory.mkdir(parents=True)
        (directory / "a.md").write_text("a\n", encoding="utf-8")
    (root / "pact-plugin" / "reference").mkdir()
    subprocess.run(["git", "-C", str(root), "add", "--", "pact-plugin"],
                   check=True, capture_output=True)
    return root


def _count_git_calls(monkeypatch):
    """Record every git invocation made from here on."""
    git_calls = []
    real_run = subprocess.run

    def counting_run(command, *args, **kwargs):
        if command and command[0] == "git":
            git_calls.append(command)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counting_run)
    return git_calls


def test_union_answers_like_the_single_queries_from_one_index_query(tmp_path, monkeypatch):
    root = _union_repo(tmp_path / "repo")
    expected = sorted(
        path for directory in _POPULATED
        for path in tracked_files(root, directory, "**"))
    git_calls = _count_git_calls(monkeypatch)

    assert tracked_union(root, _POPULATED, "**") == expected
    assert len(git_calls) == 1, git_calls


def test_union_names_an_empty_directory_as_a_single_query_does(tmp_path):
    root = _union_repo(tmp_path / "repo")
    with pytest.raises(AssertionError, match="empty tracked population"):
        tracked_union(root, ["pact-plugin/agents", "pact-plugin/reference"], "**")


def _empty_generator():
    return (directory for directory in [])


@pytest.mark.parametrize("directories", [
        pytest.param([], id="empty-list"),
        pytest.param((), id="empty-tuple"),
        pytest.param(None, id="none"),
        pytest.param(_empty_generator, id="empty-generator"),
        pytest.param(lambda: filter(None, []), id="empty-filter"),
        pytest.param(lambda: iter(()), id="empty-iter")])
def test_union_refuses_to_ask_for_no_directory(tmp_path, monkeypatch, directories):
    """With no pathspec, git ls-files answers for the whole repository, so a
    request that names no directory is refused before git is asked: an empty
    container, none at all, or an empty iterator. An iterator is truthy
    however little it holds; taken as it came, the request reached git with
    no pathspec and came back as no file, and a pin built on it would have
    scanned nothing and passed."""
    root = _union_repo(tmp_path / "repo")
    git_calls = _count_git_calls(monkeypatch)
    if callable(directories):
        directories = directories()

    with pytest.raises(AssertionError, match="empty tracked population"):
        tracked_union(root, directories, "**")
    assert git_calls == [], git_calls


def test_union_answers_for_iterators_that_hold_directories(tmp_path):
    """The materialization refuses an empty iterator and nothing more: a
    generator or a filter that holds directories is answered from one query
    like a list."""
    root = _union_repo(tmp_path / "repo")
    expected = sorted(
        path for directory in _POPULATED
        for path in tracked_files(root, directory, "**"))

    assert tracked_union(root, (d for d in _POPULATED), "**") == expected
    assert tracked_union(
        root, filter(lambda directory: directory != "", _POPULATED), "**") == expected


def test_union_answers_a_file_path_as_the_single_query_does(tmp_path):
    """An entry may name a file. The union returns it from its one query where
    ``tracked_files`` does, alone or beside a directory, and refuses what the
    single query refuses: a pattern no entry answers. Left to the slash that
    marks a directory's entries, the union refused the file."""
    root = _union_repo(tmp_path / "repo")
    readme = root / "pact-plugin" / "README.md"
    readme.write_text("readme\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "--", "pact-plugin/README.md"],
                   check=True, capture_output=True)
    agent_file = root / "pact-plugin" / "agents" / "a.md"

    assert tracked_files(root, "pact-plugin/README.md") == [readme]
    assert tracked_union(root, ("pact-plugin/README.md",)) == [readme]
    assert tracked_union(
        root, ("pact-plugin/README.md", "pact-plugin/agents")) == [readme, agent_file]
    with pytest.raises(AssertionError, match="empty tracked population"):
        tracked_union(root, ("pact-plugin/README.md",), "**")
    with pytest.raises(AssertionError, match="empty tracked population"):
        tracked_files(root, "pact-plugin/README.md", "**")


def test_union_refuses_a_directory_whose_tracked_files_are_all_deleted(tmp_path):
    """The per-directory contract holds after the existence filter: a
    directory with no live file is refused the way one ``tracked_files`` call
    refuses it, not dropped from the answer while other directories answer."""
    root = _union_repo(tmp_path / "repo")
    (root / "pact-plugin" / "templates" / "a.md").unlink()

    with pytest.raises(AssertionError, match="every tracked file is deleted"):
        tracked_union(root, _POPULATED, "**")
    kept = tracked_union(root, _POPULATED, "**", keep_deleted=True)
    assert root / "pact-plugin" / "templates" / "a.md" in kept


def test_union_drops_a_deleted_entry_unless_asked_to_keep_it(tmp_path):
    root = _union_repo(tmp_path / "repo")
    survivor = root / "pact-plugin" / "templates" / "b.md"
    survivor.write_text("b\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "--", "pact-plugin/templates/b.md"],
                   check=True, capture_output=True)
    doomed = root / "pact-plugin" / "templates" / "a.md"
    doomed.unlink()
    assert doomed not in tracked_union(root, _POPULATED, "**")
    assert survivor in tracked_union(root, _POPULATED, "**")
    assert doomed in tracked_union(root, _POPULATED, "**", keep_deleted=True)


@pytest.mark.parametrize(
    "layout", ["gitless-tree", "copy-inside-unrelated-repository"])
def test_union_answers_from_the_filesystem_when_git_cannot_describe_the_tree(
        tmp_path, layout):
    """The branch where the per-directory fallback returns. No index can
    answer for the tree, so each directory is read from the filesystem."""
    if layout == "gitless-tree":
        root = tmp_path / "export"
    else:
        home = tmp_path / "home"
        subprocess.run(["git", "init", "-q", str(home)], check=True,
                       capture_output=True)
        root = home / ".claude" / "plugins" / "cache" / "PACT" / "installed"
    expected = []
    for name in ("agents", "skills/pact-memory", "templates"):
        directory = root / "pact-plugin" / name
        directory.mkdir(parents=True)
        (directory / "a.md").write_text("a\n", encoding="utf-8")
        expected.append(directory / "a.md")

    assert tracked_union(root, _POPULATED, "**") == sorted(expected)


def test_union_refuses_an_unreadable_index_as_a_checkout_does(tmp_path):
    """An unreadable index sits in a checkout, so the fallback refuses rather
    than widening the population to the filesystem."""
    root = _union_repo(tmp_path / "repo")
    (root / ".git" / "index").write_bytes(b"\x00corrupt")
    with pytest.raises(AssertionError, match="Refusing to widen"):
        tracked_union(root, _POPULATED, "**")


def test_union_refuses_an_escaping_directory_or_pattern_before_asking_git(
        tmp_path, monkeypatch):
    """Both escapes are refused up front. No index query runs for them, and
    each refusal names its own boundary. Without the up-front checks git is
    asked first. For a directory that climbs out it fails in a checkout and
    answers nothing in a copy inside an unrelated repository; either way
    only the per-directory fallback refuses, by the single query's own
    check, late. An escaping pattern is answered as if it were valid: in a
    checkout git returns the files the pathspec still reaches and the call
    returns without any refusal, and only a tree that takes the fallback
    refuses it, late."""
    root = _union_repo(tmp_path / "repo")
    git_calls = _count_git_calls(monkeypatch)

    with pytest.raises(ValueError, match="relative_dir escapes the repository"):
        tracked_union(root, ["pact-plugin/agents", "../elsewhere"], "**")
    with pytest.raises(ValueError, match="pattern escapes the repository"):
        tracked_union(root, ["pact-plugin/agents"], "../**")
    assert git_calls == [], git_calls


def test_allow_empty_answers_with_nothing_where_the_default_refuses(tmp_path):
    """The one switch that answers instead of refusing. A directory with no
    tracked file is refused by default; a caller that asks for an empty
    answer gets exactly that, and nothing else changes."""
    root = _union_repo(tmp_path / "repo")
    with pytest.raises(AssertionError, match="empty tracked population"):
        tracked_files(root, "pact-plugin/reference", "**")
    assert tracked_files(
        root, "pact-plugin/reference", "**", allow_empty=True) == []
    assert tracked_files(root, "pact-plugin/agents", "**", allow_empty=True) == [
        root / "pact-plugin" / "agents" / "a.md"]


_NO_DIRECTORY = pytest.mark.parametrize(
    "entry", ["", "  ", "\t", None, 0, [], b"", 123, b"pact-plugin/agents",
              ["pact-plugin/agents"]],
    ids=["empty", "blank", "tab", "none", "zero", "empty-list", "empty-bytes",
         "int", "bytes", "list"])


def _asking_with(root, entry, site):
    """One request that carries ``entry`` to ``site``."""
    if site == "files":
        return tracked_files(root, entry)
    if site == "union":
        return tracked_union(root, [entry], "**")
    return tracked_union(root, ["pact-plugin/agents", entry], "**")


@_NO_DIRECTORY
@pytest.mark.parametrize("site", ["files", "union", "beside-a-directory"])
def test_entry_naming_no_directory_is_refused_before_git(
        tmp_path, monkeypatch, site, entry):
    """A blank or non-string entry is refused up front at every entry point.

    Left to the fixture, a falsy entry became ``.`` and the whole repository
    answered, a whitespace-only entry reached git and was refused only by its
    empty answer, and any other non-string raised TypeError from the path
    parser. The refusal now comes before git is asked and names the entry.
    """
    root = _union_repo(tmp_path / "repo")
    git_calls = _count_git_calls(monkeypatch)

    with pytest.raises(AssertionError, match="empty tracked population") as exc_info:
        _asking_with(root, entry, site)
    assert git_calls == [], git_calls
    assert repr(entry) in str(exc_info.value)


def test_root_directory_is_still_answered(tmp_path):
    """``.`` names a directory, the repository's root, so it stays a request:
    each entry point answers it with the whole tracked tree."""
    root = _union_repo(tmp_path / "repo")
    everything = sorted(
        root / "pact-plugin" / name / "a.md"
        for name in ("agents", "skills/pact-memory", "templates"))

    assert tracked_files(root, ".") == everything
    assert tracked_union(root, ["."], "**") == everything
    assert tracked_glob(root, ".") == everything


def _plugin_tree_in(tmp_path, layout):
    """The plugin tree of ``_union_repo`` in each layout git can meet it in."""
    if layout == "checkout":
        return _union_repo(tmp_path / "repo")
    if layout == "copy-inside-unrelated-repository":
        home = tmp_path / "home"
        subprocess.run(["git", "init", "-q", str(home)], check=True,
                       capture_output=True)
        root = home / ".claude" / "plugins" / "cache" / "PACT" / "installed"
    else:
        root = tmp_path / "export"
    for name in ("agents", "skills/pact-memory", "templates"):
        directory = root / "pact-plugin" / name
        directory.mkdir(parents=True)
        (directory / "a.md").write_text("a\n", encoding="utf-8")
    return root


_NO_PATTERN = pytest.mark.parametrize(
    "pattern", ["", "  ", 0], ids=["empty", "blank", "non-string"])


@_NO_PATTERN
@pytest.mark.parametrize("site", ["files", "union"])
@pytest.mark.parametrize("layout", [
    "checkout", "gitless-tree", "copy-inside-unrelated-repository"])
def test_pattern_naming_nothing_is_refused_before_git_in_every_layout(
        tmp_path, monkeypatch, site, pattern, layout):
    """A pattern that is blank or not a string has one behaviour in every
    layout: refused before git is asked.

    Left to the fixture, an empty pattern was answered in a checkout, as the
    directory without a pattern, and raised ValueError from the path globber in
    a gitless tree or a copy inside an unrelated repository; a whitespace-only
    pattern reached git and was refused only by its empty answer; a non-string
    pattern raised TypeError from the path parser. None stays the request for a
    whole directory.
    """
    root = _plugin_tree_in(tmp_path, layout)
    git_calls = _count_git_calls(monkeypatch)
    ask = ((lambda: tracked_files(root, "pact-plugin/agents", pattern))
           if site == "files"
           else (lambda: tracked_union(root, ["pact-plugin/agents"], pattern)))

    with pytest.raises(AssertionError, match="empty tracked population") as exc_info:
        ask()
    assert git_calls == [], git_calls
    assert repr(pattern) in str(exc_info.value)


@_NO_PATTERN
def test_glob_naming_no_path_is_refused_before_git(tmp_path, monkeypatch, pattern):
    """``tracked_glob`` splits its pattern into a directory and a tail. An
    empty pattern has no parts, so it asked ``tracked_files`` for ``.`` — the
    whole repository — where a whitespace-only one was refused late and a
    non-string one raised TypeError."""
    root = _union_repo(tmp_path / "repo")
    git_calls = _count_git_calls(monkeypatch)

    with pytest.raises(AssertionError, match="empty tracked population") as exc_info:
        tracked_glob(root, pattern)
    assert git_calls == [], git_calls
    assert repr(pattern) in str(exc_info.value)


@pytest.mark.parametrize("directories", ["pact-plugin/skills", "skills"],
                         ids=["with-a-slash", "without-one"])
def test_union_refuses_a_bare_string_before_asking_git(
        tmp_path, monkeypatch, directories):
    """The directories come as a collection. A bare string handed over instead
    is refused up front: iterated, it would be read character by character,
    git would be asked for s/**, k/**, i/**, l/**, l/**, s/**, and the first
    slash of a path would raise the escaping refusal."""
    root = _union_repo(tmp_path / "repo")
    git_calls = _count_git_calls(monkeypatch)

    with pytest.raises(AssertionError, match="empty tracked population") as exc_info:
        tracked_union(root, directories, "**")
    assert git_calls == [], git_calls
    assert repr(directories) in str(exc_info.value)
